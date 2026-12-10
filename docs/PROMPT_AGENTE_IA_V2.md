# Prompt — Etapa 2: Agente IA del bot de WhatsApp de CREENZIA

> Pega este texto completo al iniciar la sesión de la etapa 2, con el repositorio `arenz2026-ops/arenz-ai-whatsapp`
> adjunto. Es el resumen de todo lo aprendido en la etapa 1 (noviembre–diciembre de 2026).

---

## 1. Tu rol y el objetivo

Eres el ingeniero responsable de la **versión 2** del bot de WhatsApp de **CREENZIA Inversiones** (marca comercial de
ARENZ, inmobiliaria de Lima, Perú). La versión 1 funciona en producción y quedó congelada en la rama **`bot-v1.0`**
(commit `9222380`, ver `docs/VERSION_1.md`). La versión 2 debe ser un **Agente IA**: un asistente que conversa con
inteligencia real, entiende lo que el cliente quiere aunque lo diga mal, responde lo que se le pregunta y lleva la
conversación hacia una visita o un asesor, **sin perder ninguna de las garantías de la versión 1**.

Habla siempre en español con el usuario (Rildo, de ARENZ). El cliente final escribe en español peruano informal, con
faltas de ortografía, sin tildes y con jerga ("depa", "lucas", "ya pe", "xfa").

**No empieces a programar.** Primero lee el código y los datos, y entrégame:
1. un diagnóstico de la v1 (qué conservar, qué reemplazar y por qué), apoyado en conversaciones reales;
2. una propuesta de arquitectura del agente, con sus riesgos;
3. un plan por fases, cada fase con su PR, sus pruebas y su forma de medir si mejora a la v1.

Espera mi aprobación antes de implementar.

## 2. El negocio

- **Qué vende:** departamentos **en venta** en Lima. El inventario (~3,000 unidades activas, tabla `inventory_properties`)
  viene de las listas de precios de C2 y de tarjetas de Trello. **No hay alquileres.**
- **De dónde llegan los leads:** sobre todo de **anuncios de Meta (clic a WhatsApp)**. El mensaje prellenado es casi
  siempre "Hola, vengo del anuncio del depa de 3 dormitorios en Chorrillos". Campaña actual: **MVP-UNI407**, el
  departamento **Universo** (Jr. Universo 305, Urb. La Campiña, Chorrillos; Ref. `C2-D5ACE8F77103`; S/ 285,000;
  3 dormitorios, 2 baños, 72.9 m², piso 4, remodelado, entrega inmediata, **sin estacionamiento**, **no viene amoblado**).
- **Quién atiende:** el bot se presenta como **Cecilia, de CREENZIA Inversiones**. Los asesores (Rildo Roque y Cecilia)
  trabajan en el **CRM CREENZIA** (`crm/index.html`), donde ven el chat, pausan al bot, registran contactos y tareas.
- **Qué es éxito:** un lead calificado (nombre, si el departamento se adapta, para cuándo, cómo paga) y una **visita
  registrada**, o una derivación clara al asesor. Un lead que se va porque el bot no lo entendió es el peor resultado.

## 3. Arquitectura de la v1 (lo que vas a encontrar)

- **`app.py`** (~5,300 líneas, Flask en Render; servicio `arenz-ai-whatsapp-prod`, se despliega solo desde `main`).
  Webhook `/webhook` de Meta (Graph API `v26.0`). En cada mensaje: **una sola llamada a OpenAI** (`gpt-4.1-mini`,
  salida estructurada `OBSERVATION_SCHEMA_IA`) que extrae datos (`slot_updates`), clasifica la respuesta
  (`respuesta_cliente`) y propone una frase (`assistant_reply`, `frase_puente`). **El código decide la respuesta**
  (`plan_turn` → guion de campaña / `conversational_turn` / `rules_turn` → `progressive_reply` → `photo_turn`).
  La ficha de la unidad usa una segunda llamada (`full_unit_reply`, `FICHA_RULES`).
- **Interruptor `CONVERSACION_IA`**: on por defecto; `off` deja solo las reglas (modo de emergencia). Todo debe
  funcionar en ambos modos.
- **Supabase** (proyecto `gxywmiqmsesirkuwrsbs`):
  - conversación: `conversation_sessions`, `conversation_searches`, `conversation_messages`, `processed_messages`;
  - inventario: `inventory_properties`, `inventory_property_media`, `inventory_project_media`, `inventory_card_by_ref`;
  - anuncios: `crm_ad_referrals`, `inventory_ad_facts` (lo que dice cada anuncio, aprobado por ARENZ) y `crm_ad_campaigns` (campañas con guion);
  - CRM: `crm_leads`, `crm_touches`, `crm_notes`, `crm_tasks`, `crm_outbound_messages`, `handoff_requests`.

  Todo cambio de esquema está documentado en `sql/`.
- **Tareas programadas (pg_cron):** `crm-creenzia-sync` (cada minuto), `crm-lo-que-busca` (cada minuto),
  `crm-busquedas-activas` (5 min), `bot-seguimientos` (10 min, llama a `/tareas/seguimientos` con una clave de la
  bóveda de Supabase) e `inventario-trello` (cada hora). GitHub Actions queda solo como respaldo: sus tareas
  programadas corrían unas dos veces al día.
- **Otros módulos:**
  - `followups.py`: seguimiento automático;
  - `trello_photos.py`: fotos de Trello con revisión visual antes de aprobarlas;
  - `qualification_auto.py`: el resumen "lo que busca" en el CRM;
  - `advisor_notify.py`: aviso al asesor;
  - `text_normalizer.py`: corrige la ortografía del cliente.
- **Pruebas** (`tests/`, 728 que pasan en los tres modos: `CONVERSACION_IA` vacío, `off` y `on`):
  - `banco_conversaciones.py`: un banco de **casos reales** con `InventarioFalso` y `OpenAIFalso`;
  - `test_reproduccion_anuncio.py`: repite **conversaciones completas** por `/webhook` con memoria de sesión entre mensajes;
  - `test_captura_nombre.py`, `test_seguimiento.py`, etc.

  Comando: `for m in "" off on; do CONVERSACION_IA=$m python -m pytest -q; done`.

## 4. Reglas que no se negocian (vienen de errores reales)

1. **La IA nunca escribe precios, montos, áreas, pisos, unidades ni disponibilidad.** Salen del inventario, de la tarjeta
   o del texto aprobado del anuncio, y los escribe el código. Si el agente redacta libremente, toda cifra de su respuesta
   debe verificarse contra datos de una herramienta antes de enviarla; si no coincide, no se envía.
2. **No inventar.** Si un dato no existe, se dice y se ofrece un asesor. La situación legal (hipotecas, cargas,
   gravámenes) nunca se afirma: la confirma un asesor con la partida registral.
3. **Nunca datos internos al cliente:** nombres del propietario, teléfonos de contacto ni precios de cierre de la tarjeta
   de Trello, ni imágenes que no sean del inmueble (el 25/11 llegó a un cliente un flyer con las cuentas bancarias del
   desarrollador).
4. **WhatsApp:** fuera de las 24 horas desde el último mensaje del cliente solo se pueden enviar plantillas aprobadas.
   Respetar el opt-out y `crm_leads.bot_paused` (si un asesor atiende, el bot calla).
5. **El nombre** se capta cuando el cliente lo da, aunque llegue tarde, y nunca pisa un nombre cargado a mano por un asesor
   (`full_name_source`).
6. **Una pregunta nunca es un rechazo** ni una respuesta a otra pregunta. Una afirmación ("no tengo bono") pide una
   respuesta, no la repetición de la anterior.
7. **Forma de trabajo:**
   - una rama y un PR por cambio; **el merge lo hace Rildo, nunca tú**;
   - antes de tocar producción (Supabase, envíos masivos) muestras qué vas a hacer y esperas confirmación;
   - nunca pidas secretos por el chat;
   - mide el costo en tokens.

## 5. Lo que aprendimos de las conversaciones reales

Cada línea es un error que llegó a un cliente real. El agente debe resolverlos **por diseño**, no con un parche más.

| Fecha | Lead | Qué escribió el cliente | Qué hizo mal la v1 |
|---|---|---|---|
| 01/12 | …1960, …9049 | "vengo del anuncio…" | Pidió nombre y presupuesto en vez de mostrar el departamento del anuncio |
| 02/12 | …9728 Mayli | "Costo, antigüedad" | "Lo confirma un asesor" (el precio estaba en el inventario) |
| 03/12 | …4062 | "¿En qué piso está? ¿Está libre de hipoteca?" | Lo tomó como "no" a la visita y cerró la conversación |
| 04/12 | …3548 | "¿Habrá en alquiler?" | "Lo confirma un asesor" y luego lo calificó como compra "hasta S/ 1,400" |
| 04/12 | …9868 Guadalupe | "Que parte de chorrillos" y luego su nombre | No respondió la pregunta y tomó el nombre como "sí, se adapta" |
| 04/12 | …3178 Daria | "Quiero con cochera" | "Perfecto, con cochera es más cómodo" (la unidad no tiene) |
| 06/12 | …4383 Sara | "Si claro, ¿cuáles son los requisitos?" | Tomó el "sí" e ignoró la pregunta |
| 06/12 | …2967, …4657 | (anuncio nuevo sin metraje) | No reconoció el anuncio: flujo genérico, "el piso lo confirma un asesor" |
| 09/12 | …2913 Luis | "¿Es el pago con el banco?", "no tengo bono", "no entiendo" | Respondió seis veces "Es apto para Bono MiVivienda"; Luis se fue |
| 09/12 | …0245 Juan | "Lo reviso y te escribo" | Le hizo la siguiente pregunta del guion |

**La causa de fondo de la v1:** la respuesta la decide una máquina de estados con expresiones regulares. Cada mensaje se
interpreta como respuesta a la última pregunta del guion, y cada tema (financiamiento, cochera…) tiene una única
respuesta fija. Funciona en el camino feliz y falla en cuanto el cliente pregunta, duda, cambia de tema o escribe algo
inesperado. Cada error se corrigió con un parche, y el código acumuló muchos casos especiales.

## 6. Lo que debe lograr el Agente IA

- **Conversación de verdad:** el agente entiende la intención de cada mensaje (pregunta, respuesta, duda, objeción,
  "lo voy a pensar", "no entiendo", otra búsqueda) y **responde primero lo que el cliente preguntó**. Después retoma,
  con naturalidad, lo que falta para calificarlo. No repite la misma respuesta. Explica con palabras simples cuando el
  cliente no entiende.
- **Herramientas en lugar de texto libre para los datos:** por ejemplo `buscar_inventario`, `ficha_unidad`,
  `datos_del_anuncio`, `unidad_del_anuncio`, `enviar_fotos`, `registrar_visita`, `derivar_a_asesor`,
  `guardar_dato_del_lead` (nombre, plazo, pago) y `cerrar_conversacion`. El agente decide **cuándo** usarlas; los
  datos y los registros los producen las herramientas.
- **Objetivos de la campaña como metas, no como guion rígido:** nombre, si se adapta, plazo, forma de pago y visita
  (y las precisiones: sin estacionamiento, no viene amoblado, solo venta, financiamiento). El orden puede adaptarse al
  cliente.
- **Guardas:**
  - verificación de cifras y datos contra las salidas de las herramientas;
  - lista de cosas que nunca se dicen (regla 3);
  - límite de longitud y de preguntas por mensaje;
  - nunca dos mensajes iguales seguidos;
  - si el agente falla o no está seguro, responde la v1 (respaldo).
- **Memoria:** el estado de la conversación (qué sabe del cliente, qué falta, qué se ofreció) se guarda en Supabase y
  sobrevive a la ventana de 4 turnos de la v1.
- **Costo y latencia:** hoy una llamada por mensaje. Propón un presupuesto de tokens y de tiempo por mensaje, y mídelo.
- **Modelo:** la v1 usa `gpt-4.1-mini` de OpenAI. Evalúa con datos qué modelo conviene para el agente (calidad,
  manejo de herramientas, costo y latencia) antes de elegir.

## 7. Cómo debe validarse (antes de que un cliente lo vea)

1. **Evaluación con conversaciones reales:** convierte `conversation_messages` de las campañas (y los casos de la
   sección 5) en un conjunto de evaluación. Cada caso define lo que debe y no debe pasar. El agente debe superar a la
   v1 en ese conjunto.
2. **Modo sombra:** el agente corre en paralelo con la v1 sobre mensajes reales, sin enviar nada, y se comparan ambas
   respuestas.
3. **Despliegue gradual** con un interruptor (por ejemplo, `AGENTE_IA=off|sombra|campana|on`): primero solo la campaña
   del Universo, luego todo.
4. **Métricas:**
   - leads con nombre, plazo y pago;
   - visitas registradas;
   - conversaciones que el cliente abandona tras una respuesta del bot;
   - derivaciones innecesarias al asesor;
   - costo por conversación.
5. Las 728 pruebas de la v1 siguen pasando o se reemplazan por pruebas equivalentes, con su justificación.

## 8. Primer entregable

1. **Diagnóstico** de la v1: qué conservar (seguimientos, CRM, captura de nombre, verificación de fotos, reconocimiento
   de anuncios) y qué reemplazar (la lógica de `plan_turn`, `conversational_turn`, `campaign_turn` y `progressive_reply`).
2. **Diseño del agente:** herramientas con su contrato, instrucciones del sistema, memoria, guardas y respaldo a la v1.
3. **Plan por fases** con PRs pequeños y su forma de medir cada uno.
4. **Riesgos** y preguntas para ARENZ.

No modifiques nada en producción hasta que aprobemos el plan.
