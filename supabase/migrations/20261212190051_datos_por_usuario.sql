-- F3b: intereses, opiniones y registro de uso de cada persona.
-- Aplicar ANTES de desplegar la web con login. Solo crea tablas nuevas.
-- Al borrar el usuario de auth.users se borra todo lo suyo.

create table if not exists public.intereses (
    usuario_id      uuid primary key references auth.users (id) on delete cascade,
    empresa         text not null default '',
    filtros         text not null,  -- JSON: rubros, palabras, regiones y monto
    creado_at       timestamptz not null,
    actualizado_at  timestamptz not null
);

create table if not exists public.opiniones (
    usuario_id  uuid not null references auth.users (id) on delete cascade,
    fuente      text not null check (fuente in ('licitacion', 'compra_agil')),
    codigo      text not null,
    sirve       boolean not null,
    creada_at   timestamptz not null,
    primary key (usuario_id, fuente, codigo)
);

-- Nunca se guarda qué se buscó, solo que se buscó.
create table if not exists public.eventos (
    id          bigint generated always as identity primary key,
    usuario_id  uuid not null references auth.users (id) on delete cascade,
    tipo        text not null check (tipo in ('entrada', 'busqueda', 'ficha')),
    fuente      text check (fuente in ('licitacion', 'compra_agil')),
    codigo      text,
    creado_at   timestamptz not null
);

create index if not exists eventos_usuario_idx
    on public.eventos (usuario_id, creado_at);

-- RLS activo y sin políticas: la API pública no puede leer ni escribir.
alter table public.intereses enable row level security;
alter table public.opiniones enable row level security;
alter table public.eventos enable row level security;
