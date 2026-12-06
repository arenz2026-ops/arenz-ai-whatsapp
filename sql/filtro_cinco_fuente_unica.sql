-- =====================================================================================================
-- CRM CREENZIA · Filtro de los 5 con una sola fuente de verdad
-- Fuente de verdad: lead_profiles.conversation->'qualification'
--   que:    { operation, property_type, bedrooms, notes }
--   donde:  { districts[], notes }
--   cuanto: { currency, budget_min, budget_max, notes }   (el bot puede añadir price_offer)
--   como:   { payment_method, bank, credit_status, notes }
--   cuando: { purchase_timeline, notes }
-- Las columnas intent, district, budget y bedrooms pasan a ser derivadas del JSON.
-- Aplicada en Supabase como `filtro_cinco_fuente_unica`. Idempotente.
--
-- Reglas del trigger (valen para cualquiera que escriba: bot, CRM, integraciones, SQL a mano):
--   · Merge profundo: lo que llega se une a lo que había; un valor vacío o null nunca pisa uno existente.
--   · Lo que corrigió el asesor desde la ficha no lo reemplaza una escritura automática (qualification_meta).
--   · Columna escrita directamente y JSON vacío en ese dato ⇒ se copia al JSON (flujos antiguos).
--   · Columna con un dato distinto al del JSON ⇒ no se pierde: queda en qualification_conflicts para revisión.
--   · Texto adicional de una columna (p. ej. «(evaluación Banco de la Nación)») ⇒ se agrega a las notas del bloque.
--   · payment_method se normaliza: contado, credito, contado o credito, credito + contado, fovipol, por_definir…
-- =====================================================================================================

create or replace function public.crm_q_empty(v jsonb)
returns boolean language sql immutable set search_path = '' as $$
  select v is null or v = 'null'::jsonb
      or (jsonb_typeof(v) = 'string' and btrim(v #>> '{}') = '')
      or (jsonb_typeof(v) = 'array' and jsonb_array_length(v) = 0)
      or (jsonb_typeof(v) = 'object' and v = '{}'::jsonb)
$$;

create or replace function public.crm_q_fold(p text)
returns text language sql immutable set search_path = '' as $$
  select regexp_replace(lower(translate(btrim(coalesce(p, '')), 'ÁÉÍÓÚÜÑáéíóúüñ', 'AEIOUUNaeiouun')), '\s+', ' ', 'g')
$$;

create or replace function public.crm_q_norm_payment(p text)
returns text language sql immutable set search_path = '' as $$
  select case
    when s = '' or s = 'null' then null
    when s ~ 'fovipol' then 'fovipol'
    when s ~ '^(por[ _]definir|no (lo )?sabe|aun no|sin definir)' then 'por_definir'
    when s ~ 'prefiere' then 'prefiere_no_indicar'
    when s ~ '(mixto|\+|contado y credito|credito y contado|credito mas|parte .*contado|resto .*contado)' then 'credito + contado'
    when s ~ '(contado o credito|credito o contado)' then 'contado o credito'
    when s ~ '(credito|hipotec|financ|banco)' then 'credito'
    when s ~ '(contado|efectivo|cash|propios)' then 'contado'
    else s end
  from (select public.crm_q_fold(p) as s) x
$$;

create or replace function public.crm_q_norm_operation(p text)
returns text language sql immutable set search_path = '' as $$
  select case when s ~ '^(compra|comprar)' then 'compra' when s ~ '^(alquiler|alquilar|renta)' then 'alquiler'
              when s ~ '^(venta|vender)' then 'venta' end
  from (select public.crm_q_fold(p) as s) x
$$;

-- «hasta S/ 360,000» · «S/ 200,000 - 300,000» · «PEN 1400» · «300 mil» → {currency, min, max, extra}
create or replace function public.crm_q_parse_budget(p text)
returns jsonb language plpgsql immutable set search_path = '' as $$
declare s text := public.crm_q_fold(p); nums numeric[]; rest text; cur text;
begin
  if s = '' then return null; end if;
  s := regexp_replace(s, '(\d+(?:[.,]\d+)?)\s*(k|mil)\M', '\1 000', 'g');
  s := regexp_replace(s, '(\d) (000)\M', '\1\2', 'g');
  cur := case when s ~ '(us\$|usd|dolar)' then 'USD' when s ~ '(s/|pen\M|soles?\M)' then 'PEN' when s ~ '\$' then 'USD' end;
  select array_agg(replace(m[1], ',', '')::numeric order by ord) into nums
    from regexp_matches(s, '(\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?', 'g') with ordinality as t(m, ord);
  rest := regexp_replace(s, 's/|us\$', ' ', 'g');
  rest := regexp_replace(rest, '\m(usd|pen|soles|sol|dolares|dolar|hasta|desde|aprox|aproximadamente|maximo|max|minimo|min|entre|y|a|de|presupuesto|k|mil)\M', ' ', 'g');
  rest := regexp_replace(rest, '[0-9,.\s~\-–$:()+/]', '', 'g');
  return jsonb_build_object('currency', cur,
    'min', case when coalesce(array_length(nums, 1), 0) >= 2 then nums[1] when array_length(nums, 1) = 1 and s ~ 'desde' then nums[1] end,
    'max', case when coalesce(array_length(nums, 1), 0) >= 2 then nums[2] when array_length(nums, 1) = 1 and s !~ 'desde' then nums[1] end,
    'extra', length(rest) > 0);
end $$;

create or replace function public.crm_q_budget_text(c jsonb)
returns text language sql immutable set search_path = '' as $$
  select case
    when mn is not null and mx is not null then sym || to_char(mn, 'FM999,999,999,990') || ' - ' || to_char(mx, 'FM999,999,999,990')
    when mx is not null then 'hasta ' || sym || to_char(mx, 'FM999,999,999,990')
    when mn is not null then 'desde ' || sym || to_char(mn, 'FM999,999,999,990')
  end
  from (select case when c->>'currency' = 'USD' then 'US$ ' else 'S/ ' end as sym,
               case when (c->>'budget_min') ~ '^\d+(\.\d+)?$' then (c->>'budget_min')::numeric end as mn,
               case when (c->>'budget_max') ~ '^\d+(\.\d+)?$' then (c->>'budget_max')::numeric end as mx) x
$$;

create or replace function public.crm_q_add_note(grp jsonb, txt text)
returns jsonb language sql immutable set search_path = '' as $$
  select case when btrim(coalesce(txt, '')) = '' then grp
              when position(public.crm_q_fold(txt) in public.crm_q_fold(grp->>'notes')) > 0 then grp
              when public.crm_q_empty(grp->'notes') then jsonb_set(grp, '{notes}', to_jsonb(btrim(txt)))
              else jsonb_set(grp, '{notes}', to_jsonb((grp->>'notes') || '; ' || btrim(txt))) end
$$;

-- Conflicto columna ≠ JSON: se guarda una sola vez para revisión (no se resuelve solo)
create or replace function public.crm_q_add_conflict(conf jsonb, f text, col text, js text)
returns jsonb language sql stable set search_path = '' as $$
  select case when exists (select 1 from jsonb_array_elements(conf) c where c->>'field' = f and c->>'column' = col and c->>'json' is not distinct from js)
              then conf else conf || jsonb_build_array(jsonb_build_object('field', f, 'column', col, 'json', js, 'at', now())) end
$$;

create or replace function public.lead_profiles_qualification_sync()
returns trigger language plpgsql security definer set search_path = '' as $$
declare
  oldc jsonb := case when tg_op = 'UPDATE' and jsonb_typeof(old.conversation) = 'object' then old.conversation else '{}'::jsonb end;
  newc jsonb := case when jsonb_typeof(new.conversation) = 'object' then new.conversation else '{}'::jsonb end;
  oq jsonb; nq jsonb; q jsonb; meta jsonb; conf jsonb; grp jsonb; g text; e record;
  advisor boolean := coalesce(current_setting('crm.writer', true), '') = 'asesor';
  backfill boolean := coalesce(current_setting('crm.backfill', true), '') = 'on';
  wrote_intent boolean; wrote_district boolean; wrote_bedrooms boolean; wrote_budget boolean;
  v text; op text; dl text[]; dj text[]; extra text; b jsonb; n int;
  skip_district boolean := false; skip_budget boolean := false; skip_intent boolean := false; skip_bedrooms boolean := false;
begin
  oq := case when jsonb_typeof(oldc->'qualification') = 'object' then oldc->'qualification' else '{}'::jsonb end;
  nq := case when jsonb_typeof(newc->'qualification') = 'object' then newc->'qualification' else '{}'::jsonb end;
  -- qualification_meta: se une lo anterior con lo nuevo (en un upsert, la fila propuesta llega con un meta vacío).
  meta := coalesce(case when jsonb_typeof(oldc->'qualification_meta') = 'object' then oldc->'qualification_meta' end, '{}'::jsonb);
  if jsonb_typeof(newc->'qualification_meta') = 'object' then
    for e in select * from jsonb_each(newc->'qualification_meta') loop
      if jsonb_typeof(e.value) = 'object' then
        meta := jsonb_set(meta, array[e.key], coalesce(case when jsonb_typeof(meta->e.key) = 'object' then meta->e.key end, '{}'::jsonb) || e.value);
      end if;
    end loop;
  end if;
  conf := coalesce(case when jsonb_typeof(oldc->'qualification_conflicts') = 'array' then oldc->'qualification_conflicts' end, '[]'::jsonb);
  begin
    -- 1) Merge profundo: lo nuevo no vacío gana; lo vacío no borra; lo corregido por el asesor no lo pisa una escritura automática.
    q := oq;
    for g in select jsonb_object_keys(nq) loop
      if jsonb_typeof(nq->g) <> 'object' then continue; end if;
      grp := case when jsonb_typeof(q->g) = 'object' then q->g else '{}'::jsonb end;
      for e in select * from jsonb_each(nq->g) loop
        if public.crm_q_empty(e.value) then continue; end if;
        if not advisor and (meta->g->e.key->>'by') = 'asesor' and not public.crm_q_empty(grp->e.key) then continue; end if;
        grp := jsonb_set(grp, array[e.key], e.value);
        if advisor then
          meta := jsonb_set(meta, array[g], coalesce(case when jsonb_typeof(meta->g) = 'object' then meta->g end, '{}'::jsonb)
                                           || jsonb_build_object(e.key, jsonb_build_object('by', 'asesor', 'at', now())));
        end if;
      end loop;
      q := jsonb_set(q, array[g], grp);
    end loop;
    foreach g in array array['que','donde','cuanto','como','cuando'] loop
      if jsonb_typeof(q->g) is distinct from 'object' then q := jsonb_set(q, array[g], '{}'::jsonb); end if;
    end loop;

    -- 2) Normalización
    if not public.crm_q_empty(q->'como'->'payment_method') then
      q := jsonb_set(q, '{como,payment_method}', to_jsonb(public.crm_q_norm_payment(q->'como'->>'payment_method')));
    end if;
    if not public.crm_q_empty(q->'que'->'operation') and public.crm_q_norm_operation(q->'que'->>'operation') is not null then
      q := jsonb_set(q, '{que,operation}', to_jsonb(public.crm_q_norm_operation(q->'que'->>'operation')));
    end if;

    -- 3) Sentido inverso: columnas escritas directamente (o todas, en el backfill)
    wrote_intent   := backfill or (tg_op = 'INSERT' and new.intent is not null)   or (tg_op = 'UPDATE' and new.intent   is distinct from old.intent);
    wrote_district := backfill or (tg_op = 'INSERT' and new.district is not null) or (tg_op = 'UPDATE' and new.district is distinct from old.district);
    wrote_bedrooms := backfill or (tg_op = 'INSERT' and new.bedrooms is not null) or (tg_op = 'UPDATE' and new.bedrooms is distinct from old.bedrooms);
    wrote_budget   := backfill or (tg_op = 'INSERT' and new.budget is not null)   or (tg_op = 'UPDATE' and new.budget   is distinct from old.budget);

    if wrote_intent and btrim(coalesce(new.intent, '')) <> '' then
      op := public.crm_q_norm_operation(new.intent);
      if op is not null then
        if public.crm_q_empty(q->'que'->'operation') then q := jsonb_set(q, '{que,operation}', to_jsonb(op));
        elsif q->'que'->>'operation' <> op then
          conf := public.crm_q_add_conflict(conf, 'intent', new.intent, q->'que'->>'operation');
          skip_intent := backfill;
        end if;
      end if;
    end if;

    if wrote_district and btrim(coalesce(new.district, '')) <> '' then
      extra := nullif(btrim(array_to_string(array(select (regexp_matches(new.district, '\(([^)]*)\)', 'g'))[1]), '; ')), '');
      dl := array(select btrim(x) from unnest(string_to_array(regexp_replace(new.district, '\([^)]*\)', '', 'g'), ',')) x where btrim(x) <> '');
      dj := array(select x from jsonb_array_elements_text(case when jsonb_typeof(q->'donde'->'districts') = 'array' then q->'donde'->'districts' else '[]'::jsonb end) x);
      if cardinality(dj) = 0 and cardinality(dl) > 0 then
        q := jsonb_set(q, '{donde,districts}', to_jsonb(dl));
      elsif cardinality(dl) > 0 and (select array_agg(public.crm_q_fold(x) order by public.crm_q_fold(x)) from unnest(dl) x)
                                  is distinct from (select array_agg(public.crm_q_fold(x) order by public.crm_q_fold(x)) from unnest(dj) x) then
        conf := public.crm_q_add_conflict(conf, 'district', new.district, array_to_string(dj, ', '));
        skip_district := backfill;
      end if;
      if extra is not null then q := jsonb_set(q, '{donde}', public.crm_q_add_note(q->'donde', extra)); end if;
    end if;

    if wrote_bedrooms and btrim(coalesce(new.bedrooms, '')) <> '' then
      if new.bedrooms ~ '^\s*\d+\s*$' then
        n := btrim(new.bedrooms)::int;
        if public.crm_q_empty(q->'que'->'bedrooms') then q := jsonb_set(q, '{que,bedrooms}', to_jsonb(n));
        elsif (q->'que'->>'bedrooms') !~ '^\d+$' or (q->'que'->>'bedrooms')::int <> n then
          conf := public.crm_q_add_conflict(conf, 'bedrooms', new.bedrooms, q->'que'->>'bedrooms');
          skip_bedrooms := backfill;
        end if;
      else
        q := jsonb_set(q, '{que}', public.crm_q_add_note(q->'que', 'Dormitorios: ' || new.bedrooms));
        skip_bedrooms := true;
      end if;
    end if;

    if wrote_budget and btrim(coalesce(new.budget, '')) <> '' then
      b := public.crm_q_parse_budget(new.budget);
      -- Texto con palabras además de montos («crédito ~S/ 200,000 + resto contado»): no se adivinan números; va a las notas.
      if (b->>'max' is null and b->>'min' is null) or (b->>'extra')::boolean then
        q := jsonb_set(q, '{cuanto}', public.crm_q_add_note(q->'cuanto', new.budget));
      elsif public.crm_q_empty(q->'cuanto'->'budget_max') and public.crm_q_empty(q->'cuanto'->'budget_min') then
        grp := q->'cuanto';
        if b->>'max' is not null then grp := jsonb_set(grp, '{budget_max}', b->'max'); end if;
        if b->>'min' is not null then grp := jsonb_set(grp, '{budget_min}', b->'min'); end if;
        if public.crm_q_empty(grp->'currency') then grp := jsonb_set(grp, '{currency}', to_jsonb(coalesce(b->>'currency', 'PEN'))); end if;
        if (b->>'extra')::boolean then grp := public.crm_q_add_note(grp, new.budget); end if;
        q := jsonb_set(q, '{cuanto}', grp);
      elsif (b->>'max' is not null and (b->>'max')::numeric is distinct from nullif(q->'cuanto'->>'budget_max', '')::numeric)
         or (b->>'min' is not null and (b->>'min')::numeric is distinct from nullif(q->'cuanto'->>'budget_min', '')::numeric)
         or (b->>'currency' is not null and not public.crm_q_empty(q->'cuanto'->'currency') and b->>'currency' <> q->'cuanto'->>'currency') then
        conf := public.crm_q_add_conflict(conf, 'budget', new.budget, public.crm_q_budget_text(q->'cuanto'));
        skip_budget := backfill;
      elsif (b->>'extra')::boolean then
        q := jsonb_set(q, '{cuanto}', public.crm_q_add_note(q->'cuanto', new.budget));
      end if;
    end if;

    -- 4) Columnas derivadas del JSON (si el JSON no tiene el dato, la columna se conserva)
    if not skip_intent and not public.crm_q_empty(q->'que'->'operation') then new.intent := q->'que'->>'operation'; end if;
    if not skip_district and jsonb_typeof(q->'donde'->'districts') = 'array' and jsonb_array_length(q->'donde'->'districts') > 0 then
      new.district := (select string_agg(x, ', ') from jsonb_array_elements_text(q->'donde'->'districts') x);
    end if;
    if not skip_bedrooms and not public.crm_q_empty(q->'que'->'bedrooms') then new.bedrooms := q->'que'->>'bedrooms'; end if;
    if not skip_budget and public.crm_q_budget_text(q->'cuanto') is not null then new.budget := public.crm_q_budget_text(q->'cuanto'); end if;

    -- 5) Conversación: merge de primer nivel (no se pierden claves que el escritor no envió)
    new.conversation := (oldc || newc) || jsonb_build_object('qualification', q, 'qualification_meta', meta)
                        || case when jsonb_array_length(conf) > 0 then jsonb_build_object('qualification_conflicts', conf) else '{}'::jsonb end;
  exception when others then
    -- Ante un error inesperado no se bloquea al bot, pero tampoco se pierde la calificación que ya existía.
    raise warning 'lead_profiles_qualification_sync: %', sqlerrm;
    new.conversation := (oldc || newc) || case when oq <> '{}'::jsonb then jsonb_build_object('qualification', oq) else '{}'::jsonb end;
  end;
  return new;
end $$;

drop trigger if exists lead_profiles_qualification_sync on public.lead_profiles;
create trigger lead_profiles_qualification_sync before insert or update on public.lead_profiles
  for each row execute function public.lead_profiles_qualification_sync();

-- Guardar un bloque desde la ficha (merge; solo valores no vacíos; marca lo corregido por el asesor)
create or replace function public.crm_qualification_save(p_lead_id uuid, p_group text, p_values jsonb)
returns json language plpgsql security definer set search_path = '' as $$
declare v_phone text; v_allowed text[]; v_clean jsonb := '{}'::jsonb; e record; q jsonb;
begin
  if public.crm_current_user_id() is null then raise exception 'No autorizado'; end if;
  v_allowed := case p_group when 'que' then array['operation','property_type','bedrooms','notes']
                            when 'donde' then array['districts','notes']
                            when 'cuanto' then array['currency','budget_min','budget_max','notes']
                            when 'como' then array['payment_method','bank','credit_status','notes']
                            when 'cuando' then array['purchase_timeline','notes'] end;
  if v_allowed is null then raise exception 'Bloque inválido'; end if;
  if jsonb_typeof(p_values) is distinct from 'object' then raise exception 'Datos inválidos'; end if;
  for e in select * from jsonb_each(p_values) loop
    if e.key = any(v_allowed) and not public.crm_q_empty(e.value) then v_clean := v_clean || jsonb_build_object(e.key, e.value); end if;
  end loop;
  if v_clean = '{}'::jsonb then return null; end if;
  select phone into v_phone from public.crm_leads where id = p_lead_id;
  if v_phone is null then raise exception 'Prospecto no encontrado'; end if;
  perform set_config('crm.writer', 'asesor', true);
  insert into public.lead_profiles(phone, conversation) values (v_phone, '{}'::jsonb) on conflict (phone) do nothing;
  update public.lead_profiles
     set conversation = coalesce(case when jsonb_typeof(conversation) = 'object' then conversation end, '{}'::jsonb)
                        || jsonb_build_object('qualification', jsonb_build_object(p_group, v_clean)),
         updated_at = now()
   where phone = v_phone
  returning conversation->'qualification' into q;
  perform set_config('crm.writer', '', true);
  return q;
end $$;

-- crm_board(): calificación (para «Filtro n/5») y próxima acción del lead
do $mig$
declare d text := pg_get_functiondef('public.crm_board()'::regprocedure);
begin
  if position('c.next_action_at' in d) = 0 then
    if position('c.last_contact_at,' in d) = 0 then raise exception 'patrón no encontrado en crm_board'; end if;
    -- Solo la primera aparición (lista de columnas). OJO: un replace() global también tocaba greatest(...) y rompía el
    -- tablero (incidente del 06/12, corregido en Supabase con la migración `crm_board_fix_greatest`).
    d := regexp_replace(d, 'c\.last_contact_at,', 'c.last_contact_at, c.next_action, c.next_action_at, c.next_action_task_id,');
  end if;
  if position('as qualification' in d) = 0 then
    if position('lp.intent, lp.district, lp.budget, lp.bedrooms,' in d) = 0 then raise exception 'patrón lp no encontrado en crm_board'; end if;
    d := replace(d, 'lp.intent, lp.district, lp.budget, lp.bedrooms,', 'lp.intent, lp.district, lp.budget, lp.bedrooms, lp.conversation->''qualification'' as qualification,');
  end if;
  execute d;
end $mig$;

-- greatest() de last_activity solo con fechas (por si quedó con columnas de texto)
do $mig$
declare d text := pg_get_functiondef('public.crm_board()'::regprocedure);
        bad text := 'greatest(c.last_inbound_at, c.last_outbound_at, c.last_contact_at, c.next_action, c.next_action_at, c.next_action_task_id, c.updated_at)';
begin
  if position(bad in d) > 0 then execute replace(d, bad, 'greatest(c.last_inbound_at, c.last_outbound_at, c.updated_at)'); end if;
end $mig$;

-- crm_cadence(): Cadencia y Clientes también leen la calificación (migración `crm_cadence_qualification`)
do $mig$
declare d text := pg_get_functiondef('public.crm_cadence()'::regprocedure);
        a text := 'cr.criteria,';
begin
  if position('as qualification' in d) = 0 then
    if (length(d) - length(replace(d, a, ''))) / length(a) <> 1 then raise exception 'patrón no único en crm_cadence'; end if;
    execute replace(d, a, 'cr.criteria, (select lp2.conversation->''qualification'' from public.lead_profiles lp2 where lp2.phone = l.phone) as qualification,');
  end if;
end $mig$;

-- crm_lead_detail(): el perfil trae la calificación, quién la corrigió y los conflictos pendientes
do $mig$
declare d text := pg_get_functiondef('public.crm_lead_detail(uuid)'::regprocedure);
        a text := 'select intent, district, budget, bedrooms, status, next_action, created_at, updated_at from public.lead_profiles';
begin
  if position('qualification_meta' in d) = 0 then
    if position(a in d) = 0 then raise exception 'patrón no encontrado en crm_lead_detail'; end if;
    execute replace(d, a, 'select intent, district, budget, bedrooms, status, next_action, created_at, updated_at, '
      || 'conversation->''qualification'' as qualification, conversation->''qualification_meta'' as qualification_meta, '
      || 'conversation->''qualification_conflicts'' as qualification_conflicts from public.lead_profiles');
  end if;
end $mig$;

do $$
declare f text;
begin
  foreach f in array array['crm_q_empty(jsonb)','crm_q_fold(text)','crm_q_norm_payment(text)','crm_q_norm_operation(text)',
                           'crm_q_parse_budget(text)','crm_q_budget_text(jsonb)','crm_q_add_note(jsonb,text)','crm_q_add_conflict(jsonb,text,text,text)','lead_profiles_qualification_sync()'] loop
    execute format('revoke all on function public.%s from public, anon, authenticated', f);
    execute format('grant execute on function public.%s to service_role', f);
  end loop;
end $$;
revoke all on function public.crm_qualification_save(uuid, text, jsonb) from public, anon;
grant execute on function public.crm_qualification_save(uuid, text, jsonb) to authenticated, service_role;
