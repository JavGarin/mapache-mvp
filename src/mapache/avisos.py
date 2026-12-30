"""Avisos por Telegram a cada persona, después de la ingesta.

Ejecutar: ``python -m mapache.avisos``.

Un mensaje por persona y corrida, con el mismo filtro que la web. Cada una tiene una
marca ``avisado_hasta``: solo recibe lo que entró después. Nunca llama a la API.
"""

from __future__ import annotations

import logging
import os
import sys
from collections.abc import Callable
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import NamedTuple

from mapache.config import AppConfig, ConfigError, load_config
from mapache.cuentas import (
    Suscripcion,
    desconectar_chat,
    listar_suscripciones,
    marcar_avisado,
)
from mapache.intereses import (
    SIN_COMUNA,
    SIN_REGION,
    Intereses,
    aparte,
    en_region,
    filtros,
    otra_comuna,
)
from mapache.notifier import (
    ATRIBUCION,
    MAX_MSG_CHARS,
    ChatBloqueado,
    Notifier,
    TelegramNotifier,
    format_message,
)
from mapache.store import Conn, ItemGuardado, connect, listar_abiertos

logger = logging.getLogger(__name__)

HORAS_MAXIMO = 48  # tras una pausa larga, no se avisa todo lo acumulado
FUENTES = {"licitacion": "Licitaciones", "compra_agil": "Compra Ágil"}
SECCIONES = (*FUENTES.values(), SIN_COMUNA, SIN_REGION)  # en este orden

Novedad = tuple[str, ItemGuardado]  # (fuente, ítem)


class Resumen(NamedTuple):
    """Mensajes enviados y personas a las que no se pudo avisar."""

    enviados: int
    fallidos: int


def armar_mensaje(
    novedades: list[Novedad], url_web: str, intereses: Intereses, otras: int = 0
) -> str:
    """Un solo mensaje, por fuente. Si no caben todas, van las que cierran antes.

    Lo que no se pudo ubicar en la zona elegida va al final y se corta primero. De las
    ``otras`` comunas solo se dice cuántas son.
    """

    def seccion(n: Novedad) -> str:
        return aparte(intereses, n[1]) or FUENTES[n[0]]

    sin_fecha = datetime.max.replace(tzinfo=UTC)
    finales = ("", SIN_COMUNA, SIN_REGION)

    def prioridad(n: Novedad) -> tuple[int, datetime]:
        return finales.index(aparte(intereses, n[1])), n[1].cierre or sin_fecha

    orden = sorted(novedades, key=prioridad)
    total = len(orden)
    titulo = f"Mapache: {total} {'novedad' if total == 1 else 'novedades'} para ti"

    enlace = f": {url_web}" if url_web else ""

    def texto(van: list[Novedad]) -> str:
        partes = [titulo]
        for nombre in SECCIONES:
            avisos = [format_message(n[1]) for n in van if seccion(n) == nombre]
            if avisos:
                partes += [f"— {nombre} —", *avisos]
        if faltan := total - len(van):
            partes.append(f"y {faltan} más en Mapache{enlace}")
        if otras:
            partes.append(f"y {otras} en otras comunas de tus regiones{enlace}")
        return "\n\n".join([*partes, ATRIBUCION])

    caben = total
    while caben > 1 and len(texto(orden[:caben])) > MAX_MSG_CHARS:
        caben -= 1
    return texto(orden[:caben])


def _desde(quien: Suscripcion, now: str) -> datetime:
    """Marca de la persona, sin mirar más de ``HORAS_MAXIMO`` atrás."""
    limite = datetime.fromisoformat(now) - timedelta(hours=HORAS_MAXIMO)
    return max(quien.avisado_hasta, limite)


def _novedades(
    cfg: AppConfig,
    quien: Suscripcion,
    items: dict[str, list[ItemGuardado]],
    now: str,
) -> tuple[list[Novedad], int]:
    """Lo que entró desde la última vez y coincide, y cuántas hay en otras comunas."""
    intereses = Intereses(**quien.filtros)
    desde = _desde(quien, now)
    nuevas = [
        (fuente, it)
        for fuente, coincide in filtros(cfg, intereses).items()
        for it in items[fuente]
        if it.visto and it.visto > desde and coincide(it)
    ]
    return (
        [n for n in nuevas if en_region(intereses, n[1])],
        sum(otra_comuna(intereses, it) for _, it in nuevas),
    )


def avisar_usuarios(
    conn: Conn,
    cfg: AppConfig,
    crear_notifier: Callable[[str], Notifier],
    now: str,
    url_web: str = "",
) -> Resumen:
    """Avisa a cada persona conectada e invitada, y avanza su marca.

    El fallo de una no detiene a las demás: su marca no avanza y se reintenta en la
    corrida siguiente. Si bloqueó el bot, queda desconectada.

    Args:
        crear_notifier: Notificador para un ``chat_id``.
        now: Instante actual en ISO UTC; será la nueva marca.
    """
    suscritas = listar_suscripciones(conn)
    if not suscritas:
        logger.info("Avisos por usuario: nadie ha conectado Telegram.")
        return Resumen(0, 0)
    # Una lectura para todos: el egress no crece con la cantidad de personas.
    desde = min(_desde(s, now) for s in suscritas).isoformat()
    items = {f: listar_abiertos(conn, f, now=now, desde=desde).items for f in FUENTES}
    conn.commit()  # no dejar una transacción abierta mientras se envía

    enviados = fallidos = bloqueados = 0
    for quien in suscritas:
        try:
            novedades, otras = _novedades(cfg, quien, items, now)
            if novedades:
                intereses = Intereses(**quien.filtros)
                texto = armar_mensaje(novedades, url_web, intereses, otras)
                crear_notifier(quien.chat_id).send(texto)
                enviados += 1
            marcar_avisado(conn, quien, now)
        except ChatBloqueado:
            bloqueados += 1
            desconectar_chat(conn, quien.usuario_id)
        except Exception as exc:  # noqa: BLE001
            conn.rollback()  # Postgres rechaza todo lo demás tras un error
            fallidos += 1
            # Solo el tipo: el texto podría traer datos de la persona.
            logger.warning("No se pudo avisar a una persona: %s", type(exc).__name__)
    logger.info(
        "Avisos por usuario: %d conectadas, %d enviados, %d fallidos, %d bloqueados.",
        len(suscritas),
        enviados,
        fallidos,
        bloqueados,
    )
    return Resumen(enviados, fallidos)


def main() -> int:
    """Punto de entrada. Falla si no se pudo avisar a nadie de quienes tocaba."""
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    try:
        cfg = load_config(require_secrets=False)
        token = os.environ.get("TELEGRAM_TOKEN", "").strip()
        if not token:
            raise ConfigError("Falta TELEGRAM_TOKEN.")
        url = os.environ.get("DATABASE_URL", "").strip()
        with closing(connect(url, Path("state.db"))) as conn:
            resumen = avisar_usuarios(
                conn,
                cfg,
                lambda chat_id: TelegramNotifier(token, chat_id),
                now=datetime.now(UTC).isoformat(),
                url_web=os.environ.get("MAPACHE_URL", "").strip(),
            )
    except ConfigError as exc:
        logger.error("%s", exc)
        return 1
    except Exception as exc:  # noqa: BLE001
        # Solo el tipo: el texto puede incluir la URL con la contraseña.
        logger.error("Avisos por usuario: %s", type(exc).__name__)
        return 1
    return 1 if resumen.fallidos and not resumen.enviados else 0


if __name__ == "__main__":
    sys.exit(main())
