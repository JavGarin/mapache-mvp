"""Servidor web local Mapache (FastAPI + single-page HTML).

Ejecutar:
    python -m mapache.web
"""

from __future__ import annotations

import logging
import os
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles

from mapache.client import ClientError, Licitacion, fetch_active
from mapache.config import load_config
from mapache.matcher import matches
from mapache.pipeline import _sort_by_cierre

logger = logging.getLogger(__name__)

CACHE_TTL_SECONDS = 300  # 5 minutos
FORCE_REFRESH_MIN_INTERVAL = 60  # Al menos 60 s para refresco forzado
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


_CACHE: SearchCache | None = None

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


INDEX_HTML = """<!DOCTYPE html>
<html lang="es">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>Mapache — Licitaciones TI</title>
  {favicon_tag}
  <style>
    :root {
      --bg: #f8fafc;
      --card-bg: #ffffff;
      --text: #0f172a;
      --text-muted: #64748b;
      --border: #e2e8f0;
      --primary: #0284c7;
      --primary-hover: #0369a1;
      --tag-bg: #f1f5f9;
      --link: #0284c7;
      --urgent-bg: #fff1f2;
      --urgent-text: #be123c;
      --urgent-border: #fecdd3;
    }
    @media (prefers-color-scheme: dark) {
      :root {
        --bg: #090d16;
        --card-bg: #131b2e;
        --text: #f1f5f9;
        --text-muted: #94a3b8;
        --border: #1e293b;
        --primary: #38bdf8;
        --primary-hover: #0ea5e9;
        --tag-bg: #1e293b;
        --link: #38bdf8;
        --urgent-bg: #4c0519;
        --urgent-text: #fda4af;
        --urgent-border: #9f1239;
      }
    }
    * { box-sizing: border-box; margin: 0; padding: 0; }
    body {
      font-family: system-ui, -apple-system, sans-serif;
      background: var(--bg);
      color: var(--text);
      line-height: 1.5;
      padding: 24px 16px;
      display: flex;
      justify-content: center;
    }
    .container {
      width: 100%;
      max-width: 900px;
    }
    header {
      display: flex;
      align-items: center;
      justify-content: space-between;
      flex-wrap: wrap;
      gap: 16px;
      margin-bottom: 20px;
      padding-bottom: 16px;
      border-bottom: 1px solid var(--border);
    }
    .brand {
      display: flex;
      align-items: center;
      gap: 14px;
    }
    .logo {
      width: 48px;
      height: 48px;
      image-rendering: pixelated;
      image-rendering: -moz-crisp-edges;
      image-rendering: crisp-edges;
    }
    h1 {
      font-size: 1.5rem;
      font-weight: 700;
      letter-spacing: -0.02em;
    }
    .controls {
      display: flex;
      align-items: center;
      gap: 12px;
    }
    button.btn-primary {
      background: var(--primary);
      color: #fff;
      border: none;
      padding: 8px 18px;
      border-radius: 6px;
      font-size: 0.95rem;
      font-weight: 600;
      cursor: pointer;
      display: inline-flex;
      align-items: center;
      gap: 6px;
      transition: background 0.15s ease;
    }
    button.btn-primary:hover:not(:disabled) {
      background: var(--primary-hover);
    }
    button:disabled {
      opacity: 0.6;
      cursor: not-allowed;
    }
    .toolbar {
      display: flex;
      align-items: center;
      gap: 12px;
      margin-bottom: 16px;
    }
    .search-input {
      flex: 1;
      padding: 8px 14px;
      border-radius: 6px;
      border: 1px solid var(--border);
      background: var(--card-bg);
      color: var(--text);
      font-size: 0.95rem;
      outline: none;
      transition: border-color 0.15s ease;
    }
    .search-input:focus {
      border-color: var(--primary);
    }
    .status-bar {
      display: flex;
      justify-content: space-between;
      align-items: center;
      flex-wrap: wrap;
      gap: 8px;
      font-size: 0.875rem;
      color: var(--text-muted);
      margin-bottom: 16px;
    }
    .counter {
      font-weight: 600;
      color: var(--text);
    }
    .cache-pill {
      background: var(--tag-bg);
      padding: 2px 8px;
      border-radius: 4px;
      font-size: 0.75rem;
      font-weight: 500;
      border: 1px solid var(--border);
    }
    .error-box {
      background: #fef2f2;
      color: #991b1b;
      border: 1px solid #fecaca;
      padding: 12px 16px;
      border-radius: 6px;
      margin-bottom: 16px;
      font-size: 0.9rem;
      display: none;
    }
    @media (prefers-color-scheme: dark) {
      .error-box {
        background: #450a0a;
        color: #fca5a5;
        border-color: #7f1d1d;
      }
    }
    .list {
      display: flex;
      flex-direction: column;
      gap: 10px;
    }
    .card {
      background: var(--card-bg);
      border: 1px solid var(--border);
      border-radius: 8px;
      padding: 14px 18px;
      display: flex;
      flex-direction: column;
      gap: 8px;
      transition: border-color 0.15s ease;
    }
    .card.urgent {
      border-color: var(--urgent-border);
      background: var(--urgent-bg);
    }
    .card-title {
      font-size: 1rem;
      font-weight: 600;
      color: var(--link);
      text-decoration: none;
      word-break: break-word;
    }
    .card-title:hover {
      text-decoration: underline;
    }
    .card-meta {
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      gap: 12px;
      font-size: 0.825rem;
      color: var(--text-muted);
    }
    .badge-urgent {
      background: var(--urgent-border);
      color: var(--urgent-text);
      padding: 2px 8px;
      border-radius: 4px;
      font-weight: 600;
      font-size: 0.75rem;
    }
    .badge-relative {
      background: var(--tag-bg);
      color: var(--text);
      padding: 2px 8px;
      border-radius: 4px;
      font-size: 0.75rem;
      border: 1px solid var(--border);
    }
    .btn-copy {
      background: transparent;
      color: var(--text-muted);
      border: 1px solid var(--border);
      padding: 3px 8px;
      border-radius: 4px;
      font-size: 0.75rem;
      cursor: pointer;
      display: inline-flex;
      align-items: center;
      gap: 4px;
      margin-left: auto;
      transition: all 0.15s ease;
    }
    .btn-copy:hover {
      background: var(--tag-bg);
      color: var(--text);
      border-color: var(--text-muted);
    }
    .empty-state {
      text-align: center;
      padding: 48px 16px;
      color: var(--text-muted);
      font-size: 0.95rem;
    }
  </style>
</head>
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

    <div class="toolbar" id="toolbar" style="display: none;">
      <input type="text" id="filterInput" class="search-input"
             placeholder="Filtrar por título o código..."
             oninput="filterList()">
    </div>

    <div id="errorBox" class="error-box"></div>

    <div class="status-bar" id="statusBar" style="display: none;">
      <div>
        <span class="counter" id="counter">0 de 0</span> licitaciones
        <span id="hiddenCount" class="hidden-count"
              style="display: none; font-size: 0.8rem; margin-left: 6px;">
        </span>
      </div>
      <div>
        <span id="cacheBadge" class="cache-pill" style="display: none;">En caché</span>
        <span id="fetchedAt"></span>
      </div>
    </div>

    <div id="results" class="list">
      <div class="empty-state">
        Presiona "Buscar" para consultar licitaciones activas.
      </div>
    </div>
  </div>

  <script>
    let rawItems = [];

    async function doSearch() {
      const btn = document.getElementById("searchBtn");
      const btnText = document.getElementById("btnText");
      const errorBox = document.getElementById("errorBox");
      const statusBar = document.getElementById("statusBar");
      const toolbar = document.getElementById("toolbar");
      const counter = document.getElementById("counter");
      const hiddenCount = document.getElementById("hiddenCount");
      const cacheBadge = document.getElementById("cacheBadge");
      const fetchedAt = document.getElementById("fetchedAt");

      btn.disabled = true;
      btnText.textContent = "Buscando...";
      errorBox.style.display = "none";

      try {
        const resp = await fetch("/api/search", { method: "POST" });
        if (!resp.ok) {
          const errData = await resp.json().catch(() => ({}));
          throw new Error(errData.detail || `Error HTTP ${resp.status}`);
        }
        const data = await resp.json();

        rawItems = data.items || [];
        statusBar.style.display = "flex";
        toolbar.style.display = "flex";
        counter.textContent = `${data.matched} de ${data.total}`;
        fetchedAt.textContent = `Actualizado: ${data.fetched_at}`;
        cacheBadge.style.display = data.from_cache ? "inline-block" : "none";

        if (data.hidden_closed && data.hidden_closed > 0) {
          hiddenCount.textContent = `(${data.hidden_closed} ya cerradas ocultas)`;
          hiddenCount.style.display = "inline";
        } else {
          hiddenCount.style.display = "none";
        }

        filterList();
      } catch (err) {
        errorBox.textContent = err.message || "Error al buscar licitaciones.";
        errorBox.style.display = "block";
      } finally {
        btn.disabled = false;
        btnText.textContent = "Buscar";
      }
    }

    function filterList() {
      const inputEl = document.getElementById("filterInput");
      const q = (inputEl ? inputEl.value : "").trim().toLowerCase();
      const results = document.getElementById("results");

      const filtered = rawItems.filter(item => {
        if (!q) return true;
        const nombre = (item.nombre || "").toLowerCase();
        const code = (item.code || "").toLowerCase();
        return nombre.includes(q) || code.includes(q);
      });

      if (filtered.length === 0) {
        const msg = rawItems.length === 0
          ? "No se encontraron licitaciones coincidentes."
          : "Ninguna licitación coincide con el filtro.";
        results.innerHTML = `
          <div class="empty-state">
            ${msg}
          </div>
        `;
        return;
      }

      results.innerHTML = filtered.map(item => {
        const urgentClass = item.is_urgent ? "urgent" : "";
        let relativeBadge = "";
        if (item.relative) {
          const badgeClass = item.is_urgent ? "badge-urgent" : "badge-relative";
          relativeBadge = `<span class="${badgeClass}">${item.relative}</span>`;
        }

        return `
          <div class="card ${urgentClass}">
            <a href="${item.url}" target="_blank"
               rel="noopener noreferrer" class="card-title">
              ${escapeHtml(item.nombre)}
            </a>
            <div class="card-meta">
              <span><strong>Código:</strong> ${escapeHtml(item.code)}</span>
              <span><strong>Cierre:</strong> ${escapeHtml(item.cierre_fmt)}</span>
              ${relativeBadge}
              <button class="btn-copy" onclick="copyLink('${item.url}', this)">
                Copiar enlace
              </button>
            </div>
          </div>
        `;
      }).join("");
    }

    function escapeHtml(str) {
      if (!str) return "";
      return str.replace(/&/g, "&amp;")
                .replace(/</g, "&lt;")
                .replace(/>/g, "&gt;")
                .replace(/"/g, "&quot;")
                .replace(/'/g, "&#039;");
    }

    async function copyLink(url, btn) {
      try {
        await navigator.clipboard.writeText(url);
        const originalText = btn.textContent;
        btn.textContent = "¡Copiado!";
        setTimeout(() => { btn.textContent = originalText; }, 2000);
      } catch (e) {
        prompt("Copia el enlace:", url);
      }
    }
  </script>
</body>
</html>
"""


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
    return INDEX_HTML.replace("{favicon_tag}", favicon_tag).replace(
        "{logo_img}", logo_img
    )


@app.post("/api/search")
def search() -> dict[str, Any]:
    """Consulta la API de Mercado Público o usa caché en memoria."""
    global _CACHE

    now = time.time()
    now_dt = datetime.now(TZ_SANTIAGO)
    cfg = load_config(require_secrets=False)

    # Verificar caché
    from_cache = False
    raw_lics: list[Licitacion]
    fetched_at_str: str

    if _CACHE is not None:
        elapsed = now - _CACHE.fetched_at
        if elapsed < CACHE_TTL_SECONDS:
            raw_lics = _CACHE.raw_items
            fetched_at_str = _CACHE.fetched_at_iso
            from_cache = True
        else:
            raw_lics = []
            fetched_at_str = ""
    else:
        raw_lics = []
        fetched_at_str = ""

    if not from_cache:
        ticket = os.environ.get("MP_TICKET", "").strip() or cfg.mp_ticket
        if not ticket:
            raise HTTPException(
                status_code=500,
                detail="MP_TICKET no configurado en el archivo .env",
            )
        try:
            raw_lics = fetch_active(ticket=ticket)
        except ClientError as exc:
            logger.error("Error al consultar API: %s", exc)
            raise HTTPException(
                status_code=502,
                detail=f"Error al consultar Mercado Público: {exc}",
            ) from None

        fetched_at_str = format_santiago_now(now_dt)
        _CACHE = SearchCache(
            raw_items=raw_lics,
            fetched_at=now,
            fetched_at_iso=fetched_at_str,
        )

    # Filtrar con matcher
    matched_lics = [
        lic for lic in raw_lics if matches(lic.nombre, cfg.include, cfg.exclude)
    ]

    # Ordenar por cierre más próximo
    ordered_lics = _sort_by_cierre(matched_lics)

    items = []
    hidden_closed_count = 0

    for lic in ordered_lics:
        cierre_info = format_cierre_info(lic.fecha_cierre, now_dt=now_dt)
        if cierre_info["is_closed"]:
            hidden_closed_count += 1
            continue

        items.append(
            {
                "code": lic.codigo_externo,
                "nombre": lic.nombre,
                "cierre": lic.fecha_cierre,
                "cierre_fmt": cierre_info["cierre_fmt"],
                "relative": cierre_info["relative"],
                "is_urgent": cierre_info["is_urgent"],
                "url": lic.url,
            }
        )

    return {
        "total": len(raw_lics),
        "matched": len(items),
        "hidden_closed": hidden_closed_count,
        "fetched_at": fetched_at_str,
        "from_cache": from_cache,
        "items": items,
    }


def main() -> None:
    """Punto de entrada para `python -m mapache.web`."""
    import uvicorn

    uvicorn.run("mapache.web:app", host="127.0.0.1", port=8000, reload=False)


if __name__ == "__main__":
    main()
