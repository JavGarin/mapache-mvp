"""Tests para scripts/fetch_full.py — sin red real."""

from __future__ import annotations

from unittest.mock import patch

import pytest
import requests

from scripts import fetch_full


def test_sin_ticket_falla(
    monkeypatch: pytest.MonkeyPatch, tmp_path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Sin MP_TICKET retorna 1 y no hace solicitudes."""
    monkeypatch.delenv("MP_TICKET", raising=False)
    monkeypatch.setattr(fetch_full, "_ROOT", tmp_path)
    with patch("requests.get") as mock_get:
        assert fetch_full.main() == 1
    mock_get.assert_not_called()


def test_error_de_red_no_imprime_ticket(
    monkeypatch: pytest.MonkeyPatch, tmp_path, capsys: pytest.CaptureFixture[str]
) -> None:
    """La excepción de requests trae la URL con el ticket: no debe mostrarse."""
    secret = "SUPER_SECRET_TICKET_FULL"
    monkeypatch.setenv("MP_TICKET", secret)
    monkeypatch.setattr(fetch_full, "_ROOT", tmp_path)
    err = requests.ConnectionError(f"https://x/licitaciones.json?ticket={secret}")
    with patch("requests.get", side_effect=err):
        assert fetch_full.main() == 1
    out = capsys.readouterr()
    assert secret not in out.out + out.err
