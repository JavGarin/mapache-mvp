"""Punto de entrada CLI: python -m mapache [--dry-run] [--fixture PATH] [--seed].

Orquestador de ejecución en línea de comandos (T6).
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
from pathlib import Path

from mapache.client import ClientError
from mapache.compra_agil import CompraAgilError, fetch_detalle
from mapache.config import ConfigError, load_config
from mapache.notifier import ConsoleNotifier, NotifierError, TelegramNotifier
from mapache.pipeline import (
    FUENTE_CA,
    confirmar_compra_agil,
    consultar_regiones,
    notificar_compra_agil,
    releer_abiertas,
    run_pipeline,
    sync_compra_agil,
)
from mapache.store import connect, get_watermark

logger = logging.getLogger("mapache")


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parsea argumentos de línea de comandos."""
    parser = argparse.ArgumentParser(
        prog="mapache",
        description="Bot de licitaciones Mercado Público → Telegram",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Imprime notificaciones en vez de enviarlas por Telegram",
    )
    parser.add_argument(
        "--fixture",
        metavar="PATH",
        help="Usa un JSON local en vez de llamar a la API",
    )
    parser.add_argument(
        "--seed",
        action="store_true",
        help="Marca todas las coincidencias actuales en la DB sin notificar",
    )
    parser.add_argument(
        "--config",
        metavar="PATH",
        default=None,
        help="Ruta alternativa a config.yaml",
    )
    parser.add_argument(
        "--db",
        metavar="PATH",
        default=None,
        help=(
            "Fuerza SQLite en esta ruta. Sin --db se usa DATABASE_URL (Supabase) "
            "si está definida; si no, state.db"
        ),
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """Función principal del bot."""
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )

    args = _parse_args(argv)

    # Determinar si se requieren secretos de entorno
    fixture_path = Path(args.fixture) if args.fixture else None
    require_secrets = not (
        (args.dry_run and fixture_path is not None)
        or (args.seed and fixture_path is not None)
    )

    try:
        if args.config:
            config = load_config(
                config_path=Path(args.config),
                require_secrets=require_secrets,
            )
        else:
            config = load_config(require_secrets=require_secrets)

        # Seleccionar notificador
        if args.dry_run:
            notifier = ConsoleNotifier()
        else:
            notifier = TelegramNotifier(
                token=config.telegram_token,
                chat_id=config.telegram_chat_id,
            )

        # --db explícito fuerza SQLite: los tests nunca tocan Supabase.
        database_url = "" if args.db else os.environ.get("DATABASE_URL", "").strip()
        conn = connect(database_url, Path(args.db or "state.db"))
        logger.info("Base de datos: %s", "Supabase" if database_url else "SQLite")
        enviadas_ca = 0
        try:
            result = run_pipeline(
                config=config,
                conn=conn,
                notifier=notifier,
                fixture_path=fixture_path,
                dry_run=args.dry_run,
                seed=args.seed,
            )
            # Ingesta de Compra Ágil (solo contra la API real y persistiendo).
            # Un fallo aquí no anula el aviso de licitaciones ya enviado.
            # La primera sincronización (48 h) solo siembra los avisos.
            if fixture_path is None and not args.dry_run:
                primera = get_watermark(conn, FUENTE_CA) is None
                try:
                    items_ca = sync_compra_agil(conn, ticket=config.mp_ticket)
                except CompraAgilError as exc:
                    logger.warning("Compra Ágil no sincronizada: %s", exc)
                else:
                    enviadas_ca = notificar_compra_agil(
                        conn,
                        items_ca,
                        config,
                        notifier,
                        seed=args.seed or primera,
                        detalle_fn=fetch_detalle,
                    )
                    # Solo tras avisar: si el envío falla, el lote se relee.
                    confirmar_compra_agil(conn, items_ca)
                # Al final: si falla, lo nuevo ya quedó guardado y avisado.
                if not primera:
                    try:
                        releidas = releer_abiertas(conn, ticket=config.mp_ticket)
                    except CompraAgilError as exc:
                        logger.warning("Compra Ágil: relectura fallida: %s", exc)
                    else:
                        enviadas_ca += notificar_compra_agil(
                            conn, releidas, config, notifier, seed=args.seed
                        )
                # Al final de todo; los avisos a usuarios corren después.
                if not args.seed:
                    consultar_regiones(conn, ticket=config.mp_ticket)
        finally:
            conn.close()

        if args.seed:
            print(f"[SEED] Licitaciones marcadas en base de datos: {result.seeded}")
        elif args.dry_run:
            print(
                f"[DRY-RUN] Coincidencias encontradas: {result.matched}, "
                f"nuevas: {result.new_matched}, emitidas en consola: {result.sent}"
            )
        else:
            logger.info(
                "Notificaciones enviadas: %d (licitaciones: %d, Compra Ágil: %d)",
                result.sent + enviadas_ca,
                result.sent,
                enviadas_ca,
            )

        return 0

    except (ConfigError, ClientError, NotifierError) as exc:
        logger.error("%s", exc)
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:  # noqa: BLE001
        logger.exception("Error inesperado en ejecución de mapache: %s", exc)
        print(f"Error inesperado: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
