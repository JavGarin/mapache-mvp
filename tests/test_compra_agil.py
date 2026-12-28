"""Tests para el cliente Compra Ágil (T9c y T9d)."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
import requests

from mapache.compra_agil import (
    CompraAgilDetalle,
    CompraAgilError,
    FetchResult,
    fetch_detalle,
    fetch_publicadas,
    fetch_publicadas_desde,
    parse_compra_agil,
    parse_fecha_cierre,
)

FIXTURE_PATH = Path(__file__).parent / "fixtures" / "compra_agil_sample.json"
FIXTURE_DETALLE_PATH = (
    Path(__file__).parent / "fixtures" / "compra_agil_detalle_sample.json"
)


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
    # 2026-11-03 11:00 hora Chile (UTC-3) -> 14:00 UTC
    assert first.cierre == "2026-11-03T14:00:00+00:00"


def test_parse_fecha_cierre() -> None:
    """Verifica manejo de fechas válidas, vacías o malformadas."""
    # La API entrega hora de Chile (verificado contra la ficha pública: 12:00
    # en la API = "a las 12:00" en el portal). Se guarda en UTC.
    assert parse_fecha_cierre("2026-11-03 11:00") == "2026-11-03T14:00:00+00:00"
    assert parse_fecha_cierre("2026-12-14 12:00") == "2026-12-14T15:00:00+00:00"
    # Invierno (UTC-4)
    assert parse_fecha_cierre("2026-07-01 12:00") == "2026-07-01T16:00:00+00:00"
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
        items = fetch_publicadas(
            ticket="secreto-123", max_pages=2, sleep_fn=MagicMock()
        )
        assert len(items) == 2
        assert mock_get.call_count == 2

        # Revisar header en la primera llamada
        called_headers = mock_get.call_args_list[0].kwargs["headers"]
        assert called_headers["ticket"] == "secreto-123"
        assert called_headers["Accept"] == "application/json"


def _pagina(total_paginas: int) -> MagicMock:
    resp = MagicMock(status_code=200)
    resp.json.return_value = {
        "success": "OK",
        "payload": {"items": [], "paginacion": {"total_paginas": total_paginas}},
    }
    return resp


def test_fetch_publicadas_hasta_acota_y_ordena() -> None:
    with patch("requests.get", return_value=_pagina(1)) as mock_get:
        fetch_publicadas(ticket="t", hasta="2026-12-27T18:00:00")
        fetch_publicadas(ticket="t")
    con_hasta, sin_hasta = (c.kwargs["params"] for c in mock_get.call_args_list)
    assert con_hasta["publicado_hasta"] == "2026-12-27T18:00:00"
    assert con_hasta["ordenar_por"] == "FechaPublicacion"
    assert con_hasta["estado"] == "publicada"
    assert set(sin_hasta) == {"estado", "tamano_pagina", "numero_pagina"}


@pytest.mark.parametrize("total, avisa", [(3, True), (2, False)])
def test_fetch_publicadas_avisa_si_queda_truncada(
    total: int, avisa: bool, caplog: pytest.LogCaptureFixture
) -> None:
    with patch("requests.get", return_value=_pagina(total)):
        fetch_publicadas(ticket="t", max_pages=2, sleep_fn=MagicMock())
    assert ("truncad" in caplog.text.lower()) is avisa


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


def test_fetch_publicadas_desde_early_stop() -> None:
    """Se detiene al ver items con fecha_publicacion anterior a 'desde'."""
    page_data = {
        "success": "OK",
        "payload": {
            "items": [
                {
                    "codigo": "COT-NUEVA-1",
                    "nombre": "Cotización reciente 1",
                    "estado": {"codigo": "publicada"},
                    "fechas": {
                        "fecha_publicacion": "2026-11-04 12:00",
                        "fecha_cierre": "2026-11-06 12:00",
                    },
                },
                {
                    "codigo": "COT-NUEVA-2",
                    "nombre": "Cotización reciente 2",
                    "estado": {"codigo": "publicada"},
                    "fechas": {
                        "fecha_publicacion": "2026-11-04 11:30",
                        "fecha_cierre": "2026-11-06 12:00",
                    },
                },
                {
                    "codigo": "COT-VIEJA",
                    "nombre": "Cotización anterior al corte",
                    "estado": {"codigo": "publicada"},
                    "fechas": {
                        "fecha_publicacion": "2026-11-04 10:00",
                        "fecha_cierre": "2026-11-06 12:00",
                    },
                },
            ],
            "paginacion": {
                "total_paginas": 5,
                "numero_pagina": 1,
                "total_resultados": 5,
            },
        },
    }
    mock_resp = MagicMock(status_code=200)
    mock_resp.json.return_value = page_data

    with patch("requests.get", return_value=mock_resp) as mock_get:
        res = fetch_publicadas_desde(
            ticket="tk",
            desde="2026-11-04T11:00:00Z",
            max_pages=3,
        )

    assert isinstance(res, FetchResult)
    assert len(res.items) == 2
    assert [it.codigo for it in res.items] == ["COT-NUEVA-1", "COT-NUEVA-2"]
    assert res.paginas_leidas == 1
    assert res.truncated is False
    assert mock_get.call_count == 1


def test_fetch_publicadas_desde_truncated() -> None:
    """Marca truncated=True si llega a max_pages sin alcanzar 'desde'."""
    page_1 = {
        "success": "OK",
        "payload": {
            "items": [
                {
                    "codigo": "COT-1",
                    "nombre": "Item 1",
                    "estado": {"codigo": "publicada"},
                    "fechas": {
                        "fecha_publicacion": "2026-11-04 15:00",
                        "fecha_cierre": "2026-11-06 12:00",
                    },
                }
            ],
            "paginacion": {
                "total_paginas": 5,
                "numero_pagina": 1,
                "total_resultados": 5,
            },
        },
    }
    mock_resp = MagicMock(status_code=200)
    mock_resp.json.return_value = page_1

    with patch("requests.get", return_value=mock_resp):
        res = fetch_publicadas_desde(
            ticket="tk",
            desde="2026-11-04T10:00:00Z",
            max_pages=1,
        )

    assert len(res.items) == 1
    assert res.paginas_leidas == 1
    assert res.truncated is True


def test_fetch_publicadas_desde_sin_resultados() -> None:
    """Maneja respuesta vacía devolviendo lista vacía y truncated=False."""
    page_data = {
        "success": "OK",
        "payload": {
            "items": [],
            "paginacion": {
                "total_paginas": 0,
                "numero_pagina": 1,
                "total_resultados": 0,
            },
        },
    }
    mock_resp = MagicMock(status_code=200)
    mock_resp.json.return_value = page_data

    with patch("requests.get", return_value=mock_resp):
        res = fetch_publicadas_desde(
            ticket="tk",
            desde="2026-11-04T10:00:00Z",
            max_pages=5,
        )

    assert len(res.items) == 0
    assert res.truncated is False
    assert res.paginas_leidas == 1


def test_fetch_publicadas_desde_pause_injected() -> None:
    """Verifica que se llame a sleep_fn con 1 s entre páginas."""
    page_1 = {
        "success": "OK",
        "payload": {
            "items": [
                {
                    "codigo": "COT-1",
                    "nombre": "Item 1",
                    "estado": {"codigo": "publicada"},
                    "fechas": {
                        "fecha_publicacion": "2026-11-04 15:00",
                        "fecha_cierre": "2026-11-06 12:00",
                    },
                }
            ],
            "paginacion": {"total_paginas": 2, "numero_pagina": 1},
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
                    "fechas": {
                        "fecha_publicacion": "2026-11-04 09:00",
                        "fecha_cierre": "2026-11-06 12:00",
                    },
                }
            ],
            "paginacion": {"total_paginas": 2, "numero_pagina": 2},
        },
    }

    resp_1 = MagicMock(status_code=200)
    resp_1.json.return_value = page_1
    resp_2 = MagicMock(status_code=200)
    resp_2.json.return_value = page_2

    sleep_mock = MagicMock()
    with patch("requests.get", side_effect=[resp_1, resp_2]):
        res = fetch_publicadas_desde(
            ticket="tk",
            desde="2026-11-04T10:00:00Z",
            max_pages=2,
            sleep_fn=sleep_mock,
        )

    assert sleep_mock.call_count == 1
    assert sleep_mock.call_args.args[0] == 1.0
    assert len(res.items) == 1
    assert res.truncated is False


def test_fetch_publicadas_desde_retries_timeout() -> None:
    """Verifica reintentos en Timeout para fetch_publicadas_desde."""
    mock_ok = MagicMock(status_code=200)
    mock_ok.json.return_value = {
        "success": "OK",
        "payload": {
            "items": [],
            "paginacion": {"total_paginas": 1, "numero_pagina": 1},
        },
    }

    with (
        patch(
            "requests.get",
            side_effect=[requests.exceptions.Timeout(), mock_ok],
        ),
        patch("time.sleep"),
    ):
        res = fetch_publicadas_desde(
            ticket="tk",
            desde="2026-11-04T10:00:00Z",
            max_pages=1,
        )

    assert len(res.items) == 0


def test_fetch_publicadas_desde_never_logs_ticket(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Verifica que el ticket no aparezca en logs durante sincronización."""
    fake_ticket = "CONFIDENTIAL_TICKET_12345"
    mock_resp = MagicMock(status_code=200)
    mock_resp.json.return_value = {
        "success": "OK",
        "payload": {
            "items": [],
            "paginacion": {"total_paginas": 1, "numero_pagina": 1},
        },
    }

    with (
        caplog.at_level(logging.DEBUG),
        patch("requests.get", return_value=mock_resp),
    ):
        fetch_publicadas_desde(
            ticket=fake_ticket,
            desde="2026-11-04T10:00:00Z",
            max_pages=1,
        )

    for record in caplog.records:
        assert fake_ticket not in record.message


def test_fetch_detalle_synthetic() -> None:
    """Valida fetch_detalle y parser estricto de CompraAgilDetalle."""
    mock_resp = MagicMock(status_code=200)
    mock_resp.json.return_value = {
        "success": "OK",
        "payload": {
            "codigo": "2074-55-COT26",
            "descripcion": "Pendones institucionales para campaña",
            "productos_solicitados": [
                {"id": 1, "nombre": "Pendón Roller 80x200", "cantidad": 4}
            ],
        },
    }

    with patch("requests.get", return_value=mock_resp) as mock_get:
        detalle = fetch_detalle(ticket="secret-tk", codigo="2074-55-COT26")

    assert isinstance(detalle, CompraAgilDetalle)
    assert detalle.codigo == "2074-55-COT26"
    assert "Pendones" in detalle.descripcion
    assert len(detalle.productos) == 1
    assert detalle.productos[0]["nombre"] == "Pendón Roller 80x200"

    headers = mock_get.call_args.kwargs["headers"]
    assert headers["ticket"] == "secret-tk"
    assert "2074-55-COT26" in mock_get.call_args.args[0]


def test_fetch_detalle_invalid_schema() -> None:
    """Lanza CompraAgilError si la API de detalle responde con error o esquema."""
    mock_resp = MagicMock(status_code=200)
    mock_resp.json.return_value = {"success": "ERROR", "payload": None}

    with patch("requests.get", return_value=mock_resp):
        with pytest.raises(CompraAgilError, match="success inesperado"):
            fetch_detalle(ticket="secret-tk", codigo="2074-55-COT26")


def test_fetch_detalle_from_real_fixture() -> None:
    """Valida parseo de detalle contra el fixture real de detalle."""
    with FIXTURE_DETALLE_PATH.open(encoding="utf-8") as fh:
        raw_data = json.load(fh)

    mock_resp = MagicMock(status_code=200)
    mock_resp.json.return_value = raw_data

    with patch("requests.get", return_value=mock_resp):
        detalle = fetch_detalle(ticket="secret-tk", codigo="2074-55-COT26")

    assert detalle.codigo == "2074-55-COT26"
    assert "pendones institucionales" in detalle.descripcion.lower()
    assert len(detalle.productos) == 1
    assert detalle.productos[0]["nombre"] == "Publicidad en carteles"
    assert detalle.productos[0]["cantidad"] == 2
    assert detalle.estado == "cerrada"
    assert detalle.cierre == "2026-11-03T14:00:00+00:00"


def test_fetch_publicadas_429_persistente_espera_y_luego_explica_limite() -> None:
    """HTTP 429 en v2 es un límite de ráfaga: espera 60 s y reintenta (2 veces);
    si persiste, error explícito de límite."""
    resp = MagicMock()
    resp.status_code = 429
    with (
        patch("requests.get", return_value=resp) as mock_get,
        patch("time.sleep") as mock_sleep,
        pytest.raises(CompraAgilError, match="(?i)límite"),
    ):
        fetch_publicadas(ticket="t", max_pages=3, sleep_fn=MagicMock())
    assert mock_get.call_count == 3
    assert [c.args[0] for c in mock_sleep.call_args_list] == [60, 60]


def test_fetch_publicadas_429_transitorio_se_recupera() -> None:
    limitado = MagicMock(status_code=429)
    ok = MagicMock(status_code=200)
    ok.json.return_value = {
        "success": "OK",
        "payload": {"items": [], "paginacion": {"total_paginas": 1}},
    }
    with (
        patch("requests.get", side_effect=[limitado, ok]),
        patch("time.sleep"),
    ):
        assert fetch_publicadas(ticket="t", max_pages=1, sleep_fn=MagicMock()) == []


def test_fetch_publicadas_pausa_entre_paginas() -> None:
    """Pausa 1 s entre páginas (la API v2 limita ráfagas con HTTP 429)."""

    def page(n: int) -> MagicMock:
        resp = MagicMock()
        resp.status_code = 200
        resp.json.return_value = {
            "success": "OK",
            "payload": {
                "items": [],
                "paginacion": {"total_paginas": 3, "numero_pagina": n},
            },
        }
        return resp

    sleep_fn = MagicMock()
    with patch("requests.get", side_effect=[page(1), page(2), page(3)]):
        fetch_publicadas(ticket="t", max_pages=3, sleep_fn=sleep_fn)

    assert sleep_fn.call_args_list == [((1.0,),), ((1.0,),)]


def test_ficha_url_publica_por_codigo() -> None:
    from mapache.compra_agil import ficha_url

    assert (
        ficha_url("1180919-56-COT26")
        == "https://buscador.mercadopublico.cl/ficha?code=1180919-56-COT26"
    )
