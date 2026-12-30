"""Arma el Excel (.xlsx) con las oportunidades de una persona.

Un .xlsx es un ZIP con XML: para una sola tabla basta la biblioteca estándar y no hace
falta otra dependencia. Todo el texto va como texto, nunca como fórmula.
"""

from __future__ import annotations

import io
import re
import zipfile
from datetime import UTC, datetime
from html import escape
from zoneinfo import ZoneInfo

from mapache.intereses import SIN_COMUNA, SIN_REGION, Intereses, aparte, en_region
from mapache.notifier import ATRIBUCION
from mapache.store import ItemGuardado

TIPO_XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
TZ_SANTIAGO = ZoneInfo("America/Santiago")
TIPOS = {"licitacion": "Licitación", "compra_agil": "Compra Ágil"}
# (título, ancho)
COLUMNAS = (
    ("Tipo", 14),
    ("Título", 60),
    ("Organismo", 40),
    ("Región", 32),
    ("Comuna de quien compra", 26),
    ("Monto (CLP)", 16),
    ("Cierre (hora de Chile)", 24),
    ("Código", 22),
    ("Ficha", 14),
)
FILA_TITULOS = 2
# Índices de ``cellXfs`` en ``_ESTILOS``.
NORMAL, TITULO, MONTO, FECHA, ENLACE = range(5)

# Caracteres que XML 1.0 no admite: Excel daría el archivo por dañado.
_INVALIDOS = re.compile("[^\t\n\r\x20-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]")
_XML = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
_OOXML = "http://schemas.openxmlformats.org"
_REL = f"{_OOXML}/officeDocument/2006/relationships"
_HOJA = f"{_OOXML}/spreadsheetml/2006/main"
_PAQUETE = f"{_OOXML}/package/2006"
_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml"

_FIJOS = {
    "[Content_Types].xml": (
        f'<Types xmlns="{_PAQUETE}/content-types">'
        '<Default Extension="rels" '
        'ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        f'<Override PartName="/xl/workbook.xml" ContentType="{_MIME}.sheet.main+xml"/>'
        '<Override PartName="/xl/worksheets/sheet1.xml" '
        f'ContentType="{_MIME}.worksheet+xml"/>'
        f'<Override PartName="/xl/styles.xml" ContentType="{_MIME}.styles+xml"/>'
        "</Types>"
    ),
    "_rels/.rels": (
        f'<Relationships xmlns="{_PAQUETE}/relationships"><Relationship Id="rId1" '
        f'Type="{_REL}/officeDocument" Target="xl/workbook.xml"/></Relationships>'
    ),
    "xl/workbook.xml": (
        f'<workbook xmlns="{_HOJA}" xmlns:r="{_REL}"><sheets>'
        '<sheet name="Oportunidades" sheetId="1" r:id="rId1"/></sheets></workbook>'
    ),
    "xl/_rels/workbook.xml.rels": (
        f'<Relationships xmlns="{_PAQUETE}/relationships">'
        f'<Relationship Id="rId1" Type="{_REL}/worksheet" '
        'Target="worksheets/sheet1.xml"/>'
        f'<Relationship Id="rId2" Type="{_REL}/styles" Target="styles.xml"/>'
        "</Relationships>"
    ),
    "xl/styles.xml": (
        f'<styleSheet xmlns="{_HOJA}">'
        '<numFmts count="1">'
        '<numFmt numFmtId="164" formatCode="dd\\-mm\\-yyyy\\ hh:mm"/></numFmts>'
        '<fonts count="3"><font><sz val="11"/><name val="Calibri"/></font>'
        '<font><b/><sz val="11"/><name val="Calibri"/></font>'
        '<font><u/><sz val="11"/><color rgb="FF0563C1"/><name val="Calibri"/></font>'
        "</fonts>"
        '<fills count="2"><fill><patternFill patternType="none"/></fill>'
        '<fill><patternFill patternType="gray125"/></fill></fills>'
        '<borders count="1"><border/></borders>'
        '<cellStyleXfs count="1"><xf/></cellStyleXfs>'
        '<cellXfs count="5"><xf/>'
        '<xf fontId="1" applyFont="1"/>'
        '<xf numFmtId="3" applyNumberFormat="1"/>'
        '<xf numFmtId="164" applyNumberFormat="1"/>'
        '<xf fontId="2" applyFont="1"/></cellXfs>'
        '<cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/>'
        "</cellStyles></styleSheet>"
    ),
}


def _celda(ref: str, valor: str | float | None, estilo: int = NORMAL) -> str:
    """Celda de número, de texto o vacía."""
    if valor is None:
        return f'<c r="{ref}" s="{estilo}"/>'
    if isinstance(valor, str):
        texto = escape(_INVALIDOS.sub("", valor))
        return (
            f'<c r="{ref}" s="{estilo}" t="inlineStr"><is>'
            f'<t xml:space="preserve">{texto}</t></is></c>'
        )
    return f'<c r="{ref}" s="{estilo}"><v>{valor}</v></c>'


def _fila(n: int, celdas: list[tuple[str | float | None, int]]) -> str:
    partes = [_celda(f"{'ABCDEFGHI'[i]}{n}", v, e) for i, (v, e) in enumerate(celdas)]
    return f'<row r="{n}">{"".join(partes)}</row>'


def _serie(cierre: datetime | None) -> float | None:
    """Fecha como la guarda Excel: días desde el 30-12-1899, en hora de Chile."""
    if cierre is None:
        return None
    local = cierre.astimezone(TZ_SANTIAGO).replace(tzinfo=None)
    return (local - datetime(1899, 12, 30)).total_seconds() / 86400


def armar_excel(
    novedades: list[tuple[str, ItemGuardado]], intereses: Intereses, actualizado: str
) -> bytes:
    """Una hoja con ambas fuentes, primero lo que cierra antes.

    Van las mismas que cuenta la web: las de otras comunas quedan fuera, y lo que no se
    pudo ubicar en la zona elegida va al final.

    Args:
        novedades: Pares (fuente, ítem) que ya coinciden con los intereses.
        actualizado: Fecha de los datos, para la primera fila.
    """
    sin_fecha = datetime.max.replace(tzinfo=UTC)
    finales = ("", SIN_COMUNA, SIN_REGION)
    orden = sorted(
        (n for n in novedades if en_region(intereses, n[1])),
        key=lambda n: (
            finales.index(aparte(intereses, n[1])),
            n[1].cierre or sin_fecha,
        ),
    )

    nota = f"Mapache · Datos al {actualizado} · {ATRIBUCION}"
    filas = [
        _fila(1, [(nota, NORMAL)]),
        _fila(FILA_TITULOS, [(titulo, TITULO) for titulo, _ in COLUMNAS]),
    ]
    enlaces, destinos = [], []
    for n, (fuente, it) in enumerate(orden, start=FILA_TITULOS + 1):
        filas.append(
            _fila(
                n,
                [
                    (TIPOS[fuente], NORMAL),
                    (it.nombre, NORMAL),
                    (it.organismo or "No informado", NORMAL),
                    (it.region or "No informada", NORMAL),
                    (it.comuna or "No informada", NORMAL),
                    (it.monto_clp, MONTO),
                    (_serie(it.cierre), FECHA),
                    (it.code, NORMAL),
                    ("Abrir ficha", ENLACE),
                ],
            )
        )
        enlaces.append(f'<hyperlink ref="I{n}" r:id="rId{n}"/>')
        destinos.append(
            f'<Relationship Id="rId{n}" Type="{_REL}/hyperlink" '
            f'Target="{escape(it.url)}" TargetMode="External"/>'
        )

    anchos = "".join(
        f'<col min="{i}" max="{i}" width="{ancho}" customWidth="1"/>'
        for i, (_, ancho) in enumerate(COLUMNAS, start=1)
    )
    hoja = (
        f'<worksheet xmlns="{_HOJA}" xmlns:r="{_REL}">'
        '<sheetViews><sheetView workbookViewId="0">'
        f'<pane ySplit="{FILA_TITULOS}" topLeftCell="A{FILA_TITULOS + 1}" '
        'activePane="bottomLeft" state="frozen"/></sheetView></sheetViews>'
        f"<cols>{anchos}</cols><sheetData>{''.join(filas)}</sheetData>"
        f'<autoFilter ref="A{FILA_TITULOS}:I{FILA_TITULOS + len(orden)}"/>'
        + (f"<hyperlinks>{''.join(enlaces)}</hyperlinks>" if enlaces else "")
        + "</worksheet>"
    )
    partes = {
        **_FIJOS,
        "xl/worksheets/sheet1.xml": hoja,
        "xl/worksheets/_rels/sheet1.xml.rels": (
            f'<Relationships xmlns="{_PAQUETE}/relationships">'
            f"{''.join(destinos)}</Relationships>"
        ),
    }
    archivo = io.BytesIO()
    with zipfile.ZipFile(archivo, "w", zipfile.ZIP_DEFLATED) as z:
        for nombre, xml in partes.items():
            z.writestr(nombre, _XML + xml)
    return archivo.getvalue()
