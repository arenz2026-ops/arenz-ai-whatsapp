"""El agente atiende de verdad a los leads de las campañas (docs/AGENTE_IA_PROPUESTA.md §2.2, §2.8 y fase 5).

Con AGENTE_IA=campana el webhook le da el turno al agente cuando el cliente escribe por una unidad con campaña activa
(y su teléfono cae en el grupo del A/B, AGENTE_IA_PORCENTAJE). El agente decide qué decir y qué pedir; este módulo
traduce su resultado a lo que la v1 ya sabe guardar y enviar, sin importar app.py:

  - los datos del lead (plazo, forma de pago, crédito, requisitos) a los criterios de la búsqueda, los mismos campos que
    llena el guion de la v1 y que ven el CRM y el aviso al asesor;
  - la visita o la derivación a una sola solicitud de asesor (handoff_requests), que se guarda en el mismo commit
    atómico del turno;
  - la etapa de la conversación y el paso del guion de la v1, para que los seguimientos automáticos y un turno de
    respaldo de la v1 sigan donde va la conversación;
  - el plan de envío: el mensaje del agente, la ficha escrita por el código y las fotos aprobadas. Si el mensaje
    termina en una pregunta y hay fotos, la pregunta va al final, después de las fotos, como en el guion de la v1.

Con AGENTE_IA=on (fase 6) atiende también a los leads sin anuncio: la búsqueda que el cliente pidió (buscar_inventario,
agente/busqueda.py) va a los criterios de la v1 (distritos, presupuesto, moneda, dormitorios, cochera, entrega), la
lista de opciones que escribe el código va en el plan de envío con las marcas "Ref." de la v1, y "sin resultados" se
registra como la solicitud no_match de la v1.

Ninguna cifra sale de aquí: los criterios guardan etiquetas fijas o lo que escribió el cliente, y la ficha la escribe
agente/ficha.py.
"""
import copy
import hashlib
import os
import re

from agente.escritura import SIN_PREFERENCIA, plano

PORCENTAJE_POR_DEFECTO = 100.0

# Lo que guarda el agente (agente/escritura.py) en los campos de la v1 (app.COMMERCIAL_FIELDS).
PLAZO_LEGIBLE = {
    "inmediato": "lo antes posible",
    "1_3_meses": "en 1 a 3 meses",
    "3_6_meses": "en 3 a 6 meses",
    "6_12_meses": "en 6 a 12 meses",
    "mas_de_un_ano": "en más de un año",
    "sin_definir": "por definir",
}
PAGO_V1 = {"contado": "contado", "credito_hipotecario": "credito", "mixto": "mixto", "por_definir": "por_definir"}
CREDITO_V1 = {"aprobado": "aprobado", "en_tramite": "en_tramite", "sin_iniciar": "por_evaluar",
              "no_califica": "por_evaluar"}
COCHERA = re.compile(r"cocher|estacionamiento|garaje|parking")
NEGACION = re.compile(r"\b(?:no|sin|tampoco)\b")
MAX_PREFERENCIAS = 10

# Una llamada solo se registra si el cliente la pidió con sus palabras (handoff_requests exige su consentimiento).
LLAMADA = re.compile(r"\bll[aá]m(?:ame|ar|arme|en|enme|e)\b|\bllamad[ao]s?\b|\bpor\s+tel[eé]fono\b|"
                     r"\bal\s+(?:celular|tel[eé]fono|n[uú]mero)\b", re.IGNORECASE)
LLAMADA_NEGADA = re.compile(r"\bno\s+(?:me\s+)?(?:ll[aá]m|quiero\s+(?:que\s+me\s+llamen|(?:una\s+)?llamada))",
                            re.IGNORECASE)
DERIVACIONES = {"llamada": "Pidió una llamada", "asesor": "Pidió un asesor", "dato_pendiente": "Dato por confirmar",
                "negociacion": "Negociación", "legal": "Consulta legal",
                "sin_resultados": "Sin opciones con sus criterios"}
# Solo quien pide que no le escriban queda como do_not_contact (bucle._no_contactar). "No me interesa este departamento"
# no: puede entrar otro que le calce, y el asesor lo vuelve a llamar.
CIERRE_SIN_CONTACTO = "no_contactar"
PREGUNTA_FINAL = re.compile(r"(¿[^¿?]*\?)[\s\U0001F300-\U0001FAFF☀-➿]*$")
# La pregunta de cierre de la ficha (agente/ficha.py): va antes de la línea "Ref." y del aviso general.
PREGUNTA_DE_LA_FICHA = re.compile(r"\n\n(¿[^¿?\n]*\?)(?=\n\nRef\.|\s*$)")


# --------------------------------------------------------------------------- A/B por teléfono
def porcentaje(valor=None):
    """El porcentaje de teléfonos que atiende el agente (AGENTE_IA_PORCENTAJE, 0–100; 100 si falta o no se entiende)."""
    texto = os.getenv("AGENTE_IA_PORCENTAJE", "") if valor is None else str(valor)
    texto = texto.strip().rstrip("%").strip().replace(",", ".")
    if not texto:
        return PORCENTAJE_POR_DEFECTO
    try:
        numero = float(texto)
    except ValueError:
        return PORCENTAJE_POR_DEFECTO
    return max(0.0, min(100.0, numero))


def en_el_grupo(telefono, por_ciento):
    """True si el teléfono cae en el grupo del agente. Estable: el mismo teléfono cae siempre en el mismo grupo."""
    if por_ciento >= 100:
        return True
    if por_ciento <= 0:
        return False
    cubeta = int(hashlib.sha256(f"agente:{telefono}".encode()).hexdigest()[:8], 16) % 100
    return cubeta < por_ciento


# --------------------------------------------------------------------------- inventario del cliente
class InventarioDelCliente:
    """El inventario visto desde un cliente: las fotos que ya recibió (de la v1 o del agente, en el plazo de reenvío de
    la v1) no se cuentan como nuevas. Todo lo demás pasa tal cual."""

    def __init__(self, inventario, telefono):
        self._inventario = inventario
        self._telefono = telefono

    def __getattr__(self, nombre):
        return getattr(self._inventario, nombre)

    def photos_for_reference(self, reference, limit=5):
        fotos = list(self._inventario.photos_for_reference(reference, limit=limit) or [])
        try:
            ya = self._inventario.sent_media(self._telefono, fotos) if fotos else set()
        except Exception:  # noqa: BLE001 — sin el registro de envíos, como la v1: se asume que no las vio
            ya = set()
        ya = set(ya) if isinstance(ya, (set, frozenset, list, tuple)) else set()
        return [url for url in fotos if url not in ya]


# --------------------------------------------------------------------------- datos del lead → criterios de la v1
def _del_cliente(lead, campo):
    """El dato si lo dio el cliente en un turno del agente (no lo que ya venía de la v1), o None."""
    registro = lead.get(campo)
    if isinstance(registro, dict) and registro.get("valor") and registro.get("fuente") != "v1":
        return registro
    return None


def criterios(memoria, actuales=None):
    """Los campos de la búsqueda que salen de lo que el cliente le dijo al agente."""
    lead = (memoria or {}).get("lead") or {}
    actuales = actuales or {}
    cambios = {}
    plazo = _del_cliente(lead, "plazo")
    if plazo:
        cambios["purchase_timeline"] = PLAZO_LEGIBLE.get(plazo["valor"]) or str(plazo.get("texto") or plazo["valor"])[:80]
    pago = _del_cliente(lead, "forma_pago")
    if pago and PAGO_V1.get(pago["valor"]):
        cambios["payment_method"] = PAGO_V1[pago["valor"]]
        if cambios["payment_method"] in ("credito", "mixto") and not actuales.get("credit_status"):
            cambios["credit_status"] = "por_evaluar"
    presupuesto = _del_cliente(lead, "presupuesto")
    if presupuesto and presupuesto.get("monto") and presupuesto.get("moneda"):
        cambios["budget_max"], cambios["currency"] = int(presupuesto["monto"]), presupuesto["moneda"]
    zona = _del_cliente(lead, "zona")
    if zona and zona.get("distritos"):
        cambios["districts"] = list(zona["distritos"])[:3]
    credito = _del_cliente(lead, "estado_credito")
    if credito and CREDITO_V1.get(credito["valor"]):
        cambios["credit_status"] = CREDITO_V1[credito["valor"]]
    preferencias = [p for p in actuales.get("preferences") or [] if isinstance(p, str)]
    for requisito in lead.get("requisitos") or []:
        texto = plano((requisito or {}).get("texto") or (requisito or {}).get("valor"))
        if not texto or (requisito or {}).get("fuente") == "v1":
            continue
        if COCHERA.search(texto):
            cambios["parking_required"] = not NEGACION.search(texto)
        elif texto[:80] not in preferencias:
            preferencias.append(texto[:80])
    if preferencias[:MAX_PREFERENCIAS] != list(actuales.get("preferences") or []):
        cambios["preferences"] = preferencias[:MAX_PREFERENCIAS]
    busqueda = (memoria or {}).get("busqueda")
    if isinstance(busqueda, dict) and busqueda.get("fuente") != "v1" and busqueda.get("presupuesto"):
        from agente.busqueda import a_criterios_v1
        v1 = a_criterios_v1(busqueda)
        v1.pop("any_district", None)
        if not busqueda.get("cochera") and actuales.get("parking_required") is not None:
            v1["parking_required"] = actuales["parking_required"]
        cambios.update({k: v for k, v in v1.items() if actuales.get(k) != v})
        if not busqueda.get("distritos") and actuales.get("districts"):
            cambios["districts"] = []
        if not busqueda.get("dormitorios") and actuales.get("bedrooms") is not None:
            cambios["bedrooms"] = None
    return cambios


# --------------------------------------------------------------------------- visita y derivación
def pide_llamada(texto):
    return bool(LLAMADA.search(texto or "")) and not LLAMADA_NEGADA.search(texto or "")


def derivacion(acciones, texto_del_cliente=""):
    """La solicitud de asesor de este turno (una sola: la visita manda), en la forma de app._handoff_payload, o None.

    "detalle" (la preferencia de visita o el motivo) va al aviso del asesor y a criteria_snapshot."""
    visita = next((a for a in acciones or [] if a.get("tipo") == "registrar_visita"), None)
    if visita:
        preferencia = (visita.get("preferencia") or "").strip()
        detalle = None if not preferencia or preferencia == SIN_PREFERENCIA else f"Prefiere: {preferencia}"
        if visita.get("cuando"):    # hora libre en la agenda cuando se registró (agente/agenda.py)
            detalle = "; ".join(p for p in (detalle, f"Hora preliminar, por confirmar (libre en la agenda al registrarla): "
                                                     f"{visita['cuando']}") if p)
        return {"request_type": "visit", "property_reference": visita["referencia"], "detalle": detalle}
    derivar = next((a for a in acciones or [] if a.get("tipo") == "derivar"), None)
    if not derivar:
        return None
    etiqueta = DERIVACIONES.get(derivar.get("subtipo"), "Derivación")
    detalle = f"{etiqueta}: {derivar.get('motivo') or ''}".strip(" :")
    if derivar.get("subtipo") == "sin_resultados":
        return {"request_type": "no_match", "property_reference": None, "detalle": detalle}
    llamada = derivar.get("subtipo") == "llamada" and pide_llamada(texto_del_cliente)
    return {"request_type": "callback" if llamada else "advisor", "property_reference": derivar.get("referencia"),
            "detalle": detalle}


def tarea_de_visita(acciones):
    """La tarea de la visita con hora preliminar que registró este turno (agente/agenda.tarea_de_visita), o None."""
    visita = next((a for a in acciones or [] if a.get("tipo") == "registrar_visita" and a.get("tarea")), None)
    return copy.deepcopy(visita["tarea"]) if visita else None


def agendar_visita(agenda, telefono, tarea, registro=None):
    """Deja la tarea de la visita en la agenda del CRM después de guardar el turno. Nunca lanza: si falla, la
    solicitud de visita del turno ya está guardada y el asesor la ve igual. Devuelve lo que pasó."""
    if not tarea:
        return None
    try:
        hecho = agenda.crear_visita(telefono, tarea)
    except Exception as error:  # noqa: BLE001 — la agenda no puede romper la respuesta al cliente
        hecho = "error"
        if registro:
            registro.warning("No se pudo dejar la visita en la agenda: %s", type(error).__name__)
    else:
        if registro:
            registro.info("Visita preliminar en la agenda: %s", hecho)
    return hecho


def tarea_de_llamada(acciones):
    """La tarea de la llamada a la hora que eligió el cliente en este turno (agente/agenda.tarea_de_llamada), o None."""
    llamada = next((a for a in reversed(acciones or []) if a.get("tipo") == "agendar_llamada" and a.get("tarea")), None)
    return copy.deepcopy(llamada["tarea"]) if llamada else None


def agendar_llamada(agenda, telefono, tarea, registro=None):
    """Deja la llamada en la agenda del CRM después de guardar el turno. Nunca lanza. Devuelve lo que pasó."""
    if not tarea:
        return None
    from agente import agenda as agendas
    try:
        hecho = agendas.crear_llamada(agenda, telefono, tarea)
    except Exception as error:  # noqa: BLE001 — la agenda no puede romper la respuesta al cliente
        hecho = "error"
        if registro:
            registro.warning("No se pudo dejar la llamada en la agenda: %s", type(error).__name__)
    else:
        if registro:
            registro.info("Llamada en la agenda: %s", hecho)
    return hecho


# --------------------------------------------------------------------------- etapa y paso del guion
def etapa(memoria, solicitud, etapa_anterior=None):
    """La etapa de conversation_sessions después del turno del agente.

    handoff si se registró una visita o una derivación (o ya había una en curso); tras un cierre, la etapa de cierre de
    la v1 (do_not_contact si pidió que no le escriban; awaiting_customer en otro caso), que no recibe seguimientos automáticos,
    aunque el cliente vuelva a escribir y el agente le responda; property_detail con una unidad en foco; si no,
    qualification."""
    memoria = memoria or {}
    if solicitud:
        return "handoff"
    if memoria.get("cerrada"):
        return "do_not_contact" if memoria["cerrada"] == CIERRE_SIN_CONTACTO else "awaiting_customer"
    if etapa_anterior == "handoff":
        return "handoff"
    if memoria.get("unidad_en_foco") or memoria.get("fichas_enviadas"):
        return "property_detail"
    if memoria.get("opciones_mostradas"):
        return "qualified"      # vio un listado: el seguimiento de la v1 le pregunta por las opciones
    return "qualification"


def resumen(referencia, acciones, solicitud=None):
    """Una línea para conversation_sessions.summary, sin cifras."""
    partes = []
    for accion in acciones or []:
        tipo = accion.get("tipo")
        if tipo == "registrar_visita":
            partes.append("visita registrada" + (f" ({solicitud['detalle']})" if (solicitud or {}).get("detalle") else ""))
        elif tipo == "derivar":
            partes.append(f"derivado a un asesor ({accion.get('subtipo')})")
        elif tipo == "enviar_ficha":
            partes.append("ficha enviada")
        elif tipo == "enviar_fotos":
            partes.append("fotos enviadas")
        elif tipo == "guardar_dato":
            partes.append(f"dato guardado: {accion.get('campo')}")
        elif tipo == "cerrar":
            partes.append(f"conversación cerrada ({accion.get('motivo')})")
        elif tipo == "mostrar_opciones":
            partes.append("opciones mostradas")
        elif tipo == "agendar_llamada":
            partes.append("llamada agendada a la hora que eligió el cliente")
    quien = f"Agente IA, campaña {referencia}" if referencia else "Agente IA, búsqueda"
    return f"{quien}: " + ("; ".join(dict.fromkeys(partes)) or "conversación")


# --------------------------------------------------------------------------- plan de envío
def plan(resultado, marcador=""):
    """{text, stored, photos} en la forma de la v1.

    Orden de envío: el mensaje del agente, la ficha y las fotos. La pregunta que cierra el turno va al final: la del
    mensaje del agente o, si el agente no preguntó nada (con la ficha no puede: guarda G6), la de cierre de la ficha.
    Con fotos va en el pie de la última (el webhook la manda como texto cuando WhatsApp confirma que llegaron todas);
    sin fotos, la del agente va debajo de la ficha y la de la ficha queda donde está. `stored` es lo que queda en el
    historial, en el orden en que se envió, con la marca de la unidad (app.photo_reference_marker) si no la tiene."""
    mensaje = (resultado.mensaje or "").strip()
    ficha = (resultado.ficha or "").strip() or None
    listado = (getattr(resultado, "listado", None) or "").strip() or None
    listado_guardado = (getattr(resultado, "listado_guardado", None) or "").strip() or listado
    fotos = [{k: v for k, v in foto.items() if k in ("reference", "url")} for foto in copy.deepcopy(resultado.fotos)]
    cuerpo, pregunta = mensaje, None
    final = PREGUNTA_FINAL.search(mensaje) if (ficha or fotos) else None
    if final:
        cuerpo, pregunta = mensaje[:final.start()].rstrip(), mensaje[final.start():].strip()
    elif ficha and fotos:
        cierre = PREGUNTA_DE_LA_FICHA.search(ficha)
        if cierre:
            pregunta, ficha = cierre.group(1), ficha[:cierre.start()] + ficha[cierre.end():]
    texto = "\n\n".join(p for p in (cuerpo, listado, ficha) if p)
    if pregunta and fotos:
        fotos[-1]["caption"] = pregunta
    elif pregunta:
        texto = "\n\n".join(p for p in (texto, pregunta) if p)
    guardado = "\n\n".join(p for p in (cuerpo, listado_guardado, ficha, pregunta) if p)
    if marcador and marcador.strip() not in guardado:
        guardado += marcador
    return {"text": texto, "stored": guardado, "photos": fotos}


# --------------------------------------------------------------------------- registro del turno
def traza(resultado):
    """Lo que se guarda del agente con el mensaje del cliente (conversation_messages.extraction), para las métricas:
    quién respondió, por qué cayó a la v1, modelo, costo, tiempo, guardas y qué escribió. Sin el texto del cliente."""
    return {
        "origen": resultado.origen,
        "motivo": resultado.motivo,
        "detalle": (resultado.detalle or "")[:200] or None,
        "modelo": resultado.modelo or None,
        "llamadas": resultado.llamadas,
        "uso": copy.deepcopy(resultado.uso),
        "costo": resultado.costo or 0,
        "segundos": resultado.segundos,
        "guardas": list(resultado.guardas),
        "hechos_usados": list(resultado.hechos_usados),
        "escrituras": [{k: a[k] for k in ("tipo", "subtipo", "campo", "motivo", "referencia", "referencias")
                        if a.get(k)} for a in resultado.escrituras],
        "herramientas": [r.get("nombre") for r in resultado.registro if r.get("nombre")],
    }
