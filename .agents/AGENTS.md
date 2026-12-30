# AGENTS.md — Punto de entrada (léeme primero)

**mapache**: monitor de compras públicas (Mercado Público / ChileCompra).
1. Job en GitHub Actions (`run.yml`) que ingesta y avisa por Telegram. Lo dispara pg_cron
   de Supabase a las 11:17 y 23:17 UTC; `run.yml` ya no tiene `schedule` propio.
2. Web (FastAPI) para consultar Licitaciones y Compra Ágil v2: local y en Vercel.

## Qué leer y cuándo
- Siempre: este archivo y `guardrails.md` (seguridad y términos de la API).
- Para la tarea: `plan.md` (qué hacer) y `spec.md` (cómo debe comportarse).
- Solo si trabajas en el bloque F: `piloto.md` (requisitos y diseño del piloto).
- Solo si tocas Compra Ágil: `compra_agil.md` (estructura real de la API v2).
- `progress.md`: solo las últimas entradas; agrega la tuya al cerrar.

## Antes de proponer o programar
1. Al retomar: `git pull`, leer `plan.md` y `progress.md`, y decir en pocas líneas dónde
   vamos. Si hay acceso a la nota de estado del usuario (Obsidian), compararla; manda el repo.
2. Todo cambio dice a qué objetivo de `plan.md` sirve. Si no sirve a ninguno, no entra.
   Lo más simple que lo cumpla; nada de alcance extra sin que el usuario lo pida.
3. Si algo falta o se contradice (plan, repo, lo dicho por el usuario): preguntar, no adivinar.
4. Las decisiones del usuario se anotan en `plan.md` el mismo día.

## Visión de producto (guía decisiones, no es tarea actual)
Herramienta para independientes y empresas: cada usuario define su giro/rubro y recibe
licitaciones nuevas con **enlace directo** a la ficha. Rápido, simple, cero fricción.
- Una sola ingesta por fuente; el filtro por perfil se aplica después (las llamadas a la
  API no deben crecer con la cantidad de usuarios).
- No construir multiusuario/pagos/auth hasta que esté en `plan.md`.

## Stack (cambiarlo o agregar dependencias: preguntar primero y justificarlo en progress.md)
Python 3.12 · `requests` · `PyYAML` · `fastapi` · `uvicorn` · `psycopg` · `tzdata`
(zona horaria en Windows) · dev: `pytest` · `ruff` · `httpx`/`httpx2` (para `TestClient`).
Base de datos: **Supabase (PostgreSQL)** vía `DATABASE_URL` (pooler, modo sesión);
sin `DATABASE_URL`, SQLite local `state.db`. SQL portable en `store.py`; esquema
Postgres en `supabase/migrations/` (RLS activo). Tests: siempre SQLite, nunca Supabase.
Telegram Bot API por HTTP directo (interfaz `Notifier`). Web en `127.0.0.1:8000`,
HTML único sin frameworks JS.

## Estructura
```
src/mapache/{__main__,config,client,compra_agil,matcher,store,notifier,pipeline,
             web,auth,cuentas,login,mis_datos,intereses,telegram,avisos,excel}.py
tests/            # espeja src/; fixtures en tests/fixtures; archivos solo en tmp_path
supabase/migrations/  # esquema PostgreSQL versionado (aplicar antes de desplegar)
                      # nombre = versión que registra Supabase al aplicarla (list_migrations)
scripts/          # utilidades offline (fetch_full, eval_matcher, explore_terms,
                  # probe_compra_agil), invitar y conectar_bot
app.py · vercel.json  # entrada y región de Vercel
config.yaml       # keywords y parámetros (versionado) · .env → secretos (ignorado)
.github/workflows/run.yml   # ingesta + Telegram (horario: pg_cron en Supabase)
.github/workflows/ci.yml    # verify.sh en cada push/PR
```

## Cómo trabajar (TDD)
1. **RED**: escribe el test, ejecútalo y muestra que falla por la razón correcta.
2. **GREEN**: código mínimo para pasarlo.
3. **REFACTOR**: sin cambiar comportamiento. No refactorizar fuera de la tarea.
- Tests deterministas: sin red, sin reloj real (inyectar `now`/`sleep_fn`), mocks o
  fixtures reales.
- Tipado y docstring corto en funciones públicas. Línea máx. 88 (ruff).

## Definición de hecho
`bash .agents/harness/verify.sh` termina en `✅ verify OK` (pega esa línea) · sin
secretos en el repo · entrada nueva en `progress.md`.

## Comandos
- `bash .agents/harness/verify.sh` — ruff + format + pytest sobre src, tests y scripts;
  falla si los tests dejan archivos en el repo. `PYTHON=...` para otro intérprete.
- `python -m mapache --dry-run [--fixture path.json]` — pipeline en consola, sin enviar.
- `python -m mapache.avisos` — avisa a los usuarios conectados. **Envía de verdad** si `.env`
  tiene `DATABASE_URL` y `TELEGRAM_TOKEN`.
- `python -m mapache.web` — web local.
