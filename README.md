# Mapache

Bot automatizado que consulta la API de Mercado Público (ChileCompra), filtra licitaciones de desarrollo de software y tecnología, y Compras Ágiles de desarrollo de software y tecnología, y notifica las nuevas vía Telegram.

## Configuración de Secretos

En el repositorio de GitHub, ir a **Settings** → **Secrets and variables** → **Actions** → **New repository secret** y definir:

- `MP_TICKET`: Ticket de acceso de la API de Mercado Público.
- `TELEGRAM_TOKEN`: Token HTTP del bot generado por @BotFather.
- `TELEGRAM_CHAT_ID`: Identificador numérico del chat o canal receptor (ej. `-1001234567890`).
- `DATABASE_URL` (obligatorio en Actions): cadena de conexión de Supabase, **pooler en
  modo sesión** (Supabase → Connect → Direct → Session pooler, puerto 5432). El
  workflow falla si falta. En local, sin ella se usa SQLite (`state.db`).

Al activar `DATABASE_URL` por primera vez, ejecuta el seed (abajo) para no reenviar
las licitaciones ya notificadas.

## Ejecutar el Seed Inicial

Antes de dejar activo el cron, se debe marcar en la base de datos el lote inicial de licitaciones ya activas para evitar enviar notificaciones masivas de procesos antiguos:

1. Ir a la pestaña **Actions** en GitHub.
2. Seleccionar el workflow **Mapache Run**.
3. Hacer clic en **Run workflow**.
4. Activar la opción **seed** (`true`).
5. Ejecutar el workflow.

Esto almacena las licitaciones activas coincidentes en la base de datos (Supabase) sin enviar mensajes a Telegram.

## Ejecución Programada y Logs

- El workflow corre automáticamente cada 12 horas, 11:00 y 23:00 UTC (`0 11,23 * * *`).
- El estado (avisos enviados) y el catálogo completo de licitaciones viven en Supabase.
- Para inspeccionar el resultado, ir a la pestaña **Actions**, abrir la ejecución deseada y desplegar el paso **Ejecutar bot**. En los logs se detallan licitaciones obtenidas, coincidencias y total de mensajes enviados.

## Fuente de datos

Datos obtenidos de la API de Mercado Público. Fuente: Dirección ChileCompra.
Uso sujeto a los [términos de la API](https://www.chilecompra.gob.cl/api/).
