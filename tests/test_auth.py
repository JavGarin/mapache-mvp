"""Cliente de Supabase Auth: sin red, solo se simula ``requests.post``."""

from __future__ import annotations

from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlsplit

import pytest
import requests

from mapache.auth import (
    AuthConfig,
    AuthError,
    CodigoInvalido,
    Identidad,
    canjear_codigo,
    enviar_codigo,
    leer_auth_config,
    nuevo_pkce,
    url_google,
    verificar_codigo,
    verificar_humano,
)
from mapache.config import ConfigError

CFG = AuthConfig("https://ref.supabase.co", "sb_publishable_x", "http://127.0.0.1:8000")
USUARIO = {"id": "u-1", "email": "Ana@Pyme.cl", "email_confirmed_at": "2026-12-12"}


def _resp(status: int = 200, data: object = None) -> MagicMock:
    resp = MagicMock(status_code=status)
    resp.json.return_value = data if data is not None else {}
    return resp


@pytest.fixture()
def entorno(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    for var in ("SUPABASE_URL", "SUPABASE_PUBLISHABLE_KEY", "MAPACHE_URL"):
        monkeypatch.delenv(var, raising=False)
    return monkeypatch


def test_sin_variables_no_hay_login(entorno: pytest.MonkeyPatch) -> None:
    assert leer_auth_config() is None


def test_configuracion_completa(entorno: pytest.MonkeyPatch) -> None:
    entorno.setenv("SUPABASE_URL", "https://ref.supabase.co/")
    entorno.setenv("SUPABASE_PUBLISHABLE_KEY", "sb_publishable_x")
    assert leer_auth_config() == CFG


@pytest.mark.parametrize("sola", ["SUPABASE_URL", "SUPABASE_PUBLISHABLE_KEY"])
def test_configuracion_a_medias_no_abre_la_web(
    entorno: pytest.MonkeyPatch, sola: str
) -> None:
    entorno.setenv(sola, "https://x")
    with pytest.raises(ConfigError, match="SUPABASE"):
        leer_auth_config()


def test_rechaza_publicar_sin_https(entorno: pytest.MonkeyPatch) -> None:
    entorno.setenv("SUPABASE_URL", "https://ref.supabase.co")
    entorno.setenv("SUPABASE_PUBLISHABLE_KEY", "k")
    entorno.setenv("MAPACHE_URL", "http://mapache.cl")
    with pytest.raises(ConfigError, match="https"):
        leer_auth_config()


def test_rechaza_clave_secreta(entorno: pytest.MonkeyPatch) -> None:
    """La clave secreta salta RLS: no debe usarse aquí ni aparecer en el error."""
    entorno.setenv("SUPABASE_URL", "https://ref.supabase.co")
    entorno.setenv("SUPABASE_PUBLISHABLE_KEY", "sb_secret_abc")
    with pytest.raises(ConfigError) as exc:
        leer_auth_config()
    assert "sb_secret_abc" not in str(exc.value)


def test_url_google_usa_pkce() -> None:
    verificador, desafio = nuevo_pkce()
    assert len(verificador) >= 43
    url = urlsplit(url_google(CFG, desafio))
    assert url.netloc == "ref.supabase.co"
    assert url.path == "/auth/v1/authorize"
    assert parse_qs(url.query) == {
        "provider": ["google"],
        "redirect_to": ["http://127.0.0.1:8000/auth/callback"],
        "code_challenge": [desafio],
        "code_challenge_method": ["s256"],
    }
    assert verificador not in url.query


def test_canjear_codigo() -> None:
    ok = _resp(data={"user": USUARIO})
    with patch("mapache.auth.requests.post", return_value=ok) as post:
        assert canjear_codigo(CFG, "c", "v") == Identidad("u-1", "ana@pyme.cl")
    assert post.call_args.args[0].endswith("/auth/v1/token?grant_type=pkce")
    assert post.call_args.kwargs["json"] == {"auth_code": "c", "code_verifier": "v"}
    assert post.call_args.kwargs["headers"] == {"apikey": "sb_publishable_x"}
    assert post.call_args.kwargs["timeout"]


def test_enviar_y_verificar_codigo() -> None:
    with patch("mapache.auth.requests.post", return_value=_resp()) as post:
        enviar_codigo(CFG, "ana@pyme.cl")
    assert post.call_args.args[0].endswith("/auth/v1/otp")
    assert post.call_args.kwargs["json"] == {
        "email": "ana@pyme.cl",
        "create_user": True,
    }
    ok = _resp(data={"user": USUARIO})
    with patch("mapache.auth.requests.post", return_value=ok) as post:
        assert verificar_codigo(CFG, "ana@pyme.cl", "123456").usuario_id == "u-1"
    assert post.call_args.args[0].endswith("/auth/v1/verify")
    assert post.call_args.kwargs["json"] == {
        "type": "email",
        "email": "ana@pyme.cl",
        "token": "123456",
    }


@pytest.mark.parametrize("status", [400, 401, 403, 422])
def test_codigo_rechazado(status: int) -> None:
    with (
        patch("mapache.auth.requests.post", return_value=_resp(status)),
        pytest.raises(CodigoInvalido),
    ):
        verificar_codigo(CFG, "ana@pyme.cl", "123456")


@pytest.mark.parametrize("status", [429, 500])
def test_servicio_no_disponible(status: int) -> None:
    with (
        patch("mapache.auth.requests.post", return_value=_resp(status)),
        pytest.raises(AuthError) as exc,
    ):
        enviar_codigo(CFG, "ana@pyme.cl")
    assert not isinstance(exc.value, CodigoInvalido)


def test_error_de_red_no_encadena_detalles() -> None:
    error = requests.ConnectionError("https://ref.supabase.co secreto")
    with (
        patch("mapache.auth.requests.post", side_effect=error),
        pytest.raises(AuthError) as exc,
    ):
        verificar_codigo(CFG, "ana@pyme.cl", "123456")
    assert exc.value.__suppress_context__
    assert "secreto" not in str(exc.value)


@pytest.mark.parametrize(
    "data",
    [
        {},
        [],
        {"user": {**USUARIO, "email_confirmed_at": None}},
        {"user": {**USUARIO, "email": ""}},
        {"user": {**USUARIO, "id": None}},
    ],
)
def test_identidad_incompleta_o_sin_confirmar_se_rechaza(data: object) -> None:
    with (
        patch("mapache.auth.requests.post", return_value=_resp(data=data)),
        pytest.raises(AuthError),
    ):
        canjear_codigo(CFG, "c", "v")


# --- Publicación y Turnstile ------------------------------------------------

CON_TURNSTILE = AuthConfig(
    "https://ref.supabase.co", "k", "https://mapache.example", "sitio", "secreta-t"
)


def test_publicada_sin_login_es_un_error(entorno: pytest.MonkeyPatch) -> None:
    """Olvidar las variables de Supabase no debe publicar la web abierta."""
    entorno.setenv("MAPACHE_URL", "https://mapache.example")
    with pytest.raises(ConfigError, match="SUPABASE"):
        leer_auth_config()


@pytest.mark.parametrize("sola", ["TURNSTILE_SITE_KEY", "TURNSTILE_SECRET_KEY"])
def test_turnstile_a_medias_es_un_error(entorno: pytest.MonkeyPatch, sola: str) -> None:
    entorno.setenv("SUPABASE_URL", "https://ref.supabase.co")
    entorno.setenv("SUPABASE_PUBLISHABLE_KEY", "k")
    entorno.setenv(sola, "valor-t")
    with pytest.raises(ConfigError, match="TURNSTILE") as exc:
        leer_auth_config()
    assert "valor-t" not in str(exc.value)


def test_turnstile_completo_y_secreto_oculto(entorno: pytest.MonkeyPatch) -> None:
    entorno.setenv("SUPABASE_URL", "https://ref.supabase.co")
    entorno.setenv("SUPABASE_PUBLISHABLE_KEY", "k")
    entorno.setenv("MAPACHE_URL", "https://mapache.example")
    entorno.setenv("TURNSTILE_SITE_KEY", "sitio")
    entorno.setenv("TURNSTILE_SECRET_KEY", "secreta-t")
    cfg = leer_auth_config()
    assert cfg == CON_TURNSTILE
    assert "secreta-t" not in repr(cfg)


@pytest.mark.parametrize(
    ("sitio", "secreto"),
    [
        ("1x00000000000000000000AA", "0x4AAAAAAAsecreto-real"),
        ("0x4AAAAAAAsitio-real", "1x0000000000000000000000000000000AA"),
        ("3x00000000000000000000FF", "2x0000000000000000000000000000000AA"),
    ],
)
def test_publicada_rechaza_claves_de_prueba_de_turnstile(
    entorno: pytest.MonkeyPatch, sitio: str, secreto: str
) -> None:
    """Las claves de prueba de Cloudflare dejan pasar a cualquier robot."""
    entorno.setenv("SUPABASE_URL", "https://ref.supabase.co")
    entorno.setenv("SUPABASE_PUBLISHABLE_KEY", "k")
    entorno.setenv("TURNSTILE_SITE_KEY", sitio)
    entorno.setenv("TURNSTILE_SECRET_KEY", secreto)
    assert leer_auth_config() is not None  # en el propio equipo sirven
    entorno.setenv("MAPACHE_URL", "https://mapache.example")
    with pytest.raises(ConfigError, match="prueba") as exc:
        leer_auth_config()
    assert secreto not in str(exc.value)


def test_correo_publicado_exige_turnstile() -> None:
    assert CFG.con_correo  # en el propio equipo no hace falta
    assert CON_TURNSTILE.con_correo
    assert not AuthConfig("https://r", "k", "https://mapache.example").con_correo


def test_verificar_humano_acepta() -> None:
    with patch("requests.post", return_value=_resp(data={"success": True})) as post:
        verificar_humano(CON_TURNSTILE, "ficha")
    assert post.call_args.args[0].startswith("https://challenges.cloudflare.com/")
    assert post.call_args.kwargs["data"] == {
        "secret": "secreta-t",
        "response": "ficha",
    }


def test_verificar_humano_sin_turnstile_no_consulta() -> None:
    with patch("requests.post") as post:
        verificar_humano(CFG, "")
    post.assert_not_called()


def test_verificar_humano_sin_ficha_no_consulta() -> None:
    with patch("requests.post") as post, pytest.raises(AuthError):
        verificar_humano(CON_TURNSTILE, "")
    post.assert_not_called()


@pytest.mark.parametrize(
    "efecto",
    [
        {"return_value": _resp(data={"success": False})},
        {"return_value": _resp(data=["raro"])},
        {"return_value": _resp(500, {"success": True})},
        {"side_effect": requests.ConnectionError("secreta-t")},
    ],
)
def test_verificar_humano_rechaza_ante_la_duda(efecto: dict) -> None:
    with patch("requests.post", **efecto), pytest.raises(AuthError) as exc:
        verificar_humano(CON_TURNSTILE, "ficha")
    assert "secreta-t" not in str(exc.value)
    assert exc.value.__cause__ is None


def test_envio_rechazado_no_se_confunde_con_un_codigo_malo() -> None:
    """Pasa, por ejemplo, si falta configurar el SMTP en Supabase."""
    with patch("requests.post", return_value=_resp(400)):
        with pytest.raises(AuthError, match="SMTP") as exc:
            enviar_codigo(CFG, "ana@pyme.cl")
    assert not isinstance(exc.value, CodigoInvalido)
    assert "ana@pyme.cl" not in str(exc.value)
