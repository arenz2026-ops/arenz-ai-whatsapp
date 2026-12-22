-- Agente de propietarios (agente/propietarios.py). Requiere sql/crm_propietarios.sql.
-- Es aditivo: no toca crm_leads, conversation_messages ni whatsapp_connection. Sus mensajes van en una tabla propia porque
-- cada teléfono que aparece en conversation_messages se vuelve comprador en el CRM.

alter table public.crm_owners add column if not exists agent_paused boolean not null default false;
alter table public.crm_owners add column if not exists agent_state jsonb not null default '{}'::jsonb;

create table if not exists public.crm_owner_messages (
  id bigint generated always as identity primary key,
  owner_id uuid not null references public.crm_owners(id) on delete cascade,
  author text not null check (author in ('propietario', 'agente', 'persona')),
  body text not null, message_key text not null unique,
  delivery_state text check (delivery_state in ('enviado', 'fallido')),
  trace jsonb,                                   -- modelo, tokens, costo y guardas del turno del agente
  created_at timestamptz not null default now());
create index if not exists crm_owner_messages_owner on public.crm_owner_messages(owner_id, created_at desc, id desc);

-- El número propio de captación. Aparte de whatsapp_connection, para que conectarlo no reemplace el de compradores.
create table if not exists public.whatsapp_owner_connection (
  id integer primary key default 1 check (id = 1), waba_id text not null, phone_number_id text not null,
  access_token text not null, business_id text, connected_at timestamptz not null default now());

alter table public.crm_owner_messages enable row level security;
alter table public.whatsapp_owner_connection enable row level security;
revoke all on public.crm_owner_messages, public.whatsapp_owner_connection from anon, authenticated;
grant select on public.crm_owner_messages to authenticated;
drop policy if exists crm_owner_messages_read on public.crm_owner_messages;
create policy crm_owner_messages_read on public.crm_owner_messages for select to authenticated using (public.crm_current_user_id() is not null);
grant select, insert, update on public.crm_owner_messages, public.whatsapp_owner_connection to service_role;
grant select, insert, update on public.crm_owners to service_role;
grant select, insert on public.crm_owner_notes to service_role;
grant execute on function public.crm_owner_match_rows(uuid) to service_role;

-- Volver atrás: drop table crm_owner_messages, whatsapp_owner_connection;
--   alter table crm_owners drop column agent_paused, drop column agent_state;
