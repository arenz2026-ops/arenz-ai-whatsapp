-- CRM CREENZIA · «Lo que busca» completo y con historial (09/12/2026)
-- 1) Cada cambio de la calificación (filtro de los 5) guarda una versión nueva; la anterior se conserva.
-- 2) Revisión de la nota contra «Lo que busca»: distritos aceptados, dormitorios y presupuesto que la nota menciona
--    y que no están registrados (o el presupuesto que en realidad es la cuota inicial).
-- 3) Actualización completa por el asesor (crm_qualification_set): puede agregar, cambiar y también quitar datos.

-- ============ 1) Historial de versiones ============
create table if not exists public.crm_qualification_history (
  id bigserial primary key,
  phone text not null,
  qualification jsonb not null,
  previous jsonb,
  writer text not null,
  changed_by uuid references public.crm_users(id),
  created_at timestamptz not null default now()
);
create index if not exists crm_qualification_history_phone on public.crm_qualification_history(phone, created_at desc);
alter table public.crm_qualification_history enable row level security;
drop policy if exists crm_qualification_history_read on public.crm_qualification_history;
create policy crm_qualification_history_read on public.crm_qualification_history
  for select to authenticated using (public.crm_current_user_id() is not null);
grant select on public.crm_qualification_history to authenticated;

create or replace function public.lead_profiles_qualification_history() returns trigger
language plpgsql security definer set search_path = '' as $$
declare oq jsonb; nq jsonb; w text;
begin
  oq := case when tg_op = 'UPDATE' and jsonb_typeof(old.conversation->'qualification') = 'object' then old.conversation->'qualification' end;
  nq := case when jsonb_typeof(new.conversation->'qualification') = 'object' then new.conversation->'qualification' end;
  if nq is null or nq is not distinct from oq then return null; end if;
  if public.crm_q_score(nq) = 0 and oq is null then return null; end if;     -- perfil vacío recién creado
  w := coalesce(nullif(current_setting('crm.writer', true), ''),
                case when public.crm_current_user_id() is not null then 'asesor' else 'bot' end);
  insert into public.crm_qualification_history(phone, qualification, previous, writer, changed_by)
  values (new.phone, nq, oq, w, public.crm_current_user_id());
  return null;
end $$;
-- Solo como disparador: nadie la llama por la API.
revoke all on function public.lead_profiles_qualification_history() from public, anon, authenticated;
drop trigger if exists lead_profiles_qualification_history on public.lead_profiles;
create trigger lead_profiles_qualification_history after insert or update of conversation on public.lead_profiles
  for each row execute function public.lead_profiles_qualification_history();

-- Versión inicial: lo que había hoy queda como primera versión del historial.
insert into public.crm_qualification_history(phone, qualification, previous, writer, created_at)
select p.phone, p.conversation->'qualification', null, 'registro inicial', coalesce(p.updated_at, now())
from public.lead_profiles p
where jsonb_typeof(p.conversation->'qualification') = 'object' and public.crm_q_score(p.conversation->'qualification') > 0
  and not exists (select 1 from public.crm_qualification_history h where h.phone = p.phone);

-- ============ 3) Modo reemplazo en el trigger de calificación ============
-- Con crm.qual_replace = 'on' (solo desde crm_qualification_set), un valor JSON null borra ese dato
-- y las columnas derivadas sin dato se vacían. Fuera de ese modo, el merge sigue igual (lo vacío no borra).
do $$
declare d text := pg_get_functiondef('public.lead_profiles_qualification_sync'::regproc); n0 text;
begin
  if position('replace_mode' in d) > 0 then return; end if;   -- ya aplicado
  n0 := d;
  d := replace(d, $x$  backfill boolean := coalesce(current_setting('crm.backfill', true), '') = 'on';$x$,
                  $x$  backfill boolean := coalesce(current_setting('crm.backfill', true), '') = 'on';
  replace_mode boolean := coalesce(current_setting('crm.qual_replace', true), '') = 'on';$x$);
  d := replace(d, $x$      for e in select * from jsonb_each(nq->g) loop
        if public.crm_q_empty(e.value) then continue; end if;$x$,
                  $x$      for e in select * from jsonb_each(nq->g) loop
        if replace_mode and jsonb_typeof(e.value) = 'null' then grp := grp - e.key; continue; end if;
        if public.crm_q_empty(e.value) then continue; end if;$x$);
  d := replace(d, $x$    if not skip_budget and public.crm_q_budget_text(q->'cuanto') is not null then new.budget := public.crm_q_budget_text(q->'cuanto'); end if;$x$,
                  $x$    if not skip_budget and public.crm_q_budget_text(q->'cuanto') is not null then new.budget := public.crm_q_budget_text(q->'cuanto'); end if;
    if replace_mode and public.crm_q_budget_text(q->'cuanto') is null then new.budget := null; end if;
    if replace_mode and public.crm_q_empty(q->'que'->'bedrooms') then new.bedrooms := null; end if;$x$);
  if (length(d) - length(n0)) < 300 then raise exception 'No se pudo aplicar el modo reemplazo (texto del trigger distinto)'; end if;
  execute d;
end $$;

-- ============ 2) Revisión de texto contra «Lo que busca» ============
create or replace function public.crm_q_fold_text(p text) returns text language sql immutable set search_path = '' as $$
  select lower(translate(coalesce(p, ''), 'ÁÉÍÓÚÜÑáéíóúüñ', 'AEIOUUNaeiouun'))
$$;

-- Distritos de Lima y Callao que menciona un texto, sin los negados («no Cercado», «ni Surco»)
-- ni los de residencia o trabajo actual («alquila en Chorrillos», «trabaja en Lince»).
create or replace function public.crm_q_text_districts(p text) returns text[]
language plpgsql immutable set search_path = '' as $$
declare
  t text := public.crm_q_fold_text(p); r record; pos int; m text; ctx text; out text[] := '{}'; apos int[] := '{}';
begin
  for r in select * from (values
    ('San Juan de Miraflores','san juan de miraflores|sjm'), ('San Juan de Lurigancho','san juan de lurigancho|sjl'),
    ('San Martín de Porres','san martin de porres|smp'), ('Villa María del Triunfo','villa maria del triunfo|vmt'),
    ('Villa El Salvador','villa el salvador'), ('Santa María del Mar','santa maria del mar'), ('Carmen de la Legua','carmen de la legua'),
    ('Magdalena','magdalena del mar|magdalena'), ('Cercado de Lima','cercado de lima|lima cercado|cercado'),
    ('Surco','santiago de surco|surco'), ('Surquillo','surquillo'), ('Jesús María','jesus maria'), ('Pueblo Libre','pueblo libre'),
    ('La Victoria','la victoria'), ('San Borja','san borja'), ('San Isidro','san isidro'), ('San Miguel','san miguel'), ('San Luis','san luis'),
    ('La Molina','la molina'), ('Los Olivos','los olivos'), ('Puente Piedra','puente piedra'), ('Santa Anita','santa anita'),
    ('El Agustino','el agustino'), ('Punta Hermosa','punta hermosa'), ('Punta Negra','punta negra'), ('San Bartolo','san bartolo'),
    ('La Perla','la perla'), ('La Punta','la punta'), ('Miraflores','miraflores'), ('Barranco','barranco'), ('Chorrillos','chorrillos'),
    ('Lince','lince'), ('Breña','brena'), ('Rímac','rimac'), ('Ate','ate vitarte|ate'), ('Comas','comas'), ('Carabayllo','carabayllo'),
    ('Lurín','lurin'), ('Pachacámac','pachacamac'), ('Chaclacayo','chaclacayo'), ('Cieneguilla','cieneguilla'), ('Ancón','ancon'),
    ('Pucusana','pucusana'), ('Callao','callao'), ('Bellavista','bellavista'), ('Ventanilla','ventanilla')
  ) v(name, pat) loop
    loop
      pos := regexp_instr(t, '\m(' || r.pat || ')\M');
      exit when pos = 0;
      m := substring(t from pos for length(regexp_substr(t, '\m(' || r.pat || ')\M')));
      ctx := substring(t from greatest(1, pos - 16) for least(pos - 1, 16));
      t := overlay(t placing repeat('#', length(m)) from pos for length(m));
      continue when ctx ~ '\m(no|ni|sin|excepto|salvo|menos|descart\w*)\M[^.;,()]*$'
                 or ctx ~ '\m(vive|vivo|vivia|alquila|alquilo|trabaja|trabajo|reside|resido)\s+(en|por)\s*$';
      if not (r.name = any(out)) then out := out || r.name; apos := apos || pos; end if;
    end loop;
  end loop;
  return coalesce((select array_agg(x.n order by x.p) from unnest(out, apos) x(n, p)), '{}');
end $$;

-- Montos del texto: presupuesto (con palabra de presupuesto cerca) e inicial (con «inicial», «ahorro»…).
create or replace function public.crm_q_text_money(p text) returns jsonb
language plpgsql immutable set search_path = '' as $$
declare
  t text := public.crm_q_fold_text(p); pos int; m text; ctx text; v numeric; usd boolean; usd_any boolean := false;
  bud numeric[] := '{}'; ini numeric;
  rx text := '(s/\.?\s*|us\$\s*|\$\s*)?\m(\d{1,3}(?:[,.]\d{3})+|\d+)\M(\s*mil\M|\s*k\M)?(\s*(soles|dolares))?';
begin
  loop
    pos := regexp_instr(t, rx);
    exit when pos = 0;
    m := regexp_substr(t, rx);
    ctx := substring(t from greatest(1, pos - 32) for least(pos - 1, 32));
    t := overlay(t placing repeat('#', length(m)) from pos for length(m));
    v := regexp_replace((regexp_match(m, '(\d{1,3}(?:[,.]\d{3})+|\d+)'))[1], '[,.]', '', 'g')::numeric;
    if m ~ '(mil|k)\M' then v := v * 1000; end if;
    continue when v < 20000 or v > 20000000;
    usd := m ~ '(us\$|\$|dolares)';
    if ctx ~ '(inicial|ahorr|separaci|bono|cuota\s*$)' then
      ini := coalesce(ini, v);
    elsif ctx ~ '(alquil|mensual|mantenimiento|ingres|sueldo|gana|precio de jr|universo)' then
      continue;
    elsif ctx ~ '(hasta|presupuesto|maximo|tope|entre|rango|alcanza|precio|busca|pagar|invertir|monto|cuesta)'
          or ctx ~ '\m(de|a|y|-)\s*(s/\.?|us\$|\$)?\s*$' and cardinality(bud) > 0 then
      bud := bud || v; usd_any := usd_any or usd;
    end if;
  end loop;
  return jsonb_build_object(
    'budget_max', (select max(x) from unnest(bud) x),
    'budget_min', case when cardinality(bud) > 1 then (select min(x) from unnest(bud) x) end,
    'currency', case when cardinality(bud) = 0 then null when usd_any then 'USD' else 'PEN' end,
    'inicial', ini);
end $$;

-- Dormitorios mencionados («3 dormitorios», «2 o 3 habitaciones»).
create or replace function public.crm_q_text_bedrooms(p text) returns int[]
language sql immutable set search_path = '' as $$
  select coalesce(array_agg(distinct (x[1])::int), '{}')
  from regexp_matches(public.crm_q_fold_text(p), '\m([1-6])\M(?=[^.;]{0,14}(dorm|habitac|cuarto|recamar))', 'g') x
$$;

-- Lo que falta en «Lo que busca» según un texto (nota de llamada o conversación). Devuelve null si no falta nada.
create or replace function public.crm_qual_text_gaps(p_lead_id uuid, p_text text) returns jsonb
language plpgsql stable security definer set search_path = '' as $$
declare
  q jsonb; cur text[]; nd text[]; miss text[]; bn int[]; cb text; mo jsonb; cmax numeric; cini numeric;
  out jsonb := '{}'::jsonb;
begin
  if public.crm_current_user_id() is null and coalesce(nullif(current_setting('request.jwt.claims', true), '')::jsonb->>'role', '') in ('anon', 'authenticated') then raise exception 'No autorizado'; end if;
  if btrim(coalesce(p_text, '')) = '' then return null; end if;
  select coalesce(case when jsonb_typeof(p.conversation->'qualification') = 'object' then p.conversation->'qualification' end, '{}'::jsonb)
    into q from public.crm_leads l left join public.lead_profiles p on p.phone = l.phone where l.id = p_lead_id;
  if not found then return null; end if;
  q := coalesce(q, '{}'::jsonb);

  -- Dónde: todos los distritos aceptados
  cur := array(select x from jsonb_array_elements_text(case when jsonb_typeof(q->'donde'->'districts') = 'array' then q->'donde'->'districts' else '[]' end) x);
  nd := public.crm_q_text_districts(p_text);
  miss := array(select d from unnest(nd) d where not exists (select 1 from unnest(cur) c where public.crm_norm_district(c) = public.crm_norm_district(d)));
  if cardinality(miss) > 0 then
    out := out || jsonb_build_object('districts_missing', to_jsonb(miss), 'districts_current', to_jsonb(cur));
  end if;

  -- Qué: dormitorios
  bn := public.crm_q_text_bedrooms(p_text);
  cb := nullif(q->'que'->>'bedrooms', '');
  if cardinality(bn) > 0 and (cb is null or cb !~ '^\d+$' or not (cb::int = any(bn))) then
    out := out || jsonb_build_object('bedrooms_note', bn[1], 'bedrooms_current', cb);
  end if;

  -- Cuánto: presupuesto (y presupuesto que en realidad es la cuota inicial)
  mo := public.crm_q_text_money(p_text);
  cmax := case when (q->'cuanto'->>'budget_max') ~ '^\d+(\.\d+)?$' then (q->'cuanto'->>'budget_max')::numeric end;
  cini := coalesce(case when (q->'cuanto'->>'inicial') ~ '^\d+(\.\d+)?$' then (q->'cuanto'->>'inicial')::numeric end,
                   case when (q->'cuanto'->>'down_payment') ~ '^\d+(\.\d+)?$' then (q->'cuanto'->>'down_payment')::numeric end,
                   (mo->>'inicial')::numeric);
  if cmax is not null and cini is not null and cmax = cini then
    out := out || jsonb_build_object('budget_is_inicial', true, 'inicial', cini);
  end if;
  if mo->>'budget_max' is not null and (cmax is null or abs(cmax - (mo->>'budget_max')::numeric) > 1
       or coalesce(q->'cuanto'->>'currency', 'PEN') <> coalesce(mo->>'currency', 'PEN')) then
    out := out || jsonb_build_object('budget_note', mo - 'inicial');
  end if;
  if out ? 'budget_is_inicial' or out ? 'budget_note' then
    out := out || jsonb_build_object('budget_current', public.crm_q_budget_text(q->'cuanto'));
  end if;

  return case when out = '{}'::jsonb then null else out end;
end $$;
revoke all on function public.crm_qual_text_gaps(uuid, text) from public, anon;
grant execute on function public.crm_qual_text_gaps(uuid, text) to authenticated;

-- Revisión de la última nota del lead (la que el asesor no haya marcado como revisada).
create or replace function public.crm_qual_gaps(p_lead_id uuid) returns jsonb
language plpgsql stable security definer set search_path = '' as $$
declare n record; ok text; g jsonb;
begin
  if public.crm_current_user_id() is null and coalesce(nullif(current_setting('request.jwt.claims', true), '')::jsonb->>'role', '') in ('anon', 'authenticated') then raise exception 'No autorizado'; end if;
  select id, body, coalesce(updated_at, created_at) as at into n from public.crm_notes
   where lead_id = p_lead_id and body !~* '^Próxima acción reprogramada' order by created_at desc limit 1;
  if not found then return null; end if;
  select p.conversation->>'qualification_review_ok' into ok from public.crm_leads l join public.lead_profiles p on p.phone = l.phone where l.id = p_lead_id;
  if ok = n.id::text || '|' || n.at::text then return null; end if;
  g := public.crm_qual_text_gaps(p_lead_id, n.body);
  return case when g is null then null else g || jsonb_build_object('note_id', n.id, 'note_at', n.at) end;
end $$;
revoke all on function public.crm_qual_gaps(uuid) from public, anon;
grant execute on function public.crm_qual_gaps(uuid) to authenticated;

-- «No corresponde»: el asesor revisó la nota y Lo que busca ya está bien.
create or replace function public.crm_qual_gaps_dismiss(p_lead_id uuid, p_note_id uuid) returns void
language plpgsql security definer set search_path = '' as $$
declare v_phone text; v_at timestamptz;
begin
  if public.crm_current_user_id() is null then raise exception 'No autorizado'; end if;
  select phone into v_phone from public.crm_leads where id = p_lead_id;
  select coalesce(updated_at, created_at) into v_at from public.crm_notes where id = p_note_id and lead_id = p_lead_id;
  if v_phone is null or v_at is null then raise exception 'No encontrado'; end if;
  insert into public.lead_profiles(phone, conversation) values (v_phone, '{}'::jsonb) on conflict (phone) do nothing;
  update public.lead_profiles set conversation = coalesce(conversation, '{}'::jsonb) || jsonb_build_object('qualification_review_ok', p_note_id::text || '|' || v_at::text)
   where phone = v_phone;
end $$;
revoke all on function public.crm_qual_gaps_dismiss(uuid, uuid) from public, anon;
grant execute on function public.crm_qual_gaps_dismiss(uuid, uuid) to authenticated;

-- ============ 3) Actualización completa por el asesor ============
-- p_changes = {"donde":{"districts":[...]}, "cuanto":{"budget_max":null, ...}}: null borra ese dato.
-- Una sola llamada = una sola versión nueva en el historial.
create or replace function public.crm_qualification_set(p_lead_id uuid, p_changes jsonb) returns json
language plpgsql security definer set search_path = '' as $$
declare v_phone text; g text; clean jsonb := '{}'::jsonb; q jsonb;
begin
  if public.crm_current_user_id() is null then raise exception 'No autorizado'; end if;
  if jsonb_typeof(p_changes) is distinct from 'object' then raise exception 'Datos inválidos'; end if;
  for g in select jsonb_object_keys(p_changes) loop
    if g not in ('que','donde','cuanto','como','cuando') or jsonb_typeof(p_changes->g) <> 'object' then raise exception 'Bloque inválido: %', g; end if;
    clean := clean || jsonb_build_object(g, p_changes->g);
  end loop;
  if clean = '{}'::jsonb then return null; end if;
  select phone into v_phone from public.crm_leads where id = p_lead_id;
  if v_phone is null then raise exception 'Prospecto no encontrado'; end if;
  perform set_config('crm.writer', 'asesor', true);
  perform set_config('crm.qual_replace', 'on', true);
  insert into public.lead_profiles(phone, conversation) values (v_phone, '{}'::jsonb) on conflict (phone) do nothing;
  update public.lead_profiles
     set conversation = coalesce(case when jsonb_typeof(conversation) = 'object' then conversation end, '{}'::jsonb)
                        || jsonb_build_object('qualification', clean),
         updated_at = now()
   where phone = v_phone
  returning conversation->'qualification' into q;
  perform set_config('crm.qual_replace', '', true);
  perform set_config('crm.writer', '', true);
  return q;
end $$;
revoke all on function public.crm_qualification_set(uuid, jsonb) from public, anon;
grant execute on function public.crm_qualification_set(uuid, jsonb) to authenticated;

-- ============ Ficha: historial y revisión ============
do $$
declare d text := pg_get_functiondef('public.crm_lead_detail'::regproc); n0 text;
begin
  if position('qual_history' in d) > 0 then return; end if;
  n0 := d;
  d := replace(d, $x$    'referral', (select$x$, $x$    'qual_history', coalesce((select json_agg(json_build_object('q', h.qualification, 'writer', h.writer, 'by', u.full_name, 'at', h.created_at) order by h.created_at desc)
                  from (select * from public.crm_qualification_history where phone = v_phone order by created_at desc limit 30) h
                  left join public.crm_users u on u.id = h.changed_by), '[]'::json),
    'qual_gaps', public.crm_qual_gaps(p_lead_id),
    'referral', (select$x$);
  if d = n0 then raise exception 'No se pudo ampliar crm_lead_detail'; end if;
  execute d;
end $$;
