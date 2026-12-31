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

## Beta: decisiones del usuario (2026-12-26; mandan sobre `piloto.md`)
- Objetivo: lanzar la beta gratis y simple, sin sobreingeniería. La app ya funciona.
- Entrada solo con Google e invitación. Sin Cloudflare Turnstile, dominio propio ni SMTP
  por ahora: sin las claves de Turnstile, la web publicada ya ofrece solo Google.
- Planes pagados y escala, recién con los primeros ingresos (Vercel, antes de cobrar).
- El bot de Telegram será una función extra de Mapache, sobre la misma ingesta.
- (2026-12-27) El nombre sigue siendo Mapache en la beta. "Mapachi" se descartó: ya lo usan
  otros. El definitivo se elige antes de cobrar, buscando la marca en INAPI.
- (2026-12-27) F5 va después del lanzamiento. Primeras 2 invitaciones: 2026-12-28.
- (2026-12-28) El usuario conversa seguido con los invitados para recoger mejoras y errores;
  sin cuestionario ni fecha fija por ahora: él avisará el día final de la beta.
- (2026-12-28) Los avisos por usuario (F5) van solo por Telegram; se descarta el correo.

## Beta en observación (decisión del usuario, 2026-12-31; manda sobre lo pendiente)
- El producto queda como está: "Descargar Excel" (#35) es la última función de esta etapa.
  La beta sigue abierta y las corridas siguen a las 08:17 y 20:17.
- No se construye el correo diario. Los avisos van solo por Telegram.
- El usuario usa la app y anota observaciones, las suyas y las que le cuenten.
- Al invitado que casi no ha entrado se le dan unos días más; si sigue igual, el usuario lo
  cambia por alguien con interés.
- No se empieza nada de "Pendiente" ni del backlog sin que el usuario lo pida. Se retoma
  con sus observaciones.

## Enfoque del producto (decisión del usuario, 2026-12-30)
- Público: **primera venta**. Independientes y microempresas que nunca le han vendido al
  Estado, o lo hacen rara vez. ChileCompra contó 55.470 inscritas sin actividad.
- Idea: "Mapache te ayuda a hacer tu primera venta al Estado, cerca de ti". Simple, cercano
  y honesto con lo que no sabe.
- Hay más de 12 servicios parecidos en Chile. Ser gratis, avisar y filtrar por comuna ya no
  diferencia. No se compite en IA ni en historial de precios.
- Mapache crece por partes: cada mejora debe ayudar a la primera venta.
- Se diferencia por ser lo más fácil de entender, leer y usar. Sirve a personas naturales,
  pymes y empresas grandes, pero se parte por la primera venta. La IA, mucho después.
- No se harán entrevistas a pymes: se usa la experiencia propia del usuario con su empresa
  (decisión del usuario, 2026-12-30).
- Etapas: (1) que sirva: 5 a 10 invitados que vuelvan cada semana; (2) que paguen, con venta
  directa; (3) publicidad, solo con clientes que renuevan. Precio y metas: nota del usuario.

## Pendiente
- [ ] **Limpieza automática de compras cerradas** (aprobado por el usuario, 2026-12-31; primera
  tarea técnica al retomar, no antes; sirve a F6): al final de una corrida diaria, borrar de
  `items` lo que cerró hace más de 30 días. No toca lo abierto, lo sin fecha de cierre,
  `sent`, intereses ni opiniones.
  - Antes: guardar región y comuna por unidad en una tabla aparte. Hoy se heredan también de
    compras cerradas (`store.py`); borrarlas sin eso obliga a consultarlas de nuevo.
  - Primero un ensayo que solo cuente filas. Migración y primer borrado, con aprobación del
    usuario. Por decidir: copia del historial antes de borrar.
  - Medido el 2026-12-31: 45 MB (16 MB el 2026-12-15), ~1,8 MB al día; 250 MB hacia fines de
    abril. Con la limpieza, cerca de 100 MB (estimado).
- [ ] **D2**: probar con un lector de pantalla real.
- [x] **F4c Corridas puntuales**: pg_cron de Supabase dispara `run.yml` por
  `workflow_dispatch` a las 11:17 y 23:17 UTC (el cron de GitHub se atrasa hasta 11 h).
  Migración `20261215194254` aplicada; token en Vault, vence el 2027-12-15. Verificado del
  15 al 25 dic: 20 de 20 disparos a la hora y exitosos; `schedule` quitado de `run.yml`.
- [ ] **F4d Código por correo** (pospuesto, no bloquea la beta): código en `main` (#21) y
  migración `20261225155011` aplicada. Si se retoma: claves reales de Turnstile en Vercel
  y SMTP propio en Supabase. Opcional ya: activar el gancho `hook_solo_invitados`, para
  que quien entra con Google sin invitación no quede en `auth.users`.
- [ ] **Presupuesto de Supabase** (`guardrails.md`): medir egress y arranques en frío de
  Vercel en el piloto. Egress del 4 al 31 de diciembre: 0,017 GB de 5 GB, sumando los 4
  proyectos de la organización.
- [x] **Compra Ágil en segundo llamado** (aprobado por el usuario, 2026-12-28; sirve a F6):
  cada corrida relee las abiertas de hace más de 24 h (`releer_abiertas`). Decisiones:
  Telegram no repite lo ya avisado y la web no lleva etiqueta "Segundo llamado" por ahora.
- [x] **Detalles vistos en la prueba del 2026-12-27** (#24): el enlace al buscador oficial
  tenía fechas fijas y el filtro de texto distinguía tildes.
- [x] **Rubros de los 2 primeros invitados** (pedido del usuario, 2026-12-27; sirve a F6):
  "Construcción y obras" y "Alimentación y eventos" ajustados con títulos reales.
- [x] **Filtro por región en todo rubro** (aprobado por el usuario, 2026-12-27; sirve a F6): sin
  llamadas nuevas a la API. ~69 % de las licitaciones abiertas queda con región.
- [x] **Completar regiones** (aprobado por el usuario, 2026-12-29; sirve a F5 y F6): detalle
  v1, ≤ 100 por corrida, y lo sin región siempre visible al final. Activo desde el
  2026-12-29. Sin hash index ni colas: la búsqueda tarda 30 ms y el filtro corre en memoria.
- [x] **Regiones: límite de la v1** (sirve a F5 y F6): en la primera corrida la API dio
  HTTP 429 en la consulta 15 de 100. Con 4 s de pausa, la del 2026-12-30 a las 20:17 hizo
  las 100 sin 429. Sin región: 859 de 3.402 abiertas (25 %); antes, 31 %. La del
  2026-12-31 a las 08:17 tampoco dio 429: 87 de 100 respondidas y 13 con HTTP 500.
- [x] **Tema claro y logo nuevo** (pedido del usuario, 2026-12-28; sirve a F6): botón para
  elegir tema en la web y en el acceso. El logo pixel en blanco y negro es del usuario.
- [x] **Revisión UX/UI y crédito de Atacama Dev en el pie** (pedido del usuario, 2026-12-28;
  sirve a F6). Por decidir con lo que digan los invitados: mostrar "Más adelante" por
  partes (Construcción pasa de 600 tarjetas) y enlaces más visibles en tema claro.
- [x] **F5 Avisos por usuario** (aprobado por el usuario, 2026-12-29): un mensaje por
  persona y corrida, marca "avisado hasta" por usuario. Migración `20261229205748` aplicada
  y bot conectado a la web. Probado con el usuario en Telegram real y en la corrida de las
  20:17: 1 conectada, 1 aviso enviado, 0 fallidos.
- [ ] **Filtro por comuna** (pedido de un invitado, aprobado por el usuario, 2026-12-30; sirve
  a F6): quien reparte necesita menos que la región. Usa la comuna de quien compra; la de
  entrega no viene en los datos. Migración `20261230161901` aplicada y PR #32 fusionado.
  Primera corrida bien: 95 de 100 consultas, 87 con comuna; 414 Compras Ágiles la heredaron.
  Faltan 1.104 unidades, unos 6 días. Van primero las regiones que eligieron los usuarios,
  pero hoy nadie eligió una: Atacama tiene comuna en 2 de 62 licitaciones abiertas.
  Decisión del usuario (2026-12-30): otras
  comunas de la región no se ocultan, van plegadas al final.
- [x] **"Cierra pronto" y "Nueva"** (#33, aprobado por el usuario, 2026-12-30; sirve a F6): la
  tarjeta dice cuántas horas quedan si faltan menos de 48, y marca lo que entró desde la
  última visita. Sin llamadas nuevas a la API ni escrituras en Supabase.
- [x] **Botón "Descargar Excel"** (#35, pedido del usuario, 2026-12-30; sirve a F6). Se baja
  desde la web.
- [ ] **Corridas de Compra Ágil de día** (medido el 2026-12-30, por aprobar): sumar 12:17 y
  16:17 de lunes a viernes, solo publicaciones nuevas y avisos. Casi todo se publica entre
  las 08:00 y las 20:00; con el aviso de las 20:17 quedan unas 19 h para cotizar.
- [ ] **F6 Piloto**: 2 usuarios la primera semana, luego 10; 4 semanas. La app de Google
  está en prueba: cada invitado se agrega también como usuario de prueba en Google Cloud.
  Antes de llegar a 10, pasarla a producción.
Por fases: no empezar una fase F sin aprobar la anterior.

## Backlog
- Consultas `q` en API v2.
- Ideas del 2026-12-30, sin aprobar, en este orden: guía corta de primera venta; botón
  "Enviar por WhatsApp" (enlace `wa.me`, gratis).
- Antes de cobrar: Vercel Pro y Supabase Pro (respaldos), nombre en INAPI y dominio, app de
  Google en producción, términos y privacidad (Ley 21.719, vigente desde el 2026-12-01) y
  confirmar con ChileCompra el uso comercial de la API.
- Por investigar: sacar la comuna de entrega de la dirección en el detalle v2 (`entrega`).
  Cuesta una consulta por compra.
- Detalle masivo de cotizaciones.
- E2 (avisos por perfil): va en F5.
