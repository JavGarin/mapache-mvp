# Guardrails — no negociables

## Secretos
- `MP_TICKET` y `TELEGRAM_TOKEN` solo en `.env` / GitHub Secrets. Nunca en código, tests,
  logs, mensajes de error ni commits.
- v1 lleva el ticket en la URL: no mostrar URLs ni encadenar excepciones de `requests`
  (`from None`). v2 lo lleva solo en el header `ticket`.
- No usar el ticket de ejemplo de la documentación pública.
- Login: usar solo la clave publicable de Supabase. El secreto de Google va directo al panel
  de Supabase. Nunca registrar tokens de sesión ni códigos de acceso.
- `TELEGRAM_WEBHOOK_SECRET` solo en `.env` y Vercel. El token del bot nunca va a Vercel: la
  web contesta al webhook sin él.
- `TURNSTILE_SECRET_KEY` solo en `.env` o en los secretos del hosting.
- El token de GitHub que usa pg_cron (`github_dispatch_token`) vive solo en Vault de
  Supabase: fine-grained, solo este repo, "Actions: Read and write". Nunca en migraciones.
- `DATABASE_URL` contiene la contraseña de Supabase: solo `.env` / GitHub Secrets, nunca
  en logs. Tablas con RLS activo y sin políticas; no exponer la `service_role` key.

## Términos de uso de la API
Fuente: https://www.chilecompra.gob.cl/api/ (revisado 2026-12-11).
- Solo APIs oficiales: `api.mercadopublico.cl` (v1) y `api2.mercadopublico.cl` (v2).
  Sin scraping de páginas HTML (política del proyecto).
- Cuota: 10.000 solicitudes/día por ticket, no modificable; prohibido eludirla. Monitoreo
  por IP; el uso abusivo puede suspender o bloquear el ticket.
- Presupuesto por ejecución: v1 = 1 listado (+ reintentos) + ≤ 100 detalles para completar regiones y comunas, con 4 s entre ellos (aprobado por el usuario, 2026-12-29 y 2026-12-30); la web no llama a la API; ingesta v2 incremental ≤ 200 páginas + relectura de abiertas ≤ 100 páginas (aprobado por el usuario, 2026-12-28) + ≤ 20 detalles. Siempre 1 s entre páginas.
- Reintentar solo 5xx/timeout con backoff. 429: v1 no se reintenta; v2 espera 60 s
  (máx. 2 veces). Sin polling continuo.
- 1 ticket = 1 persona. No rotar tickets ni IPs.
- Descargas masivas: preferir 22:00–07:00 (hora Chile).
- Toda salida al usuario cita "Fuente: Dirección ChileCompra" (`notifier.ATRIBUCION`,
  pie de la web).
- ChileCompra sugiere usar la API para avisos a "tu equipo, clientes y usuarios": la ingesta
  central con un ticket es el diseño. No pedir tickets a los usuarios (revisado 2026-12-12).
- Uso comercial no regulado explícitamente; la API puede cambiar o terminar sin aviso.

## Presupuesto de Supabase (plan gratuito)
El límite que manda es Supabase, no la cuota de la API. Meta: 300–500 usuarios nuevos al
mes sin salir del plan gratuito mientras dure el piloto.
- Límites (supabase.com/pricing, revisado 2026-12-15): 500 MB de base, 5 GB de egress
  al mes, 50.000 MAU, 2 proyectos activos; se pausa tras 1 semana sin actividad.
- Egress primero: una lectura completa del catálogo pesa ~1,2 MB (5.512 filas abiertas,
  2026-12-15). Releerlo cada 5 min todo el día serían ~11 GB al mes: no cabe. El catálogo
  solo cambia con cada ingesta: se relee solo cuando cambia `marca_ingesta`, no por reloj.
- Ninguna acción del usuario (buscar, filtrar, "Actualizar") debe leer el catálogo
  completo desde Supabase: se sirve de la caché. Lecturas por usuario, solo de sus filas.
- Base: 16 MB el 2026-12-15, crece ~1 MB/día (`items`). Antes de 250 MB, purgar ítems
  cerrados antiguos (migración aprobada por el usuario).
- Todo cambio que agregue lecturas o escrituras a Supabase estima su costo mensual en
  `progress.md`. Revisar el uso en el panel de Supabase cada semana del piloto.

## Migraciones y merge
- La rama de producción de Supabase está enlazada a `main` de GitHub (visto el
  2026-12-15 con `list_branches`). No está confirmado si un merge aplica migraciones
  nuevas a producción: tratarlo como si sí.
- Por eso, antes de fusionar un PR con migración: aplicarla con aprobación del usuario y
  renombrar el archivo a la versión registrada (`list_migrations`). Así la integración
  no encuentra nada nuevo que aplicar. Un PR con migración sin aplicar no se fusiona.

## Cuándo detenerse y preguntar
Campo de API distinto al esperado · URL de ficha no verificada · cambio de stack o
dependencia nueva (si se aprueba, justificarlo en `progress.md`) · algo que requiera
credenciales reales · aplicar migraciones o escribir/borrar datos en Supabase · crear,
cambiar o borrar secretos de Vault o trabajos de pg_cron (los tokens los pone el usuario, nunca pasan por el chat).
