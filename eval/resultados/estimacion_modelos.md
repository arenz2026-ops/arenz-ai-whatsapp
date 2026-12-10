# Elección del modelo (§2.10) — costo estimado antes de correr

Generado el 2026-12-10 con `python -m eval.agente --estimar` (`AGENTE_IA=campana`). No llamó a ningún modelo: costo de esta estimación, 0 tokens.

- Conversaciones: 68 leads reales (65 de la campaña MVP-UNI407), 250 turnos del cliente. El costo se calcula para los 227 que podría atender el agente (sin audios ni stickers y solo en los leads de la campaña); se midieron 220: con la v1 respondiendo, algunos leads salen del guion y el agente deja de atenderlos.
- Pedido promedio del agente, en tokens de gpt-4.1-mini: 2,861 fijos (instrucciones y herramientas, van a la caché) + 1,451 de conversación (historial y contexto del turno).
- Caracteres por token: 4.347, de 246 observaciones de la v1 medidas igual y comparadas con los tokens que cobró OpenAI ese día. Para Claude se suma entre 20 % y 60 % de tokens (otro tokenizador; el conteo exacto, gratis, sale de `count_tokens` cuando haya clave).
- Escenario bajo: 1.2 llamadas por turno y 250 tokens de salida por llamada en Claude (200 en gpt). Alto: 2.0 llamadas y 700 (400), sin caché en OpenAI.

## Costo de una corrida completa por modelo

| Modelo | US$ (bajo – alto) | US$ por turno | Minutos aprox. |
|---|---:|---:|---:|
| claude-haiku-5-5 | 0.10 – 0.28 | 0.0004 – 0.0012 | 14 – 23 |
| claude-sonnet-5-5 | 1.85 – 5.34 | 0.0081 – 0.0235 | 27 – 45 |
| claude-opus-5-5 | 3.70 – 10.69 | 0.0163 – 0.0471 | 36 – 61 |
| gpt-4.1-mini | 0.31 – 1.14 | 0.0014 – 0.0050 | 14 – 23 |

Tokens del escenario alto:

| Modelo | Entrada | Caché leída | Caché escrita | Salida |
|---|---:|---:|---:|---:|
| claude-haiku-5-5 | 0 | 2,571,925 | 763,076 | 317,800 |
| claude-sonnet-5-5 | 0 | 2,571,925 | 763,076 | 317,800 |
| claude-opus-5-5 | 0 | 2,571,925 | 763,076 | 317,800 |
| gpt-4.1-mini | 2,116,496 | 0 | 0 | 181,600 |

## Límites

- Mide el primer pedido de cada turno con el historial de la línea base; con el agente respondiendo, el historial tiene sus propias respuestas (parecidas en largo).
- Las llamadas por turno y la salida son supuestos: la corrida guarda el uso real de cada llamada.
- Los minutos son una referencia: la latencia real se mide en la corrida (p50 y p90).
