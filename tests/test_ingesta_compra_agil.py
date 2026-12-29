"""A2c: ingesta de Compra Ágil en ``items`` con marca de agua (sin red ni reloj)."""

import json
import sqlite3
from functools import partial
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from mapache.compra_agil import (
    CompraAgil,
    CompraAgilDetalle,
    CompraAgilError,
    FetchResult,
    parse_compra_agil,
)
from mapache.notifier import NotifierError
from mapache.pipeline import (
    CA_MAX_DETALLES,
    CA_MAX_PAGINAS_RELECTURA,
    confirmar_compra_agil,
    notificar_compra_agil,
    releer_abiertas,
    sync_compra_agil,
)
from mapache.store import (
    get_watermark,
    listar_abiertos,
    mark_sent,
    open_db,
    set_watermark,
    upsert_compras_agiles,
)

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
    monkeypatch.setattr(cli, "notificar_compra_agil", MagicMock(return_value=0))
    monkeypatch.setattr(cli, "releer_abiertas", MagicMock(return_value=[]))
    monkeypatch.setattr(cli, "consultar_regiones", MagicMock())
    return sync


def test_cli_ejecucion_real_sincroniza_compra_agil(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import mapache.__main__ as cli

    sync = _stub_cli(monkeypatch, tmp_path)
    assert cli.main(["--db", str(tmp_path / "s.db")]) == 0
    assert sync.call_count == 1


def test_cli_total_final_suma_licitaciones_y_compra_agil(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Corrida del 2026-12-15: 5 licitaciones y 8 de Compra Ágil decían "5"."""
    import mapache.__main__ as cli

    _stub_cli(monkeypatch, tmp_path)
    cli.run_pipeline.return_value = MagicMock(sent=5, seeded=0)
    cli.notificar_compra_agil.return_value = 8
    with caplog.at_level("INFO", logger="mapache"):
        assert cli.main(["--db", str(tmp_path / "s.db")]) == 0
    assert (
        "Notificaciones enviadas: 13 (licitaciones: 5, Compra Ágil: 8)" in caplog.text
    )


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


def _detalle(
    codigo: str, estado: str = "publicada", cierre: str = ""
) -> CompraAgilDetalle:
    return CompraAgilDetalle(codigo, "", [], estado=estado, cierre=cierre)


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
        partial(notificar_compra_agil, now_fn=lambda: NOW, sleep_fn=lambda _: None),
    )
    monkeypatch.setattr(cli, "fetch_detalle", lambda _t, codigo: _detalle(codigo))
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


# ---------------------------------------------------------------------------
# Segundo llamado: la API extiende el cierre y conserva la fecha de publicación
# ---------------------------------------------------------------------------

# Muestra real (2961-1102-COT26, 2026-12-28): solo cambian las fechas de prueba.
SEGUNDO_LLAMADO = {
    "success": "OK",
    "payload": {
        "items": [
            {
                "codigo": "2961-1102-COT26",
                "nombre": "Compra 2961-1102-COT26",
                "estado": {"id_estado": 2, "codigo": "publicada"},
                "convocatoria": {
                    "estado_convocatoria": 2,
                    "descripcion": "Segundo llamado",
                },
                "fechas": {
                    "fecha_publicacion": "2026-12-09 11:32",
                    "fecha_cierre": "2026-12-12 08:53",
                    "fecha_cierre_primer_llamado": "2026-12-10T11:35:00Z",
                    "fecha_cierre_segundo_llamado": "2026-12-12T08:53:39.617Z",
                },
            }
        ]
    },
}


def _cerrada_en_primer_llamado(db: sqlite3.Connection) -> None:
    """La base conoce la compra solo con el cierre del primer llamado."""
    vieja = _ca("2961-1102-COT26", "2026-12-09 11:32", "2026-12-10T14:35:00+00:00")
    upsert_compras_agiles(db, [vieja], now="2026-12-09T23:17:00+00:00")
    set_watermark(db, "compra_agil", "2026-12-11T08:00:00", now=NOW)


def test_releer_reabre_la_compra_en_segundo_llamado(db: sqlite3.Connection) -> None:
    _cerrada_en_primer_llamado(db)
    assert listar_abiertos(db, "compra_agil", NOW).items == []
    fetch = MagicMock(return_value=parse_compra_agil(SEGUNDO_LLAMADO))

    items = releer_abiertas(db, ticket="t", now_fn=lambda: NOW, fetch_fn=fetch)

    # Publicadas hace más de 24 h, en hora de Chile.
    assert fetch.call_args.kwargs["hasta"] == "2026-12-10T16:52:00"
    assert fetch.call_args.kwargs["max_pages"] == CA_MAX_PAGINAS_RELECTURA
    assert [ca.codigo for ca in items] == ["2961-1102-COT26"]
    (abierta,) = listar_abiertos(db, "compra_agil", NOW).items
    assert abierta.cierre.isoformat() == "2026-12-12T11:53:00+00:00"
    assert get_watermark(db, "compra_agil") == "2026-12-11T08:00:00"


def test_cli_consulta_regiones_solo_en_corridas_reales(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import mapache.__main__ as cli

    _stub_cli(monkeypatch, tmp_path)
    db = ["--db", str(tmp_path / "s.db")]
    fixture = Path(__file__).parent / "fixtures" / "licitaciones_sample.json"
    for extra in (["--seed"], ["--dry-run"], ["--fixture", str(fixture)]):
        assert cli.main([*extra, *db]) == 0
    assert not cli.consultar_regiones.called  # type: ignore[attr-defined]
    assert cli.main(db) == 0
    assert cli.consultar_regiones.call_count == 1  # type: ignore[attr-defined]


def _cli_con_relectura(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, relectura: MagicMock
) -> tuple[MagicMock, Path]:
    """CLI con la relectura simulada y el aviso de producción."""
    import mapache.__main__ as cli

    _stub_cli(monkeypatch, tmp_path)
    monkeypatch.setattr(cli, "load_config", MagicMock(return_value=_cfg(["compra"])))
    telegram = MagicMock()
    monkeypatch.setattr(cli, "TelegramNotifier", MagicMock(return_value=telegram))
    monkeypatch.setattr(cli, "releer_abiertas", relectura)
    monkeypatch.setattr(
        cli,
        "notificar_compra_agil",
        partial(notificar_compra_agil, now_fn=lambda: NOW, sleep_fn=lambda _: None),
    )
    return telegram, tmp_path / "s.db"


@pytest.mark.parametrize("ya_avisada, mensajes", [(False, 1), (True, 0)])
def test_cli_avisa_el_segundo_llamado_solo_si_no_se_aviso(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    ya_avisada: bool,
    mensajes: int,
) -> None:
    import mapache.__main__ as cli

    relectura = MagicMock(return_value=parse_compra_agil(SEGUNDO_LLAMADO))
    telegram, db_path = _cli_con_relectura(monkeypatch, tmp_path, relectura)
    detalle = MagicMock()
    monkeypatch.setattr(cli, "fetch_detalle", detalle)
    conn = open_db(db_path)
    _cerrada_en_primer_llamado(conn)
    if ya_avisada:
        mark_sent(conn, "2961-1102-COT26", NOW)
    conn.close()

    assert cli.main(["--db", str(db_path)]) == 0
    assert cli.main(["--db", str(db_path)]) == 0  # la segunda nunca repite
    assert telegram.send.call_count == mensajes
    assert not detalle.called  # recién leída: no gasta consultas de detalle


def test_cli_fallo_de_la_relectura_no_rompe_la_corrida(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    import mapache.__main__ as cli

    relectura = MagicMock(side_effect=CompraAgilError("API caída"))
    _, db_path = _cli_con_relectura(monkeypatch, tmp_path, relectura)
    nueva = _ca("1-1-COT26", "2026-12-11 15:00")
    monkeypatch.setattr(cli, "sync_compra_agil", MagicMock(return_value=[nueva]))
    monkeypatch.setattr(cli, "fetch_detalle", lambda _t, codigo: _detalle(codigo))
    conn = open_db(db_path)
    set_watermark(conn, "compra_agil", "2026-12-11T08:00:00", now=NOW)
    conn.close()

    assert cli.main(["--db", str(db_path)]) == 0
    assert "API caída" in caplog.text
    conn = open_db(db_path)
    assert get_watermark(conn, "compra_agil") == "2026-12-11T15:00:00"
    conn.close()


def test_cli_primera_carga_no_relee(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import mapache.__main__ as cli

    relectura = MagicMock(return_value=[])
    _, db_path = _cli_con_relectura(monkeypatch, tmp_path, relectura)
    assert cli.main(["--db", str(db_path)]) == 0
    assert not relectura.called


# ---------------------------------------------------------------------------
# A3: verificación por detalle antes de avisar
# ---------------------------------------------------------------------------


def _notificar_con_detalle(
    db: sqlite3.Connection,
    items: list[CompraAgil],
    detalle_fn: MagicMock,
    include: list[str],
    **kwargs: object,
) -> tuple[int, str, list[float]]:
    """Avisa con detalle simulado; devuelve (enviadas, texto, pausas)."""
    spy = _Spy()
    pausas: list[float] = []
    n = notificar_compra_agil(
        db,
        items,
        _cfg(include),
        spy,
        now_fn=lambda: NOW,
        detalle_fn=detalle_fn,
        sleep_fn=pausas.append,
        **kwargs,
    )
    return n, "\n".join(spy.messages), pausas


@pytest.mark.parametrize(
    "estado, cierre",
    [
        ("cancelada", ""),
        ("cerrada", "2026-12-15T15:00:00+00:00"),
        ("publicada", "2026-12-11T19:00:00+00:00"),  # cierre adelantado
    ],
)
def test_detalle_descarta_las_que_ya_no_estan_abiertas(
    db: sqlite3.Connection, estado: str, cierre: str
) -> None:
    from mapache.store import is_new

    def detalle(_ticket: str, codigo: str) -> CompraAgilDetalle:
        if codigo == "CA-3":
            return _detalle(codigo, estado, cierre)
        return _detalle(codigo)

    fetch = MagicMock(side_effect=detalle)
    n, texto, pausas = _notificar_con_detalle(
        db, _cas(), fetch, ["sitio web", "software"]
    )

    assert n == 1
    assert "CA-1" in texto and "CA-3" not in texto
    assert texto.startswith("Mapache: 1 Compras Ágiles nuevas")
    assert is_new(db, "CA-3")  # no se avisó: no se marca
    # Solo las candidatas, con 1 s antes de cada solicitud.
    assert [c.args for c in fetch.call_args_list] == [("t", "CA-3"), ("t", "CA-1")]
    assert pausas == [1.0, 1.0]


def test_detalle_fallido_avisa_igual_y_deja_de_consultar(
    db: sqlite3.Connection, caplog: pytest.LogCaptureFixture
) -> None:
    """Un 429 persistente espera minutos: no insistir con cada candidata."""
    fetch = MagicMock(side_effect=CompraAgilError("HTTP 429"))
    n, texto, _ = _notificar_con_detalle(db, _cas(), fetch, ["sitio web", "software"])

    assert n == 2
    assert "CA-1" in texto and "CA-3" in texto
    assert fetch.call_count == 1
    assert "sin verificar" in caplog.text.lower()


def test_detalle_respeta_el_tope_y_avisa_el_resto(db: sqlite3.Connection) -> None:
    items = [_ca(f"{i}-1-COT26", "2026-12-11 16:00") for i in range(25)]
    fetch = MagicMock(side_effect=lambda _t, codigo: _detalle(codigo))
    n, _, _ = _notificar_con_detalle(db, items, fetch, ["compra"])

    assert CA_MAX_DETALLES == 20
    assert fetch.call_count == CA_MAX_DETALLES
    assert n == 25


def test_detalle_no_se_consulta_en_seed(db: sqlite3.Connection) -> None:
    fetch = MagicMock()
    _notificar_con_detalle(db, _cas(), fetch, ["software"], seed=True)
    assert not fetch.called


def test_cli_verifica_candidatas_por_detalle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import mapache.__main__ as cli

    _stub_cli(monkeypatch, tmp_path)
    assert cli.main(["--db", str(tmp_path / "s.db")]) == 0
    kwargs = cli.notificar_compra_agil.call_args.kwargs
    assert kwargs["detalle_fn"] is cli.fetch_detalle


def test_aviso_incluye_organismo_region_y_monto(db: sqlite3.Connection) -> None:
    """Salen del listado: no dependen de la consulta de detalle."""
    muestra = Path(__file__).parent / "fixtures" / "compra_agil_sample.json"
    items = parse_compra_agil(json.loads(muestra.read_text(encoding="utf-8")))
    ca = next(i for i in items if i.codigo == "2074-55-COT26")
    spy = _Spy()
    notificar_compra_agil(
        db, [ca], _cfg(["pendones"]), spy, now_fn=lambda: "2026-10-29T23:00:00+00:00"
    )
    assert (
        "\nDepartamento Provincial de Educación de Magallanes · "
        "Región de Magallanes y de la Antártica · $260.000\n"
        "https://buscador.mercadopublico.cl/ficha?code=2074-55-COT26"
    ) in spy.messages[0]


@pytest.mark.parametrize(
    "extra",
    [
        {},
        {"institucion": None, "montos": None},
        {"institucion": "x", "montos": {"monto_disponible_clp": "x"}},
        {"montos": {"monto_disponible_clp": 0}},
    ],
)
def test_listado_sin_datos_extra_no_agrega_linea(extra: dict) -> None:
    from mapache.notifier import format_message

    item = {"codigo": "1-2-COT26", "nombre": "Sitio web", **extra}
    (ca,) = parse_compra_agil({"success": "OK", "payload": {"items": [item]}})
    assert format_message(ca) == f"Sitio web\n{ca.url}"
