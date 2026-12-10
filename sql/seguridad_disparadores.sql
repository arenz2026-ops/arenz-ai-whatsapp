-- Seguridad · funciones de disparador que se podían llamar por la API (10/12/2026). SIN APLICAR: se aplica con la
-- confirmación de Rildo. Es idempotente y no cambia ningún dato.
--
-- El revisor de seguridad de Supabase avisaba que anon (sin sesión) y authenticated podían ejecutar tres funciones
-- SECURITY DEFINER por /rest/v1/rpc. Son funciones de disparador: PostgreSQL no deja llamarlas fuera de un disparador,
-- así que el riesgo real era nulo, pero el resto del repositorio ya les quita el permiso a sus funciones internas y a
-- estas tres se les pasó. Un disparador sigue funcionando sin ese permiso: PostgreSQL no lo revisa al dispararlo.
-- Los .sql de origen ya traen el mismo revoke, así que volver a correrlos no devuelve el permiso.
revoke all on function public.crm_qual_enqueue_trg() from public, anon, authenticated;
revoke all on function public.lead_profiles_qualification_history() from public, anon, authenticated;
revoke all on function public.inventory_link_trello_trg() from public, anon, authenticated;

-- Comprobación: debe dar tres filas con false, false.
select p.proname,
       has_function_privilege('anon', p.oid, 'execute') as anon_puede,
       has_function_privilege('authenticated', p.oid, 'execute') as authenticated_puede
  from pg_proc p join pg_namespace n on n.oid = p.pronamespace
 where n.nspname = 'public'
   and p.proname in ('crm_qual_enqueue_trg', 'lead_profiles_qualification_history', 'inventory_link_trello_trg');
