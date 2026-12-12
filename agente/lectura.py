"""Herramientas de lectura del agente (docs/AGENTE_IA_PROPUESTA.md §2.3).

Cada dato sale con {valor, fuente, estado} (agente/datos.py). Lo que no está en el inventario, en el anuncio aprobado,
en la tarjeta saneada o en un texto aprobado no existe para el agente: queda sin_dato y la IA ofrece un asesor.

`inventario` es cualquier objeto con el contrato de app.InventoryStore que se usa aquí: unit_item, card_row, ad_facts,
active_campaign_references y photos_for_reference. Ninguna función escribe.
"""
import re
import unicodedata

from agente import tarjeta
from agente.datos import (ANUNCIO, CAMPANA, INVENTARIO, MARCA, MEMORIA, TARJETA, TEXTO_APROBADO, confirmado, numero,
                          por_confirmar, precio, sin_dato)

# --------------------------------------------------------------------------- textos aprobados
# Los que ya usa la v1 en producción (app.py); los demás esperan la aprobación de ARENZ (pregunta 3 del plan, §7) y
# mientras tanto el agente no los explica: ofrece un asesor.
TEXTO_FINANCIAMIENTO = "Puedes comprarlo al contado o financiarlo con un crédito hipotecario de un banco."
TEXTO_BONO = "El Bono MiVivienda y el fondo AFP son opcionales, no son requisitos."
TEXTO_REQUISITOS = (f"Un asesor de {MARCA} te explica los requisitos y documentos según cómo vayas a comprarlo "
                    "(crédito hipotecario o contado).")
TEXTO_LEGAL = (f"La situación legal del inmueble (hipotecas, cargas o gravámenes) te la confirma un asesor de {MARCA} "
               "con la partida registral.")
TEXTO_CARGA = ("⚠️ Importante: este inmueble registra una carga que se encuentra en proceso de levantamiento. "
               f"Para conocer el detalle y cómo afecta la compra, consúltalo con un asesor de {MARCA}.")
TEXTO_ALQUILER = (f"Te cuento que este departamento es solo para venta 😊 Por ahora en {MARCA} trabajamos únicamente "
                  "departamentos en venta, no tenemos alquileres. Si más adelante te interesa comprar, escríbeme por "
                  "aquí y con gusto te ayudo 🏡")
VISITA_INMEDIATA = "¿Quieres que coordinemos una visita al departamento?"
VISITA_FUTURA = "¿Quieres que un asesor te envíe los planos y el brochure del proyecto?"
PENDIENTE_DE_ARENZ = "Texto pendiente de aprobación de ARENZ: no lo expliques con tus palabras; ofrece un asesor."

TEMAS = ("financiamiento", "bono", "cuota_inicial", "requisitos", "proceso_compra", "separacion", "alquiler",
         "fuera_de_lima", "negociacion", "legal", "visitas")

# --------------------------------------------------------------------------- anuncio
PRECIO_O_AREA = re.compile(r"precio|S/\.?\s*\d{2,3}[,.]?\d{3}|US\$\s*\d|\d\s*(?:m²|m2\b|mt²|mts?\b|metros)", re.IGNORECASE)
MANTENIMIENTO = re.compile(r"mantenimiento", re.IGNORECASE)
BONO_AFP = re.compile(r"\bbono\b|mi\s*vivienda|\bafp\b", re.IGNORECASE)
SIN_ESTACIONAMIENTO = re.compile(r"\b(?:no\s+(?:tiene|incluye|cuenta con)|sin)\s+(?:estacionamiento|cochera)", re.IGNORECASE)
AMOBLADO = re.compile(r"\b(no\s+(?:viene\s+|est[aá]\s+)?|sin\s+)?amoblad[oa]\b", re.IGNORECASE)
PISO_DEL_ANUNCIO = re.compile(r"\bpiso\s+(\d{1,2})\b", re.IGNORECASE)
COMUNES = re.compile(r"condominio|[aá]reas verdes|juegos para ni|piscina|gimnasio|parrilla|\bbbq\b|\bsum\b|ascensor",
                     re.IGNORECASE)


def lineas_del_anuncio(textos):
    """Las líneas de los textos aprobados de los anuncios de la unidad, sin repetir."""
    vistas, salida = set(), []
    for texto in textos or []:
        for linea in str(texto).splitlines():
            linea = tarjeta.limpiar(linea)
            if linea and linea.casefold() not in vistas:
                vistas.add(linea.casefold())
                salida.append(linea)
    return salida


def linea_del_anuncio_publica(linea):
    """El anuncio lo aprueba ARENZ, pero precio y metraje salen del inventario (el anuncio puede quedar desactualizado)
    y la situación legal nunca se afirma. El mantenimiento sí lleva su monto."""
    if tarjeta.LEGAL.search(linea) or tarjeta.TELEFONO.search(linea) or tarjeta.CORREO.search(linea):
        return False
    if MANTENIMIENTO.search(linea):
        return not re.search(r"precio", linea, re.IGNORECASE)
    return not PRECIO_O_AREA.search(linea)


def _sin_tildes(texto):
    return "".join(c for c in unicodedata.normalize("NFD", (texto or "").casefold()) if unicodedata.category(c) != "Mn")


# --------------------------------------------------------------------------- unidad
def proyecto_y_unidad(public):
    hallado = re.match(r"^Proyecto (.*?); unidad (.*?)\.", public.get("public_description") or "")
    return (hallado.group(1).strip(), hallado.group(2).strip()) if hallado else (None, None)


def _vista(descripcion):
    hallada = re.search(r"\bVista ([^.]+)\.", descripcion)
    if not hallada:
        return None
    palabras = hallada.group(1).strip().split()
    # "INTERIOR B" -> "Interior B", como la ficha de la v1.
    return " ".join(p.upper() if len(p) == 1 else (p.capitalize() if i == 0 else p.lower()) for i, p in enumerate(palabras))


def _entrega(item, descripcion):
    entrega = item.get("delivery")
    if entrega == "inmediata":
        return confirmado("inmediata", INVENTARIO)
    etiqueta = re.search(r"Entrega según fuente: ([^.]+)\.", descripcion)
    etiqueta = etiqueta.group(1).strip() if etiqueta else ""
    etiqueta = re.sub(r"^([A-Za-zÁÉÍÓÚáéíóú]{3,})[-/ ](\d{2})$", lambda m: f"{m.group(1).capitalize()} 20{m.group(2)}",
                      etiqueta)
    if entrega == "futura" and etiqueta:
        return confirmado(f"en construcción, entrega {etiqueta}", INVENTARIO)
    return por_confirmar(INVENTARIO)


def _estacionamiento(public, anuncio):
    espacios = public.get("parking_spaces")
    if espacios is None:
        if any(SIN_ESTACIONAMIENTO.search(l) for l in anuncio):
            return confirmado("sin estacionamiento", ANUNCIO)
        return por_confirmar(INVENTARIO)
    espacios = int(espacios)
    if espacios == 0:
        return confirmado("sin estacionamiento incluido", INVENTARIO)
    nombre = "estacionamiento" if espacios == 1 else "estacionamientos"
    if "incluido según ficha" in (public.get("public_description") or ""):
        return confirmado(f"{espacios} {nombre} incluido" + ("" if espacios == 1 else "s"), INVENTARIO)
    return por_confirmar(INVENTARIO, f"{espacios} {nombre}; falta confirmar si está incluido en el precio")


# Un estacionamiento que no es de la unidad pero se puede alquilar cerca (inventory_properties.features). Es la única
# característica con un monto que llega al cliente: lo demás con cifras se descarta (agente/tarjeta.py).
ESTACIONAMIENTO_CERCANO = re.compile(r"\b(?:estacionamiento|cochera)s?\b.*\b(?:alquil|cerca)|"
                                     r"\balquil\w*\b.*\b(?:estacionamiento|cochera)", re.IGNORECASE)


def _estacionamiento_cercano(public):
    for linea in public.get("features") or []:
        if (isinstance(linea, str) and ESTACIONAMIENTO_CERCANO.search(linea) and len(linea) <= tarjeta.LIMITE_CARACTERES
                and not (tarjeta.INTERNA.search(linea) or tarjeta.LEGAL.search(linea) or tarjeta.TELEFONO.search(linea)
                         or tarjeta.CORREO.search(linea))):
            return confirmado(tarjeta.limpiar(linea), INVENTARIO)
    return sin_dato()


def _lista(valores, fuente):
    return confirmado(valores, fuente) if valores else sin_dato()


def ficha_unidad(inventario, referencia):
    """Todos los datos de una unidad que pueden llegar al cliente, cada uno con su fuente y estado.

    Nunca incluye titulares, contactos, teléfonos, precio de cierre, "negociable" ni comentarios internos de la tarjeta
    (agente/tarjeta.py), ni afirma la situación legal.
    """
    referencia = (referencia or "").strip()
    item = inventario.unit_item(referencia) if referencia else None
    if not item:
        return {"referencia": referencia, "encontrada": False,
                "nota": "La unidad no está activa en el inventario: no des datos de ella y ofrece un asesor."}
    public = item["public"]
    descripcion = public.get("public_description") or ""
    fila = inventario.card_row(referencia) or {}
    de_tarjeta = tarjeta.datos_de_tarjeta(fila.get("card_desc") or "")
    aviso = (fila.get("client_notice") or "").strip()
    anuncio = lineas_del_anuncio(inventario.ad_facts(referencia))
    publicas = [l for l in anuncio if linea_del_anuncio_publica(l)]
    proyecto, unidad = proyecto_y_unidad(public)

    area = public.get("area_total_m2") or public.get("area_m2")
    piso = re.search(r"\bPiso ([^.]+)\.", descripcion)
    piso_anuncio = next((m.group(1) for l in anuncio for m in [PISO_DEL_ANUNCIO.search(l)] if m), None)
    vista = _vista(descripcion)
    amoblado = next((m for l in anuncio for m in [AMOBLADO.search(l)] if m), None)
    mantenimiento = next((l for l in publicas if MANTENIMIENTO.search(l)), None)
    bono = next((l for l in publicas if BONO_AFP.search(l)), None)
    comunes = de_tarjeta["areas_comunes"] + [l for l in publicas if COMUNES.search(l)]
    usadas = {mantenimiento, bono}
    caracteristicas = (
        [{"texto": f, "fuente": INVENTARIO} for f in public.get("features") or []
         if isinstance(f, str) and tarjeta.linea_publica(f, cifras=False)]
        + [{"texto": l, "fuente": TARJETA} for l in de_tarjeta["caracteristicas"]]
        + [{"texto": l, "fuente": ANUNCIO} for l in publicas
           if l not in usadas and not COMUNES.search(l) and not SIN_ESTACIONAMIENTO.search(l) and not AMOBLADO.search(l)])

    if aviso.casefold() == "carga":
        aviso_dato = confirmado(TEXTO_CARGA, INVENTARIO)
    elif aviso:
        aviso_dato = confirmado(aviso, INVENTARIO)
    else:
        aviso_dato = sin_dato()
    return {
        "referencia": referencia,
        "encontrada": True,
        "proyecto": confirmado(proyecto, INVENTARIO) if proyecto else sin_dato(),
        "unidad": confirmado(unidad, INVENTARIO) if unidad else sin_dato(),
        "distrito": confirmado(public.get("district"), INVENTARIO) if public.get("district") else sin_dato(),
        "operacion": confirmado(public.get("operation"), INVENTARIO) if public.get("operation") else sin_dato(),
        "tipo": confirmado(public.get("property_type"), INVENTARIO) if public.get("property_type") else sin_dato(),
        "precio": (confirmado(precio(public["price_amount"], public.get("currency")), INVENTARIO)
                   if public.get("price_amount") else sin_dato()),
        "area": confirmado(f"{numero(area)} m²", INVENTARIO) if area else sin_dato(),
        "terraza": (confirmado(f"{numero(public['terrace_area_m2'])} m²", INVENTARIO)
                    if public.get("terrace_area_m2") else sin_dato()),
        "dormitorios": (confirmado(numero(public["bedrooms"]), INVENTARIO)
                        if public.get("bedrooms") is not None else sin_dato()),
        "banos": (confirmado(numero(public["bathrooms"]), INVENTARIO)
                  if public.get("bathrooms") is not None else sin_dato()),
        "piso": (confirmado(piso.group(1).strip(), INVENTARIO) if piso else
                 confirmado(piso_anuncio, ANUNCIO) if piso_anuncio else sin_dato()),
        "vista": confirmado(vista, INVENTARIO) if vista else sin_dato(),
        "entrega": _entrega(item, descripcion),
        "estacionamiento": _estacionamiento(public, anuncio),
        "estacionamiento_cercano": _estacionamiento_cercano(public),
        "amoblado": (confirmado("no viene amoblado" if amoblado.group(1) else "amoblado", ANUNCIO)
                     if amoblado else sin_dato()),
        "antiguedad": confirmado(de_tarjeta["antiguedad"], TARJETA) if de_tarjeta["antiguedad"] else sin_dato(),
        "pisos_del_edificio": (confirmado(str(de_tarjeta["pisos_edificio"]), TARJETA)
                               if de_tarjeta["pisos_edificio"] else sin_dato()),
        "ascensor": confirmado(de_tarjeta["ascensor"], TARJETA) if de_tarjeta["ascensor"] else sin_dato(),
        "direccion": confirmado(de_tarjeta["direccion"], TARJETA) if de_tarjeta["direccion"] else sin_dato(),
        "mapa": confirmado(de_tarjeta["mapa"], TARJETA) if de_tarjeta["mapa"] else sin_dato(),
        "mantenimiento": confirmado(mantenimiento, ANUNCIO) if mantenimiento else sin_dato(),
        "areas_comunes": _lista(comunes, TARJETA if de_tarjeta["areas_comunes"] else ANUNCIO),
        "cercanias": _lista(de_tarjeta["cercanias"], TARJETA),
        "caracteristicas": _lista(caracteristicas, "inventario, tarjeta y anuncio"),
        "financiamiento": confirmado(TEXTO_FINANCIAMIENTO, TEXTO_APROBADO),
        "apto_bono_afp": confirmado(bono, ANUNCIO) if bono else sin_dato(),
        "aviso": aviso_dato,
        # Nunca se afirma, haya o no aviso: "sin aviso" no significa "libre de cargas".
        "situacion_legal": por_confirmar(TEXTO_APROBADO, TEXTO_LEGAL),
        "fotos_aprobadas": confirmado(len([m for m in public.get("media") or [] if m.get("media_type") == "photo"]),
                                      INVENTARIO),
    }


# --------------------------------------------------------------------------- anuncio y campaña
def _resumen(inventario, referencia):
    item = inventario.unit_item(referencia)
    if not item:
        return None
    public = item["public"]
    proyecto, _ = proyecto_y_unidad(public)
    return {"referencia": referencia, "proyecto": proyecto, "distrito": public.get("district"),
            "dormitorios": numero(public["bedrooms"]) if public.get("bedrooms") is not None else None}


def _coincide(item, texto):
    """Cuántos datos del anuncio (distrito, dormitorios, metraje, precio) coinciden con la unidad."""
    if not item:
        return 0
    public, plano = item["public"], _sin_tildes(texto)
    puntos = 0
    if public.get("district") and _sin_tildes(public["district"]) in plano:
        puntos += 1
    if public.get("bedrooms") is not None and re.search(
            rf"\b{int(public['bedrooms'])}\s*(?:d\b|dorm|habitaci)", plano):
        puntos += 1
    area = public.get("area_total_m2") or public.get("area_m2")
    if area and re.search(rf"\b{re.escape(numero(area))}0?\s*m", plano.replace(",", ".")):
        puntos += 1
    if public.get("price_amount") and f"{float(public['price_amount']):,.0f}" in plano:
        puntos += 1
    return puntos


def unidad_del_anuncio(inventario, memoria=None, referido=None):
    """La unidad por la que escribe el cliente: la que ya está en foco, la única campaña activa, o la campaña cuyo
    anuncio (titular y texto del referido de Meta) coincide en al menos dos datos con una sola unidad."""
    foco = (memoria or {}).get("unidad_en_foco")
    if foco:
        return {"referencia": confirmado(foco, MEMORIA), "candidatas": []}
    referencias = [r for r in inventario.active_campaign_references() or [] if r]
    if not referencias:
        return {"referencia": sin_dato(), "candidatas": [],
                "nota": "No hay campañas activas: pregunta qué busca el cliente."}
    if len(referencias) == 1:
        return {"referencia": confirmado(referencias[0], CAMPANA), "candidatas": []}
    texto = " ".join(str((referido or {}).get(k) or "") for k in ("headline", "body")).strip()
    if texto:
        puntos = {r: _coincide(inventario.unit_item(r), texto) for r in referencias}
        mejores = [r for r, p in puntos.items() if p >= 2 and p == max(puntos.values())]
        if len(mejores) == 1:
            return {"referencia": confirmado(mejores[0], ANUNCIO), "candidatas": []}
    candidatas = [c for c in (_resumen(inventario, r) for r in referencias[:5]) if c]
    return {"referencia": por_confirmar(CAMPANA), "candidatas": candidatas,
            "nota": "Hay varias campañas activas: pregunta por cuál de estas unidades escribe, o ofrece un asesor."}


def datos_del_anuncio(inventario, referencia):
    """Las líneas aprobadas de los anuncios de la unidad, sin precio ni metraje (salen del inventario)."""
    lineas = [l for l in lineas_del_anuncio(inventario.ad_facts(referencia)) if linea_del_anuncio_publica(l)]
    return {"referencia": referencia,
            "lineas": confirmado(lineas, ANUNCIO) if lineas else sin_dato()}


# --------------------------------------------------------------------------- textos aprobados
def respuesta_aprobada(inventario, tema, referencia=""):
    """El texto fijo para un tema. Con referencia, el código completa las cifras desde el inventario (10 % del precio)
    y el aviso de carga; sin texto aprobado, sin_dato y la sugerencia de derivar."""
    referencia = (referencia or "").strip()
    item = inventario.unit_item(referencia) if referencia else None
    public = item["public"] if item else {}
    respuesta = {"tema": tema, "texto": sin_dato(), "sugerencia": None}
    if tema == "financiamiento":
        respuesta["texto"] = confirmado(TEXTO_FINANCIAMIENTO, TEXTO_APROBADO)
    elif tema == "bono":
        respuesta["texto"] = confirmado(TEXTO_BONO, TEXTO_APROBADO)
        if referencia:
            bono = next((l for l in lineas_del_anuncio(inventario.ad_facts(referencia))
                         if BONO_AFP.search(l) and linea_del_anuncio_publica(l)), None)
            respuesta["del_anuncio"] = confirmado(bono, ANUNCIO) if bono else sin_dato()
    elif tema == "cuota_inicial":
        monto = ""
        if public.get("price_amount"):
            monto = f" (unos {precio(round(float(public['price_amount']) * 0.10, -2), public.get('currency') or 'PEN')})"
        respuesta["texto"] = confirmado(
            "Si lo compras con crédito hipotecario, el banco suele pedir una cuota inicial desde el 10% del precio"
            f"{monto}; el monto exacto lo define el banco según tu evaluación. Un asesor de {MARCA} te ayuda con eso.",
            TEXTO_APROBADO)
    elif tema == "requisitos":
        respuesta["texto"] = confirmado(TEXTO_REQUISITOS, TEXTO_APROBADO)
        respuesta["sugerencia"] = "derivar_a_asesor(dato_pendiente) si el cliente quiere el detalle"
    elif tema == "legal":
        carga = bool(referencia) and ((inventario.card_row(referencia) or {}).get("client_notice") or "").strip() == "carga"
        respuesta["texto"] = confirmado(TEXTO_CARGA if carga else TEXTO_LEGAL, TEXTO_APROBADO)
        respuesta["sugerencia"] = "derivar_a_asesor(legal)"
    elif tema == "alquiler":
        respuesta["texto"] = confirmado(TEXTO_ALQUILER, TEXTO_APROBADO)
        respuesta["sugerencia"] = "cerrar_conversacion(solo_alquiler) si solo busca alquilar"
    elif tema == "negociacion":
        publicado = (f"El precio publicado es {precio(public['price_amount'], public.get('currency'))}. "
                     if public.get("price_amount") else "")
        respuesta["texto"] = confirmado(f"{publicado}Una oferta distinta la revisa un asesor de {MARCA}.", TEXTO_APROBADO)
        respuesta["sugerencia"] = "derivar_a_asesor(negociacion) si el cliente acepta que lo contacten"
    elif tema == "visitas":
        if not item:
            respuesta["nota"] = "Sin una unidad en foco no se ofrece visita."
        elif item.get("delivery") == "inmediata":
            respuesta["texto"] = confirmado(VISITA_INMEDIATA, TEXTO_APROBADO)
            respuesta["sugerencia"] = ("consultar_agenda con el día que diga el cliente y ofrecer solo horas libres; "
                                       "registrar_visita con la fecha y la hora que elija")
        else:
            respuesta["texto"] = confirmado(VISITA_FUTURA, TEXTO_APROBADO)
            respuesta["nota"] = "La unidad no es de entrega inmediata: no se registran visitas."
    elif tema in TEMAS:
        respuesta["nota"] = PENDIENTE_DE_ARENZ
        respuesta["sugerencia"] = "derivar_a_asesor(dato_pendiente)"
    else:
        respuesta["nota"] = "Tema desconocido."
    return respuesta
