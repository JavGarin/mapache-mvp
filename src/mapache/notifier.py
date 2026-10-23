"""Notificadores para alertar sobre licitaciones encontradas.

Define la interfaz común `Notifier`, la implementación `TelegramNotifier`
para producción (con sanitización de credenciales) y `ConsoleNotifier`
para dry-run y pruebas locales.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Protocol, runtime_checkable

import requests

from mapache.client import Licitacion

logger = logging.getLogger(__name__)

DEFAULT_TELEGRAM_TIMEOUT = 10  # segundos


class NotifierError(Exception):
    """Error al enviar una notificación."""


@runtime_checkable
class Notifier(Protocol):
    """Interfaz común para el envío de notificaciones."""

    def send(self, text: str) -> None:
        """Envía el texto de la notificación."""
        ...


def format_message(licitacion: Licitacion) -> str:
    """Formatea la licitación según la especificación: {Nombre}\\n{URL}."""
    return f"{licitacion.nombre}\n{licitacion.url}"


class ConsoleNotifier:
    """Notificador para la consola / dry-run."""

    def __init__(self, sink: Callable[[str], None] = print) -> None:
        """Inicializa el notificador con un destino de impresión (por defecto print)."""
        self._sink = sink

    def send(self, text: str) -> None:
        """Envía el texto al sumidero configurado."""
        self._sink(text)


class TelegramNotifier:
    """Notificador vía Telegram Bot API."""

    def __init__(
        self, token: str, chat_id: str, timeout: int = DEFAULT_TELEGRAM_TIMEOUT
    ) -> None:
        """Inicializa el notificador de Telegram.

        Args:
            token: Token secreto del bot de Telegram.
            chat_id: ID del chat o canal receptor.
            timeout: Tiempo máximo de espera en segundos para la solicitud HTTP.
        """
        self._token = token
        self._chat_id = chat_id
        self._timeout = timeout

    def _sanitize(self, message: str) -> str:
        """Oculta el token si aparece en cadenas de error o trazas."""
        if self._token and self._token in message:
            return message.replace(self._token, "<redacted>")
        return message

    def send(self, text: str) -> None:
        """Envía un mensaje de texto plano a Telegram.

        Args:
            text: Contenido del mensaje a enviar.

        Raises:
            NotifierError: Si la llamada a Telegram falla o devuelve error.
        """
        url = f"https://api.telegram.org/bot{self._token}/sendMessage"
        payload = {
            "chat_id": self._chat_id,
            "text": text,
            "disable_web_page_preview": False,
        }

        try:
            response = requests.post(url, json=payload, timeout=self._timeout)
        except requests.RequestException as exc:
            sanitized_exc = self._sanitize(str(exc))
            raise NotifierError(
                f"Error al comunicar con Telegram: {sanitized_exc}"
            ) from None

        if response.status_code != 200:
            error_detail = ""
            try:
                data = response.json()
                if isinstance(data, dict):
                    err_code = data.get("error_code", response.status_code)
                    desc = data.get("description", "")
                    error_detail = f"Telegram API error {err_code}: {desc}".strip()
            except Exception:
                pass

            if not error_detail:
                sanitized_text = self._sanitize(response.text)
                error_detail = (
                    f"Telegram HTTP {response.status_code}: {sanitized_text}".strip()
                )

            raise NotifierError(error_detail)

        try:
            data = response.json()
            if isinstance(data, dict) and not data.get("ok", False):
                err_code = data.get("error_code", "desconocido")
                desc = data.get("description", "Error sin descripción")
                raise NotifierError(f"Telegram API error {err_code}: {desc}")
        except ValueError as exc:
            raise NotifierError("Respuesta de Telegram no es JSON válido") from exc

        logger.info("Notificación enviada con éxito a Telegram")
