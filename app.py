import contextvars
import copy
import difflib
import hashlib
import hmac
import io
import json
import logging
import os
import re
import unicodedata
import sqlite3
import threading
import time
import uuid
import zipfile

from text_normalizer import LIMA_DISTRICTS, closest_district, is_known_district, normalize_client_text
from datetime import datetime, timedelta, timezone

import requests
from flask import Flask, jsonify, redirect, request

import advisor_notify
import audios
import embedded_signup
import inventory_staging
import rafagas

app = Flask(__name__)
app.register_blueprint(embedded_signup.bp)
app.register_blueprint(inventory_staging.bp)
logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"))
logger = logging.getLogger("arenz")
VERIFY_TOKEN = os.getenv("VERIFY_TOKEN", "")
WHATSAPP_TOKEN = embedded_signup.server_token()
PHONE_NUMBER_ID = os.getenv("PHONE_NUMBER_ID", "")
APP_SECRET = os.getenv("APP_SECRET", "").strip().strip("\"'").strip()
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "")
OPENAI_MODEL = os.getenv("OPENAI_MODEL", "gpt-4.1-mini")
# gpt-4.1-nano was shut down by OpenAI on 2026-10-23; a retired model must not
# silently drop the bot to the scripted flow, so a model_not_found retries here.
OPENAI_FALLBACK_MODEL = os.getenv("OPENAI_FALLBACK_MODEL", "gpt-4.1-mini")
GRAPH_API_VERSION = "v26.0"
# Render injects RENDER_GIT_COMMIT. Without it a deploy can only be assumed, never
# verified, so /health reports the short SHA it is actually running.
SERVICE_COMMIT = os.getenv("RENDER_GIT_COMMIT", "")[:7]


CONVERSACION_IA_OFF = {"off", "0", "false", "no"}


def conversacion_ia_activa():
    """Interruptor CONVERSACION_IA, encendido por defecto (en producción desde el 02/11).

    Solo un apagado explícito ("off", "0", "false", "no") vuelve al comportamiento anterior: si la variable se
    borra, queda vacía o se escribe mal en Render, el bot sigue con la IA conversacional.
    """
    return os.getenv("CONVERSACION_IA", "on").strip().casefold() not in CONVERSACION_IA_OFF


logger.info("CONVERSACION_IA=%s", "on" if conversacion_ia_activa() else "off")

AGENTE_IA_MODOS = ("off", "sombra", "campana", "on")


def agente_ia_modo():
    """Interruptor AGENTE_IA del agente de la etapa 2 (docs/AGENTE_IA_PROPUESTA.md §2.8), apagado por defecto.

    off: solo la v1. sombra: responde la v1 y el agente corre aparte, sin enviar (agente/sombra.py). campana: el
    agente responde a los leads de las unidades con campaña activa (agente/campana.py), con AGENTE_IA_PORCENTAJE para
    un A/B por teléfono; el resto, la v1. on: el agente responde a todos los leads y busca en el inventario
    (agente/busqueda.py); la v1 queda de respaldo. Un valor vacío o mal escrito es off: el agente nunca se enciende por
    error.
    """
    modo = os.getenv("AGENTE_IA", "off").strip().casefold().replace("ñ", "n")
    return modo if modo in AGENTE_IA_MODOS else "off"


def agente_en_sombra():
    return agente_ia_modo() == "sombra"


def agente_atiende_campanas():
    return agente_ia_modo() in ("campana", "on")


def agente_atiende_todos():
    return agente_ia_modo() == "on"


def _agente_ia_porcentaje():
    from agente import campana
    return campana.porcentaje()


logger.info("AGENTE_IA=%s%s", agente_ia_modo(),
            f" (el agente responde a {'todos los leads' if agente_atiende_todos() else 'los leads de campaña'}; "
            f"porcentaje={_agente_ia_porcentaje():g})" if agente_atiende_campanas() else "")
ASSISTANT_NAME = os.getenv("ASSISTANT_NAME", "Cecilia")
COMMERCIAL_BRAND = os.getenv("COMMERCIAL_BRAND", "CREENZIA Inversiones")
PRIVACY_URL = os.getenv("PRIVACY_URL", "https://creenzia-crm.onrender.com/privacidad")
# Aviso de privacidad con botones al primer contacto: apagado por defecto para que la conversación sea directa.
PRIVACY_NOTICE_ENABLED = os.getenv("PRIVACY_NOTICE_ENABLED", "").strip().lower() in ("1", "true", "si", "sí", "yes")
INTRODUCTION = f"Hola, soy {ASSISTANT_NAME}, asistente virtual de {COMMERCIAL_BRAND} 😊 Te ayudo a encontrar tu departamento ideal 🏡 ¿En qué distrito o distritos lo buscas?"
user_sessions = {}

OBSERVATION_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "properties": {
        "intent": {"type": "string", "enum": ["property_search", "new_search", "general_question", "change_criteria", "human_handoff", "greeting", "confirmation", "unknown"]},
        "slot_updates": {"type": "object", "additionalProperties": False, "properties": {"operation": {"type": ["string", "null"]}, "districts": {"type": "array", "items": {"type": "string"}}, "budget_max": {"type": ["number", "null"]}, "currency": {"type": ["string", "null"]}, "bedrooms": {"type": ["integer", "null"]}, "property_type": {"type": ["string", "null"]}, "parking_required": {"type": ["boolean", "null"]}, "preferences": {"type": "array", "items": {"type": "string"}}}, "required": ["operation", "districts", "budget_max", "currency", "bedrooms", "property_type", "parking_required", "preferences"]},
        "criteria_change": {"type": "boolean"},
        "criteria_actions": {"type": "array", "items": {"type": "object", "additionalProperties": False, "properties": {"action": {"type": "string", "enum": ["ADD", "UPDATE", "REMOVE"]}, "field": {"type": "string", "enum": ["districts", "budget_max", "currency", "bedrooms", "property_type", "parking_required", "preferences"]}, "values": {"type": "array", "items": {"type": ["string", "number", "integer", "boolean"]}}}, "required": ["action", "field", "values"]}},
        "user_question": {"type": ["string", "null"]},
        "next_action": {"type": "string", "enum": ["reply", "ask_clarification", "confirm", "search_inventory", "handoff"]},
        "handoff": {"type": "boolean"},
        "assistant_reply": {"type": "string"}
    },
    "required": ["intent", "slot_updates", "criteria_change", "criteria_actions", "user_question", "next_action", "handoff", "assistant_reply"]
}

# ARENZ commercial qualification: what, where, budget, payment, and timing.
COMMERCIAL_FIELDS = {
    "payment_method": {"type": ["string", "null"], "enum": ["contado", "credito", "mixto", "por_definir", "prefiere_no_indicar", None]},
    "credit_status": {"type": ["string", "null"], "enum": ["aprobado", "en_tramite", "por_evaluar", "prefiere_no_indicar", None]},
    "purchase_timeline": {"type": ["string", "null"]},
    "area_min_m2": {"type": ["number", "null"]},
    "bathrooms_min": {"type": ["number", "null"]},
}
_slot_contract = OBSERVATION_SCHEMA["properties"]["slot_updates"]
_slot_contract["properties"].update(COMMERCIAL_FIELDS)
_slot_contract["required"].extend(COMMERCIAL_FIELDS)
OBSERVATION_SCHEMA["properties"]["criteria_actions"]["items"]["properties"]["field"]["enum"].extend(COMMERCIAL_FIELDS)

# CONVERSACION_IA=on: the same single call also classifies the reply to the bot's last question.
CUSTOMER_REPLY_TYPES = ["acepta", "rechaza", "pide_otra_cosa", "queja_repeticion", "cierra", "otra"]
CUSTOMER_REQUESTS = ["ninguno", "otras_opciones", "fotos", "opcion", "cambiar_criterios", "dato_unidad", "asesor",
                     "negociar_precio"]
UNIT_FACTS_ASKED = ["ninguno", "precio", "area", "dormitorios", "banos", "piso", "entrega", "estacionamiento",
                    "ubicacion", "areas_comunes", "otro"]
OBSERVATION_SCHEMA_IA = copy.deepcopy(OBSERVATION_SCHEMA)
OBSERVATION_SCHEMA_IA["properties"]["respuesta_cliente"] = {
    "type": "object", "additionalProperties": False,
    "properties": {"tipo": {"type": "string", "enum": CUSTOMER_REPLY_TYPES},
                   "pedido": {"type": "string", "enum": CUSTOMER_REQUESTS},
                   "opcion": {"type": ["integer", "null"]},
                   "dato": {"type": "string", "enum": UNIT_FACTS_ASKED}},
    "required": ["tipo", "pedido", "opcion", "dato"]}
OBSERVATION_SCHEMA_IA["required"].append("respuesta_cliente")
# Una frase breve y cálida que el bot pone antes de sus preguntas fijas (distrito, presupuesto, dormitorios, pago,
# plazo): con preguntas siempre iguales la conversación se sentía plana (13/11). La pregunta y los datos siguen
# saliendo del código; la frase se descarta si trae cifras, promesas de unidades o preguntas.
OBSERVATION_SCHEMA_IA["properties"]["frase_puente"] = {"type": "string"}
OBSERVATION_SCHEMA_IA["required"].append("frase_puente")
CUSTOMER_REPLY_POLICY = (
    " respuesta_cliente: cómo responde el Mensaje a ultima_pregunta_bot. tipo: acepta (sí, dale, ya pe, simón); "
    "rechaza (no, nel, ninguna); pide_otra_cosa (pide algo distinto aunque empiece con no: otra opción, 'mejor la 2', "
    "fotos, otro distrito, 'ta caro', un dato); queja_repeticion (dice que el bot repite: 'ya me lo dijiste', 'otra "
    "vez?'); cierra (agradece o se despide: 'ok gracias', 'lo voy a pensar', 'chau'); otra (lo demás, incluidas "
    "respuestas de distrito, presupuesto, dormitorios, pago o plazo). opcion: número elegido. dato: dato de la unidad "
    "preguntado. Con ficha_proyecto y dato ubicacion, areas_comunes u otro, responde en assistant_reply con la ficha "
    "(máx. 280 caracteres). En queja_repeticion discúlpate y ofrece otro paso (otra opción, fotos o asesor). "
    "pedido es lo que el Mensaje pide, no lo que el bot ofreció: un 'no' o 'todavía no' a una oferta es rechaza con pedido "
    "ninguno. Si pregunta un dato de la unidad ('¿tiene cochera?', '¿cuánto cuesta?') es pide_otra_cosa con pedido dato_unidad. "
    "Si ofrece otro monto o pide rebaja por la unidad mostrada ('tengo 200 mil, ¿me lo vendes a ese precio?', '¿me lo "
    "dejas en 380?') es pide_otra_cosa con pedido negociar_precio y no cambia el presupuesto. "
    "assistant_reply nunca lleva precios, montos, metrajes, unidad, piso ni disponibilidad, ni repite al bot. "
    "Si el Contexto trae anuncio_que_vio_el_cliente, el cliente llegó por esa publicidad y ya conoce esos datos: "
    "conversa sobre ese departamento con naturalidad usando el anuncio y ficha_proyecto (balcón, cocina, lavandería, "
    "condominio, cercanías, remodelación, financiamiento), sin preguntarle qué busca ni pedirle presupuesto, pago o plazo, "
    "y cierra invitándolo a visitarlo. "
    "frase_puente: una frase breve y cálida (máx. 90 caracteres, con un emoji si queda natural) que reaccione a lo "
    "que dijo el cliente, sin hacer preguntas; sin cifras, montos, metrajes, unidades, disponibilidad ni promesas "
    "como 'tengo' u 'hay opciones'. Ejemplos: 'Chorrillos es una gran zona, cerca al mar 🌊', 'Perfecto, pagar al "
    "contado te da más poder de negociación 👍'. Vacía si no aporta nada."
)


COMMERCIAL_POLICY = (
    f" Preséntate como {ASSISTANT_NAME}, asistente virtual de {COMMERCIAL_BRAND}, con trato cálido y sin presión. "
    "Sigue los cinco filtros QUÉ, DÓNDE, CUÁNTO, CÓMO y CUÁNDO de manera progresiva, "
    "con una sola pregunta por mensaje. Responde primero la consulta concreta; no repitas datos ya conocidos. "
    "En el primer saludo explica brevemente que ayudas a orientar su búsqueda, sin un menú numérico. "
    "QUÉ: operation, property_type, bedrooms, area_min_m2, bathrooms_min, parking_required y preferences. "
    "DÓNDE: districts y preferencias de ubicación. CUÁNTO: budget_max y currency. "
    "Aprovecha todo dato espontáneo aunque corresponda a un filtro posterior; conserva los anteriores "
    "y actualiza únicamente lo que el cliente cambie. No completes datos desconocidos por suposición. "
    "CÓMO: registra payment_method y credit_status solo si el cliente los declara; "
    "no deduzcas solvencia, aprobación de crédito ni capacidad de compra. Nunca pidas DNI, "
    "documentos bancarios ni ingresos para iniciar una búsqueda. CUÁNDO: registra purchase_timeline "
    "literalmente, incluyendo 'sin urgencia' o una negativa a indicarlo. Una negativa es válida: no insistas. "
    "Registra área mínima y baños mínimos en area_min_m2 y bathrooms_min cuando se indiquen. "
    "Si quiere consultarlo con su familia o dice que escribirá después, respeta su espacio: "
    "no añadas preguntas, no prometas seguimientos automáticos ni afirmes que hay una cita agendada. "
    "No uses ejemplos de clientes del contexto como inventario ni como datos de otro cliente. "
    "Solo presenta propiedades devueltas por el inventario autorizado; nunca inventes fotos, precios o disponibilidad. "
    "Para una visita o un asesor, registra una solicitud sin prometer una fecha confirmada. "
    "C2 Inmobiliaria solo comercializa departamentos en VENTA (flat, dúplex, loft): la operación siempre es compra y el "
    "tipo siempre es departamento; nunca preguntes si desea comprar, alquilar o vender, ni qué tipo de inmueble busca. "
    "Pide el presupuesto aclarando que puede indicarlo en soles o en dólares. "
    # Estilo ARENZ tomado de las conversaciones con leads de setiembre y octubre de 2026.
    "Escribe como una asesora por WhatsApp: cercana y cordial, con uno o dos emoticons por mensaje (😊 🏡 📍 📷 🙌), "
    "nunca junto a montos. Si el cliente no menciona un inmueble concreto, no supongas que le interesa alguno: pregunta "
    "qué busca y en qué zona. No prometas descuentos, precio de cochera ni condiciones de pago: un asesor los confirma. "
    "Si quien escribe es agente o corredor inmobiliario que busca para un cliente, trátalo como colaboración y pregunta "
    "qué departamento o zona busca su cliente. Si la respuesta a la última pregunta parece una opción mal escrita "
    "('ahorq' = 'ahora', 'contdo' = 'contado'), interprétala así; si de verdad no se entiende, dilo con amabilidad. "
    "No preguntes si necesita cochera o estacionamiento (casi siempre está por confirmar); si el cliente lo pregunta, "
    "un asesor lo confirma."
)


class LeadStore:
    def __init__(self, path): self.path = path

    def _connect(self):
        parent = os.path.dirname(self.path)
        if parent: os.makedirs(parent, exist_ok=True)
        db = sqlite3.connect(self.path)
        db.row_factory = sqlite3.Row
        db.execute("CREATE TABLE IF NOT EXISTS leads (phone TEXT PRIMARY KEY, created_at TEXT NOT NULL, updated_at TEXT NOT NULL, interest TEXT NOT NULL, conversation TEXT NOT NULL, status TEXT NOT NULL, next_action TEXT NOT NULL)")
        db.execute("CREATE TABLE IF NOT EXISTS processed_messages (message_id TEXT PRIMARY KEY)")
        return db

    def claim_message(self, message_id):
        if not message_id: return True
        db = self._connect()
        try:
            try:
                db.execute("INSERT INTO processed_messages (message_id) VALUES (?)", (message_id,))
                db.commit()
                return True
            except sqlite3.IntegrityError:
                return False
        finally:
            db.close()

    def upsert_lead(self, phone, session, inbound, reply):
        now = datetime.now(timezone.utc).isoformat()
        interest = " | ".join(v for v in (session.get("intent"), session.get("district"), session.get("budget"), session.get("bedrooms")) if v) or "consulta inmobiliaria"
        status = "pendiente_asesor" if session.get("step") == "done" else "en_calificacion"
        next_action = "Contactar al lead" if status == "pendiente_asesor" else "Continuar la calificación por WhatsApp"
        conversation = json.dumps({"last_user_message": inbound, "last_assistant_message": reply}, ensure_ascii=False)
        db = self._connect()
        try:
            db.execute("INSERT INTO leads (phone,created_at,updated_at,interest,conversation,status,next_action) VALUES (?,?,?,?,?,?,?) ON CONFLICT(phone) DO UPDATE SET updated_at=excluded.updated_at,interest=excluded.interest,conversation=excluded.conversation,status=excluded.status,next_action=excluded.next_action", (phone, now, now, interest, conversation, status, next_action))
            db.commit()
        finally:
            db.close()

    def get_lead(self, phone):
        db = self._connect()
        try: row = db.execute("SELECT * FROM leads WHERE phone=?", (phone,)).fetchone()
        finally: db.close()
        return dict(row) if row else None


class SupabaseLeadStore:
    """Small REST adapter for durable MVP lead storage."""
    def __init__(self, url, key):
        self.url = url.rstrip("/")
        self.headers = {"apikey": key, "Authorization": f"Bearer {key}", "Content-Type": "application/json"}

    def claim_message(self, message_id):
        if not message_id:
            return True
        response = requests.post(
            f"{self.url}/rest/v1/processed_messages?on_conflict=message_id",
            headers={**self.headers, "Prefer": "resolution=ignore-duplicates,return=representation"},
            json={"message_id": message_id},
            timeout=10,
        )
        response.raise_for_status()
        return bool(response.json())

    def upsert_lead(self, phone, session, inbound, reply):
        status = "pendiente_asesor" if session.get("step") == "done" else "en_calificacion"
        next_action = "Contactar al lead" if status == "pendiente_asesor" else "Continuar la calificación por WhatsApp"
        existing = self.get_lead(phone) or {}
        incoming = {"intent": session.get("intent"), "district": session.get("district"), "budget": session.get("budget"), "bedrooms": session.get("bedrooms")}
        payload = {"phone": phone, **{field: value if value not in (None, "") else existing.get(field) for field, value in incoming.items()}, "conversation": {"last_user_message": inbound, "last_assistant_message": reply}, "status": status, "next_action": next_action, "updated_at": datetime.now(timezone.utc).isoformat()}
        response = requests.post(f"{self.url}/rest/v1/lead_profiles?on_conflict=phone", headers={**self.headers, "Prefer": "resolution=merge-duplicates,return=minimal"}, json=payload, timeout=10)
        response.raise_for_status()

    def get_lead(self, phone):
        response = requests.get(f"{self.url}/rest/v1/lead_profiles", headers=self.headers, params={"phone": f"eq.{phone}", "select": "*"}, timeout=10)
        response.raise_for_status()
        rows = response.json()
        return rows[0] if rows else None


class ConversationMemoryStore:
    """Durable phone session pointer, search state, and turn history."""
    def __init__(self, url, key):
        self.url = url.rstrip("/")
        self.headers = {"apikey": key, "Authorization": f"Bearer {key}", "Content-Type": "application/json"}

    def load_session(self, phone):
        response = requests.get(f"{self.url}/rest/v1/conversation_sessions", headers=self.headers, params={"phone": f"eq.{phone}", "select": "state,summary,stage"}, timeout=10)
        response.raise_for_status()
        rows = response.json()
        if not rows:
            return None
        session = rows[0]
        active_id = active_search_id(session)
        if active_id:
            search = self.load_search(active_id)
            if search:
                state = dict(session.get("state") or {})
                legacy_searches = state.get("legacy_searches", state.get("searches", {}))
                state["searches"] = dict(legacy_searches) if isinstance(legacy_searches, dict) else {}
                state["searches"][active_id] = search.get("state") or {}
                session["state"] = state
        return session

    def load_search(self, search_id):
        response = requests.get(f"{self.url}/rest/v1/conversation_searches", headers=self.headers, params={"search_id": f"eq.{search_id}", "select": "search_id,phone,operation,state,status,created_at,updated_at,closed_at"}, timeout=10)
        response.raise_for_status()
        rows = response.json()
        return rows[0] if rows else None

    def rpc(self, name, payload):
        response = requests.post(f"{self.url}/rest/v1/rpc/{name}", headers=self.headers, json=payload, timeout=15)
        response.raise_for_status()
        return response.json()

    def claim_work(self, message_id):
        rows = self.rpc("claim_processed_message", {"p_message_id": message_id})
        row = rows[0] if rows else {}
        return row.get("outcome"), row.get("claim_token")

    def finish_work(self, message_id, claim_token):
        # The RPC returns a bare boolean ("true"), not rows: reading rows[0] raised TypeError and every advisor
        # check-in and every message with the bot paused ended in HTTP 500 (since 04/11).
        result = self.rpc("finish_processed_message", {"p_message_id": message_id, "p_claim_token": claim_token})
        if isinstance(result, list):
            first = result[0] if result else None
            result = first.get("finish_processed_message") if isinstance(first, dict) else first
        return bool(result)

    def commit_work(self, payload):
        """Invoke the single database transaction; never fall back to REST writes."""
        # A handoff must land in the same transaction as the turn that promised it,
        # so the escalation variant replaces the call rather than adding a write.
        name = "commit_webhook_message_with_handoff" if payload.get("p_handoff") else "commit_webhook_message"
        rows = self.rpc(name, payload)
        return rows

    def fail_work(self, message_id, claim_token, stage):
        try:
            self.rpc("fail_processed_message", {"p_message_id": message_id, "p_claim_token": claim_token, "p_stage": stage})
        except requests.RequestException:
            logger.error("Unable to record internal failure: stage=%s", stage)

    def photo_batch_create(self, phone, body, message_ids):
        """Registra la pregunta que va tras una tanda de fotos; True si todas ya se entregaron (enviarla ya)."""
        return bool(self.rpc("photo_batch_create", {"p_phone": phone, "p_body": body, "p_message_ids": message_ids}))

    def photo_batch_delivered(self, phone, message_id):
        """Aviso de entrega de una foto; devuelve [{'phone', 'body'}] cuando ya llegó toda la tanda (una sola vez)."""
        rows = self.rpc("photo_batch_delivered", {"p_phone": phone, "p_message_id": message_id})
        return rows if isinstance(rows, list) else []

    def record_delivery(self, message_id, state, code=None):
        response = requests.patch(f"{self.url}/rest/v1/processed_messages", headers={**self.headers, "Prefer": "return=minimal"}, params={"message_id": f"eq.{message_id}", "status": "eq.processed"}, json={"delivery_state": state, "delivery_attempted_at": datetime.now(timezone.utc).isoformat(), "delivery_failure_code": code}, timeout=10)
        response.raise_for_status()

    def close_search(self, search_id, now):
        response = requests.patch(f"{self.url}/rest/v1/conversation_searches", headers={**self.headers, "Prefer": "return=minimal"}, params={"search_id": f"eq.{search_id}"}, json={"status": "inactive", "closed_at": now, "updated_at": now}, timeout=10)
        response.raise_for_status()

    def save_search(self, phone, search_id, state, now):
        payload = {"search_id": search_id, "phone": phone, "operation": state.get("criteria", {}).get("operation"), "state": state, "status": "active", "closed_at": None, "updated_at": now}
        response = requests.post(f"{self.url}/rest/v1/conversation_searches?on_conflict=search_id", headers={**self.headers, "Prefer": "resolution=merge-duplicates,return=minimal"}, json=payload, timeout=10)
        response.raise_for_status()

    def record_turn(self, phone, message_id, inbound, outbound, observation, state, stage, summary, timings=None):
        now = datetime.now(timezone.utc).isoformat()
        active_id = state.get("active_search_id") if isinstance(state, dict) else None
        previous_id = active_search_id(state.get("previous", {})) if isinstance(state, dict) else None
        searches = state.get("searches", {}) if isinstance(state, dict) else {}
        if active_id:
            if previous_id and previous_id != active_id:
                self.close_search(previous_id, now)
            current_search_state = searches.get(active_id, {}) if isinstance(searches, dict) else {}
            self.save_search(phone, active_id, current_search_state, now)
        session_state = {"active_search_id": active_id} if active_id else {}
        legacy_searches = dict(state.get("legacy_searches", {})) if isinstance(state, dict) and isinstance(state.get("legacy_searches", {}), dict) else {}
        legacy_searches.pop(active_id, None)
        if not legacy_searches and isinstance(searches, dict):
            # Preserve only legacy searches in the phone session. The active search
            # is canonical in conversation_searches and is not duplicated here.
            legacy_searches = {search_id: search_state for search_id, search_state in searches.items() if search_id != active_id}
        if legacy_searches:
            session_state["legacy_searches"] = legacy_searches
        session = {"phone": phone, "stage": stage, "state": session_state, "summary": summary, "updated_at": now}
        started_at = time.monotonic()
        response = requests.post(f"{self.url}/rest/v1/conversation_sessions?on_conflict=phone", headers={**self.headers, "Prefer": "resolution=merge-duplicates,return=minimal"}, json=session, timeout=10)
        response.raise_for_status()
        if timings is not None:
            timings["session_write_ms"] = round((time.monotonic() - started_at) * 1000)
        messages = [
            {"phone": phone, "search_id": active_id, "message_key": f"in:{message_id}", "direction": "inbound", "content": inbound, "extraction": observation},
            {"phone": phone, "search_id": active_id, "message_key": f"out:{message_id}", "direction": "outbound", "content": outbound, "extraction": None},
        ]
        started_at = time.monotonic()
        response = requests.post(f"{self.url}/rest/v1/conversation_messages?on_conflict=message_key", headers={**self.headers, "Prefer": "resolution=ignore-duplicates,return=minimal"}, json=messages, timeout=10)
        response.raise_for_status()
        if timings is not None:
            timings["messages_write_ms"] = round((time.monotonic() - started_at) * 1000)

    def record_observation(self, phone, message_id, inbound, outbound, observation):
        self.record_turn(phone, message_id, inbound, outbound, observation, {}, "observation", "Observación IA almacenada; no controla el flujo productivo.")


def get_lead_store():
    supabase_url, supabase_key = os.getenv("SUPABASE_URL", ""), os.getenv("SUPABASE_KEY", "")
    if supabase_url and supabase_key:
        return SupabaseLeadStore(supabase_url, supabase_key)
    return LeadStore(os.getenv("LEADS_DB_PATH", "leads.db"))


def get_conversation_memory_store():
    supabase_url, supabase_key = os.getenv("SUPABASE_URL", ""), os.getenv("SUPABASE_KEY", "")
    return ConversationMemoryStore(supabase_url, supabase_key) if supabase_url and supabase_key else None


@app.route("/", methods=["GET"])
def home():
    return '<html lang="es"><head><title>CREENZIA Inversiones | Servicios Inmobiliarios</title></head><body><h1>CREENZIA Inversiones</h1><h2>Servicios Inmobiliarios</h2><p>CREENZIA Inversiones brinda orientación y atención inmobiliaria.</p><p><a href="/privacy">Política de Privacidad</a></p><p>© 2026 CREENZIA Inversiones</p></body></html>', 200


@app.route("/privacy", methods=["GET"])
def privacy():
    """La política vigente es la de CREENZIA Inversiones (responsable del banco de datos)."""
    return redirect(PRIVACY_URL, code=302)


@app.route("/logo.png", methods=["GET"])
def logo():
    response = app.send_static_file("arenz-icono-1024.png")
    response.headers["Access-Control-Allow-Origin"] = "*"
    return response


@app.route("/terminos", methods=["GET"])
def terms():
    return redirect(PRIVACY_URL, code=302)


@app.route("/data-deletion", methods=["GET"])
def data_deletion():
    return redirect(PRIVACY_URL + "#derechos", code=302)


def supabase_cron_token_valid(memory, given):
    """La clave con la que Supabase (pg_cron, cada 10 min) llama al seguimiento: vive solo en su bóveda (vault) y se
    valida con una función que solo puede usar la clave de servicio. 04/12: GitHub Actions corría la tarea "cada hora"
    unas dos veces al día y ningún seguimiento llegó a salir."""
    if not memory or not given or len(given) < 32:
        return False
    try:
        return memory.rpc("followups_cron_token_valid", {"p_token": given}) is True
    except (requests.RequestException, ValueError):
        logger.warning("Supabase cron token check unavailable")
        return False


def keep_agent_ready():
    """Con el agente encendido (sombra, campana u on), una llamada corta al modelo si lleva horas sin uso, en un hilo:
    así el primer cliente del día no espera (agente/modelos.py, mantener_listo). No envía nada a nadie."""
    if agente_ia_modo() == "off":
        return
    try:
        from agente import bucle, modelos as agent_models
        fixed, tools = bucle.pedido_fijo(agente_atiende_todos())
        threading.Thread(target=agent_models.mantener_listo, args=(agent_models.desde_entorno(), fixed, tools),
                         name="agente-listo", daemon=True).start()
    except Exception as error:  # noqa: BLE001 — es una preparación: nunca afecta a los seguimientos
        logger.warning("Agent warm-up not started: category=%s", type(error).__name__)


@app.route("/tareas/seguimientos", methods=["POST"])
def run_followups_task():
    """Seguimiento automático, llamado cada 10 min por Supabase (pg_cron, sql/seguimiento_cron.sql) y como respaldo por
    .github/workflows/seguimientos.yml. Costo 0.

    Protegido con X-Cron-Token: CRON_TOKEN de Render o la clave de la bóveda de Supabase. No envía nada si
    SEGUIMIENTO_AUTOMATICO no es 'on'.
    """
    token, given = os.getenv("CRON_TOKEN", ""), request.headers.get("X-Cron-Token", "")
    memory = get_conversation_memory_store()
    valid = bool(token and given and hmac.compare_digest(given, token)) or supabase_cron_token_valid(memory, given)
    if not valid:
        return (jsonify({"status": "not_configured"}), 503) if not token and not memory else (jsonify({"status": "forbidden"}), 403)
    keep_agent_ready()
    if os.getenv("SEGUIMIENTO_AUTOMATICO", "off").strip().lower() != "on":
        return jsonify({"status": "off"}), 200
    if not memory:
        return jsonify({"status": "no_memory"}), 503
    import followups  # followups importa app: se carga aquí para evitar el ciclo
    try:
        results = followups.run(followups.FollowupStore(memory))
    except requests.RequestException as error:
        logger.warning("Follow-up task failed: category=%s", type(error).__name__)
        return jsonify({"status": "error"}), 502
    counts = {}
    for _, outcome, _ in results:
        counts[outcome] = counts.get(outcome, 0) + 1
    return jsonify({"status": "ok", "results": counts}), 200


def cron_request_valid(memory):
    token, given = os.getenv("CRON_TOKEN", ""), request.headers.get("X-Cron-Token", "")
    return bool(token and given and hmac.compare_digest(given, token)) or supabase_cron_token_valid(memory, given)


@app.route("/tareas/lo-que-busca", methods=["POST"])
def run_qualification_task():
    """«Lo que busca» desde todas las fuentes del lead (notas, tareas y WhatsApp); ver qualification_auto.py.

    Lo llama Supabase cada minuto solo si hay leads en cola (sql/crm_lo_que_busca_automatico.sql). Protegido con
    X-Cron-Token (CRON_TOKEN de Render o la clave de la bóveda de Supabase).
    """
    memory = get_conversation_memory_store()
    if not cron_request_valid(memory):
        return jsonify({"status": "forbidden"}), 403
    if not memory:
        return jsonify({"status": "no_memory"}), 503
    anthropic_key = os.getenv("ANTHROPIC_API_KEY", "")
    if not anthropic_key:
        return jsonify({"status": "no_anthropic"}), 503
    import qualification_auto
    try:
        # Desde el 16/12 con Claude (qualification_auto.DEFAULT_MODELS); LO_QUE_BUSCA_MODELO cambia el preferido.
        preferred = os.getenv("LO_QUE_BUSCA_MODELO", "").strip()
        model = ([preferred] if preferred.startswith("claude-") else []) + qualification_auto.DEFAULT_MODELS
        results = qualification_auto.run(qualification_auto.Store(memory), anthropic_key, model, canonical_district,
                                         limit=qualification_auto.RUN_LIMIT,
                                         budget_seconds=qualification_auto.RUN_BUDGET_SECONDS)
    except requests.RequestException as error:
        logger.warning("Qualification task failed: category=%s", type(error).__name__)
        return jsonify({"status": "error"}), 502
    counts = {}
    for _, outcome, _ in results:
        counts[outcome] = counts.get(outcome, 0) + 1
    return jsonify({"status": "ok", "results": counts}), 200


@app.route("/tareas/agente-sombra", methods=["POST"])
def run_agent_shadow_task():
    """Modo sombra del agente IA (agente/sombra.py): el agente atiende los turnos que ya respondió la v1 y guarda su
    propuesta al lado, sin enviar nada. Lo llama Supabase cada minuto solo si hay turnos en cola
    (sql/agente_sombra.sql). Protegido con X-Cron-Token. Corre en un hilo: un turno puede tardar 20 s y gunicorn corta
    las peticiones a los 30 s, y el webhook no debe esperar a la sombra. Con AGENTE_JUEZ_MODELO, un juez califica cada
    propuesta frente a la respuesta de la v1 (agente/juez.py).
    """
    memory = get_conversation_memory_store()
    if not cron_request_valid(memory):
        return jsonify({"status": "forbidden"}), 403
    if not agente_en_sombra():
        return jsonify({"status": "off"}), 200
    if not memory:
        return jsonify({"status": "no_memory"}), 503
    from agente import modelos as agent_models, sombra
    principal, respaldo = agent_models.desde_entorno()
    if principal is None and respaldo is None:
        return jsonify({"status": "no_model"}), 503
    from agente import agenda, juez
    started = sombra.iniciar(sombra.Store(memory), get_inventory_store(), (principal, respaldo), nombre_valido=bare_name,
                             juez=juez.desde_entorno(), agenda=agenda.Agenda(memory),
                             distrito_valido=canonical_district)
    return jsonify({"status": "started" if started else "already_running"}), 202


@app.route("/tareas/inventario-trello", methods=["POST"])
def run_inventory_trello_task():
    """Completa con la tarjeta de Trello la dirección, el n.º de unidad, el estacionamiento y la antigüedad de las
    unidades de las listas de precios (ver inventory_trello.py). Lo llama Supabase cada hora."""
    memory = get_conversation_memory_store()
    if not cron_request_valid(memory):
        return jsonify({"status": "forbidden"}), 403
    import trello_photos, inventory_trello
    credentials = trello_photos.trello_credentials()
    if not credentials:
        return jsonify({"status": "no_trello_keys"}), 503
    if not memory:
        return jsonify({"status": "no_memory"}), 503
    try:
        results = inventory_trello.run(inventory_trello.Store(memory), inventory_trello.TrelloCards(*credentials))
    except requests.RequestException as error:
        logger.warning("Inventory Trello task failed: category=%s", type(error).__name__)
        return jsonify({"status": "error"}), 502
    return jsonify({"status": "ok", "results": results}), 200


@app.route("/tareas/fotos-trello", methods=["GET", "POST"])
def run_trello_photos_task():
    """Carga a Supabase (en JPG) las fotos de Trello que falten; ver trello_photos.py.

    POST la inicia en segundo plano (202); GET muestra su estado. Protegido con CRON_TOKEN (X-Cron-Token).
    """
    token = os.getenv("CRON_TOKEN", "")
    if not token:
        return jsonify({"status": "not_configured"}), 503
    if not hmac.compare_digest(request.headers.get("X-Cron-Token", ""), token):
        return jsonify({"status": "forbidden"}), 403
    import trello_photos
    if request.method == "GET":
        return jsonify(trello_photos.state()), 200
    credentials = trello_photos.trello_credentials()
    supabase_url, supabase_key = os.getenv("SUPABASE_URL", ""), os.getenv("SUPABASE_KEY", "")
    if not credentials:
        return jsonify({"status": "no_trello_keys"}), 503
    if not (supabase_url and supabase_key):
        return jsonify({"status": "no_supabase"}), 503
    # Sin clave de OpenAI no hay revisión visual: las fotos se cargan, pero ninguna se aprueba para clientes.
    reviewer = trello_photos.ImageReviewer(OPENAI_API_KEY, OPENAI_MODEL) if OPENAI_API_KEY else None
    started = trello_photos.start_background(trello_photos.TrelloClient(*credentials),
                                             trello_photos.MediaStore(supabase_url, supabase_key), reviewer)
    return jsonify({"status": "started" if started else "already_running"}), 202


@app.route("/health", methods=["GET"])
def health():
    try:
        store = get_lead_store()
        if isinstance(store, LeadStore): store._connect().close()
        db_ok = True
    except (sqlite3.Error, requests.RequestException): db_ok = False
    ok = all((VERIFY_TOKEN, WHATSAPP_TOKEN, PHONE_NUMBER_ID, APP_SECRET)) and db_ok
    return jsonify({"status": "ok" if ok else "degraded", "commit": SERVICE_COMMIT or "unknown"}), 200 if ok else 503


def generate_reply(sender, text):
    """Existing deterministic qualification flow, retained as fallback."""
    text = text.lower().strip()
    session = user_sessions.get(sender, {"step":"start", "intent":None, "district":None, "budget":None, "bedrooms":None})
    if session["step"] == "start":
        session.update(step="district", intent="compra"); user_sessions[sender] = session
        return INTRODUCTION
    if session["step"] == "intent":
        for intent, words in (("compra",("1","compr")), ("alquiler",("2","alquil")), ("venta",("3","vend"))):
            if any(w in text for w in words):
                session.update(intent=intent, step="district"); user_sessions[sender] = session
                return "Perfecto. ¿En qué distrito o zona estás interesado?"
        if any(w in text for w in ("4","asesor","humano")):
            session.update(intent="asesor", step="done"); user_sessions[sender] = session
            return f"Perfecto. Registraré tu solicitud para que un asesor de {COMMERCIAL_BRAND} continúe contigo."
        return "Indica una opción: 1 Comprar, 2 Alquilar, 3 Vender o 4 Hablar con un asesor."
    if session["step"] == "district":
        session.update(district=text, step="budget"); user_sessions[sender] = session; return "¿Cuál es tu presupuesto aproximado?"
    if session["step"] == "budget":
        if not re.search(r"\d", text):
            return "Para continuar necesito el monto aproximado, por ejemplo: 100 mil dólares."
        session.update(budget=text, step="bedrooms"); user_sessions[sender] = session; return "¿Cuántos dormitorios necesitas?"
    if session["step"] == "bedrooms":
        count = re.search(r"\b(\d{1,2})\b", text)
        if not count:
            return "¿Cuántos dormitorios necesitas? Responde con un número, por ejemplo: 3."
        session.update(bedrooms=count.group(1), step="summary"); user_sessions[sender] = session
        return f"Tengo estos datos:\nOperación: {session['intent']}\nZona: {session['district']}\nPresupuesto: {session['budget']}\nDormitorios: {session['bedrooms']}\n\n¿La información es correcta? Responde Sí o No."
    if session["step"] == "summary":
        if text in ("sí","si"):
            session["step"]="done"; user_sessions[sender]=session; return f"Excelente ✅. Un asesor de {COMMERCIAL_BRAND} podrá continuar contigo."
        if "no" in text:
            session.update(step="district", intent="compra"); user_sessions[sender]=session; return "De acuerdo, empecemos de nuevo. ¿En qué distrito o distritos buscas tu departamento?"
        return "Por favor responde Sí o No."
    return "Tu solicitud ya fue registrada. Si deseas iniciar una nueva búsqueda, escribe NUEVA BÚSQUEDA."



def post_openai_response(payload):
    """POST to the Responses API; on model_not_found, switch once to the fallback model for good."""
    global OPENAI_MODEL
    headers = {"Authorization": f"Bearer {OPENAI_API_KEY}", "Content-Type": "application/json"}
    response = requests.post("https://api.openai.com/v1/responses", headers=headers, json=payload, timeout=15)
    if response.status_code == 404 and payload.get("model") != OPENAI_FALLBACK_MODEL:
        try:
            code = response.json().get("error", {}).get("code")
        except ValueError:
            code = None
        if code == "model_not_found":
            logger.warning("OpenAI model %s not found; switching to %s", payload.get("model"), OPENAI_FALLBACK_MODEL)
            OPENAI_MODEL = OPENAI_FALLBACK_MODEL
            payload = {**payload, "model": OPENAI_FALLBACK_MODEL}
            response = requests.post("https://api.openai.com/v1/responses", headers=headers, json=payload, timeout=15)
    record_openai_usage(payload, response)
    return response


# OpenAI usage of the message being handled, saved with it in Supabase (extraction._uso_openai), so token
# cost per message can be measured from the database without reading Render's logs.
_openai_calls = contextvars.ContextVar("openai_calls", default=None)


def start_openai_usage():
    _openai_calls.set([])


def openai_usage():
    return list(_openai_calls.get() or [])


def record_openai_usage(payload, response):
    """Best effort and silent: usage bookkeeping must never break a turn."""
    calls = _openai_calls.get()
    if calls is None:
        return
    try:
        status = getattr(response, "status_code", None)
        ok = isinstance(status, int) and status < 400
        body = response.json() if ok else {}
        body = body if isinstance(body, dict) else {}
        usage = body.get("usage") if isinstance(body.get("usage"), dict) else {}
        name = ((payload.get("text") or {}).get("format") or {}).get("name")
        kind = ("observacion" if name == "arenz_conversation_observation" else
                "ficha" if "Redacta la ficha" in (payload.get("instructions") or "") else "otra")
        number = lambda key: usage.get(key) if isinstance(usage.get(key), int) else None
        calls.append({"tipo": kind, "modelo": body.get("model") if isinstance(body.get("model"), str) else None,
                      "entrada": number("input_tokens"), "salida": number("output_tokens"), "total": number("total_tokens"),
                      "ok": ok})
    except Exception:  # noqa: BLE001 — never let accounting reach the client's turn
        pass


def generate_ai_reply(sender, text, fallback):
    if not OPENAI_API_KEY: return fallback
    payload = {"model":OPENAI_MODEL, "store":False, "max_output_tokens":220, "instructions":f"Eres {ASSISTANT_NAME}, asistente virtual de {COMMERCIAL_BRAND} en Lima. Responde en español, breve y profesional. No inventes inmuebles, precios ni disponibilidad. Conserva la intención de la respuesta base y pide solo el siguiente dato necesario.", "input":f"Mensaje del usuario: {text}\nRespuesta base: {fallback}"}
    try:
        response = post_openai_response(payload)
        response.raise_for_status()
        return response.json().get("output_text", "").strip() or fallback
    except requests.HTTPError as error:
        logger.warning("AI provider rejected request: status=%s; using deterministic fallback", error.response.status_code if error.response is not None else "unknown")
        return fallback
    except (requests.RequestException, ValueError, AttributeError):
        logger.warning("AI provider unavailable; using deterministic fallback")
        return fallback


def response_output_text(response_body):
    """Read text from either supported Responses API representation."""
    output_text = response_body.get("output_text", "")
    if isinstance(output_text, str) and output_text.strip():
        return output_text
    for output in response_body.get("output", []):
        for content in output.get("content", []):
            if content.get("type") == "output_text" and isinstance(content.get("text"), str):
                return content["text"]
    return ""


def normalized_json_text(output_text):
    """Accept JSON text or a harmless Markdown JSON fence without logging content."""
    text = output_text.strip()
    if text.startswith("```json") and text.endswith("```"):
        return text[7:-3].strip()
    return text


def structured_output_metadata(output_text):
    """Return safe diagnostics without retaining model or user content."""
    text = output_text if isinstance(output_text, str) else ""
    stripped = text.strip()
    initial_type = "fence" if stripped.startswith("```") else "brace" if stripped.startswith("{") else "other"
    normalized = normalized_json_text(text)
    residual_present = False
    if normalized.startswith("{"):
        try:
            _, end = json.JSONDecoder().raw_decode(normalized)
            residual_present = bool(normalized[end:].strip())
        except json.JSONDecodeError:
            pass
    return len(text), initial_type, residual_present


def parse_structured_json(output_text):
    """Parse exactly one JSON object, allowing only trailing whitespace."""
    normalized = normalized_json_text(output_text)
    if not normalized.startswith("{"):
        raise json.JSONDecodeError("expected JSON object", normalized, 0)
    observation, end = json.JSONDecoder().raw_decode(normalized)
    if normalized[end:].strip():
        raise ValueError("json_residual")
    return observation


def response_usage_metadata(response_body, started_at):
    """Return safe, content-free telemetry for a completed Responses API call."""
    usage = response_body.get("usage") if isinstance(response_body, dict) else None
    details = usage.get("output_tokens_details") if isinstance(usage, dict) else None
    return {
        "model": response_body.get("model") if isinstance(response_body, dict) and isinstance(response_body.get("model"), str) else "unknown",
        "usage_available": isinstance(usage, dict),
        "input_tokens": usage.get("input_tokens") if isinstance(usage, dict) else None,
        "output_tokens": usage.get("output_tokens") if isinstance(usage, dict) else None,
        "reasoning_tokens": details.get("reasoning_tokens") if isinstance(details, dict) else None,
        "total_tokens": usage.get("total_tokens") if isinstance(usage, dict) else None,
        "latency_ms": round((time.monotonic() - started_at) * 1000),
    }


def bounded_turn_content(content, direction):
    content = content.strip()
    if direction != "assistant" or len(content) <= 280:
        return content[:280]
    refs = re.findall(r"\bRef\.\s*[A-Za-z0-9-]+", content)[:3]
    prefix = " · ".join(refs) if refs else content[:60]
    prefix = prefix[:100]
    return prefix + " … " + content[-(277 - len(prefix)):]


def recent_conversation_turns(previous, limit=4, raw=False):
    """Return a small durable dialogue window, without internal observation data."""
    state = previous.get("state", {}) if isinstance(previous, dict) else {}
    searches = state.get("searches", {}) if isinstance(state, dict) else {}
    active = state.get("active_search_id") if isinstance(state, dict) else None
    if isinstance(searches, dict) and isinstance(searches.get(active), dict):
        state = searches[active]
    turns = state.get("recent_turns", []) if isinstance(state, dict) else []
    clean = []
    for turn in turns if isinstance(turns, list) else []:
        if not isinstance(turn, dict):
            continue
        direction, content = turn.get("direction"), turn.get("content")
        if direction in ("user", "assistant") and isinstance(content, str) and content.strip():
            clean.append({"direction": direction, "content": content if raw else bounded_turn_content(content, direction)})
    if not clean and isinstance(state, dict):
        for direction, key in (("user", "last_user_message"), ("assistant", "last_assistant_message")):
            content = state.get(key)
            if isinstance(content, str) and content.strip():
                clean.append({"direction": direction, "content": bounded_turn_content(content, direction)})
    return clean[-limit:]


def last_bot_question(previous):
    """The question that closed the bot's last message (what the client is answering)."""
    turns = recent_conversation_turns(previous, limit=8, raw=True) if isinstance(previous, dict) else []
    last = next((t["content"] for t in reversed(turns) if t["direction"] == "assistant"), "")
    visible = customer_visible_reply(last)
    questions = re.findall(r"¿[^¿?]*\?", visible)
    return (questions[-1] if questions else visible[-200:]).strip()


OBSERVATION_CARD_CHARS = 1800


SHORT_ANSWERS = {"chau", "chao", "bye", "adios", "adiós", "nos vemos", "hasta luego"}


def needs_unit_card(message):
    """A bare yes, no, thanks or goodbye is classified without the project card (saves ~500 tokens)."""
    cleaned = " ".join((message or "").casefold().split()).strip(".!¡ ")
    if "?" in cleaned or len(cleaned.split()) > 4:
        return True
    return not (AFFIRMATIVE_PATTERN.match(cleaned) or THANKS_PATTERN.match(cleaned) or cleaned in SHORT_ANSWERS
                or (NEGATIVE_PATTERN.match(cleaned) and "pero" not in cleaned))


def shown_unit_card(previous):
    """Project card of the single unit on screen, so the same call can answer about it."""
    shown = latest_presented_references(previous)
    if (previous or {}).get("stage") not in ("property_detail", "handoff") or len(shown) != 1:
        return ""
    store = get_inventory_store()
    if not store:
        return ""
    try:
        return clean_card_text(store.project_card(shown[0]))[:OBSERVATION_CARD_CHARS]
    except (requests.RequestException, ValueError):
        logger.warning("Project card unavailable for observation")
        return ""


def build_observation_payload(previous, text, raw_text=None):
    """Build a bounded request from durable criteria and recent dialogue."""
    context = {"stage": previous.get("stage") if isinstance(previous, dict) else None, "active_search_id": active_search_id(previous), "criteria": conversation_state(previous), "recent_turns": recent_conversation_turns(previous)}
    conversational = conversacion_ia_activa()
    if conversational:
        context["ultima_pregunta_bot"] = last_bot_question(previous)
        card = shown_unit_card(previous) if needs_unit_card(raw_text or text) else ""
        if card:
            context["ficha_proyecto"] = card
        shown = latest_presented_references(previous)
        if card and len(shown) == 1:
            ad = " ".join(unit_ad_lines(shown[0]))[:OBSERVATION_CARD_CHARS // 2]
            if ad:
                context["anuncio_que_vio_el_cliente"] = ad
        # The AI reads the message as typed: the normalizer folds 'ok gracias' into 'Sí'.
        text = raw_text or text
    payload = {
        "model": OPENAI_MODEL, "store": False, "max_output_tokens": 1200,
        "instructions": "Analiza una conversación inmobiliaria en Lima. Los clientes escriben rápido, con faltas de ortografía, sin tildes, con abreviaturas y jerga peruana (depa = departamento, lucas = soles, k = mil, 'cuartos' o 'habitaciones' = dormitorios): interpreta lo que quieren decir según el contexto de la conversación y la última pregunta del asesor, como lo haría una persona. Extrae solo datos explícitos o altamente confiables. No inventes inmuebles, precios ni disponibilidad. Devuelve únicamente el JSON del esquema. NUEVA BÚSQUEDA es intent new_search. Para cambios usa criteria_actions: ADD agrega, UPDATE reemplaza y REMOVE elimina; 'ya no es necesario' es REMOVE, nunca una preferencia negativa. Estacionamiento/cochera se expresa únicamente con parking_required: 'con estacionamiento', 'con cochera', 'necesito estacionamiento' y 'necesito cochera' son true; 'sin estacionamiento', 'sin cochera', 'no necesito estacionamiento' y 'no necesito cochera' son false. Para cualquier valor explícito usa UPDATE parking_required con una lista unitaria; false significa que no es requisito y no una preferencia negativa. property_type debe usar solo valores canónicos: departamento es el valor para departamento y apartamento; nunca devuelvas apartamento. Un cambio explícito entre compra, alquiler y venta inicia un contexto independiente. assistant_reply debe ser natural, útil y máximo 180 caracteres, exclusivamente sobre búsqueda inmobiliaria, criterios, aclaraciones, compra, alquiler, venta o derivación a un asesor. No introduzcas humor, temas generales, recomendaciones no inmobiliarias ni contenido accesorio; nunca afirmes disponibilidad, recomendación ni características de una propiedad concreta. No preguntes un criterio ya presente en Contexto salvo ambigüedad o conflicto. user_question máximo 120 caracteres; máximo tres distritos y tres preferencias.",
        "text": {"format": {"type": "json_schema", "name": "arenz_conversation_observation", "strict": True, "schema": OBSERVATION_SCHEMA_IA if conversational else OBSERVATION_SCHEMA}},
        "input": f"Contexto: {json.dumps(context, ensure_ascii=False)}\nMensaje: {text}",
    }
    payload["instructions"] += COMMERCIAL_POLICY
    if conversational:
        payload["instructions"] += CUSTOMER_REPLY_POLICY
    return payload


def observe_conversation(sender, text, deterministic_reply, timings=None, previous=None, previous_loaded=False, raw_text=None):
    """Extract structured signals only; never controls the user-facing reply."""
    if not OPENAI_API_KEY:
        return None
    memory = get_conversation_memory_store()
    if not previous_loaded and memory:
        try:
            previous = memory.load_session(sender)
        except requests.RequestException:
            logger.warning("Conversation memory unavailable during observation")
    context_started_at = time.monotonic()
    payload = build_observation_payload(previous, text, raw_text)
    if timings is not None:
        timings["context_ms"] = round((time.monotonic() - context_started_at) * 1000)
    started_at = time.monotonic()
    try:
        response = post_openai_response(payload)
        response.raise_for_status()
        response_body = response.json()
        telemetry = response_usage_metadata(response_body, started_at)
        if timings is not None:
            timings["openai_ms"] = telemetry["latency_ms"]
        logger.info("Conversation observation telemetry: model=%s usage_available=%s input_tokens=%s output_tokens=%s reasoning_tokens=%s total_tokens=%s latency_ms=%s", telemetry["model"], telemetry["usage_available"], telemetry["input_tokens"], telemetry["output_tokens"], telemetry["reasoning_tokens"], telemetry["total_tokens"], telemetry["latency_ms"])
        output_text = response_output_text(response_body)
        if not output_text:
            outputs = response_body.get("output", [])
            content_types = []
            refusal_present = False
            if isinstance(outputs, list):
                for output in outputs:
                    for content in output.get("content", []) if isinstance(output, dict) else []:
                        content_type = content.get("type", "unknown") if isinstance(content, dict) else "unknown"
                        content_types.append(content_type)
                        refusal_present = refusal_present or content_type == "refusal"
            incomplete = response_body.get("incomplete_details", {})
            logger.warning("Conversation observation empty output: output_present=%s content_types=%s refusal_present=%s status=%s incomplete_reason=%s", isinstance(outputs, list), ",".join(sorted(set(content_types))) or "none", refusal_present, response_body.get("status", "unknown"), incomplete.get("reason", "none") if isinstance(incomplete, dict) else "none")
            raise ValueError("empty_output")
        observation = parse_structured_json(output_text)
        required = {"intent", "slot_updates", "criteria_change", "user_question", "next_action", "handoff", "assistant_reply"}
        if not isinstance(observation, dict) or not required.issubset(observation) or not isinstance(observation["slot_updates"], dict):
            raise ValueError("invalid_contract")
        logger.info("Conversation observation: intent=%s next_action=%s slots=%s handoff=%s latency_ms=%s", observation["intent"], observation["next_action"], sum(value is not None and value != [] for value in observation["slot_updates"].values()), observation["handoff"], telemetry["latency_ms"])
        return observation
    except requests.HTTPError as error:
        details = {}
        try:
            details = error.response.json().get("error", {}) if error.response is not None else {}
        except ValueError:
            pass
        logger.warning("Conversation observation unavailable: status=%s code=%s type=%s", error.response.status_code if error.response is not None else "unknown", details.get("code", "unknown"), details.get("type", "unknown"))
    except json.JSONDecodeError:
        output_length, initial_type, residual_present = structured_output_metadata(output_text)
        logger.warning("Conversation observation unavailable: reason=invalid_json output_length=%s initial_type=%s residual_present=%s", output_length, initial_type, residual_present)
    except ValueError as error:
        output_length, initial_type, residual_present = structured_output_metadata(output_text)
        logger.warning("Conversation observation unavailable: reason=%s output_length=%s initial_type=%s residual_present=%s", str(error), output_length, initial_type, residual_present)
    except requests.RequestException as error:
        logger.warning("Conversation observation unavailable: reason=request_failed error_type=%s latency_ms=%s", type(error).__name__, round((time.monotonic() - started_at) * 1000))
    except (KeyError, TypeError, AttributeError) as error:
        logger.warning("Conversation observation unavailable: reason=response_shape_error error_type=%s", type(error).__name__)
    return None


def persist_conversation_observation(sender, message_id, inbound, outbound, observation):
    memory = get_conversation_memory_store()
    if not memory:
        return
    try:
        memory.record_observation(sender, message_id, inbound, outbound, observation)
    except requests.RequestException:
        logger.warning("Conversation observation persistence unavailable")


ALLOWED_OPERATIONS = {"compra", "alquiler", "venta"}
OPERATION_ALIASES = {"comprar": "compra", "alquilar": "alquiler", "vender": "venta"}
ALLOWED_CURRENCIES = {"USD", "PEN"}
CURRENCY_ALIASES = {"dólares": "USD", "dolares": "USD", "dólar": "USD", "dolar": "USD", "$": "USD", "us$": "USD",
                    "soles": "PEN", "sol": "PEN", "s/": "PEN", "s/.": "PEN"}
PROPERTY_TYPE_ALIASES = {"apartamento": "departamento"}
INVENTORY_RULES_VERSION = "p1-v1"
INVENTORY_MAX_RESULTS = 3
INVENTORY_VERIFICATION_DAYS = 7
# Most of the C2 list is priced in soles, while clients often state budgets in dollars;
# matching only same-currency listings hid nearly all of it. Update when the rate moves.
USD_PEN_RATE = float(os.getenv("USD_PEN_RATE", "3.45"))


def budget_in_currency(criteria, currency):
    """The client's budget expressed in a listing's currency, or None if not convertible."""
    budget, own = criteria.get("budget_max"), criteria.get("currency")
    if budget is None or own not in ALLOWED_CURRENCIES or currency not in ALLOWED_CURRENCIES:
        return None
    if own == currency:
        return float(budget)
    return float(budget) * USD_PEN_RATE if own == "USD" else float(budget) / USD_PEN_RATE
THIRD_PARTY = "third_party"


def explicit_operation_from_text(text):
    """Recognize only explicit purchase/rental/sale requests without touching other slots."""
    normalized = " ".join((text or "").casefold().split())
    wants_purchase = bool(re.search(r"\b(?:quiero|busco|deseo)\s+comprar\b|\bcomprar\b|\bcompra\b", normalized))
    wants_rental = bool(re.search(r"\b(?:quiero|busco|deseo)\s+alquilar\b|\balquilar\b|\balquiler\b", normalized))
    wants_sale = bool(re.search(r"\b(?:quiero|deseo)\s+vender\b|\bvender\s+mi\s+(?:departamento|inmueble)\b|\bventa\b", normalized))
    matches = [operation for operation, matched in (("compra", wants_purchase), ("alquiler", wants_rental), ("venta", wants_sale)) if matched]
    if len(matches) != 1:
        return None
    return matches[0]


SPANISH_NUMBERS = dict(zip(
    "cero uno un una dos tres cuatro cinco seis siete ocho nueve diez once doce trece catorce quince dieciseis diecisiete dieciocho diecinueve veinte veintiuno veintiun veintidos veintitres veinticuatro veinticinco veintiseis veintisiete veintiocho veintinueve treinta cuarenta cincuenta sesenta setenta ochenta noventa cien ciento doscientos trescientos cuatrocientos quinientos seiscientos setecientos ochocientos novecientos".split(),
    list(range(0, 2)) + [1, 1] + list(range(2, 22)) + [21] + list(range(22, 30)) + [30, 40, 50, 60, 70, 80, 90, 100, 100, 200, 300, 400, 500, 600, 700, 800, 900]))


def explicit_money_amount(text):
    """Read a single currency-adjacent amount, including Spanish whole numbers."""
    normalized = text.translate(str.maketrans("áéíóú", "aeiou"))
    units = r"(?:dolares?|usd|soles|pen)\b"
    number = r"\d+(?:[.,]\d{3})*(?:[.,]\d{1,2})?(?:\s+mil)?"
    words = "|".join(sorted((*SPANISH_NUMBERS, "y", "mil", "millon", "millones"), key=len, reverse=True))
    written = rf"(?:\b(?:{words})\s+)+"
    candidates = re.findall(rf"(?<![\w.])({number}|{written})\s*(?={units})", normalized)
    for match in re.finditer(rf"(?:us\$|\$|s/)\s*({number})(?![\w.,])", normalized):
        if not re.match(rf"\s*{units}", normalized[match.end():]):
            candidates.append(match.group(1))
    candidates += re.findall(rf"(?<![\w.])({number})\s*(?=\$)", normalized)
    if len(candidates) != 1:
        return None
    value = candidates[0].strip()
    if value[0].isdigit():
        multiplier = 1000 if value.endswith("mil") else 1
        value = value.removesuffix("mil").strip()
        value = re.sub(r"[.,](?=\d{3}(?:[.,]|$))", "", value).replace(",", ".")
        return float(value) * multiplier
    total = group = 0
    for token in value.split():
        if token == "y":
            continue
        if token == "mil":
            total += (group or 1) * 1000
            group = 0
        elif token in {"millon", "millones"}:
            total = (total + group or 1) * 1000000
            group = 0
        else:
            group += SPANISH_NUMBERS[token]
    return float(total + group)


def with_explicit_operation(observation, text):
    """Overlay a deterministic explicit operation while preserving extractor output."""
    operation = explicit_operation_from_text(text)
    normalized = (text or "").casefold()
    usd = bool(re.search(r"\b(?:d[oó]lares?|usd)\b|\$", normalized))
    pen = bool(re.search(r"\b(?:soles|sol|pen)\b|s/", normalized))
    currency = "USD" if usd and not pen else "PEN" if pen and not usd else None
    if not operation and not currency:
        return observation
    result = dict(observation) if isinstance(observation, dict) else {"intent": "change_criteria", "handoff": False}
    slots = dict(result.get("slot_updates", {}))
    if operation:
        slots["operation"] = operation
    if currency:
        slots["currency"] = currency
        # A single explicit amount next to its currency is safe even without AI.
        amount = explicit_money_amount(normalized)
        if amount is not None:
            # Nobody buys a flat for 500: "500 cocos" or "450 lucas" means thousands.
            slots["budget_max"] = amount * 1000 if 10 <= amount < 1000 else amount
        # Discard a stale generated question about a currency just supplied.
        if re.search(r"moneda|usd|pen|d[oó]lares|soles", str(result.get("assistant_reply", "")), re.I):
            result["assistant_reply"] = None
    result["slot_updates"] = slots
    return result


def canonical_property_type(value):
    if not isinstance(value, str):
        return None
    normalized = value.strip().lower()
    return PROPERTY_TYPE_ALIASES.get(normalized, normalized)


def fold_text(value):
    """Lowercase without accents: 'Jesús Maria' and 'jesus maría' fold to the same key."""
    return "".join(c for c in unicodedata.normalize("NFD", value or "") if unicodedata.category(c) != "Mn").casefold().strip()


DISTRICT_ALIASES = {
    "santiago de surco": "Surco", "surco": "Surco", "victoria": "La Victoria", "jesus maria": "Jesús María", "cercado": "Cercado Lima",
    "cercado de lima": "Cercado Lima", "lima cercado": "Cercado Lima", "lima": "Cercado Lima", "magdalena del mar": "Magdalena",
    "brena": "Breña", "san martin de porres": "San Martín de Porres", "smp": "San Martín de Porres",
    "san juan de lurigancho": "San Juan de Lurigancho", "sjl": "San Juan de Lurigancho",
    "san juan de miraflores": "San Juan de Miraflores", "sjm": "San Juan de Miraflores", "la molina": "La Molina",
    "rimac": "Rímac", "lurin": "Lurín", "san isidro": "San Isidro", "san borja": "San Borja", "san miguel": "San Miguel",
}


DISTRICT_LEADING_WORDS = re.compile(r"^(?:en|el|la|distrito\s+de|distrito|urbanizaci[oó]n|urb\.?)\s+", re.IGNORECASE)


def _district_lookup(text):
    found = DISTRICT_ALIASES.get(fold_text(text)) or closest_district(text)
    return found if found and is_known_district(found) else None


def district_in_phrase(text):
    """A known district named inside a longer phrase ("Santa Catalina La Victoria", "urbanización X, distrito de
    Lince"), longest name first; None if there is none. Whole words only, accents ignored."""
    folded = f" {re.sub(r'[^a-z0-9]+', ' ', fold_text(text or ''))} "
    names = {fold_text(name): name for name in LIMA_DISTRICTS}
    names.update({alias: name for alias, name in DISTRICT_ALIASES.items() if len(alias) >= 5 and alias != "lima"})
    for alias in sorted(names, key=len, reverse=True):
        if f" {alias} " in folded and is_known_district(names[alias]):
            return names[alias]
    return None


def canonical_district(value):
    """Known Lima district for a name, or None: an unknown word ("Once", "Lima centro?") never becomes a district.

    The full name is tried before dropping a leading article: dropping "la" first turned "La Victoria" into
    "Victoria" and the bot answered "no te entendí" three times (17/11); La Molina, La Perla and La Punta too.
    """
    text = (value or "").strip()
    while text:
        found = _district_lookup(text)
        if found:
            return found
        shorter = DISTRICT_LEADING_WORDS.sub("", text, count=1)
        if shorter == text:
            break
        text = shorter
    return district_in_phrase(value)


def district_variants(district):
    """Spellings the inventory may use for one district (accented and not), for the exact-match PostgREST filter."""
    words = district.split()
    variants = {""}
    for word in words:
        plain = fold_text(word)
        options = {word, plain.capitalize() if word[:1].isupper() else plain}
        variants = {f"{v} {o}".strip() for v in variants for o in options}
    return sorted(variants)


def validated_slot_updates(slot_updates):
    """Accept only non-empty, bounded criteria from the structured AI contract."""
    if not isinstance(slot_updates, dict):
        return {}
    clean = {}
    operation = slot_updates.get("operation")
    if isinstance(operation, str):
        operation = OPERATION_ALIASES.get(operation.lower(), operation.lower())
        if operation in ALLOWED_OPERATIONS:
            clean["operation"] = operation
    districts = slot_updates.get("districts")
    if isinstance(districts, list):
        districts = [d for d in dict.fromkeys(canonical_district(value) for value in districts
                                              if isinstance(value, str) and 1 <= len(value.strip()) <= 60) if d][:3]
        if districts:
            clean["districts"] = districts
    budget = slot_updates.get("budget_max")
    if isinstance(budget, (int, float)) and 1000 <= budget <= 10000000:
        clean["budget_max"] = int(budget)
    currency = slot_updates.get("currency")
    if isinstance(currency, str):
        currency = CURRENCY_ALIASES.get(currency.strip().casefold(), currency.strip().upper())
        if currency in ALLOWED_CURRENCIES:
            clean["currency"] = currency
    bedrooms = slot_updates.get("bedrooms")
    if isinstance(bedrooms, int) and 0 <= bedrooms <= 20:
        clean["bedrooms"] = bedrooms
    property_type = canonical_property_type(slot_updates.get("property_type"))
    if isinstance(property_type, str) and 1 <= len(property_type) <= 40:
        clean["property_type"] = property_type
    parking_required = slot_updates.get("parking_required")
    if isinstance(parking_required, bool):
        clean["parking_required"] = parking_required
    preferences = slot_updates.get("preferences")
    if isinstance(preferences, list):
        preferences = [value.strip().lower() for value in preferences if isinstance(value, str) and 1 <= len(value.strip()) <= 80][:10]
        if preferences:
            clean["preferences"] = preferences
    for key in ("payment_method", "credit_status"):
        value = slot_updates.get(key)
        if value is not None and value in COMMERCIAL_FIELDS[key]["enum"]:
            clean[key] = value
    timeline = slot_updates.get("purchase_timeline")
    if isinstance(timeline, str) and 1 <= len(timeline.strip()) <= 120:
        clean["purchase_timeline"] = timeline.strip()
    for key, limit in (("area_min_m2", 100000), ("bathrooms_min", 30)):
        value = slot_updates.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool) and 0 < value <= limit:
            clean[key] = value
    return clean


def conversation_state(previous):
    state = previous.get("state", {}) if isinstance(previous, dict) else {}
    searches = state.get("searches", {}) if isinstance(state, dict) else {}
    active = state.get("active_search_id") if isinstance(state, dict) else None
    if isinstance(searches, dict) and active in searches and isinstance(searches[active], dict):
        criteria = searches[active].get("criteria", {})
    else:
        criteria = state.get("criteria", {}) if isinstance(state, dict) else {}
    keys = ("operation", "districts", "budget_max", "currency", "bedrooms", "property_type", "parking_required", "preferences", "delivery_preference", "price_offer", *COMMERCIAL_FIELDS)
    return {key: criteria.get(key) for key in keys if criteria.get(key) not in (None, [], "")}


def active_search_id(previous):
    state = previous.get("state", {}) if isinstance(previous, dict) else {}
    active = state.get("active_search_id") if isinstance(state, dict) else None
    return active if isinstance(active, str) and active != "legacy" else None


RESUME_QUESTION = "¿Quieres retomar tu búsqueda anterior o comenzar una nueva?"
RESUME_AGAIN_QUESTION = "¿La retomamos o prefieres comenzar una nueva?"
NEW_SEARCH_ANSWER = re.compile(r"^(no\b|nueva|nuevo|otra|otro|comenzar|empezar|desde cero|de cero|una nueva)", re.IGNORECASE)


# Frases naturales para empezar de cero (12/11: "Quiero otro nuevo" y "Haz una nueva evaluación, te brindaré otros
# datos" no reiniciaban la búsqueda y el bot repitió tres veces el mismo "no encontré unidades" de Miraflores).
NEW_SEARCH_PHRASE = re.compile(
    r"\bnuev[ao]s?\s+(?:b[uú]squeda|evaluaci[oó]n)\b|\botra\s+(?:b[uú]squeda|evaluaci[oó]n)\b"
    r"|\b(?:empezar|comenzar|iniciar|arrancar|partir|volver\s+a\s+empezar)\s+(?:de\s+)?(?:nuevo|cero)\b|\bdesde\s+cero\b"
    r"|\b(?:quiero|busco|necesito|dame|haz|hagamos)\s+(?:uno|otro|una|otra)\s+nuev[ao]\b|\breiniciar\b"
    r"|\bcambiar\s+(?:toda\s+)?(?:la\s+|mi\s+)?b[uú]squeda\b|\bbuscar\s+otra\s+cosa\b|\bborr[ae]\s+(?:todo|los\s+datos)\b",
    re.IGNORECASE)


def wants_new_search(text):
    return bool(NEW_SEARCH_PHRASE.search(text or ""))


def resume_answer_as_command(previous, text):
    """'No', 'otra', 'nueva'... right after the resume question means a new search; so does a natural request to
    start over ('quiero otro nuevo', 'haz una nueva evaluación') at any point."""
    if not is_new_search_request(text) and wants_new_search(text):
        return "nueva búsqueda"
    asked = ""
    turns = recent_conversation_turns(previous, limit=4) if isinstance(previous, dict) else []
    for turn in turns:
        if turn["direction"] == "assistant":
            asked = turn["content"]
    if (RESUME_QUESTION in asked or RESUME_AGAIN_QUESTION in asked) and NEW_SEARCH_ANSWER.match((text or "").strip()):
        return "nueva búsqueda"
    return text


def is_new_search_request(text):
    normalized = " ".join((text or "").casefold().split())
    return normalized in {"nueva búsqueda", "nueva busqueda", "nueva búsqueda.", "nueva busqueda."}


def sanitize_new_search_observation(observation, user_text=None):
    """Treat an explicit NEW SEARCH command as context control, never criteria."""
    if not is_new_search_request(user_text) or not isinstance(observation, dict):
        return observation
    sanitized = dict(observation)
    sanitized["slot_updates"] = {}
    sanitized["criteria_actions"] = []
    sanitized["criteria_change"] = False
    return sanitized


def search_state_for_turn(previous, observation, user_text=None):
    """Return a backward-compatible multi-search state and its active criteria."""
    old_state = previous.get("state", {}) if isinstance(previous, dict) else {}
    searches = dict(old_state.get("searches", {})) if isinstance(old_state.get("searches"), dict) else {}
    active = old_state.get("active_search_id") if isinstance(old_state, dict) else None
    if not searches and conversation_state(previous):
        active = active_search_id(previous) or str(uuid.uuid4())
        searches[active] = {"criteria": conversation_state(previous)}
    if active == "legacy" and active in searches:
        # Old sessions used the sentinel "legacy"; durable search keys are UUIDs.
        legacy_search = searches[active]
        active = str(uuid.uuid4())
        searches[active] = legacy_search
    slots = validated_slot_updates(observation.get("slot_updates")) if isinstance(observation, dict) else {}
    requested_operation = slots.get("operation")
    starts_new = is_new_search_request(user_text) or (isinstance(observation, dict) and observation.get("intent") == "new_search")
    current = searches.get(active, {}).get("criteria", {}) if active else {}
    if requested_operation and current.get("operation") and requested_operation != current.get("operation"):
        starts_new = True
    create_search = starts_new or (active not in searches and bool(requested_operation))
    if create_search:
        active = str(uuid.uuid4())
        searches[active] = {"criteria": {}}
    if active not in searches:
        return {"active_search_id": None, "searches": searches}, {}
    return {"active_search_id": active, "searches": searches}, searches[active]["criteria"]


def apply_criteria_actions(criteria, actions):
    """Apply explicit mutations so removed values cannot reappear from stale state."""
    result = dict(criteria)
    scalar_update_fields = {"budget_max", "currency", "bedrooms", "property_type", "parking_required", *COMMERCIAL_FIELDS}
    for action in actions if isinstance(actions, list) else []:
        if not isinstance(action, dict):
            continue
        kind, field, values = action.get("action"), action.get("field"), action.get("values")
        if kind not in {"ADD", "UPDATE", "REMOVE"} or field not in {"districts", "budget_max", "currency", "bedrooms", "property_type", "parking_required", "preferences", *COMMERCIAL_FIELDS}:
            continue
        value_for_validation = values
        if kind == "UPDATE" and field in scalar_update_fields and isinstance(values, list) and len(values) == 1:
            value_for_validation = values[0]
        cleaned = validated_slot_updates({field: value_for_validation}).get(field)
        if kind == "REMOVE":
            if field in {"districts", "preferences"} and isinstance(values, list) and values:
                result[field] = [item for item in result.get(field, []) if item not in (cleaned or [])]
                if not result[field]: result.pop(field, None)
            else:
                result.pop(field, None)
        elif kind == "ADD" and field in {"districts", "preferences"}:
            result[field] = list(dict.fromkeys(result.get(field, []) + (cleaned or [])))
        elif cleaned not in (None, [], ""):
            result[field] = cleaned
    return result


def assistant_reply_is_real_estate_scoped(reply):
    """Accept only concise reply segments tied to the supported real-estate flow."""
    domain_terms = ("inmueble", "inmobiliaria", "propiedad", "departamento", "apartamento", "casa", "compra", "comprar", "alquiler", "alquilar", "venta", "vender", "búsqueda", "busqueda", "buscar", "criterio", "distrito", "zona", "presupuesto", "precio", "usd", "pen", "dormitorio", "estacionamiento", "cochera", "asesor", "inventario", "moneda")
    generic_acknowledgements = ("claro", "perfecto", "de acuerdo", "gracias", "claro, puedo ayudarte con esa consulta", "puedo ayudarte")
    neutral_clarifications = ("qué deseas consultar", "que deseas consultar", "en qué puedo ayudarte", "en que puedo ayudarte")
    segments = [re.sub(r"[^\w\s¿¡,;:()'\"/-]", "", segment).strip().casefold() for segment in re.split(r"[.!?]+", reply)]
    segments = [segment for segment in segments if segment]
    return bool(segments) and all(
        any(term in segment for term in domain_terms)
        or segment.strip("¿¡ ") in generic_acknowledgements
        or any(question in segment for question in neutral_clarifications)
        for segment in segments
    )


def usable_assistant_reply(observation, route):
    reply = observation.get("assistant_reply") if isinstance(observation, dict) else None
    if route not in {"conversation", "qualification"} or not isinstance(reply, str):
        return None
    reply = reply.strip()
    if not reply or len(reply) > 280 or reply.count("?") > 1:
        return None
    if re.search(r"alquil|vender|venta o|tipo de (inmueble|propiedad)|casa|terreno|oficina|local comercial", reply, re.IGNORECASE):
        return None
    prohibited = ("tenemos disponible", "encontré", "encontre", "hay disponibilidad", "opción recomendada", "opcion recomendada", "la recomendada", "revisando disponibilidad", "cuenta con", "te mostraré las opciones", "te mostrare las opciones")
    return None if any(term in reply.lower() for term in prohibited) or not assistant_reply_is_real_estate_scoped(reply) else reply


def with_sale_defaults(criteria):
    """C2 only sells apartments: operation and type are implied when the client did not say them."""
    if not isinstance(criteria, dict):
        return criteria
    return {**criteria, "operation": criteria.get("operation") or "compra", "property_type": criteria.get("property_type") or "departamento"}


def turn_matches(store, criteria, previous):
    """(matches, cutoff) para el turno: la búsqueda completa o, si el cliente está viendo una unidad que llegó sin
    calificación (un anuncio, 02/12), esa unidad. Sin esto el bot volvía a pedir el presupuesto después de la ficha."""
    if not store:
        return None, None
    if inventory_ready(criteria):
        return store.find_matches(with_sale_defaults(criteria))
    references = latest_presented_references(previous)
    if (previous or {}).get("stage") in ("property_detail", "handoff") and len(references) == 1:
        try:
            item = store.unit_item(references[0])
        except (requests.RequestException, ValueError, AttributeError):
            logger.warning("Presented unit unavailable")
            item = None
        if item:
            return MatchList([item]), datetime.now(timezone.utc)
    return None, None


def inventory_ready(criteria):
    """Only run a concrete inventory search after the P0 qualification is complete."""
    criteria = with_sale_defaults(criteria)
    required = ("operation", "property_type", "districts", "budget_max", "currency", "bedrooms")
    return (
        isinstance(criteria, dict)
        and criteria.get("operation") in {"compra", "alquiler"}
        and all(criteria.get(key) not in (None, [], "") for key in required)
    )


def public_property_snapshot(property_row, media_rows):
    """Allowlist the only property fields that may reach a prospect."""
    approved_media = [
        {"media_type": row["media_type"], "media_url": row["media_url"]}
        for row in media_rows if row.get("approved_for_client") is True
    ]
    return {
        "public_reference": property_row["public_reference"],
        "operation": property_row["operation"],
        "property_type": property_row["property_type"],
        "district": property_row["district"],
        "zone": property_row.get("zone"),
        "public_location_reference": property_row.get("public_location_reference"),
        "price_amount": property_row["price_amount"],
        "currency": property_row["currency"],
        "bedrooms": property_row.get("bedrooms"),
        "bathrooms": property_row.get("bathrooms"),
        "area_m2": property_row.get("area_m2"),
        "area_total_m2": property_row.get("area_total_m2"),
        "area_built_m2": property_row.get("area_built_m2"),
        "terrace_area_m2": property_row.get("terrace_area_m2"),
        # Provenance travels to the client on purpose: a third-party listing must
        # be shown as such. source_url and advertiser_name stay out — naming the
        # other agency, or linking to it, hands the lead away.
        "provenance": property_row.get("provenance") or "own",
        "parking_spaces": property_row.get("parking_spaces"),
        "features": property_row.get("features") or [],
        "public_description": property_row.get("public_description"),
        "availability_confirmed_at": property_row["availability_confirmed_at"],
        "media": approved_media,
    }


COLLABORATION_CONFIRMED = "collaboration_confirmed"


def collaboration_allows_showing(property_row):
    """A borrowed listing needs the advertiser's consent, not just availability.

    A public advert is not permission to route clients to it. ARENZ's own approval
    cannot stand in for the other agency accepting the referral.
    """
    if property_row.get("provenance") != THIRD_PARTY:
        return True
    return (property_row.get("verification_status") == COLLABORATION_CONFIRMED
            and bool(property_row.get("collaboration_confirmed_at")))


def property_is_eligible(property_row, now=None):
    """The P1 eligibility rule is deterministic and independent of model output."""
    now = now or datetime.now(timezone.utc)
    required = ("public_reference", "operation", "property_type", "district", "price_amount", "currency", "approved_at", "availability_confirmed_at")
    if property_row.get("lifecycle_state") != "active_confirmed" or any(property_row.get(field) in (None, "") for field in required):
        return False
    if not collaboration_allows_showing(property_row):
        return False
    try:
        verified_at = datetime.fromisoformat(property_row["availability_confirmed_at"].replace("Z", "+00:00"))
        verified_at = verified_at if verified_at.tzinfo else verified_at.replace(tzinfo=timezone.utc)
        return verified_at >= now - timedelta(days=INVENTORY_VERIFICATION_DAYS)
    except (TypeError, ValueError, AttributeError):
        return False


def property_matches_criteria(property_row, criteria):
    """P1 hard filters; preferences are intentionally only a small deterministic rank."""
    districts = {fold_text(district) for district in criteria.get("districts", []) if isinstance(district, str)}
    if property_row.get("operation") != criteria.get("operation"):
        return False
    if not criteria.get("any_district") and fold_text(property_row.get("district", "")) not in districts:
        return False
    if canonical_property_type(property_row.get("property_type")) != criteria.get("property_type"):
        return False
    # Unknown parking ("por confirmar") stays in the results; only a unit recorded without parking is dropped.
    if criteria.get("parking_required") is True and property_row.get("parking_spaces") == 0:
        return False
    try:
        for field, minimum in (("bedrooms", criteria.get("bedrooms")),
                               ("bathrooms", criteria.get("bathrooms_min")),
                               ("area_total_m2", criteria.get("area_min_m2"))):
            actual = property_row.get(field)
            if field == "area_total_m2" and actual is None:
                actual = property_row.get("area_m2")
            if minimum is not None and (actual is None or float(actual) < float(minimum)):
                return False
        limit = budget_in_currency(criteria, property_row.get("currency"))
        return limit is not None and float(property_row["price_amount"]) <= limit
    except (KeyError, TypeError, ValueError):
        return False


def property_match_rank(property_row, criteria):
    score = 0
    if property_row.get("bedrooms") == criteria.get("bedrooms"):
        score += 4
    elif isinstance(property_row.get("bedrooms"), int) and property_row["bedrooms"] > criteria.get("bedrooms", 0):
        score += 2
    if property_row.get("parking_spaces"):
        score += 1
    requested = set(criteria.get("preferences") or [])
    score += len(requested.intersection(set(property_row.get("features") or [])))
    return score


DELIVERY_BUCKETS = ("inmediata", "futura", "por_confirmar")
_MONTHS = {"ene": 1, "feb": 2, "mar": 3, "abr": 4, "may": 5, "jun": 6, "jul": 7, "ago": 8, "sep": 9, "set": 9, "oct": 10, "nov": 11, "dic": 12}
_QUARTER_END = {"1er": 3, "2do": 6, "3er": 9, "4to": 12}


def delivery_date(text):
    """(year, month) from a source delivery label such as 'Oct-27', 'Dic 2027' or '1er Tri 2029'."""
    label = (text or "").casefold()
    year = re.search(r"(20\d\d)", label) or re.search(r"[-\s](\d\d)\b", label)
    if not year:
        return None
    y = int(year.group(1)); y = y + 2000 if y < 100 else y
    month = next((m for key, m in _MONTHS.items() if key in label), None)
    quarter = re.search(r"(1er|2do|3er|4to)\s*tri", label)
    if quarter:
        month = _QUARTER_END[quarter.group(1)]
    return y, month or 12


def property_delivery(row, today=None):
    """inmediata, futura or por_confirmar, from the delivery label C2's lists publish."""
    today = today or datetime.now(timezone.utc).date()
    label = re.search(r"Entrega según fuente: ([^.]+)\.", row.get("public_description") or "")
    label = label.group(1).strip() if label else ""
    if re.search(r"entregad|inmediat", label, re.IGNORECASE):
        return "inmediata"
    if not label:
        # Second-hand units from Trello carry no delivery label: they already exist.
        return "inmediata" if row.get("source_name") == "trello" else "por_confirmar"
    when = delivery_date(label)
    if not when:
        return "por_confirmar"
    return "inmediata" if when <= (today.year, today.month) else "futura"


def delivery_summary(rows):
    counts = {bucket: 0 for bucket in DELIVERY_BUCKETS}
    years = []
    for row in rows:
        bucket = property_delivery(row)
        counts[bucket] += 1
        if bucket == "futura":
            label = re.search(r"Entrega según fuente: ([^.]+)\.", row.get("public_description") or "")
            when = delivery_date(label.group(1)) if label else None
            if when:
                years.append(when[0])
    counts["years"] = (min(years), max(years)) if years else None
    return counts


class MatchList(list):
    """Inventory matches plus the per-delivery counts of everything that matched."""
    summary = None


class InventoryStore:
    """Small REST adapter for canonical inventory; it never exposes internal fields."""
    property_fields = ("property_id,public_reference,operation,property_type,district,zone,public_location_reference,"
                      "price_amount,currency,bedrooms,bathrooms,area_m2,area_total_m2,area_built_m2,terrace_area_m2,"
                      "parking_spaces,features,public_description,lifecycle_state,availability_confirmed_at,approved_at,"
                      "provenance,verification_status,collaboration_confirmed_at,source_name")

    def __init__(self, url, key):
        self.url = url.rstrip("/")
        self.headers = {"apikey": key, "Authorization": f"Bearer {key}", "Content-Type": "application/json"}

    def find_matches(self, criteria, now=None):
        now = now or datetime.now(timezone.utc)
        cutoff = now - timedelta(days=INVENTORY_VERIFICATION_DAYS)
        params = {
            "select": self.property_fields,
            "operation": f"eq.{criteria['operation']}",
            "lifecycle_state": "eq.active_confirmed",
            "approved_at": "not.is.null",
            "availability_confirmed_at": f"gte.{cutoff.isoformat()}",
            "or": "(" + ",".join(f"and(currency.eq.{c},price_amount.lte.{budget_in_currency(criteria, c):.2f})"
                                 for c in sorted(ALLOWED_CURRENCIES)) + ")",
            "property_type": f"eq.{criteria['property_type']}",
        }
        if not criteria.get("any_district"):
            params["district"] = "in.(" + ",".join(f'"{v}"' for d in criteria["districts"] for v in district_variants(canonical_district(d) or d)) + ")"
        response = requests.get(f"{self.url}/rest/v1/inventory_properties", headers=self.headers, params=params, timeout=10)
        response.raise_for_status()
        candidates = [row for row in response.json() if property_is_eligible(row, now) and property_matches_criteria(row, criteria)]
        candidates.sort(key=lambda row: (-property_match_rank(row, criteria),
                                         float(row["price_amount"]) / (budget_in_currency(criteria, row["currency"]) or 1),
                                         row["public_reference"]))
        summary = delivery_summary(candidates)
        kept = []
        for bucket in DELIVERY_BUCKETS:
            kept += [row for row in candidates if property_delivery(row) == bucket][:INVENTORY_MAX_RESULTS * 10]
        media_by_property = self._approved_media([row["property_id"] for row in kept])
        matches = MatchList({"property": row, "public": public_property_snapshot(row, media_by_property.get(row["property_id"], [])),
                             "delivery": property_delivery(row)} for row in kept)
        matches.summary = summary
        return matches, cutoff

    def project_card(self, reference):
        """Trello card text for a unit (its own card for second-hand units, else its project's), or ''."""
        if not reference:
            return ""
        return self.card_row(reference).get("card_desc") or ""

    def card_row(self, reference):
        """{'card_desc', 'client_notice'} for a unit, or {}."""
        if not reference:
            return {}
        response = requests.get(f"{self.url}/rest/v1/inventory_card_by_ref", headers=self.headers,
                                params={"select": "card_desc,client_notice", "public_reference": f"eq.{reference}"}, timeout=10)
        response.raise_for_status()
        rows = response.json()
        return rows[0] if rows else {}

    def unit_notice(self, reference):
        return self.card_row(reference).get("client_notice") or ""

    def unit_extras(self, reference):
        """Lo que la ficha del equipo toma del catálogo: cochera en venta aparte y observaciones (solo para el ascensor)."""
        response = requests.get(f"{self.url}/rest/v1/inventory_catalog_cochera", headers=self.headers, timeout=10,
                                params={"select": "observaciones,cochera_desde,cochera_moneda,cochera_leido_at",
                                        "ref": f"eq.{reference}"})
        response.raise_for_status()
        rows = response.json()
        return rows[0] if rows else {}

    def _approved_media(self, property_ids):
        if not property_ids:
            return {}
        response = requests.get(
            f"{self.url}/rest/v1/inventory_property_media",
            headers=self.headers,
            params={"select": "property_id,media_type,media_url,approved_for_client,display_order", "property_id": "in.(" + ",".join(property_ids) + ")", "approved_for_client": "eq.true", "order": "display_order.asc"},
            timeout=10,
        )
        response.raise_for_status()
        grouped = {}
        for row in response.json():
            grouped.setdefault(row["property_id"], []).append(row)
        return grouped

    def unit_row(self, reference):
        response = requests.get(f"{self.url}/rest/v1/inventory_properties", headers=self.headers,
                                params={"select": self.property_fields, "public_reference": f"eq.{reference}"}, timeout=10)
        response.raise_for_status()
        rows = response.json()
        return rows[0] if rows else None

    def ad_unit(self, district, bedrooms, area):
        """La única unidad activa con ese distrito, dormitorios y metraje (±0.05 m²), o None."""
        params = {"select": self.property_fields, "lifecycle_state": "eq.active_confirmed", "approved_at": "not.is.null",
                  "district": "in.(" + ",".join(f'"{v}"' for v in district_variants(district)) + ")",
                  "bedrooms": f"eq.{bedrooms}", "and": f"(area_m2.gte.{area - 0.05:.2f},area_m2.lte.{area + 0.05:.2f})"}
        response = requests.get(f"{self.url}/rest/v1/inventory_properties", headers=self.headers, params=params, timeout=10)
        response.raise_for_status()
        rows = response.json()
        return rows[0] if len(rows) == 1 else None

    def unit_item(self, reference):
        """La unidad como la devuelve find_matches ({'property', 'public', 'delivery'}), o None."""
        row = self.unit_row(reference)
        if not row or row.get("lifecycle_state") != "active_confirmed":
            return None
        media = self._approved_media([row["property_id"]]).get(row["property_id"], [])
        return {"property": row, "public": public_property_snapshot(row, media), "delivery": property_delivery(row)}

    def ad_unit_by_price(self, district, bedrooms, price):
        """La única unidad activa con ese distrito, dormitorios y precio exacto, o None."""
        params = {"select": self.property_fields, "lifecycle_state": "eq.active_confirmed", "approved_at": "not.is.null",
                  "district": "in.(" + ",".join(f'"{v}"' for v in district_variants(district)) + ")",
                  "bedrooms": f"eq.{bedrooms}", "price_amount": f"eq.{price:.2f}"}
        response = requests.get(f"{self.url}/rest/v1/inventory_properties", headers=self.headers, params=params, timeout=10)
        response.raise_for_status()
        rows = response.json()
        return rows[0] if len(rows) == 1 else None

    def active_campaign_references(self):
        response = requests.get(f"{self.url}/rest/v1/crm_ad_campaigns", headers=self.headers, timeout=10,
                                params={"select": "public_reference", "active": "eq.true"})
        response.raise_for_status()
        return [row["public_reference"] for row in response.json() if row.get("public_reference")]

    def campaign_active(self, reference):
        """True si la unidad tiene una campaña de anuncios activa (crm_ad_campaigns): su lead sigue el guion de campaña."""
        response = requests.get(f"{self.url}/rest/v1/crm_ad_campaigns", headers=self.headers, timeout=10,
                                params={"select": "public_reference", "public_reference": f"eq.{reference}", "active": "eq.true"})
        response.raise_for_status()
        return bool(response.json())

    def unit_for_ad(self, source_id):
        """La referencia de la unidad que muestra el anuncio de Meta (crm_ad_units, sql/agente_campana.sql), o None.

        Es la vía más segura: no depende del texto del anuncio. Si la tabla aún no existe o no responde, None y se
        reconoce la unidad por el texto, como hasta ahora."""
        if not source_id:
            return None
        try:
            response = requests.get(f"{self.url}/rest/v1/crm_ad_units", headers=self.headers, timeout=10,
                                    params={"select": "public_reference", "source_id": f"eq.{source_id}",
                                            "active": "eq.true"})
            response.raise_for_status()
            rows = response.json()
        except (requests.RequestException, ValueError):
            logger.warning("Ad unit table unavailable; matching the ad by its text")
            return None
        return rows[0].get("public_reference") if rows and isinstance(rows[0], dict) else None

    def ad_facts(self, reference):
        """Textos de los anuncios activos de la unidad (inventory_ad_facts), aprobados por ARENZ.

        Los datos verificados de la unidad (inventory_unit_attributes: cocina, vista, balcón…) van primero y reemplazan
        las líneas del anuncio sobre el mismo ambiente: el anuncio puede ser aproximado («cocina cerrada»), el dato
        verificado no (Jr. Universo 305: puerta desde el pasillo y mostrador con vista a la sala).
        """
        response = requests.get(f"{self.url}/rest/v1/inventory_ad_facts", headers=self.headers, timeout=10,
                                params={"select": "facts", "public_reference": f"eq.{reference}", "active": "eq.true",
                                        "order": "ad_code.asc"})
        response.raise_for_status()
        texts = [row["facts"] for row in response.json() if row.get("facts")]
        return with_verified_attributes(texts, self.unit_attributes(reference))

    def unit_attributes(self, reference):
        """{atributo: frase verificada} de la unidad; vacío si la tabla no existe o falla."""
        try:
            response = requests.get(f"{self.url}/rest/v1/inventory_unit_attributes", headers=self.headers, timeout=10,
                                    params={"select": "attribute,sentence", "public_reference": f"eq.{reference}"})
            response.raise_for_status()
            return {row["attribute"]: row["sentence"] for row in response.json() if row.get("sentence")}
        except (requests.RequestException, ValueError, KeyError, TypeError):
            return {}

    def recent_ads(self, days=30):
        """Textos de los anuncios por los que llegaron clientes con etiqueta de Meta en los últimos días."""
        since = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
        response = requests.get(f"{self.url}/rest/v1/crm_ad_referrals", headers=self.headers, timeout=10,
                                params={"select": "source_id,headline,body", "received_at": f"gte.{since}",
                                        "order": "received_at.desc", "limit": "100"})
        response.raise_for_status()
        return response.json()

    def photos_for_reference(self, reference, limit=5):
        """Approved photo URLs of one unit, in display order.

        Renders go out too, also for immediate delivery: most delivered units have no real photos yet (19/11).
        """
        row = self.unit_row(reference)
        if not row:
            return []
        media = self._approved_media([row["property_id"]]).get(row["property_id"], [])
        return [m["media_url"] for m in media if m.get("media_type") == "photo"][:limit]

    def immediate_delivery(self, reference):
        row = self.unit_row(reference)
        return bool(row) and property_delivery(row) == "inmediata"

    def closing_question(self, reference):
        """The same closing the ficha would use: visit for immediate delivery, brochure otherwise."""
        row = self.unit_row(reference)
        if row and property_delivery(row) == "inmediata":
            return "¿Quieres que coordinemos una visita al departamento?"
        return "¿Quieres que un asesor te envíe los planos y el brochure del proyecto?"

    def sent_media(self, phone, urls, now=None):
        """Which of these URLs this phone received in the last PHOTO_RESEND_AFTER_HOURS.

        30/11: a client who had seen 11 photos on 2/11 asked again and got only the last 4. Older deliveries no longer
        count, so a client coming back days later gets the full set again.
        """
        if not urls:
            return set()
        since = (now or datetime.now(timezone.utc)) - timedelta(hours=PHOTO_RESEND_AFTER_HOURS)
        response = requests.get(f"{self.url}/rest/v1/media_deliveries", headers=self.headers,
                                params={"select": "media_url", "phone": f"eq.{phone}", "sent_at": f"gte.{since.isoformat()}",
                                        "media_url": "in.(" + ",".join(f'"{u}"' for u in urls) + ")"}, timeout=10)
        response.raise_for_status()
        return {row["media_url"] for row in response.json()}

    def record_media_delivery(self, phone, search_key, url):
        response = requests.post(f"{self.url}/rest/v1/media_deliveries", headers={**self.headers, "Prefer": "return=minimal"},
                                 json={"phone": phone, "search_key": search_key, "media_url": url}, timeout=10)
        response.raise_for_status()

    def record_query(self, search_id, message_id, criteria, cutoff, matches):
        payload = {"search_id": search_id, "request_message_id": message_id, "criteria_snapshot": criteria, "eligibility_cutoff_at": cutoff.isoformat(), "rules_version": INVENTORY_RULES_VERSION, "result_status": "executed" if matches else "no_eligible", "eligible_count": len(matches)}
        response = requests.post(f"{self.url}/rest/v1/inventory_query_log", headers={**self.headers, "Prefer": "return=representation"}, json=payload, timeout=10)
        response.raise_for_status()
        rows = response.json()
        if not rows:
            raise RuntimeError("Inventory query log was not created")
        query_id = rows[0]["query_id"]
        if matches:
            result_rows = [{"query_id": query_id, "property_id": item["property"]["property_id"], "rank_position": index, "presented_to_client": True, "eligibility_snapshot": {"rules_version": INVENTORY_RULES_VERSION, "eligible": True}, "public_snapshot": item["public"]} for index, item in enumerate(matches, start=1)]
            result = requests.post(f"{self.url}/rest/v1/inventory_query_results", headers={**self.headers, "Prefer": "return=minimal"}, json=result_rows, timeout=10)
            result.raise_for_status()


def get_inventory_store():
    supabase_url, supabase_key = os.getenv("SUPABASE_URL", ""), os.getenv("SUPABASE_KEY", "")
    return InventoryStore(supabase_url, supabase_key) if supabase_url and supabase_key else None


THIRD_PARTY_LABEL = "publicada por un tercero"
THIRD_PARTY_NOTE = (f"Las publicadas por terceros no son captaciones de {COMMERCIAL_BRAND}: reconfirmamos "
                    "disponibilidad con el anunciante antes de coordinar una visita.")


def is_third_party(public):
    return (public or {}).get("provenance") == THIRD_PARTY


def format_price(amount, currency):
    """One price format for every message: 'S/ 289,460', 'US$ 190,288', 'S/ 465,070.87' (cents only if any).

    The ficha, the listing, '¿cuánto cuesta?', the counteroffer reply and the advisor notice all use it, so a unit
    never shows two different prices (323 active units have cents)."""
    symbol = {"PEN": "S/", "USD": "US$"}.get(currency, currency or "")
    value = float(amount)
    number = f"{value:,.0f}" if round(value, 2).is_integer() else f"{value:,.2f}"
    return f"{symbol} {number}".strip()


def inventory_reply(matches):
    if not matches:
        return "No encontré opciones verificadas que coincidan exactamente con tus criterios en este momento. Puedo ampliar distrito, presupuesto o derivar tu solicitud a un asesor."
    borrowed = any(is_third_party(item["public"]) for item in matches)
    # Calling a listing ARENZ neither owns nor captured "verificada" would be exactly
    # the false claim this classification exists to prevent.
    own_stock = all((item["public"].get("provenance") or "own") == "own" for item in matches)
    lines = ["Encontré opciones verificadas que coinciden con tus criterios:" if own_stock
             else "Encontré estas opciones para tu búsqueda:"]
    for index, item in enumerate(matches, 1):
        public = item["public"]
        description = public.get("public_description") or ""
        identity = re.match(r"^Proyecto (.*?); unidad (.*?)\.(?:\s|$)", description)
        title = f"{identity.group(1)} · Unidad {identity.group(2)}" if identity else public["property_type"].capitalize()
        lines.append(f"\n{index}. {title} · {public['district']}")
        lines.append(f"Ref. {public['public_reference']}")
        details = [format_price(public["price_amount"], public["currency"])]
        if public.get("bedrooms") is not None:
            details.append(f"{public['bedrooms']:g} dormitorios")
        area = public.get("area_total_m2") or public.get("area_m2")
        if area:
            details.append(f"{float(area):g} m²")
        if public.get("bathrooms") is not None:
            details.append(f"{float(public['bathrooms']):g} baños")
        if public.get("parking_spaces"):
            details.append(f"{public['parking_spaces']} estacionamiento(s)")
        elif public.get("parking_spaces") == 0:
            details.append("sin estacionamiento incluido")
        else:
            details.append("estacionamiento por confirmar")
        if is_third_party(public):
            details.append(THIRD_PARTY_LABEL)
        lines.append(" · ".join(details) + ".")
        if identity:
            for label, pattern in (("Piso", r"\bPiso ([^.]+)\."), ("Entrega según fuente", r"Entrega según fuente: ([^.]+)\.")):
                value = re.search(pattern, description)
                if value:
                    lines.append(f"{label}: {value.group(1)}.")
    if borrowed:
        lines.append(THIRD_PARTY_NOTE)
    return "\n".join(lines)


# "referencia" goes first and the code must contain a digit, so "referencia" is never read as "ref" + "erencia".
PRESENTED_REFERENCE_PATTERN = re.compile(r"\b(?:referencia|ref\.?)\s*((?=[a-z-]*\d)[a-z0-9][a-z0-9-]{1,23})\b", re.IGNORECASE)
CALLBACK_REQUEST_PATTERN = re.compile(r"\bll[aá]mame\b|\bll[aá]menme\b|\bque me llamen\b|\bprefiero (?:una )?llamada\b|\bcont[aá]ct(?:enme|ame) por tel[eé]fono\b")
VISIT_REQUEST_PATTERN = re.compile(r"\bvisita\b|\bvisitar\b|\bver (?:la|el) (?:propiedad|departamento|casa)\b")
PROPERTY_INTEREST_PATTERN = re.compile(r"\bme interesa\b|\bm[aá]s informaci[oó]n\b|\bquiero informaci[oó]n\b")
ADVISOR_REQUEST_PATTERN = re.compile(r"\basesor\b|\bhablar con (?:un|una) (?:persona|humano|humana)\b|\bagente humano\b")
REFERENCED_HANDOFF_TYPES = {"visit", "property_interest"}


def presented_property_references(previous, inventory_matches=None):
    """Only references ARENZ actually showed the client may back a handoff."""
    references = {item["public"]["public_reference"] for item in (inventory_matches or [])
                  if isinstance(item.get("public"), dict) and item["public"].get("public_reference")}
    for turn in recent_conversation_turns(previous):
        if turn.get("direction") == "assistant":
            references.update(PRESENTED_REFERENCE_PATTERN.findall(turn.get("content") or ""))
    return references


def mentioned_property_reference(text, presented):
    """Never fabricate a reference: match only what was previously presented."""
    normalized = " ".join((text or "").casefold().split())
    for reference in sorted(presented, key=len, reverse=True):
        if re.search(rf"(?<![a-z0-9]){re.escape(reference.casefold())}(?![a-z0-9])", normalized):
            return reference
    return None


def latest_presented_references(previous):
    """References of the most recent assistant message that listed units (an advisor note in between does not erase them)."""
    for turn in reversed(recent_conversation_turns(previous, limit=8)):
        if turn["direction"] == "assistant":
            found = list(dict.fromkeys(PRESENTED_REFERENCE_PATTERN.findall(turn["content"])))
            if found:
                return found
    return []


SELECTION_PATTERN = re.compile(r"(?:^|\b(?:opci[oó]n|departamento|depa|dpto|unidad|n[uú]mero|la|el|nro|#)\s*)([1-9])\b")
QUALIFYING_QUESTION = re.compile(r"dormitorios necesitas|pagarlo|para cu[aá]ndo|presupuesto|distrito", re.IGNORECASE)


def numbered_references(previous):
    """{número mostrado: referencia} from the latest listing, so '4' works on the second page."""
    for turn in reversed(recent_conversation_turns(previous, limit=8, raw=True)):
        if turn["direction"] == "assistant" and PRESENTED_REFERENCE_PATTERN.search(turn["content"]):
            pairs = re.findall(r"(?m)^(\d{1,2})\.\s[^\n]*\n[^\n]*?\bRef\.\s*([A-Za-z0-9-]+)", turn["content"])
            return {int(n): ref for n, ref in pairs}
    return {}


def selected_option(previous, text):
    normalized = (text or "").casefold().strip().strip(".!¡¿?")
    turns = recent_conversation_turns(previous)
    last = next((t["content"] for t in reversed(turns) if t["direction"] == "assistant"), "")
    references = latest_presented_references(previous)
    if references and not QUALIFYING_QUESTION.search(last) and len(normalized) <= 80:
        loose = SELECTION_PATTERN.search(normalized)
        if loose and not re.search(r"\d\s*(dorm|m2|m²|mil|k\b|soles|d[oó]lares|ba[ñn]o)", normalized):
            index = int(loose.group(1))
            numbered = numbered_references(previous)
            reference = numbered.get(index) or (references[index - 1] if index <= len(references) else None)
            return {"index": index, "reference": reference, "count": len(references)}
        if len(references) == 1 and "Responde con el número" in last and AFFIRMATIVE_PATTERN.match(" ".join(normalized.split())):
            return {"index": 1, "reference": references[0], "count": 1}
    match = re.fullmatch(r"(?:la\s+|el\s+)?(?:opci[oó]n\s*)?([1-9])", normalized)
    ordinal = {"la primera": 1, "el primero": 1, "primera": 1,
               "la segunda": 2, "el segundo": 2, "segunda": 2,
               "la tercera": 3, "el tercero": 3, "tercera": 3}.get(normalized)
    if not match and ordinal is None:
        return None
    turns = recent_conversation_turns(previous)
    last = next((t["content"] for t in reversed(turns) if t["direction"] == "assistant"), "")
    references = latest_presented_references(previous)
    # A bare count answers a bedroom/payment question, not an old property list.
    if not references or not re.search(r"cu[aá]l de estas|opci[oó]n|elegiste|unidad.*confirmar", last, re.I):
        return None
    index = int(match.group(1)) if match else ordinal
    return {"index": index, "reference": references[index - 1] if index <= len(references) else None,
            "count": len(references)}


def selected_unit_reply(item):
    details = inventory_reply([item]).split("\n", 1)[1].strip()
    details = re.sub(r"^1\.\s*", "", details)
    return "Revisemos esta unidad:\n\n" + details + "\n\n¿Qué característica te gustaría confirmar de esta unidad?"


PHOTO_WORDS = re.compile(r"\bfotos?\b|\bim[aá]genes\b|\bvideos?\b", re.IGNORECASE)
LOCATION_WORDS = re.compile(r"ubica|direcci|d[oó]nde|cerca|referencia|lugares|mapa|avenida|calle|qu[eé] parte|\bqueda\b", re.IGNORECASE)
ADVISOR_OFFER = "¿Quieres que te contacte un asesor?"


PRICE_WORDS = re.compile(r"\bcost\w*|\bprecio|cu[aá]nto (?:cuesta|est[aá]|vale|sale|es)|\bvalor\b", re.IGNORECASE)
AGE_WORDS = re.compile(r"antig[üu]edad|antig[üu]o|cu[aá]ntos a[nñ]os|a[nñ]os tiene", re.IGNORECASE)
CARD_AGE = re.compile(r"antig[üu]edad(?:\s+de)?[^\d\n]{0,12}(\d{1,3})\s*a[nñ]os", re.IGNORECASE)
CARD_MAPS = re.compile(r"https://(?:maps\.app\.goo\.gl|goo\.gl/maps|(?:www\.)?google\.[a-z.]+/maps)/[^\s)\]]+")


# (lo que pregunta el cliente, qué líneas del anuncio lo responden). El anuncio lo aprobó ARENZ y el cliente ya lo vio:
# esas líneas se citan tal cual, con sus cifras (mantenimiento, piso), sin pasar por la IA.
AD_FACT_TOPICS = (
    (r"manten", r"manten"),
    (r"bono|mi\s*vivienda|\bafp\b|cr[eé]dito|financ|hipotecari|pr[eé]stamo|\bbanco", r"mi\s*vivienda|\bafp\b"),
    (r"amobl|amuebl|mueble|equipad", r"amoblado|muebles"),
    (r"cocher|estacionamiento|parking|garaje", r"estacionamiento"),
    (r"requisit|documentos|qu[eé] necesito para", r"mi\s*vivienda|\bafp\b"),
    (r"\bpiso\b|\bnivel\b", r"^piso\b"),
    (r"cocina", r"cocina"),
    (r"balc[oó]n|terraza|\bsala\b", r"balc[oó]n"),
    (r"lavander|\bgas\b", r"lavander|\bgas\b"),
    (r"[aá]reas?\s+(?:verdes|comunes)|juegos|ni[nñ]os|parrilla|\bbbq\b|condominio|segur|vigilan",
     r"[aá]reas verdes|juegos|parrilla|vigilancia|condominio"),
    (r"cerca|alrededor|\bzona\b|avenida|centro comercial|colegio|real plaza", r"\bcerca de\b"),
    (r"remodel|estado|reparaci|arreglo|entrar a vivir|mudar", r"remodelad|listo para"),
)
# Qué líneas del anuncio quedan reemplazadas por cada dato verificado de la unidad (inventory_unit_attributes).
VERIFIED_ATTRIBUTE_LINES = {
    "cocina": r"cocina",
    "vista": r"\bvista\b",
    "balcon": r"balc[oó]n|terraza",
    "lavanderia": r"lavander",
    "areas_comunes": r"[aá]reas? (?:verdes|comunes)|parrilla|juegos para",
    "estacionamiento": r"estacionamiento|cochera",
    "estado": r"remodelad|listo para",
    "dormitorios": r"dormitorio",
    "banos": r"\bba[nñ]os?\b",
}


def with_verified_attributes(texts, attributes):
    """Los textos del anuncio sin las líneas que contradicen un dato verificado, con los datos verificados primero."""
    if not attributes:
        return texts
    patterns = [re.compile(VERIFIED_ATTRIBUTE_LINES.get(name, re.escape(name)), re.IGNORECASE) for name in attributes]
    cleaned = []
    for text in texts:
        lines = [line for line in (text or "").splitlines() if not any(p.search(line) for p in patterns)]
        if any(line.strip() for line in lines):
            cleaned.append("\n".join(lines))
    return ["\n".join(attributes.values())] + cleaned


AD_LINE_PREFIX = re.compile(r"^(?:raz[oó]n\s*\d+|adem[aá]s)\s*:\s*", re.IGNORECASE)


def unit_ad_lines(reference):
    """Las líneas de los anuncios de la unidad, sin repetir; el precio sale siempre del inventario."""
    store = get_inventory_store()
    if not store or not reference:
        return []
    try:
        texts = store.ad_facts(reference)
    except (requests.RequestException, ValueError, AttributeError):
        logger.warning("Ad facts unavailable")
        return []
    lines, seen = [], set()
    for text in texts:
        for line in (text or "").splitlines():
            line = AD_LINE_PREFIX.sub("", line.strip(" •*-\t"))
            key = fold_text(line)
            # El precio sale siempre del inventario: fuera toda línea con "precio" o un monto de venta (S/ 285,000).
            if line and key not in seen and not re.search(r"\bprecio\b|(?:S/|US\$|\$)\s*\d{1,3}(?:[.,]\d{3})+", line, re.IGNORECASE):
                seen.add(key)
                lines.append(line if line.endswith((".", "!")) else line + ".")
    return lines


AD_LINE_WORDING = (
    (re.compile(r"^apto para", re.IGNORECASE), "Sí 😊 Es apto para"),
    (re.compile(r"^mantenimiento aprox\.?", re.IGNORECASE), "El mantenimiento es de aprox."),
    (re.compile(r"^piso (\d+)", re.IGNORECASE), r"Está en el piso \1"),
    (re.compile(r"^cerca de", re.IGNORECASE), "Está cerca de"),
)


AD_AREA_IN_LINE = re.compile(r",?\s*\d+(?:[.,]\d+)?\s*(?:m²|m2|mt2|metros(?: cuadrados)?)", re.IGNORECASE)


def ad_sentence(line):
    # El área sale siempre del inventario, como el precio: el metraje del anuncio no se repite.
    line = AD_AREA_IN_LINE.sub("", line).replace(" ,", ",").strip(" ,")
    line = line if line.endswith((".", "!", "?")) else line + "."
    for pattern, wording in AD_LINE_WORDING:
        if pattern.search(line):
            return pattern.sub(wording, line, count=1)
    return line[:1].upper() + line[1:]


def ad_lines_for(reference, user_text):
    """Las líneas del anuncio que responden lo preguntado, como frases (máx. 2 por tema)."""
    lines = unit_ad_lines(reference) if user_text else []
    found = []
    for question, answer in AD_FACT_TOPICS:
        if re.search(question, user_text, re.IGNORECASE):
            found += [line for line in lines if re.search(answer, line, re.IGNORECASE) and line not in found][:2]
    return [ad_sentence(line) for line in dict.fromkeys(found)]


def unit_follow_up(item, previous=None):
    """Tras responder un dato: a una unidad de entrega inmediata se la invita a visitar (un 'sí' registra la visita),
    sin repetir la invitación del mensaje anterior ni ofrecerla si la visita ya está registrada."""
    if (previous or {}).get("stage") == "handoff":
        return "¿Quieres saber algo más del departamento? 😊"
    if item_delivery(item) == "inmediata" and VISIT_OFFER not in last_bot_message(previous):
        return f"¿Quieres que {VISIT_OFFER} para que lo conozcas? 😊"
    return UNIT_FOLLOW_UP


# 09/12 (Luis, …2913): todo lo que sonaba a financiamiento recibía "Es apto para Bono MiVivienda y fondo AFP", seis
# veces, aunque preguntaba si podía pagar con el banco y decía que no tenía bono. Respuestas propias, escritas por el código.
FIN_NO_BONO = re.compile(r"\bno\b[^.?!]{0,20}\b(?:tengo|cuento con|califico|tiene)\b[^.?!]{0,15}\b(?:bono|mi\s*vivienda|afp|requisitos?)|"
                         r"\b(?:bono|mi\s*vivienda|afp)\b[^.?!]{0,15}\bno\s+(?:tengo|cuento|califico)|"
                         r"\bsin\s+(?:bono|afp)|si\s+no\s+(?:tengo|tiens?|cumplo)", re.IGNORECASE)
FIN_INITIAL = re.compile(r"\binicial\b|cuota inicial|para (?:dar|empezar|separar)|separaci[oó]n|cu[aá]nto (?:doy|hay que dar|piden)",
                         re.IGNORECASE)
FIN_BANK = re.compile(r"\bbanco|financ|\bcr[eé]dito|hipotecari|pr[eé]stamo|\bcuotas?\b|al contado|la contado|\bcontado\b",
                      re.IGNORECASE)
FIN_BOTH_WAYS = "Puedes comprarlo al contado o financiarlo con un crédito hipotecario de un banco."


def financing_answer(item, text):
    """Respuesta sobre cómo pagar, o None. El precio sale del inventario; el resto es información general fija."""
    text = text or ""
    if FIN_NO_BONO.search(text):
        return (f"No hay problema 😊 El Bono MiVivienda y el fondo AFP son opcionales, no son requisitos. {FIN_BOTH_WAYS}")
    if FIN_INITIAL.search(text):
        price = item["public"].get("price_amount") if item else None
        amount = f" (unos {format_price(round(float(price) * 0.10, -2), item['public'].get('currency') or 'PEN')})" if price else ""
        return ("Si lo compras con crédito hipotecario, el banco suele pedir una cuota inicial desde el 10% del precio"
                f"{amount}; el monto exacto lo define el banco según tu evaluación. Un asesor de {COMMERCIAL_BRAND} te ayuda con eso.")
    if FIN_BANK.search(text):
        return FIN_BOTH_WAYS
    return None


def unit_facts_asked(item, user_text):
    """Precio, antigüedad y dirección que el cliente pide, escritos desde el inventario y la tarjeta, nunca por la IA.

    02/12 (…9728): a "Costo, antigüedad" la IA respondió que "los confirma un asesor", con el precio en el inventario y
    la antigüedad en la tarjeta; y a "¿En qué parte queda?" el bot dijo no tener la dirección que la ficha mostraba.
    """
    text, public, sentences = user_text or "", item["public"], []
    card = ""
    if AGE_WORDS.search(text) or LOCATION_WORDS.search(text):
        try:
            # La tarjeta completa: clean_card_text recorta la sección del edificio (antigüedad). Solo se extraen tres
            # datos con patrones fijos; nombres y teléfonos de la tarjeta nunca llegan al cliente.
            card = project_card_text(item) or ""
        except (requests.RequestException, ValueError, AttributeError):
            card = ""
    # "¿Cuánto es el mantenimiento?" pregunta el mantenimiento, no el precio.
    if PRICE_WORDS.search(text) and public.get("price_amount") and not FIN_INITIAL.search(text) and (
            not re.search(r"manten", text, re.IGNORECASE) or re.search(r"\bprecio\b|\bcost", text, re.IGNORECASE)):
        sentences.append(f"El precio es {format_price(public['price_amount'], public['currency'])}.")
    if AGE_WORDS.search(text):
        age = CARD_AGE.search(card)
        sentences.append(f"El edificio tiene {age.group(1)} años de antigüedad." if age else
                         f"La antigüedad exacta te la confirma un asesor de {COMMERCIAL_BRAND}.")
    if LOCATION_WORDS.search(text):
        address = card_address(card)
        maps = CARD_MAPS.search(card)
        if address:
            sentences.append(f"Queda en {address}." + (f" Ubicación en el mapa: {maps.group(0)}" if maps else ""))
    financing = financing_answer(item, text)
    if financing:
        sentences.append(financing)
        # El bono y la AFP solo se mencionan si los preguntó, y nunca a quien dice que no los tiene.
        if re.search(r"bono|mi\s*vivienda|\bafp\b", text, re.IGNORECASE) and not FIN_NO_BONO.search(text):
            sentences += [line for line in ad_lines_for(public.get("public_reference"), text) if line not in sentences]
        else:
            sentences += [line for line in ad_lines_for(public.get("public_reference"), text)
                          if not re.search(r"mi\s*vivienda|\bafp\b", line, re.IGNORECASE)]
    else:
        sentences += ad_lines_for(public.get("public_reference"), text)
    if re.search(r"cu[aá]nto\s*(?:x|por)\s*cu[aá]nto|\bmedidas\b|dimensiones|\bmetraje\b|\bmetros\b|\b[aá]rea\b|tama[nñ]o",
                 text, re.IGNORECASE):
        area = public.get("area_total_m2") or public.get("area_m2")
        if area:
            sentences.append(f"El departamento tiene {float(area):g} m² en total. Las medidas de cada ambiente están en el "
                             f"plano; un asesor de {COMMERCIAL_BRAND} te lo puede enviar.")
    if re.search(r"requisit|documentos", text, re.IGNORECASE):
        sentences.append(f"Un asesor de {COMMERCIAL_BRAND} te explica los requisitos y documentos según cómo vayas a "
                         "comprarlo (crédito hipotecario o contado).")
    if LEGAL_WORDS.search(text):
        # La situación legal nunca la afirma el bot (FICHA_RULES); si hay una carga registrada, se avisa.
        sentences.append(CHARGE_NOTICE if unit_has_charge(public.get("public_reference")) else
                         f"La situación legal del inmueble (hipotecas, cargas o gravámenes) te la confirma un asesor de "
                         f"{COMMERCIAL_BRAND} con la partida registral.")
    return " ".join(sentences) if sentences else None


LEGAL_WORDS = re.compile(r"\bhipoteca\b|\bhipotecad|grav[aá]men|\bcargas?\b|embargo|partida|saneamiento|\bsaneado", re.IGNORECASE)


def unit_has_charge(reference):
    store = get_inventory_store()
    try:
        return bool(store and reference and store.unit_notice(reference) == "carga")
    except (requests.RequestException, ValueError, AttributeError):
        return False


def unit_question_reply(previous, item, user_text, observation):
    """Answer a question about the unit already shown, instead of resending its card."""
    public = item["public"]
    found = re.match(r"^Proyecto (.*?); unidad (.*?)\.", public.get("public_description") or "")
    name = f"{found.group(1)} (unidad {found.group(2)})" if found else f"La unidad Ref. {public['public_reference']}"
    facts = unit_facts_asked(item, user_text)
    if facts:
        return f"{facts} {unit_follow_up(item, previous)}"
    if conversacion_ia_activa():
        # The observation already read the project card: no second OpenAI call.
        natural = ai_reply_text(observation, previous)
        if natural:
            return natural if "?" in natural else f"{natural} {UNIT_FOLLOW_UP}"
    card = "" if conversacion_ia_activa() else clean_card_text(project_card_text(item))
    if card:
        brief = ai_text(
            f"Eres la asesora de {COMMERCIAL_BRAND}. Responde SOLO lo que el cliente pregunta sobre este departamento, en 1 a 3 "
            "líneas para WhatsApp, usando únicamente la tarjeta del proyecto y los datos de la unidad. Si pregunta por ubicación, "
            "da la dirección, 2-3 referencias cercanas y el enlace de Google Maps si existe. Nunca menciones inmobiliaria, "
            "constructora, desarrolladora, contactos ni teléfonos. Si el dato no está, dilo y ofrece que un asesor lo confirme. "
            "Termina con una pregunta breve para continuar.",
            f"Pregunta: {user_text}\nDatos de la unidad: {unit_facts(item)}\nTarjeta del proyecto:\n{card}", 400)
        if brief and brief.strip() != last_assistant_message(previous).strip() and not LEGAL_CLAIM.search(brief):
            return brief
    if LOCATION_WORDS.search(user_text or ""):
        extra = public.get("public_location_reference") or public.get("zone")
        where = f"en {public['district']}" + (f", {extra}" if extra else "")
        if item_delivery(item) == "inmediata":
            follow = f"Un asesor de {COMMERCIAL_BRAND} puede enviarte la ubicación exacta y coordinar una visita al departamento."
        else:
            # Under construction or on plans: there is no unit to visit yet.
            follow = (f"Como el proyecto aún está en construcción, un asesor de {COMMERCIAL_BRAND} puede enviarte la ubicación exacta, "
                      "los planos y el brochure del proyecto, y resolver tus dudas por llamada.")
        reply = f"{name} está {where}. En mi ficha no tengo la dirección exacta ni los lugares cercanos. {follow} {ADVISOR_OFFER}"
    else:
        natural = (None if conversacion_ia_activa() else
                   usable_assistant_reply(observation, "conversation") if isinstance(observation, dict) else None)
        reply = natural or (f"De {name} tengo el precio, dormitorios, área, piso y fecha de entrega que te mostré. "
                            f"Para otros detalles, un asesor de {COMMERCIAL_BRAND} puede ayudarte. {ADVISOR_OFFER}")
    if reply.strip() == last_assistant_message(previous).strip():
        reply = f"Para darte ese detalle con precisión, lo mejor es que te contacte un asesor de {COMMERCIAL_BRAND}. {ADVISOR_OFFER}"
    return reply


def unit_project_name(item):
    found = re.match(r"^Proyecto (.*?); unidad", item["public"].get("public_description") or "")
    return found.group(1) if found else None


def project_card_text(item):
    store = get_inventory_store()
    if not store:
        return ""
    try:
        return store.project_card(item["public"]["public_reference"])
    except (requests.RequestException, ValueError):
        logger.warning("Project card unavailable")
        return ""


CHARGE_NOTICE = ("⚠️ Importante: este inmueble registra una carga que se encuentra en proceso de levantamiento. "
                 f"Para conocer el detalle y cómo afecta la compra, consúltalo con un asesor de {COMMERCIAL_BRAND}.")
NOTICE_TEXTS = {"carga": CHARGE_NOTICE}


def unit_notice_text(item):
    """General client-facing notice for a unit (e.g. a legal charge), '' if none. The internal detail is never shown."""
    store = get_inventory_store()
    if not store:
        return ""
    try:
        code = store.unit_notice(item["public"]["public_reference"])
    except (requests.RequestException, ValueError, AttributeError):
        logger.warning("Unit notice unavailable")
        return ""
    return NOTICE_TEXTS.get(code.strip().casefold(), code.strip()) if code else ""


def with_notice(text, item):
    notice = unit_notice_text(item)
    return f"{text}\n\n{notice}" if notice and notice not in text else text


# "🔍 DATOS DEL EDIFICIO" (antigüedad, pisos) sits right before the 📍 address in 14 cards and holds only public
# building data; cutting at 📍 lost it ("¿cuántos años de antigüedad?" went unanswered on 02/11).
BUILDING_DATA_HEADER = re.compile(r"🔍\W*DATOS DEL? EDIFICIO", re.IGNORECASE)


# 31/10: la ficha que redacta la IA afirmó "📃 Documentos en regla y listo para mudarse" (línea de la tarjeta de un
# inmueble) a dos clientes. La situación legal nunca se afirma: la confirma un asesor con la partida registral, y el
# aviso de carga lo escribe el sistema (CHARGE_NOTICE). Ninguna línea legal de la tarjeta llega a la IA, y ninguna
# respuesta de la IA que afirme algo legal llega al cliente.
LEGAL_CARD_LINE = re.compile(
    r"embargo|hipoteca(?!ri)|grav[aá]men|\bcargas?\b|partida|registral|sunarp|independiz|saneamiento|sanead[oa]|"
    r"en regla|t[ií]tulo de propiedad|\bpapeles\b|documentos?\s+(?:en|al)\s|libre de|situaci[oó]n legal|legalmente",
    re.IGNORECASE)
LEGAL_CLAIM = re.compile(
    r"libre de (?:hipotecas?|cargas?|grav[aá]men(?:es)?|deudas?|embargos?)|"
    r"\bsin (?:ninguna )?(?:hipotecas?|cargas?|grav[aá]men(?:es)?|deudas?|embargos?|problemas legales)\b|"
    r"\bsanead[oa]s?\b|\ben regla\b|\bpapeles (?:en orden|al d[ií]a|completos)\b|"
    r"\bdocumentos? (?:en orden|al d[ií]a|completos)\b|\bindependizad[oa]\b|"
    r"\bno (?:tiene|registra|presenta|hay) (?:ninguna? )?(?:hipotecas?|cargas?|grav[aá]men(?:es)?|deudas?|embargos?)\b|"
    r"\blegalmente (?:limpio|sano|en orden)\b|\btodo (?:est[aá] )?en orden\b", re.IGNORECASE)


def clean_card_text(card):
    """Drop the internal header of a Trello card (owner, contacts, internal comments) before the model sees it."""
    text = card or ""
    start = 0
    for marker in ("📍", "DIRECCI", "UBICACI", "TITULO DEL INMUEBLE", "DESCRIPCI"):
        position = text.find(marker)
        if position > 0:
            start = position
            break
    building = BUILDING_DATA_HEADER.search(text)
    if building and 0 < building.start() < start:
        start = building.start()
    text = text[start:]
    text = re.sub(r"(?im)^.*(n[uú]mero de contacto|contacto de visitas|t[ií]tulares?|empresa desarrolladora|precio al cierre|embargo).*$", "", text)
    # Ningún precio de la tarjeta: puede diferir del inventario (Universo 407: tarjeta S/ 285,000 "negociable",
    # inventario S/ 295,000) y el cliente recibía dos precios distintos.
    text = re.sub(r"(?im)^.*(precio|ratio de venta|negociable).*$", "", text)
    text = "\n".join(line for line in text.split("\n") if not LEGAL_CARD_LINE.search(line))
    return text[:6000]


def unit_facts(item):
    public = item["public"]
    facts = {key: public.get(key) for key in ("public_reference", "district", "property_type", "price_amount", "currency",
                                              "bedrooms", "bathrooms", "area_total_m2", "area_m2", "parking_spaces",
                                              "public_description")}
    facts["entrega"] = {"inmediata": "entrega inmediata", "futura": "en construcción / planos",
                        "por_confirmar": "fecha por confirmar"}[item_delivery(item)]
    return json.dumps(facts, ensure_ascii=False, default=str)


FICHA_RULES = (
    "Eres la asesora de {brand}. Redacta la ficha descriptiva de UN departamento para WhatsApp en español, usando TODA la "
    "información útil de la tarjeta del proyecto y del anuncio, con este orden y omitiendo solo las secciones que no tengan "
    "datos (nunca escribas 'no especificado' ni similares; nunca inventes): una línea '✨' con un resumen de 1-2 frases; "
    "'🏗️ CARACTERÍSTICAS DEL EDIFICIO' (pisos del edificio, antigüedad o etapa, ascensor); '🛋️ DETALLES DEL DEPARTAMENTO' "
    "(sala, comedor, cocina, lavandería, balcón, acabados, estado de conservación, iluminación, ventilación, "
    "intercomunicador, luz o agua independiente, y todo lo que describa los ambientes); '💧 MANTENIMIENTO' (monto "
    "aproximado y qué incluye, tal como dice la tarjeta); '🌟 ÁREAS COMUNES' (cada una que mencione la tarjeta); "
    "'📍 UBICACIÓN' (dirección y urbanización); '📌 ENTORNO Y CONECTIVIDAD' (avenidas, colegios, comercios, parques, "
    "todos los que mencione la tarjeta); '🗺️ GOOGLE MAPS' (solo el enlace si existe); '📑 FINANCIAMIENTO' (crédito "
    "hipotecario, AFP, Bono MiVivienda si aplica), con un emoji por línea. Escribe todas las secciones que tengan datos: "
    "no te quedes en el resumen. El sistema escribe aparte el título, el precio, el estacionamiento, el área, el piso, los "
    "dormitorios, los baños, la vista y la entrega de la unidad: NO los escribas, ni el precio, metrajes ni fechas de "
    "entrega de la tarjeta (el monto del mantenimiento sí). "
    "PROHIBIDO mencionar el nombre de la inmobiliaria, constructora, desarrolladora o empresa comercializadora, titulares, "
    "nombres de contactos internos, teléfonos, 'XXXXX', precios de cierre u observaciones internas, "
    "ni embargos, cargas, hipotecas o situación legal (eso lo informa el sistema aparte). "
    "Sin título y sin pregunta final. Máximo 2500 caracteres. Solo ese texto."
)


# Respaldo de ai_text (ficha comercial y resúmenes): desde el 15/12 la cuenta de OpenAI quedó sin crédito y la ficha
# salía sin su parte descriptiva (ubicación, cercanías, mantenimiento…). Si OpenAI falla o no hay clave, escribe Claude
# con la clave ANTHROPIC_API_KEY de Render: Haiku por defecto (bajo costo) y Sonnet si Haiku falla.
CLAUDE_TEXT_MODELS = [m.strip() for m in os.getenv("CLAUDE_TEXT_MODELS", "claude-haiku-5-5,claude-sonnet-5-5").split(",")
                      if m.strip()]


def claude_text(instructions, content, max_tokens):
    """Texto de Claude (Messages API) o None. Nunca lanza: la respuesta determinista queda como respaldo."""
    api_key = os.getenv("ANTHROPIC_API_KEY", "")
    if not api_key:
        return None
    from agente.modelos import ANTHROPIC_URL, ANTHROPIC_VERSION
    headers = {"x-api-key": api_key, "anthropic-version": ANTHROPIC_VERSION, "content-type": "application/json"}
    for model in CLAUDE_TEXT_MODELS:
        try:
            response = requests.post(ANTHROPIC_URL, headers=headers, timeout=20,
                                     json={"model": model, "max_tokens": max_tokens, "system": instructions,
                                           "messages": [{"role": "user", "content": content}]})
            response.raise_for_status()
            body = response.json()
            text = "".join(b.get("text") or "" for b in body.get("content") or []
                           if isinstance(b, dict) and b.get("type") == "text").strip()
            if text:
                return text
        except (requests.RequestException, ValueError, KeyError, TypeError, AttributeError) as error:
            logger.warning("Claude text unavailable: model=%s category=%s", model, type(error).__name__)
    return None


def ai_text(instructions, content, max_tokens):
    if OPENAI_API_KEY:
        try:
            response = post_openai_response({"model": OPENAI_MODEL, "store": False, "max_output_tokens": max_tokens,
                                             "instructions": instructions, "input": content})
            response.raise_for_status()
            text = (response_output_text(response.json()) or "").strip()
            if text:
                return text
        except (requests.RequestException, ValueError, KeyError, TypeError):
            logger.warning("OpenAI text unavailable; trying Claude")
    text = claude_text(instructions, content, max_tokens)
    if not text:
        logger.warning("AI text unavailable; deterministic reply used")
    return text


FICHA_MONTHS = r"ene|feb|mar|abr|may|jun|jul|ago|sep|set|oct|nov|dic"
# A line the AI wrote with a unit fact (price, area, delivery date, availability) is dropped: the system writes those.
FICHA_LINE_FORBIDDEN = re.compile(
    r"\bprecio\b|\bentrega(?:do|da)?\b.*(?:20\d\d|\b(?:" + FICHA_MONTHS + r")\w*|inmediat|\d-\d\d)", re.IGNORECASE)
FICHA_HEADER_LINE = re.compile(r"^[^\wáéíóúñ]*[A-ZÁÉÍÓÚÑ][A-ZÁÉÍÓÚÑ ,.&/()-]{3,}:?\s*$")


def ficha_closing_question(item):
    return ("¿Quieres que coordinemos una visita al departamento?" if item_delivery(item) == "inmediata"
            else "¿Quieres que un asesor te envíe los planos y el brochure del proyecto?")


def ficha_parking_line(item):
    public = item["public"]
    spaces = public.get("parking_spaces")
    included = "incluido según ficha" in (public.get("public_description") or "")
    if spaces is None:
        return "🚗 Estacionamiento: por confirmar"
    if spaces == 0:
        return "🚗 Sin estacionamiento incluido"
    noun = "estacionamiento" if spaces == 1 else "estacionamientos"
    return f"🚗 {spaces} {noun}" + (" incluido" + ("" if spaces == 1 else "s") if included else ", por confirmar si está incluido en el precio")


def ficha_unit_facts(item):
    """Title, price, parking and the unit's own features, written from the inventory record (never by the AI)."""
    public = item["public"]
    description = public.get("public_description") or ""
    project = unit_project_name(item) or public.get("property_type", "departamento").capitalize()
    lines = [f"🏠 DEPARTAMENTO EN VENTA – {project.upper()}, {public['district'].upper()}"]
    facts = []
    area = public.get("area_total_m2") or public.get("area_m2")
    if area:
        facts.append(f"📐 Área: {float(area):g} m²")
    floor = re.search(r"\bPiso ([^.]+)\.", description)
    if floor:
        facts.append(f"🏢 Piso: {floor.group(1)}")
    if public.get("bedrooms") is not None:
        facts.append(f"🛏️ Dormitorios: {float(public['bedrooms']):g}")
    if public.get("bathrooms") is not None:
        facts.append(f"🛁 Baños: {float(public['bathrooms']):g}")
    view = re.search(r"\bVista ([^.]+)\.", description)
    if view:
        words = view.group(1).strip().split()
        # "INTERIOR B" -> "Interior B": a one-letter tower or block keeps its capital.
        facts.append("🌄 Vista: " + " ".join(w.upper() if len(w) == 1 else (w.capitalize() if i == 0 else w.lower())
                                             for i, w in enumerate(words)))
    when = re.search(r"Entrega según fuente: ([^.]+)\.", description)
    delivery = item_delivery(item)
    label = when.group(1).strip() if when else ""
    # "May-27" -> "May 2027"; the price lists write the year short.
    label = re.sub(r"^([A-Za-zÁÉÍÓÚáéíóú]{3,})[-/ ](\d{2})$", lambda m: f"{m.group(1).capitalize()} 20{m.group(2)}", label)
    facts.append("📅 Entrega inmediata" if delivery == "inmediata" else
                 f"📅 Entrega: {label}" if delivery == "futura" and label else "📅 Entrega: por confirmar")
    return lines, [f"💰 PRECIO DE VENTA: {format_price(public['price_amount'], public['currency'])}", ficha_parking_line(item)], facts


# 17/12: el mantenimiento (p. ej. "S/ 300 aprox. incluyendo agua") es un dato que el cliente pide y la ficha lo debe
# llevar con su monto; las demás cifras de dinero de la IA se siguen quitando (el precio sale del inventario).
MAINTENANCE_LINE = re.compile(r"manten", re.IGNORECASE)


def ficha_ai_sections(text):
    """The AI's summary and descriptive sections, without any line that states a unit fact."""
    kept, in_maintenance = [], False
    for line in (text or "").splitlines():
        if FICHA_HEADER_LINE.match(line.strip().strip("*#_ ")):
            in_maintenance = bool(MAINTENANCE_LINE.search(line))
        money_ok = in_maintenance or MAINTENANCE_LINE.search(line)
        if ((money_ok or not AI_TEXT_FORBIDDEN.search(line)) and not FICHA_LINE_FORBIDDEN.search(line)
                and not LEGAL_CARD_LINE.search(line) and not line.lstrip().startswith(("🏠", "💰", "🚗", "¿"))):
            kept.append(line.rstrip())
    summary = next((line for line in kept if line.lstrip().startswith("✨")), None)
    body = [line for line in kept if line is not summary]
    # A section whose every line was dropped leaves no orphan header behind.
    cleaned = []
    for index, line in enumerate(body):
        if FICHA_HEADER_LINE.match(line.strip()):
            following = next((b for b in body[index + 1:] if b.strip()), None)
            if following is None or FICHA_HEADER_LINE.match(following.strip()):
                continue
        cleaned.append(line)
    return summary, re.sub(r"\n{3,}", "\n\n", "\n".join(cleaned)).strip()


def ad_for_ficha(item):
    lines = unit_ad_lines(item["public"]["public_reference"])
    return ("\nAnuncio de la unidad, aprobado y ya visto por el cliente (úsalo para describir ambientes, condominio, "
            "cercanías y financiamiento):\n" + "\n".join(lines)) if lines else ""


# 23/12: la ficha debe llevar siempre la ubicación. La IA a veces omite el enlace, así que lo garantiza el código.
CARD_MAP_LINK = re.compile(r"https?://(?:maps\.app\.goo\.gl|goo\.gl/maps|(?:www\.)?google\.[a-z.]+/maps|maps\.google\.[a-z.]+|"
                           r"share\.google)[^\s)\]\"<>]*", re.IGNORECASE)


def card_map_link(card):
    """El enlace de Google Maps de la tarjeta de Trello, o ''."""
    found = CARD_MAP_LINK.search(card or "")
    return found.group(0).rstrip(".,;") if found else ""


# 23/12: la ficha del equipo dice la cochera que se vende aparte (inventory_parking) y si el edificio tiene ascensor.
# Antes el ascensor dependía de que la IA lo copiara de la tarjeta, y a veces lo omitía (Paseo Sol 404).
ELEVATOR_NO = re.compile(r"\b(?:sin|no (?:tiene|cuenta con|hay|posee|incluye))\s+(?:\w+\s+)?ascensor|ascensor(?:es)?\W+no\b",
                         re.IGNORECASE)
ELEVATOR_YES = re.compile(r"\b(?:con|tiene|cuenta con|posee|hay)\s+(?:\w+\s+)?ascensor|\b\d+\W+ascensor|"
                          r"\bascensor(?:es)?\W+(?:s[ií]\b|\d)", re.IGNORECASE)
ELEVATOR_AI_LINE = re.compile(r"^\W*(?:edificio )?(?:sin|con|no tiene|cuenta con|tiene)?\W*(?:\d+\W+)?ascensor(?:es)?\W*$",
                              re.IGNORECASE)


def ficha_elevator_line(*sources):
    """'Edificio con/sin ascensor' según la primera fuente que lo diga, o '' si ninguna lo dice o se contradice.

    Solo sale esta frase fija: el resto de las observaciones es interno (cargas, titulares, notas del asesor)."""
    for text in sources:
        no = bool(ELEVATOR_NO.search(text or ""))
        yes = bool(ELEVATOR_YES.search(ELEVATOR_NO.sub(" ", text or "")))
        if no != yes:
            return "🛗 Edificio sin ascensor" if no else "🛗 Edificio con ascensor"
        if no and yes:
            return ""
    return ""


def lima_day(stamp):
    """'2026-12-23T20:51:00+00:00' -> '23/12/2026' en hora de Lima, o ''."""
    try:
        moment = datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))
    except ValueError:
        return ""
    return (moment.astimezone(timezone.utc) - timedelta(hours=5)).strftime("%d/%m/%Y")


def separate_parking_price(row, prefix="cochera_"):
    """'S/ 45,700' de la cochera más barata que se vende aparte, o ''."""
    amount = row.get(f"{prefix}desde")
    return format_price(amount, row.get(f"{prefix}moneda")) if amount else ""


def unit_extras(item):
    store = get_inventory_store()
    if not store:
        return {}
    try:
        return store.unit_extras(item["public"]["public_reference"])
    except (requests.RequestException, ValueError):
        logger.warning("Unit extras unavailable")
        return {}


def full_unit_reply(item, for_advisor=False):
    """The complete ficha, sent once the client picks a unit.

    The title, price, parking, unit features and closing question come from the inventory record; the AI only writes
    the summary and the descriptive sections from the project card. Without the AI the ficha still goes out, with
    every inventory fact. `for_advisor` (el botón Ficha comercial del inventario) deja solo las características y la
    ubicación: sin la referencia interna ni la pregunta final, que son del flujo del agente en el chat (pedido 23/12).
    También agrega la cochera que se vende aparte y el ascensor; el texto del agente en el chat no cambia.
    """
    reference = item["public"]["public_reference"]
    raw_card = project_card_text(item)
    card = clean_card_text(raw_card)
    ad = ad_for_ficha(item)
    text = ai_text(FICHA_RULES.format(brand=COMMERCIAL_BRAND),
                   f"Proyecto y distrito: {unit_project_name(item) or ''}, {item['public']['district']}\n"
                   f"Tarjeta del proyecto:\n{card or '(sin tarjeta)'}" + ad, 1800) if card or ad else None
    summary, sections = ficha_ai_sections(text)
    # Diagnóstico (17/12): cuánto escribió la IA y cuánto quedó tras los filtros, sin el texto.
    logger.info("Ficha AI: ref=%s card_chars=%d ai_chars=%d ai_lines=%d kept_chars=%d", reference, len(card or ""),
                len(text or ""), len((text or "").splitlines()), len(sections or ""))
    title, price, facts = ficha_unit_facts(item)
    if for_advisor:
        extras = unit_extras(item)
        parking = separate_parking_price(extras)
        if parking and item["public"].get("parking_spaces") is None:
            day = lima_day(extras.get("cochera_leido_at"))
            price[-1] = f"🚗 Estacionamiento: se vende aparte, desde {parking}" + (f" (precio al {day})" if day else "")
        elevator = ficha_elevator_line(extras.get("observaciones"), raw_card)
        if elevator:
            facts.insert(next((i + 1 for i, fact in enumerate(facts) if fact.startswith("🏢")), len(facts)), elevator)
            summary, sections = ficha_ai_sections("\n".join(
                line for line in (text or "").splitlines() if not ELEVATOR_AI_LINE.match(line)))
    parts = ["\n".join(title + ([summary] if summary else []) + price),
             "\n".join(["🏡 CARACTERÍSTICAS DEL DEPARTAMENTO"] + facts)]
    if sections:
        parts.append(sections)
    map_link = card_map_link(raw_card)
    if map_link and map_link not in (sections or ""):
        parts.append(f"🗺️ GOOGLE MAPS\n{map_link}")
    if for_advisor:
        return with_notice("\n\n".join(parts), item)
    parts.append(ficha_closing_question(item))
    # The general notice goes last, after the closing question, as the operator asked.
    return with_notice("\n\n".join(parts) + f"\n\nRef. {reference}", item)


def parking_question_reply(item):
    public = item["public"]
    spaces = public.get("parking_spaces")
    reference = public["public_reference"]
    # Corto y en lenguaje del cliente: la versión anterior explicaba el trámite interno del asesor (prueba del 03/11).
    if spaces is None:
        fact = "El estacionamiento de este departamento está por confirmar 🚗"
    elif spaces == 0:
        fact = "Este departamento no incluye estacionamiento en el precio 🚗"
    else:
        fact = f"La ficha registra {spaces} estacionamiento(s), pero falta confirmar si está incluido en el precio 🚗"
    return (f"Ref. {reference}\n{fact} Un asesor de {COMMERCIAL_BRAND} puede confirmarte si hay uno disponible y, si se "
            f"vende por separado, su precio. {ADVISOR_OFFER}")


def is_selected_parking_question(previous, text):
    normalized = (text or "").casefold()
    return ((previous or {}).get("stage") == "property_detail"
            and len(latest_presented_references(previous)) == 1
            and bool(re.search(r"estacionamiento|cochera|parking", normalized))
            and bool(re.search(r"\?|confirm|falta|inclu|cu[aá]nt|precio|disponib|tiene|cuenta", normalized)))


def handoff_request_type(text, reference):
    """Deterministic escalation types. Visit and interest need a real reference."""
    normalized = " ".join((text or "").casefold().split())
    if CALLBACK_REQUEST_PATTERN.search(normalized):
        return "callback"
    if reference and VISIT_REQUEST_PATTERN.search(normalized):
        return "visit"
    if reference and PROPERTY_INTEREST_PATTERN.search(normalized):
        return "property_interest"
    if ADVISOR_REQUEST_PATTERN.search(normalized):
        return "advisor"
    return None


AFFIRMATIVE_PATTERN = re.compile(r"^(?:s[ií]|ok|okay|claro|dale|de acuerdo|por favor|ya|bueno|perfecto)\b[\s,.!]*(?:por favor|gracias|claro)?[\s.!]*$")


VISIT_OFFER = "coordinemos una visita"
BROCHURE_OFFER = "envíe los planos"


def accepted_advisor_offer(previous, user_text):
    """'Sí' right after the bot offered an advisor, a visit or the brochure: which offer was accepted, or None."""
    if not AFFIRMATIVE_PATTERN.match(" ".join((user_text or "").casefold().split())):
        return None
    last = last_assistant_message(previous)
    if VISIT_OFFER in last:
        return "visit"
    if BROCHURE_OFFER in last or PRICE_PROPOSAL_OFFER in last:
        return "property_interest"
    if "te contacte un asesor" in last:
        return "advisor"
    return None


def detected_handoff(previous, observation, user_text, inventory_matches=None):
    """Resolve one escalation per turn, or None to continue the qualification."""
    reference = mentioned_property_reference(user_text, presented_property_references(previous, inventory_matches))
    request_type = handoff_request_type(user_text, reference)
    if (not request_type and isinstance(observation, dict) and (observation.get("handoff") or observation.get("intent") == "human_handoff")
            and re.search(r"asesor|humano|persona|ll[aá]m|contact|visita|agend|hablar con", user_text or "", re.IGNORECASE)):
        # The model's handoff flag alone is not enough: it tends to stick once a handoff happened.
        request_type = "advisor"
    accepted = None if request_type else accepted_advisor_offer(previous, user_text)
    if accepted:
        request_type = accepted
        if accepted in REFERENCED_HANDOFF_TYPES and not reference:
            shown = latest_presented_references(previous)
            reference = shown[0] if len(shown) == 1 else None
            if not reference:
                request_type = "advisor"
    if not request_type:
        return None
    return {"request_type": request_type, "property_reference": reference if request_type in REFERENCED_HANDOFF_TYPES else None}


def handoff_reply(handoff):
    request_type, reference = handoff["request_type"], handoff["property_reference"]
    if request_type == "callback":
        return (f"Perfecto. Registré tu solicitud de llamada; un asesor de {COMMERCIAL_BRAND} coordinará contigo 🙌",
                "Solicitud de llamada registrada con consentimiento explícito.")
    if request_type == "visit":
        return (f"Perfecto. Registré tu solicitud de visita para la referencia {reference}; un asesor de {COMMERCIAL_BRAND} coordinará contigo 🙌",
                f"Solicitud de visita registrada para la referencia {reference}.")
    if request_type == "property_interest":
        return (f"Perfecto. Registré tu interés en la referencia {reference}; un asesor de {COMMERCIAL_BRAND} continuará contigo 🙌",
                f"Interés registrado en la referencia {reference}.")
    return (f"Perfecto. Registraré tu solicitud para que un asesor de {COMMERCIAL_BRAND} continúe contigo 🙌",
            "Solicitud de asesor registrada.")


# The default of commit_consistent_turn and notify_advisor_of_handoff: the v1 rules decide the escalation.
HANDOFF_FROM_RULES = "rules"


def _handoff_payload(phone, handoff, search_id, criteria):
    """Shape the row exactly as the handoff_requests constraints require."""
    consent = handoff["request_type"] == "callback"
    snapshot = {**(criteria or {}), **({"detalle": handoff["detalle"]} if handoff.get("detalle") else {})}
    return {"phone": phone, "search_id": search_id, "request_type": handoff["request_type"],
            "criteria_snapshot": snapshot, "property_reference": handoff["property_reference"],
            "contact_preference": "phone_call" if consent else None, "callback_consent": consent}


# 10/12: solo se reconocían "no me escribas", "no me contacten" y "no me contactes"; "no me escriban", "no me vuelvan a
# escribir" o "dejen de escribirme" seguían la calificación. Solo formas que piden no recibir mensajes: "el asesor no me
# escribió" o "no escribí bien" no lo son. Si a la vez pide otro medio ("no me escriban, llámenme"), no se cierra: puede
# ser un pedido de llamada.
DO_NOT_CONTACT_PATTERN = re.compile(
    r"\bno\s+(?:me|nos)\s+(?:(?:vuelvas?|vuelvan|sigas?|sigan)\s+(?:a\s+)?)?"
    r"(?:escrib(?:a|as|an|ir|iendo)|contact(?:e|es|en|ar|ando)|mand(?:e|es|en)\s+m[aá]s)\b"
    r"|\bdej(?:a|e|en)\s+de\s+(?:escribir|contactar|mandar|enviar)(?:me|nos)\b"
    r"|\bno\s+(?:quiero|deseo)\s+(?:que\s+me\s+(?:sigan\s+)?(?:escrib|contact)\w*|recibir\s+m[aá]s\s+mensajes)",
    re.IGNORECASE)
OTHER_CHANNEL_PATTERN = re.compile(r"\bll[aá]m\w*|\bcorreo\b|\be-?mail\b|\bvisit\w*", re.IGNORECASE)


def asks_not_to_be_contacted(text):
    """El cliente pide no recibir más mensajes (sin pedir otro medio)."""
    return bool(DO_NOT_CONTACT_PATTERN.search(text or "")) and not OTHER_CHANNEL_PATTERN.search(text or "")


def customer_pause_reply(text):
    normalized = " ".join((text or "").casefold().split())
    if asks_not_to_be_contacted(text) or "no me interesa" in normalized:
        return f"Entendido. Respetaré tu decisión y cierro esta consulta. Gracias por escribir a {COMMERCIAL_BRAND}.", "do_not_contact"
    family_review = re.search(r"(?:voy a|quiero|necesito|debo|tengo que|lo)\s+consult\w*.{0,35}(?:familia|hijas|hijos|esposa|esposo|pareja)", normalized)
    if family_review or any(phrase in normalized for phrase in ("consultar con mi familia", "consultarlo con mi familia", "consultarlo con mis hijas", "consultar con mis hijas", "consultarlo con mi esposa", "consultarlo con mi esposo", "lo voy a consultar", "te escribo después", "te escribo luego", "yo te aviso", "yo les aviso")):
        return "Claro, revísalo con tranquilidad. Cuando quieras retomar la búsqueda, escríbeme por aquí; con gusto te ayudo.", "awaiting_customer"
    return None


NEGATIVE_PATTERN = re.compile(r"^(?:no|nop|nel|no gracias|no,? gracias|por ahora no|ahora no|todav[ií]a no|no quiero|no deseo|no necesito|no es necesario|nada m[aá]s|eso es todo|as[ií] est[aá] bien)\b", re.IGNORECASE)
THANKS_PATTERN = re.compile(r"^(?:ok|okay|gracias|muchas gracias|ok,? gracias|listo|perfecto|vale|genial|bien|entendido)\b[\s,.!👍🙏]*(?:gracias)?[\s.!👍🙏]*$", re.IGNORECASE)
OFFER_DECLINED_REPLY = ("Entendido, no te contactará un asesor. Si más adelante quieres revisar otra opción, ver más fotos "
                        "o cambiar tu búsqueda, escríbeme por aquí. ¡Gracias por escribir a {brand}! 😊")
# Base sin emoticon: también reconoce el mensaje en conversaciones guardadas antes de añadirlo.
CLOSING_THANKS_BASE = "¡Con gusto! Aquí estaré cuando quieras retomar tu búsqueda."
CLOSING_THANKS_REPLY = CLOSING_THANKS_BASE + " 😊"


def declined_offer_reply(previous, text):
    """'No' to the advisor, brochure or visit offer closes the conversation instead of re-describing the unit."""
    normalized = " ".join((text or "").casefold().split()).strip(".!¡")
    last = last_assistant_message(previous)
    offered = BROCHURE_OFFER in last or VISIT_OFFER in last or "te contacte un asesor" in last
    if offered and NEGATIVE_PATTERN.match(normalized) and not re.search(r"\b(?:pero|otra|otro|m[aá]s opciones|cambi)", normalized):
        return OFFER_DECLINED_REPLY.format(brand=COMMERCIAL_BRAND)
    if last.startswith("Entendido, no te contactará un asesor") and THANKS_PATTERN.match(normalized):
        return CLOSING_THANKS_REPLY
    return None


PAYMENT_QUESTION = "¿cómo piensas pagarlo: al contado, con crédito hipotecario o aún lo estás evaluando?"
TIMELINE_QUESTION = "¿para cuándo necesitas el departamento? Por ejemplo: lo antes posible, en los próximos meses o sin apuro."


def commercial_next_question(criteria):
    if criteria.get("operation") == "compra" and not criteria.get("payment_method"):
        return "Para orientarte mejor, " + PAYMENT_QUESTION
    if not criteria.get("purchase_timeline"):
        return TIMELINE_QUESTION[0].upper() + TIMELINE_QUESTION[1:]
    return None


def inventory_conversation_reply(matches, criteria):
    """Keep the verified listing reply and one useful next step on every path."""
    reply = inventory_reply(matches)
    if matches:
        if not criteria.get("purchase_timeline"):
            dates = list(dict.fromkeys(m.group(1) for item in matches
                for m in re.finditer(r"Entrega según fuente: ([^.]+)\.", item["public"].get("public_description") or "")))
            if dates:
                question = f"Estas opciones indican entrega en {' / '.join(dates)}. ¿Para cuándo necesitas tener el departamento?"
            else:
                question = commercial_next_question(criteria)
        else:
            question = commercial_next_question(criteria)
        if not question:
            question = "¿Cuál de estas unidades te gustaría revisar con más detalle?"
    else:
        question = "¿Prefieres ampliar las zonas de búsqueda, revisar el presupuesto o que te contacte un asesor?"
    return reply + "\n\n" + question


IMMEDIATE_WORDS = re.compile(r"inmediat|(?<!por )\bahora\b|ahorita|entregad|lo antes posible|cuanto antes|lo m[aá]s pronto|urgente|ya mismo|\bpronto\b|este a[ñn]o|este mes|pr[oó]ximo mes|\bsemanas?\b|fin de a[ñn]o|\bya\b|para mudarme|\b\d+\s*mes|enero|febrero|marzo|abril|mayo|junio|julio|agosto|septiembre|setiembre|octubre|noviembre|diciembre", re.IGNORECASE)
FUTURE_YEAR = re.compile(r"20(2[7-9]|3\d)")
FUTURE_WORDS = re.compile(r"preventa|en plano|en construcci|futur|pr[oó]ximos a[ñn]os|pr[oó]ximo a[ñn]o|sin apuro|no tengo apuro|no hay apuro|20(2[7-9]|3\d)|a[ñn]os", re.IGNORECASE)
BOTH_WORDS = re.compile(r"\bambas\b|\blas dos\b|\btodas\b|\bambos\b", re.IGNORECASE)
DELIVERY_QUESTION = "¿Te muestro las de entrega inmediata o las de entrega en los próximos años?"


def delivery_preference_from_text(text):
    text = text or ""
    if BOTH_WORDS.search(text):
        return "ambas"
    if FUTURE_YEAR.search(text):
        return "futura"
    if IMMEDIATE_WORDS.search(text):
        return "inmediata"
    if FUTURE_WORDS.search(text):
        return "futura"
    return None


def item_delivery(item):
    return item.get("delivery") or property_delivery({**item.get("public", {}), "source_name": None})


def matches_summary(matches):
    summary = getattr(matches, "summary", None)
    if summary:
        return summary
    counts = {bucket: 0 for bucket in DELIVERY_BUCKETS}
    years = []
    for item in matches:
        bucket = item_delivery(item)
        counts[bucket] += 1
        label = re.search(r"Entrega según fuente: ([^.]+)\.", item.get("public", {}).get("public_description") or "")
        when = delivery_date(label.group(1)) if label and bucket == "futura" else None
        if when:
            years.append(when[0])
    counts["years"] = (min(years), max(years)) if years else None
    return counts


MORE_WORDS = re.compile(r"\bm[aá]s opciones\b|\bver m[aá]s\b|^m[aá]s\b|\botr[oa]s?\b|siguientes|\bresto\b|dem[aá]s|\btodas\b|\btodos\b", re.IGNORECASE)


def is_more_request(text):
    return bool(MORE_WORDS.search(text or "")) and not re.search(r"b[uú]squeda|distrito|presupuesto", text or "", re.IGNORECASE)


def shown_references(previous):
    refs = []
    for turn in recent_conversation_turns(previous, limit=12, raw=True):
        if turn["direction"] == "assistant":
            refs += [m.group(1).upper() for m in PRESENTED_REFERENCE_PATTERN.finditer(turn["content"])]
    return list(dict.fromkeys(refs))


def brief_listing(items, start=1):
    """Two short lines per unit; the full ficha is sent only after the client picks one."""
    lines = []
    for index, item in enumerate(items, start):
        public = item["public"]
        project = unit_project_name(item) or public["property_type"].capitalize()
        parts = [format_price(public["price_amount"], public["currency"])]
        if public.get("bedrooms") is not None:
            parts.append(f"{public['bedrooms']:g} dorm")
        area = public.get("area_total_m2") or public.get("area_m2")
        if area:
            parts.append(f"{float(area):g} m²")
        label = re.search(r"Entrega según fuente: ([^.]+)\.", public.get("public_description") or "")
        parts.append("entrega inmediata" if item_delivery(item) == "inmediata" else f"entrega {label.group(1)}" if label else "entrega por confirmar")
        lines.append(f"\n{index}. {project} · {public['district']}\n{' · '.join(parts)} · Ref. {public['public_reference']}")
    return "\n".join(lines)


def delivery_reply(previous, matches, criteria, user_text):
    """After the five filters: say what exists by delivery, then show only the bucket the client wants."""
    counts = matches_summary(matches)
    offered_future = "¿Te muestro las de entrega en los próximos años?" in last_assistant_message(previous)
    offered_immediate = "¿Te muestro las de entrega inmediata?" in last_assistant_message(previous)
    pref = delivery_preference_from_text(user_text)
    if not pref and AFFIRMATIVE_PATTERN.match(" ".join((user_text or "").casefold().split())):
        pref = "futura" if offered_future else "inmediata" if offered_immediate else None
    pref = pref or criteria.get("delivery_preference") or delivery_preference_from_text(criteria.get("purchase_timeline"))
    years = counts.get("years")
    future_label = f"con entrega entre {years[0]} y {years[1]}" if years and years[0] != years[1] else (
        f"con entrega en {years[0]}" if years else "con entrega en los próximos años")
    immediate, future, unknown = counts["inmediata"], counts["futura"], counts["por_confirmar"]
    parts = []
    if immediate:
        parts.append(f"{immediate} de entrega inmediata")
    if future:
        parts.append(f"{future} {future_label}")
    if unknown:
        parts.append(f"{unknown} con fecha de entrega por confirmar")
    summary = criteria_summary(criteria)
    lead = f"Con lo que me contaste ({summary}) tengo " + (", ".join(parts[:-1]) + " y " + parts[-1] if len(parts) > 1 else parts[0]) + "."
    available = [b for b in ("inmediata", "futura", "por_confirmar") if counts[b]]
    if not pref and len(available) == 1:
        pref = available[0]
    if not pref:
        return lead + " " + DELIVERY_QUESTION, criteria
    criteria = {**criteria, "delivery_preference": pref}
    wanted = ("inmediata", "futura", "por_confirmar") if pref == "ambas" else (pref,)
    pool = [item for item in matches if item_delivery(item) in wanted]
    if is_more_request(user_text):
        already = shown_references(previous)
        rest = [item for item in pool if item["public"]["public_reference"] not in already]
        if rest:
            page = rest[:INVENTORY_MAX_RESULTS]
            left = len(rest) - len(page)
            tail = (f"Me quedan {left} opciones más; escribe 'más' para verlas." if left else "Esas son todas las que tengo con tus criterios.")
            return (f"Aquí tienes {len(page)} opciones más:\n{brief_listing(page, start=len(already) + 1)}\n\n{tail} "
                    "Responde con el número de la opción que te interesa y te envío la ficha completa y fotografías del proyecto."), criteria
        return ("Ya te mostré todas las opciones que tengo con tus criterios. Si quieres, amplío el distrito o el presupuesto. "
                "¿Qué prefieres?"), criteria
    shown = pool[:INVENTORY_MAX_RESULTS]
    if not shown and pref == "inmediata" and future:
        return lead + " Por ahora no tengo de entrega inmediata con esos criterios. ¿Te muestro las de entrega en los próximos años?", criteria
    if not shown and pref == "futura" and immediate:
        return lead + " Con esos criterios solo tengo de entrega inmediata. ¿Te muestro las de entrega inmediata?", criteria
    if not shown:
        shown = list(matches)[:INVENTORY_MAX_RESULTS]
    label = {"inmediata": "las de entrega inmediata", "futura": "las de entrega en los próximos años",
             "por_confirmar": "las que tienen fecha por confirmar", "ambas": "las mejores opciones"}[pref]
    listing = brief_listing(shown)
    return f"{lead} Te muestro {label}:\n{listing}\n\nResponde con el número de la opción que te interesa y te envío la ficha completa y fotografías del proyecto.", criteria


NO_MATCH_PREFIX = "No encontré opciones verificadas"
SHORT_NUMBER_PATTERN = re.compile(r"^\D{0,20}?(\d{1,2})\b(?!\s*(?:mil|k|m2|m²|metros|usd|soles|d[oó]lares))", re.IGNORECASE)


def last_assistant_message(previous):
    turns = [t for t in recent_conversation_turns(previous, limit=8) if t["direction"] == "assistant"]
    return turns[-1]["content"] if turns else ""


def answered_count_question(previous, user_text, criteria):
    """A bare '3' right after the bot asked for bedrooms or bathrooms is that answer."""
    asked = last_assistant_message(previous).casefold()
    match = SHORT_NUMBER_PATTERN.match((user_text or "").strip())
    if not match or len((user_text or "").strip()) > 40:
        return criteria
    value = int(match.group(1))
    updated = dict(criteria)
    if "dormitorio" in asked or "habitaci" in asked:
        if 0 < value <= 20:
            updated["bedrooms"] = value
    elif "baño" in asked and 0 < value <= 30:
        updated["bathrooms_min"] = value
    return updated


def criteria_summary(criteria):
    parts = []
    if criteria.get("property_type"):
        parts.append(criteria["property_type"])
    if criteria.get("districts"):
        parts.append("en " + ", ".join(criteria["districts"]))
    if criteria.get("budget_max"):
        symbol = {"PEN": "S/", "USD": "US$"}.get(criteria.get("currency"), "")
        parts.append(f"hasta {symbol} {criteria['budget_max']:,}".replace("  ", " ").strip())
    if criteria.get("bedrooms"):
        parts.append(f"{criteria['bedrooms']} dormitorios")
    if criteria.get("area_min_m2"):
        parts.append(f"desde {criteria['area_min_m2']:g} m²")
    return ", ".join(parts)


NO_MATCH_AGAIN_REPLY = ("Con esos criterios sigo sin unidades disponibles 😕 Escribe «nueva búsqueda» para empezar otra, o "
                        "dime qué cambiar: distrito, presupuesto o dormitorios.")


def no_match_followup(previous, criteria):
    """After a first 'no matches', stop repeating it: summarise, offer the advisor and a new search."""
    last = last_assistant_message(previous)
    if last.startswith(NO_MATCH_AGAIN_REPLY[:30]) or (last.startswith("Por ahora no tengo unidades") and criteria == conversation_state(previous)):
        return NO_MATCH_AGAIN_REPLY
    if not (last.startswith((NO_MATCH_PREFIX, "Revisé", "Por ahora")) or "no encontré unidades verificadas" in last):
        return None
    summary = criteria_summary(criteria)
    changed = criteria != conversation_state(previous)
    lead = (f"Revisé con tus nuevos criterios ({summary}) y por ahora no tengo unidades verificadas que coincidan."
            if changed and summary else
            f"Por ahora no tengo unidades verificadas para {summary or 'tu búsqueda'}.")
    return (lead + f" Un asesor de {COMMERCIAL_BRAND} puede buscarte opciones fuera de mi lista. "
            "¿Quieres que te contacte un asesor, cambiar el distrito o el presupuesto, o empezar una búsqueda nueva?")


def qualified_inventory_reply(previous, matches, criteria, user_text):
    """Complete the five filters (qué, dónde, cuánto, cómo, cuándo) before talking about units."""
    if not matches:
        followup = no_match_followup(previous, criteria)
        if followup:
            return followup, criteria
        summary = criteria_summary(criteria)
        extra = " Incluiste estacionamiento obligatorio; puedo buscar también sin ese requisito." if criteria.get("parking_required") else ""
        return (f"Con tus criterios ({summary}) no encontré unidades verificadas en este momento.{extra} "
                "¿Prefieres ampliar los distritos, revisar el presupuesto o que te contacte un asesor?"), criteria
    teaser_sent = "Tengo opciones que podrían encajar" in last_assistant_message(previous)
    if not criteria.get("payment_method"):
        return "Tengo opciones que podrían encajar con lo que buscas. Antes de mostrártelas, " + PAYMENT_QUESTION, criteria
    if not criteria.get("purchase_timeline"):
        if teaser_sent:
            return "Perfecto, gracias. Último dato antes de mostrarte las opciones: " + TIMELINE_QUESTION, criteria
        return "Tengo opciones que podrían encajar con lo que buscas. Antes de mostrártelas, " + TIMELINE_QUESTION, criteria
    reply, criteria = delivery_reply(previous, matches, criteria, user_text)
    if reply.strip() == last_assistant_message(previous).strip():
        reply = ("Esas son las opciones que tengo con tus criterios. Responde con el número de la que te interese para enviarte "
                 "la ficha completa y fotografías del proyecto, o dime si prefieres cambiar el distrito, el presupuesto o los dormitorios.")
    return reply, criteria


def progressive_reply(previous, observation, fallback, user_text=None, prior_criteria=None, inventory_matches=None):
    """Policy layer: AI extracts; bounded code validates state and chooses the reply."""
    greeting = re.sub(r"[^\w\s]", "", (user_text or "").casefold()).strip()
    if greeting in {"hola", "buenos días", "buenos dias", "buenas tardes", "buenas noches"}:
        criteria = dict(prior_criteria if prior_criteria is not None else conversation_state(previous))
        if criteria:
            reply = f"Hola, soy {ASSISTANT_NAME}, asistente virtual de {COMMERCIAL_BRAND} 😊 {RESUME_QUESTION}"
            if RESUME_QUESTION in last_assistant_message(previous):
                # A second "hola" got the very same greeting (04/11 and 05/11): say what the earlier search was instead.
                summary = criteria_summary(criteria)
                reply = (f"¡Hola de nuevo! 😊 Tu búsqueda anterior era: {summary}. {RESUME_AGAIN_QUESTION}"
                         if summary else f"¡Hola de nuevo! 😊 {RESUME_QUESTION}")
            return reply, criteria, "conversation", "Saludo atendido; criterios conservados sin consultar inventario."
        return INTRODUCTION, criteria, "qualification", "Saludo atendido antes de la calificación."
    observation = with_explicit_operation(observation, user_text)
    observation = sanitize_new_search_observation(observation, user_text)
    pause = customer_pause_reply(user_text)
    if pause:
        criteria = dict(prior_criteria if prior_criteria is not None else conversation_state(previous))
        if isinstance(observation, dict):
            criteria = apply_criteria_actions(criteria, observation.get("criteria_actions"))
            criteria.update(validated_slot_updates(observation.get("slot_updates")))
        return pause[0], criteria, pause[1], "Cliente solicita espacio o finalizar la consulta; sin seguimiento automático."
    declined = declined_offer_reply(previous, user_text)
    if declined:
        criteria = dict(prior_criteria if prior_criteria is not None else conversation_state(previous))
        return declined, criteria, "awaiting_customer", "Cliente no desea asesor por ahora; conversación cerrada sin seguimiento automático."
    if is_selected_parking_question(previous, user_text):
        criteria = dict(prior_criteria if prior_criteria is not None else conversation_state(previous))
        reference = latest_presented_references(previous)[0]
        if inventory_matches is None:
            return "Consultaré el dato de estacionamiento de esta unidad.", criteria, "property_detail", "Consulta de estacionamiento; criterios conservados."
        item = next((m for m in inventory_matches if m["public"]["public_reference"] == reference), None)
        if item:
            return parking_question_reply(item), criteria, "property_detail", f"Estacionamiento pendiente de confirmación para {reference}."
        return f"Ref. {reference}\nNo pude reconfirmar la ficha actual de esta unidad. El asesor debe verificar con el responsable del proyecto la disponibilidad y las condiciones del estacionamiento.", criteria, "property_detail", "Ficha no reconfirmada; sin inventar condiciones de estacionamiento."
    selection = selected_option(previous, user_text)
    if selection:
        criteria = dict(prior_criteria if prior_criteria is not None else conversation_state(previous))
        if not selection["reference"]:
            return f"Te mostré {selection['count']} opciones. ¿Cuál de esas opciones deseas revisar?", criteria, "qualified", "Selección fuera de rango; sin inventar una unidad."
        if inventory_matches is None:
            return "Revisaré la unidad que seleccionaste.", criteria, "property_detail", f"Selección de la referencia {selection['reference']}."
        item = next((m for m in inventory_matches if m["public"]["public_reference"] == selection["reference"]), None)
        if item:
            return full_unit_reply(item), criteria, "property_detail", f"Detalle de la referencia seleccionada {selection['reference']}."
        return "No pude reconfirmar la unidad que elegiste entre las opciones actuales. ¿Quieres revisar las alternativas vigentes?", criteria, "conversation", "Unidad anterior no reconfirmada; no se sustituye por otra posición."
    if not observation:
        if is_new_search_request(user_text):
            return "Nueva búsqueda iniciada. ¿En qué distrito o distritos te gustaría tu departamento?", {}, "qualification", "Nueva búsqueda creada con criterios vacíos."
        if (user_text or "").strip().casefold() in {"hola", "buenos días", "buenas tardes", "buenas noches"} and not conversation_state(previous):
            return INTRODUCTION, {}, "qualification", "Apertura cálida sin cuestionario."
        return fallback, conversation_state(previous), "fallback", "IA no disponible; flujo determinista aplicado."
    if prior_criteria is None:
        _, prior_criteria = search_state_for_turn(previous, observation, user_text)
    criteria = apply_criteria_actions(prior_criteria, observation.get("criteria_actions"))
    slots = validated_slot_updates(observation.get("slot_updates"))
    if observation.get("criteria_change") and "preferences" in slots and not observation.get("criteria_actions"):
        criteria["preferences"] = list(dict.fromkeys(criteria.get("preferences", []) + slots.pop("preferences")))
    criteria.update(slots)
    criteria = answered_count_question(previous, user_text, criteria)
    if criteria.get("operation") in ("alquiler", "venta"):
        criteria = {k: v for k, v in criteria.items() if k != "operation"}
        return (f"Por ahora en {COMMERCIAL_BRAND} solo ofrecemos departamentos en venta (flat, dúplex y otros). "
                "Si te interesa comprar uno, te ayudo a encontrarlo. ¿En qué distrito o distritos lo buscas?"), criteria, "qualification", "Solo venta de departamentos."
    intent = observation.get("intent")
    if intent == "greeting" and not criteria and not conversation_state(previous):
        return INTRODUCTION, criteria, "qualification", "Apertura cálida; escuchar la necesidad antes de calificar."
    handoff = detected_handoff(previous, observation, user_text, inventory_matches)
    if handoff:
        reply, summary = handoff_reply(handoff)
        if reply.strip() == last_assistant_message(previous).strip():
            reply = (f"Ya registré tu solicitud y un asesor de {COMMERCIAL_BRAND} te escribirá. Mientras tanto, puedo enviarte la "
                     "ficha de alguna opción o buscar con otros criterios. ¿Qué prefieres?")
        return reply, criteria, "handoff", summary
    if PHOTO_WORDS.search(user_text or ""):
        shown = latest_presented_references(previous)
        if len(shown) == 1:
            if (previous or {}).get("stage") == "handoff":
                return (f"Por ahora no tengo las fotos cargadas en el chat. Ya registré tu solicitud: el asesor de {COMMERCIAL_BRAND} "
                        f"que te contactará te enviará las fotos de la Ref. {shown[0]}."), criteria, "handoff", "Pedido de fotos tras derivación."
            return (f"Por ahora no tengo las fotos cargadas en el chat. Un asesor de {COMMERCIAL_BRAND} puede enviarte las fotos "
                    f"de la Ref. {shown[0]}. {ADVISOR_OFFER}"), criteria, "property_detail", "Pedido de fotos."
        if shown:
            return "Con gusto. ¿De cuál opción quieres las fotos? Respóndeme con su número.", criteria, "qualified", "Pedido de fotos sin unidad."
    if ((previous or {}).get("stage") == "property_detail" and inventory_matches is not None and not is_more_request(user_text)
            and not observation.get("criteria_change") and intent not in ("new_search", "change_criteria")):
        references = latest_presented_references(previous)
        if len(references) == 1:
            item = next((m for m in inventory_matches if m["public"]["public_reference"] == references[0]), None)
            if item:
                return unit_question_reply(previous, item, user_text, observation), criteria, "property_detail", f"Consulta sobre la unidad seleccionada {references[0]}."
    if intent == "general_question":
        natural_reply = usable_assistant_reply(observation, "conversation")
        if inventory_matches is not None and inventory_ready(criteria):
            reply, criteria = qualified_inventory_reply(previous, inventory_matches, criteria, user_text)
            return reply, criteria, "qualified", "Consulta de inventario con siguiente paso comercial."
        if natural_reply:
            return natural_reply, criteria, "conversation", "Consulta atendida; criterios conservados."
        return "Claro. Puedo orientarte sobre tu búsqueda inmobiliaria. ¿Qué deseas consultar?", criteria, "conversation", "Consulta libre; criterios conservados."
    missing = [("districts", "¿En qué distrito o distritos te gustaría tu departamento?"),
               ("budget_max", "¿Cuál es tu presupuesto máximo aproximado? Puedes indicarlo en soles o en dólares."),
               ("currency", "¿Ese monto es en soles o en dólares?"), ("bedrooms", "¿Cuántos dormitorios necesitas?")]
    for key, question in missing:
        if criteria.get(key) in (None, [], ""):
            if (is_new_search_request(user_text) or intent == "new_search") and key == "districts" and not criteria.get("districts"):
                return "Nueva búsqueda iniciada. ¿En qué distrito o distritos te gustaría tu departamento?", criteria, "qualification", "Nueva búsqueda creada con criterios vacíos."
            # Fixed questions: free model replies drifted (re-asking known districts, asking parking out of order).
            return question, criteria, "qualification", "Continuar calificación con el siguiente criterio faltante."
    if inventory_matches is not None and inventory_ready(criteria):
        reply, criteria = qualified_inventory_reply(previous, inventory_matches, criteria, user_text)
        return reply, criteria, "qualified", "Consulta de inventario respondida desde registros verificados."
    question = commercial_next_question(criteria)
    if question and criteria.get("operation") in {"compra", "alquiler"}:
        return "Tengo registrados tus criterios; aún no cuento con inventario verificado conectado para mostrarte propiedades reales. " + question, criteria, "qualified", "Completar los cinco filtros ARENZ sin repetir criterios conocidos."
    return "Tengo registrados tus criterios. Aún no cuento con inventario verificado conectado para mostrarte propiedades reales; puedo derivar tu solicitud a un asesor.", criteria, "qualified", "Criterios completos; inventario no conectado, sin afirmaciones sobre propiedades."


def persist_conversation_turn(sender, message_id, inbound, outbound, observation, criteria, stage, summary, previous=None, timings=None, search_state=None):
    memory = get_conversation_memory_store()
    if not memory:
        return
    observation = sanitize_new_search_observation(observation, inbound)
    turns = recent_conversation_turns(previous) + [{"direction": "user", "content": inbound}, {"direction": "assistant", "content": outbound}]
    search_state = search_state or search_state_for_turn(previous, observation, inbound)[0]
    active_id = search_state.get("active_search_id")
    if active_id:
        search_state["searches"][active_id]["criteria"] = criteria
        search_state["searches"][active_id]["recent_turns"] = turns[-4:]
    prior_state = previous.get("state", {}) if isinstance(previous, dict) else {}
    legacy_searches = prior_state.get("legacy_searches", prior_state.get("searches", {})) if isinstance(prior_state, dict) else {}
    # Legacy/local mode retains its existing durable adapter. Supabase mode must
    # use commit_consistent_turn below, rather than hiding a persistence error.
    memory.record_turn(sender, message_id, inbound, outbound, observation, {**search_state, "legacy_searches": legacy_searches, "previous": previous or {}}, stage, summary, timings)
    return active_id


def qualification_snapshot(criteria):
    """Expose the five declared filters to the advisor without assuming missing data."""
    groups = {
        "que": ("operation", "property_type", "bedrooms", "area_min_m2", "bathrooms_min", "parking_required", "preferences"),
        "donde": ("districts",),
        "cuanto": ("budget_max", "currency", "price_offer"),
        "como": ("payment_method", "credit_status"),
        "cuando": ("purchase_timeline",),
    }
    snapshot = {group: {key: criteria[key] for key in keys if key in criteria and criteria[key] is not None}
                for group, keys in groups.items()}
    if criteria.get("price_offer"):
        # CUÁNTO is what the client offers for the unit; the search budget stays in the lead's "budget" field.
        snapshot["cuanto"] = {"price_offer": criteria["price_offer"]}
    return snapshot


def _profile_payload(phone, criteria, inbound, outbound, stage):
    status = "pendiente_asesor" if stage == "handoff" else "en_calificacion"
    return {"phone": phone, "intent": criteria.get("operation"), "district": ", ".join(criteria.get("districts", [])) or None,
            "budget": f"{criteria.get('currency')} {criteria.get('budget_max')}" if criteria.get("currency") and criteria.get("budget_max") is not None else None,
            "bedrooms": str(criteria["bedrooms"]) if criteria.get("bedrooms") is not None else None,
            "conversation": {"last_user_message": inbound, "last_assistant_message": outbound, "qualification": qualification_snapshot(criteria)}, "status": status,
            "next_action": "Contactar al lead" if status == "pendiente_asesor" else "Continuar la calificación por WhatsApp"}


def _inventory_trace(criteria, matches, cutoff):
    operation = criteria.get("operation")
    if operation == "venta": state = "skipped_sale"
    elif not inventory_ready(criteria): state = "skipped_incomplete"
    else: state = "executed" if matches else "no_eligible"
    return {"criteria_snapshot": criteria, "eligibility_cutoff_at": (cutoff or datetime.now(timezone.utc)).isoformat(),
            "rules_version": "p1", "result_status": state, "eligible_count": len(matches or [])}


def commit_consistent_turn(memory, claim_token, sender, message_id, inbound, outbound, observation, criteria, stage, summary, previous, search_state, inventory_matches=None, inventory_cutoff=None, raw_inbound=None, handoff=HANDOFF_FROM_RULES, handoff_text=None):
    """Prepare data only; the database RPC commits every durable consequence together.

    `inbound` is the normalized text the rules decided on; the history and the lead keep `raw_inbound`, what the
    client actually typed ("ok gracias" was saved as "Sí", and the advisor read "Último mensaje: Sí").
    `handoff`: by default the v1 rules recompute it; a turn of the agent (agente/campana.py) passes the request it
    registered (visit or advisor), or None.
    """
    typed = raw_inbound or inbound
    observation = sanitize_new_search_observation(observation, inbound)
    active_id = search_state.get("active_search_id")
    searches = search_state.get("searches", {})
    current = searches.get(active_id, {}) if active_id else {}
    previous_id = active_search_id(previous or {})
    prior_state = (previous or {}).get("state", {}) if isinstance(previous, dict) else {}
    legacy = prior_state.get("legacy_searches", prior_state.get("searches", {})) if isinstance(prior_state, dict) else {}
    session_state = {"active_search_id": active_id} if active_id else {}
    if isinstance(legacy, dict) and legacy:
        session_state["legacy_searches"] = legacy
    # Nombre del cliente: se conserva entre turnos y búsquedas. La pregunta pendiente solo dura un turno.
    name = search_state.get("customer_name") or (prior_state.get("customer_name") if isinstance(prior_state, dict) else None)
    if name:
        session_state["customer_name"] = name
    if search_state.get("pending_question"):
        session_state["pending_question"] = search_state["pending_question"]
    # El bot ya pidió el nombre (y si ya lo volvió a pedir una vez): sobreviven a la ventana de 4 turnos.
    for flag in ("name_asked", "name_reasked"):
        if search_state.get(flag) or (isinstance(prior_state, dict) and prior_state.get(flag)):
            session_state[flag] = True
    if NAME_ASK_MARK in (outbound or "") and not name:
        session_state["name_asked"] = True
    # El mensaje del anuncio sale de la ventana de 4 turnos: se recuerda hasta que se envía su ficha ("" lo borra).
    ad_text = search_state["ad_text"] if "ad_text" in search_state else (
        prior_state.get("ad_text") if isinstance(prior_state, dict) else None)
    if ad_text:
        session_state["ad_text"] = ad_text
    campaign = search_state["campaign"] if "campaign" in search_state else (
        prior_state.get("campaign") if isinstance(prior_state, dict) else None)
    if isinstance(campaign, dict) and campaign.get("step") != "done":
        session_state["campaign"] = campaign
    # La memoria del agente IA (agente/memoria.py) sobrevive a los turnos que responde la v1 (respaldo).
    agent_memory = search_state["agente"] if "agente" in search_state else (
        prior_state.get("agente") if isinstance(prior_state, dict) else None)
    if isinstance(agent_memory, dict):
        session_state["agente"] = agent_memory
    turns = (recent_conversation_turns(previous) + [{"direction": "user", "content": inbound},
                                                    {"direction": "assistant", "content": outbound}])[-4:]
    if not active_id:
        # Sin búsqueda activa (saludo, nombre) el historial va en la sesión; sin él, el bot no sabía que ya había
        # saludado ni que pidió el nombre, y volvía a presentarse en cada mensaje.
        session_state["recent_turns"] = turns
    payload = {"p_message_id": message_id, "p_claim_token": claim_token,
               "p_profile": _profile_payload(sender, criteria, typed, outbound, stage),
               "p_session": {"phone": sender, "stage": stage, "state": session_state, "summary": summary},
               "p_search": {"search_id": active_id, "phone": sender, "operation": criteria.get("operation"), "state": {**current, "criteria": criteria, "recent_turns": turns}},
               "p_previous_search_id": previous_id if previous_id != active_id else None,
               "p_inbound": {"message_key": f"in:{message_id}", "phone": sender, "content": typed, "extraction": observation},
               "p_outbound": {"message_key": f"out:{message_id}", "phone": sender, "content": outbound},
               "p_inventory_log": _inventory_trace(criteria, inventory_matches, inventory_cutoff),
               "p_inventory_results": []}
    if inventory_matches:
        # find_matches yields {"property": row, "public": snapshot}; reading a flat
        # property_id here raised KeyError on the first real listing, and KeyError is
        # not caught by the webhook, so the turn died with the claim still pending.
        payload["p_inventory_results"] = [{"property_id": item["property"]["property_id"], "rank_position": index, "presented_to_client": True,
                                            "eligibility_snapshot": {"rules_version": INVENTORY_RULES_VERSION, "eligible": True}, "public_snapshot": item.get("public", {})}
                                           for index, item in enumerate(inventory_matches, 1)]
    # The escalation is recomputed from the same deterministic inputs that chose the
    # reply, so the promise made to the client and the routed request cannot diverge.
    # handoff_text is the text the rules decided with: with CONVERSACION_IA=on, "Mañana a las 10" after the visit
    # offer reaches them as "Sí" (05/12 and 08/12: "Registré tu solicitud de visita" and nothing was registered).
    if handoff == HANDOFF_FROM_RULES:
        handoff = detected_handoff(previous, observation, handoff_text or inbound, inventory_matches) if stage == "handoff" else None
    if handoff:
        payload["p_handoff"] = _handoff_payload(sender, handoff, active_id, criteria)
    return memory.commit_work(payload)


def customer_visible_reply(message):
    """Keep stable property identifiers in memory, outside customer-facing copy."""
    message = re.sub(r"(?im)^\s*Ref\.\s*[a-z0-9-]+\s*\n?", "", message)
    message = re.sub(r"(?i)(?:la\s+)?referencia\s+C2-[a-z0-9-]+", "la unidad elegida", message)
    message = re.sub(r"(?i)\bC2-[a-z0-9-]+\b", "la unidad elegida", message)
    return message.strip()


def meta_failure_code(error):
    """'meta_http_400_131047': HTTP status plus Meta's own error code, which names the cause; 'meta_transport' if
    Meta never answered."""
    response = getattr(error, "response", None)
    if response is None:
        return "meta_transport"
    code = f"meta_http_{response.status_code}"
    try:
        meta = response.json().get("error", {}).get("code")
    except (ValueError, AttributeError):
        meta = None
    return f"{code}_{meta}" if meta else code


def send_whatsapp_message(to, message):
    message = customer_visible_reply(message)
    response = post_graph_message({"messaging_product":"whatsapp","recipient_type":"individual","to":to,"type":"text","text":{"body":message}})
    logger.info("WhatsApp reply accepted by Graph API")
    return response


MAX_REQUESTED_PHOTOS = 5
MAX_PROJECT_PHOTOS = 15
PHOTO_RESEND_AFTER_HOURS = 24
# "Envíame las fotos de nuevo": the client wants the whole set again, even photos sent today.
RESEND_WORDS = re.compile(r"de nuevo|otra vez|nuevamente|\breenv[ií]|vuelve(?:s)? a (?:enviar|mandar|pasar)|"
                          r"no (?:me )?(?:llegaron|lleg[oó]|las? veo|se ven|cargan|abren)", re.IGNORECASE)
PHOTOS_UNAVAILABLE_PREFIX = "Por ahora no tengo las fotos cargadas en el chat."
REAL_PHOTO_WORDS = re.compile(r"\breal(?:es)?\b|\bactual(?:es)?\b|de verdad|verdader|\brenders?\b", re.IGNORECASE)
MORE_PHOTOS_QUESTION = "¿Quieres que te envíe más fotos?"
YES_MORE_PHOTOS = re.compile(r"^(?:s[ií]|sip|ok|okay|claro|dale|ya|bueno|perfecto|por favor|env[ií]a(?:me|las)?|m[aá]nda(?:me|las)?|m[aá]s)\b", re.IGNORECASE)


def remaining_photos_line(count):
    noun = "foto más" if count == 1 else "fotos más"
    return f"📷 Tengo {count} {noun} de este proyecto. {MORE_PHOTOS_QUESTION}"


def photo_reference_marker(reference):
    """Kept in memory so the next turn knows the unit; customer_visible_reply strips it."""
    return f"\nRef. {reference}"


FICHA_CLOSING = re.compile(r"\n*[^\n]*(?:env[ií]e los planos|coordinemos una visita)[^\n]*\?\s*(?=\n|$)", re.IGNORECASE)


def wants_more_photos(previous, text):
    if MORE_PHOTOS_QUESTION not in last_assistant_message(previous):
        return False
    cleaned = " ".join((text or "").casefold().split())
    return bool(YES_MORE_PHOTOS.match(cleaned) or PHOTO_WORDS.search(cleaned))


def declines_more_photos(previous, text):
    if MORE_PHOTOS_QUESTION not in last_assistant_message(previous):
        return False
    normalized = " ".join((text or "").casefold().split()).strip(".!¡")
    return bool(NEGATIVE_PATTERN.match(normalized)) and not re.search(r"\b(?:pero|otra|otro|m[aá]s opciones|cambi)", normalized)


def asks_resend_photos(text):
    return bool(PHOTO_WORDS.search(text or "") and RESEND_WORDS.search(text or ""))


def pending_photos(store, phone, reference, resend=False):
    urls = store.photos_for_reference(reference, MAX_PROJECT_PHOTOS)
    already = store.sent_media(phone, urls) if (urls and not resend) else set()
    return urls, [url for url in urls if url not in already]


# 25/11: una foto de Trello era la del número de cuenta de la empresa. El cliente lo dijo dos veces y el bot respondió
# "Ya te envié todas las fotos" y luego volvió a mostrar el listado.
WRONG_IMAGE_WORDS = re.compile(r"(?:foto|imagen|im[aá]genes)\w* (?:\w+ ){0,2}no (?:es|son|corresponde)|"
                               r"no (?:es|son|corresponde\w*) (?:una |la |el |de |al |a la )?(?:\w+ ){0,2}(?:fotos?|imagen|im[aá]genes)\b|"
                               r"(?:foto|imagen) equivocada", re.IGNORECASE)
ACCOUNT_WORDS = re.compile(r"\bn(?:ú|u)?(?:mero|ro)\.? de (?:la )?cuenta|cuenta bancaria|\bvoucher\b|\bdni\b", re.IGNORECASE)
ASKS_FOR_ACCOUNT = re.compile(r"\?|\bcu[aá]l\b|p[aá]same|env[ií]a|m[aá]nda|\bdame\b|\bpasa\b", re.IGNORECASE)
WRONG_IMAGE_REPLY = ("Tienes razón, disculpa 🙏 Esa imagen no corresponde al departamento. Gracias por avisarme. "
                     "Un asesor de {brand} puede enviarte las fotos correctas. ¿Quieres que te contacte un asesor?")
WRONG_IMAGE_HANDOFF_REPLY = ("Tienes razón, disculpa 🙏 Esa imagen no corresponde al departamento. El asesor de {brand} "
                             "que te contactará te enviará las fotos correctas.")


def wrong_image_complaint(text):
    """'Es la foto del nro de cuenta, no es imagen de un inmueble' -- not '¿cuál es el número de cuenta?'."""
    text = text or ""
    if ACCOUNT_WORDS.search(text):
        return not ASKS_FOR_ACCOUNT.search(text)
    # "Esas fotos no son reales" pide fotos reales: lo responde real_photos_reply.
    return bool(WRONG_IMAGE_WORDS.search(text)) and not REAL_PHOTO_WORDS.search(text)


def wrong_image_reply(stage, reference):
    logger.warning("Client reported a wrong image: reference=%s", reference)
    return (WRONG_IMAGE_HANDOFF_REPLY if stage == "handoff" else WRONG_IMAGE_REPLY).format(brand=COMMERCIAL_BRAND)


def asks_real_photos(text):
    """'Esas fotos no son reales, envíame fotos reales' (18/11): pide fotos reales, no rechaza las fotos."""
    return bool(PHOTO_WORDS.search(text or "") and REAL_PHOTO_WORDS.search(text or ""))


def real_photos_reply(store, reference, stage):
    """Honest answer to a request for real photos: the bot cannot vouch for an image beyond its category."""
    if stage == "handoff":
        return (f"Entiendo 🙂 Ya registré tu solicitud: el asesor de {COMMERCIAL_BRAND} que te contactará te enviará fotos "
                "actuales del departamento.")
    if store.immediate_delivery(reference):
        return (f"Entiendo 🙂 Un asesor de {COMMERCIAL_BRAND} puede enviarte fotos actuales del departamento y, como es de "
                f"entrega inmediata, también puedes visitarlo para verlo en persona. {ADVISOR_OFFER}")
    return ("Como el proyecto aún está en construcción, las imágenes que te envié son referenciales del proyecto. "
            f"Un asesor de {COMMERCIAL_BRAND} puede enviarte fotos del avance de obra o del departamento piloto. {ADVISOR_OFFER}")


def final_photos_text(store, reference, stage):
    if stage == "handoff":
        return "Esas son todas las fotos que tengo de este proyecto. El asesor que te contactará puede resolver cualquier detalle."
    return "Esas son todas las fotos que tengo de este proyecto. " + store.closing_question(reference)


def photo_turn(store, phone, previous, text, reply, stage, selection=None):
    """Plan the photos of this turn: {'stored', 'text', 'photos'}.

    'stored' is committed to memory, 'text' is sent first (None = no text message) and the last
    photo carries the follow-up as caption, so the question always lands under the last image.
    - Listing: text only.
    - Unit chosen: ficha (its closing question held back), then the cover photo with
      "Tengo N fotos más… ¿Quieres que te envíe más fotos?" as caption.
    - "Sí" to that offer: the next 5 photos, the last one asking again while photos remain;
      the final batch ends with the ficha's closing question (brochure or visit).
    """
    plan = {"stored": reply, "text": reply, "photos": []}
    selection = selection or selected_option(previous, text)
    if selection and selection.get("reference") and not reply.startswith(PHOTOS_UNAVAILABLE_PREFIX):
        reference = selection["reference"]
        _, pending = pending_photos(store, phone, reference)
        if not pending:
            return plan
        rest = len(pending) - 1
        if not rest:
            plan["photos"] = [{"reference": reference, "url": pending[0], "caption": "Imagen referencial del proyecto"}]
            return plan
        ficha = FICHA_CLOSING.sub("", reply).rstrip()
        offer = remaining_photos_line(rest)
        plan.update(stored=f"{ficha}\n\n{offer}" + photo_reference_marker(reference), text=ficha,
                    photos=[{"reference": reference, "url": pending[0], "caption": offer}])
        return plan
    shown = latest_presented_references(previous)
    if len(shown) == 1 and wrong_image_complaint(text):
        closing = wrong_image_reply(stage, shown[0])
        return {"stored": closing + photo_reference_marker(shown[0]), "text": closing, "photos": []}
    if len(shown) == 1 and asks_real_photos(text):
        closing = real_photos_reply(store, shown[0], stage)
        return {"stored": closing + photo_reference_marker(shown[0]), "text": closing, "photos": []}
    if len(shown) == 1 and declines_more_photos(previous, text):
        # "No" to more photos ends the photo flow with the ficha's own closing question.
        closing = ("Perfecto. El asesor que te contactará puede resolver cualquier detalle." if stage == "handoff"
                   else "Perfecto. " + store.closing_question(shown[0]))
        return {"stored": closing + photo_reference_marker(shown[0]), "text": closing, "photos": []}
    resend = len(shown) == 1 and asks_resend_photos(text)
    if len(shown) == 1 and (resend or reply.startswith(PHOTOS_UNAVAILABLE_PREFIX) or wants_more_photos(previous, text)):
        reference = shown[0]
        urls, pending = pending_photos(store, phone, reference, resend=resend)
        if not urls:
            return plan
        if not pending:
            closing = final_photos_text(store, reference, stage).replace("Esas son todas las fotos", "Ya te envié todas las fotos")
            last = last_assistant_message(previous)
            if "Ya te envié todas las fotos" in last or "Esas son todas las fotos" in last or NO_MORE_PHOTOS_REPLY[:40] in last:
                # Asked again with nothing left (13/11, Mar de Grau has one photo): offer someone who can send more.
                closing = NO_MORE_PHOTOS_REPLY.format(brand=COMMERCIAL_BRAND)
            return {"stored": closing + photo_reference_marker(reference), "text": closing, "photos": []}
        batch, rest = pending[:MAX_REQUESTED_PHOTOS], len(pending) - MAX_REQUESTED_PHOTOS
        follow_up = remaining_photos_line(rest) if rest > 0 else final_photos_text(store, reference, stage)
        photos = [{"reference": reference, "url": url} for url in batch]
        photos[-1]["caption"] = follow_up
        return {"stored": follow_up + photo_reference_marker(reference), "text": None, "photos": photos}
    return plan


def graph_message_id(response):
    """wamid del mensaje aceptado por la Graph API, o None."""
    try:
        return response.json()["messages"][0]["id"]
    except (ValueError, KeyError, IndexError, TypeError, AttributeError):
        return None


def send_property_photos(to, photos, store=None, skip_already_sent=True, message_ids=None):
    """Best effort: images go after the text reply and never break the turn. message_ids collects each photo's wamid."""
    if not photos:
        return 0
    try:
        already = store.sent_media(to, [p["url"] for p in photos]) if (store and skip_already_sent) else set()
    except requests.RequestException:
        already = set()
    sent = 0
    for photo in photos:
        if photo["url"] in already:
            continue
        try:
            image = {"link": photo["url"]}
            if photo.get("caption"):
                image["caption"] = photo["caption"]
            response = post_graph_message({"messaging_product": "whatsapp", "recipient_type": "individual", "to": to, "type": "image", "image": image})
            sent += 1
            if message_ids is not None and graph_message_id(response):
                message_ids.append(graph_message_id(response))
            if store:
                store.record_media_delivery(to, photo.get("reference") or "", photo["url"])
        except requests.RequestException:
            logger.warning("Property photo not delivered")
    return sent


def send_photos_with_follow_up(memory, to, plan, store):
    """Fotos y, debajo, la pregunta que las sigue.

    WhatsApp no garantiza el orden de entrega: el 13/11 la pregunta pegada a la última foto apareció sobre la primera.
    En una tanda de varias fotos, la pregunta se envía como texto cuando WhatsApp confirma que llegaron todas (avisos
    de entrega en /webhook, photo_batch_delivered). Una sola foto conserva su pie de foto.
    """
    photos = plan["photos"]
    follow_up = photos[-1].get("caption")
    deferred = follow_up if (memory and len(photos) > 1 and follow_up) else None
    if deferred:
        photos = photos[:-1] + [{key: value for key, value in photos[-1].items() if key != "caption"}]
    message_ids = []
    sent = send_property_photos(to, photos, store, skip_already_sent=False, message_ids=message_ids)
    if deferred:
        try:
            if not message_ids or memory.photo_batch_create(to, deferred, message_ids):
                send_whatsapp_message(to, deferred)
        except requests.RequestException:
            logger.warning("Photo batch follow-up not registered; sent right away")
            send_whatsapp_message(to, deferred)
    elif sent < len(photos) and follow_up and not plan["text"]:
        # The follow-up rides on the last photo; if that photo did not go out, send it as text.
        send_whatsapp_message(to, follow_up)
    return sent


def iter_delivery_statuses(data):
    """(teléfono, wamid) de cada aviso 'delivered' o 'failed' de WhatsApp."""
    if not isinstance(data, dict) or data.get("object") != "whatsapp_business_account":
        return []
    return [(status.get("recipient_id"), status.get("id")) for entry in data.get("entry", [])
            for change in entry.get("changes", []) for status in change.get("value", {}).get("statuses", [])
            if status.get("status") in ("delivered", "failed") and status.get("recipient_id") and status.get("id")]


def handle_delivery_statuses(statuses):
    """Cuando llega la última foto de una tanda, envía la pregunta que va debajo. Nunca rompe el webhook."""
    memory = get_conversation_memory_store()
    if not memory:
        return 0
    released = 0
    for phone, message_id in statuses:
        try:
            for row in memory.photo_batch_delivered(phone, message_id):
                send_whatsapp_message(row["phone"], row["body"])
                released += 1
        except (requests.RequestException, RuntimeError):
            logger.warning("Photo batch follow-up failed after delivery status")
    return released


def post_graph_message(payload):
    """POST one messages payload to the Graph API with the active credentials; raise on rejection."""
    token, phone_number_id = embedded_signup.active_credentials(WHATSAPP_TOKEN, PHONE_NUMBER_ID)
    if not token or not phone_number_id: raise RuntimeError("WhatsApp credentials are not configured")
    response = requests.post(f"https://graph.facebook.com/{GRAPH_API_VERSION}/{phone_number_id}/messages", headers={"Authorization":f"Bearer {token}","Content-Type":"application/json"}, json=payload, timeout=20)
    try:
        response.raise_for_status()
    except requests.HTTPError as error:
        try:
            details = response.json().get("error", {})
        except ValueError:
            details = {}
        logger.error("Graph API rejected reply: status=%s code=%s type=%s message=%s", response.status_code, details.get("code"), details.get("type"), details.get("message"))
        raise error
    return response


# All 2,442 cards with an address write it as "DIRECCIÓN:" (bold or not); the colon keeps out prose like
# "sin dirección en esta tarjeta".
CARD_ADDRESS = re.compile(r"DIRECCI[OÓ]N[\s*_]*:[\s*_]*([^\n]+)", re.IGNORECASE)


def card_address(card):
    """The address line of a Trello card (87 % of cards have one), without markdown; '' if missing."""
    found = CARD_ADDRESS.search(card or "")
    if not found:
        return ""
    address = re.sub(r"[*_`]+", "", found.group(1)).strip(" ,.;:-")
    return address[:160]


def advisor_unit(reference, inventory_matches=None):
    """What the advisor needs to recognise the unit: project, unit, floor, district, price and address.

    Everything comes from the inventory record and its card. Returns None if the unit cannot be read,
    and the notice then shows the code alone, as before.
    """
    if not reference:
        return None
    try:
        item = next((m for m in inventory_matches or [] if m["public"]["public_reference"] == reference), None)
        store = get_inventory_store()
        row = item["public"] if item else (store.unit_row(reference) if store else None)
        if not row:
            return None
        description = row.get("public_description") or ""
        identity = re.match(r"^Proyecto (.*?); unidad (.*?)\.", description)
        floor = re.search(r"\bPiso ([^.]+)\.", description)
        short = " · ".join(part for part in (
            identity.group(1) if identity else (row.get("property_type") or "Departamento").capitalize(),
            f"unidad {identity.group(2)}" if identity else None) if part)
        price = format_price(row["price_amount"], row.get("currency")) if row.get("price_amount") is not None else None
        label = " · ".join(part for part in (short, f"piso {floor.group(1)}" if floor else None, row.get("district"), price) if part)
        address = card_address(store.project_card(reference)) if store else ""
        return {"reference": reference, "short": short, "label": f"{label} ({reference})", "address": address}
    except (requests.RequestException, ValueError, KeyError, TypeError, AttributeError):
        logger.warning("Advisor unit details unavailable; notice shows the code only")
        return None


def notify_advisor_of_handoff(sender, stage, previous, observation, text, criteria, inventory_matches=None, turn_state=None, summary=None, raw_text=None, handoff=HANDOFF_FROM_RULES, handoff_text=None):
    """After the client has their reply, tell the advisor (nota CRM ARENZ). Best effort; never raises.

    `handoff` is the request committed in this turn (a turn of the agent passes it); by default the rules recompute it,
    with handoff_text, the text they decided with (see commit_consistent_turn), so the notice matches the registry."""
    if stage != "handoff":
        return 0
    try:
        if handoff == HANDOFF_FROM_RULES:
            decided = handoff_text or text
            handoff = detected_handoff(previous, sanitize_new_search_observation(observation, decided), decided, inventory_matches)
        name = (turn_state or {}).get("customer_name") or customer_name(previous)
        broker = BROKER_SUMMARY in (summary or "") or broker_terms_told(previous)
        reference = (handoff or {}).get("property_reference") or ((criteria or {}).get("price_offer") or {}).get("reference")
        unit = advisor_unit(reference, inventory_matches)
        return advisor_notify.notify_advisors(post_graph_message, sender, handoff, criteria, raw_text or text, name, broker, unit)
    except Exception:
        logger.exception("Advisor notice skipped")
        return 0


# ---------------------------------------------------------------- CONVERSACION_IA=on
# The AI classifies how the client answered the bot's last question (respuesta_cliente);
# this layer turns that class into an action. Prices, areas, units and availability never
# come from the AI: they come from the inventory, and AI text that carries them is dropped.

ALTERNATIVES_REPLY = "Entendido. ¿Prefieres ampliar los distritos, revisar el presupuesto o que te contacte un asesor?"
CLOSING_REPLY = ("Gracias por escribir a {brand}. Cuando quieras retomar tu búsqueda, ver más fotos o hablar con un asesor, "
                 "escríbeme por aquí. 😊")
CLOSING_AFTER_HANDOFF_REPLY = "¡Gracias a ti! El asesor de {brand} te escribirá pronto por aquí 🙌"
CHANGE_CRITERIA_REPLY = "Claro. ¿Qué te gustaría cambiar: el distrito, el presupuesto o los dormitorios?"
REPETITION_REPLIES = {
    "unit": "Tienes razón, disculpa la repetición. ¿Quieres ver otras opciones, más fotos o que un asesor te contacte?",
    "listing": "Tienes razón, disculpa. ¿Quieres revisar alguna de estas opciones o cambiar algún criterio de búsqueda?",
    "other": "Tienes razón, disculpa la repetición. ¿En qué más te puedo ayudar con tu búsqueda?",
}
UNIT_FOLLOW_UP = "¿Quieres saber algo más de este departamento o que te contacte un asesor?"
YES_NO_OFFERS = {"mas_fotos", "brochure", "visita", "asesor", "entrega"}
AI_TEXT_FORBIDDEN = re.compile(
    r"(?:S/|US\$|\$|soles|d[oó]lares|\bUSD\b|\bPEN\b)\s*\.?\s*\d|\d[\d.,]*\s*(?:soles|d[oó]lares|lucas|mil\b|k\b|m²|m2\b|mts?\b|metros)"
    r"|disponib|\bC2-|\bref\.|\bunidad(?:es)?\s+(?:n[°º.]?\s*)?\d|\d+\s*(?:dormitorios|dorm\b|ba[ñn]os|cuartos|habitaciones)"
    r"|\bpiso\s+\d|tenemos disponible|encontr[eé]|te mostrar[eé] las opciones", re.IGNORECASE)


def last_bot_message(previous):
    turns = recent_conversation_turns(previous, limit=8, raw=True) if isinstance(previous, dict) else []
    return next((t["content"] for t in reversed(turns) if t["direction"] == "assistant"), "")


def bot_offer(previous):
    """What the bot's last message asked for, so a yes/no can be read against it."""
    last = last_bot_message(previous)
    if last.startswith(("Entendido, no te contactará un asesor", "Gracias por escribir a")) or CLOSING_THANKS_BASE in last:
        return "cerrada"
    if MORE_PHOTOS_QUESTION in last:
        return "mas_fotos"
    if BROCHURE_OFFER in last:
        return "brochure"
    if VISIT_OFFER in last:
        return "visita"
    if "te contacte un asesor" in last:
        return "asesor"
    if "¿Te muestro las de entrega en los próximos años?" in last or "¿Te muestro las de entrega inmediata?" in last:
        return "entrega"
    if "Responde con el número de la opción" in last or REPETITION_REPLIES["listing"] in last:
        return "listado"
    return "otra"


# Lo que convierte un "no" en un pedido: "no, pero mándame fotos", "no gracias, ¿tiene cochera?".
REQUEST_AFTER_NO = re.compile(r"\bpero\b|\?|\b(?:foto|opci[oó]n|otra|otro|mejor|precio|cu[aá]nto|d[oó]nde|cochera|estacionamiento|"
                              r"visita|asesor|llam|ficha|brochure|plano|distrito|presupuesto|dormitorio)|\d", re.IGNORECASE)


def plain_refusal(text):
    """'no', 'nel', 'todavía no', 'no gracias, así está bien': un rechazo sin ningún pedido."""
    normalized = " ".join((text or "").casefold().split()).strip(".!¡ ")
    found = NEGATIVE_PATTERN.match(normalized)
    return bool(found) and not REQUEST_AFTER_NO.search(normalized[found.end():])


# Una contraoferta por la unidad en pantalla no es un presupuesto nuevo. El 02/11, "Tengo 200 mil soles en mano,
# ¿puedes venderme a ese precio?" ante una unidad de S/ 420,000 cambió la búsqueda a S/ 200,000.
PRICE_PROPOSAL_OFFER = "presentar tu propuesta"
NEGOTIATION_PATTERN = re.compile(
    r"\bv[eé]nd[ae]me(?:l[oa])?\b|\bvend[ée]rme(?:l[oa])?\b|\bme l[oa] dej[aá]s\b|\bl[oa] dej[aá]s? en\b|\brebaj|\bdescuento"
    r"|\bnegocia|\b(?:te|les?) ofrezco\b|\b(?:a|por|en) ese (?:precio|monto)\b|\b(?:precio final|[uú]ltimo precio)\b",
    re.IGNORECASE)


OFFER_AMOUNT = re.compile(
    r"(?P<pre>S/\.?|US\$|\$)?\s*(?P<num>\d{1,3}(?:[.,]\d{3})+|\d+(?:[.,]\d+)?)\s*"
    r"(?P<mult>mil\b|k\b|mill[oó]n(?:es)?\b)?\s*(?P<cur>soles|lucas|lukas|d[oó]lares|cocos|verdes|usd|pen)?", re.IGNORECASE)


def offered_amount(text, item):
    """The amount the client offers for the unit on screen, read from the message (never from the AI).

    "200 mil", "350000", "S/ 300,000" and a bare "380" (thousands, next to a price in the hundreds of
    thousands) are read; returns {"amount", "currency"} or None when the message names no amount.
    """
    listed = float(item["public"]["price_amount"]) if item else 0
    for match in OFFER_AMOUNT.finditer(text or ""):
        raw = match.group("num")
        value = float(raw.replace(".", "").replace(",", "")) if re.fullmatch(r"\d{1,3}(?:[.,]\d{3})+", raw) else float(raw.replace(",", "."))
        mult = (match.group("mult") or "").casefold()
        if mult in ("mil", "k"):
            value *= 1_000
        elif mult.startswith("mill"):
            value *= 1_000_000
        elif value < 1_000 and listed >= 100_000:
            value *= 1_000
        if value < 10_000:
            continue
        word = (match.group("cur") or match.group("pre") or "").casefold()
        currency = ("USD" if word in ("us$", "$", "dólares", "dolares", "cocos", "verdes", "usd") else
                    "PEN" if word in ("s/", "s/.", "soles", "lucas", "lukas", "pen") else
                    (item["public"]["currency"] if item else None))
        return {"amount": int(value), "currency": currency}
    return None


def price_proposal_reply(item):
    """The listed price comes from the inventory record; the proposal goes to an advisor, never answered by the bot."""
    if item:
        public = item["public"]
        listed = f"El precio publicado de {unit_display_name(item)} es {format_price(public['price_amount'], public['currency'])}. "
    else:
        listed = ""
    return (f"Entiendo tu propuesta 🙂 {listed}Una oferta distinta la revisa un asesor de {COMMERCIAL_BRAND}. "
            f"¿Quieres que te contacte un asesor para {PRICE_PROPOSAL_OFFER} por esta unidad?")


NO_MORE_PHOTOS_REPLY = ("Por ahora no tengo más fotos de este proyecto en el chat 📷 Un asesor de {brand} puede enviarte más "
                        "imágenes, los planos y el brochure. ¿Quieres que te contacte un asesor?")


def corrected_reply_class(reply_class, text):
    """Corrige dos confusiones que la IA real tuvo en la prueba del 02/11 (scripts/probar_ia_real.py).

    - Ante una oferta, un "no" simple a veces llega con el pedido de la oferta ("todavía no" al asesor ->
      rechaza/asesor, "nop" a más fotos -> rechaza/fotos) y el bot hacía justo lo rechazado.
    - "no, mejor la 2" llegaba como otras_opciones (con opcion 2) y se mostraban más opciones.
    - Una pregunta por un dato de la unidad llegaba como rechaza u otra sin pedido ("no gracias, pero
      ¿tiene cochera?", "¿y cuánto cuesta?") y el bot cerraba o no la respondía.
    """
    if not reply_class:
        return reply_class
    kind, request, fact, option = reply_class["tipo"], reply_class["pedido"], reply_class["dato"], reply_class["opcion"]
    # "Antes quiero ver más imágenes" ante la oferta de visita llegó como rechaza (13/11) y el bot cerró la conversación.
    if kind in ("rechaza", "otra") and request == "ninguno" and PHOTO_WORDS.search(text or "") and not plain_refusal(text):
        return {**reply_class, "tipo": "pide_otra_cosa", "pedido": "fotos"}
    if kind != "cierra" and plain_refusal(text):
        return {**reply_class, "tipo": "rechaza", "pedido": "ninguno", "dato": "ninguno", "opcion": None}
    # "no, mejor la 2" llegaba a veces como otras_opciones con opcion 2: el número que escribió manda.
    if option and request in ("ninguno", "otras_opciones") and re.search(rf"(?<!\d){option}(?!\d)", text or ""):
        return {**reply_class, "tipo": "pide_otra_cosa" if kind in ("rechaza", "otra") else kind, "pedido": "opcion"}
    if kind in ("rechaza", "otra") and fact != "ninguno" and request in ("ninguno", "dato_unidad"):
        return {**reply_class, "tipo": "pide_otra_cosa", "pedido": "dato_unidad"}
    # 03/12 (…4062): "En que piso esta?? Y esta libre de hipoteca y gravamen??" llegó como rechaza a la visita y el bot
    # cerró con "no te contactará un asesor". Una pregunta no es un rechazo (plain_refusal ya dejó pasar los "no").
    if kind == "rechaza" and "?" in (text or ""):
        return {**reply_class, "tipo": "pide_otra_cosa", "pedido": "dato_unidad"}
    return reply_class


def customer_reply(observation):
    """respuesta_cliente from the observation, cleaned; None when the AI did not classify."""
    data = observation.get("respuesta_cliente") if isinstance(observation, dict) else None
    if not isinstance(data, dict) or data.get("tipo") not in CUSTOMER_REPLY_TYPES:
        return None
    option = data.get("opcion")
    return {"tipo": data["tipo"],
            "pedido": data.get("pedido") if data.get("pedido") in CUSTOMER_REQUESTS else "ninguno",
            "opcion": option if isinstance(option, int) and not isinstance(option, bool) and 0 < option < 100 else None,
            "dato": data.get("dato") if data.get("dato") in UNIT_FACTS_ASKED else "ninguno"}


# 10/12 (Willy): la IA respondió dos veces "el precio lo confirma un asesor", con el precio en el inventario.
PRICE_DEFLECTION = re.compile(r"\b(?:precio|costo|valor)s?\b[^.?!]{0,70}\b(?:confirma|asesor)|"
                              r"\basesor\b[^.?!]{0,50}\b(?:precio|costo)s?\b", re.IGNORECASE)


def ai_reply_text(observation, previous):
    """The AI's own sentence, only if it states no price, area, unit or availability and is not a repeat."""
    reply = observation.get("assistant_reply") if isinstance(observation, dict) else None
    if not isinstance(reply, str):
        return None
    reply = reply.strip()
    if not reply or len(reply) > 300 or reply.count("?") > 1 or AI_TEXT_FORBIDDEN.search(reply) \
            or LEGAL_CLAIM.search(reply) or PRICE_DEFLECTION.search(reply):
        return None
    last = customer_visible_reply(last_bot_message(previous)).casefold()
    if last and difflib.SequenceMatcher(None, last, reply.casefold()).ratio() > 0.8:
        return None
    return reply


def unit_display_name(item):
    found = re.match(r"^Proyecto (.*?); unidad (.*?)\.", item["public"].get("public_description") or "")
    return f"{found.group(1)} (unidad {found.group(2)})" if found else "Esta unidad"


def unit_fact_reply(item, fact):
    """A unit fact written from the inventory record, never by the AI; None if the record lacks it."""
    public = item["public"]
    name = unit_display_name(item)
    description = public.get("public_description") or ""
    if fact == "estacionamiento":
        return parking_question_reply(item)
    if fact == "precio":
        sentence = f"{name} tiene un precio de {format_price(public['price_amount'], public['currency'])}."
    elif fact == "area":
        area = public.get("area_total_m2") or public.get("area_m2")
        sentence = f"{name} tiene {float(area):g} m²." if area else None
    elif fact in ("dormitorios", "banos"):
        parts = []
        if public.get("bedrooms") is not None:
            parts.append(f"{float(public['bedrooms']):g} dormitorios")
        if public.get("bathrooms") is not None:
            parts.append(f"{float(public['bathrooms']):g} baños")
        sentence = f"{name} tiene {' y '.join(parts)}." if parts else None
    elif fact == "piso":
        floor = re.search(r"\bPiso ([^.]+)\.", description)
        sentence = f"{name} está en el piso {floor.group(1)}." if floor else None
    elif fact == "entrega":
        when = re.search(r"Entrega según fuente: ([^.]+)\.", description)
        sentence = (f"{name} es de entrega inmediata." if item_delivery(item) == "inmediata" else
                    f"{name} tiene entrega prevista para {when.group(1)}." if when else
                    f"La fecha de entrega de {name} está por confirmar.")
    else:
        return None
    return f"{sentence} {UNIT_FOLLOW_UP}" if sentence else None


def option_reference(previous, number):
    """Reference shown as option `number` in any recent listing (the ficha in between does not hide it)."""
    for turn in reversed(recent_conversation_turns(previous, limit=8, raw=True)):
        if turn["direction"] == "assistant":
            pairs = dict(re.findall(r"(?m)^(\d{1,2})\.\s[^\n]*\n[^\n]*?\bRef\.\s*([A-Za-z0-9-]+)", turn["content"]))
            if str(number) in pairs:
                return pairs[str(number)]
    return None


AMOUNT_IN_TEXT = re.compile(r"\d|\b(?:mil|mill[oó]n|millones|lucas|k)\b", re.IGNORECASE)


def without_invented_budget(observation, text, previous=None):
    """Sin una cifra en el mensaje no hay presupuesto nuevo: ante 'ta caro' la IA real puso a veces el precio de la
    unidad (S/ 289,460) como presupuesto máximo, y el bot volvía a mostrar esa misma unidad. Se conserva el presupuesto
    que ya se conocía (la IA lo repite en slot_updates y una búsqueda nueva lo necesita)."""
    if not isinstance(observation, dict) or AMOUNT_IN_TEXT.search(text or ""):
        return observation
    known = (conversation_state(previous) or {}).get("budget_max") if isinstance(previous, dict) else None
    actions = [a for a in observation.get("criteria_actions") or [] if not (isinstance(a, dict) and a.get("field") == "budget_max")]
    slots = observation.get("slot_updates")
    if isinstance(slots, dict) and slots.get("budget_max") not in (None, known):
        slots = {**slots, "budget_max": known}
    return {**observation, "criteria_actions": actions, "slot_updates": slots}


# Un mensaje así abre una consulta nueva: lo que el cliente dijo en otra búsqueda no se le atribuye en esta.
AD_ARRIVAL_PATTERN = re.compile(
    r"\b(?:vengo|vine|llego|llegu[eé]|escribo|vi)\b.{0,30}\b(?:anuncio|aviso|publicidad|publicaci[oó]n)\b", re.IGNORECASE)
# Números que no son dinero: cantidades, medidas, años y números sueltos de una o dos cifras (la opción 2).
NOT_MONEY = re.compile(
    r"\bc2-\w+|\b(?:opci[oó]n|unidad|n[uú]mero|piso)\s*\d+\b"
    r"|\b\d+(?:[.,]\d+)?\s*(?:(?:a|o|y|-)\s*\d+\s*)?(?:dorm?\w*|hab\w*|cuart\w*|ba[nñ]\w*|m2\b|m²|mt\w*|metros?\b"
    r"|pisos?\b|cocher\w*|estac\w*|a[nñ]os?\b|mes(?:es)?\b|semanas?\b|d[ií]as?\b|personas?\b|hijos?\b|fotos?\b)"
    r"|\b20[2-4]\d\b(?!\s*(?:mil\b|k\b|d[oó]lares|soles|usd|lucas))"
    r"|(?<![\d.,/$])\b\d{1,2}\b(?![.,]?\d|\s*(?:mil\b|k\b|mill|palos?\b|d[oó]lares|soles|usd|lucas|cocos))", re.IGNORECASE)
PAYMENT_IN_TEXT = re.compile(
    r"\b(?:contado|cash|efectivo|cr[eé]dito\w*|hipotec\w*|banco|financ\w*|cuotas?|pr[eé]stamo|mivivienda|techo\s+propio"
    r"|bono|afp|mixto|pag(?:o|ar\w*)|precalific\w*|preaprobad\w*)\b", re.IGNORECASE)
TIMELINE_IN_TEXT = re.compile(
    r"\b(?:ahora|ahorita|hoy|ma[nñ]ana|pronto|urg\w*|apuro|prisa|inmediat\w*|lo\s+antes|cuanto\s+antes|ya\s+mismo|meses|mes"
    r"|semanas?|a[nñ]os?|trimestre|verano|invierno|navidad|quincena|(?:corto|mediano|largo)\s+plazo"
    r"|enero|febrero|marzo|abril|mayo|junio|julio|agosto|sep?tiembre|setiembre|octubre|noviembre|diciembre|20[2-4]\d)\b", re.IGNORECASE)


def arrives_from_ad(text):
    return bool(AD_ARRIVAL_PATTERN.search(text or ""))


def fields_said(text, previous, opens_search):
    """Qué datos de calificación dijo de verdad el cliente en este mensaje (o respondió a la pregunta del bot)."""
    text = text or ""
    # Quien llega de un anuncio no está respondiendo a la última pregunta de la conversación anterior.
    asked = last_bot_message(previous) if not arrives_from_ad(text) else ""
    asked_budget = "presupuesto máximo" in asked or "soles o en dólares" in asked
    said = set()
    if AMOUNT_IN_TEXT.search(text if asked_budget else NOT_MONEY.sub(" ", text)):
        said.add("budget_max")
    if "budget_max" in said or asked_budget or re.search(r"\b(?:soles?|d[oó]lares?|usd|pen)\b|s/|\$", text, re.IGNORECASE):
        said.add("currency")
    if PAYMENT_IN_TEXT.search(text) or PAYMENT_QUESTION in asked:
        said.update(("payment_method", "credit_status"))
    if TIMELINE_IN_TEXT.search(text) or "para cuándo" in asked:
        said.add("purchase_timeline")
    for field, words in (("bedrooms", r"\d|\b(?:un|una|uno|dos|tres|cuatro|cinco|dorm\w*|hab\w*|cuart\w*|mono\w*|flat|loft)\b"),
                         ("area_min_m2", r"m2|m²|\bme?t"), ("bathrooms_min", r"ba[nñ]"),
                         ("parking_required", r"cocher|estacion|garaje|parking")):
        if not opens_search or re.search(words, text, re.IGNORECASE):
            said.add(field)
    return said


GUARDED_FIELDS = ("budget_max", "currency", "payment_method", "credit_status", "purchase_timeline", "bedrooms",
                  "area_min_m2", "bathrooms_min", "parking_required")


def without_unsaid_fields(observation, text, previous=None):
    """El cliente no dijo el dato en este mensaje: no se guarda ni se le atribuye.

    29/11: "Hola, vengo del anuncio del depa de 3 dormitorios en Chorrillos" se guardó con S/ 750,000, contado y "lo
    antes posible", copiados por la IA de otra búsqueda (Lince, una hora antes). Dentro de la misma búsqueda se
    conserva lo que el cliente ya dijo; en una búsqueda nueva, nada de la anterior.
    """
    if not isinstance(observation, dict):
        return observation
    if arrives_from_ad(text):
        observation = {**observation, "intent": "new_search"}
    # 'Otra opción' o elegir un número sigue la misma búsqueda aunque la IA la marque nueva (ver rules_turn).
    opens = observation.get("intent") == "new_search" and not is_more_request(text) and not selected_option(previous, text)
    said = fields_said(text, previous, opens)
    known = (conversation_state(previous) or {}) if isinstance(previous, dict) and not opens else {}
    unsaid = [field for field in GUARDED_FIELDS if field not in said]
    result = dict(observation)
    if isinstance(observation.get("criteria_actions"), list):
        result["criteria_actions"] = [a for a in observation["criteria_actions"] if not (
            isinstance(a, dict) and a.get("field") in unsaid and a.get("action") != "REMOVE")]
    slots = observation.get("slot_updates")
    if isinstance(slots, dict):
        result["slot_updates"] = {**slots, **{f: known.get(f) for f in unsaid if slots.get(f) is not None}}
    # La frase cálida tampoco puede atribuirle lo que no dijo ("pagar al contado te da más poder de negociación").
    phrase = observation.get("frase_puente")
    if isinstance(phrase, str) and (
            ("payment_method" in unsaid and PAYMENT_IN_TEXT.search(phrase))
            or ("budget_max" in unsaid and re.search(r"presupuesto|monto", phrase, re.IGNORECASE))
            or ("purchase_timeline" in unsaid and TIMELINE_IN_TEXT.search(phrase))):
        result["frase_puente"] = ""
    return result


def changes_criteria(criteria, actions):
    """True solo si las acciones cambian algo: la IA a veces repite un criterio conocido ('UPDATE property_type
    departamento' en 'no, mejor la 2') y eso mandaba el turno a las reglas, que leían el 'no' como 'no más fotos'."""
    if not actions:
        return False
    try:
        updated = apply_criteria_actions(copy.deepcopy(criteria), actions)
    except (TypeError, ValueError, KeyError, AttributeError):
        return True
    fields = {action.get("field") for action in actions if isinstance(action, dict)}
    return any(updated.get(field) != criteria.get(field) for field in fields) or not fields


def conversational_turn(sender, previous, text, observation, inventory_store):
    """Act on the client's answer to the bot's last question.

    Returns (result, text): a complete turn, or (None, text) to run the rules, where text may be
    rewritten to the canonical form the rules already understand ('Sí', 'más opciones'...).
    """
    reply_class = customer_reply(observation)
    greeting = re.sub(r"[^\w\s]", "", (text or "").casefold()).strip() in {"hola", "buenos días", "buenos dias", "buenas tardes", "buenas noches"}
    if not reply_class or greeting or customer_pause_reply(text) or is_new_search_request(text):
        return None, text
    reply_class = corrected_reply_class(reply_class, text)
    kind, request, offer = reply_class["tipo"], reply_class["pedido"], bot_offer(previous)
    stage = (previous or {}).get("stage") or "conversation"
    shown = latest_presented_references(previous)
    unit = shown[0] if len(shown) == 1 and stage in ("property_detail", "handoff") else None
    neutral = {**observation, "intent": "confirmation", "slot_updates": {}, "criteria_actions": [], "criteria_change": False, "handoff": False}
    turn_state, criteria = search_state_for_turn(previous, neutral, text)
    criteria = dict(criteria)
    slots = validated_slot_updates(observation.get("slot_updates"))
    # New search data ("ya te dije, en Surco") goes through the rules, which store it. Only explicit actions or
    # core fields count: the model tends to echo known criteria and loose preferences in every turn.
    changes_search = changes_criteria(criteria, observation.get("criteria_actions")) or any(
        slots.get(key) not in (None, [], "") and slots.get(key) != criteria.get(key)
        for key in ("districts", "budget_max", "currency", "bedrooms"))

    def matches():
        return turn_matches(inventory_store, criteria, previous)

    def done(reply, new_stage, summary, reference=None, plan=None, found=(None, None)):
        stored = reply + (photo_reference_marker(reference) if reference and reference not in reply else "")
        if found == (None, None):
            found = matches()
        return ({"observation": observation, "search_state": turn_state, "criteria": criteria, "stage": new_stage,
                 "summary": summary, "plan": plan or {"stored": stored, "text": reply, "photos": []},
                 "inventory_matches": found[0], "inventory_cutoff": found[1]}, text)

    if unit and wrong_image_complaint(text):
        return done(wrong_image_reply(stage, unit), stage, f"Cliente reporta que una imagen de {unit} no corresponde al inmueble; revisar fotos.", unit)

    if unit and kind != "cierra" and (request == "negociar_precio" or NEGOTIATION_PATTERN.search(text or "")):
        found = matches()
        item = next((m for m in found[0] or [] if m["public"]["public_reference"] == unit), None)
        # The offer travels with the search so the advisor sees it in CUÁNTO; the budget stays as it was.
        criteria["price_offer"] = {**(offered_amount(text, item) or {"amount": None, "currency": None}), "reference": unit}
        offer = criteria["price_offer"]
        summary = (f"Cliente ofrece {offer['currency'] or ''} {offer['amount']:,} por {unit}; se ofrece un asesor."
                   if offer["amount"] else f"Cliente pide rebaja por {unit}; se ofrece un asesor.")
        return done(price_proposal_reply(item), stage, summary.replace("  ", " "), unit, found=found)

    if kind == "cierra":
        if offer == "cerrada":
            return done(CLOSING_THANKS_REPLY, stage, "Cliente agradece tras el cierre.")
        if stage == "handoff":
            return done(CLOSING_AFTER_HANDOFF_REPLY.format(brand=COMMERCIAL_BRAND), "handoff", "Cliente se despide; derivación ya registrada.", unit)
        return done(CLOSING_REPLY.format(brand=COMMERCIAL_BRAND), "awaiting_customer", "Cliente cierra la conversación; sin seguimiento automático.", unit)

    # Pedir más opciones, fotos o elegir una opción no es cambiar la búsqueda, aunque la IA añada algo como la
    # preferencia 'opcion_2' o marque una búsqueda nueva ("no, pero muéstrame otra" llegó a reiniciar la búsqueda).
    # Also for "acepta": on 13/11 "Busco depas en Chorrillos" after "...¿o que te contacte un asesor?" came classified as
    # acepta, was rewritten to "Sí" and registered an advisor request instead of searching Chorrillos.
    if changes_search and kind in ("queja_repeticion", "rechaza", "pide_otra_cosa", "acepta") and request not in ("opcion", "otras_opciones", "fotos"):
        return None, text

    if kind == "queja_repeticion":
        context = "unit" if unit else "listing" if offer == "listado" or (shown and stage == "qualified") else "other"
        reply = ai_reply_text(observation, previous) or REPETITION_REPLIES[context]
        return done(reply, stage, "Cliente señala que el bot repite; no se repite la información.", unit)

    if kind == "rechaza" and request == "ninguno":
        if offer in ("brochure", "visita", "asesor"):
            return done(OFFER_DECLINED_REPLY.format(brand=COMMERCIAL_BRAND), "awaiting_customer",
                        "Cliente no desea asesor por ahora; conversación cerrada sin seguimiento automático.")
        if offer == "mas_fotos" and unit:
            if stage == "handoff":
                closing = "Perfecto. El asesor que te contactará puede resolver cualquier detalle."
            else:
                try:
                    closing = "Perfecto. " + (inventory_store.closing_question(unit) if inventory_store else ADVISOR_OFFER)
                except requests.RequestException:
                    closing = "Perfecto. " + ADVISOR_OFFER
            return done(closing, stage, "Cliente no quiere más fotos; se pasa a la pregunta de cierre.", unit)
        if offer in ("entrega", "listado"):
            return done(ALTERNATIVES_REPLY, "qualified", "Cliente rechaza las opciones ofrecidas; se proponen alternativas.")
        if offer == "cerrada":
            return done(CLOSING_THANKS_REPLY, stage, "Conversación ya cerrada.")
        return None, text

    if kind == "acepta":
        return None, ("Sí" if offer in YES_NO_OFFERS else text)

    if kind in ("pide_otra_cosa", "rechaza"):
        if request == "otras_opciones":
            return None, "Muéstrame más opciones"
        if request == "fotos":
            if unit and inventory_store and asks_real_photos(text):
                try:
                    reply = real_photos_reply(inventory_store, unit, stage)
                except requests.RequestException:
                    reply = None
                if reply:
                    return done(reply, stage, "Cliente pide fotos reales; se ofrece un asesor (y visita si es de entrega inmediata).", unit)
            return None, "Envíame más fotos"
        if request == "asesor":
            return None, ("Sí" if offer in ("brochure", "visita", "asesor") else "Quiero hablar con un asesor")
        if request == "opcion" and reply_class["opcion"]:
            reference = option_reference(previous, reply_class["opcion"])
            found = matches()
            item = next((m for m in found[0] or [] if m["public"]["public_reference"] == reference), None)
            if not item:
                return None, text
            reply = full_unit_reply(item)
            selection = {"index": reply_class["opcion"], "reference": reference, "count": len(shown)}
            try:
                plan = photo_turn(inventory_store, sender, previous, text, reply, "property_detail", selection)
            except requests.RequestException:
                plan = None
            return done(reply, "property_detail", f"Detalle de la referencia elegida {reference}.", plan=plan, found=found)
        if request == "dato_unidad" and unit:
            found = matches()
            item = next((m for m in found[0] or [] if m["public"]["public_reference"] == unit), None)
            facts = unit_facts_asked(item, text) if item else None
            reply = f"{facts} {unit_follow_up(item, previous)}" if facts else (unit_fact_reply(item, reply_class["dato"]) if item else None)
            if reply:
                return done(reply, stage, f"Dato de la unidad {unit} desde el inventario.", unit, found=found)
            return None, text
        if request == "cambiar_criterios":
            reply = ai_reply_text(observation, previous) or CHANGE_CRITERIA_REPLY
            return done(reply, stage, "Cliente quiere cambiar la búsqueda; se pregunta qué cambiar.", unit)
    return None, text


# Agentes o corredores que buscan para un cliente: colaboración comercial, no compradores directos.
AGENT_COMMISSION_SHARE = os.getenv("AGENT_COMMISSION_SHARE", "50 % para cada parte").strip()
BROKER_PATTERN = re.compile(
    r"\b(?:soy|somos)\s+(?:una?\s+)?(?:agentes?|corredor(?:a|es)?|brokers?|asesor(?:a|es)?\s+inmobiliari[oa]s?)\b"
    r"|\bpara\s+(?:una?|mis?)\s+clientes?\b|\bmis?\s+clientes?\s+(?:busca|está|esta|quiere|necesita)"
    r"|\bcompart(?:en|es|imos|ir)\s+(?:la\s+)?comisi[oó]n", re.IGNORECASE)
BROKER_SUMMARY = "Contacto de colaboración: agente inmobiliario que busca para un cliente."


def broker_terms_told(previous):
    """The bot already told this contact the collaboration terms (so it is an agent)."""
    return isinstance(previous, dict) and any(
        turn["direction"] == "assistant" and "colaboración con agentes" in turn["content"]
        for turn in recent_conversation_turns(previous, limit=8, raw=True))


def is_broker_message(text):
    return bool(BROKER_PATTERN.search(text or ""))


def broker_reply(rules_reply, fallback=None):
    commission = f", compartiendo la comisión al {AGENT_COMMISSION_SHARE}" if AGENT_COMMISSION_SHARE else ""
    opening = (f"¡Mucho gusto! 😊 Soy {ASSISTANT_NAME}, de {COMMERCIAL_BRAND}. Sí trabajamos en colaboración con agentes "
               f"inmobiliarios{commission}.")
    # Ante la presentación genérica se pregunta qué busca su cliente; un listado o una pregunta concreta se conservan.
    if not rules_reply or rules_reply in (INTRODUCTION, fallback):
        return f"{opening} ¿Qué departamento o en qué distrito busca tu cliente? 🏡"
    return f"{opening}\n\n{rules_reply}"


NEW_SEARCH_PREFIX = "Nueva búsqueda iniciada. "
DISTRICT_QUESTION = "¿En qué distrito o distritos te gustaría tu departamento?"
NAME_QUESTION = "¿Me podrías indicar tu nombre?"
FREE_QUERY_REPLY = "Claro. Puedo orientarte sobre tu búsqueda inmobiliaria. ¿Qué deseas consultar?"
# Preguntas de calificación que pueden esperar a que el cliente diga su nombre.
QUALIFYING_REPLIES = (DISTRICT_QUESTION, "¿Cuál es tu presupuesto máximo aproximado? Puedes indicarlo en soles o en dólares.",
                      "¿Ese monto es en soles o en dólares?", "¿Cuántos dormitorios necesitas?")
NAME_WORD = r"[A-Za-zÁÉÍÓÚÜÑáéíóúüñ]{2,20}"
NAME_INTRO_PATTERN = re.compile(rf"\b(?P<intro>me llamo|mi nombre es|soy|te saluda|le saluda|les saluda|te escribe|le escribe|habla)\s+(?P<name>{NAME_WORD}(?:\s+{NAME_WORD})?)", re.IGNORECASE)
NOT_A_NAME = {
    "de", "del", "la", "el", "los", "las", "un", "una", "y", "e", "o", "en", "con", "para", "por", "que", "yo", "mi", "su",
    "agente", "agentes", "corredor", "corredora", "broker", "asesor", "asesora", "inmobiliaria", "inmobiliario",
    "cliente", "interesado", "interesada", "nuevo", "nueva", "independiente", "propietario", "propietaria",
    "no", "si", "sí", "hola", "ok", "okay", "gracias", "busco", "buscamos", "quiero", "queremos", "ya", "claro",
    "prefiero", "depa", "departamento", "información", "informacion", "buenas", "buenos", "tardes", "días", "dias",
    "noches", "perfecto", "listo", "bien", "dale", "vale", "nada", "todavía", "todavia", "luego", "después", "despues",
    "lima", "peruano", "peruana", "contado", "crédito", "credito", "más", "mas", "fotos", "opciones", "otra", "otro",
    "soy", "me", "llamo", "es", "tengo", "estoy", "necesito", "busca", "quisiera", "deseo", "aquí", "aqui", "chau",
}


def customer_name(previous):
    state = (previous or {}).get("state") if isinstance(previous, dict) else None
    name = state.get("customer_name") if isinstance(state, dict) else None
    return name if isinstance(name, str) and name.strip() else None


def _clean_name(words):
    words = [w for w in words if w]
    if not words or words[0].casefold() in NOT_A_NAME:
        return None
    if len(words) > 1 and words[1].casefold() in NOT_A_NAME:
        words = words[:1]
    return " ".join(w[:1].upper() + w[1:].lower() for w in words)


def name_from_text(text, asked=False):
    """Nombre dicho por el cliente ('me llamo Ana', 'soy Ana') o, si el bot lo pidió, una respuesta corta ('Ana Pérez')."""
    text = (text or "").strip()
    for found in NAME_INTRO_PATTERN.finditer(text):
        if found.group("intro").casefold() != "soy" or asked or found.start() < 40:
            name = _clean_name(found.group("name").split())
            if name:
                return name
    if asked:
        # El mismo filtro que en cualquier otro momento: "Precio" o "Genial" no son nombres (05/12, …1136 quedó "Precio").
        return bare_name(text)
    return None


# Palabras que no son nombres aunque lleguen solas: respuestas a otras preguntas del bot (pago, plazo, sí/no, números).
NOT_A_NAME_EXTRA = {
    "uno", "dos", "tres", "cuatro", "cinco", "seis", "siete", "ocho", "nueve", "diez", "cien", "mil", "millón", "millon",
    "ahora", "pronto", "mañana", "manana", "hoy", "año", "ano", "años", "mes", "meses", "semana", "semanas", "antes",
    "posible", "apuro", "inmediata", "inmediato", "enero", "febrero", "marzo", "abril", "mayo", "junio", "julio",
    "agosto", "setiembre", "septiembre", "octubre", "noviembre", "diciembre", "hipotecario", "hipoteca", "banco", "bono",
    "afp", "efectivo", "mixto", "evaluando", "sip", "nop", "nel", "okey", "genial", "excelente", "chevere", "chévere",
    "super", "súper", "bacán", "bacan", "interesa", "gusta", "encanta", "sirve", "puedo", "podria", "podría", "visita",
    "visitar", "verlo", "fotos", "foto", "precio", "costo", "cuanto", "cuánto", "donde", "dónde", "cual", "cuál",
    "como", "cómo", "cuando", "cuándo", "qué", "quien", "quién", "alquiler", "venta", "compra", "comprar", "soles",
    "dolares", "dólares", "lucas", "dormitorios", "baños", "cochera", "estacionamiento", "piso", "zona", "parte",
    "chorrillos", "surco", "miraflores", "barranco", "lince", "también", "tambien", "igual", "entiendo", "exacto",
    "correcto", "seguro", "obvio", "porfa", "favor", "pues", "ps", "nomas", "nomás", "hasta", "aún", "aun", "este", "esta",
}
NAME_CONNECTORS = {"de", "del", "la", "las", "los", "y"}
BARE_NAME_LEAD = re.compile(r"^(?:hola|buenas|buenos días|buenas tardes|buenas noches|buen día)?[\s,!.]*"
                            r"(?:(?:me llamo|mi nombre es|soy|le saluda|te saluda|habla)\s+)?", re.IGNORECASE)
NAME_ASK_MARK = "tu nombre"


def bare_name(text):
    """'Guadalupe Carpio', 'sheyla chirinos', 'María de los Ángeles' -> el nombre; None si el mensaje no es solo un nombre
    propio (1 a 4 palabras con letras, sin números ni preguntas, sin palabras de otras respuestas)."""
    text = (text or "").strip()
    if not text or re.search(r"[\d?¿@/:]", text):
        return None
    words = BARE_NAME_LEAD.sub("", text).strip(" .!¡,😊🙂👋🙏").split()
    folded = [w.casefold() for w in words]
    real = [w for w in folded if w not in NAME_CONNECTORS]
    if not 1 <= len(real) <= 4 or len(words) > 6 or not all(re.fullmatch(NAME_WORD, w) for w in words):
        return None
    if folded[0] in NAME_CONNECTORS or folded[-1] in NAME_CONNECTORS:
        return None
    if any(w in NOT_A_NAME or w in NOT_A_NAME_EXTRA for w in folded if w not in NAME_CONNECTORS):
        return None
    if district_in_phrase(text):
        return None
    return " ".join(w.casefold() if w.casefold() in NAME_CONNECTORS else w[:1].upper() + w[1:].lower() for w in words)


def name_was_asked(previous):
    """El bot ya pidió el nombre en esta conversación (queda en la sesión aunque salga de la ventana de 4 turnos)."""
    state = (previous or {}).get("state") if isinstance(previous, dict) else None
    if isinstance(state, dict) and state.get("name_asked"):
        return True
    turns = recent_conversation_turns(previous, limit=8, raw=True) if isinstance(previous, dict) else []
    return any(t["direction"] == "assistant" and NAME_ASK_MARK in t["content"] for t in turns)


def late_name(previous, text, observation):
    """05/12: el nombre se toma en cualquier mensaje mientras el bot no lo conozca y ya lo haya pedido, aunque llegue
    después de otra pregunta (Guadalupe Carpio) o mientras el bot espera otro dato (Jhon Campos Grados). Solo si el
    mensaje es nada más que un nombre propio: ni montos, ni plazos, ni forma de pago, ni otros datos para la IA."""
    if customer_name(previous) or not name_was_asked(previous):
        return None
    slots = validated_slot_updates((observation or {}).get("slot_updates")) if isinstance(observation, dict) else {}
    if any(value not in (None, [], "") for value in slots.values()):
        return None
    if PAYMENT_IN_TEXT.search(text or "") or TIMELINE_IN_TEXT.search(text or ""):
        return None
    return bare_name(text)


def asked_for_name(previous):
    turns = recent_conversation_turns(previous, limit=8, raw=True) if isinstance(previous, dict) else []
    last = next((t["content"] for t in reversed(turns) if t["direction"] == "assistant"), "")
    return NAME_QUESTION in last


def pending_question(previous):
    state = (previous or {}).get("state") if isinstance(previous, dict) else None
    question = state.get("pending_question") if isinstance(state, dict) else None
    return question if isinstance(question, str) and question else None


def is_first_contact(previous):
    return not (isinstance(previous, dict) and any(
        turn["direction"] == "assistant" for turn in recent_conversation_turns(previous, limit=8, raw=True)))


def first_contact_reply(reply, name=None):
    """Primer mensaje al lead: se presenta como en WhatsApp, sin 'Nueva búsqueda iniciada'."""
    hello = f"¡Hola, {name}! 😊" if name else "¡Hola! 😊"
    if not reply:
        return reply
    if reply == INTRODUCTION:
        reply = "Te ayudo a encontrar tu departamento ideal 🏡 ¿En qué distrito o distritos lo buscas?"
    elif reply.startswith(("Hola", "¡Hola")):
        return reply
    reply = reply[len(NEW_SEARCH_PREFIX):] if reply.startswith(NEW_SEARCH_PREFIX) else reply
    return f"{hello} Soy {ASSISTANT_NAME}, de {COMMERCIAL_BRAND}. {reply}"


def _with_reply(result, reply, **state):
    """Same turn with another text (no photos) and extra session data (customer_name, pending_question)."""
    turn_state = {**(result.get("search_state") or {}), **state}
    return {**result, "plan": {"stored": reply, "text": reply, "photos": []}, "search_state": turn_state}


NOT_UNDERSTOOD = "Perdona, no te entendí bien 😅"


def noted_change(before, after):
    """'corregí tu presupuesto a US$ 250,000' when this turn changed a known criterion; 'anoté…' for a new one."""
    before, after = before or {}, after or {}
    labels = []
    if (after.get("budget_max"), after.get("currency")) != (before.get("budget_max"), before.get("currency")) and after.get("budget_max"):
        symbol = {"PEN": "S/", "USD": "US$"}.get(after.get("currency"), after.get("currency") or "")
        labels.append(("budget_max", f"tu presupuesto a {symbol} {float(after['budget_max']):,.0f}".replace("  ", " ")))
    if after.get("districts") and after.get("districts") != before.get("districts"):
        labels.append(("districts", "los distritos: " + ", ".join(after["districts"])))
    if after.get("bedrooms") and after.get("bedrooms") != before.get("bedrooms"):
        labels.append(("bedrooms", f"{after['bedrooms']} dormitorios"))
    if not labels:
        return None
    corrected = any(before.get(key) for key, _ in labels)
    return f"Perfecto, {'corregí' if corrected else 'anoté'} {' y '.join(text for _, text in labels)} 👍"


def repeated_question_reply(previous, reply, criteria=None):
    """Si el bot vuelve a hacer la misma pregunta, es que no entendió: lo dice en vez de repetirla como si nada.

    Salvo que el cliente haya corregido otro dato: "250 mil dólares" mientras se preguntaban los dormitorios
    (02/11) sí se entendió y se guardó; el bot lo confirma y repite su pregunta, sin decir "no te entendí".
    """
    if not reply or "Responde con el número" in reply or NOT_UNDERSTOOD in reply:
        return None
    second_time = NOT_UNDERSTOOD in last_bot_message(previous)
    asked = last_bot_question(previous)
    # Solo las preguntas para conocer al cliente (distrito, presupuesto, moneda, dormitorios, pago, plazo). Ni las de
    # seguimiento tras un dato ni "¿Prefieres ampliar los distritos...?": ahí el cliente suele preguntar otra cosa
    # ("¿tienes estacionamiento?", prueba del 03/11) y "no te entendí" no corresponde.
    qualifying = {q.split("?")[0].casefold() for q in re.findall(r"¿[^¿?]*\?", " ".join(QUALIFYING_REPLIES + (PAYMENT_QUESTION, TIMELINE_QUESTION)))}
    if not asked.startswith("¿") or asked.split("?")[0].casefold() not in qualifying:
        return None
    questions = re.findall(r"¿[^¿?]*\?", customer_visible_reply(reply))
    if not questions or questions[-1].strip().casefold() != asked.casefold():
        return None
    question = reply[reply.rindex(questions[-1]):]
    question = f"¿{question[1:2].upper()}{question[2:]}"
    change = noted_change(conversation_state(previous), criteria) if criteria is not None else None
    if change:
        return f"{change} {question}"
    if second_time:
        return (f"Disculpa, aún no logro entenderte 😅 {question} Si prefieres, escribe «asesor» y te atiende una "
                f"persona de {COMMERCIAL_BRAND}.")
    return f"{NOT_UNDERSTOOD} {question}"


ANY_DISTRICT_PATTERN = re.compile(
    r"cualquier (?:distrito|lugar|zona|sitio)|en cualquiera|donde (?:tengas|haya|hay)|d[oó]nde (?:tienes|tengas|hay)"
    r"|(?:el|los) lugar(?:es)? que tengas|(?:qu[eé]|cu[aá]les) (?:lugares|distritos|zonas) (?:tienes|tengas|hay)"
    r"|en qu[eé] (?:lugares|distritos|zonas) (?:tienes|tengas|hay)|en qu[eé] (?:lugares|distritos|zonas)\b.*\bopciones"
    r"|no importa (?:el|la) (?:distrito|zona|lugar)|me da igual (?:el|la) (?:distrito|zona)"
    r"|todos los distritos|en todo lima", re.IGNORECASE)
MAX_DISTRICTS_LISTED = 8


def is_any_district_request(text):
    return bool(ANY_DISTRICT_PATTERN.search(text or ""))


def any_district_turn(text, result, inventory_store):
    """'Con mi presupuesto, ¿en qué distritos tienes?', 'cualquier distrito': busca en todos y dice dónde hay opciones.

    Prueba del 03/11: el cliente lo pidió tres veces y el bot respondía "no te entendí, ¿en qué distrito...?".
    """
    # Viendo una unidad, "¿cerca a qué lugares está?" es una pregunta sobre su ubicación, no una búsqueda nueva.
    if not is_any_district_request(text) or not inventory_store or result.get("stage") in ("property_detail", "handoff"):
        return None
    criteria = with_sale_defaults(dict(result.get("criteria") or {}))
    if criteria.get("budget_max") in (None, "") or not criteria.get("currency"):
        reply = ("Claro, te digo en qué distritos tengo opciones 😊 Para eso necesito tu presupuesto máximo: "
                 "¿cuánto es? Puedes indicarlo en soles o en dólares.")
        return _with_reply(result, reply)
    try:
        found, _ = inventory_store.find_matches({**criteria, "districts": [], "any_district": True})
    except requests.RequestException:
        return None
    counts = {}
    for item in found or []:
        district = item["public"].get("district")
        if district:
            counts[district] = counts.get(district, 0) + 1
    budget = f"{'S/' if criteria['currency'] == 'PEN' else 'US$'} {float(criteria['budget_max']):,.0f}"
    rooms = f" y {criteria['bedrooms']:g} dormitorios" if isinstance(criteria.get("bedrooms"), (int, float)) else ""
    if not counts:
        reply = (f"Con {budget}{rooms} no tengo opciones verificadas en este momento en ningún distrito. "
                 "¿Prefieres revisar el presupuesto o los dormitorios, o que te contacte un asesor?")
    else:
        districts = sorted(counts, key=lambda d: (-counts[d], d))[:MAX_DISTRICTS_LISTED]
        listed = ", ".join(districts[:-1]) + f" y {districts[-1]}" if len(districts) > 1 else districts[0]
        question = "¿En cuál o cuáles te gustaría que te las muestre?" if len(districts) > 1 else "¿Te las muestro?"
        reply = f"Con {budget}{rooms} tengo opciones en {listed} 🏡 {question}"
    turn = _with_reply(result, reply)
    return {**turn, "stage": "qualification", "summary": "Cliente pide opciones en cualquier distrito; se le indican los distritos con oferta."}


AD_AREA = re.compile(r"(\d{2,3}(?:[.,]\d{1,2})?)\s*(?:m²|m2|mt2|metros)", re.IGNORECASE)
AD_BEDROOMS = re.compile(r"\b(\d)\s*(?:d\b|dorm|hab)", re.IGNORECASE)


def ad_unit_row(store, referral):
    """La unidad que muestra el anuncio de Meta por el que llegó el cliente, o None.

    01/12: dos clientes llegaron del anuncio "3D, 72.9 m², … Chorrillos" (Universo) y el bot les preguntó el nombre y
    el presupuesto, y que en qué zona de Chorrillos buscaban. El texto del anuncio trae distrito, dormitorios y
    metraje; si coinciden con una sola unidad activa, es esa.
    """
    if not store or not isinstance(referral, dict) or not referral.get("source_id"):
        return None
    # Primero la tabla anuncio→unidad (crm_ad_units), que no depende del texto del anuncio.
    try:
        reference = store.unit_for_ad(referral["source_id"])
        row = store.unit_row(reference) if isinstance(reference, str) and reference else None
    except (requests.RequestException, ValueError, AttributeError, TypeError):
        row = None
    if isinstance(row, dict) and row.get("public_reference") and row.get("lifecycle_state") in (None, "active_confirmed"):
        return row
    ad = " ".join(str(referral.get(key) or "") for key in ("headline", "body"))
    return unit_from_ad_text(store, ad)


AD_PRICE = re.compile(r"(?:S/|s/\.?|US\$|\$)\s*(\d{1,3}(?:[.,]\d{3})+|\d{4,7})(?![.,]?\d)")


def unit_from_ad_text(store, ad):
    """La unidad que describe el texto de un anuncio, por tres vías en orden (07/12: el anuncio "3D en Chorrillos a
    S/ 285,000" no traía metraje y el bot dejó de reconocer la campaña):
    1) distrito + dormitorios + metraje; 2) distrito + dormitorios + precio; 3) la unidad de una campaña activa que
    coincida en distrito (y en dormitorios, si el anuncio los dice)."""
    area, bedrooms, district = AD_AREA.search(ad or ""), AD_BEDROOMS.search(ad or ""), district_in_phrase(ad or "")
    if not district:
        return None
    beds = int(bedrooms.group(1)) if bedrooms else None
    try:
        if area and beds:
            row = store.ad_unit(district, beds, float(area.group(1).replace(",", ".")))
            if row:
                return row
        price = AD_PRICE.search(ad or "")
        if price and beds:
            row = store.ad_unit_by_price(district, beds, float(re.sub(r"[.,]", "", price.group(1))))
            if row:
                return row
        matches = []
        for reference in store.active_campaign_references():
            row = store.unit_row(reference)
            if row and row.get("lifecycle_state") == "active_confirmed" and canonical_district(row.get("district")) == \
                    canonical_district(district) and (beds is None or row.get("bedrooms") == beds):
                matches.append(row)
        return matches[0] if len(matches) == 1 else None
    except (requests.RequestException, ValueError, AttributeError, TypeError):
        logger.warning("Ad unit lookup failed")
        return None


def ad_unit_from_text(store, text):
    """La unidad del anuncio cuando WhatsApp no manda la etiqueta del anuncio, o None.

    02/12 (…9728): llegó solo el texto prellenado "Hola, vengo del anuncio del depa de 3 dormitorios en Chorrillos",
    sin referral, y el bot terminó diciendo que el costo lo confirma un asesor. Se buscan los anuncios recientes que
    sí llegaron con etiqueta, con ese distrito y esos dormitorios: si todos son de la misma unidad, es esa.
    """
    if not store or not arrives_from_ad(text):
        return None
    district, bedrooms = district_in_phrase(text), AD_BEDROOMS.search(text or "")
    if not (district and bedrooms):
        return None
    try:
        ads = {ad.get("source_id"): ad for ad in store.recent_ads()}.values()
    except (requests.RequestException, ValueError, AttributeError):
        logger.warning("Recent ads unavailable")
        return None
    rows = {}
    for ad in ads:
        body = " ".join(str(ad.get(key) or "") for key in ("headline", "body"))
        beds = AD_BEDROOMS.search(body)
        if district_in_phrase(body) == district and beds and beds.group(1) == bedrooms.group(1):
            row = ad_unit_row(store, ad)
            if row:  # 07/12: un anuncio que no se resuelve ya no bloquea a los demás
                rows[row["public_reference"]] = row
    if len(rows) == 1:
        return next(iter(rows.values()))
    # Sin anuncios recientes que lo resuelvan: el texto prellenado contra la unidad de la campaña activa.
    return None if rows else unit_from_ad_text(store, text)


def ad_arrival_text(previous, text, observation):
    """El mensaje de anuncio de este turno, o de un turno anterior si aún no se mostró ninguna unidad y el cliente
    no trae otra búsqueda ("Mayli", "Quisiera información del departamento", "Costo, antigüedad")."""
    if arrives_from_ad(text):
        return text
    if latest_presented_references(previous):
        return None
    slots = validated_slot_updates((observation or {}).get("slot_updates")) if isinstance(observation, dict) else {}
    if slots.get("districts") or slots.get("budget_max") or is_new_search_request(text):
        return None
    turns = recent_conversation_turns(previous, limit=8, raw=True) if isinstance(previous, dict) else []
    found = next((t["content"] for t in reversed(turns) if t["direction"] == "user" and arrives_from_ad(t["content"])), None)
    state = (previous or {}).get("state") if isinstance(previous, dict) else None
    return found or (state.get("ad_text") if isinstance(state, dict) else None)


def ad_turn(sender, previous, text, observation, store, row):
    """Quien llega de un anuncio recibe al toque la ficha y las fotos de esa unidad, sin preguntas previas."""
    reference = row["public_reference"]
    item = {"public": public_property_snapshot(row, []), "delivery": property_delivery(row)}
    # Solo lo que dice el anuncio: lo que la IA arrastre de otra búsqueda (presupuesto, pago, plazo) no se guarda (29/11).
    slots = {"operation": row.get("operation") or "compra", "property_type": row.get("property_type"),
             "districts": [row["district"]], "bedrooms": row.get("bedrooms"), "budget_max": None, "currency": None,
             "payment_method": None, "credit_status": None, "purchase_timeline": None}
    observation = {**(observation or {}), "intent": "new_search", "slot_updates": slots, "criteria_actions": [],
                   "criteria_change": True, "handoff": False}
    turn_state, _ = search_state_for_turn(previous, observation, text)
    criteria = {key: slots[key] for key in ("operation", "property_type", "districts", "bedrooms") if slots.get(key)}
    if turn_state.get("active_search_id"):
        searches = dict(turn_state["searches"])
        searches[turn_state["active_search_id"]] = {**searches[turn_state["active_search_id"]], "criteria": criteria}
        turn_state = {**turn_state, "searches": searches}
    ficha = full_unit_reply(item)
    try:
        plan = photo_turn(store, sender, previous, text, ficha, "property_detail", {"index": 1, "reference": reference, "count": 1})
    except requests.RequestException:
        plan = {"stored": ficha, "text": ficha, "photos": []}
    name = customer_name(previous) or (name_from_text(text, asked=True) if recent_name_question(previous) else None)
    if is_first_contact(previous):
        hello = (f"¡Hola{', ' + name if name else ''}! 😊 Soy {ASSISTANT_NAME}, de {COMMERCIAL_BRAND}. Gracias por "
                 "escribirnos por el anuncio 🙌 Te comparto la ficha del departamento:\n\n")
    else:
        hello = (f"Mucho gusto, {name} 😊 " if name and not customer_name(previous) else "") + \
                "Te comparto la ficha del departamento del anuncio:\n\n"
    turn_state = {**(turn_state or {}), "ad_text": ""}
    if name:
        turn_state["customer_name"] = name
    plan = {**plan, "text": hello + plan["text"], "stored": hello + plan["stored"]}
    notice = next((line for line in unit_ad_lines(reference) if re.search(r"amoblado virtual", line, re.IGNORECASE)), None)
    if notice and plan.get("photos"):
        photos = [dict(photo) for photo in plan["photos"]]
        photos[0]["caption"] = f"{notice}\n{photos[0].get('caption') or ''}".strip()
        plan["photos"] = photos
    if reference not in plan["stored"]:
        plan["stored"] += photo_reference_marker(reference)
    return {"observation": observation, "search_state": turn_state, "criteria": criteria, "stage": "property_detail",
            "summary": f"Cliente llega del anuncio de la unidad {reference}; se envía la ficha.", "plan": plan,
            "inventory_matches": None, "inventory_cutoff": None}


# ---------------------------------------------------------------- guion de campaña (03/12, Universo Chorrillos)
# El lead de una campaña activa (crm_ad_campaigns) sigue un guion pedido por ARENZ: nombre -> ficha y fotos, precisando
# que no tiene estacionamiento -> ¿se adapta a lo que necesitas? -> ¿para cuándo? -> ¿crédito o contado? -> visita.
# Las preguntas sobre la unidad se responden en cualquier paso y luego se retoma la pregunta pendiente.
# Con la campaña apagada (active = false) el lead vuelve al flujo normal de anuncios.
CAMPAIGN_NAME_QUESTION = "Antes de enviarte la información, ¿me podrías indicar tu nombre?"
CAMPAIGN_FIT_QUESTION = "¿Las características del departamento se adaptan a lo que necesitas?"
CAMPAIGN_TIMELINE_QUESTION = "¿Para cuándo necesitas el departamento?"
CAMPAIGN_PAYMENT_QUESTION = "¿La compra la harías con crédito hipotecario o al contado?"
CAMPAIGN_STEP_QUESTIONS = {"fit": CAMPAIGN_FIT_QUESTION, "timeline": CAMPAIGN_TIMELINE_QUESTION, "payment": CAMPAIGN_PAYMENT_QUESTION}
CAMPAIGN_PARKING_NOTE = "🚗 Te comento que el departamento no tiene estacionamiento."
CAMPAIGN_FIT_YES = re.compile(r"\b(?:s[ií]|claro|me (?:gusta|interesa|sirve|encanta|parece bien)|se adapta|perfecto|excelente|"
                              r"genial|bien|me acomoda|justo|exacto|correcto|de acuerdo|dale|ok)\b", re.IGNORECASE)
CAMPAIGN_FIT_NO = re.compile(r"^(?:no\b|nop\b|nel\b)|no (?:se adapta|me (?:sirve|interesa|gusta|convence|acomoda))|"
                             r"necesito (?:cochera|estacionamiento|m[aá]s|otro)|muy (?:peque|chico|caro)|busco otr", re.IGNORECASE)
CAMPAIGN_CREDIT = re.compile(r"cr[eé]dit|hipotec|banco|financ|pr[eé]stamo|mi\s*vivienda|\bbono\b|\bafp\b", re.IGNORECASE)
CAMPAIGN_CASH = re.compile(r"contado|efectivo|\bcash\b|ahorros?\b|recursos propios|dinero propio|al toque", re.IGNORECASE)
CAMPAIGN_UNDECIDED = re.compile(r"evalu|no s[eé]\b|todav[ií]a|a[uú]n no|por definir|depende|viendo", re.IGNORECASE)


def campaign_state(previous):
    state = (previous or {}).get("state") if isinstance(previous, dict) else None
    campaign = state.get("campaign") if isinstance(state, dict) else None
    return campaign if isinstance(campaign, dict) and campaign.get("ref") and campaign.get("step") != "done" else None


def campaign_is_active(store, reference):
    try:
        return bool(store and reference and store.campaign_active(reference))
    except (requests.RequestException, ValueError, AttributeError):
        logger.warning("Campaign state unavailable")
        return False


def campaign_payment(text, observation):
    slots = (observation or {}).get("slot_updates") if isinstance(observation, dict) else None
    from_ai = slots.get("payment_method") if isinstance(slots, dict) else None
    credit, cash = CAMPAIGN_CREDIT.search(text or ""), CAMPAIGN_CASH.search(text or "")
    if credit and cash:
        return "mixto"
    if credit:
        return "credito"
    if cash:
        return "contado"
    if from_ai in ("contado", "credito", "mixto"):
        return from_ai
    return "por_definir"


def campaign_result(previous, text, observation, reference, step, reply, stage, summary, updates=None, plan=None, **state):
    """El turno de campaña: búsqueda con los datos del anuncio y lo respondido, y el paso del guion en la sesión."""
    neutral = {**(observation or {}), "intent": "confirmation", "slot_updates": {}, "criteria_actions": [],
               "criteria_change": False, "handoff": False}
    turn_state, criteria = search_state_for_turn(previous, neutral, text)
    criteria = {**criteria, **(updates or {})}
    if turn_state.get("active_search_id"):
        searches = dict(turn_state["searches"])
        searches[turn_state["active_search_id"]] = {**searches[turn_state["active_search_id"]], "criteria": criteria}
        turn_state = {**turn_state, "searches": searches}
    turn_state = {**turn_state, **state, "campaign": {"ref": reference, "step": step}, "ad_text": ""}
    if plan is None:
        stored = reply + (photo_reference_marker(reference) if stage in ("property_detail", "handoff") else "")
        plan = {"stored": stored, "text": reply, "photos": []}
    return {"observation": observation, "search_state": turn_state, "criteria": criteria, "stage": stage,
            "summary": summary, "plan": plan, "inventory_matches": None, "inventory_cutoff": None}


def campaign_search(previous, text, observation, row):
    """La búsqueda nueva con los datos de la unidad del anuncio: (sesión con esa búsqueda activa, observación)."""
    criteria = {"operation": row.get("operation") or "compra", "property_type": row.get("property_type") or "departamento",
                "districts": [row["district"]] if row.get("district") else [], "bedrooms": row.get("bedrooms")}
    observation = {**(observation or {}), "intent": "new_search", "slot_updates": {**criteria}, "criteria_actions": [],
                   "criteria_change": True, "handoff": False}
    turn_state, _ = search_state_for_turn(previous, observation, text)
    if turn_state.get("active_search_id"):
        searches = dict(turn_state["searches"])
        searches[turn_state["active_search_id"]] = {**searches[turn_state["active_search_id"]],
                                                    "criteria": {k: v for k, v in criteria.items() if v}}
        turn_state = {**turn_state, "searches": searches}
    return {**(previous or {}), "state": turn_state}, observation


def campaign_start(sender, previous, text, observation, store, row):
    """Primer mensaje del lead de campaña: saludo y nombre (o la ficha si ya se conoce el nombre)."""
    reference = row["public_reference"]
    previous_now, observation = campaign_search(previous, text, observation, row)
    name = customer_name(previous)
    if name:
        return campaign_ficha(sender, previous_now, text, observation, store, reference, name)
    reply = (f"¡Hola! 😊 Soy {ASSISTANT_NAME}, de {COMMERCIAL_BRAND}. Gracias por escribirnos por el anuncio del "
             f"departamento en {row['district']} 🙌 {CAMPAIGN_NAME_QUESTION}")
    return campaign_result(previous_now, text, observation, reference, "name", reply, "qualification",
                           f"Lead de la campaña {reference}: se pide el nombre.")


def campaign_ficha(sender, previous, text, observation, store, reference, name=None):
    """Ficha, aviso de estacionamiento y fotos; la última foto pregunta si el departamento se adapta."""
    item = store.unit_item(reference)
    if not item:
        reply = (f"Gracias{', ' + name if name else ''} 😊 Un asesor de {COMMERCIAL_BRAND} te enviará la información del "
                 f"departamento. {CAMPAIGN_TIMELINE_QUESTION}")
        return campaign_result(previous, text, observation, reference, "timeline", reply, "qualification",
                               f"Lead de la campaña {reference}: unidad no disponible en el inventario.")
    ficha = FICHA_CLOSING.sub("", full_unit_reply(item)).rstrip()
    parking = (item["public"].get("parking_spaces") in (0, None) or "sin estacionamiento" in
               (item["public"].get("public_description") or "").casefold())
    intro = f"Mucho gusto, {name} 😊 Te comparto la información del departamento:" if name else \
        "Gracias 😊 Te comparto la información del departamento:"
    text_out = f"{intro}\n\n{ficha}" + (f"\n\n{CAMPAIGN_PARKING_NOTE}" if parking else "")
    try:
        _, pending = pending_photos(store, sender, reference)
    except requests.RequestException:
        pending = []
    batch = pending[:MAX_REQUESTED_PHOTOS]
    notice = next((line for line in unit_ad_lines(reference) if re.search(r"amoblado virtual", line, re.IGNORECASE)), None)
    if batch:
        photos = [{"reference": reference, "url": url} for url in batch]
        photos[-1]["caption"] = (f"{notice}\n" if notice else "") + CAMPAIGN_FIT_QUESTION
        plan = {"text": text_out, "photos": photos,
                "stored": f"{text_out}\n\n{CAMPAIGN_FIT_QUESTION}" + photo_reference_marker(reference)}
    else:
        plan = {"text": f"{text_out}\n\n{CAMPAIGN_FIT_QUESTION}", "photos": [],
                "stored": f"{text_out}\n\n{CAMPAIGN_FIT_QUESTION}" + photo_reference_marker(reference)}
    extra = {"customer_name": name} if name else {}
    return campaign_result(previous, text, observation, reference, "fit", plan["text"], "property_detail",
                           f"Lead de la campaña {reference}: ficha enviada; se pregunta si se adapta.", plan=plan, **extra)


CAMPAIGN_QUESTION_START = re.compile(r"^\s*[¿¡]?\s*(?:y\s+)?(?:qu[eé]|c[oó]mo|cu[aá]nto|cu[aá]nta|cu[aá]l|d[oó]nde|cu[aá]ndo|"
                                     r"tiene|hay|acepta|viene|incluye|es\b|est[aá]|se puede|puedo|me (?:puedes|podr))",
                                     re.IGNORECASE)


# 06/12 (Sara): "Si claro cuales son los requisitos" — la pregunta va después del "sí" y sin signo de interrogación.
CAMPAIGN_QUESTION_INSIDE = re.compile(r"\b(?:cu[aá]l(?:es)?\s+(?:son|es)|qu[eé]\s+(?:necesito|requisitos|documentos|hay|incluye)|"
                                      r"c[oó]mo\s+(?:puedo|hago|es|ser[ií]a)|requisitos)\b", re.IGNORECASE)
# 04/12 (Daria): "Quiero con cochera" en una unidad sin estacionamiento se tomó como "sí, se adapta".
CAMPAIGN_PARKING_WANTED = re.compile(r"\b(?:quiero|necesito|busco|deseo|tiene que|debe|con|me gustar[ií]a)\b[^?]{0,25}"
                                     r"\b(?:cocher\w*|estacionamiento\w*|parking|garaje)", re.IGNORECASE)


# 10/12 (Willy …8186, …7306, …5562): "Precio", "Precio y referencia de la ubicación" no tienen forma de pregunta y se
# tomaban como respuesta a la pregunta del guion. Un pedido de datos de la unidad siempre se responde.
DATA_REQUEST = re.compile(r"\bprecio|\bcost(?:o|ar[ií]a|aba)\b|\bvalor\b|cu[aá]nto\s+(?:cuesta|vale|sale|es)\b|"
                          r"ubicaci[oó]n|direcci[oó]n|\bd[oó]nde\s+(?:queda|est[aá])|referencia de|"
                          r"\bmetraje|\bmetros\b|\b[aá]rea\b|\bmedidas\b|dimensiones|cu[aá]nto\s*(?:x|por)\s*cu[aá]nto|"
                          r"antig[üu]edad|\bmantenimiento\b|\bpiso\b", re.IGNORECASE)


def campaign_answer(item, previous, text, observation):
    """Respuesta a una pregunta sobre la unidad en medio del guion, o None si el mensaje no pregunta nada.

    Solo cuenta lo que tiene forma de pregunta: "Con crédito hipotecario" responde el guion, no pregunta por el Bono."""
    # "Hola en que piso esta": el saludo no impide ver la pregunta (07/12, …2967).
    sin_saludo = re.sub(r"^\s*(?:hola|buenas|buenos días|buenas tardes|buenas noches|buen día)[\s,!.]*", "", text or "",
                        flags=re.IGNORECASE)
    if not ("?" in sin_saludo or CAMPAIGN_QUESTION_START.search(sin_saludo) or CAMPAIGN_QUESTION_INSIDE.search(sin_saludo)
            or re.match(r"^\s*en\s+qu[eé]\b", sin_saludo, re.IGNORECASE) or FIN_NO_BONO.search(sin_saludo)
            or FIN_INITIAL.search(sin_saludo) or re.match(r"^\s*(?:pero|y)\s+es\b", sin_saludo, re.IGNORECASE)
            or re.search(r"\bquiero saber\b|\bsaber si\b", sin_saludo, re.IGNORECASE)
            or DATA_REQUEST.search(sin_saludo)):
        return None
    facts = unit_facts_asked(item, text) if item else None
    if facts:
        return facts
    natural = ai_reply_text(observation, previous)
    return natural or f"Ese detalle te lo confirma un asesor de {COMMERCIAL_BRAND}."


CAMPAIGN_RENT = re.compile(r"alquil|\balquiler|arriend|\brent(?:a|ar)\b|para vivir alquilad", re.IGNORECASE)
CAMPAIGN_RENT_REPLY = ("Te cuento que este departamento es solo para venta 😊 Por ahora en {brand} trabajamos únicamente "
                       "departamentos en venta, no tenemos alquileres. Si más adelante te interesa comprar, escríbeme por "
                       "aquí y con gusto te ayudo 🏡")


CAMPAIGN_DONT_UNDERSTAND = re.compile(r"\bno\s+(?:entiendo|entend[ií]|comprendo|te entiendo)\b|\bc[oó]mo as[ií]\b", re.IGNORECASE)
CAMPAIGN_STEP_EXPLAINED = {
    "fit": "Te explico 😊 Quiero saber si el departamento te sirve: por su tamaño, sus 3 dormitorios, la zona y el precio. "
           "¿Se adapta a lo que buscas?",
    "timeline": "Te explico 😊 Quiero saber en qué momento te gustaría mudarte o comprar: por ejemplo, lo antes posible, en "
                "unos meses o el próximo año. ¿Para cuándo lo necesitas?",
    "payment": "Te explico 😊 Quiero saber cómo pagarías el departamento: con un préstamo del banco (crédito hipotecario) o "
               "con tu propio dinero (al contado). ¿Cuál sería tu caso?",
}
CAMPAIGN_LATER = re.compile(r"\blo\s+(?:reviso|veo|pienso|consulto|analizo|evalu[oó])\b|\bte\s+(?:escribo|aviso|confirmo)\b|"
                            r"\bluego\s+te\b|\bm[aá]s\s+tarde\b|\blo\s+voy\s+a\s+pensar\b|\bd[eé]jame\s+(?:ver|pensar)",
                            re.IGNORECASE)


def campaign_lead(observation, previous, default):
    """Reacción breve a lo que dijo el cliente antes de la siguiente pregunta: la frase de la IA si es válida (sin cifras
    ni promesas), si no la del guion. Así el lead conversa con alguien que lo escucha, no con un formulario."""
    phrase = bridge_phrase(observation, previous) if conversacion_ia_activa() else None
    return phrase or default


def campaign_turn(sender, previous, text, observation, store, campaign):
    """Un paso del guion de campaña; None si el cliente se sale del guion (otra búsqueda), y sigue el flujo normal."""
    reference, step = campaign["ref"], campaign.get("step")
    name = customer_name(previous)
    if is_new_search_request(text):
        return None
    # 04/12 (…3548): "¿Habrá en alquiler?" recibió "lo confirma un asesor" y luego una calificación como compra
    # ("hasta S/ 1,400"). El inventario es solo de venta: se dice claro y se cierra sin seguir calificando.
    slots = (observation or {}).get("slot_updates") if isinstance(observation, dict) else None
    if CAMPAIGN_RENT.search(text or "") or (isinstance(slots, dict) and slots.get("operation") == "alquiler"):
        return campaign_result(previous, text, observation, reference, "done", CAMPAIGN_RENT_REPLY.format(brand=COMMERCIAL_BRAND),
                               "awaiting_customer", f"Lead de la campaña {reference}: busca alquiler; solo hay venta.")
    state = (previous or {}).get("state") if isinstance(previous, dict) else {}
    if step == "name":
        said = bare_name(text) or name_from_text(text, asked=True)
        said = said if said and len((text or "").split()) <= 5 else None
        if not said and not (state or {}).get("name_reasked"):
            # Primero pregunta otra cosa ("¿Qué parte de Chorrillos?"): se responde y se pide el nombre una sola vez más.
            try:
                item = store.unit_item(reference)
            except (requests.RequestException, ValueError, AttributeError):
                item = None
            answer = campaign_answer(item, previous, text, observation)
            if answer:
                reply = f"{answer} Antes de enviarte toda la información, ¿me dices tu nombre? 😊"
                return campaign_result(previous, text, observation, reference, "name", reply, "qualification",
                                       f"Lead de la campaña {reference}: pregunta antes de dar su nombre.", name_reasked=True)
        return campaign_ficha(sender, previous, text, observation, store, reference, said or name)
    said = late_name(previous, text, observation)
    if said and step in CAMPAIGN_STEP_QUESTIONS:
        # 04/12 (Guadalupe Carpio): el nombre llegó cuando el guion esperaba "¿se adapta?" y se tomó como un sí.
        reply = f"Mucho gusto, {said} 😊 {CAMPAIGN_STEP_QUESTIONS[step]}"
        return campaign_result(previous, text, observation, reference, step, reply, (previous or {}).get("stage") or "property_detail",
                               f"Lead de la campaña {reference}: se identifica como {said}.", customer_name=said)
    try:
        item = store.unit_item(reference)
    except (requests.RequestException, ValueError, AttributeError):
        item = None
    reply_class = customer_reply(observation) or {}
    answer = campaign_answer(item, previous, text, observation)
    question = CAMPAIGN_STEP_QUESTIONS.get(step)
    no_parking = bool(item) and (item["public"].get("parking_spaces") in (0, None)
                                 or "sin estacionamiento" in (item["public"].get("public_description") or "").casefold())
    if no_parking and CAMPAIGN_PARKING_WANTED.search(text or "") and "?" not in (text or ""):
        reply = ("Te cuento que este departamento no tiene estacionamiento 🚗 Si la cochera es indispensable para ti, te "
                 "ayudo a buscar otras opciones con estacionamiento. ¿En qué distrito y con qué presupuesto lo buscas?")
        return campaign_result(previous, text, observation, reference, "done", reply, "qualification",
                               f"Lead de la campaña {reference}: necesita cochera y la unidad no tiene; se ofrece otra búsqueda.",
                               {"parking_required": True})
    if CAMPAIGN_DONT_UNDERSTAND.search(text or "") and step in CAMPAIGN_STEP_EXPLAINED:
        # "No entiendo" (Luis): se explica la pregunta con palabras simples, sin tomarlo como respuesta.
        return campaign_result(previous, text, observation, reference, step, CAMPAIGN_STEP_EXPLAINED[step], "property_detail",
                               f"Lead de la campaña {reference}: no entendió la pregunta; se explica.")
    if step == "fit" and CAMPAIGN_LATER.search(text or "") and not answer:
        # 09/12 (Juan, …0245): "Lo reviso y te escribo" recibió "¿Para cuándo necesitas el departamento?".
        reply = (f"¡Claro{', ' + name if name else ''}! 😊 Tómate tu tiempo. Si tienes cualquier duda sobre el departamento, "
                 "escríbeme por aquí.")
        return campaign_result(previous, text, observation, reference, "after", reply, "property_detail",
                               f"Lead de la campaña {reference}: lo va a revisar.")
    if answer and step == "fit" and CAMPAIGN_FIT_YES.search(text or "") and not CAMPAIGN_FIT_NO.search(text or "") \
            and not FIN_NO_BONO.search(text or ""):  # "Si no tengo esos requisitos" es condicional, no un sí
        # "Sí claro, ¿cuáles son los requisitos?": se responde la pregunta y se avanza, porque dijo que sí.
        return campaign_result(previous, text, observation, reference, "timeline", f"{answer} {CAMPAIGN_TIMELINE_QUESTION}",
                               "property_detail", f"Lead de la campaña {reference}: el departamento se adapta; consulta respondida.")
    if answer and question:
        return campaign_result(previous, text, observation, reference, step, f"{answer} {question}", "property_detail",
                               f"Lead de la campaña {reference}: consulta sobre la unidad; se retoma el guion.")
    if step == "fit":
        if reply_class.get("tipo") == "rechaza" or CAMPAIGN_FIT_NO.search(text or ""):
            reply = ("Entiendo 😊 ¿Qué es lo que necesitas que no tiene este departamento? Así te ayudo a buscar otra "
                     "opción que se adapte mejor.")
            return campaign_result(previous, text, observation, reference, "done", reply, "qualification",
                                   f"Lead de la campaña {reference}: el departamento no se adapta; se ofrece otra búsqueda.")
        reply = f"{campaign_lead(observation, previous, f'¡Qué bueno' + (', ' + name if name else '') + '! 😊')} {CAMPAIGN_TIMELINE_QUESTION}"
        return campaign_result(previous, text, observation, reference, "timeline", reply, "property_detail",
                               f"Lead de la campaña {reference}: el departamento se adapta.")
    if step == "timeline":
        slots = (observation or {}).get("slot_updates") if isinstance(observation, dict) else None
        when = (slots or {}).get("purchase_timeline") if isinstance(slots, dict) else None
        if not (isinstance(when, str) and when.strip()) and not TIMELINE_IN_TEXT.search(text or "") and (
                CAMPAIGN_CREDIT.search(text or "") or CAMPAIGN_CASH.search(text or "")):
            # 09/12 (Luis): "Pero es la contado" se guardó como plazo. Si habla del pago, se anota el pago y se pregunta el plazo.
            payment = campaign_payment(text, observation)
            return campaign_result(previous, text, observation, reference, "timeline", f"Perfecto, lo anoto 👍 {CAMPAIGN_TIMELINE_QUESTION}",
                                   "property_detail", f"Lead de la campaña {reference}: pago {payment}.", {"payment_method": payment})
        if not (isinstance(when, str) and when.strip()) and not TIMELINE_IN_TEXT.search(text or "") \
                and CAMPAIGN_FIT_YES.search(text or "") and len((text or "").split()) <= 5:
            # "Sí, me interesa" no dice para cuándo: se vuelve a preguntar con ejemplos, sin guardarlo como plazo.
            reply = ("Genial 😊 ¿Para cuándo necesitas el departamento? Por ejemplo: lo antes posible, en unos meses o el "
                     "próximo año.")
            return campaign_result(previous, text, observation, reference, "timeline", reply, "property_detail",
                                   f"Lead de la campaña {reference}: sin plazo todavía.")
        when = when if isinstance(when, str) and when.strip() else (text or "").strip()[:80]
        reply = f"{campaign_lead(observation, previous, 'Perfecto 👍')} {CAMPAIGN_PAYMENT_QUESTION}"
        return campaign_result(previous, text, observation, reference, "payment", reply, "property_detail",
                               f"Lead de la campaña {reference}: lo necesita para {when}.", {"purchase_timeline": when})
    if step == "payment":
        payment = campaign_payment(text, observation)
        if payment == "por_definir" and TIMELINE_IN_TEXT.search(text or "") and not CAMPAIGN_UNDECIDED.search(text or ""):
            # 04/12 (Daria): "O afines de diciembre" precisaba el plazo, no el pago: se anota y se repite la pregunta.
            state_criteria = (conversation_state(previous) or {})
            when = "; ".join(v for v in (state_criteria.get("purchase_timeline"), (text or "").strip()[:80]) if v)
            return campaign_result(previous, text, observation, reference, "payment",
                                   f"Perfecto, lo anoto 👍 {CAMPAIGN_PAYMENT_QUESTION}", "property_detail",
                                   f"Lead de la campaña {reference}: precisa el plazo ({(text or '')[:60]}).",
                                   {"purchase_timeline": when})
        updates = {"payment_method": payment}
        if payment in ("credito", "mixto"):
            updates["credit_status"] = "por_evaluar"
        thanks = campaign_lead(observation, previous, f"Gracias{', ' + name if name else ''} 😊")
        reply = (f"{thanks} Con esto un asesor de {COMMERCIAL_BRAND} puede ayudarte mejor. "
                 f"¿Quieres que {VISIT_OFFER} para que conozcas el departamento?")
        return campaign_result(previous, text, observation, reference, "after", reply, "property_detail",
                               f"Lead de la campaña {reference}: pago {payment}; se ofrece la visita.", updates)
    if step == "after":
        # Guion completo: el "sí/no" a la visita lo registra el flujo de siempre. Con la visita ya registrada, el bot
        # no vuelve a calificar (03/12: "Sí, el sábado" recibió la pregunta del presupuesto).
        stage = (previous or {}).get("stage")
        handoff = None if answer or stage == "handoff" else detected_handoff(previous, observation, text, None)
        if handoff and handoff.get("request_type") == "visit":
            # El mismo registro de visita del flujo normal (commit_consistent_turn lo recalcula), con el texto del guion.
            reply = (f"¡Excelente{', ' + name if name else ''}! 🙌 Registré tu solicitud de visita al departamento. Un asesor "
                     f"de {COMMERCIAL_BRAND} te escribirá para coordinar el día y la hora.")
            return campaign_result(previous, text, observation, reference, "after", reply, "handoff",
                                   f"Solicitud de visita registrada para la referencia {reference}.")
        if answer:
            follow = ("¿Quieres saber algo más del departamento? 😊" if stage == "handoff" else
                      f"¿Quieres que {VISIT_OFFER} para que conozcas el departamento?")
            return campaign_result(previous, text, observation, reference, "after", f"{answer} {follow}",
                                   stage or "property_detail", f"Lead de la campaña {reference}: consulta tras el guion.")
        if stage == "handoff":
            reply = (f"¡Perfecto! Se lo paso al asesor de {COMMERCIAL_BRAND} que coordinará contigo el día y la hora de la "
                     "visita 🙌")
            return campaign_result(previous, text, observation, reference, "after", reply, "handoff",
                                   f"Lead de la campaña {reference}: mensaje para coordinar la visita: {(text or '')[:80]}")
    return None


def unit_data_turn(sender, previous, text, observation, fallback, store):
    """Un dato de la unidad que el cliente ya vio (precio, ubicación, metraje…) se da siempre, en cualquier etapa.

    10/12 (Willy, …8186): tras decir "No" a la visita, "Solo necesito saber el precio xq estoy viendo varias opciones"
    recibió "los precios exactos los confirma un asesor" y luego la pregunta del presupuesto.
    """
    shown = latest_presented_references(previous)
    if not store or len(shown) != 1 or not DATA_REQUEST.search(text or "") or arrives_from_ad(text):
        return None
    if NEGOTIATION_PATTERN.search(text or "") or ((customer_reply(observation) or {}).get("pedido") == "negociar_precio"):
        return None  # "¿Me lo dejas a ese precio?" es una contraoferta: la atiende el flujo de negociación
    try:
        item = store.unit_item(shown[0])
    except (requests.RequestException, ValueError, AttributeError):
        return None
    facts = unit_facts_asked(item, text) if item else None
    if not facts:
        return None
    neutral = {**(observation or {}), "intent": "confirmation", "slot_updates": {}, "criteria_actions": [],
               "criteria_change": False, "handoff": False}
    result = _plan_turn(sender, previous, text, neutral, fallback, store)
    reply = f"{facts} {unit_follow_up(item, previous)}"
    stage = (previous or {}).get("stage")
    result = _with_reply(result, reply)
    result["plan"]["stored"] = reply + photo_reference_marker(shown[0])
    return {**result, "stage": stage if stage in ("property_detail", "handoff") else "property_detail",
            "summary": f"Dato de la unidad {shown[0]} desde el inventario."}


def recent_name_question(previous):
    """El bot pidió el nombre en uno de sus dos últimos mensajes (el cliente pudo contestar otra cosa primero)."""
    turns = recent_conversation_turns(previous, limit=8, raw=True) if isinstance(previous, dict) else []
    asked = [t["content"] for t in turns if t["direction"] == "assistant"][-2:]
    return any(NAME_QUESTION in message for message in asked)


def last_question(previous):
    found = re.search(r"¿[^¿]*\?[^¿?]*$", customer_visible_reply(last_assistant_message(previous) or ""))
    return found.group(0).strip() if found else None


def plan_turn(sender, previous, text, observation, fallback, inventory_store, referral=None):
    """Decide the turn, then apply the ARENZ conversation style.

    First contact: greet as Cecilia and ask the client's name before the search questions.
    Name answer: thank by name and ask the pending question. Agents writing for a client
    get the collaboration terms once. A client arriving from an ad gets that unit's ficha.
    """
    if asks_not_to_be_contacted(text):
        # 10/12: el guion de campaña y la ficha del anuncio no se adelantan a "no me contacten" (do_not_contact).
        return _plan_turn(sender, previous, text, observation, fallback, inventory_store)
    campaign = campaign_state(previous)
    if campaign and inventory_store and campaign_is_active(inventory_store, campaign["ref"]):
        result = campaign_turn(sender, previous, text, observation, inventory_store, campaign)
        if result:
            return result
    asked = unit_data_turn(sender, previous, text, observation, fallback, inventory_store)
    if asked:
        return asked
    ad_row = ad_unit_row(inventory_store, referral)
    if not ad_row and inventory_store:
        ad_text = ad_arrival_text(previous, text, observation)
        ad_row = ad_unit_from_text(inventory_store, ad_text) if ad_text else None
    if ad_row and campaign_is_active(inventory_store, ad_row["public_reference"]):
        return campaign_start(sender, previous, text, observation, inventory_store, ad_row)
    if ad_row:
        return ad_turn(sender, previous, text, observation, inventory_store, ad_row)
    known_name = customer_name(previous)
    asked = not known_name and asked_for_name(previous)
    # 01/12: "Jhon campos grados" llegó un mensaje después de la pregunta por el nombre y el bot respondió "no te
    # entendí". Solo si el mensaje no dice nada más (la IA no le encontró intención ni datos).
    late = None if asked else late_name(previous, text, observation)
    if late:
        # Se guarda el nombre y se repite, con naturalidad, la pregunta que quedó pendiente (presupuesto, pago, plazo...).
        last = last_question(previous)
        question = ((pending_question(previous) or DISTRICT_QUESTION) if not last or NAME_ASK_MARK in last
                    else last)
        neutral = {**(observation or {}), "intent": "confirmation", "slot_updates": {}, "criteria_actions": [],
                   "criteria_change": False, "handoff": False}
        result = _plan_turn(sender, previous, text, neutral, fallback, inventory_store)
        result = _with_reply(result, f"Mucho gusto, {late} 😊 {question}", customer_name=late)
        return {**result, "stage": (previous or {}).get("stage") or result["stage"], "summary": f"Cliente se identifica como {late}."}
    if asked:
        name = bare_name(text) or name_from_text(text, asked=True)
        if name and len((text or "").split()) <= 5:
            neutral = {**(observation or {}), "intent": "confirmation", "slot_updates": {}, "criteria_actions": [],
                       "criteria_change": False, "handoff": False}
            result = rules_turn(sender, previous, text, neutral, fallback, inventory_store)
            question = pending_question(previous) or DISTRICT_QUESTION
            stage = (previous or {}).get("stage") or result["stage"]
            result = _with_reply(result, f"Mucho gusto, {name} 😊 {question}", customer_name=name)
            return {**result, "stage": stage, "summary": f"Cliente se identifica como {name}."}
    result = _plan_turn(sender, previous, text, observation, fallback, inventory_store)
    result = any_district_turn(text, result, inventory_store) or result
    if arrives_from_ad(text):
        result = {**result, "search_state": {**(result.get("search_state") or {}), "ad_text": text}}
    name = known_name or name_from_text(text, asked=asked or is_first_contact(previous))
    if name and not known_name:
        result = {**result, "search_state": {**(result.get("search_state") or {}), "customer_name": name}}
        if asked:
            # "Te saluda Rildo, busco 3 dormitorios en Surco...": se saluda por el nombre y se sigue con la búsqueda.
            plan = dict(result["plan"])
            for key in ("text", "stored"):
                if plan.get(key) and not plan[key].startswith("Mucho gusto"):
                    plan[key] = f"Mucho gusto, {name} 😊 {plan[key]}"
            result = {**result, "plan": plan}
    state = (previous or {}).get("state") if isinstance(previous, dict) else {}
    if asked and not name and not (state or {}).get("name_reasked") and not result["plan"].get("photos"):
        # Contestó con otra cosa (una pregunta, un dato): se responde y se pide el nombre una sola vez más.
        reply = result["plan"].get("text") or ""
        plain = reply[len(NEW_SEARCH_PREFIX):] if reply.startswith(NEW_SEARCH_PREFIX) else reply
        if plain in QUALIFYING_REPLIES:
            result = _with_reply(result, "Antes de seguir, ¿me dices tu nombre? 😊", pending_question=plain, name_reasked=True)
        elif reply and "?" not in reply:
            result = _with_reply(result, f"{reply} Antes de seguir, ¿me dices tu nombre? 😊", name_reasked=True)
    if is_broker_message(text) and not broker_terms_told(previous):
        generic = (INTRODUCTION, fallback, FREE_QUERY_REPLY, NEW_SEARCH_PREFIX + DISTRICT_QUESTION) + QUALIFYING_REPLIES
        plan = dict(result["plan"])
        for key in ("text", "stored"):
            plan[key] = broker_reply(None if plan.get(key) in generic else plan.get(key), fallback)
        result = {**result, "plan": plan, "summary": f"{BROKER_SUMMARY} {result.get('summary') or ''}".strip()}
    elif is_first_contact(previous):
        reply = result["plan"].get("text")
        waiting = reply[len(NEW_SEARCH_PREFIX):] if reply and reply.startswith(NEW_SEARCH_PREFIX) else reply
        generic = waiting in (INTRODUCTION, fallback, FREE_QUERY_REPLY) + QUALIFYING_REPLIES and not result["plan"].get("photos")
        if generic and not name:
            question = DISTRICT_QUESTION if waiting in (INTRODUCTION, fallback, FREE_QUERY_REPLY) else waiting
            greeting = (f"¡Hola! 😊 Soy {ASSISTANT_NAME}, de {COMMERCIAL_BRAND}. Con gusto te ayudo a encontrar tu "
                        f"departamento 🏡 {NAME_QUESTION}")
            result = _with_reply(result, greeting, pending_question=question)
        else:
            plan = dict(result["plan"])
            for key in ("text", "stored"):
                plan[key] = first_contact_reply(plan.get(key), name)
            result = {**result, "plan": plan}
    elif not result["plan"].get("photos"):
        clarified = repeated_question_reply(previous, result["plan"].get("text"), result.get("criteria"))
        if clarified:
            result = _with_reply(result, clarified)
        else:
            warmer = with_bridge_phrase(result["plan"].get("text"), observation, previous)
            if warmer:
                result = _with_reply(result, warmer)
    return with_unit_reference(previous, result)


BRIDGE_FORBIDDEN = re.compile(
    r"\d|\?|¿|\b(?:tengo|tenemos|hay|encontr\w*|disponib\w*|opci[oó]n(?:es)?|unidad(?:es)?|precio\w*|asesor\w*|visita\w*"
    r"|cita|agend\w*|reserv\w*|te\s+(?:env[ií]o|muestro|mando)|ofrezco|garantiz\w*|seguro\s+que)\b", re.IGNORECASE)
BRIDGE_TIMELINE_LEAD = "Perfecto, gracias. "


def bridge_phrase(observation, previous):
    """La frase cálida de la IA, solo si es breve, no pregunta nada y no trae cifras ni promesas; si no, None."""
    phrase = observation.get("frase_puente") if isinstance(observation, dict) else None
    if not isinstance(phrase, str):
        return None
    phrase = " ".join(phrase.split()).strip()
    if not 3 <= len(phrase) <= 110 or BRIDGE_FORBIDDEN.search(phrase) or AI_TEXT_FORBIDDEN.search(phrase) \
            or LEGAL_CLAIM.search(phrase):
        return None
    last = customer_visible_reply(last_bot_message(previous)).casefold()
    if last and phrase.casefold() in last:
        return None
    return phrase if phrase[-1] in ".!…" or not phrase[-1].isalnum() else phrase + "."


def with_bridge_phrase(reply, observation, previous):
    """Antepone la frase cálida a una pregunta fija del flujo (distrito, presupuesto, moneda, dormitorios, pago, plazo)."""
    if not reply or not conversacion_ia_activa():
        return None
    phrase = bridge_phrase(observation, previous)
    if not phrase:
        return None
    if reply.startswith(BRIDGE_TIMELINE_LEAD) and TIMELINE_QUESTION in reply:
        return f"{phrase} {reply[len(BRIDGE_TIMELINE_LEAD):]}"
    plain = reply[len(NEW_SEARCH_PREFIX):] if reply.startswith(NEW_SEARCH_PREFIX) else reply
    if plain in QUALIFYING_REPLIES or (PAYMENT_QUESTION in reply and reply.startswith("Tengo opciones")) \
            or (TIMELINE_QUESTION[1:] in reply and reply.startswith("Tengo opciones")):
        return f"{phrase} {reply}"
    return None


def with_unit_reference(previous, result):
    """Las respuestas sobre la unidad que el cliente ve llevan su referencia guardada.

    Solo se recuerdan los 4 últimos turnos: tras dos preguntas (cochera, precio) la ficha salía de la memoria, el bot
    olvidaba la unidad y a "¿cuál es su ubicación?" volvía a listar opciones (prueba del 03/11).
    """
    stored = result["plan"].get("stored") or ""
    if result.get("stage") not in ("property_detail", "handoff") or PRESENTED_REFERENCE_PATTERN.search(stored):
        return result
    shown = latest_presented_references(previous)
    if len(shown) != 1 or (previous or {}).get("stage") not in ("property_detail", "handoff"):
        return result
    plan = {**result["plan"], "stored": stored + photo_reference_marker(shown[0])}
    return {**result, "plan": plan}


def _plan_turn(sender, previous, text, observation, fallback, inventory_store):
    """Decide one turn (reply, criteria, stage and photos) from the AI observation.

    Reads inventory and may ask OpenAI for the ficha or a unit answer; persistence and
    WhatsApp delivery stay in the webhook. With CONVERSACION_IA=on the client's answer to
    the bot's last question is acted on first (conversational_turn).
    """
    observation = without_unsaid_fields(observation, text, previous)
    if conversacion_ia_activa() and not arrives_from_ad(text):
        observation = without_invented_budget(observation, text, previous)
        result, text = conversational_turn(sender, previous, text, observation, inventory_store)
        if result:
            return result
    return rules_turn(sender, previous, text, observation, fallback, inventory_store)


def rules_turn(sender, previous, text, observation, fallback, inventory_store):
    """The deterministic flow (the whole behavior while CONVERSACION_IA is off)."""
    # One effective observation governs reply, search selection, and persistence.
    # This prevents an explicit operation from updating the prior search only in
    # the response layer while persistence still sees the unnormalized input.
    effective_observation = with_explicit_operation(observation, text)
    if is_more_request(text) and isinstance(effective_observation, dict) and effective_observation.get("intent") == "new_search":
        # "Muéstrame otro departamento" continues the same search; the model reads it as a new one.
        effective_observation = {**effective_observation, "intent": "property_search", "criteria_actions": []}
    if selected_option(previous, text) or is_selected_parking_question(previous, text):
        effective_observation = {**(effective_observation or {}), "intent": "confirmation",
                                 "slot_updates": {}, "criteria_actions": [], "criteria_change": False, "handoff": False}
    turn_state, turn_prior_criteria = search_state_for_turn(previous, effective_observation, text)
    reply, criteria, stage, summary = progressive_reply(previous, effective_observation, fallback, text, turn_prior_criteria)
    inventory_matches, inventory_cutoff = turn_matches(inventory_store, criteria, previous)
    if inventory_matches is not None:
        reply, criteria, stage, summary = progressive_reply(previous, effective_observation, fallback, text, turn_prior_criteria, inventory_matches)
    plan = {"stored": reply, "text": reply, "photos": []}
    if inventory_store:
        try:
            plan = photo_turn(inventory_store, sender, previous, text, reply, stage)
        except requests.RequestException:
            plan = {"stored": reply, "text": reply, "photos": []}
    # handoff_text: the text the reply was decided with (conversational_turn may have rewritten it to "Sí"); the
    # handoff registry and the advisor notice use it, so they match the promise made to the client.
    return {"observation": effective_observation, "search_state": turn_state, "criteria": criteria, "stage": stage,
            "summary": summary, "plan": plan, "inventory_matches": inventory_matches, "inventory_cutoff": inventory_cutoff,
            "handoff_text": text}


def valid_meta_signature(raw_body, signature):
    if not APP_SECRET or not signature or not signature.startswith("sha256="): return False
    expected = "sha256=" + hmac.new(APP_SECRET.encode(), raw_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature)


@app.route("/webhook", methods=["GET"])
def verify_webhook():
    if not VERIFY_TOKEN: return "Webhook not configured", 503
    if request.args.get("hub.mode") == "subscribe" and request.args.get("hub.challenge") and hmac.compare_digest(request.args.get("hub.verify_token") or "", VERIFY_TOKEN): return request.args["hub.challenge"], 200
    return "Verification failed", 403


# Costo 0 para los avisos: un asesor que escribe al bot abre su ventana de 24 h y las Notas CRM
# de ese día le llegan como texto libre (gratis). Un saludo corto suyo no es un cliente nuevo.
ADVISOR_CHECKIN_PATTERN = re.compile(r"^(hola|holi|buen dia|buenos dias|buenas|buenas tardes|buenas noches|ok|listo|activar|activo)$")
ADVISOR_CHECKIN_REPLY = ("✅ Listo. Durante las próximas 24 h te llegarán aquí las Notas CRM de los clientes que pidan "
                         "asesor. Escribe «hola» cada mañana para mantenerlo activo.")


def is_advisor_checkin(sender, text):
    """True for a short greeting from an ADVISOR_PHONE number (abre su ventana; no se atiende como cliente)."""
    if sender not in advisor_notify.advisor_phones():
        return False
    plain = unicodedata.normalize("NFKD", text.lower()).encode("ascii", "ignore").decode()
    return bool(ADVISOR_CHECKIN_PATTERN.match(" ".join(re.sub(r"[^a-z ]", " ", plain).split())))


AD_REFERRAL_FIELDS = ("source_id", "source_type", "source_url", "headline", "body", "ctwa_clid")


def ad_referral_row(sender, message):
    """La etiqueta que WhatsApp adjunta cuando el cliente llega desde un anuncio de Meta (clic a WhatsApp).

    Devuelve la fila para crm_ad_referrals, o None si el mensaje no vino de un anuncio.
    """
    referral = message.get("referral") if isinstance(message, dict) else None
    if not isinstance(referral, dict) or not referral.get("source_id"):
        return None
    row = {"phone": sender}
    for field in AD_REFERRAL_FIELDS:
        value = referral.get(field)
        row[field] = str(value)[:500] if value not in (None, "") else None
    return row


def record_ad_referral(memory, sender, message):
    """Guarda de qué anuncio vino el cliente, para el CRM CREENZIA. Nunca afecta la respuesta al cliente."""
    row = ad_referral_row(sender, message)
    if not row or not memory:
        return False
    try:
        response = requests.post(f"{memory.url}/rest/v1/crm_ad_referrals", headers={**memory.headers, "Prefer": "return=minimal"},
                                 json=row, timeout=5)
        response.raise_for_status()
        logger.info("Ad referral recorded: source_type=%s", row.get("source_type"))
        return True
    except Exception as error:  # cualquier falla aquí no puede dejar al lead sin respuesta
        logger.warning("Ad referral not recorded: category=%s", type(error).__name__)
        return False


def whatsapp_profile_rows(data, now=None):
    """Nombre de perfil de WhatsApp (push name) que Meta envía con cada mensaje: value.contacts[].profile.name."""
    if not isinstance(data, dict) or data.get("object") != "whatsapp_business_account":
        return []
    seen = (now or datetime.now(timezone.utc)).isoformat()
    names = {}
    for entry in data.get("entry") or []:
        for change in (entry.get("changes") or []) if isinstance(entry, dict) else []:
            value = change.get("value") if isinstance(change, dict) else None
            if not isinstance(value, dict):
                continue
            senders = {m.get("from") for m in value.get("messages") or [] if isinstance(m, dict) and m.get("from")}
            for contact in value.get("contacts") or []:
                if not isinstance(contact, dict):
                    continue
                name = (contact.get("profile") or {}).get("name") if isinstance(contact.get("profile"), dict) else None
                phone = contact.get("wa_id") or (next(iter(senders)) if len(senders) == 1 else None)
                if isinstance(name, str) and name.strip() and isinstance(phone, str) and phone:
                    names[phone] = " ".join(name.split())
    return [{"phone": phone, "profile_name": name, "last_seen_at": seen} for phone, name in names.items()]


def record_whatsapp_profiles(memory, data):
    """Guarda el nombre de perfil para el CRM CREENZIA (completa la ficha si no tiene nombre). Nunca afecta la respuesta."""
    rows = whatsapp_profile_rows(data)
    if not rows or not memory:
        return False
    try:
        response = requests.post(f"{memory.url}/rest/v1/crm_whatsapp_profiles?on_conflict=phone", timeout=5,
                                 headers={**memory.headers, "Prefer": "resolution=merge-duplicates,return=minimal"}, json=rows)
        response.raise_for_status()
        return True
    except Exception as error:  # cualquier falla aquí no puede dejar al lead sin respuesta
        logger.warning("WhatsApp profile name not recorded: category=%s", type(error).__name__)
        return False


CRM_ORIGIN = os.getenv("CRM_ORIGIN", "https://creenzia-crm.onrender.com").rstrip("/")
CRM_MAX_TEXT = 4096
WHATSAPP_OUTSIDE_WINDOW_CODES = {131047, 131026, 470}


def crm_bot_paused(memory, phone):
    """True si en el CRM CREENZIA una persona tomó la conversación («Pausar bot»). Ante un error, el bot atiende."""
    try:
        response = requests.get(f"{memory.url}/rest/v1/crm_leads", headers=memory.headers, timeout=5,
                                params={"select": "bot_paused", "phone": f"eq.{phone}"})
        response.raise_for_status()
        rows = response.json()
        return bool(rows and rows[0].get("bot_paused"))
    except (requests.RequestException, ValueError) as error:
        logger.warning("CRM pause state unavailable: category=%s", type(error).__name__)
        return False


def save_paused_inbound(memory, phone, message_id, text):
    """Con el bot en pausa, el mensaje del cliente se guarda para que el equipo lo vea en el CRM; no se responde."""
    response = requests.post(f"{memory.url}/rest/v1/conversation_messages?on_conflict=message_key",
                             headers={**memory.headers, "Prefer": "resolution=ignore-duplicates,return=minimal"}, timeout=10,
                             json=[{"phone": phone, "message_key": f"paused:{message_id}", "direction": "inbound",
                                    "content": text, "extraction": None}])
    response.raise_for_status()


def crm_user_from_token(memory, token):
    """Usuario activo del CRM dueño del token de sesión de Supabase, o None."""
    if not token:
        return None
    response = requests.get(f"{memory.url}/auth/v1/user", timeout=10,
                            headers={"apikey": memory.headers.get("apikey", ""), "Authorization": f"Bearer {token}"})
    if response.status_code != 200:
        return None
    auth_id = (response.json() or {}).get("id")
    if not auth_id:
        return None
    response = requests.get(f"{memory.url}/rest/v1/crm_users", headers=memory.headers, timeout=10,
                            params={"select": "id,full_name", "auth_user_id": f"eq.{auth_id}", "active": "eq.true"})
    response.raise_for_status()
    rows = response.json()
    return rows[0] if rows else None


def graph_error_code(error):
    try:
        return int(error.response.json().get("error", {}).get("code"))
    except (AttributeError, ValueError, TypeError):
        return None


@app.after_request
def crm_cors(response):
    if request.path.startswith("/crm/") and request.headers.get("Origin", "").rstrip("/") == CRM_ORIGIN:
        response.headers["Access-Control-Allow-Origin"] = CRM_ORIGIN
        response.headers["Access-Control-Allow-Headers"] = "Authorization, Content-Type"
        response.headers["Access-Control-Allow-Methods"] = "POST, OPTIONS"
        response.headers["Access-Control-Expose-Headers"] = "X-Fotos"
        response.headers["Vary"] = "Origin"
    return response


@app.route("/crm/enviar", methods=["POST", "OPTIONS"])
def crm_send_message():
    """Una persona del equipo responde al cliente desde el CRM CREENZIA. El bot queda en pausa con ese cliente."""
    if request.method == "OPTIONS":
        return "", 204
    memory = get_conversation_memory_store()
    if not memory:
        return jsonify({"status": "no_memory"}), 503
    body = request.get_json(silent=True) or {}
    text, lead_id = str(body.get("text") or "").strip(), str(body.get("lead_id") or "").strip()
    if not text or not lead_id:
        return jsonify({"status": "invalid", "error": "Falta el mensaje o el cliente."}), 400
    if len(text) > CRM_MAX_TEXT:
        return jsonify({"status": "invalid", "error": "El mensaje es demasiado largo."}), 400
    token = request.headers.get("Authorization", "").removeprefix("Bearer ").strip()
    try:
        user = crm_user_from_token(memory, token)
        if not user:
            return jsonify({"status": "forbidden", "error": "Tu sesión venció. Vuelve a ingresar al CRM."}), 403
        response = requests.get(f"{memory.url}/rest/v1/crm_leads", headers=memory.headers, timeout=10,
                                params={"select": "id,phone", "id": f"eq.{lead_id}"})
        response.raise_for_status()
        rows = response.json()
    except (requests.RequestException, ValueError):
        return jsonify({"status": "error", "error": "No se pudo verificar el acceso. Intenta de nuevo."}), 502
    if not rows:
        return jsonify({"status": "not_found", "error": "No se encontró el cliente."}), 404
    phone = rows[0]["phone"]
    status, error_code, reply = "sent", None, ({"status": "sent"}, 200)
    try:
        send_whatsapp_message(phone, text)
    except requests.RequestException as error:
        code = graph_error_code(error)
        status, error_code = "failed", str(code or type(error).__name__)
        if code in WHATSAPP_OUTSIDE_WINDOW_CODES:
            reply = ({"status": "outside_window", "error": "Pasaron más de 24 horas desde el último mensaje del cliente: "
                      "WhatsApp no permite escribirle texto libre. Llámalo o escríbele desde tu WhatsApp."}, 409)
        else:
            reply = ({"status": "failed", "error": "WhatsApp no aceptó el mensaje. Intenta de nuevo."}, 502)
    except RuntimeError:
        status, error_code = "failed", "not_configured"
        reply = ({"status": "failed", "error": "El envío por WhatsApp no está configurado."}, 503)
    try:
        writes = [("crm_outbound_messages", {"lead_id": lead_id, "author_id": user["id"], "body": text,
                                             "status": status, "error_code": error_code})]
        if status == "sent":
            writes.append(("conversation_messages", {"phone": phone, "message_key": f"crm:{uuid.uuid4()}",
                                                     "direction": "outbound", "content": text, "extraction": None}))
        for table, row in writes:
            requests.post(f"{memory.url}/rest/v1/{table}", headers={**memory.headers, "Prefer": "return=minimal"},
                          json=row, timeout=10).raise_for_status()
        if status == "sent":
            requests.patch(f"{memory.url}/rest/v1/crm_leads", headers={**memory.headers, "Prefer": "return=minimal"},
                           params={"id": f"eq.{lead_id}", "bot_paused": "is.false"},
                           json={"bot_paused": True, "bot_paused_by": user["id"]}, timeout=10).raise_for_status()
    except requests.RequestException as error:
        logger.warning("CRM message record failed: category=%s", type(error).__name__)
    logger.info("CRM human message: status=%s", status)
    return jsonify(reply[0]), reply[1]


# Inventario C2 como programa del escritorio (crm/inventario.html, mismo origen que el CRM CREENZIA): solo para los
# usuarios activos del CRM. Las columnas son las de la vista inventory_catalog, que ya excluye datos de contacto.
INVENTARIO_COLUMNS = ("ref,inmobiliaria,proyecto,unidad,piso,vista,distrito,direccion,moneda,precio,precio_usd,precio_pen,"
                      "dormitorios,banos,area_total,area_techada,area_libre,estacionamiento,condicion,entrega,"
                      "entrega_label,antiguedad,observaciones,trello_url,flagged_state,confirmado,fuente")
INVENTARIO_PAGE = 1000


def add_separate_parking(memory, rows):
    """En las unidades de Tale sin cochera confirmada, dice que se vende aparte y desde cuánto. Si falla, queda igual."""
    pending = [row for row in rows if row.get("fuente") == "power_bi_tale" and row.get("estacionamiento") == "Por confirmar"]
    if not pending:
        return
    try:
        response = requests.get(f"{memory.url}/rest/v1/inventory_parking_summary", headers=memory.headers, timeout=10,
                                params={"select": "proyecto,moneda,desde"})
        response.raise_for_status()
        prices = {row["proyecto"]: separate_parking_price(row, "") for row in response.json()}
    except (requests.RequestException, ValueError, KeyError):
        logger.warning("Parking summary unavailable")
        return
    for row in pending:
        if prices.get(row.get("proyecto")):
            row["estacionamiento"] = f"Aparte, desde {prices[row['proyecto']]}"


def crm_request_user(memory):
    token = request.headers.get("Authorization", "").removeprefix("Bearer ").strip()
    return crm_user_from_token(memory, token)


@app.route("/crm/inventario", methods=["POST", "OPTIONS"])
def crm_inventory():
    """Todas las unidades del Inventario C2 (vista inventory_catalog), para filtrarlas en la página."""
    if request.method == "OPTIONS":
        return "", 204
    memory = get_conversation_memory_store()
    if not memory:
        return jsonify({"status": "no_memory"}), 503
    try:
        if not crm_request_user(memory):
            return jsonify({"status": "forbidden", "error": "Tu sesión venció. Vuelve a ingresar."}), 403
        rows, offset = [], 0
        while True:
            response = requests.get(f"{memory.url}/rest/v1/inventory_catalog", headers=memory.headers, timeout=30,
                                    params={"select": INVENTARIO_COLUMNS, "order": "ref", "limit": INVENTARIO_PAGE,
                                            "offset": offset})
            response.raise_for_status()
            page = response.json()
            rows += page
            if len(page) < INVENTARIO_PAGE:
                break
            offset += INVENTARIO_PAGE
        add_separate_parking(memory, rows)
    except (requests.RequestException, ValueError):
        logger.warning("CRM inventory unavailable")
        return jsonify({"status": "error", "error": "No se pudo leer el inventario. Intenta de nuevo."}), 502
    return jsonify({"status": "ok", "rows": rows})


@app.route("/crm/ficha", methods=["POST", "OPTIONS"])
def crm_unit_ficha():
    """La ficha comercial de una unidad para copiar: características y ubicación, sin referencia ni pregunta final."""
    if request.method == "OPTIONS":
        return "", 204
    memory, store = get_conversation_memory_store(), get_inventory_store()
    if not memory or not store:
        return jsonify({"status": "no_memory"}), 503
    reference = str((request.get_json(silent=True) or {}).get("ref") or "").strip()
    if not re.fullmatch(r"C2-[A-F0-9]{12}", reference):
        return jsonify({"status": "invalid", "error": "Referencia no válida."}), 400
    try:
        if not crm_request_user(memory):
            return jsonify({"status": "forbidden", "error": "Tu sesión venció. Vuelve a ingresar."}), 403
        response = requests.get(f"{store.url}/rest/v1/inventory_properties", headers=store.headers, timeout=10,
                                params={"select": InventoryStore.property_fields, "public_reference": f"eq.{reference}"})
        response.raise_for_status()
        rows = response.json()
    except (requests.RequestException, ValueError):
        return jsonify({"status": "error", "error": "No se pudo leer la unidad. Intenta de nuevo."}), 502
    if not rows:
        return jsonify({"status": "not_found", "error": "No se encontró la unidad."}), 404
    row = rows[0]
    item = {"public": public_property_snapshot(row, []), "delivery": property_delivery(row)}
    return jsonify({"status": "ok", "text": full_unit_reply(item, for_advisor=True), "lifecycle_state": row.get("lifecycle_state"),
                    "photos": len(ficha_photo_urls(store, row))})


FICHA_MAX_PHOTOS = 30


def ficha_photo_urls(store, row):
    """Las mismas fotos que el bot puede enviar de esta unidad (aprobadas para clientes, en su orden)."""
    try:
        media = store._approved_media([row["property_id"]]).get(row["property_id"], [])
    except (requests.RequestException, ValueError):
        logger.warning("CRM ficha photos unavailable")
        return []
    return [m["media_url"] for m in media if m.get("media_type") == "photo" and m.get("media_url")][:FICHA_MAX_PHOTOS]


@app.route("/crm/ficha/fotos", methods=["POST", "OPTIONS"])
def crm_unit_photos_zip():
    """Las fotos de la ficha comercial en un .zip, para que el asesor las descargue de una vez."""
    if request.method == "OPTIONS":
        return "", 204
    memory, store = get_conversation_memory_store(), get_inventory_store()
    if not memory or not store:
        return jsonify({"status": "no_memory"}), 503
    reference = str((request.get_json(silent=True) or {}).get("ref") or "").strip()
    if not re.fullmatch(r"C2-[A-F0-9]{12}", reference):
        return jsonify({"status": "invalid", "error": "Referencia no válida."}), 400
    if not crm_request_user(memory):
        return jsonify({"status": "forbidden", "error": "Tu sesión venció. Vuelve a ingresar."}), 403
    try:
        row = store.unit_row(reference)
    except (requests.RequestException, ValueError):
        return jsonify({"status": "error", "error": "No se pudo leer la unidad. Intenta de nuevo."}), 502
    if not row:
        return jsonify({"status": "not_found", "error": "No se encontró la unidad."}), 404
    return ficha_photos_zip(store, row, reference)


def ficha_photos_zip(store, row, reference):
    urls = ficha_photo_urls(store, row)
    if not urls:
        return jsonify({"status": "empty", "error": "Esta unidad no tiene imágenes aprobadas."}), 404
    buffer, saved = io.BytesIO(), 0
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_STORED) as archive:
        for index, url in enumerate(urls, start=1):
            try:
                response = requests.get(url, timeout=20)
                response.raise_for_status()
            except requests.RequestException:
                logger.warning("CRM ficha photo download failed")
                continue
            extension = os.path.splitext(url.split("?", 1)[0])[1].lower()
            if extension not in {".jpg", ".jpeg", ".png", ".webp"}:
                extension = ".jpg"
            archive.writestr(f"{reference}_{index:02d}{extension}", response.content)
            saved += 1
    if not saved:
        return jsonify({"status": "error", "error": "No se pudieron descargar las imágenes. Intenta de nuevo."}), 502
    reply = app.response_class(buffer.getvalue(), mimetype="application/zip")
    reply.headers["Content-Disposition"] = f'attachment; filename="{reference}-imagenes.zip"'
    reply.headers["X-Fotos"] = str(saved)
    return reply


@app.route("/fotos/<reference>.zip", methods=["GET"])
def unit_photos_zip_link(reference):
    """Enlace directo al .zip de fotos de una unidad, para la versión web del Inventario C2 (claude.ai no deja que esa
    página descargue imágenes por su cuenta). Solo entrega las fotos aprobadas para clientes, que ya son públicas."""
    store = get_inventory_store()
    if not store:
        return jsonify({"status": "no_store"}), 503
    if not re.fullmatch(r"C2-[A-F0-9]{12}", reference):
        return jsonify({"status": "invalid", "error": "Referencia no válida."}), 400
    try:
        row = store.unit_row(reference)
    except (requests.RequestException, ValueError):
        return jsonify({"status": "error", "error": "No se pudo leer la unidad. Intenta de nuevo."}), 502
    if not row:
        return jsonify({"status": "not_found", "error": "No se encontró la unidad."}), 404
    return ficha_photos_zip(store, row, reference)


CONSENT_TEXT_VERSION = "aviso-v1"
CONSENT_YES, CONSENT_NO = "consent_comercial_si", "consent_comercial_no"
CONSENT_PROMPT = (f"Soy un asistente virtual con inteligencia artificial de {COMMERCIAL_BRAND}. Usamos tus datos solo para "
                  f"atender esta consulta; más detalles en {PRIVACY_URL}\n\n"
                  "¿Te gustaría además recibir por aquí nuevas opciones de departamentos que calcen con tu búsqueda? "
                  "Puedes cambiar de opinión cuando quieras.")
CONSENT_REPLIES = {CONSENT_YES: (True, "¡Gracias! ✅ Te enviaremos nuevas opciones que calcen con tu búsqueda. "
                                       "Si en algún momento ya no quieres que te escribamos, envíanos «no me contacten»."),
                   CONSENT_NO: (False, "Entendido ✅ Solo te escribiremos sobre esta consulta.")}


def consent_prompt_payload(to):
    return {"messaging_product": "whatsapp", "recipient_type": "individual", "to": to, "type": "interactive",
            "interactive": {"type": "button", "body": {"text": CONSENT_PROMPT},
                            "action": {"buttons": [{"type": "reply", "reply": {"id": CONSENT_YES, "title": "Sí, autorizo"}},
                                                   {"type": "reply", "reply": {"id": CONSENT_NO, "title": "Solo esta consulta"}}]}}}


def privacy_notice_pending(memory, phone):
    """True si a este número aún no se le envió el aviso de privacidad con la pregunta de autorización."""
    try:
        response = requests.get(f"{memory.url}/rest/v1/crm_privacy_notices", headers=memory.headers, timeout=5,
                                params={"select": "phone", "phone": f"eq.{phone}"})
        response.raise_for_status()
        return not response.json()
    except (requests.RequestException, ValueError) as error:
        logger.warning("Privacy notice state unavailable: category=%s", type(error).__name__)
        return False


def send_privacy_notice(memory, phone):
    """Aviso de privacidad y botones de autorización comercial, una sola vez por número. Nunca afecta la atención."""
    if not memory or not privacy_notice_pending(memory, phone):
        return False
    try:
        post_graph_message(consent_prompt_payload(phone))
        requests.post(f"{memory.url}/rest/v1/crm_privacy_notices", timeout=10,
                      headers={**memory.headers, "Prefer": "resolution=ignore-duplicates,return=minimal"},
                      json={"phone": phone, "text_version": CONSENT_TEXT_VERSION}).raise_for_status()
        logger.info("Privacy notice sent")
        return True
    except (requests.RequestException, RuntimeError) as error:
        logger.warning("Privacy notice not sent: category=%s", type(error).__name__)
        return False


def iter_consent_replies(data):
    """Respuestas del cliente a los botones de autorización (mensajes interactive/button_reply)."""
    if not isinstance(data, dict) or data.get("object") != "whatsapp_business_account": return []
    found = []
    for entry in data.get("entry", []):
        for change in entry.get("changes", []):
            for message in change.get("value", {}).get("messages", []):
                reply = (message.get("interactive") or {}).get("button_reply") or {}
                if message.get("type") == "interactive" and message.get("from") and reply.get("id") in CONSENT_REPLIES:
                    found.append(message)
    return found


def handle_consent_reply(memory, message):
    """Registra la autorización en el CRM (con fecha, texto del botón y versión del aviso) y confirma al cliente."""
    sender, reply = message["from"], message["interactive"]["button_reply"]
    granted, answer = CONSENT_REPLIES[reply["id"]]
    claim_token = None
    if memory:
        outcome, claim_token = memory.claim_work(message.get("id"))
        if outcome not in ("claimed", "reclaimed"):
            return False
        try:
            memory.rpc("crm_record_consent_by_phone", {"p_phone": sender, "p_purpose": "comercial", "p_granted": granted,
                                                       "p_evidence": reply.get("title") or reply["id"],
                                                       "p_text_version": CONSENT_TEXT_VERSION})
        except requests.RequestException as error:
            logger.warning("Consent not recorded: category=%s", type(error).__name__)
    try:
        send_whatsapp_message(sender, answer)
    except (requests.RequestException, RuntimeError) as error:
        logger.warning("Consent acknowledgement failed: category=%s", type(error).__name__)
    if memory:
        memory.finish_work(message.get("id"), claim_token)
    logger.info("Consent reply handled: granted=%s", granted)
    return True


# Mensajes que el bot no puede leer. Antes se ignoraban: ni respuesta, ni contacto, ni anuncio (prueba real del 30/11).
UNREADABLE_KINDS = {"audio": "un audio", "image": "una imagen", "video": "un video", "sticker": "un sticker",
                    "document": "un documento", "location": "una ubicación", "contacts": "un contacto"}
UNREADABLE_REPLY = "Por ahora solo puedo leer mensajes de texto 🙏 ¿Me lo escribes, por favor?"


# ---------------------------------------------------------------- AGENTE_PROPIETARIOS (agente/propietarios.py)
def owner_credentials(channel):
    """(token, phone_number_id) del número por el que escribió el propietario."""
    if channel == "propietarios":
        row = embedded_signup.owner_connection()
        return (row["access_token"], row["phone_number_id"]) if row else ("", "")
    return embedded_signup.active_credentials(WHATSAPP_TOKEN, PHONE_NUMBER_ID)


def send_owner_message(channel, to, message):
    token, number = owner_credentials(channel)
    if not token or not number:
        raise RuntimeError("Owner WhatsApp credentials are not configured")
    response = requests.post(f"https://graph.facebook.com/{GRAPH_API_VERSION}/{number}/messages", timeout=20,
                             headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
                             json={"messaging_product": "whatsapp", "recipient_type": "individual", "to": to, "type": "text",
                                   "text": {"body": message, "preview_url": False}})
    response.raise_for_status()
    return response


@app.route("/crm/propietarios/chat", methods=["POST", "OPTIONS"])
def crm_owner_chat():
    """El chat de «Propietarios»: sin «tipo», qué se puede enviar; con tipo «primer» o «texto», una persona escribe al dueño."""
    from agente import chat_propietarios as chats, propietarios
    if request.method == "OPTIONS":
        return "", 204
    memory, body = get_conversation_memory_store(), request.get_json(silent=True) or {}
    if not memory:
        return jsonify({"error": "El servicio no está configurado."}), 503
    owner_id = str(body.get("owner_id") or "")
    if not re.fullmatch(r"[0-9a-fA-F-]{36}", owner_id):
        return jsonify({"error": "Falta el propietario."}), 400
    try:
        user = crm_request_user(memory)
        if not user:
            return jsonify({"error": "Tu sesión venció. Vuelve a ingresar al CRM."}), 403
        store = propietarios.Almacen(memory)
        owner = store.por_id(owner_id)
        if not owner:
            return jsonify({"error": "No se encontró el propietario."}), 404
        connection = embedded_signup.owner_connection()

        def publish(payload):
            response = requests.post(f"https://graph.facebook.com/{GRAPH_API_VERSION}/{connection['phone_number_id']}/messages", timeout=20,
                                     headers={"Authorization": f"Bearer {connection['access_token']}", "Content-Type": "application/json"}, json=payload)
            response.raise_for_status()
            return response

        chat = chats.Chat(store, connection, lambda: embedded_signup.owner_template_status(chats.nombre_de_plantilla(), chats.IDIOMA),
                          publish, propietarios.modo())
        if not body.get("tipo"):
            return jsonify(chat.ver(owner, user["full_name"])), 200
        reply, status = chat.enviar(owner, user, str(body["tipo"]), str(body.get("texto") or ""), str(body.get("clave") or ""))
    except (requests.RequestException, ValueError) as error:
        logger.warning("Owner chat unavailable: category=%s", type(error).__name__)
        return jsonify({"error": "No se pudo completar. Actualiza la ficha y revisa el chat antes de repetirlo."}), 502
    logger.info("Owner chat: tipo=%s status=%s", body.get("tipo"), status)
    return jsonify(reply), status


def owner_store():
    from agente import propietarios
    memory = get_conversation_memory_store()
    return propietarios.Almacen(memory) if memory else None


def handle_owner_event(event, store):
    """Guarda el mensaje del propietario y, si toca, lanza la respuesta en un hilo aparte."""
    from agente import agenda, propietarios

    def transcribe(message):
        if not audios.activos():
            return None
        return audios.texto_del_audio(message, owner_credentials(event["canal"])[0], GRAPH_API_VERSION, OPENAI_API_KEY)[0]

    key = propietarios.registrar(event, store, transcribe)
    if not key:
        return False
    attention = propietarios.Atencion(store, propietarios.modelos_del_entorno(), agenda.Agenda(store.memoria),
                                      lambda to, text: send_owner_message(event["canal"], to, text))
    propietarios.lanzar(attention, event["telefono"], key)
    return True


def is_listing_photo(message):
    """La foto de un aviso que manda un asesor al número del agente (agente/captacion.py)."""
    from agente import propietarios
    return (message.get("type") == "image" and propietarios.modo() != "off"
            and message.get("from") in advisor_notify.advisor_phones())


def handle_listing_photo(memory, message):
    """Lee la foto, abre la ficha del propietario y contesta con el enlace del primer mensaje. Corre en un hilo."""
    from agente import captacion, propietarios
    sender, caption = message["from"], media_caption(message)
    try:
        store = propietarios.Almacen(memory)
        content, mime = captacion.descargar((message.get("image") or {}).get("id"), owner_credentials("compradores")[0])
        rows = requests.get(f"{memory.url}/rest/v1/crm_users", headers=memory.headers, timeout=10,
                            params={"select": "full_name", "active": "is.true", "role": "eq.admin", "limit": "1"}).json()
        name = (str(rows[0].get("full_name") or "").split() or [ASSISTANT_NAME])[0] if rows else ASSISTANT_NAME

        def lead(phone):
            found = requests.get(f"{memory.url}/rest/v1/crm_leads", headers=memory.headers, timeout=10,
                                 params={"select": "id", "phone": f"eq.{phone}"}).json()
            return found[0]["id"] if found else None

        reply = captacion.procesar(captacion.leer(content, mime, caption), caption, store, name, advisor_notify.advisor_phones(), lead)
    except Exception as error:  # noqa: BLE001 — la persona siempre recibe una respuesta
        logger.warning("Listing photo failed: category=%s", type(error).__name__)
        reply = "No pude leer la foto. Mándala otra vez o registra al propietario en el CRM."
    try:
        send_owner_message("compradores", sender, reply)
    except (requests.RequestException, RuntimeError) as error:
        logger.warning("Listing photo reply failed: category=%s", type(error).__name__)


def split_owner_events(data):
    """(datos para los compradores, eventos de propietarios, fotos de avisos). Con AGENTE_PROPIETARIOS apagado y sin
    número de captación conectado, los datos vuelven tal cual."""
    from agente import propietarios
    active, store = propietarios.modo() != "off", None

    def attended(phone):
        """En el número de compradores solo se desvía a un propietario que el agente atiende y que no es comprador."""
        nonlocal store
        if not active:
            return False
        try:
            store = store or owner_store()
            owner = store.dueno(phone) if store else None
        except requests.RequestException as error:
            logger.warning("Owner lookup unavailable: category=%s", type(error).__name__)
            return False
        return bool(owner) and (bool(owner.get("is_test")) or propietarios.modo() == "on" and not owner.get("lead_id"))

    buyers_number = ""
    if any(change.get("value", {}).get("metadata") for entry in (data or {}).get("entry") or [] for change in entry.get("changes") or []
           ) if isinstance(data, dict) else False:
        buyers_number = embedded_signup.active_credentials(WHATSAPP_TOKEN, PHONE_NUMBER_ID)[1]
    data, events = propietarios.separar(data, buyers_number, lambda: (embedded_signup.owner_connection() or {}).get("phone_number_id"), attended)
    photos = [m for m in webhook_messages(data) if is_listing_photo(m)] if active else []
    if photos:
        ids = {m["id"] for m in photos}
        data = copy.deepcopy(data)
        for entry in data.get("entry", []):
            for change in entry.get("changes", []):
                value = change.get("value", {})
                if value.get("messages"):
                    value["messages"] = [m for m in value["messages"] if m.get("id") not in ids]
    return data, events, photos


def webhook_messages(data):
    if not isinstance(data, dict) or data.get("object") != "whatsapp_business_account":
        return []
    return [message for entry in data.get("entry", []) for change in entry.get("changes", [])
            for message in change.get("value", {}).get("messages", []) if message.get("from") and message.get("id")]


def media_caption(message):
    """El texto que el cliente escribió debajo de una imagen, un video o un documento."""
    kind = message.get("type")
    media = message.get(kind) if kind in ("image", "video", "document") else None
    caption = media.get("caption") if isinstance(media, dict) else None
    return caption.strip() if isinstance(caption, str) else ""


def captioned_messages(data):
    """Una imagen con texto se atiende como ese texto."""
    return [{**message, "type": "text", "text": {"body": media_caption(message)}}
            for message in webhook_messages(data) if media_caption(message)]


def unreadable_messages(data):
    """Mensajes sin texto que atender. "unsupported" solo si viene de un anuncio: también llega cuando el cliente borra algo.
    Con TRANSCRIBIR_AUDIOS=on los audios van con los mensajes de texto (audio_messages)."""
    return [message for message in webhook_messages(data) if not media_caption(message) and not is_transcribable(message)
            and (message.get("type") in UNREADABLE_KINDS or message.get("type") == "unsupported" and ad_referral_row(message["from"], message))]


def is_transcribable(message):
    return message.get("type") == "audio" and audios.activos() and bool(audios.media_id(message))


def audio_messages(data):
    """Con TRANSCRIBIR_AUDIOS=on (audios.py), los audios se atienden como texto: se transcriben después de reclamarlos,
    para no pagar dos veces el reintento de Meta."""
    return [{**message, "text": {"body": ""}} for message in webhook_messages(data) if is_transcribable(message)]


def transcribe_audio(message):
    """El texto del audio, o None (se atiende como hoy: se pide que lo escriba). Queda en el uso de OpenAI del turno."""
    started = time.monotonic()
    token, _ = embedded_signup.active_credentials(WHATSAPP_TOKEN, PHONE_NUMBER_ID)
    text, reason = audios.texto_del_audio(message, token, GRAPH_API_VERSION, OPENAI_API_KEY)
    seconds = round(time.monotonic() - started, 2)
    calls = _openai_calls.get()
    if calls is not None:
        calls.append({"tipo": "audio", "modelo": audios.modelo(), "ok": bool(text), "segundos": seconds})
    logger.info("Audio transcription: ok=%s reason=%s seconds=%s", bool(text), reason, seconds)
    return text


def save_message_once(memory, phone, key, direction, content):
    """Guarda un mensaje en el historial sin tocar la búsqueda del cliente. False si esa clave ya existía."""
    response = requests.post(f"{memory.url}/rest/v1/conversation_messages?on_conflict=message_key",
                             headers={**memory.headers, "Prefer": "resolution=ignore-duplicates,return=representation"}, timeout=10,
                             json=[{"phone": phone, "message_key": key, "direction": direction, "content": content, "extraction": None}])
    response.raise_for_status()
    return bool(response.json())


def unreadable_reply(memory, phone):
    """Se presenta si es la primera vez; después responde solo el aviso."""
    try:
        previous = memory.load_session(phone)
    except requests.RequestException:
        previous = {}
    return f"¡Hola! 😊 Soy {ASSISTANT_NAME}, de {COMMERCIAL_BRAND}. {UNREADABLE_REPLY}" if previous is None else UNREADABLE_REPLY


def handle_unreadable_message(memory, message, now=None, claim_token=None):
    """Guarda el mensaje, el contacto y el anuncio, y pide que lo escriba. Devuelve 'received', 'duplicate' o 'failed'.

    El CRM crea el contacto al ver el mensaje en el historial. La búsqueda no se toca: la última pregunta del bot sigue
    siendo la misma. El aviso se envía una vez por hora a cada cliente (un álbum llega como varios mensajes).
    claim_token: el mensaje ya lo reclamó el webhook (un audio que no se pudo transcribir, audios.py).
    """
    sender, message_id = message["from"], message["id"]
    if not memory:
        return "duplicate"
    claimed = claim_token is not None
    try:
        if not claimed:
            outcome, claim_token = memory.claim_work(message_id)
            if outcome not in ("claimed", "reclaimed"):
                return "duplicate"
        kind = UNREADABLE_KINDS.get(message["type"], "un mensaje que no se puede leer")
        save_message_once(memory, sender, f"in:{message_id}", "inbound", f"[El cliente envió {kind}]")
        if not claimed:
            record_ad_referral(memory, sender, message)
        hour = (now or datetime.now(timezone.utc)).strftime("%Y%m%d%H")
        reply = None
        # Un sticker en plena conversación no pide respuesta.
        if not crm_bot_paused(memory, sender):
            reply = unreadable_reply(memory, sender)
            if message["type"] == "sticker" and reply == UNREADABLE_REPLY or not save_message_once(
                    memory, sender, f"unreadable:{sender}:{hour}", "outbound", reply):
                reply = None
        memory.finish_work(message_id, claim_token)
    except requests.RequestException as error:
        if claim_token:
            memory.fail_work(message_id, claim_token, "unreadable")
        logger.warning("Unreadable message not saved: category=%s", type(error).__name__)
        return "failed"
    try:
        if reply:
            send_whatsapp_message(sender, reply)
            memory.record_delivery(message_id, "sent")
    except (requests.RequestException, RuntimeError) as error:
        logger.warning("Unreadable notice failed: category=%s", type(error).__name__)
    logger.info("Unreadable message handled: type=%s replied=%s", message["type"], bool(reply))
    return "received"


def iter_incoming_messages(data):
    if not isinstance(data, dict) or data.get("object") != "whatsapp_business_account": return []
    return [message for entry in data.get("entry", []) for change in entry.get("changes", []) for message in change.get("value", {}).get("messages", []) if message.get("type") == "text" and message.get("from") and message.get("text", {}).get("body")]


# ---------------------------------------------------------------- AGENTE_IA=campana y on (agente/campana.py)
# Las fichas del agente las escribe el código, una vez por unidad y proceso (se regeneran si cambian los datos).
AGENT_FICHAS = {}
# Si el agente no terminó a los AGENT_HEDGE_SECONDS, la v1 prepara su observación en paralelo: si el agente cae a la v1
# (por tiempo, a los 20 s), la v1 responde sin sumar sus propios segundos y el turno cabe en los 30 s de gunicorn. Así
# la llamada a OpenAI de la v1 solo se paga en los turnos lentos.
AGENT_HEDGE_SECONDS = 8.0
AGENT_TURN_SECONDS = 23.0   # tope del hilo del agente (bucle.LIMITE_SEGUNDOS + margen); pasado, responde la v1
AGENT_HISTORY_LIMIT = 14


def crm_lead_name(memory, phone):
    """{full_name, full_name_source} del lead en el CRM, o None. Un nombre cargado a mano por un asesor manda."""
    try:
        response = requests.get(f"{memory.url}/rest/v1/crm_leads", headers=memory.headers, timeout=5,
                                params={"select": "full_name,full_name_source", "phone": f"eq.{phone}"})
        response.raise_for_status()
        rows = response.json()
    except (requests.RequestException, ValueError, AttributeError, TypeError) as error:
        logger.warning("CRM lead name unavailable: category=%s", type(error).__name__)
        return None
    return rows[0] if isinstance(rows, list) and rows and isinstance(rows[0], dict) else None


def agent_history(memory, phone, limit=AGENT_HISTORY_LIMIT):
    """Los últimos mensajes de la conversación (conversation_messages), más antiguos primero; None si no se pueden leer
    (sin historial el agente no atiende: se presentaría de nuevo)."""
    try:
        response = requests.get(f"{memory.url}/rest/v1/conversation_messages", headers=memory.headers, timeout=5,
                                params={"select": "direction,content,created_at", "phone": f"eq.{phone}",
                                        "order": "created_at.desc", "limit": str(limit)})
        response.raise_for_status()
        rows = response.json()
    except (requests.RequestException, ValueError, AttributeError, TypeError) as error:
        logger.warning("Agent history unavailable: category=%s", type(error).__name__)
        return None
    return list(reversed(rows)) if isinstance(rows, list) else None


def agent_campaign_reference(sender, previous, text, referral, store):
    """La unidad de campaña por la que el agente IA atiende este turno, o None: responde la v1.

    Con AGENTE_IA=campana u on: el teléfono cae en el grupo del A/B (AGENTE_IA_PORCENTAJE) y el lead escribe por una
    unidad con campaña activa (crm_ad_campaigns): la que ya atiende el agente, la del guion de la v1, o la del anuncio de
    este mensaje (crm_ad_units y, si no, el texto del anuncio, como la v1)."""
    if not agente_atiende_campanas() or not store:
        return None
    from agente import campana
    if not campana.en_el_grupo(sender, campana.porcentaje()):
        return None
    state = previous.get("state") if isinstance(previous, dict) else None
    agent_memory = state.get("agente") if isinstance(state, dict) else None
    known = [agent_memory.get("campana") if isinstance(agent_memory, dict) else None,
             (campaign_state(previous) or {}).get("ref")]
    for reference in dict.fromkeys(r for r in known if isinstance(r, str) and r):
        if campaign_is_active(store, reference):
            return reference
    row = ad_unit_row(store, referral)
    if not row:
        ad_text = ad_arrival_text(previous, text, None)
        row = ad_unit_from_text(store, ad_text) if ad_text else None
    reference = (row or {}).get("public_reference") if isinstance(row, dict) else None
    return reference if reference and campaign_is_active(store, reference) else None


def agent_lead_route(sender, previous, text, referral, store):
    """A quién atiende el agente en este turno: {"campaign": referencia o None, "focus": referencia o None}, o None si
    responde la v1.

    campana: solo los leads de campaña (agent_campaign_reference). on: además, todos los demás leads del grupo del A/B;
    "focus" es la unidad del anuncio por el que escribe un lead sin campaña, si está activa en el inventario. Un pedido
    de no ser contactado lo cierra el agente sin modelo, con el texto aprobado de la v1 (agente/bucle.NO_CONTACTAR)."""
    if not agente_atiende_campanas() or not store:
        return None
    from agente import campana
    reference = agent_campaign_reference(sender, previous, text, referral, store)
    if reference:
        return {"campaign": reference, "focus": None}
    if not agente_atiende_todos() or not campana.en_el_grupo(sender, campana.porcentaje()):
        return None
    focus = None
    try:
        row = ad_unit_row(store, referral)
        if not row:
            ad_text = ad_arrival_text(previous, text, None)
            row = ad_unit_from_text(store, ad_text) if ad_text else None
        candidate = row.get("public_reference") if isinstance(row, dict) else None
        focus = candidate if candidate and store.unit_item(candidate) else None
    except (requests.RequestException, ValueError, AttributeError, TypeError):
        focus = None
    return {"campaign": None, "focus": focus}


def run_agent_with_hedge(work, hedge):
    """(resultado del agente o None, observación de la v1 o None).

    El agente corre en un hilo. Si a los AGENT_HEDGE_SECONDS no terminó, `hedge` (la observación de la v1) corre en
    paralelo. Un error del agente o un hilo que pasa AGENT_TURN_SECONDS dan None: responde la v1. El hilo no escribe
    nada: las escrituras del agente solo se confirman en el commit del webhook."""
    box = {}

    def target():
        try:
            box["result"] = work()
        except Exception as error:  # noqa: BLE001 — un fallo del agente nunca deja al cliente sin respuesta
            box["error"] = error

    started = time.monotonic()
    thread = threading.Thread(target=target, name="agente-turno", daemon=True)
    thread.start()
    thread.join(AGENT_HEDGE_SECONDS)
    observation = hedge() if thread.is_alive() else None
    thread.join(max(0.0, AGENT_TURN_SECONDS - (time.monotonic() - started)))
    if thread.is_alive():
        logger.warning("Agent turn exceeded %ss; the v1 answers", AGENT_TURN_SECONDS)
        return None, observation
    if "error" in box:
        logger.warning("Agent turn failed: category=%s; the v1 answers", type(box["error"]).__name__)
        return None, observation
    return box.get("result"), observation


def _without_empty(criteria):
    """Los criterios sin los campos que el agente quitó (None o lista vacía), como los deja la v1."""
    return {k: v for k, v in (criteria or {}).items() if v is not None and v != []}


def agent_search(previous, text):
    """La sesión con una búsqueda activa: la que ya tenía el lead o una nueva de compra de departamento (como la abre
    la v1 con el primer criterio), para guardar los criterios y la solicitud del agente."""
    if active_search_id(previous or {}):
        return previous
    observation = {"intent": "new_search", "slot_updates": {"operation": "compra", "property_type": "departamento"},
                   "criteria_actions": [], "criteria_change": True, "handoff": False}
    turn_state, _ = search_state_for_turn(previous, observation, text)
    if turn_state.get("active_search_id"):
        searches = dict(turn_state["searches"])
        searches[turn_state["active_search_id"]] = {**searches[turn_state["active_search_id"]],
                                                    "criteria": {"operation": "compra", "property_type": "departamento"}}
        turn_state = {**turn_state, "searches": searches}
    return {**(previous or {}), "state": turn_state}


def agent_general_result(previous, text, observation, updates, plan, stage, summary, **state):
    """El turno del agente para un lead sin campaña, en la forma de plan_turn (como campaign_result, sin guion)."""
    neutral = {**(observation or {}), "intent": "confirmation", "slot_updates": {}, "criteria_actions": [],
               "criteria_change": False, "handoff": False}
    turn_state, criteria = search_state_for_turn(previous, neutral, text)
    criteria = _without_empty({**criteria, **(updates or {})})
    if turn_state.get("active_search_id"):
        searches = dict(turn_state["searches"])
        searches[turn_state["active_search_id"]] = {**searches[turn_state["active_search_id"]], "criteria": criteria}
        turn_state = {**turn_state, "searches": searches}
    # Sin campaña: un guion de campaña viejo (ya inactiva) no sigue en la sesión ni en los seguimientos.
    turn_state = {**turn_state, **state, "campaign": None, "ad_text": ""}
    return {"observation": observation, "search_state": turn_state, "criteria": criteria, "stage": stage,
            "summary": summary, "plan": plan, "inventory_matches": None, "inventory_cutoff": None}


def agent_turn_plan(previous, text, raw_text, store, reference, result):
    """El turno del agente en la forma de plan_turn, con la solicitud de asesor ya decidida (turn["handoff"]).

    reference: la unidad de la campaña, o None para un lead sin campaña (AGENTE_IA=on)."""
    from agente import campana
    from agente.memoria import paso_v1
    state_after = result.estado if isinstance(result.estado, dict) else {}
    agent_memory = state_after.get("agente") if isinstance(state_after.get("agente"), dict) else {}
    campaign_ref = agent_memory.get("campana") or reference
    focus = agent_memory.get("unidad_en_foco") or campaign_ref
    handoff = campana.derivacion(result.escrituras, raw_text or text)
    stage = campana.etapa(agent_memory, handoff, (previous or {}).get("stage") if isinstance(previous, dict) else None)
    observation = {"intent": "agente", "slot_updates": {}, "criteria_actions": [], "criteria_change": False,
                   "handoff": bool(handoff), "agente": campana.traza(result)}
    marker = photo_reference_marker(focus) if focus and stage in ("property_detail", "handoff") else ""
    plan = campana.plan(result, marker)
    extra = {"agente": agent_memory}
    if state_after.get("customer_name"):
        extra["customer_name"] = state_after["customer_name"]
    summary = campana.resumen(campaign_ref, result.escrituras, handoff)
    if not campaign_ref:
        needs_search = (agent_memory.get("busqueda") or agent_memory.get("fichas_enviadas") or handoff
                        or active_search_id(previous or {}))
        previous_now = agent_search(previous, text) if needs_search else previous
        updates = campana.criterios(agent_memory, conversation_state(previous_now))
        turn = agent_general_result(previous_now, text, observation, updates, plan, stage, summary, **extra)
        return {**turn, "handoff": handoff, "visit_task": campana.tarea_de_visita(result.escrituras),
                "call_task": campana.tarea_de_llamada(result.escrituras)}
    prior_state = (previous or {}).get("state") if isinstance(previous, dict) else None
    prior_memory = prior_state.get("agente") if isinstance(prior_state, dict) else None
    known = (isinstance(prior_memory, dict) and prior_memory.get("campana") == campaign_ref) or \
        (campaign_state(previous) or {}).get("ref") == campaign_ref
    previous_now = previous
    if not known or not active_search_id(previous or {}):
        # Primer turno por esta campaña: la búsqueda con los datos de la unidad, como campaign_start de la v1.
        try:
            row = store.unit_row(campaign_ref)
        except (requests.RequestException, ValueError, AttributeError, TypeError):
            row = None
        previous_now, _ = campaign_search(previous, text, None, row if isinstance(row, dict) else {})
    updates = campana.criterios(agent_memory, conversation_state(previous_now))
    turn = campaign_result(previous_now, text, observation, campaign_ref, paso_v1(agent_memory), plan["text"], stage,
                           summary, updates, plan=plan, **extra)
    criteria = _without_empty(turn["criteria"])
    search_state = turn["search_state"]
    if search_state.get("active_search_id"):
        searches = dict(search_state["searches"])
        searches[search_state["active_search_id"]] = {**searches[search_state["active_search_id"]], "criteria": criteria}
        search_state = {**search_state, "searches": searches}
    return {**turn, "criteria": criteria, "search_state": search_state, "handoff": handoff,
            "visit_task": campana.tarea_de_visita(result.escrituras),
            "call_task": campana.tarea_de_llamada(result.escrituras)}


def agent_campaign_turn(memory, sender, previous, text, raw_text, referral, store, reference, hedge, focus=None):
    """El turno del agente IA: (turno, traza, observación de la v1).

    reference: la unidad de la campaña del lead, o None para un lead sin campaña (AGENTE_IA=on; focus es la unidad del
    anuncio por el que escribe, si hay). Con AGENTE_IA=on el agente también busca en el inventario (Buscador).
    turno: en la forma de plan_turn, o None si responde la v1 (sin modelo, error, tiempo, guardas, sin historial o un
    fallo al armarlo). traza: lo que se guarda del agente con el mensaje (agente/campana.traza). La observación de la
    v1 viene si se preparó en paralelo (run_agent_with_hedge)."""
    from agente import agenda, bucle, busqueda, campana, modelos as agent_models
    from agente.ficha import Fichas
    principal, backup = agent_models.desde_entorno()
    if principal is None and backup is None:
        return None, {"origen": "v1", "motivo": bucle.SIN_MODELO}, None
    history = agent_history(memory, sender)
    if history is None:
        return None, {"origen": "v1", "motivo": "sin_historial"}, None
    state = copy.deepcopy(previous.get("state")) if isinstance(previous, dict) and isinstance(previous.get("state"), dict) else {}
    if reference and not isinstance(state.get("agente"), dict) and not campaign_state(previous):
        # El lead llega por el anuncio: la unidad de la campaña es la unidad en foco desde el primer mensaje.
        state["campaign"] = {"ref": reference, "step": "name"}
    if not reference and campaign_state(previous):
        # La campaña del guion de la v1 ya no está activa: el agente lo atiende como una búsqueda.
        state.pop("campaign", None)
    lead = crm_lead_name(memory, sender)
    inventory = campana.InventarioDelCliente(store, sender)
    finder = busqueda.Buscador(inventory, canonical_district) if agente_atiende_todos() else None

    def work():
        return bucle.atender(principal, inventory, state, raw_text or text, history, lead, referral, backup,
                             nombre_valido=bare_name, fichas=Fichas(inventory, AGENT_FICHAS), buscador=finder,
                             foco=focus, agenda=agenda.Agenda(memory), distrito_valido=canonical_district)

    result, observation = run_agent_with_hedge(work, hedge)
    if result is None:
        return None, {"origen": "v1", "motivo": "fallo_del_agente"}, observation
    trace = campana.traza(result)
    if result.origen != "agente":
        return None, trace, observation
    try:
        return agent_turn_plan(previous, text, raw_text, store, reference, result), trace, observation
    except Exception as error:  # noqa: BLE001 — sin turno armado responde la v1; nada se escribió todavía
        logger.warning("Agent turn could not be adapted: category=%s; the v1 answers", type(error).__name__)
        return None, {**trace, "origen": "v1", "motivo": "adaptacion"}, observation


def enqueue_agent_shadow(memory, message_id, sender, raw_text, previous, referral, plan, advisor_checkin=False):
    """Deja una copia del turno para el agente en sombra (agente/sombra.py): el mensaje del cliente, la sesión antes
    del turno y lo que respondió la v1. Va después del envío y nunca frena ni rompe la respuesta de la v1.

    advisor_checkin: el saludo de un número de asesor. La v1 le responde el "✅ Listo" y no lo atiende como cliente,
    pero quien prueba el agente desde ese número espera ver su "hola" en la comparación: se encola igual, marcado."""
    if not memory or not agente_en_sombra():
        return False
    try:
        from agente import sombra
        return sombra.Store(memory).encolar(
            message_id, sender, sombra.foto_del_turno(previous, raw_text, referral, saludo_de_asesor=advisor_checkin),
            sombra.respuesta_v1(plan))
    except Exception as error:  # noqa: BLE001 — la sombra nunca afecta al cliente
        logger.warning("Agent shadow enqueue failed: category=%s", type(error).__name__)
        return False


def webhook_turn(memory, claim_token, message_id, sender, text, referral, timings, webhook_started_at, shown=None):
    """Un turno del bot para el mensaje del cliente (o la ráfaga, rafagas.py): decide la respuesta (agente IA o v1),
    la confirma en el commit atómico y la envía. Los errores de red o de commit suben al webhook, que marca el mensaje
    como fallido y responde 500 para que Meta lo reintente.

    shown: lo que queda en el historial y ve el asesor, si no es el texto (un audio transcrito va con 🎤, audios.py)."""
    raw_text = text
    fallback = generate_reply(sender, text)
    started_at = time.monotonic()
    try:
        previous = memory.load_session(sender) if memory else None
    except requests.RequestException:
        previous = None
        logger.warning("Conversation memory unavailable; using in-process fallback")
    timings["session_read_ms"] = round((time.monotonic() - started_at) * 1000)
    # Clients type fast, with typos and slang; every rule below reads the cleaned message.
    text = resume_answer_as_command(previous, normalize_client_text(text))
    inventory_store = get_inventory_store()
    turn, agent_trace, observation = None, None, None
    # AGENTE_IA=campana: el agente IA atiende a los leads de las campañas activas; on: a todos. Si cae a la v1,
    # responde la v1.
    agent_route = agent_lead_route(sender, previous, text, referral, inventory_store) if memory else None
    if agent_route:
        started_at = time.monotonic()
        turn, agent_trace, observation = agent_campaign_turn(
            memory, sender, previous, text, raw_text, referral, inventory_store, agent_route["campaign"],
            hedge=lambda: observe_conversation(sender, text, fallback, timings, previous, True, raw_text=raw_text),
            focus=agent_route["focus"])
        timings["agent_ms"] = round((time.monotonic() - started_at) * 1000)
    if turn is None:
        if observation is None:
            observation = observe_conversation(sender, text, fallback, timings, previous, True, raw_text=raw_text)
        turn = plan_turn(sender, previous, text, observation, fallback, inventory_store, referral=referral)
        if agent_trace and isinstance(turn["observation"], dict):
            # Por qué respondió la v1 en un turno del agente (métricas de respaldo, sql/agente_campana.sql).
            turn = {**turn, "observation": {**turn["observation"], "_agente": agent_trace}}
    # Un turno del agente trae la solicitud de asesor que registró; en la v1 la recalculan las reglas.
    handoff_choice = {"handoff": turn["handoff"]} if "handoff" in turn else {}
    effective_observation, turn_state, criteria, stage, summary, plan = (
        turn["observation"], turn["search_state"], turn["criteria"], turn["stage"], turn["summary"], turn["plan"])
    if isinstance(effective_observation, dict) and openai_usage():
        effective_observation = {**effective_observation, "_uso_openai": openai_usage()}
    inventory_matches, inventory_cutoff = turn["inventory_matches"], turn["inventory_cutoff"]
    reply = plan["stored"]
    started_at = time.monotonic()
    if memory:
        # All mandatory internal state commits before attempting Meta.
        commit_consistent_turn(memory, claim_token, sender, message_id, text, reply, effective_observation, criteria, stage, summary, previous, turn_state, inventory_matches, inventory_cutoff, raw_inbound=shown or raw_text, handoff_text=turn.get("handoff_text"), **handoff_choice)
    else:
        persist_conversation_turn(sender, message_id, text, reply, effective_observation, criteria, stage, summary, previous, timings, turn_state)
        profile_session = {**user_sessions.get(sender, {})}
        if criteria:
            profile_session.update({"intent": criteria.get("operation"), "district": ", ".join(criteria.get("districts", [])) or None, "budget": f"{criteria.get('currency')} {criteria.get('budget_max')}" if criteria.get("currency") and criteria.get("budget_max") else None, "bedrooms": str(criteria["bedrooms"]) if criteria.get("bedrooms") is not None else None})
        get_lead_store().upsert_lead(sender, profile_session, shown or raw_text, reply)
    if memory and turn.get("visit_task"):
        # El cliente aceptó una hora libre: la visita queda en la agenda del CRM como preliminar, por confirmar.
        from agente import agenda as agent_agenda, campana as agent_campaign
        agent_campaign.agendar_visita(agent_agenda.Agenda(memory), sender, turn["visit_task"], logger)
    if memory and turn.get("call_task"):
        # El cliente eligió la hora de la llamada: queda como tarea en la agenda del CRM a esa hora.
        from agente import agenda as agent_agenda, campana as agent_campaign
        agent_campaign.agendar_llamada(agent_agenda.Agenda(memory), sender, turn["call_task"], logger)
    timings["internal_commit_ms"] = round((time.monotonic() - started_at) * 1000)
    started_at = time.monotonic()
    try:
        if plan["text"]:
            send_whatsapp_message(sender, plan["text"])
        if plan["photos"]:
            send_photos_with_follow_up(memory, sender, plan, inventory_store)
        if memory: memory.record_delivery(message_id, "sent")
        if memory and PRIVACY_NOTICE_ENABLED and is_first_contact(previous):
            send_privacy_notice(memory, sender)
    except requests.RequestException as error:
        # Internal commit remains processed. Never retry Meta automatically.
        if memory:
            memory.record_delivery(message_id, "failed", meta_failure_code(error))
        logger.warning("WhatsApp delivery failed after internal commit: category=%s", type(error).__name__)
    # The handoff is already committed; the notice to the advisor comes last so it
    # can never delay or break the client's reply.
    notify_advisor_of_handoff(sender, stage, previous, effective_observation, text, criteria, inventory_matches, turn_state, summary, raw_text=shown or raw_text, handoff_text=turn.get("handoff_text"), **handoff_choice)
    timings["graph_ms"] = round((time.monotonic() - started_at) * 1000)
    timings["total_ms"] = round((time.monotonic() - webhook_started_at) * 1000)
    logger.info("Webhook timing: dedupe_ms=%s session_read_ms=%s context_ms=%s openai_ms=%s session_write_ms=%s messages_write_ms=%s lead_write_ms=%s graph_ms=%s total_ms=%s", timings.get("dedupe_ms"), timings.get("session_read_ms"), timings.get("context_ms"), timings.get("openai_ms"), timings.get("session_write_ms"), timings.get("messages_write_ms"), timings.get("lead_write_ms"), timings.get("graph_ms"), timings.get("total_ms"))
    # Con AGENTE_IA=sombra, el agente atiende este mismo turno aparte, sin enviar nada.
    enqueue_agent_shadow(memory, message_id, sender, raw_text, previous, referral, plan)


class BurstFailed(RuntimeError):
    """El turno de la ráfaga falló: sus mensajes absorbidos también responden 500 para que Meta los reintente."""


def grouped_webhook_turn(memory, claim_token, message, sender, text, timings, webhook_started_at, audio=False):
    """Con AGRUPAR_RAFAGAS=on (rafagas.py): True si este mensaje respondió por la ráfaga; False si llegó otro después
    y lo absorbió (ese responde por los dos, en un solo turno).

    El último mensaje responde con todos los textos, como un solo mensaje del cliente, y cierra los anteriores en
    processed_messages cuando el turno ya está confirmado. Si el turno falla, los anteriores quedan fallidos y
    responden 500 junto con él: Meta reintenta todos. Si en la espera un asesor tomó la conversación, se guardan
    los mensajes y nadie responde."""
    # "uso": lo que ya gastó este mensaje (la transcripción de un audio); va al turno que responde por la ráfaga.
    part = {"id": message["id"], "claim_token": claim_token, "texto": text, "referral": message.get("referral"),
            "audio": audio, "uso": openai_usage()}
    burst, position = rafagas.RAFAGAS.entrar(sender, part)
    if not rafagas.RAFAGAS.esperar(burst, position):
        burst.terminada.wait(rafagas.ESPERA_DEL_RESTO)
        if burst.resultado == "error":
            raise BurstFailed("burst_failed")
        logger.info("Message grouped into a burst: parts=%s", len(burst.partes))
        return False
    absorbed = burst.partes[:-1]
    try:
        with rafagas.RAFAGAS.turno(sender):
            if crm_bot_paused(memory, sender):
                for item in burst.partes:
                    save_paused_inbound(memory, sender, item["id"], rafagas.texto([item], audios.MARCA))
                    memory.finish_work(item["id"], item["claim_token"])
                logger.info("Bot paused by CRM during a burst: inbound stored, no reply")
            else:
                shown = rafagas.texto(burst.partes, audios.MARCA)
                calls = _openai_calls.get()
                if calls is not None:
                    for item in absorbed:
                        calls.extend(item.get("uso") or [])
                webhook_turn(memory, claim_token, message["id"], sender, rafagas.texto(burst.partes),
                             rafagas.referral(burst.partes), timings, webhook_started_at,
                             shown=shown if any(item.get("audio") for item in burst.partes) else None)
                for item in absorbed:
                    try:
                        memory.finish_work(item["id"], item["claim_token"])
                    except requests.RequestException as error:
                        logger.warning("Grouped message not closed: category=%s", type(error).__name__)
                if absorbed:
                    logger.info("Burst answered once: parts=%s", len(burst.partes))
    except BaseException:
        for item in absorbed:
            memory.fail_work(item["id"], item["claim_token"], "rafaga")
        burst.terminar("error")
        raise
    burst.terminar("ok")
    return True


@app.route("/webhook", methods=["POST"])
def receive_webhook():
    webhook_started_at = time.monotonic()
    raw = request.get_data(cache=True)
    if not valid_meta_signature(raw, request.headers.get("X-Hub-Signature-256", "")):
        logger.warning("Rejected webhook with invalid signature"); return jsonify({"status":"invalid_signature"}), 401
    data = request.get_json(silent=True)
    try:
        data, owner_events, listing_photos = split_owner_events(data)
        if owner_events:
            store = owner_store()
            for event in owner_events if store else []:
                handle_owner_event(event, store)
        for message in listing_photos:
            memory = get_conversation_memory_store()
            if memory and memory.claim_work(message["id"])[0] in ("claimed", "reclaimed"):
                threading.Thread(target=handle_listing_photo, args=(memory, message), daemon=True).start()
    except requests.RequestException as error:
        # Sin saber de qué número es, no se atiende como comprador: Meta lo reintenta.
        logger.warning("Owner routing unavailable: category=%s", type(error).__name__)
        return jsonify({"status": "error"}), 500
    record_whatsapp_profiles(get_conversation_memory_store(), data)
    consent_replies = iter_consent_replies(data)
    if consent_replies:
        memory = get_conversation_memory_store()
        handled = sum(1 for message in consent_replies if handle_consent_reply(memory, message))
        return jsonify({"status": "received", "processed": handled}), 200
    messages = iter_incoming_messages(data) + captioned_messages(data) + audio_messages(data)
    unreadable = [handle_unreadable_message(get_conversation_memory_store(), message) for message in unreadable_messages(data)]
    statuses = iter_delivery_statuses(data)
    if statuses:
        released = handle_delivery_statuses(statuses)
        if not messages and not unreadable:
            return jsonify({"status": "statuses", "follow_ups": released}), 200
    if not messages and unreadable:
        if "failed" in unreadable:
            return jsonify({"status": "error"}), 500
        return jsonify({"status": "received" if "received" in unreadable else "duplicate", "processed": unreadable.count("received")}), 200
    if not messages: return jsonify({"status":"ignored"}), 200
    try:
        processed = grouped = 0
        for message in messages:
            timings = {}
            started_at = time.monotonic()
            memory = get_conversation_memory_store()
            message_id = message.get("id")
            claim_token = None
            if memory:
                outcome, claim_token = memory.claim_work(message_id)
                if outcome not in ("claimed", "reclaimed"):
                    continue
            elif not get_lead_store().claim_message(message_id):
                continue
            timings["dedupe_ms"] = round((time.monotonic() - started_at) * 1000)
            sender, text = message["from"], message["text"]["body"]
            start_openai_usage()
            record_ad_referral(memory, sender, message)
            shown = None
            if message.get("type") == "audio":
                # TRANSCRIBIR_AUDIOS=on (audios.py): el audio se atiende como si lo hubiera escrito; en el historial
                # queda con 🎤. Si no se pudo transcribir, como hoy: se guarda el aviso y se pide que lo escriba.
                text = transcribe_audio(message)
                if not text:
                    if memory and handle_unreadable_message(memory, message, claim_token=claim_token) == "failed":
                        raise requests.ConnectionError("unreadable audio not saved")
                    processed += 1
                    continue
                shown = audios.MARCA + text
            if is_advisor_checkin(sender, text):
                # The "✅ Listo" outcome is saved like any reply (processed_messages.delivery_state): on 11/11 two
                # check-ins got no reply and only Render's logs knew why.
                delivery, failure = "sent", None
                try:
                    send_whatsapp_message(sender, ADVISOR_CHECKIN_REPLY)
                except requests.RequestException as error:
                    delivery, failure = "failed", meta_failure_code(error)
                    logger.warning("Advisor check-in reply failed: category=%s code=%s", type(error).__name__, failure)
                if memory:
                    memory.finish_work(message_id, claim_token)
                    try:
                        memory.record_delivery(message_id, delivery, failure)
                    except requests.RequestException:
                        logger.warning("Advisor check-in delivery state not saved")
                logger.info("Advisor check-in: 24h window open")
                # Con AGENTE_IA=sombra el saludo también entra a la comparación (el 12/12 un "hola" de prueba desde
                # un número de asesor no apareció en agente_sombra).
                enqueue_agent_shadow(memory, message_id, sender, text, None, message.get("referral"),
                                     {"stored": ADVISOR_CHECKIN_REPLY}, advisor_checkin=True)
                processed += 1
                continue
            if memory and crm_bot_paused(memory, sender):
                # Una persona atiende a este cliente desde el CRM: se guarda su mensaje y el bot no responde.
                save_paused_inbound(memory, sender, message_id, shown or text)
                memory.finish_work(message_id, claim_token)
                logger.info("Bot paused by CRM: inbound stored, no reply")
                processed += 1
                continue
            if memory and rafagas.activas():
                # AGRUPAR_RAFAGAS=on: el último mensaje de una ráfaga responde por todos (rafagas.py).
                if not grouped_webhook_turn(memory, claim_token, message, sender, text, timings, webhook_started_at,
                                            audio=bool(shown)):
                    grouped += 1
                    continue
            else:
                with rafagas.RAFAGAS.turno(sender):
                    webhook_turn(memory, claim_token, message_id, sender, text, message.get("referral"), timings,
                                 webhook_started_at, shown=shown)
            processed += 1
        if grouped and not processed:
            # Lo respondió el último mensaje de la ráfaga, junto con este.
            return jsonify({"status": "grouped", "processed": 0, "grouped": grouped}), 200
        return jsonify({"status":"received" if processed else "duplicate", "processed":processed}), 200
    except (requests.RequestException, RuntimeError, sqlite3.Error):
        if 'memory' in locals() and memory and claim_token:
            memory.fail_work(message.get("id"), claim_token, "internal_commit")
        logger.exception("Webhook processing failed"); return jsonify({"status":"error"}), 500


if __name__ == "__main__": app.run(host="0.0.0.0", port=int(os.getenv("PORT", "10000")))


