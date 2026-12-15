"""Tests de scripts/oportunidades.py (sin red: conexión falsa)."""

from datetime import UTC, datetime

from scripts.oportunidades import CONSULTA, a_tsv, main

FILA = (
    "compra_agil",
    "1234-56-COT25",
    datetime(2026, 12, 20, 18, 0, tzinfo=UTC),
    1500000,
    "Atacama",
    "Municipalidad\tde Copiapó",
    "Desarrollo\nweb",
    "https://ejemplo/ficha",
)


class _Cursor:
    def __init__(self, registro: dict) -> None:
        self.registro = registro

    def execute(self, sql: str, params: tuple) -> None:
        self.registro["sql"], self.registro["params"] = sql, params

    def fetchall(self) -> list:
        return [FILA]


class _Conn:
    def __init__(self, registro: dict) -> None:
        self.registro = registro

    def __enter__(self) -> "_Conn":
        return self

    def __exit__(self, *exc: object) -> None:
        pass

    def cursor(self) -> _Cursor:
        return _Cursor(self.registro)


def test_a_tsv_hora_chile_y_sin_tabs_ni_saltos() -> None:
    linea = a_tsv([FILA]).splitlines()[1]
    campos = linea.split("\t")
    assert len(campos) == 8
    assert campos[2] == "2026-12-20 15:00"  # 18:00 UTC = 15:00 en Chile (verano)
    assert campos[5] == "Municipalidad de Copiapó"
    assert campos[6] == "Desarrollo web"


def test_main_consulta_solo_la_vista(monkeypatch, capsys) -> None:
    registro: dict = {}
    monkeypatch.setenv("MAPACHE_LECTOR_URL", "postgresql://x")
    rc = main(["web", "--limite", "5"], conectar=lambda url, **kw: _Conn(registro))
    assert rc == 0
    assert registro["sql"] == CONSULTA
    assert "lectura.oportunidades_abiertas" in CONSULTA
    assert registro["params"] == ("%web%", 5)
    assert "1234-56-COT25" in capsys.readouterr().out


def test_main_sin_variable_falla_sin_conectar(monkeypatch, capsys) -> None:
    monkeypatch.delenv("MAPACHE_LECTOR_URL", raising=False)
    assert main([], conectar=lambda *a, **k: 1 / 0) == 2
    assert "MAPACHE_LECTOR_URL" in capsys.readouterr().err
