"""Tests para el script de sondeo de Compra Ágil (scripts/probe_compra_agil.py)."""

from __future__ import annotations

import io
from unittest.mock import MagicMock, patch

from scripts.probe_compra_agil import build_params, probe


def test_build_params_mapping() -> None:
    """Valida mapeo de argumentos de línea de comandos a query params de la API."""
    args = MagicMock(
        q="pagina web",
        desde="2026-10-01",
        hasta="2026-10-02",
        estado="publicada",
        region="13",
        orden="FechaPublicacion",
        tamano=50,
        pagina=1,
        detalle=None,
    )
    params = build_params(args)
    assert params["q"] == "pagina web"
    assert params["publicado_desde"] == "2026-10-01"
    assert params["publicado_hasta"] == "2026-10-02"
    assert params["estado"] == "publicada"
    assert params["region"] == "13"
    assert params["ordenar_por"] == "FechaPublicacion"
    assert params["tamano_pagina"] == 50
    assert params["numero_pagina"] == 1


def test_probe_listing_never_prints_ticket() -> None:
    """Verifica que el sondeo de listado use el header y nunca imprima el ticket."""
    fake_ticket = "SUPER_SECRET_TICKET_9999"
    args = MagicMock(
        q=None,
        desde=None,
        hasta=None,
        estado="publicada",
        region=None,
        orden=None,
        tamano=15,
        guardar=None,
        pagina=1,
        detalle=None,
    )

    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {
        "success": "OK",
        "payload": {
            "paginacion": {
                "total_paginas": 10,
                "numero_pagina": 1,
                "tamano_pagina": 15,
                "total_resultados": 150,
            },
            "items": [
                {
                    "codigo": "123-COT26",
                    "nombre": "Item de prueba",
                    "fechas": {
                        "fecha_publicacion": "2026-10-29 10:00",
                        "fecha_cierre": "2026-11-03 11:00",
                    },
                }
            ],
        },
    }

    out = io.StringIO()
    with (
        patch("requests.get", return_value=mock_resp) as mock_get,
        patch("sys.stdout", out),
    ):
        probe(args, ticket=fake_ticket)

    assert mock_get.call_count == 1
    called_headers = mock_get.call_args.kwargs["headers"]
    assert called_headers["ticket"] == fake_ticket

    output_text = out.getvalue()
    assert fake_ticket not in output_text
    assert "123-COT26" in output_text
    assert "total_resultados: 150" in output_text


def test_probe_detalle_never_prints_ticket() -> None:
    """Verifica que el sondeo de detalle use el endpoint y no imprima ticket."""
    fake_ticket = "SUPER_SECRET_TICKET_8888"
    args = MagicMock(
        detalle="2074-55-COT26",
        guardar=None,
    )

    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {
        "success": "OK",
        "payload": {
            "codigo": "2074-55-COT26",
            "descripcion": "Descripción detallada del requerimiento",
            "items": [{"id": 1, "nombre": "Producto 1"}],
        },
    }

    out = io.StringIO()
    with (
        patch("requests.get", return_value=mock_resp) as mock_get,
        patch("sys.stdout", out),
    ):
        probe(args, ticket=fake_ticket)

    assert mock_get.call_count == 1
    called_url = mock_get.call_args.args[0]
    assert called_url.endswith("/v2/compra-agil/2074-55-COT26")
    called_headers = mock_get.call_args.kwargs["headers"]
    assert called_headers["ticket"] == fake_ticket

    output_text = out.getvalue()
    assert fake_ticket not in output_text
    assert "2074-55-COT26" in output_text
    assert "descripcion" in output_text


def test_probe_timeout_configuration() -> None:
    """Valida timeout explícito y valores por defecto según presencia de query."""
    args_explicit = MagicMock(
        q=None,
        desde=None,
        hasta=None,
        estado="publicada",
        region=None,
        orden=None,
        tamano=15,
        pagina=1,
        detalle=None,
        timeout=45,
        guardar=None,
    )
    mock_resp = MagicMock(status_code=200)
    mock_resp.json.return_value = {"success": "OK", "payload": {}}

    with patch("requests.get", return_value=mock_resp) as mock_get:
        probe(args_explicit, ticket="dummy")
        assert mock_get.call_args.kwargs["timeout"] == 45

    # Con q sin timeout explícito -> 30 s
    args_q = MagicMock(
        q="software",
        desde=None,
        hasta=None,
        estado="publicada",
        region=None,
        orden=None,
        tamano=15,
        pagina=1,
        detalle=None,
        timeout=None,
        guardar=None,
    )
    with patch("requests.get", return_value=mock_resp) as mock_get:
        probe(args_q, ticket="dummy")
        assert mock_get.call_args.kwargs["timeout"] == 30

    # Sin q sin timeout explícito -> 15 s
    args_no_q = MagicMock(
        q=None,
        desde=None,
        hasta=None,
        estado="publicada",
        region=None,
        orden=None,
        tamano=15,
        pagina=1,
        detalle=None,
        timeout=None,
        guardar=None,
    )
    with patch("requests.get", return_value=mock_resp) as mock_get:
        probe(args_no_q, ticket="dummy")
        assert mock_get.call_args.kwargs["timeout"] == 15


def test_probe_guardar_json(tmp_path) -> None:
    """Verifica que --guardar escriba el JSON de la respuesta en la ruta dada."""
    import json

    out_file = tmp_path / "subdir" / "sample.json"
    args = MagicMock(
        q=None,
        desde=None,
        hasta=None,
        estado="publicada",
        region=None,
        orden=None,
        tamano=15,
        pagina=1,
        detalle=None,
        timeout=15,
        guardar=str(out_file),
    )
    sample_payload = {"success": "OK", "payload": {"items": [{"id": "test"}]}}
    mock_resp = MagicMock(status_code=200)
    mock_resp.json.return_value = sample_payload

    with patch("requests.get", return_value=mock_resp):
        probe(args, ticket="dummy")

    assert out_file.is_file()
    with out_file.open(encoding="utf-8") as f:
        data = json.load(f)
    assert data == sample_payload
