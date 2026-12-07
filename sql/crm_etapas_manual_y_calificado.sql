-- 07/12: cambios de etapa desde el CRM y paso automático a «Calificado». Aplicado como `crm_etapas_manual_y_calificado`.

-- 1) El historial de etapas lo escribe un trigger, pero corría con los permisos del usuario del CRM y la tabla
--    crm_stage_history no le deja insertar (RLS): todo cambio de etapa hecho a mano fallaba con «permission denied».
--    Ahora el trigger escribe el historial como sistema (sigue registrando quién hizo el cambio).
alter function public.crm_leads_stage_change() security definer;
revoke all on function public.crm_leads_stage_change() from public, anon, authenticated;

-- 2) Filtro de los 5 completo (misma regla que la etiqueta «Filtro n/5» del CRM, incluidos los nombres alternativos
--    como «detalle»). QUÉ: operación y dormitorios; DÓNDE: distritos; CUÁNTO: presupuesto; CÓMO: forma de pago,
--    banco, estado del crédito o detalle; CUÁNDO: plazo o detalle.
create or replace function public.crm_q_score(q jsonb)
returns int language sql immutable set search_path = '' as $$
  select (case when coalesce(q->'que'->>'operation', q->'que'->>'operacion', '') <> ''
                and coalesce(q->'que'->>'bedrooms', q->'que'->>'dormitorios', '') <> '' then 1 else 0 end)
       + (case when coalesce(jsonb_array_length(case when jsonb_typeof(q->'donde'->'districts') = 'array' then q->'donde'->'districts' end), 0) > 0
                or coalesce(q->'donde'->>'distrito', q->'donde'->>'distritos', '') <> '' then 1 else 0 end)
       + (case when coalesce(q->'cuanto'->>'budget_max', q->'cuanto'->>'budget_min', q->'cuanto'->>'max', q->'cuanto'->>'min',
                             q->'cuanto'->>'presupuesto', '') <> '' then 1 else 0 end)
       + (case when coalesce(nullif(q->'como'->>'payment_method', ''), nullif(q->'como'->>'credit_status', ''), nullif(q->'como'->>'bank', ''),
                             nullif(q->'como'->>'notes', ''), nullif(q->'como'->>'detalle', ''), nullif(q->'como'->>'forma_pago', ''), '') <> '' then 1 else 0 end)
       + (case when coalesce(nullif(q->'cuando'->>'purchase_timeline', ''), nullif(q->'cuando'->>'notes', ''), nullif(q->'cuando'->>'detalle', ''),
                             nullif(q->'cuando'->>'plazo', ''), '') <> '' then 1 else 0 end)
$$;

-- 3) Etapa que calcula el bot: además de cuando el bot termina la calificación, pasa a «Calificado» cuando el filtro de
--    los 5 está completo (aunque lo haya completado el asesor por llamada). crm_sync_phone solo avanza etapas del bot.
create or replace function public.crm_bot_stage(p_phone text)
returns text language sql stable security definer set search_path = '' as $function$
  select case
    when exists (select 1 from public.handoff_requests h where h.phone = p_phone and h.status in ('pending','assigned')) then 'pidio_asesor'
    when exists (select 1 from public.inventory_query_results r
                   join public.inventory_query_log l on l.query_id = r.query_id
                   join public.conversation_searches s on s.search_id = l.search_id
                  where s.phone = p_phone and r.presented_to_client) then 'opciones_enviadas'
    when (select stage from public.conversation_sessions where phone = p_phone) = 'qualified' then 'calificado'
    when public.crm_q_score((select conversation->'qualification' from public.lead_profiles where phone = p_phone)) = 5 then 'calificado'
    when (select stage from public.conversation_sessions where phone = p_phone) is not null then 'en_calificacion'
    else 'nuevo' end
$function$;
