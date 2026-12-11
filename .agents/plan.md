# Plan — Tareas y Estado (marcar [x] al terminar)

## Completado (detalle en `git log`)
- MVP T0–T10: config, cliente v1, matcher, store, notifier, pipeline/CLI, GitHub Actions,
  validación en vivo, cliente Compra Ágil v2 y Web UI local.
- A0 sondeo API Compra Ágil (`scripts/probe_compra_agil.py`).
- A1 cliente incremental (`fetch_publicadas_desde`, `fetch_detalle`).

## Pendiente

### Bloque A — Ingesta y cobertura
- [ ] **A2 Ingesta central en Supabase**:
  - [x] A2a: store portable SQLite/PostgreSQL (`connect`, `filter_new`,
    `upsert_licitaciones`, marca de agua), migración `supabase/migrations`, pipeline
    guarda el catálogo completo, `DATABASE_URL` en CLI y workflow.
  - [x] A2b: migración aplicada, secreto `DATABASE_URL`, seed (4.093 items, 45
    sent) y `actions/cache` retirado; el workflow falla si falta el secreto.
  - [x] A2c: ingesta de Compra Ágil en `items` con marca de agua (`fecha_publicacion`,
    hora Chile), primera carga 48 h, pausa 1 s y reintento ante 429 de ráfaga.
  - Tabla `notifications` (perfil/canal): recién cuando haya multiusuario.
  - [x] A2d: la Web lee de `items`, sin llamar a la API (datos de hasta 12 h; sincronizar
    desde "Buscar" se descarta para no gastar cuota por usuario).
  - AC: tests con DB mockeada, determinismo e idempotencia.
- [ ] **A3 Verificación por detalle de candidatas**:
  - Consulta a endpoint de detalle para pre-filtradas con tope estricto de solicitudes por sincronización.
  - AC: tests con clientes mockeados y fixtures reales.

### Bloque B — Telegram de Compra Ágil
- [x] **B Telegram de Compra Ágil**: `notificar_compra_agil` sobre el lote de cada
  sincronización (filtros `compra_agil.include/exclude`, sin cerradas, dedupe en
  `sent`, enlace a ficha). Primera sincronización o `--seed` solo siembra.
  ~7 avisos por corrida con los filtros actuales.

### Bloque C — Mantenimiento y Cierre Técnico
- [x] **C Cierre técnico**: `checkout@v7` y `setup-python@v7` (Node 24), aviso a Telegram
  con enlace si falla la ejecución, README final y prueba de humo (`tests/test_humo.py`).
- [ ] **C2 Avisos de Compra Ágil perdidos si falla Telegram**: `sync_compra_agil` avanza la
  marca de agua antes de `notificar_compra_agil`; si el envío falla, la corrida siguiente
  no relee esas publicaciones y no se avisan.
  - AC: test que falle el envío, repita la corrida y compruebe que el aviso llega.

### Backlog
- Monto, organismo comprador, región en Web UI.
- Consultas `q` en API v2.
- Detalle masivo de cotizaciones.
