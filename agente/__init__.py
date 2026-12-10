"""Agente IA de la v2 (etapa 2): herramientas, memoria, ficha, adaptador de modelos, bucle y modo sombra.

Principio (docs/AGENTE_IA_PROPUESTA.md §2): la IA conversa; el código es dueño de los datos y de los registros.
Toda cifra, dirección o disponibilidad sale de una herramienta de lectura (inventario, anuncio aprobado, tarjeta
saneada o texto aprobado) con su fuente y su estado; las herramientas de escritura validan lo que la IA pide y lo
dejan como acción pendiente que ejecuta el código.

app.py importa este paquete solo con AGENTE_IA distinto de off. Con sombra (fase 4, agente/sombra.py) la v1 responde,
el agente propone aparte y sus escrituras quedan simuladas; con AGENTE_JUEZ_MODELO un juez compara a ciegas las dos
respuestas (agente/juez.py). Con campana (fase 5, agente/campana.py) el agente responde
a los leads de las unidades con campaña activa y el webhook guarda sus escrituras en el commit atómico de la v1; si el
agente no puede (sin modelo, error, tiempo, guardas), responde la v1. Con on (fase 6, agente/busqueda.py) atiende
además a todos los leads del grupo del A/B: busca en el inventario con lo que dijo el cliente y el código escribe la
lista de opciones.
"""
