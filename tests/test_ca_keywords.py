"""Tests de regresión para keywords de Compra Ágil (T9-bug-sistema).

Valida que la config corregida elimina falsos positivos de 'sistema' suelto
y mantiene los verdaderos positivos esperados.
"""

from __future__ import annotations

import pytest

from mapache.matcher import matches

# Config corregida de compra_agil (espeja config.yaml sección compra_agil)
_INCLUDE = [
    "pagina web",
    "sitio web",
    "tienda en linea",
    "tienda online",
    "ecommerce",
    "comercio electronico",
    "app",
    "aplicacion movil",
    "landing",
    "hosting",
    "desarrollo web",
    "diseno web",
    "rediseno",
    "mantencion web",
    "software",
    "sistema informatico",
    "sistema de informacion",
    "sistema web",
    "dominio web",
    "portal web",
    "intranet",
    "chatbot",
    "programacion",
]

_EXCLUDE = [
    "licencia",
    "computador",
    "notebook",
    "impresora",
    "toner",
    "insumos",
    "mantencion de vehiculos",
]


class TestFalsePositivosEliminados:
    """Títulos que NO deben coincidir con la config corregida."""

    def test_sistema_estado_verde_excluido(self) -> None:
        titulo = (
            "Impresión de piezas gráficas para una campaña interna "
            "de sensibilización ambiental, enmarcada en el Sistema Estado Verde."
        )
        assert matches(titulo, _INCLUDE, _EXCLUDE) is False

    def test_sistemas_de_audio_excluido(self) -> None:
        assert matches("SISTEMAS DE AUDIO", _INCLUDE, _EXCLUDE) is False


class TestVerdaderosPositivos:
    """Títulos que SÍ deben coincidir con la config corregida."""

    @pytest.mark.parametrize(
        "titulo",
        [
            "Desarrollo de sitio web institucional",
            "Rediseño de página web corporativa",
            "Tienda online para venta de productos",
            "Aplicación móvil para gestión de visitas",
            "App para control de asistencia",
            "Servicio de hosting y dominio web",
            "Sistema informático de inventario",
            "Sistema de información para la gestión",
            "Mantención de portal web",
            "Desarrollo de chatbot institucional",
        ],
    )
    def test_coincide(self, titulo: str) -> None:
        assert matches(titulo, _INCLUDE, _EXCLUDE) is True
