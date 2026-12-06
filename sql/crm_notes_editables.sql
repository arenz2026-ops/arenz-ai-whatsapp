-- Notas publicadas editables (autor o administrador). Solo cambia el texto; queda la marca de edición.
alter table public.crm_notes add column if not exists updated_at timestamptz;
alter table public.crm_notes add column if not exists updated_by uuid references public.crm_users(id);

create or replace function public.crm_notes_stamp_edit()
returns trigger language plpgsql security definer set search_path = '' as $$
begin
  if new.body is distinct from old.body then
    new.updated_at := now();
    new.updated_by := public.crm_current_user_id();
  end if;
  new.author_id := old.author_id; new.lead_id := old.lead_id; new.created_at := old.created_at;   -- solo cambia el texto
  return new;
end $$;
revoke all on function public.crm_notes_stamp_edit() from public, anon, authenticated;
drop trigger if exists crm_notes_stamp_edit on public.crm_notes;
create trigger crm_notes_stamp_edit before update on public.crm_notes for each row execute function public.crm_notes_stamp_edit();

drop policy if exists crm_notes_update on public.crm_notes;
create policy crm_notes_update on public.crm_notes for update
  using ((author_id = public.crm_current_user_id()) or public.crm_is_admin())
  with check ((author_id = public.crm_current_user_id()) or public.crm_is_admin());
revoke update on public.crm_notes from authenticated;
grant update (body) on public.crm_notes to authenticated;
