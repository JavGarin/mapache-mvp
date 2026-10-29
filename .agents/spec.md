# Spec — Fase 1 (MVP)

## Objetivo
Recibir en Telegram, cada 12 h (11:00 y 23:00 UTC), **todas** las licitaciones **nuevas**
(estado Publicada) que coincidan con desarrollo informático, consultoría TI y soluciones web.
Si no hay nuevas, no se envía nada.

## Flujo
cron 12h (11:00, 23:00 UTC) → `GET licitaciones.json?estado=activas&ticket=$MP_TICKET`
→ filtrar por keywords sobre `Nombre`
→ descartar IDs ya presentes en `sent(code)`
→ ordenar (cierre más próximo primero)
→ si `max_per_run > 0`, tomar solo ese número; si `max_per_run = 0`, enviar todas
→ partir en mensajes de ≤ 3.800 caracteres (sin cortar licitación a la mitad)
→ cada mensaje con encabezado "Mapache: N licitaciones nuevas (i/total mensajes)"
→ enviar mensajes en secuencia → guardar IDs de los mensajes enviados con éxito.

## Mensaje (por bloque Telegram)
```
Mapache: N licitaciones nuevas (i/total mensajes)

{Nombre}
{URL}

{Nombre}
{URL}
...
```
URL: `https://www.mercadopublico.cl/Procurement/Modules/RFB/DetailsAcquisition.aspx?idlicitacion={CodigoExterno}`

## Reglas de matching
- Normalizar: minúsculas, sin tildes. Coincidencia por palabra/frase completa.
- `include` (cualquiera) AND NOT `exclude` (cualquiera). Listas en `config.yaml`.
- Fase 1 SOLO usa la lista básica (1 solicitud por ejecución). El detalle por código es Fase 2.

## Parámetro max_per_run
- `max_per_run: 0` → sin límite, se envían todas las coincidencias nuevas.
- `max_per_run: N` (N > 0) → máximo N licitaciones por ejecución.

## Presupuesto de solicitudes
≤ 2 solicitudes a la API por ejecución. Registrar en log el conteo. Límite duro del proveedor: 10.000/día.

## Errores
- Reintentos: 2 con backoff (2 s, 6 s) solo en 5xx/timeout. 4xx → fallar y loguear.
- Si falla el envío de un mensaje Telegram, las licitaciones de ese mensaje y los siguientes
  NO se marcan en DB (se reintentarán en la próxima ejecución).
- Si la API devuelve estructura inesperada: fallar con mensaje claro, no enviar nada.

## Fuera de alcance Fase 1
WhatsApp, multiusuario, pagos, IA, scraping, detalle de licitación, UI.

## Criterios de aceptación globales
1. `--dry-run` sobre fixture muestra licitaciones agrupadas en mensajes de ≤ 3.800 chars con encabezado.
2. Segunda ejecución sobre el mismo fixture no repite licitaciones.
3. Workflow ejecutable manualmente (`workflow_dispatch`) y por cron (11:00 y 23:00 UTC).
4. `max_per_run: 0` envía todas las coincidencias nuevas sin límite.
