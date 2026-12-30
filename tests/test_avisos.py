"""Avisos por usuario (F5): qué recibe cada persona en cada corrida."""

from __future__ import annotations

import json
from collections.abc import Callable
from contextlib import closing
from pathlib import Path

import pytest

import mapache.avisos as avisos
from mapache.auth import Identidad
from mapache.client import Licitacion
from mapache.compra_agil import CompraAgil
from mapache.config import AppConfig, CompraAgilConfig, Perfil
from mapache.cuentas import (
    chat_conectado,
    conectar_chat,
    eliminar_cuenta,
    guardar_codigo_telegram,
    guardar_intereses,
    invitar,
    quitar_invitado,
)
from mapache.notifier import ATRIBUCION, MAX_MSG_CHARS, ChatBloqueado, NotifierError
from mapache.store import Conn, open_db, upsert_compras_agiles, upsert_licitaciones

ANA = Identidad("u-1", "ana@pyme.cl")
BETO = Identidad("u-2", "beto@pyme.cl")
CONEXION = "2026-12-29T10:00:00+00:00"
INGESTA = "2026-12-29T11:17:00+00:00"
CORRIDA = "2026-12-29T11:20:00+00:00"
INGESTA_2 = "2026-12-29T23:17:00+00:00"
CORRIDA_2 = "2026-12-29T23:20:00+00:00"
WEB = "https://mapache.test"

CFG = AppConfig(
    max_per_run=0,
    include=["software"],
    exclude=[],
    mp_ticket="",
    telegram_token="",
    telegram_chat_id="",
    compra_agil=CompraAgilConfig(search_url="", max_pages=1, include=[], exclude=[]),
    perfiles=[Perfil("Obras", ["pintura"], ["cuadros"], ["pintura"], ["cuadros"])],
)


class Telegram:
    """Bot de mentira: anota lo enviado y falla en los chats indicados."""

    def __init__(self) -> None:
        self.enviados: list[tuple[str, str]] = []
        self.fallas: dict[str, Exception] = {}

    def __call__(self, chat_id: str) -> Telegram.Chat:
        return Telegram.Chat(self, chat_id)

    class Chat:
        def __init__(self, bot: Telegram, chat_id: str) -> None:
            self.bot, self.chat_id = bot, chat_id

        def send(self, text: str) -> None:
            if self.chat_id in self.bot.fallas:
                raise self.bot.fallas[self.chat_id]
            self.bot.enviados.append((self.chat_id, text))


@pytest.fixture()
def bot() -> Telegram:
    return Telegram()


@pytest.fixture()
def conn(tmp_path: Path):  # noqa: ANN201
    with closing(open_db(tmp_path / "avisos.db")) as c:
        yield c


def _conectar(
    conn: Conn,
    quien: Identidad,
    chat: str,
    filtros: dict | None,
    ahora: str = CONEXION,
) -> None:
    invitar(conn, quien.correo, CONEXION)
    if filtros is not None:
        guardar_intereses(conn, quien.usuario_id, "", filtros, CONEXION)
    guardar_codigo_telegram(conn, quien, f"cod-{chat}", "2027-01-01T00:00:00+00:00")
    assert conectar_chat(conn, f"cod-{chat}", chat, ahora)


def _lic(codigo: str, nombre: str, cierre: str = "2027-01-10T15:00:00") -> Licitacion:
    return Licitacion(
        codigo_externo=codigo, nombre=nombre, codigo_estado=5, fecha_cierre=cierre
    )


def _ca(codigo: str, nombre: str, **datos: object) -> CompraAgil:
    base = {
        "codigo": codigo,
        "nombre": nombre,
        "estado": "publicada",
        "cierre": "2027-01-05T18:00:00+00:00",
        "organismo": "Municipalidad",
        "region": "Región del Maule",
        "monto_clp": 100,
    }
    return CompraAgil(**{**base, **datos})  # type: ignore[arg-type]


def _correr(conn: Conn, bot: Callable, now: str = CORRIDA) -> avisos.Resumen:
    return avisos.avisar_usuarios(conn, CFG, bot, now=now, url_web=WEB)


def _marca(conn: Conn, quien: Identidad) -> str:
    return conn.execute(
        "SELECT avisado_hasta FROM avisos_telegram WHERE usuario_id = ?",
        (quien.usuario_id,),
    ).fetchone()[0]


PINTURA = {"rubros": ["Obras"], "incluir": []}


def test_un_solo_mensaje_con_ambas_fuentes(conn: Conn, bot: Telegram) -> None:
    _conectar(conn, ANA, "11", PINTURA)
    upsert_licitaciones(
        conn,
        [_lic("1-1-LE26", "Pintura escuela"), _lic("1-2-LE26", "Pintura de cuadros")],
        INGESTA,
    )
    upsert_compras_agiles(conn, [_ca("2-1-COT26", "Pintura sede")], INGESTA)

    assert _correr(conn, bot) == avisos.Resumen(enviados=1, fallidos=0)
    [(chat, texto)] = bot.enviados
    assert chat == "11"
    assert texto.startswith("Mapache: 2 novedades para ti")
    assert "Pintura escuela" in texto and "Pintura sede" in texto
    assert "cuadros" not in texto
    assert "code=2-1-COT26" in texto
    assert texto.endswith(ATRIBUCION)


def test_solo_lo_que_entra_despues_de_conectarse_y_sin_repetir(
    conn: Conn, bot: Telegram
) -> None:
    upsert_licitaciones(
        conn, [_lic("1-1-LE26", "Pintura vieja")], "2026-12-29T09:00:00+00:00"
    )
    _conectar(conn, ANA, "11", PINTURA)
    vieja, nueva = _lic("1-1-LE26", "Pintura vieja"), _lic("1-2-LE26", "Pintura nueva")
    upsert_licitaciones(conn, [vieja, nueva], INGESTA)
    _correr(conn, bot)
    assert len(bot.enviados) == 1
    assert "Pintura nueva" in bot.enviados[0][1]
    assert "Pintura vieja" not in bot.enviados[0][1]

    upsert_licitaciones(conn, [vieja, nueva], INGESTA_2)
    assert _correr(conn, bot, CORRIDA_2).enviados == 0
    assert len(bot.enviados) == 1


def test_cambiar_intereses_no_trae_lo_ya_revisado(conn: Conn, bot: Telegram) -> None:
    _conectar(conn, ANA, "11", None)
    upsert_licitaciones(conn, [_lic("1-1-LE26", "Pintura escuela")], INGESTA)
    _correr(conn, bot)
    assert bot.enviados == []
    assert _marca(conn, ANA) == CORRIDA
    guardar_intereses(conn, ANA.usuario_id, "", PINTURA, CORRIDA)
    upsert_licitaciones(conn, [_lic("1-1-LE26", "Pintura escuela")], INGESTA_2)
    _correr(conn, bot, CORRIDA_2)
    assert bot.enviados == []


def test_nunca_mira_mas_de_48_horas(conn: Conn, bot: Telegram) -> None:
    _conectar(conn, ANA, "11", PINTURA, ahora="2026-12-20T10:00:00+00:00")
    upsert_compras_agiles(
        conn, [_ca("2-1-COT26", "Pintura antigua")], "2026-12-27T11:19:00+00:00"
    )
    upsert_compras_agiles(
        conn, [_ca("2-2-COT26", "Pintura reciente")], "2026-12-27T11:21:00+00:00"
    )
    _correr(conn, bot)
    assert "Pintura reciente" in bot.enviados[0][1]
    assert "Pintura antigua" not in bot.enviados[0][1]


def test_mismos_filtros_que_la_web(conn: Conn, bot: Telegram) -> None:
    """Monto solo en Compra Ágil; sin monto se muestra; región como en la web."""
    filtros = {**PINTURA, "regiones": ["Región del Maule"], "monto_min": 50}
    _conectar(conn, ANA, "11", filtros)
    upsert_compras_agiles(
        conn,
        [
            _ca("2-1-COT26", "Pintura uno"),
            _ca("2-2-COT26", "Pintura barata", monto_clp=10),
            _ca("2-3-COT26", "Pintura sin monto", monto_clp=0),
            _ca("2-4-COT26", "Pintura lejana", region="Región de Tarapacá"),
            _ca("2-5-COT26", "Pintura sin region", region=""),
            _ca("2-6-COT26", "Pintura cerrada", cierre="2026-12-29T11:00:00+00:00"),
        ],
        INGESTA,
    )
    _correr(conn, bot)
    texto = bot.enviados[0][1]
    assert "Mapache: 3 novedades" in texto
    assert "Pintura uno" in texto and "Pintura sin monto" in texto
    # Lo sin región no se pierde: va al final y aparte.
    antes, despues = texto.split("— Sin región informada —")
    assert "Pintura sin region" in despues and "Pintura sin region" not in antes


def test_si_no_caben_van_las_de_cierre_mas_proximo(conn: Conn, bot: Telegram) -> None:
    _conectar(conn, ANA, "11", PINTURA)
    lics = [
        _lic(
            f"{i}-1-LE26", f"Pintura {i:02d} " + "x" * 200, f"2027-01-{i:02d}T15:00:00"
        )
        for i in range(30, 0, -1)
    ]
    upsert_licitaciones(conn, lics, INGESTA)
    _correr(conn, bot)
    [(_, texto)] = bot.enviados
    assert len(texto) <= MAX_MSG_CHARS
    van = texto.count("Pintura ")
    assert 5 < van < 30
    assert "Pintura 01 " in texto and "Pintura 30 " not in texto
    assert f"y {30 - van} más en Mapache: {WEB}" in texto


def test_una_novedad_va_en_singular(conn: Conn, bot: Telegram) -> None:
    _conectar(conn, ANA, "11", PINTURA)
    upsert_licitaciones(conn, [_lic("1-1-LE26", "Pintura escuela")], INGESTA)
    _correr(conn, bot)
    assert bot.enviados[0][1].startswith("Mapache: 1 novedad para ti")


def test_un_fallo_no_afecta_a_los_demas_y_se_reintenta(
    conn: Conn, bot: Telegram, caplog: pytest.LogCaptureFixture
) -> None:
    _conectar(conn, ANA, "11", PINTURA)
    _conectar(conn, BETO, "22", PINTURA)
    upsert_licitaciones(conn, [_lic("1-1-LE26", "Pintura escuela")], INGESTA)
    bot.fallas["11"] = NotifierError("Telegram API error 500: chat 11")
    assert _correr(conn, bot) == avisos.Resumen(enviados=1, fallidos=1)
    assert [c for c, _ in bot.enviados] == ["22"]
    assert ANA.usuario_id not in caplog.text and "pyme" not in caplog.text
    assert "chat 11" not in caplog.text

    bot.fallas.clear()
    upsert_licitaciones(conn, [_lic("1-1-LE26", "Pintura escuela")], INGESTA_2)
    _correr(conn, bot, CORRIDA_2)
    assert [c for c, _ in bot.enviados] == ["22", "11"]


def test_intereses_ilegibles_no_detienen_a_los_demas(conn: Conn, bot: Telegram) -> None:
    _conectar(conn, ANA, "11", {"rubros": 7})
    _conectar(conn, BETO, "22", PINTURA)
    upsert_licitaciones(conn, [_lic("1-1-LE26", "Pintura escuela")], INGESTA)
    assert _correr(conn, bot) == avisos.Resumen(enviados=1, fallidos=1)


def test_si_bloquea_el_bot_queda_desconectado(conn: Conn, bot: Telegram) -> None:
    _conectar(conn, ANA, "11", PINTURA)
    upsert_licitaciones(conn, [_lic("1-1-LE26", "Pintura escuela")], INGESTA)
    bot.fallas["11"] = ChatBloqueado("Telegram API error 403")
    assert _correr(conn, bot) == avisos.Resumen(enviados=0, fallidos=0)
    assert not chat_conectado(conn, ANA.usuario_id)


@pytest.mark.parametrize("salida", ["retirada", "eliminada"])
def test_sin_invitacion_o_sin_cuenta_no_recibe(
    conn: Conn, bot: Telegram, salida: str
) -> None:
    _conectar(conn, ANA, "11", PINTURA)
    if salida == "retirada":
        quitar_invitado(conn, ANA.correo)
    else:
        eliminar_cuenta(conn, ANA)
        assert conn.execute("SELECT * FROM avisos_telegram").fetchall() == []
    upsert_licitaciones(conn, [_lic("1-1-LE26", "Pintura escuela")], INGESTA)
    assert _correr(conn, bot).enviados == 0
    assert bot.enviados == []


def test_sin_conectados_no_lee_el_catalogo(
    conn: Conn, bot: Telegram, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(avisos, "listar_abiertos", None)
    assert _correr(conn, bot) == avisos.Resumen(0, 0)


@pytest.mark.parametrize(
    ("resumen", "codigo"), [((0, 0), 0), ((1, 1), 0), ((0, 2), 1), ((3, 0), 0)]
)
def test_main_falla_solo_si_fallan_todos(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    resumen: tuple[int, int],
    codigo: int,
) -> None:
    monkeypatch.setenv("TELEGRAM_TOKEN", "t")
    monkeypatch.setattr(avisos, "connect", lambda *_: open_db(tmp_path / "m.db"))
    monkeypatch.setattr(
        avisos, "avisar_usuarios", lambda *_, **__: avisos.Resumen(*resumen)
    )
    assert avisos.main() == codigo


def test_main_sin_token_falla(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(avisos, "connect", lambda *_: open_db(tmp_path / "m.db"))
    assert avisos.main() == 1


def test_main_no_muestra_el_error_de_la_base(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    def falla(*_: object) -> None:
        raise OSError("postgresql://u:clave@h")

    monkeypatch.setenv("TELEGRAM_TOKEN", "t")
    monkeypatch.setattr(avisos, "connect", falla)
    assert avisos.main() == 1
    assert "clave" not in "".join(capsys.readouterr())


def test_intereses_guardados_son_json(conn: Conn) -> None:
    _conectar(conn, ANA, "11", PINTURA)
    assert json.loads(conn.execute("SELECT filtros FROM intereses").fetchone()[0])


def test_si_no_caben_se_corta_primero_lo_sin_region(conn: Conn, bot: Telegram) -> None:
    _conectar(conn, ANA, "11", {**PINTURA, "regiones": ["Región del Maule"]})
    relleno = "x" * 200
    upsert_compras_agiles(
        conn,
        [_ca(f"2-{i}-COT26", f"Pintura propia {i:02d} {relleno}") for i in range(6)]
        + [
            _ca(
                f"3-{i}-COT26",
                f"Pintura ajena {i:02d} {relleno}",
                region="",
                cierre="2026-12-30T12:00:00+00:00",  # cierran antes
            )
            for i in range(20)
        ],
        INGESTA,
    )
    _correr(conn, bot)
    [(_, texto)] = bot.enviados
    assert texto.count("Pintura propia") == 6
    assert 0 < texto.count("Pintura ajena") < 20
    assert texto.index("Pintura ajena") > texto.rindex("Pintura propia")
    assert len(texto) <= MAX_MSG_CHARS


def test_sin_region_elegida_no_hay_seccion_aparte(conn: Conn, bot: Telegram) -> None:
    _conectar(conn, ANA, "11", PINTURA)
    upsert_licitaciones(conn, [_lic("1-1-LE26", "Pintura escuela")], INGESTA)
    _correr(conn, bot)
    assert "Sin región informada" not in bot.enviados[0][1]


def test_comunas_elegidas_acotan_el_aviso(conn: Conn, bot: Telegram) -> None:
    maule = "Región del Maule"
    zona = {"regiones": [maule], "comunas": {maule: ["Talca"]}}
    _conectar(conn, ANA, "11", {**PINTURA, **zona})
    upsert_compras_agiles(
        conn,
        [
            _ca("2-1-COT26", "Pintura cerca"),
            _ca("3-1-COT26", "Pintura lejos"),
            _ca("4-1-COT26", "Pintura quizas"),
            _ca("5-1-COT26", "Pintura perdida", region=""),
        ],
        INGESTA,
    )
    conn.execute("UPDATE items SET comuna = 'Talca' WHERE code = '2-1-COT26'")
    conn.execute("UPDATE items SET comuna = 'Linares' WHERE code = '3-1-COT26'")
    _correr(conn, bot)
    texto = bot.enviados[0][1]
    assert "Mapache: 3 novedades" in texto and "Pintura lejos" not in texto
    partes = [
        "Pintura cerca",
        "— Sin comuna informada —",
        "Pintura quizas",
        "— Sin región informada —",
        "Pintura perdida",
    ]
    assert [texto.index(p) for p in partes] == sorted(texto.index(p) for p in partes)
    assert f"y 1 en otras comunas de tus regiones: {WEB}" in texto


def test_solo_otras_comunas_no_envia_mensaje(conn: Conn, bot: Telegram) -> None:
    maule = "Región del Maule"
    zona = {"regiones": [maule], "comunas": {maule: ["Talca"]}}
    _conectar(conn, ANA, "11", {**PINTURA, **zona})
    lejos = [
        _ca("3-1-COT26", "Pintura lejos"),
        _ca("3-2-COT26", "Pintura fuera", region="Región de Tarapacá"),
    ]
    upsert_compras_agiles(conn, lejos, INGESTA)
    conn.execute("UPDATE items SET comuna = 'Linares'")
    assert _correr(conn, bot) == avisos.Resumen(enviados=0, fallidos=0)
    assert _marca(conn, ANA) == CORRIDA


def test_otras_comunas_caben_en_el_limite(conn: Conn, bot: Telegram) -> None:
    maule = "Región del Maule"
    zona = {"regiones": [maule], "comunas": {maule: ["Talca"]}}
    _conectar(conn, ANA, "11", {**PINTURA, **zona})
    compras = [_ca(f"2-{i}-COT26", f"Pintura {i} " + "x" * 200) for i in range(30)]
    upsert_compras_agiles(conn, [*compras, _ca("3-1-COT26", "Pintura lejos")], INGESTA)
    conn.execute("UPDATE items SET comuna = 'Talca'")
    conn.execute("UPDATE items SET comuna = 'Linares' WHERE code = '3-1-COT26'")
    _correr(conn, bot)
    texto = bot.enviados[0][1]
    assert len(texto) <= MAX_MSG_CHARS
    assert "más en Mapache" in texto and "y 1 en otras comunas" in texto
