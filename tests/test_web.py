"""Tests para el servidor web local FastAPI (T10, T10b y T9f)."""

from __future__ import annotations

import re
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock, patch
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

import mapache.web as web_module
from mapache.client import Licitacion
from mapache.compra_agil import CompraAgil
from mapache.config import CompraAgilConfig, ConfigError, Perfil, load_config
from mapache.store import (
    listar_abiertos,
    open_db,
    upsert_compras_agiles,
    upsert_licitaciones,
)
from mapache.web import (
    app,
    format_cierre_info,
    format_santiago_now,
    proxima_revision,
)

TZ_SANTIAGO = ZoneInfo("America/Santiago")
AHORA = datetime(2026, 10, 29, 12, 0, 0, tzinfo=TZ_SANTIAGO)
SYNC = "2026-10-29T11:00:00+00:00"  # 08:00 en Santiago


def _lic(code: str, nombre: str, cierre: str) -> Licitacion:
    return Licitacion(
        codigo_externo=code, nombre=nombre, codigo_estado=5, fecha_cierre=cierre
    )


SAMPLE_LICS = [
    _lic("L-FUTURA", "Desarrollo de Software Web Futura", "2026-11-05T18:00:00"),
    _lic("L-HOY", "Plataforma Web Hoy", "2026-10-29T20:00:00"),
    _lic("L-PASADA", "Servicio Desarrollo Web Pasada", "2026-10-28T10:00:00"),
    _lic("L-SINFECHA", "Consultoria Software Sin Fecha", ""),
    _lic("L-OTRO", "Adquisicion de Resmas de Papel", "2026-11-15T10:00:00"),
]

SAMPLE_CA = [
    CompraAgil(
        "1234-CA",
        "Desarrollo sitio web institucional",
        "publicada",
        "2026-11-05T18:00:00+00:00",
        organismo="Municipalidad de Talca",
        region="Región del Maule",
        monto_clp=1500000,
    ),
    CompraAgil(
        "5678-CA", "Adquisicion de sillas", "publicada", "2026-11-10T12:00:00+00:00"
    ),
    CompraAgil(
        "9999-CA", "Software de gestion", "publicada", "2026-10-28T10:00:00+00:00"
    ),
]

_DEFAULT_CA_CFG = CompraAgilConfig(
    search_url="",
    max_pages=10,
    include=["sitio web", "software"],
    exclude=[],
)


@pytest.fixture(autouse=True)
def _reset_cache(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SUPABASE_URL", raising=False)  # sin login
    monkeypatch.delenv("SUPABASE_PUBLISHABLE_KEY", raising=False)
    web_module._CACHE = None


@pytest.fixture()
def db_path(tmp_path: Path) -> Path:
    """Base SQLite temporal, como la deja el bot tras una corrida."""
    path = tmp_path / "web.db"
    conn = open_db(path)
    upsert_licitaciones(conn, SAMPLE_LICS, now=SYNC)
    upsert_compras_agiles(conn, SAMPLE_CA, now=SYNC)
    conn.close()
    return path


@pytest.fixture()
def connect_mock(db_path: Path):
    """La web usa la base temporal y un reloj fijo; nunca Supabase."""
    with (
        patch("mapache.web.connect", side_effect=lambda *_: open_db(db_path)) as mock,
        patch("mapache.web.load_config", return_value=_make_cfg_mock()),
        patch("mapache.web._ahora", return_value=AHORA),
    ):
        yield mock


def test_format_cierre_info_cases() -> None:
    """Verifica formateo relativo, absoluto y detección de urgencia/cerrada."""
    fixed_now = datetime(2026, 10, 29, 12, 0, 0, tzinfo=TZ_SANTIAGO)

    # 1. Cierra hoy en menos de 24h
    res_hoy = format_cierre_info(
        datetime(2026, 10, 29, 18, tzinfo=TZ_SANTIAGO), now_dt=fixed_now
    )
    assert res_hoy["cierre_fmt"] == "29 oct 2026, 18:00"
    assert res_hoy["relative"] == "cierra en 6 h"
    assert res_hoy["is_closed"] is False
    assert res_hoy["is_urgent"] is True

    # 2. Cierra mañana
    res_manana = format_cierre_info(
        datetime(2026, 10, 30, 10, tzinfo=TZ_SANTIAGO), now_dt=fixed_now
    )
    assert res_manana["cierre_fmt"] == "30 oct 2026, 10:00"
    assert res_manana["relative"] == "cierra en 22 h"
    assert res_manana["is_closed"] is False
    assert res_manana["is_urgent"] is True  # 22 horas de diferencia (< 24 h)

    # 3. En N días (> 24h)
    res_dias = format_cierre_info(
        datetime(2026, 11, 4, 12, tzinfo=TZ_SANTIAGO), now_dt=fixed_now
    )
    assert res_dias["cierre_fmt"] == "4 nov 2026, 12:00"
    assert res_dias["relative"] == "en 6 días"
    assert res_dias["is_closed"] is False
    assert res_dias["is_urgent"] is False

    # 4. Vacía / None
    res_vacia = format_cierre_info(None, now_dt=fixed_now)
    assert res_vacia["cierre_fmt"] == "Cierre: no informado"
    assert res_vacia["relative"] is None
    assert res_vacia["is_closed"] is False
    assert res_vacia["is_urgent"] is False

    # 5. Ya cerrada (pasada)
    res_cerrada = format_cierre_info(
        datetime(2026, 10, 29, 10, tzinfo=TZ_SANTIAGO), now_dt=fixed_now
    )
    assert res_cerrada["relative"] == "cerrada"
    assert res_cerrada["is_closed"] is True


@pytest.mark.parametrize(
    ("falta", "relative", "urgente"),
    [
        (timedelta(0), "cierra en menos de 1 h", True),
        (timedelta(minutes=59), "cierra en menos de 1 h", True),
        (timedelta(hours=1), "cierra en 1 h", True),
        (timedelta(hours=23, minutes=59), "cierra en 23 h", True),
        (timedelta(hours=24), "cierra en 24 h", False),
        (timedelta(hours=47, minutes=59), "cierra en 47 h", False),
        (timedelta(hours=48), "en 2 días", False),
        (timedelta(seconds=-1), "cerrada", False),
    ],
)
def test_format_cierre_info_en_horas_si_faltan_menos_de_48(
    falta: timedelta, relative: str, urgente: bool
) -> None:
    """Horas completas que quedan, sin redondear hacia arriba."""
    info = format_cierre_info(AHORA + falta, now_dt=AHORA)
    assert (info["relative"], info["is_urgent"]) == (relative, urgente)


def test_search_dice_cuando_entro_lo_reciente(
    connect_mock: MagicMock, db_path: Path
) -> None:
    """Con ``visto`` y ``marca`` el navegador sabe qué entró tras la última visita."""
    vieja = "2026-10-20T11:00:00+00:00"
    with closing(open_db(db_path)) as conn, conn:
        conn.execute(
            "UPDATE items SET first_seen_at = ? WHERE code = 'L-FUTURA'", (vieja,)
        )

    lic = _buscar()["licitaciones"]

    sync_ms = int(datetime.fromisoformat(SYNC).timestamp() * 1000)
    assert lic["marca"] == sync_ms
    vistos = {it["code"]: it["visto"] for it in lic["items"]}
    assert vistos["L-HOY"] == sync_ms
    assert vistos["L-FUTURA"] is None  # más de 3 días: no se lee la fecha


def test_marca_nueva_con_texto_y_sin_guardar_en_la_base() -> None:
    html = TestClient(app).get("/").text
    assert '<span class="nueva">Nueva</span> ' in html
    assert "localStorage.setItem(CLAVE_VISITA" in html


@pytest.mark.parametrize(
    ("cierre", "grupo"),
    [
        (datetime(2026, 10, 29, 23, 59, tzinfo=TZ_SANTIAGO), "hoy"),
        (datetime(2026, 10, 30, 9, tzinfo=TZ_SANTIAGO), "semana"),
        (datetime(2026, 11, 5, 23, tzinfo=TZ_SANTIAGO), "semana"),
        (datetime(2026, 11, 6, 0, 1, tzinfo=TZ_SANTIAGO), "despues"),
        (None, "sin_fecha"),
    ],
)
def test_format_cierre_info_agrupa_por_cierre(
    cierre: datetime | None, grupo: str
) -> None:
    """Hoy, próximos 7 días (calendario de Chile), más adelante o sin fecha."""
    assert format_cierre_info(cierre, now_dt=AHORA)["grupo"] == grupo


@pytest.mark.parametrize(
    ("ahora", "texto"),
    [
        (AHORA, "hoy a las 20:17"),  # 12:00 en Chile = 15:00 UTC
        (datetime(2026, 10, 29, 2, tzinfo=TZ_SANTIAGO), "hoy a las 08:17"),
        (datetime(2026, 10, 29, 20, 17, tzinfo=TZ_SANTIAGO), "mañana a las 08:17"),
        (datetime(2026, 10, 29, 21, tzinfo=TZ_SANTIAGO), "mañana a las 08:17"),
    ],
)
def test_proxima_revision_en_hora_de_chile(ahora: datetime, texto: str) -> None:
    assert proxima_revision(ahora) == texto


def test_horario_de_revision_coincide_con_pg_cron() -> None:
    """La web anuncia el mismo horario que agenda la migración de pg_cron."""
    sql = Path("supabase/migrations/20261215194254_f4c_cron_dispara_workflow.sql")
    minuto, horas = re.search(r"'(\d+) ([\d,]+) \* \* \*'", sql.read_text()).groups()
    esperado = tuple((int(h), int(minuto)) for h in horas.split(","))
    assert web_module.HORARIO_INGESTA_UTC == esperado


def test_format_cierre_info_convierte_utc_a_santiago() -> None:
    """La base guarda UTC; la web muestra hora de Chile (UTC-3 en noviembre)."""
    res = format_cierre_info(datetime(2026, 11, 3, 11, tzinfo=UTC), now_dt=AHORA)
    assert res["cierre_fmt"] == "3 nov 2026, 08:00"


def test_format_santiago_now() -> None:
    """Verifica que format_santiago_now devuelva formato español esperado."""
    fixed_now = datetime(2026, 10, 29, 15, 30, tzinfo=TZ_SANTIAGO)
    txt = format_santiago_now(fixed_now)
    assert txt == "29 oct 2026, 15:30"


def test_index_html_renders() -> None:
    """GET / responde 200 con HTML, título Mapache, botón Reintentar y filtro."""
    client = TestClient(app)
    resp = client.get("/")
    assert resp.status_code == 200
    assert "text/html" in resp.headers["content-type"]
    assert "Mapache" in resp.text
    assert "Reintentar" in resp.text
    assert "Coincide con" in resp.text
    assert "filterInput" in resp.text
    assert "Copiar enlace" in resp.text
    assert 'class="logo" width="64" height="64"' in resp.text


def test_filtro_de_texto_ignora_tildes() -> None:
    """Lo escrito y cada dato comparado pasan por ``sinTildes``."""
    html = TestClient(app).get("/").text
    assert "normalize('NFD').replace(/[\\u0300-\\u036f]/g, '')" in html
    assert "var q = sinTildes(" in html
    assert html.count("sinTildes(it.") == 6
    assert ".toLowerCase().includes(q)" not in html


def test_enlace_al_buscador_sin_fechas_fijas() -> None:
    """Con fechas fijas el buscador oficial termina mostrando casi nada."""
    url = load_config(require_secrets=False).compra_agil.search_url
    assert url == "https://buscador.mercadopublico.cl/compra-agil"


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
    ca = mock_cfg.compra_agil
    mock_cfg.perfiles = [
        Perfil("Informática", mock_cfg.include, [], ca.include, ca.exclude),
        Perfil("Oficina", ["resma"], ["web"], ["silla"], []),
    ]
    return mock_cfg


def _buscar() -> dict:
    resp = TestClient(app).post("/api/search")
    assert resp.status_code == 200
    return resp.json()


def test_search_lee_licitaciones_abiertas_de_la_base(connect_mock: MagicMock) -> None:
    """Oculta cerradas, muestra sin fecha al final y ordena por cierre."""
    lic = _buscar()["licitaciones"]
    assert [it["code"] for it in lic["items"]] == ["L-HOY", "L-FUTURA", "L-SINFECHA"]
    assert lic["total"] == 4  # abiertas en la base, coincidan o no
    assert lic["matched"] == 3
    assert lic["items"][0]["cierre_fmt"] == "29 oct 2026, 20:00"
    assert lic["items"][0]["url"] == SAMPLE_LICS[1].url
    assert lic["items"][2]["cierre_fmt"] == "Cierre: no informado"


def test_search_informa_grupo_y_proxima_revision(connect_mock: MagicMock) -> None:
    data = _buscar()
    grupos = [it["grupo"] for it in data["licitaciones"]["items"]]
    assert grupos == ["hoy", "semana", "sin_fecha"]
    assert data["proxima_revision"] == "hoy a las 20:17"


def test_search_dice_con_que_palabra_coincide(connect_mock: MagicMock) -> None:
    """Primera frase del rubro que coincide; también las palabras propias."""
    data = _buscar()
    assert [it["coincide"] for it in data["licitaciones"]["items"]] == [
        "web",
        "web",
        "software",
    ]
    assert data["compra_agil"]["items"][0]["coincide"] == "sitio web"
    propias = _con_intereses(rubros=[], incluir=["papel"])
    assert [it["coincide"] for it in propias["licitaciones"]["items"]] == ["papel"]


def test_search_lee_compras_agiles_de_la_base(connect_mock: MagicMock) -> None:
    ca = _buscar()["compra_agil"]
    assert [it["code"] for it in ca["items"]] == ["1234-CA"]
    assert ca["items"][0]["url"].endswith("/ficha?code=1234-CA")
    assert (ca["total"], ca["matched"]) == (2, 1)
    assert ca["items"][0]["datos"] == (
        "Municipalidad de Talca · Región del Maule · $1.500.000"
    )


def test_search_muestra_hora_de_ultima_sincronizacion(connect_mock: MagicMock) -> None:
    """'Actualizado' es cuándo sincronizó el bot, no cuándo se buscó."""
    data = _buscar()
    assert data["licitaciones"]["fetched_at"] == "29 oct 2026, 08:00"
    assert data["compra_agil"]["fetched_at"] == "29 oct 2026, 08:00"


def test_search_no_necesita_ticket_ni_llama_a_la_api(
    connect_mock: MagicMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("MP_TICKET", raising=False)
    with patch("requests.get") as mock_get:
        _buscar()
    mock_get.assert_not_called()


def test_search_usa_database_url(
    connect_mock: MagicMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@h:5432/d")
    _buscar()
    assert connect_mock.call_args.args[0] == "postgresql://u:p@h:5432/d"


def test_search_cache_evita_releer_la_base(connect_mock: MagicMock) -> None:
    with patch("mapache.web.time.monotonic", return_value=1000.0) as reloj:
        _buscar()
        _buscar()
        assert connect_mock.call_count == 1
        reloj.return_value += web_module.CACHE_TTL_SECONDS
        _buscar()
        assert connect_mock.call_count == 2


def test_search_cache_no_relee_el_catalogo_si_no_hubo_ingesta(
    connect_mock: MagicMock,
) -> None:
    """Vencida la caché, solo consulta la marca de ingesta (egress mínimo)."""
    with (
        patch("mapache.web.time.monotonic", return_value=1000.0) as reloj,
        patch("mapache.web.listar_abiertos", wraps=listar_abiertos) as lectura,
    ):
        _buscar()
        assert lectura.call_count == 2  # una por fuente
        reloj.return_value += web_module.CACHE_TTL_SECONDS
        _buscar()
        assert connect_mock.call_count == 2
        assert lectura.call_count == 2


def test_search_cache_relee_el_catalogo_tras_una_ingesta(
    connect_mock: MagicMock, db_path: Path
) -> None:
    with (
        patch("mapache.web.time.monotonic", return_value=1000.0) as reloj,
        patch("mapache.web.listar_abiertos", wraps=listar_abiertos) as lectura,
    ):
        _buscar()
        conn = open_db(db_path)
        upsert_compras_agiles(conn, SAMPLE_CA, now="2026-10-29T23:00:00+00:00")
        conn.close()
        reloj.return_value += web_module.CACHE_TTL_SECONDS
        data = _buscar()
        assert lectura.call_count == 4
    assert data["compra_agil"]["fetched_at"] == "29 oct 2026, 20:00"


def test_search_cache_no_muestra_lo_que_cerro_despues(connect_mock: MagicMock) -> None:
    _buscar()
    with patch(
        "mapache.web._ahora",
        return_value=datetime(2026, 10, 29, 20, 1, tzinfo=TZ_SANTIAGO),
    ):
        lic = _buscar()["licitaciones"]
    assert connect_mock.call_count == 1
    assert "L-HOY" not in [it["code"] for it in lic["items"]]


def test_search_base_vacia_explica_que_hacer(tmp_path: Path) -> None:
    """Sin datos: aviso por fuente, y no se cachea el vacío."""
    with (
        patch(
            "mapache.web.connect", side_effect=lambda *_: open_db(tmp_path / "v.db")
        ) as mock,
        patch("mapache.web.load_config", return_value=_make_cfg_mock()),
    ):
        data = _buscar()
        _buscar()
    assert "Aún no hay datos" in data["licitaciones"]["error"]
    assert "Aún no hay datos" in data["compra_agil"]["error"]
    assert mock.call_count == 2


def test_search_error_de_base_no_filtra_credenciales(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with (
        patch("mapache.web.connect", side_effect=OSError("postgresql://u:clave@h")),
        patch("mapache.web.load_config", return_value=_make_cfg_mock()),
    ):
        resp = TestClient(app).post("/api/search")
    assert resp.status_code == 502
    assert "base de datos" in resp.json()["detail"]
    assert "clave" not in resp.text + caplog.text


def test_index_incluye_atribucion_chilecompra() -> None:
    """La página cita la fuente de los datos (términos de uso API ChileCompra)."""
    resp = TestClient(app).get("/")
    assert "Fuente: Dirección ChileCompra" in resp.text


def test_sin_constantes_muertas_de_refresco() -> None:
    """No existe un refresco forzado: la caché TTL es el único límite."""
    assert not hasattr(web_module, "FORCE_REFRESH_MIN_INTERVAL")


def _con_intereses(**intereses: object) -> dict:
    resp = TestClient(app).post("/api/search", json=intereses)
    assert resp.status_code == 200
    return resp.json()


def _codigos(data: dict) -> tuple[list[str], list[str]]:
    return tuple(
        [it["code"] for it in data[fuente]["items"]]
        for fuente in ("licitaciones", "compra_agil")
    )


def test_search_sin_intereses_usa_el_rubro_principal(connect_mock: MagicMock) -> None:
    assert _codigos(_buscar()) == _codigos(_con_intereses(rubros=["Informática"]))


def test_search_filtra_ambas_fuentes_por_rubro(connect_mock: MagicMock) -> None:
    """Cambiar intereses refiltra lo ya leído: no vuelve a la base."""
    _buscar()
    assert _codigos(_con_intereses(rubros=["Oficina"])) == (["L-OTRO"], ["5678-CA"])
    assert connect_mock.call_count == 1


def test_search_suma_rubros_y_palabras_propias(connect_mock: MagicMock) -> None:
    lic, ca = _codigos(_con_intereses(rubros=["Oficina"], incluir=["plataforma"]))
    assert lic == ["L-HOY", "L-OTRO"]
    assert ca == ["5678-CA"]


def test_search_excluir_se_aplica_a_todo(connect_mock: MagicMock) -> None:
    lic, _ = _codigos(
        _con_intereses(rubros=["Informática", "Oficina"], excluir=["Papel", "futura"])
    )
    assert lic == ["L-HOY", "L-SINFECHA"]


def test_search_exclusion_de_un_rubro_no_afecta_a_otro(
    connect_mock: MagicMock,
) -> None:
    """'Oficina' excluye 'web', pero 'Informática' la sigue encontrando."""
    lic, _ = _codigos(_con_intereses(rubros=["Informática", "Oficina"]))
    assert "L-HOY" in lic


def test_search_intereses_vacios_no_devuelve_nada(connect_mock: MagicMock) -> None:
    data = _con_intereses(rubros=[], incluir=["  "])
    assert _codigos(data) == ([], [])
    assert data["licitaciones"]["total"] == 4


def test_search_rubro_retirado_se_ignora(connect_mock: MagicMock) -> None:
    """Un rubro guardado en el navegador puede ya no existir en config.yaml."""
    assert _codigos(_con_intereses(rubros=["Nada", "Oficina"]))[0] == ["L-OTRO"]


def test_search_monto_filtra_compra_agil_y_la_region_no(
    connect_mock: MagicMock,
) -> None:
    """La región se filtra en el navegador: elegirla no vuelve a consultar."""
    base = {"rubros": ["Informática", "Oficina"]}
    todo = _codigos(_con_intereses(**base))
    assert todo[1] == ["1234-CA", "5678-CA"]  # 5678-CA no trae región ni monto
    assert _codigos(_con_intereses(**base, regiones=["Región de Atacama"])) == todo

    assert _codigos(_con_intereses(**base, monto_min=1500000)) == todo
    assert _codigos(_con_intereses(**base, monto_min=1500001))[1] == ["5678-CA"]


def _poner_region(db_path: Path, codigo: str, region: str) -> None:
    conn = open_db(db_path)
    conn.execute("UPDATE items SET region = ? WHERE code = ?", (region, codigo))
    conn.commit()
    conn.close()


def test_search_entrega_la_region_en_ambas_fuentes(
    connect_mock: MagicMock, db_path: Path
) -> None:
    _poner_region(db_path, "L-HOY", "Región de Atacama")
    data = _con_intereses(rubros=["Informática", "Oficina"])
    lics = {it["code"]: it for it in data["licitaciones"]["items"]}
    compras = {it["code"]: it for it in data["compra_agil"]["items"]}
    assert lics["L-HOY"]["region"] == "Región de Atacama"
    assert lics["L-HOY"]["datos"] == "Región de Atacama"
    assert lics["L-FUTURA"]["region"] is None
    assert compras["1234-CA"]["region"] == "Región del Maule"


def test_opciones_reune_regiones_de_ambas_fuentes(
    connect_mock: MagicMock, db_path: Path
) -> None:
    _poner_region(db_path, "L-HOY", "Región de Atacama")
    datos = TestClient(app).get("/api/opciones").json()
    assert datos["regiones"] == ["Región de Atacama", "Región del Maule"]


def test_comunas_por_region_y_en_cada_resultado(
    connect_mock: MagicMock, db_path: Path
) -> None:
    with closing(open_db(db_path)) as conn:
        for codigo, comuna in (
            ("L-HOY", "Diego De Almagro"),
            ("L-FUTURA", "Diego de Almagro"),  # otra escritura: una sola opción
            ("L-SINFECHA", "Caldera"),
            ("L-OTRO", ""),
        ):
            conn.execute(
                "UPDATE items SET region = 'Región de Atacama', comuna = ? "
                "WHERE code = ?",
                (comuna, codigo),
            )
        conn.commit()
    comunas = TestClient(app).get("/api/opciones").json()["comunas"]
    assert list(comunas) == ["Región de Atacama"]
    caldera, diego = comunas["Región de Atacama"]
    assert caldera == "Caldera" and diego.lower() == "diego de almagro"

    data = _con_intereses(rubros=["Informática", "Oficina"])
    lics = {it["code"]: it for it in data["licitaciones"]["items"]}
    assert lics["L-HOY"]["comuna"] == "Diego De Almagro"
    assert lics["L-HOY"]["datos"] == "Diego De Almagro, Región de Atacama"
    assert lics["L-OTRO"]["comuna"] == ""


def test_acepta_todas_las_comunas_de_santiago(connect_mock: MagicMock) -> None:
    todas = {"Región Metropolitana de Santiago": [f"Comuna {n}" for n in range(52)]}
    _con_intereses(rubros=["Oficina"], comunas=todas)


def test_control_de_region_va_en_los_resultados() -> None:
    """Un solo control, junto a los resultados y no en "Mis intereses"."""
    html = TestClient(app).get("/").text
    assert html.count('id="regiones"') == 1
    assert html.index('id="resultados"') < html.index('id="regiones"')
    assert "Es la región y la comuna de quien compra" in html
    # Lo sin región se ve siempre, al final y aparte: no hay casilla que marcar.
    assert "Sin región informada" in html
    assert "Sin comuna informada" in html
    assert "Otras comunas de " in html
    assert html.count('id="comunas"') == 1
    assert "la entrega" in html
    assert "sinRegion" not in html


@pytest.mark.parametrize(
    "intereses",
    [
        {"incluir": ["a"] * 51},
        {"incluir": ["a" * 81]},
        {"monto_min": -1},
        {"comunas": {"Región de Atacama": ["a" * 81]}},
        {"comunas": {str(n): [] for n in range(21)}},
        {"rubros": "Oficina"},
    ],
)
def test_search_rechaza_intereses_fuera_de_limite(
    connect_mock: MagicMock, intereses: dict
) -> None:
    resp = TestClient(app).post("/api/search", json=intereses)
    assert resp.status_code == 422
    connect_mock.assert_not_called()


def test_opciones_lista_rubros_y_regiones_presentes(connect_mock: MagicMock) -> None:
    resp = TestClient(app).get("/api/opciones")
    assert resp.status_code == 200
    assert resp.json() == {
        "rubros": ["Informática", "Oficina"],
        "regiones": ["Región del Maule"],
        "comunas": {},
    }


def test_search_config_invalida_explica_el_error() -> None:
    with patch("mapache.web.load_config", side_effect=ConfigError("perfil sin nombre")):
        resp = TestClient(app).post("/api/search")
    assert resp.status_code == 500
    assert resp.json()["detail"] == "perfil sin nombre"


def test_index_tiene_mis_intereses_accesible() -> None:
    """Cada campo tiene etiqueta y los resultados se anuncian al cambiar."""
    html = TestClient(app).get("/").text
    assert "Mis intereses" in html
    for campo in ("incluirInput", "excluirInput", "montoInput", "filterInput"):
        assert f'for="{campo}"' in html
        assert f'id="{campo}"' in html
    assert 'aria-live="polite"' in html
    assert 'role="alert"' in html
    assert "outline: none" not in html


def test_index_tiene_boton_para_limpiar_intereses() -> None:
    html = TestClient(app).get("/").text
    assert 'id="limpiarBtn"' in html
    assert "Limpiar todo" in html


def _luminancia(color: str) -> float:
    canales = [int(color[i : i + 2], 16) / 255 for i in (1, 3, 5)]
    r, g, b = (
        c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in canales
    )
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def _contraste(uno: str, otro: str) -> float:
    claro, oscuro = sorted((_luminancia(uno), _luminancia(otro)), reverse=True)
    return (claro + 0.05) / (oscuro + 0.05)


def _paletas() -> list[dict[str, str]]:
    """Colores claros, oscuros por sistema y oscuros por elección."""
    bloques = re.findall(r":root[^{\s]* \{([^{}]*--bg[^{}]*)\}", web_module._HTML_STYLE)
    return [dict(re.findall(r"--([\w-]+): (#[0-9a-f]{6});", b)) for b in bloques]


def test_tema_elegido_manda_sobre_el_del_sistema() -> None:
    """Ambas vías al tema oscuro usan los mismos colores."""
    claro, por_sistema, por_eleccion = _paletas()
    assert claro["bg"] != por_eleccion["bg"]
    assert por_sistema == por_eleccion
    estilo = web_module._HTML_STYLE
    assert ":root:not([data-tema=claro])" in estilo
    assert ":root[data-tema=oscuro]" in estilo


def test_tema_se_aplica_antes_de_pintar_y_se_puede_cambiar() -> None:
    """El script va antes del estilo: si no, la página parpadea al cargar."""
    html = TestClient(app).get("/").text
    assert html.index("aplicarTema();") < html.index("<style>")
    header = html[html.index("<header>") : html.index("</header>")]
    assert 'id="temaBtn"' in header
    assert "Tema claro" in header and "Tema oscuro" in header
    assert "{tema" not in html


def test_logo_se_distingue_en_ambos_temas() -> None:
    """El logo es negro y transparente: en oscuro lleva contorno blanco."""
    estilo = web_module._HTML_STYLE
    assert "--logo-contorno: none" in estilo
    assert estilo.count("--logo-contorno: drop-shadow(1px 0 0 #ffffff)") == 2
    assert "filter: var(--logo-contorno)" in estilo
    cliente = TestClient(app)
    html = cliente.get("/").text
    rutas = re.findall(r"/assets/[\w-]+\.png", html)
    assert set(rutas) == {
        "/assets/favicon.png",
        "/assets/mapache64px.png",
        "/assets/mapache.png",
    }
    assert all(cliente.get(r).status_code == 200 for r in rutas)


@pytest.mark.parametrize("tema", [0, 1], ids=["claro", "oscuro"])
def test_paleta_cumple_wcag_aa(tema: int) -> None:
    """Contraste AA en cada par que usa la interfaz: 4,5 en texto y 3 en bordes."""
    c = _paletas()[tema]
    fondos = ("bg", "card-bg", "tag-bg")
    pares = [(t, f) for t in ("text", "text-muted", "primary") for f in fondos]
    pares += [("on-primary", "primary"), ("on-primary", "primary-hover")]
    pares += [("urgent-text", "urgent-bg"), ("error-text", "error-bg")]
    assert {p: r for p in pares if (r := _contraste(c[p[0]], c[p[1]])) < 4.5} == {}
    assert all(_contraste(c["campo"], c[f]) >= 3 for f in fondos)


def test_index_se_puede_recorrer_con_lector_y_teclado() -> None:
    """Región principal, salto al contenido, títulos, listas y anuncios."""
    html = TestClient(app).get("/").text
    assert '<a class="saltar" href="#contenido">' in html
    assert '<main id="contenido"' in html
    assert '<h2 class="sr-only">Resultados</h2>' in html
    assert '<ul class="list" role="list">' in html
    assert '<h3 class="grupo">' in html
    assert '<h4 class="card-title">' in html
    assert 'id="anuncio" class="sr-only" role="status"' in html
    assert 'id="filtrados" class="muted" role="status"' in html
    assert "(se abre en otra pesta\u00f1a)" in html


def test_actualizar_no_pierde_el_foco() -> None:
    """Deshabilitar el bot\u00f3n enfocado devolv\u00eda el foco al inicio."""
    html = TestClient(app).get("/").text
    assert "btn.disabled = true" not in html
    assert "aria-disabled" in html


def test_error_de_opinion_aparece_en_la_tarjeta() -> None:
    html = TestClient(app).get("/").text
    assert '<p class="card-error" role="alert"></p>' in html


def test_estilo_respeta_preferencias_y_tactil() -> None:
    """Animaciones solo si se aceptan; controles de 44 px; contraste forzado."""
    estilo = web_module._HTML_STYLE
    sin_animar, animado = estilo.split("@media (prefers-reduced-motion: no-preference)")
    assert "transition" not in sin_animar
    assert "transition" in animado
    assert "forced-colors: active" in estilo
    assert "--tactil: 44px" in estilo
    assert ":active" in animado  # el botón se hunde al presionarlo
    assert "tabular-nums" in estilo


def test_elegir_un_rubro_muestra_que_hay_resultados() -> None:
    """En el celular los resultados quedan bajo el panel: un botón lleva a ellos."""
    html = TestClient(app).get("/").text
    form = html[html.index('id="interesesForm"') : html.index("</form>")]
    assert 'id="verBtn"' in form
    assert "position: sticky" in web_module._HTML_STYLE
    assert "scroll-padding-bottom" in web_module._HTML_STYLE  # no tapa el foco
    assert '<p id="conteo" class="conteo" role="status" tabindex="-1"' in html
    assert "Sin definir" not in html  # la instrucción se ve arriba, en el resumen


def test_marcar_una_opcion_no_cambia_su_ancho() -> None:
    """La negrita ensanchaba el texto y movía los demás rubros."""
    regla = re.search(
        r"\.opciones label:has\(:checked\) \{([^}]*)\}", web_module._HTML_STYLE
    )
    assert regla and "font-weight" not in regla[1]
    # El resumen de arriba tampoco: abierto, ocupa siempre una línea.
    assert "details[open] #resumen {" in web_module._HTML_STYLE


def test_sin_resultados_ofrece_una_salida() -> None:
    html = TestClient(app).get("/").text
    assert "Prueba con otro rubro o agrega una palabra." in html
    assert "Cambiar mis intereses" in html
    assert "function irA(tab)" in html  # la otra pestaña, si tiene resultados


def test_pie_indica_la_fuente_y_quien_lo_desarrolla() -> None:
    html = TestClient(app).get("/").text
    pie = html[html.index("<footer>") : html.index("</footer>")]
    assert pie.index("Fuente: Dirección ChileCompra") < pie.index("Atacama Dev")
    assert 'href="https://atacama-dev.app/"' in pie
