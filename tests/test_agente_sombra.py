"""Pruebas de la fase 4 del agente IA: el interruptor AGENTE_IA en sus 4 valores, la copia del turno que deja el
webhook, la cola de la sombra y /tareas/agente-sombra.

La sombra nunca envía: con cualquier valor del interruptor el cliente recibe lo mismo que con off (responde la v1), y
la cola corre el agente sin red y con las escrituras simuladas. Nombres, teléfonos y datos son inventados.
"""
import copy
import hashlib
import hmac
import json
import os
import re
import threading
import unittest
from pathlib import Path
from unittest import mock

import requests

os.environ.setdefault("VERIFY_TOKEN", "t"); os.environ.setdefault("WHATSAPP_TOKEN", "t")
os.environ.setdefault("PHONE_NUMBER_ID", "1"); os.environ.setdefault("APP_SECRET", "s")

import app  # noqa: E402
import banco_conversaciones as banco  # noqa: E402
from agente import bucle, memoria as memorias, modelos, sombra  # noqa: E402
from test_agente import REF, Inventario  # noqa: E402
from test_agente_guardas import ESTADO, FILAS, ModeloFalso, llamada, responder  # noqa: E402

TELEFONO = "51900000123"
CLAVE_CRON = "c" * 40
SQL = Path(__file__).resolve().parent.parent / "sql" / "agente_sombra.sql"


# =============================================================================== interruptor
class InterruptorTest(unittest.TestCase):
    def test_los_cuatro_valores_y_lo_que_no_es_un_valor(self):
        casos = {None: "off", "": "off", "off": "off", "OFF": "off", " sombra ": "sombra", "Sombra": "sombra",
                 "campana": "campana", "campaña": "campana", "on": "on", "ON": "on",
                 "si": "off", "true": "off", "shadow": "off", "1": "off"}
        for valor, esperado in casos.items():
            with self.subTest(valor=valor), mock.patch.dict(os.environ, {}):
                os.environ.pop("AGENTE_IA", None)
                if valor is not None:
                    os.environ["AGENTE_IA"] = valor
                self.assertEqual(app.agente_ia_modo(), esperado)
                self.assertEqual(app.agente_en_sombra(), esperado == "sombra")
                self.assertEqual(app.agente_atiende_campanas(), esperado in ("campana", "on"))


# =============================================================================== webhook
class WebhookTest(unittest.TestCase):
    """Un turno de punta a punta por /webhook (el caso de cierre del banco de la v1) con cada valor del interruptor."""

    def turno(self, modo, rpc_falla=False, pausado=False):
        caso = next(c for c in banco.CASOS if c["id"] == "cierre_ok_gracias_tras_cerrar")
        historia = copy.deepcopy(caso["historia"])
        self.assertIn("searches", historia["state"])
        orden = []
        memoria = mock.Mock()
        memoria.claim_work.return_value = ("claimed", "token")
        memoria.load_session.return_value = historia

        def rpc(nombre, datos):
            orden.append(nombre)
            if rpc_falla and nombre == "agente_sombra_encolar":
                raise requests.ConnectionError("sin red")

        memoria.rpc.side_effect = rpc
        cuerpo = json.dumps({"object": "whatsapp_business_account", "entry": [{"changes": [{"value": {"messages": [
            {"id": "wamid-sombra", "from": banco.TELEFONO, "type": "text", "text": {"body": "ok gracias"}}]}}]}]}).encode()
        firma = "sha256=" + hmac.new(b"secreto", cuerpo, hashlib.sha256).hexdigest()
        with mock.patch.dict(os.environ, {"CONVERSACION_IA": "on"}), \
                mock.patch.object(app, "APP_SECRET", "secreto"), mock.patch.object(app, "OPENAI_API_KEY", "clave"), \
                mock.patch.object(app, "get_conversation_memory_store", return_value=memoria), \
                mock.patch.object(app, "get_inventory_store", return_value=banco.InventarioFalso()), \
                mock.patch.object(app, "post_openai_response", banco.OpenAIFalso(caso["ia"])), \
                mock.patch.object(app, "crm_bot_paused", return_value=pausado), \
                mock.patch.object(app, "save_paused_inbound"), \
                mock.patch.object(app, "post_graph_message", side_effect=lambda *a, **k: orden.append("envio")) as graph:
            os.environ.pop("AGENTE_IA", None)
            if modo is not None:
                os.environ["AGENTE_IA"] = modo
            respuesta = app.app.test_client().post("/webhook", data=cuerpo, headers={
                "Content-Type": "application/json", "X-Hub-Signature-256": firma})
        encolados = [c.args[1] for c in memoria.rpc.call_args_list if c.args[0] == "agente_sombra_encolar"]
        return respuesta, graph, encolados, memoria, orden

    def test_off_o_sin_valor_no_encola(self):
        for modo in (None, "", "off", "algo"):
            with self.subTest(modo=modo):
                respuesta, graph, encolados, _, _ = self.turno(modo)
                self.assertEqual(respuesta.status_code, 200)
                self.assertEqual(graph.call_args[0][0]["text"]["body"], app.CLOSING_THANKS_REPLY)
                self.assertEqual(encolados, [])

    def test_sombra_responde_la_v1_igual_y_el_turno_se_encola(self):
        _, graph_off, _, memoria_off, _ = self.turno("off")
        respuesta, graph, encolados, memoria, orden = self.turno("sombra")
        self.assertEqual(respuesta.get_json(), {"status": "received", "processed": 1})
        self.assertEqual(graph.call_args_list, graph_off.call_args_list)
        commit, commit_off = memoria.commit_work.call_args[0][0], memoria_off.commit_work.call_args[0][0]
        for parte in ("p_session", "p_inbound", "p_outbound", "p_search"):
            self.assertEqual(commit[parte], commit_off[parte], parte)
        self.assertEqual(len(encolados), 1)
        self.assertLess(orden.index("envio"), orden.index("agente_sombra_encolar"))

    def test_campana_y_on_no_encolan_y_un_lead_sin_campana_lo_atiende_la_v1(self):
        """Desde la fase 5, campana y on ya no son sombra: el agente responde a los leads de campaña
        (tests/test_agente_campana.py) y, con campana, el resto lo atiende la v1, igual que con off. Con on (fase 6) el
        agente atiende también a este lead; sin modelo responde la v1 lo mismo y el motivo queda con el mensaje."""
        _, graph_off, _, memoria_off, _ = self.turno("off")
        for modo in ("campana", "on"):
            with self.subTest(modo=modo):
                respuesta, graph, encolados, memoria, _ = self.turno(modo)
                self.assertEqual(respuesta.get_json(), {"status": "received", "processed": 1})
                self.assertEqual(graph.call_args_list, graph_off.call_args_list)
                commit, commit_off = memoria.commit_work.call_args[0][0], memoria_off.commit_work.call_args[0][0]
                entrada = copy.deepcopy(commit["p_inbound"])
                traza = entrada["extraction"].pop("_agente", None)
                self.assertEqual(traza, {"origen": "v1", "motivo": "sin_modelo"} if modo == "on" else None)
                self.assertEqual(entrada, commit_off["p_inbound"])
                for parte in ("p_session", "p_outbound", "p_search"):
                    self.assertEqual(commit[parte], commit_off[parte], parte)
                self.assertEqual(encolados, [])

    def test_la_copia_del_turno(self):
        _, _, encolados, memoria, _ = self.turno("sombra")
        copia = encolados[0]
        self.assertEqual((copia["p_message_id"], copia["p_phone"]), ("wamid-sombra", banco.TELEFONO))
        self.assertEqual(copia["p_entrada"]["texto"], "ok gracias")
        self.assertNotIn("searches", copia["p_entrada"]["estado"])
        self.assertEqual(copia["p_entrada"]["estado"]["active_search_id"], "busqueda-1")
        self.assertIsNone(copia["p_entrada"]["referido"])
        guardado = memoria.commit_work.call_args[0][0]["p_outbound"]["content"]
        self.assertEqual(copia["p_v1"], {"texto": guardado, "fotos": 0})
        json.dumps(copia)

    def saludo(self, modo, telefono="51900000777", texto="hola"):
        """Un saludo por /webhook desde un número de asesor (o no): (respuesta, envíos, turnos encolados)."""
        memoria = mock.Mock()
        memoria.claim_work.return_value = ("claimed", "token")
        memoria.load_session.return_value = None
        cuerpo = json.dumps({"object": "whatsapp_business_account", "entry": [{"changes": [{"value": {"messages": [
            {"id": "wamid-saludo", "from": telefono, "type": "text", "text": {"body": texto}}]}}]}]}).encode()
        firma = "sha256=" + hmac.new(b"secreto", cuerpo, hashlib.sha256).hexdigest()
        with mock.patch.dict(os.environ, {"ADVISOR_PHONE": "51900000777", "AGENTE_IA": modo}), \
                mock.patch.object(app, "APP_SECRET", "secreto"), \
                mock.patch.object(app, "get_conversation_memory_store", return_value=memoria), \
                mock.patch.object(app, "send_whatsapp_message") as envio:
            respuesta = app.app.test_client().post("/webhook", data=cuerpo, headers={
                "Content-Type": "application/json", "X-Hub-Signature-256": firma})
        encolados = [c.args[1] for c in memoria.rpc.call_args_list if c.args[0] == "agente_sombra_encolar"]
        return respuesta, envio, encolados

    def test_el_saludo_de_un_asesor_tambien_queda_en_la_comparacion(self):
        """El 12/12 un "hola" de prueba desde un número de asesor recibió el "✅ Listo" y no apareció en agente_sombra."""
        respuesta, envio, encolados = self.saludo("sombra")
        self.assertEqual(respuesta.get_json(), {"status": "received", "processed": 1})
        envio.assert_called_once_with("51900000777", app.ADVISOR_CHECKIN_REPLY)    # el asesor recibe lo mismo
        self.assertEqual(encolados, [{
            "p_message_id": "wamid-saludo", "p_phone": "51900000777",
            "p_entrada": {"texto": "hola", "estado": {}, "referido": None, "saludo_de_asesor": True},
            "p_v1": {"texto": app.ADVISOR_CHECKIN_REPLY, "fotos": 0}}])

    def test_el_saludo_de_un_asesor_sin_sombra_no_encola(self):
        for modo in ("off", "campana", "on"):
            with self.subTest(modo=modo):
                respuesta, envio, encolados = self.saludo(modo)
                self.assertEqual(respuesta.get_json(), {"status": "received", "processed": 1})
                envio.assert_called_once_with("51900000777", app.ADVISOR_CHECKIN_REPLY)
                self.assertEqual(encolados, [])

    def test_un_turno_normal_no_lleva_la_marca_de_saludo_de_asesor(self):
        _, _, encolados, _, _ = self.turno("sombra")
        self.assertNotIn("saludo_de_asesor", encolados[0]["p_entrada"])

    def test_si_la_cola_falla_el_cliente_igual_recibe_su_respuesta(self):
        with self.assertLogs("arenz", level="WARNING") as registro:
            respuesta, graph, encolados, _, _ = self.turno("sombra", rpc_falla=True)
        self.assertEqual(respuesta.get_json(), {"status": "received", "processed": 1})
        self.assertEqual(graph.call_args[0][0]["text"]["body"], app.CLOSING_THANKS_REPLY)
        self.assertEqual(len(encolados), 1)
        self.assertTrue(any("Agent shadow enqueue failed" in r for r in registro.output))

    def test_con_el_bot_pausado_por_un_asesor_tampoco_corre_el_agente(self):
        _, graph, encolados, _, _ = self.turno("sombra", pausado=True)
        self.assertFalse(graph.called)
        self.assertEqual(encolados, [])


# =============================================================================== copia del turno
class CopiaDelTurnoTest(unittest.TestCase):
    def test_foto_del_turno(self):
        previo = {"stage": "property_detail", "state": {
            "customer_name": "Ana", "campaign": {"ref": REF, "step": "fit"}, "recent_turns": [],
            "searches": {"x": {}}, "legacy_searches": {"y": {}}, "agente": {"version": 1}}}
        foto = sombra.foto_del_turno(previo, "¿Tiene cochera?", {"headline": "Depa", "ctwa_clid": "x", "body": None})
        self.assertEqual(foto, {"texto": "¿Tiene cochera?", "referido": {"headline": "Depa"},
                                "estado": {"customer_name": "Ana", "campaign": {"ref": REF, "step": "fit"},
                                           "recent_turns": []}})
        self.assertIn("searches", previo["state"])
        self.assertEqual(sombra.foto_del_turno(None, "Hola"), {"texto": "Hola", "estado": {}, "referido": None})

    def test_respuesta_de_la_v1(self):
        plan = {"text": "Hola", "stored": "Hola\n\n🏠 Ficha", "photos": [{"reference": REF, "url": "u"}] * 3}
        self.assertEqual(sombra.respuesta_v1(plan), {"texto": "Hola\n\n🏠 Ficha", "fotos": 3})
        self.assertEqual(sombra.respuesta_v1(None), {"texto": "", "fotos": 0})


# =============================================================================== cola
class StoreFalso:
    def __init__(self, *filas):
        self.filas = list(filas)
        self.guardados = []

    def tomar(self, limite=sombra.LIMITE_POR_VUELTA):
        tomadas, self.filas = self.filas[:limite], self.filas[limite:]
        return tomadas

    def guardar(self, message_id, resultado=None, memoria=None, error=None):
        self.guardados.append({"id": message_id, "resultado": resultado, "memoria": memoria, "error": error})


def fila(message_id="m1", texto="¿Tiene cochera?", estado=None, memoria=None, historial=None, lead=None):
    return {"message_id": message_id, "phone": TELEFONO, "lead": lead, "memoria": memoria,
            "entrada": {"texto": texto, "estado": copy.deepcopy(ESTADO if estado is None else estado), "referido": None},
            "historial": copy.deepcopy(FILAS if historial is None else historial)}


class SinRed:
    """Cualquier intento de salir a la red (WhatsApp, Supabase, proveedores) falla la prueba."""

    def __enter__(self):
        def prohibido(*a, **k):
            raise AssertionError("la sombra no debe salir a la red")
        self.parches = [mock.patch.object(requests, n, side_effect=prohibido) for n in ("get", "post", "request")]
        self.parches += [mock.patch.object(requests.Session, "request", side_effect=prohibido),
                         mock.patch.object(app, "send_whatsapp_message", side_effect=prohibido),
                         mock.patch.object(app, "post_graph_message", side_effect=prohibido)]
        for p in self.parches:
            p.start()
        return self

    def __exit__(self, *exc):
        for p in self.parches:
            p.stop()


class ColaTest(unittest.TestCase):
    def test_el_agente_propone_y_queda_al_lado_de_la_v1(self):
        mensaje = "Te cuento que este departamento no tiene estacionamiento 🚗 ¿La cochera es indispensable para ti?"
        store = StoreFalso(fila())
        with SinRed():
            hechos = sombra.procesar(store, Inventario(), (ModeloFalso([responder(mensaje, "estacionamiento")]), None))
        self.assertEqual(hechos, [("m1", "agente")])
        guardado = store.guardados[0]
        self.assertIsNone(guardado["error"])
        resultado = guardado["resultado"]
        self.assertEqual((resultado["origen"], resultado["texto"], resultado["mensaje"]), ("agente", mensaje, mensaje))
        self.assertEqual(resultado["hechos_usados"], ["estacionamiento"])
        self.assertEqual([h["nombre"] for h in resultado["herramientas"]], ["unidad_del_anuncio", "ficha_unidad"])
        self.assertEqual((resultado["modelo"], resultado["llamadas"]), ("claude-haiku-5-5", 1))
        self.assertGreater(resultado["costo"], 0)
        self.assertEqual(guardado["memoria"]["dicho"], ["estacionamiento"])
        json.dumps(guardado)

    def test_un_adjunto_viejo_del_historial_no_llega_pegado_al_texto(self):
        """El 12/12: "Nueva informacion" y la sombra respondió que no podía abrir imágenes, por una imagen del 30/11.
        La antigüedad se mide contra recibido_at, no contra el momento en que corre la vuelta."""
        historial = FILAS + [{"direction": "inbound", "content": "[El cliente envió una imagen]",
                              "created_at": "2026-12-01T00:23:15.192079+00:00"}]
        modelo = ModeloFalso([responder("¡Claro! 😊 Cuéntame, ¿qué información nueva tienes?")])
        turno = fila(texto="Nueva informacion", historial=historial)
        turno["recibido_at"] = "2026-12-12T22:15:52.821201+00:00"
        store = StoreFalso(turno)
        with SinRed():
            self.assertEqual(sombra.procesar(store, Inventario(), (modelo, None)), [("m1", "agente")])
        self.assertFalse(any("imagen" in m["texto"] for m in modelo.recibido[0]))
        self.assertTrue(modelo.recibido[0][-1]["texto"].endswith("[Mensaje del cliente]\nNueva informacion"))
        # La misma imagen, recién enviada cuando llegó el mensaje: sí acompaña al texto, aunque la vuelta corra después.
        modelo = ModeloFalso([responder("Por aquí no puedo abrir imágenes 🙏 ¿Me lo cuentas en un mensaje?")])
        turno = fila(texto="Nueva informacion", historial=historial)
        turno["recibido_at"] = "2026-12-01T00:23:40+00:00"
        with SinRed():
            sombra.procesar(StoreFalso(turno), Inventario(), (modelo, None))
        self.assertIn("acaba de enviar una imagen", modelo.recibido[0][-1]["texto"])

    def test_la_sombra_nunca_envia_ni_ejecuta_las_escrituras(self):
        modelo = ModeloFalso([llamada("guardar_dato_del_lead", campo="nombre", valor="Ana", cita="soy Ana"),
                              llamada("enviar_ficha", referencia=REF),
                              responder("¡Mucho gusto, Ana! 😊 Te comparto la información del departamento.")])
        store = StoreFalso(fila(texto="Hola, soy Ana, vi el anuncio", estado={}, historial=[]))
        inventario = Inventario()
        antes = copy.deepcopy(inventario.unidades)
        with SinRed():
            hechos = sombra.procesar(store, inventario, (modelo, None))
        self.assertEqual(hechos, [("m1", "agente")])
        resultado = store.guardados[0]["resultado"]
        self.assertEqual([a["tipo"] for a in resultado["escrituras_simuladas"]], ["guardar_dato", "enviar_ficha"])
        self.assertTrue(resultado["ficha"])
        self.assertIn("💰 PRECIO DE VENTA: S/ 285,000", resultado["texto"])
        self.assertEqual(len(resultado["fotos"]), 5)
        self.assertEqual(inventario.unidades, antes)
        self.assertEqual(store.guardados[0]["memoria"]["lead"]["nombre"]["valor"], "Ana")

    def test_la_memoria_de_la_sombra_sigue_de_un_turno_al_otro(self):
        previa = memorias.nueva()
        previa.update(unidad_en_foco=REF, campana=REF, dicho=["precio"], turnos=3)
        previa["lead"]["nombre"] = {"valor": "Ana", "texto": "Ana", "cita": "soy Ana", "fuente": "cliente"}
        estado = copy.deepcopy(ESTADO)
        estado["agente"] = {"version": 1, "turnos": 50}   # lo que traiga la v1 no cuenta: manda la memoria de la sombra
        modelo = ModeloFalso([responder("Te cuento que este departamento no tiene estacionamiento 🚗 ¿La cochera es "
                                        "indispensable para ti?", "estacionamiento")])
        r = sombra.turno(fila(estado=estado, memoria=previa), Inventario(), modelo)
        self.assertEqual(r.origen, "agente", r.guardas)
        self.assertEqual(r.estado["agente"]["turnos"], 4)
        self.assertEqual(r.estado["agente"]["dicho"], ["precio", "estacionamiento"])
        self.assertEqual(previa["turnos"], 3)

    def test_el_nombre_cargado_por_un_asesor_manda(self):
        modelo = ModeloFalso([responder("Te cuento que este departamento no tiene estacionamiento 🚗 ¿La cochera es "
                                        "indispensable para ti?", "estacionamiento")])
        r = sombra.turno(fila(lead={"full_name": "Rosa Asesora", "full_name_source": "manual"}), Inventario(), modelo)
        self.assertEqual(r.estado["agente"]["lead"]["nombre"]["valor"], "Rosa Asesora")

    def test_si_cae_a_la_v1_se_guarda_el_motivo_y_no_la_memoria(self):
        modelo = ModeloFalso([responder("Está libre de hipoteca 😊")], [responder("Está libre de cargas 😊")])
        store = StoreFalso(fila(texto="¿tiene hipoteca?"), fila("m2"))
        with SinRed():
            hechos = sombra.procesar(store, Inventario(), (modelo, None))
        self.assertEqual(hechos[0], ("m1", "v1"))
        primero = store.guardados[0]
        self.assertEqual((primero["resultado"]["origen"], primero["resultado"]["motivo"]), ("v1", "guardas"))
        self.assertTrue(any(g.startswith("G5") for g in primero["resultado"]["guardas"]))
        self.assertEqual(primero["resultado"]["texto"], "")
        self.assertIsNone(primero["memoria"])
        # Sin modelo (falta la clave): el turno también queda registrado, como respaldo a la v1.
        segundo = sombra.procesar(StoreFalso(fila("m3")), Inventario(), (None, None))
        self.assertEqual(segundo, [("m3", "v1")])

    def test_un_error_no_detiene_la_vuelta(self):
        bueno = bucle.Resultado(origen="v1", motivo="sin_modelo")
        store = StoreFalso(fila("m1"), fila("m2"))
        with mock.patch.object(bucle, "atender", side_effect=[RuntimeError("falla"), bueno]), \
                self.assertLogs("arenz.agente", level="WARNING"):
            hechos = sombra.procesar(store, Inventario(), (ModeloFalso(), None))
        self.assertEqual(hechos, [("m1", "error"), ("m2", "v1")])
        self.assertEqual(store.guardados[0], {"id": "m1", "resultado": None, "memoria": None, "error": "RuntimeError"})

    def test_sin_tiempo_el_resto_se_pospone(self):
        reloj = iter([0, 0, sombra.PRESUPUESTO_SEGUNDOS + 1])
        store = StoreFalso(fila("m1"), fila("m2"))
        with mock.patch.object(bucle, "atender", return_value=bucle.Resultado(origen="v1", motivo="sin_modelo")):
            hechos = sombra.procesar(store, Inventario(), (ModeloFalso(), None), reloj=lambda: next(reloj))
        self.assertEqual(hechos, [("m1", "v1"), ("m2", "pospuesto")])
        self.assertEqual(store.guardados[1]["error"], "sin tiempo en esta vuelta")


class HiloTest(unittest.TestCase):
    def test_una_vuelta_a_la_vez(self):
        self.assertTrue(sombra._candado.acquire(blocking=False))
        try:
            self.assertFalse(sombra.iniciar(StoreFalso(fila()), Inventario(), (None, None), en_hilo=False))
        finally:
            sombra._candado.release()
        store = StoreFalso(fila())
        self.assertTrue(sombra.iniciar(store, Inventario(), (None, None), en_hilo=False))
        self.assertEqual(sombra.estado()["status"], "done")
        self.assertEqual(sombra.estado()["resultado"], ["v1"])
        self.assertEqual(len(store.guardados), 1)

    def test_corre_en_un_hilo_aparte(self):
        listo = threading.Event()

        class StoreLento(StoreFalso):
            def tomar(self, limite=4):
                listo.wait(5)
                return super().tomar(limite)

        store = StoreLento(fila())
        self.assertTrue(sombra.iniciar(store, Inventario(), (None, None)))
        self.assertEqual(store.guardados, [])          # la petición no espera al agente
        self.assertFalse(sombra.iniciar(store, Inventario(), (None, None)))
        listo.set()
        hilo = next(h for h in threading.enumerate() if h.name == "agente-sombra")
        hilo.join(5)
        self.assertEqual(len(store.guardados), 1)

    def test_si_supabase_falla_al_tomar_la_vuelta_termina(self):
        class StoreCaido(StoreFalso):
            def tomar(self, limite=4):
                raise requests.ConnectionError("sin red")

        with self.assertLogs("arenz.agente", level="WARNING"):
            self.assertTrue(sombra.iniciar(StoreCaido(), Inventario(), (None, None), en_hilo=False))
        self.assertEqual(sombra.estado()["status"], "error")
        self.assertTrue(sombra._candado.acquire(blocking=False))
        sombra._candado.release()


class StoreTest(unittest.TestCase):
    def test_las_funciones_de_supabase(self):
        memoria = mock.Mock()
        memoria.rpc.side_effect = [ValueError("204"), [fila()], "no es una lista", ValueError("204")]
        store = sombra.Store(memoria)
        self.assertTrue(store.encolar("m1", TELEFONO, {"texto": "Hola"}, {"texto": "Hola v1", "fotos": 0}))
        self.assertEqual(store.tomar(2)[0]["message_id"], "m1")
        self.assertEqual(store.tomar(2), [])
        store.guardar("m1", error="Timeout")
        self.assertEqual([c.args[0] for c in memoria.rpc.call_args_list],
                         ["agente_sombra_encolar", "agente_sombra_tomar", "agente_sombra_tomar", "agente_sombra_guardar"])
        self.assertEqual(memoria.rpc.call_args_list[-1].args[1],
                         {"p_message_id": "m1", "p_resultado": None, "p_memoria": None, "p_error": "Timeout"})

    def test_el_sql_tiene_lo_que_usa_el_codigo(self):
        texto = SQL.read_text(encoding="utf-8")
        for funcion in ("agente_sombra_encolar", "agente_sombra_tomar", "agente_sombra_guardar"):
            self.assertRegex(texto, rf"create or replace function public\.{funcion}\(")
            self.assertRegex(texto, rf"grant execute on function public\.{funcion}\([^)]*\) to service_role")
            self.assertRegex(texto, rf"revoke all on function public\.{funcion}\([^)]*\) from public, anon, authenticated")
        self.assertIn("/tareas/agente-sombra", texto)
        for tabla in ("agente_sombra", "agente_sombra_memoria"):
            self.assertIn(f"alter table public.{tabla} enable row level security", texto)
        # Las fechas con las que el agente distingue un adjunto de recién de uno de hace días, y el historial de un
        # turno cuyo mensaje no está en conversation_messages (el saludo de un asesor).
        self.assertIn("'recibido_at', t.recibido_at,", texto)
        self.assertIn("'created_at', h.created_at)", texto)
        self.assertIn("where c.message_key = 'in:' || t.message_id), t.recibido_at)", texto)
        self.assertIn("as saludo_de_asesor", texto)
        for vista in ("agente_sombra_lado_a_lado", "agente_sombra_diario"):
            self.assertIn(f"create view public.{vista} with (security_invoker = true)", texto)
            self.assertIn(f"revoke all on public.{vista} from anon, authenticated", texto)
        self.assertIsNone(re.search(r"\bgrant\b[^;]*\b(anon|authenticated)\b", texto))


# =============================================================================== tarea
class TareaTest(unittest.TestCase):
    def llamar(self, modo="sombra", token=CLAVE_CRON, memoria="sí", claves=None, iniciar=True):
        memoria = mock.Mock() if memoria == "sí" else memoria
        entorno = {"CRON_TOKEN": CLAVE_CRON, "OPENAI_API_KEY": "", "ANTHROPIC_API_KEY": "", "AGENTE_MODELO": "",
                   **(claves or {})}
        with mock.patch.dict(os.environ, entorno), \
                mock.patch.object(app, "get_conversation_memory_store", return_value=memoria), \
                mock.patch.object(app, "get_inventory_store", return_value=Inventario()), \
                mock.patch.object(sombra, "iniciar", return_value=iniciar) as inicio:
            os.environ.pop("AGENTE_IA", None)
            if modo is not None:
                os.environ["AGENTE_IA"] = modo
            for variable in ("AGENTE_MODELO", "AGENTE_MODELO_RESPALDO"):
                if variable not in (claves or {}):
                    os.environ.pop(variable, None)
            respuesta = app.app.test_client().post("/tareas/agente-sombra", headers={"X-Cron-Token": token})
        return respuesta, inicio

    def test_sin_clave_no_hace_nada(self):
        respuesta, inicio = self.llamar(token="otra")
        self.assertEqual(respuesta.status_code, 403)
        self.assertFalse(inicio.called)

    def test_apagado(self):
        # campana y on: el agente responde en el webhook; la sombra no corre.
        for modo in (None, "off", "algo", "campana", "on"):
            with self.subTest(modo=modo):
                respuesta, inicio = self.llamar(modo)
                self.assertEqual((respuesta.status_code, respuesta.get_json()), (200, {"status": "off"}))
                self.assertFalse(inicio.called)

    def test_sin_memoria_o_sin_modelo(self):
        respuesta, _ = self.llamar(memoria=None)
        self.assertEqual((respuesta.status_code, respuesta.get_json()), (503, {"status": "no_memory"}))
        respuesta, inicio = self.llamar()
        self.assertEqual((respuesta.status_code, respuesta.get_json()), (503, {"status": "no_model"}))
        self.assertFalse(inicio.called)

    def test_lanza_la_vuelta_en_segundo_plano(self):
        respuesta, inicio = self.llamar("sombra", claves={"ANTHROPIC_API_KEY": "k", "AGENTE_MODELO_RESPALDO": ""})
        self.assertEqual((respuesta.status_code, respuesta.get_json()), (202, {"status": "started"}))
        store, inventario, (principal, respaldo) = inicio.call_args.args
        self.assertIsInstance(store, sombra.Store)
        self.assertIsInstance(principal, modelos.Anthropic)
        self.assertIsNone(respaldo)
        self.assertIs(inicio.call_args.kwargs["nombre_valido"], app.bare_name)
        respuesta, inicio = self.llamar(claves={"ANTHROPIC_API_KEY": "k"}, iniciar=False)
        self.assertEqual((respuesta.status_code, respuesta.get_json()), (202, {"status": "already_running"}))
        principal, respaldo = inicio.call_args.args[2]
        self.assertEqual((principal.modelo, respaldo.modelo), ("claude-haiku-5-5", "claude-sonnet-5-5"))


if __name__ == "__main__":
    unittest.main()
