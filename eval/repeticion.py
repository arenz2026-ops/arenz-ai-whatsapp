"""Repite las conversaciones reales con el código actual de la v1, sin red.

Cada mensaje del cliente entra por /webhook, como en producción. La IA no se llama: devuelve la observación que
gpt-4.1-mini dio ese día (conversation_messages.extraction) y, para la ficha, la parte descriptiva que redactó ese día.
El inventario es eval/inventario_universo.json; la memoria de sesión vive en memoria; nada sale de la máquina.

Límites: los seguimientos automáticos y los mensajes de los asesores no se repiten, y si la v1 actual responde distinto
que la de ese día, el cliente igual contesta lo que contestó entonces.

Con `agente` (eval/agente.py, elección del modelo §2.10) el mismo recorrido corre con el agente IA: AGENTE_IA y el modelo
vienen de quien llama, y el agente lee el historial que se va guardando en la repetición. Si el agente cae a la v1,
responde la v1 con la observación de ese día, como en producción.
"""
import contextlib
import copy
import hashlib
import json
import os
from datetime import datetime, timedelta, timezone
from unittest import mock

for _variable, _valor in (("VERIFY_TOKEN", "eval"), ("WHATSAPP_TOKEN", "eval"), ("PHONE_NUMBER_ID", "1"), ("APP_SECRET", "eval")):
    os.environ.setdefault(_variable, _valor)

import app  # noqa: E402

from eval.comprobaciones import Respuesta  # noqa: E402

TIPOS_SIN_TEXTO = {"[El cliente envió un audio]": "audio", "[El cliente envió un sticker]": "sticker",
                   "[El cliente envió una imagen]": "image"}
SIN_OBSERVACION = {"intent": "general_question", "slot_updates": {}, "criteria_change": False, "criteria_actions": [],
                   "user_question": None, "next_action": "reply", "handoff": False, "assistant_reply": "", "frase_puente": "",
                   "respuesta_cliente": {"tipo": "otra", "pedido": "ninguno", "opcion": None, "dato": "ninguno"}}


class Memoria:
    """Lo que guardan conversation_sessions, conversation_searches y processed_messages, en memoria."""

    url, headers = "https://memoria.eval", {"apikey": "eval"}

    def __init__(self):
        self.session, self.searches, self.commits = None, {}, []
        self.mensajes = []   # conversation_messages: lo que lee el agente como historial

    def claim_work(self, message_id):
        return "claimed", "token"

    def finish_work(self, *args, **kwargs):
        return True

    def load_session(self, phone):
        if not self.session:
            return None
        session = copy.deepcopy(self.session)
        active = session["state"].get("active_search_id")
        if active in self.searches:
            session["state"].setdefault("searches", {})[active] = copy.deepcopy(self.searches[active])
        return session

    def commit_work(self, payload):
        self.commits.append(payload)
        self.session = copy.deepcopy(payload["p_session"])
        if payload["p_search"]["search_id"]:
            self.searches[payload["p_search"]["search_id"]] = copy.deepcopy(payload["p_search"]["state"])
        for clave, direccion in (("p_inbound", "inbound"), ("p_outbound", "outbound")):
            self.guardar_mensaje(direccion, (payload.get(clave) or {}).get("content"))
        return {"status": "committed"}

    def guardar_mensaje(self, direccion, contenido):
        if isinstance(contenido, str) and contenido.strip():
            self.mensajes.append({"direction": direccion, "content": contenido})

    def historial(self, limite):
        """Las últimas filas de conversation_messages, más antiguas primero (app.agent_history)."""
        return copy.deepcopy(self.mensajes[-limite:])

    def photo_batch_create(self, *args, **kwargs):
        return True

    def photo_batch_delivered(self, *args, **kwargs):
        return []

    def __getattr__(self, name):
        return mock.Mock()

    def estado(self):
        """(nombre, criterios de la búsqueda activa) después del último turno."""
        estado = (self.session or {}).get("state") or {}
        busqueda = self.searches.get(estado.get("active_search_id")) or {}
        return estado.get("customer_name"), busqueda.get("criteria") or {}


class InventarioGrabado(app.InventoryStore):
    """app.InventoryStore con una sola unidad (la del anuncio), leída de eval/inventario_universo.json."""

    def __init__(self, inventario):
        super().__init__("https://inventario.eval", "eval")
        self.inventario = inventario
        # La disponibilidad se da por confirmada ayer, para que la repetición no dependa de la fecha en que se corre.
        ayer = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
        self.fila = {**inventario["propiedad"], "availability_confirmed_at": ayer}
        self.referencia = self.fila["public_reference"]
        self.enviadas = {}

    def _es(self, referencia):
        return referencia == self.referencia

    def find_matches(self, criteria, now=None):
        now = now or datetime.now(timezone.utc)
        cutoff = now - timedelta(days=app.INVENTORY_VERIFICATION_DAYS)
        fila = self.fila
        distritos = {app.canonical_district(d) or d for d in criteria.get("districts", [])}
        try:
            tope = app.budget_in_currency(criteria, fila["currency"])
        except (KeyError, TypeError, ValueError):
            tope = None
        candidatos = [fila] if (
            criteria.get("operation") == fila["operation"] and criteria.get("property_type") == fila["property_type"]
            and (criteria.get("any_district") or fila["district"] in distritos)
            and (tope is None or float(fila["price_amount"]) <= tope)
            and app.property_is_eligible(fila, now) and app.property_matches_criteria(fila, criteria)) else []
        media = self._approved_media([fila["property_id"]]).get(fila["property_id"], [])
        matches = app.MatchList({"property": row, "public": app.public_property_snapshot(row, media),
                                 "delivery": app.property_delivery(row)} for row in candidatos)
        matches.summary = app.delivery_summary(candidatos)
        return matches, cutoff

    def card_row(self, reference):
        return {"card_desc": self.inventario.get("tarjeta_publica") or "", "client_notice": None} if self._es(reference) else {}

    def _approved_media(self, property_ids):
        fila = self.fila["property_id"]
        return {fila: list(self.inventario.get("media", []))} if fila in property_ids else {}

    def unit_row(self, reference):
        return dict(self.fila) if self._es(reference) else None

    def _coincide(self, district, bedrooms):
        return (app.canonical_district(district) or district) == self.fila["district"] and bedrooms == self.fila["bedrooms"]

    def ad_unit(self, district, bedrooms, area):
        ok = self._coincide(district, bedrooms) and abs(float(self.fila["area_m2"]) - float(area)) <= 0.05
        return dict(self.fila) if ok else None

    def ad_unit_by_price(self, district, bedrooms, price):
        ok = self._coincide(district, bedrooms) and abs(float(self.fila["price_amount"]) - float(price)) < 0.01
        return dict(self.fila) if ok else None

    def active_campaign_references(self):
        return [c["public_reference"] for c in self.inventario.get("campanas", []) if c.get("active")]

    def campaign_active(self, reference):
        return reference in self.active_campaign_references()

    def ad_facts(self, reference):
        if not self._es(reference):
            return []
        return [a["facts"] for a in sorted(self.inventario.get("ad_facts", []), key=lambda a: a["ad_code"])]

    def recent_ads(self, days=30):
        return [dict(r) for r in self.inventario.get("referidos", [])]

    def sent_media(self, phone, urls, now=None):
        return set(urls or []) & self.enviadas.get(phone, set())

    def record_media_delivery(self, phone, search_key, url):
        self.enviadas.setdefault(phone, set()).add(url)
        return True

    def record_query(self, *args, **kwargs):
        return None


def secciones_de_ficha(texto):
    """La parte que redacta la IA en una ficha de producción: el resumen ✨ y las secciones descriptivas."""
    if "CARACTERÍSTICAS DEL DEPARTAMENTO" not in (texto or ""):
        return None
    partes = texto.split("\n\n")
    resumen = next((l for l in texto.splitlines() if l.lstrip().startswith("✨")), "")
    inicio = next(i for i, p in enumerate(partes) if "CARACTERÍSTICAS DEL DEPARTAMENTO" in p)
    resto = [p for p in partes[inicio + 1:] if "¿" not in p and not p.strip().startswith(("Ref.", "📷"))]
    return "\n\n".join(([resumen] if resumen else []) + resto).strip() or None


class OpenAIGrabado:
    """Sustituye a app.post_openai_response: la observación y la ficha que devolvió la IA ese día."""

    def __init__(self, ficha):
        self.ficha, self.observacion, self.llamadas = ficha, dict(SIN_OBSERVACION), 0

    def __call__(self, payload):
        self.llamadas += 1
        formato = (payload.get("text") or {}).get("format") or {}
        if formato.get("name") == "arenz_conversation_observation":
            texto = json.dumps(self.observacion, ensure_ascii=False)
        elif "Redacta la ficha" in (payload.get("instructions") or ""):
            texto = self.ficha or ""
        else:
            texto = ""
        respuesta = mock.Mock(status_code=200)
        respuesta.raise_for_status.return_value = None
        respuesta.json.return_value = {"model": "repeticion", "output_text": texto}
        return respuesta


def telefono(lead):
    return "51900" + str(int(hashlib.sha256(lead.encode()).hexdigest(), 16))[:6]


def _referidos_por_mensaje(lead, clientes, inventario):
    """El referral de Meta va en el primer mensaje que llegó después de cada clic en un anuncio."""
    cuerpos = {r["source_id"]: r for r in inventario.get("referidos", [])}
    asignados = {}
    for anuncio in lead.get("anuncios") or []:
        limite = anuncio.get("ts") or ""
        destino = next((m for m in clientes if m["ts"] >= limite[:16] and m["id"] not in asignados), None)
        if destino is None and clientes:
            destino = clientes[0]
        if destino is not None:
            datos = cuerpos.get(anuncio.get("source_id"), {})
            asignados[destino["id"]] = {"source_url": "https://fb.me/eval", "source_id": anuncio.get("source_id"),
                                        "source_type": "ad", "headline": datos.get("headline") or anuncio.get("headline"),
                                        "body": datos.get("body", ""), "ctwa_clid": "eval"}
    return asignados


def repetir_lead(lead, inventario, ficha_por_omision=None, modo="on", agente=None, al_turno=None):
    """{id del mensaje del cliente: Respuesta} con lo que hace la v1 actual en cada turno.

    agente: {"modelos": (principal, respaldo), "entorno": {"AGENTE_IA": …}} para repetir con el agente IA; el nombre del
    CRM que ve es el del perfil de WhatsApp (los demás se cargaron después). al_turno(mensaje): antes de cada mensaje
    del cliente."""
    memoria, tienda = Memoria(), InventarioGrabado(inventario)
    clientes = [m for m in lead["mensajes"] if m["rol"] == "cliente"]
    fichas = [secciones_de_ficha(m["texto"]) for m in lead["mensajes"] if m["rol"] == "bot"]
    ia = OpenAIGrabado(next((f for f in fichas if f), None) or ficha_por_omision)
    referidos = _referidos_por_mensaje(lead, clientes, inventario)
    numero = telefono(lead["lead"])
    perfil = lead.get("nombre_crm") if lead.get("fuente_nombre") == "whatsapp_profile" else None
    nombre_crm = {"full_name": perfil, "full_name_source": "whatsapp_profile"} if perfil else None
    enviados, salida, derivaciones = [], {}, []

    def graph(payload):
        enviados.append(payload)
        respuesta = mock.Mock(status_code=200)
        respuesta.json.return_value = {"messages": [{"id": f"wamid.eval.{len(enviados)}"}]}
        return respuesta

    sin_red = app.requests.ConnectionError("evaluación sin red")
    guardados = set()

    def post(url, json=None, **kwargs):
        # Solo el historial responde: la v1 lo usa para decidir si avisa que no puede leer un audio o un sticker.
        if "/rest/v1/conversation_messages" not in url:
            raise sin_red
        nuevas = [fila for fila in json or [] if fila.get("message_key") not in guardados]
        guardados.update(fila.get("message_key") for fila in nuevas)
        for fila in nuevas:
            memoria.guardar_mensaje(fila.get("direction"), fila.get("content"))
        respuesta = mock.Mock(status_code=201)
        respuesta.raise_for_status.return_value = None
        respuesta.json.return_value = nuevas
        return respuesta

    entorno = {"CONVERSACION_IA": modo, "AGENTE_IA": "off"}
    parches = []
    if agente:
        from agente import modelos as modelos_del_agente
        entorno.update(agente.get("entorno") or {})
        parches = [mock.patch.object(modelos_del_agente, "desde_entorno", return_value=tuple(agente["modelos"])),
                   mock.patch.object(app, "agent_history", lambda memory, phone, limit=14: memory.historial(limit)),
                   mock.patch.object(app, "crm_lead_name", lambda memory, phone: copy.deepcopy(nombre_crm))]
    with contextlib.ExitStack() as pila:
        for parche in [mock.patch.dict(os.environ, entorno), mock.patch.object(app, "OPENAI_API_KEY", "eval"),
                       mock.patch.object(app, "get_conversation_memory_store", return_value=memoria),
                       mock.patch.object(app, "get_inventory_store", return_value=tienda),
                       mock.patch.object(app, "crm_bot_paused", return_value=False),
                       mock.patch.object(app, "valid_meta_signature", return_value=True),
                       mock.patch.object(app, "post_graph_message", graph),
                       mock.patch.object(app, "post_openai_response", ia),
                       mock.patch.object(app.requests, "post", side_effect=post),
                       mock.patch.object(app.requests, "get", side_effect=sin_red)] + parches:
            pila.enter_context(parche)
        cliente_http = app.app.test_client()
        for mensaje in clientes:
            if al_turno:
                al_turno(mensaje)
            # Algunas extracciones se guardaron resumidas (solo intención y datos): lo que falta va vacío.
            grabada = {k: v for k, v in (mensaje.get("extraccion") or {}).items() if k != "_uso_openai"}
            ia.observacion = {**SIN_OBSERVACION, **grabada}
            nombre_antes, criterios_antes = memoria.estado()
            commits_antes, antes = len(memoria.commits), len(enviados)
            cuerpo = _mensaje_webhook(mensaje, numero, referidos.get(mensaje["id"]))
            valor = {"messaging_product": "whatsapp", "metadata": {"phone_number_id": "1"}, "messages": [cuerpo]}
            if perfil:
                valor["contacts"] = [{"profile": {"name": perfil}, "wa_id": numero}]
            cliente_http.post("/webhook", json={"object": "whatsapp_business_account",
                                                "entry": [{"changes": [{"value": valor, "field": "messages"}]}]})
            nuevos = [c["p_handoff"]["request_type"] for c in memoria.commits[commits_antes:] if c.get("p_handoff")]
            nombre, criterios = memoria.estado()
            textos = [p.get("text", {}).get("body") or p.get("image", {}).get("caption") or ""
                      for p in enviados[antes:] if p.get("type") != "image" or p.get("image", {}).get("caption")]
            salida[mensaje["id"]] = Respuesta(
                mensajes=[t for t in textos if t], derivaciones=nuevos, derivaciones_antes=list(derivaciones),
                fotos=sum(1 for p in enviados[antes:] if p.get("type") == "image"),
                nombre=nombre, plazo=criterios.get("purchase_timeline"), pago=criterios.get("payment_method"),
                estado_conocido=True, nombre_turno=nombre != nombre_antes,
                plazo_turno=criterios.get("purchase_timeline") != criterios_antes.get("purchase_timeline"),
                pago_turno=criterios.get("payment_method") != criterios_antes.get("payment_method"))
            derivaciones += nuevos
    return salida


def _mensaje_webhook(mensaje, numero, referral):
    instante = int(datetime.fromisoformat(mensaje["ts"]).timestamp())
    cuerpo = {"id": f"wamid.eval.{mensaje['id']}", "from": numero, "timestamp": str(instante)}
    tipo = TIPOS_SIN_TEXTO.get(mensaje["texto"])
    if tipo:
        cuerpo.update({"type": tipo, tipo: {"id": "eval", "mime_type": "application/octet-stream"}})
    else:
        cuerpo.update({"type": "text", "text": {"body": mensaje["texto"] or ""}})
    if referral:
        cuerpo["referral"] = referral
    return cuerpo


def repetir(conversaciones, inventario, campana=None, modo="on", agente=None, al_turno=None, al_terminar_lead=None):
    """{id del mensaje del cliente: Respuesta} para todos los leads (o los de una campaña).

    agente y al_turno: ver repetir_lead. al_terminar_lead(lead): después de cada lead; si devuelve True, se detiene
    (el tope de gasto de eval/agente.py)."""
    fichas = [secciones_de_ficha(m["texto"]) for l in conversaciones["leads"] for m in l["mensajes"] if m["rol"] == "bot"]
    por_omision = next((f for f in reversed(fichas) if f), None)
    salida = {}
    for lead in conversaciones["leads"]:
        if campana and lead.get("campana") != campana:
            continue
        salida.update(repetir_lead(lead, inventario, por_omision, modo, agente, al_turno))
        if al_terminar_lead and al_terminar_lead(lead):
            break
    return salida
