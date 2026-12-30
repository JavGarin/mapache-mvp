"""Tests de T6 Pipeline y CLI — sin red, reloj determinista, DB en tmp_path."""

import json
import sqlite3
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from mapache.__main__ import main
from mapache.client import ClientError, CuotaAgotada, Licitacion, Ubicacion
from mapache.compra_agil import CompraAgil
from mapache.config import AppConfig, CompraAgilConfig
from mapache.cuentas import guardar_intereses
from mapache.notifier import NotifierError, build_messages_with_lics
from mapache.pipeline import (
    MAX_REGIONES,
    PAUSA_DETALLES,
    consultar_regiones,
    run_pipeline,
)
from mapache.store import (
    is_new,
    open_db,
    upsert_compras_agiles,
    upsert_licitaciones,
)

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


def _default_ca_cfg() -> CompraAgilConfig:
    return CompraAgilConfig(
        search_url="",
        max_pages=10,
        include=[],
        exclude=[],
    )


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
        compra_agil=_default_ca_cfg(),
    )


@pytest.fixture()
def db(tmp_path: Path) -> sqlite3.Connection:
    conn = open_db(tmp_path / "test_state.db")
    yield conn
    conn.close()


def test_dry_run_sobre_fixture_muestra_max_3_y_no_guarda(
    tmp_path: Path, db: sqlite3.Connection
) -> None:
    """Criterio global 1: --dry-run envía licitaciones agrupadas y no escribe en DB."""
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
    # Las 3 licitaciones caben en 1 mensaje Telegram
    assert len(notifier.messages) >= 1
    combined = "\n".join(notifier.messages)
    for i in range(1, 4):
        assert f"Desarrollo Web Sistema {i}" in combined
        assert f"idlicitacion=COD-{i}" in combined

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
    combined1 = "\n".join(notif1.messages)
    assert "COD-1" in combined1
    assert "COD-2" in combined1
    assert "COD-3" in combined1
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
    combined2 = "\n".join(notif2.messages)
    assert "COD-4" in combined2
    assert "COD-5" in combined2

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

    # Todas en 1 mensaje; verificar orden por posición en el texto
    assert len(notifier.messages) >= 1
    combined = "\n".join(notifier.messages)
    idx_pronto = combined.index("Software Pronto")
    idx_tarde = combined.index("Software Tarde")
    idx_sin = combined.index("Software Sin Fecha")
    assert idx_pronto < idx_tarde < idx_sin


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


def test_max_per_run_0_envia_todas(tmp_path: Path, db: sqlite3.Connection) -> None:
    """max_per_run=0 significa sin límite: se envían todas las coincidencias nuevas."""
    data = {
        "Listado": [
            {
                "CodigoExterno": f"ALL-{i}",
                "Nombre": f"Software Gestión {i}",
                "CodigoEstado": 5,
                "FechaCierre": f"2026-10-2{i}T10:00:00",
            }
            for i in range(1, 8)
        ]
    }
    fixture_file = tmp_path / "all_sample.json"
    fixture_file.write_text(json.dumps(data), encoding="utf-8")

    cfg = make_config(max_per_run=0)
    notifier = MockNotifier()

    result = run_pipeline(
        config=cfg,
        conn=db,
        notifier=notifier,
        fixture_path=fixture_file,
        dry_run=True,
        now_fn=lambda: FIXED_NOW,
    )

    assert result.sent == 7
    combined = "\n".join(notifier.messages)
    for i in range(1, 8):
        assert f"ALL-{i}" in combined


def test_particion_mensajes_respeta_limite_chars(
    tmp_path: Path, db: sqlite3.Connection
) -> None:
    """build_messages_with_lics divide en bloques <= MAX_MSG_CHARS."""
    from mapache.client import Licitacion
    from mapache.notifier import MAX_MSG_CHARS

    # Cada licitación tiene un nombre largo para forzar múltiples bloques
    nombre_largo = "A" * 500
    lics = [
        Licitacion(
            codigo_externo=f"P-{i}",
            nombre=nombre_largo,
            codigo_estado=5,
            fecha_cierre="2026-10-30T10:00:00",
        )
        for i in range(1, 10)
    ]

    bloques = build_messages_with_lics(lics, max_chars=MAX_MSG_CHARS)

    # Ningún bloque supera el límite
    for texto, lics_bloque in bloques:
        assert len(texto) <= MAX_MSG_CHARS
        # El bloque contiene al menos 1 licitación
        assert len(lics_bloque) >= 1

    # Todas las licitaciones aparecen exactamente una vez
    total_en_bloques = sum(len(b) for _, b in bloques)
    assert total_en_bloques == len(lics)

    # El total de bloques > 1 (las licitaciones no caben en 1)
    assert len(bloques) > 1


def test_encabezado_mensajes_formato_correcto() -> None:
    """Cada mensaje lleva encabezado 'Mapache: N licitaciones nuevas (i/total)'."""
    from mapache.client import Licitacion
    from mapache.notifier import MAX_MSG_CHARS

    lics = [
        Licitacion(
            codigo_externo=f"E-{i}",
            nombre="A" * 500,
            codigo_estado=5,
            fecha_cierre="2026-10-30T10:00:00",
        )
        for i in range(1, 6)
    ]

    bloques = build_messages_with_lics(lics, max_chars=MAX_MSG_CHARS)
    total_msgs = len(bloques)
    total_lics = len(lics)

    for idx, (texto, _) in enumerate(bloques, 1):
        expected_header = (
            f"Mapache: {total_lics} licitaciones nuevas ({idx}/{total_msgs})"
        )
        assert expected_header in texto


def test_sin_nuevas_no_envia_nada(tmp_path: Path, db: sqlite3.Connection) -> None:
    """Si no hay licitaciones nuevas, no se llama a notifier.send."""
    data = {
        "Listado": [
            {
                "CodigoExterno": "YA-ENVIADA",
                "Nombre": "Software Gestión",
                "CodigoEstado": 5,
                "FechaCierre": "2026-10-30T10:00:00",
            }
        ]
    }
    fixture_file = tmp_path / "empty_new.json"
    fixture_file.write_text(json.dumps(data), encoding="utf-8")

    # Pre-marcar como enviada
    from mapache.store import mark_sent

    mark_sent(db, "YA-ENVIADA", FIXED_NOW)

    cfg = make_config(max_per_run=0)
    notifier = MockNotifier()

    result = run_pipeline(
        config=cfg,
        conn=db,
        notifier=notifier,
        fixture_path=fixture_file,
        dry_run=False,
        now_fn=lambda: FIXED_NOW,
    )

    assert result.sent == 0
    assert len(notifier.messages) == 0


def test_falla_mensaje_no_marca_licitaciones_del_no_enviado(
    tmp_path: Path, db: sqlite3.Connection
) -> None:
    """Si un mensaje falla, sus licitaciones no se marcan en la base de datos."""
    from mapache.notifier import MAX_MSG_CHARS, build_messages_with_lics

    # Construir datos con nombres largos que contengan keyword para coincidir
    nombre_largo = "Software Desarrollo " + ("B" * 600)
    lics_data = [
        {
            "CodigoExterno": f"F-{i}",
            "Nombre": nombre_largo,
            "CodigoEstado": 5,
            "FechaCierre": f"2026-10-2{i}T10:00:00",
        }
        for i in range(1, 8)
    ]
    data = {"Listado": lics_data}
    fixture_file = tmp_path / "fail_batch.json"
    fixture_file.write_text(json.dumps(data), encoding="utf-8")

    cfg = make_config(max_per_run=0)
    # Falla en el segundo envío (segundo bloque)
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

    # Licitaciones del primer bloque (enviado): deben estar marcadas
    # Licitaciones del segundo bloque (fallido): NO deben estar marcadas
    # Determinar qué IDs van en cada bloque según la misma lógica
    from mapache.client import parse_licitaciones

    lics = parse_licitaciones(data)
    from mapache.pipeline import _sort_by_cierre

    ordered = _sort_by_cierre(lics)
    bloques = build_messages_with_lics(ordered, max_chars=MAX_MSG_CHARS)

    assert len(bloques) >= 2, "El fixture debe generar al menos 2 bloques"

    bloque_ok_ids = {lic.codigo_externo for lic in bloques[0][1]}
    bloque_fail_ids = {lic.codigo_externo for lic in bloques[1][1]}

    for cod in bloque_ok_ids:
        assert not is_new(db, cod), f"{cod} debería estar marcado (bloque 1 enviado)"
    for cod in bloque_fail_ids:
        assert is_new(db, cod), f"{cod} NO debe estar marcado (bloque 2 falló)"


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


def test_pipeline_guarda_catalogo_completo_en_items(db: sqlite3.Connection) -> None:
    """Ingesta central: guarda TODAS las licitaciones obtenidas, no solo las que
    coinciden, para filtrar después por perfil sin volver a llamar a la API."""
    result = run_pipeline(
        config=make_config(),
        conn=db,
        notifier=MockNotifier(),
        fixture_path=FIXTURE_PATH,
        now_fn=lambda: FIXED_NOW,
    )
    (n_items,) = db.execute("SELECT COUNT(*) FROM items").fetchone()
    assert n_items == result.total_fetched > result.matched


def test_pipeline_dry_run_no_guarda_items(db: sqlite3.Connection) -> None:
    """dry-run no persiste nada, tampoco el catálogo."""
    run_pipeline(
        config=make_config(),
        conn=db,
        notifier=MockNotifier(),
        fixture_path=FIXTURE_PATH,
        dry_run=True,
        now_fn=lambda: FIXED_NOW,
    )
    assert db.execute("SELECT COUNT(*) FROM items").fetchone() == (0,)


def test_cli_usa_database_url_solo_sin_db_explicito(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """--db fuerza SQLite (tests nunca tocan Supabase); sin --db usa DATABASE_URL."""
    import mapache.__main__ as cli

    fixture = tmp_path / "f.json"
    fixture.write_text(json.dumps({"Listado": []}), encoding="utf-8")
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@h:5432/d")
    calls: list[dict] = []

    def fake_connect(database_url: str, sqlite_path: Path) -> sqlite3.Connection:
        calls.append({"url": database_url, "path": sqlite_path})
        return open_db(tmp_path / "fake.db")

    monkeypatch.setattr(cli, "connect", fake_connect)
    base = ["--dry-run", "--fixture", str(fixture)]

    assert cli.main([*base, "--db", str(tmp_path / "x.db")]) == 0
    assert cli.main(base) == 0
    assert calls[0]["url"] == ""
    assert calls[1]["url"] == "postgresql://u:p@h:5432/d"


@pytest.fixture()
def una_licitacion(tmp_path: Path) -> Path:
    """Listado con una licitación que coincide."""
    fixture = tmp_path / "lics.json"
    lic = {
        "CodigoExterno": "100-9-LE26",
        "Nombre": "Desarrollo de software",
        "CodigoEstado": 5,
        "FechaCierre": "2026-11-05T18:00:00",
    }
    fixture.write_text(json.dumps({"Listado": [lic]}), encoding="utf-8")
    return fixture


def test_pipeline_completa_la_region(
    db: sqlite3.Connection, una_licitacion: Path
) -> None:
    """La licitación toma la región de su unidad compradora."""
    ca = CompraAgil("100-1-COT26", "X", "publicada", "", region="Región del Maule")
    upsert_compras_agiles(db, [ca], now=FIXED_NOW)

    run_pipeline(
        make_config(), db, MockNotifier(), una_licitacion, now_fn=lambda: FIXED_NOW
    )
    (region,) = db.execute(
        "SELECT region FROM items WHERE source = 'licitacion'"
    ).fetchone()
    assert region == "Región del Maule"


def test_fallo_al_completar_la_region_no_detiene_los_avisos(
    db: sqlite3.Connection, una_licitacion: Path, caplog: pytest.LogCaptureFixture
) -> None:
    notifier = MockNotifier()
    with patch(
        "mapache.pipeline.completar_regiones", side_effect=RuntimeError("secreto")
    ):
        run_pipeline(
            make_config(), db, notifier, una_licitacion, now_fn=lambda: FIXED_NOW
        )
    assert notifier.messages
    assert "RuntimeError" in caplog.text
    assert "secreto" not in caplog.text


# --- Regiones por detalle ---------------------------------------------------

MAULE = Ubicacion("Región del Maule", "Talca")


def _sin_region(db: sqlite3.Connection, unidades: int) -> None:
    lics = [
        Licitacion(f"{u}-{n}-LE26", "Obra", 5, "2027-11-05T18:00:00")
        for u in range(1, unidades + 1)
        for n in (1, 2)
    ]
    upsert_licitaciones(db, lics, now=FIXED_NOW)


def _con_region(db: sqlite3.Connection) -> int:
    return db.execute("SELECT COUNT(*) FROM items WHERE region IS NOT NULL").fetchone()[
        0
    ]


def _consultar(db: sqlite3.Connection, ubicacion_fn: MagicMock) -> list[float]:
    pausas: list[float] = []
    consultar_regiones(
        db,
        "t",
        now_fn=lambda: FIXED_NOW,
        ubicacion_fn=ubicacion_fn,
        sleep_fn=pausas.append,
    )
    return pausas


def test_consultar_regiones_una_por_unidad_con_pausa(db: sqlite3.Connection) -> None:
    _sin_region(db, 3)
    consulta = MagicMock(return_value=MAULE)
    assert _consultar(db, consulta) == [PAUSA_DETALLES] * 3 == [4.0] * 3
    assert consulta.call_count == 3
    assert _con_region(db) == 6  # las dos de cada unidad


def test_consultar_regiones_respeta_el_tope(db: sqlite3.Connection) -> None:
    _sin_region(db, MAX_REGIONES + 5)
    consulta = MagicMock(return_value=MAULE)
    _consultar(db, consulta)
    assert consulta.call_count == MAX_REGIONES == 100


def test_consultar_regiones_salta_un_fallo(db: sqlite3.Connection) -> None:
    """La API falla en algunos detalles (1 de 5 al probarla): se sigue con el resto."""
    _sin_region(db, 5)
    fallo = ClientError("HTTP 500")
    nada = Ubicacion(None, "")
    _consultar(db, MagicMock(side_effect=[fallo, fallo, MAULE, fallo, nada]))
    assert _con_region(db) == 2


@pytest.mark.parametrize(
    ("respuestas", "llamadas"),
    [([ClientError("500")] * 9, 3), ([CuotaAgotada("429")] * 9, 1)],
)
def test_consultar_regiones_se_detiene(
    db: sqlite3.Connection, respuestas: list, llamadas: int
) -> None:
    _sin_region(db, 9)
    consulta = MagicMock(side_effect=[MAULE, *respuestas])
    _consultar(db, consulta)
    assert consulta.call_count == llamadas + 1
    assert _con_region(db) == 2  # lo ya consultado queda


def test_consultar_regiones_nunca_detiene_la_corrida(
    db: sqlite3.Connection, caplog: pytest.LogCaptureFixture
) -> None:
    _sin_region(db, 1)
    _consultar(db, MagicMock(side_effect=RuntimeError("secreto")))
    assert "RuntimeError" in caplog.text and "secreto" not in caplog.text


def test_consultar_regiones_no_repite_una_comuna_no_informada(
    db: sqlite3.Connection,
) -> None:
    _sin_region(db, 2)
    consulta = MagicMock(return_value=Ubicacion("Región de Atacama", ""))
    _consultar(db, consulta)
    _consultar(db, consulta)
    assert consulta.call_count == 2


def _atacama_en_la_unidad_3(db: sqlite3.Connection) -> None:
    _sin_region(db, 3)
    db.execute("UPDATE items SET region = 'Región de Atacama' WHERE code LIKE '3-%'")
    db.commit()


def test_consultar_regiones_parte_por_las_de_los_usuarios(
    db: sqlite3.Connection,
) -> None:
    _atacama_en_la_unidad_3(db)
    guardar_intereses(db, "u-1", "", {"regiones": ["Región de Atacama"]}, FIXED_NOW)
    guardar_intereses(db, "u-2", "", {"rubros": ["Obras"]}, FIXED_NOW)
    consulta = MagicMock(return_value=MAULE)
    _consultar(db, consulta)
    assert consulta.call_args_list[0].args[1].startswith("3-")


def test_fallo_al_leer_las_regiones_elegidas_no_detiene_la_consulta(
    db: sqlite3.Connection, caplog: pytest.LogCaptureFixture
) -> None:
    _atacama_en_la_unidad_3(db)
    consulta = MagicMock(return_value=MAULE)
    with patch("mapache.pipeline.regiones_elegidas", side_effect=RuntimeError("Ana")):
        _consultar(db, consulta)
    assert consulta.call_count == 3
    assert "RuntimeError" in caplog.text and "Ana" not in caplog.text
