"""Agente IA de la v2 (etapa 2): herramientas, memoria, ficha y adaptador de modelos.

Principio (docs/AGENTE_IA_PROPUESTA.md §2): la IA conversa; el código es dueño de los datos y de los registros.
Toda cifra, dirección o disponibilidad sale de una herramienta de lectura (inventario, anuncio aprobado, tarjeta
saneada o texto aprobado) con su fuente y su estado; las herramientas de escritura validan lo que la IA pide y lo
dejan como acción pendiente que ejecuta el código.

Fase 2: nada de este paquete está conectado al webhook. Las escrituras son simuladas (no tocan Supabase ni WhatsApp)
y el adaptador de modelos solo se prueba con HTTP simulado. app.py no importa este paquete todavía.
"""
