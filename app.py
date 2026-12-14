"""Entrada para Vercel: la web publicada, o un error si le falta protección.

En tu equipo se usa ``python -m mapache.web``.
"""

import sys
from pathlib import Path

# Desde src: config.yaml y assets se buscan a partir de la raíz del repo.
sys.path.insert(0, str(Path(__file__).parent / "src"))

from mapache.web import app, exigir_publicable  # noqa: E402

__all__ = ["app"]

exigir_publicable()
