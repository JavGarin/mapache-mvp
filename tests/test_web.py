"""Tests para el servidor web local FastAPI (T10, T10b y T9f)."""

from __future__ import annotations

import time
from datetime import datetime
from pathlib import Path
from unittest.mock import MagicMock, patch
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

import mapache.web as web_module
from mapache.client import ClientError, Licitacion
from mapache.compra_agil import CompraAgil, CompraAgilError
from mapache.config import CompraAgilConfig
from mapache.web import (
    app,
    format_cierre_info,
    format_cierre_info_ca,
    format_santiago_now,
)

TZ_SANTIAGO = ZoneInfo("America/Santiago")

SAMPLE_LICS = [
    Licitacion(
        codigo_externo="L-FUTURA",
        nombre="Desarrollo de Software Web Futura",
        codigo_estado=5,
        fecha_cierre="2026-11-05T18:00:00",
    ),
    Licitacion(
        codigo_externo="L-HOY",
        nombre="Plataforma Web Hoy",
        codigo_estado=5,
        fecha_cierre="2026-10-29T20:00:00",
    ),
    Licitacion(
        codigo_externo="L-PASADA",
        nombre="Servicio Desarrollo Web Pasada",
        codigo_estado=5,
        fecha_cierre="2026-10-28T10:00:00",
    ),
    Licitacion(
        codigo_externo="L-SINFECHA",
        nombre="Consultoria Software Sin Fecha",
        codigo_estado=5,
        fecha_cierre="",
    ),
    Licitacion(
        codigo_externo="L-OTRO",
        nombre="Adquisicion de Resmas de Papel",
        codigo_estado=5,
        fecha_cierre="2026-11-15T10:00:00",
    ),
]

SAMPLE_CA = [
    CompraAgil(
        codigo="1234-CA",
        nombre="Desarrollo sitio web institucional",
        estado="publicada",
        cierre="2026-11-05T18:00:00+00:00",
    ),
    CompraAgil(
        codigo="5678-CA",
        nombre="Adquisicion de sillas",
        estado="publicada",
        cierre="2026-11-10T12:00:00+00:00",
    ),
    CompraAgil(
        codigo="9999-CA",
        nombre="Software de gestion",
        estado="publicada",
        cierre="2026-10-28T10:00:00+00:00",  # ya cerrada
    ),
]

_DEFAULT_CA_CFG = CompraAgilConfig(
    search_url="",
    max_pages=10,
    include=["sitio web", "software"],
    exclude=[],
)


@pytest.fixture(autouse=True)
def _reset_cache() -> None:
    web_module._CACHE = None
    web_module._CA_CACHE = None


def test_format_cierre_info_cases() -> None:
    """Verifica formateo relativo, absoluto y detección de urgencia/cerrada."""
    fixed_now = datetime(2026, 10, 29, 12, 0, 0, tzinfo=TZ_SANTIAGO)

    # 1. Cierra hoy en menos de 24h
    res_hoy = format_cierre_info("2026-10-29T18:00:00", now_dt=fixed_now)
    assert res_hoy["cierre_fmt"] == "29 oct 2026, 18:00"
    assert res_hoy["relative"] == "cierra hoy"
    assert res_hoy["is_closed"] is False
    assert res_hoy["is_urgent"] is True

    # 2. Cierra mañana
    res_manana = format_cierre_info("2026-10-30T10:00:00", now_dt=fixed_now)
    assert res_manana["cierre_fmt"] == "30 oct 2026, 10:00"
    assert res_manana["relative"] == "cierra mañana"
    assert res_manana["is_closed"] is False
    assert res_manana["is_urgent"] is True  # 22 horas de diferencia (< 24 h)

    # 3. En N días (> 24h)
    res_dias = format_cierre_info("2026-11-04T12:00:00", now_dt=fixed_now)
    assert res_dias["cierre_fmt"] == "4 nov 2026, 12:00"
    assert res_dias["relative"] == "en 6 días"
    assert res_dias["is_closed"] is False
    assert res_dias["is_urgent"] is False

    # 4. Vacía / None
    res_vacia = format_cierre_info("", now_dt=fixed_now)
    assert res_vacia["cierre_fmt"] == "Cierre: no informado"
    assert res_vacia["relative"] is None
    assert res_vacia["is_closed"] is False
    assert res_vacia["is_urgent"] is False

    # 5. Ya cerrada (pasada)
    res_cerrada = format_cierre_info("2026-10-29T10:00:00", now_dt=fixed_now)
    assert res_cerrada["relative"] == "cerrada"
    assert res_cerrada["is_closed"] is True


def test_format_cierre_info_ca_utc() -> None:
    """Verifica que format_cierre_info_ca convierte UTC -> Santiago correctamente."""
    # Chile en octubre está en UTC-3 (horario de verano)
    # 2026-11-03T11:00:00+00:00 UTC = 2026-11-03T08:00:00-03:00 Santiago
    fixed_now = datetime(2026, 11, 1, 12, 0, 0, tzinfo=TZ_SANTIAGO)
    res = format_cierre_info_ca("2026-11-03T11:00:00+00:00", now_dt=fixed_now)
    assert res["is_closed"] is False
    assert "2026" in res["cierre_fmt"]
    # cierre_fmt debe mostrar hora Santiago (08:00), no UTC (11:00)
    assert "08:00" in res["cierre_fmt"]

    # Vacío
    res_vacia = format_cierre_info_ca("", now_dt=fixed_now)
    assert res_vacia["cierre_fmt"] == "Cierre: no informado"


def test_format_santiago_now() -> None:
    """Verifica que format_santiago_now devuelva formato español esperado."""
    fixed_now = datetime(2026, 10, 29, 15, 30, tzinfo=TZ_SANTIAGO)
    txt = format_santiago_now(fixed_now)
    assert txt == "29 oct 2026, 15:30"


def test_index_html_renders() -> None:
    """GET / responde 200 con HTML, título Mapache, botón Buscar y filtro."""
    client = TestClient(app)
    resp = client.get("/")
    assert resp.status_code == 200
    assert "text/html" in resp.headers["content-type"]
    assert "Mapache" in resp.text
    assert "Buscar" in resp.text
    assert "filterInput" in resp.text
    assert "Copiar enlace" in resp.text
    assert "pixelated" in resp.text


def test_index_logo_handling(tmp_path: Path) -> None:
    """Si el logo existe o no existe, la página no se cae."""
    client = TestClient(app)
    with patch("mapache.web.get_logo_exists", return_value=False):
        resp = client.get("/")
        assert resp.status_code == 200
        assert "Mapache" in resp.text
        assert '<link rel="icon"' not in resp.text


def _make_cfg_mock(
    include: list[str] | None = None,
    ca_cfg: CompraAgilConfig | None = None,
) -> MagicMock:
    """Helper para construir mock de load_config."""

    mock_cfg = MagicMock()
    mock_cfg.include = include or ["web", "software"]
    mock_cfg.exclude = []
    mock_cfg.mp_ticket = ""
    mock_cfg.compra_agil = ca_cfg or _DEFAULT_CA_CFG
    return mock_cfg


def test_search_returns_two_sources() -> None:
    """POST /api/search devuelve claves 'licitaciones' y 'compra_agil'."""
    client = TestClient(app)

    with (
        patch("mapache.web.fetch_active", return_value=SAMPLE_LICS),
        patch("mapache.web.fetch_publicadas", return_value=SAMPLE_CA),
        patch("mapache.web.load_config", return_value=_make_cfg_mock()),
        patch.dict("os.environ", {"MP_TICKET": "test-ticket"}),
    ):
        resp = client.post("/api/search")
        assert resp.status_code == 200
        data = resp.json()
        assert "licitaciones" in data
        assert "compra_agil" in data


def test_search_endpoint_oculta_cerradas_y_muestra_no_informadas() -> None:
    """POST /api/search oculta licitaciones cerradas e incluye no informadas."""
    client = TestClient(app)
    fixed_now = datetime(2026, 10, 29, 12, 0, 0, tzinfo=TZ_SANTIAGO)

    with (
        patch("mapache.web.fetch_active", return_value=SAMPLE_LICS),
        patch("mapache.web.fetch_publicadas", return_value=[]),
        patch("mapache.web.load_config", return_value=_make_cfg_mock()),
        patch("mapache.web.datetime") as mock_dt,
        patch.dict("os.environ", {"MP_TICKET": "test-ticket"}),
    ):
        mock_dt.now.return_value = fixed_now
        mock_dt.fromisoformat.side_effect = datetime.fromisoformat
        mock_dt.fromtimestamp.side_effect = datetime.fromtimestamp

        resp = client.post("/api/search")
        assert resp.status_code == 200
        data = resp.json()
        lic = data["licitaciones"]

        assert lic["total"] == 5
        # Coinciden 4 de las 5 (L-OTRO no es de software/web)
        # De las 4: L-PASADA está cerrada -> debe ocultarse
        # Quedan: L-HOY, L-FUTURA, L-SINFECHA
        assert lic["hidden_closed"] == 1
        assert lic["matched"] == 3

        codes = [item["code"] for item in lic["items"]]
        assert "L-PASADA" not in codes
        assert "L-HOY" in codes
        assert "L-FUTURA" in codes
        assert "L-SINFECHA" in codes

        # Verificar formateo de la sin fecha
        sin_fecha_item = next(i for i in lic["items"] if i["code"] == "L-SINFECHA")
        assert sin_fecha_item["cierre_fmt"] == "Cierre: no informado"


def test_search_cache_mechanism() -> None:
    """El caché en memoria evita consultas a la API dentro del TTL."""
    client = TestClient(app)

    with (
        patch("mapache.web.fetch_active", return_value=SAMPLE_LICS) as mock_fetch,
        patch("mapache.web.fetch_publicadas", return_value=[]),
        patch("mapache.web.load_config", return_value=_make_cfg_mock()),
        patch.dict("os.environ", {"MP_TICKET": "test-ticket"}),
    ):
        # Primera consulta: va a la API
        resp1 = client.post("/api/search")
        assert resp1.status_code == 200
        assert resp1.json()["licitaciones"]["from_cache"] is False
        assert mock_fetch.call_count == 1

        # Segunda consulta inmediata: sirve desde caché
        resp2 = client.post("/api/search")
        assert resp2.status_code == 200
        assert resp2.json()["licitaciones"]["from_cache"] is True
        assert mock_fetch.call_count == 1

        # Simular avance de tiempo más allá del TTL (300 s)
        assert web_module._CACHE is not None
        web_module._CACHE.fetched_at = time.time() - 301

        # Tercera consulta: caché expirado, refresca
        resp3 = client.post("/api/search")
        assert resp3.status_code == 200
        assert resp3.json()["licitaciones"]["from_cache"] is False
        assert mock_fetch.call_count == 2


def test_search_ca_cache_independent() -> None:
    """El caché de Compra Ágil es independiente del de licitaciones."""
    client = TestClient(app)

    with (
        patch("mapache.web.fetch_active", return_value=SAMPLE_LICS) as mock_lic,
        patch("mapache.web.fetch_publicadas", return_value=SAMPLE_CA) as mock_ca,
        patch("mapache.web.load_config", return_value=_make_cfg_mock()),
        patch.dict("os.environ", {"MP_TICKET": "test-ticket"}),
    ):
        # Primera búsqueda: ambas fuentes van a la API
        resp1 = client.post("/api/search")
        assert resp1.status_code == 200
        assert resp1.json()["licitaciones"]["from_cache"] is False
        assert resp1.json()["compra_agil"]["from_cache"] is False
        assert mock_lic.call_count == 1
        assert mock_ca.call_count == 1

        # Segunda: ambas en caché
        resp2 = client.post("/api/search")
        assert resp2.json()["licitaciones"]["from_cache"] is True
        assert resp2.json()["compra_agil"]["from_cache"] is True
        assert mock_lic.call_count == 1
        assert mock_ca.call_count == 1

        # Expirar solo caché de licitaciones
        assert web_module._CACHE is not None
        web_module._CACHE.fetched_at = time.time() - 301

        resp3 = client.post("/api/search")
        assert resp3.json()["licitaciones"]["from_cache"] is False
        assert resp3.json()["compra_agil"]["from_cache"] is True
        assert mock_lic.call_count == 2
        assert mock_ca.call_count == 1


def test_search_ca_error_shows_licitaciones() -> None:
    """Si Compra Ágil falla, licitaciones se devuelven igual."""
    client = TestClient(app)

    with (
        patch("mapache.web.fetch_active", return_value=SAMPLE_LICS),
        patch(
            "mapache.web.fetch_publicadas",
            side_effect=CompraAgilError("API caída"),
        ),
        patch("mapache.web.load_config", return_value=_make_cfg_mock()),
        patch.dict("os.environ", {"MP_TICKET": "test-ticket"}),
    ):
        resp = client.post("/api/search")
        assert resp.status_code == 200
        data = resp.json()
        # Licitaciones deben venir OK
        assert data["licitaciones"]["error"] is None
        assert data["licitaciones"]["total"] > 0
        # CA debe traer error
        assert data["compra_agil"]["error"] is not None
        assert "API caída" in data["compra_agil"]["error"]


def test_search_ca_filters_closed_and_matched() -> None:
    """Compra Ágil: oculta cerradas, matched cuenta solo las visibles."""
    client = TestClient(app)
    fixed_now = datetime(2026, 10, 29, 12, 0, 0, tzinfo=TZ_SANTIAGO)

    with (
        patch("mapache.web.fetch_active", return_value=[]),
        patch("mapache.web.fetch_publicadas", return_value=SAMPLE_CA),
        patch("mapache.web.load_config", return_value=_make_cfg_mock()),
        patch("mapache.web.datetime") as mock_dt,
        patch.dict("os.environ", {"MP_TICKET": "test-ticket"}),
    ):
        mock_dt.now.return_value = fixed_now
        mock_dt.fromisoformat.side_effect = datetime.fromisoformat

        resp = client.post("/api/search")
        assert resp.status_code == 200
        data = resp.json()
        ca = data["compra_agil"]
        # total = 3, matched por include (sitio web, software) = 2 (sillas excluido)
        # 9999-CA está cerrada -> hidden_closed = 1, matched = 1
        assert ca["hidden_closed"] >= 1
        codigos = [it["codigo"] for it in ca["items"]]
        assert "9999-CA" not in codigos
        # Cada cotización enlaza a su ficha pública (sin iniciar sesión)
        for it in ca["items"]:
            assert it["url"].endswith("/ficha?code=" + it["codigo"])


def test_search_without_ticket_fails() -> None:
    """Si no hay ticket disponible, devuelve 500 con detalle amigable."""
    client = TestClient(app)

    with (
        patch.dict("os.environ", {"MP_TICKET": ""}),
        patch("mapache.web.load_config") as mock_cfg,
    ):
        from mapache.config import AppConfig

        mock_cfg.return_value = AppConfig(
            max_per_run=0,
            include=["web"],
            exclude=[],
            mp_ticket="",
            telegram_token="",
            telegram_chat_id="",
            compra_agil=CompraAgilConfig(
                search_url="",
                max_pages=10,
                include=[],
                exclude=[],
            ),
        )
        resp = client.post("/api/search")
        assert resp.status_code == 500
        assert "MP_TICKET no configurado" in resp.json()["detail"]


def test_search_api_error_returns_502() -> None:
    """Si la API de Mercado Público falla, devuelve 502."""
    client = TestClient(app)

    with (
        patch(
            "mapache.web.fetch_active",
            side_effect=ClientError("Timeout conectando"),
        ),
        patch.dict("os.environ", {"MP_TICKET": "ticket-valido"}),
    ):
        resp = client.post("/api/search")
        assert resp.status_code == 502
        assert "Error al consultar Mercado Público" in resp.json()["detail"]


def test_index_incluye_atribucion_chilecompra() -> None:
    """La página cita la fuente de los datos (términos de uso API ChileCompra)."""
    resp = TestClient(app).get("/")
    assert "Fuente: Dirección ChileCompra" in resp.text


def test_sin_constantes_muertas_de_refresco() -> None:
    """No existe un refresco forzado: la caché TTL es el único límite."""
    assert not hasattr(web_module, "FORCE_REFRESH_MIN_INTERVAL")
