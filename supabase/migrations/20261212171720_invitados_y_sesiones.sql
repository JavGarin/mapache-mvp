-- F3: acceso a la web solo con invitación. Supabase Auth confirma la identidad;
-- la sesión la lleva Mapache y aquí solo se guarda el hash de su token.
-- Aplicar ANTES de activar el login (SUPABASE_URL); sin login no se usan.

create table if not exists public.invitados (
    correo       text primary key check (correo = lower(correo)),
    invitado_at  timestamptz not null
);

create table if not exists public.sesiones (
    token_hash  text primary key,
    usuario_id  uuid not null references auth.users (id) on delete cascade,
    correo      text not null,
    creada_at   timestamptz not null,
    expira_at   timestamptz not null
);

create index if not exists sesiones_usuario_idx on public.sesiones (usuario_id);

-- RLS activo y sin políticas: la API pública no puede leer ni escribir.
alter table public.invitados enable row level security;
alter table public.sesiones enable row level security;
