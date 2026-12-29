"""Rutas con los datos de cada persona: intereses, opiniones, uso y cuenta.

La persona sale siempre de la sesión, nunca de un parámetro. Sin login no existen.
"""

from __future__ import annotations

import logging
import os
import time
from typing import Annotated, Any, Literal

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Response
from pydantic import BaseModel, Field

from mapache.auth import Identidad
from mapache.cuentas import (
    chat_conectado,
    eliminar_cuenta,
    guardar_intereses,
    guardar_opinion,
    leer_intereses,
    listar_opiniones,
    registrar_evento,
)
from mapache.intereses import Intereses
from mapache.login import abrir_base, ahora_iso, exigir_usuario, olvidar_sesiones

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api")

PAUSA_BUSQUEDA = 1800  # cada clic busca: se anota una búsqueda cada 30 min

# usuario → instante monotónico de la última búsqueda anotada
_ULTIMA_BUSQUEDA: dict[str, float] = {}


class InteresesCuenta(Intereses):
    """Intereses guardados en la cuenta."""

    empresa: Annotated[str, Field(max_length=120)] = ""


class Ficha(BaseModel):
    """Un resultado: fuente y código."""

    fuente: Literal["licitacion", "compra_agil"]
    codigo: Annotated[str, Field(min_length=1, max_length=60)]


class Opinion(Ficha):
    """Si el resultado sirve; ``None`` quita la opinión."""

    sirve: bool | None


def exigir_cuenta(
    quien: Annotated[Identidad | None, Depends(exigir_usuario)],
) -> Identidad:
    """Persona de la sesión: 401 sin sesión y 404 si no hay login (uso local)."""
    if quien is None:
        raise HTTPException(status_code=404, detail="El login no está activado.")
    return quien


def nombre_bot() -> str:
    """Nombre público del bot, sin arroba; vacío si falta alguna variable."""
    if not os.environ.get("TELEGRAM_WEBHOOK_SECRET", "").strip():
        return ""
    return os.environ.get("TELEGRAM_BOT_USERNAME", "").strip().lstrip("@")


Cuenta = Annotated[Identidad, Depends(exigir_cuenta)]


def _anotar(usuario_id: str, tipo: str, *ficha: str) -> None:
    """Registra un uso; un fallo se anota y no afecta a la persona."""
    try:
        with abrir_base() as conn:
            registrar_evento(conn, usuario_id, tipo, ahora_iso(), *ficha)
    except HTTPException:
        logger.warning("No se registró el evento %s", tipo)


def anotar_busqueda(quien: Identidad | None, tareas: BackgroundTasks) -> None:
    """Anota la búsqueda después de responder, sin guardar qué se buscó."""
    if quien is None:
        return
    ahora = time.monotonic()
    previa = _ULTIMA_BUSQUEDA.get(quien.usuario_id)
    if previa is None or ahora - previa >= PAUSA_BUSQUEDA:
        _ULTIMA_BUSQUEDA[quien.usuario_id] = ahora
        tareas.add_task(_anotar, quien.usuario_id, "busqueda")


@router.get("/mis-datos")
def mis_datos(quien: Cuenta) -> dict[str, Any]:
    """Intereses (``None`` si aún no los define) y opiniones de la persona."""
    with abrir_base() as conn:
        datos: dict[str, Any] = {
            "intereses": leer_intereses(conn, quien.usuario_id),
            "opiniones": listar_opiniones(conn, quien.usuario_id),
        }
        if nombre_bot():
            conectado = chat_conectado(conn, quien.usuario_id)
            datos["telegram"] = {"conectado": conectado}
        return datos


@router.put("/intereses")
def poner_intereses(datos: InteresesCuenta, quien: Cuenta) -> dict[str, bool]:
    """Guarda los intereses de la persona."""
    filtros = datos.model_dump(exclude={"empresa"})
    with abrir_base() as conn:
        guardar_intereses(
            conn, quien.usuario_id, datos.empresa.strip(), filtros, ahora_iso()
        )
    return {"ok": True}


@router.put("/opiniones")
def poner_opinion(datos: Opinion, quien: Cuenta) -> dict[str, bool]:
    """Guarda, cambia o quita la opinión sobre un resultado."""
    with abrir_base() as conn:
        guardar_opinion(
            conn, quien.usuario_id, datos.fuente, datos.codigo, datos.sirve, ahora_iso()
        )
    return {"ok": True}


@router.post("/ficha")
def abrir_ficha(
    datos: Ficha, quien: Cuenta, tareas: BackgroundTasks
) -> dict[str, bool]:
    """Anota que la persona abrió una ficha."""
    tareas.add_task(_anotar, quien.usuario_id, "ficha", datos.fuente, datos.codigo)
    return {"ok": True}


@router.delete("/cuenta")
def borrar_cuenta(quien: Cuenta, resp: Response) -> dict[str, bool]:
    """Elimina la cuenta con todos sus datos y cierra sus sesiones."""
    with abrir_base() as conn:
        eliminar_cuenta(conn, quien)
    _ULTIMA_BUSQUEDA.pop(quien.usuario_id, None)
    olvidar_sesiones(quien.usuario_id, resp)
    return {"ok": True}
