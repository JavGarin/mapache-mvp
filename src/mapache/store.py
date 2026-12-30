"""Persistencia: SQLite (local/tests) o PostgreSQL en Supabase (producción).

Todas las consultas usan SQL portable entre ambos motores; solo cambia el
marcador de parámetros (``?`` en SQLite, ``%s`` en psycopg).

Tablas (en Postgres las crea ``supabase/migrations``; en SQLite, ``open_db``):

- ``sent(code, sent_at)``: licitaciones ya notificadas (deduplicación).
- ``items(source, code, nombre, cierre, url, first_seen_at, last_seen_at,
  organismo, region, monto_clp, comuna)``: catálogo completo ingerido, una fila por
  (fuente, código). ``cierre`` en UTC. ``organismo`` y ``monto_clp``, solo en Compra
  Ágil; en licitaciones, ``region`` se deduce (``completar_regiones``). ``comuna``
  viene del detalle v1: nula si no se ha consultado, vacía si no la informa.
- ``sync_state(source, watermark, updated_at)``: marca de agua por fuente.
- ``invitados``, ``sesiones`` e ``intentos_codigo``: acceso a la web (ver
  ``cuentas``).
- ``intereses``, ``opiniones``, ``eventos`` y ``avisos_telegram``: datos de cada
  persona (``cuentas``).
"""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from mapache.client import BASE_DETAIL_URL, Licitacion
from mapache.compra_agil import CompraAgil, ficha_url, linea_datos

TZ_SANTIAGO = ZoneInfo("America/Santiago")

_SQLITE_DDL = (
    """CREATE TABLE IF NOT EXISTS sent (
        code     TEXT PRIMARY KEY,
        sent_at  TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS items (
        source         TEXT NOT NULL,
        code           TEXT NOT NULL,
        nombre         TEXT NOT NULL,
        cierre         TEXT,
        url            TEXT,
        first_seen_at  TEXT NOT NULL,
        last_seen_at   TEXT NOT NULL,
        organismo      TEXT,
        region         TEXT,
        monto_clp      INTEGER,
        comuna         TEXT,
        PRIMARY KEY (source, code)
    )""",
    """CREATE TABLE IF NOT EXISTS sync_state (
        source      TEXT PRIMARY KEY,
        watermark   TEXT,
        updated_at  TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS invitados (
        correo       TEXT PRIMARY KEY,
        invitado_at  TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS sesiones (
        token_hash  TEXT PRIMARY KEY,
        usuario_id  TEXT NOT NULL,
        correo      TEXT NOT NULL,
        creada_at   TEXT NOT NULL,
        expira_at   TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS intereses (
        usuario_id      TEXT PRIMARY KEY,
        empresa         TEXT NOT NULL DEFAULT '',
        filtros         TEXT NOT NULL,
        creado_at       TEXT NOT NULL,
        actualizado_at  TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS opiniones (
        usuario_id  TEXT NOT NULL,
        fuente      TEXT NOT NULL,
        codigo      TEXT NOT NULL,
        sirve       INTEGER NOT NULL,
        creada_at   TEXT NOT NULL,
        PRIMARY KEY (usuario_id, fuente, codigo)
    )""",
    """CREATE TABLE IF NOT EXISTS eventos (
        id          INTEGER PRIMARY KEY,
        usuario_id  TEXT NOT NULL,
        tipo        TEXT NOT NULL,
        fuente      TEXT,
        codigo      TEXT,
        creado_at   TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS intentos_codigo (
        id           INTEGER PRIMARY KEY,
        correo_hash  TEXT NOT NULL,
        probado_at   TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS avisos_telegram (
        usuario_id       TEXT PRIMARY KEY,
        correo           TEXT NOT NULL,
        codigo_hash      TEXT UNIQUE,
        codigo_vence_at  TEXT,
        chat_id          TEXT,
        avisado_hasta    TEXT
    )""",
)

# Columnas añadidas a ``items`` después de crearla: bases locales anteriores.
_SQLITE_COLUMNAS_NUEVAS = {
    "organismo": "TEXT",
    "region": "TEXT",
    "monto_clp": "INTEGER",
    "comuna": "TEXT",
}

# Conexión DB-API: sqlite3.Connection o psycopg.Connection.
Conn = Any


def _sql(conn: Conn, query: str) -> str:
    """Adapta los marcadores ``?`` al estilo ``%s`` de psycopg."""
    if isinstance(conn, sqlite3.Connection):
        return query
    return query.replace("?", "%s")


def _split_part(texto: str, separador: str, n: int) -> str:
    """``split_part`` de Postgres, que SQLite no trae."""
    partes = texto.split(separador)
    return partes[n - 1] if n <= len(partes) else ""


def open_db(path: Path) -> sqlite3.Connection:
    """Abre (o crea) la base SQLite local y asegura el esquema."""
    conn = sqlite3.connect(path)
    conn.create_function("split_part", 3, _split_part, deterministic=True)
    for ddl in _SQLITE_DDL:
        conn.execute(ddl)
    existentes = {fila[1] for fila in conn.execute("PRAGMA table_info(items)")}
    for columna, tipo in _SQLITE_COLUMNAS_NUEVAS.items():
        if columna not in existentes:
            conn.execute(f"ALTER TABLE items ADD COLUMN {columna} {tipo}")
    conn.commit()
    return conn


def connect(database_url: str, sqlite_path: Path) -> Conn:
    """Conecta a PostgreSQL si hay ``database_url``; si no, a SQLite local.

    En Postgres no se ejecuta DDL: el esquema se gestiona con migraciones.
    Nunca registra la URL (contiene la contraseña).
    """
    if database_url:
        import psycopg

        # keepalives: la ingesta de Compra Ágil deja la conexión ociosa varios
        # minutos mientras pagina la API y la red cortaría una conexión inactiva.
        return psycopg.connect(
            database_url,
            connect_timeout=10,
            # El pooler en modo transacción (Vercel) no admite sentencias preparadas.
            prepare_threshold=None,
            keepalives=1,
            keepalives_idle=30,
            keepalives_interval=10,
            keepalives_count=5,
        )
    return open_db(sqlite_path)


def is_new(conn: Conn, code: str) -> bool:
    """Devuelve ``True`` si el código nunca ha sido enviado."""
    row = conn.execute(
        _sql(conn, "SELECT 1 FROM sent WHERE code = ?"), (code,)
    ).fetchone()
    return row is None


def filter_new(conn: Conn, codes: list[str]) -> list[str]:
    """Devuelve, en el mismo orden, los códigos aún no enviados (1 consulta)."""
    if not codes:
        return []
    marks = ",".join("?" for _ in codes)
    rows = conn.execute(
        _sql(conn, f"SELECT code FROM sent WHERE code IN ({marks})"), tuple(codes)
    ).fetchall()
    sent = {row[0] for row in rows}
    return [code for code in codes if code not in sent]


def mark_sent(conn: Conn, code: str, sent_at: str) -> None:
    """Registra un código como enviado. Idempotente."""
    conn.execute(
        _sql(
            conn,
            "INSERT INTO sent (code, sent_at) VALUES (?, ?) "
            "ON CONFLICT (code) DO NOTHING",
        ),
        (code, sent_at),
    )
    conn.commit()


def _cierre_utc(fecha_cierre: str) -> str | None:
    """FechaCierre v1 (hora de Chile, sin zona) → ISO UTC; vacío → None."""
    if not fecha_cierre:
        return None
    try:
        dt = datetime.fromisoformat(fecha_cierre.removesuffix("Z"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=TZ_SANTIAGO)
    return dt.astimezone(UTC).isoformat()


def _upsert_items(conn: Conn, rows: list[tuple]) -> None:
    """Upsert en ``items``: conserva ``first_seen_at``, actualiza el resto.

    Una fila sin región conserva la que ya tenía (``completar_regiones``). La comuna
    no se toca: ningún listado la trae.
    """
    if not rows:
        return
    query = _sql(
        conn,
        "INSERT INTO items "
        "(source, code, nombre, cierre, url, first_seen_at, last_seen_at, "
        "organismo, region, monto_clp) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
        "ON CONFLICT (source, code) DO UPDATE SET "
        "nombre = excluded.nombre, cierre = excluded.cierre, "
        "url = excluded.url, last_seen_at = excluded.last_seen_at, "
        "organismo = excluded.organismo, "
        "region = COALESCE(excluded.region, items.region), "
        "monto_clp = excluded.monto_clp",
    )
    with closing(conn.cursor()) as cur:
        cur.executemany(query, rows)
    conn.commit()


def upsert_licitaciones(conn: Conn, lics: list[Licitacion], now: str) -> None:
    """Guarda el catálogo de licitaciones; actualiza las existentes.

    ``first_seen_at`` se conserva; ``nombre``, ``cierre``, ``url`` y
    ``last_seen_at`` se actualizan en cada ingesta.
    """
    _upsert_items(
        conn,
        [
            (
                "licitacion",
                lic.codigo_externo,
                lic.nombre,
                _cierre_utc(lic.fecha_cierre),
                lic.url,
                now,
                now,
                None,
                None,
                None,
            )
            for lic in lics
        ],
    )


def completar_regiones(conn: Conn) -> int:
    """Da región a las licitaciones que no la tienen y comuna a ambas fuentes.

    El listado v1 no la trae, pero el código empieza con la unidad compradora, igual
    que en Compra Ágil. Se aprende de ambas fuentes (``guardar_region``), y se usa solo
    si esa unidad compra siempre en la misma región. La comuna sigue la misma regla.
    Todo ocurre dentro de la base: no descarga filas (egress).

    Returns:
        Cuántas licitaciones recibieron región.
    """
    with closing(conn.cursor()) as cur:
        cur.execute(
            "UPDATE items SET region = m.region FROM ("
            "SELECT split_part(code, '-', 1) AS unidad, MIN(region) AS region "
            "FROM items WHERE region IS NOT NULL "
            "GROUP BY split_part(code, '-', 1) HAVING COUNT(DISTINCT region) = 1"
            ") AS m WHERE items.source = 'licitacion' AND items.region IS NULL "
            "AND split_part(items.code, '-', 1) = m.unidad"
        )
        completadas = cur.rowcount
        cur.execute(
            "UPDATE items SET comuna = m.comuna FROM ("
            "SELECT split_part(code, '-', 1) AS unidad, MIN(comuna) AS comuna, "
            "MIN(region) AS region FROM items WHERE comuna IS NOT NULL "
            "GROUP BY split_part(code, '-', 1) HAVING COUNT(DISTINCT comuna) = 1"
            ") AS m WHERE items.comuna IS NULL "
            "AND split_part(items.code, '-', 1) = m.unidad "
            # En otra región no puede ser la misma comuna.
            "AND (items.region IS NULL OR m.region IS NULL OR items.region = m.region)"
        )
    conn.commit()
    return completadas


def pendientes_de_region(
    conn: Conn, now: str, limite: int, primero: Sequence[str] = ()
) -> list[str]:
    """Licitaciones abiertas sin región o sin comuna consultada: una por unidad.

    Van antes las regiones de ``primero``; después las que no tienen región, y dentro
    de cada grupo, las más nuevas. Dentro de la unidad se
    elige al azar: si la API siempre falla en una licitación, no bloquea a las demás.
    """
    marcas = ",".join("?" for _ in primero)
    elegida = f"WHEN region IN ({marcas}) THEN 0 " if primero else ""
    rows = conn.execute(
        _sql(
            conn,
            "SELECT code FROM (SELECT code, region, first_seen_at, ROW_NUMBER() OVER ("
            "PARTITION BY split_part(code, '-', 1) "
            "ORDER BY region IS NOT NULL, random()) AS n "
            "FROM items WHERE source = 'licitacion' "
            "AND (region IS NULL OR comuna IS NULL) "
            "AND (cierre IS NULL OR cierre > ?) AND last_seen_at = ("
            "SELECT MAX(last_seen_at) FROM items WHERE source = 'licitacion')"
            ") AS p WHERE n = 1 "
            f"ORDER BY CASE {elegida}WHEN region IS NULL THEN 1 ELSE 2 END, "
            "first_seen_at DESC, code LIMIT ?",
        ),
        (now, *primero, limite),
    ).fetchall()
    return [row[0] for row in rows]


def guardar_region(conn: Conn, codigo: str, region: str | None, comuna: str) -> None:
    """Guarda la región y la comuna de una licitación, leídas de su detalle.

    Sin región conserva la anterior. La comuna vacía queda como consultada.
    """
    conn.execute(
        _sql(
            conn,
            "UPDATE items SET region = COALESCE(?, region), comuna = ? "
            "WHERE source = 'licitacion' AND code = ?",
        ),
        (region, comuna, codigo),
    )
    conn.commit()


def upsert_compras_agiles(conn: Conn, items: list[CompraAgil], now: str) -> None:
    """Guarda Compras Ágiles en ``items`` (``cierre`` ya viene en ISO UTC)."""
    _upsert_items(
        conn,
        [
            (
                "compra_agil",
                ca.codigo,
                ca.nombre,
                ca.cierre or None,
                ficha_url(ca.codigo),
                now,
                now,
                ca.organismo or None,
                ca.region or None,
                ca.monto_clp or None,
            )
            for ca in items
        ],
    )


@dataclass(frozen=True)
class ItemGuardado:
    """Licitación o Compra Ágil guardada en ``items``."""

    code: str
    nombre: str
    cierre: datetime | None
    url: str
    datos: str = ""  # "organismo · comuna, región · $monto"; vacío si no hay
    region: str | None = None
    monto_clp: int | None = None
    visto: datetime | None = None  # primera ingesta; con ``desde`` o ``recientes``
    comuna: str | None = None  # de quien compra; vacía o nula si no se sabe
    organismo: str | None = None


@dataclass(frozen=True)
class Catalogo:
    """Ítems abiertos de una fuente y cuándo se sincronizó por última vez."""

    items: list[ItemGuardado]
    actualizado: datetime | None


def _a_datetime(valor: Any) -> datetime | None:
    """Postgres entrega ``datetime``; SQLite, texto ISO."""
    return datetime.fromisoformat(valor) if isinstance(valor, str) else valor


def marca_ingesta(conn: Conn) -> tuple[tuple[str, str], ...]:
    """Última ingesta por fuente: cambia solo cuando el bot guarda datos nuevos."""
    rows = conn.execute(
        "SELECT source, MAX(last_seen_at) FROM items GROUP BY source"
    ).fetchall()
    return tuple(sorted((source, str(ultimo)) for source, ultimo in rows))


def listar_abiertos(
    conn: Conn,
    source: str,
    now: str,
    desde: str | None = None,
    recientes: str | None = None,
) -> Catalogo:
    """Devuelve los ítems sin cerrar de ``source``, por cierre (sin fecha al final).

    Licitaciones: solo las del último listado, porque la API v1 entrega todas las
    activas y una ausente fue retirada. Compra Ágil es incremental: se usan todas.
    El enlace se arma con el código: leerlo era un tercio de cada lectura (egress).

    Args:
        now: Instante actual en ISO UTC.
        desde: Solo lo que entró a la base después de este instante, en ISO UTC.
        recientes: Trae todo, pero ``visto`` solo en lo que entró después (egress).
    """
    (ultimo,) = conn.execute(
        _sql(conn, "SELECT MAX(last_seen_at) FROM items WHERE source = ?"), (source,)
    ).fetchone()
    corte = desde or recientes
    visto = "CASE WHEN first_seen_at > ? THEN first_seen_at END" if corte else "NULL"
    query = (
        "SELECT code, nombre, cierre, organismo, region, monto_clp, comuna, "
        f"{visto} FROM items "
        "WHERE source = ? AND (cierre IS NULL OR cierre > ?)"
    )
    params = [corte, source, now] if corte else [source, now]
    if source == "licitacion":
        query += " AND last_seen_at = ?"
        params.append(ultimo)
    if desde:
        query += " AND first_seen_at > ?"
        params.append(desde)
    query += " ORDER BY cierre IS NULL, cierre, code"
    enlace = BASE_DETAIL_URL.__add__ if source == "licitacion" else ficha_url
    rows = conn.execute(_sql(conn, query), tuple(params)).fetchall()
    return Catalogo(
        items=[
            ItemGuardado(
                code,
                nombre,
                _a_datetime(cierre),
                enlace(code),
                linea_datos(
                    organismo, ", ".join(filter(None, (comuna, region))), monto
                ),
                region,
                monto,
                _a_datetime(visto),
                comuna,
                organismo,
            )
            for code, nombre, cierre, organismo, region, monto, comuna, visto in rows
        ],
        actualizado=_a_datetime(ultimo),
    )


def get_watermark(conn: Conn, source: str) -> str | None:
    """Devuelve la marca de agua de la fuente, o None si nunca se sincronizó."""
    row = conn.execute(
        _sql(conn, "SELECT watermark FROM sync_state WHERE source = ?"), (source,)
    ).fetchone()
    return row[0] if row else None


def set_watermark(conn: Conn, source: str, watermark: str, now: str) -> None:
    """Guarda (o reemplaza) la marca de agua de la fuente."""
    conn.execute(
        _sql(
            conn,
            "INSERT INTO sync_state (source, watermark, updated_at) "
            "VALUES (?, ?, ?) ON CONFLICT (source) DO UPDATE SET "
            "watermark = excluded.watermark, updated_at = excluded.updated_at",
        ),
        (source, watermark, now),
    )
    conn.commit()
