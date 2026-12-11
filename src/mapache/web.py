"""Servidor web local Mapache (FastAPI + single-page HTML).

Ejecutar:
    python -m mapache.web
"""

from __future__ import annotations

import logging
import os
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles

from mapache.client import ClientError, Licitacion, fetch_active
from mapache.compra_agil import (
    CompraAgil,
    CompraAgilError,
    fetch_publicadas,
    ficha_url,
)
from mapache.config import load_config
from mapache.matcher import matches
from mapache.pipeline import _sort_by_cierre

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


@dataclass
class SearchCache:
    """Caché en memoria de resultados de búsqueda."""

    raw_items: list[Licitacion]
    fetched_at: float  # time.time()
    fetched_at_iso: str


@dataclass
class CACache:
    """Caché en memoria de resultados de Compra Ágil."""

    raw_items: list[CompraAgil]
    fetched_at: float
    fetched_at_iso: str


_CACHE: SearchCache | None = None
_CA_CACHE: CACache | None = None

app = FastAPI(title="Mapache", docs_url=None, redoc_url=None)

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


def parse_cierre_dt(fecha_str: str) -> datetime | None:
    """Parsea una cadena de FechaCierre asumiendo hora local de Chile."""
    if not fecha_str or not fecha_str.strip():
        return None
    cleaned = fecha_str.strip()
    try:
        # ISO con o sin 'Z' / offset
        if cleaned.endswith("Z"):
            cleaned = cleaned[:-1]
        dt = datetime.fromisoformat(cleaned)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=TZ_SANTIAGO)
        else:
            dt = dt.astimezone(TZ_SANTIAGO)
        return dt
    except ValueError:
        return None


def parse_cierre_ca(cierre_iso: str) -> datetime | None:
    """Parsea un ISO UTC string de CompraAgil y convierte a America/Santiago.

    ``cierre_iso`` tiene tzinfo UTC (producido por ``parse_fecha_cierre``).
    Devuelve None si está vacío.
    """
    if not cierre_iso:
        return None
    try:
        dt = datetime.fromisoformat(cierre_iso)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        return dt.astimezone(TZ_SANTIAGO)
    except ValueError:
        return None


def format_cierre_info(
    fecha_cierre_str: str,
    now_dt: datetime | None = None,
) -> dict[str, Any]:
    """Calcula el estado y formato de cierre para una licitación.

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

    cierre_dt = parse_cierre_dt(fecha_cierre_str)
    if cierre_dt is None:
        return {
            "cierre_fmt": "Cierre: no informado",
            "relative": None,
            "is_closed": False,
            "is_urgent": False,
        }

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


def format_cierre_info_ca(
    cierre_iso: str,
    now_dt: datetime | None = None,
) -> dict[str, Any]:
    """Calcula estado y formato de cierre para un item de Compra Ágil.

    ``cierre_iso`` es el valor de ``CompraAgil.cierre`` (UTC con tzinfo).
    """
    now = now_dt if now_dt is not None else datetime.now(TZ_SANTIAGO)
    if now.tzinfo is None:
        now = now.replace(tzinfo=TZ_SANTIAGO)
    else:
        now = now.astimezone(TZ_SANTIAGO)

    cierre_dt = parse_cierre_ca(cierre_iso)
    if cierre_dt is None:
        return {
            "cierre_fmt": "Cierre: no informado",
            "relative": None,
            "is_closed": False,
            "is_urgent": False,
        }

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

    days_diff = (cierre_dt.date() - now.date()).days
    if days_diff == 0:
        relative = "cierra hoy"
    elif days_diff == 1:
        relative = "cierra mañana"
    else:
        relative = f"en {days_diff} días"

    return {
        "cierre_fmt": cierre_fmt,
        "relative": relative,
        "is_closed": False,
        "is_urgent": total_seconds < 86400,
    }


# ---------------------------------------------------------------------------
# HTML de la aplicación — dos pestañas: Licitaciones y Compra Ágil
# ---------------------------------------------------------------------------

_HTML_STYLE = """
    :root {
      --bg: #f8fafc; --card-bg: #ffffff; --text: #0f172a;
      --text-muted: #64748b; --border: #e2e8f0; --primary: #0284c7;
      --primary-hover: #0369a1; --tag-bg: #f1f5f9; --link: #0284c7;
      --urgent-bg: #fff1f2; --urgent-text: #be123c;
      --urgent-border: #fecdd3;
    }
    @media (prefers-color-scheme: dark) {
      :root {
        --bg: #090d16; --card-bg: #131b2e; --text: #f1f5f9;
        --text-muted: #94a3b8; --border: #1e293b; --primary: #38bdf8;
        --primary-hover: #0ea5e9; --tag-bg: #1e293b; --link: #38bdf8;
        --urgent-bg: #4c0519; --urgent-text: #fda4af;
        --urgent-border: #9f1239;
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
    .controls { display: flex; align-items: center; gap: 12px; }
    button.btn-primary {
      background: var(--primary); color: #fff; border: none;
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
      border: 1px solid var(--border); background: var(--card-bg);
      color: var(--text); font-size: 0.95rem; outline: none;
      transition: border-color 0.15s ease;
    }
    .search-input:focus { border-color: var(--primary); }
    .status-bar {
      display: flex; justify-content: space-between;
      align-items: center; flex-wrap: wrap; gap: 8px;
      font-size: 0.875rem; color: var(--text-muted); margin-bottom: 16px;
    }
    .counter { font-weight: 600; color: var(--text); }
    .cache-pill {
      background: var(--tag-bg); padding: 2px 8px; border-radius: 4px;
      font-size: 0.75rem; font-weight: 500; border: 1px solid var(--border);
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
  <title>Mapache \u2014 Licitaciones TI</title>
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
      <div class="controls">
        <button id="searchBtn" class="btn-primary" onclick="doSearch()">
          <span id="btnText">Buscar</span>
        </button>
      </div>
    </header>

    <div id="tabBar" class="tabs" style="display:none;">
      <button class="tab-btn active" id="tabLic"
              onclick="switchTab('lic')">Licitaciones</button>
      <button class="tab-btn" id="tabCA" onclick="switchTab('ca')">
        Compra \u00c1gil<span class="tab-badge">CA</span>
      </button>
    </div>

    <div class="toolbar" id="toolbar" style="display:none;">
      <input type="text" id="filterInput" class="search-input"
             placeholder="Filtrar por t\u00edtulo o c\u00f3digo..."
             oninput="filterList()">
    </div>

    <div id="errorBox" class="error-box"></div>

    <div id="paneLC">
      <div class="status-bar" id="statusBarLic" style="display:none;">
        <div>
          <span class="counter" id="counterLic">0 de 0</span> licitaciones
          <span id="hiddenCountLic"
                style="display:none;font-size:0.8rem;margin-left:6px;"></span>
        </div>
        <div>
          <span id="cacheBadgeLic" class="cache-pill"
                style="display:none;">En cach\u00e9</span>
          <span id="fetchedAtLic"></span>
        </div>
      </div>
      <div id="resultsLic" class="list">
        <div class="empty-state">
          Presiona "Buscar" para consultar licitaciones activas.
        </div>
      </div>
    </div>

    <div id="paneCA" style="display:none;">
      <div class="status-bar" id="statusBarCA" style="display:none;">
        <div>
          <span class="counter" id="counterCA">0 de 0</span> cotizaciones
          <span id="hiddenCountCA"
                style="display:none;font-size:0.8rem;margin-left:6px;"></span>
        </div>
        <div>
          <span id="cacheBadgeCA" class="cache-pill"
                style="display:none;">En cach\u00e9</span>
          <span id="fetchedAtCA"></span>
        </div>
      </div>
      <div id="errorBoxCA" class="error-box" style="display:none;"></div>
      <div class="info-note" id="caNoteLogin" style="display:none;">
        El detalle requiere iniciar sesi\u00f3n en Mercado P\u00fablico.
      </div>
      <div id="resultsCA" class="list">
        <div class="empty-state">
          Presiona "Buscar" para consultar Compra \u00c1gil.
        </div>
      </div>
    </div>
    <p class="source-note">Fuente: Direcci\u00f3n ChileCompra</p>
  </div>"""

_HTML_SCRIPT = """\
  <script>
    var rawLic = [];
    var rawCA = [];
    var activeTab = 'lic';
    var caSearchUrl = '';

    function switchTab(tab) {
      activeTab = tab;
      document.getElementById('tabLic').classList.toggle('active', tab==='lic');
      document.getElementById('tabCA').classList.toggle('active', tab==='ca');
      document.getElementById('paneLC').style.display = tab==='lic' ? '' : 'none';
      document.getElementById('paneCA').style.display = tab==='ca' ? '' : 'none';
      filterList();
    }

    async function doSearch() {
      var btn = document.getElementById('searchBtn');
      var btnText = document.getElementById('btnText');
      var errorBox = document.getElementById('errorBox');
      var toolbar = document.getElementById('toolbar');
      btn.disabled = true;
      btnText.textContent = 'Buscando...';
      errorBox.style.display = 'none';
      try {
        var resp = await fetch('/api/search', {method: 'POST'});
        if (!resp.ok) {
          var errData = await resp.json().catch(function(){return {};});
          throw new Error(errData.detail || 'Error HTTP ' + resp.status);
        }
        var data = await resp.json();
        document.getElementById('tabBar').style.display = '';
        toolbar.style.display = 'flex';

        var lic = data.licitaciones || {};
        rawLic = lic.items || [];
        document.getElementById('statusBarLic').style.display = 'flex';
        document.getElementById('counterLic').textContent =
          (lic.matched||0) + ' de ' + (lic.total||0);
        document.getElementById('fetchedAtLic').textContent =
          lic.fetched_at ? 'Actualizado: ' + lic.fetched_at : '';
        document.getElementById('cacheBadgeLic').style.display =
          lic.from_cache ? 'inline-block' : 'none';
        var hcLic = document.getElementById('hiddenCountLic');
        if (lic.hidden_closed && lic.hidden_closed > 0) {
          hcLic.textContent = '(' + lic.hidden_closed + ' ya cerradas ocultas)';
          hcLic.style.display = 'inline';
        } else { hcLic.style.display = 'none'; }

        var ca = data.compra_agil || {};
        rawCA = ca.items || [];
        caSearchUrl = ca.search_url || '';
        document.getElementById('statusBarCA').style.display = 'flex';
        document.getElementById('counterCA').textContent =
          (ca.matched||0) + ' de ' + (ca.total||0);
        document.getElementById('fetchedAtCA').textContent =
          ca.fetched_at ? 'Actualizado: ' + ca.fetched_at : '';
        document.getElementById('cacheBadgeCA').style.display =
          ca.from_cache ? 'inline-block' : 'none';
        var hcCA = document.getElementById('hiddenCountCA');
        if (ca.hidden_closed && ca.hidden_closed > 0) {
          hcCA.textContent = '(' + ca.hidden_closed + ' ya cerradas ocultas)';
          hcCA.style.display = 'inline';
        } else { hcCA.style.display = 'none'; }

        var errBoxCA = document.getElementById('errorBoxCA');
        if (ca.error) {
          errBoxCA.textContent = 'Compra \u00c1gil: ' + ca.error;
          errBoxCA.style.display = 'block';
        } else { errBoxCA.style.display = 'none'; }

        var caNoteLogin = document.getElementById('caNoteLogin');
        if (rawCA.length > 0) {
          var noteHtml =
            'Cada t\u00edtulo abre la ficha p\u00fablica; para cotizar se requiere ' +
            'iniciar sesi\u00f3n en Mercado P\u00fablico.';
          if (caSearchUrl) {
            noteHtml += ' <a href="' + escapeHtml(caSearchUrl) +
              '" target="_blank" rel="noopener noreferrer"' +
              ' style="color:var(--primary);margin-left:6px;font-weight:600;">' +
              'Abrir buscador de Compra \u00c1gil \u2197</a>';
          }
          caNoteLogin.innerHTML = noteHtml;
          caNoteLogin.style.display = 'block';
        } else {
          caNoteLogin.style.display = 'none';
        }

        filterList();
      } catch(err) {
        errorBox.textContent = err.message || 'Error al buscar.';
        errorBox.style.display = 'block';
      } finally {
        btn.disabled = false;
        btnText.textContent = 'Buscar';
      }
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
          '" target="_blank" rel="noopener noreferrer" class="card-title">' +
          escapeHtml(it.nombre) + '</a>' +
          '<div class="card-meta">' +
          '<span><strong>C\u00f3digo:</strong> ' + escapeHtml(it.code) + '</span>' +
          '<span><strong>Cierre:</strong> ' + escapeHtml(it.cierre_fmt) + '</span>' +
          badgeHtml(it) +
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
               (it.codigo||'').toLowerCase().includes(q);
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
            '" target="_blank" rel="noopener noreferrer" class="card-title">' +
            escapeHtml(it.nombre) + '</a>'
          : '<span class="card-title-plain">' + escapeHtml(it.nombre) + '</span>';
        return '<div class="card ' + uc + '">' + titleEl +
          '<div class="card-meta">' +
          '<span><strong>C\u00f3digo:</strong> ' + escapeHtml(it.codigo) + '</span>'+
          '<span><strong>Cierre:</strong> ' + escapeHtml(it.cierre_fmt) + '</span>' +
          badgeHtml(it) +
          '<button class="btn-copy" data-val="' + escapeHtml(it.codigo) +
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
  </script>
</body>
</html>"""

INDEX_HTML = _HTML_HEAD + "\n" + _HTML_BODY + "\n" + _HTML_SCRIPT


@app.get("/", response_class=HTMLResponse)
def index() -> str:
    """Página principal."""
    has_logo = get_logo_exists()
    favicon_tag = (
        '<link rel="icon" type="image/png" href="/assets/mapache.png">'
        if has_logo
        else ""
    )
    logo_img = (
        '<img src="/assets/mapache.png" alt="Mapache" class="logo">' if has_logo else ""
    )
    return (
        INDEX_HTML.replace("{favicon_tag}", favicon_tag)
        .replace("{logo_img}", logo_img)
        .replace("{style}", _HTML_STYLE)
    )


@app.post("/api/search")
def search() -> dict[str, Any]:
    """Consulta Mercado Público y Compra Ágil, devuelve ambas fuentes."""
    global _CACHE, _CA_CACHE

    now = time.time()
    now_dt = datetime.now(TZ_SANTIAGO)
    cfg = load_config(require_secrets=False)

    ticket = os.environ.get("MP_TICKET", "").strip() or cfg.mp_ticket

    # --- Licitaciones ---
    from_cache_lic = False
    raw_lics: list[Licitacion]
    fetched_at_lic: str
    lic_error: str | None = None

    if _CACHE is not None and (now - _CACHE.fetched_at) < CACHE_TTL_SECONDS:
        raw_lics = _CACHE.raw_items
        fetched_at_lic = _CACHE.fetched_at_iso
        from_cache_lic = True
    else:
        if not ticket:
            raise HTTPException(
                status_code=500,
                detail="MP_TICKET no configurado en el archivo .env",
            )
        try:
            raw_lics = fetch_active(ticket=ticket)
            fetched_at_lic = format_santiago_now(now_dt)
            _CACHE = SearchCache(
                raw_items=raw_lics, fetched_at=now, fetched_at_iso=fetched_at_lic
            )
        except ClientError as exc:
            logger.error("Error al consultar licitaciones: %s", exc)
            raise HTTPException(
                status_code=502,
                detail=f"Error al consultar Mercado P\u00fablico: {exc}",
            ) from None

    matched_lics = [
        lic for lic in raw_lics if matches(lic.nombre, cfg.include, cfg.exclude)
    ]
    ordered_lics = _sort_by_cierre(matched_lics)
    lic_items = []
    hidden_closed_lic = 0
    for lic in ordered_lics:
        ci = format_cierre_info(lic.fecha_cierre, now_dt=now_dt)
        if ci["is_closed"]:
            hidden_closed_lic += 1
            continue
        lic_items.append(
            {
                "code": lic.codigo_externo,
                "nombre": lic.nombre,
                "cierre": lic.fecha_cierre,
                "cierre_fmt": ci["cierre_fmt"],
                "relative": ci["relative"],
                "is_urgent": ci["is_urgent"],
                "url": lic.url,
            }
        )

    licitaciones_result: dict[str, Any] = {
        "total": len(raw_lics),
        "matched": len(lic_items),
        "hidden_closed": hidden_closed_lic,
        "fetched_at": fetched_at_lic,
        "from_cache": from_cache_lic,
        "items": lic_items,
        "error": lic_error,
    }

    # --- Compra Ágil ---
    from_cache_ca = False
    raw_ca: list[CompraAgil]
    fetched_at_ca: str
    ca_error: str | None = None

    if _CA_CACHE is not None and (now - _CA_CACHE.fetched_at) < CACHE_TTL_SECONDS:
        raw_ca = _CA_CACHE.raw_items
        fetched_at_ca = _CA_CACHE.fetched_at_iso
        from_cache_ca = True
    else:
        if not ticket:
            ca_error = "MP_TICKET no configurado"
            raw_ca = []
            fetched_at_ca = ""
        else:
            try:
                raw_ca = fetch_publicadas(
                    ticket=ticket, max_pages=cfg.compra_agil.max_pages
                )
                fetched_at_ca = format_santiago_now(now_dt)
                _CA_CACHE = CACache(
                    raw_items=raw_ca,
                    fetched_at=now,
                    fetched_at_iso=fetched_at_ca,
                )
            except CompraAgilError as exc:
                logger.error("Error al consultar Compra \u00c1gil: %s", exc)
                ca_error = str(exc)
                raw_ca = []
                fetched_at_ca = ""

    ca_inc = cfg.compra_agil.include
    ca_exc = cfg.compra_agil.exclude
    matched_ca = [ca for ca in raw_ca if matches(ca.nombre, ca_inc, ca_exc)]
    ca_items = []
    hidden_closed_ca = 0
    for ca in matched_ca:
        ci = format_cierre_info_ca(ca.cierre, now_dt=now_dt)
        if ci["is_closed"]:
            hidden_closed_ca += 1
            continue
        ca_items.append(
            {
                "codigo": ca.codigo,
                "nombre": ca.nombre,
                "url": ficha_url(ca.codigo),
                "cierre": ca.cierre,
                "cierre_fmt": ci["cierre_fmt"],
                "relative": ci["relative"],
                "is_urgent": ci["is_urgent"],
            }
        )

    ca_result: dict[str, Any] = {
        "total": len(raw_ca),
        "matched": len(ca_items),
        "hidden_closed": hidden_closed_ca,
        "fetched_at": fetched_at_ca,
        "from_cache": from_cache_ca,
        "items": ca_items,
        "error": ca_error,
        "search_url": cfg.compra_agil.search_url,
    }

    return {"licitaciones": licitaciones_result, "compra_agil": ca_result}


def main() -> None:
    """Punto de entrada para `python -m mapache.web`."""
    import uvicorn

    uvicorn.run("mapache.web:app", host="127.0.0.1", port=8000, reload=False)


if __name__ == "__main__":
    main()
