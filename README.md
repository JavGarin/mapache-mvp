# Mapache

Bot automatizado que consulta la API de Mercado Público (ChileCompra), filtra licitaciones de desarrollo de software y tecnología, y Compras Ágiles de desarrollo de software y tecnología, y notifica las nuevas vía Telegram.

Incluye además una web local para consultar las licitaciones y Compras Ágiles abiertas.

## Uso local

Requiere Python 3.12 o superior.

```bash
pip install -e ".[dev]"
cp .env.example .env               # completar los valores; nunca versionar .env
python -m mapache --dry-run        # muestra los avisos en consola, sin enviar
python -m mapache.web              # web en http://127.0.0.1:8000
bash .agents/harness/verify.sh     # lint, formato y tests
```

La web lee la base de datos y no llama a la API: los datos tienen hasta 12 horas.
Cada persona elige sus rubros y palabras en "Mis intereses"; con login se guardan en su
cuenta y, en uso local, en su navegador.
Los rubros sugeridos y las palabras del aviso de Telegram se editan en `config.yaml`.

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

- El workflow corre automáticamente cada 12 horas, 11:17 y 23:17 UTC. Lo dispara
  pg_cron de Supabase (`mapache-run`); el workflow ya no tiene `schedule` propio.
- Si una corrida no aparece en **Actions**, revisar en Supabase `cron.job_run_details` y
  `net._http_response` (204 = disparado; 401 = token de Vault vencido o inválido).
- El estado (avisos enviados) y el catálogo completo de licitaciones viven en Supabase.
- Para inspeccionar el resultado, ir a la pestaña **Actions**, abrir la ejecución deseada y desplegar el paso **Ejecutar bot**. En los logs se detallan licitaciones obtenidas, coincidencias y total de mensajes enviados.

## Si una ejecución falla

El bot envía a Telegram un aviso con el enlace a la ejecución fallida. Pasos habituales:

1. Abrir el enlace y revisar el paso en rojo.
2. Corregir la causa (secreto ausente o vencido, API caída, base de datos inaccesible).
3. Usar **Re-run jobs**. Los avisos ya enviados no se repiten.

Si el problema es el propio Telegram (token o chat inválido), el aviso no llega: revisar
la pestaña **Actions**. Un fallo solo de Compra Ágil no detiene la ejecución ni genera
este aviso; queda como advertencia en el log y se reintenta en la siguiente corrida.

## Fuente de datos

Datos obtenidos de la API de Mercado Público. Fuente: Dirección ChileCompra.
Uso sujeto a los [términos de la API](https://www.chilecompra.gob.cl/api/).
