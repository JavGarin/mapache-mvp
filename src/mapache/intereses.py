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
Filtro = Callable[[ItemGuardado], str | None]


class Intereses(BaseModel):
    """Lo que el usuario quiere ver. El monto vale solo para Compra Ágil.

    ``regiones`` se guarda, pero en la web filtra el navegador (``en_region``, en los
    avisos): cambiarla no consulta nada.
    """

    rubros: Lista = []
    incluir: Lista = []
    excluir: Lista = []
    regiones: Lista = []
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


def en_region(intereses: Intereses, it: ItemGuardado) -> bool:
    """Si va en sus resultados. Lo que no informa región va siempre, aparte."""
    return not (intereses.regiones and it.region) or it.region in intereses.regiones
