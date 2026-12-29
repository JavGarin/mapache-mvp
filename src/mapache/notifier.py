"""Notificadores para alertar sobre licitaciones encontradas.

Define la interfaz común `Notifier`, la implementación `TelegramNotifier`
para producción (con sanitización de credenciales) y `ConsoleNotifier`
para dry-run y pruebas locales.

Funciones de construcción de mensajes:

- ``format_message``: formatea un aviso: nombre, datos (si hay) y URL.
- ``build_messages_with_lics``: parte una lista de licitaciones en bloques de
  ≤ ``MAX_MSG_CHARS`` caracteres sin cortar una licitación a la mitad.  Cada
  bloque lleva un encabezado "Mapache: N <etiqueta> (i/total mensajes)". Sirve
  para licitaciones y Compras Ágiles (``Aviso``). Devuelve
  ``(texto, avisos)`` por mensaje para marcar en DB solo los enviados con éxito.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Protocol, runtime_checkable

import requests

logger = logging.getLogger(__name__)


class Aviso(Protocol):
    """Lo mínimo para avisar: licitación o Compra Ágil."""

    @property
    def nombre(self) -> str: ...

    @property
    def url(self) -> str: ...

    @property
    def datos(self) -> str: ...


DEFAULT_TELEGRAM_TIMEOUT = 10  # segundos
MAX_MSG_CHARS = 3800  # límite de caracteres por mensaje de Telegram (margen < 4096)
# Exigido por los términos de uso de la API al publicar datos sin modificar.
ATRIBUCION = "Fuente: Dirección ChileCompra"
_FOOTER = f"\n\n{ATRIBUCION}"


class NotifierError(Exception):
    """Error al enviar una notificación."""


class ChatBloqueado(NotifierError):
    """La persona bloqueó el bot o ya no existe: no sirve reintentar."""


def _error(codigo: object, texto: str) -> NotifierError:
    """Error según el código de Telegram: 403 es un chat que no admite mensajes."""
    return (ChatBloqueado if codigo == 403 else NotifierError)(texto)


@runtime_checkable
class Notifier(Protocol):
    """Interfaz común para el envío de notificaciones."""

    def send(self, text: str) -> None:
        """Envía el texto de la notificación."""
        ...


def format_message(licitacion: Aviso) -> str:
    """Formatea el aviso: nombre, línea de datos (si hay) y URL."""
    partes = (licitacion.nombre, licitacion.datos, licitacion.url)
    return "\n".join(p for p in partes if p)


def build_messages_with_lics[A: Aviso](
    licitaciones: list[A],
    max_chars: int = MAX_MSG_CHARS,
    etiqueta: str = "licitaciones nuevas",
) -> list[tuple[str, list[A]]]:
    """Parte una lista de licitaciones en bloques de ≤ ``max_chars`` caracteres.

    Nunca corta una licitación a la mitad. Cada bloque incluye un encabezado:
    "Mapache: N licitaciones nuevas (i/total mensajes)".  El total de mensajes
    se calcula en dos pasadas para poder incluirlo en el encabezado final.

    Args:
        licitaciones: Lista ordenada de licitaciones a enviar.
        max_chars: Límite de caracteres por mensaje (default: ``MAX_MSG_CHARS``).

    Returns:
        Lista de ``(texto_mensaje, licitaciones_del_mensaje)``.  Si
        ``licitaciones`` está vacía, devuelve una lista vacía.
    """
    if not licitaciones:
        return []

    total = len(licitaciones)
    # Encabezado de referencia para estimar tamaño (sobrestima ligeramente)
    _ref_header = f"Mapache: {total} {etiqueta} (99/99)\n\n"
    header_budget = len(_ref_header) + len(_FOOTER)

    # Primera pasada: agrupar licitaciones en bloques respetando max_chars
    blocks: list[list[A]] = []
    current: list[A] = []
    current_len = header_budget  # reserva para el encabezado

    for lic in licitaciones:
        entry = format_message(lic) + "\n\n"
        if current and current_len + len(entry) > max_chars:
            blocks.append(current)
            current = []
            current_len = header_budget
        current.append(lic)
        current_len += len(entry)

    if current:
        blocks.append(current)

    num_msgs = len(blocks)

    # Segunda pasada: construir textos con encabezado correcto
    result: list[tuple[str, list[A]]] = []
    for i, block in enumerate(blocks, 1):
        header = f"Mapache: {total} {etiqueta} ({i}/{num_msgs})\n\n"
        body = "\n\n".join(format_message(lic) for lic in block)
        result.append((header + body + _FOOTER, block))

    return result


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

            raise _error(response.status_code, error_detail)

        try:
            data = response.json()
            if isinstance(data, dict) and not data.get("ok", False):
                err_code = data.get("error_code", "desconocido")
                desc = data.get("description", "Error sin descripción")
                raise _error(err_code, f"Telegram API error {err_code}: {desc}")
        except ValueError as exc:
            raise NotifierError("Respuesta de Telegram no es JSON válido") from exc

        logger.info("Notificación enviada con éxito a Telegram")
