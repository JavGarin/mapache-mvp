"""Aislamiento común: ningún test ve los secretos ni el ``.env`` del equipo."""

from __future__ import annotations

from pathlib import Path

import pytest

import mapache.config as config

VARIABLES = (
    "MP_TICKET",
    "TELEGRAM_TOKEN",
    "TELEGRAM_CHAT_ID",
    "DATABASE_URL",
    "SUPABASE_URL",
    "SUPABASE_PUBLISHABLE_KEY",
    "MAPACHE_URL",
    "TURNSTILE_SITE_KEY",
    "TURNSTILE_SECRET_KEY",
    "TELEGRAM_BOT_USERNAME",
    "TELEGRAM_WEBHOOK_SECRET",
    "PORT",
)


@pytest.fixture(autouse=True)
def _sin_env_real(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Quita las variables del proyecto y desvía el ``.env`` por defecto."""
    for var in VARIABLES:
        monkeypatch.delenv(var, raising=False)
    original = config.load_dotenv
    vacio = tmp_path / "sin.env"

    def cargar(env_path: Path = vacio) -> None:
        original(vacio if env_path == config._DEFAULT_ENV else env_path)

    monkeypatch.setattr(config, "load_dotenv", cargar)
    # Quienes la importaron por nombre (web, scripts) usan la ruta por defecto.
    monkeypatch.setattr(original, "__defaults__", (vacio,))
