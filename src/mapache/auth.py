"""Cliente mínimo de Supabase Auth: Google (PKCE) y código por correo.

Supabase solo confirma quién es la persona. Sus tokens se descartan: la sesión la
lleva Mapache (``cuentas``). Los errores nunca incluyen URLs, códigos ni claves.
"""

from __future__ import annotations

import base64
import hashlib
import os
import secrets
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode, urlsplit

import requests

from mapache.config import ConfigError

TIMEOUT = 10
URL_LOCAL = "http://127.0.0.1:8000"


class AuthError(Exception):
    """No se pudo completar el acceso; el mensaje es apto para el usuario."""


class CodigoInvalido(AuthError):
    """Código incorrecto, usado o vencido."""


@dataclass(frozen=True)
class AuthConfig:
    """Proyecto de Supabase y dirección pública de la web."""

    url: str
    clave: str
    base_url: str

    @property
    def segura(self) -> bool:
        """Si la web se sirve por HTTPS (cookies ``Secure``)."""
        return self.base_url.startswith("https://")


@dataclass(frozen=True)
class Identidad:
    """Persona confirmada: id de Supabase y correo en minúsculas."""

    usuario_id: str
    correo: str


def leer_auth_config() -> AuthConfig | None:
    """Configuración del login, o ``None`` si no está activado (uso local).

    A medias es un error: la web no debe quedar abierta por un descuido.
    """
    url = os.environ.get("SUPABASE_URL", "").strip().rstrip("/")
    clave = os.environ.get("SUPABASE_PUBLISHABLE_KEY", "").strip()
    if not url and not clave:
        return None
    if not url or not clave:
        raise ConfigError(
            "Login a medias: define SUPABASE_URL y SUPABASE_PUBLISHABLE_KEY."
        )
    if clave.startswith("sb_secret_"):
        raise ConfigError(
            "SUPABASE_PUBLISHABLE_KEY contiene una clave secreta; usa la publicable."
        )
    base = os.environ.get("MAPACHE_URL", "").strip().rstrip("/") or URL_LOCAL
    partes = urlsplit(base)
    local = partes.hostname in ("127.0.0.1", "localhost")
    if partes.scheme != "https" and not (partes.scheme == "http" and local):
        raise ConfigError("MAPACHE_URL debe empezar con https:// fuera de tu equipo.")
    return AuthConfig(url, clave, base)


def nuevo_pkce() -> tuple[str, str]:
    """Par (verificador secreto, desafío público) para el acceso con Google."""
    verificador = secrets.token_urlsafe(48)
    digest = hashlib.sha256(verificador.encode()).digest()
    return verificador, base64.urlsafe_b64encode(digest).rstrip(b"=").decode()


def url_google(cfg: AuthConfig, desafio: str) -> str:
    """Dirección de Supabase que inicia el acceso con Google."""
    query = urlencode(
        {
            "provider": "google",
            "redirect_to": f"{cfg.base_url}/auth/callback",
            "code_challenge": desafio,
            "code_challenge_method": "s256",
        }
    )
    return f"{cfg.url}/auth/v1/authorize?{query}"


def canjear_codigo(cfg: AuthConfig, codigo: str, verificador: str) -> Identidad:
    """Completa el acceso con Google."""
    return _identidad(
        _post(
            cfg,
            "token?grant_type=pkce",
            {"auth_code": codigo, "code_verifier": verificador},
        )
    )


def enviar_codigo(cfg: AuthConfig, correo: str) -> None:
    """Pide a Supabase que envíe un código de un solo uso."""
    _post(cfg, "otp", {"email": correo, "create_user": True})


def verificar_codigo(cfg: AuthConfig, correo: str, codigo: str) -> Identidad:
    """Comprueba el código recibido por correo."""
    return _identidad(
        _post(cfg, "verify", {"type": "email", "email": correo, "token": codigo})
    )


def _post(cfg: AuthConfig, ruta: str, datos: dict[str, Any]) -> Any:
    try:
        resp = requests.post(
            f"{cfg.url}/auth/v1/{ruta}",
            json=datos,
            headers={"apikey": cfg.clave},
            timeout=TIMEOUT,
        )
        if resp.status_code < 400:
            return resp.json()
    except (requests.RequestException, ValueError):
        raise AuthError(
            "No se pudo contactar el servicio de acceso. Intenta de nuevo."
        ) from None
    if resp.status_code == 429:
        raise AuthError("Demasiados intentos. Espera un minuto e intenta de nuevo.")
    if resp.status_code < 500:
        raise CodigoInvalido("El código no es válido o venció. Pide uno nuevo.")
    raise AuthError("El servicio de acceso no está disponible. Intenta más tarde.")


def _identidad(datos: Any) -> Identidad:
    """Extrae la persona; exige que Supabase haya confirmado el correo."""
    usuario = datos.get("user") if isinstance(datos, dict) else None
    if not isinstance(usuario, dict):
        usuario = {}
    usuario_id, correo = usuario.get("id"), usuario.get("email")
    if not usuario_id or not correo or not usuario.get("email_confirmed_at"):
        raise AuthError("No se pudo confirmar tu correo. Intenta de nuevo.")
    return Identidad(str(usuario_id), correo.strip().lower())
