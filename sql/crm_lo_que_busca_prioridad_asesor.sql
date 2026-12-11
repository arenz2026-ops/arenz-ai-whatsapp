-- «Lo que busca»: lo corregido por el asesor manda sobre lo que infiere el bot o la regeneración automática.
--
-- Antes: la regeneración automática ('auto') contaba como asesor, así que pisaba lo que el asesor había corregido
-- (y además marcaba sus propios datos como «del asesor»); las correcciones hechas con otro rótulo humano
-- (p. ej. 'equipo') no quedaban protegidas.
--
-- Ahora, por cada dato (grupo.clave) en qualification_meta:
--   * Escritor humano (crm.writer 'asesor', 'equipo' u otro rótulo humano, o usuario del CRM con sesión) → by:'asesor'.
--     Esto incluye vaciar un dato: si el asesor lo borra, queda borrado.
--   * Regeneración automática → by:'auto'. Solo puede cambiar un dato del asesor si después de esa corrección
--     llegó información nueva (nota del CRM o mensaje del cliente por WhatsApp, con 1 minuto de margen):
--     crm_qual_apply_auto lo pasa en crm.auto_after.
--   * Bot → nunca cambia ni borra un dato del asesor; tampoco pisa lo que ya dejó la regeneración automática.

create or replace function public.lead_profiles_qualification_sync()
 returns trigger
 language plpgsql
 security definer
 set search_path to ''
as $function$
declare
  oldc jsonb := case when tg_op = 'UPDATE' and jsonb_typeof(old.conversation) = 'object' then old.conversation else '{}'::jsonb end;
  newc jsonb := case when jsonb_typeof(new.conversation) = 'object' then new.conversation else '{}'::jsonb end;
  oq jsonb; nq jsonb; q jsonb; meta jsonb; conf jsonb; grp jsonb; g text; e record;
  w text := coalesce(current_setting('crm.writer', true), '');
  is_auto boolean := w = 'auto';
  human boolean;
  auto_after timestamptz;
  by_ text; at_ timestamptz;
  backfill boolean := coalesce(current_setting('crm.backfill', true), '') = 'on';
  replace_mode boolean := coalesce(current_setting('crm.qual_replace', true), '') = 'on';
  wrote_intent boolean; wrote_district boolean; wrote_bedrooms boolean; wrote_budget boolean;
  v text; op text; dl text[]; dj text[]; extra text; b jsonb; n int;
  skip_district boolean := false; skip_budget boolean := false; skip_intent boolean := false; skip_bedrooms boolean := false;
begin
  human := (w <> '' and w not in ('bot', 'auto', 'registro inicial'))
           or (w = '' and public.crm_current_user_id() is not null);
  begin auto_after := nullif(current_setting('crm.auto_after', true), '')::timestamptz; exception when others then auto_after := null; end;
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
    -- 1) Merge profundo: lo nuevo no vacío gana; lo vacío no borra; lo corregido por el asesor no lo pisa el bot ni la regeneración.
    q := oq;
    for g in select jsonb_object_keys(nq) loop
      if jsonb_typeof(nq->g) <> 'object' then continue; end if;
      grp := case when jsonb_typeof(q->g) = 'object' then q->g else '{}'::jsonb end;
      for e in select * from jsonb_each(nq->g) loop
        by_ := meta->g->e.key->>'by';
        if not human then
          if by_ = 'asesor' then
            if not is_auto then continue; end if;
            begin at_ := (meta->g->e.key->>'at')::timestamptz; exception when others then at_ := null; end;
            -- La regeneración solo cambia un dato del asesor si hay información posterior a esa corrección.
            if auto_after is null or at_ is null or auto_after <= at_ + interval '1 minute' then continue; end if;
          elsif by_ = 'auto' and not is_auto and not public.crm_q_empty(grp->e.key) then
            continue;
          end if;
        end if;
        if replace_mode and jsonb_typeof(e.value) = 'null' then
          if not (grp ? e.key) then continue; end if;
          grp := grp - e.key;
        elsif public.crm_q_empty(e.value) then
          continue;
        else
          if grp->e.key is not distinct from e.value and by_ is not distinct from (case when human then 'asesor' when is_auto then 'auto' end) then continue; end if;
          grp := jsonb_set(grp, array[e.key], e.value);
        end if;
        if human or is_auto then
          meta := jsonb_set(meta, array[g], coalesce(case when jsonb_typeof(meta->g) = 'object' then meta->g end, '{}'::jsonb)
                                           || jsonb_build_object(e.key, jsonb_build_object('by', case when human then 'asesor' else 'auto' end, 'at', now())));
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

    -- 3) Sentido inverso: columnas escritas directamente (o todas, en el backfill).
    --    Un dato que el asesor corrigió (o borró) no lo vuelve a llenar una columna escrita por el bot.
    wrote_intent   := backfill or (tg_op = 'INSERT' and new.intent is not null)   or (tg_op = 'UPDATE' and new.intent   is distinct from old.intent);
    wrote_district := backfill or (tg_op = 'INSERT' and new.district is not null) or (tg_op = 'UPDATE' and new.district is distinct from old.district);
    wrote_bedrooms := backfill or (tg_op = 'INSERT' and new.bedrooms is not null) or (tg_op = 'UPDATE' and new.bedrooms is distinct from old.bedrooms);
    wrote_budget   := backfill or (tg_op = 'INSERT' and new.budget is not null)   or (tg_op = 'UPDATE' and new.budget   is distinct from old.budget);
    if not human then
      if meta->'que'->'operation'->>'by' = 'asesor' then wrote_intent := false; end if;
      if meta->'donde'->'districts'->>'by' = 'asesor' then wrote_district := false; end if;
      if meta->'que'->'bedrooms'->>'by' = 'asesor' then wrote_bedrooms := false; end if;
      if meta->'cuanto'->'budget_max'->>'by' = 'asesor' or meta->'cuanto'->'budget_min'->>'by' = 'asesor' then wrote_budget := false; end if;
    end if;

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

    -- 4) Columnas derivadas del JSON (si el JSON no tiene el dato, la columna se conserva;
    --    si el asesor lo borró, la columna también se vacía).
    if not skip_intent and not public.crm_q_empty(q->'que'->'operation') then new.intent := q->'que'->>'operation'; end if;
    if not skip_district and jsonb_typeof(q->'donde'->'districts') = 'array' and jsonb_array_length(q->'donde'->'districts') > 0 then
      new.district := (select string_agg(x, ', ') from jsonb_array_elements_text(q->'donde'->'districts') x);
    end if;
    if not skip_bedrooms and not public.crm_q_empty(q->'que'->'bedrooms') then new.bedrooms := q->'que'->>'bedrooms'; end if;
    if not skip_budget and public.crm_q_budget_text(q->'cuanto') is not null then new.budget := public.crm_q_budget_text(q->'cuanto'); end if;
    if replace_mode and public.crm_q_budget_text(q->'cuanto') is null then new.budget := null; end if;
    if replace_mode and public.crm_q_empty(q->'que'->'bedrooms') then new.bedrooms := null; end if;
    if public.crm_q_empty(q->'que'->'bedrooms') and meta->'que'->'bedrooms'->>'by' = 'asesor' then new.bedrooms := null; end if;
    if public.crm_q_budget_text(q->'cuanto') is null and (meta->'cuanto'->'budget_max'->>'by' = 'asesor' or meta->'cuanto'->'budget_min'->>'by' = 'asesor') then new.budget := null; end if;

    -- 5) Conversación: merge de primer nivel (no se pierden claves que el escritor no envió)
    new.conversation := (oldc || newc) || jsonb_build_object('qualification', q, 'qualification_meta', meta)
                        || case when jsonb_array_length(conf) > 0 then jsonb_build_object('qualification_conflicts', conf) else '{}'::jsonb end;
  exception when others then
    raise warning 'lead_profiles_qualification_sync: %', sqlerrm;
    new.conversation := (oldc || newc) || case when oq <> '{}'::jsonb then jsonb_build_object('qualification', oq) else '{}'::jsonb end;
  end;
  return new;
end $function$;

-- Regeneración automática: avisa al trigger desde cuándo hay información nueva (nota del CRM o mensaje del cliente).
create or replace function public.crm_qual_apply_auto(p_phone text, p_q jsonb, p_reasons text[])
 returns json
 language plpgsql
 security definer
 set search_path to ''
as $function$
declare
  oq jsonb; g text; ng jsonb; og jsonb; patch jsonb := '{}'::jsonb; grp jsonb; k text; q jsonb; v_after timestamptz;
  core text[] := array['operation','property_type','bedrooms','districts','payment_method','purchase_timeline','price_offer'];
begin
  if jsonb_typeof(p_q) is distinct from 'object' then raise exception 'Datos inválidos'; end if;
  select coalesce(case when jsonb_typeof(conversation->'qualification') = 'object' then conversation->'qualification' end, '{}'::jsonb)
    into oq from public.lead_profiles where phone = p_phone;
  if not found then
    insert into public.lead_profiles(phone, conversation) values (p_phone, '{}'::jsonb) on conflict (phone) do nothing;
    oq := '{}'::jsonb;
  end if;
  foreach g in array array['que','donde','cuanto','como','cuando'] loop
    ng := case when jsonb_typeof(p_q->g) = 'object' then jsonb_strip_nulls(p_q->g) else '{}'::jsonb end;
    ng := (select coalesce(jsonb_object_agg(e.key, e.value), '{}'::jsonb) from jsonb_each(ng) e where not public.crm_q_empty(e.value));
    if ng = '{}'::jsonb and g <> 'cuanto' then continue; end if;
    og := case when jsonb_typeof(oq->g) = 'object' then oq->g else '{}'::jsonb end;
    grp := ng;
    for k in select jsonb_object_keys(og) loop
      if not (grp ? k) and not (k = any(core)) then grp := grp || jsonb_build_object(k, null); end if;
    end loop;
    if grp <> '{}'::jsonb then patch := patch || jsonb_build_object(g, grp); end if;
  end loop;
  if patch = '{}'::jsonb then return oq; end if;
  select max(t) into v_after from (
    select greatest(n.created_at, coalesce(n.updated_at, n.created_at)) t
      from public.crm_notes n join public.crm_leads l on l.id = n.lead_id
     where l.phone = p_phone and n.body !~* '^Próxima acción reprogramada'
    union all
    select m.created_at from public.conversation_messages m
     where m.phone = p_phone and m.direction = 'inbound' and coalesce(m.message_key, '') not like 'crm:%'
  ) s;
  perform set_config('crm.writer', 'auto', true);
  perform set_config('crm.qual_replace', 'on', true);
  perform set_config('crm.source', array_to_string(p_reasons, ', '), true);
  perform set_config('crm.auto_after', coalesce(v_after::text, ''), true);
  update public.lead_profiles
     set conversation = coalesce(case when jsonb_typeof(conversation) = 'object' then conversation end, '{}'::jsonb)
                        || jsonb_build_object('qualification', patch),
         updated_at = now()
   where phone = p_phone
  returning conversation->'qualification' into q;
  perform set_config('crm.auto_after', '', true);
  perform set_config('crm.source', '', true);
  perform set_config('crm.qual_replace', '', true);
  perform set_config('crm.writer', '', true);
  return q;
end $function$;

-- Datos existentes: lo que escribió la regeneración automática quedó marcado como «asesor»; se reetiqueta como 'auto'
-- (mismo instante que su versión en el historial).
update public.lead_profiles lp
   set conversation = jsonb_set(lp.conversation, '{qualification_meta}', fixed.meta)
  from (
    select p.phone,
           (select jsonb_object_agg(g.key,
                     (select jsonb_object_agg(k.key,
                               case when k.value->>'by' = 'asesor' and exists (
                                      select 1 from public.crm_qualification_history h
                                       where h.phone = p.phone and h.writer = 'auto'
                                         and h.created_at = (k.value->>'at')::timestamptz)
                                    then k.value || '{"by":"auto"}'::jsonb else k.value end)
                        from jsonb_each(g.value) k))
              from jsonb_each(p.conversation->'qualification_meta') g
             where jsonb_typeof(g.value) = 'object') meta
      from public.lead_profiles p
     where jsonb_typeof(p.conversation->'qualification_meta') = 'object'
  ) fixed
 where lp.phone = fixed.phone and fixed.meta is not null
   and fixed.meta is distinct from lp.conversation->'qualification_meta';
