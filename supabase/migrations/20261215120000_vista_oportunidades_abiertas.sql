-- Vista de solo lectura con las oportunidades no cerradas, para consultas de Claude.
-- Esquema `lectura`: la API pública de Supabase no lo expone. La vista la posee
-- postgres, así que lee public.items aunque tenga RLS; claude_lector solo ve la vista
-- (sin acceso a items ni a datos de usuarios). Cierre nulo = desconocido: queda fuera.
-- El rol nace sin login: la contraseña se pone a mano en el SQL Editor, nunca aquí.

create schema if not exists lectura;
revoke all on schema lectura from public, anon, authenticated;

create or replace view lectura.oportunidades_abiertas as
select source, code, nombre, organismo, region, monto_clp, cierre, url
from public.items
where cierre > now();

revoke all on lectura.oportunidades_abiertas from public, anon, authenticated;

do $$
begin
    if not exists (select 1 from pg_roles where rolname = 'claude_lector') then
        create role claude_lector nologin;
    end if;
end
$$;

alter role claude_lector set default_transaction_read_only = on;
alter role claude_lector set statement_timeout = '5s';
grant usage on schema lectura to claude_lector;
grant select on lectura.oportunidades_abiertas to claude_lector;
