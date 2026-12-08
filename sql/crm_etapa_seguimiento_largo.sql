-- 07/12: etapa «Seguimiento largo» (seguimiento_largo) para leads calificados en espera larga ("contáctame en enero / marzo").
-- Va justo después de «Calificado» y antes de «Opciones enviadas»; la atiende el asesor (owner = 'humano'), no es cerrada ni
-- ganada. Al ser del asesor, el bot no la mueve (crm_sync_phone solo avanza etapas del bot). Aplicado como `crm_etapa_seguimiento_largo`.
do $$
begin
  if not exists (select 1 from public.crm_stages where code = 'seguimiento_largo') then
    -- posición única: se corre en dos pasos todo lo que va desde «Opciones enviadas»
    update public.crm_stages set position = position + 100 where position > (select position from public.crm_stages where code = 'calificado');
    update public.crm_stages set position = position - 99 where position > 100;
    insert into public.crm_stages(code, name, position, owner, is_closed, is_won)
    values ('seguimiento_largo', 'Seguimiento largo', (select position + 1 from public.crm_stages where code = 'calificado'), 'humano', false, false);
  end if;
end $$;
