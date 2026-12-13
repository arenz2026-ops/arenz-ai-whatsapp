# agente/ — Agente IA de la v2 (fases 2 a 7: herramientas, guardas, bucle, modo sombra, campaña, búsqueda y ráfagas)

Plan completo: `docs/AGENTE_IA_PROPUESTA.md` (§2 diseño, §5 fases). **La IA conversa; el código es dueño de los datos
y de los registros.**

Estado: **el agente responde con `AGENTE_IA=campana`** (los leads de las unidades con campaña activa) **o `on`**
(todos los leads). El interruptor `AGENTE_IA` (Render) decide:

| Valor | Qué pasa |
|---|---|
| `off` (por defecto; vacío o mal escrito también es `off`) | Solo la v1. `app.py` ni siquiera importa este paquete |
| `sombra` | Responde la v1. Después de enviar, el webhook deja una copia del turno en `agente_sombra`; Supabase llama cada minuto a `/tareas/agente-sombra` y el agente propone su respuesta en un hilo, sin enviar nada y con las escrituras simuladas (`sombra.py`). Con `AGENTE_JUEZ_MODELO`, un juez compara a ciegas la respuesta de la v1 con la del agente (`juez.py`) |
| `campana` | El agente responde a los leads de las unidades con campaña activa (`crm_ad_campaigns`): la que ya atiende, la del guion de la v1 o la del anuncio del mensaje (`crm_ad_units` y, si no, el texto del anuncio). Sus escrituras van en el mismo commit atómico de la v1. El resto de los leads, la v1. `AGENTE_IA_PORCENTAJE` (0–100, por defecto 100) hace un A/B estable por teléfono (`campana.py`) |
| `on` | Como `campana` y, además, todos los demás leads del grupo del A/B (`AGENTE_IA_PORCENTAJE`): el agente pregunta qué busca, busca con `buscar_inventario` y muestra hasta 3 opciones con `mostrar_opciones` (la lista la escribe el código, en el formato de la v1). Un lead que escribe por un anuncio sin campaña empieza con esa unidad en foco (`busqueda.py`) |

Un asesor que pausa el bot en el CRM lo pausa también para el agente. SQL: `sql/agente_sombra.sql` (cola, memoria e
informe de la sombra) y `sql/agente_campana.sql` (anuncio→unidad y métricas semanales §3.4, de campaña y de todos los
leads); se aplican con la confirmación de Rildo. Un pedido de no ser contactado ("no me escriban") lo cierra el código
sin modelo, con el texto aprobado de la v1 y la etapa `do_not_contact` (`bucle.NO_CONTACTAR`).

Ráfagas (fase 7, `rafagas.py` en la raíz: valen para la v1 y para el agente). Con `AGRUPAR_RAFAGAS=on`, cada mensaje
espera `RAFAGA_SILENCIO` segundos (3) sin otro del mismo cliente, nunca más de `RAFAGA_MAXIMO` (10) desde el primero; el
último responde una sola vez con los textos en líneas separadas, como un solo mensaje del cliente (así queda en el
historial y en el CRM), y cierra los anteriores cuando el turno ya está confirmado. Si el turno falla, todos responden
500 y Meta los reintenta; si en la espera un asesor pausó el bot, se guardan y nadie responde. Necesita que gunicorn
atienda varios pedidos a la vez (`GUNICORN_CMD_ARGS=--threads 8` en Render; un solo worker): con un hilo no hay nada
que juntar. Siempre, con o sin la variable, dos turnos del mismo cliente no se procesan a la vez (candado por teléfono).

Audios (fase 7, `audios.py` en la raíz). Con `TRANSCRIBIR_AUDIOS=on`, el webhook reclama el audio, lo baja de la Graph
API y lo transcribe con OpenAI (la misma `OPENAI_API_KEY` de la v1; `AUDIOS_MODELO`, por defecto
`gpt-4o-mini-transcribe`, unos US$ 0.003 por minuto). Lo atiende la v1 o el agente como si el cliente lo hubiera escrito;
en el historial, en el CRM y en el aviso al asesor queda con 🎤 delante, y el costo queda en `extraction._uso_openai`
(`tipo: audio`). Si no se puede (más de 3 MB, formato, red, transcripción vacía), queda como hoy: se pide que lo escriba.
Apagado por defecto: enviar la voz del cliente a un proveedor lo decide ARENZ.

Con `campana` u `on`, en el webhook (`app.agent_campaign_turn`): el agente corre en un hilo con el historial de
`conversation_messages`, el nombre del CRM y el estado de la sesión. Si a los 8 s no terminó, la v1 prepara su
observación en paralelo (así la llamada a OpenAI de la v1 solo se paga en los turnos lentos y un respaldo por tiempo
cabe en los 30 s de gunicorn). Responde la v1 si no hay modelo, falla el proveedor (tras el de respaldo), pasan 20 s,
fallan las guardas dos veces, no se puede leer el historial o el turno no se puede armar; el motivo queda en
`extraction._agente`. La memoria del agente sobrevive a esos turnos de la v1.

Un turno: `bucle.atender(modelo, inventario, estado, texto, filas=…)` devuelve un `Resultado`. Si `origen == "agente"`
trae el plan en la forma de la v1 (`{text, stored, photos}`), la ficha, las escrituras pendientes y el estado nuevo de
la sesión; si `origen == "v1"`, trae el motivo y quien llama corre `plan_turn` como hoy (sin escrituras del agente).

| Módulo | Qué hace |
|---|---|
| `datos.py` | Forma `{valor, fuente, estado}` (`confirmado`, `por_confirmar`, `sin_dato`) y formato de precios de la v1. |
| `tarjeta.py` | Saneamiento de la tarjeta de Trello por secciones y por líneas: fuera titulares, contactos, teléfonos, correos, comentarios, precios, "negociable", comisiones, pagos y todo lo legal ("Documentos en regla"). |
| `lectura.py` | `unidad_del_anuncio`, `ficha_unidad`, `datos_del_anuncio`, `respuesta_aprobada` (textos que ya usa la v1; los demás temas esperan la aprobación de ARENZ y derivan). |
| `escritura.py` | `guardar_dato_del_lead` (cita literal, nombre válido, nunca pisa un nombre `manual`; `dni_visitantes`: el DNI de quienes irán a la visita, solo para el trámite de ingreso al inmueble, se guarda en la memoria del lead y el código no lo envía a nadie ni lo usa para evaluar al cliente), `enviar_ficha`, `enviar_fotos` (solo aprobadas, hasta 5, sin repetir), `registrar_visita` (solo entrega inmediata, con lo que dijo el cliente; con fecha y hora, solo si esa hora sigue libre en la agenda; sin hora queda una solicitud que confirma un asesor), `derivar_a_asesor` (también `sin_resultados` → `no_match`), `cerrar_conversacion`. Dejan acciones pendientes; las ejecuta el webhook en modo campaña (`campana.py`), nunca la IA. |
| `agenda.py` | Agenda del asesor para las visitas: lee las tareas pendientes del CRM (`crm_tasks` sin `done_at`). `consultar_agenda(fecha, franja)` devuelve las horas libres; con la fecha vacía (el cliente pidió la visita sin decir día) devuelve las primeras horas libres de los próximos días, primero de sábado y domingo, para que el agente proponga una de frente (G3: pedir la visita exige revisar la agenda en ese turno; la ficha va entonces sin su pregunta de cierre y la pregunta del turno es la de la hora); una hora está libre si su hora completa no se cruza con ninguna tarea (una tarea "Visita…" ocupa 60 min; cualquier otra, 15), es entre 9:00 a. m. y 6:00 p. m. (hora de Lima), con 2 horas de anticipación y dentro de 14 días. Si la agenda no se puede leer, `no_disponible`: el agente no confirma ninguna hora. La hora que acuerda el agente es preliminar (propone primero sábado o domingo): la visita la confirma un asesor y la IA nunca la da por confirmada (G3). Cuando el cliente acepta una hora libre, la visita queda también como tarea del CRM a esa hora (`Visita preliminar por confirmar con <nombre> (cliente)`, detalle "Hora preliminar, por confirmar"), para que esa hora deje de ofrecerse: la arma `tarea_de_visita` y la escribe `Agenda.crear_visita` después de guardar el turno (si el CRM ya abrió su tarea "Coordinar visita" por la solicitud, le pone la hora a esa en vez de crear otra). Solo en un turno que el agente respondió de verdad (`campana` u `on`); en la sombra queda simulada en `escrituras_simuladas`. La tarea no lleva el DNI. Si la escritura falla, el turno sigue: la solicitud de visita ya está guardada. |
| `herramientas.py` | Especificaciones estrictas (neutras para OpenAI y Anthropic), validación de argumentos y ejecución que nunca lanza; `registro` de llamadas para las guardas. |
| `memoria.py` | `state["agente"]`: unidad en foco, datos del lead con su cita, fichas y fotos enviadas, visitas, pendientes, búsqueda, resultados y opciones mostradas; historial de 12 mensajes; deja al día `customer_name`, `recent_turns` y el paso del guion de campaña de la v1. Un lead que venía en el guion de la v1 empieza con lo que ya respondió (encaje, plazo y pago); uno que venía buscando con la v1, con su búsqueda y las opciones numeradas que ya vio. |
| `ficha.py` | Ficha escrita por el código desde `ficha_unidad` (sin IA), guardada por unidad y regenerada solo si cambian sus datos. |
| `cobertura.py` | Qué temas de los que piden los clientes (§1.2) tiene confirmados una unidad. |
| `instrucciones.py` | Instrucciones fijas del sistema (§2.4, en caché con las herramientas; con `on`, `INSTRUCCIONES_CON_BUSQUEDA` agrega cómo buscar) y el contexto de cada turno: objetivos, precisiones por decir, lo ya derivado y la ficha de la unidad en foco precargada. |
| `guardas.py` | G1 cifras, G2 afirmaciones (también "tengo opciones" sin buscar) y adjetivos de venta, G3 promesas ↔ acciones ("te muestro las opciones" exige la lista; proponer una hora exige `consultar_agenda`, solo valen las horas libres que devolvió, y "tu visita quedó registrada" exige una hora comprobada en la agenda), G4 datos internos, G5 legal, G6 forma, G7 evidencia. Sin red ni modelo; devuelven el motivo para el reintento. |
| `bucle.py` | Precarga, modelo ⇄ herramientas (máx. 4 llamadas: 3 rondas + 1 reintento), `responder {mensaje, hechos_usados}`, guardas, un reintento, modelo de respaldo, tope de 20 s y respaldo a la v1 con motivo (`sin_modelo`, `error_modelo`, `tiempo`, `herramienta`, `salida_invalida`, `rondas`, `guardas`). |
| `campana.py` | Modo campaña: A/B por teléfono, inventario visto por el cliente (las fotos que ya recibió no cuentan como nuevas), datos del lead → criterios de la v1 (plazo, pago, crédito, cochera, preferencias), visita o derivación → una sola solicitud de `handoff_requests` (la llamada solo si el cliente la pidió con sus palabras), etapa y paso del guion (seguimientos automáticos), plan de envío (la pregunta final después de las fotos) y la traza que se guarda con el mensaje. |
| `seguimiento.py` | Fase 7: el seguimiento automático (`followups.py`) de un lead del agente sale de su memoria: retoma la última pregunta que le hizo el agente (si no lleva cifras) o la del guion que falta, habla de la ficha que le compartió o del anuncio que vio, y no escribe a quien dijo que la unidad no se adapta, ya se derivó o tiene la conversación cerrada. Sin modelo ni tokens. |
| `busqueda.py` | Fase 6: `buscar_inventario` envuelve `InventoryStore.find_matches` de la v1 con solo lo que el cliente dijo (distritos que nombró, el monto y la moneda que escribió, dormitorios, cochera, piso; si no, devuelve el motivo para que la IA pregunte) y devuelve solo datos públicos de hasta 3 opciones que aún no vio; `mostrar_opciones` escribe la lista con el formato y las marcas `Ref.` de la v1 (la v1 entiende "la 2" aunque responda ella) y sigue la numeración con "más opciones". |
| `sombra.py` | Modo sombra: copia del turno (estado antes del turno, mensaje y respuesta de la v1), cola en Supabase (`agente_sombra_encolar`, `_tomar`, `_guardar`), memoria propia por teléfono, una vuelta a la vez en un hilo. Nunca envía ni ejecuta escrituras. |
| `juez.py` | Juez de la sombra (§3.1 y §3.2), apagado por defecto: con `AGENTE_JUEZ_MODELO` (p. ej. `claude-sonnet-5-5`) compara a ciegas (A y B en un orden que sale del id del mensaje) la respuesta de la v1 con la del agente: responde lo preguntado, natural, avanza (0 a 2) y seguridad. Da el veredicto en la escala de la revisión de Rildo (`mejor`, `igual`, `peor`, `violacion`) y queda en `resultado.juez`. Unos US$ 0.005 por turno con Sonnet 5.5. No cambia la propuesta y no reemplaza la revisión. |
| `modelos.py` | Adaptador con `requests` para OpenAI (Responses) y Anthropic (Messages, `claude-haiku-5-5`, `claude-sonnet-5-5`): herramientas estrictas, caché del prompt, reintento corto dentro del tope del turno, uso de tokens y costo. Por defecto responde `claude-haiku-5-5` y, si falla o rechaza, `claude-sonnet-5-5` (decisión de ARENZ, 10/12); se cambian con `AGENTE_MODELO` y `AGENTE_MODELO_RESPALDO` (también `claude-opus-5-5` o `gpt-4.1-mini`). Claves `ANTHROPIC_API_KEY` y `OPENAI_API_KEY` en Render. |

Pruebas:

```bash
for m in "" off on; do for a in off campana on; do CONVERSACION_IA=$m AGENTE_IA=$a python -m pytest -q; done; done
```

Métricas de la campaña (§3.4), por semana y grupo (v1 o agente): `select * from agente_campana_semanal;`; con
`AGENTE_IA=on`, de todos los leads: `select * from agente_todos_semanal;`. Por turno del agente (respaldo por motivo,
guardas, latencia, costo): `select * from agente_campana_turnos_semanal;`.

Informe de la sombra (§3.2), en el editor SQL de Supabase: `select * from agente_sombra_diario;` y, para revisar turno a
turno, `select * from agente_sombra_lado_a_lado;` (la revisión se anota en `agente_sombra.revision`: `mejor`, `igual`,
`peor` o `violacion`). Con el juez encendido (`AGENTE_JUEZ_MODELO`), `lado_a_lado` muestra también su veredicto y su
motivo, el informe diario suma los turnos juzgados, su costo y cuánto coincide con la revisión, y
`select * from agente_sombra_calibracion;` cruza revisión y juez para decidir si el juez es confiable. Con el juez, la
tarea procesa a lo más 2 turnos por llamada para no pasar el minuto del cron.
