-- Backfill del filtro de los 5 (ejecutar después de sql/filtro_cinco_fuente_unica.sql, en una sola transacción).
-- 1) Respaldo completo de lead_profiles. 2) Cada fila pasa por el trigger en modo backfill: completa el JSON desde las
-- columnas y las columnas desde el JSON, sin pisar datos. Los conflictos (dato distinto en los dos lados) NO se
-- resuelven: ambos lados quedan como estaban y el caso se lista en conversation->'qualification_conflicts'.
-- 3) Reporte.

create table if not exists public.lead_profiles_backup_20261205 as select * from public.lead_profiles;
alter table public.lead_profiles_backup_20261205 enable row level security;
revoke all on public.lead_profiles_backup_20261205 from anon, authenticated;

select set_config('crm.backfill', 'on', true);
update public.lead_profiles set updated_at = updated_at;
select set_config('crm.backfill', '', true);

-- Reporte: qué se completó en cada lead y qué conflictos quedaron para revisión
with b as (select * from public.lead_profiles_backup_20261205),
pairs as (
  select lp.phone,
    array_remove(array[
      case when coalesce(b.intent,'') is distinct from coalesce(lp.intent,'') then 'columna intent' end,
      case when coalesce(b.district,'') is distinct from coalesce(lp.district,'') then 'columna district' end,
      case when coalesce(b.bedrooms,'') is distinct from coalesce(lp.bedrooms,'') then 'columna bedrooms' end,
      case when coalesce(b.budget,'') is distinct from coalesce(lp.budget,'') then 'columna budget' end
    ] || array(select 'JSON ' || g || '.' || k
                 from jsonb_each(coalesce(lp.conversation->'qualification','{}'::jsonb)) gq(g, gv),
                      jsonb_each(case when jsonb_typeof(gv) = 'object' then gv else '{}'::jsonb end) kv(k, v)
                where public.crm_q_empty(b.conversation->'qualification'->g->k)
                   or (b.conversation->'qualification'->g->k) is distinct from v), null) as completed,
    lp.conversation->'qualification_conflicts' as conflicts
  from public.lead_profiles lp join b using (phone)
)
select phone, array_to_string(completed, ', ') as completado, conflicts as conflictos_para_revisar
  from pairs where cardinality(completed) > 0 or conflicts is not null
 order by (conflicts is not null) desc, phone;
