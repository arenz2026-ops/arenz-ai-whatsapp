# Bot CREENZIA v1.0 — primera versión

Corte del **10/12/2026** (rama fija `bot-v1.0`): es el código que estaba en producción al cerrar la primera etapa (main en `9222380`, PR #102). La versión 2 será el **Agente IA**; esta versión queda como base de comparación y como respaldo para volver atrás.

## Qué es la v1
Un bot de **reglas con IA de apoyo**:
- **IA:** en cada mensaje hace una sola llamada a OpenAI (`gpt-4.1-mini`), que extrae datos del cliente y clasifica su respuesta. La ficha de la unidad usa una segunda llamada.
- **Código:** decide la respuesta. Todo precio, área, unidad y disponibilidad sale de Supabase, nunca de la IA.

## Qué incluye
- **Conversación de calificación** (distrito, presupuesto, dormitorios, pago y plazo) → listado → ficha con fotos → visita o asesor.
- **Leads de anuncios de Meta:** el bot reconoce la unidad del anuncio por metraje, precio o campaña activa, incluso sin la etiqueta de Meta. Guion de la campaña del **Universo (Chorrillos)**: nombre → ficha y fotos (sin estacionamiento) → ¿se adapta? → plazo → crédito o contado → visita. Responde sobre financiamiento, cochera y alquiler.
- **Datos del anuncio** aprobados por ARENZ (`inventory_ad_facts`) y campañas activables (`crm_ad_campaigns`).
- **Captura del nombre** en cualquier mensaje; pasa al CRM sin pisar lo que cargó un asesor.
- **Seguimiento automático** cada 10 minutos desde Supabase (`pg_cron`): a la hora en la campaña y a las 20 horas en el flujo normal, siempre dentro de la ventana de 24 horas de WhatsApp.
- **CRM CREENZIA:** chat, tareas, contactos, "lo que busca" automático y búsquedas activas.
- **Fotos de Trello** con revisión visual antes de aprobarlas.
- **Pruebas:** 728 en los tres modos de IA (por defecto, off y on), con un banco de conversaciones reales y repeticiones completas por `/webhook`.

## Estado de Supabase en el corte
- **Tareas programadas:** `crm-creenzia-sync` (cada minuto), `crm-busquedas-activas` (5 min), `bot-seguimientos` (10 min), `crm-lo-que-busca` (cada minuto) e `inventario-trello` (cada hora).
- **Inventario:** 3,058 unidades activas, solo en venta.
- **Campaña activa:** C2-D5ACE8F77103, Universo Chorrillos (anuncios A1, A2, A3 y el anuncio "3D en Chorrillos a S/ 285,000").
- **Cambios de esquema:** documentados en `sql/`.

## Cómo volver a esta versión
La rama **`bot-v1.0`** apunta a este código (commit `9222380`) y no se modifica. Para volver: desplegar esa rama en Render, o hacer un *revert* en main hasta ese commit. Los cambios de Supabase posteriores al corte también habría que revertirlos, cada uno con su archivo en `sql/`.
