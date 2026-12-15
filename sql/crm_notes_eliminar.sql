-- Eliminar notas desde el CRM (autor de la nota o administrador).
-- La nota sale de la ficha, pero se guarda una copia en crm_notes_eliminadas por si hay que recuperarla.
-- «Lo que busca» se vuelve a generar sin esa nota.

create table if not exists public.crm_notes_eliminadas (
  id uuid primary key,
  lead_id uuid,
  author_id uuid,
  body text,
  created_at timestamptz,
  updated_at timestamptz,
  updated_by uuid,
  deleted_at timestamptz not null default now(),
  deleted_by uuid
);
alter table public.crm_notes_eliminadas enable row level security;
revoke all on public.crm_notes_eliminadas from anon, authenticated;

create or replace function public.crm_note_delete(p_note_id uuid)
returns void language plpgsql security definer set search_path = '' as $$
declare n public.crm_notes%rowtype; v_me uuid := public.crm_current_user_id(); v_phone text;
begin
  if v_me is null then raise exception 'No autorizado'; end if;
  select * into n from public.crm_notes where id = p_note_id;
  if not found then raise exception 'La nota ya no existe'; end if;
  if n.author_id is distinct from v_me and not public.crm_is_admin() then
    raise exception 'Solo quien escribió la nota o el administrador puede eliminarla';
  end if;
  insert into public.crm_notes_eliminadas(id, lead_id, author_id, body, created_at, updated_at, updated_by, deleted_by)
  values (n.id, n.lead_id, n.author_id, n.body, n.created_at, n.updated_at, n.updated_by, v_me)
  on conflict (id) do nothing;
  delete from public.crm_notes where id = p_note_id;
  select phone into v_phone from public.crm_leads where id = n.lead_id;
  if v_phone is not null then
    begin perform public.crm_qual_enqueue(v_phone, 'nota'); exception when others then null; end;
  end if;
end $$;
revoke all on function public.crm_note_delete(uuid) from public, anon;
grant execute on function public.crm_note_delete(uuid) to authenticated;
