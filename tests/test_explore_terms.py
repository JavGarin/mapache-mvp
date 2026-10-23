"""Tests para scripts/explore_terms.py — sin red."""

from pathlib import Path

from mapache.client import Licitacion
from scripts.explore_terms import (
    explore_terms_file,
    find_matching_licitaciones,
    format_term_results,
)

FIXTURE_PATH = Path(__file__).parent / "fixtures" / "licitaciones_sample.json"


def test_explore_terms_fixture_busqueda() -> None:
    """Verifica búsqueda de términos sobre el fixture licitaciones_sample.json."""
    # En el fixture:
    # 1. 'SERVICIOS PROFESIONALES PERSONAL TI'
    # 2. 'Adquisición artículos tecnológicos'
    results = explore_terms_file(
        FIXTURE_PATH,
        ["tecnologicos", "ti", "termino_inexistente_xyz"],
    )

    assert len(results["tecnologicos"]) == 1
    assert results["tecnologicos"][0].codigo_externo == "1002588-105-LE26"

    # 'ti' como substring aparece en 'ti' (SERVICIOS PROFESIONALES PERSONAL TI),
    # y también como substring en palabras como 'artículos', 'antisepTICos', etc.
    assert len(results["ti"]) >= 1

    assert len(results["termino_inexistente_xyz"]) == 0


def test_find_matching_licitaciones_normalizacion() -> None:
    """Verifica que find_matching_licitaciones ignora mayúsculas y tildes."""
    lics = [
        Licitacion(
            codigo_externo="111-1",
            nombre="Desarrollo de Plataforma Informática",
            codigo_estado=5,
            fecha_cierre="2026-10-30",
        ),
        Licitacion(
            codigo_externo="222-2",
            nombre="Adquisición de Insumos Médicos",
            codigo_estado=5,
            fecha_cierre="2026-10-30",
        ),
    ]

    # Término con mayúscula y sin tilde busca texto con tilde
    matches = find_matching_licitaciones(lics, "INFORMATICA")
    assert len(matches) == 1
    assert matches[0].codigo_externo == "111-1"

    # Término vacío devuelve lista vacía
    assert find_matching_licitaciones(lics, "   ") == []


def test_format_term_results_limite_y_all() -> None:
    """Verifica formateo con límite 15 y con flag show_all."""
    lics = [
        Licitacion(
            codigo_externo=f"COD-{i}",
            nombre=f"Licitacion software numero {i}",
            codigo_estado=5,
            fecha_cierre="2026-10-30",
        )
        for i in range(20)
    ]

    # Sin show_all (por defecto limita a 15)
    out_limited = format_term_results("software", lics, show_all=False, limit=15)
    assert "Coincidencias encontradas: 20" in out_limited
    assert "COD-0" in out_limited
    assert "COD-14" in out_limited
    assert "COD-15" not in out_limited
    assert "5 más; usa '--all' para ver todos" in out_limited

    # Con show_all
    out_all = format_term_results("software", lics, show_all=True)
    assert "COD-19" in out_all
    assert "más; usa '--all'" not in out_all
