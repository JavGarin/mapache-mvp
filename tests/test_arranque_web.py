"""Arranque de la web: local por defecto, abierta a la red solo si está protegida."""

from __future__ import annotations

import json
import runpy
from pathlib import Path
from unittest.mock import MagicMock

import pytest
import uvicorn

import mapache.web as web
from mapache.config import ConfigError


@pytest.fixture()
def run(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    falso = MagicMock()
    monkeypatch.setattr(uvicorn, "run", falso)
    return falso


def _publicar(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SUPABASE_URL", "https://ref.supabase.co")
    monkeypatch.setenv("SUPABASE_PUBLISHABLE_KEY", "k")
    monkeypatch.setenv("MAPACHE_URL", "https://mapache.example")
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:s3creta@h/db")


def test_local_solo_escucha_en_el_equipo(
    run: MagicMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PORT", "9000")  # no basta para abrirla a la red
    web.main()
    assert run.call_args.kwargs["host"] == "127.0.0.1"
    assert run.call_args.kwargs["port"] == 8000


def test_publicada_usa_el_puerto_del_servidor(
    run: MagicMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    _publicar(monkeypatch)
    monkeypatch.setenv("PORT", "10000")
    web.main()
    assert run.call_args.kwargs["host"] == "0.0.0.0"
    assert run.call_args.kwargs["port"] == 10000


def test_no_registra_direcciones(run: MagicMock) -> None:
    """La vuelta de Google trae el código de acceso en la dirección."""
    web.main()
    assert run.call_args.kwargs["access_log"] is False


@pytest.mark.parametrize(
    ("variable", "valor"),
    [
        ("SUPABASE_URL", ""),
        ("DATABASE_URL", ""),
        ("MAPACHE_URL", "http://mapache.example"),
        ("PORT", "abc"),
    ],
)
def test_publicada_incompleta_no_arranca(
    run: MagicMock, monkeypatch: pytest.MonkeyPatch, variable: str, valor: str
) -> None:
    _publicar(monkeypatch)
    monkeypatch.setenv(variable, valor)
    with pytest.raises(SystemExit) as exc:
        web.main()
    assert variable.split("_")[0] in str(exc.value)
    assert "s3creta" not in str(exc.value)
    run.assert_not_called()


# --- Vercel: carga ``app.py`` sin pasar por ``main`` -------------------------

RAIZ = Path(__file__).parent.parent


def _cargar_vercel() -> dict[str, object]:
    return runpy.run_path(str(RAIZ / "app.py"))


def test_vercel_publica_la_misma_app(monkeypatch: pytest.MonkeyPatch) -> None:
    _publicar(monkeypatch)
    assert _cargar_vercel()["app"] is web.app


def test_vercel_admite_el_codigo_por_correo(monkeypatch: pytest.MonkeyPatch) -> None:
    """Los intentos viven en la base y el envío no depende de una tarea de fondo."""
    _publicar(monkeypatch)
    monkeypatch.setenv("TURNSTILE_SITE_KEY", "0x4AAAAAAAsitio")
    monkeypatch.setenv("TURNSTILE_SECRET_KEY", "0x4AAAAAAAsecreto")
    assert _cargar_vercel()["app"] is web.app


@pytest.mark.parametrize(
    ("variable", "valor"),
    [
        ("SUPABASE_URL", ""),
        ("DATABASE_URL", ""),
        ("MAPACHE_URL", ""),  # sin ella sería una web local, sin protección
        ("MAPACHE_URL", "http://mapache.example"),
        ("TURNSTILE_SITE_KEY", "1x00000000000000000000AA"),  # clave de prueba
    ],
)
def test_vercel_incompleta_no_arranca(
    monkeypatch: pytest.MonkeyPatch, variable: str, valor: str
) -> None:
    _publicar(monkeypatch)
    monkeypatch.setenv(variable, valor)
    if variable == "TURNSTILE_SITE_KEY":
        monkeypatch.setenv("TURNSTILE_SECRET_KEY", "secreta")
    with pytest.raises(ConfigError) as exc:
        _cargar_vercel()
    assert variable.split("_")[0] in str(exc.value)
    assert "s3creta" not in str(exc.value)


def test_vercel_corre_junto_a_la_base() -> None:
    """Supabase está en São Paulo (sa-east-1); Vercel usa Washington por defecto."""
    datos = json.loads((RAIZ / "vercel.json").read_text(encoding="utf-8"))
    assert datos["regions"] == ["gru1"]
