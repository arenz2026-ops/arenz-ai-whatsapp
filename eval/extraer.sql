-- Extracción de SOLO LECTURA para la evaluación (eval/README.md). Cuatro consultas: guardar el resultado de cada una
-- como JSON en una carpeta fuera del repositorio (tiene datos personales) y correr
--   python -m eval.preparar --crudo ESA_CARPETA
-- El código de lead es un hash del teléfono: el mismo en cada extracción, sin el número.
-- Solo leads reales (crm_leads.is_test = false).

-- leads.json
select json_agg(x) from (
  select substr(md5(l.phone || ':creenzia-eval'), 1, 8) as lead, right(l.phone, 4) as fin,
         l.full_name as nombre_crm, l.full_name_source as fuente_nombre, l.opted_out, l.bot_paused, l.campaign_code,
         (select json_agg(json_build_object('source_id', r.source_id, 'headline', r.headline, 'ts', r.received_at)
                          order by r.received_at)
            from crm_ad_referrals r where r.phone = l.phone) as referidos,
         (select json_agg(json_build_object('tipo', h.request_type, 'estado', h.status, 'ts', h.created_at,
                                            'mensaje', h.request_message_id, 'ref', h.property_reference)
                          order by h.created_at)
            from handoff_requests h where h.phone = l.phone) as derivaciones,
         (select s.state - 'searches' from conversation_sessions s where s.phone = l.phone limit 1) as estado
    from crm_leads l
   where not coalesce(l.is_test, false)
     and exists (select 1 from conversation_messages m where m.phone = l.phone)
) x;

-- entrantes.json (con la observación que devolvió la IA ese día)
select json_agg(json_build_object('id', m.id, 'lead', substr(md5(m.phone || ':creenzia-eval'), 1, 8), 'ts', m.created_at,
                                  'clave', split_part(m.message_key, ':', 1), 'texto', m.content,
                                  'extraccion', m.extraction)
                order by m.phone, m.created_at)
  from conversation_messages m join crm_leads l using (phone)
 where not coalesce(l.is_test, false) and m.direction = 'inbound';

-- salientes.json (bot, seguimientos y mensajes de los asesores desde el CRM)
select json_agg(json_build_object('id', m.id, 'lead', substr(md5(m.phone || ':creenzia-eval'), 1, 8), 'ts', m.created_at,
                                  'clave', split_part(m.message_key, ':', 1), 'texto', m.content)
                order by m.phone, m.created_at)
  from conversation_messages m join crm_leads l using (phone)
 where not coalesce(l.is_test, false) and m.direction = 'outbound';

-- busquedas.json (criterios guardados: plazo, forma de pago…)
select json_agg(x) from (
  select substr(md5(s.phone || ':creenzia-eval'), 1, 8) as lead, s.search_id, s.created_at, s.updated_at, s.state
    from conversation_searches s join crm_leads l on l.phone = s.phone
   where not coalesce(l.is_test, false)
) x;

-- eval/inventario_universo.json se armó con los datos públicos de la unidad del anuncio (sin la tarjeta de Trello):
-- select json_build_object(
--   'propiedad', (select row_to_json(p) from (select <InventoryStore.property_fields> from inventory_properties
--                  where public_reference = 'C2-D5ACE8F77103') p),
--   'ad_facts', (select json_agg(row_to_json(f)) from inventory_ad_facts f),
--   'campanas', (select json_agg(row_to_json(c)) from crm_ad_campaigns c),
--   'media', (select json_agg(row_to_json(x)) from (select m.property_id, m.media_type, m.media_url,
--              m.approved_for_client, m.display_order from inventory_property_media m join inventory_properties p
--              using (property_id) where p.public_reference = 'C2-D5ACE8F77103' order by display_order) x),
--   'referidos', (select json_agg(row_to_json(r)) from (select distinct source_id, headline, body
--                  from crm_ad_referrals) r));
