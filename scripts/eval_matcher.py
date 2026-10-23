"""Evaluación del matcher sobre listados de licitaciones (sin red).

Carga un archivo JSON (por defecto data/full_list.json), aplica el matcher
con las reglas de include/exclude de config.yaml y reporta métricas:
(1) Total de licitaciones y total de coincidencias.
(2) Títulos que coinciden con su código externo.
(3) Frecuencia de coincidencia de cada keyword de include.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")


from mapache.client import Licitacion, parse_licitaciones
from mapache.config import load_config
from mapache.matcher import _phrase_re, matches, normalize

_ROOT = Path(__file__).resolve().parent.parent


@dataclass(frozen=True)
class EvalResult:
    """Resultado estructurado de la evaluación del matcher."""

    total_licitaciones: int
    matched_licitaciones: list[Licitacion]
    keyword_counts: dict[str, int]


def evaluate_licitaciones(
    licitaciones: list[Licitacion],
    include: list[str],
    exclude: list[str],
) -> EvalResult:
    """Evalúa licitaciones contra las reglas de include y exclude.

    Args:
        licitaciones: Lista de licitaciones a evaluar.
        include: Keywords requeridas (al menos una debe coincidir).
        exclude: Keywords excluyentes (ninguna debe coincidir).

    Returns:
        EvalResult con el resumen cuantitativo y las licitaciones coincidentes.
    """
    matched: list[Licitacion] = []
    kw_counter: Counter[str] = Counter({kw: 0 for kw in include})

    for lic in licitaciones:
        if matches(lic.nombre, include, exclude):
            matched.append(lic)
            norm = normalize(lic.nombre)
            for kw in include:
                if _phrase_re(normalize(kw)).search(norm):
                    kw_counter[kw] += 1

    return EvalResult(
        total_licitaciones=len(licitaciones),
        matched_licitaciones=matched,
        keyword_counts=dict(kw_counter),
    )


def evaluate_file(
    data_path: Path,
    config_path: Path | None = None,
) -> EvalResult:
    """Carga licitaciones desde un JSON y las evalúa con la configuración YAML.

    Args:
        data_path: Ruta al archivo JSON con la clave 'Listado'.
        config_path: Ruta al archivo config.yaml (por defecto config.yaml en raíz).

    Returns:
        EvalResult con las métricas calculadas.

    Raises:
        FileNotFoundError: Si el archivo JSON o config.yaml no existen.
    """
    if not data_path.exists():
        raise FileNotFoundError(f"Archivo de licitaciones no encontrado: {data_path}")

    cfg_file = config_path or (_ROOT / "config.yaml")
    if not cfg_file.exists():
        raise FileNotFoundError(f"Archivo config.yaml no encontrado: {cfg_file}")

    cfg = load_config(config_path=cfg_file, require_secrets=False)

    with data_path.open(encoding="utf-8") as fh:
        raw_data = json.load(fh)

    licitaciones = parse_licitaciones(raw_data)
    return evaluate_licitaciones(licitaciones, cfg.include, cfg.exclude)


def format_report(result: EvalResult) -> str:
    """Formatea el resultado de la evaluación para impresión en consola.

    Args:
        result: Instancia de EvalResult a formatear.

    Returns:
        String con el reporte estructurado en 3 secciones.
    """
    pct = (
        (len(result.matched_licitaciones) / result.total_licitaciones * 100)
        if result.total_licitaciones > 0
        else 0.0
    )

    lines: list[str] = [
        "=" * 70,
        "EVALUACIÓN DEL MATCHER (MERCADO PÚBLICO)",
        "=" * 70,
        "",
        "(1) RESUMEN GENERAL:",
        f"    Total de licitaciones evaluadas : {result.total_licitaciones}",
        (
            f"    Total de coincidencias          : "
            f"{len(result.matched_licitaciones)} ({pct:.2f}%)"
        ),
        "",
        f"(2) TÍTULOS COINCIDENTES ({len(result.matched_licitaciones)}):",
    ]

    if result.matched_licitaciones:
        for idx, lic in enumerate(result.matched_licitaciones, 1):
            lines.append(f"    {idx}. [{lic.codigo_externo}] {lic.nombre}")
    else:
        lines.append("    (Sin coincidencias)")

    lines.extend(
        [
            "",
            "(3) COINCIDENCIAS POR KEYWORD DE INCLUDE:",
        ]
    )

    for kw, count in result.keyword_counts.items():
        marcador = f"-> {count} hit(s)" if count > 0 else "   0"
        lines.append(f"    - {kw:<30}: {marcador}")

    lines.append("=" * 70)
    return "\n".join(lines)


def main() -> int:
    """Punto de entrada de línea de comandos."""
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(
        description="Evalúa el matcher sobre un volcado JSON de licitaciones."
    )
    parser.add_argument(
        "data_path",
        nargs="?",
        default=str(_ROOT / "data" / "full_list.json"),
        help="Ruta al archivo JSON (por defecto data/full_list.json).",
    )
    parser.add_argument(
        "--config",
        dest="config_path",
        default=str(_ROOT / "config.yaml"),
        help="Ruta a config.yaml (por defecto config.yaml en raíz).",
    )
    args = parser.parse_args()

    data_path = Path(args.data_path)
    config_path = Path(args.config_path)

    try:
        result = evaluate_file(data_path, config_path)
    except FileNotFoundError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:  # noqa: BLE001
        print(f"Error inesperado durante la evaluación: {exc}", file=sys.stderr)
        return 1

    print(format_report(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
