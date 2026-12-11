"""A2c: ingesta de Compra Ágil en ``items`` con marca de agua (sin red ni reloj)."""

import json
import sqlite3
from functools import partial
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from mapache.compra_agil import (
    CompraAgil,
    CompraAgilError,
    FetchResult,
    parse_compra_agil,
)
from mapache.notifier import NotifierError
from mapache.pipeline import (
    confirmar_compra_agil,
    notificar_compra_agil,
    sync_compra_agil,
)
from mapache.store import get_watermark, open_db, set_watermark, upsert_compras_agiles

# 19:52 UTC = 16:52 en Santiago (UTC-3 en diciembre)
NOW = "2026-12-11T19:52:00+00:00"


@pytest.fixture()
def db(tmp_path: Path) -> sqlite3.Connection:
    conn = open_db(tmp_path / "state.db")
    yield conn
    conn.close()


def _ca(code: str, publicacion: str, cierre: str = "") -> CompraAgil:
    return CompraAgil(
        codigo=code,
        nombre=f"Compra {code}",
        estado="publicada",
        cierre=cierre,
        publicacion=publicacion,
    )


def _fetch_ok(items: list[CompraAgil], truncated: bool = False) -> MagicMock:
    return MagicMock(
        return_value=FetchResult(
            items=items,
            paginas_leidas=1,
            total_resultados=len(items),
            truncated=truncated,
        )
    )


def test_parse_compra_agil_conserva_fecha_publicacion() -> None:
    """La fecha de publicación (hora de Chile, tal cual la API) alimenta la marca
    de agua."""
    payload = {
        "success": "OK",
        "payload": {
            "items": [
                {
                    "codigo": "1-2-COT26",
                    "nombre": "Sitio web",
                    "estado": {"codigo": "publicada"},
                    "fechas": {
                        "fecha_publicacion": "2026-12-11 16:49",
                        "fecha_cierre": "2026-12-14 10:00",
                    },
                }
            ]
        },
    }
    (item,) = parse_compra_agil(payload)
    assert item.publicacion == "2026-12-11 16:49"


def test_upsert_compras_agiles_inserta_y_actualiza(db: sqlite3.Connection) -> None:
    item = _ca("1-2-COT26", "2026-12-11 16:49", cierre="2026-12-14T10:00:00+00:00")
    upsert_compras_agiles(db, [item], now="2026-12-11T10:00:00+00:00")
    upsert_compras_agiles(db, [item], now="2026-12-11T22:00:00+00:00")

    rows = db.execute(
        "SELECT source, code, nombre, cierre, first_seen_at, last_seen_at FROM items"
    ).fetchall()
    assert rows == [
        (
            "compra_agil",
            "1-2-COT26",
            "Compra 1-2-COT26",
            "2026-12-14T10:00:00+00:00",
            "2026-12-11T10:00:00+00:00",
            "2026-12-11T22:00:00+00:00",
        )
    ]


def test_upsert_compras_agiles_guarda_url_de_ficha(db: sqlite3.Connection) -> None:
    upsert_compras_agiles(db, [_ca("1-2-COT26", "2026-12-11 16:49")], now=NOW)
    assert db.execute("SELECT url FROM items").fetchone() == (
        "https://buscador.mercadopublico.cl/ficha?code=1-2-COT26",
    )


def test_upsert_compras_agiles_cierre_vacio_es_null(db: sqlite3.Connection) -> None:
    upsert_compras_agiles(db, [_ca("X", "2026-12-11 16:49")], now=NOW)
    assert db.execute("SELECT cierre FROM items").fetchone() == (None,)


def test_sync_sin_marca_de_agua_carga_ultimas_48_horas(
    db: sqlite3.Connection,
) -> None:
    """Primera vez: desde = ahora en Chile - 48 h, en el formato que acepta la API."""
    fetch = _fetch_ok([_ca("A", "2026-12-11 16:49"), _ca("B", "2026-12-11 16:30")])
    items = sync_compra_agil(db, ticket="t", now_fn=lambda: NOW, fetch_fn=fetch)

    assert len(items) == 2
    assert fetch.call_args.args[1] == "2026-12-09T16:52:00"
    assert db.execute(
        "SELECT COUNT(*) FROM items WHERE source = 'compra_agil'"
    ).fetchone() == (2,)
    # La marca avanza solo al confirmar: publicación más reciente vista
    assert get_watermark(db, "compra_agil") is None
    confirmar_compra_agil(db, items, now_fn=lambda: NOW)
    assert get_watermark(db, "compra_agil") == "2026-12-11T16:49:00"


def test_sync_con_marca_de_agua_continua_desde_ella(db: sqlite3.Connection) -> None:
    set_watermark(db, "compra_agil", "2026-12-11T08:00:00", now=NOW)
    fetch = _fetch_ok([_ca("A", "2026-12-11 09:15")])

    items = sync_compra_agil(db, ticket="t", now_fn=lambda: NOW, fetch_fn=fetch)
    confirmar_compra_agil(db, items, now_fn=lambda: NOW)

    assert fetch.call_args.args[1] == "2026-12-11T08:00:00"
    assert get_watermark(db, "compra_agil") == "2026-12-11T09:15:00"


def test_sync_sin_resultados_no_mueve_marca(db: sqlite3.Connection) -> None:
    set_watermark(db, "compra_agil", "2026-12-11T08:00:00", now=NOW)

    items = sync_compra_agil(db, ticket="t", now_fn=lambda: NOW, fetch_fn=_fetch_ok([]))
    confirmar_compra_agil(db, items, now_fn=lambda: NOW)

    assert items == []
    assert get_watermark(db, "compra_agil") == "2026-12-11T08:00:00"


def test_sync_truncado_avisa(
    db: sqlite3.Connection, caplog: pytest.LogCaptureFixture
) -> None:
    fetch = _fetch_ok([_ca("A", "2026-12-11 16:49")], truncated=True)
    sync_compra_agil(db, ticket="t", now_fn=lambda: NOW, fetch_fn=fetch)
    assert "truncad" in caplog.text.lower()


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _stub_cli(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> MagicMock:
    """CLI sin red: config, notificador y pipeline falsos; sync espiado."""
    import mapache.__main__ as cli

    cfg = MagicMock(mp_ticket="t", telegram_token="x", telegram_chat_id="1")
    monkeypatch.setattr(cli, "load_config", MagicMock(return_value=cfg))
    monkeypatch.setattr(cli, "TelegramNotifier", MagicMock())
    monkeypatch.setattr(
        cli, "run_pipeline", MagicMock(return_value=MagicMock(sent=0, seeded=0))
    )
    sync = MagicMock(return_value=[])
    monkeypatch.setattr(cli, "sync_compra_agil", sync)
    monkeypatch.setattr(cli, "notificar_compra_agil", MagicMock())
    return sync


def test_cli_ejecucion_real_sincroniza_compra_agil(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import mapache.__main__ as cli

    sync = _stub_cli(monkeypatch, tmp_path)
    assert cli.main(["--db", str(tmp_path / "s.db")]) == 0
    assert sync.call_count == 1


def test_cli_fallo_compra_agil_no_rompe_licitaciones(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Si Compra Ágil falla, el aviso de licitaciones ya se hizo: salida 0."""
    import mapache.__main__ as cli

    sync = _stub_cli(monkeypatch, tmp_path)
    sync.side_effect = CompraAgilError("API caída")
    assert cli.main(["--db", str(tmp_path / "s.db")]) == 0


def test_cli_con_fixture_o_dry_run_no_sincroniza(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import mapache.__main__ as cli

    sync = _stub_cli(monkeypatch, tmp_path)
    fixture = tmp_path / "f.json"
    fixture.write_text(json.dumps({"Listado": []}), encoding="utf-8")
    db = ["--db", str(tmp_path / "s.db")]

    assert cli.main(["--fixture", str(fixture), *db]) == 0
    assert cli.main(["--dry-run", *db]) == 0
    assert sync.call_count == 0


# ---------------------------------------------------------------------------
# Avisos de Compra Ágil (Telegram)
# ---------------------------------------------------------------------------


class _Spy:
    def __init__(self) -> None:
        self.messages: list[str] = []

    def send(self, text: str) -> None:
        self.messages.append(text)


def _cfg(include: list[str], exclude: list[str] | None = None, max_per_run: int = 0):
    from mapache.config import AppConfig, CompraAgilConfig

    return AppConfig(
        max_per_run=max_per_run,
        include=[],
        exclude=[],
        mp_ticket="t",
        telegram_token="x",
        telegram_chat_id="1",
        compra_agil=CompraAgilConfig(
            search_url="", max_pages=10, include=include, exclude=exclude or []
        ),
    )


def _cas() -> list[CompraAgil]:
    return [
        CompraAgil(
            "CA-1",
            "Desarrollo sitio web municipal",
            "publicada",
            "2026-12-15T15:00:00+00:00",
            "2026-12-11 16:00",
        ),
        CompraAgil(
            "CA-2",
            "Compra de sillas",
            "publicada",
            "2026-12-15T15:00:00+00:00",
            "2026-12-11 16:00",
        ),
        CompraAgil(
            "CA-3",
            "Software de inventario",
            "publicada",
            "2026-12-13T15:00:00+00:00",
            "2026-12-11 16:00",
        ),
        CompraAgil(
            "CA-4",
            "Sitio web cerrado",
            "publicada",
            "2026-12-11T10:00:00+00:00",
            "2026-12-11 06:00",
        ),
    ]


def test_notificar_envia_coincidencias_abiertas_ordenadas_con_ficha(
    db: sqlite3.Connection,
) -> None:
    spy = _Spy()
    n = notificar_compra_agil(
        db, _cas(), _cfg(["sitio web", "software"]), spy, now_fn=lambda: NOW
    )

    assert n == 2  # CA-2 no coincide; CA-4 ya cerró
    (msg,) = spy.messages
    assert msg.startswith("Mapache: 2 Compras Ágiles nuevas (1/1)")
    assert msg.index("Software de inventario") < msg.index("Desarrollo sitio web")
    assert "https://buscador.mercadopublico.cl/ficha?code=CA-3" in msg
    assert "Fuente: Dirección ChileCompra" in msg
    from mapache.store import is_new

    assert not is_new(db, "CA-1") and not is_new(db, "CA-3")
    assert is_new(db, "CA-2") and is_new(db, "CA-4")


def test_notificar_no_repite_enviadas(db: sqlite3.Connection) -> None:
    cfg = _cfg(["sitio web", "software"])
    notificar_compra_agil(db, _cas(), cfg, _Spy(), now_fn=lambda: NOW)
    spy = _Spy()
    assert notificar_compra_agil(db, _cas(), cfg, spy, now_fn=lambda: NOW) == 0
    assert spy.messages == []


def test_notificar_seed_marca_sin_enviar(db: sqlite3.Connection) -> None:
    """Primera carga (48 h) o --seed: no inundar Telegram."""
    from mapache.pipeline import notificar_compra_agil
    from mapache.store import is_new

    spy = _Spy()
    n = notificar_compra_agil(
        db,
        _cas(),
        _cfg(["sitio web", "software"]),
        spy,
        now_fn=lambda: NOW,
        seed=True,
    )
    assert n == 0 and spy.messages == []
    assert not is_new(db, "CA-1") and not is_new(db, "CA-3")


def test_notificar_sin_include_no_envia(db: sqlite3.Connection) -> None:
    spy = _Spy()
    assert notificar_compra_agil(db, _cas(), _cfg([]), spy, now_fn=lambda: NOW) == 0
    assert spy.messages == []


def test_cli_primera_sincronizacion_es_seed_de_avisos(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Sin marca de agua previa, los avisos de Compra Ágil se siembran."""
    import mapache.__main__ as cli

    _stub_cli(monkeypatch, tmp_path)
    notificar = MagicMock(return_value=0)
    monkeypatch.setattr(cli, "notificar_compra_agil", notificar)
    db_path = tmp_path / "s.db"

    assert cli.main(["--db", str(db_path)]) == 0
    assert notificar.call_args.kwargs["seed"] is True

    conn = open_db(db_path)
    set_watermark(conn, "compra_agil", "2026-12-11T08:00:00", now=NOW)
    conn.close()
    assert cli.main(["--db", str(db_path)]) == 0
    assert notificar.call_args.kwargs["seed"] is False


def test_cli_fallo_de_telegram_no_pierde_avisos(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """C2: si el envío falla, la corrida siguiente relee el lote y avisa."""
    import mapache.__main__ as cli

    _stub_cli(monkeypatch, tmp_path)
    monkeypatch.setattr(cli, "load_config", MagicMock(return_value=_cfg(["compra"])))
    telegram = MagicMock()
    telegram.send.side_effect = [NotifierError("Telegram caído"), None]
    monkeypatch.setattr(cli, "TelegramNotifier", MagicMock(return_value=telegram))

    # La segunda adelanta la marca de agua más allá de la primera.
    publicadas = [
        _ca("2-2-COT26", "2026-12-11 15:30"),
        _ca("1-1-COT26", "2026-12-11 15:00"),
    ]

    def fetch(_ticket: str, desde: str, **_: object) -> FetchResult:
        """Como la API: solo devuelve lo publicado desde la marca de agua."""
        items = [
            ca for ca in publicadas if f"{ca.publicacion.replace(' ', 'T')}:00" >= desde
        ]
        return FetchResult(items, 1, len(items), truncated=False)

    monkeypatch.setattr(
        cli,
        "sync_compra_agil",
        partial(sync_compra_agil, now_fn=lambda: NOW, fetch_fn=fetch),
    )
    monkeypatch.setattr(
        cli,
        "notificar_compra_agil",
        partial(notificar_compra_agil, now_fn=lambda: NOW),
    )
    db_path = tmp_path / "s.db"
    conn = open_db(db_path)
    set_watermark(conn, "compra_agil", "2026-12-11T08:00:00", now=NOW)
    conn.close()

    assert cli.main(["--db", str(db_path)]) == 1
    assert cli.main(["--db", str(db_path)]) == 0
    assert telegram.send.call_count == 2
    reenviado = telegram.send.call_args.args[0]
    assert "1-1-COT26" in reenviado
    assert "2-2-COT26" in reenviado

    conn = open_db(db_path)
    assert get_watermark(conn, "compra_agil") == "2026-12-11T15:30:00"
    conn.close()
