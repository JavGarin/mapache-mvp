"""Tests para el cliente Compra Ágil (T9c y T9d)."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
import requests

from mapache.compra_agil import (
    CompraAgilError,
    fetch_publicadas,
    parse_compra_agil,
    parse_fecha_cierre,
)

FIXTURE_PATH = Path(__file__).parent / "fixtures" / "compra_agil_sample.json"


def test_parse_compra_agil_from_fixture() -> None:
    """Parsea fixture real compra_agil_sample.json y valida campos extraídos."""
    with FIXTURE_PATH.open(encoding="utf-8") as fh:
        raw_data = json.load(fh)

    items = parse_compra_agil(raw_data)
    assert len(items) == 15

    # Primer item: "2074-55-COT26"
    first = items[0]
    assert first.codigo == "2074-55-COT26"
    assert "PENDONES" in first.nombre
    assert first.estado == "publicada"
    # 2026-11-03 11:00 UTC -> 2026-11-03T11:00:00+00:00
    assert first.cierre == "2026-11-03T11:00:00+00:00"


def test_parse_fecha_cierre() -> None:
    """Verifica manejo de fechas válidas, vacías o malformadas."""
    assert parse_fecha_cierre("2026-11-03 11:00") == "2026-11-03T11:00:00+00:00"
    assert parse_fecha_cierre("") == ""
    assert parse_fecha_cierre(None) == ""
    assert parse_fecha_cierre("fecha-invalida") == ""


def test_parse_compra_agil_strict_validation() -> None:
    """Lanza CompraAgilError si la estructura no cumple la especificación."""
    with pytest.raises(CompraAgilError, match="no es un dict"):
        parse_compra_agil(["no", "dict"])

    with pytest.raises(CompraAgilError, match="success inesperado"):
        parse_compra_agil({"success": "ERROR", "payload": {}})

    with pytest.raises(CompraAgilError, match="'payload' ausente"):
        parse_compra_agil({"success": "OK"})

    with pytest.raises(CompraAgilError, match="'payload.items' ausente"):
        parse_compra_agil({"success": "OK", "payload": {"items": "no-lista"}})


def test_fetch_publicadas_pagination_and_headers() -> None:
    """Verifica envío de header ticket y paginación respetando max_pages."""
    page_1 = {
        "success": "OK",
        "payload": {
            "items": [
                {
                    "codigo": "COT-1",
                    "nombre": "Item 1",
                    "estado": {"codigo": "publicada"},
                    "fechas": {"fecha_cierre": "2026-11-01 10:00"},
                }
            ],
            "paginacion": {"total_paginas": 3, "numero_pagina": 1},
        },
    }
    page_2 = {
        "success": "OK",
        "payload": {
            "items": [
                {
                    "codigo": "COT-2",
                    "nombre": "Item 2",
                    "estado": {"codigo": "publicada"},
                    "fechas": {"fecha_cierre": "2026-11-02 10:00"},
                }
            ],
            "paginacion": {"total_paginas": 3, "numero_pagina": 2},
        },
    }

    mock_resp_1 = MagicMock()
    mock_resp_1.status_code = 200
    mock_resp_1.json.return_value = page_1

    mock_resp_2 = MagicMock()
    mock_resp_2.status_code = 200
    mock_resp_2.json.return_value = page_2

    with patch("requests.get", side_effect=[mock_resp_1, mock_resp_2]) as mock_get:
        # max_pages=2 para limitar a 2 páginas aunque total_paginas=3
        items = fetch_publicadas(ticket="secreto-123", max_pages=2)
        assert len(items) == 2
        assert mock_get.call_count == 2

        # Revisar header en la primera llamada
        called_headers = mock_get.call_args_list[0].kwargs["headers"]
        assert called_headers["ticket"] == "secreto-123"
        assert called_headers["Accept"] == "application/json"


def test_fetch_publicadas_retries_on_5xx_and_timeout() -> None:
    """Reintenta ante 500 o Timeout y lanza CompraAgilError si persisten."""
    mock_500 = MagicMock()
    mock_500.status_code = 500

    with (
        patch(
            "requests.get",
            side_effect=[mock_500, requests.exceptions.Timeout(), mock_500],
        ),
        patch("time.sleep") as mock_sleep,
        pytest.raises(CompraAgilError, match="API no respondió tras"),
    ):
        fetch_publicadas(ticket="ticket", max_pages=1)
        assert mock_sleep.call_count == 2


def test_fetch_publicadas_never_logs_ticket(caplog: pytest.LogCaptureFixture) -> None:
    """Verifica que el ticket secreto nunca aparezca en logs."""
    fake_ticket = "SUPER_SECRET_TICKET_98765"
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {
        "success": "OK",
        "payload": {
            "items": [],
            "paginacion": {"total_paginas": 1, "numero_pagina": 1},
        },
    }

    with caplog.at_level(logging.DEBUG), patch("requests.get", return_value=mock_resp):
        fetch_publicadas(ticket=fake_ticket, max_pages=1)

    for record in caplog.records:
        assert fake_ticket not in record.message
