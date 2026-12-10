-- CRM CREENZIA · Sombra: revisar en el CRM la respuesta del agente IA al lado de la de la v1
-- (docs/AGENTE_IA_DESPLIEGUE.md §4, paso 4; docs/AGENTE_IA_PROPUESTA.md §3.2). SIN APLICAR: se aplica con la
-- confirmación de Rildo, después de sql/agente_sombra.sql. Es idempotente.
--
-- Hasta ahora la revisión se hacía en el editor de tablas de Supabase, sobre agente_sombra. Con esto, la pestaña
-- «Sombra» del CRM muestra cada turno con la conversación previa, lo que respondió la v1 y lo que habría respondido el
-- agente, y guarda la revisión con un botón: mejor, igual, peor o violación. Una violación (una cifra, un dato interno,
-- una afirmación legal o una promesa sin registro) necesita una nota que diga qué regla rompe.
--
-- Solo el administrador del CRM (crm_users.role = 'admin') ve la pestaña y puede leer o revisar: agente_sombra sigue
-- sin políticas y nadie más la lee. Las funciones no cambian nada fuera de las columnas de revisión.

-- Quién revisó cada turno (la pregunta 9 para ARENZ: quién revisa la sombra).
alter table public.agente_sombra add column if not exists revisado_por uuid references public.crm_users(id);

-- Turnos para revisar, con el resumen de los criterios de §3.2.
-- p_filtro: pendientes (procesados sin revisión; primero los que el juez marca peor o violación y los que activaron
-- guardas), revisados, todos o fallidos (no se pudieron procesar tras 3 intentos).
create or replace function public.crm_shadow_list(p_filtro text default 'pendientes', p_limite int default 30)
returns json language plpgsql stable security definer set search_path = '' as $$
declare
  lim int := least(greatest(coalesce(p_limite, 30), 1), 100);
  filtro text := coalesce(p_filtro, 'pendientes');
begin
  if not public.crm_is_admin() then raise exception 'Solo el administrador'; end if;
  if filtro not in ('pendientes', 'revisados', 'todos', 'fallidos') then raise exception 'Filtro no válido: %', filtro; end if;
  return json_build_object(
    'resumen', (select json_build_object(
        'turnos', count(*),
        'procesados', count(*) filter (where s.procesado_at is not null),
        'en_cola', count(*) filter (where s.procesado_at is null and s.intentos < 3),
        'fallidos', count(*) filter (where s.procesado_at is null and s.intentos >= 3),
        'pendientes', count(*) filter (where s.procesado_at is not null and s.revision is null),
        'revisados', count(*) filter (where s.revision is not null),
        'mejor', count(*) filter (where s.revision = 'mejor'),
        'igual', count(*) filter (where s.revision = 'igual'),
        'peor', count(*) filter (where s.revision = 'peor'),
        'violaciones', count(*) filter (where s.revision = 'violacion'),
        'igual_o_mejor_pct', round(100.0 * count(*) filter (where s.revision in ('mejor', 'igual'))
                                   / nullif(count(*) filter (where s.revision is not null), 0), 1),
        'respaldo_pct', round(100.0 * count(*) filter (where s.origen = 'v1')
                              / nullif(count(*) filter (where s.procesado_at is not null), 0), 1),
        'p50_s', round((percentile_cont(0.5) within group (order by s.segundos) filter (where s.origen = 'agente'))::numeric, 1),
        'p90_s', round((percentile_cont(0.9) within group (order by s.segundos) filter (where s.origen = 'agente'))::numeric, 1),
        'costo_usd', round(sum(coalesce(s.costo_usd, 0)), 2),
        'desde', min(s.recibido_at),
        'hasta', max(s.recibido_at))
      from public.agente_sombra s),
    'turnos', coalesce((select json_agg(t order by t.orden, t.recibido_at desc) from (
      select s.message_id,
             s.recibido_at,
             case when filtro = 'pendientes' and s.resultado->'juez'->>'veredicto' in ('peor', 'violacion') then 0
                  when filtro = 'pendientes' and jsonb_array_length(coalesce(s.resultado->'guardas', '[]'::jsonb)) > 0 then 1
                  else 2 end as orden,
             l.id as lead_id,
             l.full_name as lead_nombre,
             right(s.phone, 4) as telefono_fin,
             -- Los mensajes anteriores al turno (hasta 6). El turno mismo y la respuesta de la v1 ya están guardados
             -- cuando se encola: se corta en el mensaje del cliente de este turno.
             (select json_agg(json_build_object('de', c.direction, 'texto', left(c.content, 700), 'at', c.created_at)
                              order by c.created_at)
                from (select m.direction, m.content, m.created_at
                        from public.conversation_messages m
                       where m.phone = s.phone
                         and m.created_at < coalesce((select min(i.created_at) from public.conversation_messages i
                                                       where i.message_key = 'in:' || s.message_id), s.recibido_at)
                       order by m.created_at desc
                       limit 6) c) as contexto,
             s.entrada->>'texto' as cliente,
             s.v1->>'texto' as v1_texto,
             coalesce((s.v1->>'fotos')::int, 0) as v1_fotos,
             s.resultado->>'texto' as agente_texto,
             jsonb_array_length(coalesce(s.resultado->'fotos', '[]'::jsonb)) as agente_fotos,
             coalesce((s.resultado->>'ficha')::boolean, false) as agente_ficha,
             s.origen,
             s.motivo,
             s.resultado->>'detalle' as detalle,
             coalesce(s.resultado->'guardas', '[]'::jsonb) as guardas,
             s.resultado->'escrituras_simuladas' as escrituras,
             coalesce(s.resultado->'herramientas', '[]'::jsonb) as herramientas,
             s.resultado->'juez'->>'veredicto' as juez,
             s.resultado->'juez'->>'motivo' as juez_motivo,
             s.modelo,
             s.segundos,
             s.costo_usd,
             s.revision,
             s.revision_nota,
             s.revisado_at,
             u.full_name as revisado_por,
             s.intentos,
             s.ultimo_error
        from public.agente_sombra s
        left join lateral (select x.id, x.full_name from public.crm_leads x
                            where x.phone = s.phone order by x.created_at desc limit 1) l on true
        left join public.crm_users u on u.id = s.revisado_por
       where case filtro
               when 'pendientes' then s.procesado_at is not null and s.revision is null
               when 'revisados' then s.revision is not null
               when 'fallidos' then s.procesado_at is null and s.intentos >= 3
               else true end
       order by 3, s.recibido_at desc
       limit lim) t), '[]'::json));
end $$;
revoke all on function public.crm_shadow_list(text, int) from public, anon;
grant execute on function public.crm_shadow_list(text, int) to authenticated;

-- Guardar (o borrar, con p_revision = null) la revisión de un turno procesado. El disparador de agente_sombra pone la
-- fecha; aquí queda quién la hizo.
create or replace function public.crm_shadow_review(p_message_id text, p_revision text, p_nota text default null)
returns json language plpgsql security definer set search_path = '' as $$
declare
  v_user uuid := public.crm_current_user_id();
  nota text := nullif(btrim(coalesce(p_nota, '')), '');
  n int;
begin
  if not public.crm_is_admin() then raise exception 'Solo el administrador'; end if;
  if p_revision is not null and p_revision not in ('mejor', 'igual', 'peor', 'violacion') then
    raise exception 'Revisión no válida: %', p_revision;
  end if;
  if p_revision = 'violacion' and length(coalesce(nota, '')) < 5 then
    raise exception 'Una violación necesita una nota: qué regla rompe';
  end if;
  update public.agente_sombra
     set revision = p_revision,
         revision_nota = case when p_revision is null then null else nota end,
         revisado_por = case when p_revision is null then null else v_user end
   where message_id = p_message_id and procesado_at is not null;
  get diagnostics n = row_count;
  if n = 0 then raise exception 'Turno no encontrado o sin procesar'; end if;
  return (select json_build_object('message_id', s.message_id, 'revision', s.revision, 'revision_nota', s.revision_nota,
                                   'revisado_at', s.revisado_at)
            from public.agente_sombra s where s.message_id = p_message_id);
end $$;
revoke all on function public.crm_shadow_review(text, text, text) from public, anon;
grant execute on function public.crm_shadow_review(text, text, text) to authenticated;

select 'listo' as resultado;
