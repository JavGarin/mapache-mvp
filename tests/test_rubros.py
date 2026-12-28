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
        ("Construcción y obras", "REPOSICION SEDE SOCIAL PICHIPEHUENCO LONQUIMAY"),
        ("Construcción y obras", "HABILITACION CAMINOS RURALES SECTOR SUR CANELA"),
        ("Construcción y obras", "SERVICIO DE OBRAS MENORES SML ANTOFAGASTA"),
        ("Construcción y obras", "LP REPARACION TECHUMBRE GIMNASIO KORO PAINA KORI"),
        ("Construcción y obras", "MANTENCION-REPARACION CIERRES PERIMETRALES"),
        ("Construcción y obras", "MEJORAMIENTO OFICINAS ASESORÍA GENERAL DIRECTOR."),
        ("Construcción y obras", "CONSERVACIÓN JUEGOS Y MOBILIARIO URBANO EN PLAZAS"),
        ("Construcción y obras", "CONSERVACION CAUCES NATURALES CON MAQUINARIA"),
        ("Construcción y obras", "DISEÑO Y CONSTRUCCIÓN AMPLIACIÓN CESFAM TALCA"),
        ("Alimentación y eventos", "Producción eventos menores verano 2027"),
        ("Alimentación y eventos", "PRODUCCIÓN ARTÍSTICA FESTIVAL OSORNO FLC 2027"),
        ("Alimentación y eventos", "SERVICIO DE AMPLIFICACION E ILUMINACION ACT 2027"),
        ("Alimentación y eventos", "Desayuno postulantes destacados - 5 de enero"),
        ("Alimentación y eventos", "CATERING-HITO DE ENTREGA DE BECAS MUNICIPALES"),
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
        ("Construcción y obras", "REPOSICIÓN AMBULANCIAS SAMU PROVINCIA ANTOFAGASTA"),
        ("Construcción y obras", "REPOSICIÓN ECOGRÁFOS UNIDADES DE APOYO HCCC"),
        ("Construcción y obras", "INSUMOS MALLAS PARA REPOSICIÓN BODEGA FOLIO PAC 219"),
        (
            "Construcción y obras",
            "MOBILIARIO PROYECTO DE CONSERVACIÓN ESCUELA VILLA MACUL",
        ),
        ("Construcción y obras", "MEJORAMIENTO SALA PROMOTORA - COMPRA DE PINTURA"),
        ("Construcción y obras", "mejoramiento de 10 puntos de videovigilancia"),
        (
            "Construcción y obras",
            "ASESORÍA FISCALIZADOR DE OBRA CONSERVACIÓN H. GRANEROS",
        ),
        ("Construcción y obras", "DISEÑO DE MEJORAMIENTO ESCALERA LUIS COUSIÑO"),
        ("Alimentación y eventos", "SONDAS MÉDICAS DE ALIMENTACIÓN ENTERAL"),
        ("Alimentación y eventos", "MONTACARGAS PARA LA CENTRAL DE ALIMENTACIÓN"),
        ("Alimentación y eventos", "FUENTE DE ALIMENTACIÓN PARA PLC"),
        ("Alimentación y eventos", "COMPRA ABARROTES MES JULIO ALIMENTACION"),
        ("Alimentación y eventos", "GUARDIAS PRIVADOS PARA EVENTO TRILLA 2027"),
        ("Alimentación y eventos", "SEGUROS RESPONSABILIDAD CIVIL PARA EVENTO MASIVO"),
        ("Alimentación y eventos", "CLIMATIZACIÓN PARA EL FESTIVAL DE TEATRO"),
    ],
)
def test_rubro_descarta_lo_ajeno(
    rubros: dict[str, Perfil], rubro: str, nombre: str
) -> None:
    p = rubros[rubro]
    assert not matches(nombre, p.include, p.exclude)
