# Guardrails — no negociables

## Seguridad
- Nunca escribir tickets/tokens en código, tests, logs ni commits. Solo env/GitHub Secrets.
- El ticket de ejemplo que aparece en la documentación pública NO se usa.
- Loguear sin datos personales; nunca imprimir la URL completa con `ticket=`.

## Uso responsable de la API (términos de ChileCompra)
- Solo la API oficial `api.mercadopublico.cl`. **Prohibido scraping** de mercadopublico.cl.
- Máx. 2 solicitudes por ejecución; sin bucles de polling; sin reintentos agresivos.
- No intentar eludir límites ni rotar IP/tickets. 1 ticket = 1 persona.
- Si se publican datos sin modificar, citar "Fuente: Dirección ChileCompra".

## Código
- Python 3.12, tipado, funciones pequeñas, sin dependencias nuevas sin anotarlo en progress.md.
- Tests deterministas: sin red, sin reloj real (inyectar `now`), sin orden implícito.
- No refactorizar fuera de la tarea actual. No tocar `.agents/` salvo plan.md y progress.md.

## Cuándo detenerse y preguntar
Campo de API distinto al esperado · URL de ficha no verificada · cambio de stack · algo que requiera credenciales reales.
