"""Tests de T4 Store — sin red, DB en tmp_path (sin reloj real)."""

import sqlite3
from pathlib import Path

import pytest

from mapache.store import is_new, mark_sent, open_db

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
