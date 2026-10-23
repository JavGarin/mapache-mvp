# Plan — tareas en orden (marcar [x] al terminar)

- [x] **T0 Scaffold**: `pyproject.toml` (ruff, pytest), `src/mapache`, `tests/`, `.gitignore` (`.env`, `state.db`), `.env.example`, `config.yaml` desde `.agents/harness/config.example.yaml`. AC: verify.sh verde con 1 test trivial.
- [x] **T1 Config**: carga YAML + env (`MP_TICKET`, `TELEGRAM_TOKEN`, `TELEGRAM_CHAT_ID`); error claro si falta alguno (excepto en `--dry-run --fixture`). AC: tests de config válida/ausente.
- [x] **T2 Client**: `fetch_active(ticket)` con timeout 15 s y reintentos según spec; parsea `Listado`. **Antes de escribir parsers, pedir al humano un JSON real (sin ticket) y guardarlo en `tests/fixtures/`**; ajustar nombres de campos al real. AC: tests con `requests` mockeado.
- [x] **T3 Matcher**: normalización (minúsculas, sin tildes, sin puntuación) + include/exclude, coincidencia por palabra/frase completa. AC: tests con ≥10 casos, incluidos falsos positivos típicos ("web" dentro de "webinar", "software" en "licencias de software").
- [x] **T3.1 Cobertura Matcher + Plurales + Exploración**: plurales (s/es opcional por palabra en include/exclude), ampliación de keywords en config.yaml, herramienta `scripts/explore_terms.py` y medición sobre volcado real (62 coincidencias). AC: verify.sh en verde con 83 tests.
- [x] **T3.2 Config v2 + UTF-8 consola**: sincronización de `config.yaml` y `.agents/harness/config.example.yaml` (29 includes, 29 excludes), `sys.stdout.reconfigure(encoding="utf-8")` en scripts, medición de coincidencias (47 coincidencias). AC: verify.sh en verde con 83 tests.
- [x] **T4 Store**: SQLite `sent(code TEXT PRIMARY KEY, sent_at TEXT)`; `is_new`, `mark_sent`. AC: tests con DB en `tmp_path`.
- [x] **T5 Notifier**: interfaz `Notifier.send(text)`; `TelegramNotifier` (POST `sendMessage`, `disable_web_page_preview=false`); `ConsoleNotifier` para dry-run. AC: tests con mock.
- [x] **T6 Pipeline + CLI**: orquesta spec completa, flags `--dry-run`, `--fixture`, `--seed` (marca como enviadas todas las coincidencias actuales sin notificar; se ejecuta una vez antes de activar el cron). AC: criterios globales 1 y 2; `--seed` + fixture no envía nada y marca IDs.
- [x] **T7 GitHub Actions**: `run.yml` con cron `0 */3 * * *`, `workflow_dispatch`, secrets, cache de `state.db` (`key: state-${{ github.run_id }}`, `restore-keys: state-`). AC: YAML válido; documentar secretos en README.
- [ ] **T8 Validación en vivo (humano)**: 48 h en producción; medir precisión (relevantes/enviadas) y ajustar keywords.
