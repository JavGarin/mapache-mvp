"""Tests de la descarga en Excel: el archivo y la ruta de la web."""

from __future__ import annotations

import io
import zipfile
from datetime import UTC, datetime
from unittest.mock import MagicMock
from xml.etree import ElementTree

import pytest
from fastapi.testclient import TestClient

from mapache.excel import TIPO_XLSX, armar_excel
from mapache.intereses import Intereses
from mapache.store import ItemGuardado
from mapache.web import app
from tests.test_web import _reset_cache, connect_mock, db_path  # noqa: F401

NS = {"x": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
CIERRE = datetime(2026, 11, 5, 21, tzinfo=UTC)  # 18:00 en Chile
TITULOS = [
    "Tipo",
    "Título",
    "Organismo",
    "Región",
    "Comuna de quien compra",
    "Monto (CLP)",
    "Cierre (hora de Chile)",
    "Código",
    "Ficha",
]


def _item(code: str, **campos: object) -> ItemGuardado:
    base = {"nombre": f"Compra {code}", "cierre": CIERRE, "url": f"https://x.cl/{code}"}
    return ItemGuardado(code, **{**base, **campos})


def _filas(contenido: bytes) -> list[list[str]]:
    """Texto de cada celda, por fila; también valida que todo el XML se pueda leer."""
    with zipfile.ZipFile(io.BytesIO(contenido)) as z:
        assert z.testzip() is None
        partes = {n: ElementTree.fromstring(z.read(n)) for n in z.namelist()}
    return [
        ["".join(c.itertext()) for c in fila.findall("x:c", NS)]
        for fila in partes["xl/worksheets/sheet1.xml"].iterfind(".//x:row", NS)
    ]


def _armar(
    novedades: list[tuple[str, ItemGuardado]], intereses: Intereses | None = None
) -> list[list[str]]:
    return _filas(
        armar_excel(novedades, intereses or Intereses(), "30 dic 2026, 20:17")
    )


def test_una_fila_por_oportunidad_con_fuente_y_fecha() -> None:
    it = _item(
        "1-CA",
        organismo="Municipalidad de Talca",
        region="Región del Maule",
        comuna="Talca",
        monto_clp=1500000,
    )
    nota, titulos, fila = _armar([("compra_agil", it)])
    assert "Fuente: Dirección ChileCompra" in nota[0]
    assert "30 dic 2026, 20:17" in nota[0]
    assert titulos == TITULOS
    assert fila[:6] == [
        "Compra Ágil",
        "Compra 1-CA",
        "Municipalidad de Talca",
        "Región del Maule",
        "Talca",
        "1500000",
    ]
    # Número de serie de Excel: así se puede ordenar por fecha.
    assert (
        float(fila[6])
        == (datetime(2026, 11, 5, 18) - datetime(1899, 12, 30)).days + 0.75
    )
    assert fila[7:] == ["1-CA", "Abrir ficha"]


def test_lo_que_falta_se_dice_o_queda_vacio() -> None:
    fila = _armar([("licitacion", _item("L1", cierre=None))])[2]
    assert fila[0] == "Licitación"
    assert fila[2:7] == ["No informado", "No informada", "No informada", "", ""]


def test_junta_ambas_fuentes_por_cierre_y_sin_ubicar_al_final() -> None:
    maule = "Región del Maule"
    antes = datetime(2026, 11, 1, tzinfo=UTC)
    filas = _armar(
        [
            ("licitacion", _item("SIN-REGION", cierre=antes)),
            ("licitacion", _item("TARDE", region=maule)),
            ("licitacion", _item("SIN-FECHA", region=maule, cierre=None)),
            ("compra_agil", _item("PRONTO", region=maule, cierre=antes)),
            ("compra_agil", _item("OTRA", region="Región de Ñuble")),
        ],
        Intereses(regiones=[maule]),
    )
    codigos = [f[7] for f in filas[2:]]
    assert codigos == ["PRONTO", "TARDE", "SIN-FECHA", "SIN-REGION"]


def test_las_otras_comunas_no_van() -> None:
    maule = "Región del Maule"
    filas = _armar(
        [
            ("licitacion", _item("TALCA", region=maule, comuna="Talca")),
            ("licitacion", _item("CURICO", region=maule, comuna="Curicó")),
            ("licitacion", _item("NO-SE", region=maule)),
        ],
        Intereses(regiones=[maule], comunas={maule: ["Talca"]}),
    )
    assert [f[7] for f in filas[2:]] == ["TALCA", "NO-SE"]


def test_el_titulo_nunca_es_formula_ni_rompe_el_archivo() -> None:
    nombre = '=HYPERLINK("x") <b> & \x0b\ud800fin'
    contenido = armar_excel(
        [("licitacion", _item("L1", nombre=nombre))], Intereses(), ""
    )
    assert _filas(contenido)[2][1] == '=HYPERLINK("x") <b> & fin'
    with zipfile.ZipFile(io.BytesIO(contenido)) as z:
        assert b"<f>" not in z.read("xl/worksheets/sheet1.xml")


def test_ruta_descarga_lo_mismo_que_la_busqueda(
    connect_mock: MagicMock,  # noqa: F811
) -> None:
    cliente = TestClient(app)
    cuerpo = {"rubros": ["Informática"]}
    data = cliente.post("/api/search", json=cuerpo).json()
    resp = cliente.post("/api/excel", json=cuerpo)

    assert resp.status_code == 200
    assert resp.headers["content-type"] == TIPO_XLSX
    assert resp.headers["cache-control"] == "no-store"
    assert (
        resp.headers["content-disposition"]
        == 'attachment; filename="mapache-2026-10-29.xlsx"'
    )
    esperados = {
        it["code"] for f in ("licitaciones", "compra_agil") for it in data[f]["items"]
    }
    filas = _filas(resp.content)[2:]
    assert {f[7] for f in filas} == esperados  # sin cerradas ni otros rubros
    talca = next(f for f in filas if f[7] == "1234-CA")
    assert talca[2] == "Municipalidad de Talca"


def test_boton_de_descarga_en_la_pagina() -> None:
    html = TestClient(app).get("/").text
    assert 'id="excelBtn"' in html
    assert "Descargar Excel" in html


@pytest.mark.parametrize("cuerpo", [{"monto_min": -1}, {"regiones": "Maule"}])
def test_ruta_rechaza_intereses_invalidos(cuerpo: dict[str, object]) -> None:
    assert TestClient(app).post("/api/excel", json=cuerpo).status_code == 422
