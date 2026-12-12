"""Cliente HTTP para la API de Mercado Público (ChileCompra).

Maneja la consulta de licitaciones activas con reintentos controlados,
validación de estructura y sanitización de credenciales en logs.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import requests

logger = logging.getLogger(__name__)

API_URL = "https://api.mercadopublico.cl/servicios/v1/publico/licitaciones.json"
BASE_DETAIL_URL = (
    "https://www.mercadopublico.cl/Procurement/Modules/RFB/"
    "DetailsAcquisition.aspx?idlicitacion="
)

DEFAULT_TIMEOUT = 15  # segundos
BACKOFF_DELAYS = (2, 6)  # backoff en segundos para 5xx y timeouts
# La cuota del ticket es diaria (10.000 solicitudes): reintentar no sirve y
# los términos de uso prohíben eludirla.
MSG_CUOTA = (
    "Límite de solicitudes de la API alcanzado (HTTP 429). La cuota del ticket "
    "es de 10.000 solicitudes diarias; reintenta más tarde."
)


class ClientError(Exception):
    """Error al comunicarse con la API de Mercado Público o al parsear datos."""


@dataclass(frozen=True)
class Licitacion:
    """Representa una licitación devuelta por la API."""

    codigo_externo: str
    nombre: str
    codigo_estado: int
    fecha_cierre: str

    @property
    def url(self) -> str:
        """URL pública directa de la ficha de adquisición."""
        return f"{BASE_DETAIL_URL}{self.codigo_externo}"

    @property
    def datos(self) -> str:
        """Línea extra del aviso: el listado v1 no trae organismo ni monto."""
        return ""


def parse_licitaciones(payload: Any) -> list[Licitacion]:
    """Parsea y valida la estructura de licitaciones de la API o fixture.

    Args:
        payload: Objeto JSON decodificado esperado de la API.

    Returns:
        Lista de instancias de Licitacion.

    Raises:
        ClientError: Si la estructura no coincide con la esperada.
    """
    if not isinstance(payload, dict):
        tipo = type(payload).__name__
        raise ClientError(
            f"Estructura inesperada: respuesta debe ser dict, recibida {tipo}."
        )

    if "Listado" not in payload or not isinstance(payload["Listado"], list):
        raise ClientError(
            "Estructura inesperada: falta el campo 'Listado' o no es una lista."
        )

    licitaciones: list[Licitacion] = []
    for idx, item in enumerate(payload["Listado"]):
        if not isinstance(item, dict):
            raise ClientError(
                f"Estructura inesperada: elemento #{idx} de 'Listado' no es objeto."
            )

        codigo = item.get("CodigoExterno")
        nombre = item.get("Nombre")
        codigo_estado = item.get("CodigoEstado")
        raw_cierre = item.get("FechaCierre")
        fecha_cierre = "" if raw_cierre is None else raw_cierre

        if not isinstance(codigo, str) or not codigo.strip():
            raise ClientError(
                f"Estructura inesperada: elemento #{idx} sin 'CodigoExterno' válido."
            )
        if not isinstance(nombre, str):
            raise ClientError(
                f"Estructura inesperada: elemento #{idx} ({codigo}) "
                "sin 'Nombre' válido."
            )
        if not isinstance(codigo_estado, int):
            raise ClientError(
                f"Estructura inesperada: elemento #{idx} ({codigo}) "
                "con 'CodigoEstado' no entero."
            )
        if not isinstance(fecha_cierre, str):
            raise ClientError(
                f"Estructura inesperada: elemento #{idx} ({codigo}) "
                "con 'FechaCierre' no string."
            )

        licitaciones.append(
            Licitacion(
                codigo_externo=codigo.strip(),
                nombre=nombre.strip(),
                codigo_estado=codigo_estado,
                fecha_cierre=fecha_cierre.strip(),
            )
        )

    return licitaciones


def fetch_active(
    ticket: str,
    session: requests.Session | None = None,
    sleeper: Callable[[float], None] = time.sleep,
) -> list[Licitacion]:
    """Consulta la API de Mercado Público por licitaciones activas.

    Aplica timeout de 15 s y un máximo de 2 reintentos con backoff (2 s, 6 s)
    solo ante errores 5xx o timeout. Los errores 4xx fallan inmediatamente
    (429 con mensaje de cuota). Las excepciones de ``requests`` no se encadenan
    porque su texto incluye la URL con el ticket.

    Args:
        ticket: Ticket de autenticación (nunca se escribe en logs).
        session: Sesión de requests opcional.
        sleeper: Función para pausar la ejecución en reintentos.

    Returns:
        Lista de Licitacion parseadas y validadas.

    Raises:
        ClientError: Ante 4xx, reintentos agotados o fallo de parseo.
    """
    http = session or requests.Session()
    params = {"estado": "activas", "ticket": ticket}
    max_intentos = 1 + len(BACKOFF_DELAYS)

    for intento in range(1, max_intentos + 1):
        logger.info(
            "Consultando Mercado Público (intento %d/%d).",
            intento,
            max_intentos,
        )
        try:
            resp = http.get(API_URL, params=params, timeout=DEFAULT_TIMEOUT)

            # 4xx: fallo directo sin reintentar
            if resp.status_code == 429:
                logger.error("Mercado Público respondió 429 (cuota agotada).")
                raise ClientError(MSG_CUOTA)
            if 400 <= resp.status_code < 500:
                cuerpo = resp.text[:100]
                if ticket:
                    cuerpo = cuerpo.replace(ticket, "<redacted>")
                logger.error(
                    "Error de cliente HTTP %d recibido de Mercado Público.",
                    resp.status_code,
                )
                raise ClientError(
                    f"Error HTTP {resp.status_code} al consultar Mercado Público: "
                    f"{cuerpo}"
                )

            # 5xx: verificar status
            resp.raise_for_status()

            try:
                data = resp.json()
            except ValueError as exc:
                raise ClientError(
                    "Estructura inesperada: la respuesta no es un JSON válido."
                ) from exc

            return parse_licitaciones(data)

        except requests.HTTPError as exc:
            status = exc.response.status_code if exc.response is not None else 0
            if 500 <= status < 600 and intento < max_intentos:
                delay = BACKOFF_DELAYS[intento - 1]
                logger.warning(
                    "Error HTTP %d de servidor. Reintentando en %d s...",
                    status,
                    delay,
                )
                sleeper(delay)
                continue
            raise ClientError(
                f"Error HTTP {status} tras {intento} intento(s) en Mercado Público."
            ) from None

        except (requests.Timeout, requests.ConnectionError):
            if intento < max_intentos:
                delay = BACKOFF_DELAYS[intento - 1]
                logger.warning(
                    "Timeout o error de conexión. Reintentando en %d s...",
                    delay,
                )
                sleeper(delay)
                continue
            raise ClientError(
                f"Error de conexión/timeout tras {intento} intento(s) "
                "en Mercado Público."
            ) from None

    raise ClientError("Reintentos agotados sin éxito al consultar Mercado Público.")
