"""Pruebas de la llamada a la hora que elige el cliente (16/12): cuando el lead pasó el filtro, el agente pregunta
"¿a qué hora te llamo?", revisa que esa hora esté libre en la agenda y deja la tarea en el CRM. Nada sale a la red.

Los nombres, las tareas y las fechas son inventados (tests/test_agente.py).
"""
import unittest

from agente import agenda, campana, instrucciones, memoria
from test_agente import REF
from test_agente_agenda import AHORA, DOMINGO, LUNES, AgendaFalsa, Supabase, Turno

LLENO = {"nombre": {"valor": "Ana", "fuente": "cliente"}, "se_adapta": {"valor": "si", "texto": "sí me gusta"},
         "plazo": {"valor": "1_3_meses", "texto": "en dos meses"},
         "forma_pago": {"valor": "credito_hipotecario", "texto": "con crédito"}}


class AgendarLlamadaTest(unittest.TestCase):
    def test_hora_libre_queda_agendada_con_la_tarea(self):
        t = Turno("Llámame el lunes a las 7 de la noche")
        t.memoria["lead"].update(LLENO)
        r = t.llamar("agendar_llamada", fecha=LUNES, hora="19:00", cita="el lunes a las 7 de la noche")
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["cita"], {"dia": "lunes 9/3", "hora": "7:00 p. m."})
        accion = t.herramientas.acciones[-1]
        tarea = campana.tarea_de_llamada(t.herramientas.acciones)
        self.assertEqual(tarea, accion["tarea"])
        self.assertEqual(tarea["title"], "Llamar a Ana (cliente)")
        self.assertEqual(tarea["due_at"], "2026-03-09T19:00:00-05:00")
        self.assertTrue(tarea["detail"].startswith(agenda.MARCA_LLAMADA))
        self.assertIn("forma de pago: con crédito", tarea["detail"])
        self.assertEqual(t.memoria["llamada"]["cuando"], "lunes 9/3 a las 7:00 p. m.")
        self.assertFalse(agenda.ES_VISITA.search(tarea["title"]))
        # La confirmación con el día y la hora pasa las guardas (cifras y promesas).
        self.assertEqual(t.revisar("¡Listo Ana! Te llamamos el lunes 9/3 a las 7:00 p. m. 😊"), [])

    def test_si_choca_propone_horas_cercanas_libres(self):
        t = Turno("A las 2 de la tarde")
        r = t.llamar("agendar_llamada", fecha=DOMINGO, hora="14:00", cita="A las 2 de la tarde")
        self.assertFalse(r["ok"])
        self.assertIn("14:15", r["error"])
        self.assertIn("13:45", r["error"])
        self.assertEqual(t.herramientas.acciones, [])

    def test_rechaza_cita_inventada_horario_y_agenda_caida(self):
        t = Turno("A las 7")
        self.assertFalse(t.llamar("agendar_llamada", fecha=LUNES, hora="19:00", cita="a las 8")["ok"])
        self.assertFalse(t.llamar("agendar_llamada", fecha=LUNES, hora="23:00", cita="A las 7")["ok"])
        caida = Turno("A las 7", fuente=AgendaFalsa(error=RuntimeError("sin red")))
        r = caida.llamar("agendar_llamada", fecha=LUNES, hora="19:00", cita="A las 7")
        self.assertFalse(r["ok"])
        self.assertIn("derivar_a_asesor", r["error"])

    def test_sin_nombre_el_titulo_solo_lleva_cliente(self):
        inicio = agenda.en_lima("2026-03-09T19:00:00-05:00")
        t = agenda.tarea_de_llamada(inicio, "Ana (hija)")
        self.assertEqual(t["title"].count("("), 1)
        self.assertEqual(agenda.tarea_de_llamada(inicio)["title"], "Llamar al lead del WhatsApp (cliente)")


class CrearLlamadaTest(unittest.TestCase):
    TAREA = agenda.tarea_de_llamada(agenda.en_lima("2026-03-09T19:00:00-05:00"), "Ana")

    def test_crea_la_tarea_y_actualiza_el_ultimo_contacto(self):
        base = Supabase()
        self.assertEqual(agenda.crear_llamada(base.agenda(), "51900000001", self.TAREA, AHORA), "creada")
        (creada,) = base.creadas
        self.assertEqual((creada["title"], creada["lead_id"], creada["assigned_to"]),
                         ("Llamar a Ana (cliente)", "lead-1", "asesor-1"))
        (filtro, cambio), = base.corregidas
        self.assertEqual(filtro["id"], "eq.lead-1")
        self.assertEqual(cambio, {"last_contact_at": "2026-03-07T23:08:00+00:00"})

    def test_mueve_la_que_ya_eligio_y_no_duplica(self):
        vieja = {"id": "t-5", "title": "Llamar a Ana (cliente)", "detail": agenda.MARCA_LLAMADA + ": antes",
                 "due_at": "2026-03-09T20:00:00+00:00"}
        base = Supabase(tareas=[vieja])
        self.assertEqual(agenda.crear_llamada(base.agenda(), "51900000001", self.TAREA, AHORA), "movida")
        self.assertEqual(base.creadas, [])
        igual = Supabase(tareas=[{**vieja, "due_at": "2026-03-10T00:00:00+00:00"}])
        self.assertEqual(agenda.crear_llamada(igual.agenda(), "51900000001", self.TAREA, AHORA), "ya_estaba")
        self.assertEqual(agenda.crear_llamada(Supabase(leads=[]).agenda(), "5190", self.TAREA, AHORA), "sin_lead")

    def test_si_falla_el_turno_sigue(self):
        rota = Supabase(falla=RuntimeError("sin red"))
        self.assertEqual(campana.agendar_llamada(rota.agenda(), "51900000001", self.TAREA), "error")
        self.assertIsNone(campana.agendar_llamada(rota.agenda(), "51900000001", None))


class ContextoTest(unittest.TestCase):
    def test_pide_la_hora_solo_con_el_filtro_completo(self):
        m = memoria.cargar({}, None)
        self.assertNotIn("llamada:", instrucciones.contexto(m, None, None, False, "hola", ahora=AHORA))
        m["lead"].update(LLENO)
        self.assertIn("llamada: preguntar la hora", instrucciones.contexto(m, None, None, False, "ok", ahora=AHORA))
        m["llamada"] = {"inicio": "x", "cuando": "lunes 9/3 a las 7:00 p. m."}
        self.assertIn("llamada: agendada para el lunes 9/3", instrucciones.contexto(m, None, None, False, "ok", ahora=AHORA))


if __name__ == "__main__":
    unittest.main()
