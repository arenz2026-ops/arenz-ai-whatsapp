-- 05/12: el nombre que el bot capta en el chat (conversation_sessions.state->>'customer_name') pasa a
-- crm_leads.full_name. Antes no lo copiaba nada: Sheyla Chirinos y María Guevara dieron su nombre, el bot lo guardó
-- y la ficha del CRM quedó solo con el número hasta que un asesor lo escribió a mano.
-- Nunca pisa un nombre ya cargado (solo si full_name está vacío) y solo copia nombres con letras y espacios.
-- Aplicado en Supabase el 06/12 (migración crm_nombre_desde_bot), tras la confirmación de ARENZ.
do $$
declare d text; n text;
begin
  d := pg_get_functiondef('public.crm_sync_phone'::regproc);
  n := replace(d,
    $a$  perform public.crm_assign_campaign(v_lead.id, p_phone);$a$,
    $a$  update public.crm_leads c set full_name = btrim(s.state->>'customer_name')
  from public.conversation_sessions s
  where c.id = v_lead.id and s.phone = p_phone
    and coalesce(btrim(c.full_name), '') = ''
    and btrim(s.state->>'customer_name') ~ '^[A-Za-zÁÉÍÓÚÜÑáéíóúüñ'' .-]{2,60}$';

  perform public.crm_assign_campaign(v_lead.id, p_phone);$a$);
  if n = d or position('customer_name' in n) = 0 then
    raise exception 'crm_sync_phone: el fragmento esperado no se encontró';
  end if;
  execute n;
end $$;
