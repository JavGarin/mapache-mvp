# Piloto Mapache: requisitos y diseño (fase 1)

Estado: **aprobado el 2026-12-12**. El comportamiento ya implementado está en
`spec.md`; aquí solo va lo que falta construir.

## Objetivo
10 personas que participan en Mercado Público usan Mapache en su trabajo durante 4 semanas.
Pregunta a responder: ¿encuentran oportunidades útiles con menos esfuerzo que hoy?

## Alcance
**Incluye**: login, intereses por usuario, resultados de ambas fuentes, opinión por
resultado, aviso por Telegram, medición de uso, web pública con HTTPS.
**No incluye**: pagos, ticket por usuario, equipos con varios usuarios por empresa, app
móvil nativa, postular desde Mapache, histórico de licitaciones.

## Requisitos funcionales
- **R1 Acceso**: "Continuar con Google" o correo con código de un solo uso. Sin contraseñas.
  Solo correos invitados. Sesión persistente y botón para salir.
- **R2 Mis intereses**: nombre de la empresa (opcional), rubros sugeridos, palabras a
  incluir y excluir, con conteo inmediato de coincidencias. Región y monto mínimo solo para
  Compra Ágil: el listado de licitaciones no trae esos datos.
- **R3 Resultados**: solo lo abierto que coincide con los intereses, por cierre más próximo,
  con enlace a la ficha.
- **R4 Opinión**: "Me sirve" / "No me sirve" en cada resultado.
- **R5 Avisos**: Telegram con lo nuevo tras cada corrida (no correo; decisión del usuario,
  2026-12-28); se puede desactivar. Sin nuevas, no se envía. El Telegram actual sigue igual para el perfil principal.
- **R6 Mis datos**: aviso de privacidad antes de entrar, y eliminar la cuenta con sus datos.

## Requisitos no funcionales
- **Accesibilidad**: WCAG 2.2 AA. Uso completo con teclado, foco visible, etiquetas en los
  campos, contraste 4,5:1, errores en texto y diseño desde 360 px.
- **Rendimiento**: resultados en menos de 2 s; una ingesta por fuente para todos. Las
  llamadas a la API no crecen con los usuarios.
- **Seguridad**: ver Diseño. **Fuente**: toda salida cita "Fuente: Dirección ChileCompra".

## Diseño
- **Login**: Supabase Auth (Google con PKCE y código por correo) solo confirma la identidad;
  sus tokens se descartan. La sesión es de Mapache: 30 días, cookie `HttpOnly`, `Secure`
  (con HTTPS), `SameSite=Lax`, y en la base solo el hash. Sin dependencias nuevas.
- **Bots**: Cloudflare Turnstile en el formulario de correo, antes de publicar (fase 4).
  Mientras tanto, solo se envían códigos a correos invitados.
- **Autorización**: el servidor toma el usuario de la sesión, nunca de un parámetro. RLS
  activo y sin políticas, como el resto: el navegador no accede a las tablas. El servidor
  filtra siempre por usuario y hay tests de que nadie lee datos ajenos.
- **Correo**: requiere SMTP propio. El de Supabase solo envía a miembros del proyecto y, en
  el plan gratuito, no deja editar las plantillas: llega un enlace, no el código. Hasta
  tenerlo (fase 4), solo se puede entrar con Google.

Tablas nuevas (la migración se escribe en la fase 3 y se aplica con autorización):

| Tabla | Contenido |
|---|---|
| `invitados` | correo, fecha de invitación |
| `sesiones` | hash del token, usuario, correo, creación y vencimiento |
| `intereses` | usuario, empresa, filtros (JSON de "Mis intereses"), creación y cambio. |
| `avisos_telegram` | usuario, correo, chat, hash del código para conectar y marca "avisado hasta" (F5; reemplaza a `notifications`) |
| `opiniones` | usuario, fuente, código, sirve sí/no, fecha |
| `eventos` | usuario, tipo (entrada, búsqueda cada 30 min como máximo, abrir ficha), fuente, código, fecha |

## Qué se mide (metas propuestas)
| Pregunta | Medida | Meta |
|---|---|---|
| ¿Logran empezar? | Invitados que guardan intereses el primer día | 8 de 10 |
| ¿Vuelven? | Usuarios activos en la semana 4 | 6 de 10 |
| ¿Es relevante? | Opiniones "Me sirve" sobre el total | ≥ 60 % |
| ¿Produce trabajo? | Usuarios que postularon a algo hallado en Mapache (entrevista) | 3 de 10 |
| ¿Es confiable? | Corridas programadas completadas con menos de 2 h de atraso | ≥ 95 % |

Entrevista de 15 min al inicio, en la semana 2 y al final. Con 10 personas, los números
orientan; las entrevistas explican el porqué.

## Fases
Cada fase termina con `verify.sh` en verde y la aprobación del usuario.

| Fase | Entrega | Depende del usuario |
|---|---|---|
| 1 Requisitos | Este documento | Aprobado |
| 2 Mis intereses | R2 y R3 en la web local, guardado en el navegador | Probarla |
| 3 Cuentas | R1, R4, R6, eventos, migración | Credenciales de Google, Turnstile y SMTP; autorizar la migración |
| 4 Publicación | Web en internet, corridas puntuales | Hosting, dominio, plan de Supabase |
| 5 Avisos | R5 | Aprobar el plan y revisar el texto del mensaje |
| 6 Piloto | 2 usuarios la primera semana, luego 10 | Invitar a las personas |

## Riesgos
- **Corridas tarde**: el cron de GitHub ha partido hasta horas después. Resolver en fase 4.
- **Supabase gratuito**: puede pausar proyectos con poca actividad. Decidir en fase 4.
- **Cambios de la API**: servicio voluntario, puede cambiar o terminar sin derechos
  adquiridos. La ingesta está aislada en `client.py` y `compra_agil.py`.
- **Relevancia**: el filtro mira solo el nombre. Las opiniones (R4) dirán si alcanza.
