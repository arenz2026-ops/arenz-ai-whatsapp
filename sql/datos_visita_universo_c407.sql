-- Aplicado en Supabase el 10/12/2026.
-- Jr. Universo 305, Dpto C-407 (C2-D5ACE8F77103): datos verificados en visita.
-- La nota completa va en inventory_unit_info.note (se ve en Observaciones del Inventario C2) y, separada por ambiente,
-- en inventory_unit_attributes, que es lo que el bot usa al responder. La reimportación semanal no toca ninguna de las dos.

update public.inventory_unit_info
   set note = 'Verificado en visita. El departamento es de vista interna y da a un lindero con un retiro de unos 3 metros, con casas bajas, sin edificios contiguos que tapen. No tiene tragaluz como tal, pero sí balcón en la sala y balcón en el dormitorio principal. Tiene iluminación y ventilación natural de sobra. Son 2 baños. En el primer piso hay un patio para niños.',
       updated_at = now()
 where source_reference = 'lista:c2:universo:c:407';

insert into public.inventory_unit_attributes(public_reference, attribute, sentence, reason) values
  ('C2-D5ACE8F77103', 'vista', 'Vista interna: da a un lindero con un retiro de unos 3 metros, con casas bajas, sin edificios contiguos que tapen.', 'Verificado en visita (nota del 10/12/2026).'),
  ('C2-D5ACE8F77103', 'iluminacion', 'No tiene tragaluz como tal, pero sí balcón en la sala y balcón en el dormitorio principal. Tiene iluminación y ventilación natural de sobra.', 'Verificado en visita (nota del 10/12/2026).'),
  ('C2-D5ACE8F77103', 'balcon', 'Tiene balcón en la sala y balcón en el dormitorio principal.', 'Verificado en visita (nota del 10/12/2026).'),
  ('C2-D5ACE8F77103', 'banos', 'Tiene 2 baños.', 'Verificado en visita (nota del 10/12/2026).'),
  ('C2-D5ACE8F77103', 'patio_ninos', 'En el primer piso hay un patio para niños.', 'Verificado en visita (nota del 10/12/2026).')
on conflict (public_reference, attribute) do update set sentence = excluded.sentence, reason = excluded.reason, updated_at = now();
