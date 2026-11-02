"""Cliente Compra Ágil v2 (Mercado Público).

Fuente: https://api2.mercadopublico.cl/v2/compra-agil
Autenticación: header ``ticket: <MP_TICKET>`` (nunca en URL ni en logs).
``fecha_cierre`` viene en UTC sin marcador; se convierte a America/Santiago.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from zoneinfo import ZoneInfo

import requests

logger = logging.getLogger(__name__)

BASE_URL = "https://api2.mercadopublico.cl"
_ENDPOINT = "/v2/compra-agil"
_PAGE_SIZE = 50
_TIMEOUT = 15
_BACKOFF = (2, 6)

TZ_UTC = UTC
TZ_SANTIAGO = ZoneInfo("America/Santiago")


class CompraAgilError(Exception):
    """Error de cliente Compra Ágil."""


@dataclass(frozen=True)
class CompraAgil:
    """Resultado de una cotización de Compra Ágil."""

    codigo: str
    nombre: str
    estado: str  # e.g. "publicada"
    cierre: str  # ISO UTC string ("YYYY-MM-DDTHH:MM:SSZ"), vacío si ausente


def parse_fecha_cierre(raw: str | None) -> str:
    """Parsea ``fecha_cierre`` (UTC sin marcador) y devuelve ISO UTC string.

    Si ``raw`` está vacío o es None, devuelve cadena vacía.
    """
    if not raw or not raw.strip():
        return ""
    cleaned = raw.strip()
    try:
        # Formato "YYYY-MM-DD HH:MM" — tratar como UTC
        dt = datetime.strptime(cleaned, "%Y-%m-%d %H:%M")
        dt = dt.replace(tzinfo=TZ_UTC)
        return dt.isoformat()
    except ValueError:
        return ""


def parse_compra_agil(payload: Any) -> list[CompraAgil]:
    """Parsea la respuesta de la API y retorna lista de CompraAgil.

    Valida estrictamente: ``success == "OK"`` y estructura ``payload.items``.

    Raises:
        CompraAgilError: si la respuesta no tiene el formato esperado.
    """
    if not isinstance(payload, dict):
        raise CompraAgilError("Respuesta no es un dict")

    if payload.get("success") != "OK":
        raise CompraAgilError(f"success inesperado: {payload.get('success')!r}")

    body = payload.get("payload")
    if not isinstance(body, dict):
        raise CompraAgilError("Campo 'payload' ausente o no es dict")

    items = body.get("items")
    if not isinstance(items, list):
        raise CompraAgilError("Campo 'payload.items' ausente o no es lista")

    result: list[CompraAgil] = []
    for i, item in enumerate(items):
        if not isinstance(item, dict):
            logger.warning("compra_agil: item[%d] no es dict, se omite", i)
            continue
        try:
            codigo = str(item["codigo"])
            nombre = str(item["nombre"]).strip()
            estado_obj = item.get("estado") or {}
            estado = str(estado_obj.get("codigo", "")).lower()
            fechas = item.get("fechas") or {}
            cierre = parse_fecha_cierre(fechas.get("fecha_cierre"))
        except (KeyError, TypeError) as exc:
            logger.warning("compra_agil: item[%d] inválido (%s), se omite", i, exc)
            continue
        result.append(
            CompraAgil(codigo=codigo, nombre=nombre, estado=estado, cierre=cierre)
        )
    return result


def _get_with_retry(
    url: str,
    *,
    headers: dict[str, str],
    params: dict[str, Any],
) -> requests.Response:
    """GET con reintentos en 5xx / timeout (backoff fijo)."""
    last_exc: Exception | None = None
    for attempt, delay in enumerate((*_BACKOFF, None), start=1):
        try:
            resp = requests.get(url, headers=headers, params=params, timeout=_TIMEOUT)
            if resp.status_code < 500:
                return resp
            logger.warning(
                "compra_agil: intento %d → HTTP %d, reintentando",
                attempt,
                resp.status_code,
            )
        except requests.exceptions.Timeout as exc:
            logger.warning("compra_agil: intento %d → timeout", attempt)
            last_exc = exc
        except requests.exceptions.RequestException as exc:
            raise CompraAgilError(f"Error de red: {exc}") from exc

        if delay is not None:
            time.sleep(delay)

    raise CompraAgilError(
        f"API no respondió tras {len(_BACKOFF) + 1} intentos"
    ) from last_exc


def fetch_publicadas(
    ticket: str,
    max_pages: int = 10,
) -> list[CompraAgil]:
    """Obtiene todas las cotizaciones publicadas, con paginación (máx. ``max_pages``).

    Args:
        ticket: MP_TICKET enviado en el header. Nunca se loguea.
        max_pages: tope de páginas por búsqueda.

    Returns:
        Lista de CompraAgil con estado "publicada".

    Raises:
        CompraAgilError: si la API devuelve error estructural o de red.
    """
    headers = {"ticket": ticket, "Accept": "application/json"}
    url = BASE_URL + _ENDPOINT
    all_items: list[CompraAgil] = []
    request_count = 0

    for page in range(1, max_pages + 1):
        params: dict[str, Any] = {
            "estado": "publicada",
            "tamano_pagina": _PAGE_SIZE,
            "numero_pagina": page,
        }
        resp = _get_with_retry(url, headers=headers, params=params)
        request_count += 1

        if resp.status_code != 200:
            raise CompraAgilError(f"HTTP {resp.status_code} en página {page}")

        try:
            data = resp.json()
        except ValueError as exc:
            raise CompraAgilError(f"JSON inválido en página {page}") from exc

        items = parse_compra_agil(data)
        all_items.extend(items)

        paginacion = (data.get("payload") or {}).get("paginacion") or {}
        total_paginas = int(paginacion.get("total_paginas", 1))
        logger.info(
            "compra_agil: página %d/%d, %d ítems acumulados",
            page,
            min(total_paginas, max_pages),
            len(all_items),
        )

        if page >= total_paginas:
            break

    logger.info(
        "compra_agil: fetch completado — %d solicitudes, %d ítems totales",
        request_count,
        len(all_items),
    )
    return all_items
