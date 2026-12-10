"""Cobertura de los datos que piden los clientes (docs/AGENTE_IA_PROPUESTA.md §1.2): para cada tema, si las
herramientas de lectura lo tienen confirmado, por confirmar o sin dato para una unidad.

Un tema sin dato no es un error del agente: es un dato que falta en el inventario, en el anuncio o en la tarjeta, y que
hoy obliga a derivar al asesor. La tabla sirve para completarlos.
"""
import re

from agente import lectura
from agente.datos import CONFIRMADO, SIN_DATO

# Tema del cliente -> campo de ficha_unidad, o (campo, patrón) para buscarlo entre las características.
TEMAS = (
    ("precio", "precio"),
    ("piso", "piso"),
    ("ubicación", "direccion"),
    ("cochera", "estacionamiento"),
    ("metraje", "area"),
    ("antigüedad", "antiguedad"),
    ("mantenimiento", "mantenimiento"),
    ("ascensor (piso alto)", "ascensor"),
    ("áreas comunes", "areas_comunes"),
    ("cocina", ("caracteristicas", r"cocina")),
    ("dormitorio principal", ("caracteristicas", r"dormitorio principal|habitaci[oó]n principal|ba[nñ]o propio|suite")),
    ("clósets", ("caracteristicas", r"cl[oó]set|armario|ropero")),
    ("ventilación e iluminación", ("caracteristicas", r"ventilaci|iluminaci|ventana|luz natural")),
    ("remodelación", ("caracteristicas", r"remodel")),
    ("financiamiento", "financiamiento"),
    ("cuota inicial", "respuesta_aprobada:cuota_inicial"),
)


def cobertura(inventario, referencia):
    """[(tema, estado, fuente)] para la unidad."""
    ficha = lectura.ficha_unidad(inventario, referencia)
    filas = []
    for tema, campo in TEMAS:
        if isinstance(campo, tuple):
            nombre, patron = campo
            valores = (ficha.get(nombre) or {}).get("valor") or []
            hallado = next((v for v in valores if re.search(patron, v["texto"], re.IGNORECASE)), None)
            filas.append((tema, CONFIRMADO if hallado else SIN_DATO, hallado["fuente"] if hallado else None))
        elif campo.startswith("respuesta_aprobada:"):
            texto = lectura.respuesta_aprobada(inventario, campo.split(":", 1)[1], referencia)["texto"]
            filas.append((tema, texto["estado"], texto["fuente"]))
        else:
            dato = ficha.get(campo) or {}
            filas.append((tema, dato.get("estado", SIN_DATO), dato.get("fuente")))
    return filas
