-- Comuna de quien compra (detalle v1). Nula = sin consultar; vacía = no la informa.
-- Aplicar ANTES de desplegar el código que la lee y escribe.

alter table public.items add column if not exists comuna text;
