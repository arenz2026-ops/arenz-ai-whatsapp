"""P-22: el bot no guarda ni atribuye presupuesto, pago o plazo que el cliente no dijo en esa búsqueda."""
import os
import unittest
from unittest import mock

import app
import banco_conversaciones as banco
from text_normalizer import normalize_client_text

ANUNCIO = "Hola, vengo del anuncio del depa de 3 dormitorios en Chorrillos"
ARRASTRE = {"operation": "compra", "property_type": "departamento", "districts": ["Chorrillos"], "bedrooms": 3,
            "budget_max": 750000, "currency": "PEN", "payment_method": "contado", "purchase_timeline": "lo antes posible"}
LINCE = {**ARRASTRE, "districts": ["Lince"]}
PRESUPUESTO = "¿Cuál es tu presupuesto máximo aproximado? Puedes indicarlo en soles o en dólares."
SENSIBLES = ("budget_max", "currency", "payment_method", "credit_status", "purchase_timeline")


def observacion(intent="property_search", **slots):
    acciones = [{"action": "UPDATE", "field": k, "values": v if isinstance(v, list) else [v]}
                for k, v in slots.items() if k != "operation"]
    o = banco.ia(intent, "", acciones, **slots)
    o["respuesta_cliente"] = banco.clasificacion("otra")
    return o


def turno(historia, texto, o, modo="on", anuncios=()):
    # Sin anuncios recientes el bot no reconoce la unidad y sigue calificando (el camino que prueba este archivo);
    # con anuncios envía la ficha (test_anuncio.py y el banco).
    with mock.patch.dict(os.environ, {"CONVERSACION_IA": modo}), \
            mock.patch.object(banco.InventarioFalso, "recent_ads", return_value=list(anuncios)):
        return banco.ejecutar({"historia": historia, "cliente": texto, "ia": o})


def limpia(texto, o, previo=None):
    return app.without_unsaid_fields(o, normalize_client_text(texto), previo)


class AnuncioTest(unittest.TestCase):
    def test_caso_real_del_29_11(self):
        historias = (banco.historial("handoff", LINCE, "No tienes fotos tu?", "Un asesor puede enviarte las fotos."),
                     banco.historial("qualification", LINCE, "3", banco.PREGUNTA_PAGO),
                     banco.historial("qualified", ARRASTRE, "Ahora", "Con lo que me contaste tengo 4."),
                     banco.historial("qualification", {}, "nueva búsqueda", "¿En qué distrito te gustaría tu departamento?"))
        for n, historia in enumerate(historias):
            for modo in ("on", "off"):
                for intent in ("new_search", "property_search", "confirmation", "general_question", "greeting"):
                    with self.subTest(historia=n, modo=modo, intent=intent):
                        r = turno(historia, ANUNCIO, observacion(intent, **ARRASTRE), modo)
                        for campo in SENSIBLES:
                            self.assertIsNone(r.criterios.get(campo), campo)
                        self.assertEqual((r.criterios.get("districts"), r.criterios.get("bedrooms")), (["Chorrillos"], 3))
                        self.assertNotIn("750", r.visible)
                        self.assertNotIn("me contaste", r.visible)
                        self.assertIn(PRESUPUESTO, r.visible)

    def test_con_la_ficha_del_anuncio_tampoco_se_arrastra_nada(self):
        """02/12: si el bot reconoce la unidad del anuncio, la búsqueda guarda solo lo del anuncio."""
        historia = banco.historial("qualified", LINCE, "Ahora", "Con lo que me contaste tengo 4.")
        for modo in ("on", "off"):
            with self.subTest(modo=modo):
                r = turno(historia, ANUNCIO, observacion("new_search", **ARRASTRE), modo, anuncios=[banco.ANUNCIO_UNIVERSO])
                self.assertIn("UNIVERSO", r.visible)
                for campo in SENSIBLES:
                    self.assertIsNone(r.criterios.get(campo), campo)
                self.assertEqual((r.criterios.get("districts"), r.criterios.get("bedrooms")), (["Chorrillos"], 3))
                self.assertNotIn("750", r.visible)

    def test_toda_clasificacion_de_respuesta(self):
        historia = banco.historial("qualified", LINCE, "Ahora", "Con lo que me contaste tengo 4.")
        for tipo in app.CUSTOMER_REPLY_TYPES:
            o = observacion("property_search", **ARRASTRE)
            o["respuesta_cliente"] = banco.clasificacion(tipo)
            self.assertIn(PRESUPUESTO, turno(historia, ANUNCIO, o).visible, tipo)

    def test_lo_que_si_dice_en_el_anuncio_se_guarda(self):
        o = limpia("Vengo del anuncio de Chorrillos, 3 dormitorios, tengo 300 mil soles al contado para enero",
                   observacion("new_search", **{**ARRASTRE, "budget_max": 300000, "purchase_timeline": "enero"}))
        self.assertEqual([o["slot_updates"][k] for k in ("budget_max", "currency", "payment_method", "purchase_timeline")],
                         [300000, "PEN", "contado", "enero"])


class DatosDichosTest(unittest.TestCase):
    def test_montos_reales(self):
        for texto in ("750k soles", "300 mil", "S/ 285,000", "hasta 400000", "250 lucas", "un millón", "90 mil dólares",
                      "3 dormitorios hasta 500 mil", "S/300000", "500.000", "presupuesto 350", "90k", "1.5 millones"):
            o = limpia(texto, observacion(budget_max=300000))
            self.assertEqual(o["slot_updates"]["budget_max"], 300000, texto)

    def test_numeros_que_no_son_dinero(self):
        for texto in ("3 dormitorios", "3 dormirorios", "3 cuartos en Surco", "72.9 m2", "80 metros", "la 2", "1", "opción 3",
                      "2 baños", "piso 12", "para 2027", "en 6 meses", "2 o 3 dormitorios", "ta caro"):
            o = limpia(texto, observacion(budget_max=750000))
            self.assertIsNone(o["slot_updates"]["budget_max"], texto)
            self.assertFalse([a for a in o["criteria_actions"] if a["field"] == "budget_max"], texto)

    def test_respuesta_a_la_pregunta_del_bot(self):
        casos = ((PRESUPUESTO, "90", "budget_max", 90000), (banco.PREGUNTA_PAGO, "contdo", "payment_method", "contado"),
                 (banco.PREGUNTA_PAGO, "prefiero no decir", "payment_method", "prefiere_no_indicar"),
                 (app.TIMELINE_QUESTION, "sin urgencia", "purchase_timeline", "sin urgencia"),
                 (app.TIMELINE_QUESTION, "ahorq", "purchase_timeline", "ahora"))
        for pregunta, texto, campo, valor in casos:
            previo = banco.historial("qualification", {"districts": ["Surco"]}, "Surco", pregunta)
            self.assertEqual(limpia(texto, observacion(**{campo: valor}), previo)["slot_updates"][campo], valor, texto)

    def test_pago_y_plazo_solo_si_se_dicen(self):
        self.assertEqual(limpia("con crédito hipotecario", observacion(payment_method="credito"))["slot_updates"]["payment_method"], "credito")
        self.assertEqual(limpia("para el otro año", observacion(purchase_timeline="otro año"))["slot_updates"]["purchase_timeline"], "otro año")
        o = limpia("busco en Surco", observacion(**ARRASTRE))
        for campo in SENSIBLES:
            self.assertIsNone(o["slot_updates"].get(campo), campo)

    def test_misma_busqueda_conserva_y_no_reescribe(self):
        previo = banco.historial("qualified", {**LINCE, "purchase_timeline": "ahora"}, "Ahora", "¿Te muestro las de entrega en los próximos años?")
        o = limpia("Si", observacion("confirmation", **LINCE), previo)
        self.assertEqual(o["slot_updates"]["purchase_timeline"], "ahora")
        self.assertEqual(o["slot_updates"]["budget_max"], 750000)

    def test_otra_busqueda_no_hereda(self):
        previo = banco.historial("qualified", {**LINCE, "area_min_m2": 80}, "Ahora", "Con lo que me contaste")
        o = limpia("nueva consulta en Surco", observacion("new_search", **{**LINCE, "districts": ["Surco"], "area_min_m2": 80}), previo)
        for campo in SENSIBLES + ("bedrooms", "area_min_m2"):
            self.assertIsNone(o["slot_updates"].get(campo), campo)

    def test_quitar_un_dato_sigue_funcionando(self):
        o = observacion()
        o["criteria_actions"] = [{"action": "REMOVE", "field": "budget_max", "values": []}]
        self.assertEqual(len(limpia("ya no importa el precio", o)["criteria_actions"]), 1)

    def test_frase_puente_no_atribuye(self):
        for frase in ("Pagar al contado te da más poder de negociación 👍", "Muy buen presupuesto 🏡", "Lo antes posible, genial"):
            o = {**observacion("new_search", **ARRASTRE), "frase_puente": frase}
            self.assertEqual(limpia(ANUNCIO, o)["frase_puente"], "", frase)
        o = {**observacion(), "frase_puente": "Pagar al contado te da más poder 👍"}
        self.assertEqual(limpia("al contado", o)["frase_puente"], o["frase_puente"])

    def test_sin_observacion(self):
        self.assertIsNone(app.without_unsaid_fields(None, "hola"))



DOLARES = {"operation": "compra", "property_type": "departamento", "districts": ["Surco"], "budget_max": 300000, "currency": "USD"}
PREGUNTAS_POR_EL_PRECIO = ("Por lo que veo tu precio es en soles o me equivoco", "Veo tu precio que tiene signo de soles",
                           "son soles?", "¿Los precios están en dólares?", "cuanto cuesta en soles", "¿puedo pagar en dólares?")


class MonedaTest(unittest.TestCase):
    """10/12: con 300 mil dólares, "¿tu precio es en soles?" pasó el presupuesto a S/ 300,000 y el bot buscó en soles."""

    def test_preguntar_por_la_moneda_del_precio_no_cambia_la_del_cliente(self):
        previo = banco.historial("qualified", DOLARES, "300 mil dólares", "Con lo que me contaste tengo 4.")
        for texto in PREGUNTAS_POR_EL_PRECIO:
            for modo in ("on", "off"):
                for intent in ("general_question", "property_search"):
                    with self.subTest(texto=texto, modo=modo, intent=intent):
                        r = turno(previo, texto, observacion(intent, **{**DOLARES, "currency": "PEN"}), modo)
                        self.assertEqual((r.criterios.get("currency"), r.criterios.get("budget_max")), ("USD", 300000))
                        self.assertNotIn("S/ 300,000", r.visible)

    def test_la_capa_deterministica_tampoco(self):
        for texto in PREGUNTAS_POR_EL_PRECIO:
            o = app.with_explicit_operation({"intent": "general_question", "slot_updates": {}}, texto)
            self.assertNotIn("currency", o["slot_updates"], texto)
        o = app.with_explicit_operation({"intent": "property_search", "slot_updates": {}}, "300 mil dólares")
        self.assertEqual((o["slot_updates"]["currency"], o["slot_updates"]["budget_max"]), ("USD", 300000))

    def test_cuando_dice_su_moneda_si_cuenta(self):
        for texto in ("Mi presupuesto es en dólares", "en dólares", "tengo 300 mil soles", "S/ 285,000",
                      "¿hay algo hasta 300 mil dólares?", "¿Tienen precios hasta 300 mil dólares?", "mis ahorros están en soles"):
            self.assertTrue(app.states_own_currency(normalize_client_text(texto)), texto)
            o = limpia(texto, observacion(**{**DOLARES, "currency": "PEN"}))
            self.assertEqual(o["slot_updates"]["currency"], "PEN", texto)

    def test_respuesta_a_la_pregunta_de_la_moneda(self):
        previo = banco.historial("qualification", {"districts": ["Surco"], "budget_max": 300000}, "300 mil",
                                 "¿Ese monto es en soles o en dólares?")
        for texto in ("¿en dólares?", "dólares", "soles"):
            o = limpia(texto, observacion(currency="USD"), previo)
            self.assertEqual(o["slot_updates"]["currency"], "USD", texto)


if __name__ == "__main__":
    unittest.main()
