"""Filtrado de licitaciones por keywords de inclusión/exclusión.

Reglas (spec Fase 1):
- Normalizar: minúsculas, sin tildes, sin puntuación.
- Coincidencia por **palabra/frase completa** (límite de palabra):
  "web" NO coincide con "webinar"; "software a medida" NO coincide
  con "licencias de software" (frases distintas).
- Lógica: include(cualquiera) AND NOT exclude(cualquiera).
"""

from __future__ import annotations

import re
import unicodedata
from functools import lru_cache


@lru_cache(maxsize=32768)  # los mismos nombres se comparan con cada rubro
def normalize(text: str) -> str:
    """Normaliza texto a minúsculas sin tildes ni puntuación.

    Pasos:
    1. Convertir a minúsculas.
    2. Descomponer NFD y eliminar marcas de acento (categoría Mn).
    3. Reemplazar caracteres no alfanuméricos/espacio por espacio.
    4. Colapsar espacios múltiples y hacer strip.

    Args:
        text: Cadena de texto arbitraria.

    Returns:
        Texto normalizado, listo para comparación.
    """
    text = text.lower()
    text = "".join(
        c for c in unicodedata.normalize("NFD", text) if unicodedata.category(c) != "Mn"
    )
    text = re.sub(r"[^\w\s]", " ", text, flags=re.UNICODE)
    return re.sub(r"\s+", " ", text).strip()


def _phrase_re(phrase_norm: str) -> re.Pattern[str]:
    """Compila patrón con límite de palabra y plural opcional (s/es) por palabra.

    Cada palabra de la frase acepta opcionalmente ``s`` o ``es`` al final,
    por lo que keywords en singular coinciden con texto en plural::

        "sistema informatico" coincide con "sistemas informaticos"

    El límite ``\\b`` en los bordes del patrón completo garantiza que:

    - ``"web"`` no activa ``"webinar"`` ni ``"webinars"``
      (después de consumir ``web``, `(?:es|s)?`` no puede tomar ``'i'``
      y ``\\b`` falla porque el siguiente carácter sigue siendo de palabra).
    - ``"webs"`` sí coincide con keyword ``"web"``.
    """
    words = phrase_norm.split()
    word_patterns = [re.escape(w) + r"(?:es|s)?" for w in words]
    pattern = r"\s+".join(word_patterns)
    return re.compile(r"\b" + pattern + r"\b", re.UNICODE)


@lru_cache(maxsize=4096)
def _patron(phrase: str) -> re.Pattern[str]:
    """Patrón de una frase cruda; en caché porque se evalúa contra miles de ítems."""
    return _phrase_re(normalize(phrase))


def coincidencia(nombre: str, include: list[str], exclude: list[str]) -> str | None:
    """Primera frase de ``include`` que coincide con ``nombre``, tal como viene.

    ``None`` si ninguna coincide o si alguna de ``exclude`` coincide (misma lógica
    que :func:`matches`). Sirve para mostrar por qué apareció un ítem.
    """
    text_norm = normalize(nombre)
    frase = next((f for f in include if _patron(f).search(text_norm)), None)
    if frase is None or any(_patron(f).search(text_norm) for f in exclude):
        return None
    return frase


def matches(nombre: str, include: list[str], exclude: list[str]) -> bool:
    """Decide si una licitación es relevante según las listas include/exclude.

    Lógica: la licitación se selecciona si y solo si:
    - Al menos una frase de ``include`` coincide con ``nombre`` (palabra completa), Y
    - Ninguna frase de ``exclude`` coincide con ``nombre`` (palabra completa).

    Tanto ``nombre`` como las frases de las listas se normalizan antes de comparar,
    por lo que mayúsculas, tildes y puntuación no afectan el resultado.

    Args:
        nombre: Campo ``Nombre`` de la licitación tal como lo devuelve la API.
        include: Frases de inclusión (crudas o normalizadas).
        exclude: Frases de exclusión (crudas o normalizadas).

    Returns:
        ``True`` si la licitación debe notificarse, ``False`` en caso contrario.
    """
    return coincidencia(nombre, include, exclude) is not None
