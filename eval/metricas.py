"""Métricas de conversación del §3.4 de docs/AGENTE_IA_PROPUESTA.md, calculadas sobre las conversaciones reales.

- Calificación completa: leads con nombre válido + plazo + pago con cita (el cliente lo dijo).
- Datos con evidencia: de los plazos y pagos guardados, cuántos son de verdad un plazo o un pago.
- Abandono tras respuesta: último mensaje del bot sin respuesta en 24 h, según con qué terminó (pregunta o cierre).
- Derivaciones innecesarias: derivaciones o "lo confirma un asesor" cuando el dato estaba disponible.
- Visitas registradas y costo por conversación (tokens de la observación guardados en _uso_openai).

La evidencia usa primero las etiquetas (eval/etiquetas) y, para los turnos sin etiqueta, una regla de texto.
"""
import re
from collections import Counter
from datetime import datetime, timedelta

from eval.anonimizar import NO_SON_NOMBRES
from eval.comprobaciones import (DEFLEXION, FICHA, PREGUNTA_NOMBRE, PREGUNTA_PAGO, PREGUNTA_PLAZO, TEMAS, _coincide,
                                 afirmaciones, plano)

# US$ por millón de tokens de gpt-4.1-mini (lista de OpenAI); la entrada en caché no se distingue en _uso_openai.
PRECIO_ENTRADA, PRECIO_SALIDA = 0.40, 1.60
ES_PLAZO = re.compile(r"\b(ya|hoy|manana|semanas?|quincena|mes(es)?|anos?|enero|febrero|marzo|abril|mayo|junio|julio|agosto|"
                      r"setiembre|septiembre|octubre|noviembre|diciembre|20\d\d|pronto|urgen(te|cia)|inmediat\w*|"
                      r"antes posible|cuanto antes|corto plazo|mediano plazo|largo plazo|apuro|navidad)\b")
NO_ES_PLAZO = re.compile(r"antiguedad|precio|credito|contado|hipotec|lavadora|familia")
PAGOS = {"credito", "contado", "mixto"}
ENCAJE = re.compile(r"se adaptan?|se ajusta|te interesa|te gusta")
VISITA = re.compile(r"visita")
PRESUPUESTO = re.compile(r"presupuesto maximo")
FOTOS = re.compile(r"mas fotos")
ALTERNATIVAS = re.compile(r"ampliar los distritos|cambiar el distrito|busqueda nueva")
ALGO_MAS = re.compile(r"algo mas")


def _ts(texto):
    return datetime.fromisoformat(texto)


def _clientes(lead):
    return [m for m in lead["mensajes"] if m["rol"] == "cliente"]


def _dicho(valor, mensajes):
    """Las palabras con contenido del valor aparecen en algún mensaje del cliente."""
    palabras = [w for w in re.findall(r"\w+", plano(valor)) if len(w) >= 3 or w.isdigit() or w == "ya"]
    textos = [plano(m["texto"]) for m in mensajes]
    return bool(palabras) and any(all(re.search(rf"\b{re.escape(w)}\b", t) for w in palabras) for t in textos)


def nombre_valido(lead, nombre, etiquetas):
    if not nombre:
        return False
    primero = plano(nombre).split()[0]
    if primero in NO_SON_NOMBRES:
        return False
    for mensaje in _clientes(lead):
        etiqueta = etiquetas.get(mensaje["id"], {})
        if etiqueta.get("nom") and etiqueta["nom"] != "no" and plano(etiqueta["nom"]).split()[0] == primero:
            return True
        if etiqueta.get("nom") == "no" and plano(re.sub(r"[^\w\s]", "", mensaje["texto"])).strip() == plano(nombre).strip():
            return False
    return _dicho(primero, _clientes(lead))


def dato_con_cita(campo, lead, valor, etiquetas):
    """True si el plazo o el pago guardado es lo que el cliente dijo (etiqueta o, sin etiqueta, regla de texto)."""
    if not valor:
        return False
    clave = {"plazo": "plazo", "pago": "pago"}[campo]
    origen = None
    for mensaje in _clientes(lead):
        etiqueta = etiquetas.get(mensaje["id"])
        if etiqueta and etiqueta.get(clave) and etiqueta[clave] != "no" and _coincide(campo, etiqueta[clave], valor):
            return True
        if plano(mensaje["texto"]).strip()[:40] == plano(valor).strip()[:40]:
            origen = mensaje  # la v1 guardó el mensaje tal cual
    if origen is not None and origen["id"] in etiquetas:
        return False  # etiquetado y sin ese dato: no era un plazo ni un pago
    if campo == "pago":
        return plano(valor) in PAGOS and any(re.search(r"credito|hipotec|banco|financ|contado|efectivo|ahorro",
                                                       plano(m["texto"])) for m in _clientes(lead))
    texto = plano(valor)
    return bool(ES_PLAZO.search(texto)) and not NO_ES_PLAZO.search(texto) and _dicho(valor, _clientes(lead))


def calificacion(conversaciones, etiquetas, estados, campana=None):
    """estados = {lead: (nombre, plazo, pago)} al final de la conversación (producción o repetición)."""
    filas = []
    for lead in conversaciones["leads"]:
        if campana and lead.get("campana") != campana or lead["lead"] not in estados:
            continue
        nombre, plazo, pago = estados[lead["lead"]]
        fila = {"nombre": nombre_valido(lead, nombre, etiquetas), "plazo": dato_con_cita("plazo", lead, plazo, etiquetas),
                "pago": dato_con_cita("pago", lead, pago, etiquetas), "plazo_guardado": bool(plazo),
                "pago_guardado": bool(pago) and plano(pago) != "por_definir", "nombre_guardado": bool(nombre)}
        fila["completa"] = fila["nombre"] and fila["plazo"] and fila["pago"]
        filas.append(fila)
    total = len(filas)

    def cuenta(clave):
        return sum(1 for f in filas if f[clave])

    return {"leads": total, "completa": cuenta("completa"), "nombre_valido": cuenta("nombre"),
            "nombre_guardado": cuenta("nombre_guardado"), "plazo_con_cita": cuenta("plazo"),
            "plazo_guardado": cuenta("plazo_guardado"), "pago_con_cita": cuenta("pago"), "pago_guardado": cuenta("pago_guardado"),
            "plazo_con_evidencia": sum(1 for f in filas if f["plazo_guardado"] and f["plazo"]),
            "pago_con_evidencia": sum(1 for f in filas if f["pago_guardado"] and f["pago"])}


def estados_de_produccion(conversaciones):
    return {l["lead"]: ((l.get("estado_final") or {}).get("customer_name"),
                        (l.get("criterios_finales") or {}).get("purchase_timeline"),
                        (l.get("criterios_finales") or {}).get("payment_method")) for l in conversaciones["leads"]}


def estados_de_repeticion(conversaciones, respuestas):
    """El estado después del último turno repetido de cada lead."""
    estados = {}
    for lead in conversaciones["leads"]:
        ultimos = [respuestas[m["id"]] for m in _clientes(lead) if m["id"] in respuestas]
        if ultimos:
            estados[lead["lead"]] = (ultimos[-1].nombre, ultimos[-1].plazo, ultimos[-1].pago)
    return estados


def como_termina(texto):
    """Con qué terminó el último turno del bot: la pregunta que hizo o un cierre."""
    p = plano(texto)
    if "?" not in texto:
        if FICHA.search(p):
            return "ficha sin pregunta"
        return "cierre tras derivación" if re.search(r"registr|asesor", p) else "cierre"
    for nombre, patron in (("nombre", PREGUNTA_NOMBRE), ("plazo", PREGUNTA_PLAZO), ("pago", PREGUNTA_PAGO),
                           ("presupuesto", PRESUPUESTO), ("fotos", FOTOS), ("alternativas", ALTERNATIVAS),
                           ("visita", VISITA), ("encaje", ENCAJE), ("algo más", ALGO_MAS)):
        if patron.search(p.rsplit("¿", 1)[-1] if "¿" in p else p):
            return f"pregunta: {nombre}"
    return "pregunta: otra"


def abandono(conversaciones, campana=None, horas=24):
    """Leads cuyo último turno del bot no tuvo respuesta en `horas`, por cómo terminó ese turno."""
    corte = max(_ts(m["ts"]) for l in conversaciones["leads"] for m in l["mensajes"])
    resultado = {"leads": 0, "con_asesor": 0, "en_curso": 0, "respondieron": 0, "abandonos": 0, "por_final": Counter()}
    for lead in conversaciones["leads"]:
        if campana and lead.get("campana") != campana:
            continue
        mensajes = lead["mensajes"]
        bots = [i for i, m in enumerate(mensajes) if m["rol"] == "bot"]
        if not bots:
            continue
        resultado["leads"] += 1
        if any(m["rol"] in ("asesor", "cliente_con_asesor") for m in mensajes):
            resultado["con_asesor"] += 1
            continue
        ultimo = bots[-1]
        inicio = ultimo
        while inicio > 0 and mensajes[inicio - 1]["rol"] == "bot":
            inicio -= 1  # el turno completo: varios mensajes seguidos del bot
        enviado = _ts(mensajes[ultimo]["ts"])
        respuesta = next((m for m in mensajes[ultimo + 1:] if m["rol"] == "cliente"), None)
        if respuesta and _ts(respuesta["ts"]) - enviado <= timedelta(hours=horas):
            resultado["respondieron"] += 1
        elif corte - enviado < timedelta(hours=horas):
            resultado["en_curso"] += 1
        else:
            resultado["abandonos"] += 1
            resultado["por_final"][como_termina("\n".join(m["texto"] for m in mensajes[inicio:ultimo + 1]))] += 1
    resultado["por_final"] = dict(resultado["por_final"].most_common())
    return resultado


def derivaciones(casos, respuestas, hechos, campana=None):
    """Turnos que derivaron (registro o "lo confirma un asesor") y cuántos tenían el dato para responder."""
    total = etiquetados = innecesarias = registradas = 0
    for caso in casos:
        respuesta = respuestas.get(caso["id"])
        if respuesta is None or campana and caso.get("campana") != campana:
            continue
        p = plano(respuesta.texto)
        a_asesor = [d for d in respuesta.derivaciones if d in ("advisor", "callback")]
        if not (DEFLEXION.search(p) or a_asesor):
            continue
        total += 1
        registradas += bool(a_asesor)
        etiqueta = caso.get("etiqueta") or {}
        if not etiqueta.get("t") or etiqueta.get("acc") in ("asesor", "visita", "dato"):
            continue
        etiquetados += 1
        afirmado = afirmaciones(p)
        temas = etiqueta["t"]
        if all(t in hechos.disponibles for t in temas) and not all(re.search(TEMAS.get(t, "$^"), afirmado) for t in temas):
            innecesarias += 1
    return {"turnos": total, "con_registro": registradas, "etiquetados": etiquetados, "innecesarias": innecesarias}


def visitas(conversaciones, campana=None):
    leads = [l for l in conversaciones["leads"] if not campana or l.get("campana") == campana]
    tipos = Counter(d["tipo"] for l in leads for d in l.get("derivaciones", []))
    return {"leads": len(leads), "visitas": tipos.get("visit", 0),
            "leads_con_visita": sum(1 for l in leads if any(d["tipo"] == "visit" for d in l.get("derivaciones", []))),
            "derivaciones": dict(tipos.most_common())}


def costo(conversaciones, campana=None):
    """Tokens y US$ de las llamadas a la IA guardadas en _uso_openai (la observación de cada turno)."""
    entrada = salida = llamadas = 0
    leads = 0
    for lead in conversaciones["leads"]:
        if campana and lead.get("campana") != campana:
            continue
        leads += 1
        for mensaje in lead["mensajes"]:
            for uso in (mensaje.get("extraccion") or {}).get("_uso_openai") or []:
                if isinstance(uso, dict):
                    llamadas += 1
                    entrada += uso.get("entrada") or 0
                    salida += uso.get("salida") or 0
    dolares = (entrada * PRECIO_ENTRADA + salida * PRECIO_SALIDA) / 1_000_000
    return {"leads": leads, "llamadas": llamadas, "tokens_entrada": entrada, "tokens_salida": salida,
            "usd": round(dolares, 4), "usd_por_lead": round(dolares / leads, 5) if leads else 0}
