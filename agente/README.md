# agente/ — Agente IA de la v2 (fases 2 a 4: herramientas, guardas, bucle y modo sombra)

Plan completo: `docs/AGENTE_IA_PROPUESTA.md` (§2 diseño, §5 fases). **La IA conversa; el código es dueño de los datos
y de los registros.**

Estado: **el agente todavía no responde a ningún cliente**. El interruptor `AGENTE_IA` (Render) decide:

| Valor | Qué pasa |
|---|---|
| `off` (por defecto; vacío o mal escrito también es `off`) | Solo la v1. `app.py` ni siquiera importa este paquete |
| `sombra` | Responde la v1. Después de enviar, el webhook deja una copia del turno en `agente_sombra`; Supabase llama cada minuto a `/tareas/agente-sombra` y el agente propone su respuesta en un hilo, sin enviar nada y con las escrituras simuladas (`sombra.py`) |
| `campana`, `on` | Fases 5 y 6. Hasta entonces se tratan como `sombra`: la v1 sigue respondiendo |

Un asesor que pausa el bot en el CRM lo pausa también para la sombra. SQL de la cola, la memoria y el informe:
`sql/agente_sombra.sql` (se aplica con la confirmación de Rildo).

Un turno: `bucle.atender(modelo, inventario, estado, texto, filas=…)` devuelve un `Resultado`. Si `origen == "agente"`
trae el plan en la forma de la v1 (`{text, stored, photos}`), la ficha, las escrituras pendientes y el estado nuevo de
la sesión; si `origen == "v1"`, trae el motivo y quien llama corre `plan_turn` como hoy (sin escrituras del agente).

| Módulo | Qué hace |
|---|---|
| `datos.py` | Forma `{valor, fuente, estado}` (`confirmado`, `por_confirmar`, `sin_dato`) y formato de precios de la v1. |
| `tarjeta.py` | Saneamiento de la tarjeta de Trello por secciones y por líneas: fuera titulares, contactos, teléfonos, correos, comentarios, precios, "negociable", comisiones, pagos y todo lo legal ("Documentos en regla"). |
| `lectura.py` | `unidad_del_anuncio`, `ficha_unidad`, `datos_del_anuncio`, `respuesta_aprobada` (textos que ya usa la v1; los demás temas esperan la aprobación de ARENZ y derivan). |
| `escritura.py` | `guardar_dato_del_lead` (cita literal, nombre válido, nunca pisa un nombre `manual`), `enviar_ficha`, `enviar_fotos` (solo aprobadas, hasta 5, sin repetir), `registrar_visita` (solo entrega inmediata, con lo que dijo el cliente), `derivar_a_asesor`, `cerrar_conversacion`. Dejan acciones pendientes; no ejecutan nada. |
| `herramientas.py` | Especificaciones estrictas (neutras para OpenAI y Anthropic), validación de argumentos y ejecución que nunca lanza; `registro` de llamadas para las guardas. |
| `memoria.py` | `state["agente"]`: unidad en foco, datos del lead con su cita, fichas y fotos enviadas, visitas, pendientes; historial de 12 mensajes; deja al día `customer_name`, `recent_turns` y el paso del guion de campaña de la v1. |
| `ficha.py` | Ficha escrita por el código desde `ficha_unidad` (sin IA), guardada por unidad y regenerada solo si cambian sus datos. |
| `cobertura.py` | Qué temas de los que piden los clientes (§1.2) tiene confirmados una unidad. |
| `instrucciones.py` | Instrucciones fijas del sistema (§2.4, en caché con las herramientas) y el contexto de cada turno: objetivos, precisiones por decir, lo ya derivado y la ficha de la unidad en foco precargada. |
| `guardas.py` | G1 cifras, G2 afirmaciones y adjetivos de venta, G3 promesas ↔ acciones, G4 datos internos, G5 legal, G6 forma, G7 evidencia. Sin red ni modelo; devuelven el motivo para el reintento. |
| `bucle.py` | Precarga, modelo ⇄ herramientas (máx. 4 llamadas: 3 rondas + 1 reintento), `responder {mensaje, hechos_usados}`, guardas, un reintento, modelo de respaldo, tope de 20 s y respaldo a la v1 con motivo (`sin_modelo`, `error_modelo`, `tiempo`, `herramienta`, `salida_invalida`, `rondas`, `guardas`). |
| `sombra.py` | Modo sombra: copia del turno (estado antes del turno, mensaje y respuesta de la v1), cola en Supabase (`agente_sombra_encolar`, `_tomar`, `_guardar`), memoria propia por teléfono, una vuelta a la vez en un hilo. Nunca envía ni ejecuta escrituras. |
| `modelos.py` | Adaptador con `requests` para OpenAI (Responses) y Anthropic (Messages, `claude-haiku-5-5`, `claude-sonnet-5-5`): herramientas estrictas, caché del prompt, reintento corto dentro del tope del turno, uso de tokens y costo. Por defecto responde `claude-haiku-5-5` y, si falla o rechaza, `claude-sonnet-5-5` (decisión de ARENZ, 10/12); se cambian con `AGENTE_MODELO` y `AGENTE_MODELO_RESPALDO` (también `claude-opus-5-5` o `gpt-4.1-mini`). Claves `ANTHROPIC_API_KEY` y `OPENAI_API_KEY` en Render. |

Pruebas:

```bash
for m in "" off on; do for a in off campana; do CONVERSACION_IA=$m AGENTE_IA=$a python -m pytest -q; done; done
```

Informe de la sombra (§3.2), en el editor SQL de Supabase: `select * from agente_sombra_diario;` y, para revisar turno a
turno, `select * from agente_sombra_lado_a_lado;` (la revisión se anota en `agente_sombra.revision`: `mejor`, `igual`,
`peor` o `violacion`).
