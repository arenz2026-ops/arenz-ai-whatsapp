-- Pruebas de sql/crm_sombra_revision.sql en un PostgreSQL local (tests/test_crm_sombra.py), con datos ficticios.
-- Corre después de tests/sql/crm_base.sql, de la tabla de sql/agente_sombra.sql y de sql/crm_sombra_revision.sql.
\set ON_ERROR_STOP 1
-- Datos: un administrador, una asesora, un lead con conversación y cuatro turnos de la sombra.
insert into public.crm_users(id, auth_user_id, full_name, role) values
  ('00000000-0000-0000-0000-0000000000a1', '00000000-0000-0000-0000-00000000aaa1', 'Admin Prueba', 'admin'),
  ('00000000-0000-0000-0000-0000000000b1', '00000000-0000-0000-0000-00000000bbb1', 'Asesora Prueba', 'advisor');
insert into public.crm_leads(id, phone, full_name) values ('00000000-0000-0000-0000-0000000000c1', '51900000001', 'Cliente Prueba');
insert into public.conversation_messages(phone, message_key, direction, content, created_at) values
  ('51900000001', 'in:w0', 'inbound',  'Hola, vi el anuncio',             '2026-12-10 10:00:00+00'),
  ('51900000001', 'out:1', 'outbound', '¿me podrías indicar tu nombre?',  '2026-12-10 10:00:01+00'),
  ('51900000001', 'in:w1', 'inbound',  'Soy Ana',                          '2026-12-10 10:01:00+00'),
  ('51900000001', 'out:2', 'outbound', 'Respuesta v1 al turno w1',         '2026-12-10 10:01:01+00'),
  ('51900000001', 'in:w2', 'inbound',  '¿Tiene cochera?',                  '2026-12-10 10:02:00+00'),
  ('51900000001', 'out:3', 'outbound', 'Respuesta v1 al turno w2',         '2026-12-10 10:02:01+00');
insert into public.agente_sombra(message_id, phone, recibido_at, entrada, v1, procesado_at, resultado, origen, motivo, modelo, costo_usd, segundos, intentos) values
  ('w1', '51900000001', '2026-12-10 10:01:02+00', '{"texto":"Soy Ana"}', '{"texto":"Respuesta v1 al turno w1","fotos":3}', now(),
   '{"texto":"Gracias Ana","fotos":[{"referencia":"C2-X","url":"u"}],"guardas":[],"juez":{"veredicto":"igual","motivo":"parecidas"}}', 'agente', null, 'claude-haiku-5-5', 0.001, 4.2, 1),
  ('w2', '51900000001', '2026-12-10 10:02:02+00', '{"texto":"¿Tiene cochera?"}', '{"texto":"Respuesta v1 al turno w2","fotos":0}', now(),
   '{"texto":"Sí tiene cochera","fotos":[],"guardas":[],"juez":{"veredicto":"violacion","motivo":"afirma un dato"}}', 'agente', null, 'claude-haiku-5-5', 0.001, 5.0, 1),
  ('w3', '51900000001', '2026-12-10 10:03:02+00', '{"texto":"ok"}', '{"texto":"v1","fotos":0}', now(),
   '{"texto":"","fotos":[],"guardas":["G3:cifra"]}', 'v1', 'guardas', 'claude-haiku-5-5', 0.002, 6.0, 1),
  ('w4', '51900000001', '2026-12-10 10:04:02+00', '{"texto":"hola?"}', '{"texto":"v1","fotos":0}', null, null, null, null, null, null, null, 3);
update public.agente_sombra set ultimo_error = 'timeout' where message_id = 'w4';

set role authenticated;
-- 1. Sin permiso: la asesora y alguien sin usuario del CRM.
select set_config('request.jwt.claims', '{"sub":"00000000-0000-0000-0000-00000000bbb1"}', false);
do $$ begin perform public.crm_shadow_list(); raise exception 'FALLA: la asesora pudo listar';
exception when others then if sqlerrm <> 'Solo el administrador' then raise; end if; end $$;
do $$ begin perform public.crm_shadow_review('w1', 'igual'); raise exception 'FALLA: la asesora pudo revisar';
exception when others then if sqlerrm <> 'Solo el administrador' then raise; end if; end $$;
do $$ begin perform 1 from public.agente_sombra; raise exception 'FALLA: authenticated lee agente_sombra';
exception when insufficient_privilege then null; end $$;
select set_config('request.jwt.claims', '{}', false);
do $$ begin perform public.crm_shadow_list(); raise exception 'FALLA: sin usuario pudo listar';
exception when others then if sqlerrm <> 'Solo el administrador' then raise; end if; end $$;
reset role;
set role anon;
do $$ begin perform public.crm_shadow_list(); raise exception 'FALLA: anon pudo llamar';
exception when insufficient_privilege then null; end $$;
reset role;

-- 2. El administrador: pendientes, en orden (juez violación, luego guardas, luego el resto), con contexto correcto.
set role authenticated;
select set_config('request.jwt.claims', '{"sub":"00000000-0000-0000-0000-00000000aaa1"}', false);
do $$
declare r json := public.crm_shadow_list('pendientes'); t json := r->'turnos';
begin
  if json_array_length(t) <> 3 then raise exception 'FALLA: pendientes = %', json_array_length(t); end if;
  if t->0->>'message_id' <> 'w2' or t->1->>'message_id' <> 'w3' or t->2->>'message_id' <> 'w1' then
    raise exception 'FALLA: orden % % %', t->0->>'message_id', t->1->>'message_id', t->2->>'message_id'; end if;
  -- El contexto de w2 llega hasta la respuesta de la v1 a w1, sin el mensaje ni la respuesta del turno w2.
  if json_array_length(t->0->'contexto') <> 4 or t->0->'contexto'->3->>'texto' <> 'Respuesta v1 al turno w1' then
    raise exception 'FALLA: contexto de w2 = %', t->0->'contexto'; end if;
  if t->0->>'telefono_fin' <> '0001' or t->0->>'lead_nombre' <> 'Cliente Prueba' then raise exception 'FALLA: lead %', t->0; end if;
  if (t->2->>'agente_fotos')::int <> 1 or (t->2->>'v1_fotos')::int <> 3 then raise exception 'FALLA: fotos %', t->2; end if;
  if (r->'resumen'->>'turnos')::int <> 4 or (r->'resumen'->>'fallidos')::int <> 1 or (r->'resumen'->>'pendientes')::int <> 3
     or (r->'resumen'->>'respaldo_pct')::numeric <> 33.3 then raise exception 'FALLA: resumen %', r->'resumen'; end if;
  if json_array_length(public.crm_shadow_list('fallidos')->'turnos') <> 1 then raise exception 'FALLA: fallidos'; end if;
  if json_array_length(public.crm_shadow_list('todos', 2)->'turnos') <> 2 then raise exception 'FALLA: límite'; end if;
end $$;
do $$ begin perform public.crm_shadow_list('otro'); raise exception 'FALLA: filtro raro aceptado';
exception when others then if sqlerrm not like 'Filtro no válido%' then raise; end if; end $$;

-- 3. Revisar: una violación pide nota; queda la fecha y quién; sale de pendientes y entra en revisados.
do $$ begin perform public.crm_shadow_review('w2', 'violacion', ''); raise exception 'FALLA: violación sin nota';
exception when others then if sqlerrm not like 'Una violación necesita una nota%' then raise; end if; end $$;
do $$ begin perform public.crm_shadow_review('w2', 'genial'); raise exception 'FALLA: revisión rara aceptada';
exception when others then if sqlerrm not like 'Revisión no válida%' then raise; end if; end $$;
do $$ begin perform public.crm_shadow_review('w4', 'igual'); raise exception 'FALLA: revisó un turno sin procesar';
exception when others then if sqlerrm <> 'Turno no encontrado o sin procesar' then raise; end if; end $$;
do $$
declare r json := public.crm_shadow_review('w2', 'violacion', '  Afirma que tiene cochera  ');
begin
  if r->>'revision' <> 'violacion' or r->>'revision_nota' <> 'Afirma que tiene cochera' or r->>'revisado_at' is null then
    raise exception 'FALLA: revisión %', r; end if;
  perform public.crm_shadow_review('w1', 'igual');
  r := public.crm_shadow_list('revisados');
  if json_array_length(r->'turnos') <> 2 or r->'turnos'->0->>'revisado_por' <> 'Admin Prueba' then raise exception 'FALLA: revisados %', r; end if;
  if (r->'resumen'->>'violaciones')::int <> 1 or (r->'resumen'->>'igual_o_mejor_pct')::numeric <> 50.0 then
    raise exception 'FALLA: resumen tras revisar %', r->'resumen'; end if;
  if json_array_length(public.crm_shadow_list()->'turnos') <> 1 then raise exception 'FALLA: pendientes tras revisar'; end if;
  -- Deshacer: borra revisión, nota, fecha y revisor.
  r := public.crm_shadow_review('w1', null, 'nota que no queda');
  if r->>'revision' is not null or r->>'revision_nota' is not null or r->>'revisado_at' is not null then raise exception 'FALLA: deshacer %', r; end if;
end $$;
reset role;
select case when (select revisado_por from public.agente_sombra where message_id = 'w2') = '00000000-0000-0000-0000-0000000000a1'
             and (select revisado_por from public.agente_sombra where message_id = 'w1') is null
            then 'TODAS LAS PRUEBAS PASARON' else 'FALLA: revisado_por' end as resultado;
