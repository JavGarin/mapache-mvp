"""Login: invitados, sesiones y rutas. SQLite temporal y Supabase Auth simulado."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient

import mapache.login as login
import mapache.web as web
from mapache.auth import AuthError, CodigoInvalido, Identidad
from mapache.cuentas import (
    crear_sesion,
    esta_invitado,
    invitar,
    leer_sesion,
    listar_invitados,
    quitar_invitado,
)
from mapache.store import open_db
from scripts import invitar as cli_invitar

ANA = Identidad("u-1", "ana@pyme.cl")
AHORA = "2026-12-12T12:00:00+00:00"
DESPUES = "2027-01-11T12:00:00+00:00"  # 30 días


@pytest.fixture()
def db(tmp_path: Path) -> Path:
    path = tmp_path / "login.db"
    with closing(open_db(path)) as conn:
        invitar(conn, "Ana@Pyme.cl ", AHORA)
    return path


@pytest.fixture()
def cliente(db: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    """Web con login activo, invitada Ana y reloj fijo."""
    monkeypatch.setenv("SUPABASE_URL", "https://ref.supabase.co")
    monkeypatch.setenv("SUPABASE_PUBLISHABLE_KEY", "sb_publishable_x")
    monkeypatch.delenv("MAPACHE_URL", raising=False)
    monkeypatch.setattr(login, "connect", lambda *_: open_db(db))
    monkeypatch.setattr(login, "_ahora_iso", lambda: AHORA)
    monkeypatch.setattr(web, "connect", lambda *_: open_db(db))
    monkeypatch.setattr(web, "_CACHE", None)
    monkeypatch.setattr(login, "_dormir", lambda _segundos: None)
    login._CACHE_SESIONES.clear()
    with patch.object(web, "load_config", MagicMock(side_effect=web.ConfigError("x"))):
        yield TestClient(
            web.app, base_url="http://127.0.0.1:8000", follow_redirects=False
        )


def _filas(db: Path, sql: str) -> list[tuple]:
    with closing(sqlite3.connect(db)) as conn:
        return conn.execute(sql).fetchall()


def _entrar(cliente: TestClient, quien: Identidad = ANA):
    with patch.object(login, "verificar_codigo", return_value=quien):
        return cliente.post(
            "/auth/verificar", json={"correo": quien.correo, "codigo": "123456"}
        )


# --- Invitados y sesiones ---------------------------------------------------


def test_invitados_ignora_mayusculas_y_espacios(db: Path) -> None:
    with closing(open_db(db)) as conn:
        invitar(conn, "ana@pyme.cl", AHORA)  # idempotente
        assert esta_invitado(conn, " ANA@pyme.cl")
        assert not esta_invitado(conn, "otra@pyme.cl")
        assert listar_invitados(conn) == ["ana@pyme.cl"]


def test_sesion_vence_y_termina_al_quitar_la_invitacion(db: Path) -> None:
    with closing(open_db(db)) as conn:
        crear_sesion(conn, "token", ANA, AHORA, DESPUES)
        assert leer_sesion(conn, "token", AHORA) == ANA
        assert leer_sesion(conn, "otro", AHORA) is None
        assert leer_sesion(conn, "token", DESPUES) is None
        assert quitar_invitado(conn, "ana@pyme.cl")
        assert leer_sesion(conn, "token", AHORA) is None
        invitar(conn, "ana@pyme.cl", AHORA)
        assert leer_sesion(conn, "token", AHORA) is None  # no revive
        assert not quitar_invitado(conn, "nadie@pyme.cl")


def test_crear_sesion_borra_las_vencidas(db: Path) -> None:
    with closing(open_db(db)) as conn:
        crear_sesion(conn, "vieja", ANA, AHORA, DESPUES)
        crear_sesion(conn, "nueva", ANA, DESPUES, "2027-02-11T12:00:00+00:00")
    assert len(_filas(db, "SELECT * FROM sesiones")) == 1


# --- Acceso -----------------------------------------------------------------


def test_sin_login_configurado_la_web_local_sigue_abierta(
    cliente: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("SUPABASE_URL")
    monkeypatch.delenv("SUPABASE_PUBLISHABLE_KEY")
    html = cliente.get("/").text
    assert "Mis intereses" in html
    assert "salirBtn" not in html


def test_login_a_medias_no_deja_entrar(
    cliente: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("SUPABASE_PUBLISHABLE_KEY")
    for resp in (cliente.get("/"), cliente.get("/api/opciones")):
        assert resp.status_code == 500
        assert "Mis intereses" not in resp.text


def test_sin_sesion_muestra_login_y_bloquea_la_api(cliente: TestClient) -> None:
    resp = cliente.get("/")
    assert resp.status_code == 200
    assert "Continuar con Google" in resp.text
    assert 'for="correoInput"' in resp.text
    assert "Mis intereses" not in resp.text
    assert resp.headers["cache-control"] == "no-store"
    assert resp.headers["x-frame-options"] == "DENY"
    assert cliente.get("/api/opciones").status_code == 401
    assert cliente.post("/api/search", json={}).status_code == 401
    assert cliente.post("/api/excel", json={}).status_code == 401


def test_cookie_inventada_no_entra(cliente: TestClient) -> None:
    cliente.cookies.set(login.COOKIE, "inventada")
    assert cliente.get("/api/opciones").status_code == 401


# --- Código por correo ------------------------------------------------------


def test_codigo_solo_se_envia_a_invitados_sin_revelarlo(cliente: TestClient) -> None:
    with patch.object(login, "enviar_codigo") as enviar:
        si = cliente.post("/auth/codigo", json={"correo": " Ana@pyme.cl"})
        no = cliente.post("/auth/codigo", json={"correo": "otra@pyme.cl"})
    assert si.status_code == no.status_code == 200
    assert si.json() == no.json()
    enviar.assert_called_once()
    assert enviar.call_args.args[1] == "ana@pyme.cl"


@pytest.mark.parametrize("correo", ["", "ana", "a@b", "a b@c.cl", "a" * 250 + "@c.cl"])
def test_correo_invalido(cliente: TestClient, correo: str) -> None:
    with patch.object(login, "enviar_codigo") as enviar:
        resp = cliente.post("/auth/codigo", json={"correo": correo})
    assert resp.status_code == 422
    enviar.assert_not_called()


def test_fallo_al_enviar_no_delata_a_un_invitado(
    cliente: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    """Un límite de envíos solo le ocurre a quien está invitado."""
    with patch.object(login, "enviar_codigo", side_effect=AuthError("Espera.")):
        si = cliente.post("/auth/codigo", json={"correo": "ana@pyme.cl"})
    no = cliente.post("/auth/codigo", json={"correo": "otra@pyme.cl"})
    assert (si.status_code, si.json()) == (no.status_code, no.json())
    assert si.status_code == 200
    assert "No se envió el código" in caplog.text
    assert "ana@pyme.cl" not in caplog.text


def test_el_envio_ocurre_antes_de_responder(cliente: TestClient) -> None:
    """Vercel congela la función al responder: una tarea de fondo no correría."""
    datos = login.PedirCodigo(correo="ana@pyme.cl")
    with patch.object(login, "enviar_codigo") as enviar:
        login.pedir_codigo(datos)
    enviar.assert_called_once()


@pytest.mark.parametrize("correo", ["ana@pyme.cl", "otra@pyme.cl"])
def test_la_demora_no_delata_la_invitacion(
    cliente: TestClient, monkeypatch: pytest.MonkeyPatch, correo: str
) -> None:
    """Con o sin envío, la respuesta tarda lo mismo: el tiempo mínimo."""
    dormir = MagicMock()
    monkeypatch.setattr(login, "_dormir", dormir)
    monkeypatch.setattr(login, "_reloj", lambda: 1000.0)
    with patch.object(login, "enviar_codigo"):
        cliente.post("/auth/codigo", json={"correo": correo})
    dormir.assert_called_once_with(login.TIEMPO_MINIMO)


def test_un_envio_lento_no_espera_de_mas(
    cliente: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    dormir = MagicMock()
    monkeypatch.setattr(login, "_dormir", dormir)
    instantes = iter([1000.0, 1000.0 + login.TIEMPO_MINIMO + 1])
    monkeypatch.setattr(login, "_reloj", lambda: next(instantes))
    with patch.object(login, "enviar_codigo"):
        cliente.post("/auth/codigo", json={"correo": "ana@pyme.cl"})
    dormir.assert_not_called()


def test_pagina_permite_reenviar_el_codigo(cliente: TestClient) -> None:
    html = cliente.get("/").text
    assert 'id="reenviarBtn"' in html
    assert "correo no deseado" in html


def test_entrar_con_codigo_crea_sesion_protegida(cliente: TestClient, db: Path) -> None:
    resp = _entrar(cliente)
    assert resp.status_code == 200
    cookie = resp.headers["set-cookie"]
    assert "HttpOnly" in cookie and "SameSite=lax" in cookie
    assert "Secure" not in cookie  # http local
    token = cliente.cookies[login.COOKIE]
    assert len(token) >= 43
    assert token not in str(_filas(db, "SELECT * FROM sesiones"))  # solo el hash

    html = cliente.get("/").text
    assert "Mis intereses" in html
    assert "ana@pyme.cl" in html
    assert "salirBtn" in html
    assert cliente.get("/api/opciones").status_code == 500  # pasó el 401


def test_cookie_segura_con_https(
    cliente: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MAPACHE_URL", "https://mapache.example")
    monkeypatch.setenv("TURNSTILE_SITE_KEY", "sitio-1")
    monkeypatch.setenv("TURNSTILE_SECRET_KEY", "secreta-t")
    assert "Secure" in _entrar(cliente).headers["set-cookie"]


def test_codigo_incorrecto(cliente: TestClient) -> None:
    with patch.object(login, "verificar_codigo", side_effect=CodigoInvalido("No.")):
        resp = cliente.post(
            "/auth/verificar", json={"correo": "ana@pyme.cl", "codigo": "000000"}
        )
    assert resp.status_code == 400
    assert login.COOKIE not in cliente.cookies


def _probar_codigo(cliente: TestClient, correo: str = "ana@pyme.cl"):
    return cliente.post("/auth/verificar", json={"correo": correo, "codigo": "000000"})


def _reloj(monkeypatch: pytest.MonkeyPatch) -> dict[str, datetime]:
    """Reloj de la cuenta que el test puede adelantar."""
    estado = {"t": datetime.fromisoformat(AHORA)}
    monkeypatch.setattr(login, "_ahora_iso", lambda: estado["t"].isoformat())
    return estado


VENTANA = timedelta(seconds=login.VENTANA_INTENTOS)


@pytest.mark.parametrize("correo", ["ana@pyme.cl", "otra@pyme.cl"])
def test_adivinar_codigos_se_corta(
    cliente: TestClient, monkeypatch: pytest.MonkeyPatch, correo: str
) -> None:
    """Mismo límite con o sin invitación, y escribir distinto no lo evita."""
    reloj = _reloj(monkeypatch)
    with patch.object(
        login, "verificar_codigo", side_effect=CodigoInvalido("No.")
    ) as v:
        for _ in range(login.MAX_INTENTOS):
            assert _probar_codigo(cliente, correo).status_code == 400
        resp = _probar_codigo(cliente, f" {correo.upper()}")
        assert resp.status_code == 429
        assert "15 minutos" in resp.json()["detail"]
        assert v.call_count == login.MAX_INTENTOS
        assert _probar_codigo(cliente, "beto@pyme.cl").status_code == 400
        reloj["t"] += VENTANA
        assert _probar_codigo(cliente, correo).status_code == 400


def test_los_intentos_viven_en_la_base(
    cliente: TestClient, db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Vercel puede usar varios procesos: ninguno lleva la cuenta en memoria."""
    with patch.object(login, "verificar_codigo", side_effect=CodigoInvalido("No.")):
        for _ in range(login.MAX_INTENTOS):
            _probar_codigo(cliente)
        monkeypatch.setattr(web, "_CACHE", None)
        otro = TestClient(web.app, base_url="http://127.0.0.1:8000")
        assert _probar_codigo(otro).status_code == 429
    filas = _filas(db, "SELECT * FROM intentos_codigo")
    assert len(filas) == login.MAX_INTENTOS  # el rechazado no se guarda
    assert "ana@pyme.cl" not in str(filas)  # solo el hash del correo


def test_pedir_otro_codigo_no_reinicia_los_intentos(cliente: TestClient) -> None:
    with (
        patch.object(login, "verificar_codigo", side_effect=CodigoInvalido("No.")),
        patch.object(login, "enviar_codigo"),
    ):
        for _ in range(login.MAX_INTENTOS):
            _probar_codigo(cliente)
        cliente.post("/auth/codigo", json={"correo": "ana@pyme.cl"})
        assert _probar_codigo(cliente).status_code == 429


def test_entrar_reinicia_los_intentos(cliente: TestClient, db: Path) -> None:
    with patch.object(login, "verificar_codigo", side_effect=CodigoInvalido("No.")):
        for _ in range(login.MAX_INTENTOS - 1):
            _probar_codigo(cliente)
    assert _entrar(cliente).status_code == 200
    assert _filas(db, "SELECT * FROM intentos_codigo") == []


def test_intentos_viejos_se_borran(
    cliente: TestClient, db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    reloj = _reloj(monkeypatch)
    with patch.object(login, "verificar_codigo", side_effect=CodigoInvalido("No.")):
        _probar_codigo(cliente, "a@pyme.cl")
        reloj["t"] += VENTANA
        _probar_codigo(cliente, "b@pyme.cl")
    assert len(_filas(db, "SELECT * FROM intentos_codigo")) == 1


def test_sin_base_no_se_prueban_codigos(
    cliente: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Si no se puede contar el intento, no se consulta a Supabase."""
    monkeypatch.setattr(login, "connect", MagicMock(side_effect=OSError("caída")))
    with patch.object(login, "verificar_codigo") as v:
        assert _probar_codigo(cliente).status_code == 502
    v.assert_not_called()


def test_no_invitado_no_entra_aunque_el_codigo_sirva(cliente: TestClient) -> None:
    resp = _entrar(cliente, Identidad("u-2", "otra@pyme.cl"))
    assert resp.status_code == 403
    assert login.COOKIE not in cliente.cookies


def test_salir_invalida_la_sesion_en_el_servidor(cliente: TestClient, db: Path) -> None:
    _entrar(cliente)
    token = cliente.cookies[login.COOKIE]
    assert "ana@pyme.cl" in cliente.get("/").text
    assert cliente.post("/auth/salir").status_code == 200
    assert _filas(db, "SELECT * FROM sesiones") == []
    cliente.cookies.set(login.COOKIE, token)
    assert cliente.get("/api/opciones").status_code == 401


def test_sesion_en_cache_evita_consultar_la_base_en_cada_clic(
    cliente: TestClient, db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _entrar(cliente)
    abrir = MagicMock(side_effect=lambda *_: open_db(db))
    monkeypatch.setattr(login, "connect", abrir)
    with patch("mapache.login.time.monotonic", return_value=1000.0) as reloj:
        cliente.get("/")
        cliente.get("/")
        assert abrir.call_count == 1
        reloj.return_value += login.CACHE_SEGUNDOS
        cliente.get("/")
        assert abrir.call_count == 2


def test_error_de_base_no_filtra_credenciales(
    cliente: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setattr(
        login, "connect", MagicMock(side_effect=OSError("postgresql://u:clave@h"))
    )
    cliente.cookies.set(login.COOKIE, "x")
    resp = cliente.get("/api/opciones")
    assert resp.status_code == 502
    assert "clave" not in resp.text + caplog.text


# --- Publicada: Turnstile ---------------------------------------------------


@pytest.fixture()
def publicada(cliente: TestClient, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setenv("MAPACHE_URL", "https://mapache.example")
    return cliente


@pytest.fixture()
def con_turnstile(publicada: TestClient, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setenv("TURNSTILE_SITE_KEY", "sitio-1")
    monkeypatch.setenv("TURNSTILE_SECRET_KEY", "secreta-t")
    return publicada


def test_publicada_sin_turnstile_solo_ofrece_google(publicada: TestClient) -> None:
    html = publicada.get("/").text
    assert "Continuar con Google" in html
    assert '<div id="porCorreo" hidden>' in html
    assert "challenges.cloudflare.com" not in html
    with patch.object(login, "enviar_codigo") as enviar:
        resp = publicada.post("/auth/codigo", json={"correo": "ana@pyme.cl"})
    assert resp.status_code == 404
    enviar.assert_not_called()
    assert _entrar(publicada).status_code == 404  # tampoco sirve probar códigos


def test_pagina_con_turnstile(con_turnstile: TestClient) -> None:
    resp = con_turnstile.get("/")
    assert '<div id="porCorreo">' in resp.text
    assert 'data-sitekey="sitio-1"' in resp.text
    assert "challenges.cloudflare.com/turnstile/v0/api.js" in resp.text
    assert "secreta-t" not in resp.text
    assert "max-age" in resp.headers["strict-transport-security"]


def test_local_sin_turnstile_ni_hsts(cliente: TestClient) -> None:
    resp = cliente.get("/")
    assert '<div id="porCorreo">' in resp.text
    assert "cf-turnstile" not in resp.text.split("<script>")[0]
    assert "strict-transport-security" not in resp.headers


@pytest.mark.parametrize("correo", ["ana@pyme.cl", "otra@pyme.cl"])
def test_robot_recibe_lo_mismo_con_o_sin_invitacion(
    con_turnstile: TestClient, correo: str
) -> None:
    rechazo = patch.object(login, "verificar_humano", side_effect=AuthError("Robot."))
    with rechazo, patch.object(login, "enviar_codigo") as enviar:
        resp = con_turnstile.post("/auth/codigo", json={"correo": correo})
    assert resp.status_code == 400
    assert resp.json()["detail"] == "Robot."
    enviar.assert_not_called()


def test_persona_verificada_recibe_codigo(con_turnstile: TestClient) -> None:
    with (
        patch.object(login, "verificar_humano") as humano,
        patch.object(login, "enviar_codigo") as enviar,
    ):
        resp = con_turnstile.post(
            "/auth/codigo", json={"correo": "ana@pyme.cl", "humano": "ficha"}
        )
    assert resp.status_code == 200
    assert humano.call_args.args[1] == "ficha"
    enviar.assert_called_once()


# --- Google -----------------------------------------------------------------


def _ir_a_google(cliente: TestClient) -> str:
    resp = cliente.get("/auth/google")
    assert resp.status_code == 303
    return resp.headers["location"]


def test_google_ida_y_vuelta(cliente: TestClient) -> None:
    destino = urlsplit(_ir_a_google(cliente))
    assert destino.netloc == "ref.supabase.co"
    assert parse_qs(destino.query)["code_challenge"]
    with patch.object(login, "canjear_codigo", return_value=ANA) as canjear:
        resp = cliente.get("/auth/callback", params={"code": "c"})
    assert resp.status_code == 303
    assert resp.headers["location"] == "/"
    assert canjear.call_args.args[1] == "c"
    assert len(canjear.call_args.args[2]) >= 43
    assert "ana@pyme.cl" in cliente.get("/").text
    assert login.COOKIE_PKCE not in cliente.cookies


def test_google_usa_siempre_la_direccion_configurada(db: Path, cliente) -> None:
    """Abierta como 'localhost', la cookie no llegaría de vuelta a 127.0.0.1."""
    otro = TestClient(web.app, base_url="http://localhost:8000", follow_redirects=False)
    resp = otro.get("/auth/google")
    assert resp.headers["location"] == "http://127.0.0.1:8000/auth/google"


def test_google_sin_verificador_no_canjea(cliente: TestClient) -> None:
    """Un enlace de callback ajeno no puede iniciar sesión por ti."""
    with patch.object(login, "canjear_codigo") as canjear:
        resp = cliente.get("/auth/callback", params={"code": "ajeno"})
    canjear.assert_not_called()
    assert resp.headers["location"] == "/?aviso=fallo"


@pytest.mark.parametrize(
    ("efecto", "aviso"),
    [
        ({"side_effect": AuthError("x")}, "fallo"),
        ({"return_value": Identidad("u-2", "otra@pyme.cl")}, "no_invitado"),
    ],
)
def test_google_no_entra(cliente: TestClient, efecto: dict, aviso: str) -> None:
    _ir_a_google(cliente)
    with patch.object(login, "canjear_codigo", **efecto):
        resp = cliente.get("/auth/callback", params={"code": "c"})
    assert resp.headers["location"] == f"/?aviso={aviso}"
    assert login.COOKIE not in cliente.cookies
    assert login.AVISOS[aviso] in cliente.get(f"/?aviso={aviso}").text


def test_google_rechazado_por_supabase_sin_invitacion(cliente: TestClient) -> None:
    """El gancho de Supabase no crea la cuenta y vuelve con su mensaje."""
    _ir_a_google(cliente)
    with patch.object(login, "canjear_codigo") as canjear:
        resp = cliente.get(
            "/auth/callback",
            params={
                "error": "access_denied",
                "error_description": f"{login.SIN_INVITACION}: sin invitación",
            },
        )
    canjear.assert_not_called()
    assert resp.headers["location"] == "/?aviso=no_invitado"


def test_aviso_desconocido_no_se_refleja(cliente: TestClient) -> None:
    assert "<script>x" not in cliente.get("/", params={"aviso": "<script>x"}).text


# --- scripts/invitar.py -----------------------------------------------------


def test_script_invitar(
    db: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    monkeypatch.setattr(cli_invitar, "connect", lambda *_: open_db(db))
    monkeypatch.setattr(cli_invitar, "load_dotenv", lambda: None)
    assert cli_invitar.main(["beto@pyme.cl"]) == 0
    assert cli_invitar.main(["--quitar", "ana@pyme.cl"]) == 0
    capsys.readouterr()
    assert cli_invitar.main([]) == 0
    assert capsys.readouterr().out.split() == ["beto@pyme.cl"]
    assert cli_invitar.main(["no-es-correo"]) == 1


def test_acceso_conserva_el_foco_y_asocia_el_error(cliente: TestClient) -> None:
    html = cliente.get("/").text
    assert "btn.disabled = true" not in html
    assert html.count('aria-describedby="error"') == 2
    assert '<a class="btn-primary" href="/auth/google">' in html


def test_correo_de_la_sesion_se_muestra_en_mi_cuenta(cliente: TestClient) -> None:
    _entrar(cliente)
    html = cliente.get("/").text
    assert "Entraste como ana@pyme.cl" in html
    assert "{correo}" not in html


def test_acceso_tambien_permite_cambiar_de_tema(cliente: TestClient) -> None:
    html = cliente.get("/").text
    assert html.index("aplicarTema();") < html.index("<style>")
    assert 'id="temaBtn"' in html
    assert "{tema" not in html


def test_acceso_indica_quien_lo_desarrolla(cliente: TestClient) -> None:
    html = cliente.get("/").text
    pie = html[html.index("<footer>") : html.index("</footer>")]
    assert "Fuente: Dirección ChileCompra" in pie
    assert 'href="https://atacama-dev.app/"' in pie
