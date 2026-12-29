"""Conecta el bot de Telegram con la web publicada (una vez, tras publicar).

Uso:
    python -m scripts.conectar_bot DIRECCION_DE_LA_WEB

Lee del ``.env`` ``TELEGRAM_TOKEN``, ``TELEGRAM_BOT_USERNAME`` y
``TELEGRAM_WEBHOOK_SECRET``. Si el bot ya está conectado a otro sitio, se detiene.
"""

from __future__ import annotations

import argparse
import os
import sys
from typing import Any

import requests

from mapache.config import ConfigError, load_dotenv
from mapache.mis_datos import nombre_bot
from mapache.telegram import RUTA_WEBHOOK


def _llamar(token: str, metodo: str, **datos: Any) -> Any:
    """Llama a la Bot API; el error nunca incluye el token."""
    url = f"https://api.telegram.org/bot{token}/{metodo}"
    try:
        cuerpo = requests.post(url, json=datos, timeout=10).json()
    except (requests.RequestException, ValueError):
        raise ConfigError(f"Telegram no respondió a {metodo}.") from None
    if not cuerpo.get("ok"):
        raise ConfigError(f"Telegram rechazó {metodo}: {cuerpo.get('description')}")
    return cuerpo["result"]


def conectar(web: str) -> str:
    """Registra el webhook y devuelve su dirección."""
    token = os.environ.get("TELEGRAM_TOKEN", "").strip()
    bot = nombre_bot()
    if not token or not bot:
        raise ConfigError(
            "Faltan TELEGRAM_TOKEN, TELEGRAM_BOT_USERNAME o TELEGRAM_WEBHOOK_SECRET."
        )
    if not web.startswith("https://"):
        raise ConfigError("La dirección de la web debe empezar con https://.")
    destino = web.rstrip("/") + RUTA_WEBHOOK
    real = _llamar(token, "getMe")["username"]
    if real.lower() != bot.lower():
        raise ConfigError(f"El token es de @{real}, no de @{bot}.")
    actual = _llamar(token, "getWebhookInfo")["url"]
    if actual not in ("", destino):
        raise ConfigError("El bot ya está conectado a otro sitio; no se cambió nada.")
    _llamar(
        token,
        "setWebhook",
        url=destino,
        secret_token=os.environ["TELEGRAM_WEBHOOK_SECRET"].strip(),
        allowed_updates=["message"],
    )
    return destino


def main(argv: list[str] | None = None) -> int:
    """Conecta el bot con la web indicada."""
    parser = argparse.ArgumentParser(description="Conecta el bot con la web")
    parser.add_argument("web", help="dirección publicada, con https://")
    args = parser.parse_args(argv)
    load_dotenv()
    try:
        print(f"Bot conectado a {conectar(args.web)}")
    except ConfigError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
