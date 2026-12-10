-- Lo mínimo de Supabase y del CRM para probar funciones del CRM en un PostgreSQL local vacío (tests/test_crm_sombra.py).
-- Las dos funciones del CRM son copia de las de producción.
create role anon nologin;
create role authenticated nologin;
create schema auth;
-- Como en Supabase: el usuario de la sesión sale de request.jwt.claims.
create function auth.uid() returns uuid language sql stable as $$
  select nullif(current_setting('request.jwt.claims', true)::jsonb->>'sub', '')::uuid $$;
create table public.crm_users (id uuid primary key default gen_random_uuid(), auth_user_id uuid, full_name text not null,
  email text, role text not null, active boolean not null default true, created_at timestamptz not null default now());
create table public.crm_leads (id uuid primary key default gen_random_uuid(), phone text not null, full_name text,
  created_at timestamptz not null default now());
create table public.conversation_messages (id uuid primary key default gen_random_uuid(), phone text not null,
  message_key text not null, direction text not null, content text not null, extraction jsonb,
  created_at timestamptz not null default now());
create function public.crm_current_user_id() returns uuid language sql stable security definer set search_path = '' as $$
  select id from public.crm_users where auth_user_id = auth.uid() and active limit 1 $$;
create function public.crm_is_admin() returns boolean language sql stable security definer set search_path = '' as $$
  select exists (select 1 from public.crm_users where auth_user_id = auth.uid() and active and role = 'admin') $$;
grant usage on schema public, auth to anon, authenticated;
