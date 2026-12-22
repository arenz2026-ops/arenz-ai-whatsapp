-- Conexión del embudo de propietarios con el flipping de MI MINA (22/12/2026).
--
-- MI MINA corre en la laptop de Rildo y guarda los números del flipping (precio máximo, obra, margen). El CRM sólo
-- sabe qué propietario pasó a flipping, con qué código (FLIP-001…) y en qué estado. Una sola casa por dato:
-- personas en el CRM, números en MI MINA.
--
-- Sólo agrega: no cambia crm_owners, sus etapas, tareas, compradores ni el modo sombra del agente.
--   * crm_owner_flips: código y estado por propietario. El CRM la lee (RLS: usuarios del CRM); nadie la escribe
--     desde el navegador.
--   * crm_flip_access: la huella (sha256) de la llave de MI MINA. RLS activa y sin políticas: nadie la lee por la API.
--   * crm_flip_candidates(token) y crm_flip_mark(token, …): lo único que puede llamar MI MINA, con la clave pública
--     y su llave. Devuelven/escriben sólo datos del inmueble y el código: ni nombre, ni teléfono, ni dirección.
-- La llave vive sólo en la laptop (~/mi-mina/flipping/crm.json); aquí queda su huella. Cambiarla:
--   update public.crm_flip_access set token_sha256 = '<sha256 hex de la llave nueva>', created_at = now() where id = 1;

create table if not exists public.crm_owner_flips (
  owner_id uuid primary key references public.crm_owners(id) on delete cascade,
  flip_code text not null unique check (flip_code ~ '^FLIP-[0-9]{3,6}$'),
  status text not null default 'en_estudio' check (status in ('en_estudio', 'oferta', 'comprada', 'no_compra')),
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);
alter table public.crm_owner_flips enable row level security;
drop policy if exists crm_owner_flips_read on public.crm_owner_flips;
create policy crm_owner_flips_read on public.crm_owner_flips for select to authenticated
  using (public.crm_current_user_id() is not null);
revoke all on public.crm_owner_flips from anon;
revoke insert, update, delete, truncate on public.crm_owner_flips from authenticated;
grant select on public.crm_owner_flips to authenticated;

create table if not exists public.crm_flip_access (
  id int primary key check (id = 1),
  token_sha256 text not null check (token_sha256 ~ '^[0-9a-f]{64}$'),
  created_at timestamptz not null default now()
);
alter table public.crm_flip_access enable row level security;
revoke all on public.crm_flip_access from public, anon, authenticated;

create or replace function public.crm_flip_check(p_token text) returns void language plpgsql stable security definer
set search_path = '' as $$
begin
  if p_token is null or length(p_token) < 32 or not exists (select 1 from public.crm_flip_access a
      where a.token_sha256 = encode(sha256(convert_to(p_token, 'UTF8')), 'hex')) then
    raise exception 'No autorizado' using errcode = '42501';
  end if;
end $$;

-- Propietarios en «Posible compra directa», o que ya tienen código de flipping. Sólo el inmueble.
create or replace function public.crm_flip_candidates(p_token text) returns json language plpgsql stable
security definer set search_path = '' as $$
begin
  perform public.crm_flip_check(p_token);
  return coalesce((select json_agg(row_to_json(x) order by x.stage_changed_at desc) from (
    select o.id, o.stage_code, o.stage_changed_at, o.property_type, o.bedrooms, o.area_m2, o.floor, o.parking,
           o.building_age, o.district, o.asking_price, o.currency, o.is_test, f.flip_code, f.status as flip_status
    from public.crm_owners o left join public.crm_owner_flips f on f.owner_id = o.id
    where o.stage_code = 'compra_directa' or f.owner_id is not null) x), '[]'::json);
end $$;

-- MI MINA anota el código y el estado. El código de un propietario no cambia una vez puesto.
create or replace function public.crm_flip_mark(p_token text, p_owner_id uuid, p_flip_code text, p_status text)
returns json language plpgsql volatile security definer set search_path = '' as $$
declare r public.crm_owner_flips;
begin
  perform public.crm_flip_check(p_token);
  if not exists (select 1 from public.crm_owners o where o.id = p_owner_id
      and (o.stage_code = 'compra_directa' or exists (select 1 from public.crm_owner_flips f where f.owner_id = o.id))) then
    raise exception 'Ese propietario no está en «Posible compra directa»';
  end if;
  insert into public.crm_owner_flips as f (owner_id, flip_code, status) values (p_owner_id, p_flip_code, p_status)
  on conflict (owner_id) do update set status = excluded.status, updated_at = now()
    where f.flip_code = excluded.flip_code
  returning * into r;
  if r.owner_id is null then raise exception 'Ese propietario ya tiene otro código de flipping'; end if;
  return json_build_object('owner_id', r.owner_id, 'flip_code', r.flip_code, 'status', r.status, 'updated_at', r.updated_at);
end $$;

revoke all on function public.crm_flip_check(text) from public, anon, authenticated;
revoke all on function public.crm_flip_candidates(text) from public, authenticated;
revoke all on function public.crm_flip_mark(text, uuid, text, text) from public, authenticated;
grant execute on function public.crm_flip_candidates(text) to anon;
grant execute on function public.crm_flip_mark(text, uuid, text, text) to anon;

-- Volver atrás (no toca propietarios): drop function public.crm_flip_mark(text, uuid, text, text);
--   drop function public.crm_flip_candidates(text); drop function public.crm_flip_check(text);
--   drop table public.crm_flip_access; drop table public.crm_owner_flips;
