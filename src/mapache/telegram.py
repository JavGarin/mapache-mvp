"""Conectar Telegram desde la web: código de un solo uso y webhook del bot.

La web no conoce el token del bot: responde al webhook con el mensaje que Telegram debe
enviar. Sin ``TELEGRAM_BOT_USERNAME`` y ``TELEGRAM_WEBHOOK_SECRET`` no se ofrece.
"""

from __future__ import annotations

import os
import secrets
from datetime import datetime, timedelta
from typing import Annotated, Any

from fastapi import APIRouter, Body, Header, HTTPException

from mapache.cuentas import (
    chat_conectado,
    chat_en_uso,
    conectar_chat,
    desconectar_chat,
    guardar_codigo_telegram,
)
from mapache.login import abrir_base, ahora_iso
from mapache.mis_datos import Cuenta, nombre_bot

router = APIRouter()

RUTA_WEBHOOK = "/telegram/webhook"
MINUTOS_CODIGO = 15

LISTO = (
    "Listo: te avisaré aquí cuando entren oportunidades nuevas para tus intereses, "
    "dos veces al día como máximo. Para dejar de recibirlas: Mapache → Mi cuenta."
)
YA_CONECTADO = "Este chat ya recibe los avisos de Mapache."
VENCIDO = (
    "Ese enlace venció o ya se usó. Pide otro en Mapache → Mi cuenta → "
    "Conectar Telegram."
)
AYUDA = (
    "Aquí solo envío avisos. Para conectar este chat o cambiar tus intereses, "
    "entra a Mapache → Mi cuenta."
)


def _exigir_bot() -> str:
    if not (bot := nombre_bot()):
        raise HTTPException(status_code=404, detail="Telegram no está configurado.")
    return bot


@router.get("/api/telegram")
def ver_telegram(quien: Cuenta) -> dict[str, bool]:
    """Si la persona tiene un chat conectado."""
    _exigir_bot()
    with abrir_base() as conn:
        return {"conectado": chat_conectado(conn, quien.usuario_id)}


@router.post("/api/telegram")
def pedir_enlace(quien: Cuenta) -> dict[str, str]:
    """Enlace para abrir el bot; anula el anterior y vence en 15 minutos."""
    bot = _exigir_bot()
    codigo = secrets.token_urlsafe(32)
    vence = datetime.fromisoformat(ahora_iso()) + timedelta(minutes=MINUTOS_CODIGO)
    with abrir_base() as conn:
        guardar_codigo_telegram(conn, quien, codigo, vence.isoformat())
    return {"url": f"https://t.me/{bot}?start={codigo}"}


@router.delete("/api/telegram")
def desconectar(quien: Cuenta) -> dict[str, bool]:
    """Borra el chat de la persona: no recibe más avisos."""
    _exigir_bot()
    with abrir_base() as conn:
        desconectar_chat(conn, quien.usuario_id)
    return {"conectado": False}


def _responder(chat_id: str, texto: str) -> str:
    """Conecta el chat si el mensaje trae un código vigente; devuelve la respuesta."""
    orden, _, codigo = texto.strip().partition(" ")
    if orden != "/start" or not codigo:
        return AYUDA
    with abrir_base() as conn:
        if conectar_chat(conn, codigo.strip(), chat_id, ahora_iso()):
            return LISTO
        return YA_CONECTADO if chat_en_uso(conn, chat_id) else VENCIDO


@router.post(RUTA_WEBHOOK)
def recibir_mensaje(
    datos: Annotated[dict[str, Any], Body()],
    clave: Annotated[str, Header(alias="X-Telegram-Bot-Api-Secret-Token")] = "",
) -> dict[str, Any]:
    """Mensaje al bot. Solo Telegram conoce la clave; los grupos se ignoran."""
    _exigir_bot()
    esperada = os.environ["TELEGRAM_WEBHOOK_SECRET"].strip()
    if not secrets.compare_digest(clave.encode(), esperada.encode()):
        raise HTTPException(status_code=403, detail="No autorizado.")
    mensaje = datos.get("message") or {}
    chat = mensaje.get("chat") or {}
    texto = mensaje.get("text")
    if chat.get("type") != "private" or not isinstance(texto, str):
        return {}
    return {
        "method": "sendMessage",
        "chat_id": chat["id"],
        "text": _responder(str(chat["id"]), texto),
    }
