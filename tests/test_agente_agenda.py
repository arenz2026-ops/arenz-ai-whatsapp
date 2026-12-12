"""Pruebas de la agenda del agente IA (agente/agenda.py): antes de ofrecer o registrar una visita con hora, el agente
revisa las tareas pendientes del CRM. Nada sale a la red: la agenda es una lista en memoria.

Los nombres, las tareas y las fechas son inventados (tests/test_agente.py).
"""
import copy
import unittest
from datetime import datetime

from agente import agenda, bucle, campana, ficha, guardas, instrucciones, lectura, memoria
from agente.escritura import Escritura
from agente.herramientas import Herramientas
from test_agente import REF, Inventario

AHORA = "2026-03-07T18:08:00-05:00"      # sábado, 6:08 p. m. en Lima
DOMINGO, LUNES = "2026-03-08", "2026-03-09"
CERCANO = "Estacionamiento cercano en alquiler, aprox. S/ 250/mes"


def tarea(titulo, dia, hora):
    return {"title": titulo, "due_at": f"{dia}T{hora}:00-05:00"}


# Un domingo con dos visitas en la mañana y dos llamadas en la tarde.
TAREAS = [tarea("Revisar WhatsApp de Ana (cliente)", DOMINGO, "09:00"),
          tarea("Visita Jr. Ficticio con Ana (cliente)", DOMINGO, "10:00"),
          tarea("Visita Jr. Ficticio con Beto (cliente)", DOMINGO, "11:00"),
          tarea("Llamar a Carla (cliente)", DOMINGO, "14:00"),
          tarea("Llamar a Dario (cliente)", DOMINGO, "16:30")]


class AgendaFalsa:
    def __init__(self, tareas=TAREAS, error=None):
        self.lista, self.error, self.consultas = tareas, error, 0

    def tareas(self, desde, hasta):
        self.consultas += 1
        if self.error:
            raise self.error
        return [t for t in self.lista if desde <= datetime.fromisoformat(t["due_at"]) < hasta]


def horas(resultado, clave="horas_libres"):
    return [h["hora"] for h in resultado[clave]]


class ConsultarTest(unittest.TestCase):
    def test_solo_ofrece_las_horas_sin_tareas(self):
        tarde = agenda.consultar(AgendaFalsa(), DOMINGO, "tarde", AHORA)
        self.assertEqual((tarde["estado"], tarde["dia"]), ("libre", "domingo 8/3"))
        # 14:00 tiene una llamada (15 min) y la visita de las 16:00 chocaría con la llamada de las 16:30.
        self.assertEqual(horas(tarde), ["13:00", "15:00", "17:00"])
        self.assertEqual(tarde["horas_libres"][1]["texto"], "3:00 p. m.")

    def test_una_visita_ocupa_una_hora_y_otra_tarea_quince_minutos(self):
        manana = agenda.consultar(AgendaFalsa(), DOMINGO, "manana", AHORA)
        # 9:00 revisar WhatsApp, 10:00 y 11:00 visitas de una hora: solo queda el mediodía.
        self.assertEqual((manana["estado"], horas(manana)), ("libre", ["12:00"]))
        self.assertEqual(agenda.verificar(AgendaFalsa(), DOMINGO, "10:30", AHORA)[0], "ocupada")
        self.assertEqual(agenda.verificar(AgendaFalsa(), DOMINGO, "14:30", AHORA)[0], "libre")
        self.assertEqual(agenda.verificar(AgendaFalsa(), DOMINGO, "14:00", AHORA)[0], "ocupada")

    def test_franja_llena_ofrece_el_resto_del_dia(self):
        llena = [tarea("Visita con Ana (cliente)", DOMINGO, f"{h:02d}:00") for h in range(9, 13)]
        r = agenda.consultar(AgendaFalsa(llena), DOMINGO, "manana", AHORA)
        self.assertEqual((r["estado"], r["horas_libres"]), ("ocupada", []))
        self.assertEqual(horas(r, "otras_horas_libres_ese_dia"), ["13:00", "14:00", "15:00", "16:00"])
        self.assertIn("No digas que la visita está registrada", r["indicacion"])

    def test_dia_sin_tareas_esta_libre_de_nueve_a_seis(self):
        r = agenda.consultar(AgendaFalsa([]), LUNES, "cualquiera", AHORA)
        self.assertEqual(horas(r), ["09:00", "10:00", "11:00", "12:00"])
        self.assertEqual(agenda.verificar(AgendaFalsa([]), LUNES, "17:00", AHORA)[0], "libre")
        for hora in ("08:00", "17:30", "18:00", "10:15"):
            with self.subTest(hora=hora):
                self.assertEqual(agenda.verificar(AgendaFalsa([]), LUNES, hora, AHORA)[0], "ocupada")

    def test_dos_horas_de_anticipacion(self):
        ahora = "2026-03-08T13:30:00-05:00"
        self.assertEqual(horas(agenda.consultar(AgendaFalsa([]), DOMINGO, "tarde", ahora)), ["16:00", "17:00"])
        self.assertEqual(agenda.verificar(AgendaFalsa([]), DOMINGO, "15:00", ahora)[0], "ocupada")

    def test_fechas_que_no_se_ofrecen(self):
        for fecha in ("2026-03-06", "2026-03-30", "mañana", ""):
            with self.subTest(fecha=fecha):
                self.assertFalse(agenda.consultar(AgendaFalsa(), fecha, "tarde", AHORA)["ok"])
        self.assertFalse(agenda.consultar(AgendaFalsa(), DOMINGO, "noche", AHORA)["ok"])

    def test_sin_agenda_no_se_confirma_nada(self):
        for fuente in (None, AgendaFalsa(error=RuntimeError("supabase caído"))):
            with self.subTest(fuente=fuente):
                r = agenda.consultar(fuente, DOMINGO, "tarde", AHORA)
                self.assertEqual((r["ok"], r["estado"]), (True, "no_disponible"))
                self.assertNotIn("horas_libres", r)
                self.assertEqual(agenda.verificar(fuente, DOMINGO, "15:00", AHORA), ("no_disponible", None))

    def test_lee_las_tareas_pendientes_del_crm(self):
        pedidos = []

        class Respuesta:
            def raise_for_status(self):
                pass

            def json(self):
                return TAREAS

        def pedir(url, **opciones):
            pedidos.append((url, opciones))
            return Respuesta()

        class Memoria:
            url, headers = "https://ejemplo.supabase.test", {"apikey": "clave-de-prueba"}

        r = agenda.consultar(agenda.Agenda(Memoria(), pedir=pedir), DOMINGO, "tarde", AHORA)
        self.assertEqual(horas(r), ["13:00", "15:00", "17:00"])
        url, opciones = pedidos[0]
        self.assertEqual(url, "https://ejemplo.supabase.test/rest/v1/crm_tasks")
        self.assertIn(("done_at", "is.null"), opciones["params"])
        self.assertIn(("select", "title,due_at"), opciones["params"])

    def test_el_calendario_del_contexto(self):
        hoy, proximos = agenda.calendario(AHORA)
        self.assertEqual(hoy, "Hoy es sábado 2026-03-07, 6:08 p. m. (hora de Lima).")
        self.assertIn("mañana domingo = 2026-03-08, lunes = 2026-03-09", proximos)
        self.assertIn(hoy, instrucciones.contexto(memoria.nueva(), None, None, True, "hola", ahora=AHORA))


class Turno:
    """Un turno con herramientas reales sobre el inventario de prueba y una agenda en memoria."""

    def __init__(self, cliente, fuente="con_tareas", estado=None):
        self.agenda = AgendaFalsa() if fuente == "con_tareas" else fuente
        self.inventario = Inventario()
        self.antes = memoria.cargar(estado or {}, None)
        self.memoria = copy.deepcopy(self.antes)
        self.mensajes = [cliente]
        self.herramientas = Herramientas(self.inventario, self.memoria, self.mensajes, agenda=self.agenda, ahora=AHORA)
        bucle._precargar(self.herramientas, self.memoria)

    def llamar(self, nombre, **argumentos):
        return self.herramientas.ejecutar(nombre, argumentos)

    def revisar(self, mensaje, hechos=()):
        return guardas.resumen(guardas.revisar(guardas.Revision(
            mensaje=mensaje, hechos_usados=list(hechos), registro=self.herramientas.registro,
            acciones=self.herramientas.acciones, memoria_antes=self.antes, memoria=self.memoria, historial=[],
            mensajes_cliente=self.mensajes, internos=bucle._internos(self.inventario, self.herramientas.registro, {}))))


class RegistrarVisitaTest(unittest.TestCase):
    def test_con_una_hora_libre_queda_registrada_con_dia_y_hora(self):
        t = Turno("Mañana a las 3 de la tarde")
        r = t.llamar("registrar_visita", referencia=REF, preferencia="Mañana a las 3 de la tarde", fecha=DOMINGO,
                     hora="15:00")
        self.assertEqual((r["ok"], r["agenda"], r["cita"]), (True, "libre", {"dia": "domingo 8/3", "hora": "3:00 p. m."}))
        self.assertEqual(t.memoria["visitas_con_hora"], {REF: "domingo 8/3 a las 3:00 p. m."})
        accion = t.herramientas.acciones[-1]
        self.assertEqual((accion["inicio"], accion["cuando"]),
                         ("2026-03-08T15:00:00-05:00", "domingo 8/3 a las 3:00 p. m."))
        self.assertIn("hora preliminar", r["hecho"])
        self.assertEqual(t.revisar("¡Listo! Dejé tu visita para el domingo 8/3 a las 3:00 p. m. como hora preliminar; un "
                                   "asesor gestiona la visita y te confirma 🏡"), [])
        # La hora es preliminar: la visita la confirma un asesor, nunca el agente.
        for mensaje in ("¡Listo! Tu visita quedó confirmada para el domingo 8/3 a las 3:00 p. m. 🏡",
                        "Te confirmo tu visita para el domingo 8/3 a las 3:00 p. m. 🏡"):
            with self.subTest(mensaje=mensaje):
                self.assertIn("G3", t.revisar(mensaje))
        self.assertEqual(t.revisar("Tu visita del domingo 8/3 a las 3:00 p. m. aún no está confirmada; un asesor te "
                                   "confirma 🏡"), [])
        self.assertIn("G3", t.revisar("¡Listo! Registré tu visita para el domingo 8/3 a las 4:00 p. m. 🏡"))

    def test_una_hora_ocupada_no_se_registra(self):
        t = Turno("Mañana a las 10")
        r = t.llamar("registrar_visita", referencia=REF, preferencia="Mañana a las 10", fecha=DOMINGO, hora="10:00")
        self.assertFalse(r["ok"])
        self.assertIn("ya está ocupada", r["error"])
        self.assertIn("12:00 p. m.", r["error"])
        self.assertEqual((t.herramientas.acciones, t.memoria["visitas"]), ([], []))
        self.assertIn("G3", t.revisar("¡Listo! Registré tu visita para mañana 🏡"))

    def test_fecha_y_hora_van_juntas(self):
        t = Turno("Mañana en la tarde")
        self.assertFalse(t.llamar("registrar_visita", referencia=REF, preferencia="Mañana en la tarde", fecha=DOMINGO,
                                  hora="")["ok"])

    def test_sin_agenda_queda_una_solicitud_que_confirma_un_asesor(self):
        for fuente in (None, AgendaFalsa(error=RuntimeError("supabase caído"))):
            with self.subTest(fuente=fuente):
                t = Turno("Mañana a las 3 de la tarde", fuente=fuente)
                self.assertEqual(t.llamar("consultar_agenda", fecha=DOMINGO, franja="tarde")["estado"], "no_disponible")
                r = t.llamar("registrar_visita", referencia=REF, preferencia="Mañana a las 3 de la tarde",
                             fecha=DOMINGO, hora="15:00")
                self.assertEqual((r["ok"], r["agenda"]), (True, "sin_hora"))
                self.assertNotIn("cita", r)
                self.assertEqual(t.memoria["visitas_con_hora"], {})
                self.assertNotIn("inicio", t.herramientas.acciones[-1])
                self.assertEqual(t.revisar("Registré tu solicitud de visita; un asesor te confirmará el día y la hora "
                                           "😊"), [])
                self.assertIn("G3", t.revisar("¡Listo! Tu visita quedó registrada para mañana por la tarde 🏡"))

    def test_una_solicitud_sin_hora_puede_pasar_a_tener_hora(self):
        t = Turno("El lunes a las 10")
        self.assertEqual(t.llamar("registrar_visita", referencia=REF, preferencia="sin_preferencia")["agenda"], "sin_hora")
        r = t.llamar("registrar_visita", referencia=REF, preferencia="El lunes a las 10", fecha=LUNES, hora="10:00")
        self.assertEqual((r["agenda"], r.get("ya_registrada")), ("libre", None))
        otra = t.llamar("registrar_visita", referencia=REF, preferencia="El lunes a las 10", fecha=LUNES, hora="11:00")
        self.assertTrue(otra["ya_registrada"])
        self.assertIn("lunes 9/3 a las 10:00 a. m.", otra["hecho"])

    def test_el_asesor_recibe_la_hora_propuesta(self):
        t = Turno("Mañana a las 3 de la tarde")
        t.llamar("registrar_visita", referencia=REF, preferencia="Mañana a las 3 de la tarde", fecha=DOMINGO, hora="15:00")
        derivacion = campana.derivacion(t.herramientas.acciones, "Mañana a las 3 de la tarde")
        self.assertEqual(derivacion["request_type"], "visit")
        self.assertIn("domingo 8/3 a las 3:00 p. m.", derivacion["detalle"])


class DniParaLaVisitaTest(unittest.TestCase):
    """Tras acordar la hora preliminar, el agente pide el DNI de quienes irán, para gestionar la visita. Los números
    son inventados."""
    PEDIDO = ("¡Perfecto! Dejé tu visita para el domingo 8/3 a las 3:00 p. m. como hora preliminar 🏡 Pásame tu DNI y el "
              "de quienes te acompañarán, por favor, para gestionar la visita, y te confirmo.")

    def con_visita(self, cliente):
        t = Turno(cliente)
        t.llamar("registrar_visita", referencia=REF, preferencia="sin_preferencia", fecha=DOMINGO, hora="15:00")
        return t

    def test_el_pedido_pasa_las_guardas(self):
        t = self.con_visita("A las 3")
        self.assertEqual(t.revisar(self.PEDIDO), [])
        self.assertIn("para gestionar la visita, y te confirmo", instrucciones.INSTRUCCIONES)
        contexto = instrucciones.contexto(t.memoria, None, None, False, "hola", ahora=AHORA)
        self.assertIn("DNI para gestionar la visita: pendiente", contexto)
        # Sin una visita registrada con su hora, el DNI no se pide.
        self.assertIn("G4", Turno("Quiero visitarlo").revisar("Pásame tu DNI, por favor, para gestionar la visita."))

    def test_se_guarda_solo_en_la_memoria_del_lead(self):
        t = self.con_visita("El mío es 40000001 y el de mi hermana 40000002")
        r = t.llamar("guardar_dato_del_lead", campo="dni_visitantes", valor="40000001, 40000002",
                     cita="El mío es 40000001 y el de mi hermana 40000002")
        self.assertEqual((r["ok"], r["guardado"]), (True, "2 DNI"))
        self.assertEqual(t.memoria["lead"]["dni_visitantes"]["valor"], "40000001, 40000002")
        # El número no sale de la memoria: ni a las acciones (traza del turno) ni a la solicitud del asesor.
        self.assertNotIn("4000000", str(t.herramientas.acciones) + str(r))
        self.assertNotIn("4000000", str(campana.derivacion(t.herramientas.acciones, "sí")))
        self.assertNotIn("4000000", str(campana.criterios(t.memoria)))
        contexto = instrucciones.contexto(t.memoria, None, None, False, "hola", ahora=AHORA)
        self.assertIn("DNI para gestionar la visita: recibido", contexto)
        self.assertNotIn("4000000", contexto)
        self.assertEqual(memoria.cargar({"agente": t.memoria}, None)["lead"]["dni_visitantes"]["valor"],
                         "40000001, 40000002")
        # La respuesta no repite los números.
        self.assertEqual(t.revisar("¡Gracias! 😊 Con esto un asesor gestiona la visita y te confirma."), [])
        self.assertIn("G1", t.revisar("¡Gracias! Anoté el 40000001 😊"))

    def test_solo_numeros_de_dni_que_escribio_el_cliente(self):
        t = self.con_visita("mi dni es 40000001")
        for valor, cita in (("40000003", "mi dni es 40000001"), ("1234", "mi dni es 40000001"),
                            ("40000001 gana bien", "mi dni es 40000001"), ("400000011", "mi dni es 40000001")):
            with self.subTest(valor=valor):
                self.assertFalse(t.llamar("guardar_dato_del_lead", campo="dni_visitantes", valor=valor, cita=cita)["ok"])
        self.assertIsNone(t.memoria["lead"]["dni_visitantes"])

    def test_no_se_pide_sin_una_visita_registrada(self):
        t = Turno("mi dni es 40000001")
        self.assertFalse(t.llamar("guardar_dato_del_lead", campo="dni_visitantes", valor="40000001",
                                  cita="mi dni es 40000001")["ok"])


class GuardasDeAgendaTest(unittest.TestCase):
    def test_no_se_propone_una_hora_sin_consultar_la_agenda(self):
        t = Turno("¿Puedo ir mañana por la tarde?")
        self.assertIn("G3", t.revisar("¡Claro! Mañana tengo libre a las 3:00 p. m. 🏡 ¿Te queda bien?"))
        self.assertIn("G3", t.revisar("¡Claro! Puedes venir mañana por la tarde 🏡"))
        r = t.llamar("consultar_agenda", fecha=DOMINGO, franja="tarde")
        self.assertEqual(horas(r), ["13:00", "15:00", "17:00"])
        self.assertEqual(t.revisar("¡Claro! El domingo 8/3 tengo libre a las 3:00 p. m. o a las 5:00 p. m. 🏡 ¿Cuál te "
                                   "queda mejor?"), [])
        # Una hora que la agenda no devolvió no pasa: 2:00 p. m. tiene una llamada.
        self.assertIn("G3", t.revisar("¡Claro! El domingo tengo libre a las 2:00 p. m. 🏡 ¿Te queda bien?"))
        # Decir que la hora que pidió no tiene hueco sí pasa.
        t.mensajes.append("¿y a las 2?")
        self.assertEqual(t.revisar("A las 2:00 p. m. no tengo espacio, pero tengo libre a las 3:00 p. m. 🏡 ¿Te queda "
                                   "bien?"), [])

    def test_consultar_no_es_registrar(self):
        t = Turno("¿Puedo ir mañana por la tarde?")
        t.llamar("consultar_agenda", fecha=DOMINGO, franja="tarde")
        self.assertIn("G3", t.revisar("¡Listo! Registré tu visita para el domingo 8/3 a las 3:00 p. m. 🏡"))

    def test_la_visita_ya_registrada_con_hora_se_puede_recordar(self):
        estado = {"agente": {**memoria.nueva(), "unidad_en_foco": REF, "visitas": [REF],
                             "visitas_con_hora": {REF: "domingo 8/3 a las 3:00 p. m."}}}
        t = Turno("¿A qué hora era mi visita?", estado=estado)
        self.assertEqual(t.revisar("Tu visita está registrada para el domingo 8/3 a las 3:00 p. m., como hora "
                                   "preliminar 🏡"), [])
        contexto = instrucciones.contexto(t.memoria, None, None, False, "hola", ahora=AHORA)
        self.assertTrue(any("domingo 8/3 a las 3:00 p. m." in linea for linea in contexto.splitlines()))

    def test_las_instrucciones_piden_revisar_la_agenda(self):
        self.assertIn("consultar_agenda", instrucciones.INSTRUCCIONES)
        self.assertIn("sábado o domingo", instrucciones.INSTRUCCIONES)
        self.assertIn("nunca digas que la visita está confirmada", instrucciones.INSTRUCCIONES)
        self.assertNotIn("Registré tu visita para el sábado en la mañana; un asesor te confirmará la hora",
                         instrucciones.INSTRUCCIONES)


class EstacionamientoCercanoTest(unittest.TestCase):
    """El dato público "hay estacionamiento cerca en alquiler" llega a la IA aunque lleve un monto."""

    def setUp(self):
        self.inventario = Inventario()
        self.inventario.unidades[REF]["public"]["features"] = [CERCANO]

    def test_llega_a_la_ficha_de_la_unidad(self):
        datos = lectura.ficha_unidad(self.inventario, REF)
        self.assertEqual(datos["estacionamiento_cercano"]["valor"], CERCANO)
        self.assertEqual(datos["estacionamiento"]["valor"], "sin estacionamiento incluido")
        sin = lectura.ficha_unidad(Inventario(), REF)["estacionamiento_cercano"]
        self.assertIsNone(sin["valor"])

    def test_no_pasa_un_telefono_ni_un_dato_interno(self):
        for linea in ("Estacionamiento cercano en alquiler, llamar al 999 888 777",
                      "Estacionamiento en alquiler: comisión 3% para el portero"):
            with self.subTest(linea=linea):
                self.inventario.unidades[REF]["public"]["features"] = [linea]
                self.assertIsNone(lectura.ficha_unidad(self.inventario, REF)["estacionamiento_cercano"]["valor"])

    def test_sale_en_la_ficha_que_se_envia(self):
        self.assertIn(f"🅿️ {CERCANO}", ficha.armar_ficha(lectura.ficha_unidad(self.inventario, REF)))
        self.assertNotIn("🅿️", ficha.armar_ficha(lectura.ficha_unidad(Inventario(), REF)))

    def test_la_respuesta_puede_decirlo_con_su_monto(self):
        t = Turno("¿Tiene estacionamiento?")
        t.inventario.unidades[REF]["public"]["features"] = [CERCANO]
        t.llamar("ficha_unidad", referencia=REF)
        mensaje = ("Este departamento no tiene estacionamiento incluido 🚗 Hay estacionamiento cercano en alquiler, "
                   "aprox. S/ 250 al mes.")
        self.assertEqual(t.revisar(mensaje, ["estacionamiento", "estacionamiento_cercano"]), [])
        self.assertIn("G1", t.revisar(mensaje.replace("250", "180"), ["estacionamiento", "estacionamiento_cercano"]))


if __name__ == "__main__":
    unittest.main()
