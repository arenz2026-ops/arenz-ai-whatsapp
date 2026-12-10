"""Agente IA de la v2 (etapa 2): herramientas, memoria, ficha, adaptador de modelos, bucle y modo sombra.

Principio (docs/AGENTE_IA_PROPUESTA.md §2): la IA conversa; el código es dueño de los datos y de los registros.
Toda cifra, dirección o disponibilidad sale de una herramienta de lectura (inventario, anuncio aprobado, tarjeta
saneada o texto aprobado) con su fuente y su estado; las herramientas de escritura validan lo que la IA pide y lo
dejan como acción pendiente que ejecuta el código.

Fase 4: app.py importa este paquete solo con AGENTE_IA distinto de off, y solo en modo sombra (agente/sombra.py): la
v1 responde, el agente propone aparte y sus escrituras quedan simuladas (no tocan Supabase ni WhatsApp).
"""
