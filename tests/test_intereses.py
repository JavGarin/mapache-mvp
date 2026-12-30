"""Zona de interés: región y comunas, igual en la web y en los avisos."""

from __future__ import annotations

import pytest

from mapache.intereses import (
    SIN_COMUNA,
    SIN_REGION,
    Intereses,
    aparte,
    en_region,
    otra_comuna,
)
from mapache.store import ItemGuardado

ATACAMA = "Región de Atacama"
COQUIMBO = "Región de Coquimbo"
ZONA = Intereses(
    regiones=[ATACAMA, COQUIMBO], comunas={ATACAMA: ["Caldera", "Diego de Almagro"]}
)


def _item(
    region: str | None, comuna: str | None = None, nombre: str = "Obra"
) -> ItemGuardado:
    return ItemGuardado("1-1-LE26", nombre, None, "", region=region, comuna=comuna)


@pytest.mark.parametrize(
    ("item", "va", "seccion"),
    [
        (_item(ATACAMA, "Caldera"), True, ""),
        (_item(ATACAMA, "Diego De Almagro"), True, ""),  # así lo escribe la API
        (_item(ATACAMA, "Vallenar"), False, ""),
        (_item(ATACAMA, "Copiapó", "Aseo CESFAM CALDERA, etapa 2"), True, ""),
        (_item(ATACAMA, "Copiapó", "Mantención de calderas"), False, ""),
        (_item(ATACAMA, None, "Aseo en Caldera"), True, ""),
        (_item(ATACAMA, None), True, SIN_COMUNA),
        (_item(ATACAMA, ""), True, SIN_COMUNA),
        (_item(COQUIMBO, "Ovalle"), True, ""),  # sin comunas elegidas: completa
        (_item(COQUIMBO, None), True, ""),
        (_item("Región del Maule", "Talca", "Obra en Caldera"), False, ""),
        (_item(None), True, SIN_REGION),
    ],
)
def test_zona_con_comunas(item: ItemGuardado, va: bool, seccion: str) -> None:
    assert en_region(ZONA, item) is va
    if va:
        assert aparte(ZONA, item) == seccion


def test_intereses_guardados_antes_de_las_comunas_siguen_igual() -> None:
    antiguos = Intereses(**{"regiones": [ATACAMA]})
    assert antiguos.comunas == {}
    assert en_region(antiguos, _item(ATACAMA, "Vallenar"))
    assert aparte(antiguos, _item(ATACAMA)) == ""


def test_sin_region_elegida_las_comunas_no_filtran() -> None:
    suelta = Intereses(comunas={ATACAMA: ["Caldera"]})
    assert en_region(suelta, _item(ATACAMA, "Vallenar"))
    assert aparte(suelta, _item(None)) == ""


def test_otra_comuna_es_solo_de_una_region_elegida() -> None:
    assert otra_comuna(ZONA, _item(ATACAMA, "Vallenar"))
    assert not otra_comuna(ZONA, _item(ATACAMA, "Caldera"))
    assert not otra_comuna(ZONA, _item(ATACAMA, None))
    assert not otra_comuna(ZONA, _item("Región del Maule", "Talca"))
    assert not otra_comuna(Intereses(), _item(ATACAMA, "Vallenar"))
