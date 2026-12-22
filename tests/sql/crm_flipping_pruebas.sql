-- Pruebas de sql/crm_flipping.sql. Se corren después de la migración, dentro de una transacción que se deshace.
-- Datos ficticios. Llave de prueba: 40 'a'.
insert into public.crm_flip_access(id, token_sha256) values (1, encode(sha256(convert_to(repeat('a', 40), 'UTF8')), 'hex'))
  on conflict (id) do update set token_sha256 = excluded.token_sha256;
insert into public.crm_owners(id, full_name, phone, address, district, property_type, bedrooms, asking_price, currency, stage_code, is_test)
  values ('00000000-0000-0000-0000-0000000f1101', 'Dueño Flip', '51900000999', 'Calle Secreta 123', 'Lince', 'departamento', 3, 330000, 'PEN', 'compra_directa', true),
         ('00000000-0000-0000-0000-0000000f1102', 'Otro Dueño', '51900000998', 'Otra 1', 'Lince', 'departamento', 2, 300000, 'PEN', 'identificado', true);
do $$ declare n_owners int; n_tasks int; j json; s text; begin
  select count(*) into n_owners from public.crm_owners; select count(*) into n_tasks from public.crm_tasks;
  -- llave mala o vacía
  begin perform public.crm_flip_candidates('mala'); raise exception 'FALLA: llave corta'; exception when insufficient_privilege then null; end;
  begin perform public.crm_flip_candidates(repeat('b', 40)); raise exception 'FALLA: llave mala'; exception when insufficient_privilege then null; end;
  -- candidatos: sólo compra_directa, sin datos personales
  j := public.crm_flip_candidates(repeat('a', 40)); s := j::text;
  assert exists (select 1 from json_array_elements(j) x where x->>'id' = '00000000-0000-0000-0000-0000000f1101'), 'falta el candidato';
  assert not exists (select 1 from json_array_elements(j) x where x->>'id' = '00000000-0000-0000-0000-0000000f1102'), 'entra uno que no es compra directa';
  assert s not like '%Dueño Flip%' and s not like '%51900000999%' and s not like '%Calle Secreta%', 'FUGA de datos personales: ' || s;
  -- marcar
  j := public.crm_flip_mark(repeat('a', 40), '00000000-0000-0000-0000-0000000f1101', 'FLIP-901', 'en_estudio');
  assert j->>'flip_code' = 'FLIP-901', j::text;
  j := public.crm_flip_mark(repeat('a', 40), '00000000-0000-0000-0000-0000000f1101', 'FLIP-901', 'oferta');
  assert (select status from public.crm_owner_flips where owner_id = '00000000-0000-0000-0000-0000000f1101') = 'oferta', 'estado';
  begin perform public.crm_flip_mark(repeat('a', 40), '00000000-0000-0000-0000-0000000f1101', 'FLIP-902', 'oferta'); raise exception 'FALLA: cambia el código';
    exception when others then if sqlerrm not like '%otro código%' then raise; end if; end;
  begin perform public.crm_flip_mark(repeat('a', 40), '00000000-0000-0000-0000-0000000f1102', 'FLIP-903', 'en_estudio'); raise exception 'FALLA: marca uno que no es compra directa';
    exception when others then if sqlerrm not like '%Posible compra directa%' then raise; end if; end;
  begin perform public.crm_flip_mark(repeat('a', 40), '00000000-0000-0000-0000-0000000f1101', 'FLIP-901', 'vendido'); raise exception 'FALLA: estado inválido';
    exception when check_violation then null; end;
  begin perform public.crm_flip_mark(repeat('b', 40), '00000000-0000-0000-0000-0000000f1101', 'FLIP-901', 'oferta'); raise exception 'FALLA: marca con llave mala';
    exception when insufficient_privilege then null; end;
  -- ya marcado: sigue siendo candidato aunque cambie de etapa, y el propietario no cambió
  update public.crm_owners set stage_code = 'mas_adelante' where id = '00000000-0000-0000-0000-0000000f1101';
  assert exists (select 1 from json_array_elements(public.crm_flip_candidates(repeat('a', 40))) x where x->>'flip_code' = 'FLIP-901'), 'marcado sigue';
  assert (select count(*) from public.crm_owners) = n_owners and (select count(*) from public.crm_tasks) = n_tasks, 'flipping tocó propietarios o tareas';
end $$;
-- permisos por rol
set local role anon;
do $$ begin perform 1 from public.crm_owner_flips; raise exception 'FALLA: anon lee flips'; exception when insufficient_privilege then null; end $$;
do $$ begin perform 1 from public.crm_flip_access; raise exception 'FALLA: anon lee la llave'; exception when insufficient_privilege then null; end $$;
do $$ begin perform 1 from public.crm_owners; raise exception 'FALLA: anon lee propietarios'; exception when insufficient_privilege then null; end $$;
do $$ begin perform public.crm_flip_check(repeat('a', 40)); raise exception 'FALLA: anon llama check'; exception when insufficient_privilege then null; end $$;
do $$ begin assert json_array_length(public.crm_flip_candidates(repeat('a', 40))) >= 1, 'anon con llave'; end $$;
reset role;
set local role authenticated;
do $$ begin perform 1 from public.crm_flip_access; raise exception 'FALLA: usuario lee la llave'; exception when insufficient_privilege then null; end $$;
do $$ begin insert into public.crm_owner_flips(owner_id, flip_code) values ('00000000-0000-0000-0000-0000000f1102', 'FLIP-999'); raise exception 'FALLA: usuario escribe flips'; exception when insufficient_privilege then null; end $$;
do $$ begin perform public.crm_flip_candidates(repeat('a', 40)); raise exception 'FALLA: authenticated llama'; exception when insufficient_privilege then null; end $$;
reset role;
select 'PRUEBAS FLIPPING OK' as resultado;
