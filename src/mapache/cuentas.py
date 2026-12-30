"""Invitados, sesiones y datos de cada persona, en la misma base que ``store``.

De cada sesión solo se guarda el hash del token: leer la base no permite entrar.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from mapache.auth import Identidad
from mapache.store import Conn, _a_datetime, _sql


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


def anotar_intento(conn: Conn, correo: str, now: str, desde: str, maximo: int) -> bool:
    """Anota un código probado; ``False``, sin anotarlo, si el correo agotó los suyos.

    Se guarda y confirma antes de contar: dos procesos que prueban a la vez se ven
    entre sí, y como mucho ``maximo`` intentos pasan. Del correo, solo su hash.
    Borra de paso los intentos anteriores a ``desde``.
    """
    clave = _hash(normalizar_correo(correo))
    conn.execute(
        _sql(conn, "DELETE FROM intentos_codigo WHERE probado_at <= ?"), (desde,)
    )
    # fetchall: en SQLite, un RETURNING a medio leer retiene el candado de escritura.
    ((propio,),) = conn.execute(
        _sql(
            conn,
            "INSERT INTO intentos_codigo (correo_hash, probado_at) VALUES (?, ?) "
            "RETURNING id",
        ),
        (clave, now),
    ).fetchall()
    conn.commit()
    (cuantos,) = conn.execute(
        _sql(
            conn,
            "SELECT COUNT(*) FROM intentos_codigo "
            "WHERE correo_hash = ? AND probado_at > ?",
        ),
        (clave, desde),
    ).fetchone()
    if cuantos <= maximo:
        return True
    conn.execute(_sql(conn, "DELETE FROM intentos_codigo WHERE id = ?"), (propio,))
    conn.commit()
    return False


def olvidar_intentos(conn: Conn, correo: str) -> None:
    """Reinicia la cuenta de códigos probados de un correo."""
    conn.execute(
        _sql(conn, "DELETE FROM intentos_codigo WHERE correo_hash = ?"),
        (_hash(normalizar_correo(correo)),),
    )
    conn.commit()


def guardar_intereses(
    conn: Conn, usuario_id: str, empresa: str, filtros: dict[str, Any], now: str
) -> None:
    """Crea o reemplaza los intereses de una persona."""
    conn.execute(
        _sql(
            conn,
            "INSERT INTO intereses (usuario_id, empresa, filtros, creado_at, "
            "actualizado_at) VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT (usuario_id) DO UPDATE SET empresa = excluded.empresa, "
            "filtros = excluded.filtros, actualizado_at = excluded.actualizado_at",
        ),
        (usuario_id, empresa, json.dumps(filtros, ensure_ascii=False), now, now),
    )
    conn.commit()


def leer_intereses(conn: Conn, usuario_id: str) -> dict[str, Any] | None:
    """Filtros y empresa de una persona, o ``None`` si aún no los define."""
    row = conn.execute(
        _sql(conn, "SELECT empresa, filtros FROM intereses WHERE usuario_id = ?"),
        (usuario_id,),
    ).fetchone()
    return {**json.loads(row[1]), "empresa": row[0]} if row else None


def regiones_elegidas(conn: Conn) -> list[str]:
    """Regiones que eligió al menos una persona, sin decir quién."""
    filas = conn.execute("SELECT filtros FROM intereses").fetchall()
    return sorted({r for (f,) in filas for r in json.loads(f).get("regiones") or ()})


def guardar_opinion(
    conn: Conn, usuario_id: str, fuente: str, codigo: str, sirve: bool | None, now: str
) -> None:
    """Guarda si un resultado sirve; ``None`` quita la opinión."""
    if sirve is None:
        conn.execute(
            _sql(
                conn,
                "DELETE FROM opiniones "
                "WHERE usuario_id = ? AND fuente = ? AND codigo = ?",
            ),
            (usuario_id, fuente, codigo),
        )
    else:
        conn.execute(
            _sql(
                conn,
                "INSERT INTO opiniones (usuario_id, fuente, codigo, sirve, creada_at) "
                "VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT (usuario_id, fuente, codigo) DO UPDATE SET "
                "sirve = excluded.sirve, creada_at = excluded.creada_at",
            ),
            (usuario_id, fuente, codigo, sirve, now),
        )
    conn.commit()


def listar_opiniones(conn: Conn, usuario_id: str) -> list[dict[str, Any]]:
    """Opiniones de una persona."""
    rows = conn.execute(
        _sql(conn, "SELECT fuente, codigo, sirve FROM opiniones WHERE usuario_id = ?"),
        (usuario_id,),
    ).fetchall()
    return [{"fuente": f, "codigo": c, "sirve": bool(s)} for f, c, s in rows]


def registrar_evento(
    conn: Conn,
    usuario_id: str,
    tipo: str,
    now: str,
    fuente: str | None = None,
    codigo: str | None = None,
) -> None:
    """Anota un uso de la web (``entrada``, ``busqueda`` o ``ficha``)."""
    conn.execute(
        _sql(
            conn,
            "INSERT INTO eventos (usuario_id, tipo, fuente, codigo, creado_at) "
            "VALUES (?, ?, ?, ?, ?)",
        ),
        (usuario_id, tipo, fuente, codigo, now),
    )
    conn.commit()


def guardar_codigo_telegram(
    conn: Conn, quien: Identidad, codigo: str, vence: str
) -> None:
    """Guarda el hash del código para conectar un chat; reemplaza el anterior."""
    conn.execute(
        _sql(
            conn,
            "INSERT INTO avisos_telegram (usuario_id, correo, codigo_hash, "
            "codigo_vence_at) VALUES (?, ?, ?, ?) "
            "ON CONFLICT (usuario_id) DO UPDATE SET correo = excluded.correo, "
            "codigo_hash = excluded.codigo_hash, "
            "codigo_vence_at = excluded.codigo_vence_at",
        ),
        (quien.usuario_id, quien.correo, _hash(codigo), vence),
    )
    conn.commit()


def conectar_chat(conn: Conn, codigo: str, chat_id: str, now: str) -> bool:
    """Conecta un chat con un código vigente de alguien invitado, y gasta el código.

    La marca parte ahora: solo se avisa lo que entre después.
    """
    cur = conn.execute(
        _sql(
            conn,
            "UPDATE avisos_telegram SET chat_id = ?, avisado_hasta = ?, "
            "codigo_hash = NULL, codigo_vence_at = NULL "
            "WHERE codigo_hash = ? AND codigo_vence_at > ? "
            "AND correo IN (SELECT correo FROM invitados)",
        ),
        (chat_id, now, _hash(codigo), now),
    )
    conn.commit()
    return cur.rowcount > 0


def chat_conectado(conn: Conn, usuario_id: str) -> bool:
    """Si la persona tiene un chat conectado."""
    row = conn.execute(
        _sql(
            conn,
            "SELECT 1 FROM avisos_telegram "
            "WHERE usuario_id = ? AND chat_id IS NOT NULL",
        ),
        (usuario_id,),
    ).fetchone()
    return row is not None


def chat_en_uso(conn: Conn, chat_id: str) -> bool:
    """Si alguien ya conectó ese chat."""
    row = conn.execute(
        _sql(conn, "SELECT 1 FROM avisos_telegram WHERE chat_id = ?"), (chat_id,)
    ).fetchone()
    return row is not None


def desconectar_chat(conn: Conn, usuario_id: str) -> None:
    """Borra el chat de la persona y su código pendiente. Idempotente."""
    conn.execute(
        _sql(conn, "DELETE FROM avisos_telegram WHERE usuario_id = ?"), (usuario_id,)
    )
    conn.commit()


@dataclass(frozen=True)
class Suscripcion:
    """Persona conectada a Telegram, con sus intereses (vacíos si no los define)."""

    usuario_id: str
    chat_id: str
    avisado_hasta: datetime
    filtros: dict[str, Any]


def listar_suscripciones(conn: Conn) -> list[Suscripcion]:
    """Personas conectadas cuya invitación sigue vigente."""
    rows = conn.execute(
        "SELECT a.usuario_id, a.chat_id, a.avisado_hasta, i.filtros "
        "FROM avisos_telegram a JOIN invitados v ON v.correo = a.correo "
        "LEFT JOIN intereses i ON i.usuario_id = a.usuario_id "
        "WHERE a.chat_id IS NOT NULL ORDER BY a.usuario_id"
    ).fetchall()
    return [
        Suscripcion(str(u), chat, _a_datetime(hasta), json.loads(f) if f else {})
        for u, chat, hasta, f in rows
    ]


def marcar_avisado(conn: Conn, quien: Suscripcion, now: str) -> None:
    """Avanza la marca de la persona, salvo que haya cambiado de chat."""
    conn.execute(
        _sql(
            conn,
            "UPDATE avisos_telegram SET avisado_hasta = ? "
            "WHERE usuario_id = ? AND chat_id = ?",
        ),
        (now, quien.usuario_id, quien.chat_id),
    )
    conn.commit()


def eliminar_cuenta(conn: Conn, quien: Identidad) -> None:
    """Borra a la persona y todo lo suyo, invitación incluida, o nada si falla."""
    for tabla in ("intereses", "opiniones", "eventos", "avisos_telegram", "sesiones"):
        conn.execute(
            _sql(conn, f"DELETE FROM {tabla} WHERE usuario_id = ?"),
            (quien.usuario_id,),
        )
    conn.execute(_sql(conn, "DELETE FROM invitados WHERE correo = ?"), (quien.correo,))
    if not isinstance(conn, sqlite3.Connection):  # identidad en Supabase Auth
        conn.execute(
            _sql(conn, "DELETE FROM auth.users WHERE id = ?"), (quien.usuario_id,)
        )
    conn.commit()
