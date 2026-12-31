"""Pruebas de la fase 5 del agente IA: AGENTE_IA=campana.

El agente responde de verdad a los leads de las unidades con campaña activa y sus escrituras se guardan en el mismo
commit atómico de la v1. Aquí se repiten conversaciones completas por /webhook con la sesión guardada entre mensajes
(un Supabase en memoria) y un modelo simulado con guion; nada sale a la red.

Los nombres, teléfonos, anuncios y unidades son inventados (tests/test_agente.py).
"""
import copy
import json
import os
import re
import time
import unittest
import uuid
from pathlib import Path
from unittest import mock

os.environ.setdefault("VERIFY_TOKEN", "t"); os.environ.setdefault("WHATSAPP_TOKEN", "t")
os.environ.setdefault("PHONE_NUMBER_ID", "1"); os.environ.setdefault("APP_SECRET", "s")

import requests  # noqa: E402

import advisor_notify  # noqa: E402
import app  # noqa: E402
import banco_conversaciones as banco  # noqa: E402
from agente import bucle, campana, memoria, modelos  # noqa: E402
from test_agente import REF, REF_FUTURA, TARJETA, Inventario  # noqa: E402
from test_agente_guardas import ModeloFalso, llamada, responder  # noqa: E402

TELEFONO = "51900000123"
SQL = Path(__file__).resolve().parent.parent / "sql" / "agente_campana.sql"
ASESOR = "51900000999"
ANUNCIO = {"source_id": "ad-prueba-1", "source_type": "ad", "headline": "Depa de 3 dormitorios en Chorrillos",
           "body": "Depa remodelado, 72.9 m²"}


# =============================================================================== dobles
class InventarioDeCampana(Inventario):
    """El inventario de prueba del agente con lo que además usa el webhook de la v1 (app.InventoryStore)."""

    def __init__(self, campanas=(REF,)):
        super().__init__()
        self.campanas = list(campanas)
        self.enviadas = set()
        self.anuncios_a_unidad = {"ad-prueba-1": REF}

    def campaign_active(self, reference):
        return reference in self.campanas

    def unit_for_ad(self, source_id):
        return self.anuncios_a_unidad.get(source_id)

    def unit_row(self, reference):
        item = self.unidades.get(reference)
        return {**item["public"], "property_id": "id-" + reference, "lifecycle_state": "active_confirmed"} if item else None

    def project_card(self, reference):
        return TARJETA if reference == REF else ""

    def unit_notice(self, reference):
        return ""

    def recent_ads(self, days=30):
        return []

    def ad_unit(self, *args):
        return None

    def ad_unit_by_price(self, *args):
        return None

    def immediate_delivery(self, reference):
        return self.unidades[reference]["delivery"] == "inmediata"

    def closing_question(self, reference):
        return "¿Quieres que coordinemos una visita al departamento?"

    def sent_media(self, phone, urls, now=None):
        return {url for url in urls if url in self.enviadas}

    def record_media_delivery(self, phone, search_key, url):
        self.enviadas.add(url)

    def find_matches(self, criteria, now=None):
        return app.MatchList([]), now


class Supabase:
    """Lo que guardan conversation_sessions, conversation_searches, conversation_messages y handoff_requests."""

    url, headers = "https://supabase.prueba", {"apikey": "k"}

    def __init__(self, nombre_crm=None):
        self.session, self.searches, self.mensajes, self.handoffs, self.commits = None, {}, [], [], []
        self.nombre_crm = nombre_crm

    def claim_work(self, message_id):
        return "claimed", "token"

    def finish_work(self, *args):
        return True

    def load_session(self, phone):
        if not self.session:
            return None
        session = json.loads(json.dumps(self.session))
        active = session["state"].get("active_search_id")
        if active in self.searches:
            session["state"].setdefault("searches", {})[active] = json.loads(json.dumps(self.searches[active]))
        return session

    def commit_work(self, payload):
        json.dumps(payload)   # todo lo que va al RPC tiene que ser JSON
        self.commits.append(copy.deepcopy(payload))
        self.session = {"stage": payload["p_session"]["stage"], "summary": payload["p_session"]["summary"],
                        "state": payload["p_session"]["state"]}
        if payload["p_search"]["search_id"]:
            self.searches[payload["p_search"]["search_id"]] = payload["p_search"]["state"]
        self.mensajes += [{"direction": "inbound", "content": payload["p_inbound"]["content"]},
                          {"direction": "outbound", "content": payload["p_outbound"]["content"]}]
        if payload.get("p_handoff"):
            self.handoffs.append(payload["p_handoff"])
        return {"status": "committed"}

    def historial(self, limite):
        return copy.deepcopy(self.mensajes[-limite:])

    def record_delivery(self, *args):
        return None

    def photo_batch_create(self, *args):
        return True

    def photo_batch_delivered(self, *args):
        return []


class Conversacion:
    """Un cliente que escribe por /webhook, mensaje a mensaje, con AGENTE_IA y un modelo simulado."""

    def __init__(self, modelo, modo="campana", porcentaje=None, inventario=None, supabase=None, respaldo=None):
        self.modelo, self.respaldo = modelo, respaldo
        self.modo, self.porcentaje = modo, porcentaje
        self.inventario = inventario or InventarioDeCampana()
        self.supabase = supabase or Supabase()
        self.enviados = []
        self.observaciones = 0
        self.pausado = False

    def graph(self, payload):
        self.enviados.append(payload)
        respuesta = mock.Mock(status_code=200)
        respuesta.json.return_value = {"messages": [{"id": f"wamid.{len(self.enviados)}"}]}
        return respuesta

    def escribir(self, texto, ia=None, referral=None):
        """Un mensaje del cliente; devuelve lo que recibió el cliente (texto y pies de foto) y lo que recibió el asesor."""
        entorno = {"CONVERSACION_IA": "on", "AGENTE_IA": self.modo, "ADVISOR_PHONE": ASESOR, "ADVISOR_TEMPLATE": ""}
        if self.porcentaje is not None:
            entorno["AGENTE_IA_PORCENTAJE"] = str(self.porcentaje)
        mensaje = {"id": f"wamid.{uuid.uuid4().hex}", "from": TELEFONO, "type": "text", "text": {"body": texto}}
        if referral:
            mensaje["referral"] = referral
        observacion = {**(ia or banco.ia("general_question", "")), "respuesta_cliente": banco.clasificacion("otra")}
        abierto = banco.OpenAIFalso(observacion)

        def openai(*args, **kwargs):
            self.observaciones += 1
            return abierto(*args, **kwargs)
        antes = len(self.enviados)
        with mock.patch.dict(os.environ, entorno), mock.patch.object(app, "OPENAI_API_KEY", "k"), \
                mock.patch.object(app, "get_conversation_memory_store", return_value=self.supabase), \
                mock.patch.object(app, "get_inventory_store", return_value=self.inventario), \
                mock.patch.object(app, "crm_bot_paused", return_value=self.pausado), \
                mock.patch.object(app, "valid_meta_signature", return_value=True), \
                mock.patch.object(app, "post_graph_message", self.graph), \
                mock.patch.object(app, "post_openai_response", openai), \
                mock.patch.object(app, "agent_history", lambda memory, phone, limit=14: memory.historial(limit)), \
                mock.patch.object(app, "crm_lead_name", lambda memory, phone: memory.nombre_crm), \
                mock.patch.object(modelos, "desde_entorno", return_value=(self.modelo, self.respaldo)), \
                mock.patch.object(app.requests, "post", side_effect=requests.ConnectionError("sin red")):
            respuesta = app.app.test_client().post("/webhook", json={"object": "whatsapp_business_account", "entry": [
                {"changes": [{"value": {"messages": [mensaje]}}]}]})
        assert respuesta.status_code == 200, respuesta.get_data(as_text=True)
        nuevos = self.enviados[antes:]
        cliente = [p for p in nuevos if p.get("to") == TELEFONO]
        asesor = [p for p in nuevos if p.get("to") == ASESOR]
        textos = [p.get("text", {}).get("body") or p.get("image", {}).get("caption") or "[foto]" for p in cliente]
        return textos, [p["text"]["body"] for p in asesor]

    @property
    def ultimo(self):
        return self.supabase.commits[-1]

    @property
    def estado(self):
        return self.supabase.session["state"]


def criterios(commit):
    return commit["p_search"]["state"]["criteria"]


# =============================================================================== conversación completa
BIENVENIDA = "¡Mucho gusto, Ana! 😊 Te comparto la información del departamento."
CIERRE_DE_LA_FICHA = "¿Quieres que coordinemos una visita al departamento?"
COCHERA = "Te cuento que este departamento no tiene estacionamiento 🚗 ¿La cochera es indispensable para ti?"
VISITA = ("¡Perfecto, Ana! 😊 Con esto un asesor puede ayudarte mejor. ¿Quieres que coordinemos una visita para que "
          "conozcas el departamento?")
REGISTRADA = ("¡Excelente, Ana! 🙌 Registré tu solicitud de visita. Un asesor de CREENZIA Inversiones te escribirá "
              "para coordinar el día y la hora.")


def guion_completo():
    return ModeloFalso(
        [llamada("guardar_dato_del_lead", campo="nombre", valor="Ana", cita="soy Ana"),
         llamada("enviar_ficha", referencia=REF), responder(BIENVENIDA)],
        [responder(COCHERA, "estacionamiento")],
        [llamada("guardar_dato_del_lead", campo="se_adapta", valor="si", cita="me gusta"),
         llamada("guardar_dato_del_lead", campo="plazo", valor="1_3_meses", cita="dentro de 2 meses"),
         llamada("guardar_dato_del_lead", campo="forma_pago", valor="credito_hipotecario",
                 cita="pagaría con crédito hipotecario"),
         responder(VISITA)],
        [llamada("registrar_visita", referencia=REF, preferencia="el sábado en la mañana"), responder(REGISTRADA)],
        [responder("¡Gracias a ti, Ana! 😊")],
        modelos.ErrorDelModelo("anthropic: HTTP 529 overloaded_error", 529, True),
    )


class ConversacionCompletaTest(unittest.TestCase):
    """Un lead de la campaña, de la llegada por el anuncio a la visita registrada, y un turno de respaldo de la v1."""

    @classmethod
    def setUpClass(cls):
        cls.c = c = Conversacion(guion_completo())
        cls.turnos = []
        for texto, referral in (("Hola, vi el anuncio, soy Ana", ANUNCIO),
                                ("¿Tiene cochera?", None),
                                ("No es indispensable, me gusta. Lo quiero para dentro de 2 meses y pagaría con "
                                 "crédito hipotecario", None),
                                ("Sí, el sábado en la mañana", None),
                                ("Gracias", None),
                                ("¿A qué hora sería?", None)):
            cls.turnos.append((c.escribir(texto, referral=referral), copy.deepcopy(c.ultimo),
                               copy.deepcopy(c.supabase.session)))

    def turno(self, n):
        return self.turnos[n]

    def test_1_llega_por_el_anuncio_ficha_fotos_y_la_pregunta_al_final(self):
        (cliente, asesor), commit, sesion = self.turno(0)
        self.assertEqual(asesor, [])
        primero = cliente[0]
        self.assertTrue(primero.startswith(BIENVENIDA + "\n\n🏠"))
        self.assertIn("💰 PRECIO DE VENTA: S/ 285,000", primero)
        self.assertNotIn(CIERRE_DE_LA_FICHA, primero)
        self.assertNotIn("Ref.", primero)
        self.assertEqual(cliente[1:6], ["[foto]"] * 5)
        self.assertEqual(cliente[-1], CIERRE_DE_LA_FICHA, "la pregunta de la ficha llega después de las fotos")
        self.assertEqual(len(self.c.inventario.enviadas), 5, "las fotos quedan registradas como enviadas (v1)")
        guardado = commit["p_outbound"]["content"]
        self.assertTrue(guardado.endswith(CIERRE_DE_LA_FICHA))
        self.assertEqual(guardado.count(f"Ref. {REF}"), 1)
        self.assertEqual(commit["p_inbound"]["content"], "Hola, vi el anuncio, soy Ana")
        traza = commit["p_inbound"]["extraction"]["agente"]
        self.assertEqual((commit["p_inbound"]["extraction"]["intent"], traza["origen"]), ("agente", "agente"))
        self.assertEqual([e["tipo"] for e in traza["escrituras"]], ["guardar_dato", "enviar_ficha"])
        self.assertEqual(traza["modelo"], "claude-haiku-5-5")
        self.assertGreater(traza["costo"], 0)
        self.assertEqual(sesion["stage"], "property_detail")
        self.assertEqual(sesion["state"]["customer_name"], "Ana")
        self.assertEqual(sesion["state"]["campaign"], {"ref": REF, "step": "fit"})
        self.assertEqual(sesion["state"]["agente"]["campana"], REF)
        self.assertEqual(len(sesion["state"]["agente"]["fotos_enviadas"][REF]), 5)
        self.assertEqual(criterios(commit)["districts"], ["Chorrillos"])
        self.assertEqual(criterios(commit)["bedrooms"], 3)
        self.assertNotIn("p_handoff", commit)
        self.assertIn("ficha enviada", sesion["summary"])

    def test_2_responde_lo_preguntado_con_el_historial(self):
        (cliente, _), commit, sesion = self.turno(1)
        self.assertEqual(cliente, [COCHERA])
        historial = self.c.modelo.recibido[1]
        self.assertEqual(historial[0], {"rol": "usuario", "texto": "Hola, vi el anuncio, soy Ana"})
        self.assertIn("Unidad en foco: " + REF, historial[-1]["texto"])
        self.assertTrue(historial[-1]["texto"].endswith("¿Tiene cochera?"))
        self.assertEqual(sesion["stage"], "property_detail")
        self.assertEqual(sesion["state"]["agente"]["dicho"].count("estacionamiento"), 1)

    def test_3_el_plazo_y_el_pago_quedan_en_la_busqueda_del_crm(self):
        (cliente, _), commit, sesion = self.turno(2)
        self.assertEqual(cliente, [VISITA])
        c = criterios(commit)
        self.assertEqual((c["purchase_timeline"], c["payment_method"], c["credit_status"]),
                         ("en 1 a 3 meses", "credito", "por_evaluar"))
        self.assertEqual(commit["p_profile"]["conversation"]["qualification"]["cuando"],
                         {"purchase_timeline": "en 1 a 3 meses"})
        self.assertEqual(sesion["state"]["campaign"], {"ref": REF, "step": "after"})
        lead = sesion["state"]["agente"]["lead"]
        self.assertEqual((lead["plazo"]["cita"], lead["forma_pago"]["valor"]),
                         ("dentro de 2 meses", "credito_hipotecario"))

    def test_4_la_visita_se_registra_en_el_mismo_commit_y_se_avisa_al_asesor(self):
        (cliente, asesor), commit, sesion = self.turno(3)
        self.assertEqual(cliente, [REGISTRADA])
        self.assertEqual(sesion["stage"], "handoff")
        solicitud = commit["p_handoff"]
        self.assertEqual((solicitud["request_type"], solicitud["property_reference"]), ("visit", REF))
        self.assertEqual((solicitud["callback_consent"], solicitud["contact_preference"]), (False, None))
        self.assertEqual(solicitud["criteria_snapshot"]["detalle"], "Prefiere: el sábado en la mañana")
        self.assertEqual(solicitud["criteria_snapshot"]["purchase_timeline"], "en 1 a 3 meses")
        self.assertEqual(commit["p_profile"]["status"], "pendiente_asesor")
        self.assertEqual(len(asesor), 1)
        nota = asesor[0]
        self.assertIn("Nota CRM – Ana", nota)
        self.assertIn("Detalle: Prefiere: el sábado en la mañana", nota)
        self.assertIn(f"({REF})", nota)
        self.assertIn("Dirección: Jr. Ficticio 123", nota)
        self.assertIn("Cuándo: en 1 a 3 meses", nota)
        self.assertIn("visita registrada (Prefiere: el sábado en la mañana)", sesion["summary"])

    def test_5_tras_la_visita_no_se_duplica_la_solicitud_ni_el_aviso(self):
        (cliente, asesor), commit, sesion = self.turno(4)
        self.assertEqual(cliente, ["¡Gracias a ti, Ana! 😊"])
        self.assertNotIn("p_handoff", commit)
        self.assertEqual(asesor, [])
        self.assertEqual(sesion["stage"], "handoff")
        self.assertEqual(len(self.c.supabase.handoffs), 1)

    def test_6_si_el_modelo_falla_responde_la_v1_y_la_memoria_del_agente_sigue(self):
        (cliente, asesor), commit, sesion = self.turno(5)
        self.assertEqual(len(cliente), 1)
        self.assertNotIn(cliente[0], (COCHERA, VISITA, REGISTRADA))
        self.assertEqual(asesor, [])
        extraccion = commit["p_inbound"]["extraction"]
        self.assertNotEqual(extraccion.get("intent"), "agente")
        self.assertEqual((extraccion["_agente"]["origen"], extraccion["_agente"]["motivo"]), ("v1", "error_modelo"))
        self.assertEqual(sesion["state"]["agente"]["visitas"], [REF], "la memoria del agente sobrevive al turno de la v1")
        self.assertEqual(sesion["state"]["agente"]["turnos"], 5)
        self.assertEqual(self.c.observaciones, 1, "solo el turno de respaldo llamó a OpenAI")
        self.assertEqual(len(self.c.supabase.handoffs), 1)

    def test_nunca_sale_un_dato_interno_de_la_tarjeta(self):
        from test_agente import INTERNO
        todo = json.dumps([t[0] for t in self.turnos], ensure_ascii=False)
        for interno in INTERNO:
            self.assertNotIn(interno, todo)


# =============================================================================== quién atiende
SALUDO = "¡Hola! 😊 Soy Cecilia, asistente virtual de CREENZIA Inversiones. ¿Me dices tu nombre?"
class EnrutamientoTest(unittest.TestCase):
    def primer_mensaje(self, modo="campana", porcentaje=None, inventario=None, referral=ANUNCIO,
                       texto="Hola, vi el anuncio, soy Ana"):
        modelo = ModeloFalso([responder(SALUDO)])
        c = Conversacion(modelo, modo=modo, porcentaje=porcentaje, inventario=inventario)
        cliente, _ = c.escribir(texto, ia=banco.ia("new_search", "", districts=["Chorrillos"], bedrooms=3),
                                referral=referral)
        return c, modelo, cliente

    def test_off_y_sombra_no_llaman_al_modelo(self):
        for modo in ("off", "sombra"):
            with self.subTest(modo=modo):
                c, modelo, _ = self.primer_mensaje(modo)
                self.assertEqual(modelo.recibido, [])
                self.assertNotEqual(c.ultimo["p_inbound"]["extraction"].get("intent"), "agente")
                self.assertNotIn("_agente", c.ultimo["p_inbound"]["extraction"])

    def test_campana_y_on_atienden_al_lead_del_anuncio(self):
        for modo in ("campana", "on"):
            with self.subTest(modo=modo):
                c, modelo, cliente = self.primer_mensaje(modo)
                self.assertEqual(len(modelo.recibido), 1)
                self.assertEqual(cliente, [SALUDO])
                self.assertEqual(c.estado["campaign"]["ref"], REF)

    def test_el_anuncio_se_reconoce_por_la_tabla_aunque_el_texto_no_diga_nada(self):
        c, modelo, _ = self.primer_mensaje(referral={"source_id": "ad-prueba-1", "headline": "", "body": ""},
                                           texto="Hola")
        self.assertEqual(len(modelo.recibido), 1)
        self.assertEqual(c.estado["agente"]["unidad_en_foco"], REF)

    def test_sin_campana_activa_responde_la_v1(self):
        c, modelo, _ = self.primer_mensaje(inventario=InventarioDeCampana(campanas=()))
        self.assertEqual(modelo.recibido, [])
        self.assertNotIn("agente", c.estado)

    def test_ab_por_telefono(self):
        c, modelo, _ = self.primer_mensaje(porcentaje=0)
        self.assertEqual(modelo.recibido, [], "fuera del grupo del agente: responde la v1")
        self.assertIn("Soy Cecilia", " ".join(t for t in [c.ultimo["p_outbound"]["content"]]))
        c, modelo, _ = self.primer_mensaje(porcentaje="100%")
        self.assertEqual(len(modelo.recibido), 1)

    def test_con_el_bot_pausado_no_responde_nadie(self):
        modelo = ModeloFalso([responder(SALUDO)])
        c = Conversacion(modelo)
        c.pausado = True
        with mock.patch.object(app, "save_paused_inbound") as guardado:
            cliente, asesor = c.escribir("Hola, vi el anuncio, soy Ana", referral=ANUNCIO)
        self.assertEqual((cliente, asesor), ([], []))
        self.assertEqual((modelo.recibido, c.supabase.commits, c.observaciones), ([], [], 0))
        guardado.assert_called_once()

    def test_sin_modelo_responde_la_v1_sin_leer_el_historial(self):
        c = Conversacion(None)
        with mock.patch.object(Supabase, "historial", side_effect=AssertionError("no debe leerse")):
            cliente, _ = c.escribir("Hola, vi el anuncio, soy Ana", referral=ANUNCIO)
        self.assertTrue(cliente)
        self.assertEqual(c.ultimo["p_inbound"]["extraction"]["_agente"], {"origen": "v1", "motivo": "sin_modelo"})

    def test_un_lead_de_la_v1_a_mitad_del_guion_no_repite_lo_que_ya_respondio(self):
        """Al encender campana, el lead que iba por el paso del pago sigue ahí: el agente no vuelve a preguntar el
        plazo ni si se adapta."""
        s = Supabase()
        s.session = {"stage": "property_detail", "summary": "", "state": {
            "active_search_id": "b1", "customer_name": "Ana", "campaign": {"ref": REF, "step": "payment"}}}
        s.searches["b1"] = {"criteria": {"operation": "compra", "districts": ["Chorrillos"],
                                         "purchase_timeline": "en unos meses"}}
        s.mensajes = [{"direction": "outbound", "content": "¿Para cuándo necesitas el departamento?"},
                      {"direction": "inbound", "content": "en unos meses"},
                      {"direction": "outbound", "content": "Perfecto 👍 ¿Lo comprarías con crédito o al contado?"}]
        modelo = ModeloFalso([llamada("guardar_dato_del_lead", campo="forma_pago", valor="contado", cita="al contado"),
                              responder(VISITA)])
        c = Conversacion(modelo, supabase=s)
        cliente, _ = c.escribir("al contado")
        self.assertEqual(cliente, [VISITA])
        contexto = modelo.recibido[0][-1]["texto"]
        self.assertIn("¿se adapta?: ya lo dijo", contexto)
        self.assertIn("plazo: ya lo dijo", contexto)
        self.assertEqual(c.estado["campaign"], {"ref": REF, "step": "after"})
        c_ = criterios(c.ultimo)
        self.assertEqual((c_["purchase_timeline"], c_["payment_method"]), ("en unos meses", "contado"))
        self.assertEqual(c.ultimo["p_search"]["search_id"], "b1", "sigue la misma búsqueda")


# =============================================================================== derivaciones y cierres
class DerivacionTest(unittest.TestCase):
    def un_turno(self, pasos, texto, previo=None):
        s = Supabase()
        if previo:
            s.session = previo
        c = Conversacion(ModeloFalso(*pasos), supabase=s)
        cliente, asesor = c.escribir(texto, referral=None if previo else ANUNCIO)
        return c, cliente, asesor

    def test_una_llamada_solo_con_el_pedido_del_cliente(self):
        pasos = [[llamada("derivar_a_asesor", tipo="llamada", motivo="quiere hablar por teléfono"),
                  responder("Listo 😊 Registré tu solicitud: un asesor de CREENZIA Inversiones se comunicará contigo.")]]
        c, _, asesor = self.un_turno(pasos, "Prefiero que me llamen, por favor")
        solicitud = c.ultimo["p_handoff"]
        self.assertEqual((solicitud["request_type"], solicitud["callback_consent"], solicitud["contact_preference"]),
                         ("callback", True, "phone_call"))
        self.assertEqual(solicitud["property_reference"], REF)
        self.assertEqual(len(asesor), 1)
        c, _, _ = self.un_turno(copy.deepcopy(pasos), "Quiero hablar con un asesor")
        self.assertEqual((c.ultimo["p_handoff"]["request_type"], c.ultimo["p_handoff"]["callback_consent"]),
                         ("advisor", False))

    def test_no_le_interesa_cierra_sin_seguimiento(self):
        pasos = [[llamada("cerrar_conversacion", motivo="no_le_interesa"),
                  responder("Entiendo. Gracias por escribirnos 😊")]]
        c, cliente, asesor = self.un_turno(pasos, "No me interesa, gracias")
        self.assertEqual(cliente, ["Entiendo. Gracias por escribirnos 😊"])
        self.assertEqual(c.supabase.session["stage"], "awaiting_customer")
        self.assertNotIn("campaign", c.estado, "guion terminado: sin seguimiento de campaña")
        self.assertEqual(c.estado["agente"]["cerrada"], "no_le_interesa")
        self.assertEqual(asesor, [])

    def test_si_vuelve_tras_el_cierre_lo_atiende_el_agente_sin_reabrir_seguimientos(self):
        pasos = [[llamada("cerrar_conversacion", motivo="lo_pensara"), responder("Claro, tómate tu tiempo 😊")],
                 [responder("¡Hola de nuevo! 😊 ¿Qué te gustaría saber del departamento?")]]
        s = Supabase()
        c = Conversacion(ModeloFalso(*pasos), supabase=s)
        c.escribir("Lo voy a pensar", referral=ANUNCIO)
        self.assertEqual(s.session["stage"], "awaiting_customer")
        cliente, _ = c.escribir("Hola otra vez")
        self.assertEqual(cliente, ["¡Hola de nuevo! 😊 ¿Qué te gustaría saber del departamento?"])
        self.assertEqual(s.session["stage"], "awaiting_customer")
        self.assertEqual(len(c.modelo.recibido), 2)


# =============================================================================== respaldo
class RespaldoTest(unittest.TestCase):
    def test_un_error_al_armar_el_turno_lo_responde_la_v1_sin_escrituras(self):
        c = Conversacion(ModeloFalso([responder("¡Hola! 😊")]))
        with self.assertLogs("arenz", level="WARNING") as registro, \
                mock.patch.object(app, "agent_turn_plan", side_effect=KeyError("x")):
            cliente, _ = c.escribir("Hola, vi el anuncio", referral=ANUNCIO)
        self.assertTrue(cliente)
        self.assertNotIn("agente", c.estado)
        self.assertEqual(c.ultimo["p_inbound"]["extraction"]["_agente"]["motivo"], "adaptacion")
        self.assertTrue(any("could not be adapted" in r for r in registro.output))

    def test_sin_historial_responde_la_v1(self):
        c = Conversacion(ModeloFalso([responder("¡Hola! 😊")]))
        with mock.patch.object(Supabase, "historial", return_value=None):
            cliente, _ = c.escribir("Hola, vi el anuncio", referral=ANUNCIO)
        self.assertTrue(cliente)
        self.assertEqual(c.modelo.recibido, [])
        self.assertEqual(c.ultimo["p_inbound"]["extraction"]["_agente"], {"origen": "v1", "motivo": "sin_historial"})

    def test_las_guardas_fallan_dos_veces_responde_la_v1(self):
        c = Conversacion(ModeloFalso([responder("Está libre de hipoteca 😊")], [responder("No tiene cargas 😊")]))
        cliente, _ = c.escribir("¿Tiene hipoteca?", referral=ANUNCIO)
        self.assertNotIn("Está libre de hipoteca 😊", cliente)
        self.assertNotIn("No tiene cargas 😊", cliente)
        self.assertEqual(c.ultimo["p_inbound"]["extraction"]["_agente"]["motivo"], "guardas")
        self.assertNotIn("agente", c.estado)


class Lento:
    """Un modelo que tarda: la v1 se prepara en paralelo."""
    modelo = "claude-haiku-5-5"

    def __init__(self, segundos, respuesta):
        self.segundos, self.interno = segundos, ModeloFalso([respuesta])
        self.recibido = self.interno.recibido

    def responder(self, *args, **kwargs):
        time.sleep(self.segundos)
        return self.interno.responder(*args, **kwargs)


class TiempoTest(unittest.TestCase):
    def test_un_agente_lento_prepara_la_v1_en_paralelo_y_responde_igual(self):
        c = Conversacion(Lento(0.3, responder(SALUDO)))
        with mock.patch.object(app, "AGENT_HEDGE_SECONDS", 0.05):
            cliente, _ = c.escribir("Hola, vi el anuncio, soy Ana", referral=ANUNCIO)
        self.assertEqual(cliente, [SALUDO])
        self.assertEqual(c.observaciones, 1, "la observación de la v1 se preparó por si acaso")
        self.assertEqual(c.ultimo["p_inbound"]["extraction"]["intent"], "agente")

    def test_un_agente_que_no_termina_lo_reemplaza_la_v1(self):
        c = Conversacion(Lento(1.0, responder("tarde")))
        with mock.patch.object(app, "AGENT_HEDGE_SECONDS", 0.05), mock.patch.object(app, "AGENT_TURN_SECONDS", 0.2), \
                self.assertLogs("arenz", level="WARNING"):
            cliente, _ = c.escribir("Hola, vi el anuncio, soy Ana", referral=ANUNCIO)
        self.assertNotIn("tarde", cliente)
        self.assertTrue(cliente)
        self.assertEqual(c.observaciones, 1)
        self.assertEqual(c.ultimo["p_inbound"]["extraction"]["_agente"]["motivo"], "fallo_del_agente")


# =============================================================================== agente/campana.py
def resultado(mensaje, ficha=None, fotos=0, escrituras=()):
    return bucle.Resultado(origen="agente", mensaje=mensaje, ficha=ficha,
                           fotos=[{"reference": REF, "url": f"https://fotos.test/{i}.jpg"} for i in range(fotos)],
                           escrituras=list(escrituras), modelo="claude-haiku-5-5", llamadas=1,
                           uso=[{"modelo": "claude-haiku-5-5", "entrada": 1, "cache_leida": 0, "cache_escrita": 0,
                                 "salida": 1}], costo=0.001, segundos=1.2)


class PlanTest(unittest.TestCase):
    def test_la_pregunta_va_despues_de_las_fotos(self):
        plan = campana.plan(resultado("Te comparto la ficha 😊 ¿Se adapta a lo que buscas? 🏡", "FICHA", fotos=2), "\nRef. X")
        self.assertEqual(plan["text"], "Te comparto la ficha 😊\n\nFICHA")
        self.assertEqual(plan["photos"][-1]["caption"], "¿Se adapta a lo que buscas? 🏡")
        self.assertNotIn("caption", plan["photos"][0])
        self.assertEqual(plan["stored"], "Te comparto la ficha 😊\n\nFICHA\n\n¿Se adapta a lo que buscas? 🏡\nRef. X")

    def test_sin_fotos_la_pregunta_va_debajo_de_la_ficha(self):
        plan = campana.plan(resultado("Aquí tienes 😊 ¿Te gusta?", "FICHA"))
        self.assertEqual(plan["text"], "Aquí tienes 😊\n\nFICHA\n\n¿Te gusta?")
        self.assertEqual(plan["photos"], [])

    def test_un_mensaje_solo_no_se_toca(self):
        plan = campana.plan(resultado("No tiene estacionamiento 🚗 ¿Es indispensable?"))
        self.assertEqual(plan, {"text": "No tiene estacionamiento 🚗 ¿Es indispensable?",
                                "stored": "No tiene estacionamiento 🚗 ¿Es indispensable?", "photos": []})

    def test_la_pregunta_de_cierre_de_la_ficha_va_despues_de_las_fotos(self):
        ficha = "🏠 FICHA\n\n¿Quieres que coordinemos una visita al departamento?\n\nRef. X\n\n⚠️ Aviso"
        plan = campana.plan(resultado("Te comparto la información 😊", ficha, fotos=2), "\nRef. X")
        self.assertEqual(plan["text"], "Te comparto la información 😊\n\n🏠 FICHA\n\nRef. X\n\n⚠️ Aviso")
        self.assertEqual(plan["photos"][-1]["caption"], "¿Quieres que coordinemos una visita al departamento?")
        self.assertTrue(plan["stored"].endswith("⚠️ Aviso\n\n¿Quieres que coordinemos una visita al departamento?"))
        sin_fotos = campana.plan(resultado("Te comparto la información 😊", ficha), "\nRef. X")
        self.assertEqual(sin_fotos["text"], "Te comparto la información 😊\n\n" + ficha)
        self.assertEqual(sin_fotos["stored"], sin_fotos["text"])

    def test_solo_fotos_con_la_pregunta(self):
        plan = campana.plan(resultado("¿Quieres coordinar una visita?", fotos=1))
        self.assertEqual(plan["text"], "")
        self.assertEqual(plan["photos"][0]["caption"], "¿Quieres coordinar una visita?")


class CriteriosTest(unittest.TestCase):
    def memoria(self, **lead):
        m = memoria.nueva()
        for campo, (valor, texto) in lead.items():
            if campo == "requisitos":
                m["lead"]["requisitos"] = [{"valor": v, "texto": v, "cita": v, "fuente": "cliente"} for v in valor]
            else:
                m["lead"][campo] = {"valor": valor, "texto": texto, "cita": texto, "fuente": "cliente"}
        return m

    def test_etiquetas_de_la_v1(self):
        m = self.memoria(plazo=("inmediato", "ya"), forma_pago=("mixto", "parte y parte"),
                         estado_credito=("sin_iniciar", "no he iniciado"))
        self.assertEqual(campana.criterios(m), {"purchase_timeline": "lo antes posible", "payment_method": "mixto",
                                                "credit_status": "por_evaluar"})

    def test_plazo_sin_etiqueta_con_las_palabras_del_cliente(self):
        m = self.memoria(plazo=("cuando venda mi casa", "cuando venda mi casa"))
        self.assertEqual(campana.criterios(m), {"purchase_timeline": "cuando venda mi casa"})

    def test_requisitos(self):
        m = self.memoria(requisitos=(["con cochera"], None))
        self.assertEqual(campana.criterios(m), {"parking_required": True})
        m = self.memoria(requisitos=(["no necesito cochera", "cerca al metro"], None))
        self.assertEqual(campana.criterios(m, {"preferences": ["vista exterior"]}),
                         {"parking_required": False, "preferences": ["vista exterior", "cerca al metro"]})

    def test_lo_que_vino_de_la_v1_no_se_reescribe(self):
        m = memoria.cargar({"campaign": {"ref": REF, "step": "after"}, "active_search_id": "b",
                            "searches": {"b": {"criteria": {"purchase_timeline": "en marzo", "payment_method": "credito"}}}})
        self.assertEqual(m["lead"]["plazo"]["texto"], "en marzo")
        self.assertEqual(m["lead"]["forma_pago"]["valor"], "credito_hipotecario")
        self.assertEqual(m["lead"]["se_adapta"]["valor"], "si")
        self.assertEqual(campana.criterios(m), {})
        self.assertEqual(memoria.paso_v1({**m, "lead": {**m["lead"], "nombre": {"valor": "Ana"}}}), "after")


class DerivacionUnitariaTest(unittest.TestCase):
    def test_la_visita_manda(self):
        acciones = [{"tipo": "derivar", "subtipo": "asesor", "motivo": "x", "referencia": REF},
                    {"tipo": "registrar_visita", "referencia": REF, "preferencia": "sin_preferencia"}]
        self.assertEqual(campana.derivacion(acciones, "sí"),
                         {"request_type": "visit", "property_reference": REF, "detalle": None})

    def test_llamada(self):
        accion = [{"tipo": "derivar", "subtipo": "llamada", "motivo": "pide llamada", "referencia": None}]
        for texto, tipo in (("llámenme por favor", "callback"), ("¿me pueden llamar?", "callback"),
                            ("prefiero una llamada", "callback"), ("no me llamen, escríbanme", "advisor"),
                            ("quiero un asesor", "advisor")):
            with self.subTest(texto=texto):
                self.assertEqual(campana.derivacion(accion, texto)["request_type"], tipo)

    def test_etapas(self):
        m = memoria.nueva()
        self.assertEqual(campana.etapa(m, None), "qualification")
        self.assertEqual(campana.etapa({**m, "unidad_en_foco": REF}, None), "property_detail")
        self.assertEqual(campana.etapa({**m, "unidad_en_foco": REF}, None, "handoff"), "handoff")
        self.assertEqual(campana.etapa({**m, "cerrada": "lo_pensara"}, None, "handoff"), "awaiting_customer")
        self.assertEqual(campana.etapa({**m, "cerrada": "no_contactar"}, None), "do_not_contact")
        self.assertEqual(campana.etapa({**m, "cerrada": "no_le_interesa"}, None), "awaiting_customer")
        self.assertEqual(campana.etapa({**m, "cerrada": "no_le_interesa"}, {"request_type": "visit"}), "handoff")

    def test_la_traza_no_lleva_lo_que_escribio_el_cliente(self):
        r = resultado("Hola", escrituras=[{"tipo": "guardar_dato", "campo": "plazo", "valor": "inmediato",
                                           "texto": "ya mismo", "cita": "lo quiero ya mismo"}])
        traza = campana.traza(r)
        self.assertEqual(traza["escrituras"], [{"tipo": "guardar_dato", "campo": "plazo"}])
        self.assertNotIn("ya mismo", json.dumps(traza, ensure_ascii=False))
        self.assertNotIn("Hola", json.dumps(traza, ensure_ascii=False))


class GrupoTest(unittest.TestCase):
    def test_porcentaje(self):
        for valor, esperado in (("", 100), ("50", 50), ("50%", 50), (" 33,5 ", 33.5), ("abc", 100), ("-5", 0),
                                ("150", 100), ("0", 0)):
            with self.subTest(valor=valor):
                self.assertEqual(campana.porcentaje(valor), esperado)

    def test_reparto_estable(self):
        telefonos = [f"519{n:08d}" for n in range(2000)]
        dentro = [t for t in telefonos if campana.en_el_grupo(t, 50)]
        self.assertTrue(0.45 < len(dentro) / len(telefonos) < 0.55)
        self.assertEqual(dentro, [t for t in telefonos if campana.en_el_grupo(t, 50)])
        self.assertTrue(all(campana.en_el_grupo(t, 100) for t in telefonos[:50]))
        self.assertFalse(any(campana.en_el_grupo(t, 0) for t in telefonos[:50]))


class InventarioDelClienteTest(unittest.TestCase):
    def test_no_cuenta_como_nuevas_las_fotos_que_ya_vio(self):
        inventario = InventarioDeCampana()
        todas = inventario.photos_for_reference(REF, limit=50)
        inventario.enviadas.update(todas[:3])
        vista = campana.InventarioDelCliente(inventario, TELEFONO)
        self.assertEqual(vista.photos_for_reference(REF, limit=50), todas[3:])
        self.assertEqual(vista.unit_item(REF_FUTURA)["delivery"], "futura")
        with mock.patch.object(inventario, "sent_media", side_effect=requests.ConnectionError("x")):
            self.assertEqual(vista.photos_for_reference(REF, limit=50), todas)


# =============================================================================== piezas de app.py
class PiezasTest(unittest.TestCase):
    def test_la_tabla_anuncio_unidad_falla_en_silencio(self):
        store = app.InventoryStore("https://supabase.prueba", "k")
        with mock.patch.object(app.requests, "get", side_effect=requests.ConnectionError("x")), \
                self.assertLogs("arenz", level="WARNING"):
            self.assertIsNone(store.unit_for_ad("ad-1"))
        self.assertIsNone(store.unit_for_ad(""))

    def test_ad_unit_row_prefiere_la_tabla(self):
        inventario = InventarioDeCampana()
        fila = app.ad_unit_row(inventario, {"source_id": "ad-prueba-1", "headline": "Casa en Surco", "body": ""})
        self.assertEqual(fila["public_reference"], REF)

    def test_el_detalle_va_al_registro_y_al_aviso(self):
        solicitud = {"request_type": "visit", "property_reference": REF, "detalle": "Prefiere: el sábado"}
        fila = app._handoff_payload(TELEFONO, solicitud, "b1", {"operation": "compra"})
        self.assertEqual(fila["criteria_snapshot"], {"operation": "compra", "detalle": "Prefiere: el sábado"})
        self.assertNotIn("detalle", fila)
        nota = advisor_notify.advisor_text(TELEFONO, solicitud, {}, "el sábado", "Ana")
        self.assertIn("Detalle: Prefiere: el sábado", nota)
        sin = advisor_notify.advisor_text(TELEFONO, {"request_type": "advisor", "property_reference": None}, {}, "x")
        self.assertNotIn("Detalle:", sin)

    def test_un_turno_de_la_v1_conserva_la_memoria_del_agente(self):
        s = Supabase()
        previo = {"stage": "property_detail", "state": {"agente": {"version": 1, "campana": REF}, "customer_name": "Ana"}}
        app.commit_consistent_turn(s, "t", TELEFONO, "m1", "hola", "respuesta", {}, {}, "property_detail", "",
                                   previo, {"active_search_id": None})
        self.assertEqual(s.session["state"]["agente"], {"version": 1, "campana": REF})

    def test_handoff_explicito_none_no_registra_nada(self):
        s = Supabase()
        app.commit_consistent_turn(s, "t", TELEFONO, "m1", "quiero visitar", "ok", {}, {}, "handoff", "", None,
                                   {"active_search_id": None}, handoff=None)
        self.assertEqual(s.handoffs, [])

    def test_el_sql_tiene_lo_que_usa_el_codigo(self):
        texto = SQL.read_text(encoding="utf-8")
        self.assertIn("create table if not exists public.crm_ad_units (", texto)
        for columna in ("source_id text primary key", "public_reference text not null", "active boolean"):
            self.assertIn(columna, texto)
        self.assertIn("alter table public.crm_ad_units enable row level security", texto)
        self.assertIn("revoke all on table public.crm_ad_units from anon, authenticated", texto)
        self.assertIn("revoke all on function public.agente_costo_openai(jsonb) from public, anon, authenticated", texto)
        for vista in ("agente_campana_turnos", "agente_campana_leads", "agente_campana_semanal",
                      "agente_campana_turnos_semanal"):
            self.assertIn(f"create or replace view public.{vista} with (security_invoker = true)", texto)
            self.assertIn(f"revoke all on table public.{vista} from anon, authenticated", texto)
        self.assertIsNone(re.search(r"\bgrant\b[^;]*\b(anon|authenticated)\b", texto))


if __name__ == "__main__":
    unittest.main()
