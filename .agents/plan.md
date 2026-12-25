# Plan — Tareas y Estado (marcar [x] al terminar)
Terminado: una línea por bloque; el detalle está en `git log` y `progress.md`.

## Completado
- MVP T0–T10: config, cliente v1, matcher, store, notifier, CLI, Actions y web local.
- A0–A3: sondeo y cliente incremental de Compra Ágil v2, ingesta central en Supabase
  (`items`, marca de agua) y verificación por detalle (máx. 20 por corrida).
- B: avisos de Compra Ágil por Telegram. Primer aviso real el 2026-12-15 (8 avisos).
- C y C2: actions v7, aviso de fallo por Telegram, prueba de humo; la marca de agua de
  Compra Ágil avanza solo después de avisar.
- D1: organismo, región y monto en la web. D2: paleta del logo y WCAG 2.2 AA.
- E1: perfiles por rubro en `config.yaml` (rubros sugeridos de "Mis intereses").
- F1–F3: diseño del piloto (`piloto.md`), "Mis intereses", login (Google y código por
  correo, solo invitados) y datos por usuario. Migraciones aplicadas.
- F4a: Turnstile y arranque seguro. F4b: publicada en https://mapacheapp-three.vercel.app
  (Vercel gratuito, solo uso no comercial: pasar a pago antes de cobrar).

## Pendiente
- [ ] **D2**: probar con un lector de pantalla real.
- [x] **F4c Corridas puntuales**: pg_cron de Supabase dispara `run.yml` por
  `workflow_dispatch` a las 11:17 y 23:17 UTC (el cron de GitHub se atrasa hasta 11 h).
  Migración `20261215194254` aplicada; token en Vault, vence el 2027-12-15. Verificado del
  15 al 25 dic: 20 de 20 disparos a la hora y exitosos; `schedule` quitado de `run.yml`.
- [ ] **F4d Código por correo al publicar**: claves reales de Turnstile, SMTP con dominio
  propio (hoy Gmail, para probar), y por Vercel contar intentos en la base y enviar sin
  tarea de fondo.
  Revisar: quien entra con Google sin invitación es rechazado, pero queda en `auth.users`.
  Código listo en la rama `f4d-codigo-por-correo`: intentos en `intentos_codigo`, envío
  antes de responder, gancho `hook_solo_invitados` y rechazo de claves de prueba. Migración
  `20261225155011` aplicada. Falta: activar el gancho, SMTP propio en Supabase, y en Vercel las
  claves reales de Turnstile (decisiones y credenciales del usuario).
- [ ] **Presupuesto de Supabase** (`guardrails.md`): medir egress y arranques en frío de
  Vercel en el piloto; purgar ítems cerrados antes de 250 MB.
- [ ] **F5 Avisos por usuario**: correo, con la tabla `notifications`.
- [ ] **F6 Piloto**: 2 usuarios la primera semana, luego 10; 4 semanas.
Por fases: no empezar una fase F sin aprobar la anterior.

## Backlog
- Consultas `q` en API v2.
- Detalle masivo de cotizaciones.
- E2 (avisos por perfil): va en F5.
