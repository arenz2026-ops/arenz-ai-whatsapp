"""Fase 6 del agente IA (docs/AGENTE_IA_PROPUESTA.md §2.3 y §4): AGENTE_IA=on, buscar_inventario y leads sin anuncio.

Las conversaciones pasan por /webhook con Supabase, WhatsApp y el modelo simulados, sobre el inventario del banco de
conversaciones de la v1 (tests/banco_conversaciones.py: Pueblo Libre, Chorrillos, Surco y Jesús María). Los datos son
inventados: el repositorio es público.
"""
import copy
import os
import unittest
from unittest import mock

os.environ.setdefault("VERIFY_TOKEN", "t"); os.environ.setdefault("WHATSAPP_TOKEN", "t")
os.environ.setdefault("PHONE_NUMBER_ID", "1"); os.environ.setdefault("APP_SECRET", "s")

import app  # noqa: E402
import banco_conversaciones as banco  # noqa: E402
from agente import bucle, busqueda, guardas, herramientas, instrucciones, memoria, modelos  # noqa: E402
from test_agente_campana import ASESOR, TELEFONO, Conversacion, Supabase, criterios  # noqa: E402
from test_agente_guardas import ModeloFalso, llamada, responder  # noqa: E402

LIBERTADOR = banco.LIBERTADOR["public"]["public_reference"]
BOLIVAR_1 = banco.BOLIVAR_1["public"]["public_reference"]
BOLIVAR_2 = banco.BOLIVAR_2["public"]["public_reference"]
HERRERA = banco.HERRERA["public"]["public_reference"]
UNIVERSO = banco.UNIVERSO["public"]["public_reference"]


class InventarioDeBusqueda(banco.InventarioFalso):
    """El inventario del banco de la v1 con lo que además lee el agente."""

    def card_row(self, reference):
        item = banco.POR_REFERENCIA.get(reference)
        return {"card_desc": banco.tarjeta(item) if item else "", "client_notice": ""}

    def unit_for_ad(self, source_id):
        return {"ad-universo": UNIVERSO}.get(source_id)


def buscar(distritos=("Pueblo Libre",), presupuesto=400000, moneda="PEN", dormitorios=2, cochera=False, piso_max=0,
           entrega="cualquiera"):
    return llamada("buscar_inventario", distritos=list(distritos), presupuesto=presupuesto, moneda=moneda,
                   dormitorios=dormitorios, cochera=cochera, piso_max=piso_max, entrega=entrega)


def mostrar(*referencias):
    return llamada("mostrar_opciones", referencias=list(referencias))


PREGUNTA_PRESUPUESTO = ("¡Hola! 😊 Soy Cecilia, asistente virtual de CREENZIA Inversiones. Te ayudo a buscar en Pueblo Libre. ¿Cuál es tu "
                        "presupuesto máximo y es en soles o en dólares?")
OPCIONES = "Estas son las opciones que tengo en Pueblo Libre 🏡"
FICHA = "¡Excelente elección! Te comparto la información del departamento 😊"
DERIVADO = ("¡Listo! Registré tu solicitud: un asesor de CREENZIA Inversiones te enviará los planos y el brochure "
            "del proyecto 😊")


def guion():
    return ModeloFalso(
        [responder(PREGUNTA_PRESUPUESTO)],
        [buscar()],
        [mostrar(LIBERTADOR, BOLIVAR_1, BOLIVAR_2), responder(OPCIONES)],
        [llamada("enviar_ficha", referencia=LIBERTADOR), responder(FICHA)],
        [llamada("derivar_a_asesor", tipo="asesor", motivo="quiere los planos y el brochure"), responder(DERIVADO)],
    )


# =============================================================================== conversación completa
class BusquedaCompletaTest(unittest.TestCase):
    """Un lead sin anuncio: qué busca → opciones → ficha → asesor, con AGENTE_IA=on."""

    @classmethod
    def setUpClass(cls):
        cls.c = Conversacion(guion(), modo="on", inventario=InventarioDeBusqueda())
        cls.turnos = [cls.c.escribir(t) for t in ("Hola, busco un depa en Pueblo Libre de 2 dormitorios",
                                                   "Hasta 400 mil soles", "Me interesa la 1",
                                                   "Quiero que un asesor me envíe los planos")]
        cls.commits = list(cls.c.supabase.commits)

    def test_1_pregunta_lo_que_falta_sin_buscar(self):
        cliente, asesor = self.turnos[0]
        self.assertEqual((cliente, asesor), ([PREGUNTA_PRESUPUESTO], []))
        commit = self.commits[0]
        self.assertEqual(commit["p_session"]["stage"], "qualification")
        self.assertIsNone(commit["p_search"]["search_id"], "sin criterios todavía no hay búsqueda")
        self.assertEqual(commit["p_inbound"]["extraction"]["intent"], "agente")
        herramientas_ofrecidas = self.c.modelo.herramientas
        self.assertIn("buscar_inventario", herramientas_ofrecidas)
        self.assertIn("mostrar_opciones", herramientas_ofrecidas)
        self.assertEqual(self.c.modelo.sistema, instrucciones.INSTRUCCIONES_CON_BUSQUEDA)
        contexto = self.c.modelo.recibido[0][-1]["texto"]
        self.assertIn("Búsqueda del cliente: aún no la dijo", contexto)
        self.assertIn("Siguiente objetivo pendiente: saber qué busca", contexto)
        self.assertNotIn("Unidad en foco", contexto, "un lead sin anuncio no recibe la unidad de una campaña")

    def test_2_la_lista_la_escribe_el_codigo(self):
        cliente, _ = self.turnos[1]
        self.assertEqual(len(cliente), 1)
        texto = cliente[0]
        self.assertTrue(texto.startswith(OPCIONES + "\n\n1. Libertador · Pueblo Libre\nS/ 289,460 · 2 dorm · 56.4 m² · "
                                                    "entrega Dic 2027"))
        self.assertIn("\n\n2. TORRE BOLIVAR · Pueblo Libre\nS/ 357,000 · 2 dorm · 48.66 m²", texto)
        self.assertTrue(texto.endswith(busqueda.CIERRE_DEL_LISTADO))
        self.assertNotIn("Ref.", texto)
        self.assertNotIn("C2-", texto)
        guardado = self.commits[1]["p_outbound"]["content"]
        for referencia in (LIBERTADOR, BOLIVAR_1, BOLIVAR_2):
            self.assertIn(f"Ref. {referencia}", guardado)

    def test_2_la_busqueda_queda_en_el_crm_como_la_de_la_v1(self):
        commit = self.commits[1]
        self.assertTrue(commit["p_search"]["search_id"])
        self.assertEqual(criterios(commit), {"operation": "compra", "property_type": "departamento",
                                             "districts": ["Pueblo Libre"], "budget_max": 400000, "currency": "PEN",
                                             "bedrooms": 2})
        self.assertEqual(commit["p_session"]["stage"], "qualified")
        agente = commit["p_session"]["state"]["agente"]
        self.assertEqual(agente["opciones_mostradas"], [LIBERTADOR, BOLIVAR_1, BOLIVAR_2])
        self.assertIn(HERRERA, agente["resultados"])
        traza = commit["p_inbound"]["extraction"]["agente"]
        self.assertEqual(traza["herramientas"][:2], ["unidad_del_anuncio", "buscar_inventario"])

    def test_2_la_v1_reconoce_las_opciones_numeradas(self):
        """Si un turno cae a la v1, "la 2" sigue funcionando: las marcas son las del listado de la v1."""
        sesion = {"stage": "qualified", "state": {"active_search_id": self.commits[1]["p_search"]["search_id"],
                                                  "searches": {self.commits[1]["p_search"]["search_id"]:
                                                               self.commits[1]["p_search"]["state"]}}}
        self.assertEqual(app.numbered_references(sesion), {1: LIBERTADOR, 2: BOLIVAR_1, 3: BOLIVAR_2})
        self.assertEqual(app.latest_presented_references(sesion), [LIBERTADOR, BOLIVAR_1, BOLIVAR_2])

    def test_3_elige_una_opcion_y_recibe_su_ficha_y_fotos(self):
        cliente, _ = self.turnos[2]
        self.assertTrue(cliente[0].startswith(FICHA + "\n\n"))
        self.assertEqual(len(cliente), 7, "la ficha, 5 fotos y la pregunta")
        self.assertEqual(cliente[-1], "¿Quieres que un asesor te envíe los planos y el brochure del proyecto?")
        commit = self.commits[2]
        self.assertEqual(commit["p_session"]["stage"], "property_detail")
        self.assertIn(f"Ref. {LIBERTADOR}", commit["p_outbound"]["content"])
        self.assertEqual(commit["p_session"]["state"]["agente"]["unidad_en_foco"], LIBERTADOR)
        contexto = self.c.modelo.recibido[3][-1]["texto"]
        self.assertIn(f"Opciones que ya vio (número: referencia): 1: {LIBERTADOR}, 2: {BOLIVAR_1}, 3: {BOLIVAR_2}.",
                      contexto)

    def test_4_la_derivacion_lleva_la_unidad_y_avisa_al_asesor(self):
        cliente, asesor = self.turnos[3]
        self.assertEqual(cliente, [DERIVADO])
        solicitud = self.commits[3]["p_handoff"]
        self.assertEqual((solicitud["request_type"], solicitud["property_reference"]), ("advisor", LIBERTADOR))
        self.assertEqual(solicitud["criteria_snapshot"]["districts"], ["Pueblo Libre"])
        self.assertEqual(len(asesor), 1)
        self.assertIn("Pidió un asesor: quiere los planos y el brochure", asesor[0])
        self.assertEqual(self.commits[3]["p_session"]["stage"], "handoff")


# =============================================================================== evidencia de los criterios
class EvidenciaTest(unittest.TestCase):
    def herramientas(self, *mensajes, memoria_inicial=None):
        self.inventario = InventarioDeBusqueda()
        self.memoria = memoria_inicial or memoria.nueva()
        buscador = busqueda.Buscador(self.inventario, app.canonical_district)
        return herramientas.Herramientas(self.inventario, self.memoria, list(mensajes), buscador=buscador)

    def args(self, **cambios):
        return {**buscar()[1], **cambios}

    def test_lo_que_el_cliente_no_dijo_no_se_busca(self):
        casos = (
            (("busco en Pueblo Libre, 2 dormitorios",), {}, "presupuesto"),
            (("busco en Pueblo Libre hasta 400 mil, 2 dormitorios",), {}, "soles o en dólares"),
            (("busco en Pueblo Libre hasta 400 mil soles, 2 dormitorios",), {"presupuesto": 450000}, "presupuesto"),
            (("busco en Pueblo Libre hasta 400 mil soles, 2 dormitorios",), {"moneda": "USD"}, "soles"),
            (("busco en Pueblo Libre hasta 400 mil soles",), {}, "dormitorios"),
            (("busco en Surco hasta 400 mil soles, 2 dormitorios",), {}, "no nombró Pueblo Libre"),
            (("busco en Pueblo Libre hasta 400 mil soles, 2 dormitorios",), {"distritos": ["Narnia"]}, "no es un distrito"),
            (("hasta 400 mil soles, 2 dormitorios",), {"distritos": []}, "falta el distrito"),
            (("busco en Pueblo Libre hasta 400 mil soles, 2 dormitorios",), {"cochera": True}, "cochera"),
            (("busco en Pueblo Libre hasta 400 mil soles, 2 dormitorios",), {"piso_max": 3}, "piso"),
            (("busco en Pueblo Libre hasta 400 mil soles, 2 dormitorios",), {"presupuesto": 400}, "monto"),
        )
        for mensajes, cambios, motivo in casos:
            with self.subTest(mensajes=mensajes, cambios=cambios):
                h = self.herramientas(*mensajes)
                resultado = h.ejecutar("buscar_inventario", self.args(**cambios))
                self.assertFalse(resultado["ok"])
                self.assertIn(motivo, resultado["error"])
                self.assertEqual(self.inventario.consultas, 0)
                self.assertIsNone(self.memoria["busqueda"])

    def test_como_lo_escribe_el_cliente(self):
        casos = (
            (("Busco en pueblo libre", "hasta S/ 400,000", "de dos dormitorios"), {}),
            (("busco en Pueblo Libre hasta 400k soles, 2 dorm",), {}),
            (("busco en Pueblo Libre, 2 dormitorios, tengo 400 000 soles",), {}),
            (("en cualquier distrito, hasta 400 mil soles, 2 dormitorios",), {"distritos": []}),
            (("busco en Pueblo Libre o Jesús María, hasta 400 mil soles con 2 dormitorios",),
             {"distritos": ["Pueblo Libre", "Jesus Maria"]}),
            (("busco en Pueblo Libre hasta 400 mil soles, 2 dormitorios, con cochera y hasta el piso 5",),
             {"cochera": True, "piso_max": 5}),
        )
        for mensajes, cambios in casos:
            with self.subTest(mensajes=mensajes):
                h = self.herramientas(*mensajes)
                resultado = h.ejecutar("buscar_inventario", self.args(**cambios))
                self.assertTrue(resultado["ok"], resultado)
                self.assertGreater(resultado["total"], 0)

    def test_lo_que_ya_quedo_guardado_vale_aunque_salga_del_historial(self):
        sembrada = memoria.nueva()
        sembrada["busqueda"] = {"distritos": ["Pueblo Libre"], "presupuesto": 400000, "moneda": "PEN",
                                "dormitorios": 2, "cochera": False, "piso_max": 0, "entrega": "cualquiera",
                                "fuente": "v1"}
        h = self.herramientas("¿Tienes más opciones?", memoria_inicial=sembrada)
        self.assertTrue(h.ejecutar("buscar_inventario", self.args())["ok"])

    def test_los_casos_de_busqueda_del_banco_de_la_v1(self):
        """Lo que la IA de la v1 tomó del cliente en el banco (slot_updates) también lo acepta la evidencia del agente,
        salvo lo que el cliente no dijo: "once" no es San Juan de Lurigancho y Santa Catalina es una urbanización."""
        no_dichos = {("real_0001_surko_chrrills", "San Juan de Lurigancho"),
                     ("real_1711_santa_catalina_la_victoria", "santa catalina")}
        buscador = busqueda.Buscador(InventarioDeBusqueda(), app.canonical_district)
        casos = 0
        for caso in banco.CASOS:
            slots = (caso.get("ia") or {}).get("slot_updates") or {}
            if not (slots.get("districts") or slots.get("budget_max") or slots.get("bedrooms")):
                continue
            casos += 1
            estado = (caso.get("historia") or {}).get("state") or {}
            turnos = estado.get("searches", {}).get(estado.get("active_search_id"), {}).get("recent_turns", [])
            mensajes = [caso["cliente"]] + [t["content"] for t in reversed(turnos) if t["direction"] == "user"]
            previa = memoria.cargar(estado)["busqueda"] or {}
            with self.subTest(caso=caso["id"]):
                for nombre in slots.get("districts") or []:
                    distrito = buscador.distrito(nombre)
                    dicho = distrito in buscador.mencionados(mensajes) | set(previa.get("distritos") or [])
                    self.assertEqual(dicho, (caso["id"], distrito or nombre) not in no_dichos, nombre)
                if slots.get("budget_max"):
                    self.assertIn(slots["budget_max"], busqueda._cifras_del_cliente(mensajes) | {previa.get("presupuesto")})
                    self.assertIn(slots["currency"], busqueda._moneda_dicha(mensajes) | {previa.get("moneda")})
                if slots.get("bedrooms"):
                    self.assertTrue(busqueda._dijo_el_numero(slots["bedrooms"], mensajes)
                                    or slots["bedrooms"] == previa.get("dormitorios"))
        self.assertGreaterEqual(casos, 19)

    def test_como_no_es_comas(self):
        buscador = busqueda.Buscador(InventarioDeBusqueda(), app.canonical_district)
        self.assertEqual(buscador.mencionados(["como estas, busco en Lince"]), {"Lince"})
        self.assertIn("San Juan de Lurigancho", buscador.mencionados(["algo en sjl"]))


# =============================================================================== resultados y lista
class ResultadosTest(unittest.TestCase):
    def setUp(self):
        self.inventario = InventarioDeBusqueda()
        self.memoria = memoria.nueva()
        self.h = herramientas.Herramientas(
            self.inventario, self.memoria, ["busco en Pueblo Libre hasta 400 mil soles, 2 dormitorios"],
            buscador=busqueda.Buscador(self.inventario, app.canonical_district))

    def test_solo_datos_publicos(self):
        resultado = self.h.ejecutar("buscar_inventario", buscar()[1])
        self.assertEqual((resultado["total"], resultado["quedan"]), (4, 1))
        self.assertEqual(resultado["opciones"][0], {
            "referencia": LIBERTADOR, "proyecto": "Libertador", "distrito": "Pueblo Libre", "precio": "S/ 289,460",
            "dormitorios": "2", "area": "56.4 m²", "piso": 5, "entrega": "en construcción, entrega Dic 2027",
            "estacionamiento": "por confirmar"})
        self.assertEqual(resultado["criterios"]["presupuesto"], "S/ 400,000")
        self.assertEqual(self.inventario.consultas, 1)

    def test_mas_opciones_trae_las_que_no_vio_y_sigue_la_numeracion(self):
        self.h.ejecutar("buscar_inventario", buscar()[1])
        self.assertTrue(self.h.ejecutar("mostrar_opciones", {"referencias": [LIBERTADOR, BOLIVAR_1, BOLIVAR_2]})["ok"])
        segunda = self.h.ejecutar("buscar_inventario", buscar()[1])
        self.assertEqual([o["referencia"] for o in segunda["opciones"]], [HERRERA])
        hecho = self.h.ejecutar("mostrar_opciones", {"referencias": [HERRERA]})
        self.assertEqual(hecho["numeros"], {HERRERA: 4})
        visible, guardado = busqueda.listado(self.inventario, self.memoria, [HERRERA], "CREENZIA Inversiones")
        self.assertTrue(visible.startswith("4. Casa Herrera · Pueblo Libre\nS/ 360,000"))
        self.assertIn(f"· Ref. {HERRERA}", guardado)
        tercera = self.h.ejecutar("buscar_inventario", buscar()[1])
        self.assertEqual(tercera["opciones"], [])
        self.assertIn("todas las opciones", tercera["nota"])

    def test_una_busqueda_nueva_vuelve_a_numerar(self):
        self.h.ejecutar("buscar_inventario", buscar()[1])
        self.h.ejecutar("mostrar_opciones", {"referencias": [LIBERTADOR]})
        self.h.mensajes_cliente.append("y con 3 dormitorios?")
        self.h.ejecutar("buscar_inventario", buscar(dormitorios=3)[1])
        self.assertEqual(self.memoria["opciones_mostradas"], [])

    def test_solo_se_muestran_unidades_de_la_busqueda(self):
        self.assertFalse(self.h.ejecutar("mostrar_opciones", {"referencias": [LIBERTADOR]})["ok"])
        self.h.ejecutar("buscar_inventario", buscar()[1])
        for referencias in ([UNIVERSO], [], [LIBERTADOR, BOLIVAR_1, BOLIVAR_2, HERRERA]):
            with self.subTest(referencias=referencias):
                self.assertFalse(self.h.ejecutar("mostrar_opciones", {"referencias": referencias})["ok"])
        self.assertEqual(self.h.acciones, [])

    def test_filtros_de_entrega_y_piso(self):
        self.h.mensajes_cliente.append("que sea hasta el piso 4")
        resultado = self.h.ejecutar("buscar_inventario", buscar(piso_max=4)[1])
        self.assertEqual({o["referencia"] for o in resultado["opciones"]}, {BOLIVAR_1, BOLIVAR_2, HERRERA})
        resultado = self.h.ejecutar("buscar_inventario", buscar(entrega="inmediata")[1])
        self.assertEqual(resultado["total"], 0)
        self.assertIn("sin_resultados", resultado["nota"])

    def test_sin_buscador_no_hay_busqueda(self):
        h = herramientas.Herramientas(self.inventario, memoria.nueva(), ["busco en Pueblo Libre hasta 400 mil soles"])
        self.assertNotIn("buscar_inventario", {e["nombre"] for e in h.ofrecidas()})
        self.assertFalse(h.ejecutar("buscar_inventario", buscar()[1])["ok"])
        self.assertEqual(self.inventario.consultas, 0)


# =============================================================================== guardas
class GuardasDeBusquedaTest(unittest.TestCase):
    def revision(self, mensaje, registro=(), acciones=(), memoria_antes=None, memoria_despues=None):
        return guardas.Revision(mensaje=mensaje, hechos_usados=[], registro=list(registro), acciones=list(acciones),
                                memoria_antes=memoria_antes or memoria.nueva(),
                                memoria=memoria_despues or memoria.nueva(), historial=[], mensajes_cliente=["hola"],
                                internos=[])

    def busqueda_hecha(self):
        inventario = InventarioDeBusqueda()
        h = herramientas.Herramientas(inventario, memoria.nueva(),
                                      ["busco en Pueblo Libre hasta 400 mil soles, 2 dormitorios"],
                                      buscador=busqueda.Buscador(inventario, app.canonical_district))
        h.ejecutar("buscar_inventario", buscar()[1])
        return h

    def test_g1_las_cifras_de_la_busqueda_valen_y_las_inventadas_no(self):
        h = self.busqueda_hecha()
        ok = guardas.revisar(self.revision("Tengo 4 opciones en Pueblo Libre hasta S/ 400,000 😊", h.registro,
                                           memoria_despues=h.memoria))
        self.assertEqual(ok, [])
        mal = guardas.revisar(self.revision("Tengo opciones desde S/ 250,000 😊", h.registro, memoria_despues=h.memoria))
        self.assertEqual([f.guarda for f in mal], ["G1"])

    def test_g2_decir_que_hay_opciones_exige_buscar(self):
        fallos = guardas.revisar(self.revision("Sí, tengo opciones en Surco 😊"))
        self.assertIn("G2", [f.guarda for f in fallos])
        self.assertIn("buscar_inventario", str(fallos[0]))

    def test_g3_prometer_la_lista_exige_mostrarla(self):
        h = self.busqueda_hecha()
        fallos = guardas.revisar(self.revision("Te muestro las opciones que encontré 😊", h.registro,
                                               memoria_despues=h.memoria))
        self.assertEqual([f.guarda for f in fallos], ["G3"])

    def test_g6_la_lista_ya_pide_elegir(self):
        fallos = guardas.revisar(self.revision("Mira estas opciones. ¿Cuál te gusta?",
                                               acciones=[{"tipo": "mostrar_opciones", "referencias": [LIBERTADOR]}]))
        self.assertEqual([f.guarda for f in fallos], ["G6"])


# =============================================================================== enrutamiento y respaldo
class EnrutamientoTest(unittest.TestCase):
    def primer_mensaje(self, modo="on", porcentaje=None, texto="Hola, busco depa en Pueblo Libre", referral=None,
                       modelo=None):
        modelo = modelo or ModeloFalso([responder("¡Hola! 😊 Soy Cecilia, asistente virtual de CREENZIA Inversiones. ¿Cuál es tu "
                                                  "presupuesto máximo y es en soles o en dólares?")])
        c = Conversacion(modelo, modo=modo, porcentaje=porcentaje, inventario=InventarioDeBusqueda())
        cliente, _ = c.escribir(texto, ia=banco.ia("new_search", "", districts=["Pueblo Libre"]), referral=referral)
        return c, modelo, cliente

    def test_on_atiende_a_un_lead_sin_anuncio_y_campana_no(self):
        c, modelo, _ = self.primer_mensaje("on")
        self.assertEqual(len(modelo.recibido), 1)
        c, modelo, cliente = self.primer_mensaje("campana")
        self.assertEqual(modelo.recibido, [])
        self.assertTrue(cliente, "responde la v1")
        self.assertNotIn("_agente", c.ultimo["p_inbound"]["extraction"])

    def test_fuera_del_grupo_del_ab_responde_la_v1(self):
        c, modelo, _ = self.primer_mensaje("on", porcentaje=0)
        self.assertEqual(modelo.recibido, [])

    def test_no_me_escriban_lo_cierra_el_codigo_sin_modelo(self):
        campana_universo = {"source_id": "ad-universo", "headline": "", "body": ""}
        for modo, referral in (("on", None), ("campana", campana_universo)):
            with self.subTest(modo=modo):
                modelo = ModeloFalso()
                c = Conversacion(modelo, modo=modo, inventario=InventarioDeBusqueda())
                c.inventario.campanas = frozenset({UNIVERSO})
                cliente, asesor = c.escribir("Por favor ya no me escriban más", referral=referral)
                self.assertEqual(modelo.recibido, [])
                self.assertEqual((cliente, asesor), ([bucle.RESPUESTA_NO_CONTACTAR], []))
                self.assertEqual(c.supabase.session["stage"], "do_not_contact")
                self.assertEqual(c.estado["agente"]["cerrada"], "no_le_interesa")
                self.assertNotIn("campaign", c.estado, "sin seguimiento")
                self.assertEqual(c.ultimo["p_inbound"]["extraction"]["agente"]["origen"], "agente")

    def test_el_texto_es_el_aprobado_de_la_v1(self):
        self.assertEqual(bucle.RESPUESTA_NO_CONTACTAR, app.customer_pause_reply("no me contactes")[0])

    def test_si_pide_otro_medio_decide_el_modelo(self):
        modelo = ModeloFalso([responder("¡Claro! 😊 ¿A qué hora te acomoda que te llame un asesor de CREENZIA "
                                        "Inversiones?")])
        self.primer_mensaje("on", texto="No me escriban por aquí, mejor llámenme", modelo=modelo)
        self.assertEqual(len(modelo.recibido), 1)

    def test_que_es_un_pedido_de_no_ser_contactado(self):
        for texto in ("no me escriban más", "No me contacten", "no me vuelvan a escribir", "no me sigan escribiendo",
                      "dejen de escribirme", "no quiero que me contacten", "no quiero recibir más mensajes",
                      "no me manden más"):
            with self.subTest(texto=texto):
                self.assertTrue(bucle.NO_CONTACTAR.search(texto))
        for texto in ("el asesor no me escribió", "no escribí bien el distrito", "todavía no me contactaron",
                      "no me contestan", "¿no me escribiste ayer?", "no me interesa esa, ¿tienes otra?"):
            with self.subTest(texto=texto):
                self.assertFalse(bucle.NO_CONTACTAR.search(texto))

    def test_un_anuncio_sin_campana_deja_su_unidad_en_foco(self):
        modelo = ModeloFalso([responder("¡Hola! 😊 Soy Cecilia, asistente virtual de CREENZIA Inversiones. ¿Me dices tu nombre?")])
        c, modelo, _ = self.primer_mensaje("on", texto="Hola, me interesa", modelo=modelo,
                                           referral={"source_id": "ad-universo", "headline": "", "body": ""})
        self.assertEqual(c.estado["agente"]["unidad_en_foco"], UNIVERSO)
        self.assertIsNone(c.estado["agente"]["campana"])
        self.assertIn(f"Unidad en foco: {UNIVERSO}", modelo.recibido[0][-1]["texto"])
        self.assertNotIn("campaign", c.estado)

    def test_con_campana_la_busqueda_no_se_ofrece(self):
        c = Conversacion(ModeloFalso([responder("¡Hola! 😊 Soy Cecilia, asistente virtual de CREENZIA Inversiones. ¿Me dices tu nombre?")]),
                         modo="campana", inventario=InventarioDeBusqueda())
        c.inventario.campanas = frozenset({UNIVERSO})
        c.escribir("Hola", referral={"source_id": "ad-universo", "headline": "", "body": ""})
        self.assertNotIn("buscar_inventario", c.modelo.herramientas)
        self.assertEqual(c.modelo.sistema, instrucciones.INSTRUCCIONES, "campana: las mismas instrucciones de la fase 5")
        self.assertNotIn("buscar_inventario", instrucciones.INSTRUCCIONES)


class RespaldoTest(unittest.TestCase):
    def test_si_el_agente_cae_tras_la_lista_la_v1_entiende_la_opcion(self):
        c = Conversacion(ModeloFalso([buscar()], [mostrar(LIBERTADOR, BOLIVAR_1, BOLIVAR_2), responder(OPCIONES)],
                                     modelos.ErrorDelModelo("anthropic: HTTP 529 overloaded_error", 529, True)),
                         modo="on", inventario=InventarioDeBusqueda())
        c.escribir("Busco en Pueblo Libre, 2 dormitorios, hasta 400 mil soles")
        cliente, _ = c.escribir("La 2", ia=banco.ia("confirmation", ""))
        self.assertEqual(c.ultimo["p_inbound"]["extraction"]["_agente"]["motivo"], "error_modelo")
        self.assertIn("TORRE BOLIVAR", cliente[0])
        self.assertIn(f"Ref. {BOLIVAR_1}", c.ultimo["p_outbound"]["content"])
        self.assertEqual(c.estado["agente"]["opciones_mostradas"], [LIBERTADOR, BOLIVAR_1, BOLIVAR_2],
                         "la memoria del agente sigue")

    def test_sin_resultados_se_registra_como_no_match(self):
        c = Conversacion(ModeloFalso(
            [buscar(distritos=["Surco"], presupuesto=150000, dormitorios=0)],
            [llamada("derivar_a_asesor", tipo="sin_resultados", motivo="Surco hasta S/ 150,000"),
             responder("Por ahora no tengo opciones en Surco con ese presupuesto. Le pasé tu búsqueda a un asesor de "
                       "CREENZIA Inversiones para que te escriba con alternativas 😊")]),
            modo="on", inventario=InventarioDeBusqueda())
        cliente, asesor = c.escribir("Busco en Surco hasta 150 mil soles")
        self.assertIn("no tengo opciones en Surco", cliente[0])
        solicitud = c.ultimo["p_handoff"]
        self.assertEqual((solicitud["request_type"], solicitud["property_reference"]), ("no_match", None))
        self.assertEqual(criterios(c.ultimo)["districts"], ["Surco"])
        self.assertEqual(c.supabase.session["stage"], "handoff")
        self.assertEqual(len(asesor), 1)


# =============================================================================== un lead que venía con la v1
class DesdeLaV1Test(unittest.TestCase):
    def sesion_v1(self):
        return banco.historial("qualified", banco.CRITERIOS_PL, "Busco en Pueblo Libre, hasta 400 mil soles",
                               banco.LISTADO_PL)

    def test_la_memoria_se_siembra_con_su_busqueda_y_sus_opciones(self):
        sembrada = memoria.cargar(self.sesion_v1()["state"])
        self.assertEqual(sembrada["busqueda"], {"distritos": ["Pueblo Libre"], "presupuesto": 400000, "moneda": "PEN",
                                                "dormitorios": 2, "cochera": False, "piso_max": 0, "entrega": "futura",
                                                "fuente": "v1"})
        self.assertEqual(sembrada["opciones_mostradas"], [LIBERTADOR, BOLIVAR_1, BOLIVAR_2])
        contexto = instrucciones.contexto(sembrada, None, None, False, "la 2", busqueda=True)
        self.assertIn("Búsqueda del cliente: en Pueblo Libre, hasta S/ 400,000, 2+ dormitorios, entrega futura.",
                      contexto)
        self.assertIn(f"2: {BOLIVAR_1}", contexto)

    def test_la_2_es_la_ficha_de_la_segunda_opcion(self):
        s = Supabase()
        s.session = copy.deepcopy({"stage": "qualified", "summary": "", "state": self.sesion_v1()["state"]})
        s.searches = {"busqueda-1": s.session["state"]["searches"]["busqueda-1"]}
        c = Conversacion(ModeloFalso([llamada("enviar_ficha", referencia=BOLIVAR_1), responder(FICHA)]), modo="on",
                         inventario=InventarioDeBusqueda(), supabase=s)
        cliente, _ = c.escribir("La 2")
        self.assertTrue(cliente[0].startswith(FICHA))
        self.assertIn("TORRE BOLIVAR", cliente[0])
        self.assertEqual(criterios(c.ultimo)["budget_max"], 400000, "la búsqueda de la v1 no se pisa")
        self.assertEqual(criterios(c.ultimo)["payment_method"], "contado")
        self.assertEqual(c.supabase.session["stage"], "property_detail")


if __name__ == "__main__":
    unittest.main()
