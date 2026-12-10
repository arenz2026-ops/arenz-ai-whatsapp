-- Aplicado en Supabase el 10/12/2026.
-- CRM CREENZIA · Inventario: buscar unidades y corregir a mano un dato confirmado por la inmobiliaria (10/12/2026)
-- Caso PR68 (Proretorno): Jordi confirmó que no tiene estacionamiento, pero el inventario era una vista de solo lectura
-- y no se podía corregir desde el CRM. Ahora la pestaña «Inventario» busca unidades y cada una tiene «Corregir»:
-- el dato cambia al instante, queda registrado (quién, cuándo, valor anterior y motivo) y, en los campos que la carga
-- semanal de listas vuelve a escribir, se guarda también en inventory_overrides para que la próxima carga no lo pise.

create table if not exists public.crm_inventory_corrections (
  id bigserial primary key,
  ref text not null,
  source_reference text not null,
  field text not null,
  old_value text,
  new_value text not null,
  reason text not null,
  created_by uuid references public.crm_users(id),
  created_at timestamptz not null default now()
);
create index if not exists crm_inventory_corrections_ref on public.crm_inventory_corrections(ref, created_at desc);
alter table public.crm_inventory_corrections enable row level security;
do $$ begin
  if not exists (select 1 from pg_policies where schemaname = 'public' and tablename = 'crm_inventory_corrections'
                  and policyname = 'crm_inventory_corrections_read') then
    create policy crm_inventory_corrections_read on public.crm_inventory_corrections
      for select to authenticated using (public.crm_current_user_id() is not null);
  end if;
end $$;
grant select on public.crm_inventory_corrections to authenticated;

-- Búsqueda: proyecto, referencia, distrito, inmobiliaria o dirección; opcionalmente solo las que tienen datos faltantes.
create or replace function public.crm_inventory_search(p_q text default '', p_incomplete boolean default false)
returns json language plpgsql stable security definer set search_path = '' as $$
declare q text := lower(btrim(coalesce(p_q, '')));
begin
  if public.crm_current_user_id() is null then raise exception 'No autorizado'; end if;
  return coalesce((select json_agg(r order by r.inmobiliaria, r.proyecto, r.unidad) from (
    select c.ref, c.inmobiliaria, c.proyecto, c.unidad, c.piso, c.distrito, c.moneda, c.precio, c.dormitorios, c.banos,
           c.area_total, c.estacionamiento, c.direccion, c.antiguedad, c.entrega, c.trello_url, c.condicion,
           c.flagged_state, coalesce(i.faltan, '{}') as faltan,
           (select json_agg(json_build_object('campo', k.field, 'antes', k.old_value, 'ahora', k.new_value, 'motivo', k.reason,
                                              'por', u.full_name, 'fecha', k.created_at) order by k.created_at desc)
              from public.crm_inventory_corrections k left join public.crm_users u on u.id = k.created_by
             where k.ref = c.ref) as correcciones
      from public.inventory_catalog c
      left join public.inventory_incomplete i on i.ref = c.ref
     where (q = '' or lower(concat_ws(' ', c.ref, c.inmobiliaria, c.proyecto, c.unidad, c.distrito, c.direccion)) like '%' || q || '%')
       and (not p_incomplete or cardinality(coalesce(i.faltan, '{}')) > 0)
     order by c.inmobiliaria, c.proyecto, c.unidad
     limit 80) r), '[]'::json);
end $$;
revoke all on function public.crm_inventory_search(text, boolean) from public, anon;
grant execute on function public.crm_inventory_search(text, boolean) to authenticated;

-- Corrección manual. Campos: estacionamiento (n.º de espacios, 0 = no tiene), direccion (de todo el proyecto),
-- unidad, piso, precio, dormitorios, antiguedad (años), disponibilidad (vendida | no_disponible | disponible).
create or replace function public.crm_inventory_correct(p_ref text, p_field text, p_value text, p_reason text)
returns json language plpgsql security definer set search_path = '' as $$
declare
  v_user uuid := public.crm_current_user_id(); p record; c record; v text := btrim(coalesce(p_value, ''));
  why text := btrim(coalesce(p_reason, '')); old text; ov_field text; ov_value text;
begin
  if v_user is null then raise exception 'No autorizado'; end if;
  if v = '' then raise exception 'Falta el valor'; end if;
  if length(why) < 5 then raise exception 'Escribe el motivo (quién lo confirmó)'; end if;
  select * into p from public.inventory_properties where public_reference = p_ref;
  if not found then raise exception 'Unidad no encontrada'; end if;
  select * into c from public.inventory_catalog where ref = p_ref;

  if p_field = 'estacionamiento' then
    if v !~ '^\d$' then raise exception 'Estacionamiento: número de espacios (0 si no tiene)'; end if;
    old := c.estacionamiento;
    update public.inventory_properties set parking_spaces = v::int, updated_at = now() where property_id = p.property_id;
    ov_field := 'parking_spaces'; ov_value := v;
  elsif p_field = 'direccion' then
    old := c.direccion;
    insert into public.inventory_project_addresses(proyecto, direccion, fuente, updated_at)
    values (c.proyecto, v, 'asesor', now())
    on conflict (proyecto) do update set direccion = excluded.direccion, fuente = 'asesor', updated_at = now();
  elsif p_field in ('unidad', 'piso') then
    if v ~ '[.;]' then raise exception 'Sin puntos ni punto y coma'; end if;
    old := case when p_field = 'unidad' then c.unidad else c.piso end;
    update public.inventory_properties
       set public_description = case
             when p_field = 'unidad' and public_description ~ '; unidad [^.]*\.' then regexp_replace(public_description, '; unidad [^.]*\.', '; unidad ' || v || '.')
             when p_field = 'unidad' then regexp_replace(public_description, '^(Proyecto [^;]+);', '\1; unidad ' || v || '.')
             when public_description ~ 'Piso [^.]+\.' then regexp_replace(public_description, 'Piso [^.]+\.', 'Piso ' || v || '.')
             else public_description || ' Piso ' || v || '.' end,
           updated_at = now()
     where property_id = p.property_id;
  elsif p_field = 'precio' then
    if v !~ '^\d+(\.\d+)?$' then raise exception 'Precio: solo el número'; end if;
    old := c.precio::text;
    update public.inventory_properties set price_amount = v::numeric, updated_at = now() where property_id = p.property_id;
    ov_field := 'price_amount'; ov_value := v;
  elsif p_field = 'dormitorios' then
    if v !~ '^\d{1,2}$' then raise exception 'Dormitorios: número'; end if;
    old := c.dormitorios::text;
    update public.inventory_properties set bedrooms = v::int, updated_at = now() where property_id = p.property_id;
    ov_field := 'bedrooms'; ov_value := v;
  elsif p_field = 'antiguedad' then
    if v !~ '^\d{1,3}$' then raise exception 'Antigüedad: años'; end if;
    old := c.antiguedad;
    insert into public.inventory_unit_info as u (source_reference, building_age_years, age_label, updated_at)
    values (p.source_reference, v::int, case when v = '0' then 'Estreno' else 'Segundo uso (' || v || ' años)' end, now())
    on conflict (source_reference) do update set building_age_years = excluded.building_age_years, age_label = excluded.age_label, updated_at = now();
  elsif p_field = 'disponibilidad' then
    if v not in ('vendida', 'no_disponible', 'disponible') then raise exception 'Disponibilidad: vendida, no_disponible o disponible'; end if;
    old := p.lifecycle_state;
    ov_value := case v when 'vendida' then 'sold_rented' when 'no_disponible' then 'inactive' else 'active_confirmed' end;
    update public.inventory_properties set lifecycle_state = ov_value, updated_at = now() where property_id = p.property_id;
    ov_field := 'lifecycle_state';
  else
    raise exception 'Campo no válido: %', p_field;
  end if;

  -- Para que la próxima carga de listas no lo pise (mismo mecanismo que ya usa la carga semanal).
  if ov_field is not null then
    update public.inventory_overrides set value = ov_value, reason = why || ' (corregido en el CRM)', created_at = now()
     where source_reference = p.source_reference and field = ov_field;
    if not found and not (ov_field = 'lifecycle_state' and ov_value = 'active_confirmed') then
      insert into public.inventory_overrides(source_reference, field, value, reason, created_at)
      values (p.source_reference, ov_field, ov_value, why || ' (corregido en el CRM)', now());
    end if;
  end if;

  insert into public.crm_inventory_corrections(ref, source_reference, field, old_value, new_value, reason, created_by)
  values (p_ref, p.source_reference, p_field, old, v, why, v_user);
  return (select row_to_json(x) from (select ref, proyecto, unidad, piso, precio, dormitorios, estacionamiento, direccion, antiguedad
                                        from public.inventory_catalog where ref = p_ref) x);
end $$;
revoke all on function public.crm_inventory_correct(text, text, text, text) from public, anon;
grant execute on function public.crm_inventory_correct(text, text, text, text) to authenticated;

select 'listo' as resultado;
