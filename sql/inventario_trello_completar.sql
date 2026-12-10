-- Inventario · unidades de listas de precios completadas con su tarjeta de Trello (09/12/2026)
-- Caso PR68 (Proretorno): la lista traía el enlace de Trello en la columna «descripción», pero la carga no lo tomó; la
-- unidad quedó sin dirección, sin n.º de unidad, sin enlace a Trello y con estacionamiento «Por confirmar», cuando la
-- tarjeta dice «No tiene». Ahora:
-- 1) El enlace de Trello se toma de cualquier columna de la fila de la lista (inventory_link_trello_from_staging).
-- 2) Cada hora el bot lee la tarjeta (inventory_trello.py) y completa dirección, unidad, estacionamiento y antigüedad
--    que falten (inventory_apply_trello_facts). Nunca pisa un dato ya cargado a mano.
-- 3) inventory_incomplete lista las unidades de segundo uso que siguen sin esos datos básicos.

create or replace function public.inventory_link_trello_from_staging() returns int
language plpgsql security definer set search_path = '' as $$
declare n int;
begin
  insert into public.inventory_unit_info as u (source_reference, trello_url, updated_at)
  select distinct on (p.source_reference) p.source_reference, 'https://trello.com/c/' || (regexp_match(s.r::text, 'trello\.com/c/([A-Za-z0-9]{6,12})'))[1], now()
    from public.inventory_staging_norm s
    join public.inventory_properties p on p.source_reference = s.key
   where s.source = 'lista_precios' and s.r::text ~ 'trello\.com/c/[A-Za-z0-9]{6,12}'
   order by p.source_reference
  on conflict (source_reference) do update set trello_url = excluded.trello_url, updated_at = now()
   where u.trello_url is null;
  get diagnostics n = row_count;
  return n;
end $$;
revoke all on function public.inventory_link_trello_from_staging() from public, anon, authenticated;
grant execute on function public.inventory_link_trello_from_staging() to service_role;

create or replace function public.inventory_link_trello_trg() returns trigger
language plpgsql security definer set search_path = '' as $$
begin
  perform public.inventory_link_trello_from_staging();
  return null;
exception when others then
  raise warning 'inventory_link_trello_trg: %', sqlerrm;
  return null;
end $$;
-- Solo como disparador: nadie la llama por la API.
revoke all on function public.inventory_link_trello_trg() from public, anon, authenticated;
drop trigger if exists inventory_staging_link_trello on public.inventory_staging;
create trigger inventory_staging_link_trello after insert on public.inventory_staging
  for each statement execute function public.inventory_link_trello_trg();
drop trigger if exists inventory_properties_link_trello on public.inventory_properties;
create trigger inventory_properties_link_trello after insert on public.inventory_properties
  for each statement execute function public.inventory_link_trello_trg();

-- Unidades a las que les falta un dato básico. Segundo uso: enlace a Trello, dirección, n.º de unidad y
-- estacionamiento. Proyectos nuevos: solo la dirección del proyecto (la tarjeta es del proyecto, no de cada unidad).
drop view if exists public.inventory_incomplete;
create view public.inventory_incomplete with (security_invoker = true) as
select * from (
  select c.ref, c.inmobiliaria, c.proyecto, c.unidad, c.piso, c.distrito, c.precio, c.trello_url, c.direccion, c.estacionamiento,
         c.condicion,
         case when c.condicion = 'segundo_uso' then array_remove(array[
           case when c.trello_url is null then 'enlace a Trello' end,
           case when c.direccion = 'Por confirmar' then 'dirección' end,
           case when c.unidad is null or c.unidad in ('', '—') then 'n.º de unidad' end,
           case when c.estacionamiento = 'Por confirmar' then 'estacionamiento' end], null)
         else array_remove(array[case when c.direccion = 'Por confirmar' then 'dirección' end], null) end as faltan
    from public.inventory_catalog c) x
 where cardinality(x.faltan) > 0;
grant select on public.inventory_incomplete to authenticated;

-- Para el bot: unidades con tarjeta a las que les falta algo (primero vincula los enlaces de las listas).
create or replace function public.inventory_trello_pending() returns table(source_reference text, short_link text, proyecto text, faltan text[])
language plpgsql security definer set search_path = '' as $$
begin
  perform public.inventory_link_trello_from_staging();
  return query
    select p.source_reference, (regexp_match(i.trello_url, 'trello\.com/c/([A-Za-z0-9]+)'))[1], i.proyecto,
           i.faltan || case when i.condicion = 'segundo_uso' and u.building_age_years is null and u.age_label is null
                            then array['antigüedad'] else '{}'::text[] end
      from public.inventory_incomplete i
      join public.inventory_properties p on p.public_reference = i.ref
      left join public.inventory_unit_info u on u.source_reference = p.source_reference
     where i.trello_url is not null;
end $$;
revoke all on function public.inventory_trello_pending() from public, anon, authenticated;
grant execute on function public.inventory_trello_pending() to service_role;

-- Guarda lo leído de la tarjeta, sin pisar datos existentes.
-- p_facts: {"address": text, "unit": text, "parking_spaces": int, "age_years": int}
create or replace function public.inventory_apply_trello_facts(p_source_reference text, p_facts jsonb) returns json
language plpgsql security definer set search_path = '' as $$
declare v_proyecto text; v_ref text; v_cond text; done text[] := '{}'; n int;
begin
  select p.public_reference into v_ref from public.inventory_properties p where p.source_reference = p_source_reference limit 1;
  if v_ref is null then return json_build_object('ok', false); end if;
  select c.proyecto, c.condicion into v_proyecto, v_cond from public.inventory_catalog c where c.ref = v_ref;
  -- En un proyecto nuevo la tarjeta es del proyecto: solo aporta la dirección.
  if v_cond is distinct from 'segundo_uso' then p_facts := jsonb_build_object('address', p_facts->'address'); end if;

  if nullif(btrim(p_facts->>'address'), '') is not null and v_proyecto is not null then
    insert into public.inventory_project_addresses(proyecto, direccion, fuente, updated_at)
    values (v_proyecto, btrim(p_facts->>'address'), 'trello', now()) on conflict (proyecto) do nothing;
    get diagnostics n = row_count; if n > 0 then done := array_append(done, 'dirección'); end if;
  end if;

  if (p_facts->>'parking_spaces') ~ '^\d+$' then
    update public.inventory_properties set parking_spaces = (p_facts->>'parking_spaces')::int, updated_at = now()
     where source_reference = p_source_reference and parking_spaces is null;
    get diagnostics n = row_count; if n > 0 then done := array_append(done, 'estacionamiento'); end if;
  end if;

  if nullif(btrim(p_facts->>'unit'), '') is not null then
    update public.inventory_properties
       set public_description = regexp_replace(public_description, '; unidad (—|-|)\.', '; unidad ' || btrim(p_facts->>'unit') || '.'),
           updated_at = now()
     where source_reference = p_source_reference and public_description ~ '; unidad (—|-|)\.';
    get diagnostics n = row_count; if n > 0 then done := array_append(done, 'n.º de unidad'); end if;
  end if;

  if (p_facts->>'age_years') ~ '^\d+$' then
    insert into public.inventory_unit_info as u (source_reference, building_age_years, age_label, updated_at)
    values (p_source_reference, (p_facts->>'age_years')::int, (p_facts->>'age_years') || ' años', now())
    on conflict (source_reference) do update set building_age_years = excluded.building_age_years,
           age_label = coalesce(u.age_label, excluded.age_label), updated_at = now()
     where u.building_age_years is null;
    get diagnostics n = row_count; if n > 0 then done := array_append(done, 'antigüedad'); end if;
  end if;
  return json_build_object('ok', true, 'completado', done);
end $$;
revoke all on function public.inventory_apply_trello_facts(text, jsonb) from public, anon, authenticated;
grant execute on function public.inventory_apply_trello_facts(text, jsonb) to service_role;

create or replace function public.inventory_trello_cron_call() returns bigint
language plpgsql security definer set search_path = '' as $$
begin
  perform public.inventory_link_trello_from_staging();
  if not exists (select 1 from public.inventory_incomplete where trello_url is not null) then return null; end if;
  return net.http_post(
    url := 'https://arenz-ai-whatsapp-prod.onrender.com/tareas/inventario-trello',
    headers := jsonb_build_object('Content-Type', 'application/json',
                                  'X-Cron-Token', (select decrypted_secret from vault.decrypted_secrets where name = 'followups_cron_token')),
    body := '{}'::jsonb, timeout_milliseconds := 60000);
end $$;
revoke all on function public.inventory_trello_cron_call() from public, anon, authenticated;

select cron.unschedule('inventario-trello') where exists (select 1 from cron.job where jobname = 'inventario-trello');
select cron.schedule('inventario-trello', '17 * * * *', 'select public.inventory_trello_cron_call()');

select 'listo' as resultado, public.inventory_link_trello_from_staging() as enlaces_nuevos,
       (select count(*) from public.inventory_incomplete) as unidades_incompletas;
