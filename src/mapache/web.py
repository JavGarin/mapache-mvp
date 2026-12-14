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
from datetime import UTC, datetime
from html import escape
from pathlib import Path
from typing import Annotated, Any
from zoneinfo import ZoneInfo

from fastapi import BackgroundTasks, Depends, FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles

from mapache.auth import Identidad, leer_auth_config
from mapache.config import AppConfig, ConfigError, load_config, load_dotenv
from mapache.login import (
    config_login,
    exigir_usuario,
    leer_usuario,
    pagina_login,
)
from mapache.login import router as login_router
from mapache.matcher import matches, normalize
from mapache.mis_datos import Intereses, anotar_busqueda
from mapache.mis_datos import router as mis_datos_router
from mapache.store import Catalogo, ItemGuardado, connect, listar_abiertos

logger = logging.getLogger(__name__)

CACHE_TTL_SECONDS = 300  # 5 minutos
TZ_SANTIAGO = ZoneInfo("America/Santiago")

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

# (instante monotónico de lectura, catálogo por fuente)
_CACHE: tuple[float, dict[str, Catalogo]] | None = None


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
    - relative: "cierra hoy", "cierra mañana", "en N días", "cerrada" o None
    - is_closed: bool
    - is_urgent: bool (True si cierra en menos de 24 horas y no está cerrada)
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
        }

    # Diferencia por fechas calendario en zona Santiago
    days_diff = (cierre_dt.date() - now.date()).days

    if days_diff == 0:
        relative = "cierra hoy"
    elif days_diff == 1:
        relative = "cierra mañana"
    else:
        relative = f"en {days_diff} días"

    is_urgent = total_seconds < 86400  # < 24 h

    return {
        "cierre_fmt": cierre_fmt,
        "relative": relative,
        "is_closed": False,
        "is_urgent": is_urgent,
    }


_HTML_STYLE = """
    :root {
      --bg: #f8fafc; --card-bg: #ffffff; --text: #0f172a;
      --text-muted: #475569; --border: #e2e8f0; --primary: #0369a1;
      --primary-hover: #075985; --tag-bg: #f1f5f9; --link: #0369a1;
      --urgent-bg: #fff1f2; --urgent-text: #9f1239;
      --urgent-border: #fecdd3; --on-primary: #ffffff; --campo: #64748b;
    }
    @media (prefers-color-scheme: dark) {
      :root {
        --bg: #090d16; --card-bg: #131b2e; --text: #f1f5f9;
        --text-muted: #94a3b8; --border: #1e293b; --primary: #38bdf8;
        --primary-hover: #0ea5e9; --tag-bg: #1e293b; --link: #38bdf8;
        --urgent-bg: #4c0519; --urgent-text: #ffe4e6;
        --urgent-border: #9f1239; --on-primary: #082f49; --campo: #94a3b8;
      }
    }
    * { box-sizing: border-box; margin: 0; padding: 0; }
    body {
      font-family: system-ui, -apple-system, sans-serif;
      background: var(--bg); color: var(--text);
      line-height: 1.5; padding: 24px 16px;
      display: flex; justify-content: center;
    }
    .container { width: 100%; max-width: 900px; }
    header {
      display: flex; align-items: center;
      justify-content: space-between; flex-wrap: wrap;
      gap: 16px; margin-bottom: 20px; padding-bottom: 16px;
      border-bottom: 1px solid var(--border);
    }
    .brand { display: flex; align-items: center; gap: 14px; }
    .logo {
      width: 48px; height: 48px;
      image-rendering: pixelated;
      image-rendering: -moz-crisp-edges;
      image-rendering: crisp-edges;
    }
    h1 { font-size: 1.5rem; font-weight: 700; letter-spacing: -0.02em; }
    button.btn-primary {
      background: var(--primary); color: var(--on-primary); border: none;
      padding: 8px 18px; border-radius: 6px; font-size: 0.95rem;
      font-weight: 600; cursor: pointer;
      display: inline-flex; align-items: center; gap: 6px;
      transition: background 0.15s ease;
    }
    button.btn-primary:hover:not(:disabled) { background: var(--primary-hover); }
    button:disabled { opacity: 0.6; cursor: not-allowed; }
    .tabs {
      display: flex; border-bottom: 2px solid var(--border);
      margin-bottom: 16px;
    }
    .tab-btn {
      background: none; border: none; padding: 8px 18px;
      font-size: 0.95rem; font-weight: 600; color: var(--text-muted);
      cursor: pointer; border-bottom: 2px solid transparent;
      margin-bottom: -2px; transition: color 0.15s, border-color 0.15s;
    }
    .tab-btn.active { color: var(--primary); border-bottom-color: var(--primary); }
    .tab-badge {
      background: var(--tag-bg); color: var(--text-muted);
      border: 1px solid var(--border); border-radius: 4px;
      font-size: 0.7rem; padding: 1px 5px; margin-left: 4px;
    }
    .toolbar {
      display: flex; align-items: center; gap: 12px; margin-bottom: 16px;
    }
    .search-input {
      flex: 1; padding: 8px 14px; border-radius: 6px;
      border: 1px solid var(--campo); background: var(--card-bg);
      color: var(--text); font-size: 0.95rem; min-width: 0;
    }
    [hidden] { display: none !important; }
    :focus-visible { outline: 3px solid var(--primary); outline-offset: 2px; }
    .sr-only {
      position: absolute; width: 1px; height: 1px;
      overflow: hidden; clip-path: inset(50%); white-space: nowrap;
    }
    .muted { color: var(--text-muted); font-size: 0.875rem; }
    .info-note a { color: var(--link); font-weight: 600; }
    .panel {
      background: var(--card-bg); border: 1px solid var(--border);
      border-radius: 8px; padding: 14px 18px; margin-bottom: 16px;
    }
    summary { cursor: pointer; }
    summary h2 { display: inline; font-size: 1.1rem; margin-right: 8px; }
    .panel form { display: grid; gap: 16px; margin-top: 14px; }
    fieldset { border: none; min-width: 0; }
    legend, .panel label { font-weight: 600; font-size: 0.9rem; }
    .panel .opciones label {
      display: inline-flex; align-items: center; gap: 8px;
      min-height: 36px; padding: 4px 12px; font-weight: 400;
      border: 1px solid var(--campo); border-radius: 18px; cursor: pointer;
    }
    .panel .opciones label:has(:checked) {
      border-color: var(--primary); background: var(--tag-bg); font-weight: 600;
    }
    .opciones { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 8px; }
    .opciones input { accent-color: var(--primary); width: 16px; height: 16px; }
    .campos {
      display: grid; gap: 16px;
      grid-template-columns: repeat(auto-fit, minmax(min(100%, 260px), 1fr));
    }
    .fila { display: flex; gap: 8px; margin-top: 6px; }
    .panel input:not([type=checkbox]) {
      flex: 1; min-width: 0; padding: 8px 12px; border-radius: 6px;
      border: 1px solid var(--campo); background: var(--bg);
      color: var(--text); font: inherit; font-size: 0.95rem;
    }
    ::placeholder { color: var(--text-muted); opacity: 1; }
    .sub { border-top: 1px solid var(--border); padding-top: 12px; }
    .sub > summary { font-weight: 600; font-size: 0.9rem; }
    .sub > *:not(summary) { margin-top: 10px; }
    .sub > label { display: block; margin-bottom: 6px; }
    .btn-sec {
      background: var(--tag-bg); color: var(--text); font: inherit;
      font-size: 0.9rem; border: 1px solid var(--campo);
      border-radius: 6px; padding: 8px 12px; cursor: pointer;
    }
    .chips { list-style: none; display: flex; flex-wrap: wrap; gap: 6px; }
    .chips:not(:empty) { margin-top: 8px; }
    .chips li {
      display: inline-flex; align-items: center; gap: 4px;
      background: var(--tag-bg); border-radius: 14px;
      padding: 2px 4px 2px 12px; font-size: 0.875rem; word-break: break-word;
    }
    .chips button {
      background: none; border: none; color: var(--text); cursor: pointer;
      width: 24px; height: 24px; border-radius: 12px; font-size: 1.1rem;
    }
    .cuenta { display: flex; align-items: center; gap: 12px; min-width: 0; }
    .cuenta .muted { overflow-wrap: anywhere; }
    .pie {
      display: flex; flex-wrap: wrap; gap: 8px;
      align-items: center; justify-content: space-between;
    }
    .conteo { margin-bottom: 16px; font-weight: 600; }
    .status-bar {
      display: flex; justify-content: space-between;
      align-items: center; flex-wrap: wrap; gap: 8px;
      font-size: 0.875rem; color: var(--text-muted); margin-bottom: 16px;
    }
    .error-box {
      background: #fef2f2; color: #991b1b; border: 1px solid #fecaca;
      padding: 12px 16px; border-radius: 6px; margin-bottom: 16px;
      font-size: 0.9rem; display: none;
    }
    @media (prefers-color-scheme: dark) {
      .error-box {
        background: #450a0a; color: #fca5a5; border-color: #7f1d1d;
      }
    }
    .info-note {
      background: var(--tag-bg); color: var(--text-muted);
      border: 1px solid var(--border); padding: 8px 14px;
      border-radius: 6px; font-size: 0.82rem; margin-bottom: 12px;
    }
    .source-note {
      color: var(--text-muted); font-size: 0.78rem;
      text-align: center; margin: 24px 0 8px;
    }
    .list { display: flex; flex-direction: column; gap: 10px; }
    .card {
      background: var(--card-bg); border: 1px solid var(--border);
      border-radius: 8px; padding: 14px 18px;
      display: flex; flex-direction: column; gap: 8px;
      transition: border-color 0.15s ease;
    }
    .card.urgent {
      border-color: var(--urgent-border); background: var(--urgent-bg);
    }
    .card-title {
      font-size: 1rem; font-weight: 600; color: var(--link);
      text-decoration: none; word-break: break-word;
    }
    .card-title:hover { text-decoration: underline; }
    .card-title-plain {
      font-size: 1rem; font-weight: 600; color: var(--text);
      word-break: break-word;
    }
    .card-datos { font-size: 0.9rem; word-break: break-word; }
    .card-meta {
      display: flex; flex-wrap: wrap; align-items: center; gap: 12px;
      font-size: 0.825rem; color: var(--text-muted);
    }
    .badge-urgent {
      background: var(--urgent-border); color: var(--urgent-text);
      padding: 2px 8px; border-radius: 4px;
      font-weight: 600; font-size: 0.75rem;
    }
    .badge-relative {
      background: var(--tag-bg); color: var(--text);
      padding: 2px 8px; border-radius: 4px;
      font-size: 0.75rem; border: 1px solid var(--border);
    }
    .btn-copy {
      background: transparent; color: var(--text-muted);
      border: 1px solid var(--border); padding: 3px 8px;
      border-radius: 4px; font-size: 0.75rem; cursor: pointer;
      display: inline-flex; align-items: center; gap: 4px;
      margin-left: auto; transition: all 0.15s ease;
    }
    #miCuenta { margin-top: 24px; }
    .opinion { display: inline-flex; gap: 6px; }
    .opinion button {
      background: transparent; color: var(--text); font: inherit;
      border: 1px solid var(--campo); border-radius: 14px;
      min-height: 28px; padding: 2px 10px; cursor: pointer;
    }
    .opinion button[aria-pressed=true] {
      background: var(--primary); border-color: var(--primary);
      color: var(--on-primary); font-weight: 600;
    }
    .btn-copy:hover {
      background: var(--tag-bg); color: var(--text);
      border-color: var(--text-muted);
    }
    .empty-state {
      text-align: center; padding: 48px 16px;
      color: var(--text-muted); font-size: 0.95rem;
    }
"""

_HTML_HEAD = """\
<!DOCTYPE html>
<html lang="es">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>Mapache \u2014 Oportunidades en Mercado P\u00fablico</title>
  {favicon_tag}
  <style>{style}</style>
</head>"""

_HTML_BODY = """\
<body>
  <div class="container">
    <header>
      <div class="brand">
        {logo_img}
        <h1>Mapache</h1>
      </div>
      <button id="searchBtn" type="button" class="btn-primary"
              onclick="buscar()">Actualizar</button>
      {cuenta}
    </header>

    <details id="intereses" class="panel">
      <summary>
        <h2>Mis intereses</h2>
        <span id="resumen" class="muted"></span>
      </summary>
      <form id="interesesForm" onsubmit="return false">
        <fieldset>
          <legend>Rubros</legend>
          <div id="rubros" class="opciones"></div>
        </fieldset>

        <div class="campos">
          <div>
            <label for="incluirInput">Buscar tambi\u00e9n estas palabras</label>
            <div class="fila">
              <input type="text" id="incluirInput" maxlength="80"
                     placeholder="Ej.: gasfiter\u00eda">
              <button type="button" class="btn-sec" onclick="agregar('incluir')"
                      aria-label="Agregar palabra a buscar">Agregar</button>
            </div>
            <ul id="incluirLista" class="chips"></ul>
          </div>
          <div>
            <label for="excluirInput">Ocultar si contiene</label>
            <div class="fila">
              <input type="text" id="excluirInput" maxlength="80"
                     placeholder="Ej.: arriendo">
              <button type="button" class="btn-sec" onclick="agregar('excluir')"
                      aria-label="Agregar palabra a ocultar">Agregar</button>
            </div>
            <ul id="excluirLista" class="chips"></ul>
          </div>
        </div>

        <details id="soloCA" class="sub">
          <summary>Regi\u00f3n y monto (solo Compra \u00c1gil)</summary>
          <p class="muted">Las licitaciones no informan estos datos en el listado.
            Las Compras \u00c1giles que no los traen se muestran igual.</p>
          <fieldset>
            <legend>Regiones (ninguna marcada = todas)</legend>
            <div id="regiones" class="opciones"></div>
          </fieldset>
          <label for="montoInput">Monto m\u00ednimo en pesos</label>
          <input type="number" id="montoInput" min="0" step="1" inputmode="numeric"
                 placeholder="0">
        </details>

        <div class="pie">
          <p id="guardado" class="muted" role="status"></p>
          <button type="button" id="limpiarBtn" class="btn-sec"
                  onclick="limpiar()">Limpiar todo</button>
        </div>
      </form>
    </details>

    <p id="conteo" class="conteo" role="status" aria-live="polite"></p>
    <div id="errorBox" class="error-box" role="alert"></div>

    <div id="resultados" hidden>
      <div class="tabs" role="group" aria-label="Fuente">
        <button type="button" class="tab-btn active" id="tabLic" aria-pressed="true"
                onclick="switchTab('lic')">Licitaciones
          <span class="tab-badge" id="badgeLic">0</span></button>
        <button type="button" class="tab-btn" id="tabCA" aria-pressed="false"
                onclick="switchTab('ca')">Compra \u00c1gil
          <span class="tab-badge" id="badgeCA">0</span></button>
      </div>

      <div class="toolbar">
        <label for="filterInput" class="sr-only">Filtrar los resultados</label>
        <input type="text" id="filterInput" class="search-input"
               placeholder="Filtrar por t\u00edtulo o c\u00f3digo..."
               oninput="filterList()">
      </div>

      <div id="paneLC">
        <div class="status-bar"><span id="fetchedAtLic"></span></div>
        <div id="errorBoxLic" class="error-box" role="alert"></div>
        <div id="resultsLic" class="list"></div>
      </div>

      <div id="paneCA" hidden>
        <div class="status-bar"><span id="fetchedAtCA"></span></div>
        <div id="errorBoxCA" class="error-box" role="alert"></div>
        <div class="info-note" id="caNoteLogin" hidden></div>
        <div id="resultsCA" class="list"></div>
      </div>
    </div>
    {mi_cuenta}
    <p class="source-note">Fuente: Direcci\u00f3n ChileCompra</p>
  </div>"""

_HTML_MI_CUENTA = """\
<details id="miCuenta" class="panel" hidden>
      <summary><h2>Mi cuenta</h2></summary>
      <form onsubmit="return false">
        <div>
          <label for="empresaInput">Nombre de tu empresa (opcional)</label>
          <div class="fila">
            <input type="text" id="empresaInput" maxlength="120"
                   autocomplete="organization">
          </div>
        </div>
        <p class="muted">Guardamos tu correo, tus intereses y opiniones, y cuándo
          entras, buscas o abres una ficha, para evaluar el piloto.</p>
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
    var cuentaLista = !CUENTA;
    var opiniones = {};
    var porGuardar = false;
    var esperaGuardar = null;
    var colaGuardar = Promise.resolve();
    var rawLic = [];
    var rawCA = [];
    var activeTab = 'lic';
    var caSearchUrl = '';
    var turno = 0;
    var espera = null;
    var opciones = null;
    var intereses = CUENTA ? normalizar({}) : leerIntereses();

    function $(id) { return document.getElementById(id); }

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
      return {
        rubros: lista(d.rubros), incluir: lista(d.incluir),
        excluir: lista(d.excluir), regiones: lista(d.regiones),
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

    function cambio() {
      if (CUENTA) guardarPronto();
      else try { localStorage.setItem(CLAVE, JSON.stringify(intereses)); } catch(e) {}
      renderResumen();
      clearTimeout(espera);
      espera = setTimeout(buscar, 250);
    }

    function limpiar() {
      intereses = {
        rubros: [], incluir: [], excluir: [], regiones: [], monto_min: 0,
        empresa: intereses.empresa
      };
      document.querySelectorAll('#interesesForm input').forEach(function(el) {
        if (el.type === 'checkbox') el.checked = false;
        else el.value = '';
      });
      $('filterInput').value = '';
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
        : 'Sin definir';
    }

    function renderOpciones(id, nombres, campo) {
      var el = $(id);
      el.textContent = '';
      nombres.forEach(function(nombre) {
        var label = document.createElement('label');
        var input = document.createElement('input');
        input.type = 'checkbox';
        input.checked = intereses[campo].indexOf(nombre) >= 0;
        input.onchange = function() {
          intereses[campo] = intereses[campo].filter(function(x) {
            return x !== nombre;
          });
          if (input.checked) intereses[campo].push(nombre);
          cambio();
        };
        label.appendChild(input);
        label.appendChild(document.createTextNode(nombre));
        el.appendChild(label);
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
        cambio();
      }
    }

    function mostrarError(id, texto) {
      $(id).textContent = texto || '';
      $(id).style.display = texto ? 'block' : 'none';
    }

    async function pedir(url, init) {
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
      return resp.json();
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
      return '<span class="opinion">' + [true, false].map(function(sirve) {
        var texto = sirve ? 'Me sirve' : 'No me sirve';
        return '<button type="button" data-fuente="' + fuente + '" data-code="' +
          escapeHtml(it.code) + '" data-sirve="' + sirve + '" aria-pressed="' +
          (actual === sirve) + '" aria-label="' + texto + ': ' +
          escapeHtml(it.nombre) + '">' + texto + '</button>';
      }).join('') + '</span>';
    }

    async function opinar(btn) {
      var grupo = btn.parentNode;
      if (grupo.dataset.ocupado) return;
      grupo.dataset.ocupado = '1';
      var clave = btn.dataset.fuente + ' ' + btn.dataset.code;
      var antes = opiniones[clave];
      var elegida = btn.dataset.sirve === 'true';
      function pintar(valor) {
        opiniones[clave] = valor;
        grupo.querySelectorAll('button').forEach(function(b) {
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
        mostrarError('errorBox', '');
      } catch(err) {
        pintar(antes);
        mostrarError('errorBox', 'No se guardó tu opinión. ' + err.message);
      }
      delete grupo.dataset.ocupado;
    }

    function alPresionar(ev) {
      var btn = ev.target.closest('.opinion button');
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
      renderOpciones('rubros', opciones.rubros, 'rubros');
      var regiones = opciones.regiones.slice();
      intereses.regiones.forEach(function(r) {
        if (regiones.indexOf(r) < 0) regiones.push(r);
      });
      renderOpciones('regiones', regiones, 'regiones');
      renderResumen();
    }

    async function buscar() {
      clearTimeout(espera);
      var mio = ++turno;  // solo se muestra la respuesta m\u00e1s reciente
      var btn = $('searchBtn');
      btn.disabled = true;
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
          $('conteo').textContent =
            'Elige un rubro o agrega una palabra para ver oportunidades.';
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
      } catch(err) {
        if (mio !== turno) return;
        $('resultados').hidden = true;
        $('conteo').textContent = '';
        mostrarError('errorBox', err.message || 'Error al buscar.');
      } finally {
        if (mio === turno) btn.disabled = false;
      }
    }

    function mostrarResultados(data) {
      var lic = data.licitaciones;
      var ca = data.compra_agil;
      rawLic = lic.items;
      rawCA = ca.items;
      caSearchUrl = ca.search_url || '';
      $('resultados').hidden = false;
      $('conteo').textContent = lic.matched + ' de ' + lic.total +
        ' licitaciones y ' + ca.matched + ' de ' + ca.total +
        ' Compras \u00c1giles coinciden con tus intereses.';
      $('badgeLic').textContent = lic.matched;
      $('badgeCA').textContent = ca.matched;
      $('fetchedAtLic').textContent =
        lic.fetched_at ? 'Actualizado: ' + lic.fetched_at : '';
      $('fetchedAtCA').textContent =
        ca.fetched_at ? 'Actualizado: ' + ca.fetched_at : '';
      mostrarError('errorBoxLic', lic.error);
      mostrarError('errorBoxCA', ca.error);

      var nota = $('caNoteLogin');
      nota.hidden = rawCA.length === 0;
      nota.innerHTML =
        'Cada t\u00edtulo abre la ficha p\u00fablica; para cotizar se requiere ' +
        'iniciar sesi\u00f3n en Mercado P\u00fablico.' + (caSearchUrl
          ? ' <a href="' + escapeHtml(caSearchUrl) +
            '" target="_blank" rel="noopener noreferrer">' +
            'Abrir buscador de Compra \u00c1gil \u2197</a>' : '');
      filterList();
    }

    function switchTab(tab) {
      activeTab = tab;
      ['lic', 'ca'].forEach(function(t) {
        var btn = $(t === 'lic' ? 'tabLic' : 'tabCA');
        btn.classList.toggle('active', t === tab);
        btn.setAttribute('aria-pressed', String(t === tab));
        $(t === 'lic' ? 'paneLC' : 'paneCA').hidden = t !== tab;
      });
      $('filterInput').placeholder = tab === 'ca'
        ? 'Filtrar por t\u00edtulo, c\u00f3digo, organismo o regi\u00f3n...'
        : 'Filtrar por t\u00edtulo o c\u00f3digo...';
      filterList();
    }

    function pintarIntereses() {
      renderChips('incluir');
      renderChips('excluir');
      $('montoInput').value = intereses.monto_min || '';
      $('soloCA').open = intereses.regiones.length > 0 || intereses.monto_min > 0;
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
      buscar();
    }

    function filterList() {
      var inputEl = document.getElementById('filterInput');
      var q = (inputEl ? inputEl.value : '').trim().toLowerCase();
      if (activeTab === 'lic') { renderLic(q); } else { renderCA(q); }
    }

    function escapeHtml(s) {
      if (!s) return '';
      return s.replace(/&/g,'&amp;').replace(/</g,'&lt;')
              .replace(/>/g,'&gt;').replace(/"/g,'&quot;')
              .replace(/'/g,'&#039;');
    }

    function badgeHtml(item) {
      if (!item.relative) return '';
      var bc = item.is_urgent ? 'badge-urgent' : 'badge-relative';
      return '<span class="' + bc + '">' + item.relative + '</span>';
    }

    function renderLic(q) {
      var filtered = rawLic.filter(function(it) {
        if (!q) return true;
        return (it.nombre||'').toLowerCase().includes(q) ||
               (it.code||'').toLowerCase().includes(q);
      });
      var el = document.getElementById('resultsLic');
      if (!filtered.length) {
        el.innerHTML = '<div class="empty-state">' +
          (rawLic.length===0 ? 'No se encontraron licitaciones coincidentes.'
                             : 'Ninguna licitaci\u00f3n coincide con el filtro.') +
          '</div>';
        return;
      }
      el.innerHTML = filtered.map(function(it) {
        var uc = it.is_urgent ? 'urgent' : '';
        return '<div class="card ' + uc + '">' +
          '<a href="' + escapeHtml(it.url) +
          '" target="_blank" rel="noopener noreferrer" class="card-title"' +
          datosFicha('licitacion', it) + '>' + escapeHtml(it.nombre) + '</a>' +
          '<div class="card-meta">' +
          '<span><strong>C\u00f3digo:</strong> ' + escapeHtml(it.code) + '</span>' +
          '<span><strong>Cierre:</strong> ' + escapeHtml(it.cierre_fmt) + '</span>' +
          badgeHtml(it) + opinionHtml('licitacion', it) +
          '<button class="btn-copy" data-val="' + escapeHtml(it.url) +
          '" onclick="copyText(this.getAttribute(\\'data-val\\'),this)">' +
          'Copiar enlace</button>' +
          '</div></div>';
      }).join('');
    }

    function renderCA(q) {
      var filtered = rawCA.filter(function(it) {
        if (!q) return true;
        return (it.nombre||'').toLowerCase().includes(q) ||
               (it.datos||'').toLowerCase().includes(q) ||
               (it.code||'').toLowerCase().includes(q);
      });
      var el = document.getElementById('resultsCA');
      if (!filtered.length) {
        el.innerHTML = '<div class="empty-state">' +
          (rawCA.length===0 ? 'No se encontraron cotizaciones coincidentes.'
                            : 'Ninguna cotizaci\u00f3n coincide con el filtro.') +
          '</div>';
        return;
      }
      el.innerHTML = filtered.map(function(it) {
        var uc = it.is_urgent ? 'urgent' : '';
        var href = it.url || caSearchUrl;
        var titleEl = href
          ? '<a href="' + escapeHtml(href) +
            '" target="_blank" rel="noopener noreferrer" class="card-title"' +
            datosFicha('compra_agil', it) + '>' + escapeHtml(it.nombre) + '</a>'
          : '<span class="card-title-plain">' + escapeHtml(it.nombre) + '</span>';
        var datosEl = it.datos
          ? '<div class="card-datos">' + escapeHtml(it.datos) + '</div>' : '';
        return '<div class="card ' + uc + '">' + titleEl + datosEl +
          '<div class="card-meta">' +
          '<span><strong>C\u00f3digo:</strong> ' + escapeHtml(it.code) + '</span>'+
          '<span><strong>Cierre:</strong> ' + escapeHtml(it.cierre_fmt) + '</span>' +
          badgeHtml(it) + opinionHtml('compra_agil', it) +
          '<button class="btn-copy" data-val="' + escapeHtml(it.code) +
          '" onclick="copyText(this.getAttribute(\\'data-val\\'),this)">' +
          'Copiar c\u00f3digo</button>' +
          '</div></div>';
      }).join('');
    }

    async function copyText(text, btn) {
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
        } catch(e) {}
      }
      if (ok) {
        var orig = btn.textContent;
        btn.textContent = '\u00a1Copiado!';
        setTimeout(function(){ btn.textContent = orig; }, 2000);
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
        f'<div class="cuenta"><span class="muted">{escape(usuario.correo)}</span>'
        '<button type="button" id="salirBtn" class="btn-sec" onclick="salir()">'
        "Salir</button></div>"
        if usuario
        else ""
    )
    has_logo = get_logo_exists()
    favicon_tag = (
        '<link rel="icon" type="image/png" href="/assets/mapache.png">'
        if has_logo
        else ""
    )
    logo_img = (
        '<img src="/assets/mapache.png" alt="Mapache" class="logo">' if has_logo else ""
    )
    html = (
        pagina.replace("{favicon_tag}", favicon_tag)
        .replace("{logo_img}", logo_img)
        .replace("{style}", _HTML_STYLE)
        .replace("{mi_cuenta}", _HTML_MI_CUENTA if usuario else "")
        .replace("{con_cuenta}", "true" if usuario else "false")
        .replace("{cuenta}", cuenta)
    )
    headers = {"Cache-Control": "no-store", "X-Frame-Options": "DENY"}
    if cfg_login and cfg_login.segura:
        headers["Strict-Transport-Security"] = "max-age=31536000"
    return HTMLResponse(html, headers=headers)


def _catalogos() -> dict[str, Catalogo]:
    """Lee ambas fuentes de la base, con caché breve en memoria."""
    global _CACHE

    if _CACHE is not None and time.monotonic() - _CACHE[0] < CACHE_TTL_SECONDS:
        return _CACHE[1]

    now = _ahora().astimezone(UTC).isoformat()
    database_url = os.environ.get("DATABASE_URL", "").strip()
    with closing(connect(database_url, Path("state.db"))) as conn:
        datos = {
            fuente: listar_abiertos(conn, fuente, now=now)
            for fuente in ("licitacion", "compra_agil")
        }
    if all(cat.actualizado for cat in datos.values()):
        _CACHE = (time.monotonic(), datos)
    return datos


def _resultado(
    cat: Catalogo, coincide: Callable[[ItemGuardado], bool], now_dt: datetime
) -> dict[str, Any]:
    """Filtra un catálogo con ``coincide`` y lo formatea para la página."""
    total = 0
    items = []
    for it in cat.items:
        info = format_cierre_info(it.cierre, now_dt=now_dt)
        if info["is_closed"]:  # cerró mientras estaba en caché
            continue
        total += 1
        if coincide(it):
            items.append(
                {
                    "code": it.code,
                    "nombre": it.nombre,
                    "url": it.url,
                    "datos": it.datos,
                    "cierre_fmt": info["cierre_fmt"],
                    "relative": info["relative"],
                    "is_urgent": info["is_urgent"],
                }
            )
    return {
        "total": total,
        "matched": len(items),
        "fetched_at": format_santiago_now(cat.actualizado) if cat.actualizado else "",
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


def _coincide(
    intereses: Intereses, listas: list[tuple[list[str], list[str]]]
) -> Callable[[ItemGuardado], bool]:
    """Filtro por nombre: algún rubro o palabra propia, y ninguna excluida.

    Cada rubro aplica sus propias exclusiones; las del usuario valen para todo.
    """
    excluir = [p for p in intereses.excluir if normalize(p)]
    incluir = [p for p in intereses.incluir if normalize(p)]
    grupos = [(inc, exc + excluir) for inc, exc in [*listas, (incluir, [])]]
    return lambda it: any(matches(it.nombre, inc, exc) for inc, exc in grupos)


@app.get("/api/opciones", dependencies=[Depends(exigir_usuario)])
def opciones() -> dict[str, list[str]]:
    """Rubros sugeridos y regiones presentes en las Compras Ágiles abiertas."""
    cfg = _leer_config()
    items = _leer_catalogos()["compra_agil"].items
    return {
        "rubros": [p.nombre for p in cfg.perfiles],
        "regiones": sorted({it.region for it in items if it.region}),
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
    # Un rubro guardado en el navegador que ya no existe se ignora.
    rubros = [p for p in cfg.perfiles if p.nombre in intereses.rubros]
    en_licitaciones = _coincide(intereses, [(p.include, p.exclude) for p in rubros])
    en_compra_agil = _coincide(
        intereses, [(p.ca_include, p.ca_exclude) for p in rubros]
    )

    def compra_agil_de_interes(it: ItemGuardado) -> bool:
        # Sin región o monto informados se conserva: mejor mostrar que perder.
        if intereses.regiones and it.region and it.region not in intereses.regiones:
            return False
        if it.monto_clp is not None and it.monto_clp < intereses.monto_min:
            return False
        return en_compra_agil(it)

    now_dt = _ahora()
    return {
        "licitaciones": _resultado(datos["licitacion"], en_licitaciones, now_dt),
        "compra_agil": {
            **_resultado(datos["compra_agil"], compra_agil_de_interes, now_dt),
            "search_url": cfg.compra_agil.search_url,
        },
    }


def exigir_publicable() -> None:
    """Para Vercel, que no pasa por ``main``: sin protección, no arranca.

    El código por correo queda fuera: su límite de intentos vive en la memoria de
    un proceso y Vercel puede usar varios.
    """
    cfg = leer_auth_config()
    if cfg is None or not cfg.segura:
        raise ConfigError(
            "Publicar la web requiere SUPABASE_URL, SUPABASE_PUBLISHABLE_KEY y "
            "MAPACHE_URL con https://."
        )
    if not os.environ.get("DATABASE_URL", "").strip():
        raise ConfigError("Publicar la web requiere DATABASE_URL (Supabase).")
    if cfg.con_correo:
        raise ConfigError("En Vercel aún no se admite TURNSTILE: entra solo Google.")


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
