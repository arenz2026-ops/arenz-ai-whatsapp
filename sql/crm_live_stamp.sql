-- 07/12: «sello» de cambios para el vigilante del CRM. Una sola consulta liviana dice cuándo cambió por última vez cada
-- tabla que mira la pantalla; si el sello cambia, el CRM se actualiza aunque el tiempo real (Realtime) haya quedado
-- conectado pero sin entregar avisos. Aplicado como `crm_live_stamp`.
create or replace function public.crm_live_stamp()
returns json language plpgsql stable security definer set search_path = '' as $$
begin
  if public.crm_current_user_id() is null then raise exception 'No autorizado'; end if;
  return json_build_object(
    'leads',    (select max(updated_at) from public.crm_leads),
    'tasks',    (select greatest(max(updated_at), max(created_at), max(done_at)) from public.crm_tasks),
    'notes',    (select greatest(max(created_at), max(updated_at)) from public.crm_notes),
    'touches',  (select max(created_at) from public.crm_touches),
    'profiles', (select max(updated_at) from public.lead_profiles),
    'messages', (select max(created_at) from public.conversation_messages),
    'counts',   (select count(*) from public.crm_leads)::text || '/' || (select count(*) from public.crm_tasks)::text || '/' ||
                (select count(*) from public.crm_notes)::text || '/' || (select count(*) from public.crm_touches)::text);
end $$;
revoke all on function public.crm_live_stamp() from public, anon;
grant execute on function public.crm_live_stamp() to authenticated;
