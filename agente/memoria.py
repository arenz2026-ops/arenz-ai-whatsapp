"""Memoria de la conversación del agente (docs/AGENTE_IA_PROPUESTA.md §2.5).

Vive en conversation_sessions.state["agente"] y la escribe solo el código: lo que la IA "recuerda" es lo que guardó con
una herramienta, con su cita. El historial que ve la IA son los últimos mensajes de conversation_messages.

También deja al día los campos de la v1 (customer_name, recent_turns y el paso del guion de campaña), para que, si un
turno vuelve a la v1 (respaldo por error o por tiempo), la v1 no repita preguntas ya respondidas.
"""
import copy
import re
from datetime import datetime, timezone

from agente.escritura import normalizar, plano

VERSION = 1
LIMITE_HISTORIAL = 12
# Pasos del guion de campaña de la v1 (app.campaign_turn), en orden.
PASOS_V1 = ("name", "fit", "timeline", "payment", "after", "done")
# El listado de la v1 (app.brief_listing) y su marca de unidad (app.photo_reference_marker).
OPCION_V1 = re.compile(r"(?m)^(\d{1,2})\.\s[^\n]*\n[^\n]*?\bRef\.\s*([A-Za-z0-9-]+)")
REFERENCIA_V1 = re.compile(r"\bRef\.\s*([A-Za-z0-9-]+)")
# Lo que guarda el webhook cuando el cliente manda algo que no es texto (app.handle_unreadable_message).
AVISO_SIN_TEXTO = re.compile(r"^\[El cliente envió (.+)\]$")
AVISO_RECIENTE = 600      # segundos: un adjunto de hace más que esto ya no es parte de lo que el cliente escribe ahora


def nueva():
    return {
        "version": VERSION,
        "unidad_en_foco": None,
        "campana": None,
        "lead": {"nombre": None, "plazo": None, "forma_pago": None, "estado_credito": None, "se_adapta": None,
                 "zona": None, "presupuesto": None, "requisitos": [], "objeciones": [], "preferencia_visita": None, "dni_visitantes": None},
        "dicho": [],              # datos ya dados al cliente (p. ej. "precio", "estacionamiento"), para no repetirlos
        "ofrecido": [],           # ofertas hechas (fotos, visita, asesor), para no insistir
        "preguntado": {},         # objetivo -> turnos en que el agente ya se lo preguntó, para no repetir la pregunta
        "distrito_en_foco": None, # el distrito de la unidad en foco, para saber si el cliente busca en otra zona
        "fichas_enviadas": [],
        "fotos_enviadas": {},
        "visitas": [],
        "visitas_con_hora": {},   # referencia -> "domingo 13/12 a las 3:00 p. m." (hora libre en la agenda al registrarla)
        "pendientes_asesor": [],
        "cerrada": None,
        "busqueda": None,         # lo que pidió el cliente (agente/busqueda.py), en la forma de buscar_inventario
        "resultados": [],         # referencias de la última búsqueda (mostrar_opciones solo muestra estas)
        "opciones_mostradas": [], # referencias en el orden en que se numeraron para el cliente ("la 2")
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
        else:
            _sembrar_busqueda(memoria, estado)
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


def _sembrar_busqueda(memoria, estado):
    """Un lead que buscaba con la v1 (p. ej. al encender AGENTE_IA=on): su búsqueda, las opciones que vio (con su
    número) o la unidad cuya ficha recibió. Así el agente no vuelve a preguntar lo que ya dijo y entiende "la 2"."""
    criterios = _criterios_v1(estado)
    if criterios.get("budget_max") and criterios.get("currency") in ("PEN", "USD"):
        memoria["busqueda"] = {
            "distritos": [d for d in criterios.get("districts") or [] if isinstance(d, str)][:3],
            "presupuesto": int(criterios["budget_max"]), "moneda": criterios["currency"],
            "dormitorios": criterios["bedrooms"] if isinstance(criterios.get("bedrooms"), int) else 0,
            "cochera": criterios.get("parking_required") is True, "piso_max": 0,
            "entrega": criterios.get("delivery_preference") if criterios.get("delivery_preference") in
            ("inmediata", "futura") else "cualquiera", "fuente": "v1"}
    busquedas = estado.get("searches") if isinstance(estado.get("searches"), dict) else {}
    activa = busquedas.get(estado.get("active_search_id")) or {}
    turnos = activa.get("recent_turns") if isinstance(activa, dict) else None
    turnos = turnos if isinstance(turnos, list) else estado.get("recent_turns") or []
    for turno in reversed(turnos if isinstance(turnos, list) else []):
        contenido = turno.get("content") if isinstance(turno, dict) and turno.get("direction") == "assistant" else None
        if not isinstance(contenido, str) or "Ref." not in contenido:
            continue
        numeradas = sorted({int(n): r for n, r in OPCION_V1.findall(contenido)}.items())
        if numeradas:
            memoria["opciones_mostradas"] = [r for _, r in numeradas]
            memoria["resultados"] = list(memoria["opciones_mostradas"])
        else:
            referencias = list(dict.fromkeys(REFERENCIA_V1.findall(contenido)))
            if len(referencias) == 1:
                memoria["unidad_en_foco"] = referencias[0]
        break


def _momento(valor):
    """Un created_at de Supabase (texto ISO) o un datetime, con zona; None si no se puede leer."""
    if isinstance(valor, str):
        try:
            valor = datetime.fromisoformat(valor.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
    if not isinstance(valor, datetime):
        return None
    return valor if valor.tzinfo else valor.replace(tzinfo=timezone.utc)


def _hace(segundos):
    if segundos < 3600:
        return "hace unos minutos"
    if segundos < 86400:
        horas = int(segundos // 3600)
        return f"hace {horas} hora{'s' if horas != 1 else ''}"
    dias = int(segundos // 86400)
    return f"hace {dias} día{'s' if dias != 1 else ''}"


def _aviso(cosa, edad):
    """Un adjunto del cliente, dicho de forma que no se confunda con lo que escribe en este turno."""
    if edad is not None and edad <= AVISO_RECIENTE:
        return f"[Aviso del sistema: el cliente acaba de enviar {cosa}, que no se puede abrir ni leer por aquí.]"
    cuando = f" {_hace(edad)}" if edad is not None else " en un mensaje anterior"
    return (f"[Aviso del sistema: el cliente envió {cosa}{cuando}. No es parte de su mensaje de ahora, que es de "
            "texto.]")


def historial(filas, limite=LIMITE_HISTORIAL, ahora=None):
    """[{rol: cliente|bot, texto}] de las filas de conversation_messages (más antiguas primero), los últimos `limite`.

    Un audio, una imagen o un sticker se guardan como "[El cliente envió una imagen]". Aquí quedan como un aviso del
    sistema (con "aviso": True), con su antigüedad si la fila trae created_at. ahora: el momento del mensaje de este
    turno (por defecto, este instante). Los avisos viejos que quedaron al final del historial, sin respuesta, se
    quitan: irían pegados al mensaje de este turno y el modelo lo tomaría por un adjunto (un texto respondido con "no
    puedo abrir imágenes", por una imagen de 12 días antes)."""
    ahora = _momento(ahora) or datetime.now(timezone.utc)
    turnos = []
    for fila in filas or []:
        texto = fila.get("content") if isinstance(fila, dict) else None
        rol = {"inbound": "cliente", "outbound": "bot"}.get(fila.get("direction")) if isinstance(fila, dict) else None
        if not (rol and isinstance(texto, str) and texto.strip()):
            continue
        texto = texto.strip()
        adjunto = AVISO_SIN_TEXTO.match(texto) if rol == "cliente" else None
        if not adjunto:
            turnos.append({"rol": rol, "texto": texto})
            continue
        momento = _momento(fila.get("created_at"))
        edad = max(0.0, (ahora - momento).total_seconds()) if momento else None
        turnos.append({"rol": rol, "texto": _aviso(adjunto.group(1), edad), "aviso": True, "edad": edad})
    while turnos and turnos[-1].get("aviso") and (turnos[-1]["edad"] or 0) > AVISO_RECIENTE:
        turnos.pop()
    for turno in turnos:
        turno.pop("edad", None)
    return turnos[-limite:]


def busca_en_otra_zona(memoria):
    """True si el cliente dijo en qué distrito busca y no es el de la unidad en foco."""
    zona = memoria["lead"].get("zona")
    distrito = memoria.get("distrito_en_foco")
    if not isinstance(zona, dict) or not distrito:
        return False
    return plano(distrito) not in [plano(d) for d in zona.get("distritos") or [zona.get("valor") or ""]]


def pendiente(memoria):
    """Lo que falta saber del lead, en el orden del filtro corto: dónde (si la zona le sirve o en cuál busca), cuánto
    (cómo lo pagaría; su presupuesto si busca en otra zona), cuándo (plazo) y, al final, su nombre."""
    lead = memoria["lead"]
    falta = [] if lead.get("se_adapta") or lead.get("zona") else ["se_adapta"]
    if busca_en_otra_zona(memoria):
        falta += [] if lead.get("presupuesto") else ["presupuesto"]
    elif not lead.get("forma_pago"):
        falta.append("forma_pago")
    return falta + [campo for campo in ("plazo", "nombre") if not lead.get(campo)]


MAX_VECES_PREGUNTADO = {"nombre": 1}    # lo demás, dos veces como mucho y nunca en dos mensajes seguidos


def se_puede_preguntar(memoria, campo):
    """False si el agente ya le hizo esa pregunta y el cliente no la respondió: no se insiste."""
    veces = (memoria.get("preguntado") or {}).get(campo) or []
    turno = int(memoria.get("turnos") or 0)
    return len(veces) < MAX_VECES_PREGUNTADO.get(campo, 2) and (not veces or turno - veces[-1] > 1)


def paso_v1(memoria):
    """El paso del guion de campaña de la v1 que corresponde a lo que ya se sabe."""
    if memoria.get("cerrada"):
        return "done"
    falta = pendiente(memoria)
    return {"nombre": "name", "se_adapta": "fit", "plazo": "timeline", "forma_pago": "payment",
            "presupuesto": "payment"}[falta[0]] if falta else "after"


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
