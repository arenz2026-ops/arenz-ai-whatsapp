"""Conversaciones reales de leads de anuncio, repetidas por /webhook con la memoria de sesión entre mensajes.

Los casos del banco prueban un turno; aquí se prueba la conversación entera, como la vive el cliente.
02/12 (…9728): el anuncio llegó sin etiqueta de Meta; el bot pidió el nombre y el presupuesto, y a "Costo,
antigüedad" respondió que lo confirmaba un asesor. Un asesor tuvo que responder a mano.
"""
import json
import os
import unittest
import uuid
from unittest import mock

os.environ.setdefault("VERIFY_TOKEN", "t"); os.environ.setdefault("WHATSAPP_TOKEN", "t")
os.environ.setdefault("PHONE_NUMBER_ID", "1"); os.environ.setdefault("APP_SECRET", "s")

import app  # noqa: E402
import banco_conversaciones as banco  # noqa: E402

ANUNCIO = "Hola, vengo del anuncio del depa de 3 dormitorios en Chorrillos"


class Memoria:
    """Lo que guardan conversation_sessions y conversation_searches, en memoria."""

    url, headers = "https://x.supabase.co", {"apikey": "k"}

    def __init__(self):
        self.session, self.searches = None, {}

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
        self.session = payload["p_session"]
        if payload["p_search"]["search_id"]:
            self.searches[payload["p_search"]["search_id"]] = payload["p_search"]["state"]
        return {"status": "committed"}

    def photo_batch_create(self, *args):
        return True

    def photo_batch_delivered(self, *args):
        return []

    def __getattr__(self, name):
        return mock.Mock()


def conversar(turnos, modo, referral=None):
    """[(texto del cliente, observación de la IA)] -> [(texto, [mensajes del bot])]."""
    memoria, inventario, enviados, salida = Memoria(), banco.InventarioFalso(), [], []

    def graph(payload):
        enviados.append(payload)
        respuesta = mock.Mock(status_code=200)
        respuesta.json.return_value = {"messages": [{"id": f"wamid.{len(enviados)}"}]}
        return respuesta
    with mock.patch.dict(os.environ, {"CONVERSACION_IA": modo}), mock.patch.object(app, "OPENAI_API_KEY", "k"), \
            mock.patch.object(app, "get_conversation_memory_store", return_value=memoria), \
            mock.patch.object(app, "get_inventory_store", return_value=inventario), \
            mock.patch.object(app, "crm_bot_paused", return_value=False), \
            mock.patch.object(app, "valid_meta_signature", return_value=True), \
            mock.patch.object(app, "post_graph_message", graph), \
            mock.patch.object(app.requests, "post", side_effect=app.requests.ConnectionError("sin red")):
        for n, (texto, observacion) in enumerate(turnos):
            observacion = {**observacion, "respuesta_cliente": banco.clasificacion("otra")}
            mensaje = {"id": f"wamid.{uuid.uuid4().hex}", "from": banco.TELEFONO, "type": "text", "text": {"body": texto}}
            if n == 0 and referral:
                mensaje["referral"] = referral
            antes = len(enviados)
            with mock.patch.object(app, "post_openai_response", banco.OpenAIFalso(observacion)):
                app.app.test_client().post("/webhook", json={"object": "whatsapp_business_account", "entry": [
                    {"changes": [{"value": {"messages": [mensaje]}}]}]})
            bot = [p.get("text", {}).get("body") or (p.get("image", {}).get("caption") or "[foto]") for p in enviados[antes:]]
            salida.append((texto, bot))
    return salida


TURNOS_9728 = [
    (ANUNCIO, banco.ia("new_search", "", districts=["Chorrillos"], bedrooms=3)),
    ("Costo,antigüedad", banco.ia("general_question", "Mayli, los detalles como costo y antigüedad los confirma un asesor 😊")),
    ("En qué parte de Chorrillos queda?", banco.ia("general_question", "")),
]


class LeadDeAnuncioTest(unittest.TestCase):
    def revisar(self, salida):
        (_, ficha), (_, costo), (_, ubicacion) = salida
        primero = "\n".join(ficha)
        self.assertIn("UNIVERSO, CHORRILLOS", primero)
        self.assertNotIn("presupuesto", primero)
        self.assertNotIn("tu nombre", primero)
        self.assertTrue(any("fotos más" in m for m in ficha), "la foto de portada con la oferta de más fotos")
        costo = "\n".join(costo)
        self.assertIn("S/ 295,000", costo)
        self.assertNotIn("confirma un asesor", costo.split("antigüedad")[0])
        self.assertNotIn("presupuesto", costo)
        ubicacion = "\n".join(ubicacion)
        self.assertIn("Jr. Los Pinos 450", ubicacion)
        self.assertNotIn("no tengo la dirección", ubicacion)
        self.assertNotIn("qué zona", ubicacion)

    def test_anuncio_sin_etiqueta_de_meta(self):
        for modo in ("on", "off"):
            with self.subTest(modo=modo):
                self.revisar(conversar(TURNOS_9728, modo))

    def test_anuncio_con_etiqueta_de_meta(self):
        for modo in ("on", "off"):
            with self.subTest(modo=modo):
                self.revisar(conversar(TURNOS_9728, modo, referral=banco.ANUNCIO_UNIVERSO_2))

    def test_sin_anuncios_conocidos_sigue_calificando(self):
        """Si el bot no puede saber qué unidad es, pregunta; nunca muestra una unidad al azar."""
        with mock.patch.object(banco.InventarioFalso, "recent_ads", return_value=[]):
            salida = conversar(TURNOS_9728[:1], "on")
        self.assertNotIn("DEPARTAMENTO EN VENTA", "\n".join(salida[0][1]))


class ConversacionConElAnuncioTest(unittest.TestCase):
    """02/12: el lead ya vio el anuncio (A1, A2, A3 del Universo); el bot conversa con esa información y no le pregunta
    nada que el anuncio ya responde."""
    TURNOS = [(ANUNCIO, banco.ia("new_search", "", districts=["Chorrillos"], bedrooms=3)),
              ("¿Cuánto es el mantenimiento?", banco.ia("general_question", "")),
              ("Acepta bono mivivienda? Yo tengo mi AFP", banco.ia("general_question", "")),
              ("Viene amoblado?", banco.ia("general_question", "")),
              ("Y que hay cerca?", banco.ia("general_question", ""))]

    def test_conversacion_de_un_lead_del_anuncio(self):
        for modo in ("on", "off"):
            with self.subTest(modo=modo):
                (_, ficha), (_, mantenimiento), (_, bono), (_, amoblado), (_, cerca) = conversar(self.TURNOS, modo)
                self.assertIn("amoblado virtual referencial", "\n".join(ficha[1:]), "aviso junto a las fotos")
                self.assertIn("S/ 190", mantenimiento[0])
                self.assertNotIn("295,000", mantenimiento[0], "el mantenimiento no es el precio")
                self.assertIn("Bono MiVivienda", bono[0])
                self.assertIn("amoblado virtual referencial", amoblado[0])
                self.assertIn("Av. Los Faisanes", cerca[0])
                todo = "\n".join(m for _, bot in conversar(self.TURNOS, modo) for m in bot)
                for pregunta in ("presupuesto", "tu nombre", "cómo piensas pagarlo", "para cuándo", "qué zona"):
                    self.assertNotIn(pregunta, todo)
                self.assertIn("coordinemos una visita", todo)

    def test_las_lineas_del_anuncio(self):
        with mock.patch.object(app, "get_inventory_store", return_value=banco.InventarioFalso()):
            lineas = app.unit_ad_lines("C2-D5ACE8F77103")
        self.assertFalse(any("285,000" in l for l in lineas), "el precio sale del inventario, no del anuncio")
        self.assertEqual(len([l for l in lineas if "Mantenimiento" in l]), 1, "sin repetir lo que dicen dos anuncios")
        self.assertIn("Zona de parrillas y vigilancia 24/7.", [app.ad_sentence(l) for l in lineas])

    def test_sin_anuncio_cargado_no_cambia_nada(self):
        with mock.patch.object(app, "get_inventory_store", return_value=banco.InventarioFalso()):
            self.assertIsNone(app.unit_facts_asked(banco.LIBERTADOR, "¿cuánto es el mantenimiento?"))

    def test_la_ia_recibe_el_anuncio(self):
        historia = banco.historial("property_detail", {"districts": ["Chorrillos"]}, ANUNCIO,
                                   "🏠 DEPARTAMENTO EN VENTA – UNIVERSO, CHORRILLOS\nRef. C2-D5ACE8F77103")
        with mock.patch.dict(os.environ, {"CONVERSACION_IA": "on"}), \
                mock.patch.object(app, "get_inventory_store", return_value=banco.InventarioFalso()):
            payload = app.build_observation_payload(historia, "¿El balcón da a la calle?")
        contexto = json.loads(payload["input"].split("Mensaje:")[0][len("Contexto: "):])
        self.assertIn("balcón", contexto["anuncio_que_vio_el_cliente"])
        self.assertIn("anuncio_que_vio_el_cliente", payload["instructions"])


class DatosDeLaTarjetaTest(unittest.TestCase):
    TARJETA = ("🔴**NÚMERO DE CONTACTO.**\n\n- Cristian Camones\n\nDATOS DEL EDIFICIO:\n\n🏢Antigüedad de 9 años.\n"
               "📍 **Dirección:** Dpto. C-407, Jr. Universo N°305, Urb. La Campiña - quinta zona, Chorrillos, Lima, Lima\n\n"
               "📍UBICACIÓN:  [https://maps.app.goo.gl/zN6Q2PyaYQ3rJQUa6](https://maps.app.goo.gl/zN6Q2PyaYQ3rJQUa6 \"x\")\n")
    UNIDAD = {"public": {"public_reference": "C2-D5ACE8F77103", "price_amount": 285000, "currency": "PEN"}}

    def responder(self, texto):
        with mock.patch.object(app, "project_card_text", return_value=self.TARJETA):
            return app.unit_facts_asked(self.UNIDAD, texto)

    def test_tarjeta_real_del_universo(self):
        self.assertEqual(self.responder("Costo,antigüedad"), "El precio es S/ 285,000. El edificio tiene 9 años de antigüedad.")
        ubicacion = self.responder("En qué parte de Chorrillos queda?")
        self.assertIn("Jr. Universo N°305", ubicacion)
        self.assertIn("https://maps.app.goo.gl/zN6Q2PyaYQ3rJQUa6", ubicacion)

    def test_nunca_datos_del_propietario(self):
        for texto in ("Costo,antigüedad", "¿dónde queda?", "¿cuánto cuesta y dónde está?"):
            self.assertNotIn("Camones", self.responder(texto) or "")

    def test_otras_preguntas_no_se_tocan(self):
        self.assertIsNone(self.responder("¿tiene cochera?"))


if __name__ == "__main__":
    unittest.main()
