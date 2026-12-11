-- A2: ingesta central de Mapache (equivalente PostgreSQL de store._SQLITE_DDL).
-- Acceso solo desde el backend (conexión directa / pooler). RLS activo y sin
-- políticas: la API pública de Supabase (anon/authenticated) no puede leer ni
-- escribir estas tablas.

create table if not exists public.sent (
    code     text primary key,
    sent_at  timestamptz not null
);

create table if not exists public.items (
    source         text not null check (source in ('licitacion', 'compra_agil')),
    code           text not null,
    nombre         text not null,
    cierre         timestamptz,
    url            text,
    first_seen_at  timestamptz not null,
    last_seen_at   timestamptz not null,
    primary key (source, code)
);

create index if not exists items_cierre_idx on public.items (cierre);

create table if not exists public.sync_state (
    source      text primary key,
    watermark   text,
    updated_at  timestamptz not null
);

alter table public.sent enable row level security;
alter table public.items enable row level security;
alter table public.sync_state enable row level security;
