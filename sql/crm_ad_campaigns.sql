-- 03/12: campañas de anuncios con guion propio. El lead que llega por el anuncio de una unidad con campaña activa sigue
-- el guion pedido por ARENZ: nombre -> ficha y fotos (precisando que no tiene estacionamiento) -> ¿se adapta a lo que
-- necesitas? -> ¿para cuándo? -> ¿crédito o contado? -> visita. Sin campaña activa: flujo normal de anuncios.
create table if not exists public.crm_ad_campaigns (
  public_reference text primary key,
  name text not null,
  active boolean not null default true,
  created_at timestamptz not null default now()
);
alter table public.crm_ad_campaigns enable row level security;

insert into public.crm_ad_campaigns (public_reference, name) values ('C2-D5ACE8F77103', 'Universo Chorrillos (A1, A2, A3)')
on conflict (public_reference) do update set active = true;

-- Precisiones de ARENZ para el Universo (van primero en las respuestas: ad_code 'A0').
insert into public.inventory_ad_facts (public_reference, ad_code, ad_name, facts) values
('C2-D5ACE8F77103', 'A0', 'Precisiones de ARENZ', 'No viene amoblado.
No tiene estacionamiento.')
on conflict (public_reference, ad_code) do update set facts = excluded.facts;

-- Al terminar la campaña (vuelve el flujo normal):
-- update public.crm_ad_campaigns set active = false where public_reference = 'C2-D5ACE8F77103';
