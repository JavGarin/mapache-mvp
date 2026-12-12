"""Invitados y sesiones, en la misma base que ``store``.

De cada sesión solo se guarda el hash del token: leer la base no permite entrar.
"""

from __future__ import annotations

import hashlib

from mapache.auth import Identidad
from mapache.store import Conn, _sql


def normalizar_correo(correo: str) -> str:
    """Correo sin espacios alrededor y en minúsculas."""
    return correo.strip().lower()


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def invitar(conn: Conn, correo: str, now: str) -> None:
    """Autoriza un correo. Idempotente."""
    conn.execute(
        _sql(
            conn,
            "INSERT INTO invitados (correo, invitado_at) VALUES (?, ?) "
            "ON CONFLICT (correo) DO NOTHING",
        ),
        (normalizar_correo(correo), now),
    )
    conn.commit()


def quitar_invitado(conn: Conn, correo: str) -> bool:
    """Retira la invitación y cierra sus sesiones. ``False`` si no existía."""
    correo = normalizar_correo(correo)
    conn.execute(_sql(conn, "DELETE FROM sesiones WHERE correo = ?"), (correo,))
    cur = conn.execute(_sql(conn, "DELETE FROM invitados WHERE correo = ?"), (correo,))
    conn.commit()
    return cur.rowcount > 0


def esta_invitado(conn: Conn, correo: str) -> bool:
    """Si el correo puede entrar."""
    row = conn.execute(
        _sql(conn, "SELECT 1 FROM invitados WHERE correo = ?"),
        (normalizar_correo(correo),),
    ).fetchone()
    return row is not None


def listar_invitados(conn: Conn) -> list[str]:
    """Correos autorizados, en orden alfabético."""
    rows = conn.execute("SELECT correo FROM invitados ORDER BY correo").fetchall()
    return [row[0] for row in rows]


def crear_sesion(
    conn: Conn, token: str, quien: Identidad, now: str, expira: str
) -> None:
    """Guarda una sesión nueva y borra las vencidas."""
    conn.execute(_sql(conn, "DELETE FROM sesiones WHERE expira_at <= ?"), (now,))
    conn.execute(
        _sql(
            conn,
            "INSERT INTO sesiones (token_hash, usuario_id, correo, creada_at, "
            "expira_at) VALUES (?, ?, ?, ?, ?)",
        ),
        (_hash(token), quien.usuario_id, quien.correo, now, expira),
    )
    conn.commit()


def leer_sesion(conn: Conn, token: str, now: str) -> Identidad | None:
    """Persona de una sesión vigente cuyo correo sigue invitado."""
    row = conn.execute(
        _sql(
            conn,
            "SELECT s.usuario_id, s.correo FROM sesiones s "
            "JOIN invitados i ON i.correo = s.correo "
            "WHERE s.token_hash = ? AND s.expira_at > ?",
        ),
        (_hash(token), now),
    ).fetchone()
    return Identidad(str(row[0]), row[1]) if row else None


def borrar_sesion(conn: Conn, token: str) -> None:
    """Cierra una sesión. Idempotente."""
    conn.execute(
        _sql(conn, "DELETE FROM sesiones WHERE token_hash = ?"), (_hash(token),)
    )
    conn.commit()
