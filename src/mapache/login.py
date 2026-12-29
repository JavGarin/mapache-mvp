"""Rutas y página de acceso: Google o código por correo, solo para invitados.

Sin ``SUPABASE_URL`` no hay login: es el uso local, en ``127.0.0.1``.
"""

from __future__ import annotations

import logging
import os
import secrets
import time
from collections.abc import Iterator
from contextlib import closing, contextmanager
from datetime import UTC, datetime, timedelta
from html import escape
from pathlib import Path
from typing import Annotated
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field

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
from mapache.cuentas import (
    anotar_intento,
    borrar_sesion,
    crear_sesion,
    esta_invitado,
    leer_sesion,
    normalizar_correo,
    olvidar_intentos,
    registrar_evento,
)
from mapache.store import Conn, connect

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/auth")

COOKIE = "mapache_sesion"
COOKIE_PKCE = "mapache_pkce"
DIAS_SESION = 30
CACHE_SEGUNDOS = 60  # lo que puede tardar en cortarse una invitación retirada
MAX_INTENTOS = 5  # códigos que se pueden probar por correo en cada ventana
VENTANA_INTENTOS = 900
TIEMPO_MINIMO = 3.0  # s que tarda siempre pedir un código: más que un envío normal
# Marca del mensaje con que el gancho de Supabase rechaza una cuenta sin invitación
# (supabase/migrations, ``hook_solo_invitados``).
SIN_INVITACION = "sin_invitacion"
NO_INVITADO = "Ese correo no tiene invitación. Pídela a quien te habló de Mapache."

ELIMINADA = "Tu cuenta y tus datos fueron eliminados."

AVISOS = {
    "fallo": "No se pudo entrar con Google. Intenta de nuevo.",
    "no_invitado": NO_INVITADO,
}

# token → (instante monotónico de lectura, persona)
_CACHE_SESIONES: dict[str, tuple[float, Identidad]] = {}

_dormir = time.sleep  # reemplazables en tests
_reloj = time.monotonic

Correo = Annotated[
    str, Field(max_length=254, pattern=r"^\s*[^@\s]+@[^@\s]+\.[^@\s]{2,}\s*$")
]


class PedirCodigo(BaseModel):
    """Solicitud de un código por correo."""

    correo: Correo
    humano: Annotated[str, Field(max_length=2048)] = ""  # ficha de Turnstile


class VerificarCodigo(BaseModel):
    """Código recibido por correo."""

    correo: Correo
    codigo: Annotated[str, Field(pattern=r"^[0-9]{6,10}$")]


def _ahora_iso() -> str:
    """Instante actual en ISO UTC (reemplazable en tests)."""
    return datetime.now(UTC).isoformat()


def ahora_iso() -> str:
    """Instante actual para los otros módulos de la cuenta."""
    return _ahora_iso()


@contextmanager
def abrir_base() -> Iterator[Conn]:
    """Conexión a la base, con errores legibles y sin credenciales."""
    try:
        url = os.environ.get("DATABASE_URL", "").strip()
        with closing(connect(url, Path("state.db"))) as conn:
            yield conn
    except Exception as exc:  # noqa: BLE001
        logger.error("Error de base de datos en la cuenta: %s", type(exc).__name__)
        raise HTTPException(
            status_code=502,
            detail="No se pudo leer la base de datos. Intenta de nuevo.",
        ) from None


def config_login() -> AuthConfig | None:
    """Configuración vigente; incompleta → 500, nunca web abierta."""
    try:
        return leer_auth_config()
    except ConfigError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from None


def _exigir_config() -> AuthConfig:
    cfg = config_login()
    if cfg is None:
        raise HTTPException(status_code=404, detail="El login no está activado.")
    return cfg


def leer_usuario(request: Request) -> Identidad | None:
    """Persona de la cookie de sesión, o ``None``."""
    token = request.cookies.get(COOKIE)
    if not token:
        return None
    ahora = time.monotonic()
    previa = _CACHE_SESIONES.get(token)
    if previa and ahora - previa[0] < CACHE_SEGUNDOS:
        return previa[1]
    _CACHE_SESIONES.pop(token, None)
    with abrir_base() as conn:
        quien = leer_sesion(conn, token, _ahora_iso())
    if quien:
        _CACHE_SESIONES[token] = (ahora, quien)
    return quien


def exigir_usuario(request: Request) -> Identidad | None:
    """Dependencia de la API: 401 sin sesión; ``None`` si no hay login (local)."""
    if config_login() is None:
        return None
    quien = leer_usuario(request)
    if quien is None:
        raise HTTPException(status_code=401, detail="Inicia sesión para continuar.")
    return quien


def olvidar_sesiones(usuario_id: str, resp: Response) -> None:
    """Saca de la caché las sesiones de una persona y borra su cookie."""
    for token, (_, quien) in list(_CACHE_SESIONES.items()):
        if quien.usuario_id == usuario_id:
            _CACHE_SESIONES.pop(token, None)
    resp.delete_cookie(COOKIE)


def _abrir_sesion(cfg: AuthConfig, quien: Identidad, resp: Response) -> bool:
    """Crea la sesión y su cookie si la persona está invitada."""
    now = _ahora_iso()
    expira = datetime.fromisoformat(now) + timedelta(days=DIAS_SESION)
    token = secrets.token_urlsafe(32)
    with abrir_base() as conn:
        if not esta_invitado(conn, quien.correo):
            return False
        crear_sesion(conn, token, quien, now, expira.isoformat())
        try:
            registrar_evento(conn, quien.usuario_id, "entrada", now)
        except Exception as exc:  # noqa: BLE001  (medir no debe impedir entrar)
            logger.warning("No se registró la entrada: %s", type(exc).__name__)
    resp.set_cookie(
        COOKIE,
        token,
        max_age=DIAS_SESION * 86400,
        httponly=True,
        secure=cfg.segura,
        samesite="lax",
    )
    return True


@router.get("/google")
def entrar_con_google(request: Request) -> Response:
    """Envía a Google; el verificador queda en una cookie breve."""
    cfg = _exigir_config()
    # La cookie debe quedar en el mismo host al que vuelve Google.
    if request.url.netloc != urlsplit(cfg.base_url).netloc:
        return RedirectResponse(f"{cfg.base_url}/auth/google", status_code=303)
    verificador, desafio = nuevo_pkce()
    resp = RedirectResponse(url_google(cfg, desafio), status_code=303)
    resp.set_cookie(
        COOKIE_PKCE,
        verificador,
        max_age=600,
        path="/auth",
        httponly=True,
        secure=cfg.segura,
        samesite="lax",
    )
    return resp


@router.get("/callback")
def volver_de_google(
    request: Request, code: str = "", error_description: str = ""
) -> Response:
    """Vuelta de Google: solo vale en el navegador que inició el acceso."""
    cfg = _exigir_config()
    verificador = request.cookies.get(COOKIE_PKCE)
    resp = RedirectResponse("/", status_code=303)
    aviso = "fallo"
    if not code and SIN_INVITACION in error_description:
        aviso = "no_invitado"  # Supabase no creó la cuenta
    elif code and verificador:
        try:
            quien = canjear_codigo(cfg, code, verificador)
            aviso = "" if _abrir_sesion(cfg, quien, resp) else "no_invitado"
        except AuthError as exc:
            logger.warning("Acceso con Google fallido: %s", type(exc).__name__)
    if aviso:
        resp.headers["location"] = f"/?aviso={aviso}"
    resp.delete_cookie(COOKIE_PKCE, path="/auth")
    return resp


def _enviar(cfg: AuthConfig, correo: str) -> None:
    """Envía el código; un fallo solo se registra, sin el correo."""
    try:
        enviar_codigo(cfg, correo)
    except AuthError as exc:
        logger.warning("No se envió el código: %s", exc)


def _esperar_hasta(fin: float) -> None:
    """Duerme lo que falte para el instante monotónico ``fin``."""
    falta = fin - _reloj()
    if falta > 0:
        _dormir(falta)


@router.post("/codigo")
def pedir_codigo(datos: PedirCodigo) -> dict[str, str]:
    """Envía un código si el correo está invitado; la respuesta no lo revela.

    Se envía antes de responder (Vercel congela la función al responder, y una tarea
    de fondo no correría), y la respuesta tarda siempre ``TIEMPO_MINIMO``: ni la
    demora ni un error delatan la invitación.
    """
    cfg = _exigir_config()
    if not cfg.con_correo:
        raise HTTPException(status_code=404, detail="Entra con Google.")
    try:
        # Antes de mirar la invitación: así la respuesta tampoco la revela.
        verificar_humano(cfg, datos.humano)
    except AuthError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    inicio = _reloj()
    correo = normalizar_correo(datos.correo)
    with abrir_base() as conn:
        invitado = esta_invitado(conn, correo)
    if invitado:
        _enviar(cfg, correo)
    _esperar_hasta(inicio + TIEMPO_MINIMO)
    return {"mensaje": "Si tu correo tiene invitación, te llegará un código."}


def _contar_intento(correo: str) -> None:
    """Anota un intento en la base; 429 si el correo agotó los suyos.

    Se cuenta antes de consultar, para que no sirva probar códigos en paralelo. Vive
    en la base porque Vercel puede atender con varios procesos.
    """
    now = _ahora_iso()
    desde = datetime.fromisoformat(now) - timedelta(seconds=VENTANA_INTENTOS)
    with abrir_base() as conn:
        libre = anotar_intento(conn, correo, now, desde.isoformat(), MAX_INTENTOS)
    if not libre:
        raise HTTPException(
            status_code=429,
            detail="Demasiados intentos. Espera 15 minutos o entra con Google.",
        )


@router.post("/verificar")
def entrar_con_codigo(datos: VerificarCodigo, resp: Response) -> dict[str, bool]:
    """Cambia el código por una sesión."""
    cfg = _exigir_config()
    if not cfg.con_correo:
        raise HTTPException(status_code=404, detail="Entra con Google.")
    correo = normalizar_correo(datos.correo)
    _contar_intento(correo)
    try:
        quien = verificar_codigo(cfg, correo, datos.codigo)
    except CodigoInvalido as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    except AuthError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from None
    with abrir_base() as conn:
        olvidar_intentos(conn, correo)
    if not _abrir_sesion(cfg, quien, resp):
        raise HTTPException(status_code=403, detail=NO_INVITADO)
    return {"ok": True}


@router.post("/salir")
def salir(request: Request, resp: Response) -> dict[str, bool]:
    """Cierra la sesión en el servidor y borra la cookie."""
    token = request.cookies.get(COOKIE)
    if token:
        _CACHE_SESIONES.pop(token, None)
        with abrir_base() as conn:
            borrar_sesion(conn, token)
    resp.delete_cookie(COOKIE)
    return {"ok": True}


LOGIN_HTML = """\
<!DOCTYPE html>
<html lang="es">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>Entrar a Mapache</title>
  {favicon_tag}
  {tema_script}
  <style>{style}
    .login { max-width: 400px; }
    .login .brand { justify-content: center; margin: 8px 0 20px; }
    .login .panel { display: grid; gap: 16px; padding: 24px; }
    .login #porCorreo:not([hidden]) { display: grid; gap: 16px; }
    .login form { margin: 0; gap: 16px; }
    .login .panel .btn-primary, .login .panel .btn-sec { width: 100%; }
    .login .controles { justify-content: flex-end; }
    .login form > div { display: grid; gap: 6px; }
    .login hr { border: none; border-top: 1px solid var(--border); }
    .login .error-box { margin: 0; }
    .login .info-note:empty { display: none; }
    /* Turnstile mide 300 px como mínimo. */
    @media (max-width: 400px) { .login .panel { padding: 24px 12px; } }
    @media (max-width: 359px) {
      body { padding: 16px 0; }
      .login .panel { padding: 24px 9px; }
    }
  </style>
</head>
<body>
  <main class="container login">
    <div class="controles">{tema_boton}</div>
    <div class="brand">{logo_img}<h1>Mapache</h1></div>
    <div class="panel">
      <p>Oportunidades de Mercado Público según tus intereses.</p>
      <p class="info-note" role="status">{nota}</p>
      <div id="error" class="error-box" role="alert"{error_visible}>{aviso}</div>
      <a class="btn-primary" href="/auth/google">Continuar con Google</a>
      <div id="porCorreo"{correo_oculto}>
      <hr>
      <form id="correoForm">
        <div>
          <label class="etiqueta" for="correoInput">Correo</label>
          <input type="email" id="correoInput" class="campo" maxlength="254"
                 autocomplete="email" required aria-describedby="error">
        </div>
        <button type="submit" class="btn-sec">Enviarme un código</button>
      </form>
      <form id="codigoForm" hidden>
        <p id="mensaje" role="status"></p>
        <p class="muted">Puede tardar un minuto.
          Revisa también el correo no deseado.</p>
        <div>
          <label class="etiqueta" for="codigoInput">Código</label>
          <input type="text" id="codigoInput" class="campo" required
                 inputmode="numeric" autocomplete="one-time-code"
                 pattern="[0-9]{6,10}" aria-describedby="error"
                 title="Solo los números del código">
        </div>
        <button type="submit" class="btn-primary">Entrar</button>
        <button type="button" id="reenviarBtn" class="btn-sec">Reenviar código</button>
        <button type="button" id="volverBtn" class="btn-sec">Usar otro correo</button>
      </form>
      {turnstile}
      </div>
      <p class="muted">Solo con invitación.</p>
      <details class="muted">
        <summary>Qué guardamos</summary>
        <p>Tu correo, para identificarte; tus intereses y opiniones; tu chat de
          Telegram, si lo conectas; y cuándo entras, buscas o abres una ficha, para
          evaluar el piloto. Los datos se alojan en
          Supabase. Puedes eliminar todo desde "Mi cuenta".</p>
      </details>
    </div>
    {pie}
  </main>
  {turnstile_script}
  <script>
    function $(id) { return document.getElementById(id); }

    function mostrarError(texto) {
      $('error').textContent = texto || '';
      $('error').style.display = texto ? 'block' : 'none';
    }

    async function enviar(btn, url, datos) {
      if (btn.getAttribute('aria-disabled') === 'true') return null;
      btn.setAttribute('aria-disabled', 'true');  // conserva el foco
      mostrarError('');
      try {
        var resp = await fetch(url, {
          method: 'POST',
          headers: {'Content-Type': 'application/json'},
          body: JSON.stringify(datos)
        });
        var data = await resp.json().catch(function() { return {}; });
        if (resp.ok) return data;
        mostrarError(typeof data.detail === 'string'
          ? data.detail : 'Revisa el dato ingresado.');
      } catch(e) {
        mostrarError('No hay conexión con Mapache. Intenta de nuevo.');
      } finally {
        btn.removeAttribute('aria-disabled');
      }
      return null;
    }

    var espera;

    // Supabase acepta un envío por minuto a cada correo.
    function esperarReenvio() {
      var quedan = 60;
      clearInterval(espera);
      function pintar() {
        $('reenviarBtn').disabled = quedan > 0;
        $('reenviarBtn').textContent = quedan > 0
          ? 'Reenviar código (en ' + quedan + ' s)' : 'Reenviar código';
        if (quedan-- <= 0) clearInterval(espera);
      }
      pintar();
      espera = setInterval(pintar, 1000);
    }

    async function pedirCodigo(btn) {
      var ficha = document.querySelector('[name=cf-turnstile-response]');
      var data = await enviar(btn, '/auth/codigo', {
        correo: $('correoInput').value, humano: ficha ? ficha.value : ''
      });
      // Cada ficha sirve una sola vez.
      if (window.turnstile) window.turnstile.reset();
      if (!data) return;
      $('correoForm').hidden = true;
      $('codigoForm').hidden = false;
      $('mensaje').textContent = data.mensaje;
      $('codigoInput').value = '';
      $('codigoInput').focus();
      esperarReenvio();
    }

    $('correoForm').onsubmit = function(ev) {
      ev.preventDefault();
      pedirCodigo(this.querySelector('[type=submit]'));
    };

    $('reenviarBtn').onclick = function() { pedirCodigo(this); };

    $('codigoForm').onsubmit = async function(ev) {
      ev.preventDefault();
      var data = await enviar(this.querySelector('[type=submit]'), '/auth/verificar', {
        correo: $('correoInput').value, codigo: $('codigoInput').value.trim()
      });
      if (data) location.replace('/');
    };

    // Al pegar "123 456" quedan solo los números.
    $('codigoInput').oninput = function() {
      this.value = this.value.replace(/[^0-9]/g, '').slice(0, 10);
    };

    $('volverBtn').onclick = function() {
      mostrarError('');
      $('codigoForm').hidden = true;
      $('correoForm').hidden = false;
      $('correoInput').focus();
    };
  </script>
</body>
</html>"""


TURNSTILE_HTML = """<div>
          <div class="cf-turnstile" data-sitekey="{sitio}" data-language="es"
               data-size="flexible"></div>
          <p class="muted">Cloudflare comprueba que no eres un robot.</p>
        </div>"""
TURNSTILE_SCRIPT = (
    '<script src="https://challenges.cloudflare.com/turnstile/v0/api.js"'
    " async defer></script>"
)


def pagina_login(cfg: AuthConfig, aviso: str | None) -> str:
    """Página de acceso; un aviso desconocido se ignora."""
    sitio = escape(cfg.turnstile_sitio)
    texto = AVISOS.get(aviso or "", "")
    visible = ' style="display:block"' if texto else ""
    nota = ELIMINADA if aviso == "eliminada" else ""
    return (
        LOGIN_HTML.replace("{error_visible}", visible)
        .replace("{aviso}", texto)
        .replace("{nota}", nota)
        .replace("{correo_oculto}", "" if cfg.con_correo else " hidden")
        .replace("{turnstile}", TURNSTILE_HTML.format(sitio=sitio) if sitio else "")
        .replace("{turnstile_script}", TURNSTILE_SCRIPT if sitio else "")
    )
