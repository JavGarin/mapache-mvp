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
- [x] **A3 Verificación por detalle de candidatas**: solo Compra Ágil, máximo 20 consultas
  por corrida; descarta las que ya no están abiertas. El aviso muestra organismo, región y
  monto (vienen en el listado).

### Bloque B — Telegram de Compra Ágil
- [x] **B Telegram de Compra Ágil**: `notificar_compra_agil` sobre el lote de cada
  sincronización (filtros `compra_agil.include/exclude`, sin cerradas, dedupe en
  `sent`, enlace a ficha). Primera sincronización o `--seed` solo siembra.
  ~7 avisos por corrida con los filtros actuales.

### Bloque C — Mantenimiento y Cierre Técnico
- [x] **C Cierre técnico**: `checkout@v7` y `setup-python@v7` (Node 24), aviso a Telegram
  con enlace si falla la ejecución, README final y prueba de humo (`tests/test_humo.py`).
- [x] **C2 Avisos de Compra Ágil perdidos si falla Telegram**: la marca de agua avanza con
  `confirmar_compra_agil`, solo después de avisar el lote.

### Bloque D — Web
- [x] **D1 Organismo, región y monto en la web**: columnas en `items` (migración
  `20261212010807`, aplicar antes de fusionar), línea en cada tarjeta y en el filtro.
- [x] **D2 Interfaz y accesibilidad**: paleta del logo, cierre primero y WCAG 2.2 AA en
  ambos temas (rama `feat/interfaz-accesible`). Falta probar con un lector de
  pantalla real.

### Bloque E — Perfiles por rubro
- [x] **E1 Perfiles por rubro**: `perfiles` en `config.yaml`. Desde F2 son los rubros
  sugeridos de "Mis intereses". Telegram usa solo el principal (listas raíz).
- E2 (avisos por perfil) pasa a la fase 5 del piloto.

### Bloque F — Piloto con 10 usuarios (requisitos y diseño en `piloto.md`)
Por fases: no empezar una sin aprobar la anterior.
- [x] **F1 Requisitos y diseño**: aprobado el 2026-12-12.
- [x] **F2 Mis intereses**: rubros, palabras, región y monto, conteo inmediato y "Limpiar
  todo". Probado por el usuario el 2026-12-12.
- [x] **F3 Cuentas**:
  - [x] F3a: entrar y salir, solo invitados. Google probado con credenciales reales el
    2026-12-12. El código por correo está construido, pero su prueba real pasa a F4.
  - [x] F3b: intereses por usuario, opiniones, eventos y eliminar cuenta. Migración
    `20261214000000` aplicada; probado por el usuario en Supabase el 2026-12-12.
- [ ] **F4 Publicación**: hosting, HTTPS y corridas puntuales.
  - [x] F4a: Turnstile en el formulario de correo y arranque seguro publicado (`spec.md`).
  - [x] F4b: publicar en Vercel gratuito (elegido por el usuario el 2026-12-14), solo con Google y
    sin dominio propio. En https://mapacheapp-three.vercel.app;
    el usuario entró con Google desde el computador y el teléfono. El plan gratuito es solo para uso no
    comercial: pasar a uno de pago antes de cobrar.
  - [ ] F4c: corridas puntuales. El cron de GitHub parte 0,5 a 11 h tarde y se salta
    horarios (revisado el 2026-12-15). Decidido: pg_cron de Supabase dispara run.yml por
    `workflow_dispatch` a las 11:17 y 23:17 UTC; token de GitHub en Vault. Migración
    `20261215194254` aplicada; token en Vault (vence el 2027-12-15, renovar antes).
    Falta: ver dos corridas puntuales y entonces quitar `schedule` de run.yml.
  - [ ] F4d: código por correo con Supabase Auth (open source, MIT; evaluado el 2026-12-14
    frente a Keycloak, ZITADEL y Ory Kratos, que exigen operar otro servidor). Reenvío,
    respuesta uniforme, SMTP (Gmail, para probar) y plantillas: hechos. Probado con un correo real
    el 2026-12-14, con usuario existente y nuevo. Falta, al publicar: claves de Turnstile, SMTP
    con dominio propio y, por Vercel, contar los intentos en la base y enviar sin tarea de fondo.
  Revisar: quien entra con Google sin invitación es rechazado, pero queda en `auth.users`.
- [ ] **F5 Avisos por usuario**: correo, con la tabla `notifications`.
- [ ] **F6 Piloto**: 2 usuarios la primera semana, luego 10; 4 semanas.

### Backlog
- Consultas `q` en API v2.
- Detalle masivo de cotizaciones.
