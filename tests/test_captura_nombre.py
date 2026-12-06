"""05/12: el nombre del cliente se captura aunque no llegue justo después de que el bot lo pide.

Casos reales: Guadalupe Carpio (preguntó "Que parte de chorrillos" y luego dio su nombre), Jhon Campos Grados (dio su
nombre cuando el bot esperaba el presupuesto), Sheyla Chirinos y María Guevara (el bot guardó su nombre pero nunca
llegó al CRM: eso lo corrige crm_sync_phone, sql/crm_nombre_desde_bot.sql).
"""
import unittest
from unittest import mock

import app
import banco_conversaciones as banco
from test_reproduccion_anuncio import ANUNCIO, Memoria, conversar

UNIVERSO_EN_CAMPANA = mock.patch.object(banco.InventarioFalso, "campanas", frozenset({"C2-D5ACE8F77103"}))


def con_registros(turnos, modo, campana=True):
    registros = []
    original = Memoria.commit_work

    def registrar(memoria, payload):
        registros.append(payload)
        return original(memoria, payload)
    with mock.patch.object(Memoria, "commit_work", registrar):
        if campana:
            with UNIVERSO_EN_CAMPANA:
                return conversar(turnos, modo), registros
        return conversar(turnos, modo), registros


def nombre_guardado(registros):
    return registros[-1]["p_session"]["state"].get("customer_name")


def texto(salida, n):
    return "\n".join(salida[n][1])


class CasosRealesTest(unittest.TestCase):
    def test_guadalupe_pregunta_primero_y_luego_da_su_nombre(self):
        turnos = [(ANUNCIO, banco.ia("new_search", "")), ("Que parte de chorrillos", banco.ia("general_question", "")),
                  ("Guadalupe Carpio", banco.ia("confirmation", ""))]
        for modo in ("on", "off"):
            with self.subTest(modo=modo):
                salida, registros = con_registros(turnos, modo)
                self.assertIn("Jr. Los Pinos 450", texto(salida, 1), "responde la pregunta")
                self.assertIn("¿me dices tu nombre?", texto(salida, 1), "y pide el nombre una vez más")
                self.assertNotIn("DEPARTAMENTO EN VENTA", texto(salida, 1))
                self.assertIn("Mucho gusto, Guadalupe Carpio", texto(salida, 2))
                self.assertIn("DEPARTAMENTO EN VENTA", texto(salida, 2))
                self.assertEqual(nombre_guardado(registros), "Guadalupe Carpio")

    def test_guadalupe_el_nombre_llega_cuando_el_guion_espera_otra_respuesta(self):
        """Lo que pasó el 04/12: la ficha ya había salido y "Guadalupe Carpio" se tomó como un sí a "¿se adapta?"."""
        turnos = [(ANUNCIO, banco.ia("new_search", "")), ("Ok", banco.ia("confirmation", "")),
                  ("Guadalupe Carpio", banco.ia("confirmation", ""))]
        for modo in ("on", "off"):
            with self.subTest(modo=modo):
                salida, registros = con_registros(turnos, modo)
                self.assertIn("DEPARTAMENTO EN VENTA", texto(salida, 1))
                self.assertEqual(texto(salida, 2), f"Mucho gusto, Guadalupe Carpio 😊 {app.CAMPAIGN_FIT_QUESTION}")
                self.assertEqual(nombre_guardado(registros), "Guadalupe Carpio")
                self.assertEqual(registros[-1]["p_session"]["state"]["campaign"]["step"], "fit", "sigue en la misma pregunta")

    def test_jhon_da_su_nombre_cuando_el_bot_espera_el_presupuesto(self):
        turnos = [("Si", banco.ia("confirmation", "")),
                  ("Busco depa de 3 dormitorios en Chorrillos", banco.ia("property_search", "", districts=["Chorrillos"],
                                                                         bedrooms=3, property_type="departamento", operation="compra")),
                  ("Jhon campos grados", banco.ia("unknown", ""))]
        for modo in ("on", "off"):
            with self.subTest(modo=modo):
                salida, registros = con_registros(turnos, modo, campana=False)
                self.assertIn("tu nombre", texto(salida, 0))
                self.assertIn("Mucho gusto, Jhon Campos Grados", texto(salida, 2))
                self.assertIn("presupuesto", texto(salida, 2), "vuelve a la pregunta pendiente")
                self.assertNotIn("no te entendí", texto(salida, 2))
                self.assertEqual(nombre_guardado(registros), "Jhon Campos Grados")
                self.assertNotIn("budget_max", {k: v for k, v in registros[-1]["p_search"]["state"]["criteria"].items() if v})

    def test_sheyla_y_maria_responden_a_la_pregunta(self):
        for dicho, esperado in (("Sheyla chirinos", "Sheyla Chirinos"), ("María Guevara", "María Guevara")):
            for modo in ("on", "off"):
                with self.subTest(nombre=dicho, modo=modo):
                    salida, registros = con_registros([(ANUNCIO, banco.ia("new_search", "")), (dicho, banco.ia("general_question", ""))], modo)
                    self.assertIn(f"Mucho gusto, {esperado}", texto(salida, 1))
                    self.assertEqual(nombre_guardado(registros), esperado)


class NoEsUnNombreTest(unittest.TestCase):
    def test_respuestas_que_no_son_nombres(self):
        for respuesta in ("700 mil", "setecientos mil", "Lo antes posible", "Con crédito hipotecario", "Si", "Genial",
                          "Chorrillos", "Lince o San Miguel", "Me interesa", "¿Tiene cochera?", "En 3 meses", "Para este año",
                          "Al contado", "Quiero visitarlo", "Mañana a las 10", "Ok gracias"):
            self.assertIsNone(app.bare_name(respuesta), respuesta)

    def test_nombres(self):
        for dicho, esperado in (("Guadalupe Carpio", "Guadalupe Carpio"), ("sheyla chirinos", "Sheyla Chirinos"),
                                ("Jhon campos grados", "Jhon Campos Grados"), ("Me llamo Ana", "Ana"),
                                ("María de los Ángeles Ruiz", "María de los Ángeles Ruiz"), ("Hola, soy Pedro Díaz", "Pedro Díaz")):
            self.assertEqual(app.bare_name(dicho), esperado, dicho)

    def test_sin_haber_pedido_el_nombre_no_se_toma(self):
        previous = banco.historial("qualification", {}, "Busco en Surco", "¿Cuál es tu presupuesto máximo aproximado?")
        self.assertIsNone(app.late_name(previous, "Genaro Pérez", {}))

    def test_con_datos_para_la_busqueda_no_es_nombre(self):
        previous = banco.historial("qualification", {}, "Si", "¡Hola! … ¿Me podrías indicar tu nombre?")
        self.assertIsNone(app.late_name(previous, "Surco Miraflores", banco.ia("property_search", "", districts=["Surco"])))

    def test_no_pisa_un_nombre_ya_guardado(self):
        previous = banco.historial("qualification", {}, "Si", "¿Me podrías indicar tu nombre?")
        previous["state"]["customer_name"] = "Rosa"
        self.assertIsNone(app.late_name(previous, "Carmen Díaz", {}))


class PideElNombreUnaSolaVezTest(unittest.TestCase):
    def test_pregunta_dos_veces_y_no_insiste(self):
        turnos = [(ANUNCIO, banco.ia("new_search", "")), ("Que parte de chorrillos", banco.ia("general_question", "")),
                  ("Y cuanto cuesta?", banco.ia("general_question", ""))]
        salida, _ = con_registros(turnos, "off")
        self.assertIn("¿me dices tu nombre?", texto(salida, 1))
        self.assertNotIn("tu nombre", texto(salida, 2), "ya no lo pide otra vez")
        self.assertIn("DEPARTAMENTO EN VENTA", texto(salida, 2))


if __name__ == "__main__":
    unittest.main()


class RellenoTest(unittest.TestCase):
    def setUp(self):
        import importlib.util
        import os
        ruta = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts", "rellenar_nombres.py")
        spec = importlib.util.spec_from_file_location("rellenar_nombres", ruta)
        self.r = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.r)

    def test_los_cuatro_casos(self):
        pide = {"direction": "outbound", "content": "¡Hola! … ¿me podrías indicar tu nombre?"}
        mensajes = {
            "51936589868": [{"direction": "inbound", "content": "Hola, vengo del anuncio"}, pide,
                            {"direction": "inbound", "content": "Que parte de chorrillos"},
                            {"direction": "outbound", "content": "Gracias 😊 Te comparto la información…"},
                            {"direction": "inbound", "content": "Guadalupe Carpio"}],
            "51945201960": [{"direction": "inbound", "content": "Si"}, pide,
                            {"direction": "inbound", "content": "Hola, vengo del anuncio del depa de 3 dormitorios en Chorrillos"},
                            {"direction": "outbound", "content": "¿Cuál es tu presupuesto máximo aproximado?"},
                            {"direction": "inbound", "content": "Jhon campos grados"}],
            "51956853792": [], "51933183924": [],
        }
        sesiones = {"51956853792": "Sheyla Chirinos", "51933183924": "María Guevara"}
        leads = [{"id": i, "phone": p, "full_name": None} for i, p in enumerate(mensajes)]
        leads.append({"id": 9, "phone": "51900000000", "full_name": "Ya cargado por el asesor"})
        propuestas = {lead["phone"]: nombre for lead, nombre, _ in self.r.proponer(leads, sesiones, mensajes)}
        self.assertEqual(propuestas, {"51936589868": "Guadalupe Carpio", "51945201960": "Jhon Campos Grados",
                                      "51956853792": "Sheyla Chirinos", "51933183924": "María Guevara"})

    def test_nombre_dudoso_de_la_sesion_y_leads_de_prueba(self):
        leads = [{"id": 1, "phone": "51900001136", "full_name": None}, {"id": 2, "phone": "51900000318", "full_name": None, "is_test": True}]
        sesiones = {"51900001136": "Precio", "51900000318": "Rildo"}
        self.assertEqual(self.r.proponer(leads, sesiones, {}), [], "'Precio' no es un nombre; los de prueba se omiten")
        self.assertEqual([n for _, n, _ in self.r.proponer(leads, sesiones, {}, incluir_pruebas=True)], ["Rildo"])

    def test_el_nombre_del_chat_reemplaza_al_de_perfil_pero_no_al_manual(self):
        leads = [{"id": 1, "phone": "51900000001", "full_name": "Sari 🌸", "full_name_source": "whatsapp_profile"},
                 {"id": 2, "phone": "51900000002", "full_name": "Rosa", "full_name_source": "manual"},
                 {"id": 3, "phone": "51900000003", "full_name": "Ana Díaz", "full_name_source": "whatsapp_profile"}]
        sesiones = {"51900000001": "Sara Jiménez", "51900000002": "Rosa Díaz", "51900000003": "Ana Díaz"}
        propuestas = {lead["phone"]: nombre for lead, nombre, _ in self.r.proponer(leads, sesiones, {})}
        self.assertEqual(propuestas, {"51900000001": "Sara Jiménez"})

    def test_sin_pedir_el_nombre_no_toma_frases_sueltas(self):
        mensajes = [{"direction": "inbound", "content": "Genaro Pérez"}]
        self.assertEqual(self.r.proponer_nombre(None, mensajes), (None, None))
        self.assertEqual(self.r.proponer_nombre(None, [{"direction": "inbound", "content": "Hola, me llamo Rosa Díaz"}])[0], "Rosa Díaz")
