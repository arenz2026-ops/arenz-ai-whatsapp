-- 02/12: lo que dice cada anuncio de una unidad, aprobado por ARENZ. El lead ya lo vio: el bot lo usa para conversar
-- (mantenimiento, Bono MiVivienda/AFP, piso, amoblado virtual, cercanías…) y para la ficha, sin volver a preguntarle.
-- Una línea por dato. Las líneas con precio de venta se ignoran: el precio sale siempre del inventario.
create table if not exists public.inventory_ad_facts (
  id bigint generated always as identity primary key,
  public_reference text not null,
  ad_code text not null,
  ad_name text,
  facts text not null,
  active boolean not null default true,
  created_at timestamptz not null default now(),
  unique (public_reference, ad_code)
);
alter table public.inventory_ad_facts enable row level security;

-- Anuncios del Universo (Jr. Universo 305, Chorrillos), cargados el 02/12: A1 video «Listo para mudarte»,
-- A2 imagen, A3 video «3 razones». Para un anuncio nuevo: insertar una fila con su public_reference.
-- Para retirar uno: update inventory_ad_facts set active = false where public_reference = '…' and ad_code = '…';
