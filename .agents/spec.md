# Spec — Versión Vigente (MVP + Web UI)

## Objetivo
1. **Canal Telegram**: Recibir cada 12 h (11:00 y 23:00 UTC) **todas** las licitaciones **nuevas** (estado Publicada) que coincidan con desarrollo informático, consultoría TI y soluciones web. Si no hay nuevas, no se envía nada. En la misma corrida, las **Compras Ágiles** nuevas que coinciden con `compra_agil.include`/`exclude` (abiertas, con enlace a su ficha pública), en mensajes aparte "Mapache: N Compras Ágiles nuevas". La primera sincronización de Compra Ágil solo siembra (no envía).
2. **Canal Web Local**: Interfaz FastAPI interactiva en `127.0.0.1:8000` con dos pestañas independientes ("Licitaciones" y "Compra Ágil"), filtros en tiempo real, cálculo de cierre en horario de Chile y enlace/copiado rápido.

## Flujo Pipeline Telegram (Automático)
cron 12 h (11:00, 23:00 UTC) → `GET licitaciones.json?estado=activas&ticket=$MP_TICKET`
→ guardar el catálogo completo en `items` (ingesta central; no en dry-run)
→ filtrar por keywords sobre `Nombre` (`include` y `exclude` de raíz en `config.yaml`)
→ descartar IDs ya presentes en `sent(code)` (1 consulta; Supabase o SQLite)
→ ordenar por cierre más próximo
→ si `max_per_run > 0`, limitar; si `max_per_run = 0`, procesar todas
→ particionar en mensajes de ≤ 3.800 caracteres con encabezado "Mapache: N licitaciones nuevas (i/total)" y pie "Fuente: Dirección ChileCompra"
→ enviar por Telegram Bot API y registrar en DB solo los mensajes despachados con éxito.

## Flujo Web Local (Manual)
`POST /api/search` consulta en paralelo/secuencia:
1. **Licitaciones**: API v1 (`api.mercadopublico.cl`), filtrado con `include`/`exclude` global, ficha directa en `DetailsAcquisition.aspx`.
2. **Compra Ágil**: API v2 Beta (`api2.mercadopublico.cl/v2/compra-agil`), filtrado con `compra_agil.include`/`exclude`, paginación hasta `compra_agil.max_pages` (10 por defecto), título enlazado a la ficha pública (`buscador.mercadopublico.cl/ficha?code=<código>`), botón "Copiar código" y enlace a `compra_agil.search_url`. `fecha_cierre` y `fecha_publicacion` de la API vienen en hora de Chile (verificado contra la ficha); `cierre` se guarda en UTC.
3. Caché en memoria independiente por fuente: TTL 300 s (no hay refresco forzado).
4. Pie de página "Fuente: Dirección ChileCompra".

## Parámetros de Configuración (`config.yaml`)
- `max_per_run`: 0 = sin límite para Telegram.
- `include` / `exclude`: listas de matching para licitaciones clásicas.
- `compra_agil`:
  - `search_url`: URL al buscador oficial de Compra Ágil.
  - `max_pages`: tope de páginas a consultar por búsqueda (default 10).
  - `include` / `exclude`: listas de matching para cotizaciones Compra Ágil.

## Presupuesto de Solicitudes y Reintentos
- Pipeline Telegram: ≤ 2 solicitudes por ejecución. Límite del proveedor: 10.000/día.
- Compra Ágil web: hasta `max_pages` solicitudes (máx. 10) de tamaño 50.
- Ingesta Compra Ágil (bot): incremental desde la marca de agua (~63 páginas cada 12 h;
  primera carga 48 h, ~130 páginas), tope 200 páginas.
- Reintentos: 2 con backoff (2 s, 6 s) solo ante 5xx o timeout. 4xx falla de inmediato.
- HTTP 429 v1: error explícito, sin reintento. v2 (límite de ráfaga medido): espera 60 s y
  reintenta 2 veces; si persiste, error explícito. Nunca se rota ticket ni IP.
- Compra Ágil: pausa de 1 s entre páginas (con 0,3 s la API responde 429).
- Seguridad: `MP_TICKET` enviado en query param en v1 y en header `ticket` en v2; jamás impreso ni logueado.
