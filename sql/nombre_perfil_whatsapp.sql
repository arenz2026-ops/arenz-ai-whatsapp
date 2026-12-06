-- Nombre del perfil de WhatsApp (push name) en la ficha del CRM CREENZIA.
-- ARENZ guarda en crm_whatsapp_profiles el nombre que WhatsApp entrega con cada mensaje (value.contacts[].profile.name).
-- Regla: si crm_leads.full_name está vacío se completa con ese nombre (full_name_source = 'whatsapp_profile');
-- un nombre ya puesto (a mano, por el asesor o capturado antes) nunca se sobrescribe.

create table if not exists public.crm_whatsapp_profiles (
  phone text primary key,
  profile_name text not null,
  first_seen_at timestamptz not null default now(),
  last_seen_at timestamptz not null default now()
);
alter table public.crm_whatsapp_profiles enable row level security;
revoke all on public.crm_whatsapp_profiles from anon, authenticated;

-- Respaldo antes de tocar crm_leads.
create table if not exists public.crm_leads_backup_20261206 as select * from public.crm_leads;
alter table public.crm_leads_backup_20261206 enable row level security;
revoke all on public.crm_leads_backup_20261206 from anon, authenticated;

alter table public.crm_leads add column if not exists full_name_source text;
do $$ begin
  alter table public.crm_leads add constraint crm_leads_full_name_source_check
    check (full_name_source in ('whatsapp_profile', 'chat', 'manual'));
exception when duplicate_object then null; end $$;

-- Hasta hoy ningún proceso escribía full_name: todos los nombres existentes los puso una persona.
-- (Sin mover updated_at: el tablero lo usa como "última actividad".)
alter table public.crm_leads disable trigger crm_leads_touch;
update public.crm_leads set full_name = null where full_name is not null and btrim(full_name) = '';
update public.crm_leads set full_name_source = 'manual' where full_name is not null and full_name_source is null;
alter table public.crm_leads enable trigger crm_leads_touch;

-- Nombre usable: sin espacios de más, con al menos una letra, máximo 80 caracteres (descarta ".", "🙂", "123").
create or replace function public.crm_clean_profile_name(p text)
returns text language sql immutable set search_path = '' as $$
  select case when n ~ '[[:alpha:]]' and char_length(n) <= 80 then n end
    from (select nullif(btrim(regexp_replace(coalesce(p, ''), '\s+', ' ', 'g')), '') as n) x
$$;

-- Limpia el nombre que llega; un nombre inválido no se guarda (y en una actualización se conserva el anterior).
create or replace function public.crm_whatsapp_profiles_clean()
returns trigger language plpgsql set search_path = '' as $$
begin
  new.profile_name := public.crm_clean_profile_name(new.profile_name);
  if new.profile_name is null then
    return null;
  end if;
  if tg_op = 'UPDATE' then
    new.first_seen_at := old.first_seen_at;
  end if;
  return new;
end $$;
drop trigger if exists crm_whatsapp_profiles_clean on public.crm_whatsapp_profiles;
create trigger crm_whatsapp_profiles_clean before insert or update on public.crm_whatsapp_profiles
  for each row execute function public.crm_whatsapp_profiles_clean();

-- Apenas llega el nombre: completa el lead que ya existe y no tiene nombre.
create or replace function public.crm_whatsapp_profiles_apply()
returns trigger language plpgsql security definer set search_path = '' as $$
declare v_prev text := coalesce(current_setting('crm.name_source', true), '');
begin
  perform set_config('crm.name_source', 'whatsapp_profile', true);
  update public.crm_leads set full_name = new.profile_name
   where phone = new.phone and coalesce(btrim(full_name), '') = '';
  perform set_config('crm.name_source', v_prev, true);
  return null;
end $$;
revoke all on function public.crm_whatsapp_profiles_apply() from public, anon, authenticated;
drop trigger if exists crm_whatsapp_profiles_apply on public.crm_whatsapp_profiles;
create trigger crm_whatsapp_profiles_apply after insert or update on public.crm_whatsapp_profiles
  for each row execute function public.crm_whatsapp_profiles_apply();

-- Origen del nombre en crm_leads:
--  * lead nuevo sin nombre: toma el nombre de perfil si ya llegó (el lead lo crea crm_sync_phone después del mensaje);
--  * cambio de nombre hecho por una persona en el CRM: 'manual'; nombre borrado: sin origen;
--  * el origen no se puede cambiar por separado del nombre.
create or replace function public.crm_leads_name_source()
returns trigger language plpgsql security definer set search_path = '' as $$
declare v_src text := nullif(current_setting('crm.name_source', true), '');
begin
  if coalesce(btrim(new.full_name), '') = '' then
    new.full_name := null;
  end if;
  if tg_op = 'INSERT' then
    if new.full_name is null then
      select profile_name into new.full_name from public.crm_whatsapp_profiles where phone = new.phone;
      new.full_name_source := case when new.full_name is not null then 'whatsapp_profile' end;
    else
      new.full_name_source := coalesce(v_src, new.full_name_source, 'manual');
    end if;
  elsif new.full_name is distinct from old.full_name then
    new.full_name_source := case when new.full_name is not null then coalesce(v_src, 'manual') end;
  else
    new.full_name_source := old.full_name_source;
  end if;
  return new;
end $$;
revoke all on function public.crm_leads_name_source() from public, anon, authenticated;
drop trigger if exists crm_leads_name_source on public.crm_leads;
create trigger crm_leads_name_source before insert or update on public.crm_leads
  for each row execute function public.crm_leads_name_source();
