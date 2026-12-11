"""Tests de T5 Notifier — sin red, con mocks."""

from unittest.mock import MagicMock, patch

import pytest
import requests

from mapache.client import Licitacion
from mapache.notifier import (
    ConsoleNotifier,
    Notifier,
    NotifierError,
    TelegramNotifier,
    format_message,
)


def test_notifier_protocol_is_runtime_checkable() -> None:
    """Verifica que ConsoleNotifier y TelegramNotifier satisfacen Notifier."""
    console = ConsoleNotifier()
    telegram = TelegramNotifier(token="secret-token", chat_id="123456")

    assert isinstance(console, Notifier)
    assert isinstance(telegram, Notifier)


def test_console_notifier_custom_sink() -> None:
    """ConsoleNotifier invoca el sink personalizado con el texto."""
    captured: list[str] = []
    notifier = ConsoleNotifier(sink=captured.append)

    notifier.send("Hola mundo")

    assert captured == ["Hola mundo"]


def test_console_notifier_default_sink_prints(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """ConsoleNotifier usa print por defecto cuando no se provee sink."""
    notifier = ConsoleNotifier()

    notifier.send("Mensaje en stdout")

    captured = capsys.readouterr()
    assert "Mensaje en stdout" in captured.out


def test_format_message_from_licitacion() -> None:
    """El mensaje generado cumple el formato {Nombre}\\n{URL} de la spec."""
    lic = Licitacion(
        codigo_externo="123-45-LP26",
        nombre="DESARROLLO DE PLATAFORMA WEB",
        codigo_estado=5,
        fecha_cierre="2026-10-25T15:00:00",
    )
    expected = (
        "DESARROLLO DE PLATAFORMA WEB\n"
        "https://www.mercadopublico.cl/Procurement/Modules/RFB/"
        "DetailsAcquisition.aspx?idlicitacion=123-45-LP26"
    )
    assert format_message(lic) == expected


def test_telegram_notifier_success() -> None:
    """TelegramNotifier hace POST a la URL de Telegram con el payload esperado."""
    mock_response = MagicMock(spec=requests.Response)
    mock_response.status_code = 200
    mock_response.json.return_value = {"ok": True, "result": {"message_id": 999}}

    with patch("requests.post", return_value=mock_response) as mock_post:
        notifier = TelegramNotifier(
            token="fake-token-123", chat_id="chat-987", timeout=7
        )
        notifier.send("Mensaje de prueba")

        mock_post.assert_called_once_with(
            "https://api.telegram.org/botfake-token-123/sendMessage",
            json={
                "chat_id": "chat-987",
                "text": "Mensaje de prueba",
                "disable_web_page_preview": False,
            },
            timeout=7,
        )


def test_telegram_notifier_api_error_response() -> None:
    """Telegram retorna 200 pero ok=false lanza NotifierError."""
    mock_response = MagicMock(spec=requests.Response)
    mock_response.status_code = 200
    mock_response.json.return_value = {
        "ok": False,
        "error_code": 403,
        "description": "Forbidden: bot was blocked by the user",
    }

    with patch("requests.post", return_value=mock_response):
        notifier = TelegramNotifier(token="fake-token-123", chat_id="chat-987")
        with pytest.raises(NotifierError, match="Telegram API error 403"):
            notifier.send("Test message")


def test_telegram_notifier_http_error() -> None:
    """Telegram retorna status 400/500 lanza NotifierError."""
    mock_response = MagicMock(spec=requests.Response)
    mock_response.status_code = 500
    mock_response.text = "Internal Server Error"
    mock_response.json.side_effect = ValueError("Not JSON")

    with patch("requests.post", return_value=mock_response):
        notifier = TelegramNotifier(token="fake-token-123", chat_id="chat-987")
        with pytest.raises(NotifierError, match="HTTP 500"):
            notifier.send("Test message")


def test_telegram_notifier_network_timeout() -> None:
    """Excepción de requests (timeout) lanza NotifierError."""
    with patch("requests.post", side_effect=requests.Timeout("Connection timed out")):
        notifier = TelegramNotifier(token="fake-token-123", chat_id="chat-987")
        with pytest.raises(NotifierError, match="Error al comunicar con Telegram"):
            notifier.send("Test message")


def test_telegram_notifier_sanitizes_token_in_error() -> None:
    """El token jamás debe aparecer en el mensaje del NotifierError."""
    secret_token = "SUPER_SECRET_TOKEN_XYZ_987"
    raw_error_message = (
        f"Failed to connect to https://api.telegram.org/bot{secret_token}/sendMessage"
    )

    with patch(
        "requests.post", side_effect=requests.ConnectionError(raw_error_message)
    ):
        notifier = TelegramNotifier(token=secret_token, chat_id="chat-987")
        with pytest.raises(NotifierError) as exc_info:
            notifier.send("Test message")

        assert secret_token not in str(exc_info.value)
        assert "<redacted>" in str(exc_info.value)


def test_mensajes_incluyen_atribucion_chilecompra() -> None:
    """Cada mensaje cita la fuente (términos de uso API ChileCompra)."""
    from mapache.notifier import (
        ATRIBUCION,
        MAX_MSG_CHARS,
        build_messages_with_lics,
    )

    lics = [
        Licitacion(
            codigo_externo=f"{i:04d}-1-LE26",
            nombre="Desarrollo de software " + "x" * 150,
            codigo_estado=5,
            fecha_cierre="2026-12-30T15:00:00",
        )
        for i in range(60)
    ]
    bloques = build_messages_with_lics(lics, max_chars=MAX_MSG_CHARS)

    assert ATRIBUCION == "Fuente: Dirección ChileCompra"
    assert len(bloques) > 1
    for texto, _ in bloques:
        assert texto.endswith(ATRIBUCION)
        assert len(texto) <= MAX_MSG_CHARS
