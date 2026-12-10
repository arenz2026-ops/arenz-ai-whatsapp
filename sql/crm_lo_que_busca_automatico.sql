-- CRM CREENZIA · «Lo que busca» se regenera solo desde TODAS las fuentes del lead (09/12/2026)
-- Antes, la calificación (filtro de los 5) solo la escribía el bot con lo que el cliente le escribía. Lo que se supo
-- en una llamada (nota), en una tarea o en un mensaje del asesor no llegaba al resumen.
-- Ahora: cada nota, tarea o mensaje de WhatsApp (cliente o asesor) pone al lead en una cola; cada minuto Supabase
-- llama al bot (/tareas/lo-que-busca), que relee todo con IA y reescribe el filtro de los 5 completo. Cada cambio
-- deja la versión anterior en crm_qualification_history (writer 'auto', source = de dónde vino).

-- ============ Cola ============
create table if not exists public.crm_qual_queue (
  phone text primary key,
  reasons text[] not null default '{}',
  first_at timestamptz not null default now(),
  last_at timestamptz not null default now(),
  attempts int not null default 0,
  claimed_at timestamptz,
  last_error text
);
alter table public.crm_qual_queue enable row level security;   -- sin políticas: solo funciones y clave de servicio

alter table public.crm_qualification_history add column if not exists source text;

create or replace function public.crm_qual_enqueue(p_phone text, p_reason text) returns void
language sql security definer set search_path = '' as $$
  insert into public.crm_qual_queue as q (phone, reasons) values (p_phone, array[p_reason])
  on conflict (phone) do update
     set reasons = (select array_agg(distinct x) from unnest(q.reasons || excluded.reasons) x),
         last_at = now(), attempts = 0, last_error = null;
$$;
revoke all on function public.crm_qual_enqueue(text, text) from public, anon, authenticated;

create or replace function public.crm_qual_enqueue_trg() returns trigger
language plpgsql security definer set search_path = '' as $$
declare v_phone text; v_reason text;
begin
  if tg_table_name = 'crm_notes' then
    if new.body ~* '^Próxima acción reprogramada' then return null; end if;
    if tg_op = 'UPDATE' and new.body is not distinct from old.body then return null; end if;
    select phone into v_phone from public.crm_leads where id = new.lead_id; v_reason := 'nota';
  elsif tg_table_name = 'crm_tasks' then
    if tg_op = 'UPDATE' and new.title is not distinct from old.title and new.detail is not distinct from old.detail
       and new.done_at is not distinct from old.done_at then return null; end if;
    select phone into v_phone from public.crm_leads where id = new.lead_id; v_reason := 'tarea';
  elsif tg_table_name = 'conversation_messages' then
    v_reason := case when new.message_key like 'crm:%' then 'whatsapp_asesor'
                     when new.direction = 'inbound' then 'whatsapp_cliente' end;
    if v_reason is null then return null; end if;            -- lo que escribe el bot ya sale de su propio análisis
    select phone into v_phone from public.crm_leads where phone = new.phone;
  end if;
  if v_phone is not null then perform public.crm_qual_enqueue(v_phone, v_reason); end if;
  return null;
exception when others then
  -- La cola nunca bloquea al bot ni al CRM: si falla, la nota o el mensaje se guardan igual.
  raise warning 'crm_qual_enqueue_trg: %', sqlerrm;
  return null;
end $$;
-- Solo como disparador: nadie la llama por la API.
revoke all on function public.crm_qual_enqueue_trg() from public, anon, authenticated;

drop trigger if exists crm_notes_qual_queue on public.crm_notes;
create trigger crm_notes_qual_queue after insert or update of body on public.crm_notes
  for each row execute function public.crm_qual_enqueue_trg();
drop trigger if exists crm_tasks_qual_queue on public.crm_tasks;
create trigger crm_tasks_qual_queue after insert or update of title, detail, done_at on public.crm_tasks
  for each row execute function public.crm_qual_enqueue_trg();
drop trigger if exists conversation_messages_qual_queue on public.conversation_messages;
create trigger conversation_messages_qual_queue after insert on public.conversation_messages
  for each row execute function public.crm_qual_enqueue_trg();

-- El bot toma trabajo: leads cuyo último evento tiene más de 45 s (así una ráfaga de mensajes se lee una sola vez).
create or replace function public.crm_qual_queue_claim(p_limit int default 4)
returns table(phone text, reasons text[], last_at timestamptz)
language sql security definer set search_path = '' as $$
  update public.crm_qual_queue q
     set claimed_at = now(), attempts = q.attempts + 1
   where q.phone in (select x.phone from public.crm_qual_queue x
                      where x.last_at < now() - interval '45 seconds' and x.attempts < 5
                        and (x.claimed_at is null or x.claimed_at < now() - interval '5 minutes')
                      order by x.first_at limit greatest(1, least(p_limit, 20))
                      for update skip locked)
  returning q.phone, q.reasons, q.last_at;
$$;
revoke all on function public.crm_qual_queue_claim(int) from public, anon, authenticated;
grant execute on function public.crm_qual_queue_claim(int) to service_role;

-- Fin del trabajo: sin error se borra (salvo que hayan llegado eventos nuevos mientras tanto); con error se reintenta.
create or replace function public.crm_qual_queue_done(p_phone text, p_last_at timestamptz, p_error text default null)
returns void language plpgsql security definer set search_path = '' as $$
begin
  if p_error is null then
    delete from public.crm_qual_queue where phone = p_phone and last_at <= p_last_at;
    update public.crm_qual_queue set claimed_at = null where phone = p_phone;
  else
    update public.crm_qual_queue set claimed_at = null, last_error = left(p_error, 500) where phone = p_phone;
  end if;
end $$;
revoke all on function public.crm_qual_queue_done(text, timestamptz, text) from public, anon, authenticated;
grant execute on function public.crm_qual_queue_done(text, timestamptz, text) to service_role;

-- Todas las fuentes del lead, en orden de fecha, para que la IA las relea.
create or replace function public.crm_qual_sources(p_phone text) returns json
language sql stable security definer set search_path = '' as $$
  select json_build_object(
    'lead', (select json_build_object('nombre', l.full_name, 'etapa', l.stage_code, 'ingreso', l.created_at, 'campana', l.campaign_code)
               from public.crm_leads l where l.phone = p_phone),
    'perfil_actual', (select p.conversation->'qualification' from public.lead_profiles p where p.phone = p_phone),
    'notas', coalesce((select json_agg(json_build_object('fecha', x.created_at, 'texto', left(x.body, 2500)) order by x.created_at)
                        from (select n.* from public.crm_notes n join public.crm_leads l on l.id = n.lead_id
                               where l.phone = p_phone and n.body !~* '^Próxima acción reprogramada'
                               order by n.created_at desc limit 40) x), '[]'::json),
    'tareas', coalesce((select json_agg(json_build_object('fecha', x.created_at, 'titulo', x.title, 'detalle', left(coalesce(x.detail, ''), 1500),
                                                          'para', x.due_at, 'hecha', x.done_at) order by x.created_at)
                         from (select t.* from public.crm_tasks t join public.crm_leads l on l.id = t.lead_id
                                where l.phone = p_phone order by t.created_at desc limit 30) x), '[]'::json),
    'whatsapp', coalesce((select json_agg(json_build_object('fecha', x.created_at,
                                   'de', case when x.direction = 'inbound' then 'cliente' when x.message_key like 'crm:%' then 'asesor' else 'bot' end,
                                   'texto', left(x.content, 700)) order by x.created_at, (x.direction = 'outbound'))
                           from (select m.* from public.conversation_messages m where m.phone = p_phone
                                  order by m.created_at desc limit 80) x), '[]'::json));
$$;
revoke all on function public.crm_qual_sources(text) from public, anon, authenticated;
grant execute on function public.crm_qual_sources(text) to service_role;

-- El trigger de calificación trata lo automático igual que lo del asesor: el bot ya no lo pisa con su resumen parcial.
do $$
declare d text := pg_get_functiondef('public.lead_profiles_qualification_sync'::regproc); n0 text;
begin
  if position($x$in ('asesor', 'auto')$x$ in d) > 0 then return; end if;
  n0 := d;
  d := replace(d, $x$advisor boolean := coalesce(current_setting('crm.writer', true), '') = 'asesor';$x$,
                  $x$advisor boolean := coalesce(current_setting('crm.writer', true), '') in ('asesor', 'auto');$x$);
  if d = n0 then raise exception 'No se encontró la marca del asesor en el trigger de calificación'; end if;
  execute d;
end $$;

-- El historial guarda también de dónde vino el cambio.
create or replace function public.lead_profiles_qualification_history() returns trigger
language plpgsql security definer set search_path = '' as $$
declare oq jsonb; nq jsonb; w text;
begin
  oq := case when tg_op = 'UPDATE' and jsonb_typeof(old.conversation->'qualification') = 'object' then old.conversation->'qualification' end;
  nq := case when jsonb_typeof(new.conversation->'qualification') = 'object' then new.conversation->'qualification' end;
  if nq is null or nq is not distinct from oq then return null; end if;
  if public.crm_q_score(nq) = 0 and oq is null then return null; end if;
  w := coalesce(nullif(current_setting('crm.writer', true), ''),
                case when public.crm_current_user_id() is not null then 'asesor' else 'bot' end);
  insert into public.crm_qualification_history(phone, qualification, previous, writer, changed_by, source)
  values (new.phone, nq, oq, w, public.crm_current_user_id(), nullif(current_setting('crm.source', true), ''));
  return null;
end $$;
-- Solo como disparador: nadie la llama por la API.
revoke all on function public.lead_profiles_qualification_history() from public, anon, authenticated;

-- La ficha muestra de dónde vino cada versión.
do $$
declare d text := pg_get_functiondef('public.crm_lead_detail'::regproc); n0 text;
begin
  if position($x$'source', h.source$x$ in d) > 0 then return; end if;
  n0 := d;
  d := replace(d, $x$'writer', h.writer,$x$, $x$'writer', h.writer, 'source', h.source,$x$);
  if d = n0 then raise exception 'No se pudo ampliar el historial de crm_lead_detail'; end if;
  execute d;
end $$;

-- Aplica el filtro de los 5 regenerado. Por bloque: lo que trae la IA reemplaza el bloque; un bloque vacío no borra
-- nada; los datos centrales (operación, tipo, dormitorios, distritos, presupuesto, pago, plazo) nunca se borran por
-- omisión. Una sola llamada = una versión nueva en el historial (si algo cambió).
create or replace function public.crm_qual_apply_auto(p_phone text, p_q jsonb, p_reasons text[]) returns json
language plpgsql security definer set search_path = '' as $$
declare
  oq jsonb; g text; ng jsonb; og jsonb; patch jsonb := '{}'::jsonb; grp jsonb; k text; q jsonb;
  -- El presupuesto ya no se conserva por omisión (10/12): la IA regenera desde las fuentes y, si ninguna lo menciona,
  -- no hay presupuesto; antes se quedaba pegado el precio del anuncio (S/ 285,000 del Universo).
  core text[] := array['operation','property_type','bedrooms','districts','payment_method','purchase_timeline','price_offer'];
begin
  if jsonb_typeof(p_q) is distinct from 'object' then raise exception 'Datos inválidos'; end if;
  select coalesce(case when jsonb_typeof(conversation->'qualification') = 'object' then conversation->'qualification' end, '{}'::jsonb)
    into oq from public.lead_profiles where phone = p_phone;
  if not found then
    insert into public.lead_profiles(phone, conversation) values (p_phone, '{}'::jsonb) on conflict (phone) do nothing;
    oq := '{}'::jsonb;
  end if;
  foreach g in array array['que','donde','cuanto','como','cuando'] loop
    ng := case when jsonb_typeof(p_q->g) = 'object' then jsonb_strip_nulls(p_q->g) else '{}'::jsonb end;
    ng := (select coalesce(jsonb_object_agg(e.key, e.value), '{}'::jsonb) from jsonb_each(ng) e where not public.crm_q_empty(e.value));
    if ng = '{}'::jsonb and g <> 'cuanto' then continue; end if;
    og := case when jsonb_typeof(oq->g) = 'object' then oq->g else '{}'::jsonb end;
    grp := ng;
    for k in select jsonb_object_keys(og) loop
      if not (grp ? k) and not (k = any(core)) then grp := grp || jsonb_build_object(k, null); end if;   -- null = se quita
    end loop;
    if grp <> '{}'::jsonb then patch := patch || jsonb_build_object(g, grp); end if;
  end loop;
  if patch = '{}'::jsonb then return oq; end if;
  perform set_config('crm.writer', 'auto', true);
  perform set_config('crm.qual_replace', 'on', true);
  perform set_config('crm.source', array_to_string(p_reasons, ', '), true);
  update public.lead_profiles
     set conversation = coalesce(case when jsonb_typeof(conversation) = 'object' then conversation end, '{}'::jsonb)
                        || jsonb_build_object('qualification', patch),
         updated_at = now()
   where phone = p_phone
  returning conversation->'qualification' into q;
  perform set_config('crm.source', '', true);
  perform set_config('crm.qual_replace', '', true);
  perform set_config('crm.writer', '', true);
  return q;
end $$;
revoke all on function public.crm_qual_apply_auto(text, jsonb, text[]) from public, anon, authenticated;
grant execute on function public.crm_qual_apply_auto(text, jsonb, text[]) to service_role;

-- Supabase llama al bot solo cuando hay trabajo pendiente (con la clave de la bóveda, la misma del seguimiento).
create or replace function public.crm_qual_cron_call() returns bigint
language plpgsql security definer set search_path = '' as $$
begin
  if not exists (select 1 from public.crm_qual_queue x
                  where x.last_at < now() - interval '45 seconds' and x.attempts < 5
                    and (x.claimed_at is null or x.claimed_at < now() - interval '5 minutes')) then
    return null;
  end if;
  return net.http_post(
    url := 'https://arenz-ai-whatsapp-prod.onrender.com/tareas/lo-que-busca',
    headers := jsonb_build_object('Content-Type', 'application/json',
                                  'X-Cron-Token', (select decrypted_secret from vault.decrypted_secrets where name = 'followups_cron_token')),
    body := '{}'::jsonb, timeout_milliseconds := 60000);
end $$;
revoke all on function public.crm_qual_cron_call() from public, anon, authenticated;

select cron.unschedule('crm-lo-que-busca') where exists (select 1 from cron.job where jobname = 'crm-lo-que-busca');
select cron.schedule('crm-lo-que-busca', '* * * * *', 'select public.crm_qual_cron_call()');

-- Leads con notas o tareas posteriores a su última versión: entran a la cola una vez para ponerse al día.
insert into public.crm_qual_queue(phone, reasons, first_at, last_at)
select l.phone, array['puesta al día'], now(), now() - interval '1 minute'
from public.crm_leads l
where not l.is_test
  and (exists (select 1 from public.crm_notes n where n.lead_id = l.id)
       or exists (select 1 from public.crm_tasks t where t.lead_id = l.id and coalesce(t.detail, '') <> ''))
on conflict (phone) do nothing;

select 'listo' as resultado, (select count(*) from public.crm_qual_queue) as en_cola;
