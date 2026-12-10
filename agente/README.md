# agente/ — Agente IA de la v2 (fase 2: herramientas)

Plan completo: `docs/AGENTE_IA_PROPUESTA.md` (§2 diseño, §5 fases). **La IA conversa; el código es dueño de los datos
y de los registros.**

Estado: **no está conectado al webhook**. `app.py` no importa este paquete; las escrituras son simuladas y el
adaptador de modelos solo se prueba con HTTP simulado (`tests/test_agente.py`). El bucle del agente, sus instrucciones,
las guardas G1–G7 y el respaldo a la v1 son la fase 3.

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
| `modelos.py` | Adaptador con `requests` para OpenAI (Responses) y Anthropic (Messages, `claude-haiku-5-5`, `claude-sonnet-5-5`): herramientas estrictas, caché del prompt, reintento corto, uso de tokens y costo. Configuración: `AGENTE_MODELO`, `AGENTE_MODELO_RESPALDO`; claves `OPENAI_API_KEY`, `ANTHROPIC_API_KEY` en Render. |

Pruebas:

```bash
for m in "" off on; do CONVERSACION_IA=$m python -m pytest -q; done
```
