-- 04/12: el seguimiento automático lo dispara Supabase cada 10 minutos (pg_cron + pg_net). GitHub Actions lo corría
-- "cada hora" unas dos veces al día y ningún seguimiento llegó a salir. El workflow de GitHub queda como respaldo.
-- La clave vive solo en la bóveda (vault) de Supabase: no está en el código, en Render ni en GitHub.
create extension if not exists pg_net;

do $$
begin
  if not exists (select 1 from vault.secrets where name = 'followups_cron_token') then
    perform vault.create_secret(encode(extensions.gen_random_bytes(32), 'hex'), 'followups_cron_token',
                                'Clave con la que pg_cron llama a /tareas/seguimientos del bot');
  end if;
end $$;

-- El bot valida la clave con esta función (solo la clave de servicio puede usarla).
create or replace function public.followups_cron_token_valid(p_token text)
returns boolean language sql security definer set search_path = '' as $$
  select exists (select 1 from vault.decrypted_secrets
                 where name = 'followups_cron_token' and decrypted_secret = p_token and length(p_token) >= 32);
$$;
revoke all on function public.followups_cron_token_valid(text) from public, anon, authenticated;
grant execute on function public.followups_cron_token_valid(text) to service_role;

create or replace function public.followups_cron_call()
returns bigint language sql security definer set search_path = '' as $$
  select net.http_post(
    url := 'https://arenz-ai-whatsapp-prod.onrender.com/tareas/seguimientos',
    headers := jsonb_build_object('Content-Type', 'application/json',
                                  'X-Cron-Token', (select decrypted_secret from vault.decrypted_secrets where name = 'followups_cron_token')),
    body := '{}'::jsonb, timeout_milliseconds := 60000);
$$;
revoke all on function public.followups_cron_call() from public, anon, authenticated;

select cron.schedule('bot-seguimientos', '*/10 * * * *', 'select public.followups_cron_call()');

-- Respuestas recientes del bot:  select status_code, content from net._http_response order by created desc limit 5;
-- Apagar:                        select cron.unschedule('bot-seguimientos');
