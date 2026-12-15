"""Oportunidades abiertas (licitaciones y Compras Ágiles) en TSV, para consultas.

Uso:
    python -m scripts.oportunidades [texto] [--limite N]

Lee ``MAPACHE_LECTOR_URL`` (rol ``claude_lector``: solo puede leer
``lectura.oportunidades_abiertas``). No usa ``DATABASE_URL``.
"""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Callable, Iterable
from typing import Any

from mapache.compra_agil import TZ_SANTIAGO

CONSULTA = (
    "SELECT source, code, cierre, monto_clp, region, organismo, nombre, url "
    "FROM lectura.oportunidades_abiertas WHERE nombre ILIKE %s "
    "ORDER BY cierre LIMIT %s"
)
COLUMNAS = "fuente\tcodigo\tcierre_chile\tmonto_clp\tregion\torganismo\tnombre\turl"


def _campo(valor: Any) -> str:
    if valor is None:
        return ""
    if hasattr(valor, "astimezone"):
        return valor.astimezone(TZ_SANTIAGO).strftime("%Y-%m-%d %H:%M")
    return " ".join(str(valor).split())


def a_tsv(filas: Iterable[tuple]) -> str:
    """Filas de la vista como TSV con encabezado; cierre en hora de Chile."""
    lineas = [COLUMNAS] + ["\t".join(_campo(v) for v in fila) for fila in filas]
    return "\n".join(lineas)


def _conectar(url: str, **kw: Any) -> Any:
    import psycopg

    return psycopg.connect(url, **kw)


def main(argv: list[str] | None = None, conectar: Callable = _conectar) -> int:
    """Imprime las oportunidades abiertas cuyo nombre contiene ``texto``."""
    parser = argparse.ArgumentParser(description="Oportunidades abiertas de Mapache")
    parser.add_argument("texto", nargs="?", default="")
    parser.add_argument("--limite", type=int, default=50)
    args = parser.parse_args(argv)
    url = os.environ.get("MAPACHE_LECTOR_URL")
    if not url:
        print("Falta MAPACHE_LECTOR_URL (variable de entorno local).", file=sys.stderr)
        return 2
    try:
        with conectar(url, prepare_threshold=None, connect_timeout=10) as conn:
            cur = conn.cursor()
            cur.execute(CONSULTA, (f"%{args.texto}%", args.limite))
            filas = cur.fetchall()
    except Exception as exc:  # no mostrar la URL ni el detalle de conexión
        print(f"No se pudo consultar ({type(exc).__name__}).", file=sys.stderr)
        return 1
    print(a_tsv(filas))
    return 0


if __name__ == "__main__":
    sys.exit(main())
