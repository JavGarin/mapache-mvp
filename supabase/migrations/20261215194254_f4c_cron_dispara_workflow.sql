-- F4c: corridas puntuales. El cron de GitHub parte 0,5 a 11 h tarde y se salta
-- horarios (revisado el 2026-12-15); pg_cron dispara run.yml por workflow_dispatch.
-- Horario en UTC (pg_cron de Supabase usa GMT), igual que el cron de run.yml.
--
-- Antes de aplicar, guardar en Vault un token fine-grained de GitHub, solo para el
-- repositorio mapache-mvp y con permiso "Actions: Read and write":
--   select vault.create_secret('<token>', 'github_dispatch_token');
-- El token nunca va en este archivo: el comando lo lee de Vault en cada corrida.
-- cron.job_run_details guarda el comando (sin el token); net._http_response guarda
-- solo la respuesta de GitHub (204 = disparado).

create extension if not exists pg_cron;
create extension if not exists pg_net with schema extensions;

-- cron.schedule con el mismo nombre reemplaza el trabajo: reaplicar no lo duplica.
select cron.schedule(
    'mapache-run',
    '17 11,23 * * *',
    $cmd$
    select net.http_post(
        url := 'https://api.github.com/repos/JavGarin/mapache-mvp/actions/workflows/run.yml/dispatches',
        headers := jsonb_build_object(
            'Accept', 'application/vnd.github+json',
            'X-GitHub-Api-Version', '2022-11-28',
            'User-Agent', 'mapache-cron',
            'Authorization', 'Bearer ' || (
                select decrypted_secret
                from vault.decrypted_secrets
                where name = 'github_dispatch_token'
            )
        ),
        body := '{"ref": "main"}'::jsonb,
        timeout_milliseconds := 10000
    );
    $cmd$
);
