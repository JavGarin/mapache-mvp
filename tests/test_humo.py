"""Prueba de humo integral: CLI → SQLite → Telegram → web, con fixtures reales.

Solo se simula la red (HTTP) y el reloj; el resto es el código de producción.
"""

from __future__ import annotations

import copy
import json
from datetime import datetime
from functools import partial
from pathlib import Path
from unittest.mock import MagicMock

import pytest
import requests
from fastapi.testclient import TestClient

import mapache.__main__ as cli
import mapache.web as web
from mapache.client import Ubicacion
from mapache.notifier import ATRIBUCION
from mapache.store import open_db

FIXTURES = Path(__file__).parent / "fixtures"
AHORA = "2026-10-19T17:00:00+00:00"  # licitaciones de la muestra aún abiertas
AHORA_CA = "2026-10-29T23:00:00+00:00"  # 20:00 en Chile, tras la muestra v2

CONFIG = """
max_per_run: 0
include: [personal ti]
exclude: []
compra_agil:
  search_url: "https://example.test"
  max_pages: 1
  include: [minibus]
  exclude: []
"""


def _json(data: dict) -> MagicMock:
    resp = MagicMock(status_code=200)
    resp.json.return_value = data
    return resp


def _fixture(nombre: str) -> dict:
    return json.loads((FIXTURES / nombre).read_text(encoding="utf-8"))


def test_humo_bot_y_web(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Dos corridas del bot y una búsqueda web sobre la misma base."""
    config = tmp_path / "config.yaml"
    config.write_text(CONFIG, encoding="utf-8")
    db = tmp_path / "humo.db"
    for var in ("MP_TICKET", "TELEGRAM_TOKEN", "TELEGRAM_CHAT_ID"):
        monkeypatch.setenv(var, "dummy")

    compra_agil = _fixture("compra_agil_sample.json")
    compra_agil["payload"]["paginacion"]["total_paginas"] = 1
    telegram = MagicMock(return_value=_json({"ok": True}))
    v1 = MagicMock(return_value=_json(_fixture("licitaciones_sample.json")))
    detalle = _fixture("compra_agil_detalle_sample.json")
    detalle["payload"]["estado"]["codigo"] = "publicada"

    def api_v2(url: str, **_: object) -> MagicMock:
        return _json(compra_agil if url.endswith("/compra-agil") else detalle)

    v2 = MagicMock(side_effect=api_v2)
    monkeypatch.setattr(requests.Session, "get", v1)
    monkeypatch.setattr(requests, "get", v2)
    monkeypatch.setattr(requests, "post", telegram)
    for nombre, ahora in (
        ("run_pipeline", AHORA),
        ("sync_compra_agil", AHORA_CA),
        ("notificar_compra_agil", AHORA_CA),
        ("releer_abiertas", AHORA_CA),
    ):
        original = getattr(cli, nombre)
        monkeypatch.setattr(cli, nombre, partial(original, now_fn=lambda a=ahora: a))

    monkeypatch.setattr(
        cli,
        "notificar_compra_agil",
        partial(cli.notificar_compra_agil, sleep_fn=lambda _: None),
    )

    ubicacion = MagicMock(return_value=Ubicacion("Región del Maule", "Talca"))
    monkeypatch.setattr(
        cli,
        "consultar_regiones",
        partial(
            cli.consultar_regiones,
            now_fn=lambda: AHORA,
            ubicacion_fn=ubicacion,
            sleep_fn=lambda _: None,
        ),
    )

    args = ["--config", str(config), "--db", str(db)]

    # Corrida 1: avisa la licitación; Compra Ágil solo siembra.
    assert cli.main(args) == 0
    textos = [c.kwargs["json"]["text"] for c in telegram.call_args_list]
    assert len(textos) == 1
    assert "idlicitacion=1002584-14-LP26" in textos[0]
    assert ATRIBUCION in textos[0]

    # Corrida 2: no repite nada y avisa solo la Compra Ágil recién publicada.
    items = compra_agil["payload"]["items"]
    nueva = copy.deepcopy(next(i for i in items if i["codigo"] == "4134-712-COT26"))
    nueva["codigo"] = "9999-1-COT26"
    nueva["fechas"]["fecha_publicacion"] = "2026-10-29 19:58"
    items.insert(0, nueva)
    telegram.reset_mock()
    assert cli.main(args) == 0
    textos = [c.kwargs["json"]["text"] for c in telegram.call_args_list]
    assert len(textos) == 1
    assert "ficha?code=9999-1-COT26" in textos[0]
    assert "4134-712-COT26" not in textos[0]
    # Solo la nueva se verificó por detalle.
    detalles = [c.args[0] for c in v2.call_args_list if "COT26" in c.args[0]]
    assert [u.rsplit("/", 1)[1] for u in detalles] == ["9999-1-COT26"]

    # Web: muestra lo que guardó el bot, sin llamar a ninguna API.
    v1.reset_mock()
    v2.reset_mock()
    monkeypatch.setattr(web, "_CACHE", None)
    monkeypatch.setattr(web, "connect", lambda *_: open_db(db))
    monkeypatch.setattr(web, "load_config", partial(cli.load_config, config))
    monkeypatch.setattr(web, "_ahora", lambda: datetime.fromisoformat(AHORA))
    respuesta = TestClient(web.app).post("/api/search")
    assert respuesta.status_code == 200
    for codigo in ("1002584-14-LP26", "4134-712-COT26", "9999-1-COT26"):
        assert codigo in respuesta.text
    assert not v1.called
    assert not v2.called
