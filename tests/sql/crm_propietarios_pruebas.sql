-- Pruebas de sql/crm_propietarios.sql en un PostgreSQL local (tests/test_crm_propietarios.py), con datos ficticios.
\set ON_ERROR_STOP 1
insert into public.crm_users(id, auth_user_id, full_name, role) values
  ('00000000-0000-0000-0000-0000000000a1', '00000000-0000-0000-0000-00000000aaa1', 'Admin Prueba', 'admin');
insert into public.crm_leads(id, phone, full_name, stage_code) values
  ('00000000-0000-0000-0000-0000000000c1', '51900000001', 'Calza', 'calificado'),
  ('00000000-0000-0000-0000-0000000000c2', '51900000002', 'Casi', 'calificado'),
  ('00000000-0000-0000-0000-0000000000c3', '51900000003', 'Lejos', 'calificado'),
  ('00000000-0000-0000-0000-0000000000c4', '51900000004', 'Cerrado', 'cerrado_perdido'),
  ('00000000-0000-0000-0000-0000000000c5', '51900000005', 'Sin tope', 'calificado'),
  ('00000000-0000-0000-0000-0000000000c6', '51900000006', 'Mas dormitorios', 'calificado');
insert into public.crm_active_searches(lead_id, status, operation, property_type, district_keys, bedrooms, budget_max, currency, parking_required) values
  ('00000000-0000-0000-0000-0000000000c1', 'activa', 'compra', 'departamento', '{chorrillos,surco}', 3, 350000, 'PEN', true),
  ('00000000-0000-0000-0000-0000000000c2', 'activa', 'compra', 'apartment', '{chorrillos}', 2, 320000, 'PEN', false),
  ('00000000-0000-0000-0000-0000000000c3', 'activa', 'compra', 'departamento', '{chorrillos}', 3, 200000, 'PEN', false),
  ('00000000-0000-0000-0000-0000000000c4', 'activa', 'compra', 'departamento', '{chorrillos}', 3, 900000, 'PEN', false),
  ('00000000-0000-0000-0000-0000000000c5', 'activa', 'compra', 'departamento', '{chorrillos}', 3, null, 'PEN', false),
  ('00000000-0000-0000-0000-0000000000c6', 'activa', 'compra', 'departamento', '{chorrillos}', 4, 900000, 'PEN', false);
insert into public.crm_tasks(lead_id, title) values ('00000000-0000-0000-0000-0000000000c1', 'Llamar (cliente)');

set role anon;
do $$ begin perform public.crm_owner_board(); raise exception 'FALLA: anon llama'; exception when insufficient_privilege then null; end $$;
do $$ begin perform 1 from public.crm_owners; raise exception 'FALLA: anon lee'; exception when insufficient_privilege then null; end $$;
reset role;
set role authenticated;
select set_config('request.jwt.claims', '{}', false);
do $$ begin perform public.crm_owner_board(); raise exception 'FALLA: sin usuario'; exception when others then if sqlerrm <> 'No autorizado' then raise; end if; end $$;
do $$ begin insert into public.crm_owners(full_name) values ('x'); raise exception 'FALLA: sin usuario inserta'; exception when insufficient_privilege then null; end $$;
select set_config('request.jwt.claims', '{"sub":"00000000-0000-0000-0000-00000000aaa1"}', false);

insert into public.crm_owners(id, full_name, district, bedrooms, parking, asking_price) values
  ('00000000-0000-0000-0000-0000000000d1', 'Dueño Prueba', 'Chorrillos', 3, true, 340000);
do $$ declare o public.crm_owners; t public.crm_tasks; n int; j json; begin
  select * into o from public.crm_owners;
  assert o.district_key = 'chorrillos' and o.assigned_to is not null and o.auto_task_id is not null, 'alta';
  select * into t from public.crm_tasks where id = o.auto_task_id;
  assert t.title = 'Hacer el primer contacto con Dueño Prueba (cliente)' and t.lead_id is null, t.title;
  assert extract(hour from t.due_at at time zone 'America/Lima') between 9 and 18, 'hora hábil';
  j := public.crm_owner_matches(o.id);
  assert (select string_agg(x->>'full_name' || ':' || (x->>'fit'), ',') from json_array_elements(j) x) = 'Calza:calza,Casi:casi,Sin tope:confirmar', j::text;
  assert (public.crm_owner_board()->0->>'fits')::int = 1 and (public.crm_owner_board()->0->>'near')::int = 2, 'conteo';

  update public.crm_owners set stage_code = 'permiso_pedido';
  select * into o from public.crm_owners;
  assert o.permission = 'pedido' and o.permission_at is not null and o.auto_task_id is null, 'permiso';
  assert (select done_at is not null from public.crm_tasks where id = t.id), 'tarea anterior hecha';
  update public.crm_owners set stage_code = 'conversacion';
  insert into public.crm_tasks(owner_id, title, due_at) values (o.id, 'Visita con Dueño Prueba', now());
  assert (select stage_code from public.crm_owners) = 'visita_agendada', 'visita mueve la etapa';
  update public.crm_owners set stage_code = 'publicado';
  select x.* into t from public.crm_tasks x join public.crm_owners ow on ow.auto_task_id = x.id;
  assert extract(isodow from t.due_at at time zone 'America/Lima') = 5 and t.due_at > now(), 'reporte en viernes';
  update public.crm_owners set full_name = 'Otro nombre';
  assert (select count(*) from public.crm_owner_history) = 5, 'historial';
  -- Retroceder o posponer quita la tarea automática pendiente.
  update public.crm_owners set stage_code = 'mas_adelante';
  assert not exists (select 1 from public.crm_tasks where id = t.id), 'tarea sobrante';
  -- No contactar es definitivo mientras el permiso siga en «no».
  update public.crm_owners set permission = 'no';
  assert (select stage_code from public.crm_owners) = 'no_contactar', 'no contactar';
  begin update public.crm_owners set stage_code = 'conversacion'; raise exception 'FALLA: volvió a contactar';
  exception when others then if sqlerrm not like 'Este propietario pidió%' then raise; end if; end;
  update public.crm_owners set permission = 'si', stage_code = 'conversacion';
  assert (select max(position) from public.crm_owner_stages) = 13, 'etapas';
  begin insert into public.crm_tasks(title) values ('huérfana'); raise exception 'FALLA: tarea sin dueño'; exception when check_violation then null; end;
  begin insert into public.crm_tasks(title, lead_id, owner_id) values ('doble', '00000000-0000-0000-0000-0000000000c1', o.id); raise exception 'FALLA: doble'; exception when check_violation then null; end;
end $$;
-- Dos notas y borrado en cascada; los compradores siguen igual.
insert into public.crm_owner_notes(owner_id, author_id, body) values ('00000000-0000-0000-0000-0000000000d1', '00000000-0000-0000-0000-0000000000a1', 'nota');
delete from public.crm_owners;
reset role;
do $$ begin
  assert (select count(*) from public.crm_tasks) = 1 and (select count(*) from public.crm_owner_notes) = 0 and (select count(*) from public.crm_leads) = 6, 'cascada';
end $$;
select 'TODAS LAS PRUEBAS PASARON';
