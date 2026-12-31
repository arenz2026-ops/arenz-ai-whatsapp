"""Pruebas de la fase 7 del agente IA: el seguimiento automático con la memoria del agente (agente/seguimiento.py).

Nombres, teléfonos y unidades inventados (tests/test_agente.py).
"""
import copy
import unittest
from datetime import datetime, timedelta, timezone

import app
import followups
from agente import memoria, seguimiento
from test_agente import REF
from test_agente_campana import ANUNCIO, COCHERA, TELEFONO, Conversacion, guion_completo

SALUDO, YO = "Hola Ana, ¿cómo estás? 😊", "Soy Cecilia, de CREENZIA Inversiones."
PREGUNTAS = dict(app.CAMPAIGN_STEP_QUESTIONS)


def estado(**cambios):
    """conversation_sessions.state de un lead del agente, con la memoria nueva y los cambios."""
    agente = memoria.nueva()
    agente["turnos"] = 2
    lead = cambios.pop("lead", {})
    agente["lead"].update({k: {"valor": v, "texto": v, "cita": v} for k, v in lead.items()})
    agente.update(cambios)
    return {"agente": agente}


def mensaje(est, ultimo="", distritos=()):
    return seguimiento.mensaje(est, ultimo, SALUDO, YO, PREGUNTAS, distritos)


class UltimaPreguntaTest(unittest.TestCase):
    def test_la_ultima_sin_marcas(self):
        self.assertEqual(seguimiento.ultima_pregunta(f"¿Te gusta? Mira las fotos.\n¿La cochera es indispensable?\nRef. {REF}"),
                         "¿La cochera es indispensable?")

    def test_sin_pregunta_o_con_cifras_no_se_retoma(self):
        for texto in ("Gracias por escribir 😊", "", None, "¿Te sirve el de S/ 285,000?", "¿Piso 3 o 4?"):
            self.assertIsNone(seguimiento.ultima_pregunta(texto), texto)

    def test_solo_leads_que_atendio_el_agente(self):
        self.assertTrue(seguimiento.es_del_agente(estado()))
        self.assertFalse(seguimiento.es_del_agente(estado(turnos=0)))
        for otro in ({}, {"agente": None}, {"agente": "x"}, None):
            self.assertFalse(seguimiento.es_del_agente(otro))


class MensajeTest(unittest.TestCase):
    def test_retoma_la_ultima_pregunta_del_agente(self):
        texto, foco = mensaje(estado(campana=REF, unidad_en_foco=REF, fichas_enviadas=[REF]), COCHERA)
        self.assertEqual(texto, f"{SALUDO} {YO}\n\nQuería saber qué te pareció el departamento que te compartí. "
                                "¿La cochera es indispensable para ti?")
        self.assertEqual(foco, REF)

    def test_sin_ficha_habla_del_anuncio_y_pide_el_nombre(self):
        texto, foco = mensaje(estado(campana=REF, unidad_en_foco=REF), "¡Hola! 😊 Soy Cecilia.")
        self.assertIn("Te escribo por el departamento del anuncio que viste. " + seguimiento.PREGUNTA_NOMBRE, texto)
        self.assertEqual(foco, REF)

    def test_sin_pregunta_reutilizable_la_del_guion_que_falta(self):
        con_cifras = "Está en el piso 3 y cuesta S/ 285,000. ¿Te queda bien el piso 3?"
        texto, _ = mensaje(estado(campana=REF, unidad_en_foco=REF, fichas_enviadas=[REF], lead={"nombre": "Ana"}),
                           con_cifras)
        self.assertTrue(texto.endswith(app.CAMPAIGN_FIT_QUESTION))
        self.assertNotRegex(texto.split("\n\n", 1)[1], r"\d")
        texto, _ = mensaje(estado(campana=REF, unidad_en_foco=REF, fichas_enviadas=[REF],
                                  lead={"nombre": "Ana", "se_adapta": "si"}), "")
        self.assertTrue(texto.endswith(app.CAMPAIGN_TIMELINE_QUESTION))
        todo = {"nombre": "Ana", "se_adapta": "si", "plazo": "1_3_meses", "forma_pago": "contado"}
        texto, _ = mensaje(estado(campana=REF, unidad_en_foco=REF, fichas_enviadas=[REF], lead=todo), "")
        self.assertTrue(texto.endswith(seguimiento.PREGUNTA_VISITA))

    def test_tras_un_listado_las_opciones_con_la_marca_de_la_v1(self):
        texto, foco = mensaje(estado(opciones_mostradas=["C2-A", "C2-B"], busqueda={"distritos": ["Surco", "Barranco"]}),
                              "¿Te gustó alguna?", distritos=["Surco", "Barranco"])
        self.assertIn("las opciones de departamentos que te compartí en Surco y Barranco", texto)
        self.assertIn(followups.LISTING_MARK, texto)
        self.assertIsNone(foco)

    def test_a_quien_no_se_le_escribe(self):
        casos = {"cerrada": estado(cerrada="no_le_interesa", unidad_en_foco=REF),
                 "con_asesor": estado(unidad_en_foco=REF, pendientes_asesor=[{"tipo": "asesor"}]),
                 "no_se_adapta": estado(campana=REF, unidad_en_foco=REF, lead={"se_adapta": "no"})}
        casos["visita"] = estado(unidad_en_foco=REF, visitas=[{"referencia": REF}])
        for motivo, est in casos.items():
            texto, razon = mensaje(est, "¿Te gustó?")
            self.assertIsNone(texto, motivo)
            self.assertEqual(razon, "con_asesor" if motivo == "visita" else motivo)
        self.assertEqual(mensaje(estado(), "¿Qué buscas?"), (None, "sin_unidad"))


class ConversacionTest(unittest.TestCase):
    """Un lead de la campaña que deja de responder tras preguntarle el agente por la cochera."""

    @classmethod
    def setUpClass(cls):
        cls.c = Conversacion(guion_completo())
        cls.c.escribir("Hola, vi el anuncio, soy Ana", referral=ANUNCIO)
        cls.c.escribir("¿Tiene cochera?")
        cls.previo = cls.c.supabase.load_session(TELEFONO)

    def test_el_seguimiento_retoma_la_pregunta_del_agente_y_no_la_del_guion(self):
        self.assertEqual(self.previo["stage"], "property_detail")
        texto, guardado = followups.followup_message(copy.deepcopy(self.previo))
        self.assertEqual(texto, "Hola Ana, ¿cómo estás? 😊 Soy Cecilia, asistente virtual de CREENZIA Inversiones.\n\nQuería saber qué te "
                                "pareció el departamento que te compartí. ¿La cochera es indispensable para ti?")
        self.assertNotIn(app.CAMPAIGN_FIT_QUESTION, texto)    # lo que habría preguntado el guion de la v1
        self.assertTrue(guardado.endswith(f"\nRef. {REF}"))
        self.assertEqual(app.customer_visible_reply(guardado), texto)

    def test_sin_la_memoria_del_agente_sigue_el_guion_de_la_v1(self):
        previo = copy.deepcopy(self.previo)
        previo["state"].pop("agente")
        texto, _ = followups.followup_message(previo)
        self.assertIn(app.CAMPAIGN_FIT_QUESTION, texto)

    def test_si_dijo_que_no_se_adapta_no_hay_seguimiento(self):
        previo = copy.deepcopy(self.previo)
        previo["state"]["agente"]["lead"]["se_adapta"] = {"valor": "no", "texto": "no me sirve", "cita": "no me sirve"}
        self.assertIsNone(followups.followup_message(previo))
        ahora = datetime(2026, 12, 10, 20, 0, tzinfo=timezone.utc)   # 15:00 en Lima
        sesion = {"phone": TELEFONO, "stage": "property_detail", "state": previo["state"], "summary": "",
                  "updated_at": (ahora - timedelta(hours=2)).isoformat()}

        class Tienda:
            def __init__(self):
                self.memory = type("M", (), {"load_session": staticmethod(lambda phone: previo)})()
                self.enviados = []

            def due_sessions(self, now, config):
                return [sesion]

            def claim(self, session, now):
                raise AssertionError("no debía marcar el seguimiento")

        enviados = []
        resultado = followups.run(Tienda(), now=ahora, send=lambda phone, text: enviados.append(text))
        self.assertEqual(resultado, [(TELEFONO, "sin_seguimiento", None)])
        self.assertEqual(enviados, [])


if __name__ == "__main__":
    unittest.main()
