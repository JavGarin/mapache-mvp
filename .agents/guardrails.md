# Guardrails — no negociables

## Secretos
- `MP_TICKET` y `TELEGRAM_TOKEN` solo en `.env` / GitHub Secrets. Nunca en código, tests,
  logs, mensajes de error ni commits.
- v1 lleva el ticket en la URL: no mostrar URLs ni encadenar excepciones de `requests`
  (`from None`). v2 lo lleva solo en el header `ticket`.
- No usar el ticket de ejemplo de la documentación pública.
- Login: usar solo la clave publicable de Supabase. El secreto de Google va directo al panel
  de Supabase. Nunca registrar tokens de sesión ni códigos de acceso.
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
- Presupuesto por ejecución: v1 = 1 solicitud (+ reintentos); la web no llama a la API; ingesta v2 incremental ≤ 200 páginas + ≤ 20 detalles. Siempre 1 s entre páginas.
- Reintentar solo 5xx/timeout con backoff. 429: v1 no se reintenta; v2 espera 60 s
  (máx. 2 veces). Sin polling continuo.
- 1 ticket = 1 persona. No rotar tickets ni IPs.
- Descargas masivas: preferir 22:00–07:00 (hora Chile).
- Toda salida al usuario cita "Fuente: Dirección ChileCompra" (`notifier.ATRIBUCION`,
  pie de la web).
- ChileCompra sugiere usar la API para avisos a "tu equipo, clientes y usuarios": la ingesta
  central con un ticket es el diseño. No pedir tickets a los usuarios (revisado 2026-12-12).
- Uso comercial no regulado explícitamente; la API puede cambiar o terminar sin aviso.

## Cuándo detenerse y preguntar
Campo de API distinto al esperado · URL de ficha no verificada · cambio de stack o
dependencia nueva · algo que requiera credenciales reales · aplicar migraciones o
escribir/borrar datos en Supabase.
