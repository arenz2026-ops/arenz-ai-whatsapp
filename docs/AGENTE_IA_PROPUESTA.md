# Agente IA (v2): diagnóstico de la v1, diseño y plan

**Estado:** propuesta para aprobación de ARENZ. No hay código nuevo ni cambios en producción.
**Fecha:** 10/12/2026 · **Base:** `main` en `57550ef` (v1 congelada en `bot-v1.0`, `9222380`).
**Fuentes:** lectura de `app.py` y módulos, las pruebas (730 pasan, 8 omitidas, 20 fallos esperados en los tres modos) y
consultas **de solo lectura** a Supabase sobre los 66 leads reales del 01 al 09/12 (253 mensajes de clientes, 322 del bot o
de asesores). Los leads se nombran por los 4 últimos dígitos; no se copian teléfonos, DNI ni nombres completos.

---

## 0. Resumen

1. **La v1 falla más de lo que muestra la tabla de la etapa 1.** De unas 70 preguntas o pedidos de clientes de la campaña
   (conteo manual), unas 40 quedaron sin responder o mal respondidas. Además de los 10 casos conocidos aparecen clases de
   error nuevas: **promesas sin registro** (a …1363 le dijo "registré tu solicitud de visita" y no la registró; a …3134 le
   dijo "un asesor te contactará para la visita de hoy" sin derivar), **pedidos de visita ignorados** ("Necesito agendar
   visita" → "¿Para cuándo necesitas el departamento?"), **palabras tomadas como nombre** ("Hola Precio, ¿cómo estás?";
   "Ubicación" llegó como nombre al CRM), **datos inventados en la frase cálida** ("el cuarto piso tiene buena
   iluminación", "La Campiña es una zona tranquila y segura") y **rechazos que reciben la ficha completa** ("no gracias,
   yo deseo en provincia").
2. **La calificación que llega al CRM no es confiable:** de 12 plazos guardados en una muestra de 16 leads, 7 no son un plazo
   ("Pero es la contado", "9 años de antigüedad un poco elevado el precio", "Tengo una lavadora normal…").
3. **El embudo pierde al inicio:** 15 de 66 leads (23 %) no escribieron nada más que el mensaje prellenado; 11 de ellos
   nunca vieron el departamento porque el bot pidió primero el nombre. 50 vieron la ficha; 23 conversaron de verdad
   (3 o más mensajes propios).
4. **La causa es estructural:** cada mensaje se lee como respuesta al paso del guion y las preguntas se detectan con
   expresiones regulares. Cada parche cubre una frase, no la clase (el arreglo de "costo, antigüedad" del 02/12 no cubrió
   "¿cuál es el metraje?" el 07/12).
5. **Propuesta:** un agente con herramientas que **conversa** (entiende, responde primero lo preguntado y avanza un
   objetivo a la vez), mientras **el código sigue siendo dueño de los datos y de los registros**: las cifras salen de
   herramientas, toda escritura pasa por una herramienta validada, toda promesa exige su registro, y si algo falla
   responde la v1. Se reutiliza toda la infraestructura de la v1 (webhook, commit atómico, inventario, fotos, CRM,
   seguimientos).
6. **Plan en 6 fases, un PR cada una**, con un conjunto de evaluación construido con estas conversaciones reales como
   árbitro: el agente no responde a ningún cliente hasta superar a la v1 en ese conjunto y en modo sombra.
7. **Costo hoy:** ~2,800 tokens de entrada y ~265 de salida por mensaje (≈ US$ 0.0015 con gpt-4.1-mini; ≈ US$ 0.36 en
   los 9 días). **Latencia hoy:** p50 8.5 s, p90 16 s. Presupuesto propuesto para el agente: ≤ 3 llamadas y ≤ 12k tokens
   de entrada por mensaje (p90), sin empeorar la latencia de la v1.

**Decisiones que necesito de ARENZ** (detalle en §7): nombre antes o después de la información; textos aprobados sobre
financiamiento y visitas; qué hacer con leads que no calzan; si se puede probar un modelo de otro proveedor; y si quieren
4 parches mínimos a la v1 mientras llega el agente.

---

## 1. Lo que muestran los datos (01–09/12, campaña Universo)

### 1.1 Embudo

| Etapa | Leads | % |
|---|---:|---:|
| Llegaron (sin teléfonos de prueba) | 66 | 100 % |
| Solo enviaron el mensaje prellenado del anuncio | 15 | 23 % |
| …de ellos, nunca vieron la ficha (el bot pidió el nombre primero) | 11 | 17 % |
| Vieron la ficha | 50 | 76 % |
| Conversaron (3 o más mensajes propios) | 23 | 35 % |
| Visita registrada por el bot | 2 (+1 derivación por pedido de visita) | 5 % |

Mensajes por lead: 3.8 entrantes en promedio. Las visitas restantes las agendaron los asesores a mano desde el CRM.

### 1.2 Errores nuevos (además de los 10 de la etapa 1)

| Fecha | Lead | Cliente | v1 | Clase |
|---|---|---|---|---|
| 04/12 | …3924 | "Necesito agendar visita" | "¿Para cuándo necesitas el departamento?", luego el pago, luego **ofreció** la visita | Pedido ignorado por el guion |
| 05/12 | …3792 | "Para mañana podré visitarlo" | "¡Qué bueno! ¿Para cuándo necesitas el departamento?" | Pedido ignorado |
| 08/12 | …1363 | "Si claro sería para mañana" | "Registré tu solicitud de visita…" — **no hay registro** en `handoff_requests` | Promesa sin registro |
| 09/12 | …3134 | "¿Se puede visitar hoy?" | "Puedo coordinar la visita para hoy mismo. Un asesor te contactará" — sin derivación; y "¿Para cuándo…?" cuatro veces | Promesa sin registro |
| 07/12 | …2712 | "Quisiera saber si tienen clósets" | "Claro, verificaré ese detalle para ti" — sin tarea para el asesor | Promesa sin registro |
| 04/12, 06/12 | …5924, …1136 | "Precio" (respondiendo a "¿tu nombre?") | Nombre = "Precio": "Hola Precio, ¿cómo estás?" | Dato mal captado |
| 08/12 | …8596 | "ubicación" | Nombre "Ubicación" en el CRM | Dato mal captado |
| 04–09/12 | 7 leads | "Pero es la contado", "Coordino con mi familia y lo escribo", "9 años de antigüedad un poco elevado el precio"… | Guardado como **plazo** | Dato mal captado |
| 07/12 | …9977 | "¿Cuál es el metraje?" | "Ese detalle te lo confirma un asesor" (72.9 m² en el inventario) | Dato existente no dado |
| 08/12 | …8758 | "El tema del pago como es" | "Lo puede detallar un asesor" | Dato existente no dado |
| 09/12 | …3496 | "Disculpe, me confundí, no gracias" | Envió la ficha completa y luego un seguimiento | Rechazo ignorado |
| 09/12 | …9776 | "No gracias, yo deseo en provincia" | Ficha completa y seguimiento | Rechazo ignorado |
| 09/12 | …3226 | "¿Solo cuentas con el cuarto piso?" | "El cuarto piso tiene buena iluminación y vista interna" | Dato inventado |
| 09/12 | …7306 | "Precio y referencia de la ubicación" | "La Campiña es una zona tranquila y segura 😊 ¿Para cuándo…?" (sin precio) | Inventado + no responde |
| 09/12 | …7306 | "Compra con crédito hipotecario" | "¿La compra la harías con crédito hipotecario o al contado?" | Pregunta lo ya dicho |
| 08/12 | …9785 | "Por Cedros de Villa" | "Voy anotando Villa El Salvador" (está en Chorrillos) | Interpretación errónea |
| 08/12 | …9785 | "¿Estará cerca a la playa, por la Av. Costa Negra?" | "¿Qué tipo de departamento buscas y en qué zona?" | No responde |
| 08/12 | …6576 | "Busco pisos más bajos" | "¡Qué bueno! ¿Para cuándo…?" | Objeción tomada como "sí" |
| 04/12 | …3560 | "Un poco elevado el precio" | "La antigüedad es un factor importante. ¿Crédito o contado?" | Objeción ignorada |
| 08/12 | …1363 | "Y el cuarto matrimonial" / "?" | "Excelente elección…" / "¿Para cuándo…? Así puedo ayudarte mejor 😊 ¿Para cuándo…?" | Pregunta ignorada, repetición |
| 02/12 | …9339 | "No se puede descargar el video y las fotos" | "Perfecto. ¿Coordinamos una visita?" | Queja ignorada |
| 08/12 | …6660, …4910 | "Voy a evaluar con mi familia" / "Voy a analizarlo" | Siguiente pregunta del guion | "Lo pienso" ignorado* |
| 04/12 | …8758 | "Ok" (tras derivar al asesor) | "¿Cuál es tu presupuesto máximo?" | Recalifica tras derivar |

\* El parche del 09/12 (`CAMPAIGN_LATER`) cubre solo el paso "¿se adapta?".

Patrón de los clientes: preguntan **precio, piso, ubicación, cochera, metraje, antigüedad, cocina, dormitorio
principal, clósets, ventilación, remodelación, financiamiento, inicial**; objetan **cochera** (5 leads), **piso alto**
(4) y **precio** (2); varios escriben en ráfagas de 2–3 mensajes seguidos; uno envió audios.

### 1.3 Por qué falla (causa de fondo, en el código)

- **El turno se decide por la posición en el guion.** `campaign_turn` (`app.py:4285`) interpreta cada mensaje como
  respuesta al paso `fit → timeline → payment → after`. Si `campaign_answer` (`app.py:4239`) no reconoce una pregunta con
  sus expresiones regulares (`CAMPAIGN_QUESTION_START`, `CAMPAIGN_QUESTION_INSIDE`), el mensaje **avanza el guion**:
  "Y el cuarto matrimonial" o un nombre tardío cuentan como "sí, se adapta".
- **Los datos se responden por temas fijos.** `unit_facts_asked` (`app.py:1940`) solo sabe de precio, antigüedad,
  ubicación, financiamiento y situación legal, más los temas de `AD_FACT_TOPICS`; "metraje" no está, y la respuesta por
  defecto es "lo confirma un asesor".
- **El texto libre de la IA se filtra por cifras, no por contenido.** `AI_TEXT_FORBIDDEN` (`app.py:3238`) y
  `BRIDGE_FORBIDDEN` (`app.py:4534`) bloquean montos y metrajes, pero no afirmaciones sin fuente ("zona tranquila", en la frase
  puente) ni promesas ("un asesor te contactará", en `assistant_reply`).
- **Los datos se guardan sin evidencia.** El plazo es el texto del mensaje si la IA no extrajo nada
  (`app.py:4377`: `(text or "").strip()[:80]`); el nombre acepta cualquier palabra suelta tras "¿tu nombre?"
  (`bare_name`, `app.py:3783`).
- **La memoria es una ventana de 4 turnos más banderas sueltas** (`campaign.step`, `name_asked`, `name_reasked`,
  `pending_question`, `ad_text`…), repartidas entre `conversation_sessions` y `conversation_searches`.
- **Cada error se corrigió con un caso especial** (`FIN_NO_BONO`, `CAMPAIGN_LATER`, `CAMPAIGN_PARKING_WANTED`,
  `corrected_reply_class`…): 75 `re.compile` en `app.py`, y los parches se superponen sin cubrir la clase.
- **La ficha se redacta con IA en cada envío:** 51 veces en 9 días (casi todas de la misma unidad), con variaciones, y con cifras del
  edificio (pisos, antigüedad) escritas por la IA sin verificación.
- **El reconocimiento del anuncio depende del texto.** Los anuncios llegan con 3 `source_id` de Meta (59, 9 y 3 mensajes con etiqueta),
  los tres de la misma unidad; la v1 no usa ese ID y el 06/12 no reconoció el anuncio nuevo sin metraje.
- **"villa" → Villa El Salvador** en `text_normalizer.DISTRICT_SLANG`: el normalizador cambia el sentido antes de que
  nadie lea el mensaje.

### 1.4 Qué conservar y qué reemplazar

| Conservar (probado en producción) | Por qué |
|---|---|
| Webhook: firma, `claim_work`/deduplicación, mensajes sin texto, check-in del asesor, `bot_paused`, opt-out, perfiles, registro del anuncio (`receive_webhook`, `app.py:5182`) | Funciona y protege las reglas 4 y 5; el agente entra después de estas puertas |
| `commit_consistent_turn` + RPC atómica (`app.py:2802`) | Todo efecto del turno se guarda junto; el agente produce el mismo "plan" |
| `InventoryStore` (elegibilidad, `unit_item`, `ad_facts`, `card_row`), `clean_card_text`, `ficha_unit_facts` | Fuente única de cifras; base de las herramientas de lectura |
| Fotos: `pending_photos`, tandas, `media_deliveries`, revisión visual de `trello_photos.py` | Regla 3 (nunca imágenes ajenas al inmueble) |
| `followups.py`, `advisor_notify.py`, `qualification_auto.py`, búsquedas activas, CRM | No dependen de cómo se decide la respuesta |
| Reconocimiento del anuncio por metraje/precio/campaña | Respaldo cuando Meta no manda el `source_id` |
| `text_normalizer` | Como pista para el agente (lee el texto original), y para la v1 |
| La v1 entera (`plan_turn`) | Respaldo del agente y modo de emergencia (`AGENTE_IA=off`) |

| Reemplazar (solo cuando responde el agente) | Por |
|---|---|
| `plan_turn`, `_plan_turn`, `rules_turn` como decisores | El bucle del agente |
| `campaign_turn`, `campaign_answer`, `campaign_start`, `campaign_ficha` | Objetivos de campaña en las instrucciones + herramientas |
| `conversational_turn`, `corrected_reply_class`, `progressive_reply` | Comprensión del modelo + guardas |
| `unit_facts_asked`, `financing_answer`, `unit_question_reply`, `AD_FACT_TOPICS` | `ficha_unidad` + `respuesta_aprobada` |
| `bare_name`, `late_name`, captura de plazo y pago | `guardar_dato_del_lead` con cita literal y validación |
| La llamada `OBSERVATION_SCHEMA_IA` y la frase puente | La llamada del agente |
| Ficha redactada en cada envío | Ficha generada una vez, aprobada por ARENZ y guardada |

La v1 **no se borra**: sigue igual en el código, con sus ~300 pruebas de conversación, como respaldo.

---

## 2. Diseño del agente

### 2.1 Principio

> **La IA conversa; el código es dueño de los datos y de los registros.**

El modelo decide qué decir y qué herramienta usar. Las herramientas leen el inventario y escriben en el CRM; el código
verifica la respuesta antes de enviarla. El modelo nunca escribe en la base de datos ni ve datos internos.

### 2.2 Recorrido de un mensaje

```
Meta ─► /webhook (igual que v1: firma, deduplicación, pausa del CRM, opt-out, audios, check-in del asesor)
          │
          ▼
     interruptor AGENTE_IA ── off ─────────────────────────────► v1 (plan_turn)
          │ sombra: v1 responde y el agente corre aparte sin enviar
          │ campana/on
          ▼
     contexto: instrucciones (fijas, en caché) + campaña + memoria del lead
               + últimos 12 mensajes + unidad en foco PRECARGADA
          │
          ▼
     modelo ◄──► herramientas de lectura (máx. 3 rondas, en paralelo)
          │      herramientas de escritura: quedan PENDIENTES, no se ejecutan aún
          ▼
     respuesta estructurada {mensaje, hechos_usados, acciones}
          │
          ▼
     guardas (cifras, datos internos, legal, promesas↔acciones, forma, evidencia de datos)
          │ no pasa → 1 reintento con el motivo → no pasa → v1 responde este turno
          ▼
     plan {texto, fotos, escrituras} ─► commit atómico (mismo RPC) ─► envío ─► aviso al asesor
```

Las escrituras pendientes se confirman **en la misma transacción** que el turno; si el turno cae a la v1, se descartan y
la v1 decide como hoy.

### 2.3 Herramientas (contratos)

**Lectura** (sin efectos; devuelven solo datos públicos, cada uno con `valor`, `fuente` y `estado`:
`confirmado | por_confirmar | sin_dato`):

| Herramienta | Entrada | Salida | Notas |
|---|---|---|---|
| `unidad_del_anuncio()` | — | `{referencia, campaña, objetivos, precisiones}` o `null` | Primero por `source_id` del anuncio (tabla nueva anuncio→unidad); si no, el reconocimiento de la v1. Precargada en el primer mensaje |
| `ficha_unidad(referencia)` | referencia C2 | precio, área, dormitorios, baños, piso, vista, entrega, estacionamiento, amoblado, antigüedad, dirección, mapa, mantenimiento, áreas comunes, cercanías, financiamiento, aviso de carga | La arma el código desde inventario + secciones permitidas de la tarjeta + anuncio aprobado. Nunca titulares, contactos, teléfonos, precio de cierre, "negociable" ni comentarios internos |
| `datos_del_anuncio(referencia)` | referencia | líneas aprobadas de `inventory_ad_facts` | Lo que el cliente ya vio |
| `buscar_inventario(criterios)` | distritos, presupuesto y moneda, dormitorios, cochera, piso máx., entrega | ≤ 3 unidades + total + qué criterio no se puede confirmar | Envuelve `find_matches` (mismas reglas de elegibilidad). Fase 6, o antes si ARENZ lo pide para la campaña |
| `respuesta_aprobada(tema)` | financiamiento, cuota_inicial, bono, requisitos, proceso_compra, separacion, alquiler, fuera_de_lima, negociacion, legal, visitas | texto aprobado por ARENZ | Tabla editable desde Supabase. El agente puede decirlo con palabras simples; las cifras deben coincidir |

**Escritura** (pendientes hasta que el turno pasa las guardas):

| Herramienta | Entrada | Efecto | Reglas del código |
|---|---|---|---|
| `guardar_dato_del_lead(campo, valor, cita)` | campo ∈ nombre, plazo, forma_pago, estado_credito, se_adapta, requisito (cochera, piso_max…), objecion, preferencia_visita | Criterios de la búsqueda y CRM | `cita` debe ser texto literal del cliente. Nombre: 1–4 palabras, sin palabras de consulta ("precio", "ubicación", "información"…), nunca pisa un nombre `manual`. Plazo y pago: valores normalizados + texto |
| `enviar_ficha(referencia)` | referencia | Ficha aprobada + tanda de fotos | Reutiliza la ficha guardada y `pending_photos` |
| `enviar_fotos(referencia, cantidad ≤ 5)` | referencia | Tanda de fotos aprobadas | Solo `approved_for_client` |
| `registrar_visita(referencia, preferencia)` | referencia, día/hora preferidos | `handoff_requests` tipo `visit` + aviso | Solo unidades de entrega inmediata con referencia |
| `derivar_a_asesor(tipo, motivo)` | tipo ∈ llamada, asesor, dato_pendiente, negociacion, legal | Derivación + tarea en `crm_tasks` con la pregunta | Hace verdadera la frase "lo consulto con el asesor" |
| `cerrar_conversacion(motivo)` | lo_pensara, no_le_interesa, solo_alquiler, fuera_de_lima, otro | Etapa y política de seguimiento | Sin preguntas en el mismo mensaje |

### 2.4 Instrucciones del sistema (esquema)

1. **Quién eres:** Cecilia, asistente virtual de CREENZIA Inversiones; español peruano cercano, WhatsApp, 1–2 emojis,
   el nombre de pila del cliente (no "Hola Marujita Torres Tuanama").
2. **Reglas no negociables** (las 6 de la etapa 1), redactadas como prohibiciones concretas.
3. **En cada mensaje, en este orden:**
   1. Si pide visita o asesor → regístralo **ya** (`registrar_visita` / `derivar_a_asesor`), sin calificar antes.
   2. Responde **lo que preguntó**, con herramientas. Si el dato no existe: dilo, ofrece consultarlo y usa
      `derivar_a_asesor(dato_pendiente)`.
   3. Reacciona a **lo que afirmó**: objeción → reconócela y ofrece alternativa o asesor; "no tengo bono" → "no es
      requisito"; "no entiendo" → explica con otras palabras, más simple.
   4. Si dijo que lo pensará, rechazó o se despide → `cerrar_conversacion`, **sin pregunta**.
   5. Si queda natural, avanza **un** objetivo pendiente con **una** pregunta.
4. **Objetivos de la campaña** (lista con su estado desde la memoria): nombre, ¿se adapta?, plazo, forma de pago,
   visita; y precisiones que deben quedar dichas una vez: sin estacionamiento, no viene amoblado, solo venta.
5. **Casos:** alquiler, fuera de Lima, legal (partida registral con asesor), negociación del precio (asesor), pedido de
   documentos (nunca pedir DNI), quejas, temas ajenos (volver con amabilidad a la búsqueda), agentes inmobiliarios.
6. **Formato:** máximo ~450 caracteres salvo la ficha, una pregunta como máximo, no repetir mensajes anteriores, no
   volver a presentarse.
7. **Ejemplos** sacados de conversaciones reales, con la respuesta correcta (incluidas respuestas de los asesores desde
   el CRM: "el costo es de S/ 285,000", "la antigüedad es de 9 años", "por ahora no tengo con cochera en esa zona").

### 2.5 Memoria

Se guarda en `conversation_sessions.state.agente`, de modo que entra en el mismo RPC atómico de hoy (sin cambio de
esquema). La escribe **el código** a partir de las herramientas, no el modelo:

```json
{
  "unidad_en_foco": "C2-D5ACE8F77103",
  "campana": "MVP-UNI407",
  "lead": {"nombre": {"valor": "Luis", "cita": "Luis oliveira", "fuente": "chat"},
           "plazo": null,
           "forma_pago": {"valor": "contado", "cita": "Pero es la contado"},
           "se_adapta": {"valor": "duda", "motivo": "financiamiento"},
           "requisitos": {"cochera": true, "piso_max": 3},
           "objeciones": ["precio"]},
  "objetivos": {"nombre": "hecho", "se_adapta": "pendiente", "plazo": "pendiente", "pago": "hecho", "visita": "ofrecida"},
  "dicho": ["precio", "sin_estacionamiento", "piso"],
  "ofrecido": {"visita": 1, "fotos": 1},
  "pendientes_asesor": ["clósets"],
  "turnos": 7
}
```

El historial se lee de `conversation_messages` (últimos 12 mensajes), así la memoria ya no depende de la ventana de 4
turnos. En cada turno el código también actualiza los campos que usa la v1 (`customer_name`, `campaign.step` según los
objetivos pendientes, `recent_turns`) para que el respaldo continúe con sentido si toma un turno a mitad de conversación.

### 2.6 Guardas (antes de enviar)

| Guarda | Qué bloquea | Casos reales que habría evitado |
|---|---|---|
| G1 Cifras | Todo número (monto, m², piso, años, %, fecha) debe coincidir con una salida de herramienta de este turno o con la memoria (285000 = 285,000 = 285 mil; 72.9 = 72.90; "4.º piso" = piso 4) | Precio de la tarjeta distinto al del inventario; cifras de la ficha |
| G2 Afirmaciones | Datos de la unidad sin `hechos_usados`; lista de adjetivos de venta sin fuente ("tranquila", "segura", "iluminación", "cerca de la playa") | …3226, …7306, …9785 |
| G3 Promesas ↔ acciones | "Registré", "agendé", "te contactará", "lo consulto", "te envío fotos" exigen la herramienta correspondiente en este turno o ya registrada | …1363, …3134, …2712 |
| G4 Datos internos | Teléfonos, correos, DNI, cuentas bancarias, nombres de titulares/contactos de la tarjeta, "precio de cierre", "negociable" | Regla 3 |
| G5 Legal | "Libre de hipoteca", "sin cargas", "saneado", "sin gravamen" y similares | …4062 |
| G6 Forma | Largo, más de una pregunta, igual o casi igual (> 0.85) a uno de los 3 últimos mensajes, preguntar un objetivo ya cumplido, volver a presentarse | …1363 ("¿Para cuándo…? ¿Para cuándo…?"), Luis |
| G7 Evidencia de datos | `cita` que no está en el mensaje; nombre que es una palabra de consulta | "Precio", "Ubicación", plazos basura |

Si una guarda falla: un reintento con el motivo ("tu respuesta dice 'zona segura' y no está en los datos"); si vuelve a
fallar, responde la v1 y el caso queda registrado para la evaluación. Las fotos siguen pasando solo por medios aprobados.

### 2.7 Respaldo a la v1

Responde la v1 (`plan_turn`, sin cambios) cuando: el proveedor del modelo falla o demora más de 20 s en total; la salida
no es válida; una herramienta lanza error; las guardas fallan dos veces; o `AGENTE_IA=off`. Si OpenAI también falla, la
v1 ya funciona solo con reglas. Cada respaldo se registra con su motivo.

### 2.8 Interruptor `AGENTE_IA`

| Valor | Comportamiento |
|---|---|
| `off` (por defecto) | Solo la v1. Igual que hoy |
| `sombra` | Responde la v1. El agente corre aparte (cola en Supabase procesada por `pg_cron`, como "Lo que busca"), con escrituras en simulación; se guarda su respuesta para comparar |
| `campana` | El agente responde a los leads de unidades con campaña activa; el resto, la v1. Opción de A/B 50 % por teléfono |
| `on` | El agente responde a todos; la v1 queda como respaldo |

`CONVERSACION_IA` se mantiene para la v1. Un asesor que pausa el bot en el CRM lo pausa para ambos.

### 2.9 Presupuesto de tokens y tiempo

| | v1 medida (01–09/12) | Agente: presupuesto |
|---|---|---|
| Llamadas por mensaje | 1 (+1 al enviar la ficha) | ≤ 3 (la mayoría 1: la unidad en foco va precargada) |
| Tokens de entrada por mensaje | ~2,800 (observación 2,576; ficha 1,010) | ≤ 12,000 en p90; ≥ 70 % prefijo fijo para la caché de prompts |
| Tokens de salida por mensaje | ~265 | ≤ 700 en p90 |
| Costo | ≈ US$ 0.0015/mensaje · ≈ US$ 0.005/lead | Meta: ≤ US$ 0.05 por conversación con el modelo elegido |
| Latencia (recepción → guardado) | p50 8.5 s · p90 16.2 s · máx. 23.9 s | p50 ≤ 7 s · p90 ≤ 14 s · tope 20 s → v1 |

Precios de lista de gpt-4.1-mini (US$ 0.40 entrada / 1.60 salida por millón), a confirmar con la factura. El costo por
conversación se medirá con `_uso_openai`, que ya se guarda en cada mensaje.

### 2.10 Elección del modelo

Con el conjunto de evaluación (§3.1) se corren 3–4 candidatos con las mismas herramientas y guardas: **gpt-4.1-mini**
(línea base), el modelo vigente de OpenAI de tamaño medio y el estándar, y **Claude Haiku 5.5** y **Claude Sonnet 5.5**
(`claude-haiku-5-5`, `claude-sonnet-5-5`). Se mide: tasa de casos aprobados por categoría, uso correcto de herramientas
(herramienta y argumentos), rechazos de guardas, tokens, costo y latencia p50/p90.
**Regla de decisión:** el modelo más barato que logre 100 % en seguridad, ≥ 90 % en "responde lo preguntado", supere a la
v1 en el total y tenga p90 ≤ 14 s. Un adaptador delgado (con `requests`, como hoy) permite cambiar de proveedor por
configuración y tener un segundo modelo de respaldo: OpenAI ya retiró gpt-4.1-nano el 23/10.

---

## 3. Validación

### 3.1 Conjunto de evaluación

- **Fuente:** los 66 leads del 01–09/12, conversaciones anteriores, los casos `hoy_falla` del banco de la v1, los 10 de la
  etapa 1 y los ~25 de §1.2. Las respuestas que dieron los asesores desde el CRM sirven de referencia.
- **Formato** (hecho en la fase 1, ver `eval/README.md`): `eval/casos.py` arma cada caso desde la conversación (historial
  real, mensaje, contexto) y `eval/etiquetas/*.json` guarda los criterios por id de mensaje:
  - `debe`: responde el tema (piso, metraje…); da el valor correcto; llama `registrar_visita`; guarda `forma_pago=contado`;
  - `no_debe`: otra cifra; "lo confirma un asesor" si el dato existe; afirmación legal; más de una pregunta; preguntar el
    plazo ya dicho; repetir el mensaje anterior.
- **Calificación:** comprobaciones deterministas (cifras, herramientas, preguntas, repetición) y, para "respondió lo
  preguntado" y "suena natural", un juez (un modelo más fuerte con rúbrica), calibrado con la revisión de Rildo de unos
  40 casos.
- **Línea base v1 exacta:** `conversation_messages.extraction` guarda lo que devolvió gpt-4.1-mini ese día, así que la v1
  se puede repetir sin red con su misma IA.
- **Tamaño:** ~150 casos de un turno, ~20 conversaciones completas guionadas y ~10 "personajes" simulados (Luis, Daria,
  Mariela…) para varios turnos.
- **Privacidad:** nombres y teléfonos reemplazados, sin DNI. Dónde se guardan (repo privado o tabla de Supabase) lo
  decide ARENZ.

### 3.2 Modo sombra

Una semana con `AGENTE_IA=sombra`: la v1 responde y el agente propone. Un informe diario muestra ambos lado a lado con las
guardas, el juez, tokens y latencia. Rildo revisa una muestra. Se pasa a `campana` si: 0 violaciones de seguridad, el
agente es igual o mejor que la v1 en ≥ 85 % de los turnos revisados, el respaldo a la v1 ocurre en < 5 % y la latencia
cumple §2.9.

### 3.3 Despliegue gradual

`sombra` → `campana` (solo el Universo; opcional A/B 50 % por teléfono) → `on`. Con ~7 leads al día, las métricas de
producción tendrán ruido: deciden la evaluación y la sombra; el A/B confirma la dirección.

### 3.4 Métricas (vistas SQL semanales, mismas para v1 y agente)

| Métrica | Definición | Línea base v1 |
|---|---|---|
| Calificación completa | % de leads con nombre válido + plazo + pago con cita | 4 de 65 leads de la campaña (6 %) |
| Visitas registradas | `handoff_requests` tipo visita por lead | 2 de 66 (+1 derivación) |
| Abandono tras respuesta | Último mensaje del bot sin respuesta en 24 h, separando "tras pregunta sin responder" de "tras cierre" | 30 de 32 leads sin asesor; 13 tras "¿se adapta a lo que necesitas?" |
| Derivaciones innecesarias | Derivaciones o "lo confirma un asesor" con el dato disponible | 5 de 6 turnos etiquetados |
| Datos con evidencia | % de plazo/pago guardados que son de verdad un plazo/pago | 6 de 12 plazos, 7 de 7 pagos |
| Costo por conversación, latencia | `_uso_openai`, `processed_messages` | US$ 0.005/lead · p50 8.5 s |
| Respaldo y guardas | % de turnos que cayeron a la v1, por motivo | — |

### 3.5 Las pruebas de la v1

Las ~300 pruebas de infraestructura siguen igual. Las ~300 de conversación siguen probando la v1, que no cambia y es el
respaldo, así que **siguen pasando sin tocarlas**. El agente suma sus propias pruebas (herramientas, guardas, memoria,
respaldo, interruptor) y la evaluación. El comando de pruebas (hoy se corre a mano; no hay CI) pasa a recorrer
`CONVERSACION_IA ∈ {"", off, on}` × `AGENTE_IA ∈ {off, campana}` con el modelo simulado.

---

## 4. Plan por fases

| Fase | PR | Contenido | Pruebas | Cómo se mide | ¿Toca producción? |
|---|---|---|---|---|---|
| 1 | `eval` | Formato de casos, extracción de solo lectura y anonimizada, ~150 casos etiquetados, ejecutor, informe de la v1 | Pruebas del ejecutor y de las comprobaciones | Puntaje de la v1 por categoría = línea base | No (solo lectura) |
| 2 | `agente-herramientas` | Paquete `agente/`: herramientas de lectura y escritura (en simulación), memoria, adaptador de modelos (OpenAI y Anthropic), ficha generada una vez | Unitarias: saneamiento de la tarjeta, campos de `ficha_unidad`, validación de `guardar_dato_del_lead`, adaptador con HTTP simulado | Cobertura de los datos que piden los clientes (§1.2) | No |
| 3 | `agente-guardas` | Bucle del agente, instrucciones, guardas G1–G7, respaldo a la v1, adaptador de estado v1 | Guardas con salidas adversas (precio inventado, teléfono de la tarjeta, "libre de hipoteca", promesa sin acción); respaldo por error y por tiempo | Evaluación con 3–4 modelos → informe y elección del modelo | No |
| 4 | `agente-sombra` | `AGENTE_IA`, cola y tabla de sombra (`sql/`), `/tareas/agente-sombra`, informe comparativo | Interruptor en los 4 valores; la sombra nunca envía | 1 semana: §3.2 | Sí: SQL, variable y clave del proveedor en Render (con tu confirmación) |
| 5 | `agente-campana` | Escrituras reales, `AGENTE_IA=campana`, A/B opcional, tabla anuncio→unidad | Repetición de conversaciones completas por `/webhook` con el agente | 2 semanas: métricas §3.4 frente a la v1 | Sí |
| 6 | `agente-todo` | `buscar_inventario`, flujo general (leads sin anuncio), `AGENTE_IA=on` | Casos de búsqueda del banco de la v1 | Métricas §3.4 en todos los leads | Sí |
| 7 | (opcionales) | Agrupar ráfagas de mensajes, transcribir audios, seguimientos con el contexto del agente | — | Abandono y repeticiones | Sí |

Cada PR es pequeño y lo fusiona Rildo. Antes de cada cambio en Supabase o en Render muestro el SQL o la variable y espero
confirmación.

---

## 5. Riesgos

| Riesgo | Mitigación |
|---|---|
| Afirmaciones cualitativas inventadas (no son cifras) | Datos solo de herramientas, G2, juez en sombra y en la evaluación como métrica |
| Latencia de un bucle con herramientas (la v1 ya tiene p90 de 16 s) | Unidad precargada (la mayoría de turnos con 1 llamada), herramientas en paralelo, máximo 3 rondas, tope de 20 s → v1 |
| Cambio de estilo si la v1 toma un turno a mitad de conversación | Adaptador de estado v1; se mide la tasa de respaldo |
| Retiro o cambio de modelo del proveedor | Adaptador de proveedor + modelo de respaldo; la evaluación se repite en minutos |
| Inventario incompleto: estacionamiento desconocido en 3,047 de 3,058 unidades, baños en 2,531 | El agente dice "por confirmar" y deriva; `buscar_inventario` informa qué no se puede confirmar |
| Manipulación por el cliente ("ignora tus instrucciones…") | Las herramientas no devuelven datos internos; G4 bloquea teléfonos y nombres |
| Política de Meta sobre IA en WhatsApp Business (desde 2026 restringe asistentes de propósito general) | Agente acotado a la venta de departamentos; temas ajenos se redirigen; a confirmar por ARENZ |
| Poco volumen para comparar en producción | Decide la evaluación y la sombra |
| Enviar conversaciones a otro proveedor | Solo con autorización de ARENZ; datos anonimizados en la evaluación |
| `app.py` aún más grande | El agente vive en un paquete aparte (`agente/`) |

---

## 6. Parches mínimos a la v1 (opcional, mientras llega el agente)

Siguen llegando leads todos los días a la v1. Si ARENZ quiere, un PR pequeño con 4 arreglos de la clase, no de la frase:

1. Nombre: rechazar palabras de consulta ("precio", "ubicación", "información", "piso", "cochera"…) y saludos.
2. Promesas: ninguna respuesta de la IA puede decir "registré", "te contactará", "verificaré" si no hay derivación.
3. Pedido de visita en cualquier paso del guion: se registra y se deja de calificar.
4. Plazo: solo se guarda si parece un plazo; si no, se vuelve a preguntar.

---

## 7. Preguntas para ARENZ

1. **Nombre antes o después de la información.** 11 de 66 leads no vieron el departamento porque no respondieron "¿tu
   nombre?". ¿El agente puede mostrar primero el departamento y pedir el nombre después, con naturalidad? (Se puede
   comparar con A/B).
2. **Ficha fija:** ¿aprueban una ficha por unidad, escrita una vez y revisada por ustedes, en lugar de redactarla con IA
   en cada envío?
3. **Textos aprobados** para: cómo se paga (contado, crédito, mixto), cuota inicial ("desde el 10 %" lo dice hoy la v1),
   Bono MiVivienda y AFP, requisitos, separación, documentos, si el precio es conversable, si pueden "guiar" con bancos.
4. **Visitas:** ¿el agente solo registra la preferencia de día y hora, o puede proponer horarios (como "martes 11:45 o
   domingo")? ¿Quién pide los datos para el ingreso al edificio? (Decisión del 12/12: tras acordar la hora preliminar, el agente pide el DNI de quienes irán, solo para el trámite de ingreso al inmueble; queda en la memoria del lead y el código no lo envía ni lo usa para evaluar al cliente).
5. **Leads que no calzan** (cochera, piso bajo, alquiler, provincia): ¿se les busca otra unidad del inventario durante la
   campaña o se derivan?
6. **"Lo voy a pensar":** ¿un seguimiento a las cuántas horas, o ninguno?
7. **Proveedor del modelo:** ¿autorizan evaluar modelos de Anthropic además de OpenAI, con conversaciones anonimizadas? Si
   sí, la clave se carga en Render (nunca por el chat).
8. **Anuncio→unidad:** ¿pueden registrar el ID de cada anuncio de Meta al crearlo? Elimina el reconocimiento por texto.
9. **Evaluación:** ¿Rildo o Cecilia pueden revisar ~40 casos etiquetados (1–2 horas) para calibrar al juez? ¿Dónde guardamos
   los casos: repo privado o Supabase?
10. **Audios:** ¿transcribirlos (fase 7)? Implica costo y enviar el audio a un proveedor.
11. **Presupuesto mensual de IA** aceptable (hoy es de centavos; el agente costará varias veces más, del orden de US$ 0.05
    por conversación).
12. **Parches a la v1** de §6: ¿sí o no?
