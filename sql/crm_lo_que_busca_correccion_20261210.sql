-- CRM CREENZIA · corrección puntual tras la puesta al día de «Lo que busca» (10/12/2026)
-- 1) 10 leads que solo consultaron por un anuncio quedaron con el precio del anuncio como presupuesto (S/ 285,000 del
--    Universo; S/ 620,000 de Girasoles). Ninguno lo dio como presupuesto: se quita (queda en el historial).
-- 2) José Medina Vidal: «Lima (varios distritos)» se había convertido en «Cercado Lima».
do $$
declare ph text;
begin
  perform set_config('crm.writer', 'auto', true);
  perform set_config('crm.qual_replace', 'on', true);
  perform set_config('crm.source', 'corrección: el precio del anuncio no es el presupuesto del cliente', true);
  foreach ph in array array['51993275664','51940423226','51984425562','51916182913','51951346396','51944237719','51980785929',
                            '59163988778','51944816230','51926600618'] loop
    update public.lead_profiles
       set conversation = conversation || jsonb_build_object('qualification', jsonb_build_object('cuanto',
             jsonb_build_object('budget_max', null, 'budget_min', null, 'currency', null, 'notes', null))), updated_at = now()
     where phone = ph;
  end loop;
  perform set_config('crm.source', 'corrección: «Lima (varios distritos)» no es Cercado de Lima', true);
  update public.lead_profiles
     set conversation = conversation || jsonb_build_object('qualification', jsonb_build_object('donde',
           jsonb_build_object('districts', null, 'notes', 'Lima, varios distritos (no solo Chorrillos); reside en Chanchamayo'))),
         district = null, updated_at = now()
   where phone = '51989768292';
end $$;
