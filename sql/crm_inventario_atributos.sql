-- Aplicado en Supabase el 10/12/2026.
-- Inventario · datos verificados por unidad (cocina, vista, balcón…) por encima del texto del anuncio (10/12/2026)
-- Caso Jr. Universo 305 (C2-D5ACE8F77103): Carmen preguntó si la cocina está separada de la sala y el bot respondió
-- «Cocina cerrada y con muebles», línea del anuncio A1. En realidad la cocina tiene puerta desde el pasillo y un
-- mostrador con vista a la sala: no es un ambiente totalmente cerrado.
-- Ahora cada unidad puede tener datos verificados por ambiente. El bot (app.InventoryStore.ad_facts) los pone primero
-- y quita las líneas del anuncio sobre el mismo ambiente. Se cargan desde el CRM (Inventario → Corregir → «Cocina»…).

create table if not exists public.inventory_unit_attributes (
  public_reference text not null,
  attribute text not null,
  sentence text not null,
  reason text not null,
  verified_by uuid references public.crm_users(id),
  updated_at timestamptz not null default now(),
  primary key (public_reference, attribute)
);
alter table public.inventory_unit_attributes enable row level security;
do $$ begin
  if not exists (select 1 from pg_policies where schemaname = 'public' and tablename = 'inventory_unit_attributes'
                  and policyname = 'inventory_unit_attributes_read') then
    create policy inventory_unit_attributes_read on public.inventory_unit_attributes
      for select to authenticated using (public.crm_current_user_id() is not null);
  end if;
end $$;
grant select on public.inventory_unit_attributes to authenticated;

-- Jr. Universo 305: la cocina, tal como la confirmó el asesor (nota del 10/12).
insert into public.inventory_unit_attributes(public_reference, attribute, sentence, reason)
values ('C2-D5ACE8F77103', 'cocina',
        'La cocina es independiente, con puerta desde el pasillo y muebles altos y bajos, y tiene un mostrador con vista hacia la sala: no es un ambiente totalmente cerrado.',
        'Confirmado por el asesor el 10/12/2026 al aclarar la consulta de un cliente (el anuncio decía «cocina cerrada»).')
on conflict (public_reference, attribute) do update set sentence = excluded.sentence, reason = excluded.reason, updated_at = now();

-- El anuncio A1 también se corrige, para que ninguna vía vuelva a decir «cocina cerrada».
update public.inventory_ad_facts
   set facts = replace(facts, 'Cocina cerrada y con muebles.', 'Cocina independiente con puerta desde el pasillo, mostrador con vista a la sala y muebles altos y bajos.')
 where public_reference = 'C2-D5ACE8F77103' and facts like '%Cocina cerrada y con muebles.%';

-- CRM: «Corregir» acepta también datos verificados (campo 'atributo:<ambiente>') y la búsqueda los muestra.
create or replace function public.crm_inventory_set_attribute(p_ref text, p_attribute text, p_sentence text, p_reason text)
returns json language plpgsql security definer set search_path = '' as $$
declare v_user uuid := public.crm_current_user_id(); v_src text; old text;
  a text := lower(btrim(coalesce(p_attribute, ''))); v text := btrim(coalesce(p_sentence, '')); why text := btrim(coalesce(p_reason, ''));
begin
  if v_user is null then raise exception 'No autorizado'; end if;
  if a !~ '^[a-z_]{3,30}$' then raise exception 'Ambiente no válido'; end if;
  if length(why) < 5 then raise exception 'Escribe el motivo (quién lo confirmó)'; end if;
  select source_reference into v_src from public.inventory_properties where public_reference = p_ref;
  if v_src is null then raise exception 'Unidad no encontrada'; end if;
  select sentence into old from public.inventory_unit_attributes where public_reference = p_ref and attribute = a;
  if v = '' then
    delete from public.inventory_unit_attributes where public_reference = p_ref and attribute = a;
  else
    if length(v) < 10 then raise exception 'Describe el ambiente en una frase completa'; end if;
    insert into public.inventory_unit_attributes(public_reference, attribute, sentence, reason, verified_by)
    values (p_ref, a, v, why, v_user)
    on conflict (public_reference, attribute) do update set sentence = excluded.sentence, reason = excluded.reason,
           verified_by = excluded.verified_by, updated_at = now();
  end if;
  insert into public.crm_inventory_corrections(ref, source_reference, field, old_value, new_value, reason, created_by)
  values (p_ref, v_src, 'atributo:' || a, old, coalesce(nullif(v, ''), '(sin dato verificado)'), why, v_user);
  return (select coalesce(json_object_agg(attribute, sentence), '{}'::json) from public.inventory_unit_attributes where public_reference = p_ref);
end $$;
revoke all on function public.crm_inventory_set_attribute(text, text, text, text) from public, anon;
grant execute on function public.crm_inventory_set_attribute(text, text, text, text) to authenticated;

create or replace function public.crm_inventory_attributes(p_ref text) returns json
language sql stable security definer set search_path = '' as $$
  select case when public.crm_current_user_id() is null then null
              else coalesce((select json_object_agg(attribute, sentence) from public.inventory_unit_attributes where public_reference = p_ref), '{}'::json) end;
$$;
revoke all on function public.crm_inventory_attributes(text) from public, anon;
grant execute on function public.crm_inventory_attributes(text) to authenticated;

select 'listo' as resultado,
       (select sentence from public.inventory_unit_attributes where public_reference = 'C2-D5ACE8F77103' and attribute = 'cocina') as cocina_universo;
