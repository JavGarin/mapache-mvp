# AGENTS.md — Punto de entrada (léeme primero)

Proyecto: **mapache** — job programado que consulta la API de Mercado Público (ChileCompra),
filtra licitaciones de TI/desarrollo web y notifica "título + enlace" (máx. 3 por ejecución, cada 3 h).

## Stack (decidido, no cambiar sin justificar en progress.md)
- Python 3.12 · stdlib `sqlite3` · `requests` · `PyYAML` · `pytest` · `ruff`
- Notificación MVP: **Telegram Bot API** (HTTP directo). Interfaz `Notifier` para añadir WhatsApp después.
- Ejecución: **GitHub Actions** cron cada 3 h. Estado: `state.db` (SQLite) persistido con `actions/cache`.
- Sin frameworks, sin ORM, sin servidor. Un solo comando: `python -m mapache`.

## Estructura objetivo
```
src/mapache/{__main__,config,client,matcher,store,notifier,pipeline}.py
tests/            # espeja src/, usa fixtures, NUNCA red real
config.yaml       # keywords (versionado) · .env → secretos (ignorado por git)
.github/workflows/run.yml
```

## Bucle de trabajo (obligatorio)
1. Lee `.agents/spec.md`, `.agents/guardrails.md` y `.agents/progress.md`.
2. Toma la **primera tarea sin marcar** de `.agents/plan.md`. Una tarea por vez.
3. Escribe primero el test, luego el código mínimo.
4. Ejecuta `bash .agents/harness/verify.sh`. Debe terminar en verde.
5. Marca la tarea `[x]` en plan.md y añade 1–3 líneas a progress.md (qué, decisiones, bloqueos).
6. Si algo es ambiguo o contradice la spec: **detente y pregunta**; no inventes.

## Definición de hecho (cada tarea)
- verify.sh en verde · sin secretos en el repo · sin llamadas de red en tests · tipado y docstring corto en funciones públicas.

## Comandos
- `bash .agents/harness/verify.sh` — lint + format check + tests
- `python -m mapache --dry-run` — imprime en vez de enviar
- `python -m mapache --dry-run --fixture path.json` — usa respuesta guardada, sin red
