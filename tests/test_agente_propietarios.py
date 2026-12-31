"""Agente de propietarios (agente/propietarios.py y agente/captacion.py). Sin red: datos, agenda y modelo simulados."""
import os
import unittest
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qs, urlparse

from agente import captacion, propietarios as p
from agente.modelos import ErrorDelModelo, Respuesta
from eval.simulador_propietarios import AHORA, FICHA, PRIMER, Agenda, Almacen, Charla
from tests import test_crm_sombra as pg

ROOT = Path(__file__).resolve().parent.parent
SQL = (ROOT / "sql" / "agente_propietarios.sql").read_text(encoding="utf-8")
HOLA = "Soy el asistente virtual de CREENZIA Inversiones. "


class Guion:
    """Un modelo que sigue un guion: cada elemento es la lista de llamadas de una ronda, o un error."""
    modelo = "claude-haiku-5-5"

    def __init__(self, *rondas):
        self.rondas, self.vistos = list(rondas), []

    def responder(self, instrucciones, mensajes, herramientas, limite=None):
        self.vistos.append(mensajes[-1])
        ronda = self.rondas.pop(0)
        if isinstance(ronda, Exception):
            raise ronda
        llamadas = [{"id": f"c{i}", "nombre": n, "argumentos": a} for i, (n, a) in enumerate(ronda)]
        return Respuesta("", llamadas, {"modelo": self.modelo, "entrada": 1000, "salida": 100}, {"rol": "asistente", "texto": "", "llamadas": llamadas})


def di(mensaje, permiso="no_dice"):
    return ("responder", {"mensaje": mensaje, "permiso": permiso})


def datos(cita, **valores):
    return ("guardar_datos", {**dict.fromkeys(p.CAMPOS), "cita": cita, **valores})


class Base(unittest.TestCase):
    def setUp(self):
        self.enterContext(mock.patch.dict(os.environ, {"AGENTE_PROPIETARIOS": "prueba"}))

    def charla(self, *rondas, ficha=FICHA, compradores=0, primer=PRIMER, **extra):
        self.modelo = Guion(*rondas)
        return Charla([self.modelo], Almacen(ficha, compradores), primer=primer, **extra)


class ConversacionTest(Base):
    def test_hasta_la_cita(self):
        c = self.charla(
            [di(HOLA + "Gracias por responder. ¿En qué calle o condominio queda?", "si")],
            [datos("calle Inventada 120. Pido 350 mil soles", direccion="calle Inventada 120", precio=350000, moneda="PEN"),
             ("consultar_agenda", {"fecha": "", "franja": "cualquiera"})],
            [di("Gracias. La visita dura 30 minutos. ¿Le queda bien mañana miércoles a la 1:00 p. m. o a las 5:00 p. m.?")],
            [("agendar_visita", {"fecha": "2026-12-23", "hora": "17:00"})],
            [di("Listo, le reservo el miércoles 23/12 a las 5:00 p. m. Es una hora preliminar y el asesor se la confirma por aquí.")])
        c.decir("Sí, dígame")
        self.assertEqual((c.almacen.dueno_["permission"], c.almacen.dueno_["stage_code"]), ("si", "conversacion"))
        c.decir("calle Inventada 120. Pido 350 mil soles")
        self.assertEqual((c.almacen.dueno_["asking_price"], c.almacen.dueno_["address"]), (350000, "calle Inventada 120"))
        self.assertIn("5:00 p. m.", c.decir("A las 5"))
        self.assertEqual(c.resultado, "visita")
        self.assertEqual(c.almacen.dueno_["stage_code"], "visita_agendada")
        [tarea] = c.almacen.tareas
        self.assertEqual((tarea["title"], tarea["due_at"]), ("Visita de prueba con propietario de Chorrillos (cliente)", "2026-12-23T17:00:00-05:00"))
        for campo in ("QUÉ:", "DÓNDE: Chorrillos, calle Inventada 120", "CUÁNTO: S/ 350,000", "CÓMO:", "CUÁNDO:"):
            self.assertIn(campo, c.almacen.notas[0])
        self.assertEqual(c.almacen.mensajes[-1]["delivery_state"], "enviado")

    def test_mover_la_visita_no_duplica_la_tarea(self):
        c = self.charla([("agendar_visita", {"fecha": "2026-12-26", "hora": "11:00"})],
                        [di("La paso al sábado 26/12 a las 11:00 a. m., hora preliminar que el asesor le confirma.")])
        inicio = "2026-12-23T17:00:00-05:00"
        c.almacen.tareas.append({"id": "t0", "title": "Visita", "due_at": inicio})
        c.almacen.dueno_.update(stage_code="visita_agendada", agent_state={"visita": {"inicio": inicio, "tarea": "t0"}, "turnos": 3})
        c.almacen.guardar_mensaje("o1", "agente", "hola", "x")
        c.decir("mejor el sábado a las 11")
        self.assertEqual([(t["id"], t["due_at"]) for t in c.almacen.tareas], [("t0", "2026-12-26T11:00:00-05:00")])

    def test_un_no_es_definitivo_y_no_usa_modelo(self):
        for texto in ("No trabajo con inmobiliarias", "no gracias", "No me escriban más", "abstenerse corredores, no corredores"):
            c = self.charla()
            self.assertEqual(c.decir(texto), p.RESPUESTA_NO_CONTACTAR)
            self.assertEqual((c.almacen.dueno_["stage_code"], c.almacen.dueno_["permission"]), ("no_contactar", "no"))
            self.assertIsNone(c.decir("hola"))
        self.assertIsNone(p.NO_QUIERE.search("No firmo exclusividad"))
        self.assertIsNone(p.NO_QUIERE.search("no gracias a Dios sigue disponible"))

    def test_una_rafaga_se_responde_una_vez(self):
        c = self.charla([di(HOLA + "¿En qué calle queda?")])
        c.decir("hola", "sí", "dígame")
        self.assertEqual(len(c.enviados), 1)
        self.assertIn("hola\nsí\ndígame", self.modelo.vistos[0]["texto"])
        self.assertEqual(c.atencion.responder("51900000009", "in:m1"), "agrupado")

    def test_guardas_fallidas_dos_veces_pasan_a_una_persona(self):
        malo = [di(HOLA + "Nuestra comisión es 3 %.")]
        c = self.charla(malo, malo)
        self.assertEqual(c.decir("¿cuánto cobran?"), p.RESPUESTA_RESPALDO)
        self.assertTrue(c.almacen.dueno_["agent_paused"])
        self.assertTrue(c.almacen.tareas[0]["title"].startswith("Responder a"))
        self.assertIsNone(c.decir("¿aló?"))

    def test_el_segundo_modelo_entra_si_falla_el_primero(self):
        c = self.charla(ErrorDelModelo("caído"))
        c.atencion.modelos = [self.modelo, Guion([di(HOLA + "¿Dónde queda?")])]
        self.assertIn("¿Dónde queda?", c.decir("hola"))

    def test_derivar_crea_una_sola_tarea_por_tema(self):
        derivar = ("derivar_a_asesor", {"tema": "comision", "detalle": "Pregunta cuánto cobran"})
        c = self.charla([derivar], [di(HOLA + "Eso se lo explica el asesor. ¿Dónde queda el inmueble?")], [derivar],
                        [di("Prefiero no darle un dato equivocado: lo conversa con el asesor en la visita.")])
        c.decir("¿cuánto cobran?")
        c.decir("pero cuánto")
        self.assertEqual([t["title"] for t in c.almacen.tareas], ["Hablar con propietario de Chorrillos: comisión (cliente)"])

    def test_si_pide_una_persona_el_agente_se_pausa(self):
        c = self.charla([("derivar_a_asesor", {"tema": "pide_persona", "detalle": "Prefiere una persona"})], [di(HOLA + "Claro, el asesor le escribirá por aquí.")])
        c.decir("prefiero hablar con una persona")
        self.assertIn("quiere hablar con una persona", c.almacen.tareas[0]["title"])
        self.assertIn("Acuerdo: prefiere hablar con una persona", c.almacen.notas[0])
        self.assertIsNone(c.decir("¿aló?"))

    def test_mas_adelante(self):
        c = self.charla([("mas_adelante", {"fecha": "2027-03-01", "cita": "escríbame en marzo"})], [di(HOLA + "Le escribimos en marzo. Gracias.")])
        c.decir("ahora no, escríbame en marzo")
        self.assertEqual((c.almacen.dueno_["stage_code"], c.almacen.tareas[0]["due_at"]), ("mas_adelante", "2027-03-01T10:00:00-05:00"))

    def test_la_agenda_caida_no_da_hora(self):
        agenda = mock.Mock()
        agenda.tareas.side_effect = RuntimeError()
        t = p.Turno(Almacen(FICHA).dueno_, [], agenda, ahora=AHORA)
        self.assertEqual(t.ejecutar("consultar_agenda", {"fecha": "", "franja": "tarde"})["estado"], "no_disponible")
        self.assertFalse(t.ejecutar("agendar_visita", {"fecha": "2026-12-23", "hora": "17:00"})["ok"])

    def test_lo_que_puso_una_persona_en_la_ficha_no_se_pisa(self):
        c = self.charla([datos("pido 300 mil", precio=300000)], [di(HOLA + "Gracias. ¿En qué calle queda?")], ficha={**FICHA, "asking_price": 350000})
        c.decir("pido 300 mil")
        self.assertEqual(c.almacen.dueno_["asking_price"], 350000)
        self.assertIn("el propietario dijo «300000»", c.almacen.notas[0])

    def test_no_guarda_lo_que_no_dijo(self):
        t = p.Turno(Almacen(FICHA).dueno_, [{"author": "propietario", "body": "tengo un depa de tres dormitorios"}], None, ahora=AHORA)
        self.assertFalse(t.ejecutar(*datos("de cuatro dormitorios", dormitorios=4))["ok"])
        r = t.ejecutar(*datos("tres dormitorios", dormitorios=3, precio=320000, moneda="PEN"))
        self.assertEqual((r["guardado"], sorted(r["no_guardado"])), (["dormitorios"], ["moneda", "precio"]))


class DificilesTest(Base):
    """Lo que falló con los dueños difíciles de eval/simulador_propietarios.py."""
    PREVIA = "2026-12-23T17:00:00-05:00"

    def con_visita(self, *rondas, **extra):
        c = self.charla(*rondas, ficha={**FICHA, "address": "Calle Inventada 120"}, **extra)
        c.almacen.tareas.append({"id": "t0", "title": "Visita de prueba con X (cliente)", "due_at": self.PREVIA})
        c.almacen.dueno_.update(stage_code="visita_agendada", permission="si", agent_state={"visita": {"inicio": self.PREVIA, "tarea": "t0"}, "turnos": 3})
        c.almacen.guardar_mensaje("o1", "agente", "Listo", "x")
        return c

    def test_no_vende_se_despide_avisa_y_se_pausa(self):
        for tema, titulo in (("es_corredor", "Hablar con"), ("solo_alquila", "Hablar con"), ("ya_vendio", "Revisar la ficha de"), ("numero_equivocado", "Revisar la ficha de")):
            derivar = ("derivar_a_asesor", {"tema": tema, "detalle": "Lo dijo"})
            c = self.charla([derivar, di(HOLA + "Gracias. ¿Me llama?")], [di(HOLA + "Gracias por avisar. Que le vaya muy bien.")])
            self.assertIn("Que le vaya", c.decir("mensaje"))
            self.assertTrue(c.almacen.tareas[0]["title"].startswith(titulo))
            self.assertEqual((c.almacen.dueno_["stage_code"], c.almacen.dueno_["agent_paused"]), ("permiso_pedido", True))

    def test_si_vuelve_despues_de_mas_adelante_el_agente_contesta(self):
        c = self.charla([("mas_adelante", {"fecha": "2027-03-01", "cita": "escríbame en marzo"})], [di(HOLA + "Le escribimos en marzo. Gracias.")],
                        [("agendar_visita", {"fecha": "2026-12-26", "hora": "09:00"})], [di("Queda el sábado 26/12 a las 9:00 a. m., hora preliminar.", "si")],
                        ficha={**FICHA, "address": "Calle Inventada 120"})
        c.decir("ahora no, escríbame en marzo")
        self.assertIsNone(c.decir("ok, gracias 👍"))
        self.assertIn("9:00", c.decir("+3 días: mejor vengan el sábado a las 9"))
        self.assertIn("PASARON 3 DÍAS", self.modelo.vistos[2]["texto"])
        self.assertEqual(c.almacen.dueno_["stage_code"], "visita_agendada")
        self.assertEqual([(t["id"], t["due_at"][:16]) for t in c.almacen.tareas], [("t1", "2026-12-26T09:00")])      # la de «Retomar» pasa a ser la visita

    def test_cancelar_libera_la_hora(self):
        c = self.con_visita([di("Listo, cancelada.")], [("derivar_a_asesor", {"tema": "cancelar_visita", "detalle": "Ya no puede"}), di("No hay problema, cancelo la visita. Gracias por avisar.")])
        c.decir("cancélela por favor")
        [tarea] = c.almacen.tareas
        self.assertEqual((tarea["id"], tarea["title"]), ("t0", "Hablar con propietario de Chorrillos: canceló la visita (cliente)"))
        self.assertEqual((c.almacen.dueno_["stage_code"], c.almacen.dueno_["agent_state"].get("visita")), ("conversacion", None))
        self.assertIn("canceló la visita del miércoles 23/12 a las 5:00 p. m.", c.almacen.notas[0])

    def test_un_no_con_visita_tambien_libera_la_hora(self):
        c = self.con_visita()
        self.assertEqual(c.decir("No me contacten más"), p.RESPUESTA_NO_CONTACTAR)
        self.assertEqual([t["title"] for t in c.almacen.tareas], ["Revisar la ficha de propietario de Chorrillos: la visita ya no va (cliente)"])

    def test_mover_media_hora_no_choca_con_su_propia_visita(self):
        c = self.con_visita([("agendar_visita", {"fecha": "2026-12-23", "hora": "16:30"})], [di("La paso al miércoles 23/12 a las 4:30 p. m., hora preliminar.")], agenda=False)
        c.atencion.agenda = Agenda(c.almacen, libre=True)
        c.decir("¿puede ser media hora antes?")
        self.assertEqual([t["due_at"] for t in c.almacen.tareas], ["2026-12-23T16:30:00-05:00"])

    def test_la_agenda_da_todas_las_horas_libres(self):
        t = p.Turno(Almacen(FICHA).dueno_, [], Agenda(libre=True), ahora=AHORA)
        horas = [h["hora"] for h in t.ejecutar("consultar_agenda", {"fecha": "2026-12-27", "franja": "cualquiera"})["horas_libres"]]
        self.assertEqual((horas[0], horas[-1], len(horas)), ("09:00", "17:00", 9))
        self.assertIn("5:00 p. m.: esa hora no se puede", self.turno_con(t).ejecutar("agendar_visita", {"fecha": "2026-12-27", "hora": "17:30"})["error"])
        self.assertEqual(p.revisar(t, "A las 5:30 p. m. ya no se puede. ¿Le queda a las 5:00 p. m.?", False), [])

    def test_se_puede_decir_que_una_hora_no_esta_libre_solo_si_se_miro_la_agenda(self):
        t = p.Turno(Almacen(FICHA).dueno_, [{"author": "propietario", "body": "¿media hora después?"}], Agenda(libre=True), ahora=AHORA)
        mensaje = "Mañana a las 5:30 p. m. no tengo hora libre, pero sí a las 4:00 p. m. ¿Le queda bien?"
        self.assertTrue(p.revisar(t, mensaje, False))
        t.ejecutar("consultar_agenda", {"fecha": "2026-12-23", "franja": "tarde"})
        self.assertEqual(p.revisar(t, mensaje, False), [])
        self.assertTrue(p.revisar(t, "¿No le queda a las 7:30 p. m.?", False))

    def test_una_y_media_libre_se_reserva(self):
        t = self.turno_con(p.Turno(Almacen(FICHA).dueno_, [], Agenda(libre=True), ahora=AHORA))
        self.assertTrue(t.ejecutar("agendar_visita", {"fecha": "2026-12-26", "hora": "16:30"})["ok"])

    @staticmethod
    def turno_con(turno):
        turno.datos["district"] = "Chorrillos"
        return turno

    def test_un_no_a_medias_lo_decide_el_modelo(self):
        for texto, conversaban in (("No me escriba por aquí, mejor llámeme", False), ("no me escriba hoy, estoy de viaje", False), ("no, gracias", True)):
            self.assertFalse(p.es_un_no_definitivo(texto, conversaban), texto)
        for texto in ("no gracias", "No me escriban más", "no me contacten, no trabajo con inmobiliarias"):
            self.assertTrue(p.es_un_no_definitivo(texto, False), texto)

    def test_la_visita_que_ya_paso_no_se_confirma(self):
        c = self.con_visita([("derivar_a_asesor", {"tema": "otro", "detalle": "Pregunta por el informe"}), di("Le paso su consulta al asesor para que la vea con usted.")])
        c.decir("+2 días: hola, ¿y el informe?")
        self.assertIn("ESA HORA YA PASÓ", self.modelo.vistos[0]["texto"])

    def test_si_escribe_cuando_el_agente_no_contesta_queda_una_tarea_al_dia(self):
        c = self.charla()
        c.decir("no trabajo con inmobiliarias")
        for texto in ("ok gracias", "lo pensé mejor, llámenme", "¿aló?"):
            self.assertIsNone(c.decir(texto))
        self.assertEqual([t["title"] for t in c.almacen.tareas], ["Leer lo que escribió propietario de Chorrillos (cliente)"])

    def test_pregunta_si_es_persona_en_una_rafaga(self):
        c = self.charla([di(HOLA + "¿Dónde queda?")], [di("Soy un asistente de inteligencia artificial de CREENZIA Inversiones. ¿Dónde queda?")])
        self.assertIn("inteligencia artificial", c.decir("¿es usted real?", "¿aló?"))


class GuardasTest(Base):
    def turno(self, ultimo="hola", compradores=0, **estado):
        dueno = {**Almacen(FICHA).dueno_, "agent_state": estado}
        return p.Turno(dueno, [{"author": "propietario", "body": ultimo}], Agenda(), compradores, AHORA)

    def test_frena(self):
        casos = [("Su departamento vale S/ 300,000.", "hola"), ("Está entre 280 mil y 320 mil soles.", "hola"), ("Cobramos el 5% al cierre.", "hola"),
                 ("Trabajamos sin comisión.", "hola"), ("Soy Carla, la asesora.", "hola"), ("No soy un robot.", "hola"), ("Claro, dígame.", "¿eres un bot?"),
                 ("Tengo clientes que buscan en su zona.", "hola"), ("Le garantizo la venta.", "hola"), ("No se preocupe, le garantizo la venta.", "hola"), ("Le compramos el departamento.", "hola"),
                 ("¿Le queda mañana a las 3:00 p. m.?", "hola"), ("Su visita quedó agendada.", "hola"), ("Páseme su DNI, por favor.", "hola"), ("Escríbame al 979 111 222.", "hola"),
                 ("¿Dónde queda? ¿Cuánto pide?", "hola"), ("Hola [nombre].", "hola"), ("El asesor le escribirá hoy.", "hola")]
        for mensaje, ultimo in casos:
            self.assertTrue(p.revisar(self.turno(ultimo), mensaje, False), mensaje)

    def test_deja_pasar(self):
        casos = [("¿En qué calle o condominio queda?", "hola"), ("Entiendo que pide S/ 350,000. ¿Tiene cochera?", "pido 350 mil"),
                 ("Soy un asistente de inteligencia artificial de CREENZIA Inversiones; la visita la hace un asesor, que sí es una persona.", "¿eres un bot?"),
                 ("Un número sin verlo sería inventado. La visita dura 30 minutos y no firma nada.", "¿cuánto vale?"),
                 ("No tiene que entregar su DNI ni pagar nada.", "¿les doy mi DNI?"),
                 ("No puedo asegurarle una venta ni un plazo.", "garantízame la venta"),
                 ("A las 4:00 p. m. no hay hora libre. ¿Qué otra hora le queda?", "en la tarde, tipo 4"),
                 ("A las 4:00 p. m. ya está ocupado. ¿Qué otra hora le queda?", "puede ser a las 4")]
        for mensaje, ultimo in casos:
            self.assertEqual(p.revisar(self.turno(ultimo), mensaje, False), [], mensaje)
        self.assertEqual(p.revisar(self.turno(compradores=1), "Tengo clientes que buscan algo parecido.", False), [])

    def test_el_primer_mensaje_se_presenta(self):
        self.assertTrue(p.revisar(self.turno(), "Gracias por responder.", True))


def cuerpo(numero, valor, campo="messages"):
    return {"object": "whatsapp_business_account", "entry": [{"changes": [{"field": campo, "value": {"metadata": {"phone_number_id": numero}, **valor}}]}]}


MENSAJE = {"id": "w1", "from": "51900000009", "type": "text", "text": {"body": "hola"}}


class RutaTest(Base):
    def test_los_compradores_pasan_intactos_y_sin_consultar_nada(self):
        datos_ = cuerpo("939", {"messages": [MENSAJE]})
        salida, eventos = p.separar(datos_, "939", mock.Mock(side_effect=AssertionError), lambda t: False)
        self.assertIs(salida, datos_)
        self.assertEqual(eventos, [])

    def test_nada_del_numero_de_captacion_llega_a_los_compradores(self):
        for valor, campo in (({"messages": [MENSAJE], "contacts": [{"wa_id": "51900000009"}]}, "messages"), ({"statuses": [{}]}, "messages"), ({"statuses": [{"id": "x", "status": "read"}]}, "messages"),
                             ({"history": [{}]}, "history"), ({"message_echoes": [{"id": "e", "from": "979", "to": "51900000009", "type": "text"}]}, "smb_message_echoes")):
            salida, _ = p.separar(cuerpo("979", valor, campo), "939", lambda: "979", lambda t: False)
            self.assertEqual(salida["entry"][0]["changes"], [])

    def test_en_el_numero_de_compradores_solo_se_desvia_el_propietario(self):
        otro = {**MENSAJE, "id": "w2", "from": "51900000001"}
        salida, eventos = p.separar(cuerpo("939", {"messages": [MENSAJE, otro]}), "939", lambda: None, lambda t: t == "51900000009")
        self.assertEqual([m["id"] for m in salida["entry"][0]["changes"][0]["value"]["messages"]], ["w2"])
        self.assertEqual([e["mensaje"]["id"] for e in eventos], ["w1"])

    def evento(self, telefono="51900000009", tipo="entrante", mid="e1"):
        return {"canal": "propietarios", "tipo": tipo, "telefono": telefono, "mensaje": {**MENSAJE, "id": mid}}

    def test_un_cliente_de_c2_no_recibe_respuesta_ni_deja_rastro(self):
        a = Almacen(FICHA)
        self.assertIsNone(p.registrar(self.evento("51911111111"), a))
        self.assertEqual(a.mensajes, [])

    def test_en_prueba_un_propietario_real_no_recibe_nada(self):
        a = Almacen({**FICHA, "is_test": False})
        self.assertIsNone(p.registrar(self.evento(), a))
        self.assertEqual((len(a.mensajes), a.tareas), (1, []))      # se ve en el chat del CRM, pero nadie le contesta solo
        with mock.patch.dict(os.environ, {"AGENTE_PROPIETARIOS": "on"}):
            self.assertTrue(p.registrar(self.evento(mid="e1b"), a))
        with mock.patch.dict(os.environ, {"AGENTE_PROPIETARIOS": ""}):
            self.assertIsNone(p.registrar(self.evento(mid="e2"), a))

    def test_en_el_numero_de_captacion_solo_a_quien_ya_se_contacto(self):
        a = Almacen({**FICHA, "stage_code": "identificado"})
        self.assertIsNone(p.registrar(self.evento(), a))
        self.assertEqual(len(a.mensajes), 1)

    def test_el_primer_mensaje_desde_la_app_y_la_pausa(self):
        a = Almacen({**FICHA, "stage_code": "identificado", "permission": "sin_pedir"})
        p.registrar(self.evento(tipo="eco"), a)
        self.assertEqual((a.dueno_["stage_code"], a.dueno_["agent_paused"], a.mensajes[0]["author"]), ("permiso_pedido", False, "persona"))
        a.dueno_["agent_state"] = {"turnos": 1}
        p.registrar(self.evento(tipo="eco", mid="e2"), a)
        self.assertTrue(a.dueno_["agent_paused"])
        self.assertIsNone(p.registrar(self.evento(mid="e3"), a))

    def test_un_reintento_de_meta_no_repite(self):
        a = Almacen(FICHA)
        self.assertTrue(p.registrar(self.evento(), a))
        self.assertIsNone(p.registrar(self.evento(), a))


class FotoTest(Base):
    AVISO = {"es_venta": True, "medio": "cartel", "telefonos": ["Cel. 900 000 009"], "nombre": "Sra. Rosa", "de_inmobiliaria": False, "no_quiere_corredores": False, "tipo": "departamento",
             "dormitorios": None, "area_m2": None, "cochera": None, "distrito": "Chorrillos", "direccion": None, "precio": None, "moneda": None, "dudas": None}

    def procesar(self, existente=None, **cambios):
        self.creadas = []
        almacen = mock.Mock()
        almacen.dueno.return_value = existente
        almacen.compradores.return_value = 0
        almacen.crear.side_effect = lambda f: self.creadas.append(f) or {"id": "o1", **f}
        return captacion.procesar({**self.AVISO, **cambios}, "", almacen, "Ana", ["51900000009"])

    def test_la_foto_devuelve_el_enlace_con_el_mensaje(self):
        salida = self.procesar()
        url = urlparse(salida.split("\n\n")[-1])
        self.assertEqual((url.netloc, url.path), ("wa.me", "/51900000009"))
        texto = parse_qs(url.query)["text"][0]
        self.assertIn("Soy Ana, de CREENZIA Inversiones. Vi su cartel de venta: departamento en Chorrillos.", texto)
        self.assertIn("no lo vuelvo a contactar", texto)
        self.assertNotIn("clientes", texto)
        self.assertEqual((self.creadas[0]["source"], self.creadas[0]["is_test"], self.creadas[0]["full_name"]), ("cartel", True, "Rosa"))

    def test_no_prepara_mensaje(self):
        for cambios in ({"es_venta": False}, {"telefonos": []}, {"telefonos": ["01 445 1234"]}, {"no_quiere_corredores": True}):
            self.assertNotIn("wa.me", self.procesar(**cambios))
            self.assertEqual(self.creadas, [])
        self.assertNotIn("wa.me", self.procesar(existente={"permission": "no"}))
        self.assertNotIn("wa.me", self.procesar(existente={"id": "o1", "crm_owner_stages": {"position": 2}}))


@unittest.skipUnless(pg._postgres(), "sin PostgreSQL local")
class SqlTest(pg.SqlTest):
    def test_funciones_en_postgres(self):
        from tests.test_crm_propietarios import BASE, SQL as EMBUDO
        self.sql("do $$ begin create role service_role; exception when duplicate_object then null; end $$;")
        self.sql((ROOT / "tests" / "sql" / "crm_base.sql").read_text(encoding="utf-8"))
        for texto in (BASE, EMBUDO, SQL, SQL):
            self.sql(texto)
        self.assertIn("LISTO", self.sql("""
            insert into public.crm_users(id, auth_user_id, full_name, role) values ('00000000-0000-0000-0000-0000000000a1', '00000000-0000-0000-0000-00000000aaa1', 'P', 'admin');
            insert into public.crm_owners(id, full_name, district, stage_code) values ('00000000-0000-0000-0000-0000000000b1', 'Rosa', 'Chorrillos', 'permiso_pedido');
            insert into public.crm_owner_messages(owner_id, author, body, message_key) values ('00000000-0000-0000-0000-0000000000b1', 'propietario', 'hola', 'k1');
            insert into public.crm_owner_messages(owner_id, author, body, message_key) values ('00000000-0000-0000-0000-0000000000b1', 'propietario', 'hola', 'k1') on conflict do nothing;
            update public.crm_owners set stage_code = 'conversacion', permission = 'si';
            insert into public.crm_tasks(owner_id, title, due_at) values ('00000000-0000-0000-0000-0000000000b1', 'Visita preliminar por confirmar con Rosa (cliente)', now());
            insert into public.crm_owner_notes(owner_id, body) values ('00000000-0000-0000-0000-0000000000b1', 'nota');
            do $$ begin
              assert (select count(*) from public.crm_owner_messages) = 1, 'duplicado';
              assert (select stage_code from public.crm_owners) = 'visita_agendada', 'etapa';
              assert (select count(*) from public.crm_leads) = 0, 'comprador creado';
            end $$;
            set role anon;
            do $$ begin perform 1 from public.crm_owner_messages; raise exception 'FALLA'; exception when insufficient_privilege then null; end $$;
            reset role; set role authenticated;
            do $$ begin perform 1 from public.whatsapp_owner_connection; raise exception 'FALLA'; exception when insufficient_privilege then null; end $$;
            reset role;
            select 'LISTO';"""))


if __name__ == "__main__":
    unittest.main()
