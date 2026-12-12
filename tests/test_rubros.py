"""Rubros sugeridos de ``config.yaml``: casos reales de nombres de la API."""

from __future__ import annotations

import pytest

from mapache.config import Perfil, load_config
from mapache.matcher import matches


@pytest.fixture(scope="module")
def rubros(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Perfil]:
    sin_env = tmp_path_factory.mktemp("rubros") / ".env"  # no cargar secretos
    cfg = load_config(require_secrets=False, env_path=sin_env)
    return {p.nombre: p for p in cfg.perfiles}


@pytest.mark.parametrize(
    ("rubro", "nombre"),
    [
        ("Informática", "Software de Gestión Integral SLEP del Reloncaví"),
        ("Aseo y limpieza", "SERVICIO DE ASEO ESTABLECIMIENTOS SLEP ANTOFAGASTA"),
        ("Aseo y limpieza", "CONVENIO CONTROL DE PLAGAS 2027"),
        ("Construcción y obras", "CONSTRUCCIÓN CANCHAS DE PÁDEL COMUNA DE QUILACO"),
        ("Alimentación y eventos", "SERVICIO DE COFFE BREAK CEREMONIA DE TÍTULOS"),
        ("Transporte", "SERVICIO DE TRANSPORTE ESCOLAR VMJ 2027"),
        ("Capacitación", "SERV. CAPACITACIONES DOCENTES Y  ASISTENTES PIE"),
        ("Salud", "ADQUISICIÓN DE INSUMOS CLINICOS MAIS"),
        ("Ferretería y materiales", "SUMINISTRO DE MATERIALES DE CONSTRUCCIÓN"),
        ("Oficina y computación", "ADQUISICIÓN DE TÓNERES Y TINTAS PARA CESFAM"),
        ("Diseño e imprenta", "SERVICIO DE DISEÑO GRAFICO E IMPRESIÓN"),
        ("Seguridad", "CONVENIO DE GUARDIAS DE SEGURIDAD AÑO 2027"),
        ("Áreas verdes", "MANTENCIÓN DE ÁREAS VERDES Y JARDINES"),
        ("Climatización y ascensores", "MANTENCION ASCENSORES EDIFICIO CAV."),
    ],
)
def test_rubro_encuentra_lo_suyo(
    rubros: dict[str, Perfil], rubro: str, nombre: str
) -> None:
    p = rubros[rubro]
    assert matches(nombre, p.include, p.exclude)


@pytest.mark.parametrize(
    ("rubro", "nombre"),
    [
        ("Aseo y limpieza", "MATERIALES DE ASEO"),
        ("Construcción y obras", "ADQUISICIÓN DE MATERIALES DE CONSTRUCCION"),
        ("Transporte", "Discos duros NVMe para la Subsecretaría de Transportes."),
        ("Capacitación", "SERVICIO DE COFFEE BREAK CAPACITACION DESAM NOGALES"),
        ("Áreas verdes", "COMPRA DE UNIFORMES PARA FUNCIONARIAS DEL JARDIN"),
        ("Climatización y ascensores", "Mantención vehículo Institucional LXSP40"),
    ],
)
def test_rubro_descarta_lo_ajeno(
    rubros: dict[str, Perfil], rubro: str, nombre: str
) -> None:
    p = rubros[rubro]
    assert not matches(nombre, p.include, p.exclude)
