"""La ficha de una unidad, escrita por el código a partir de ficha_unidad y generada una vez.

En la v1 la IA redacta el resumen y las secciones de la ficha cada vez que se envía (app.full_unit_reply), con un
filtro que borra las líneas con cifras. Aquí no interviene la IA: cada línea sale de un dato confirmado (inventario,
anuncio aprobado o tarjeta saneada), un dato por confirmar se dice así y lo que no existe no aparece. El texto se guarda
por unidad y se reutiliza mientras sus datos no cambien (Fichas), así que dos clientes reciben la misma ficha.
"""
import hashlib
import json
import re

from agente.datos import CONFIRMADO, POR_CONFIRMAR
from agente.lectura import VISITA_FUTURA, VISITA_INMEDIATA, ficha_unidad

MAX_DETALLES = 8
MAX_COMUNES = 5
MAX_CERCANIAS = 3


def _valor(dato):
    return dato.get("valor") if isinstance(dato, dict) and dato.get("estado") == CONFIRMADO else None


def _estacionamiento(dato):
    valor = (dato or {}).get("valor")
    if (dato or {}).get("estado") == CONFIRMADO:
        return f"🚗 {valor[:1].upper()}{valor[1:]}"
    if (dato or {}).get("estado") == POR_CONFIRMAR and valor:
        return f"🚗 {valor}"
    return "🚗 Estacionamiento: por confirmar"


def _textos(dato, limite):
    valor = _valor(dato) or []
    return [v["texto"] if isinstance(v, dict) else v for v in valor][:limite]


def armar_ficha(datos):
    """El texto de la ficha para WhatsApp, o None si la unidad no está activa."""
    if not datos.get("encontrada"):
        return None
    proyecto = _valor(datos["proyecto"]) or (_valor(datos["tipo"]) or "departamento").capitalize()
    distrito = _valor(datos["distrito"]) or ""
    partes = []
    cabecera = [f"🏠 DEPARTAMENTO EN VENTA – {proyecto.upper()}" + (f", {distrito.upper()}" if distrito else "")]
    if _valor(datos["precio"]):
        cabecera.append(f"💰 PRECIO DE VENTA: {_valor(datos['precio'])}")
    cabecera.append(_estacionamiento(datos["estacionamiento"]))
    if _valor(datos.get("estacionamiento_cercano")):
        cabecera.append(f"🅿️ {_valor(datos['estacionamiento_cercano'])}")
    partes.append("\n".join(cabecera))

    unidad = ["🏡 CARACTERÍSTICAS DEL DEPARTAMENTO"]
    for clave, etiqueta in (("area", "📐 Área"), ("terraza", "🌿 Terraza"), ("piso", "🏢 Piso"),
                            ("dormitorios", "🛏️ Dormitorios"), ("banos", "🛁 Baños"), ("vista", "🌄 Vista")):
        if _valor(datos[clave]):
            unidad.append(f"{etiqueta}: {_valor(datos[clave])}")
    entrega = datos["entrega"]
    unidad.append("📅 Entrega inmediata" if _valor(entrega) == "inmediata" else
                  f"📅 {_valor(entrega)[:1].upper()}{_valor(entrega)[1:]}" if _valor(entrega) else "📅 Entrega: por confirmar")
    if _valor(datos["amoblado"]):
        unidad.append(f"🛋️ {_valor(datos['amoblado'])[:1].upper()}{_valor(datos['amoblado'])[1:]}")
    if _valor(datos["mantenimiento"]):
        unidad.append(f"💧 {_valor(datos['mantenimiento'])}")
    partes.append("\n".join(unidad))

    detalles = _textos(datos["caracteristicas"], MAX_DETALLES)
    if detalles:
        partes.append("\n".join(["✨ DETALLES"] + [f"• {d}" for d in detalles]))

    edificio = []
    if _valor(datos["antiguedad"]):
        edificio.append(f"• Antigüedad: {_valor(datos['antiguedad'])}")
    if _valor(datos["pisos_del_edificio"]):
        edificio.append(f"• Edificio de {_valor(datos['pisos_del_edificio'])} pisos")
    if _valor(datos["ascensor"]):
        edificio.append(f"• {_valor(datos['ascensor'])[:1].upper()}{_valor(datos['ascensor'])[1:]}")
    edificio += [f"• {c}" for c in _textos(datos["areas_comunes"], MAX_COMUNES)]
    if edificio:
        partes.append("\n".join(["🏢 EL EDIFICIO"] + edificio))

    ubicacion = []
    if _valor(datos["direccion"]):
        ubicacion.append(f"• {_valor(datos['direccion'])}")
    ubicacion += [f"• Cerca de: {c}" for c in _textos(datos["cercanias"], MAX_CERCANIAS)
                  if not DIRECCION_PROPIA.search(c)]
    if _valor(datos["mapa"]):
        ubicacion.append(f"• Mapa: {_valor(datos['mapa'])}")
    if ubicacion:
        partes.append("\n".join(["📍 UBICACIÓN"] + ubicacion))

    partes.append(VISITA_INMEDIATA if _valor(entrega) == "inmediata" else VISITA_FUTURA)
    texto = "\n\n".join(partes) + f"\n\nRef. {datos['referencia']}"
    # El aviso general va al final, después de la pregunta de cierre, como en la v1.
    if _valor(datos["aviso"]):
        texto += f"\n\n{_valor(datos['aviso'])}"
    return texto


# En algunas tarjetas la dirección de la unidad aparece otra vez entre los lugares cercanos ("Dpto. C-407…").
DIRECCION_PROPIA = re.compile(r"\b(?:dpto|depto|departamento)\b\.?", re.IGNORECASE)


def sin_pregunta_de_cierre(texto):
    """La ficha sin su pregunta de cierre (la de la visita o la de planos y brochure). Para cuando el cliente ya pidió
    la visita: la pregunta del turno es la del agente, con la hora que propone."""
    for cierre in (VISITA_INMEDIATA, VISITA_FUTURA):
        texto = (texto or "").replace(f"\n\n{cierre}", "", 1)
    return texto


def huella(datos):
    """Identifica el contenido de la ficha: si cambia un dato (precio, aviso, tarjeta…), cambia la huella."""
    return hashlib.sha256(json.dumps(datos, sort_keys=True, ensure_ascii=False, default=str).encode()).hexdigest()[:16]


class Fichas:
    """Fichas generadas una vez por unidad. `almacen` es un dict {referencia: {huella, texto}}; en producción será una
    tabla (fase 4)."""

    def __init__(self, inventario, almacen=None):
        self.inventario = inventario
        self.almacen = {} if almacen is None else almacen
        self.generadas = 0

    def ficha(self, referencia):
        datos = ficha_unidad(self.inventario, referencia)
        if not datos.get("encontrada"):
            return None
        marca = huella(datos)
        guardada = self.almacen.get(referencia)
        if guardada and guardada.get("huella") == marca:
            return guardada["texto"]
        texto = armar_ficha(datos)
        self.almacen[referencia] = {"huella": marca, "texto": texto}
        self.generadas += 1
        return texto
