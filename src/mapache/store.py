"""Persistencia de licitaciones enviadas usando SQLite (stdlib).

Esquema::

    CREATE TABLE sent (
        code     TEXT PRIMARY KEY,
        sent_at  TEXT NOT NULL
    )

``code``    → ``CodigoExterno`` de la licitación.
``sent_at`` → timestamp ISO-8601 (UTC) del momento del envío.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

_DDL = """
CREATE TABLE IF NOT EXISTS sent (
    code     TEXT PRIMARY KEY,
    sent_at  TEXT NOT NULL
)
"""


def open_db(path: Path) -> sqlite3.Connection:
    """Abre (o crea) la base de datos SQLite y asegura el esquema.

    Args:
        path: Ruta al archivo ``state.db``. Si no existe, se crea.

    Returns:
        Conexión SQLite lista para usar.
    """
    conn = sqlite3.connect(path)
    conn.execute(_DDL)
    conn.commit()
    return conn


def is_new(conn: sqlite3.Connection, code: str) -> bool:
    """Devuelve ``True`` si el código nunca ha sido enviado.

    Args:
        conn: Conexión abierta con ``open_db``.
        code: ``CodigoExterno`` de la licitación.

    Returns:
        ``True`` si el código no está en la tabla ``sent``.
    """
    row = conn.execute("SELECT 1 FROM sent WHERE code = ?", (code,)).fetchone()
    return row is None


def mark_sent(conn: sqlite3.Connection, code: str, sent_at: str) -> None:
    """Registra un código como enviado.

    Es idempotente: si el código ya existe (``INSERT OR IGNORE``), no falla.

    Args:
        conn: Conexión abierta con ``open_db``.
        code: ``CodigoExterno`` de la licitación.
        sent_at: Timestamp ISO-8601 del momento del envío.
    """
    conn.execute(
        "INSERT OR IGNORE INTO sent (code, sent_at) VALUES (?, ?)",
        (code, sent_at),
    )
    conn.commit()
