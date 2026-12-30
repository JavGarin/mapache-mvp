"""Pipeline principal que orquesta la ejecución completa de Mapache (T6).

Flujo spec Fase 1:
1. Obtiene licitaciones activas (desde API de Mercado Público o fixture JSON).
2. Filtra por keywords con ``matches(nombre, include, exclude)``.
3. Descarta licitaciones ya enviadas con ``is_new(conn, codigo)``.
4. Si ``seed=True``:
   - Marca todas las coincidencias nuevas como enviadas en la DB sin notificar.
   - No envía ningún mensaje.
5. Si ``seed=False``:
   - Ordena candidatas por fecha de cierre más próxima primero (vacías al final).
   - Si ``max_per_run > 0``, toma ese número; si es 0, toma todas.
   - Parte las licitaciones en mensajes de ≤ 3.800 caracteres (sin cortar a la mitad).
   - Cada mensaje lleva encabezado "Mapache: N licitaciones nuevas (i/total mensajes)".
   - Si no hay nuevas, no envía nada.
   - Si falla el envío de un mensaje, las licitaciones de los mensajes no enviados
     NO se marcan en la DB (se reintentarán en la próxima ejecución).
   - Si no es ``dry_run``, registra en DB solo las licitaciones de mensajes enviados.
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from mapache.client import (
    ClientError,
    CuotaAgotada,
    Licitacion,
    Ubicacion,
    fetch_active,
    fetch_ubicacion,
    parse_licitaciones,
)
from mapache.compra_agil import (
    PAUSA_SOLICITUDES,
    TZ_SANTIAGO,
    CompraAgil,
    CompraAgilDetalle,
    CompraAgilError,
    FetchResult,
    fetch_publicadas,
    fetch_publicadas_desde,
)
from mapache.config import AppConfig
from mapache.cuentas import regiones_elegidas
from mapache.matcher import matches
from mapache.notifier import Notifier, build_messages_with_lics
from mapache.store import (
    Conn,
    completar_regiones,
    filter_new,
    get_watermark,
    guardar_region,
    mark_sent,
    pendientes_de_region,
    set_watermark,
    upsert_compras_agiles,
    upsert_licitaciones,
)

logger = logging.getLogger(__name__)

CA_MAX_DETALLES = 20  # tope de consultas de detalle por corrida
MAX_REGIONES = 100  # detalles v1 por corrida (aprobado por el usuario, 2026-12-29)
PAUSA_DETALLES = 4.0  # segundos; con 1 s la v1 cortó en la consulta 15 (2026-12-29)
MAX_FALLOS_REGION = 3  # seguidos: la API está caída, no es un caso suelto


def _utc_now_iso() -> str:
    """Devuelve la fecha/hora UTC actual en formato ISO-8601."""
    return datetime.now(UTC).isoformat()


@dataclass(frozen=True)
class PipelineResult:
    """Resultado estructurado de la ejecución del pipeline."""

    total_fetched: int
    matched: int
    new_matched: int
    sent: int
    seeded: int


def _sort_by_cierre(licitaciones: list[Licitacion]) -> list[Licitacion]:
    """Ordena licitaciones por fecha de cierre más próxima primero.

    Las licitaciones sin fecha de cierre se colocan al final.
    """
    return sorted(
        licitaciones,
        key=lambda lic: lic.fecha_cierre if lic.fecha_cierre else "9999-99-99",
    )


def _completar_regiones(conn: Conn) -> None:
    """Completa regiones; si falla, solo lo registra: los avisos no dependen de esto."""
    try:
        logger.info("Regiones completadas: %d", completar_regiones(conn))
    except Exception as exc:  # noqa: BLE001
        conn.rollback()  # Postgres rechaza todo lo demás tras un error
        logger.warning("Regiones sin completar: %s", type(exc).__name__)


def _regiones_primero(conn: Conn) -> list[str]:
    """Regiones de los usuarios; si no se pueden leer, se sigue sin prioridad."""
    try:
        return regiones_elegidas(conn)
    except Exception as exc:  # noqa: BLE001
        conn.rollback()  # Postgres rechaza todo lo demás tras un error
        logger.warning("Regiones elegidas sin leer: %s", type(exc).__name__)
        return []


def consultar_regiones(
    conn: Conn,
    ticket: str,
    now_fn: Callable[[], str] = _utc_now_iso,
    ubicacion_fn: Callable[[str, str], Ubicacion] = fetch_ubicacion,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> None:
    """Consulta región y comuna de hasta ``MAX_REGIONES`` unidades que no las tienen.

    Un detalle por unidad compradora sirve para todas sus licitaciones. Parte por las
    regiones que eligieron los usuarios: es lo que van a filtrar. Salta los que
    fallan y se detiene con la cuota agotada o ``MAX_FALLOS_REGION`` fallos seguidos.
    Nunca detiene la corrida.
    """
    guardadas = con_comuna = consultadas = fallos = 0
    try:
        primero = _regiones_primero(conn)
        codigos = pendientes_de_region(conn, now_fn(), MAX_REGIONES, primero)
        conn.commit()  # no dejar una transacción abierta durante las consultas
        for codigo in codigos:
            sleep_fn(PAUSA_DETALLES)
            consultadas += 1
            try:
                lugar = ubicacion_fn(ticket, codigo)
            except CuotaAgotada as exc:
                logger.warning("Regiones: %s", exc)
                break
            except ClientError as exc:
                logger.warning("Regiones: %s sin consultar: %s", codigo, exc)
                fallos += 1
                if fallos == MAX_FALLOS_REGION:
                    break
                continue
            fallos = 0
            guardar_region(conn, codigo, lugar.region, lugar.comuna)
            guardadas += 1
            con_comuna += bool(lugar.comuna)
    except Exception as exc:  # noqa: BLE001
        conn.rollback()  # Postgres rechaza todo lo demás tras un error
        logger.warning("Regiones sin consultar: %s", type(exc).__name__)
    logger.info(
        "Regiones: %d de %d consultas respondidas; %d con comuna.",
        guardadas,
        consultadas,
        con_comuna,
    )
    if guardadas:
        _completar_regiones(conn)


def run_pipeline(
    config: AppConfig,
    conn: Conn,
    notifier: Notifier,
    fixture_path: Path | None = None,
    dry_run: bool = False,
    seed: bool = False,
    now_fn: Callable[[], str] = _utc_now_iso,
) -> PipelineResult:
    """Ejecuta el ciclo completo de consulta, filtrado, persistencia y notificación.

    Args:
        config: Configuración de la aplicación (keywords, max_per_run, secretos).
        conn: Conexión SQLite o PostgreSQL (``store.connect``).
        notifier: Implementación de Notifier para emitir mensajes.
        fixture_path: Ruta a JSON local opcional (si se omite, consulta la API).
        dry_run: Si es True, no persiste en DB y emite al notifier suministrado.
        seed: Si es True, marca en DB todas las coincidencias sin notificar.
        now_fn: Proveedor de timestamp ISO para pruebas deterministas.

    Returns:
        PipelineResult con métricas de la ejecución.
    """
    # 1. Obtener licitaciones
    if fixture_path is not None:
        logger.info("Cargando licitaciones desde fixture: %s", fixture_path)
        with fixture_path.open(encoding="utf-8") as fh:
            raw_data = json.load(fh)
        licitaciones = parse_licitaciones(raw_data)
    else:
        logger.info("Consultando licitaciones activas en Mercado Público.")
        licitaciones = fetch_active(ticket=config.mp_ticket)

    total_fetched = len(licitaciones)
    logger.info("Total de licitaciones obtenidas: %d", total_fetched)

    # 1b. Ingesta central: guardar el catálogo completo (no en dry-run)
    if not dry_run:
        upsert_licitaciones(conn, licitaciones, now=now_fn())
        _completar_regiones(conn)

    # 2. Filtrar por keywords
    matching_lics = [
        lic
        for lic in licitaciones
        if matches(lic.nombre, config.include, config.exclude)
    ]
    matched_count = len(matching_lics)
    logger.info("Licitaciones que coinciden con keywords: %d", matched_count)

    # 3. Filtrar las que nunca han sido enviadas
    nuevos = set(filter_new(conn, [lic.codigo_externo for lic in matching_lics]))
    new_lics = [lic for lic in matching_lics if lic.codigo_externo in nuevos]
    new_count = len(new_lics)
    logger.info("Licitaciones nuevas (no enviadas previamente): %d", new_count)

    # 4. Modo --seed: marcar todas las coincidencias sin notificar
    if seed:
        timestamp = now_fn()
        for lic in new_lics:
            mark_sent(conn, lic.codigo_externo, timestamp)
        logger.info("Modo seed: %d licitaciones marcadas en base de datos.", new_count)
        return PipelineResult(
            total_fetched=total_fetched,
            matched=matched_count,
            new_matched=new_count,
            sent=0,
            seeded=new_count,
        )

    # 5. Ordenar por cierre más próximo; max_per_run=0 significa sin límite
    ordered_lics = _sort_by_cierre(new_lics)
    if config.max_per_run == 0:
        to_send = ordered_lics
    else:
        to_send = ordered_lics[: config.max_per_run]

    if not to_send:
        logger.info("No hay licitaciones nuevas para enviar.")
        return PipelineResult(
            total_fetched=total_fetched,
            matched=matched_count,
            new_matched=new_count,
            sent=0,
            seeded=0,
        )

    # 6. Partir en mensajes de ≤ 3.800 chars y enviar; persistir solo las enviadas
    messages_with_lics = build_messages_with_lics(to_send)
    sent_count = 0
    for msg_text, msg_lics in messages_with_lics:
        notifier.send(msg_text)
        if not dry_run:
            for lic in msg_lics:
                mark_sent(conn, lic.codigo_externo, now_fn())
        sent_count += len(msg_lics)

    logger.info(
        "Pipeline finalizado: %d enviadas (dry_run=%s).",
        sent_count,
        dry_run,
    )

    return PipelineResult(
        total_fetched=total_fetched,
        matched=matched_count,
        new_matched=new_count,
        sent=sent_count,
        seeded=0,
    )


FUENTE_CA = "compra_agil"
CA_HORAS_INICIALES = 48  # primera carga: publicadas en las últimas N horas
CA_MAX_PAGINAS = 200  # 50 por página; ~3.100 publicaciones/día → holgura amplia
CA_HORAS_RELECTURA = 24  # duración mínima observada del primer llamado
CA_MAX_PAGINAS_RELECTURA = 100  # ~70 en el peor día medido (diciembre de 2026)


def sync_compra_agil(
    conn: Conn,
    ticket: str,
    now_fn: Callable[[], str] = _utc_now_iso,
    fetch_fn: Callable[..., FetchResult] = fetch_publicadas_desde,
) -> list[CompraAgil]:
    """Ingesta incremental de Compra Ágil en ``items`` desde la marca de agua.

    No avanza la marca: hazlo con ``confirmar_compra_agil`` tras avisar.

    La marca de agua es la ``fecha_publicacion`` más reciente vista, en hora de
    Chile y formato ``YYYY-MM-DDTHH:MM:SS`` (el que acepta ``publicado_desde``).
    El límite es inclusivo: los ítems del mismo minuto se re-leen y el upsert
    los deja igual (idempotente).

    Returns:
        Las Compras Ágiles leídas y guardadas en esta sincronización.
    """
    desde = get_watermark(conn, FUENTE_CA)
    if not desde:
        ahora_cl = datetime.fromisoformat(now_fn()).astimezone(TZ_SANTIAGO)
        inicio = ahora_cl - timedelta(hours=CA_HORAS_INICIALES)
        desde = inicio.strftime("%Y-%m-%dT%H:%M:00")

    result = fetch_fn(ticket, desde, max_pages=CA_MAX_PAGINAS)
    if result.truncated:
        logger.warning(
            "Compra Ágil: resultado truncado en %d páginas; las más antiguas "
            "desde %s pueden faltar.",
            CA_MAX_PAGINAS,
            desde,
        )
    if not result.items:
        logger.info("Compra Ágil: sin publicaciones nuevas desde %s.", desde)
        return []

    upsert_compras_agiles(conn, result.items, now=now_fn())
    logger.info("Compra Ágil: %d guardadas desde %s.", len(result.items), desde)
    return result.items


def confirmar_compra_agil(
    conn: Conn,
    items: list[CompraAgil],
    now_fn: Callable[[], str] = _utc_now_iso,
) -> None:
    """Avanza la marca de agua hasta la publicación más reciente de ``items``.

    Se llama solo después de avisar el lote: si Telegram falla, la corrida
    siguiente lo relee y la tabla ``sent`` evita repetir lo ya enviado.
    """
    publicadas = [ca.publicacion for ca in items if ca.publicacion]
    if publicadas:
        # "YYYY-MM-DD HH:MM" ordena lexicográficamente igual que cronológicamente
        marca = max(publicadas).replace(" ", "T") + ":00"
        set_watermark(conn, FUENTE_CA, marca, now_fn())


def releer_abiertas(
    conn: Conn,
    ticket: str,
    now_fn: Callable[[], str] = _utc_now_iso,
    fetch_fn: Callable[..., list[CompraAgil]] = fetch_publicadas,
) -> list[CompraAgil]:
    """Relee las Compras Ágiles abiertas de hace más de 24 h y actualiza su cierre.

    En segundo llamado la API extiende el cierre pero conserva la fecha de
    publicación, así que ``sync_compra_agil`` no vuelve a verlas. No usa ni mueve
    la marca de agua.

    Returns:
        Las Compras Ágiles leídas y guardadas.
    """
    ahora_cl = datetime.fromisoformat(now_fn()).astimezone(TZ_SANTIAGO)
    hasta = ahora_cl - timedelta(hours=CA_HORAS_RELECTURA)
    items = fetch_fn(
        ticket,
        max_pages=CA_MAX_PAGINAS_RELECTURA,
        hasta=hasta.strftime("%Y-%m-%dT%H:%M:00"),
    )
    upsert_compras_agiles(conn, items, now=now_fn())
    logger.info("Compra Ágil: %d abiertas releídas.", len(items))
    return items


def _verificar_por_detalle(
    candidatas: list[CompraAgil],
    ticket: str,
    ahora: datetime,
    detalle_fn: Callable[[str, str], CompraAgilDetalle],
    sleep_fn: Callable[[float], None],
) -> list[CompraAgil]:
    """Descarta las candidatas que según su detalle ya no están abiertas.

    Consulta como máximo ``CA_MAX_DETALLES``. Es un control adicional: ante un
    fallo deja de consultar y conserva las candidatas sin verificar.
    """
    vigentes: list[CompraAgil] = []
    for i, ca in enumerate(candidatas[:CA_MAX_DETALLES]):
        sleep_fn(PAUSA_SOLICITUDES)
        try:
            detalle = detalle_fn(ticket, ca.codigo)
        except CompraAgilError as exc:
            logger.warning(
                "Compra Ágil: %d candidatas sin verificar: %s",
                len(candidatas) - i,
                exc,
            )
            return vigentes + candidatas[i:]
        cerrada = bool(detalle.cierre) and (
            datetime.fromisoformat(detalle.cierre) <= ahora
        )
        if cerrada or detalle.estado not in ("", "publicada"):
            logger.info("Compra Ágil: %s ya no está abierta, se omite.", ca.codigo)
            continue
        vigentes.append(ca)

    sin_verificar = candidatas[CA_MAX_DETALLES:]
    if sin_verificar:
        logger.warning(
            "Compra Ágil: %d candidatas sin verificar (tope de %d consultas).",
            len(sin_verificar),
            CA_MAX_DETALLES,
        )
    return vigentes + sin_verificar


def notificar_compra_agil(
    conn: Conn,
    items: list[CompraAgil],
    config: AppConfig,
    notifier: Notifier,
    now_fn: Callable[[], str] = _utc_now_iso,
    seed: bool = False,
    detalle_fn: Callable[[str, str], CompraAgilDetalle] | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> int:
    """Avisa por Telegram las Compras Ágiles nuevas que coinciden con el perfil.

    Filtra con ``compra_agil.include``/``exclude``, descarta las ya cerradas y
    las ya enviadas (tabla ``sent``). Con ``seed`` solo las marca, sin enviar
    (primera carga de 48 h: evita inundar el chat). Marca en ``sent`` solo las
    de mensajes enviados con éxito.

    Con ``detalle_fn`` confirma antes, por detalle, que sigan abiertas.

    Returns:
        Cantidad de Compras Ágiles avisadas.
    """
    ca_cfg = config.compra_agil
    now = now_fn()
    ahora = datetime.fromisoformat(now)
    abiertas = [
        ca
        for ca in items
        if matches(ca.nombre, ca_cfg.include, ca_cfg.exclude)
        and (not ca.cierre or datetime.fromisoformat(ca.cierre) > ahora)
    ]
    nuevos = set(filter_new(conn, [ca.codigo for ca in abiertas]))
    candidatas = [ca for ca in abiertas if ca.codigo in nuevos]

    if seed:
        for ca in candidatas:
            mark_sent(conn, ca.codigo, now)
        logger.info("Compra Ágil (seed): %d marcadas sin avisar.", len(candidatas))
        return 0

    candidatas.sort(key=lambda ca: ca.cierre or "9999")
    if config.max_per_run:
        candidatas = candidatas[: config.max_per_run]
    if detalle_fn is not None:
        candidatas = _verificar_por_detalle(
            candidatas, config.mp_ticket, ahora, detalle_fn, sleep_fn
        )

    enviadas = 0
    for texto, bloque in build_messages_with_lics(
        candidatas, etiqueta="Compras Ágiles nuevas"
    ):
        notifier.send(texto)
        for ca in bloque:
            mark_sent(conn, ca.codigo, now_fn())
        enviadas += len(bloque)
    logger.info("Compra Ágil: %d avisadas.", enviadas)
    return enviadas
