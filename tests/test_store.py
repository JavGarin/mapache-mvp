"""Tests de T4 Store — sin red, DB en tmp_path (sin reloj real)."""

import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from mapache.client import Licitacion
from mapache.login import SIN_INVITACION
from mapache.store import (
    connect,
    filter_new,
    get_watermark,
    is_new,
    listar_abiertos,
    mark_sent,
    open_db,
    set_watermark,
    upsert_compras_agiles,
    upsert_licitaciones,
)

# ---------------------------------------------------------------------------
# Fixture helper
# ---------------------------------------------------------------------------

SENT_AT = "2026-10-19T19:00:00"


@pytest.fixture()
def db(tmp_path: Path) -> sqlite3.Connection:
    """Conexión a una DB temporal lista para cada test."""
    conn = open_db(tmp_path / "state.db")
    yield conn
    conn.close()


# ---------------------------------------------------------------------------
# open_db
# ---------------------------------------------------------------------------


def test_open_db_crea_tabla(tmp_path: Path) -> None:
    """open_db crea la tabla 'sent' si no existe."""
    conn = open_db(tmp_path / "state.db")
    row = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='sent'"
    ).fetchone()
    assert row is not None
    conn.close()


def test_open_db_idempotente(tmp_path: Path) -> None:
    """Llamar open_db dos veces sobre la misma ruta no falla ni duplica tabla."""
    path = tmp_path / "state.db"
    conn1 = open_db(path)
    conn1.close()
    conn2 = open_db(path)  # debe reutilizar sin error
    conn2.close()


def test_open_db_crea_archivo(tmp_path: Path) -> None:
    """open_db crea el archivo .db en disco."""
    path = tmp_path / "state.db"
    assert not path.exists()
    conn = open_db(path)
    conn.close()
    assert path.exists()


# ---------------------------------------------------------------------------
# is_new
# ---------------------------------------------------------------------------


def test_is_new_codigo_nuevo(db: sqlite3.Connection) -> None:
    """Un código nunca visto es nuevo."""
    assert is_new(db, "0000-1-LE26") is True


def test_is_new_false_tras_mark_sent(db: sqlite3.Connection) -> None:
    """Después de mark_sent, is_new devuelve False."""
    mark_sent(db, "0000-1-LE26", SENT_AT)
    assert is_new(db, "0000-1-LE26") is False


def test_is_new_no_confunde_codigos(db: sqlite3.Connection) -> None:
    """Marcar un código no afecta a otros."""
    mark_sent(db, "0000-1-LE26", SENT_AT)
    assert is_new(db, "0000-2-LP26") is True


# ---------------------------------------------------------------------------
# mark_sent
# ---------------------------------------------------------------------------


def test_mark_sent_registra_sent_at(db: sqlite3.Connection) -> None:
    """mark_sent guarda el timestamp junto al código."""
    mark_sent(db, "0000-1-LE26", SENT_AT)
    row = db.execute(
        "SELECT sent_at FROM sent WHERE code = ?", ("0000-1-LE26",)
    ).fetchone()
    assert row is not None
    assert row[0] == SENT_AT


def test_mark_sent_idempotente(db: sqlite3.Connection) -> None:
    """Llamar mark_sent dos veces con el mismo código no lanza excepción."""
    mark_sent(db, "0000-1-LE26", SENT_AT)
    mark_sent(db, "0000-1-LE26", SENT_AT)  # no debe fallar
    count = db.execute(
        "SELECT COUNT(*) FROM sent WHERE code = ?", ("0000-1-LE26",)
    ).fetchone()[0]
    assert count == 1  # solo un registro


def test_mark_sent_multiples_codigos(db: sqlite3.Connection) -> None:
    """Varios códigos se registran correctamente."""
    codigos = ["0000-1-LE26", "0000-2-LP26", "0000-3-L126"]
    for codigo in codigos:
        mark_sent(db, codigo, SENT_AT)

    for codigo in codigos:
        assert is_new(db, codigo) is False

    count = db.execute("SELECT COUNT(*) FROM sent").fetchone()[0]
    assert count == 3


# ---------------------------------------------------------------------------
# Persistencia entre conexiones
# ---------------------------------------------------------------------------


def test_persistencia_entre_conexiones(tmp_path: Path) -> None:
    """Los datos sobreviven el cierre y reapertura de la conexión."""
    path = tmp_path / "state.db"

    conn1 = open_db(path)
    mark_sent(conn1, "0000-1-LE26", SENT_AT)
    conn1.close()

    conn2 = open_db(path)
    assert is_new(conn2, "0000-1-LE26") is False
    conn2.close()


def test_segunda_ejecucion_no_repite(tmp_path: Path) -> None:
    """Criterio global 2: segunda ejecución sobre mismo fixture no repite códigos."""
    path = tmp_path / "state.db"
    codigos = ["0000-1-LE26", "0000-2-LP26"]

    # Primera ejecución: todos son nuevos, se marcan
    conn = open_db(path)
    nuevos_primera = [c for c in codigos if is_new(conn, c)]
    for c in nuevos_primera:
        mark_sent(conn, c, SENT_AT)
    conn.close()
    assert nuevos_primera == codigos

    # Segunda ejecución: ninguno es nuevo
    conn = open_db(path)
    nuevos_segunda = [c for c in codigos if is_new(conn, c)]
    conn.close()
    assert nuevos_segunda == []


# ---------------------------------------------------------------------------
# A2: SQL portable (SQLite local / PostgreSQL en Supabase)
# ---------------------------------------------------------------------------


class _FakePgConn:
    """Conexión espía estilo psycopg (paramstyle %s), sin red."""

    def __init__(self) -> None:
        self.sql: list[str] = []
        self.commits = 0

    def execute(self, query: str, params: object = None) -> MagicMock:
        self.sql.append(query)
        cur = MagicMock()
        cur.fetchall.return_value = []
        cur.fetchone.return_value = None
        return cur

    def commit(self) -> None:
        self.commits += 1


def test_mark_sent_postgres_usa_placeholders_y_on_conflict() -> None:
    """En PostgreSQL usa %s y ON CONFLICT (no la sintaxis INSERT OR IGNORE)."""
    conn = _FakePgConn()
    mark_sent(conn, "0000-1-LE26", SENT_AT)
    sql = conn.sql[-1]
    assert "%s" in sql and "?" not in sql
    assert "ON CONFLICT" in sql.upper()
    assert "OR IGNORE" not in sql.upper()
    assert conn.commits == 1


def test_filter_new_devuelve_solo_no_enviados(db: sqlite3.Connection) -> None:
    """Una sola consulta devuelve los códigos aún no enviados, en orden."""
    mark_sent(db, "B", SENT_AT)
    assert filter_new(db, ["A", "B", "C"]) == ["A", "C"]
    assert filter_new(db, []) == []


def _lic(code: str, nombre: str, cierre: str = "") -> Licitacion:
    return Licitacion(
        codigo_externo=code, nombre=nombre, codigo_estado=5, fecha_cierre=cierre
    )


def test_upsert_licitaciones_inserta_y_actualiza(db: sqlite3.Connection) -> None:
    """Guarda el catálogo completo; re-ingesta actualiza sin perder first_seen."""
    t1, t2 = "2026-10-20T12:00:00+00:00", "2026-10-21T12:00:00+00:00"
    upsert_licitaciones(
        db,
        [_lic("L1", "Software A", "2026-10-30T15:00:00"), _lic("L2", "Obra B")],
        now=t1,
    )
    upsert_licitaciones(db, [_lic("L1", "Software A (rectificada)")], now=t2)

    rows = db.execute(
        "SELECT source, code, nombre, cierre, url, first_seen_at, last_seen_at "
        "FROM items ORDER BY code"
    ).fetchall()
    assert len(rows) == 2
    src, code, nombre, cierre, url, first, last = rows[0]
    assert (src, code, nombre) == ("licitacion", "L1", "Software A (rectificada)")
    assert cierre is None  # la re-ingesta trae cierre vacío
    assert url.endswith("idlicitacion=L1")
    assert (first, last) == (t1, t2)
    assert rows[1][3] is None


def test_cierre_licitacion_se_guarda_en_utc(db: sqlite3.Connection) -> None:
    """FechaCierre v1 viene en hora de Chile sin zona: se guarda en UTC."""
    upsert_licitaciones(db, [_lic("L1", "X", "2026-10-30T15:00:00")], now=SENT_AT)
    (cierre,) = db.execute("SELECT cierre FROM items").fetchone()
    assert cierre == "2026-10-30T18:00:00+00:00"  # Chile UTC-3 en octubre


def test_watermark_por_fuente(db: sqlite3.Connection) -> None:
    """La marca de agua se guarda y lee por fuente, y se sobrescribe."""
    assert get_watermark(db, "compra_agil") is None
    set_watermark(db, "compra_agil", "2026-10-20T10:00:00", now=SENT_AT)
    set_watermark(db, "compra_agil", "2026-10-21T10:00:00", now=SENT_AT)
    assert get_watermark(db, "compra_agil") == "2026-10-21T10:00:00"
    assert get_watermark(db, "licitacion") is None


def test_connect_sin_url_usa_sqlite(tmp_path: Path) -> None:
    """Sin DATABASE_URL abre SQLite local con el esquema creado."""
    conn = connect(database_url="", sqlite_path=tmp_path / "s.db")
    assert isinstance(conn, sqlite3.Connection)
    assert filter_new(conn, ["X"]) == ["X"]
    conn.close()


def test_connect_con_url_usa_postgres_sin_ddl(tmp_path: Path) -> None:
    """Con DATABASE_URL usa psycopg; el esquema vive en migraciones, no en runtime."""
    fake = _FakePgConn()
    with patch("psycopg.connect", return_value=fake) as mock_connect:
        conn = connect(
            database_url="postgresql://u:p@host:5432/db", sqlite_path=tmp_path / "x"
        )
    assert conn is fake
    assert mock_connect.call_args.args == ("postgresql://u:p@host:5432/db",)
    # El pooler en modo transacción no admite sentencias preparadas.
    assert mock_connect.call_args.kwargs["prepare_threshold"] is None
    assert fake.sql == []
    assert not (tmp_path / "x").exists()


def test_migracion_postgres_cubre_tablas_y_rls() -> None:
    """La migración de Supabase define las mismas tablas y bloquea la API pública."""
    migs = sorted((Path(__file__).parent.parent / "supabase/migrations").glob("*.sql"))
    sql = "\n".join(m.read_text(encoding="utf-8") for m in migs).lower()
    tablas = (
        "sent items sync_state invitados sesiones intereses opiniones eventos "
        "intentos_codigo"
    )
    for table in tablas.split():
        assert f"create table if not exists public.{table}" in sql
        assert f"alter table public.{table} enable row level security" in sql
    for columna in ("organismo text", "region text", "monto_clp bigint"):
        assert f"add column if not exists {columna}" in sql


def test_migracion_gancho_solo_crea_cuentas_invitadas() -> None:
    """Supabase Auth no crea en auth.users a quien no tiene invitación."""
    migs = (Path(__file__).parent.parent / "supabase/migrations").glob("*.sql")
    sql = next(
        m for m in migs if "hook_solo_invitados" in m.read_text(encoding="utf-8")
    )
    texto = " ".join(sql.read_text(encoding="utf-8").lower().split())
    assert "security definer" in texto and "set search_path = ''" in texto
    assert "from public.invitados" in texto
    assert f"'{SIN_INVITACION}:" in texto
    assert "to supabase_auth_admin" in texto
    assert "from authenticated, anon, public" in texto


def test_migracion_cron_dispara_el_workflow_con_token_de_vault() -> None:
    """pg_cron dispara run.yml a las 11:17 y 23:17 UTC; el token sale de Vault."""
    migs = (Path(__file__).parent.parent / "supabase/migrations").glob("*.sql")
    sql = next(m for m in migs if "cron.schedule" in m.read_text(encoding="utf-8"))
    texto = sql.read_text(encoding="utf-8")
    assert "'17 11,23 * * *'" in texto
    assert "/repos/JavGarin/mapache-mvp/actions/workflows/run.yml/dispatches" in texto
    assert "vault.decrypted_secrets" in texto
    assert "name = 'github_dispatch_token'" in texto
    assert '"ref": "main"' in texto
    assert "github_pat_" not in texto and "ghp_" not in texto


def test_listar_abiertos_filtra_ordena_y_fecha(db: sqlite3.Connection) -> None:
    sync = "2026-10-29T11:00:00+00:00"
    lics = [
        _lic("SIN", "Sin fecha"),
        _lic("TARDE", "Cierra tarde", "2026-11-05T18:00:00"),
        _lic("PRONTO", "Cierra pronto", "2026-10-30T10:00:00"),
        _lic("CERRADA", "Ya cerro", "2026-10-28T10:00:00"),
    ]
    upsert_licitaciones(db, lics, now=sync)

    cat = listar_abiertos(db, "licitacion", now="2026-10-29T15:00:00+00:00")

    assert [it.code for it in cat.items] == ["PRONTO", "TARDE", "SIN"]
    assert cat.items[0].cierre == datetime(2026, 10, 30, 13, tzinfo=UTC)
    assert cat.items[2].cierre is None
    assert cat.actualizado == datetime(2026, 10, 29, 11, tzinfo=UTC)
    assert listar_abiertos(db, "compra_agil", now=sync).items == []
    assert listar_abiertos(db, "compra_agil", now=sync).actualizado is None


def test_listar_abiertos_omite_licitaciones_fuera_del_ultimo_listado(
    db: sqlite3.Connection,
) -> None:
    """La API v1 entrega todas las activas: si una ya no viene, fue retirada."""
    a = _lic("A", "Vigente", "2026-11-05T18:00:00")
    b = _lic("B", "Revocada", "2026-11-05T18:00:00")
    upsert_licitaciones(db, [a, b], now="2026-10-29T11:00:00+00:00")
    upsert_licitaciones(db, [a], now="2026-10-29T23:00:00+00:00")

    cat = listar_abiertos(db, "licitacion", now="2026-10-30T00:00:00+00:00")
    assert [it.code for it in cat.items] == ["A"]


def test_listar_abiertos_conserva_compras_agiles_de_lotes_previos(
    db: sqlite3.Connection,
) -> None:
    """Compra Ágil es incremental: cada lote trae solo lo nuevo."""
    from mapache.compra_agil import CompraAgil

    for i, now in enumerate(("2026-10-29T11:00:00+00:00", "2026-10-29T23:00:00+00:00")):
        ca = CompraAgil(f"CA-{i}", "X", "publicada", "2026-11-05T18:00:00+00:00")
        upsert_compras_agiles(db, [ca], now=now)

    cat = listar_abiertos(db, "compra_agil", now="2026-10-30T00:00:00+00:00")
    assert [it.code for it in cat.items] == ["CA-0", "CA-1"]


def test_connect_postgres_mantiene_viva_la_conexion() -> None:
    """La carga inicial deja la conexión ociosa ~13 min mientras pagina la API."""
    with patch("psycopg.connect") as mock:
        connect("postgresql://u:p@h:5432/d", Path("x.db"))
    assert mock.call_args.kwargs["keepalives_idle"] <= 60
    assert mock.call_args.kwargs["connect_timeout"] > 0


def test_compra_agil_guarda_organismo_region_y_monto(db: sqlite3.Connection) -> None:
    from mapache.compra_agil import CompraAgil

    cierre = "2026-11-05T18:00:00+00:00"
    con = CompraAgil(
        "CA-1",
        "X",
        "publicada",
        cierre,
        organismo="Municipalidad de Talca",
        region="Región del Maule",
        monto_clp=1500000,
    )
    sin = CompraAgil("CA-2", "Y", "publicada", cierre)
    upsert_compras_agiles(db, [con, sin], now="2026-10-29T11:00:00+00:00")

    cat = listar_abiertos(db, "compra_agil", now="2026-10-29T12:00:00+00:00")
    assert [it.datos for it in cat.items] == [
        "Municipalidad de Talca · Región del Maule · $1.500.000",
        "",
    ]
    assert db.execute(
        "SELECT organismo, region, monto_clp FROM items WHERE code = 'CA-2'"
    ).fetchone() == (None, None, None)


def test_open_db_agrega_columnas_a_una_base_anterior(tmp_path: Path) -> None:
    """Una base local creada antes de estas columnas sigue sirviendo."""
    path = tmp_path / "vieja.db"
    vieja = sqlite3.connect(path)
    vieja.execute(
        "CREATE TABLE items (source TEXT NOT NULL, code TEXT NOT NULL, "
        "nombre TEXT NOT NULL, cierre TEXT, url TEXT, first_seen_at TEXT NOT NULL, "
        "last_seen_at TEXT NOT NULL, PRIMARY KEY (source, code))"
    )
    vieja.execute(
        "INSERT INTO items VALUES ('compra_agil', 'CA-0', 'Previa', NULL, 'u', ?, ?)",
        (SENT_AT, SENT_AT),
    )
    vieja.commit()
    vieja.close()

    conn = open_db(path)
    (previa,) = listar_abiertos(conn, "compra_agil", now=SENT_AT).items
    assert (previa.code, previa.datos) == ("CA-0", "")
    conn.close()
