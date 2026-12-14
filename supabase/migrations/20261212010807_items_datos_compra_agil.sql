-- Organismo, región y monto de las Compras Ágiles (vienen en el listado v2).
-- Nulos en licitaciones y en las filas guardadas antes de esta migración.
-- Aplicar ANTES de desplegar el código que escribe estas columnas.

alter table public.items add column if not exists organismo text;
alter table public.items add column if not exists region text;
alter table public.items add column if not exists monto_clp bigint;
