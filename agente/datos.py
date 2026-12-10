"""La forma única de lo que devuelven las herramientas de lectura: {valor, fuente, estado}.

- confirmado: el dato existe en una fuente que puede llegar al cliente (inventario, anuncio aprobado, tarjeta saneada o
  texto aprobado) y la IA puede decirlo tal cual.
- por_confirmar: hay algo, pero no alcanza para afirmarlo (p. ej. estacionamiento sin cantidad); la IA lo dice así y
  ofrece un asesor.
- sin_dato: no existe; la IA dice que no lo tiene y ofrece un asesor. Nunca lo completa.
"""
import os

CONFIRMADO, POR_CONFIRMAR, SIN_DATO = "confirmado", "por_confirmar", "sin_dato"
ESTADOS = (CONFIRMADO, POR_CONFIRMAR, SIN_DATO)

# Fuentes que pueden llegar al cliente. Los comentarios internos de la tarjeta, sus titulares, contactos y precios de
# cierre no son una fuente: el saneamiento los descarta antes (agente/tarjeta.py).
INVENTARIO = "inventario"        # inventory_properties (columnas públicas) y su media aprobada
ANUNCIO = "anuncio"              # inventory_ad_facts: textos del anuncio aprobados por ARENZ
TARJETA = "tarjeta"              # descripción pública de la tarjeta de Trello, saneada
TEXTO_APROBADO = "texto_aprobado"  # respuestas fijas que ya usa la v1 en producción
CAMPANA = "campana"              # crm_ad_campaigns
MEMORIA = "memoria"              # lo que el código guardó en la conversación

MARCA = os.getenv("COMMERCIAL_BRAND", "CREENZIA Inversiones")
ASISTENTE = os.getenv("ASSISTANT_NAME", "Cecilia")


def confirmado(valor, fuente):
    return {"valor": valor, "fuente": fuente, "estado": CONFIRMADO}


def por_confirmar(fuente, valor=None):
    return {"valor": valor, "fuente": fuente, "estado": POR_CONFIRMAR}


def sin_dato():
    return {"valor": None, "fuente": None, "estado": SIN_DATO}


def precio(monto, moneda):
    """El mismo formato que la v1 (app.format_price): 'S/ 289,460', 'US$ 190,288', 'S/ 465,070.87'."""
    simbolo = {"PEN": "S/", "USD": "US$"}.get(moneda, moneda or "")
    valor = float(monto)
    numero = f"{valor:,.0f}" if round(valor, 2).is_integer() else f"{valor:,.2f}"
    return f"{simbolo} {numero}".strip()


def numero(valor):
    """72.9 -> '72.9', 3.0 -> '3'."""
    return f"{float(valor):g}"
