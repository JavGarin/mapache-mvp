"""Descarga el listado completo de licitaciones activas a data/full_list.json.

Insumo offline para ``eval_matcher.py`` y ``explore_terms.py``. Hace 1 sola
solicitud a la API v1. Nunca imprime el ticket (va en la URL de la API v1).

Uso: python scripts/fetch_full.py
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import requests

from mapache.client import API_URL
from mapache.config import load_dotenv

_ROOT = Path(__file__).resolve().parent.parent
OUT = _ROOT / "data" / "full_list.json"


def main() -> int:
    """Descarga y guarda el JSON crudo; retorna código de salida."""
    load_dotenv(_ROOT / ".env")
    ticket = os.environ.get("MP_TICKET", "").strip()
    if not ticket:
        print("Falta MP_TICKET en el entorno o en .env", file=sys.stderr)
        return 1

    params = {"estado": "activas", "ticket": ticket}
    try:
        r = requests.get(API_URL, params=params, timeout=60)
    except requests.RequestException as exc:
        # El texto de la excepción contiene la URL con el ticket: no mostrarlo.
        print(f"Error de red: {type(exc).__name__}", file=sys.stderr)
        return 1
    print("HTTP", r.status_code)
    if r.status_code != 200:
        return 1

    data = r.json()
    print("Cantidad:", data.get("Cantidad"), "| En Listado:", len(data["Listado"]))
    OUT.parent.mkdir(exist_ok=True)
    OUT.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    print("Guardado en", OUT)
    return 0


if __name__ == "__main__":
    sys.exit(main())
