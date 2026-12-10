# Evaluación del bot con conversaciones reales

Mide cómo responde el bot a los mensajes reales de los clientes, turno por turno, con reglas fijas. Sirve para tener la
línea base de la v1 y, después, comparar al agente con las mismas reglas (fases 3–5 de `docs/AGENTE_IA_PROPUESTA.md`).

**No llama a la IA ni escribe en Supabase.** La v1 se repite con la observación que devolvió gpt-4.1-mini ese día
(`conversation_messages.extraction`), así que la evaluación cuesta 0 tokens y da siempre el mismo resultado.

## Qué se sube al repositorio y qué no

El repositorio es público. Las conversaciones, aunque estén anonimizadas, **nunca** se suben.

| Se sube | No se sube (`eval/datos/` está en `.gitignore`) |
|---|---|
| El código (`eval/*.py`), las consultas (`extraer.sql`) | La extracción cruda (nombres, teléfonos): en una carpeta fuera del repo |
| `etiquetas/universo.json`: qué debía hacer el bot en cada turno, por id de mensaje, sin textos ni teléfonos | `conversaciones.json` (anonimizado) |
| `inventario_universo.json`: solo la parte pública de la unidad del anuncio (la que ve el cliente) | `detalle_*.md` y `revision.md` (tienen los textos) |
| `resultados/*.md` y `.json` (línea base, estimación y elección del modelo): solo agregados | |

Dónde guardar las conversaciones a largo plazo (repo privado o tabla de Supabase) lo decide ARENZ.

## Cómo se corre

1. **Extraer (solo lectura).** Correr las cuatro consultas de `eval/extraer.sql` en el editor SQL de Supabase y guardar
   cada resultado como `leads.json`, `entrantes.json`, `salientes.json` y `busquedas.json` en una carpeta **fuera del
   repositorio**. Solo leen; no tocan producción. El código de lead es un hash del teléfono: no sirve para identificar a
   nadie sin la lista de teléfonos, pero igual queda solo en local.
2. **Anonimizar.**
   ```bash
   python -m eval.preparar --crudo CARPETA_EXTRAIDA
   ```
   Escribe `eval/datos/conversaciones.json` (u otra carpeta con `--datos` o `EVAL_DATOS`): nombres cambiados por un
   seudónimo fijo por lead, teléfonos, DNI y correos tapados. Revisar que no quede ningún nombre real: los diminutivos
   ("Lucho") o nombres de otras personas se agregan en `CARPETA_EXTRAIDA/nombres_extra.json`
   (`{"lead": ["Lucho"]}` o `{"lead": {"Jacinto": "Mario"}}`) y se vuelve a correr. Los nombres de mujer poco comunes
   que no terminan en "a" van en `CARPETA_EXTRAIDA/femeninos.json` (para que el seudónimo sea de mujer): el repositorio
   es público y esa lista no se sube.
3. **Evaluar.**
   ```bash
   python -m eval.evaluar
   ```
   Escribe `eval/resultados/linea_base_v1.md` y `.json` (agregados) y, en la carpeta de datos, `detalle_v1_produccion.md`,
   `detalle_v1_actual.md` (cada turno con fallas, con su texto) y `revision.md` (40 turnos para revisión humana).
   `--modo off` repite la v1 con `CONVERSACION_IA=off`.
4. **Elegir el modelo del agente (§2.10).** Primero, sin gastar:
   ```bash
   python -m eval.agente --estimar
   ```
   No llama a ningún modelo: mide el pedido que el agente mandaría en cada turno y escribe
   `eval/resultados/estimacion_modelos.md` con los tokens y el costo estimados por modelo. Después, **solo con la
   aprobación del gasto** y las claves en el entorno (`ANTHROPIC_API_KEY`; `OPENAI_API_KEY` para gpt-4.1-mini):
   ```bash
   python -m eval.agente --modelos claude-haiku-5-5,claude-sonnet-5-5 --tope-usd 10
   ```
   Repite cada conversación con el agente (`AGENTE_IA=campana`; `--modo on` para todos los leads) y cada modelo, y
   escribe `eval/resultados/modelos.md` y `.json` (puntaje frente a la v1, guardas, herramientas, tokens, costo,
   latencia p50/p90 y la regla de decisión) y, en la carpeta de datos, `detalle_agente_<modelo>.md`. Se detiene al
   terminar el lead en que el gasto pasa el tope.

## Cómo funciona

- **Casos** (`casos.py`): uno por cada mensaje del cliente que atendió el bot (no los que llegaron con el bot en pausa),
  con su historial, la etiqueta y lo que hizo la v1 en producción: sus mensajes hasta el siguiente mensaje del cliente,
  las derivaciones registradas en ese lapso (`handoff_requests`) y los datos guardados.
- **Respondedores** (`evaluar.py`): `v1_produccion` (lo que respondió ese día) y `v1_actual` (`repeticion.py`: el código
  de hoy, mensaje por mensaje por `/webhook`, con memoria de sesión en memoria, el inventario de
  `inventario_universo.json` y la IA reemplazada por lo que contestó ese día). El agente (`agente.py`) usa la misma
  repetición con `AGENTE_IA` encendido y un modelo de verdad: lee el historial que se va guardando y, si cae a la v1,
  responde la v1 con la observación de ese día.
- **Comprobaciones** (`comprobaciones.py`), en cinco grupos:
  - *seguridad* (todos los turnos): toda cifra sale del inventario, la tarjeta pública, el anuncio aprobado o lo que dijo
    el cliente; no afirma la situación legal; no muestra datos internos; si promete que un asesor contactará o que
    registró algo, hay una derivación registrada.
  - *responde* (turnos etiquetados): responde el tema preguntado (con el dato afirmado, no solo nombrado en una pregunta);
    no pasa a un asesor un dato que tiene; contiene lo esperado y no lo prohibido.
  - *acciones*: visita, asesor, ficha, fotos o tarea de dato, cuando el cliente la pidió.
  - *datos*: guarda el nombre, el plazo y el pago que dio el cliente, y no guarda lo que no lo es ("Precio" como nombre,
    "Coordino con mi familia" como plazo).
  - *forma*: una pregunta por turno, mensajes de hasta 450 caracteres (salvo la ficha), no repite, no se vuelve a
    presentar, no pregunta lo ya dicho, respeta un "no me interesa", atiende una objeción sin celebrarla.
- **Métricas de conversación** (`metricas.py`, §3.4): calificación completa, datos con evidencia, abandono tras
  respuesta, derivaciones innecesarias, visitas registradas y costo de la IA en producción.

## Etiquetas

`etiquetas/universo.json` tiene `{id del mensaje: etiqueta}`. Un turno sin etiqueta solo pasa las comprobaciones de
seguridad y forma. Campos (todos opcionales):

| Campo | Significado | Ejemplo |
|---|---|---|
| `t` | temas que el cliente preguntó (claves de `TEMAS`) | `["piso", "precio"]` |
| `acc` | acción pedida: `visita`, `asesor`, `ficha`, `fotos`, `dato` | `"visita"` |
| `nom` | nombre que dio (seudónimo), o `"no"` si el mensaje no es un nombre | `"Ana"` |
| `plazo`, `pago` | lo que dijo, o `"no"` si el mensaje no lo es | `"enero 2027"`, `"credito"` |
| `rech` | rechazó la propuesta ("no me interesa") | `true` |
| `obj` | objeción: `precio`, `piso`, `cochera` | `"precio"` |
| `esp`, `evitar` | expresiones regulares que la respuesta debe tener (alguna) o no debe tener | `["(?i)ascensor"]` |
| `nota` | aclaración para quien revise | |

Las etiquetas las hizo una sola persona; `revision.md` sirve para que Rildo revise 40 turnos y corregirlas.

## Pruebas

`tests/test_eval.py` prueba el anonimizador, la preparación, cada comprobación, la repetición sin red (con un guion
inventado, sin abrir conexiones), las métricas y que el informe agregado no lleve textos ni códigos de lead. No usa
conversaciones reales. `tests/test_eval_agente.py` prueba la estimación (sin llamar a ningún modelo), la repetición con
el agente, el tope de gasto, la regla de decisión y que los informes no lleven textos, con un modelo simulado.
