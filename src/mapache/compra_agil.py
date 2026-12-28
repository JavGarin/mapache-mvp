"""Cliente Compra Ágil v2 (Mercado Público).

Fuente: https://api2.mercadopublico.cl/v2/compra-agil
Autenticación: header ``ticket: <MP_TICKET>`` (nunca en URL ni en logs).
``fecha_cierre`` y ``fecha_publicacion`` vienen en hora de Chile sin marcador
(verificado contra la ficha pública); ``cierre`` se guarda en UTC.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from zoneinfo import ZoneInfo

import requests

logger = logging.getLogger(__name__)

BASE_URL = "https://api2.mercadopublico.cl"
_ENDPOINT = "/v2/compra-agil"
FICHA_URL = "https://buscador.mercadopublico.cl/ficha?code="  # pública, sin login
_PAGE_SIZE = 50
_TIMEOUT = 15
_BACKOFF = (2, 6)
# La API v2 limita ráfagas (HTTP 429 con 0,3 s entre páginas; sin 429 con 1 s).
PAUSA_SOLICITUDES = 1.0  # segundos entre solicitudes
_ESPERA_429 = 60  # segundos antes de reintentar tras HTTP 429
MSG_CUOTA = (
    "Límite de solicitudes de la API alcanzado (HTTP 429) tras reintentar. "
    "Puede ser el límite por ráfaga o la cuota diaria de 10.000 solicitudes "
    "del ticket; reintenta más tarde."
)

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
    publicacion: str = ""  # "YYYY-MM-DD HH:MM" tal cual la API (hora de Chile)
    organismo: str = ""
    region: str = ""
    monto_clp: int = 0  # monto disponible; 0 si ausente

    @property
    def url(self) -> str:
        """Enlace a la ficha pública (mismo contrato que ``Licitacion.url``)."""
        return ficha_url(self.codigo)

    @property
    def datos(self) -> str:
        """Línea de datos para el aviso (ver ``linea_datos``)."""
        return linea_datos(self.organismo, self.region, self.monto_clp)


@dataclass(frozen=True)
class CompraAgilDetalle:
    """Detalle extendido de una cotización de Compra Ágil."""

    codigo: str
    descripcion: str
    productos: list[dict[str, Any]]
    estado: str = ""  # e.g. "publicada", "cerrada"; vacío si ausente
    cierre: str = ""  # ISO UTC, vacío si ausente


@dataclass(frozen=True)
class FetchResult:
    """Resultado de una búsqueda incremental con parada temprana."""

    items: list[CompraAgil]
    paginas_leidas: int
    total_resultados: int
    truncated: bool


def ficha_url(codigo: str) -> str:
    """Enlace a la ficha pública de la cotización en el buscador oficial."""
    return FICHA_URL + codigo


def linea_datos(
    organismo: str | None, region: str | None, monto_clp: int | None
) -> str:
    """Une "organismo · región · $monto", sin los datos ausentes."""
    monto = f"${monto_clp:,}".replace(",", ".") if monto_clp else ""
    return " · ".join(d for d in (organismo, region, monto) if d)


def parse_fecha_cierre(raw: str | None) -> str:
    """Parsea ``fecha_cierre`` (hora de Chile sin marcador) → ISO UTC string.

    Si ``raw`` está vacío o es None, devuelve cadena vacía.
    """
    if not raw or not raw.strip():
        return ""
    cleaned = raw.strip()
    try:
        # Formato "YYYY-MM-DD HH:MM" en hora de Chile → UTC
        dt = datetime.strptime(cleaned, "%Y-%m-%d %H:%M")
        dt = dt.replace(tzinfo=TZ_SANTIAGO)
        return dt.astimezone(TZ_UTC).isoformat()
    except ValueError:
        return ""


def parse_fecha_pub(raw: str | None) -> datetime | None:
    """Parsea fecha_publicacion o marcas temporales a datetime UTC."""
    if not raw or not raw.strip():
        return None
    cleaned = raw.strip()
    try:
        if "T" in cleaned:
            dt = datetime.fromisoformat(cleaned.replace("Z", "+00:00"))
            return dt if dt.tzinfo is not None else dt.replace(tzinfo=TZ_UTC)
        dt = datetime.strptime(cleaned, "%Y-%m-%d %H:%M")
        return dt.replace(tzinfo=TZ_UTC)
    except ValueError:
        return None


def _dict(valor: Any) -> dict[str, Any]:
    """Devuelve ``valor`` si es dict; si no, un dict vacío."""
    return valor if isinstance(valor, dict) else {}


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
            publicacion = str(fechas.get("fecha_publicacion") or "").strip()
        except (KeyError, TypeError) as exc:
            logger.warning("compra_agil: item[%d] inválido (%s), se omite", i, exc)
            continue
        institucion = _dict(item.get("institucion"))
        monto = _dict(item.get("montos")).get("monto_disponible_clp")
        result.append(
            CompraAgil(
                codigo=codigo,
                nombre=nombre,
                estado=estado,
                cierre=cierre,
                publicacion=publicacion,
                organismo=str(institucion.get("organismo_comprador") or "").strip(),
                region=str(institucion.get("nombre_region") or "").strip(),
                monto_clp=round(monto) if isinstance(monto, int | float) else 0,
            )
        )
    return result


def parse_detalle_compra_agil(data: Any) -> CompraAgilDetalle:
    """Parsea estrictamente la respuesta del endpoint de detalle.

    Raises:
        CompraAgilError: ante fallos de formato o ausencia de campos clave.
    """
    if not isinstance(data, dict):
        raise CompraAgilError("Respuesta de detalle no es un dict")
    if data.get("success") != "OK":
        raise CompraAgilError(f"success inesperado en detalle: {data.get('success')!r}")

    payload = data.get("payload")
    if not isinstance(payload, dict):
        raise CompraAgilError("Campo 'payload' ausente en respuesta de detalle")

    try:
        codigo = str(payload["codigo"])
        descripcion = str(payload.get("descripcion") or "").strip()
        raw_productos = (
            payload.get("productos_solicitados")
            or payload.get("productos")
            or payload.get("items")
            or []
        )
        productos = list(raw_productos) if isinstance(raw_productos, list) else []
    except KeyError as exc:
        raise CompraAgilError(f"Campo obligatorio ausente en detalle: {exc}") from exc

    return CompraAgilDetalle(
        codigo=codigo,
        descripcion=descripcion,
        productos=productos,
        estado=str(_dict(payload.get("estado")).get("codigo") or "").lower(),
        cierre=parse_fecha_cierre(_dict(payload.get("fechas")).get("fecha_cierre")),
    )


def _get_with_retry(
    url: str,
    *,
    headers: dict[str, str],
    params: dict[str, Any] | None = None,
    timeout: int | float = _TIMEOUT,
) -> requests.Response:
    """GET con reintentos en 5xx / timeout (backoff fijo) y 429 (espera 60 s)."""
    last_exc: Exception | None = None
    for attempt, delay in enumerate((*_BACKOFF, None), start=1):
        try:
            resp = requests.get(url, headers=headers, params=params, timeout=timeout)
            if resp.status_code == 429:
                if delay is None:
                    raise CompraAgilError(MSG_CUOTA)
                logger.warning(
                    "compra_agil: intento %d → HTTP 429, esperando %d s",
                    attempt,
                    _ESPERA_429,
                )
                time.sleep(_ESPERA_429)
                continue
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


def fetch_detalle(
    ticket: str,
    codigo: str,
    timeout: int | float = _TIMEOUT,
) -> CompraAgilDetalle:
    """Obtiene el detalle de una Compra Ágil por código."""
    headers = {"ticket": ticket, "Accept": "application/json"}
    url = f"{BASE_URL}{_ENDPOINT}/{codigo}"
    resp = _get_with_retry(url, headers=headers, timeout=timeout)
    if resp.status_code != 200:
        raise CompraAgilError(f"HTTP {resp.status_code} al consultar detalle {codigo}")
    try:
        data = resp.json()
    except ValueError as exc:
        raise CompraAgilError(f"JSON inválido en detalle {codigo}") from exc

    return parse_detalle_compra_agil(data)


def fetch_publicadas(
    ticket: str,
    max_pages: int = 10,
    timeout: int | float = _TIMEOUT,
    sleep_fn: Callable[[float], None] = time.sleep,
    hasta: str | None = None,
) -> list[CompraAgil]:
    """Obtiene todas las cotizaciones publicadas, con paginación y pausa.

    Con ``hasta`` (hora de Chile, ``YYYY-MM-DDTHH:MM:SS``), solo las publicadas
    antes de ese momento, de la más reciente a la más antigua.
    """
    headers = {"ticket": ticket, "Accept": "application/json"}
    url = BASE_URL + _ENDPOINT
    all_items: list[CompraAgil] = []
    request_count = 0

    for page in range(1, max_pages + 1):
        if page > 1:
            sleep_fn(PAUSA_SOLICITUDES)
        params: dict[str, Any] = {
            "estado": "publicada",
            "tamano_pagina": _PAGE_SIZE,
            "numero_pagina": page,
        }
        if hasta:
            params |= {"publicado_hasta": hasta, "ordenar_por": "FechaPublicacion"}
        resp = _get_with_retry(url, headers=headers, params=params, timeout=timeout)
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
    else:
        logger.warning("compra_agil: lectura truncada en %d páginas", max_pages)

    logger.info(
        "compra_agil: fetch completado — %d solicitudes, %d ítems totales",
        request_count,
        len(all_items),
    )
    return all_items


def fetch_publicadas_desde(
    ticket: str,
    desde: str,
    max_pages: int = 10,
    tamano: int = _PAGE_SIZE,
    sleep_fn: Callable[[float], None] = time.sleep,
    timeout: int | float = _TIMEOUT,
) -> FetchResult:
    """Sincroniza cotizaciones incrementalmente desde una fecha con parada temprana.

    Pide resultados ordenados por publicación descendente y se detiene en
    cuanto encuentra un ítem con fecha_publicacion anterior a ``desde``.

    Args:
        ticket: MP_TICKET para el header. Nunca se loguea.
        desde: Marca temporal de corte (ISO 8601 o YYYY-MM-DD HH:MM).
        max_pages: Límite de páginas a solicitar.
        tamano: Cantidad de ítems por página (default 50).
        sleep_fn: Función inyectable para pausar entre páginas (1 s).
        timeout: Segundos antes de considerar timeout reintentable.

    Returns:
        FetchResult con items válidos (>= desde), páginas leídas, total y
        flag truncated (True si se llegó al tope de páginas sin alcanzar desde).
    """
    headers = {"ticket": ticket, "Accept": "application/json"}
    url = BASE_URL + _ENDPOINT
    desde_dt = parse_fecha_pub(desde)

    all_items: list[CompraAgil] = []
    total_resultados = 0
    total_paginas = 1
    paginas_leidas = 0
    early_stop = False

    for page in range(1, max_pages + 1):
        if page > 1:
            sleep_fn(PAUSA_SOLICITUDES)

        params: dict[str, Any] = {
            "estado": "publicada",
            "ordenar_por": "FechaPublicacion",
            "publicado_desde": desde,
            "tamano_pagina": tamano,
            "numero_pagina": page,
        }
        resp = _get_with_retry(url, headers=headers, params=params, timeout=timeout)
        paginas_leidas += 1

        if resp.status_code != 200:
            raise CompraAgilError(f"HTTP {resp.status_code} en página {page}")

        try:
            data = resp.json()
        except ValueError as exc:
            raise CompraAgilError(f"JSON inválido en página {page}") from exc

        body = data.get("payload") or {}
        paginacion = body.get("paginacion") or {}
        total_paginas = int(paginacion.get("total_paginas", 1))
        total_resultados = int(paginacion.get("total_resultados", 0))

        raw_items = body.get("items") or []
        if not raw_items:
            break

        # Procesar con parada temprana
        page_compra_agil = parse_compra_agil(data)
        for ca_item, raw_item in zip(page_compra_agil, raw_items, strict=False):
            fechas = raw_item.get("fechas") or {}
            fpub_dt = parse_fecha_pub(fechas.get("fecha_publicacion"))

            if desde_dt is not None and fpub_dt is not None and fpub_dt < desde_dt:
                early_stop = True
                break

            all_items.append(ca_item)

        if early_stop or page >= total_paginas:
            break

    truncated = (
        not early_stop
        and total_paginas > max_pages
        and paginas_leidas >= max_pages
        and (len(all_items) > 0 or total_resultados > 0)
    )

    logger.info(
        "compra_agil: sync desde %s finalizado — %d páginas, %d items, "
        "total=%d, truncated=%s",
        desde,
        paginas_leidas,
        len(all_items),
        total_resultados,
        truncated,
    )

    return FetchResult(
        items=all_items,
        paginas_leidas=paginas_leidas,
        total_resultados=total_resultados,
        truncated=truncated,
    )
