-- Embudo de propietarios del CRM: dueños que quieren vender, aparte del embudo de compradores.
-- Es aditivo: crm_leads, crm_stages, el bot y las métricas de campaña no cambian. Las tareas de un propietario viven en
-- crm_tasks (owner_id en vez de lead_id) para que salgan en Tareas y Calendario junto a las demás.
-- Al cambiar de etapa se crea sola la tarea siguiente. Nada de esto escribe a un propietario ni a un comprador.

create table if not exists public.crm_owner_stages (
  code text primary key, name text not null, position int not null unique, hint text not null,
  is_closed boolean not null default false, is_won boolean not null default false,
  task_title text, task_after interval          -- tarea que se crea al entrar ({n} = nombre del propietario)
);
insert into public.crm_owner_stages(code, name, position, hint, is_closed, is_won, task_title, task_after) values
  ('identificado',       'Identificado',        1, 'Anuncio, cartel, referido o mensaje. Contactar en 24 h', false, false, 'Hacer el primer contacto con {n} (cliente)', '24 hours'),
  ('permiso_pedido',     'Permiso pedido',      2, 'Un solo contacto: si no responde, no se insiste',        false, false, null, null),
  ('conversacion',       'En conversación',     3, 'Completar los 5 datos y proponer la visita',            false, false, 'Llamar a {n} para proponer la visita (cliente)', '24 hours'),
  ('visita_agendada',    'Visita agendada',     4, 'Con día y hora. Revisar la partida antes',              false, false, null, null),
  ('visita_hecha',       'Visita hecha',        5, 'Entregar el informe en 48 h',                          false, false, 'Entregar el informe a {n} (cliente)', '48 hours'),
  ('informe_entregado',  'Informe entregado',   6, 'Decisión o fecha en 7 días',                           false, false, 'Pedir a {n} su decisión sobre el informe (cliente)', '72 hours'),
  ('encargo_firmado',    'Encargo firmado',     7, 'Publicar en 3 días',                                   false, false, 'Publicar el inmueble de {n} (asesor)', '72 hours'),
  ('publicado',          'Publicado',           8, 'Reporte al propietario cada viernes',                  false, false, 'Enviar el reporte semanal a {n} (cliente)', null),
  ('con_oferta',         'Con oferta',          9, 'Responder en 48 h',                                    false, false, 'Responder la oferta con {n} (cliente)', '48 hours'),
  ('mas_adelante',       'Más adelante',       10, 'Se retoma en la fecha que dio',                        false, false, null, null),
  ('compra_directa',     'Posible compra directa', 11, 'Ya tiene su informe. Evaluar para flipping',       false, false, 'Calcular el precio máximo de compra de {n} (asesor)', '72 hours'),
  ('vendido',            'Vendido',            12, 'Venta cerrada',                                        true,  true,  null, null),
  ('no_contactar',       'No contactar',       13, 'Dijo que no. Es definitivo',                           true,  false, null, null)
on conflict (code) do update set name = excluded.name, position = excluded.position, hint = excluded.hint,
  is_closed = excluded.is_closed, is_won = excluded.is_won, task_title = excluded.task_title, task_after = excluded.task_after;

create table if not exists public.crm_owners (
  id uuid primary key default gen_random_uuid(),
  full_name text, phone text,
  source text not null default 'anuncio' check (source in ('anuncio','cartel','referido','comprador','entrante','otro')),
  source_url text, source_note text,
  lead_id uuid references public.crm_leads(id) on delete set null,       -- si además es comprador
  stage_code text not null default 'identificado' references public.crm_owner_stages(code),
  stage_changed_at timestamptz not null default now(),
  assigned_to uuid references public.crm_users(id) on delete set null,
  permission text not null default 'sin_pedir' check (permission in ('sin_pedir','pedido','si','no')),
  permission_at timestamptz, permission_note text,
  -- QUÉ
  property_type text not null default 'departamento', bedrooms int, area_m2 numeric, floor text, parking boolean, building_age int,
  -- DÓNDE
  district text, district_key text, address text,
  -- CUÁNTO
  asking_price numeric check (asking_price > 0), currency text not null default 'PEN' check (currency in ('PEN','USD')), price_reason text,
  -- CÓMO
  registry_number text, titleholders text, encumbrances text, occupancy text,
  -- CUÁNDO
  timeline text, motive text,
  last_contact_at timestamptz,
  auto_task_id uuid, is_test boolean not null default false,
  created_by uuid references public.crm_users(id) on delete set null,
  created_at timestamptz not null default now(), updated_at timestamptz not null default now()
);
create table if not exists public.crm_owner_notes (
  id uuid primary key default gen_random_uuid(), owner_id uuid not null references public.crm_owners(id) on delete cascade,
  author_id uuid references public.crm_users(id) on delete set null, body text not null, created_at timestamptz not null default now());
create index if not exists crm_owner_notes_owner on public.crm_owner_notes(owner_id, created_at desc);
create table if not exists public.crm_owner_history (
  id uuid primary key default gen_random_uuid(), owner_id uuid not null references public.crm_owners(id) on delete cascade,
  from_stage text, to_stage text not null, changed_by uuid, changed_at timestamptz not null default now());
create index if not exists crm_owner_history_owner on public.crm_owner_history(owner_id, changed_at);

-- Una tarea es de un comprador o de un propietario, nunca de los dos. Las que ya existen no cambian.
alter table public.crm_tasks add column if not exists owner_id uuid references public.crm_owners(id) on delete cascade;
alter table public.crm_tasks alter column lead_id drop not null;
do $$ begin
  if not exists (select 1 from pg_constraint where conname = 'crm_tasks_lead_or_owner') then
    alter table public.crm_tasks add constraint crm_tasks_lead_or_owner check (num_nonnulls(lead_id, owner_id) = 1);
  end if;
end $$;
create index if not exists crm_tasks_owner on public.crm_tasks(owner_id) where owner_id is not null;

alter table public.crm_owner_stages enable row level security;
alter table public.crm_owners enable row level security;
alter table public.crm_owner_notes enable row level security;
alter table public.crm_owner_history enable row level security;
revoke all on public.crm_owner_stages, public.crm_owners, public.crm_owner_notes, public.crm_owner_history from anon, authenticated;
grant select on public.crm_owner_stages, public.crm_owner_history to authenticated;
grant select, insert, update, delete on public.crm_owners to authenticated;
grant select, insert on public.crm_owner_notes to authenticated;
drop policy if exists crm_owner_stages_read on public.crm_owner_stages;
create policy crm_owner_stages_read on public.crm_owner_stages for select to authenticated using (public.crm_current_user_id() is not null);
drop policy if exists crm_owner_history_read on public.crm_owner_history;
create policy crm_owner_history_read on public.crm_owner_history for select to authenticated using (public.crm_current_user_id() is not null);
drop policy if exists crm_owners_read on public.crm_owners;
create policy crm_owners_read on public.crm_owners for select to authenticated using (public.crm_current_user_id() is not null);
drop policy if exists crm_owners_insert on public.crm_owners;
create policy crm_owners_insert on public.crm_owners for insert to authenticated with check (public.crm_current_user_id() is not null);
drop policy if exists crm_owners_update on public.crm_owners;
create policy crm_owners_update on public.crm_owners for update to authenticated using (public.crm_current_user_id() is not null) with check (public.crm_current_user_id() is not null);
drop policy if exists crm_owners_delete on public.crm_owners;
create policy crm_owners_delete on public.crm_owners for delete to authenticated using (public.crm_is_admin());
drop policy if exists crm_owner_notes_read on public.crm_owner_notes;
create policy crm_owner_notes_read on public.crm_owner_notes for select to authenticated using (public.crm_current_user_id() is not null);
drop policy if exists crm_owner_notes_insert on public.crm_owner_notes;
create policy crm_owner_notes_insert on public.crm_owner_notes for insert to authenticated with check (author_id = public.crm_current_user_id());

-- Antes de guardar: fechas, responsable, distrito normalizado, y «No contactar» y el permiso siempre de acuerdo.
create or replace function public.crm_owners_before() returns trigger language plpgsql security definer set search_path = '' as $$
begin
  new.updated_at := now();
  new.district_key := public.crm_norm_district(new.district);
  if new.assigned_to is null then
    select id into new.assigned_to from public.crm_users where active and role in ('asesor','admin')
     order by (role = 'admin') desc, created_at, id limit 1;
  end if;
  if tg_op = 'INSERT' then
    if new.stage_code = 'no_contactar' then new.permission := 'no'; end if;
    if new.permission <> 'sin_pedir' then new.permission_at := coalesce(new.permission_at, now()); end if;
  else
    if old.permission = 'no' and new.permission = 'no' and new.stage_code <> 'no_contactar' then
      raise exception 'Este propietario pidió que no lo contacten';
    end if;
    if new.permission = 'no' and old.permission <> 'no' then new.stage_code := 'no_contactar';
    elsif new.stage_code = 'no_contactar' and old.stage_code <> 'no_contactar' then new.permission := 'no'; end if;
    if new.stage_code = 'permiso_pedido' and old.stage_code <> 'permiso_pedido' and new.permission = 'sin_pedir' then new.permission := 'pedido'; end if;
    if new.permission is distinct from old.permission then new.permission_at := now(); end if;
    if new.stage_code is distinct from old.stage_code then new.stage_changed_at := now(); end if;
  end if;
  return new;
end $$;
drop trigger if exists crm_owners_before on public.crm_owners;
create trigger crm_owners_before before insert or update on public.crm_owners for each row execute function public.crm_owners_before();

-- Vencimiento de la tarea automática, entre 9 a. m. y 7 p. m. de Lima; el reporte, el viernes a las 5 p. m.
create or replace function public.crm_owner_due(p_stage text, p_from timestamptz) returns timestamptz language plpgsql stable set search_path = '' as $$
declare v interval; l timestamp;
begin
  l := p_from at time zone 'America/Lima';
  if p_stage = 'publicado' then
    l := date_trunc('day', l) + ((5 - extract(isodow from l)::int + 7) % 7) * interval '1 day' + interval '17 hours';
    if l <= p_from at time zone 'America/Lima' then l := l + interval '7 days'; end if;
    return l at time zone 'America/Lima';
  end if;
  select task_after into v from public.crm_owner_stages where code = p_stage;
  l := l + coalesce(v, interval '24 hours');
  if extract(hour from l) < 9 then l := date_trunc('day', l) + interval '9 hours';
  elsif extract(hour from l) >= 19 then l := date_trunc('day', l) + interval '1 day 9 hours'; end if;
  return date_trunc('hour', l) at time zone 'America/Lima';
end $$;

-- Al cambiar de etapa: historial, y la tarea siguiente. La automática anterior queda hecha si se avanzó; si no, sobra y se quita.
create or replace function public.crm_owners_stage_change() returns trigger language plpgsql security definer set search_path = '' as $$
declare v_from int; v_to public.crm_owner_stages%rowtype; v_task uuid; v_me uuid := public.crm_current_user_id(); v_name text;
begin
  if tg_op = 'UPDATE' and new.stage_code is not distinct from old.stage_code then return null; end if;
  insert into public.crm_owner_history(owner_id, from_stage, to_stage, changed_by)
  values (new.id, case when tg_op = 'UPDATE' then old.stage_code end, new.stage_code, v_me);
  select * into v_to from public.crm_owner_stages where code = new.stage_code;
  if tg_op = 'UPDATE' then
    select position into v_from from public.crm_owner_stages where code = old.stage_code;
    if new.auto_task_id is not null then
      if v_to.position > v_from and v_to.position <= 9 or v_to.is_won then
        update public.crm_tasks set done_at = now() where id = new.auto_task_id and done_at is null;
      else
        delete from public.crm_tasks where id = new.auto_task_id and done_at is null;
      end if;
    end if;
  end if;
  if v_to.task_title is not null and not new.is_test then
    v_name := coalesce(nullif(btrim(new.full_name), ''), 'propietario' || coalesce(' de ' || nullif(btrim(new.district), ''), ''));
    insert into public.crm_tasks(owner_id, title, due_at, assigned_to, created_by)
    values (new.id, replace(v_to.task_title, '{n}', v_name), public.crm_owner_due(new.stage_code, now()), new.assigned_to, v_me)
    returning id into v_task;
  end if;
  update public.crm_owners set auto_task_id = v_task where id = new.id and auto_task_id is distinct from v_task;
  return null;
end $$;
drop trigger if exists crm_owners_stage_change on public.crm_owners;
create trigger crm_owners_stage_change after insert or update on public.crm_owners for each row execute function public.crm_owners_stage_change();

-- Una tarea «Visita…» de un propietario lo pasa a «Visita agendada» (igual que con los compradores).
create or replace function public.crm_tasks_owner_visit() returns trigger language plpgsql security definer set search_path = '' as $$
begin
  update public.crm_owners o set stage_code = 'visita_agendada' from public.crm_owner_stages s
   where o.id = new.owner_id and s.code = o.stage_code and s.position < 4;
  return null;
end $$;
drop trigger if exists crm_tasks_owner_visit on public.crm_tasks;
create trigger crm_tasks_owner_visit after insert on public.crm_tasks for each row
  when (new.owner_id is not null and new.done_at is null and new.title ilike 'visita%') execute function public.crm_tasks_owner_visit();

-- Cruce con las búsquedas activas de los compradores. Solo lectura: no crea tareas ni avisa a nadie.
-- «calza»: cumple todo lo que se sabe. «casi»: pide hasta 10 % más que su tope. «confirmar»: falta un dato.
create or replace function public.crm_owner_match_rows(p_owner uuid)
returns table(lead_id uuid, full_name text, phone text, stage_code text, fit text, reasons text[], budget_max numeric, currency text, payment_method text)
language sql stable security definer set search_path = '' as $$
  with cfg as (select coalesce((select usd_rate from public.crm_search_settings where id = 1), 3.45) as rate),
  o as (select ow.*, case when ow.currency = 'USD' then ow.asking_price * cfg.rate else ow.asking_price end as pen from public.crm_owners ow, cfg where ow.id = p_owner),
  c as (
    select l.id, l.full_name, l.phone, l.stage_code, s.budget_max, s.currency, s.payment_method, o.pen,
           case when s.currency = 'USD' then s.budget_max * cfg.rate else s.budget_max end as tope,
           array_remove(array[
             case when o.asking_price is null then 'falta el precio del inmueble' end,
             case when s.budget_max is null then 'falta el tope del comprador' end,
             case when s.bedrooms is not null and o.bedrooms is null then 'faltan los dormitorios del inmueble' end,
             case when s.parking_required and o.parking is null then 'falta saber si tiene cochera' end], null) as falta
    from o cross join cfg join public.crm_active_searches s on s.status = 'activa' and o.district_key = any(s.district_keys)
    join public.crm_leads l on l.id = s.lead_id
    join public.crm_stages st on st.code = l.stage_code and not st.is_closed
    where not l.is_test and not coalesce(l.opted_out, false) and l.id is distinct from o.lead_id
      and coalesce(s.operation, 'compra') = 'compra'
      and (s.property_type is null or public.crm_norm_ptype(s.property_type) = public.crm_norm_ptype(o.property_type))
      and (s.bedrooms is null or o.bedrooms is null or o.bedrooms >= s.bedrooms)
      and (not coalesce(s.parking_required, false) or coalesce(o.parking, true)))
  select c.id, c.full_name, c.phone, c.stage_code,
         case when c.pen > c.tope then 'casi' when cardinality(c.falta) > 0 then 'confirmar' else 'calza' end,
         case when c.pen > c.tope then array['pide S/ ' || to_char(round(c.pen - c.tope), 'FM999,999,999') || ' más que su tope'] || c.falta else c.falta end,
         c.budget_max, c.currency, c.payment_method
  from c where c.pen is null or c.tope is null or c.pen <= c.tope * 1.10
$$;
create or replace function public.crm_owner_matches(p_owner_id uuid) returns json language plpgsql stable security definer set search_path = '' as $$
begin
  if public.crm_current_user_id() is null then raise exception 'No autorizado'; end if;
  return coalesce((select json_agg(row_to_json(m) order by array_position(array['calza','casi','confirmar'], m.fit), m.budget_max desc nulls last)
                   from public.crm_owner_match_rows(p_owner_id) m), '[]'::json);
end $$;
create or replace function public.crm_owner_board() returns json language plpgsql stable security definer set search_path = '' as $$
begin
  if public.crm_current_user_id() is null then raise exception 'No autorizado'; end if;
  return coalesce((select json_agg(row_to_json(x) order by x.updated_at desc) from (
    select o.*, u.full_name as assigned_name,
      (select max(s.position) from public.crm_owner_history h join public.crm_owner_stages s on s.code = h.to_stage where h.owner_id = o.id and (s.position <= 9 or s.is_won)) as max_position,
      (select count(*) from public.crm_owner_match_rows(o.id) m where m.fit = 'calza') as fits,
      (select count(*) from public.crm_owner_match_rows(o.id) m where m.fit <> 'calza') as near
    from public.crm_owners o left join public.crm_users u on u.id = o.assigned_to) x), '[]'::json);
end $$;

revoke all on function public.crm_owners_before() from public, anon, authenticated;
revoke all on function public.crm_owners_stage_change() from public, anon, authenticated;
revoke all on function public.crm_tasks_owner_visit() from public, anon, authenticated;
revoke all on function public.crm_owner_due(text, timestamptz) from public, anon, authenticated;
revoke all on function public.crm_owner_match_rows(uuid) from public, anon, authenticated;
revoke all on function public.crm_owner_matches(uuid) from public, anon;
revoke all on function public.crm_owner_board() from public, anon;
grant execute on function public.crm_owner_matches(uuid) to authenticated;
grant execute on function public.crm_owner_board() to authenticated;

-- Volver atrás (borra los propietarios): quitar los disparadores y tablas crm_owner*, luego
--   delete from crm_tasks where owner_id is not null; alter table crm_tasks drop constraint crm_tasks_lead_or_owner;
--   alter table crm_tasks drop column owner_id; alter table crm_tasks alter column lead_id set not null;
