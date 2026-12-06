-- 05/12 (ajustado el 06/12): el nombre que el bot capta en el chat (conversation_sessions.state->>'customer_name') pasa a
-- crm_leads.full_name con full_name_source = 'chat'. Aplicado en Supabase como `crm_nombre_desde_bot`.
-- Requiere sql/nombre_perfil_whatsapp.sql (columna full_name_source y trigger crm_leads_name_source).
-- Prioridad: nombre puesto a mano ('manual') nunca se toca > nombre dicho en el chat ('chat') > nombre de perfil de
-- WhatsApp ('whatsapp_profile', solo llena fichas vacías). El nombre del chat reemplaza al de perfil.

create table if not exists public.crm_leads_backup_20261206b as select * from public.crm_leads;
alter table public.crm_leads_backup_20261206b enable row level security;
revoke all on public.crm_leads_backup_20261206b from anon, authenticated;

-- 1) Origen: un cambio de nombre hecho por un proceso del sistema (sin usuario del CRM) puede declarar su origen
--    ('chat' o 'whatsapp_profile'), p. ej. scripts/rellenar_nombres.py. Una persona en el CRM siempre deja 'manual'.
create or replace function public.crm_leads_name_source()
returns trigger language plpgsql security definer set search_path = '' as $$
declare v_src text := nullif(current_setting('crm.name_source', true), '');
begin
  if coalesce(btrim(new.full_name), '') = '' then
    new.full_name := null;
  end if;
  if v_src is null and public.crm_current_user_id() is null
     and new.full_name_source in ('chat', 'whatsapp_profile')
     and (tg_op = 'INSERT' or new.full_name_source is distinct from old.full_name_source) then
    v_src := new.full_name_source;
  end if;
  if tg_op = 'INSERT' then
    if new.full_name is null then
      select profile_name into new.full_name from public.crm_whatsapp_profiles where phone = new.phone;
      new.full_name_source := case when new.full_name is not null then 'whatsapp_profile' end;
    else
      new.full_name_source := coalesce(v_src, 'manual');
    end if;
  elsif new.full_name is distinct from old.full_name then
    new.full_name_source := case when new.full_name is not null then coalesce(v_src, 'manual') end;
  else
    new.full_name_source := old.full_name_source;
  end if;
  return new;
end $$;
revoke all on function public.crm_leads_name_source() from public, anon, authenticated;

-- 2) crm_sync_phone copia el nombre del chat si la ficha está vacía o solo tiene el nombre de perfil de WhatsApp.
--    Si ya estaba la versión del 05/12 (solo fichas vacías, sin origen), se reemplaza ese bloque.
do $$
declare d text; n text;
  a text := $a$  perform public.crm_assign_campaign(v_lead.id, p_phone);$a$;
  v1 text := $v$  update public.crm_leads c set full_name = btrim(s.state->>'customer_name')
  from public.conversation_sessions s
  where c.id = v_lead.id and s.phone = p_phone
    and coalesce(btrim(c.full_name), '') = ''
    and btrim(s.state->>'customer_name') ~ '^[A-Za-zÁÉÍÓÚÜÑáéíóúüñ'' .-]{2,60}$';

$v$;
begin
  d := pg_get_functiondef('public.crm_sync_phone'::regproc);
  if position('crm.name_source' in d) > 0 then return; end if;          -- ya aplicado
  d := replace(d, v1, '');
  if position('customer_name' in d) > 0 then
    raise exception 'crm_sync_phone: hay otra versión de la copia del nombre; revisar a mano';
  end if;
  if (length(d) - length(replace(d, a, ''))) / length(a) <> 1 then
    raise exception 'crm_sync_phone: el fragmento esperado no aparece exactamente una vez';
  end if;
  n := replace(d, a, $b$  perform set_config('crm.name_source', 'chat', true);
  update public.crm_leads c set full_name = btrim(s.state->>'customer_name')
  from public.conversation_sessions s
  where c.id = v_lead.id and s.phone = p_phone
    and (coalesce(btrim(c.full_name), '') = '' or c.full_name_source = 'whatsapp_profile')
    and c.full_name is distinct from btrim(s.state->>'customer_name')
    and btrim(s.state->>'customer_name') ~ '^[A-Za-zÁÉÍÓÚÜÑáéíóúüñ'' .-]{2,60}$'
    and lower(btrim(s.state->>'customer_name')) not in ('precio', 'hola', 'gracias', 'info', 'informacion', 'información',
                                                        'buenas', 'ok', 'si', 'sí', 'no', 'genial');
  perform set_config('crm.name_source', '', true);

  perform public.crm_assign_campaign(v_lead.id, p_phone);$b$);
  execute n;
end $$;
