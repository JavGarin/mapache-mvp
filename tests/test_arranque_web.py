"""Arranque de la web: local por defecto, abierta a la red solo si está protegida."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
import uvicorn

import mapache.web as web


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
