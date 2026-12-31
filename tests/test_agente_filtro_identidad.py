"""Pruebas del 24/12: el filtro corto (dónde, cuánto, cuándo) con zona y presupuesto, la identidad de asistente virtual,
el modelo listo después de horas sin uso y los ensayos de conversaciones completas en la sombra. Sin red."""
import unittest
from unittest import mock

import requests

from agente import bucle, campana, guardas, instrucciones, memoria, modelos, sombra
from test_agente import REF, HTTPFalso, Inventario, anthropic_final
from test_agente_guardas import Escenario, ModeloFalso, codigos, llamada, responder


def canonico(nombre):
    return {"surco": "Surco", "santiago de surco": "Surco", "chorrillos": "Chorrillos"}.get(nombre.casefold())


class FiltroTest(unittest.TestCase):
    def test_guarda_zona_y_presupuesto_con_moneda(self):
        e = Escenario("Busco en santiago de surco hasta 200000 dolares")
        e.herramientas.escritura.distrito_valido = canonico
        self.assertTrue(e.llamar("guardar_dato_del_lead", campo="zona", valor="santiago de surco",
                                 cita="santiago de surco")["ok"])
        self.assertEqual(e.llamar("guardar_dato_del_lead", campo="presupuesto", valor="200000 dolares",
                                  cita="200000 dolares")["guardado"], "US$ 200,000")
        self.assertTrue(memoria.busca_en_otra_zona(e.memoria))
        self.assertEqual(memoria.pendiente(e.memoria), ["plazo", "nombre"])
        cambios = campana.criterios(e.memoria)
        self.assertEqual((cambios["budget_max"], cambios["currency"], cambios["districts"]), (200000, "USD", ["Surco"]))

    def test_las_zonas_se_suman(self):
        e = Escenario("Chorrillos o Surco")
        e.herramientas.escritura.distrito_valido = canonico
        e.llamar("guardar_dato_del_lead", campo="zona", valor="Chorrillos", cita="Chorrillos")
        e.llamar("guardar_dato_del_lead", campo="zona", valor="Surco", cita="Surco")
        self.assertEqual(e.memoria["lead"]["zona"]["distritos"], ["Chorrillos", "Surco"])
        self.assertFalse(memoria.busca_en_otra_zona(e.memoria))

    def test_no_supone_moneda_ni_miles(self):
        e = Escenario("hasta 300 mil. o 350")
        sin_moneda = e.llamar("guardar_dato_del_lead", campo="presupuesto", valor="300 mil", cita="hasta 300 mil")
        self.assertIn("falta", sin_moneda)
        self.assertNotIn("currency", campana.criterios(e.memoria))
        self.assertFalse(e.llamar("guardar_dato_del_lead", campo="presupuesto", valor="350 mil", cita="350")["ok"])

    def test_no_insiste_con_el_nombre(self):
        e = Escenario("Surco")
        e.antes["preguntado"] = {"nombre": [0]}
        e.antes["turnos"] = 5
        self.assertIn("G6", codigos(e.revisar("Entendido 😊 ¿Me dices tu nombre?")))
        self.assertFalse(memoria.se_puede_preguntar(e.antes, "nombre"))
        self.assertTrue(memoria.se_puede_preguntar(e.antes, "plazo"))
        e.antes["preguntado"] = {"plazo": [4]}
        self.assertFalse(memoria.se_puede_preguntar(e.antes, "plazo"))

    def test_el_turno_recuerda_lo_que_pregunto(self):
        modelo = ModeloFalso([responder("¡Hola! ¿Para cuándo lo necesitas?")])
        resultado = bucle.atender(modelo, Inventario(), {"campaign": {"ref": REF, "step": "name"}}, "hola")
        self.assertEqual(resultado.origen, "agente")
        self.assertEqual(resultado.estado["agente"]["preguntado"], {"plazo": [0]})


class EnsayoDeDiciembreTest(unittest.TestCase):
    """Lo que falló al repetir conversaciones reales de diciembre (mensajes reescritos)."""

    def test_preguntar_por_un_monto_incompleto(self):
        e = Escenario("350 con cochera")
        self.assertEqual(e.revisar("¿Hablas de 350 mil soles o 350 mil dólares?"), [])
        self.assertIn("G1", codigos(e.revisar("Tu presupuesto es de 350 mil soles")))

    def test_no_hay_alquileres(self):
        e = Escenario("¿Habrá en alquiler?")
        self.assertEqual(e.revisar("No tenemos alquileres, solo departamentos en venta 😊"), [])
        self.assertIn("G2", codigos(e.revisar("Tenemos varias opciones en Surco 😊")))

    def test_repetir_el_pedido_no_es_un_dato(self):
        e = Escenario("Quiero con cochera y máximo piso 3")
        self.assertEqual(e.revisar("Entendido, buscas con cochera y en un piso bajo 😊"), [])
        self.assertIn("G2", codigos(e.revisar("Este departamento tiene cochera 😊")))
        antes = Escenario("Que haya bus a la universidad", historial=[{"rol": "cliente", "texto": "350 con cochera"}])
        self.assertEqual(antes.revisar("Entendido, buscas con cochera y con transporte 😊"), [])

    def test_repetir_que_no_tiene_cochera(self):
        e = Escenario("Quiero con cochera")
        ficha = next(r for r in e.herramientas.registro if r["nombre"] == "ficha_unidad")["resultado"]
        ficha["estacionamiento"] = {"valor": "no tiene estacionamiento incluido", "estado": "confirmado", "fuente": "x"}
        self.assertNotIn("G2", codigos(e.revisar("Tienes razón, este departamento no tiene cochera.")))
        self.assertIn("G2", codigos(e.revisar("Este departamento tiene cochera.")))
        ficha["estacionamiento"] = {"valor": "1 estacionamiento", "estado": "confirmado", "fuente": "x"}
        self.assertIn("G2", codigos(e.revisar("Este departamento no tiene cochera.")))

    def test_los_requisitos_del_cliente(self):
        e = Escenario("Busco con cochera y máximo piso 3")
        self.assertNotIn("G2", codigos(e.revisar("Un asesor te busca opciones con tus requisitos 😊")))
        self.assertIn("G2", codigos(e.revisar("Los requisitos son DNI y boletas.")))

    def test_marzo_del_ano_que_viene(self):
        e = Escenario("Para marzo. 2027")
        e.herramientas.escritura.ahora = "2026-12-28T15:00:00+00:00"
        e.llamar("guardar_dato_del_lead", campo="plazo", valor="marzo", cita="Para marzo")
        e.llamar("guardar_dato_del_lead", campo="plazo", valor="2027", cita="2027")
        self.assertEqual(e.memoria["lead"]["plazo"]["valor"], "marzo 2027")

    def test_este_ano_en_diciembre_es_ya(self):
        for hoy, esperado in (("2026-12-26T12:00:00+00:00", "inmediato"), ("2026-10-01T15:00:00+00:00", "1_3_meses"),
                              ("2026-02-01T15:00:00+00:00", "6_12_meses")):
            e = Escenario("Si se puede para este año")
            e.herramientas.escritura.ahora = hoy
            e.llamar("guardar_dato_del_lead", campo="plazo", valor="6_12_meses", cita="para este año")
            self.assertEqual(e.memoria["lead"]["plazo"]["valor"], esperado)

    def _sin_preguntas(self, e, mensaje):
        revision = guardas.Revision(mensaje=mensaje, hechos_usados=[], registro=e.herramientas.registro,
                                    acciones=e.herramientas.acciones, memoria_antes=e.antes, memoria=e.memoria,
                                    mensajes_cliente=e.mensajes_cliente)
        return guardas.sin_preguntas_de_mas(revision)

    def test_se_quita_la_pregunta_que_sobra(self):
        e = Escenario("Quiero con cochera")
        e.antes.update(preguntado={"se_adapta": [0, 3]}, turnos=6)
        self.assertEqual(self._sin_preguntas(e, "Entiendo, no tiene cochera 😊 Para buscarte opciones, ¿en qué zona "
                                                "te gustaría vivir?"), "Entiendo, no tiene cochera 😊")
        self.assertEqual(self._sin_preguntas(e, "Entiendo. ¿Qué zona prefieres? ¿Para cuándo lo necesitas?"),
                         "Entiendo. ¿Para cuándo lo necesitas?")
        self.assertEqual(self._sin_preguntas(e, "Este departamento no la incluye. ¿Qué zona prefieres? Puede ser cerca "
                                                "o lejos 🚗"), "Este departamento no la incluye.")
        # Si no queda nada que decir, la IA lo escribe de nuevo.
        self.assertEqual(self._sin_preguntas(e, "¿En qué zona buscas?"), "¿En qué zona buscas?")

    def test_la_ficha_ya_trae_su_pregunta(self):
        e = Escenario("Info")
        e.herramientas.acciones.append({"tipo": "enviar_ficha", "referencia": REF})
        self.assertEqual(self._sin_preguntas(e, "¡Hola! Te comparto la ficha del departamento. ¿Buscas en esta zona?"),
                         "¡Hola! Te comparto la ficha del departamento.")

    def test_los_dormitorios_de_la_ficha_no_piden_otra_vuelta(self):
        e = Escenario("Hola, vengo del anuncio del depa de 3 dormitorios")
        e.llamar("ficha_unidad", referencia=REF)
        self.assertNotIn("G2", codigos(e.revisar("Te ayudo con el departamento de 3 dormitorios.")))

    def test_la_zona_no_se_pregunta_tres_veces(self):
        e = Escenario("ok")
        e.antes.update(preguntado={"se_adapta": [0, 3]}, turnos=6)
        self.assertIn("G6", codigos(e.revisar("¿La zona te queda bien?")))


class LecturasTest(unittest.TestCase):
    def test_cada_dato_se_lee_una_vez_por_turno(self):
        inventario = Inventario()
        modelo = ModeloFalso([llamada("enviar_ficha", referencia=REF), responder("Te comparto la ficha 😊")])
        resultado = bucle.atender(modelo, inventario, {"campaign": {"ref": REF, "step": "name"}}, "Info")
        self.assertEqual(resultado.origen, "agente")
        self.assertIn("S/ 285,000", resultado.ficha)
        self.assertEqual(inventario.lecturas, 1)
        bucle.atender(ModeloFalso([responder("¡Hola! Te ayudo 😊")]), inventario, {"campaign": {"ref": REF}}, "hola")
        self.assertEqual(inventario.lecturas, 2, "nada queda guardado para el turno siguiente")


class IdentidadTest(unittest.TestCase):
    def test_se_presenta_como_virtual(self):
        e = Escenario("hola")
        self.assertIn("G8", codigos(e.revisar("¡Hola! Soy Cecilia, de CREENZIA Inversiones 😊")))
        self.assertNotIn("G8", codigos(e.revisar("¡Hola! Soy Cecilia, asistente virtual de CREENZIA Inversiones 😊")))

    def test_lo_aclara_si_le_preguntan(self):
        for pregunta in ("¿Eres una persona?", "hablo con un robot?", "¿eres un bot?"):
            e = Escenario(pregunta)
            with self.subTest(pregunta=pregunta):
                self.assertIn("G8", codigos(e.revisar("¡Claro! Cuéntame qué buscas 😊")))
                self.assertNotIn("G8", codigos(e.revisar("Soy un asistente virtual, no una persona 😊")))
        self.assertIn("G8", codigos(Escenario("hola").revisar("Soy una asesora de CREENZIA 😊")))

    def test_las_instrucciones_lo_piden(self):
        self.assertIn("Nunca dices ni das a entender que eres una persona", instrucciones.INSTRUCCIONES)


class ModeloListoTest(unittest.TestCase):
    def setUp(self):
        modelos._ultimo_uso.clear()
        self.addCleanup(modelos._ultimo_uso.clear)

    def test_solo_llama_tras_horas_sin_uso(self):
        http = HTTPFalso((200, anthropic_final()), (200, anthropic_final()))
        haiku = modelos.Anthropic("claude-haiku-5-5", "clave", post=http)
        fijo, herramientas = bucle.pedido_fijo()
        ahora = [100.0]
        reloj = lambda: ahora[0]  # noqa: E731
        self.assertEqual(modelos.mantener_listo((haiku, None), fijo, herramientas, reloj=reloj), ["claude-haiku-5-5"])
        self.assertEqual(modelos.mantener_listo((haiku, None), fijo, herramientas, reloj=reloj), [])
        ahora[0] += modelos.CADA_CUANTO
        self.assertEqual(modelos.mantener_listo((haiku, None), fijo, herramientas, reloj=reloj), ["claude-haiku-5-5"])

    def test_un_fallo_al_preparar_no_lanza(self):
        post = mock.Mock(side_effect=requests.ConnectionError())
        haiku = modelos.Anthropic("claude-haiku-5-5", "clave", post=post)
        self.assertEqual(modelos.mantener_listo((haiku,), *bucle.pedido_fijo()), [])

    def test_si_el_primer_intento_se_demora_el_segundo_va_sin_compilar(self):
        bien = mock.Mock(status_code=200, headers={})
        bien.json.return_value = {"content": [{"type": "text", "text": "Hola"}], "stop_reason": "end_turn", "usage": {}}
        post = mock.Mock(side_effect=[requests.ReadTimeout(), bien])
        haiku = modelos.Anthropic("claude-haiku-5-5", "clave", post=post, dormir=lambda s: None)
        haiku.responder("x", [{"rol": "usuario", "texto": "hola"}], bucle.pedido_fijo()[1], limite=20)
        primero, segundo = [ll.kwargs for ll in post.call_args_list]
        self.assertLessEqual(primero["timeout"], modelos.PRIMER_INTENTO)
        self.assertTrue(all(h["strict"] for h in primero["json"]["tools"]))
        self.assertFalse(any("strict" in h for h in segundo["json"]["tools"]))


class EnsayoTest(unittest.TestCase):
    def test_el_ensayo_ve_sus_propias_respuestas(self):
        guardado = {}

        class Cola:
            def __init__(self, textos):
                self.textos = textos

            def tomar(self, limite):
                if not self.textos:
                    return []
                texto = self.textos.pop(0)
                return [{"message_id": texto, "phone": "ensayo-1", "memoria": guardado.get("memoria"), "historial": [],
                         "entrada": {"ensayo": True, "texto": texto,
                                     "estado": {"campaign": {"ref": REF, "step": "name"}}}}]

            def guardar(self, message_id, resultado=None, memoria=None, error=None):
                self.error = error
                guardado["memoria"] = memoria

        cola = Cola(["hola", "enero"])
        modelo = ModeloFalso([responder("¡Hola! ¿Para cuándo lo necesitas?")], [responder("¡Perfecto!")])
        sombra.procesar(cola, Inventario(), (modelo, None))
        sombra.procesar(cola, Inventario(), (modelo, None))
        self.assertIsNone(cola.error)
        self.assertEqual([d["content"] for d in guardado["memoria"][sombra.CLAVE_ENSAYO]],
                         ["hola", "¡Hola! ¿Para cuándo lo necesitas?", "enero", "¡Perfecto!"])
        self.assertIn("¡Hola! ¿Para cuándo lo necesitas?", str(modelo.recibido[1]))


if __name__ == "__main__":
    unittest.main()
