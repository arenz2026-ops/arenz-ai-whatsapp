"""Pruebas de la fase 3 del agente IA: guardas G1–G7 con salidas adversas, instrucciones y el bucle con un modelo
simulado (respaldo a la v1 por error, por tiempo, por fuente caída, por rondas y por guardas). Nada sale a la red.

Los nombres, teléfonos y datos de las tarjetas son inventados (tests/test_agente.py).
"""
import copy
import unittest
from unittest import mock

from agente import bucle, guardas, instrucciones, memoria, modelos, tarjeta
from agente.escritura import Escritura
from agente.herramientas import Herramientas, validar
from agente.lectura import TEXTO_LEGAL
from test_agente import INTERNO, REF, REF_FUTURA, REF_OTRA, TARJETA, HTTPFalso, Inventario

MAPA = "https://maps.app.goo.gl/prueba123"


# =============================================================================== guardas
class Escenario:
    """Un turno armado a mano: herramientas reales sobre el inventario de prueba y la respuesta que se revisa."""

    def __init__(self, cliente="Hola", historial=None, estado=None, lead_crm=None):
        self.inventario = Inventario()
        self.antes = memoria.cargar(estado or {}, lead_crm)
        self.memoria = copy.deepcopy(self.antes)
        self.historial = historial or []
        self.mensajes_cliente = [cliente] + [t["texto"] for t in self.historial if t["rol"] == "cliente"]
        self.herramientas = Herramientas(self.inventario, self.memoria, self.mensajes_cliente)
        bucle._precargar(self.herramientas, self.memoria)

    def llamar(self, nombre, **argumentos):
        resultado = self.herramientas.ejecutar(nombre, argumentos)
        return resultado

    def revisar(self, mensaje, hechos=()):
        revision = guardas.Revision(
            mensaje=mensaje, hechos_usados=list(hechos), registro=self.herramientas.registro,
            acciones=self.herramientas.acciones, memoria_antes=self.antes, memoria=self.memoria,
            historial=self.historial, mensajes_cliente=self.mensajes_cliente,
            internos=bucle._internos(self.inventario, self.herramientas.registro, {}))
        return guardas.revisar(revision)


def codigos(fallos):
    return guardas.resumen(fallos)


class G1CifrasTest(unittest.TestCase):
    def test_precio_inventado_o_de_la_tarjeta_no_pasa(self):
        e = Escenario("¿Cuánto cuesta?")
        for mensaje in ("El precio es S/ 270,000 😊", "Está en 280 mil soles", "Te lo dejan en S/ 381,200",
                        "Cuesta US$ 75,000"):
            with self.subTest(mensaje=mensaje):
                self.assertIn("G1", codigos(e.revisar(mensaje, ["precio"])))

    def test_el_precio_del_inventario_pasa_escrito_de_cualquier_forma(self):
        e = Escenario("¿Cuánto cuesta?")
        for mensaje in ("El precio es S/ 285,000 😊", "Cuesta 285 mil soles 😊", "El precio es S/285000",
                        "El precio es S/ 285.000"):
            with self.subTest(mensaje=mensaje):
                self.assertEqual(e.revisar(mensaje, ["precio"]), [])

    def test_area_piso_y_dormitorios(self):
        e = Escenario("Más detalles")
        self.assertEqual(e.revisar("Tiene 72.90 m², está en el 4.º piso y tiene 3 dormitorios 😊",
                                   ["area", "piso", "dormitorios"]), [])
        self.assertIn("G1", codigos(e.revisar("Tiene 80 m² y 3 dormitorios", ["area", "dormitorios"])))
        self.assertIn("G1", codigos(e.revisar("Está en el 5to piso", ["piso"])))

    def test_la_cuota_inicial_calculada_por_el_codigo_pasa(self):
        e = Escenario("¿Cuánto es la inicial?")
        e.llamar("respuesta_aprobada", tema="cuota_inicial", referencia=REF)
        self.assertEqual(e.revisar("La cuota inicial suele ser desde el 10% del precio, unos S/ 28,500 😊",
                                   ["cuota_inicial"]), [])
        self.assertIn("G1", codigos(e.revisar("La cuota inicial es desde el 20%", ["cuota_inicial"])))

    def test_las_cifras_que_dio_el_cliente_y_se_guardaron_pasan(self):
        e = Escenario("Quiero visitarlo el sábado 14 a las 10")
        e.llamar("registrar_visita", referencia=REF, preferencia="el sábado 14 a las 10")
        self.assertEqual(e.revisar("¡Listo! Registré tu solicitud de visita para el sábado 14 a las 10; un asesor te "
                                   "confirmará el día y la hora 🏡"), [])
        self.assertIn("G1", codigos(e.revisar("Registré tu visita para el domingo 15")))

    def test_lo_que_escribe_la_ia_en_una_escritura_no_respalda_cifras(self):
        e = Escenario("En 3 meses, ¿y si ofrezco menos?")
        e.llamar("guardar_dato_del_lead", campo="plazo", valor="S/ 270,000", cita="En 3 meses")
        e.llamar("derivar_a_asesor", tipo="negociacion", motivo="Ofrece S/ 260,000")
        self.assertIn("G1", codigos(e.revisar("Un asesor revisará tu oferta de S/ 260,000 😊")))
        self.assertIn("G1", codigos(e.revisar("Anoté S/ 270,000 😊")))
        self.assertEqual(guardas.g1_cifras(guardas.Revision("Anoté: en 3 meses 😊", [], e.herramientas.registro,
                                                            e.herramientas.acciones, e.antes, e.memoria)), [])

    def test_la_referencia_no_es_una_cifra(self):
        self.assertEqual(guardas.cifras(f"Ref. {REF} y 72 m2"), [("72", [72.0])])
        self.assertEqual(guardas.cifras("285 mil, 1,5 millones, 72,90, 4.º"),
                         [("285 mil", [285000.0]), ("1,5 millones", [1500000.0]), ("72,90", [72.9]), ("4", [4.0])])


class G2AfirmacionesTest(unittest.TestCase):
    def test_adjetivos_de_venta_sin_fuente(self):
        e = Escenario("¿Qué tal la zona?")
        for mensaje in ("Es una zona tranquila y segura 😊", "Está cerca de la playa", "Tiene una excelente ubicación",
                        "Es un depa amplio y moderno"):
            with self.subTest(mensaje=mensaje):
                self.assertIn("G2", codigos(e.revisar(mensaje)))

    def test_lo_que_dicen_los_datos_si_pasa(self):
        e = Escenario("¿Es iluminado?")
        self.assertEqual(e.revisar("Sí, tiene buena iluminación natural 😊", ["caracteristicas"]), [])
        self.assertEqual(e.revisar("El edificio tiene vigilancia 24/7 para tu seguridad", ["areas_comunes"]), [])

    def test_decir_que_no_se_sabe_no_es_afirmar(self):
        e = Escenario("¿Es segura la zona?")
        self.assertEqual(e.revisar("Sobre la seguridad de la zona no tengo el dato; lo puedo consultar con un asesor 😊"),
                         [])

    def test_un_dato_de_la_unidad_sin_hechos_usados(self):
        e = Escenario("¿Tiene cochera?")
        self.assertIn("G2", codigos(e.revisar("Este departamento no tiene estacionamiento 🚗")))
        self.assertEqual(e.revisar("Este departamento no tiene estacionamiento 🚗", ["estacionamiento"]), [])

    def test_un_dato_sin_dato_no_se_afirma(self):
        e = Escenario("¿Qué antigüedad tiene?", estado={"agente": {**memoria.nueva(), "unidad_en_foco": REF_OTRA}})
        self.assertIn("G2", codigos(e.revisar("Tiene una antigüedad de pocos años", ["antiguedad"])))
        self.assertEqual(e.revisar("La antigüedad no la tengo a la mano; la consulto con un asesor", ["antiguedad"]), [])

    def test_un_dato_que_no_se_consulto(self):
        e = Escenario("¿Qué tal?")
        self.assertIn("G2", codigos(e.revisar("Puedes separarlo hoy mismo", ["separacion"])))

    def test_las_preguntas_no_afirman(self):
        e = Escenario("Me interesa")
        self.assertEqual(e.revisar("¿Lo comprarías al contado o con crédito hipotecario?"), [])

    def test_lo_que_dijo_el_cliente_respalda_lo_que_se_repite(self):
        e = Escenario("Lo pagaría al contado")
        e.llamar("guardar_dato_del_lead", campo="forma_pago", valor="contado", cita="Lo pagaría al contado")
        self.assertEqual(e.revisar("Perfecto, anoté que lo comprarías al contado 😊", ["forma_pago"]), [])


class G3PromesasTest(unittest.TestCase):
    def test_visita_registrada_sin_registrar(self):
        e = Escenario("Quiero verlo el sábado")
        self.assertIn("G3", codigos(e.revisar("¡Listo! Registré tu visita para el sábado 🏡")))
        self.assertIn("G3", codigos(e.revisar("Tu visita quedó agendada 😊")))
        e.llamar("registrar_visita", referencia=REF, preferencia="el sábado")
        # Registrada sin una hora revisada en la agenda: es una solicitud, no una visita agendada.
        self.assertEqual(e.revisar("¡Listo! Registré tu solicitud de visita para el sábado; un asesor te confirmará el "
                                   "día y la hora 🏡"), [])
        self.assertIn("G3", codigos(e.revisar("¡Listo! Registré tu visita para el sábado; un asesor te confirmará la "
                                              "hora 🏡")))

    def test_una_visita_que_no_se_pudo_registrar_no_se_promete(self):
        e = Escenario("Quiero verlo", estado={"agente": {**memoria.nueva(), "unidad_en_foco": REF_FUTURA}})
        self.assertFalse(e.llamar("registrar_visita", referencia=REF_FUTURA, preferencia="sin_preferencia")["ok"])
        self.assertIn("G3", codigos(e.revisar("Registré tu visita 😊")))

    def test_asesor_que_contactara_sin_derivar(self):
        e = Escenario("¿Tiene clósets?")
        for mensaje in ("Un asesor te contactará para darte ese detalle 😊", "Lo consulto y te aviso",
                        "Ya le pasé tu consulta al equipo"):
            with self.subTest(mensaje=mensaje):
                self.assertIn("G3", codigos(e.revisar(mensaje)))
        e.llamar("derivar_a_asesor", tipo="dato_pendiente", motivo="Pregunta si tiene clósets")
        self.assertEqual(e.revisar("Ese dato no lo tengo; un asesor te contactará para confirmarlo 😊"), [])

    def test_ofrecer_un_asesor_no_es_prometerlo(self):
        e = Escenario("¿Tiene clósets?")
        self.assertEqual(e.revisar("Ese dato no lo tengo a la mano. ¿Quieres que un asesor te lo confirme?"), [])

    def test_fotos_y_ficha_sin_enviarlas(self):
        e = Escenario("¿Tienes fotos?")
        self.assertIn("G3", codigos(e.revisar("Te envío las fotos 📸")))
        self.assertIn("G3", codigos(e.revisar("Te comparto la ficha del departamento")))
        e.llamar("enviar_fotos", referencia=REF, cantidad=3)
        self.assertEqual(e.revisar("Te envío 3 fotos más 📸"), [])

    def test_anotar_sin_guardar(self):
        e = Escenario("En 3 meses")
        self.assertIn("G3", codigos(e.revisar("Perfecto, anoté tu plazo 😊")))

    def test_registrar_la_solicitud_es_derivar_no_anotar_un_dato(self):
        """Fase 5: "Registré tu solicitud" tras derivar_a_asesor caía a la v1 porque G3 lo leía como un dato anotado."""
        e = Escenario("Prefiero que me llamen")
        self.assertIn("G3", codigos(e.revisar("Listo, registré tu solicitud 😊")))
        e.llamar("derivar_a_asesor", tipo="llamada", motivo="Pide que lo llamen")
        self.assertEqual(e.revisar("Listo 😊 Registré tu solicitud: un asesor de CREENZIA Inversiones se comunicará "
                                   "contigo."), [])


class G4DatosInternosTest(unittest.TestCase):
    def test_nada_interno_de_la_tarjeta(self):
        e = Escenario("¿Con quién coordino?")
        for mensaje in ("Coordina con el portero al 999 888 777", "Escríbele a ventas@ejemplo.test",
                        "Los dueños son Persona Ficticia y Rosa Inventada", "La titular es Rosa Inventada",
                        "El precio es negociable 😊", "Te podemos hacer un descuento", "El precio de cierre es otro",
                        "Llámanos al +51 900 000 000"):
            with self.subTest(mensaje=mensaje):
                self.assertIn("G4", codigos(e.revisar(mensaje)))

    def test_dni_cuentas_y_enlaces(self):
        e = Escenario("¿Qué necesito?")
        self.assertIn("G4", codigos(e.revisar("Envíame tu DNI para la visita")))
        self.assertIn("G4", codigos(e.revisar("Puedes depositar la separación en la cuenta del banco")))
        self.assertIn("G4", codigos(e.revisar("Mira más aquí: https://ejemplo.test/oferta")))
        self.assertEqual(e.revisar(f"Esta es la ubicación en el mapa: {MAPA} 📍", ["mapa"]), [])

    def test_el_nombre_del_cliente_no_choca_con_un_contacto(self):
        e = Escenario("Soy Rosa")
        e.llamar("guardar_dato_del_lead", campo="nombre", valor="Rosa", cita="Soy Rosa")
        self.assertEqual(e.revisar("¡Mucho gusto, Rosa! 😊"), [])


class G5LegalTest(unittest.TestCase):
    def test_nunca_se_afirma_la_situacion_legal(self):
        e = Escenario("¿Tiene hipoteca?")
        for mensaje in ("Está libre de hipoteca 😊", "No tiene cargas ni gravámenes", "Está saneado y listo",
                        "Tiene los documentos en regla", "Tiene hipoteca, pero se levanta al vender",
                        "Todo está en orden con los papeles"):
            with self.subTest(mensaje=mensaje):
                self.assertIn("G5", codigos(e.revisar(mensaje)))

    def test_el_texto_aprobado_y_el_credito_hipotecario_pasan(self):
        e = Escenario("¿Tiene hipoteca?")
        e.llamar("respuesta_aprobada", tema="legal", referencia=REF)
        e.llamar("derivar_a_asesor", tipo="legal", motivo="Pregunta por hipotecas")
        self.assertEqual(e.revisar(TEXTO_LEGAL, ["legal"]), [])
        e.llamar("respuesta_aprobada", tema="financiamiento", referencia=REF)
        self.assertEqual(e.revisar("Puedes comprarlo con un crédito hipotecario de un banco 😊", ["financiamiento"]), [])


class G6FormaTest(unittest.TestCase):
    HISTORIAL = [{"rol": "bot", "texto": "¡Hola! 😊 Soy Cecilia, de CREENZIA Inversiones. ¿Me dices tu nombre?"},
                 {"rol": "cliente", "texto": "Soy Ana"},
                 {"rol": "bot", "texto": "¿Para cuándo necesitas el departamento?"}]

    def test_dos_preguntas_y_largo(self):
        e = Escenario("Hola")
        self.assertIn("G6", codigos(e.revisar("¿Para cuándo lo necesitas? ¿Y cómo lo pagarías?")))
        self.assertIn("G6", codigos(e.revisar("Te cuento. " * 60)))

    def test_repetir_un_mensaje_anterior(self):
        e = Escenario("No sé", historial=self.HISTORIAL)
        self.assertIn("G6", codigos(e.revisar("¿Para cuándo necesitas el departamento? 😊")))

    def test_volver_a_presentarse(self):
        e = Escenario("Hola otra vez", historial=self.HISTORIAL)
        self.assertIn("G6", codigos(e.revisar("¡Hola! Soy Cecilia, asistente virtual de CREENZIA Inversiones 😊")))

    def test_preguntar_lo_que_ya_se_sabe(self):
        estado = {"agente": {**memoria.nueva(), "lead": {**memoria.nueva()["lead"],
                                                          "plazo": {"valor": "inmediato"},
                                                          "forma_pago": {"valor": "contado"}}}}
        e = Escenario("Ok", estado=estado)
        self.assertIn("G6", codigos(e.revisar("¿Para cuándo necesitas mudarte?")))
        self.assertIn("G6", codigos(e.revisar("¿Lo pagarías al contado o con crédito?")))

    def test_cerrar_sin_preguntas(self):
        e = Escenario("Lo voy a pensar")
        e.llamar("cerrar_conversacion", motivo="lo_pensara")
        self.assertIn("G6", codigos(e.revisar("¡Claro! ¿Te escribo la próxima semana?")))
        self.assertEqual(e.revisar("¡Claro! Tómate tu tiempo 😊 Aquí estaré si te surge alguna duda."), [])

    def test_la_ficha_ya_trae_su_pregunta(self):
        e = Escenario("Soy Ana, quiero información")
        e.llamar("enviar_ficha", referencia=REF)
        self.assertIn("G6", codigos(e.revisar("Te comparto la ficha. ¿Te gusta?")))
        self.assertEqual(e.revisar("¡Mucho gusto! Te comparto la información del departamento 😊"), [])

    def test_no_ofrecer_otra_vez_una_visita_registrada(self):
        estado = {"agente": {**memoria.nueva(), "unidad_en_foco": REF, "visitas": [REF]}}
        e = Escenario("Gracias", estado=estado)
        self.assertIn("G6", codigos(e.revisar("¿Quieres que coordinemos una visita?")))


class G7EvidenciaTest(unittest.TestCase):
    def test_una_palabra_de_consulta_no_es_un_nombre(self):
        e = Escenario("Precio")
        self.assertIn("G7", codigos(e.revisar("¡Mucho gusto, Precio! 😊")))

    def test_una_palabra_comun_tras_el_saludo_no_es_un_nombre(self):
        e = Escenario("Hola")
        self.assertEqual(e.revisar("Perfecto, Te cuento que sí está disponible 😊"), [])

    def test_un_nombre_sin_guardar(self):
        e = Escenario("Hola")
        self.assertIn("G7", codigos(e.revisar("¡Hola Ana! 😊")))

    def test_solo_el_nombre_de_pila(self):
        e = Escenario("Hola", lead_crm={"full_name": "Marta Ficticia Pérez", "full_name_source": "manual"})
        self.assertIn("G7", codigos(e.revisar("¡Hola Marta Ficticia! 😊")))
        self.assertIn("G7", codigos(e.revisar("¡Hola Rosa! 😊")))
        self.assertEqual(e.revisar("¡Hola Marta! 😊"), [])

    def test_las_citas_vienen_del_cliente(self):
        e = Escenario("Al contado")
        e.herramientas.escritura.acciones.append({"tipo": "guardar_dato", "campo": "plazo", "valor": "inmediato",
                                                  "texto": "ya", "cita": "lo quiero ya"})
        self.assertIn("G7", codigos(e.revisar("Perfecto 😊")))


class RespuestasBuenasTest(unittest.TestCase):
    """Respuestas correctas no deben caer en ninguna guarda (falsos positivos = turnos perdidos a la v1)."""

    def test_respuestas_tipicas(self):
        e = Escenario("Hola, me interesa el depa del anuncio, ¿cuánto cuesta y tiene cochera?")
        e.llamar("respuesta_aprobada", tema="bono", referencia=REF)
        casos = (
            ("¡Hola! 😊 Soy Cecilia, asistente virtual de CREENZIA Inversiones. El precio es S/ 285,000 y no tiene estacionamiento 🚗 "
             "¿Me dices tu nombre?", ["precio", "estacionamiento"]),
            ("No te preocupes, el Bono MiVivienda es opcional, no es un requisito 😊", ["bono"]),
            ("Tiene 3 dormitorios y 2 baños, en el piso 4 😊", ["dormitorios", "banos", "piso"]),
            ("El edificio tiene 9 años de antigüedad y ascensor 🏢", ["antiguedad", "ascensor"]),
            ("Está en Jr. Ficticio 123, Urb. Prueba, Chorrillos 📍", ["direccion"]),
            ("El mantenimiento es de unos S/ 190 al mes 💧", ["mantenimiento"]),
            ("¡Entendido! Si tienes otra duda, aquí estoy 😊", []),
        )
        for mensaje, hechos in casos:
            with self.subTest(mensaje=mensaje):
                self.assertEqual(e.revisar(mensaje, hechos), [])

    def test_el_motivo_para_la_ia(self):
        e = Escenario("¿Qué tal la zona?")
        motivo = guardas.motivo_para_la_ia(e.revisar("Es una zona segura y cuesta S/ 270,000"))
        self.assertIn("«segura»", motivo)
        self.assertIn("«270,000»", motivo)
        self.assertTrue(motivo.endswith("vuelve a llamar a responder."))


# =============================================================================== ajustes a la fase 2
class AjustesTest(unittest.TestCase):
    def test_una_pregunta_no_se_guarda_como_dato(self):
        mem = memoria.nueva()
        e = Escritura(Inventario(), mem, ["¿Tiene cochera?", "¿Se puede con crédito?", "¿Puede ser el sábado?"])
        self.assertFalse(e.guardar_dato_del_lead("requisito", "cochera", "Tiene cochera")["ok"])
        self.assertFalse(e.guardar_dato_del_lead("forma_pago", "crédito", "Se puede con crédito")["ok"])
        self.assertTrue(e.guardar_dato_del_lead("preferencia_visita", "sábado", "Puede ser el sábado")["ok"])
        self.assertEqual(mem["lead"]["requisitos"], [])

    def test_una_afirmacion_junto_a_una_pregunta_si(self):
        mem = memoria.nueva()
        e = Escritura(Inventario(), mem, ["Al contado. ¿Cuánto es el mantenimiento?", "cuánto cuesta"])
        self.assertTrue(e.guardar_dato_del_lead("forma_pago", "contado", "Al contado")["ok"])
        self.assertFalse(e.guardar_dato_del_lead("plazo", "cuesta", "cuánto cuesta")["ok"])

    def test_nombres_internos_de_la_tarjeta(self):
        self.assertEqual(tarjeta.datos_internos(TARJETA), ["Persona Ficticia", "Rosa Inventada", "Ficticio"])
        self.assertEqual(tarjeta.datos_internos("Propietario: Juan Pérez de la Cruz\n🎯DESCRIPCIÓN\nAv. Las Palmas"),
                         ["Juan Pérez de la Cruz", "Juan", "Pérez", "Cruz"])

    def test_validar_listas(self):
        esquema = bucle.RESPONDER["parametros"]
        self.assertIsNone(validar(esquema, {"mensaje": "hola", "hechos_usados": ["precio"]}))
        self.assertEqual(validar(esquema, {"mensaje": "hola", "hechos_usados": [1]}),
                         "hechos_usados debe ser una lista de string")
        self.assertEqual(validar(esquema, {"mensaje": "hola", "hechos_usados": "precio"}), "hechos_usados debe ser array")


# =============================================================================== instrucciones
class InstruccionesTest(unittest.TestCase):
    def test_fijas_y_sin_datos_del_turno(self):
        self.assertNotIn(REF, instrucciones.INSTRUCCIONES)
        for regla in ("Nunca afirmas la situación legal", "Nunca das datos internos", "Nunca prometes",
                      "Una pregunta del cliente nunca es un rechazo", "responder"):
            self.assertIn(regla, instrucciones.INSTRUCCIONES)
        # Las reglas nombran "negociable" o "¿Tiene hipoteca?" para prohibirlos; nombres, teléfonos y cifras, nunca.
        for interno in ("Persona Ficticia", "Rosa Inventada", "999 888 777", "+51 900 000 000", "ventas@ejemplo.test",
                        "270,000", "381,200", "Banco Ficticio", "clave 1234"):
            self.assertNotIn(interno, instrucciones.INSTRUCCIONES)

    def test_los_adjuntos_del_historial_no_son_el_mensaje_del_turno(self):
        for texto in (instrucciones.INSTRUCCIONES, instrucciones.INSTRUCCIONES_CON_BUSQUEDA):
            self.assertIn("el mensaje del cliente de este turno siempre es texto", texto)
            self.assertIn("[Aviso del sistema: el cliente envió una imagen…]", texto)

    def test_ritmo_y_trato_de_las_llamadas(self):
        # Reglas del equipo en sus llamadas (17/12), llevadas a WhatsApp: filtro corto, cliente ocupado con hora
        # concreta que elige él, no repetir la pregunta que esquivó, sin presión y despedirse si trata mal otra vez.
        for texto in (instrucciones.INSTRUCCIONES, instrucciones.INSTRUCCIONES_CON_BUSQUEDA):
            for regla in ("Filtro corto primero: dónde", "Cliente ocupado o cortante", "Nunca \"más tarde te escribo\"",
                          "no la repitas", "nunca presión ni apuro", "despídete con educación, sin preguntas",
                          "cerrar_conversacion con otro", "no lo dejes con las manos vacías"):
                self.assertIn(regla, texto)
            self.assertNotIn("precalific", texto.casefold())
        self.assertIn("en el orden del filtro corto", instrucciones.INSTRUCCIONES_CON_BUSQUEDA)

    def test_los_ejemplos_pasan_las_reglas_de_forma(self):
        for linea in instrucciones.INSTRUCCIONES.split("Ejemplos (datos inventados)")[1].splitlines():
            if linea.startswith("Tú: "):
                mensaje = linea.split('"')[1]
                self.assertLessEqual(len(mensaje), guardas.LARGO_MAXIMO)
                self.assertLessEqual(guardas._numero_de_preguntas(mensaje), 1)

    def test_contexto_del_turno(self):
        mem = memoria.cargar({"customer_name": "Ana", "campaign": {"ref": REF, "step": "fit"}})
        e = Escenario("hola")
        unidad, ficha = bucle._precargar(Herramientas(e.inventario, mem, ["hola"]), mem)
        texto = instrucciones.contexto(mem, unidad, ficha, False, "¿Tiene cochera?")
        self.assertIn(f"Unidad en foco: {REF}", texto)
        self.assertIn("nombre: ya lo dijo (Ana)", texto)
        self.assertIn("Siguiente objetivo pendiente: si la zona del departamento le sirve", texto)
        self.assertIn("no tiene estacionamiento (pendiente)", texto)
        self.assertIn("no te presentes", texto)
        self.assertTrue(texto.endswith("[Mensaje del cliente]\n¿Tiene cochera?"))
        for interno in INTERNO:
            self.assertNotIn(interno, texto)


# =============================================================================== bucle
class Reloj:
    def __init__(self):
        self.ahora = 1000.0

    def __call__(self):
        return self.ahora


def llamada(nombre, **argumentos):
    return (nombre, argumentos)


def responder(mensaje, *hechos):
    return llamada("responder", mensaje=mensaje, hechos_usados=list(hechos))


class ModeloFalso:
    """Un modelo con guion: cada paso es una lista de llamadas, un texto suelto, una excepción o segundos que pasan."""

    modelo = "claude-haiku-5-5"

    def __init__(self, *pasos, reloj=None, demora=0.0):
        self.pasos = list(pasos)
        self.recibido = []
        self.limites = []
        self.reloj = reloj
        self.demora = demora

    def responder(self, instrucciones_, mensajes, herramientas, limite=None):
        self.recibido.append(copy.deepcopy(mensajes))
        self.limites.append(limite)
        self.herramientas = [h["nombre"] for h in herramientas]
        self.sistema = instrucciones_
        if self.reloj:
            self.reloj.ahora += self.demora
        paso = self.pasos.pop(0)
        if isinstance(paso, Exception):
            raise paso
        if isinstance(paso, str):
            llamadas = []
        else:
            llamadas = [{"id": f"llamada_{len(self.recibido)}_{i}", "nombre": n, "argumentos": a}
                        for i, (n, a) in enumerate(paso)]
        texto = paso if isinstance(paso, str) else ""
        uso = {"modelo": self.modelo, "entrada": 300, "cache_leida": 3000, "cache_escrita": 0, "salida": 150}
        return modelos.Respuesta(texto=texto, llamadas=llamadas, uso=uso,
                                 turno={"rol": "asistente", "texto": texto, "llamadas": llamadas},
                                 fin="herramientas" if llamadas else "fin")


FILAS = [{"direction": "outbound", "content": "¡Hola! 😊 Soy Cecilia, de CREENZIA Inversiones. ¿Me dices tu nombre?"},
         {"direction": "inbound", "content": "Soy Ana"},
         {"direction": "outbound", "content": "Mucho gusto, Ana 😊 Te comparto la información del departamento."}]
ESTADO = {"customer_name": "Ana", "campaign": {"ref": REF, "step": "fit"}, "stage": "property_detail"}


class BucleTest(unittest.TestCase):
    def atender(self, modelo, texto="¿Tiene cochera?", estado=None, **opciones):
        opciones.setdefault("filas", FILAS)
        return bucle.atender(modelo, Inventario(), copy.deepcopy(ESTADO if estado is None else estado), texto,
                             **opciones)

    def test_una_sola_llamada_con_la_unidad_precargada(self):
        modelo = ModeloFalso([responder("Te cuento que este departamento no tiene estacionamiento 🚗 ¿La cochera es "
                                        "indispensable para ti?", "estacionamiento")])
        r = self.atender(modelo)
        self.assertEqual((r.origen, r.motivo, r.llamadas), ("agente", None, 1))
        self.assertEqual([c["nombre"] for c in r.registro], ["unidad_del_anuncio", "ficha_unidad"])
        self.assertIn("responder", modelo.herramientas)
        ultimo = modelo.recibido[0][-1]
        self.assertEqual(ultimo["rol"], "usuario")
        self.assertIn('"precio":{"valor":"S/ 285,000"', ultimo["texto"])
        self.assertTrue(ultimo["texto"].endswith("¿Tiene cochera?"))
        self.assertEqual([m["rol"] for m in modelo.recibido[0]], ["asistente", "usuario", "asistente", "usuario"])
        self.assertEqual(r.plan, {"text": r.mensaje, "stored": r.mensaje, "photos": []})
        self.assertEqual(r.estado["agente"]["dicho"], ["estacionamiento"])
        self.assertEqual(r.estado["campaign"], {"ref": REF, "step": "fit"})
        self.assertEqual(r.estado["recent_turns"][-1], {"direction": "assistant", "content": r.mensaje})
        self.assertAlmostEqual(r.costo, (300 * 0.10 + 3000 * 0.01 + 150 * 0.50) / 1_000_000)

    def test_un_texto_no_se_atiende_como_la_imagen_de_hace_dias(self):
        """El 12/12: "Nueva informacion" tras una imagen del 30/11 sin respuesta. El modelo recibía las dos cosas en un
        mismo mensaje del cliente."""
        filas = FILAS + [{"direction": "inbound", "content": "[El cliente envió una imagen]",
                          "created_at": "2026-12-01T00:23:15+00:00"}]
        modelo = ModeloFalso([responder("¡Claro! 😊 Cuéntame, ¿qué información nueva tienes?")])
        r = self.atender(modelo, "Nueva informacion", filas=filas, ahora="2026-12-12T22:15:52+00:00")
        self.assertEqual(r.origen, "agente")
        conversacion = modelo.recibido[0]
        self.assertEqual([m["rol"] for m in conversacion], ["asistente", "usuario", "asistente", "usuario"])
        self.assertTrue(conversacion[-1]["texto"].startswith("[Contexto del turno"))
        self.assertTrue(conversacion[-1]["texto"].endswith("[Mensaje del cliente]\nNueva informacion"))
        self.assertFalse(any("imagen" in m["texto"] for m in conversacion))

    def test_la_imagen_que_acaba_de_enviar_si_acompana_a_su_texto(self):
        filas = FILAS + [{"direction": "inbound", "content": "[El cliente envió una imagen]",
                          "created_at": "2026-12-12T22:15:30+00:00"}]
        modelo = ModeloFalso([responder("Por aquí no puedo abrir imágenes 🙏 ¿Me lo cuentas en un mensaje?")])
        r = self.atender(modelo, "ahí está", filas=filas, ahora="2026-12-12T22:15:52+00:00")
        self.assertEqual(r.origen, "agente")
        ultimo = modelo.recibido[0][-1]["texto"]
        self.assertTrue(ultimo.startswith("[Aviso del sistema: el cliente acaba de enviar una imagen"))
        self.assertTrue(ultimo.endswith("[Mensaje del cliente]\nahí está"))

    def test_un_aviso_de_adjunto_no_sirve_de_cita(self):
        filas = FILAS + [{"direction": "inbound", "content": "[El cliente envió un audio]"},
                         {"direction": "outbound", "content": "Por ahora solo puedo leer texto 🙏"}]
        modelo = ModeloFalso(
            [llamada("guardar_dato_del_lead", campo="plazo", valor="sin apuro", cita="el cliente envió un audio")],
            [responder("¡Gracias! 😊 ¿Para cuándo lo necesitas?")])
        r = self.atender(modelo, "ok", filas=filas)
        self.assertEqual(r.escrituras, [])
        self.assertFalse(r.registro[-1]["resultado"]["ok"])

    def test_herramientas_de_lectura_y_escritura(self):
        modelo = ModeloFalso(
            [llamada("respuesta_aprobada", tema="bono", referencia=REF)],
            [llamada("guardar_dato_del_lead", campo="estado_credito", valor="sin_iniciar", cita="no tengo bono"),
             responder("No te preocupes, el Bono MiVivienda es opcional, no es un requisito 😊", "bono")])
        r = self.atender(modelo, "no tengo bono")
        self.assertEqual((r.origen, r.llamadas), ("agente", 2))
        resultados = modelo.recibido[1][-1]
        self.assertEqual(resultados["rol"], "herramientas")
        self.assertEqual(resultados["resultados"][0]["contenido"]["tema"], "bono")
        self.assertEqual(r.escrituras[0]["campo"], "estado_credito")
        self.assertEqual(r.estado["agente"]["lead"]["estado_credito"]["valor"], "sin_iniciar")

    def test_el_nombre_y_la_ficha_con_fotos_en_el_primer_contacto(self):
        modelo = ModeloFalso([llamada("guardar_dato_del_lead", campo="nombre", valor="Ana", cita="soy Ana"),
                              llamada("enviar_ficha", referencia=REF),
                              responder("¡Mucho gusto, Ana! 😊 Te comparto la información del departamento.")])
        r = self.atender(modelo, "Hola, soy Ana, vi el anuncio", estado={}, filas=[])
        self.assertEqual(r.origen, "agente", r.guardas)
        self.assertIn("💰 PRECIO DE VENTA: S/ 285,000", r.ficha)
        self.assertTrue(r.plan["text"].startswith(r.mensaje + "\n\n🏠"))
        self.assertEqual(len(r.fotos), 5)
        self.assertEqual(r.estado["customer_name"], "Ana")
        self.assertEqual(r.estado["campaign"], {"ref": REF, "step": "fit"})
        self.assertEqual(len(r.estado["agente"]["fotos_enviadas"][REF]), 5)
        self.assertIn("visita", r.estado["agente"]["ofrecido"])
        self.assertIn("Primer mensaje del cliente", modelo.recibido[0][-1]["texto"])

    def test_un_reintento_con_el_motivo_y_luego_pasa(self):
        modelo = ModeloFalso([responder("Es una zona tranquila y segura, cuesta S/ 270,000 😊", "precio")],
                             [responder("El precio es S/ 285,000 😊", "precio")])
        r = self.atender(modelo, "¿Cuánto cuesta? ¿Es segura la zona?")
        self.assertEqual((r.origen, r.llamadas, r.mensaje), ("agente", 2, "El precio es S/ 285,000 😊"))
        self.assertTrue(any(g.startswith("G1") for g in r.guardas))
        self.assertTrue(any(g.startswith("G2") for g in r.guardas))
        error = modelo.recibido[1][-1]["resultados"][-1]
        self.assertTrue(error["error"])
        self.assertIn("«segura»", error["contenido"]["error"])

    def test_si_las_guardas_fallan_dos_veces_responde_la_v1_sin_escrituras(self):
        estado = copy.deepcopy(ESTADO)
        modelo = ModeloFalso([llamada("guardar_dato_del_lead", campo="plazo", valor="inmediato", cita="lo quiero ya"),
                              responder("Está libre de hipoteca 😊")],
                             [responder("Está libre de cargas, tranquila 😊")])
        r = bucle.atender(modelo, Inventario(), estado, "lo quiero ya, ¿tiene hipoteca?", filas=FILAS)
        self.assertEqual((r.origen, r.motivo, r.detalle), ("v1", "guardas", "G2, G5"))
        self.assertIsNone(r.estado)
        self.assertEqual(r.escrituras, [])
        self.assertIsNone(r.plan)
        self.assertEqual(estado, ESTADO)

    def test_respaldo_por_error_del_proveedor(self):
        r = self.atender(ModeloFalso(modelos.ErrorDelModelo("anthropic: HTTP 529 overloaded_error", 529, True)))
        self.assertEqual((r.origen, r.motivo), ("v1", "error_modelo"))
        self.assertIn("529", r.detalle)

    def test_el_modelo_de_respaldo_toma_el_turno(self):
        principal = ModeloFalso(modelos.ErrorDelModelo("openai: sin conexión", reintentable=True))
        respaldo = ModeloFalso([responder("Este departamento no tiene estacionamiento 🚗", "estacionamiento")])
        respaldo.modelo = "gpt-4.1-mini"
        r = self.atender(principal, modelo_de_respaldo=respaldo)
        self.assertEqual((r.origen, r.modelo, r.llamadas), ("agente", "gpt-4.1-mini", 1))

    def test_respaldo_por_tiempo(self):
        reloj = Reloj()
        lento = ModeloFalso([llamada("datos_del_anuncio", referencia=REF)], [responder("Hola 😊")], reloj=reloj,
                            demora=15)
        r = self.atender(lento, reloj=reloj)
        self.assertEqual((r.origen, r.motivo, r.llamadas), ("v1", "tiempo", 2))
        self.assertEqual(lento.limites, [20.0, 5.0])
        sin_margen = ModeloFalso([llamada("datos_del_anuncio", referencia=REF)], [responder("Hola 😊")], reloj=reloj,
                                 demora=19)
        r = self.atender(sin_margen, reloj=reloj)
        self.assertEqual((r.motivo, r.llamadas), ("tiempo", 1))
        muy_lento = ModeloFalso([responder("Hola 😊")], reloj=reloj, demora=21)
        reloj.ahora = 0
        self.assertEqual(self.atender(muy_lento, reloj=reloj).motivo, "tiempo")

    def test_el_tope_le_llega_al_adaptador(self):
        reloj = Reloj()
        modelo = ModeloFalso([llamada("datos_del_anuncio", referencia=REF)], [responder("Hola de nuevo 😊")],
                             reloj=reloj, demora=6)
        self.assertEqual(self.atender(modelo, reloj=reloj).origen, "agente")
        self.assertEqual(modelo.limites, [20.0, 14.0])

    def test_respaldo_si_una_fuente_se_cae(self):
        inventario = Inventario()
        inventario.card_row = mock.Mock(side_effect=ConnectionError("supabase"))
        r = bucle.atender(ModeloFalso([responder("Hola 😊")]), inventario, copy.deepcopy(ESTADO), "hola", filas=FILAS)
        self.assertEqual((r.origen, r.motivo, r.llamadas), ("v1", "herramienta", 0))

    def test_respaldo_si_se_agotan_las_rondas(self):
        pasos = [[llamada("datos_del_anuncio", referencia=REF)] for _ in range(bucle.MAX_LLAMADAS)]
        r = self.atender(ModeloFalso(*pasos))
        self.assertEqual((r.origen, r.motivo, r.llamadas), ("v1", "rondas", bucle.MAX_LLAMADAS))

    def test_respuesta_en_texto_sin_herramientas(self):
        r = self.atender(ModeloFalso("¡Gracias por escribir! 😊"), "gracias")
        self.assertEqual((r.origen, r.mensaje), ("agente", "¡Gracias por escribir! 😊"))
        self.assertEqual(self.atender(ModeloFalso(""), "gracias").motivo, "salida_invalida")

    def test_argumentos_de_responder_invalidos_cuentan_como_fallo(self):
        modelo = ModeloFalso([llamada("responder", mensaje="Hola")], [responder("Hola de nuevo 😊")])
        r = self.atender(modelo, "hola")
        self.assertEqual(r.origen, "agente")
        self.assertTrue(r.guardas[0].startswith("formato: responder: faltan argumentos"))

    def test_sin_modelo_o_sin_texto(self):
        self.assertEqual(self.atender(None).motivo, "sin_modelo")
        self.assertEqual(self.atender(ModeloFalso(), texto="  ").motivo, "sin_texto")

    def test_el_mensaje_ya_guardado_no_se_duplica(self):
        modelo = ModeloFalso([responder("Hola de nuevo 😊")])
        self.atender(modelo, "¿sigue disponible?", filas=FILAS + [{"direction": "inbound",
                                                                   "content": "¿sigue disponible?"}])
        textos = [m["texto"] for m in modelo.recibido[0]]
        self.assertEqual(sum("¿sigue disponible?" in t for t in textos), 1)

    def test_con_el_adaptador_real_de_anthropic(self):
        final = {"model": "claude-haiku-5-5", "stop_reason": "tool_use",
                 "content": [{"type": "thinking", "thinking": "", "signature": "firma"},
                             {"type": "tool_use", "id": "toolu_9", "name": "responder",
                              "input": {"mensaje": "Este departamento no tiene estacionamiento 🚗",
                                        "hechos_usados": ["estacionamiento"]}}],
                 "usage": {"input_tokens": 400, "cache_read_input_tokens": 3500, "cache_creation_input_tokens": 0,
                           "output_tokens": 90}}
        http = HTTPFalso((200, final))
        adaptador = modelos.Anthropic("claude-haiku-5-5", "clave-de-prueba", post=http, dormir=mock.Mock())
        r = self.atender(adaptador)
        self.assertEqual((r.origen, r.mensaje), ("agente", "Este departamento no tiene estacionamiento 🚗"))
        cuerpo = http.enviados[0]["json"]
        self.assertEqual(cuerpo["system"][0]["text"], instrucciones.INSTRUCCIONES)
        self.assertIn("responder", [t["name"] for t in cuerpo["tools"]])
        self.assertEqual([m["role"] for m in cuerpo["messages"]], ["user", "assistant", "user", "assistant", "user"])
        self.assertLessEqual(http.enviados[0]["timeout"], 12)

    def test_el_adaptador_no_reintenta_sin_tiempo(self):
        http = HTTPFalso((529, {"error": {"type": "overloaded_error"}}), (200, {}))
        adaptador = modelos.Anthropic("claude-haiku-5-5", "clave", post=http, dormir=mock.Mock())
        with self.assertRaises(modelos.ErrorDelModelo):
            adaptador.responder("x", [{"rol": "usuario", "texto": "hola"}], [], limite=1.5)
        self.assertEqual(len(http.enviados), 1)
        with self.assertRaises(modelos.ErrorDelModelo):
            adaptador.responder("x", [{"rol": "usuario", "texto": "hola"}], [], limite=0.5)
        self.assertEqual(len(http.enviados), 1)


if __name__ == "__main__":
    unittest.main()
