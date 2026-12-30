# Spec — Versión Vigente (MVP + Web UI)

## Objetivo
1. **Canal Telegram**: Recibir cada 12 h (11:17 y 23:17 UTC) **todas** las licitaciones **nuevas** (estado Publicada) que coincidan con desarrollo informático, consultoría TI y soluciones web. Si no hay nuevas, no se envía nada. En la misma corrida, las **Compras Ágiles** nuevas que coinciden con `compra_agil.include`/`exclude` (abiertas, con enlace a su ficha pública), en mensajes aparte "Mapache: N Compras Ágiles nuevas". Cada aviso de Compra Ágil agrega una línea "organismo · región · $monto" (del listado; se omite lo ausente). La primera sincronización de Compra Ágil solo siembra (no envía).
2. **Canal Web Local**: Interfaz FastAPI interactiva en `127.0.0.1:8000` con dos pestañas independientes ("Licitaciones" y "Compra Ágil"), filtros en tiempo real, cálculo de cierre en horario de Chile y enlace/copiado rápido.

## Flujo Pipeline Telegram (Automático)
cron 12 h (11:17, 23:17 UTC) → `GET licitaciones.json?estado=activas&ticket=$MP_TICKET`
→ guardar el catálogo completo en `items` (ingesta central; no en dry-run)
→ filtrar por keywords sobre `Nombre` (`include` y `exclude` de raíz en `config.yaml`)
→ descartar IDs ya presentes en `sent(code)` (1 consulta; Supabase o SQLite)
→ ordenar por cierre más próximo
→ si `max_per_run > 0`, limitar; si `max_per_run = 0`, procesar todas
→ particionar en mensajes de ≤ 3.800 caracteres con encabezado "Mapache: N licitaciones nuevas (i/total)" y pie "Fuente: Dirección ChileCompra"
→ enviar por Telegram Bot API y registrar en DB solo los mensajes despachados con éxito.

Si falla cualquier paso del workflow, un último paso (`curl`, sin Python) avisa a Telegram
con el enlace a la ejecución. Un fallo solo de Compra Ágil (API) queda como advertencia.

## Avisos por usuario (F5)
Paso propio de `run.yml` tras el aviso del dueño (`python -m mapache.avisos`); no corre con
seed ni llama a la API.
- **Conectar**: en "Mi cuenta", un enlace a `t.me` con un código de un solo uso (15 min; en
  la base, solo su hash). Al tocar "Iniciar", Telegram llama a `POST /telegram/webhook`
  (clave en la cabecera; 403 sin ella) y el chat queda unido a la persona. Solo chats
  privados. Sin `TELEGRAM_BOT_USERNAME` y `TELEGRAM_WEBHOOK_SECRET` no se ofrece.
- **Qué recibe**: lo abierto que entró después de su marca `avisado_hasta` (parte al
  conectarse; nunca más de 48 h atrás) y coincide con sus intereses, con el mismo filtro que
  la web (`intereses.filtros`). Con regiones o
  comunas elegidas, lo que no las informa va al final, en una sección aparte, y es lo
  primero que se corta. De otras comunas solo se dice cuántas hay; si no hay nada más, no se
  envía mensaje.
- **Mensaje**: uno por persona y corrida, máximo 3.800 caracteres. Si no caben todas, van las
  de cierre más próximo y "y N más en Mapache". Sin novedades no se envía.
- La marca avanza aunque no haya coincidencias: cambiar los intereses no trae lo anterior.
- Si un envío falla, sigue con los demás y se reintenta en la corrida siguiente. El paso falla
  solo si no se pudo avisar a nadie. Si la persona bloqueó el bot (403), queda desconectada.
- Desconectar o eliminar la cuenta borra el chat. Sin invitación vigente no se avisa.
- No se confirma por detalle que una Compra Ágil siga abierta (gastaría API).

## Flujo Web Local (Manual)
`POST /api/search` lee la tabla `items` (Supabase con `DATABASE_URL`; si no, `state.db`).
Nunca llama a la API: buscar no gasta cuota ni necesita `MP_TICKET`.
1. **Licitaciones**: abiertas y presentes en el último listado sincronizado; filtro `include`/`exclude`; enlace a `DetailsAcquisition.aspx`.
2. **Compra Ágil**: abiertas; filtro `compra_agil.include`/`exclude`; línea "organismo · comuna, región · $monto" si está guardada (el filtro de texto también la usa, y no distingue tildes); título enlazado a la ficha pública (`buscador.mercadopublico.cl/ficha?code=<código>`), botón "Copiar código" y enlace a `compra_agil.search_url`. `fecha_cierre` y `fecha_publicacion` de la API vienen en hora de Chile (verificado contra la ficha); `cierre` se guarda en UTC.
3. **Mis intereses**: `POST /api/search` recibe `rubros`, `incluir`, `excluir`, `regiones`, `comunas` y `monto_min`. Aparece lo que coincide con algún rubro o palabra propia y no contiene una palabra excluida. Cada rubro aplica solo sus propias exclusiones. El monto filtra solo Compra Ágil, y lo que no lo trae se muestra igual. Sin cuerpo, usa el rubro principal; un rubro que ya no existe se ignora. `GET /api/opciones` entrega los rubros, y las regiones y comunas presentes. Los intereses se guardan en el navegador (`localStorage`) y cada cambio actualiza los resultados. "Limpiar todo" borra intereses, región y filtro de texto.
   **Región**: control sobre los resultados, para ambas fuentes y cualquier rubro. Filtra en el navegador (sin consultar) y se guarda en `regiones`. Con una región elegida, lo que no la informa se muestra siempre, al final, en el grupo "Sin región informada". En licitaciones se deduce en cada ingesta de la unidad compradora (inicio del código) con lo que ya tiene región, solo si la unidad compra en una única región: es la región de quien compra, no siempre la de la obra.
   **Comuna**: al elegir una región aparecen sus comunas; sin elegir ninguna se ve la región completa, y las de una región no afectan a otra. Se guarda en `comunas` (región → lista). Aparece lo que compra una comuna elegida **o la nombra en el título** (palabra completa, sin tildes ni mayúsculas). Lo que no informa comuna va siempre, al final, en "Sin comuna informada". Lo de otras comunas de esa región va después, plegado ("Otras comunas de Atacama"), sin sumar en las pestañas; se abre si el filtro de texto coincide ahí. Es la comuna de quien compra: la de entrega no viene en los datos. La regla está en `intereses.en_region` y se repite en `web.py`: cambiar ambas.
4. "Actualizado" = última sincronización del bot (hasta 12 h). Caché en memoria de 300 s.
5. Pie de página "Fuente: Dirección ChileCompra".
6. **Cierra pronto**: si faltan menos de 48 h, la tarjeta dice "Cierra en N h" (horas completas; bajo una, "en menos de 1 h"). El color de urgencia sigue en menos de 24 h. No cambia grupos ni orden.
7. **Nueva**: etiqueta en lo que entró a la base después de la última ingesta vista en la visita anterior. Una visita termina tras 30 min sin uso; en la primera no se marca nada. Se guarda en el navegador (`localStorage`), así que cada dispositivo lleva la suya. Solo mira los últimos 3 días (`DIAS_RECIENTES`).
8. **Descargar Excel**: `POST /api/excel` recibe los mismos intereses que la búsqueda y devuelve un `.xlsx` con Licitaciones y Compra Ágil en una sola hoja, por cierre. Trae lo mismo que cuentan las pestañas: sin las de otras comunas y con lo sin ubicar al final. No aplica el filtro de texto. Sale de la caché: no llama a la API. Requiere sesión si hay login. La primera fila dice la fecha de los datos y la fuente.

## Acceso a la web
- Sin `SUPABASE_URL` ni `SUPABASE_PUBLISHABLE_KEY` no hay login (uso local). Con solo una de
  las dos, la web responde 500: nunca queda abierta por error.
- Con login, `/` muestra la página de acceso y la API responde 401 si no hay sesión.
- Entran solo los correos de `invitados` (`python -m scripts.invitar`). Pedir un código con
  un correo no invitado da la misma respuesta, sin enviar nada. El envío ocurre antes de
  responder (Vercel congela la función al responder) y la respuesta tarda siempre al menos
  3 s; un fallo solo queda en el registro: ni la demora ni un error delatan a un invitado.
  La página permite reenviar el código tras 60 s.
- Cada correo puede probar 5 códigos cada 15 minutos, con o sin invitación; pedir otro
  código no reinicia la cuenta. Se cuenta en la base (`intentos_codigo`, solo el hash del
  correo), porque Vercel puede usar varios procesos.
- Gancho "Before User Created" de Supabase (`hook_solo_invitados`): quien no tiene
  invitación no queda en `auth.users`, tampoco si entra con Google; la web muestra el
  aviso de "sin invitación".
- El código por correo necesita en Supabase un SMTP propio (incluido en el plan gratuito) y
  la plantilla `supabase/plantillas/codigo.html`. Sin eso, usar solo Google.
- Retirar una invitación cierra sus sesiones (hasta 60 s por la caché). "Salir" cierra la
  sesión en el servidor.
- **Datos de cada persona** (solo con login; la persona sale de la sesión): los intereses se
  guardan en la cuenta y no en el navegador. La primera vez se conserva lo que hubiera en él.
- **Opinión**: "Me sirve" / "No me sirve" en cada resultado; repetir la quita. No oculta nada.
- **Uso** (`eventos`): entradas, búsquedas (una cada 30 min) y fichas abiertas. Nunca qué se
  buscó. Si falla el registro, la web sigue funcionando.
- **Eliminar cuenta**: borra intereses, opiniones, eventos, chat de Telegram, sesiones, invitación y el usuario
  de Supabase Auth. Para volver hace falta otra invitación.
- `MAPACHE_URL` debe ser `https://`, salvo en el propio equipo.
- **Web publicada** (`MAPACHE_URL` con `https://`): `python -m mapache.web` escucha en la red
  en el puerto `PORT`. Sin login o sin `DATABASE_URL` no arranca. En otro caso, solo escucha
  en `127.0.0.1:8000`. No se registran las direcciones visitadas (traen códigos de acceso).
- **Turnstile** (`TURNSTILE_SITE_KEY` y `TURNSTILE_SECRET_KEY`; una sola es error): se
  comprueba antes de mirar la invitación. Publicada sin Turnstile, solo se entra con Google;
  publicada con las claves de prueba de Cloudflare (`1x…`, `2x…`, `3x…`), no arranca.
- **Vercel** carga `app.py` y no `main`: sin login, `MAPACHE_URL` con `https://` o
  `DATABASE_URL`, no arranca. Con Turnstile ofrece también el código por correo. Ahí
  `DATABASE_URL` usa el pooler en modo
  transacción (puerto 6543). Corre en São Paulo (`gru1`), junto a Supabase.

## Parámetros de Configuración (`config.yaml`)
- `max_per_run`: 0 = sin límite para Telegram.
- `include` / `exclude`: listas de matching para licitaciones clásicas.
- `nombre_perfil`: nombre del perfil principal, formado por las listas raíz y `compra_agil`. Es el del aviso del dueño.
- `perfiles`: rubros sugeridos en "Mis intereses", además del principal (`nombre`, `include`, `exclude` y `compra_agil.include`/`exclude` opcionales; si faltan, usan las mismas listas). Nombre vacío o repetido, o `include` vacío: `ConfigError`.
- `compra_agil`:
  - `search_url`: URL al buscador oficial de Compra Ágil, sin fechas: por defecto muestra
    las publicadas del último mes.
  - `max_pages`: sin uso desde que la web lee la base.
  - `include` / `exclude`: listas de matching para cotizaciones Compra Ágil.

## Presupuesto de Solicitudes y Reintentos
- Listado de licitaciones: 1 solicitud por ejecución (+ reintentos). Límite del proveedor: 10.000/día.
- Web: 0 solicitudes (lee la base).
- La marca de agua de Compra Ágil avanza solo tras avisar el lote; si Telegram falla, la
  corrida siguiente lo relee y `sent` evita repetidos.
- Detalle de Compra Ágil (bot): antes de avisar se confirma que cada candidata siga abierta;
  máximo 20 consultas por corrida, 1 s antes de cada una. Si una falla, no se consulta más
  y las no verificadas se avisan igual. Con seed no se consulta.
- Ingesta Compra Ágil (bot): incremental desde la marca de agua (~63 páginas cada 12 h;
  primera carga 48 h, ~130 páginas), tope 200 páginas.
- Relectura (bot, `releer_abiertas`): al final de cada corrida relee las abiertas publicadas
  hace más de 24 h y actualiza su cierre, para no dar por cerradas las de segundo llamado.
  15–70 páginas (~6 s cada una), tope 100. No corre en la primera carga ni mueve la marca de
  agua. Avisa solo las que nunca se avisaron, sin consultar el detalle. Si falla, queda en el
  log y la corrida sigue. Una compra puede verse cerrada hasta 12 h tras pasar a segundo llamado.
- Regiones y comunas (bot, `consultar_regiones`): al final de cada corrida consulta el
  detalle v1 (`Comprador.RegionUnidad` y `ComunaUnidad`) de una licitación abierta por unidad
  compradora sin región o sin comuna consultada (primero las regiones que eligieron los
  usuarios, luego las sin región), y lo reutiliza para
  toda la unidad; la comuna, también en Compra Ágil. Tope 100, 4 s antes de cada una, sin
  reintentos. Salta los fallos sueltos; se detiene con un 429 o 3 fallos seguidos. No corre con
  seed ni dry-run. Los nombres de región se llevan a la escritura de Compra Ágil
  (`client.REGIONES`). `items.comuna` nula = sin consultar; vacía = no la informa.
- Reintentos: 2 con backoff (2 s, 6 s) solo ante 5xx o timeout. 4xx falla de inmediato.
- HTTP 429 v1: error explícito, sin reintento. v2 (límite de ráfaga medido): espera 60 s y
  reintenta 2 veces; si persiste, error explícito. Nunca se rota ticket ni IP.
- Compra Ágil: pausa de 1 s entre páginas (con 0,3 s la API responde 429).
- Seguridad: `MP_TICKET` enviado en query param en v1 y en header `ticket` en v2; jamás impreso ni logueado.
