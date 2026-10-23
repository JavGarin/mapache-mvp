"""Tests de T6 Pipeline y CLI — sin red, reloj determinista, DB en tmp_path."""

import json
import sqlite3
from pathlib import Path

import pytest

from mapache.__main__ import main
from mapache.config import AppConfig
from mapache.notifier import NotifierError
from mapache.pipeline import run_pipeline
from mapache.store import is_new, open_db

FIXED_NOW = "2026-10-21T15:00:00Z"
FIXTURE_PATH = Path(__file__).parent / "fixtures" / "licitaciones_sample.json"


class MockNotifier:
    """Notificador espía para registrar llamadas en pruebas."""

    def __init__(self, fail_on_call: int | None = None) -> None:
        self.messages: list[str] = []
        self.fail_on_call = fail_on_call
        self._calls = 0

    def send(self, text: str) -> None:
        self._calls += 1
        if self.fail_on_call is not None and self._calls == self.fail_on_call:
            raise NotifierError("Fallo simulado de Telegram")
        self.messages.append(text)


def make_config(
    max_per_run: int = 3,
    include: list[str] | None = None,
    exclude: list[str] | None = None,
) -> AppConfig:
    return AppConfig(
        max_per_run=max_per_run,
        include=include or ["software", "plataforma web", "desarrollo web"],
        exclude=exclude or ["licencias"],
        mp_ticket="dummy-ticket",
        telegram_token="dummy-token",
        telegram_chat_id="dummy-chat-id",
    )


@pytest.fixture()
def db(tmp_path: Path) -> sqlite3.Connection:
    conn = open_db(tmp_path / "test_state.db")
    yield conn
    conn.close()


def test_dry_run_sobre_fixture_muestra_max_3_y_no_guarda(
    tmp_path: Path, db: sqlite3.Connection
) -> None:
    """Criterio global 1: --dry-run muestra <= 3 mensajes y no escribe en DB."""
    # Crear un fixture sintético con 5 coincidencias
    data = {
        "Listado": [
            {
                "CodigoExterno": f"COD-{i}",
                "Nombre": f"Desarrollo Web Sistema {i}",
                "CodigoEstado": 5,
                "FechaCierre": f"2026-10-2{i}T12:00:00",
            }
            for i in range(1, 6)
        ]
    }
    fixture_file = tmp_path / "sample_5.json"
    fixture_file.write_text(json.dumps(data), encoding="utf-8")

    cfg = make_config(max_per_run=3)
    notifier = MockNotifier()

    result = run_pipeline(
        config=cfg,
        conn=db,
        notifier=notifier,
        fixture_path=fixture_file,
        dry_run=True,
        now_fn=lambda: FIXED_NOW,
    )

    assert result.total_fetched == 5
    assert result.matched == 5
    assert result.new_matched == 5
    assert result.sent == 3
    assert len(notifier.messages) == 3

    # Formato de mensaje correcto {Nombre}\n{URL}
    for i, msg in enumerate(notifier.messages, 1):
        assert f"Desarrollo Web Sistema {i}" in msg
        assert f"idlicitacion=COD-{i}" in msg

    # En dry-run NO debe guardarse nada en la base de datos
    for i in range(1, 6):
        assert is_new(db, f"COD-{i}") is True


def test_segunda_ejecucion_no_repite_licitaciones(
    tmp_path: Path, db: sqlite3.Connection
) -> None:
    """Criterio global 2: segunda ejecución no repite licitaciones ya enviadas."""
    data = {
        "Listado": [
            {
                "CodigoExterno": f"COD-{i}",
                "Nombre": f"Software Gestión {i}",
                "CodigoEstado": 5,
                "FechaCierre": f"2026-10-2{i}T10:00:00",
            }
            for i in range(1, 6)
        ]
    }
    fixture_file = tmp_path / "sample_5.json"
    fixture_file.write_text(json.dumps(data), encoding="utf-8")

    cfg = make_config(max_per_run=3)

    # 1. Primera ejecución: envía 3
    notif1 = MockNotifier()
    res1 = run_pipeline(
        config=cfg,
        conn=db,
        notifier=notif1,
        fixture_path=fixture_file,
        dry_run=False,
        now_fn=lambda: FIXED_NOW,
    )
    assert res1.sent == 3
    assert len(notif1.messages) == 3
    assert not is_new(db, "COD-1")
    assert not is_new(db, "COD-2")
    assert not is_new(db, "COD-3")

    # 2. Segunda ejecución: solo quedan 2 nuevas
    notif2 = MockNotifier()
    res2 = run_pipeline(
        config=cfg,
        conn=db,
        notifier=notif2,
        fixture_path=fixture_file,
        dry_run=False,
        now_fn=lambda: FIXED_NOW,
    )
    assert res2.sent == 2
    assert len(notif2.messages) == 2
    assert "COD-4" in notif2.messages[0]
    assert "COD-5" in notif2.messages[1]

    # 3. Tercera ejecución: ya no hay ninguna nueva
    notif3 = MockNotifier()
    res3 = run_pipeline(
        config=cfg,
        conn=db,
        notifier=notif3,
        fixture_path=fixture_file,
        dry_run=False,
        now_fn=lambda: FIXED_NOW,
    )
    assert res3.sent == 0
    assert len(notif3.messages) == 0


def test_orden_cierre_mas_proximo(tmp_path: Path, db: sqlite3.Connection) -> None:
    """Ordena licitaciones por cierre más próximo primero; vacías al final."""
    data = {
        "Listado": [
            {
                "CodigoExterno": "TARDE",
                "Nombre": "Software Tarde",
                "CodigoEstado": 5,
                "FechaCierre": "2026-11-15T15:00:00",
            },
            {
                "CodigoExterno": "PRONTO",
                "Nombre": "Software Pronto",
                "CodigoEstado": 5,
                "FechaCierre": "2026-10-22T10:00:00",
            },
            {
                "CodigoExterno": "SIN_FECHA",
                "Nombre": "Software Sin Fecha",
                "CodigoEstado": 5,
                "FechaCierre": "",
            },
        ]
    }
    fixture_file = tmp_path / "order_sample.json"
    fixture_file.write_text(json.dumps(data), encoding="utf-8")

    cfg = make_config(max_per_run=3)
    notifier = MockNotifier()

    run_pipeline(
        config=cfg,
        conn=db,
        notifier=notifier,
        fixture_path=fixture_file,
        dry_run=True,
    )

    # PRONTO (octubre) debe enviarse primero, luego TARDE (noviembre), luego SIN_FECHA
    assert "Software Pronto" in notifier.messages[0]
    assert "Software Tarde" in notifier.messages[1]
    assert "Software Sin Fecha" in notifier.messages[2]


def test_seed_marca_todas_sin_enviar(tmp_path: Path, db: sqlite3.Connection) -> None:
    """--seed marca todas las coincidencias en DB y no emite notificaciones."""
    data = {
        "Listado": [
            {
                "CodigoExterno": f"SEED-{i}",
                "Nombre": f"Plataforma Web {i}",
                "CodigoEstado": 5,
                "FechaCierre": "2026-10-30T10:00:00",
            }
            for i in range(1, 5)
        ]
    }
    fixture_file = tmp_path / "seed_sample.json"
    fixture_file.write_text(json.dumps(data), encoding="utf-8")

    cfg = make_config(max_per_run=3)
    notifier = MockNotifier()

    res = run_pipeline(
        config=cfg,
        conn=db,
        notifier=notifier,
        fixture_path=fixture_file,
        seed=True,
        now_fn=lambda: FIXED_NOW,
    )

    assert res.sent == 0
    assert res.seeded == 4
    assert len(notifier.messages) == 0

    # Todas deben quedar marcadas como enviadas en la DB
    for i in range(1, 5):
        assert is_new(db, f"SEED-{i}") is False


def test_error_telegram_no_guarda_id_fallido(
    tmp_path: Path, db: sqlite3.Connection
) -> None:
    """Si el envío de una licitación falla, esa licitación no se marca en DB."""
    data = {
        "Listado": [
            {
                "CodigoExterno": "COD-OK",
                "Nombre": "Software Exitoso",
                "CodigoEstado": 5,
                "FechaCierre": "2026-10-22T10:00:00",
            },
            {
                "CodigoExterno": "COD-FAIL",
                "Nombre": "Software Fallido",
                "CodigoEstado": 5,
                "FechaCierre": "2026-10-23T10:00:00",
            },
        ]
    }
    fixture_file = tmp_path / "fail_sample.json"
    fixture_file.write_text(json.dumps(data), encoding="utf-8")

    cfg = make_config(max_per_run=3)
    # Falla en el segundo envío
    notifier = MockNotifier(fail_on_call=2)

    with pytest.raises(NotifierError):
        run_pipeline(
            config=cfg,
            conn=db,
            notifier=notifier,
            fixture_path=fixture_file,
            dry_run=False,
            now_fn=lambda: FIXED_NOW,
        )

    # El primero se envió con éxito y se guardó
    assert is_new(db, "COD-OK") is False
    # El segundo falló y NO se guardó (para reintentarse en próxima ejecución)
    assert is_new(db, "COD-FAIL") is True


def test_cli_main_dry_run_y_seed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Verifica ejecución de main() con banderas --dry-run y --seed sobre fixture."""
    data = {
        "Listado": [
            {
                "CodigoExterno": "CLI-1",
                "Nombre": "Plataforma Web CLI Test",
                "CodigoEstado": 5,
                "FechaCierre": "2026-10-30T10:00:00",
            }
        ]
    }
    fixture_file = tmp_path / "cli_sample.json"
    fixture_file.write_text(json.dumps(data), encoding="utf-8")
    db_file = tmp_path / "cli_state.db"

    # 1. Dry run
    code_dry = main(
        [
            "--dry-run",
            "--fixture",
            str(fixture_file),
            "--db",
            str(db_file),
        ]
    )
    assert code_dry == 0
    out_dry = capsys.readouterr().out
    assert "Plataforma Web CLI Test" in out_dry
    assert "[DRY-RUN]" in out_dry

    # 2. Seed
    code_seed = main(
        [
            "--seed",
            "--fixture",
            str(fixture_file),
            "--db",
            str(db_file),
        ]
    )
    assert code_seed == 0
    out_seed = capsys.readouterr().out
    assert "[SEED]" in out_seed
