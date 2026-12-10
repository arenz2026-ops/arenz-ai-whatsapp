-- Agente IA · campaña (fase 5, docs/AGENTE_IA_PROPUESTA.md §2.3, §2.8 y §3.4). APLICADO en producción el 10/12 con la
-- confirmación de Rildo (migración agente_campana, con las filas de crm_ad_units de los 3 anuncios con leads). Es
-- idempotente: se puede volver a correr.
--
-- Con AGENTE_IA=campana el agente responde a los leads de las unidades con campaña activa (crm_ad_campaigns) y sus
-- escrituras (datos del lead, visitas, derivaciones) se guardan en el mismo commit atómico de la v1
-- (commit_webhook_message[_with_handoff]): no hace falta otra tabla para eso. Aquí van:
--   1. crm_ad_units: qué unidad muestra cada anuncio de Meta. Es la forma más segura de reconocer la unidad del
--      anuncio (no depende del texto). Sin la tabla, o sin la fila del anuncio, el bot la reconoce por el texto, como
--      hoy.
--   2. Las métricas semanales de §3.4, las mismas para la v1 y el agente, para comparar los dos grupos del A/B
--      (AGENTE_IA_PORCENTAJE) o la semana anterior: solo leads de campaña (agente_campana_semanal) y, con
--      AGENTE_IA=on (fase 6, el agente atiende a todos los leads), todos (agente_todos_semanal).
--
-- Cada turno guarda en conversation_messages.extraction (mensaje del cliente) quién respondió:
--   extraction->>'intent' = 'agente'  respondió el agente; extraction->'agente' = {origen, modelo, costo, segundos,
--                                      guardas, escrituras, herramientas…} (agente/campana.py:traza)
--   extraction ? '_agente'            el agente lo intentó y respondió la v1; extraction->'_agente'->>'motivo' dice
--                                      por qué (sin_modelo, error_modelo, tiempo, guardas, herramienta…)
--   ninguno de los dos                 la v1, sin agente (AGENTE_IA=off, otro grupo del A/B o, con campana, un lead
--                                      sin campaña)
--
-- Apagar el agente: AGENTE_IA=off en Render (vuelve la v1 al instante; la memoria del agente queda en la sesión y no
-- molesta). Las vistas solo leen.

-- ============ 1. Anuncio → unidad ============
create table if not exists public.crm_ad_units (
  source_id text primary key,                   -- el id del anuncio de Meta (crm_ad_referrals.source_id)
  public_reference text not null,               -- la unidad que muestra (inventory_properties.public_reference)
  ad_name text,                                 -- p. ej. "A1 Universo"
  active boolean not null default true,
  created_at timestamptz not null default now()
);
alter table public.crm_ad_units enable row level security;   -- sin políticas: solo la clave de servicio del bot
revoke all on table public.crm_ad_units from anon, authenticated;

-- Cómo llenarla. Los anuncios por los que ya llegaron clientes, con su texto, para reconocer cada uno:
--   select source_id, max(headline) as titular, max(body) as texto, count(*) as leads, max(received_at) as ultimo
--   from public.crm_ad_referrals where source_id is not null group by source_id order by ultimo desc;
-- y una fila por anuncio:
--   insert into public.crm_ad_units (source_id, public_reference, ad_name) values ('<source_id>', '<C2-…>', 'A1 Universo')
--   on conflict (source_id) do update set public_reference = excluded.public_reference, ad_name = excluded.ad_name,
--                                         active = true;

-- ============ 2. Métricas (§3.4) ============
-- Precios de lista para el costo de la v1 (gpt-4.1-mini, US$ por millón de tokens). El del agente ya viene calculado
-- en cada turno (agente/modelos.py).
create or replace function public.agente_costo_openai(p_uso jsonb)
returns numeric language sql immutable set search_path = '' as $$
  select coalesce(sum(coalesce((c->>'entrada')::numeric, 0) * 0.40 + coalesce((c->>'salida')::numeric, 0) * 1.60), 0)
         / 1000000
  from jsonb_array_elements(case when jsonb_typeof(p_uso) = 'array' then p_uso else '[]'::jsonb end) c
$$;
revoke all on function public.agente_costo_openai(jsonb) from public, anon, authenticated;

-- Un turno = un mensaje del cliente que el bot procesó.
create or replace view public.agente_campana_turnos with (security_invoker = true) as
select
  m.phone,
  m.created_at,
  (date_trunc('week', m.created_at at time zone 'America/Lima'))::date as semana,
  case when m.extraction->>'intent' = 'agente' then 'agente'
       when m.extraction ? '_agente' then 'respaldo_v1'
       else 'v1' end as respondio,
  coalesce(m.extraction->'agente', m.extraction->'_agente') as agente,
  coalesce(m.extraction->'agente', m.extraction->'_agente')->>'motivo' as motivo,
  coalesce((coalesce(m.extraction->'agente', m.extraction->'_agente')->>'costo')::numeric, 0) as costo_agente_usd,
  public.agente_costo_openai(m.extraction->'_uso_openai') as costo_openai_usd,
  (coalesce(m.extraction->'agente', m.extraction->'_agente')->>'segundos')::numeric as segundos_agente,
  extract(epoch from (p.processed_at - p.claimed_at)) as segundos_hasta_guardar
from public.conversation_messages m
left join public.processed_messages p on p.message_id = substr(m.message_key, 4)
where m.direction = 'inbound' and m.message_key like 'in:%';
revoke all on table public.agente_campana_turnos from anon, authenticated;

-- Un lead = un teléfono, en la semana de su primer mensaje (hora de Lima).
-- grupo: 'agente' si el agente atendió o intentó atender al menos un turno (aunque cayera a la v1); si no, 'v1'. Es la
-- comparación por intención de tratar: un lead del agente que cayó a la v1 sigue contando para el agente.
-- de_campana: llegó por un anuncio con etiqueta de Meta, está o estuvo en el guion de campaña o el agente lo atendió
-- por una campaña (state.agente.campana). Que lo atendiera el agente no basta: con AGENTE_IA=on también atiende a los
-- leads sin anuncio. (Un lead de la v1 que llegó con el texto del anuncio sin etiqueta y ya terminó el guion puede
-- quedar fuera.)
create or replace view public.agente_campana_leads with (security_invoker = true) as
with turnos as (
  select phone,
         min(created_at) as primer_mensaje,
         count(*) as mensajes_cliente,
         count(*) filter (where respondio = 'agente') as turnos_agente,
         count(*) filter (where respondio = 'respaldo_v1') as turnos_respaldo,
         sum(costo_agente_usd + costo_openai_usd) as costo_usd
  from public.agente_campana_turnos
  group by phone
),
ultimo as (
  select distinct on (phone) phone, direction, content, created_at
  from public.conversation_messages
  order by phone, created_at desc
)
select
  t.phone,
  (date_trunc('week', t.primer_mensaje at time zone 'America/Lima'))::date as semana,
  case when t.turnos_agente + t.turnos_respaldo > 0 then 'agente' else 'v1' end as grupo,
  (exists (select 1 from public.crm_ad_referrals r where r.phone = t.phone)
     or coalesce(s.state ? 'campaign', false)
     or s.state->'agente'->>'campana' is not null
     or coalesce(s.summary like 'Lead de la campaña%', false)) as de_campana,
  t.mensajes_cliente,
  t.turnos_agente,
  t.turnos_respaldo,
  s.stage,
  -- Calificación completa: nombre, plazo y forma de pago guardados (los cinco filtros que ve el asesor).
  nullif(s.state->>'customer_name', '') is not null as con_nombre,
  nullif(b.state->'criteria'->>'purchase_timeline', '') is not null as con_plazo,
  nullif(b.state->'criteria'->>'payment_method', '') is not null as con_pago,
  (nullif(s.state->>'customer_name', '') is not null
     and nullif(b.state->'criteria'->>'purchase_timeline', '') is not null
     and nullif(b.state->'criteria'->>'payment_method', '') is not null) as calificacion_completa,
  (select count(*) from public.handoff_requests h where h.phone = t.phone and h.request_type = 'visit') as visitas,
  (select count(*) from public.handoff_requests h where h.phone = t.phone and h.request_type <> 'visit') as derivaciones,
  -- Abandono: el último mensaje es del bot y pasaron 24 h sin respuesta. "Tras pregunta" si ese mensaje terminaba en
  -- una pregunta (sin contar la marca interna "Ref. …"); si no, tras un cierre o una respuesta sin pregunta.
  (u.direction = 'outbound' and u.created_at < now() - interval '24 hours') as abandono,
  (u.direction = 'outbound' and u.created_at < now() - interval '24 hours'
     and right(regexp_replace(u.content, '(\s*Ref\. [A-Za-z0-9-]+)+\s*$', ''), 8) like '%?%') as abandono_tras_pregunta,
  round(t.costo_usd, 6) as costo_usd
from turnos t
left join public.conversation_sessions s on s.phone = t.phone
left join public.conversation_searches b on b.search_id::text = s.state->>'active_search_id'
left join ultimo u on u.phone = t.phone;
revoke all on table public.agente_campana_leads from anon, authenticated;

-- Por semana y grupo, solo leads de campaña: lo que se compara entre la v1 y el agente.
-- Datos con evidencia y derivaciones innecesarias no salen de SQL: los da la revisión de una muestra (eval/).
create or replace view public.agente_campana_semanal with (security_invoker = true) as
select
  semana,
  grupo,
  count(*) as leads,
  round(100.0 * count(*) filter (where calificacion_completa) / nullif(count(*), 0), 1) as calificacion_completa_pct,
  round(100.0 * count(*) filter (where con_plazo) / nullif(count(*), 0), 1) as con_plazo_pct,
  round(100.0 * count(*) filter (where con_pago) / nullif(count(*), 0), 1) as con_pago_pct,
  sum(visitas) as visitas,
  round(sum(visitas)::numeric / nullif(count(*), 0), 3) as visitas_por_lead,
  sum(derivaciones) as derivaciones,
  count(*) filter (where abandono_tras_pregunta) as abandono_tras_pregunta,
  count(*) filter (where abandono and not abandono_tras_pregunta) as abandono_tras_cierre,
  round(avg(costo_usd), 4) as costo_por_conversacion_usd
from public.agente_campana_leads
where de_campana
group by semana, grupo;
revoke all on table public.agente_campana_semanal from anon, authenticated;

-- Por semana y grupo, todos los leads (con y sin anuncio): la comparación de AGENTE_IA=on (fase 6). Las solicitudes
-- sin opciones para los criterios del cliente (no_match) cuentan en derivaciones.
create or replace view public.agente_todos_semanal with (security_invoker = true) as
select
  semana,
  grupo,
  count(*) as leads,
  count(*) filter (where de_campana) as de_campana,
  round(100.0 * count(*) filter (where calificacion_completa) / nullif(count(*), 0), 1) as calificacion_completa_pct,
  round(100.0 * count(*) filter (where con_plazo) / nullif(count(*), 0), 1) as con_plazo_pct,
  round(100.0 * count(*) filter (where con_pago) / nullif(count(*), 0), 1) as con_pago_pct,
  sum(visitas) as visitas,
  round(sum(visitas)::numeric / nullif(count(*), 0), 3) as visitas_por_lead,
  sum(derivaciones) as derivaciones,
  count(*) filter (where abandono_tras_pregunta) as abandono_tras_pregunta,
  count(*) filter (where abandono and not abandono_tras_pregunta) as abandono_tras_cierre,
  round(avg(costo_usd), 4) as costo_por_conversacion_usd
from public.agente_campana_leads
group by semana, grupo;
revoke all on table public.agente_todos_semanal from anon, authenticated;

-- Por semana: turnos del agente, respaldo a la v1 por motivo, guardas, latencia y costo por turno.
create or replace view public.agente_campana_turnos_semanal with (security_invoker = true) as
with base as (
  select * from public.agente_campana_turnos where respondio <> 'v1'
)
select
  b.semana,
  count(*) as turnos_intentados,
  count(*) filter (where respondio = 'agente') as respondio_el_agente,
  round(100.0 * count(*) filter (where respondio = 'respaldo_v1') / nullif(count(*), 0), 1) as respaldo_pct,
  (select jsonb_object_agg(motivo, n) from (
     select coalesce(x.motivo, '?') as motivo, count(*) as n from base x
     where x.semana = b.semana and x.respondio = 'respaldo_v1' group by 1) m) as respaldo_por_motivo,
  (select jsonb_object_agg(codigo, n) from (
     select split_part(g, ':', 1) as codigo, count(*) as n
     from base x, jsonb_array_elements_text(coalesce(x.agente->'guardas', '[]'::jsonb)) g
     where x.semana = b.semana group by 1) c) as guardas,
  round(percentile_cont(0.5) within group (order by segundos_agente)::numeric, 2) as segundos_agente_p50,
  round(percentile_cont(0.9) within group (order by segundos_agente)::numeric, 2) as segundos_agente_p90,
  round(percentile_cont(0.5) within group (order by segundos_hasta_guardar)::numeric, 2) as segundos_hasta_guardar_p50,
  round(percentile_cont(0.9) within group (order by segundos_hasta_guardar)::numeric, 2) as segundos_hasta_guardar_p90,
  round(avg(costo_agente_usd + costo_openai_usd), 5) as costo_por_turno_usd
from base b
group by b.semana;
revoke all on table public.agente_campana_turnos_semanal from anon, authenticated;

-- Consultas de ejemplo:
--   select * from public.agente_campana_semanal order by semana desc, grupo;
--   select * from public.agente_todos_semanal order by semana desc, grupo;   -- con AGENTE_IA=on
--   select * from public.agente_campana_turnos_semanal order by semana desc;
--   -- los turnos que cayeron a la v1 esta semana, con su motivo:
--   select created_at, phone, motivo, agente->'guardas' from public.agente_campana_turnos
--   where respondio = 'respaldo_v1' and semana = (date_trunc('week', now() at time zone 'America/Lima'))::date
--   order by created_at desc;
