-- crm_board(): agrega c.last_contact_at (último contacto registrado por el asesor) para la etiqueta de estado de atención
-- del tablero. Aplicada en Supabase como `crm_board_last_contact_at`. Idempotente.
do $mig$
declare d text := pg_get_functiondef('public.crm_board()'::regprocedure);
        a text := 'c.last_inbound_at, c.last_outbound_at,';
begin
  if position(a in d) = 0 then raise exception 'patrón no encontrado'; end if;
  if position('c.last_contact_at' in d) > 0 then return; end if;
  execute replace(d, a, 'c.last_inbound_at, c.last_outbound_at, c.last_contact_at,');
end $mig$;
