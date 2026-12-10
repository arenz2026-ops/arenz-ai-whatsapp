"""Un pedido de no ser contactado se respeta siempre (regla de ARENZ: respetar el opt-out).

10/12: la v1 solo reconocía "no me escribas", "no me contacten", "no me contactes" y "no me interesa". "No me escriban",
"no me vuelvan a escribir" o "dejen de escribirme" seguían la calificación, y en el primer mensaje de un anuncio con
campaña el guion saludaba y pedía el nombre aunque el cliente dijera "no me contacten". Datos inventados.
"""
import os
import unittest
from unittest import mock

os.environ.setdefault("VERIFY_TOKEN", "t"); os.environ.setdefault("WHATSAPP_TOKEN", "t")
os.environ.setdefault("PHONE_NUMBER_ID", "1"); os.environ.setdefault("APP_SECRET", "s")

import app  # noqa: E402
import banco_conversaciones as banco  # noqa: E402

UNIVERSO = "C2-D5ACE8F77103"
RESPETO = f"Entendido. Respetaré tu decisión y cierro esta consulta. Gracias por escribir a {app.COMMERCIAL_BRAND}."
PIDEN_NO_SER_CONTACTADOS = (
    "no me escriban más", "Por favor no me contacten", "No me vuelvan a escribir", "no me sigan escribiendo",
    "dejen de escribirme", "Ya no quiero que me contacten", "no quiero recibir más mensajes", "no me manden más mensajes",
    "no me escribas", "No me contactes",
)
NO_LO_PIDEN = ("el asesor no me escribió", "no escribí bien el distrito", "todavía no me contactaron",
               "no me contestan", "¿no me escribiste ayer?")


def turno(cliente, historia=None, referral=None, campanas=frozenset(), intent="unknown"):
    caso = {"cliente": cliente, "historia": historia, "referral": referral,
            "ia": {**banco.ia(intent, ""), "respuesta_cliente": banco.clasificacion("rechaza")}}
    with mock.patch.object(banco.InventarioFalso, "campanas", campanas):
        return banco.ejecutar(caso)


class QueEsUnPedidoTest(unittest.TestCase):
    def test_formas_de_pedirlo(self):
        for texto in PIDEN_NO_SER_CONTACTADOS:
            with self.subTest(texto=texto):
                self.assertTrue(app.asks_not_to_be_contacted(texto))
                self.assertEqual(app.customer_pause_reply(texto), (RESPETO, "do_not_contact"))

    def test_lo_que_no_es_un_pedido(self):
        for texto in NO_LO_PIDEN:
            with self.subTest(texto=texto):
                self.assertFalse(app.asks_not_to_be_contacted(texto))
                self.assertIsNone(app.customer_pause_reply(texto))

    def test_si_pide_otro_medio_no_se_cierra(self):
        for texto in ("no me escriban por aquí, mejor llámenme", "no me escribas, llámame al rato"):
            with self.subTest(texto=texto):
                self.assertFalse(app.asks_not_to_be_contacted(texto))
                self.assertIsNone(app.customer_pause_reply(texto))

    def test_no_me_interesa_sigue_cerrando(self):
        self.assertEqual(app.customer_pause_reply("ya fue, no me interesa")[1], "do_not_contact")


class EnLaConversacionTest(unittest.TestCase):
    def assertCierra(self, resultado):
        self.assertEqual(resultado.etapa, "do_not_contact")
        self.assertEqual(resultado.visible, RESPETO)
        self.assertEqual(resultado.fotos, [])

    def test_buscando(self):
        for texto in PIDEN_NO_SER_CONTACTADOS:
            with self.subTest(texto=texto):
                self.assertCierra(turno(texto, banco.H_LISTADO))

    def test_primer_mensaje_desde_un_anuncio_con_campana(self):
        resultado = turno("Hola, por favor no me escriban más", None, banco.ANUNCIO_UNIVERSO, frozenset({UNIVERSO}))
        self.assertCierra(resultado)

    def test_primer_mensaje_desde_un_anuncio_sin_campana(self):
        self.assertCierra(turno("No me contacten por favor", None, banco.ANUNCIO_UNIVERSO))

    def test_en_medio_del_guion_de_campana(self):
        for paso in ("name", "fit", "timeline", "payment", "after"):
            with self.subTest(paso=paso):
                historia = {"stage": "property_detail",
                            "state": {**banco.H_VISITA["state"], "campaign": {"ref": UNIVERSO, "step": paso}}}
                resultado = turno("dejen de escribirme", historia, campanas=frozenset({UNIVERSO}))
                self.assertCierra(resultado)

    def test_si_pide_que_lo_llamen_no_se_cierra(self):
        resultado = turno("no me escriban por aquí, mejor llámenme", banco.H_LISTADO, intent="human_handoff")
        self.assertNotEqual(resultado.etapa, "do_not_contact")
        self.assertNotIn("Respetaré tu decisión", resultado.visible)

    def test_no_es_un_pedido(self):
        for texto in NO_LO_PIDEN:
            with self.subTest(texto=texto):
                self.assertNotEqual(turno(texto, banco.H_LISTADO).etapa, "do_not_contact")


class SeguimientosTest(unittest.TestCase):
    def test_sin_seguimientos_tras_el_pedido(self):
        import followups
        sesion = {"stage": "do_not_contact", "state": {"campaign": {"ref": UNIVERSO, "step": "fit"}}}
        self.assertNotIn(sesion["stage"], followups.FOLLOWUP_STAGES + followups.CAMPAIGN_STAGES)


if __name__ == "__main__":
    unittest.main()
