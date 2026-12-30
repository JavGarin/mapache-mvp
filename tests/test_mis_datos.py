"""Datos por usuario: intereses, opiniones, eventos y eliminar cuenta."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

import mapache.login as login
import mapache.mis_datos as mis_datos
import mapache.web as web
from mapache.auth import Identidad
from mapache.config import AppConfig, CompraAgilConfig
from mapache.cuentas import eliminar_cuenta, invitar
from mapache.store import open_db

ANA = Identidad("u-1", "ana@pyme.cl")
BETO = Identidad("u-2", "beto@pyme.cl")
AHORA = "2026-12-12T12:00:00+00:00"
INTERESES = {
    "rubros": ["Informática"],
    "incluir": ["gasfitería"],
    "excluir": ["arriendo"],
    "regiones": ["Región de Valparaíso"],
    "comunas": {"Región de Valparaíso": ["Quilpué"]},
    "monto_min": 500000,
    "empresa": "Pyme Ñuñoa",
}
OPINION = {"fuente": "compra_agil", "codigo": "1-2-COT26", "sirve": True}


@pytest.fixture()
def db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Login activo sobre SQLite temporal, con Ana y Beto invitados."""
    path = tmp_path / "datos.db"
    with closing(open_db(path)) as conn:
        invitar(conn, ANA.correo, AHORA)
        invitar(conn, BETO.correo, AHORA)
    monkeypatch.setenv("SUPABASE_URL", "https://ref.supabase.co")
    monkeypatch.setenv("SUPABASE_PUBLISHABLE_KEY", "sb_publishable_x")
    monkeypatch.setattr(login, "connect", lambda *_: open_db(path))
    monkeypatch.setattr(login, "_ahora_iso", lambda: AHORA)
    monkeypatch.setattr(web, "connect", lambda *_: open_db(path))
    monkeypatch.setattr(web, "_CACHE", None)
    cfg = AppConfig(
        max_per_run=0,
        include=["software"],
        exclude=[],
        mp_ticket="",
        telegram_token="",
        telegram_chat_id="",
        compra_agil=CompraAgilConfig(
            search_url="", max_pages=1, include=[], exclude=[]
        ),
    )
    monkeypatch.setattr(web, "load_config", lambda **_: cfg)
    login._CACHE_SESIONES.clear()
    mis_datos._ULTIMA_BUSQUEDA.clear()
    return path


def _entrar(quien: Identidad) -> TestClient:
    cliente = TestClient(web.app, base_url="http://127.0.0.1:8000")
    with patch.object(login, "verificar_codigo", return_value=quien):
        resp = cliente.post(
            "/auth/verificar", json={"correo": quien.correo, "codigo": "123456"}
        )
    assert resp.status_code == 200
    return cliente


@pytest.fixture()
def ana(db: Path) -> TestClient:
    return _entrar(ANA)


def _filas(db: Path, sql: str) -> list[tuple]:
    with closing(sqlite3.connect(db)) as conn:
        return conn.execute(sql).fetchall()


# --- Intereses --------------------------------------------------------------


def test_cuenta_nueva_no_tiene_datos(ana: TestClient) -> None:
    assert ana.get("/api/mis-datos").json() == {"intereses": None, "opiniones": []}


def test_intereses_se_guardan_y_reemplazan(ana: TestClient, db: Path) -> None:
    assert ana.put("/api/intereses", json=INTERESES).status_code == 200
    assert ana.get("/api/mis-datos").json()["intereses"] == INTERESES
    with patch.object(login, "_ahora_iso", return_value="2026-12-13T12:00:00+00:00"):
        ana.put("/api/intereses", json={**INTERESES, "incluir": []})
    assert ana.get("/api/mis-datos").json()["intereses"]["incluir"] == []
    # La primera fecha mide si empezaron el primer día.
    assert _filas(db, "SELECT creado_at, actualizado_at FROM intereses") == [
        (AHORA, "2026-12-13T12:00:00+00:00")
    ]


def test_intereses_fuera_de_limite(ana: TestClient) -> None:
    assert ana.put("/api/intereses", json={"empresa": "x" * 121}).status_code == 422
    assert ana.put("/api/intereses", json={"incluir": ["a"] * 51}).status_code == 422


# --- Opiniones --------------------------------------------------------------


def test_opinion_se_guarda_cambia_y_quita(ana: TestClient, db: Path) -> None:
    for sirve in (True, False):
        resp = ana.put("/api/opiniones", json={**OPINION, "sirve": sirve})
        assert resp.status_code == 200
        assert ana.get("/api/mis-datos").json()["opiniones"] == [
            {**OPINION, "sirve": sirve}
        ]
    ana.put("/api/opiniones", json={**OPINION, "sirve": None})
    assert _filas(db, "SELECT * FROM opiniones") == []


@pytest.mark.parametrize(
    "cambio", [{"fuente": "otra"}, {"codigo": ""}, {"codigo": "x" * 61}]
)
def test_opinion_invalida(ana: TestClient, cambio: dict) -> None:
    assert ana.put("/api/opiniones", json={**OPINION, **cambio}).status_code == 422


# --- Aislamiento entre usuarios ---------------------------------------------


def test_nadie_lee_ni_cambia_datos_ajenos(ana: TestClient) -> None:
    ana.put("/api/intereses", json=INTERESES)
    ana.put("/api/opiniones", json=OPINION)
    beto = _entrar(BETO)
    assert beto.get("/api/mis-datos").json() == {"intereses": None, "opiniones": []}
    # Un usuario en el cuerpo se ignora: manda la sesión.
    beto.put("/api/intereses", json={"empresa": "Otra", "usuario_id": "u-1"})
    beto.put("/api/opiniones", json={**OPINION, "sirve": None, "usuario_id": "u-1"})
    datos = ana.get("/api/mis-datos").json()
    assert datos == {"intereses": INTERESES, "opiniones": [OPINION]}


RUTAS = [
    ("GET", "/api/mis-datos", None),
    ("PUT", "/api/intereses", INTERESES),
    ("PUT", "/api/opiniones", OPINION),
    ("POST", "/api/ficha", {"fuente": "licitacion", "codigo": "1"}),
    ("DELETE", "/api/cuenta", None),
]


@pytest.mark.parametrize(("metodo", "ruta", "cuerpo"), RUTAS)
def test_sin_sesion_responde_401(
    db: Path, metodo: str, ruta: str, cuerpo: dict | None
) -> None:
    assert TestClient(web.app).request(metodo, ruta, json=cuerpo).status_code == 401


@pytest.mark.parametrize(("metodo", "ruta", "cuerpo"), RUTAS)
def test_sin_login_no_hay_cuentas(metodo: str, ruta: str, cuerpo: dict | None) -> None:
    assert TestClient(web.app).request(metodo, ruta, json=cuerpo).status_code == 404


# --- Registro de uso --------------------------------------------------------


def test_eventos_de_entrada_busqueda_y_ficha(ana: TestClient, db: Path) -> None:
    with patch("mapache.mis_datos.time.monotonic", return_value=1000.0) as reloj:
        ana.post("/api/search", json={"incluir": ["secreto comercial"]})
        ana.post("/api/search", json={})  # cada clic busca: cuenta como una
        reloj.return_value += mis_datos.PAUSA_BUSQUEDA
        ana.post("/api/search", json={})
    ana.post("/api/ficha", json={"fuente": "licitacion", "codigo": "1-1-LE26"})
    filas = _filas(db, "SELECT usuario_id, tipo, fuente, codigo FROM eventos")
    assert filas == [
        ("u-1", "entrada", None, None),
        ("u-1", "busqueda", None, None),
        ("u-1", "busqueda", None, None),
        ("u-1", "ficha", "licitacion", "1-1-LE26"),
    ]
    assert "secreto" not in str(_filas(db, "SELECT * FROM eventos"))


def test_un_fallo_al_registrar_no_impide_usar_la_web(
    db: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    fallo = MagicMock(side_effect=OSError("postgresql://u:clave@h"))
    monkeypatch.setattr(login, "registrar_evento", fallo)
    monkeypatch.setattr(mis_datos, "registrar_evento", fallo)
    ana = _entrar(ANA)
    assert ana.post("/api/search", json={}).status_code == 200
    assert fallo.call_count == 2
    assert "clave" not in caplog.text


# --- Eliminar cuenta --------------------------------------------------------


def test_eliminar_cuenta_borra_todo_lo_propio(ana: TestClient, db: Path) -> None:
    beto = _entrar(BETO)
    otra_sesion = _entrar(ANA)
    for cliente in (ana, beto):
        cliente.put("/api/intereses", json=INTERESES)
        cliente.put("/api/opiniones", json=OPINION)
    assert otra_sesion.get("/api/mis-datos").status_code == 200  # queda en caché

    resp = ana.delete("/api/cuenta")
    assert resp.status_code == 200
    assert login.COOKIE not in ana.cookies
    for tabla in ("intereses", "opiniones", "eventos", "sesiones"):
        assert {f[0] for f in _filas(db, f"SELECT usuario_id FROM {tabla}")} == {"u-2"}
    assert _filas(db, "SELECT correo FROM invitados") == [("beto@pyme.cl",)]
    assert otra_sesion.get("/api/mis-datos").status_code == 401
    assert beto.get("/api/mis-datos").json()["intereses"] == INTERESES


def test_eliminar_cuenta_en_postgres_borra_la_identidad() -> None:
    """En Supabase también se borra el usuario de Auth, en la misma transacción."""
    conn = MagicMock()
    eliminar_cuenta(conn, ANA)
    sentencias = [c.args[0] for c in conn.execute.call_args_list]
    assert sentencias[-1] == "DELETE FROM auth.users WHERE id = %s"
    conn.commit.assert_called_once()


# --- Página -----------------------------------------------------------------


def test_pagina_con_cuenta(ana: TestClient) -> None:
    html = ana.get("/").text
    assert "var CUENTA = true;" in html
    assert 'id="eliminarBtn"' in html
    assert 'for="empresaInput"' in html
    assert "{" + "mi_cuenta}" not in html


def test_pagina_local_no_ofrece_cuenta() -> None:
    html = TestClient(web.app).get("/").text
    assert "var CUENTA = false;" in html
    assert 'id="eliminarBtn"' not in html


def test_privacidad_antes_de_entrar_y_aviso_al_eliminar(db: Path) -> None:
    html = TestClient(web.app).get("/", params={"aviso": "eliminada"}).text
    assert "Qué guardamos" in html
    assert "Tu cuenta y tus datos fueron eliminados." in html


def test_mi_cuenta_va_bajo_mis_intereses(ana: TestClient) -> None:
    """Al final de la página no se veía sin recorrer todos los resultados."""
    html = ana.get("/").text
    orden = [html.index(f'id="{x}"') for x in ("intereses", "miCuenta", "conteo")]
    assert orden == sorted(orden)
