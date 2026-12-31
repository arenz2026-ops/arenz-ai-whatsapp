-- Chat con los propietarios desde el CRM (agente/chat_propietarios.py). Requiere sql/agente_propietarios.sql.
-- Aditivo. Se aplica ANTES de publicar el código.

alter table public.crm_owner_messages add column if not exists wa_id text;                 -- id del mensaje en WhatsApp, para saber si llegó
alter table public.crm_owner_messages add column if not exists kind text;                  -- 'plantilla': el primer mensaje, con plantilla de Meta
alter table public.crm_owner_messages add column if not exists error_code text;
alter table public.crm_owner_messages add column if not exists sent_by uuid references public.crm_users(id) on delete set null;
create index if not exists crm_owner_messages_wa on public.crm_owner_messages(wa_id) where wa_id is not null;
alter table public.crm_owner_messages drop constraint if exists crm_owner_messages_delivery_state_check;
alter table public.crm_owner_messages add constraint crm_owner_messages_delivery_state_check
  check (delivery_state in ('enviando', 'enviado', 'entregado', 'leido', 'fallido'));

-- 'app': el número sigue en la app WhatsApp Business de un celular. 'sistema': chip registrado solo en el servidor.
alter table public.whatsapp_owner_connection add column if not exists origin text not null default 'app' check (origin in ('app', 'sistema'));

-- Volver atrás: alter table crm_owner_messages drop column wa_id, drop column kind, drop column error_code, drop column sent_by;
--   alter table whatsapp_owner_connection drop column origin;
