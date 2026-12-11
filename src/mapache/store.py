"""Persistencia: SQLite (local/tests) o PostgreSQL en Supabase (producción).

Todas las consultas usan SQL portable entre ambos motores; solo cambia el
marcador de parámetros (``?`` en SQLite, ``%s`` en psycopg).

Tablas (en Postgres las crea ``supabase/migrations``; en SQLite, ``open_db``):

- ``sent(code, sent_at)``: licitaciones ya notificadas (deduplicación).
- ``items(source, code, nombre, cierre, url, first_seen_at, last_seen_at)``:
  catálogo completo ingerido, una fila por (fuente, código). ``cierre`` en UTC.
- ``sync_state(source, watermark, updated_at)``: marca de agua por fuente.
"""

from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from mapache.client import Licitacion
from mapache.compra_agil import CompraAgil, ficha_url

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
        PRIMARY KEY (source, code)
    )""",
    """CREATE TABLE IF NOT EXISTS sync_state (
        source      TEXT PRIMARY KEY,
        watermark   TEXT,
        updated_at  TEXT NOT NULL
    )""",
)

# Conexión DB-API: sqlite3.Connection o psycopg.Connection.
Conn = Any


def _sql(conn: Conn, query: str) -> str:
    """Adapta los marcadores ``?`` al estilo ``%s`` de psycopg."""
    if isinstance(conn, sqlite3.Connection):
        return query
    return query.replace("?", "%s")


def open_db(path: Path) -> sqlite3.Connection:
    """Abre (o crea) la base SQLite local y asegura el esquema."""
    conn = sqlite3.connect(path)
    for ddl in _SQLITE_DDL:
        conn.execute(ddl)
    conn.commit()
    return conn


def connect(database_url: str, sqlite_path: Path) -> Conn:
    """Conecta a PostgreSQL si hay ``database_url``; si no, a SQLite local.

    En Postgres no se ejecuta DDL: el esquema se gestiona con migraciones.
    Nunca registra la URL (contiene la contraseña).
    """
    if database_url:
        import psycopg

        return psycopg.connect(database_url)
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
    """Upsert en ``items``: conserva ``first_seen_at``, actualiza el resto."""
    if not rows:
        return
    query = _sql(
        conn,
        "INSERT INTO items "
        "(source, code, nombre, cierre, url, first_seen_at, last_seen_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?) "
        "ON CONFLICT (source, code) DO UPDATE SET "
        "nombre = excluded.nombre, cierre = excluded.cierre, "
        "url = excluded.url, last_seen_at = excluded.last_seen_at",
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
            )
            for lic in lics
        ],
    )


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
            )
            for ca in items
        ],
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
