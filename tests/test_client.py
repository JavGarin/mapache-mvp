"""Tests de T2 Client — sin red, sin reloj real."""

import json
from pathlib import Path
from unittest.mock import MagicMock

import pytest
import requests

from mapache.client import (
    REGIONES,
    ClientError,
    CuotaAgotada,
    fetch_active,
    fetch_ubicacion,
    parse_licitaciones,
)

FIXTURE_PATH = Path(__file__).parent / "fixtures" / "licitaciones_sample.json"


def test_parse_licitaciones_fixture_real() -> None:
    """Verifica el parseo con el fixture real de 15 licitaciones."""
    with FIXTURE_PATH.open(encoding="utf-8") as f:
        data = json.load(f)

    licitaciones = parse_licitaciones(data)
    assert len(licitaciones) == 15

    primera = licitaciones[0]
    assert primera.codigo_externo == "1001-15-LP26"
    assert primera.nombre == "SUMINISTRO MAT.GRANULAR CHANCADA Z.COSTA CORDILLER"
    assert primera.codigo_estado == 5
    assert primera.fecha_cierre == "2026-10-19T15:00:00"
    url_esperada = (
        "https://www.mercadopublico.cl/Procurement/Modules/RFB/"
        "DetailsAcquisition.aspx?idlicitacion=1001-15-LP26"
    )
    assert primera.url == url_esperada

    segunda = licitaciones[1]
    assert segunda.codigo_externo == "1002584-14-LP26"
    assert segunda.nombre == "SERVICIOS PROFESIONALES PERSONAL TI"


def test_parse_licitaciones_fecha_cierre_none() -> None:
    """Licitaciones con FechaCierre None (null en JSON de API) se parsean como ''."""
    payload = {
        "Listado": [
            {
                "CodigoExterno": "1152-3-LS10",
                "Nombre": "Consultoría de diseño",
                "CodigoEstado": 5,
                "FechaCierre": None,
            }
        ]
    }
    licitaciones = parse_licitaciones(payload)
    assert len(licitaciones) == 1
    assert licitaciones[0].fecha_cierre == ""


@pytest.mark.parametrize(
    "payload",
    [
        "no_es_un_dict",
        [],
        {"Cantidad": 1},  # falta Listado
        {"Listado": "no_es_una_lista"},
        {"Listado": [{"CodigoExterno": "123"}]},  # falta Nombre
        {"Listado": [{"Nombre": "Lic 1"}]},  # falta CodigoExterno
        {
            "Listado": [
                {"CodigoExterno": "123", "Nombre": "Lic 1", "CodigoEstado": "no_int"}
            ]
        },
    ],
)
def test_parse_licitaciones_estructura_invalida(payload: object) -> None:
    """Respuestas inesperadas de la API deben lanzar ClientError con mensaje claro."""
    with pytest.raises(ClientError) as exc_info:
        parse_licitaciones(payload)  # type: ignore[arg-type]

    assert "estructura inesperada" in str(exc_info.value).lower()


def test_fetch_active_exito() -> None:
    """fetch_active realiza GET con timeout 15 s y parsea la respuesta."""
    mock_response = MagicMock()
    mock_response.status_code = 200
    mock_response.json.return_value = {
        "Cantidad": 1,
        "FechaCreacion": "2026-10-19T10:00:00",
        "Version": "v1",
        "Listado": [
            {
                "CodigoExterno": "0000-1-LE26",
                "Nombre": "Desarrollo Web",
                "CodigoEstado": 5,
                "FechaCierre": "2026-10-30T15:00:00",
            }
        ],
    }

    mock_session = MagicMock(spec=requests.Session)
    mock_session.get.return_value = mock_response

    licitaciones = fetch_active("fake-ticket", session=mock_session)

    assert len(licitaciones) == 1
    assert licitaciones[0].codigo_externo == "0000-1-LE26"
    mock_session.get.assert_called_once()
    _, kwargs = mock_session.get.call_args
    assert kwargs["timeout"] == 15
    assert kwargs["params"] == {"estado": "activas", "ticket": "fake-ticket"}


def test_fetch_active_4xx_falla_sin_reintentos() -> None:
    """Errores 4xx deben fallar inmediatamente sin reintentar."""
    mock_response = MagicMock()
    mock_response.status_code = 401
    mock_response.raise_for_status.side_effect = requests.HTTPError(
        response=mock_response
    )

    mock_session = MagicMock(spec=requests.Session)
    mock_session.get.return_value = mock_response

    mock_sleep = MagicMock()

    with pytest.raises(ClientError) as exc_info:
        fetch_active("fake-ticket", session=mock_session, sleeper=mock_sleep)

    assert mock_session.get.call_count == 1
    mock_sleep.assert_not_called()
    assert "401" in str(exc_info.value) or "error" in str(exc_info.value).lower()


def test_fetch_active_5xx_reintentos_hasta_exito() -> None:
    """Errores 5xx se reintentan 2 veces con backoff 2s y 6s."""
    resp_500 = MagicMock()
    resp_500.status_code = 500
    resp_500.raise_for_status.side_effect = requests.HTTPError(response=resp_500)

    resp_503 = MagicMock()
    resp_503.status_code = 503
    resp_503.raise_for_status.side_effect = requests.HTTPError(response=resp_503)

    resp_200 = MagicMock()
    resp_200.status_code = 200
    resp_200.json.return_value = {
        "Listado": [
            {
                "CodigoExterno": "0000-1-LE26",
                "Nombre": "Sistema TI",
                "CodigoEstado": 5,
                "FechaCierre": "2026-10-30T15:00:00",
            }
        ]
    }

    mock_session = MagicMock(spec=requests.Session)
    mock_session.get.side_effect = [resp_500, resp_503, resp_200]

    mock_sleep = MagicMock()

    licitaciones = fetch_active("fake-ticket", session=mock_session, sleeper=mock_sleep)

    assert len(licitaciones) == 1
    assert mock_session.get.call_count == 3
    assert mock_sleep.call_args_list == [
        ((2,),),
        ((6,),),
    ]


def test_fetch_active_5xx_agota_reintentos() -> None:
    """Si 5xx persiste tras 2 reintentos, debe fallar con ClientError."""
    resp_500 = MagicMock()
    resp_500.status_code = 500
    resp_500.raise_for_status.side_effect = requests.HTTPError(response=resp_500)

    mock_session = MagicMock(spec=requests.Session)
    mock_session.get.return_value = resp_500

    mock_sleep = MagicMock()

    with pytest.raises(ClientError) as exc_info:
        fetch_active("fake-ticket", session=mock_session, sleeper=mock_sleep)

    assert mock_session.get.call_count == 3
    assert mock_sleep.call_args_list == [
        ((2,),),
        ((6,),),
    ]
    mensaje = str(exc_info.value).lower()
    assert "reintentos agotados" in mensaje or "500" in mensaje


def test_fetch_active_timeout_reintentos() -> None:
    """Timeout se reintenta según la política de backoff."""
    resp_200 = MagicMock()
    resp_200.status_code = 200
    resp_200.json.return_value = {"Listado": []}

    mock_session = MagicMock(spec=requests.Session)
    mock_session.get.side_effect = [
        requests.Timeout("Timeout 1"),
        requests.Timeout("Timeout 2"),
        resp_200,
    ]

    mock_sleep = MagicMock()

    licitaciones = fetch_active("fake-ticket", session=mock_session, sleeper=mock_sleep)

    assert len(licitaciones) == 0
    assert mock_session.get.call_count == 3
    assert mock_sleep.call_args_list == [
        ((2,),),
        ((6,),),
    ]


def test_fetch_active_no_expone_ticket_en_logs(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Nunca loguear ni exponer el ticket real en logs."""
    resp_500 = MagicMock()
    resp_500.status_code = 500
    resp_500.raise_for_status.side_effect = requests.HTTPError(response=resp_500)

    mock_session = MagicMock(spec=requests.Session)
    mock_session.get.return_value = resp_500

    secret_ticket = "SUPER_SECRET_TICKET_XYZ123"

    with pytest.raises(ClientError):
        fetch_active(secret_ticket, session=mock_session, sleeper=MagicMock())

    for record in caplog.records:
        assert secret_ticket not in record.message


def test_fetch_active_429_no_reintenta_y_explica_cuota() -> None:
    """HTTP 429: cuota diaria (10.000/ticket) agotada; no reintentar."""
    resp = MagicMock()
    resp.status_code = 429
    resp.text = "Too many requests"
    mock_session = MagicMock(spec=requests.Session)
    mock_session.get.return_value = resp
    mock_sleep = MagicMock()

    with pytest.raises(ClientError, match="(?i)límite"):
        fetch_active("fake-ticket", session=mock_session, sleeper=mock_sleep)

    assert mock_session.get.call_count == 1
    mock_sleep.assert_not_called()


def test_fetch_active_error_de_red_no_filtra_ticket() -> None:
    """El ticket va en la URL (v1): no debe quedar en el error ni en su causa."""
    secret = "SUPER_SECRET_TICKET_ABC"
    url = f"https://api.mercadopublico.cl/x?estado=activas&ticket={secret}"
    mock_session = MagicMock(spec=requests.Session)
    mock_session.get.side_effect = requests.ConnectionError(f"Max retries: {url}")

    with pytest.raises(ClientError) as exc_info:
        fetch_active(secret, session=mock_session, sleeper=MagicMock())

    err = exc_info.value
    assert secret not in str(err)
    assert err.__cause__ is None or secret not in str(err.__cause__)


def test_fetch_active_4xx_no_filtra_ticket_del_cuerpo() -> None:
    """Si la API devuelve el ticket en el cuerpo del error, se oculta."""
    secret = "SUPER_SECRET_TICKET_DEF"
    resp = MagicMock()
    resp.status_code = 400
    resp.text = f"Ticket invalido: {secret}"
    mock_session = MagicMock(spec=requests.Session)
    mock_session.get.return_value = resp

    with pytest.raises(ClientError) as exc_info:
        fetch_active(secret, session=mock_session, sleeper=MagicMock())

    assert secret not in str(exc_info.value)


# --- Región por detalle -----------------------------------------------------


def _detalle(region: object, status: int = 200, **comprador: object) -> MagicMock:
    """Sesión que responde un detalle con la estructura real (2026-12-29)."""
    resp = MagicMock(spec=requests.Response, status_code=status, text="")
    if status >= 500:
        resp.raise_for_status.side_effect = requests.HTTPError(response=resp)
    resp.json.return_value = {
        "Listado": [
            {
                "CodigoExterno": "1-1-LE26",
                "Comprador": {"RegionUnidad": region, **comprador},
            }
        ]
    }
    return MagicMock(get=MagicMock(return_value=resp))


@pytest.mark.parametrize(
    ("recibida", "esperada"),
    [
        ("Región de Valparaíso ", "Región de Valparaíso"),  # así llega de la API
        ("REGION DEL MAULE", "Región del Maule"),
        (
            "Región del Libertador General Bernardo O'Higgins",
            "Región del Libertador General Bernardo O´Higgins",
        ),
        ("", None),
        (None, None),
    ],
)
def test_fetch_ubicacion_usa_la_escritura_de_compra_agil(
    recibida: str | None, esperada: str | None
) -> None:
    http = _detalle(recibida)
    assert fetch_ubicacion("t", "1-1-LE26", session=http).region == esperada
    assert http.get.call_args.kwargs["params"] == {"codigo": "1-1-LE26", "ticket": "t"}


def test_fetch_ubicacion_desconocida_se_registra_y_no_se_usa(
    caplog: pytest.LogCaptureFixture,
) -> None:
    http = _detalle("Región Nueva")
    assert fetch_ubicacion("t", "1-1-LE26", session=http).region is None
    assert "Región Nueva" in caplog.text
    assert len(REGIONES) == 16


def test_fetch_ubicacion_no_reintenta_ni_muestra_el_ticket(
    caplog: pytest.LogCaptureFixture,
) -> None:
    http = _detalle("", status=500)
    with pytest.raises(ClientError) as exc:
        fetch_ubicacion("secreto", "1-1-LE26", session=http)
    assert http.get.call_count == 1
    http.get.side_effect = requests.Timeout("...&ticket=secreto")
    with pytest.raises(ClientError) as otra:
        fetch_ubicacion("secreto", "1-1-LE26", session=http)
    assert "secreto" not in f"{exc.value} {otra.value} {caplog.text}"


def test_fetch_ubicacion_distingue_la_cuota() -> None:
    with pytest.raises(CuotaAgotada):
        fetch_ubicacion("t", "1-1-LE26", session=_detalle("", status=429))


@pytest.mark.parametrize("cuerpo", [[], {}, {"Listado": []}, {"Listado": [{}]}])
def test_fetch_ubicacion_estructura_inesperada(cuerpo: object) -> None:
    http = _detalle("")
    http.get.return_value.json.return_value = cuerpo
    with pytest.raises(ClientError, match="Estructura inesperada"):
        fetch_ubicacion("t", "1-1-LE26", session=http)


@pytest.mark.parametrize(
    ("comprador", "esperada"),
    [
        ({"ComunaUnidad": " Tierra  Amarilla "}, "Tierra Amarilla"),
        ({"ComunaUnidad": ""}, ""),  # visto el 2026-12-30: una de 12 no la trae
        ({"ComunaUnidad": None}, ""),
        ({}, ""),
    ],
)
def test_fetch_ubicacion_trae_la_comuna(comprador: dict, esperada: str) -> None:
    http = _detalle("Región de Atacama ", **comprador)
    ubicacion = fetch_ubicacion("t", "1-1-LE26", session=http)
    assert ubicacion == ("Región de Atacama", esperada)
