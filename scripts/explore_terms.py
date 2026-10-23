"""Exploración de términos sobre listados de licitaciones (sin red).

Para cada término dado por CLI, busca licitaciones cuyo nombre normalizado
contenga el término normalizado. Muestra la cantidad total y los primeros 15
(o todos si se usa --all).
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")


from mapache.client import Licitacion, parse_licitaciones
from mapache.matcher import normalize

_ROOT = Path(__file__).resolve().parent.parent


def find_matching_licitaciones(
    licitaciones: list[Licitacion],
    term: str,
) -> list[Licitacion]:
    """Filtra licitaciones cuyo nombre normalizado contiene el término normalizado.

    Args:
        licitaciones: Lista de licitaciones cargadas.
        term: Término de búsqueda (palabra o frase).

    Returns:
        Lista de licitaciones que contienen el término.
    """
    norm_term = normalize(term)
    if not norm_term:
        return []
    return [lic for lic in licitaciones if norm_term in normalize(lic.nombre)]


def format_term_results(
    term: str,
    matches: list[Licitacion],
    show_all: bool = False,
    limit: int = 15,
) -> str:
    """Formatea los resultados de búsqueda de un término para la consola.

    Args:
        term: Término buscado.
        matches: Licitaciones coincidentes.
        show_all: Si es True, muestra todas las coincidencias.
        limit: Límite de resultados a mostrar cuando show_all es False.

    Returns:
        Cadena con el bloque de resultados formateado.
    """
    norm_term = normalize(term)
    lines: list[str] = [
        "=" * 70,
        f"TÉRMINO: {term!r} (normalizado: {norm_term!r})",
        f"Coincidencias encontradas: {len(matches)}",
        "=" * 70,
    ]

    if not matches:
        lines.append("  (Sin coincidencias)")
        return "\n".join(lines)

    items_to_show = matches if show_all else matches[:limit]
    for idx, lic in enumerate(items_to_show, 1):
        lines.append(f"  {idx:3d}. [{lic.codigo_externo}] {lic.nombre}")

    if not show_all and len(matches) > limit:
        lines.append(f"  ... ({len(matches) - limit} más; usa '--all' para ver todos)")

    return "\n".join(lines)


def explore_terms_file(
    data_path: Path,
    terms: list[str],
) -> dict[str, list[Licitacion]]:
    """Carga licitaciones desde un JSON y busca coincidencias por cada término.

    Args:
        data_path: Ruta al archivo JSON con clave 'Listado'.
        terms: Lista de términos a buscar.

    Returns:
        Diccionario con término como clave y lista de coincidencias como valor.

    Raises:
        FileNotFoundError: Si el archivo JSON no existe.
    """
    if not data_path.exists():
        raise FileNotFoundError(f"Archivo de datos no encontrado: {data_path}")

    with data_path.open(encoding="utf-8") as fh:
        raw_data = json.load(fh)

    licitaciones = parse_licitaciones(raw_data)
    return {term: find_matching_licitaciones(licitaciones, term) for term in terms}


def main(argv: list[str] | None = None) -> int:
    """Punto de entrada de línea de comandos."""
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(
        description="Explora la presencia de términos en títulos de licitaciones."
    )
    parser.add_argument(
        "terms",
        nargs="+",
        help="Términos a explorar (uno o varios separados por espacio).",
    )
    parser.add_argument(
        "--all",
        dest="show_all",
        action="store_true",
        help="Imprime todos los títulos coincidentes (por defecto máx. 15).",
    )
    parser.add_argument(
        "--data",
        dest="data_path",
        default=str(_ROOT / "data" / "full_list.json"),
        help="Ruta al archivo JSON (por defecto data/full_list.json).",
    )
    args = parser.parse_args(argv)

    data_path = Path(args.data_path)
    try:
        results = explore_terms_file(data_path, args.terms)
    except FileNotFoundError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:  # noqa: BLE001
        print(f"Error inesperado durante la exploración: {exc}", file=sys.stderr)
        return 1

    for term, matches in results.items():
        print(format_term_results(term, matches, show_all=args.show_all))
        print()

    return 0


if __name__ == "__main__":
    sys.exit(main())
