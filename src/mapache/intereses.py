"""Qué le interesa a una persona: un solo filtro para la web y los avisos."""

from __future__ import annotations

from collections.abc import Callable
from typing import Annotated

from pydantic import BaseModel, Field

from mapache.config import AppConfig
from mapache.matcher import coincidencia, normalize
from mapache.store import ItemGuardado

Texto = Annotated[str, Field(max_length=80)]
Lista = Annotated[list[Texto], Field(max_length=50)]
Comunas = Annotated[list[Texto], Field(max_length=60)]  # la Metropolitana tiene 52
Filtro = Callable[[ItemGuardado], str | None]

# Secciones de lo que no se puede ubicar en la zona elegida.
SIN_COMUNA = "Sin comuna informada"
SIN_REGION = "Sin región informada"


class Intereses(BaseModel):
    """Lo que el usuario quiere ver. El monto vale solo para Compra Ágil.

    ``regiones`` y ``comunas`` se guardan, pero en la web filtra el navegador
    (``en_region``, en los avisos): cambiarlas no consulta nada. Si cambia la regla,
    cambiarla también en ``web.py``.
    """

    rubros: Lista = []
    incluir: Lista = []
    excluir: Lista = []
    regiones: Lista = []
    # Región → comunas elegidas; sin comunas, la región completa.
    comunas: Annotated[dict[Texto, Comunas], Field(max_length=20)] = {}
    monto_min: int = Field(default=0, ge=0)


def _coincide(
    intereses: Intereses, listas: list[tuple[list[str], list[str]]]
) -> Filtro:
    """Frase que hace coincidir el nombre: de algún rubro o propia, sin excluidas.

    Cada rubro aplica sus propias exclusiones; las del usuario valen para todo.
    """
    excluir = [p for p in intereses.excluir if normalize(p)]
    incluir = [p for p in intereses.incluir if normalize(p)]
    grupos = [(inc, exc + excluir) for inc, exc in [*listas, (incluir, [])]]
    return lambda it: next(
        (f for inc, exc in grupos if (f := coincidencia(it.nombre, inc, exc))), None
    )


def filtros(cfg: AppConfig, intereses: Intereses) -> dict[str, Filtro]:
    """Filtro de cada fuente: la frase que coincide, o ``None``. Sin región."""
    # Un rubro guardado que ya no existe se ignora.
    rubros = [p for p in cfg.perfiles if p.nombre in intereses.rubros]
    en_compra_agil = _coincide(
        intereses, [(p.ca_include, p.ca_exclude) for p in rubros]
    )

    def compra_agil(it: ItemGuardado) -> str | None:
        # Sin monto informado se conserva: mejor mostrar que perder.
        if it.monto_clp is not None and it.monto_clp < intereses.monto_min:
            return None
        return en_compra_agil(it)

    return {
        "licitacion": _coincide(intereses, [(p.include, p.exclude) for p in rubros]),
        "compra_agil": compra_agil,
    }


def _en_comunas(elegidas: list[str], it: ItemGuardado) -> bool:
    """Si compra una comuna elegida, o el título la nombra (quizás se entrega ahí)."""
    titulo = f" {normalize(it.nombre)} "
    comuna = normalize(it.comuna or "")
    return any(c == comuna or f" {c} " in titulo for c in map(normalize, elegidas))


def en_region(intereses: Intereses, it: ItemGuardado) -> bool:
    """Si va en sus resultados. Lo que no informa región o comuna va siempre, aparte."""
    if not (intereses.regiones and it.region):
        return True
    if it.region not in intereses.regiones:
        return False
    elegidas = intereses.comunas.get(it.region)
    return not (elegidas and it.comuna) or _en_comunas(elegidas, it)


def otra_comuna(intereses: Intereses, it: ItemGuardado) -> bool:
    """Si es de una región elegida, pero de una comuna que no eligió."""
    return it.region in intereses.regiones and not en_region(intereses, it)


def aparte(intereses: Intereses, it: ItemGuardado) -> str:
    """Sección final de lo que no se pudo ubicar en la zona; vacío si se ubicó."""
    if not intereses.regiones:
        return ""
    if not it.region:
        return SIN_REGION
    elegidas = intereses.comunas.get(it.region)
    if elegidas and not it.comuna and not _en_comunas(elegidas, it):
        return SIN_COMUNA
    return ""
