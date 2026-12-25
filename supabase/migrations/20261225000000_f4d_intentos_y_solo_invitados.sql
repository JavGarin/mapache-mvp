-- F4d: código por correo en Vercel.
-- Aplicar con autorización ANTES de fusionar y renombrar el archivo a la versión que
-- registre Supabase (list_migrations). Después, activar el gancho en Supabase →
-- Authentication → Hooks → "Before User Created" → Postgres → hook_solo_invitados.

-- 1. Códigos probados por correo (5 cada 15 min). En la base y no en memoria: Vercel
--    puede atender con varios procesos. Del correo solo se guarda su hash.
create table if not exists public.intentos_codigo (
    id           bigint generated always as identity primary key,
    correo_hash  text not null,
    probado_at   timestamptz not null
);

create index if not exists intentos_codigo_correo_idx
    on public.intentos_codigo (correo_hash, probado_at);

-- RLS activo y sin políticas: la API pública no puede leer ni escribir.
alter table public.intentos_codigo enable row level security;

-- 2. Gancho "Before User Created": quien entra con Google sin invitación ya no queda
--    en auth.users. Security definer (dueño postgres) para leer invitados sin abrir
--    políticas de RLS. La web reconoce el rechazo por la marca 'sin_invitacion:'.
create or replace function public.hook_solo_invitados(event jsonb)
returns jsonb
language plpgsql
security definer
set search_path = ''
as $$
begin
    if exists (
        select 1 from public.invitados
        where correo = lower(trim(event -> 'user' ->> 'email'))
    ) then
        return '{}'::jsonb;
    end if;
    return jsonb_build_object(
        'error', jsonb_build_object(
            'http_code', 403,
            'message', 'sin_invitacion: ese correo no tiene invitación a Mapache.'
        )
    );
end;
$$;

grant execute on function public.hook_solo_invitados(jsonb) to supabase_auth_admin;
revoke execute on function public.hook_solo_invitados(jsonb)
    from authenticated, anon, public;
