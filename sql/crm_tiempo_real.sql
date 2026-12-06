-- CRM CREENZIA en tiempo real (Supabase Realtime, postgres_changes). Aplicado como `crm_tiempo_real`.
-- 1) Las tablas que mira la pantalla entran en la publicación supabase_realtime.
-- 2) Realtime respeta RLS: los usuarios del CRM ya ven estos datos en la ficha (crm_lead_detail), pero conversation_messages
--    y lead_profiles no tenían política de lectura y sus cambios no les llegarían. Se agrega solo lectura para usuarios del
--    CRM (crm_current_user_id() no nulo); nadie más (anon) puede leerlas.
do $$
declare t text;
begin
  foreach t in array array['crm_leads','crm_tasks','crm_notes','crm_touches','lead_profiles','conversation_messages'] loop
    if not exists (select 1 from pg_publication_tables where pubname = 'supabase_realtime' and schemaname = 'public' and tablename = t) then
      execute format('alter publication supabase_realtime add table public.%I', t);
    end if;
  end loop;
end $$;

drop policy if exists crm_conversation_messages_read on public.conversation_messages;
create policy crm_conversation_messages_read on public.conversation_messages for select to authenticated
  using (public.crm_current_user_id() is not null);

drop policy if exists crm_lead_profiles_read on public.lead_profiles;
create policy crm_lead_profiles_read on public.lead_profiles for select to authenticated
  using (public.crm_current_user_id() is not null);
