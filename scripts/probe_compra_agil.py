"""Script de sondeo y diagnóstico de la API Compra Ágil v2.

Permite enviar solicitudes controladas para explorar capacidades de filtrado,
paginación y detalle sin comprometer secretos ni lógica de producción.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

import requests

from mapache.config import load_dotenv

BASE_URL = "https://api2.mercadopublico.cl"
TIMEOUT_DEFAULT = 15
TIMEOUT_QUERY_DEFAULT = 30


def build_params(args: argparse.Namespace) -> dict[str, Any]:
    """Mapea argumentos de línea de comandos a query params de la API."""
    params: dict[str, Any] = {}
    if getattr(args, "q", None):
        params["q"] = args.q
    if getattr(args, "desde", None):
        params["publicado_desde"] = args.desde
    if getattr(args, "hasta", None):
        params["publicado_hasta"] = args.hasta
    if getattr(args, "estado", None):
        params["estado"] = args.estado
    if getattr(args, "region", None):
        params["region"] = args.region
    if getattr(args, "orden", None):
        params["ordenar_por"] = args.orden
    if getattr(args, "tamano", None):
        params["tamano_pagina"] = args.tamano
    if getattr(args, "pagina", None):
        params["numero_pagina"] = args.pagina
    return params


def _resolve_timeout(args: argparse.Namespace) -> float | int:
    """Calcula timeout según argumentos explícitos o presencia de q."""
    if getattr(args, "timeout", None) is not None:
        return args.timeout
    if getattr(args, "q", None):
        return TIMEOUT_QUERY_DEFAULT
    return TIMEOUT_DEFAULT


def _guardar_respuesta(ruta_str: str | None, data: Any) -> None:
    """Escribe la respuesta JSON en disco si se solicita."""
    if not ruta_str:
        return
    ruta = Path(ruta_str)
    ruta.parent.mkdir(parents=True, exist_ok=True)
    ruta.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"Respuesta guardada en: {ruta}")


def probe(args: argparse.Namespace, ticket: str) -> None:
    """Ejecuta una única solicitud HTTP para sondeo de listado o detalle."""
    headers = {"ticket": ticket, "Accept": "application/json"}
    timeout = _resolve_timeout(args)

    if getattr(args, "detalle", None):
        url = f"{BASE_URL}/v2/compra-agil/{args.detalle}"
        print(f"=== SONDEO DETALLE: {args.detalle} ===")
        print(f"GET {url}")
        resp = requests.get(url, headers=headers, timeout=timeout)
        print(f"HTTP Status: {resp.status_code}")
        try:
            data = resp.json()
        except ValueError:
            print(f"Respuesta no JSON: {resp.text[:200]}")
            return

        _guardar_respuesta(getattr(args, "guardar", None), data)

        payload = data.get("payload") if isinstance(data, dict) else None
        print(f"success: {data.get('success')}")
        if isinstance(payload, dict):
            print(f"Claves en payload: {list(payload.keys())}")
            for key in (
                "descripcion",
                "productos",
                "items",
                "requerimientos",
                "documentos",
            ):
                if key in payload:
                    val = payload[key]
                    sample = (
                        f"{len(val)} elementos"
                        if isinstance(val, list)
                        else str(val)[:120]
                    )
                    print(f"  - {key}: {sample}")
        else:
            print(f"payload no es dict: {type(payload)}")
        return

    # Modo listado
    url = f"{BASE_URL}/v2/compra-agil"
    params = build_params(args)
    print("=== SONDEO LISTADO COMPRA ÁGIL ===")
    print(f"GET {url}")
    print(f"Parámetros usados: {json.dumps(params, ensure_ascii=False)}")

    resp = requests.get(url, headers=headers, params=params, timeout=timeout)
    print(f"HTTP Status: {resp.status_code}")
    try:
        data = resp.json()
    except ValueError:
        print(f"Respuesta no JSON: {resp.text[:200]}")
        return

    _guardar_respuesta(getattr(args, "guardar", None), data)

    payload = data.get("payload") if isinstance(data, dict) else None
    if not isinstance(payload, dict):
        print(f"Respuesta sin payload esperado: {data}")
        return

    paginacion = payload.get("paginacion", {})
    items = payload.get("items", [])

    print("\nPaginación:")
    print(json.dumps(paginacion, indent=2, ensure_ascii=False))
    if "total_resultados" in paginacion:
        print(f"total_resultados: {paginacion['total_resultados']}")

    print(f"\nItems devueltos en esta página: {len(items)}")
    print("Primeros 10 items:")
    for i, it in enumerate(items[:10], start=1):
        codigo = it.get("codigo", "S/C")
        nombre = str(it.get("nombre", "")).strip()[:60]
        fechas = it.get("fechas", {})
        f_pub = fechas.get("fecha_publicacion", "N/A")
        f_cie = fechas.get("fecha_cierre", "N/A")
        print(f" {i:2d}. [{codigo}] {nombre}")
        print(f"     publicación: {f_pub} | cierre: {f_cie}")


def main() -> None:
    """Punto de entrada CLI para probe_compra_agil.py."""
    parser = argparse.ArgumentParser(description="Sondeo de API Compra Ágil v2")
    parser.add_argument("--q", type=str, help="Búsqueda por texto")
    parser.add_argument("--desde", type=str, help="Fecha publicado_desde (ISO 8601)")
    parser.add_argument("--hasta", type=str, help="Fecha publicado_hasta (ISO 8601)")
    parser.add_argument("--estado", type=str, help="Estado (ej. publicada)")
    parser.add_argument("--region", type=str, help="Código de región (ej. 13)")
    parser.add_argument("--orden", type=str, help="Criterio ordenar_por")
    parser.add_argument("--tamano", type=int, help="tamano_pagina")
    parser.add_argument("--pagina", type=int, help="numero_pagina")
    parser.add_argument("--detalle", type=str, help="Código COT para ver detalle")
    parser.add_argument("--timeout", type=float, help="Timeout en segundos")
    parser.add_argument("--guardar", type=str, help="Ruta de archivo para guardar JSON")

    args = parser.parse_args()

    load_dotenv()
    ticket = os.environ.get("MP_TICKET", "").strip()
    if not ticket:
        print("ERROR: MP_TICKET no encontrado en .env ni en variables de entorno.")
        sys.exit(1)

    probe(args, ticket)


if __name__ == "__main__":
    main()
