"""Servidor web local Mapache (FastAPI + single-page HTML).

Lee licitaciones y Compras Ágiles de la base que mantiene el bot (Supabase con
``DATABASE_URL``; si no, ``state.db``). Nunca llama a la API: buscar no gasta cuota.

Ejecutar:
    python -m mapache.web
"""

from __future__ import annotations

import logging
import os
import time
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager, closing
from datetime import UTC, datetime, timedelta
from html import escape
from pathlib import Path
from typing import Annotated, Any
from zoneinfo import ZoneInfo

from fastapi import BackgroundTasks, Depends, FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, Response
from fastapi.staticfiles import StaticFiles

from mapache.auth import Identidad, leer_auth_config
from mapache.config import AppConfig, ConfigError, load_config, load_dotenv
from mapache.excel import TIPO_XLSX, armar_excel
from mapache.intereses import Intereses, filtros
from mapache.login import (
    config_login,
    exigir_usuario,
    leer_usuario,
    pagina_login,
)
from mapache.login import router as login_router
from mapache.matcher import normalize
from mapache.mis_datos import anotar_busqueda, nombre_bot
from mapache.mis_datos import router as mis_datos_router
from mapache.store import (
    Catalogo,
    ItemGuardado,
    connect,
    listar_abiertos,
    marca_ingesta,
)
from mapache.telegram import router as telegram_router

logger = logging.getLogger(__name__)

# Cada 5 min solo se consulta la marca de ingesta; el catálogo (~1,2 MB) se relee
# solo si cambió: el egress de Supabase es el límite (guardrails.md).
CACHE_TTL_SECONDS = 300
# La etiqueta "Nueva" solo mira lo que entró en estos días: menos egress.
DIAS_RECIENTES = 3
TZ_SANTIAGO = ZoneInfo("America/Santiago")
# Horas (UTC) en que pg_cron dispara la ingesta; igual que la migración
# 20261215194254_f4c_cron_dispara_workflow.sql (lo verifica un test).
HORARIO_INGESTA_UTC = ((11, 17), (23, 17))

MESES_ES = [
    "",
    "ene",
    "feb",
    "mar",
    "abr",
    "may",
    "jun",
    "jul",
    "ago",
    "sep",
    "oct",
    "nov",
    "dic",
]


SIN_DATOS = "A\u00fan no hay datos guardados. Ejecuta el bot: python -m mapache"

# (instante monotónico de la última revisión, marca de ingesta, catálogo por fuente)
_CACHE: tuple[float, tuple[tuple[str, str], ...], dict[str, Catalogo]] | None = None


@asynccontextmanager
async def _al_iniciar(_: FastAPI) -> AsyncIterator[None]:
    """Carga .env antes de la primera visita: define si hay login."""
    load_dotenv()
    yield


app = FastAPI(
    title="Mapache",
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
    lifespan=_al_iniciar,
)
app.include_router(login_router)
app.include_router(mis_datos_router)
app.include_router(telegram_router)

# Montar assets si la carpeta existe
ASSETS_DIR = Path(__file__).parent.parent.parent / "assets"
if ASSETS_DIR.is_dir():
    app.mount("/assets", StaticFiles(directory=str(ASSETS_DIR)), name="assets")


def get_logo_exists() -> bool:
    """Verifica si el archivo del logo existe."""
    return (ASSETS_DIR / "mapache.png").is_file()


def format_santiago_now(now_dt: datetime | None = None) -> str:
    """Devuelve la fecha actual formateada en hora de Chile."""
    dt = now_dt if now_dt is not None else datetime.now(TZ_SANTIAGO)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=TZ_SANTIAGO)
    else:
        dt = dt.astimezone(TZ_SANTIAGO)
    mes = MESES_ES[dt.month]
    return f"{dt.day} {mes} {dt.year}, {dt.strftime('%H:%M')}"


def proxima_revision(now_dt: datetime) -> str:
    """Próxima ingesta programada, en hora de Chile: "hoy a las 20:17"."""
    now = now_dt.astimezone(UTC)
    candidatos = [
        now.replace(hour=h, minute=m, second=0, microsecond=0) + timedelta(days=d)
        for d in (0, 1)
        for h, m in HORARIO_INGESTA_UTC
    ]
    siguiente = min(c for c in candidatos if c > now).astimezone(TZ_SANTIAGO)
    dias = (siguiente.date() - now_dt.astimezone(TZ_SANTIAGO).date()).days
    dia = "hoy" if dias == 0 else "mañana"
    return f"{dia} a las {siguiente.strftime('%H:%M')}"


def _ahora() -> datetime:
    """Hora actual en Chile (reemplazable en tests)."""
    return datetime.now(TZ_SANTIAGO)


def format_cierre_info(
    cierre: datetime | None,
    now_dt: datetime | None = None,
) -> dict[str, Any]:
    """Calcula el estado y formato de cierre (``cierre`` con zona) en hora de Chile.

    Devuelve dict con:
    - cierre_fmt: ej. "29 oct 2026, 18:00" o "Cierre: no informado"
    - relative: "cierra en N h" (menos de 48), "en N días", "cerrada" o None
    - is_closed: bool
    - is_urgent: bool (True si cierra en menos de 24 horas y no está cerrada)
    - grupo: "hoy", "semana" (1 a 7 días), "despues", "sin_fecha" o "cerrada"
    """
    now = now_dt if now_dt is not None else datetime.now(TZ_SANTIAGO)
    if now.tzinfo is None:
        now = now.replace(tzinfo=TZ_SANTIAGO)
    else:
        now = now.astimezone(TZ_SANTIAGO)

    if cierre is None:
        return {
            "cierre_fmt": "Cierre: no informado",
            "relative": None,
            "is_closed": False,
            "is_urgent": False,
            "grupo": "sin_fecha",
        }

    cierre_dt = cierre.astimezone(TZ_SANTIAGO)

    # Formateo absoluto: "29 oct 2026, 18:00"
    mes = MESES_ES[cierre_dt.month]
    cierre_fmt = (
        f"{cierre_dt.day} {mes} {cierre_dt.year}, {cierre_dt.strftime('%H:%M')}"
    )

    diff = cierre_dt - now
    total_seconds = diff.total_seconds()

    if total_seconds < 0:
        return {
            "cierre_fmt": cierre_fmt,
            "relative": "cerrada",
            "is_closed": True,
            "is_urgent": False,
            "grupo": "cerrada",
        }

    # Diferencia por fechas calendario en zona Santiago
    days_diff = (cierre_dt.date() - now.date()).days

    horas = int(total_seconds // 3600)  # completas: no promete más tiempo del que hay
    if horas < 1:
        relative = "cierra en menos de 1 h"
    elif horas < 48:
        relative = f"cierra en {horas} h"
    else:
        relative = f"en {days_diff} días"

    is_urgent = total_seconds < 86400  # < 24 h

    return {
        "cierre_fmt": cierre_fmt,
        "relative": relative,
        "is_closed": False,
        "is_urgent": is_urgent,
        "grupo": "hoy" if days_diff == 0 else "semana" if days_diff <= 7 else "despues",
    }


# Un solo lugar para los colores oscuros: se usan por sistema y por elección.
_TEMA_OSCURO = """{
      color-scheme: dark;
      --bg: #13131f; --card-bg: #1e1e2d; --text: #f3efe8;
      --text-muted: #b5b3bd; --border: #34344a; --campo: #85859a;
      --primary: #f8e8d4; --primary-hover: #ffffff; --on-primary: #15152a;
      --tag-bg: #2b2b3d; --urgent-bg: #5a2a16; --urgent-text: #ffdcc6;
      --error-bg: #541722; --error-text: #ffdade;
      --logo-contorno: drop-shadow(1px 0 0 #ffffff) drop-shadow(-1px 0 0 #ffffff)
        drop-shadow(0 1px 0 #ffffff) drop-shadow(0 -1px 0 #ffffff);
    }"""

_HTML_STYLE = """
    :root {
      color-scheme: light dark; --tactil: 44px;
      --bg: #f1f1ef; --card-bg: #ffffff; --text: #15152a;
      --text-muted: #55555f; --border: #d9d9d4; --campo: #74747c;
      --primary: #1b1b38; --primary-hover: #3a3a63; --on-primary: #ffffff;
      --tag-bg: #e9e8e4; --urgent-bg: #ffe0cc; --urgent-text: #7a2e0e;
      --error-bg: #fbe1e3; --error-text: #8a1526;
      --logo-contorno: none;
    }
    @media (prefers-color-scheme: dark) {
      :root:not([data-tema=claro]) {oscuro}
    }
    :root[data-tema=oscuro] {oscuro}
    :root[data-tema=claro] { color-scheme: light; }
    * { box-sizing: border-box; margin: 0; padding: 0; min-width: 0; }
    [hidden] { display: none !important; }
    body {
      font-family: system-ui, -apple-system, sans-serif;
      background: var(--bg); color: var(--text);
      line-height: 1.5; padding: 16px; overflow-wrap: break-word;
    }
    button, input { font: inherit; color: inherit; }
    button, summary { cursor: pointer; }
    a { color: var(--primary); text-underline-offset: 3px; }
    :focus-visible { outline: 3px solid var(--primary); outline-offset: 2px; }
    .container { max-width: 900px; margin: 0 auto; }
    .sr-only {
      position: absolute; width: 1px; height: 1px;
      overflow: hidden; clip-path: inset(50%); white-space: nowrap;
    }
    .saltar {
      position: absolute; left: 16px; top: -100px; z-index: 1;
      background: var(--card-bg); padding: 10px 16px; border-radius: 8px;
    }
    .saltar:focus { top: 8px; }
    .muted { color: var(--text-muted); font-size: 0.9rem; }

    header, .pie {
      display: flex; flex-wrap: wrap; gap: 8px 16px;
      align-items: center; justify-content: space-between;
    }
    header { margin-bottom: 16px; }
    .brand { display: flex; align-items: center; gap: 12px; }
    /* 64 px es su tamaño real: a otro, los píxeles del dibujo se deforman. */
    .logo { width: 64px; height: 64px; filter: var(--logo-contorno); }
    .controles { display: flex; flex-wrap: wrap; gap: 8px; }
    .tema span { display: inline-flex; align-items: center; gap: 8px; }
    .tema svg { flex: none; width: 20px; height: 20px; }
    [data-tema=claro] .tema .a-claro,
    [data-tema=oscuro] .tema .a-oscuro { display: none; }
    h1 { font-size: 1.5rem; line-height: 1.2; }

    .btn-primary, .btn-sec {
      display: inline-flex; align-items: center; justify-content: center;
      min-height: var(--tactil); padding: 8px 14px; border-radius: 8px;
      border: 1px solid var(--campo); background: transparent;
      color: var(--text); text-align: center; text-decoration: none;
    }
    .btn-sec:hover { background: var(--tag-bg); }
    .btn-primary, .btn-sec[aria-pressed=true] {
      background: var(--primary); border-color: var(--primary);
      color: var(--on-primary); font-weight: 600;
    }
    .btn-primary:hover { background: var(--primary-hover); }
    button:disabled, button[aria-disabled=true] { opacity: 0.6; cursor: default; }

    .panel {
      background: var(--card-bg); border: 1px solid var(--border);
      border-radius: 10px; padding: 12px 14px; margin-bottom: 16px;
    }
    summary { min-height: var(--tactil); align-content: center; }
    .panel > summary:has(h2) {
      display: flex; align-items: center; justify-content: space-between;
      gap: 12px; list-style: none; border-radius: 6px;
    }
    .panel > summary:has(h2)::-webkit-details-marker { display: none; }
    summary h2 { font-size: 1.1rem; }
    summary .muted { display: block; }
    summary .btn-primary, summary .btn-sec { flex: none; }
    details[open] > summary .al-abrir,
    details:not([open]) > summary .al-cerrar { display: none; }
    .panel form {
      display: grid; grid-template-columns: minmax(0, 1fr);
      gap: 20px; margin-top: 16px;
    }
    fieldset { border: none; }
    legend, .etiqueta { display: block; font-weight: 600; }
    .opciones { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 8px; }
    .opciones label {
      display: inline-flex; align-items: center; gap: 8px;
      min-height: var(--tactil); padding: 6px 14px; cursor: pointer;
      border: 1px solid var(--campo); border-radius: 22px;
    }
    /* Sin negrita: ensancha el texto y mueve las demás opciones. */
    .opciones label:has(:checked) {
      border-color: var(--primary); background: var(--tag-bg);
      box-shadow: inset 0 0 0 1px var(--primary);
    }
    .opciones input {
      accent-color: var(--primary); flex: none; width: 20px; height: 20px;
    }
    .campos {
      display: grid; gap: 20px;
      grid-template-columns: repeat(auto-fit, minmax(min(100%, 260px), 1fr));
    }
    .fila { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 6px; }
    .fila input { flex: 1 1 8rem; }
    .campo {
      width: 100%; min-height: var(--tactil); padding: 8px 12px;
      border: 1px solid var(--campo); border-radius: 8px;
      background: var(--card-bg); color: var(--text);
    }
    ::placeholder { color: var(--text-muted); opacity: 1; }
    .sub { border-top: 1px solid var(--border); padding-top: 8px; }
    .sub > summary { font-weight: 600; }
    .sub > *:not(summary) { margin-top: 12px; }
    .chips { list-style: none; display: flex; flex-wrap: wrap; gap: 8px; }
    .chips:not(:empty) { margin-top: 8px; }
    .chips li {
      display: inline-flex; align-items: center; background: var(--tag-bg);
      border-radius: 22px; padding-left: 14px; overflow-wrap: anywhere;
    }
    .chips button {
      background: none; border: none; border-radius: 22px; flex: none;
      width: var(--tactil); height: var(--tactil); font-size: 1.25rem;
    }

    /* En el celular los resultados quedan bajo el panel: se llega con este botón. */
    .ver {
      position: sticky; bottom: 0; padding: 10px 0;
      background: var(--card-bg); border-top: 1px solid var(--border);
    }
    .ver .btn-primary { width: 100%; }
    html { scroll-padding-bottom: 80px; }  /* el botón fijo no tapa el foco */
    /* Una línea: si creciera al elegir, los rubros se moverían bajo el dedo. */
    details[open] #resumen {
      overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
    }
    .conteo { flex: 1 1 14rem; font-weight: 600; }
    .busqueda { margin-bottom: 16px; }
    .tabs { display: flex; margin-bottom: 16px; }
    .tab-btn {
      flex: 1; min-height: var(--tactil); padding: 8px 4px;
      background: none; border: none; border-bottom: 3px solid var(--border);
      font-weight: 600; color: var(--text-muted);
    }
    #region { margin-bottom: 12px; }
    #comunas:empty { display: none; }
    #comunas fieldset + fieldset { margin-top: 16px; }
    .filtro { display: grid; gap: 6px; margin-bottom: 12px; }
    .error-box {
      display: none; background: var(--error-bg); color: var(--error-text);
      border: 1px solid; border-radius: 8px; padding: 12px 14px;
      margin-bottom: 16px;
    }
    .info-note {
      background: var(--tag-bg); border-radius: 8px;
      padding: 10px 14px; font-size: 0.9rem;
    }
    .source-note {
      color: var(--text-muted); font-size: 0.875rem;
      text-align: center; margin: 24px 0 8px;
    }
    .resultados, .list { display: grid; gap: 12px; }
    .resultados { margin-bottom: 24px; }
    .list { list-style: none; }
    .card {
      display: flex; flex-direction: column; gap: 6px; padding: 0 14px 14px;
      background: var(--card-bg); border: 1px solid var(--border);
      border-radius: 10px;
    }
    .card-title { font-size: 1.05rem; line-height: 1.35; }
    .grupo { font-size: 1rem; margin: 20px 0 8px; }
    .grupo:first-child { margin-top: 0; }
    .grupo .muted { font-weight: 400; }
    .otras { margin-top: 20px; }
    .otras summary .muted { display: inline; font-weight: 400; }
    .coincide { font-size: 0.9rem; color: var(--text-muted); }
    .coincide span {
      display: inline-block; padding: 0 10px; border-radius: 22px;
      background: var(--tag-bg); color: var(--text); font-weight: 600;
    }
    .nueva {
      display: inline-block; margin-right: 8px; padding: 0 10px;
      border-radius: 22px; background: var(--primary); color: var(--on-primary);
      font-size: 0.875rem; font-weight: 600;
    }
    .cierre, .card .muted, .tab-btn span { font-variant-numeric: tabular-nums; }
    .card-title a { display: inline-block; padding: 4px 0; }
    .card-title a:hover { text-decoration-thickness: 2px; }
    /* Se ve primero; en el código va después del título, que lo presenta. */
    .cierre {
      order: -1; display: flex; flex-wrap: wrap; gap: 0 12px;
      align-items: baseline; justify-content: space-between;
      margin: 0 -14px 4px; padding: 8px 14px; border-radius: 9px 9px 0 0;
      background: var(--tag-bg); font-size: 0.9rem;
    }
    .cierre strong { font-size: 1rem; }
    .cierre.urgente { background: var(--urgent-bg); color: var(--urgent-text); }
    .acciones { display: flex; flex-wrap: wrap; gap: 8px; }
    .card-error:not(:empty) {
      background: var(--error-bg); color: var(--error-text);
      border-radius: 8px; padding: 8px 12px;
    }
    .source-note a { display: inline-block; padding: 4px 0; }
    .empty-state { text-align: center; padding: 40px 16px; }
    .empty-state .btn-sec { margin-top: 12px; }

    @media (max-width: 480px) {
      .tema .texto {
        position: absolute; width: 1px; height: 1px;
        overflow: hidden; clip-path: inset(50%); white-space: nowrap;
      }
    }

    @media (min-width: 700px) {
      body { padding: 24px; }
      .tabs { border-bottom: 1px solid var(--border); }
      .tab-btn { flex: none; padding: 8px 20px; border-bottom-color: transparent; }
    }
    .tab-btn[aria-pressed=true] {
      color: var(--text); border-bottom-color: var(--primary);
    }
    @media (prefers-reduced-motion: no-preference) {
      .btn-primary, .btn-sec {
        transition: background-color 0.15s ease, transform 0.1s ease;
      }
      .btn-primary:active, .btn-sec:active, .chips button:active {
        transform: translateY(1px);
      }
    }
    @media (forced-colors: active) {
      .tab-btn { border-bottom-color: Canvas; }
      .tab-btn[aria-pressed=true] { border-bottom-color: Highlight; }
      .btn-sec[aria-pressed=true] {
        forced-color-adjust: none; background: Highlight; color: HighlightText;
      }
    }
""".replace("{oscuro}", _TEMA_OSCURO)

# Va antes del estilo para que la página no parpadee. Sin elección guardada, sigue al
# sistema; elegir lo mismo que el sistema borra la elección.
_TEMA_SCRIPT = """\
<script>
    var CLAVE_TEMA = 'mapache.tema';
    var sistemaOscuro = matchMedia('(prefers-color-scheme: dark)');

    function temaSistema() { return sistemaOscuro.matches ? 'oscuro' : 'claro'; }

    function aplicarTema() {
      var tema = null;
      try { tema = localStorage.getItem(CLAVE_TEMA); } catch(e) {}
      if (tema !== 'claro' && tema !== 'oscuro') tema = temaSistema();
      document.documentElement.dataset.tema = tema;
    }

    function cambiarTema() {
      var raiz = document.documentElement;
      var tema = raiz.dataset.tema === 'oscuro' ? 'claro' : 'oscuro';
      raiz.dataset.tema = tema;
      try {
        if (tema === temaSistema()) localStorage.removeItem(CLAVE_TEMA);
        else localStorage.setItem(CLAVE_TEMA, tema);
      } catch(e) {}
    }

    aplicarTema();
    sistemaOscuro.addEventListener('change', aplicarTema);
    window.addEventListener('storage', aplicarTema);  // otras pestañas
  </script>"""

_TEMA_BOTON = """\
<button type="button" id="temaBtn" class="btn-sec tema" onclick="cambiarTema()">
          <span class="a-claro"><svg viewBox="0 0 24 24" fill="none"
            stroke="currentColor" stroke-width="2" stroke-linecap="round"
            aria-hidden="true"><circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2
            M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4
            M17.7 6.3l1.4-1.4"/></svg><span class="texto">Tema claro</span></span>
          <span class="a-oscuro"><svg viewBox="0 0 24 24" fill="none"
            stroke="currentColor" stroke-width="2" stroke-linejoin="round"
            aria-hidden="true"><path d="M21 12.8A9 9 0 1 1 11.2 3a7 7 0 0 0 9.8 9.8z"/>
            </svg><span class="texto">Tema oscuro</span></span>
        </button>"""

_HTML_HEAD = """\
<!DOCTYPE html>
<html lang="es">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>Mapache \u2014 Oportunidades en Mercado P\u00fablico</title>
  {favicon_tag}
  {tema_script}
  <style>{style}</style>
</head>"""

_HTML_BODY = """\
<body>
  <a class="saltar" href="#contenido">Saltar al contenido</a>
  <div class="container">
    <header>
      <div class="brand">
        {logo_img}
        <h1>Mapache</h1>
      </div>
      <div class="controles">
        {tema_boton}
        {cuenta}
      </div>
    </header>

    <main id="contenido" tabindex="-1">
    <details id="intereses" class="panel">
      <summary>
        <div>
          <h2>Mis intereses</h2>
          <span id="resumen" class="muted"></span>
        </div>
        <span class="btn-primary al-abrir">Cambiar</span>
        <span class="btn-sec al-cerrar">Cerrar</span>
      </summary>
      <form id="interesesForm" onsubmit="return false">
        <fieldset>
          <legend>Rubros</legend>
          <div id="rubros" class="opciones"></div>
        </fieldset>

        <div class="campos">
          <div>
            <label class="etiqueta" for="incluirInput">Buscar también estas
              palabras</label>
            <div class="fila">
              <input type="text" id="incluirInput" class="campo" maxlength="80"
                     placeholder="Ej.: gasfitería">
              <button type="button" class="btn-sec" onclick="agregar('incluir')"
                      aria-label="Agregar palabra a buscar">Agregar</button>
            </div>
            <ul id="incluirLista" class="chips" role="list"
                aria-label="Palabras a buscar"></ul>
          </div>
          <div>
            <label class="etiqueta" for="excluirInput">Ocultar si contiene</label>
            <div class="fila">
              <input type="text" id="excluirInput" class="campo" maxlength="80"
                     placeholder="Ej.: arriendo">
              <button type="button" class="btn-sec" onclick="agregar('excluir')"
                      aria-label="Agregar palabra a ocultar">Agregar</button>
            </div>
            <ul id="excluirLista" class="chips" role="list"
                aria-label="Palabras a ocultar"></ul>
          </div>
        </div>

        <details id="soloCA" class="sub">
          <summary>Monto mínimo (solo Compra Ágil)</summary>
          <p class="muted">Las licitaciones no informan el monto en el listado.
            Las Compras Ágiles que no lo traen se muestran igual.</p>
          <label class="etiqueta" for="montoInput">Monto mínimo en pesos</label>
          <input type="number" id="montoInput" class="campo" min="0" step="1"
                 inputmode="numeric" placeholder="0">
        </details>

        <div class="pie">
          <p id="guardado" class="muted" role="status"></p>
          <button type="button" id="limpiarBtn" class="btn-sec"
                  onclick="limpiar()">Limpiar todo</button>
        </div>
        <div id="ver" class="ver" hidden>
          <button type="button" id="verBtn" class="btn-primary"
                  onclick="verResultados()">Ver resultados</button>
        </div>
      </form>
    </details>

    {mi_cuenta}

    <div class="pie busqueda">
      <p id="conteo" class="conteo" role="status" tabindex="-1"
         aria-live="polite"></p>
      <button id="searchBtn" type="button" class="btn-sec" hidden
              onclick="actualizar()">Reintentar</button>
    </div>
    <div id="errorBox" class="error-box" role="alert"></div>
    <p id="anuncio" class="sr-only" role="status"></p>

    <section id="resultados" hidden>
      <h2 class="sr-only">Resultados</h2>
      <div class="pie busqueda">
        <p class="muted">Licitaciones y Compra Ágil en una sola planilla.</p>
        <button type="button" id="excelBtn" class="btn-sec"
                onclick="descargarExcel()">Descargar Excel</button>
      </div>
      <details id="region" class="sub">
        <summary>Región y comuna: <span id="regionResumen">Todas</span></summary>
        <fieldset>
          <legend>Marca una o varias (ninguna = todas)</legend>
          <div id="regiones" class="opciones"></div>
        </fieldset>
        <div id="comunas"></div>
        <p class="muted">Es la región y la comuna de quien compra; la entrega, la obra
          o el servicio puede ser en otra. Lo que no las informa y las demás comunas
          se muestran al final.</p>
      </details>
      <div class="tabs" role="group" aria-label="Fuente">
        <button type="button" class="tab-btn" id="tabLic" aria-pressed="true"
                onclick="switchTab('lic')">Licitaciones
          <span id="badgeLic">0</span></button>
        <button type="button" class="tab-btn" id="tabCA" aria-pressed="false"
                onclick="switchTab('ca')">Compra Ágil
          <span id="badgeCA">0</span></button>
      </div>

      <div class="filtro">
        <label for="filterInput" id="filterLabel">Filtrar por título,
          código, región o comuna</label>
        <input type="text" id="filterInput" class="campo" autocomplete="off"
               oninput="filterList()">
        <p id="filtrados" class="muted" role="status"></p>
      </div>

      <div id="paneLC" class="resultados">
        <p id="fetchedAtLic" class="muted"></p>
        <div id="errorBoxLic" class="error-box" role="alert"></div>
        <div id="resultsLic"></div>
      </div>

      <div id="paneCA" class="resultados" hidden>
        <p id="fetchedAtCA" class="muted"></p>
        <div id="errorBoxCA" class="error-box" role="alert"></div>
        <p class="info-note" id="caNoteLogin" hidden></p>
        <div id="resultsCA"></div>
      </div>
    </section>
    </main>
    {pie}
  </div>"""

_HTML_PIE = """\
<footer><div class="source-note">
      <p>Fuente: Dirección ChileCompra</p>
      <p>Producto desarrollado por
        <a href="https://atacama-dev.app/" target="_blank" rel="noopener">
          Atacama Dev<span class="sr-only"> (se abre en otra pestaña)</span></a></p>
    </div></footer>"""

_HTML_TELEGRAM = """\
<div>
          <h3 class="etiqueta">Avisos por Telegram</h3>
          <p id="tgEstado" class="muted" role="status"></p>
          <div class="fila">
            <button type="button" id="tgConectar" class="btn-sec" hidden
                    onclick="conectarTelegram()">Conectar Telegram</button>
            <a id="tgAbrir" class="btn-primary" target="_blank" rel="noopener"
               hidden>Abrir Telegram<span class="sr-only"> (se abre en otra
               pestaña)</span></a>
            <button type="button" id="tgDesconectar" class="btn-sec" hidden
                    onclick="desconectarTelegram()">Desconectar</button>
          </div>
        </div>"""

_HTML_MI_CUENTA = """\
<details id="miCuenta" class="panel" hidden>
      <summary>
        <div>
          <h2>Mi cuenta</h2>
          <span id="cuentaResumen" class="muted"></span>
        </div>
        <span class="btn-sec al-abrir">Ver</span>
        <span class="btn-sec al-cerrar">Cerrar</span>
      </summary>
      <form onsubmit="return false">
        <p>Entraste como {correo}</p>
        <div>
          <label class="etiqueta" for="empresaInput">Nombre de tu empresa
            (opcional)</label>
          <div class="fila">
            <input type="text" id="empresaInput" class="campo" maxlength="120"
                   autocomplete="organization">
          </div>
        </div>
        {telegram}
        <p class="muted">Guardamos tu correo, tus intereses y opiniones, tu chat de
          Telegram si lo conectas, y cuándo entras, buscas o abres una ficha, para
          evaluar el piloto.</p>
        <div class="pie">
          <p class="muted">Eliminar la cuenta borra todo y no se puede deshacer.</p>
          <button type="button" id="eliminarBtn" class="btn-sec"
                  onclick="eliminarCuenta()">Eliminar mi cuenta</button>
        </div>
      </form>
    </details>"""

_HTML_SCRIPT = """\
  <script>
    var CUENTA = {con_cuenta};  // con login, los datos viven en la cuenta
    var CLAVE = 'mapache.intereses';
    var CLAVE_VISITA = 'mapache.visita';
    var PAUSA_VISITA = 30 * 60 * 1000;  // sin uso por m\u00e1s tiempo: otra visita
    var visita = abrirVisita();
    var GUIA = 'Elige un rubro o palabra';
    var cuentaLista = !CUENTA;
    var opiniones = {};
    var tgConectado = false;
    var porGuardar = false;
    var esperaGuardar = null;
    var colaGuardar = Promise.resolve();
    var rawLic = [];
    var rawCA = [];
    var totales = {lic: 0, ca: 0};
    var activeTab = 'lic';
    var caSearchUrl = '';
    var turno = 0;
    var espera = null;
    var opciones = null;
    var intereses = CUENTA ? normalizar({}) : leerIntereses();

    function $(id) { return document.getElementById(id); }

    function anunciar(texto) { $('anuncio').textContent = texto; }

    // "desde": \u00faltima ingesta que se vio en la visita anterior, por fuente. Se usa
    // la hora de los datos, no la del reloj: lo que entre despu\u00e9s sale como nuevo.
    function abrirVisita() {
      var v = {};
      try { v = JSON.parse(localStorage.getItem(CLAVE_VISITA)) || {}; } catch(e) {}
      var sigue = Date.now() - v.uso < PAUSA_VISITA;
      return {uso: v.uso, vista: v.vista || {},
              desde: (sigue ? v.desde : v.vista) || {}};
    }

    function guardarVisita() {
      visita.uso = Date.now();
      try { localStorage.setItem(CLAVE_VISITA, JSON.stringify(visita)); } catch(e) {}
    }

    function esNueva(fuente, it) {
      return !!visita.desde[fuente] && it.visto > visita.desde[fuente];
    }

    function leerIntereses() {
      var d = {};
      try { d = JSON.parse(localStorage.getItem(CLAVE)) || {}; } catch(e) {}
      return normalizar(d);
    }

    function normalizar(d) {
      function lista(v) {
        return Array.isArray(v)
          ? v.filter(function(x) { return typeof x === 'string'; }) : [];
      }
      var comunas = {};
      lista(d.regiones).forEach(function(r) {
        var elegidas = lista((d.comunas || {})[r]);
        if (elegidas.length) comunas[r] = elegidas;
      });
      return {
        rubros: lista(d.rubros), incluir: lista(d.incluir),
        excluir: lista(d.excluir), regiones: lista(d.regiones),
        comunas: comunas,
        monto_min: Number.isSafeInteger(d.monto_min) && d.monto_min > 0
          ? d.monto_min : 0,
        empresa: typeof d.empresa === 'string' ? d.empresa : ''
      };
    }

    function hayIntereses() {
      return intereses.rubros.length + intereses.incluir.length > 0;
    }

    async function cargarCuenta() {
      var datos = await pedir('/api/mis-datos');
      datos.opiniones.forEach(function(o) {
        opiniones[o.fuente + ' ' + o.codigo] = o.sirve;
      });
      // La primera vez se conserva lo elegido antes en este navegador.
      var previos = datos.intereses ? null : leerIntereses();
      intereses = normalizar(datos.intereses || previos);
      cuentaLista = true;
      $('guardado').textContent = 'Se guarda en tu cuenta.';
      if (previos && hayIntereses()) guardarPronto();
      else borrarLocal();
      $('empresaInput').value = intereses.empresa;
      $('empresaInput').oninput = function() {
        intereses.empresa = this.value;
        guardarPronto();
      };
      $('miCuenta').hidden = false;
      pintarIntereses();
      if (datos.telegram && $('tgEstado')) {
        pintarTelegram(datos.telegram.conectado);
        // Al volver de Telegram, muestra si quedó conectado.
        document.addEventListener('visibilitychange', revisarTelegram);
      }
    }

    function pintarTelegram(conectado) {
      tgConectado = conectado;
      $('tgConectar').hidden = conectado;
      $('tgAbrir').hidden = true;
      $('tgDesconectar').hidden = !conectado;
      $('cuentaResumen').textContent = 'Avisos por Telegram: ' +
        (conectado ? 'activados' : 'desactivados');
      $('tgEstado').textContent = !conectado
        ? 'Recibe lo nuevo que coincide con tus intereses, dos veces al día como ' +
          'máximo.'
        : hayIntereses()
          ? 'Conectado. Te avisaremos cuando entre algo nuevo para tus intereses.'
          : 'Conectado. Elige un rubro o palabra en "Mis intereses" para recibir ' +
            'avisos.';
    }

    async function conectarTelegram() {
      $('tgConectar').disabled = true;
      try {
        // Enlace y no ventana: tras una espera, el celular bloquea las ventanas.
        $('tgAbrir').href = (await pedir('/api/telegram', {method: 'POST'})).url;
        $('tgConectar').hidden = true;
        $('tgAbrir').hidden = false;
        $('tgAbrir').focus();
        $('tgEstado').textContent = 'Abre Telegram y toca "Iniciar". El enlace ' +
          'vence en 15 minutos.';
      } catch(err) {
        $('tgEstado').textContent = err.message;
      }
      $('tgConectar').disabled = false;
    }

    async function revisarTelegram() {
      if (document.hidden || $('tgAbrir').hidden) return;
      try {
        if ((await pedir('/api/telegram')).conectado) pintarTelegram(true);
      } catch(err) {}  // se revisa de nuevo al volver a la página
    }

    async function desconectarTelegram() {
      try {
        await pedir('/api/telegram', {method: 'DELETE'});
        pintarTelegram(false);
        $('tgConectar').focus();
      } catch(err) {
        $('tgEstado').textContent = err.message;
      }
    }

    function borrarLocal() {  // otra persona podría usar este navegador
      try { localStorage.removeItem(CLAVE); } catch(e) {}
    }

    function guardarPronto() {
      porGuardar = true;
      clearTimeout(esperaGuardar);
      esperaGuardar = setTimeout(guardar, 600);
    }

    function guardar() {
      clearTimeout(esperaGuardar);
      if (!porGuardar) return colaGuardar;
      porGuardar = false;
      var cuerpo = JSON.stringify(intereses);
      colaGuardar = colaGuardar.then(function() {  // en orden: gana lo último
        return pedir('/api/intereses', {
          method: 'PUT', headers: {'Content-Type': 'application/json'},
          body: cuerpo, keepalive: true
        });
      }).then(function() {
        borrarLocal();
        $('guardado').textContent = 'Guardado en tu cuenta.';
      }, function() {
        porGuardar = true;
        $('guardado').textContent =
          'No se pudo guardar. Se reintentará con tu próximo cambio.';
      });
      return colaGuardar;
    }

    function guardarCambio() {
      if (tgConectado) pintarTelegram(true);  // el texto depende de los intereses
      if (CUENTA) guardarPronto();
      else try { localStorage.setItem(CLAVE, JSON.stringify(intereses)); } catch(e) {}
      renderResumen();
    }

    // La zona filtra lo ya recibido: no vuelve a buscar.
    function cambioRegion() {
      Object.keys(intereses.comunas).forEach(function(r) {
        if (intereses.regiones.indexOf(r) < 0) delete intereses.comunas[r];
      });
      pintarComunas();
      cambioComuna();
    }

    function cambioComuna() {
      guardarCambio();
      pintarRegion();
    }

    function cambio() {
      guardarCambio();
      clearTimeout(espera);
      espera = setTimeout(buscar, 250);
    }

    function limpiar() {
      intereses = {
        rubros: [], incluir: [], excluir: [], regiones: [], comunas: {}, monto_min: 0,
        empresa: intereses.empresa
      };
      document.querySelectorAll('#interesesForm input').forEach(function(el) {
        if (el.type === 'checkbox') el.checked = false;
        else el.value = '';
      });
      $('filterInput').value = '';
      document.querySelectorAll('#regiones input').forEach(function(el) {
        el.checked = false;
      });
      pintarComunas();
      renderChips('incluir');
      renderChips('excluir');
      cambio();
      // El bot\u00f3n queda deshabilitado: el foco vuelve al primer rubro.
      var primero = document.querySelector('#rubros input');
      if (primero) primero.focus();
    }

    function renderResumen() {
      $('limpiarBtn').disabled = !(hayIntereses() || intereses.excluir.length ||
        intereses.regiones.length || intereses.monto_min);
      var partes = intereses.rubros.concat(intereses.incluir);
      $('resumen').textContent = partes.length
        ? partes.slice(0, 3).join(', ') +
          (partes.length > 3 ? ' y ' + (partes.length - 3) + ' m\u00e1s' : '')
        : GUIA;
    }

    // ``donde()[campo]`` es lo elegido. Funci\u00f3n: ``limpiar`` cambia el objeto.
    function deIntereses() { return intereses; }

    function renderOpciones(el, nombres, donde, campo, alCambiar) {
      el.textContent = '';
      nombres.forEach(function(nombre) {
        var label = document.createElement('label');
        var input = document.createElement('input');
        input.type = 'checkbox';
        input.checked = (donde()[campo] || []).indexOf(nombre) >= 0;
        input.onchange = function() {
          donde()[campo] = (donde()[campo] || []).filter(function(x) {
            return x !== nombre;
          });
          if (input.checked) donde()[campo].push(nombre);
          alCambiar();
        };
        label.appendChild(input);
        label.appendChild(document.createTextNode(nombre));
        el.appendChild(label);
      });
    }

    function nombreCorto(region) {
      return region.replace(/^Regi\u00f3n (del |de )?/, '');  // "Maule"
    }

    // Un grupo de comunas por cada regi\u00f3n elegida.
    function pintarComunas() {
      var el = $('comunas');
      el.textContent = '';
      if (!opciones) return;
      intereses.regiones.forEach(function(region) {
        var nombres = (opciones.comunas[region] || []).slice();
        (intereses.comunas[region] || []).forEach(function(c) {
          if (nombres.indexOf(c) < 0) nombres.push(c);  // hoy no tiene nada abierto
        });
        if (!nombres.length) return;
        var grupo = document.createElement('fieldset');
        var titulo = document.createElement('legend');
        var lista = document.createElement('div');
        titulo.textContent = 'Comunas de ' + nombreCorto(region) +
          ' (ninguna = todas)';
        lista.className = 'opciones';
        renderOpciones(lista, nombres, function() {
          return intereses.comunas;
        }, region, cambioComuna);
        grupo.appendChild(titulo);
        grupo.appendChild(lista);
        el.appendChild(grupo);
      });
    }

    function renderChips(campo) {
      var ul = $(campo + 'Lista');
      ul.textContent = '';
      intereses[campo].forEach(function(palabra) {
        var li = document.createElement('li');
        var btn = document.createElement('button');
        li.textContent = palabra;
        btn.type = 'button';
        btn.textContent = '\u00d7';
        btn.setAttribute('aria-label', 'Quitar ' + palabra);
        btn.onclick = function() {
          intereses[campo] = intereses[campo].filter(function(x) {
            return x !== palabra;
          });
          renderChips(campo);
          $(campo + 'Input').focus();
          anunciar('Se quitó ' + palabra);
          cambio();
        };
        li.appendChild(btn);
        ul.appendChild(li);
      });
    }

    function agregar(campo) {
      var input = $(campo + 'Input');
      var antes = intereses[campo].length;
      input.value.split(',').forEach(function(p) {
        p = p.trim().toLowerCase();
        if (p && intereses[campo].indexOf(p) < 0 && intereses[campo].length < 50) {
          intereses[campo].push(p);
        }
      });
      input.value = '';
      input.focus();
      if (intereses[campo].length !== antes) {
        renderChips(campo);
        anunciar('Se agregó ' + intereses[campo].slice(antes).join(', '));
        cambio();
      }
    }

    function mostrarError(id, texto) {
      $(id).textContent = texto || '';
      $(id).style.display = texto ? 'block' : 'none';
    }

    async function pedirRespuesta(url, init) {
      var resp;
      try {
        resp = await fetch(url, init);
      } catch(e) {
        throw new Error('No hay conexi\u00f3n con Mapache. Intenta de nuevo.');
      }
      if (resp.status === 401) location.reload();  // sesi\u00f3n vencida
      if (!resp.ok) {
        var data = await resp.json().catch(function() { return {}; });
        throw new Error(typeof data.detail === 'string'
          ? data.detail : 'Error HTTP ' + resp.status);
      }
      return resp;
    }

    async function pedir(url, init) {
      return (await pedirRespuesta(url, init)).json();
    }

    async function descargarExcel() {
      var btn = $('excelBtn');
      if (btn.getAttribute('aria-disabled') === 'true') return;
      btn.setAttribute('aria-disabled', 'true');  // conserva el foco
      btn.textContent = 'Preparando...';
      try {
        var resp = await pedirRespuesta('/api/excel', {
          method: 'POST',
          headers: {'Content-Type': 'application/json'},
          body: JSON.stringify(intereses)
        });
        var nombre = /filename="([^"]+)"/.exec(
          resp.headers.get('Content-Disposition') || '');
        var enlace = document.createElement('a');
        enlace.href = URL.createObjectURL(await resp.blob());
        enlace.download = nombre ? nombre[1] : 'mapache.xlsx';
        document.body.appendChild(enlace);
        enlace.click();
        enlace.remove();
        // Con espera: algunos celulares leen el archivo despu\u00e9s del clic.
        setTimeout(function() { URL.revokeObjectURL(enlace.href); }, 60000);
        mostrarError('errorBox', '');
        anunciar('Excel descargado');
      } catch(err) {
        mostrarError('errorBox', 'No se pudo descargar el Excel. ' + err.message);
      } finally {
        btn.textContent = 'Descargar Excel';
        btn.removeAttribute('aria-disabled');
      }
    }

    async function salir() {
      try {
        await guardar();
        await pedir('/auth/salir', {method: 'POST'});
        location.reload();
      } catch(err) {
        mostrarError('errorBox', err.message);
      }
    }

    async function eliminarCuenta() {
      if (!confirm('Se borrarán tu cuenta, tus intereses, tus opiniones y tu ' +
        'invitación. Para volver necesitarás otra invitación. ¿Eliminar?')) return;
      porGuardar = false;
      clearTimeout(esperaGuardar);
      try {
        await colaGuardar;
        await pedir('/api/cuenta', {method: 'DELETE'});
        borrarLocal();
        location.replace('/?aviso=eliminada');
      } catch(err) {
        mostrarError('errorBox', err.message);
        $('errorBox').scrollIntoView();
      }
    }

    function opinionHtml(fuente, it) {
      if (!CUENTA) return '';
      var actual = opiniones[fuente + ' ' + it.code];
      return [true, false].map(function(sirve) {
        var texto = sirve ? 'Me sirve' : 'No me sirve';
        return '<button type="button" class="btn-sec opinion"' +
          ' data-fuente="' + fuente + '" data-code="' +
          escapeHtml(it.code) + '" data-sirve="' + sirve + '" aria-pressed="' +
          (actual === sirve) + '" aria-label="' + texto + ': ' +
          escapeHtml(it.nombre) + '">' + texto + '</button>';
      }).join('');
    }

    async function opinar(btn) {
      var grupo = btn.parentNode;
      if (grupo.dataset.ocupado) return;
      grupo.dataset.ocupado = '1';
      var clave = btn.dataset.fuente + ' ' + btn.dataset.code;
      var antes = opiniones[clave];
      var aviso = btn.closest('.card').querySelector('.card-error');
      var elegida = btn.dataset.sirve === 'true';
      function pintar(valor) {
        opiniones[clave] = valor;
        grupo.querySelectorAll('.opinion').forEach(function(b) {
          b.setAttribute('aria-pressed', String(b.dataset.sirve === String(valor)));
        });
      }
      var nueva = antes === elegida ? null : elegida;  // repetir la quita
      pintar(nueva);
      try {
        await pedir('/api/opiniones', {
          method: 'PUT', headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({
            fuente: btn.dataset.fuente, codigo: btn.dataset.code, sirve: nueva
          })
        });
        aviso.textContent = '';
      } catch(err) {
        pintar(antes);
        aviso.textContent = 'No se guardó tu opinión. ' + err.message;
      }
      delete grupo.dataset.ocupado;
    }

    function alPresionar(ev) {
      var btn = ev.target.closest('.opinion');
      if (btn && ev.type === 'click') { opinar(btn); return; }
      var ficha = ev.target.closest('a[data-code]');
      if (!ficha || ev.button > 1) return;  // clic normal o con la rueda
      fetch('/api/ficha', {
        method: 'POST', headers: {'Content-Type': 'application/json'},
        keepalive: true, body: JSON.stringify({
          fuente: ficha.dataset.fuente, codigo: ficha.dataset.code
        })
      }).catch(function() {});
    }

    function datosFicha(fuente, it) {
      return ' data-fuente="' + fuente + '" data-code="' + escapeHtml(it.code) + '"';
    }

    async function cargarOpciones() {
      opciones = await pedir('/api/opciones');
      // Descarta lo guardado que ya no existe.
      intereses.rubros = intereses.rubros.filter(function(r) {
        return opciones.rubros.indexOf(r) >= 0;
      });
      renderOpciones($('rubros'), opciones.rubros, deIntereses, 'rubros', cambio);
      var regiones = opciones.regiones.slice();
      intereses.regiones.forEach(function(r) {
        if (regiones.indexOf(r) < 0) regiones.push(r);
      });
      renderOpciones($('regiones'), regiones, deIntereses, 'regiones', cambioRegion);
      pintarComunas();
      renderResumen();
    }

    function actualizar() {
      if ($('searchBtn').getAttribute('aria-disabled') === 'true') return;
      $('conteo').textContent = 'Buscando...';
      buscar();
    }

    async function buscar() {
      clearTimeout(espera);
      var mio = ++turno;  // solo se muestra la respuesta m\u00e1s reciente
      var btn = $('searchBtn');
      btn.setAttribute('aria-disabled', 'true');  // conserva el foco
      try {
        if (!cuentaLista) {
          $('conteo').textContent = 'Cargando tu cuenta...';
          await cargarCuenta();
        }
        if (!opciones) {
          $('conteo').textContent = 'Cargando oportunidades...';
          await cargarOpciones();
        }
        if (!hayIntereses()) {
          if (mio !== turno) return;
          mostrarError('errorBox', '');
          $('resultados').hidden = true;
          $('conteo').textContent = '';  // la guía ya se ve arriba, en el resumen
          $('ver').hidden = true;
          anunciar(GUIA);
          return;
        }
        var data = await pedir('/api/search', {
          method: 'POST',
          headers: {'Content-Type': 'application/json'},
          body: JSON.stringify(intereses)
        });
        if (mio !== turno) return;
        mostrarError('errorBox', '');
        mostrarResultados(data);
        if (document.activeElement === btn) $('filterInput').focus();
        btn.hidden = true;  // los datos cambian solo con cada ingesta
      } catch(err) {
        if (mio !== turno) return;
        btn.hidden = false;
        $('resultados').hidden = true;
        $('conteo').textContent = '';
        mostrarError('errorBox', err.message || 'Error al buscar.');
        pintarVer('No se pudo buscar. Ver detalle');
      } finally {
        if (mio === turno) btn.removeAttribute('aria-disabled');
      }
    }

    function mostrarResultados(data) {
      var lic = data.licitaciones;
      var ca = data.compra_agil;
      rawLic = lic.items;
      rawCA = ca.items;
      caSearchUrl = ca.search_url || '';
      visita.vista = {licitacion: lic.marca, compra_agil: ca.marca};
      guardarVisita();
      $('resultados').hidden = false;
      totales = {lic: lic.total, ca: ca.total};
      var proxima = data.proxima_revision
        ? ' \u00b7 Pr\u00f3xima revisi\u00f3n: ' + data.proxima_revision : '';
      $('fetchedAtLic').textContent =
        lic.fetched_at ? 'Actualizado: ' + lic.fetched_at + proxima : '';
      $('fetchedAtCA').textContent =
        ca.fetched_at ? 'Actualizado: ' + ca.fetched_at + proxima : '';
      mostrarError('errorBoxLic', lic.error);
      mostrarError('errorBoxCA', ca.error);

      var nota = $('caNoteLogin');
      nota.hidden = rawCA.length === 0;
      nota.innerHTML =
        'Cada t\u00edtulo abre la ficha p\u00fablica; para cotizar se requiere ' +
        'iniciar sesi\u00f3n en Mercado P\u00fablico.' + (caSearchUrl
          ? ' <a href="' + escapeHtml(caSearchUrl) +
            '" target="_blank" rel="noopener noreferrer">' +
            'Abrir buscador de Compra Ágil' +
            '<span class="sr-only"> (se abre en otra pestaña)</span></a>' : '');
      pintarRegion();
    }

    // Misma regla que ``en_region`` y ``aparte`` en intereses.py.
    function comunasDe(it) { return intereses.comunas[it.region] || []; }

    function palabras(s) {
      return ' ' + sinTildes(s).replace(/[^\\w\\s]/g, ' ').trim()
        .replace(/\\s+/g, ' ') + ' ';
    }

    // Compra una comuna elegida, o el t\u00edtulo la nombra.
    function enComunas(it) {
      var titulo = palabras(it.nombre);
      return comunasDe(it).some(function(c) {
        c = palabras(c);
        return c === palabras(it.comuna) || titulo.includes(c);
      });
    }

    function deRegion(items) {
      var elegidas = intereses.regiones;
      if (!elegidas.length) return items;
      return items.filter(function(it) {
        if (!it.region) return true;
        if (elegidas.indexOf(it.region) < 0) return false;
        return !comunasDe(it).length || !it.comuna || enComunas(it);
      });
    }

    // De una regi\u00f3n elegida, pero de otra comuna: va plegado, al final.
    function esOtra(it) {
      return comunasDe(it).length > 0 && !!it.comuna && !enComunas(it);
    }

    function tituloOtras() {
      var acotadas = intereses.regiones.filter(function(r) {
        return (intereses.comunas[r] || []).length;
      });
      return 'Otras comunas de ' +
        (acotadas.length === 1 ? nombreCorto(acotadas[0]) : 'tus regiones');
    }

    // No se pudo ubicar en la zona elegida: va al final, en su propio grupo.
    function esAparte(it) {
      if (!intereses.regiones.length) return '';
      if (!it.region) return 'sin_region';
      return comunasDe(it).length && !it.comuna && !enComunas(it) ? 'sin_comuna' : '';
    }

    function pintarRegion() {
      var elegidas = intereses.regiones;
      var lic = deRegion(rawLic).length;
      var ca = deRegion(rawCA).length;
      $('regionResumen').textContent = elegidas.map(function(r) {
        var comunas = intereses.comunas[r] || [];
        return nombreCorto(r) + (comunas.length ? ' (' + comunas.join(', ') + ')' : '');
      }).join(', ') || 'Todas';
      $('badgeLic').textContent = lic;
      $('badgeCA').textContent = ca;
      var licAparte = deRegion(rawLic).filter(esAparte).length;
      var caAparte = deRegion(rawCA).filter(esAparte).length;
      var aparte = licAparte + caAparte;
      var otras = rawLic.filter(esOtra).length + rawCA.filter(esOtra).length;
      $('conteo').textContent = (lic - licAparte) + ' de ' + totales.lic +
        ' licitaciones y ' + (ca - caAparte) + ' de ' + totales.ca +
        ' Compras \u00c1giles coinciden con tus intereses' +
        (elegidas.length ? ' en la zona elegida' : '') +
        (aparte ? ', y ' + aparte + ' m\u00e1s sin ubicaci\u00f3n informada.' : '.') +
        (otras ? ' Hay ' + otras + ' en otras comunas, al final.' : '');
      $('excelBtn').parentNode.hidden = !(lic + ca);
      pintarVer(lic + ca ? 'Ver ' + (lic + ca) +
        (lic + ca === 1 ? ' resultado' : ' resultados')
        : 'Sin resultados. Ver opciones');
      filterList();
    }

    function pintarVer(texto) {
      $('verBtn').textContent = texto;
      $('ver').hidden = false;
    }

    function verResultados() {
      $('intereses').open = false;
      $('intereses').scrollIntoView();
      $('conteo').focus({preventScroll: true});
    }

    function irA(tab) {
      switchTab(tab);
      $(tab === 'lic' ? 'tabLic' : 'tabCA').focus();
    }

    function cambiarIntereses() {
      $('intereses').open = true;
      $('intereses').scrollIntoView();
      $('intereses').querySelector('summary').focus({preventScroll: true});
    }

    // Lista vacía: lleva a la otra pestaña si tiene algo; si no, a cambiar intereses.
    function salidaHtml(otra, nombre, cantidad) {
      return cantidad
        ? '<br><button type="button" class="btn-sec" onclick="irA(\\'' + otra +
          '\\')">Ver ' + nombre + ' (' + cantidad + ')</button>'
        : ' Prueba con otro rubro o agrega una palabra.<br>' +
          '<button type="button" class="btn-sec" onclick="cambiarIntereses()">' +
          'Cambiar mis intereses</button>';
    }

    function switchTab(tab) {
      activeTab = tab;
      ['lic', 'ca'].forEach(function(t) {
        var btn = $(t === 'lic' ? 'tabLic' : 'tabCA');
        btn.setAttribute('aria-pressed', String(t === tab));
        $(t === 'lic' ? 'paneLC' : 'paneCA').hidden = t !== tab;
      });
      $('filterLabel').textContent = tab === 'ca'
        ? 'Filtrar por título, código, organismo, región o comuna'
        : 'Filtrar por título, código, región o comuna';
      filterList();
    }

    function pintarIntereses() {
      renderChips('incluir');
      renderChips('excluir');
      $('montoInput').value = intereses.monto_min || '';
      $('soloCA').open = intereses.monto_min > 0;
      $('intereses').open = !hayIntereses();
      $('intereses').hidden = false;
      renderResumen();
    }

    function iniciar() {
      ['incluir', 'excluir'].forEach(function(campo) {
        $(campo + 'Input').onkeydown = function(ev) {
          if (ev.key === 'Enter') { ev.preventDefault(); agregar(campo); }
        };
      });
      $('montoInput').oninput = function() {
        var n = Math.floor(Number(this.value));
        intereses.monto_min = Number.isSafeInteger(n) && n > 0 ? n : 0;
        cambio();
      };
      if (CUENTA) {
        // Editar antes de cargar la cuenta borraría lo guardado.
        $('intereses').hidden = true;
        $('resultados').addEventListener('click', alPresionar);
        $('resultados').addEventListener('auxclick', alPresionar);
        window.addEventListener('pagehide', guardar);
      } else {
        $('guardado').textContent = 'Se guarda solo en este navegador.';
        pintarIntereses();
      }
      document.addEventListener('visibilitychange', function() {
        if (document.hidden && visita.vista.licitacion) guardarVisita();
      });
      buscar();
    }

    // "adquisicion" encuentra "ADQUISICI\u00d3N", igual que los intereses.
    function sinTildes(s) {
      return (s || '').toLowerCase().normalize('NFD').replace(/[\\u0300-\\u036f]/g, '');
    }

    function filterList() {
      var inputEl = document.getElementById('filterInput');
      var q = sinTildes(inputEl ? inputEl.value : '').trim();
      if (activeTab === 'lic') { renderLic(q); } else { renderCA(q); }
    }

    function escapeHtml(s) {
      if (!s) return '';
      return s.replace(/&/g,'&amp;').replace(/</g,'&lt;')
              .replace(/>/g,'&gt;').replace(/"/g,'&quot;')
              .replace(/'/g,'&#039;');
    }

    function cierreHtml(it) {
      var rel = it.relative || '';
      if (rel.indexOf('en ') === 0) rel = 'cierra ' + rel;
      return '<p class="cierre' + (it.is_urgent ? ' urgente' : '') + '">' + (rel
        ? '<strong>' + rel.charAt(0).toUpperCase() + rel.slice(1) + '</strong>' +
          '<span>' + escapeHtml(it.cierre_fmt) + '</span>'
        : '<strong>' + escapeHtml(it.cierre_fmt) + '</strong>') + '</p>';
    }

    function tarjetaHtml(fuente, it, href, textoCopiar, valor) {
      var nombre = escapeHtml(it.nombre);
      return '<li class="card"><h4 class="card-title">' +
        (esNueva(fuente, it) ? '<span class="nueva">Nueva</span> ' : '') + (href
        ? '<a href="' + escapeHtml(href) +
          '" target="_blank" rel="noopener noreferrer"' + datosFicha(fuente, it) +
          '>' + nombre +
          '<span class="sr-only"> (se abre en otra pestaña)</span></a>'
        : nombre) + '</h4>' + cierreHtml(it) +
        (it.datos ? '<p>' + escapeHtml(it.datos) + '</p>' : '') +
        (it.coincide ? '<p class="coincide">Coincide con: <span>' +
          escapeHtml(it.coincide) + '</span></p>' : '') +
        '<div class="pie"><p class="muted">Código ' + escapeHtml(it.code) + '</p>' +
        '<div class="acciones">' + opinionHtml(fuente, it) +
        '<button type="button" class="btn-sec" data-val="' + escapeHtml(valor) +
        '" data-texto="' + textoCopiar + '" aria-label="' + textoCopiar + ': ' +
        nombre + '" onclick="copyText(this)">' + textoCopiar + '</button></div></div>' +
        '<p class="card-error" role="alert"></p></li>';
    }

    // En el orden de la lista, que ya viene por cierre.
    var GRUPOS = [
      ['hoy', 'Cierran hoy'], ['semana', 'Pr\u00f3ximos 7 d\u00edas'],
      ['despues', 'M\u00e1s adelante'], ['sin_fecha', 'Sin fecha de cierre'],
      ['sin_comuna', 'Sin comuna informada'], ['sin_region', 'Sin región informada']
    ];

    function pintarLista(id, todos, visibles, q, vacio, html) {
      $('filtrados').textContent = q && todos.length
        ? visibles.length + ' de ' + todos.length + ' resultados' : '';
      var otras = visibles.filter(esOtra);
      var propias = visibles.filter(function(it) { return !esOtra(it); });
      $(id).innerHTML = (propias.length
        ? GRUPOS.map(function(g) {
            var deGrupo = propias.filter(function(it) {
              return (esAparte(it) || it.grupo) === g[0];
            });
            return deGrupo.length ? '<h3 class="grupo">' + g[1] +
              ' <span class="muted">(' + deGrupo.length + ')</span></h3>' +
              '<ul class="list" role="list">' + deGrupo.map(html).join('') + '</ul>'
              : '';
          }).join('')
        : '<p class="empty-state muted">' +
          (!q || !todos.length ? vacio : otras.length
            ? 'Solo hay coincidencias en otras comunas.'
            : 'Ningún resultado coincide con el filtro.') +
          '</p>') + (otras.length
        ? '<details class="sub otras"' + (q ? ' open' : '') + '><summary>' +
          escapeHtml(tituloOtras()) + ' <span class="muted">(' + otras.length +
          ')</span></summary><ul class="list" role="list">' +
          otras.map(html).join('') + '</ul></details>'
        : '');
    }

    function renderLic(q) {
      var lista = deRegion(rawLic).concat(rawLic.filter(esOtra));
      var visibles = lista.filter(function(it) {
        return !q || sinTildes(it.nombre).includes(q) ||
               sinTildes(it.datos).includes(q) ||
               sinTildes(it.code).includes(q);
      });
      pintarLista('resultsLic', lista, visibles, q, (rawLic.length
        ? 'No hay licitaciones en la zona elegida.'
        : 'Hoy no hay licitaciones abiertas para tus intereses.') +
        salidaHtml('ca', 'Compra \u00c1gil', deRegion(rawCA).length), function(it) {
          return tarjetaHtml('licitacion', it, it.url, 'Copiar enlace', it.url);
        });
    }

    function renderCA(q) {
      var lista = deRegion(rawCA).concat(rawCA.filter(esOtra));
      var visibles = lista.filter(function(it) {
        return !q || sinTildes(it.nombre).includes(q) ||
               sinTildes(it.datos).includes(q) ||
               sinTildes(it.code).includes(q);
      });
      pintarLista('resultsCA', lista, visibles, q, (rawCA.length
        ? 'No hay Compras \u00c1giles en la zona elegida.'
        : 'Hoy no hay Compras \u00c1giles abiertas para tus intereses.') +
        salidaHtml('lic', 'Licitaciones', deRegion(rawLic).length), function(it) {
          return tarjetaHtml(
            'compra_agil', it, it.url || caSearchUrl, 'Copiar código', it.code);
        });
    }

    async function copyText(btn) {
      var text = btn.dataset.val;
      var ok = false;
      if (navigator.clipboard && navigator.clipboard.writeText) {
        try {
          await navigator.clipboard.writeText(text);
          ok = true;
        } catch(e) {}
      }
      if (!ok) {
        try {
          var ta = document.createElement('textarea');
          ta.value = text;
          ta.style.position = 'fixed';
          ta.style.opacity = '0';
          document.body.appendChild(ta);
          ta.select();
          ok = document.execCommand('copy');
          document.body.removeChild(ta);
          btn.focus();
        } catch(e) {}
      }
      if (ok) {
        btn.textContent = '¡Copiado!';
        anunciar('Copiado: ' + text);
        setTimeout(function() {
          btn.textContent = btn.dataset.texto;
          anunciar('');  // permite anunciar otra copia igual
        }, 2000);
      } else {
        prompt('Copia el texto:', text);
      }
    }

    iniciar();
  </script>
</body>
</html>"""

INDEX_HTML = _HTML_HEAD + "\n" + _HTML_BODY + "\n" + _HTML_SCRIPT


@app.get("/", response_class=HTMLResponse)
def index(request: Request, aviso: str | None = None) -> HTMLResponse:
    """Página principal, o la de acceso si hay login y falta la sesión."""
    cfg_login = config_login()
    usuario = leer_usuario(request) if cfg_login else None
    pagina = pagina_login(cfg_login, aviso) if cfg_login and not usuario else INDEX_HTML
    cuenta = (
        '<button type="button" id="salirBtn" class="btn-sec" onclick="salir()">'
        "Salir</button>"
        if usuario
        else ""
    )
    has_logo = get_logo_exists()
    favicon_tag = (
        '<link rel="icon" type="image/png" href="/assets/favicon.png">'
        if has_logo
        else ""
    )
    logo_img = (
        '<img src="/assets/mapache64px.png" srcset="/assets/mapache.png 2x" alt=""'
        ' class="logo" width="64" height="64">'
        if has_logo
        else ""
    )
    html = (
        pagina.replace("{favicon_tag}", favicon_tag)
        .replace("{logo_img}", logo_img)
        .replace("{tema_script}", _TEMA_SCRIPT)
        .replace("{tema_boton}", _TEMA_BOTON)
        .replace("{pie}", _HTML_PIE)
        .replace("{style}", _HTML_STYLE)
        .replace("{mi_cuenta}", _HTML_MI_CUENTA if usuario else "")
        .replace("{telegram}", _HTML_TELEGRAM if nombre_bot() else "")
        .replace("{con_cuenta}", "true" if usuario else "false")
        .replace("{cuenta}", cuenta)
        .replace("{correo}", escape(usuario.correo) if usuario else "")
    )
    headers = {"Cache-Control": "no-store", "X-Frame-Options": "DENY"}
    if cfg_login and cfg_login.segura:
        headers["Strict-Transport-Security"] = "max-age=31536000"
    return HTMLResponse(html, headers=headers)


def _catalogos() -> dict[str, Catalogo]:
    """Lee ambas fuentes de la base; las relee solo si hubo una ingesta nueva."""
    global _CACHE

    if _CACHE is not None and time.monotonic() - _CACHE[0] < CACHE_TTL_SECONDS:
        return _CACHE[2]

    ahora = _ahora().astimezone(UTC)
    recientes = (ahora - timedelta(days=DIAS_RECIENTES)).isoformat()
    database_url = os.environ.get("DATABASE_URL", "").strip()
    with closing(connect(database_url, Path("state.db"))) as conn:
        marca = marca_ingesta(conn)
        if _CACHE is not None and _CACHE[1] == marca:
            _CACHE = (time.monotonic(), marca, _CACHE[2])
            return _CACHE[2]
        datos = {
            fuente: listar_abiertos(
                conn, fuente, now=ahora.isoformat(), recientes=recientes
            )
            for fuente in ("licitacion", "compra_agil")
        }
    if all(cat.actualizado for cat in datos.values()):
        _CACHE = (time.monotonic(), marca, datos)
    return datos


def _milis(dt: datetime | None) -> int | None:
    """Instante como lo compara el navegador."""
    return int(dt.timestamp() * 1000) if dt else None


def _resultado(
    cat: Catalogo, coincide: Callable[[ItemGuardado], str | None], now_dt: datetime
) -> dict[str, Any]:
    """Filtra un catálogo con ``coincide`` (la frase o ``None``) para la página."""
    total = 0
    items = []
    for it in cat.items:
        info = format_cierre_info(it.cierre, now_dt=now_dt)
        if info["is_closed"]:  # cerró mientras estaba en caché
            continue
        total += 1
        if frase := coincide(it):
            items.append(
                {
                    "code": it.code,
                    "nombre": it.nombre,
                    "url": it.url,
                    "datos": it.datos,
                    "region": it.region,
                    "comuna": it.comuna,
                    "cierre_fmt": info["cierre_fmt"],
                    "relative": info["relative"],
                    "is_urgent": info["is_urgent"],
                    "grupo": info["grupo"],
                    "coincide": frase,
                    "visto": _milis(it.visto),
                }
            )
    return {
        "total": total,
        "matched": len(items),
        "fetched_at": format_santiago_now(cat.actualizado) if cat.actualizado else "",
        "marca": _milis(cat.actualizado),
        "items": items,
        "error": None if cat.actualizado else SIN_DATOS,
    }


def _leer_config() -> AppConfig:
    """Configuración vigente; también carga .env (``DATABASE_URL``)."""
    try:
        return load_config(require_secrets=False)
    except ConfigError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from None


def _leer_catalogos() -> dict[str, Catalogo]:
    """``_catalogos`` con un error legible y sin credenciales."""
    try:
        return _catalogos()
    except Exception as exc:  # noqa: BLE001
        # Solo el tipo: el texto del error puede incluir la URL con la contraseña.
        logger.error("Error al leer la base de datos: %s", type(exc).__name__)
        raise HTTPException(
            status_code=502,
            detail="No se pudo leer la base de datos. Intenta de nuevo.",
        ) from None


@app.get("/api/opciones", dependencies=[Depends(exigir_usuario)])
def opciones() -> dict[str, Any]:
    """Rubros sugeridos, y regiones y comunas presentes en lo abierto."""
    cfg = _leer_config()
    catalogos = _leer_catalogos().values()
    comunas: dict[str, dict[str, str]] = {}
    for cat in catalogos:
        for it in cat.items:
            if it.region and it.comuna:
                # "Diego De Almagro" y "Diego de Almagro" son una sola opción.
                de_region = comunas.setdefault(it.region, {})
                de_region.setdefault(normalize(it.comuna), it.comuna)
    return {
        "rubros": [p.nombre for p in cfg.perfiles],
        "regiones": sorted(
            {it.region for cat in catalogos for it in cat.items if it.region}
        ),
        "comunas": {r: [c for _, c in sorted(cs.items())] for r, cs in comunas.items()},
    }


@app.post("/api/search")
def search(
    quien: Annotated[Identidad | None, Depends(exigir_usuario)],
    tareas: BackgroundTasks,
    intereses: Intereses | None = None,
) -> dict[str, Any]:
    """Busca lo abierto que coincide con ``intereses`` (sin ellos, el principal)."""
    anotar_busqueda(quien, tareas)
    cfg = _leer_config()
    datos = _leer_catalogos()
    if intereses is None:
        intereses = Intereses(rubros=[cfg.perfiles[0].nombre])
    coincide = filtros(cfg, intereses)
    now_dt = _ahora()
    return {
        "licitaciones": _resultado(datos["licitacion"], coincide["licitacion"], now_dt),
        "compra_agil": {
            **_resultado(datos["compra_agil"], coincide["compra_agil"], now_dt),
            "search_url": cfg.compra_agil.search_url,
        },
        "proxima_revision": proxima_revision(now_dt),
    }


@app.post("/api/excel", dependencies=[Depends(exigir_usuario)])
def descargar_excel(intereses: Intereses) -> Response:
    """Lo mismo que muestra la búsqueda, en una planilla. Sale de la caché."""
    coincide = filtros(_leer_config(), intereses)
    datos = _leer_catalogos()
    now_dt = _ahora()
    novedades = [
        (fuente, it)
        for fuente, cat in datos.items()
        for it in cat.items
        if not (it.cierre and it.cierre < now_dt) and coincide[fuente](it)
    ]
    fechas = [cat.actualizado for cat in datos.values() if cat.actualizado]
    actualizado = format_santiago_now(min(fechas)) if fechas else "sin fecha"
    return Response(
        armar_excel(novedades, intereses, actualizado),
        media_type=TIPO_XLSX,
        headers={
            "Cache-Control": "no-store",
            "Content-Disposition": (
                f'attachment; filename="mapache-{now_dt:%Y-%m-%d}.xlsx"'
            ),
        },
    )


def exigir_publicable() -> None:
    """Para Vercel, que no pasa por ``main``: sin protección, no arranca."""
    cfg = leer_auth_config()
    if cfg is None or not cfg.segura:
        raise ConfigError(
            "Publicar la web requiere SUPABASE_URL, SUPABASE_PUBLISHABLE_KEY y "
            "MAPACHE_URL con https://."
        )
    if not os.environ.get("DATABASE_URL", "").strip():
        raise ConfigError("Publicar la web requiere DATABASE_URL (Supabase).")


def _direccion() -> tuple[str, int]:
    """Host y puerto: abierta a la red solo con login, HTTPS y base remota."""
    cfg = leer_auth_config()
    if cfg is None or not cfg.segura:
        return "127.0.0.1", 8000
    if not os.environ.get("DATABASE_URL", "").strip():
        raise ConfigError("Publicar la web requiere DATABASE_URL (Supabase).")
    puerto = os.environ.get("PORT", "").strip() or "8000"
    if not puerto.isdecimal():
        raise ConfigError("PORT debe ser un número.")
    return "0.0.0.0", int(puerto)


def main() -> None:
    """Punto de entrada para `python -m mapache.web`."""
    import uvicorn

    load_dotenv()
    try:
        host, port = _direccion()
    except ConfigError as exc:
        raise SystemExit(f"No se puede iniciar la web: {exc}") from None
    # Sin registro de accesos: la vuelta de Google trae un código en la dirección.
    uvicorn.run("mapache.web:app", host=host, port=port, reload=False, access_log=False)


if __name__ == "__main__":
    main()
