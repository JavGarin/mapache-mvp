"""Los tests no leen el ``.env`` real: sus secretos no deben llegar a ninguno."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import mapache.config as config
import mapache.web as web


def test_el_env_del_proyecto_no_se_carga(monkeypatch: pytest.MonkeyPatch) -> None:
    """Ni la configuración por defecto ni el inicio de la web abren ese archivo."""
    abiertos: list[Path] = []
    original = Path.is_file

    def espia(self: Path) -> bool:
        abiertos.append(self)
        return original(self)

    monkeypatch.setattr(Path, "is_file", espia)
    config.load_config(require_secrets=False)
    with TestClient(web.app):
        pass
    assert config._DEFAULT_ENV not in abiertos


def test_sin_variables_del_proyecto() -> None:
    """Cada test parte sin base remota ni login."""
    # Solo nombres: un fallo no debe imprimir el entorno con sus valores.
    presentes = [v for v in ("DATABASE_URL", "SUPABASE_URL") if v in os.environ]
    assert presentes == []
