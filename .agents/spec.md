# Spec — Fase 1 (MVP)

## Objetivo
Recibir en Telegram, cada 3 h, hasta **3** licitaciones **nuevas** (estado Publicada) que coincidan con
desarrollo informático, consultoría TI y soluciones web.

## Flujo
cron 3h → `GET licitaciones.json?estado=activas&ticket=$MP_TICKET` → filtrar por keywords sobre `Nombre`
→ descartar IDs ya presentes en `sent(code)` → ordenar (cierre más próximo primero) → top 3
→ enviar → guardar IDs enviados.

## Mensaje (por licitación, texto plano)
```
{Nombre}
{URL}
```
URL: `https://www.mercadopublico.cl/Procurement/Modules/RFB/DetailsAcquisition.aspx?idlicitacion={CodigoExterno}`
(⚠ verificar abriendo una licitación real en la tarea T2).

## Reglas de matching
- Normalizar: minúsculas, sin tildes. Coincidencia por palabra/frase completa.
- `include` (cualquiera) AND NOT `exclude` (cualquiera). Listas en `config.yaml`.
- Fase 1 SOLO usa la lista básica (1 solicitud por ejecución). El detalle por código es Fase 2.

## Presupuesto de solicitudes
≤ 2 solicitudes a la API por ejecución. Registrar en log el conteo. Límite duro del proveedor: 10.000/día.

## Errores
- Reintentos: 2 con backoff (2 s, 6 s) solo en 5xx/timeout. 4xx → fallar y loguear.
- Si Telegram falla, NO guardar IDs (se reintenta en la siguiente ejecución).
- Si la API devuelve estructura inesperada: fallar con mensaje claro, no enviar nada.

## Fuera de alcance Fase 1
WhatsApp, multiusuario, pagos, IA, scraping, detalle de licitación, UI.

## Criterios de aceptación globales
1. `--dry-run` sobre fixture muestra ≤3 mensajes correctos.
2. Segunda ejecución sobre el mismo fixture no repite licitaciones.
3. Workflow ejecutable manualmente (`workflow_dispatch`) y por cron.
