-- F5: avisos por Telegram para cada persona.
-- Aplicar ANTES de fusionar: la web y el bot usan esta tabla. Solo crea una tabla.
-- Al borrar el usuario de auth.users se borra su chat.

create table if not exists public.avisos_telegram (
    usuario_id       uuid primary key references auth.users (id) on delete cascade,
    correo           text not null,  -- sin invitación vigente no se avisa
    codigo_hash      text unique,    -- código de un solo uso para conectar el chat
    codigo_vence_at  timestamptz,
    chat_id          text,           -- nulo hasta conectar
    avisado_hasta    timestamptz     -- lo ingresado antes ya se avisó
);

-- RLS activo y sin políticas: la API pública no puede leer ni escribir.
alter table public.avisos_telegram enable row level security;
