"""Conectar y desconectar Telegram desde la web, y el webhook del bot."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlsplit

import pytest
import requests
from fastapi.testclient import TestClient

import mapache.login as login
import mapache.web as web
from mapache.cuentas import quitar_invitado
from mapache.notifier import ChatBloqueado, NotifierError, TelegramNotifier
from mapache.store import open_db
from scripts import conectar_bot
from tests.test_mis_datos import AHORA, ANA, BETO, _entrar, db  # noqa: F401

SECRETO = "clave-de-prueba"
CABECERA = {"X-Telegram-Bot-Api-Secret-Token": SECRETO}
TARDE = "2026-12-12T12:16:00+00:00"  # 16 min después de AHORA


@pytest.fixture()
def con_bot(db: Path, monkeypatch: pytest.MonkeyPatch) -> Path:  # noqa: F811
    monkeypatch.setenv("TELEGRAM_BOT_USERNAME", "@mapache_test_bot")
    monkeypatch.setenv("TELEGRAM_WEBHOOK_SECRET", SECRETO)
    return db


@pytest.fixture()
def ana(con_bot: Path) -> TestClient:
    return _entrar(ANA)


def _mensaje(texto: str, chat: int = 11, tipo: str = "private") -> dict:
    return {"message": {"chat": {"id": chat, "type": tipo}, "text": texto}}


def _bot(cuerpo: dict, cabecera: dict | None = None) -> requests.Response:
    return TestClient(web.app).post(
        "/telegram/webhook",
        json=cuerpo,
        headers=CABECERA if cabecera is None else cabecera,
    )


def _pedir_codigo(cliente: TestClient) -> str:
    resp = cliente.post("/api/telegram")
    assert resp.status_code == 200
    partes = urlsplit(resp.json()["url"])
    assert (partes.netloc, partes.path) == ("t.me", "/mapache_test_bot")
    return parse_qs(partes.query)["start"][0]


def _conectado(cliente: TestClient) -> bool:
    return cliente.get("/api/telegram").json()["conectado"]


def test_conectar_y_desconectar(ana: TestClient, con_bot: Path) -> None:
    assert ana.get("/api/mis-datos").json()["telegram"] == {"conectado": False}
    codigo = _pedir_codigo(ana)
    assert not _conectado(ana)
    with closing(sqlite3.connect(con_bot)) as conn:
        assert codigo not in str(
            conn.execute("SELECT * FROM avisos_telegram").fetchall()
        )
    resp = _bot(_mensaje(f"/start {codigo}")).json()
    assert (resp["method"], resp["chat_id"]) == ("sendMessage", 11)
    assert "Listo" in resp["text"]
    assert _conectado(ana)
    assert ana.get("/api/mis-datos").json()["telegram"] == {"conectado": True}

    assert ana.delete("/api/telegram").status_code == 200
    assert not _conectado(ana)
    with closing(sqlite3.connect(con_bot)) as conn:
        assert conn.execute("SELECT * FROM avisos_telegram").fetchall() == []


def test_codigo_sirve_una_vez(ana: TestClient) -> None:
    codigo = _pedir_codigo(ana)
    _bot(_mensaje(f"/start {codigo}"))
    assert "venció" in _bot(_mensaje(f"/start {codigo}", chat=99)).json()["text"]
    # Tocar "Iniciar" dos veces no debe parecer un error.
    assert "ya recibe" in _bot(_mensaje(f"/start {codigo}")).json()["text"]
    ana.delete("/api/telegram")
    assert not _conectado(ana)


def test_codigo_vencido(ana: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    codigo = _pedir_codigo(ana)
    monkeypatch.setattr(login, "_ahora_iso", lambda: TARDE)
    assert "venció" in _bot(_mensaje(f"/start {codigo}")).json()["text"]
    assert not _conectado(ana)


def test_un_codigo_nuevo_anula_el_anterior(ana: TestClient) -> None:
    viejo, nuevo = _pedir_codigo(ana), _pedir_codigo(ana)
    assert "venció" in _bot(_mensaje(f"/start {viejo}")).json()["text"]
    assert "Listo" in _bot(_mensaje(f"/start {nuevo}")).json()["text"]


def test_invitacion_retirada_no_conecta(ana: TestClient, con_bot: Path) -> None:
    codigo = _pedir_codigo(ana)
    with closing(open_db(con_bot)) as conn:
        quitar_invitado(conn, ANA.correo)
    assert "venció" in _bot(_mensaje(f"/start {codigo}")).json()["text"]


def test_cada_codigo_conecta_solo_a_su_persona(ana: TestClient) -> None:
    beto = _entrar(BETO)
    _pedir_codigo(ana)
    _bot(_mensaje(f"/start {_pedir_codigo(beto)}", chat=22))
    assert _conectado(beto) and not _conectado(ana)
    ana.delete("/api/telegram")
    assert _conectado(beto)


@pytest.mark.parametrize(
    "cabecera", [{}, {**CABECERA, next(iter(CABECERA)): "ñ".encode()}]
)
def test_webhook_sin_la_clave_correcta(ana: TestClient, cabecera: dict) -> None:
    codigo = _pedir_codigo(ana)
    assert _bot(_mensaje(f"/start {codigo}"), cabecera).status_code == 403
    assert not _conectado(ana)


def test_grupos_y_otros_mensajes(ana: TestClient) -> None:
    codigo = _pedir_codigo(ana)
    assert _bot(_mensaje(f"/start {codigo}", tipo="group")).json() == {}
    assert _bot({"edited_message": {}}).json() == {}
    assert _bot({"message": {"chat": {"id": 1, "type": "private"}}}).json() == {}
    assert "Mi cuenta" in _bot(_mensaje("hola")).json()["text"]
    assert not _conectado(ana)


@pytest.mark.parametrize("falta", ["TELEGRAM_BOT_USERNAME", "TELEGRAM_WEBHOOK_SECRET"])
def test_sin_configurar_no_se_ofrece(
    ana: TestClient, monkeypatch: pytest.MonkeyPatch, falta: str
) -> None:
    assert 'id="tgConectar"' in ana.get("/").text
    monkeypatch.delenv(falta)
    assert 'id="tgConectar"' not in ana.get("/").text
    assert "telegram" not in ana.get("/api/mis-datos").json()
    assert ana.post("/api/telegram").status_code == 404
    assert _bot(_mensaje("/start x")).status_code == 404


@pytest.mark.parametrize("metodo", ["GET", "POST", "DELETE"])
def test_sin_sesion(con_bot: Path, metodo: str) -> None:
    assert TestClient(web.app).request(metodo, "/api/telegram").status_code == 401


# --- Bot bloqueado ----------------------------------------------------------


@pytest.mark.parametrize("estado", [403, 200])
def test_bot_bloqueado_se_distingue_de_otro_fallo(estado: int) -> None:
    resp = MagicMock(spec=requests.Response, status_code=estado)
    resp.json.return_value = {"ok": False, "error_code": 403, "description": "blocked"}
    with patch("requests.post", return_value=resp), pytest.raises(ChatBloqueado):
        TelegramNotifier("t", "1").send("x")
    resp.status_code = 500
    resp.json.return_value = {"ok": False, "error_code": 500, "description": "x"}
    with patch("requests.post", return_value=resp):
        with pytest.raises(NotifierError) as exc:
            TelegramNotifier("t", "1").send("x")
    assert not isinstance(exc.value, ChatBloqueado)


# --- Script que conecta el bot con la web -----------------------------------

DESTINO = "https://mapache.test/telegram/webhook"


def _api(actual: str = "", usuario: str = "mapache_test_bot") -> MagicMock:
    respuestas = {
        "getMe": {"username": usuario},
        "getWebhookInfo": {"url": actual},
        "setWebhook": True,
    }

    def responder(url: str, **_: object) -> MagicMock:
        resp = MagicMock(spec=requests.Response, status_code=200)
        metodo = url.rsplit("/", 1)[1]
        resp.json.return_value = {"ok": True, "result": respuestas[metodo]}
        return resp

    return MagicMock(side_effect=responder)


@pytest.fixture()
def entorno(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TELEGRAM_TOKEN", "123:token-secreto")
    monkeypatch.setenv("TELEGRAM_BOT_USERNAME", "mapache_test_bot")
    monkeypatch.setenv("TELEGRAM_WEBHOOK_SECRET", SECRETO)


@pytest.mark.parametrize("actual", ["", DESTINO])
def test_conectar_bot(entorno: None, actual: str) -> None:
    with patch("requests.post", _api(actual)) as post:
        assert conectar_bot.main(["https://mapache.test/"]) == 0
    assert post.call_args.kwargs["json"] == {
        "url": DESTINO,
        "secret_token": SECRETO,
        "allowed_updates": ["message"],
    }


@pytest.mark.parametrize(
    ("api", "web_url"),
    [
        (_api("https://otro.test/hook"), "https://mapache.test"),
        (_api(usuario="otro_bot"), "https://mapache.test"),
        (_api(), "http://mapache.test"),
    ],
)
def test_conectar_bot_se_detiene(entorno: None, api: MagicMock, web_url: str) -> None:
    with patch("requests.post", api):
        assert conectar_bot.main([web_url]) == 1
    assert not [c for c in api.call_args_list if c.args[0].endswith("setWebhook")]


def test_conectar_bot_no_muestra_el_token(
    entorno: None, capsys: pytest.CaptureFixture
) -> None:
    error = requests.ConnectionError("https://api.telegram.org/bot123:token-secreto/x")
    with patch("requests.post", side_effect=error):
        assert conectar_bot.main(["https://mapache.test"]) == 1
    assert "token-secreto" not in "".join(capsys.readouterr())
