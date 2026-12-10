# Despliegue del agente IA: guía paso a paso

Para Rildo. El plan está en `docs/AGENTE_IA_PROPUESTA.md` y el agente en `agente/README.md`. **Estado al 10/12:** las
PRs de §1 están en `main`, y en Supabase están aplicados el SQL de la sombra (§4, paso 1) y el de la campaña con las
filas de `crm_ad_units` (§5, pasos 1 y 2). Falta poner las variables en Render (§4, paso 2). Cada paso en Supabase o en Render se hace con tu confirmación. Los datos de producción que cita
esta guía se leyeron el 10/12, solo con consultas de lectura.

## 0. Resumen

1. **Mergear las PRs** en el orden de §1 (hecho el 10/12). Con `AGENTE_IA=off`, que es el valor por defecto, el bot responde igual que
   hoy. Solo cambian los arreglos de la v1 de las PRs 108, 111 y 115.
2. **Modo sombra, una semana** (§4). La v1 responde. El agente propone su respuesta sin enviar nada, y tú comparas las
   dos.
3. **Campaña** (§5). El agente responde a los leads de la campaña activa, a todos o a la mitad (A/B).
4. **Todos** (§6). El agente responde a todos los leads y la v1 queda de respaldo.

En cualquier momento, `AGENTE_IA=off` en Render vuelve a la v1 (§8).

## 1. Orden de los merges

Hecho el 10/12: todas están en `main`. Queda como referencia para cadenas de PRs futuras.

Usa siempre **"Create a merge commit"**, nunca "Squash" ni "Rebase". Las PRs del agente están apiladas: cada una sale de
la anterior. Squash reemplaza los commits por uno nuevo, así que la PR siguiente vuelve a mostrar, o a chocar con, lo
que ya entró.

Después de mergear una PR de la cadena, aprieta **"Delete branch"**. GitHub cambia solo la base de la PR siguiente a
`main`. Si prefieres conservar la rama, cambia esa base a mano: botón "Edit" junto al título de la PR.

| Paso | PR | Qué trae | Base |
|---|---|---|---|
| 1 | 108 | Visita aceptada con el día: se registra y se avisa al asesor. **Arregla un fallo de producción** (05/12 y 08/12: el bot dijo "Registré tu solicitud de visita" y no se registró) | `main` |
| 2 | 107 | Evaluación de la v1 con conversaciones reales (fase 1) | `main` |
| 3 | 111 | v1: la situación legal nunca se afirma | `main` |
| 4 | 115 | v1: respetar "no me escriban" | `main` |
| 5 | 121 | La batería de pruebas en un comando, que además corre en cada PR (GitHub Actions, "Pruebas") | `main` |
| 6 | 109 → 110 → 112 → 113 → 114 → 116 → 117 → 118 → 120 | La cadena del agente, en ese orden | la anterior |
| 7 | 119 | Seguimientos con la memoria del agente. Sale de la 114: puede ir en cualquier momento después de ella | 114 |
| — | la de esta guía | Solo documentación | `main` |

- La 120 ya contiene la 107. Si la 107 entra antes, no se repite nada.
- Con la 121 en `main`, cada PR muestra el resultado de las 9 combinaciones antes del merge.
- Las PRs abiertas anteriores a la 107 no son parte de este plan.

## 2. El choque de la PR 108 con la cadena del agente

**Qué pasa.** La 108 agrega `handoff_text` a `commit_consistent_turn` y a `notify_advisor_of_handoff` en `app.py`: el
texto con que las reglas decidieron el turno. La cadena, desde la 113, agrega `handoff` a esas mismas funciones: la
solicitud que registró el agente. Además, la 117 movió el turno del webhook a `webhook_turn`. Git no puede juntar las
dos versiones solo. Hay choques en `app.py` al integrar la 108 en la 113 (5 bloques), la 117 (1) y la 118 (2). Las
demás ramas entran limpias.

**Resolución: se conservan los dos lados.** La solicitud que registró el agente manda. Si la recalculan las reglas,
usan el texto con que decidieron, como en la 108:

```python
def commit_consistent_turn(..., raw_inbound=None, handoff=HANDOFF_FROM_RULES, handoff_text=None):
    ...
    if handoff == HANDOFF_FROM_RULES:
        handoff = detected_handoff(previous, observation, handoff_text or inbound, inventory_matches) if stage == "handoff" else None

# notify_advisor_of_handoff, igual: si handoff == HANDOFF_FROM_RULES, decide con handoff_text or text.
# Las dos llamadas de webhook_turn pasan los dos: handoff_text=turn.get("handoff_text"), **handoff_choice
```

**La prueba de la 107.** La 107 documenta ese fallo con una prueba marcada como falla esperada
(`test_una_visita_aceptada_con_el_dia_se_registra`). Con la 108, la prueba pasa. Unittest cuenta eso como error
("unexpected success"), así que, al integrar, la prueba pasa a ser una prueba normal.

**Estado: integrado el 10/12.** La integración son solo commits de merge: no reescribe nada. Agrega la 108 a la rama
de la 107 y a las 10 ramas de la cadena (PRs 107, 109, 110, 112, 113, 114, 116, 117, 118, 119 y 120), y propaga la
resolución rama por rama. Resultados de la batería (9 combinaciones, todas pasan):

| Rama integrada | Pruebas por combinación |
|---|---:|
| 107 + 108 | 783 |
| 113 (campaña), la primera con choque | 973 |
| 117 (ráfagas) | 1040 |
| 118 (audios) | 1054 |
| 119 (seguimiento) | 1017 |
| 120 (cabeza de la cadena) | 1096 |
| `main` + todas las PRs de §1 en ese orden | 1126 |

**Por eso la 108 va primero.** Hasta que entre, las PRs 107 y 109 muestran también sus cambios en "Files changed",
porque su base es `main`. Al mergear la 108, esos cambios desaparecen de esas PRs y todo lo demás entra sin choques.
En las PRs 113, 117 y 118, "Files changed" muestra además la resolución del choque en `app.py`.

## 3. Lo que ya está en producción (lectura del 10/12)

| Qué | Estado |
|---|---|
| Extensiones `pg_cron`, `pg_net`, `supabase_vault`, `pgcrypto` | Instaladas (las usan los seguimientos) |
| Secreto `followups_cron_token` en la bóveda | Existe. La sombra usa el mismo que los seguimientos, así que `CRON_TOKEN` de Render ya sirve |
| Tareas de `pg_cron` | `bot-seguimientos`, `crm-busquedas-activas`, `crm-creenzia-sync`, `crm-lo-que-busca`, `inventario-trello` y, desde el 10/12, `agente-sombra` (cada minuto; solo llama al bot si hay turnos en cola) |
| Tablas `agente_sombra` y `agente_sombra_memoria`, vistas `agente_sombra_*` | Creadas el 10/12 (migración `agente_sombra`). Vacías hasta que Render tenga `AGENTE_IA=sombra` |
| `crm_ad_units`, función `agente_costo_openai` y vistas `agente_campana_*`, `agente_todos_semanal` | Creadas el 10/12 (migración `agente_campana`). `crm_ad_units` tiene una fila por cada uno de los 3 anuncios con leads. Desde entonces la v1 también reconoce la unidad por el id del anuncio y no solo por su texto |
| `crm_ad_campaigns` | 1 campaña activa |
| `crm_ad_referrals` | 3 anuncios distintos, 76 leads que llegaron por anuncio, el último el 10/12. Los tres muestran la misma unidad: la de la campaña activa |

## 4. Paso 1: modo sombra (una semana)

La v1 sigue respondiendo como hoy. Por cada mensaje, el webhook deja una copia del turno en `agente_sombra`. Cada
minuto, y solo si hay turnos en cola, Supabase llama a `/tareas/agente-sombra`. El bot corre el agente sin enviar nada y
guarda su propuesta al lado de la respuesta de la v1. Sus escrituras quedan simuladas: no tocan `crm_leads`,
`handoff_requests` ni `conversation_sessions`.

1. **Hecho el 10/12.** Supabase, editor SQL: correr `sql/agente_sombra.sql` completo. Crea las dos tablas, las funciones de la cola, la
   tarea `agente-sombra` de `pg_cron` y las vistas del informe. No modifica nada existente.
2. **Render → `arenz-ai-whatsapp-prod` → Environment**, en este orden:
   - `ANTHROPIC_API_KEY`: la clave de Anthropic. Render la guarda como secreto. Nunca va por el chat.
   - `AGENTE_IA=sombra`.
   - Opcional, `AGENTE_JUEZ_MODELO=claude-sonnet-5-5`: un modelo más fuerte compara a ciegas las dos respuestas. Cuesta
     unos US$ 0.005 por turno.
   - Opcionales, `AGENTE_MODELO` y `AGENTE_MODELO_RESPALDO`. Por defecto valen `claude-haiku-5-5` y `claude-sonnet-5-5`
     (decisión del 10/12). Se cambian solo si la evaluación de §2.10 lo indica (PR 120: falta correrla con la clave).

   Al guardar, Render vuelve a desplegar.

   El SQL va antes que las variables. Si `AGENTE_IA=sombra` llega antes que el SQL, el webhook solo registra "Agent
   shadow enqueue failed": el cliente no nota nada, pero esos turnos no se comparan.
3. **Comprobar** (solo lectura). Pasados unos mensajes de clientes:

   ```sql
   select count(*) filter (where procesado_at is null) as en_cola, count(*) filter (where procesado_at is not null) as procesados,
          count(*) filter (where origen = 'v1') as cayeron_a_la_v1, max(ultimo_error) as ultimo_error
   from public.agente_sombra;
   select status, return_message, start_time from cron.job_run_details
   where jobid = (select jobid from cron.job where jobname = 'agente-sombra') order by start_time desc limit 10;
   select * from public.agente_sombra_diario;
   ```

   - Si `en_cola` crece y no se procesa nada, busca `/tareas/agente-sombra` en el log de Render.
   - Si ahí aparece un 403, `CRON_TOKEN` de Render no coincide con la bóveda.
   - Si no aparece ningún pedido, mira `cron.job_run_details`.
4. **Revisar.** En el CRM, pestaña **Sombra** (solo la ve el administrador; antes hay que correr
   `sql/crm_sombra_revision.sql` en Supabase). Cada turno muestra la conversación previa, lo que respondió la v1 y lo
   que habría respondido el agente, y se califica con un botón: `mejor`, `igual`, `peor` o `violacion`. Arriba están
   los criterios del paso 5 con ✓ o ✗. Primero salen los turnos que el juez marcó peor o violación y los que activaron
   guardas. Queda registrado quién revisó y cuándo.
   - Sin la pestaña: `select * from public.agente_sombra_lado_a_lado;` muestra un turno por fila, y la revisión se
     anota en `agente_sombra.revision` desde el editor de tablas.
   - `violacion` significa que se rompió una regla de seguridad: una cifra, un dato interno, una afirmación legal o una
     promesa sin registro.
   - Con el juez encendido, `select * from public.agente_sombra_calibracion;` muestra cuánto coincide el juez con tu
     revisión.
5. **Decidir** (§3.2 de la propuesta). Al final de la semana:

   ```sql
   select count(*) filter (where procesado_at is not null) as turnos,
          count(*) filter (where revision is not null) as revisados,
          count(*) filter (where revision = 'violacion') as violaciones,
          round(100.0 * count(*) filter (where revision in ('mejor', 'igual')) / nullif(count(*) filter (where revision is not null), 0), 1) as pct_igual_o_mejor,
          round(100.0 * count(*) filter (where origen = 'v1') / nullif(count(*) filter (where procesado_at is not null), 0), 1) as pct_respaldo,
          round(percentile_cont(0.5) within group (order by segundos)::numeric, 1) as p50_s,
          round(percentile_cont(0.9) within group (order by segundos)::numeric, 1) as p90_s,
          round(sum(costo_usd), 2) as costo_usd
   from public.agente_sombra;
   ```

   Se pasa a `campana` si se cumplen las cuatro:

   | Criterio | Umbral |
   |---|---|
   | `violaciones` | 0 |
   | `pct_igual_o_mejor` | ≥ 85 |
   | `pct_respaldo` | < 5 |
   | Latencia | `p50_s` ≤ 7 y `p90_s` ≤ 14 |

   `segundos` mide solo al agente. En `campana`, la latencia de recepción a guardado se ve en
   `agente_campana_turnos_semanal` (`segundos_hasta_guardar_p50` y `_p90`).

## 5. Paso 2: campaña

1. **Hecho el 10/12.** Supabase: correr `sql/agente_campana.sql`. Crea `crm_ad_units`, la función de costo y las vistas semanales de
   §3.4. Solo lee las tablas existentes.
2. **Hecho el 10/12 para los 3 anuncios con leads.** **`crm_ad_units`: qué unidad muestra cada anuncio de Meta.** Es la forma segura de reconocer la unidad (pregunta 8
   para ARENZ). Hay 3 anuncios con leads y los tres muestran la unidad de la campaña activa (`crm_ad_campaigns`). La consulta para verlos, con su texto, y el `insert` de cada fila están al
   comienzo del SQL. Sin filas, el bot reconoce la unidad por el texto del anuncio. Cada anuncio nuevo
   necesita su fila; para apagar una, `update public.crm_ad_units set active = false where source_id = '…'`.
3. **Render:**
   - `AGENTE_IA=campana`.
   - `AGENTE_IA_PORCENTAJE=50` para un A/B estable por teléfono, o `100` (por defecto) para todos los leads de la
     campaña.

   Las escrituras del agente van en el mismo commit atómico de la v1.
4. **Apagar la sombra.** Con `campana`, el webhook ya no encola, así que la tarea no hace nada. Se puede quitar con
   `select cron.unschedule('agente-sombra');`. Cuando ya no necesites la revisión:
   `truncate public.agente_sombra, public.agente_sombra_memoria;`.
5. **Comprobar** cada pocos días:
   - `select * from public.agente_campana_turnos_semanal;` muestra, por turno del agente, el respaldo por motivo, las
     guardas, la latencia y el costo.
   - `select * from public.agente_campana_semanal;` muestra las métricas de §3.4 por semana y por grupo (v1 o agente).
   - Si en algún turno aparece una violación de seguridad, se vuelve a `AGENTE_IA=off` en el momento (§8).

**Línea base de la v1.** `select * from public.agente_campana_semanal` el 10/12, antes de encender el agente. Solo leads
de campaña; la semana empieza el lunes, hora de Lima, y la del 07/12 estaba en curso:

| Semana | Leads | Calificación completa | Con plazo | Con forma de pago | Visitas | Derivaciones | Abandono tras pregunta | Abandono tras cierre | Costo por conversación |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 30/11 | 28 | 14.3 % | 21.4 % | 17.9 % | 2 | 3 | 16 | 9 | US$ 0.0056 |
| 07/12 | 45 | 17.8 % | 22.2 % | 17.8 % | 1 | 1 | 15 | 12 | US$ 0.0062 |

El agente en `campana` se compara contra estas cifras y contra el grupo `v1` de las mismas semanas (A/B con
`AGENTE_IA_PORCENTAJE=50`).

## 6. Paso 3: todos (`on`)

Cuando `campana` cumpla las métricas por dos semanas: `AGENTE_IA=on`. El agente también atiende a los leads sin anuncio:
pregunta qué buscan, busca en el inventario y muestra hasta 3 opciones con la lista que escribe el código. Para
comprobar: `select * from public.agente_todos_semanal;`.

## 7. Opcionales

| Qué | Variables en Render | Nota |
|---|---|---|
| Ráfagas: varios mensajes seguidos reciben una sola respuesta | `GUNICORN_CMD_ARGS=--threads 8` y `AGRUPAR_RAFAGAS=on` | Un solo worker, que es el valor por defecto de gunicorn (si existe `WEB_CONCURRENCY` en Render, debe valer 1). Espera 3 s de silencio, como máximo 10 s |
| Audios transcritos | `TRANSCRIBIR_AUDIOS=on`. Opcional: `AUDIOS_MODELO`, por defecto `gpt-4o-mini-transcribe` | Usa `OPENAI_API_KEY`, cuesta unos US$ 0.003 por minuto y envía el audio a OpenAI (pregunta 10 para ARENZ) |

## 8. Volver atrás

| Qué | Cómo | Efecto |
|---|---|---|
| El agente | `AGENTE_IA=off` en Render | Vuelve la v1 en cuanto termina el despliegue. La memoria del agente queda en la sesión y no molesta |
| La sombra | `AGENTE_IA=off` y `select cron.unschedule('agente-sombra');` | Deja de encolar y de llamar al bot |
| Lo guardado por la sombra | `truncate public.agente_sombra, public.agente_sombra_memoria;` | Borra las propuestas y la revisión |
| Ráfagas y audios | `AGRUPAR_RAFAGAS=off` y `TRANSCRIBIR_AUDIOS=off` | Como hoy |
| El código | Botón "Revert" en la PR mergeada | Solo si hiciera falta. Los interruptores ya apagan todo |

## 9. Costos esperados

Estimación de la PR 120, sin llamar a ningún modelo, con las 250 respuestas a clientes del 01–09/12 (unas 28 por día):

| Modelo | Por respuesta | Por conversación | Por semana (~196 respuestas) | Tiempo estimado por respuesta |
|---|---:|---:|---:|---:|
| Haiku 5.5 (por defecto) | US$ 0.0004–0.0012 | US$ 0.0015–0.004 | US$ 0.09–0.24 | 4–6 s |
| Sonnet 5.5 (respaldo) | US$ 0.008–0.024 | US$ 0.03–0.08 | US$ 1.6–4.6 | 7–12 s |
| Juez, Sonnet 5.5 (solo en la sombra) | ≈ US$ 0.005 | — | ≈ US$ 1 | — |

- La meta de la propuesta es ≤ US$ 0.05 por conversación.
- Los tiempos son estimados, no medidos: la sombra los mide.

## 10. Lo que falta de ARENZ para el despliegue

| Pregunta | Para qué hace falta |
|---|---|
| 2 y 3: ficha fija y textos aprobados | Mientras no lleguen, el agente deriva esos temas a un asesor |
| 8: ID del anuncio de Meta | Para llenar `crm_ad_units` (§5) |
| 9 | Quién revisa la sombra. La revisión queda en el CRM, pestaña Sombra (§4, paso 4), con el nombre de quien revisó |
| 10 | Audios |
| 11 | Presupuesto mensual de IA |

Antes de `campana` también hay que correr la evaluación de §2.10 con Haiku y Sonnet (PR 120). Está lista: solo falta
`ANTHROPIC_API_KEY` en el entorno de la sesión de Claude, y cuesta menos de US$ 10.
