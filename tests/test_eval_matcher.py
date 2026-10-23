"""Tests para scripts/eval_matcher.py — sin red."""

from pathlib import Path

from mapache.client import Licitacion
from scripts.eval_matcher import evaluate_file, evaluate_licitaciones, format_report

FIXTURE_PATH = Path(__file__).parent / "fixtures" / "licitaciones_sample.json"
CONFIG_PATH = Path(__file__).parent.parent / "config.yaml"


def test_eval_matcher_fixture_existente() -> None:
    """Verifica que evaluate_file corre sobre licitaciones_sample.json sin errores."""
    result = evaluate_file(FIXTURE_PATH, CONFIG_PATH)

    assert result.total_licitaciones == 15
    # En licitaciones_sample.json no hay licitaciones de desarrollo/TI según config.yaml
    assert len(result.matched_licitaciones) == 0
    assert isinstance(result.keyword_counts, dict)
    assert len(result.keyword_counts) > 0
    assert all(count == 0 for count in result.keyword_counts.values())

    reporte = format_report(result)
    assert "(1) RESUMEN GENERAL:" in reporte
    assert "(2) TÍTULOS COINCIDENTES" in reporte
    assert "(3) COINCIDENCIAS POR KEYWORD DE INCLUDE:" in reporte


def test_eval_matcher_con_coincidencias() -> None:
    """Verifica que evaluate_licitaciones identifica coincidencias y cuenta keywords."""
    lics = [
        Licitacion(
            codigo_externo="111-1-LE26",
            nombre="Desarrollo Web de Plataforma Web Municipal",
            codigo_estado=5,
            fecha_cierre="2026-10-30T15:00:00",
        ),
        Licitacion(
            codigo_externo="222-2-LE26",
            nombre="Adquisición de Insumos Computacionales",
            codigo_estado=5,
            fecha_cierre="2026-10-30T15:00:00",
        ),
    ]

    include = ["desarrollo web", "plataforma web", "software a medida"]
    exclude = ["insumos computacionales"]

    result = evaluate_licitaciones(lics, include, exclude)

    assert result.total_licitaciones == 2
    assert len(result.matched_licitaciones) == 1
    assert result.matched_licitaciones[0].codigo_externo == "111-1-LE26"
    assert result.keyword_counts["desarrollo web"] == 1
    assert result.keyword_counts["plataforma web"] == 1
    assert result.keyword_counts["software a medida"] == 0

    reporte = format_report(result)
    assert "111-1-LE26" in reporte
    assert "Desarrollo Web de Plataforma Web Municipal" in reporte
