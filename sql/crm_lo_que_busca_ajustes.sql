-- CRM CREENZIA · ajustes de lectura de notas para «Lo que busca» (09/12/2026)
-- 1) Dormitorios: no confunde la numeración «1) dormitorios necesarios» con un dato.
-- 2) Presupuesto: un monto equivalente entre paréntesis («(unos 520 mil soles)») no cuenta; cada monto lleva su moneda;
--    el rango solo se arma con dos montos seguidos («S/ 200,000 a 300,000»), no con «en torno a S/ 343,000».
--    Precios de opciones presentadas («opciones … empiezan», «se le presentó») no son presupuesto.
-- 3) «No corresponde»: la marca de revisado compara la nota por id y hora en segundos (sin depender del formato de fecha).

create or replace function public.crm_q_text_bedrooms(p text) returns int[]
language sql immutable set search_path = '' as $$
  select coalesce(array_agg(distinct (x[1])::int), '{}')
  from regexp_matches(public.crm_q_fold_text(p), '\m([1-6])\M(?![).])(?=[^.;]{0,14}(dorm|habitac|cuarto|recamar))', 'g') x
$$;

create or replace function public.crm_q_text_money(p text) returns jsonb
language plpgsql immutable set search_path = '' as $$
declare
  t text := public.crm_q_fold_text(p); pos int; m text; ctx text; v numeric; usd boolean;
  bud numeric[] := '{}'; cur text[] := '{}'; ini numeric; i int;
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
    continue when ctx ~ '\(\s*(unos|aprox\w*|equivalente\w*|~|como)?\s*$';                 -- equivalente entre paréntesis
    usd := m ~ '(us\$|\$|dolares)';
    if ctx ~ '(inicial|ahorr|separaci|bono|cuota\s*$)' then
      ini := coalesce(ini, v);
    elsif ctx ~ '(alquil|mensual|mantenimiento|ingres|sueldo|gana|precio de jr|universo|presento|presentó|opcion|empiezan|cuesta|valor de)' then
      continue;
    elsif ctx ~ '(hasta|presupuesto|maximo|tope|entre|rango|alcanza|busca|pagar|invertir|monto)'
          or (cardinality(bud) > 0 and ctx ~ '#\s*(a|al|y|-)\s*(s/\.?|us\$|\$)?\s*$') then
      bud := bud || v; cur := cur || case when usd then 'USD' else 'PEN' end;
    end if;
  end loop;
  if cardinality(bud) = 0 then
    return jsonb_build_object('budget_max', null, 'budget_min', null, 'currency', null, 'inicial', ini);
  end if;
  i := (select x.o from unnest(bud) with ordinality x(v, o) order by x.v desc limit 1);
  return jsonb_build_object(
    'budget_max', bud[i],
    'budget_min', case when cardinality(bud) > 1 then (select min(x) from unnest(bud) x) end,
    'currency', cur[i],
    'inicial', ini);
end $$;

create or replace function public.crm_qual_gaps(p_lead_id uuid) returns jsonb
language plpgsql stable security definer set search_path = '' as $$
declare n record; ok text; g jsonb;
begin
  if public.crm_current_user_id() is null and coalesce(nullif(current_setting('request.jwt.claims', true), '')::jsonb->>'role', '') in ('anon', 'authenticated') then raise exception 'No autorizado'; end if;
  select id, body, floor(extract(epoch from coalesce(updated_at, created_at)))::bigint as at, coalesce(updated_at, created_at) as at_ts
    into n from public.crm_notes
   where lead_id = p_lead_id and body !~* '^Próxima acción reprogramada' order by created_at desc limit 1;
  if not found then return null; end if;
  select p.conversation->>'qualification_review_ok' into ok from public.crm_leads l join public.lead_profiles p on p.phone = l.phone where l.id = p_lead_id;
  if ok = n.id::text || '|' || n.at::text then return null; end if;
  g := public.crm_qual_text_gaps(p_lead_id, n.body);
  return case when g is null then null else g || jsonb_build_object('note_id', n.id, 'note_at', n.at_ts) end;
end $$;
-- Los mismos permisos que en crm_lo_que_busca_completo.sql: solo usuarios del CRM, nunca anon.
revoke all on function public.crm_qual_gaps(uuid) from public, anon;
grant execute on function public.crm_qual_gaps(uuid) to authenticated;

create or replace function public.crm_qual_gaps_dismiss(p_lead_id uuid, p_note_id uuid) returns void
language plpgsql security definer set search_path = '' as $$
declare v_phone text; v_at bigint;
begin
  if public.crm_current_user_id() is null then raise exception 'No autorizado'; end if;
  select phone into v_phone from public.crm_leads where id = p_lead_id;
  select floor(extract(epoch from coalesce(updated_at, created_at)))::bigint into v_at from public.crm_notes where id = p_note_id and lead_id = p_lead_id;
  if v_phone is null or v_at is null then raise exception 'No encontrado'; end if;
  insert into public.lead_profiles(phone, conversation) values (v_phone, '{}'::jsonb) on conflict (phone) do nothing;
  update public.lead_profiles set conversation = coalesce(conversation, '{}'::jsonb) || jsonb_build_object('qualification_review_ok', p_note_id::text || '|' || v_at::text)
   where phone = v_phone;
end $$;
revoke all on function public.crm_qual_gaps_dismiss(uuid, uuid) from public, anon;
grant execute on function public.crm_qual_gaps_dismiss(uuid, uuid) to authenticated;

select 'ajustes aplicados' as resultado;
