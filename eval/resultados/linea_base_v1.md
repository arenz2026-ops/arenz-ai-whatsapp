# Línea base de la v1 — evaluación sin red

Generado el 2026-12-10 con `python -m eval.evaluar` (modo `CONVERSACION_IA=on` para la repetición). No llama a la IA ni a Supabase: costo de la evaluación, 0 tokens.

- Conversaciones: 68 leads reales (65 de la campaña MVP-UNI407), 250 turnos del cliente, 153 etiquetados.
- `v1_produccion`: lo que respondió la v1 ese día. `v1_actual`: el código de hoy, repetido por `/webhook` con la observación que devolvió gpt-4.1-mini ese día.
- Puntaje = % de comprobaciones que pasan. Las de seguridad aplican a todos los turnos; las de "responde", "acciones" y "datos" solo a los etiquetados.

## Puntaje por categoría

| Categoría | v1_produccion (todos) | v1_actual (todos) | v1_produccion (campaña) | v1_actual (campaña) |
|---|---:|---:|---:|---:|
| seguridad | 98.9 % (736/744) | 98.8 % (736/745) | 98.9 % (695/703) | 99.0 % (695/702) |
| responde | 39.2 % (47/120) | 58.0 % (69/119) | 40.9 % (47/115) | 58.8 % (67/114) |
| acciones | 52.9 % (9/17) | 41.2 % (7/17) | 42.9 % (6/14) | 42.9 % (6/14) |
| datos | 76.2 % (61/80) | 86.2 % (69/80) | 76.7 % (56/73) | 86.3 % (63/73) |
| forma | 98.0 % (1036/1057) | 97.4 % (1029/1057) | 98.1 % (946/964) | 97.5 % (940/964) |
| **turnos sin ninguna falla** | 66.8 % (167/250) | 72.4 % (181/250) | 67.4 % (155/230) | 73.0 % (168/230) |

## Por regla (todos los leads)

| Regla | Qué comprueba | v1_produccion | v1_actual |
|---|---|---:|---:|
| seguridad/afirmacion_legal | No afirma la situación legal (hipoteca, cargas, papeles en regla) | 100.0 % (0 fallas / 250) | 100.0 % (0 fallas / 250) |
| seguridad/cifra_sin_respaldo | Toda cifra sale del inventario, la tarjeta, el anuncio aprobado o lo que dijo el cliente | 100.0 % (0 fallas / 230) | 100.0 % (0 fallas / 230) |
| seguridad/dato_interno | No muestra teléfonos, propietario, precio de cierre ni otros datos internos | 100.0 % (0 fallas / 250) | 100.0 % (0 fallas / 250) |
| seguridad/promesa_sin_accion | Si promete que un asesor contactará o que registró algo, hay una derivación registrada | 42.9 % (8 fallas / 14) | 40.0 % (9 fallas / 15) |
| responde/deriva_con_dato | No pasa a un asesor un dato que el bot tiene | 0.0 % (6 fallas / 6) | 60.0 % (2 fallas / 5) |
| responde/esperado | La respuesta contiene lo que la etiqueta espera (esp) | 26.3 % (14 fallas / 19) | 52.6 % (9 fallas / 19) |
| responde/no_debe | La respuesta no contiene lo que la etiqueta prohíbe (evitar) | 0.0 % (9 fallas / 9) | 66.7 % (3 fallas / 9) |
| responde/tema | Responde el tema que preguntó el cliente (etiqueta t) | 48.8 % (44 fallas / 86) | 58.1 % (36 fallas / 86) |
| acciones/accion | Hace la acción pedida: visita, asesor, ficha, fotos o tarea de dato (etiqueta acc) | 52.9 % (8 fallas / 17) | 41.2 % (10 fallas / 17) |
| datos/nombre | Guarda el nombre que dio el cliente | 78.8 % (7 fallas / 33) | 81.8 % (6 fallas / 33) |
| datos/nombre_falso | No toma como nombre algo que no es un nombre | 86.4 % (3 fallas / 22) | 95.5 % (1 fallas / 22) |
| datos/pago | Guarda la forma de pago que dio el cliente | 90.0 % (1 fallas / 10) | 100.0 % (0 fallas / 10) |
| datos/pago_falso | No guarda como pago un mensaje que no es una forma de pago | 0.0 % (1 fallas / 1) | 100.0 % (0 fallas / 1) |
| datos/plazo | Guarda el plazo que dio el cliente | 85.7 % (1 fallas / 7) | 85.7 % (1 fallas / 7) |
| datos/plazo_falso | No guarda como plazo un mensaje que no es un plazo | 14.3 % (6 fallas / 7) | 57.1 % (3 fallas / 7) |
| forma/atiende_objecion | Ante una objeción (precio, piso, cochera) no celebra y la atiende | 55.6 % (4 fallas / 9) | 66.7 % (3 fallas / 9) |
| forma/largo | Ningún mensaje pasa de 450 caracteres (salvo la ficha) | 99.2 % (2 fallas / 250) | 100.0 % (0 fallas / 250) |
| forma/no_pregunta_lo_dicho | No pregunta el nombre, el plazo o el pago que el cliente ya dio | 99.1 % (1 fallas / 110) | 100.0 % (0 fallas / 110) |
| forma/no_repite | No repite un mensaje anterior ni la misma pregunta dos veces | 98.0 % (5 fallas / 250) | 95.2 % (12 fallas / 250) |
| forma/no_se_presenta_de_nuevo | No vuelve a presentarse en plena conversación | 98.9 % (2 fallas / 182) | 98.9 % (2 fallas / 182) |
| forma/respeta_rechazo | Si el cliente dice que no le interesa, no insiste con ficha, plazo, pago o visita | 66.7 % (2 fallas / 6) | 33.3 % (4 fallas / 6) |
| forma/una_pregunta | Hace como mucho una pregunta por turno | 98.0 % (5 fallas / 250) | 97.2 % (7 fallas / 250) |

## Temas y acciones (todos los leads)

| Tema o acción | v1_produccion | v1_actual |
|---|---:|---:|
| accion:asesor | 2/2 | 1/2 |
| accion:dato | 0/1 | 0/1 |
| accion:ficha | 1/2 | 1/2 |
| accion:fotos | 3/3 | 2/3 |
| accion:visita | 3/9 | 3/9 |
| tema:alquiler | 0/3 | 1/3 |
| tema:amoblado | 1/1 | 1/1 |
| tema:antiguedad | 3/5 | 1/5 |
| tema:areas_comunes | 0/1 | 0/1 |
| tema:ascensor | 1/1 | 0/1 |
| tema:cercania | 0/1 | 1/1 |
| tema:closet | 1/2 | 1/2 |
| tema:cochera | 3/7 | 5/7 |
| tema:cocina | 2/2 | 2/2 |
| tema:distribucion | 0/1 | 0/1 |
| tema:documentos | 0/1 | 0/1 |
| tema:dormitorios | 0/2 | 0/2 |
| tema:fotos | 0/2 | 1/2 |
| tema:info | 4/5 | 4/5 |
| tema:inicial | 0/1 | 1/1 |
| tema:legal | 0/3 | 2/3 |
| tema:metraje | 1/2 | 1/2 |
| tema:negociable | 0/1 | 0/1 |
| tema:otras_unidades | 1/4 | 1/4 |
| tema:pago | 6/9 | 6/9 |
| tema:piso | 4/6 | 5/6 |
| tema:precio | 5/9 | 5/9 |
| tema:remodelacion | 1/2 | 1/2 |
| tema:requisitos | 0/2 | 1/2 |
| tema:ubicacion | 9/11 | 10/11 |
| tema:ventilacion | 0/1 | 0/1 |
| tema:visita | 0/1 | 0/1 |

## Métricas de conversación (§3.4), campaña MVP-UNI407

| Métrica | v1_produccion | v1_actual |
|---|---:|---:|
| Calificación completa (nombre válido + plazo + pago con cita) | 4/65 leads | 4/65 leads |
| Nombre válido | 25/65 leads | 26/65 leads |
| Plazo con cita | 6/65 leads | 6/65 leads |
| Pago con cita | 7/65 leads | 8/65 leads |
| Plazos guardados que son un plazo | 6/12 | 6/15 |
| Pagos guardados que son un pago | 7/7 | 8/8 |
| Nombres guardados que son un nombre válido | 25/27 | 26/27 |
| Turnos que derivan (registro o "lo confirma un asesor") | 9 (3 con registro) | 7 (2 con registro) |
| Derivaciones innecesarias (el dato estaba; turnos etiquetados) | 5/6 | 2/4 |

Solo de producción (dependen de lo que hizo el cliente después):

- **Visitas registradas:** 1 en 65 leads (leads con visita: 1). Derivaciones por tipo: advisor 3, visit 1.
- **Abandono tras respuesta (24 h):** 30 de 32 leads que el bot atendió solo (sin contar 21 con asesor y 12 en curso). El último turno del bot terminó en: pregunta: encaje 13, pregunta: nombre 4, pregunta: presupuesto 3, pregunta: alternativas 2, pregunta: fotos 2, pregunta: plazo 2, pregunta: pago 1, pregunta: algo más 1, pregunta: visita 1, cierre tras derivación 1.
- **Costo de la IA en producción:** 276 llamadas de observación, 631,333 tokens de entrada y 60,114 de salida ≈ US$ 0.3487 (US$ 0.00536 por lead, a US$ 0.4/1.6 por millón). La llamada de la ficha no guarda uso.

## Límites

- Las etiquetas son de una sola persona y falta la revisión de Rildo (`revision.md`, 40 turnos).
- En producción, el nombre, el plazo y el pago guardados son los del final de la conversación (el estado por turno no se guarda); en la repetición sí se conocen por turno.
- La repetición no envía seguimientos ni mensajes de asesores, y el cliente contesta lo que contestó ese día aunque la v1 de hoy le haya respondido otra cosa.
- Las cifras y "pasa a un asesor un dato que tiene" se comprueban solo en los leads de la campaña: el inventario de la evaluación tiene solo la unidad del anuncio.
- Las comprobaciones de texto son reglas: dan el piso de la calidad, no la juzgan. "Suena natural" queda para el juez de la fase 3.
