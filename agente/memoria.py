"""Memoria de la conversación del agente (docs/AGENTE_IA_PROPUESTA.md §2.5).

Vive en conversation_sessions.state["agente"] y la escribe solo el código: lo que la IA "recuerda" es lo que guardó con
una herramienta, con su cita. El historial que ve la IA son los últimos mensajes de conversation_messages.

También deja al día los campos de la v1 (customer_name, recent_turns y el paso del guion de campaña), para que, si un
turno vuelve a la v1 (respaldo por error o por tiempo), la v1 no repita preguntas ya respondidas.
"""
import copy

from agente.escritura import normalizar

VERSION = 1
LIMITE_HISTORIAL = 12
# Pasos del guion de campaña de la v1 (app.campaign_turn), en orden.
PASOS_V1 = ("name", "fit", "timeline", "payment", "after", "done")


def nueva():
    return {
        "version": VERSION,
        "unidad_en_foco": None,
        "campana": None,
        "lead": {"nombre": None, "plazo": None, "forma_pago": None, "estado_credito": None, "se_adapta": None,
                 "requisitos": [], "objeciones": [], "preferencia_visita": None},
        "dicho": [],              # datos ya dados al cliente (p. ej. "precio", "estacionamiento"), para no repetirlos
        "ofrecido": [],           # ofertas hechas (fotos, visita, asesor), para no insistir
        "fichas_enviadas": [],
        "fotos_enviadas": {},
        "visitas": [],
        "pendientes_asesor": [],
        "cerrada": None,
        "turnos": 0,
    }


def _completar(base, guardada):
    """La memoria guardada sobre la forma actual: claves nuevas con su valor inicial, tipos ajenos descartados."""
    resultado = copy.deepcopy(base)
    for clave, valor in (guardada or {}).items():
        if clave not in resultado:
            continue
        if isinstance(resultado[clave], dict) and isinstance(valor, dict) and clave == "lead":
            resultado[clave] = _completar(resultado[clave], valor)
        elif resultado[clave] is None or isinstance(valor, type(resultado[clave])):
            resultado[clave] = copy.deepcopy(valor)
    return resultado


def cargar(estado, lead_crm=None):
    """La memoria del agente para este turno.

    estado: conversation_sessions.state. La primera vez que el agente atiende a un cliente que venía de la v1, se
    siembra con lo que la v1 ya sabía (nombre y unidad de la campaña).
    lead_crm: la fila de crm_leads; un nombre cargado a mano por un asesor (full_name_source = manual) manda siempre.
    """
    estado = estado if isinstance(estado, dict) else {}
    guardada = estado.get("agente")
    if isinstance(guardada, dict) and guardada.get("version") == VERSION:
        memoria = _completar(nueva(), guardada)
    else:
        memoria = nueva()
        nombre = estado.get("customer_name")
        if isinstance(nombre, str) and nombre.strip():
            memoria["lead"]["nombre"] = {"valor": nombre.strip(), "texto": nombre.strip(), "cita": None, "fuente": "v1"}
        campana = estado.get("campaign")
        if isinstance(campana, dict) and campana.get("ref"):
            memoria["campana"] = memoria["unidad_en_foco"] = campana["ref"]
            _sembrar_guion(memoria, campana.get("step"), _criterios_v1(estado))
    if isinstance(lead_crm, dict) and lead_crm.get("full_name_source") == "manual" and lead_crm.get("full_name"):
        nombre = str(lead_crm["full_name"]).strip()
        memoria["lead"]["nombre"] = {"valor": nombre, "texto": nombre, "cita": None, "fuente": "manual"}
    return memoria


def _criterios_v1(estado):
    """Los criterios de la búsqueda activa de la v1 (app.conversation_state), o {}."""
    busquedas = estado.get("searches") if isinstance(estado.get("searches"), dict) else {}
    busqueda = busquedas.get(estado.get("active_search_id"))
    criterios = busqueda.get("criteria") if isinstance(busqueda, dict) else None
    return criterios if isinstance(criterios, dict) else {}


def _de_la_v1(valor, texto=None):
    return {"valor": valor, "texto": texto or valor, "cita": None, "fuente": "v1"}


def _sembrar_guion(memoria, paso, criterios):
    """Un lead a mitad del guion de la v1 (p. ej. al encender AGENTE_IA=campana): lo que ya respondió no se vuelve a
    preguntar. El encaje se da por sí pasado el paso fit; plazo y forma de pago, de los criterios que guardó la v1."""
    lead = memoria["lead"]
    if paso in ("timeline", "payment", "after"):
        lead["se_adapta"] = _de_la_v1("si")
    plazo = criterios.get("purchase_timeline")
    if isinstance(plazo, str) and plazo.strip():
        lead["plazo"] = _de_la_v1(normalizar("plazo", plazo) or plazo.strip()[:80], plazo.strip()[:80])
    pago = {"contado": "contado", "credito": "credito_hipotecario", "mixto": "mixto",
            "por_definir": "por_definir"}.get(criterios.get("payment_method"))
    if pago:
        lead["forma_pago"] = _de_la_v1(pago)


def historial(filas, limite=LIMITE_HISTORIAL):
    """[{rol: cliente|bot, texto}] de las filas de conversation_messages (más antiguas primero), los últimos `limite`."""
    turnos = []
    for fila in filas or []:
        texto = fila.get("content") if isinstance(fila, dict) else None
        rol = {"inbound": "cliente", "outbound": "bot"}.get(fila.get("direction")) if isinstance(fila, dict) else None
        if rol and isinstance(texto, str) and texto.strip():
            turnos.append({"rol": rol, "texto": texto.strip()})
    return turnos[-limite:]


def pendiente(memoria):
    """Lo que falta saber del lead, en el orden del guion: nombre, encaje, plazo, forma de pago."""
    lead = memoria["lead"]
    return [campo for campo in ("nombre", "se_adapta", "plazo", "forma_pago") if not lead.get(campo)]


def paso_v1(memoria):
    """El paso del guion de campaña de la v1 que corresponde a lo que ya se sabe."""
    if memoria.get("cerrada"):
        return "done"
    falta = pendiente(memoria)
    return {"nombre": "name", "se_adapta": "fit", "plazo": "timeline", "forma_pago": "payment"}[falta[0]] if falta else "after"


def a_estado_v1(memoria, estado, entrante, saliente):
    """conversation_sessions.state después del turno: la memoria del agente y los campos de la v1 al día."""
    nuevo = copy.deepcopy(estado) if isinstance(estado, dict) else {}
    memoria = copy.deepcopy(memoria)
    memoria["turnos"] = int(memoria.get("turnos") or 0) + 1
    nuevo["agente"] = memoria
    nombre = (memoria["lead"].get("nombre") or {}).get("valor")
    if nombre:
        nuevo["customer_name"] = nombre
    turnos = list(nuevo.get("recent_turns") or []) if isinstance(nuevo.get("recent_turns"), list) else []
    turnos += [{"direction": "user", "content": entrante or ""}, {"direction": "assistant", "content": saliente or ""}]
    nuevo["recent_turns"] = turnos[-4:]
    if memoria.get("campana"):
        nuevo["campaign"] = {"ref": memoria["campana"], "step": paso_v1(memoria)}
    return nuevo
