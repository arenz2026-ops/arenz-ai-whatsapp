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
            observacion = {"respuesta_cliente": banco.clasificacion("otra"), **observacion}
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
                self.assertIn("No viene amoblado", amoblado[0])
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


UNIVERSO_EN_CAMPANA = mock.patch.object(banco.InventarioFalso, "campanas", frozenset({"C2-D5ACE8F77103"}))


class GuionDeCampanaTest(unittest.TestCase):
    """03/12, campaña del Universo (crm_ad_campaigns): nombre -> ficha y fotos, sin estacionamiento -> ¿se adapta? ->
    ¿para cuándo? -> ¿crédito o contado? -> visita. Solo para esta campaña; apagada, vuelve el flujo normal."""

    def conversar(self, turnos, modo):
        registros = []
        original = Memoria.commit_work

        def registrar(memoria, payload):
            registros.append(payload)
            return original(memoria, payload)
        with UNIVERSO_EN_CAMPANA, mock.patch.object(Memoria, "commit_work", registrar):
            return conversar(turnos, modo), registros

    def test_guion_completo(self):
        turnos = [(ANUNCIO, banco.ia("new_search", "", districts=["Chorrillos"], bedrooms=3)),
                  ("Mayli", banco.ia("confirmation", "")),
                  ("Viene amoblado?", banco.ia("general_question", "")),
                  ("Si, me interesa", banco.ia("confirmation", "")),
                  ("Lo antes posible", banco.ia("property_search", "")),
                  ("Con crédito hipotecario", banco.ia("property_search", "")),
                  ("Si", banco.ia("confirmation", "")),
                  ("Si, el sábado", banco.ia("confirmation", ""))]
        for modo in ("on", "off"):
            with self.subTest(modo=modo):
                salida, registros = self.conversar(turnos, modo)
                bot = ["\n".join(mensajes) for _, mensajes in salida]
                self.assertIn("¿me podrías indicar tu nombre?", bot[0])
                self.assertNotIn("DEPARTAMENTO EN VENTA", bot[0])
                self.assertIn("Mucho gusto, Mayli", bot[1])
                self.assertIn("DEPARTAMENTO EN VENTA – UNIVERSO", bot[1])
                self.assertIn("no tiene estacionamiento", bot[1])
                self.assertTrue(salida[1][1][-1].endswith(app.CAMPAIGN_FIT_QUESTION), "la pregunta va al final, tras las fotos")
                self.assertIn("No viene amoblado", bot[2])
                self.assertTrue(bot[2].endswith(app.CAMPAIGN_FIT_QUESTION), "responde y retoma la pregunta pendiente")
                self.assertIn(app.CAMPAIGN_TIMELINE_QUESTION, bot[3])
                self.assertIn(app.CAMPAIGN_PAYMENT_QUESTION, bot[4])
                self.assertIn("coordinemos una visita", bot[5])
                self.assertIn("Registré tu solicitud de visita al departamento", bot[6])
                self.assertIn("día y la hora", bot[7])
                todo = "\n".join(bot)
                self.assertNotIn("presupuesto", todo)
                self.assertNotIn("C2-", todo)
                visitas = [r["p_handoff"] for r in registros if r.get("p_handoff")]
                self.assertEqual([(v["request_type"], v["property_reference"]) for v in visitas], [("visit", "C2-D5ACE8F77103")])
                criterios = registros[-1]["p_search"]["state"]["criteria"]
                self.assertEqual((criterios["purchase_timeline"], criterios["payment_method"]), ("Lo antes posible", "credito"))
                self.assertEqual(registros[-1]["p_session"]["state"]["customer_name"], "Mayli")

    def test_acepta_la_visita_con_el_dia(self):
        """05/12 y 08/12: tras "¿Quieres que coordinemos una visita…?" el cliente respondió con el día. Con la IA, el bot
        dijo "Registré tu solicitud de visita", pero la respuesta se decidió con un "Sí" y el registro y el aviso al
        asesor con el texto real: no se registró la visita ni se avisó a nadie."""
        guion = [(ANUNCIO, banco.ia("new_search", "", districts=["Chorrillos"], bedrooms=3)),
                 ("Ana", banco.ia("confirmation", "")),
                 ("Si, me interesa", banco.ia("confirmation", "")),
                 ("Lo antes posible", banco.ia("property_search", "")),
                 ("Con crédito hipotecario", banco.ia("property_search", ""))]
        acepta = {**banco.ia("human_handoff", "", handoff=True), "respuesta_cliente": banco.clasificacion("acepta")}
        for respuesta in ("Mañana a las 10", "Si claro sería para mañana"):
            for modo in ("on", "off"):
                with self.subTest(respuesta=respuesta, modo=modo), \
                        mock.patch.object(app.advisor_notify, "notify_advisors", return_value=1) as aviso:
                    salida, registros = self.conversar(guion + [(respuesta, acepta)], modo)
                    ultimo = "\n".join(salida[-1][1])
                    self.assertIn("coordinemos una visita", "\n".join(salida[-2][1]))
                    visitas = [(r["p_handoff"]["request_type"], r["p_handoff"]["property_reference"])
                               for r in registros if r.get("p_handoff")]
                    if "Registré" in ultimo or "coordinará contigo" in ultimo:
                        # Lo que se le promete al cliente es lo que queda registrado y lo que recibe el asesor.
                        self.assertEqual(visitas, [("visit", "C2-D5ACE8F77103")])
                        avisos = [c.args for c in aviso.call_args_list if c.args[2]]
                        self.assertEqual([(a[2]["request_type"], a[4]) for a in avisos], [("visit", respuesta)])
                    else:
                        self.assertEqual(visitas, [])
                    if modo == "on":
                        self.assertIn("Registré tu solicitud de visita", ultimo)

    def test_si_no_se_adapta_ofrece_buscar_otra_opcion(self):
        turnos = [(ANUNCIO, banco.ia("new_search", "")), ("Ana", banco.ia("confirmation", "")),
                  ("No, necesito cochera", banco.ia("property_search", "", parking_required=True))]
        salida, registros = self.conversar(turnos, "on")
        self.assertIn("no tiene estacionamiento", "\n".join(salida[2][1]))  # respuesta específica (06/12)
        self.assertNotIn("campaign", registros[-1]["p_session"]["state"], "fuera del guion, sigue el flujo normal")

    def test_pregunta_en_cualquier_paso_y_retoma(self):
        turnos = [(ANUNCIO, banco.ia("new_search", "")), ("Ana", banco.ia("confirmation", "")),
                  ("Si", banco.ia("confirmation", "")), ("¿Cuánto es el mantenimiento?", banco.ia("general_question", ""))]
        salida, _ = self.conversar(turnos, "off")
        ultimo = "\n".join(salida[3][1])
        self.assertIn("S/ 190", ultimo)
        self.assertTrue(ultimo.endswith(app.CAMPAIGN_TIMELINE_QUESTION))

    def test_con_la_campana_apagada_vuelve_el_flujo_normal(self):
        salida = conversar([(ANUNCIO, banco.ia("new_search", ""))], "on")
        self.assertIn("DEPARTAMENTO EN VENTA", "\n".join(salida[0][1]), "sin campaña, la ficha va de inmediato (#74)")

    def test_reacciona_a_lo_que_dice_el_cliente(self):
        """Con IA, antes de la siguiente pregunta va la reacción de la IA a lo que dijo; si trae cifras, la del guion."""
        def turnos(frase):
            si = banco.ia("confirmation", "")
            si["frase_puente"] = frase
            return [(ANUNCIO, banco.ia("new_search", "")), ("Ana", banco.ia("confirmation", "")),
                    ("Sí, justo buscamos 3 dormitorios para mis hijos", si)]
        salida, _ = self.conversar(turnos("¡Qué bien, es ideal para tu familia! 😊"), "on")
        self.assertEqual("\n".join(salida[2][1]),
                         f"¡Qué bien, es ideal para tu familia! 😊 {app.CAMPAIGN_TIMELINE_QUESTION}")
        salida, _ = self.conversar(turnos("Por S/ 285,000 es una gran oportunidad"), "on")
        self.assertEqual("\n".join(salida[2][1]), f"¡Qué bueno, Ana! 😊 {app.CAMPAIGN_TIMELINE_QUESTION}")

    def test_busca_alquiler(self):
        """04/12 (…3548): pidió alquiler dos veces; el bot dijo que lo confirmaba un asesor y lo calificó como compra."""
        for modo in ("on", "off"):
            with self.subTest(modo=modo):
                turnos = [(ANUNCIO, banco.ia("new_search", "")), ("Buen día habrá alguno en alquiler?", banco.ia("general_question", "")),
                          ("Deseo de 3 dormitorios", banco.ia("property_search", "", bedrooms=3))]
                salida, registros = self.conversar(turnos, modo)
                alquiler = "\n".join(salida[1][1])
                self.assertIn("solo para venta", alquiler)
                self.assertNotIn("DEPARTAMENTO EN VENTA", alquiler)
                self.assertNotIn("confirma un asesor", alquiler)
                self.assertEqual(registros[1]["p_session"]["stage"], "awaiting_customer")
                self.assertNotIn("presupuesto", "\n".join(m for _, b in salida for m in b))

    def test_sara_si_con_pregunta_de_requisitos(self):
        """06/12 (…4383): "Si claro cuales son los requisitos" — el bot tomó el sí e ignoró la pregunta."""
        turnos = [(ANUNCIO, banco.ia("new_search", "")), ("Sara jimenez", banco.ia("confirmation", "")),
                  ("Si claro cuales son los requisitos", banco.ia("confirmation", ""))]
        for modo in ("on", "off"):
            with self.subTest(modo=modo):
                salida, registros = self.conversar(turnos, modo)
                respuesta = "\n".join(salida[2][1])
                self.assertIn("requisitos", respuesta)
                self.assertIn("Bono MiVivienda", respuesta)
                self.assertTrue(respuesta.endswith(app.CAMPAIGN_TIMELINE_QUESTION), "dijo que sí: avanza al plazo")

    def test_daria_quiere_cochera_y_la_unidad_no_tiene(self):
        """04/12 (…3178): "Quiero con cochera" se tomó como "sí, se adapta" en una unidad sin estacionamiento."""
        turnos = [(ANUNCIO, banco.ia("new_search", "")), ("Daria", banco.ia("confirmation", "")),
                  ("Quiero con cochera", banco.ia("property_search", "", parking_required=True))]
        for modo in ("on", "off"):
            with self.subTest(modo=modo):
                salida, registros = self.conversar(turnos, modo)
                respuesta = "\n".join(salida[2][1])
                self.assertIn("no tiene estacionamiento", respuesta)
                self.assertNotIn(app.CAMPAIGN_TIMELINE_QUESTION, respuesta)
                self.assertNotIn("campaign", registros[-1]["p_session"]["state"], "sale del guion")
                self.assertTrue(registros[-1]["p_search"]["state"]["criteria"].get("parking_required"))

    def test_daria_precisa_el_plazo_en_el_paso_del_pago(self):
        turnos = [(ANUNCIO, banco.ia("new_search", "")), ("Daria", banco.ia("confirmation", "")),
                  ("Si me interesa", banco.ia("confirmation", "")), ("Enero", banco.ia("property_search", "")),
                  ("O afines de diciembre", banco.ia("property_search", "")), ("Credito", banco.ia("property_search", ""))]
        for modo in ("on", "off"):
            with self.subTest(modo=modo):
                salida, registros = self.conversar(turnos, modo)
                self.assertTrue("\n".join(salida[4][1]).endswith(app.CAMPAIGN_PAYMENT_QUESTION), "vuelve a preguntar el pago")
                criterios = registros[-1]["p_search"]["state"]["criteria"]
                self.assertEqual(criterios["purchase_timeline"], "Enero; O afines de diciembre")
                self.assertEqual(criterios["payment_method"], "credito")

    def test_pregunta_por_la_cochera_se_responde(self):
        turnos = [(ANUNCIO, banco.ia("new_search", "")), ("Daria", banco.ia("confirmation", "")),
                  ("¿Tiene cochera?", banco.ia("general_question", ""))]
        salida, _ = self.conversar(turnos, "off")
        respuesta = "\n".join(salida[2][1])
        self.assertIn("No tiene estacionamiento", respuesta)
        self.assertTrue(respuesta.endswith(app.CAMPAIGN_FIT_QUESTION), "es una pregunta: responde y retoma")

    def test_anuncio_nuevo_sin_metraje_activa_la_campana(self):
        """07/12 (…3367, …4657, …2967): el anuncio "3D en Chorrillos a S/ 285,000" llegó con etiqueta pero sin metraje,
        y los tres leads recibieron el saludo genérico ("el piso lo confirma un asesor", "¿cuál es tu presupuesto?")."""
        turnos = [(ANUNCIO, banco.ia("new_search", "")), ("Karina", banco.ia("confirmation", "")),
                  ("Hola en que piso esta", banco.ia("general_question", ""))]
        for modo in ("on", "off"):
            with self.subTest(modo=modo):
                with UNIVERSO_EN_CAMPANA:
                    salida = conversar(turnos, modo, referral=banco.ANUNCIO_SIN_METRAJE)
                self.assertIn("Gracias por escribirnos por el anuncio", "\n".join(salida[0][1]))
                self.assertIn("DEPARTAMENTO EN VENTA – UNIVERSO", "\n".join(salida[1][1]))
                self.assertIn("piso 4", "\n".join(salida[2][1]))
                self.assertNotIn("presupuesto", "\n".join(m for _, b in salida for m in b))

    def test_luis_pregunta_por_el_financiamiento(self):
        """09/12 (…2913): todo lo que sonaba a financiamiento recibía "Es apto para Bono MiVivienda y fondo AFP" (seis
        veces), aunque Luis preguntaba si podía pagar con el banco y decía que no tenía bono. Terminó en "por ahora no"."""
        turnos = [(ANUNCIO, banco.ia("new_search", "")), ("Luis oliveira", banco.ia("general_question", "")),
                  ("Y es el.pago.con el.banco", banco.ia("general_question", "")),
                  ("Si no Tiens eso dos requisitos", banco.ia("general_question", "")),
                  ("Si me interesa", banco.ia("confirmation", "")),
                  ("Cuánto es para dar inicial", banco.ia("property_search", "")),
                  ("Pero es la contado", banco.ia("confirmation", "")),
                  ("No entiendo", banco.ia("general_question", "")),
                  ("Bono mi vivienda no tengo", banco.ia("general_question", ""))]
        for modo in ("on", "off"):
            with self.subTest(modo=modo):
                salida, registros = self.conversar(turnos, modo)
                r = ["\n".join(b) for _, b in salida]
                self.assertIn("crédito hipotecario de un banco", r[2])
                self.assertNotIn("Bono", r[2], "no preguntó por el bono")
                self.assertIn("son opcionales, no son requisitos", r[3])
                self.assertTrue(r[3].endswith(app.CAMPAIGN_FIT_QUESTION), "'si no tengo' es condicional: no avanza")
                self.assertTrue(r[4].endswith(app.CAMPAIGN_TIMELINE_QUESTION))
                self.assertIn("cuota inicial desde el 10%", r[5])
                self.assertIn("al contado o financiarlo", r[6])
                self.assertIn("Te explico", r[7])
                self.assertIn("son opcionales", r[8])
                self.assertNotIn("Es apto para Bono MiVivienda", "\n".join(r[3:]), "nunca a quien dice que no tiene bono")
                criterios = registros[-1]["p_search"]["state"]["criteria"]
                self.assertNotIn("contado", str(criterios.get("purchase_timeline") or ""), "el pago no es un plazo")

    def test_juan_lo_va_a_revisar(self):
        """09/12 (…0245): "Lo reviso y te escribo" recibió "¿Para cuándo necesitas el departamento?"."""
        turnos = [(ANUNCIO, banco.ia("new_search", "")), ("Juan", banco.ia("confirmation", "")),
                  ("Lo reviso y te escribo", banco.ia("confirmation", ""))]
        for modo in ("on", "off"):
            with self.subTest(modo=modo):
                salida, registros = self.conversar(turnos, modo)
                respuesta = "\n".join(salida[2][1])
                self.assertIn("Tómate tu tiempo", respuesta)
                self.assertNotIn("?", respuesta)
                self.assertEqual(registros[-1]["p_session"]["state"].get("campaign", {}).get("step"), "after")

    def test_el_precio_siempre_se_da(self):
        """10/12 (Willy …8186, …7306, …5562): "Precio", "Cual es el lrecio" o "Precio y referencia de la ubicación" se
        tomaban como respuesta a la pregunta del guion, y la IA llegó a decir "el precio lo confirma un asesor"."""
        desvio = banco.ia("general_question", "Hola 😊 La información del precio la confirma un asesor. ¿Te pongo en contacto?")
        turnos = [(ANUNCIO, banco.ia("new_search", "")), ("Willy", banco.ia("general_question", "")),
                  ("Precio", desvio), ("Ok", banco.ia("confirmation", "")), ("Cual es el lrecio", desvio),
                  ("Precio y porfavor y referencia de la ubicación", banco.ia("general_question", "Buena elección 😊")),
                  ("Cuánto x cuánto tienen los cuartos ?", banco.ia("general_question", ""))]
        for modo in ("on", "off"):
            with self.subTest(modo=modo):
                salida, _ = self.conversar(turnos, modo)
                r = ["\n".join(b) for _, b in salida]
                self.assertIn("El precio es S/ 295,000", r[2])
                self.assertTrue(r[2].endswith(app.CAMPAIGN_FIT_QUESTION), "responde y retoma, sin tomarlo como un sí")
                self.assertIn("El precio es S/ 295,000", r[4])
                self.assertIn("El precio es S/ 295,000", r[5])
                self.assertIn("Jr. Los Pinos 450", r[5])
                self.assertIn("72.9 m² en total", r[6])
                self.assertNotIn("confirma un asesor", "\n".join(r).split("plano")[0])

    def test_el_precio_tras_cerrar_la_conversacion(self):
        """10/12 (Willy): tras decir "No" a la visita, "Solo necesito saber el precio…" recibió "lo confirma un asesor"."""
        desvio = banco.ia("general_question", "Comprendo. Los precios exactos los confirma un asesor 😊")
        turnos = [(ANUNCIO, banco.ia("new_search", "")), ("Willy", banco.ia("general_question", "")),
                  ("No me sirve", banco.ia("confirmation", "")),
                  ("Solo necesito saber el precio xq estoy viendo varias opciones", desvio)]
        for modo in ("on", "off"):
            with self.subTest(modo=modo):
                salida, _ = self.conversar(turnos, modo)
                self.assertIn("El precio es S/ 295,000", "\n".join(salida[3][1]))

    def test_pago(self):
        for texto, valor in (("Con crédito hipotecario", "credito"), ("al contado", "contado"),
                             ("parte con mis ahorros y parte crédito", "mixto"), ("aún lo estoy evaluando", "por_definir")):
            self.assertEqual(app.campaign_payment(texto, {}), valor, texto)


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
