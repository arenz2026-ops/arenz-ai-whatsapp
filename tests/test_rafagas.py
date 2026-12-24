"""Pruebas de la fase 7 del agente IA: ráfagas de mensajes del cliente (rafagas.py, AGRUPAR_RAFAGAS).

Los mensajes de una ráfaga llegan a /webhook como pedidos separados, en hilos distintos (como con gunicorn
--threads); el último responde una sola vez por todos. Los teléfonos y textos son inventados.
"""
import os
import threading
import time
import unittest
import uuid
from unittest import mock

os.environ.setdefault("VERIFY_TOKEN", "t"); os.environ.setdefault("WHATSAPP_TOKEN", "t")
os.environ.setdefault("PHONE_NUMBER_ID", "1"); os.environ.setdefault("APP_SECRET", "s")

import requests  # noqa: E402

import app  # noqa: E402
import banco_conversaciones as banco  # noqa: E402
import rafagas  # noqa: E402
from agente import bucle, modelos  # noqa: E402
from test_agente_campana import ASESOR, TELEFONO, InventarioDeCampana, Supabase  # noqa: E402
from test_agente_guardas import ModeloFalso, responder  # noqa: E402

OTRO = "51900000456"
SILENCIO = 0.4


class SupabaseConCierres(Supabase):
    """El Supabase en memoria de la fase 5, con lo que pasa en processed_messages."""

    def __init__(self, falla_el_commit=False):
        super().__init__()
        self.terminados, self.fallidos, self.reclamados = [], [], []
        self.falla_el_commit = falla_el_commit
        self._candado = threading.Lock()

    def claim_work(self, message_id):
        with self._candado:
            self.reclamados.append(message_id)
        return "claimed", f"token-{message_id}"

    def finish_work(self, message_id, claim_token):
        with self._candado:
            self.terminados.append((message_id, claim_token))
        return True

    def fail_work(self, message_id, claim_token, stage):
        with self._candado:
            self.fallidos.append((message_id, claim_token, stage))

    def commit_work(self, payload):
        if self.falla_el_commit:
            raise requests.ConnectionError("supabase caído")
        return super().commit_work(payload)


class Escena:
    """Varios mensajes del cliente, cada uno en su pedido y su hilo, separados por `pausa` segundos."""

    def __init__(self, modo="off", modelo=None, supabase=None, pausado=(False,), agrupar="on", entorno=None):
        self.modo, self.modelo, self.agrupar, self.entorno = modo, modelo, agrupar, dict(entorno or {})
        self.supabase = supabase or SupabaseConCierres()
        self.enviados, self.pausados = [], []
        self._pausado = list(pausado)
        self._candado = threading.Lock()

    def graph(self, payload):
        with self._candado:
            self.enviados.append(payload)
            n = len(self.enviados)
        respuesta = mock.Mock(status_code=200)
        respuesta.json.return_value = {"messages": [{"id": f"wamid.salida.{n}"}]}
        return respuesta

    def pausa_del_crm(self, memory, phone):
        with self._candado:
            return self._pausado.pop(0) if len(self._pausado) > 1 else self._pausado[0]

    def guardar_pausado(self, memory, phone, message_id, text):
        with self._candado:
            self.pausados.append((message_id, text))

    def escribir(self, *mensajes, pausa=0.05, referral=None):
        """mensajes: textos (de TELEFONO), (teléfono, texto) o el mensaje de WhatsApp sin id ni remitente (un audio).
        Devuelve [(id, código HTTP, cuerpo)] en orden."""
        entorno = {"CONVERSACION_IA": "on", "AGENTE_IA": self.modo, "ADVISOR_PHONE": ASESOR, "ADVISOR_TEMPLATE": "",
                   "AGRUPAR_RAFAGAS": self.agrupar, "RAFAGA_SILENCIO": str(SILENCIO), "RAFAGA_MAXIMO": "3",
                   **self.entorno}
        observacion = {**banco.ia("general_question", ""), "respuesta_cliente": banco.clasificacion("otra")}
        resultados = [None] * len(mensajes)

        def enviar(i, telefono, texto):
            mensaje = {"id": f"wamid.{i}.{uuid.uuid4().hex[:8]}", "from": telefono}
            mensaje.update(texto if isinstance(texto, dict) else {"type": "text", "text": {"body": texto}})
            if referral and i == 0:
                mensaje["referral"] = referral
            respuesta = app.app.test_client().post("/webhook", json={"object": "whatsapp_business_account", "entry": [
                {"changes": [{"value": {"messages": [mensaje]}}]}]})
            resultados[i] = (mensaje["id"], respuesta.status_code, respuesta.get_json())

        with mock.patch.dict(os.environ, entorno), mock.patch.object(app, "OPENAI_API_KEY", "k"), \
                mock.patch.object(app, "get_conversation_memory_store", return_value=self.supabase), \
                mock.patch.object(app, "get_inventory_store", return_value=InventarioDeCampana()), \
                mock.patch.object(app, "crm_bot_paused", self.pausa_del_crm), \
                mock.patch.object(app, "save_paused_inbound", self.guardar_pausado), \
                mock.patch.object(app, "record_ad_referral", return_value=None), \
                mock.patch.object(app, "valid_meta_signature", return_value=True), \
                mock.patch.object(app, "post_graph_message", self.graph), \
                mock.patch.object(app, "post_openai_response", banco.OpenAIFalso(observacion)), \
                mock.patch.object(app, "agent_history", lambda memory, phone, limit=14: memory.historial(limit)), \
                mock.patch.object(app, "crm_lead_name", lambda memory, phone: None), \
                mock.patch.object(modelos, "desde_entorno", return_value=(self.modelo, None)), \
                mock.patch.object(app.requests, "post", side_effect=requests.ConnectionError("sin red")):
            hilos = []
            for i, m in enumerate(mensajes):
                telefono, texto = m if isinstance(m, tuple) else (TELEFONO, m)   # texto: str o el mensaje
                hilo = threading.Thread(target=enviar, args=(i, telefono, texto))
                hilo.start()
                hilos.append(hilo)
                time.sleep(pausa)
            for hilo in hilos:
                hilo.join(20)
        return resultados

    def al_cliente(self, telefono=TELEFONO):
        return [p.get("text", {}).get("body") for p in self.enviados if p.get("to") == telefono and p.get("text")]


# =============================================================================== el módulo
class RafagasTest(unittest.TestCase):
    def esperar_en_hilos(self, r, partes, pausa, silencio, maximo):
        salidas = {}

        def una(i, telefono, texto):
            rafaga, posicion = r.entrar(telefono, {"id": i, "texto": texto})
            salidas[i] = (r.esperar(rafaga, posicion, silencio, maximo), rafaga)
        hilos = []
        for i, (telefono, texto) in enumerate(partes):
            hilos.append(threading.Thread(target=una, args=(i, telefono, texto)))
            hilos[-1].start()
            time.sleep(pausa)
        for hilo in hilos:
            hilo.join(10)
        return salidas

    def test_un_mensaje_solo_responde_tras_el_silencio(self):
        r = rafagas.Rafagas()
        inicio = time.monotonic()
        rafaga, posicion = r.entrar(TELEFONO, {"texto": "Hola"})
        self.assertTrue(r.esperar(rafaga, posicion, 0.2, 1.0))
        self.assertGreaterEqual(time.monotonic() - inicio, 0.19)
        self.assertTrue(rafaga.cerrada)

    def test_el_ultimo_responde_por_todos(self):
        salidas = self.esperar_en_hilos(rafagas.Rafagas(), [(TELEFONO, "Hola"), (TELEFONO, "vi el anuncio"),
                                                             (TELEFONO, "¿tiene cochera?")], 0.05, 0.3, 2.0)
        self.assertEqual([salidas[i][0] for i in range(3)], [False, False, True])
        self.assertIs(salidas[0][1], salidas[2][1])
        self.assertEqual(rafagas.texto(salidas[2][1].partes), "Hola\nvi el anuncio\n¿tiene cochera?")

    def test_otro_cliente_no_se_junta(self):
        salidas = self.esperar_en_hilos(rafagas.Rafagas(), [(TELEFONO, "Hola"), (OTRO, "Buenas")], 0.05, 0.3, 2.0)
        self.assertEqual([salidas[0][0], salidas[1][0]], [True, True])
        self.assertIsNot(salidas[0][1], salidas[1][1])

    def test_pasado_el_maximo_responde_aunque_siga_escribiendo(self):
        partes = [(TELEFONO, f"parte {i}") for i in range(6)]
        salidas = self.esperar_en_hilos(rafagas.Rafagas(), partes, 0.1, 0.3, 0.25)
        primera = salidas[0][1]
        self.assertLess(len(primera.partes), 6)
        self.assertTrue(primera.cerrada)
        self.assertTrue(salidas[len(primera.partes) - 1][0])
        self.assertTrue(salidas[5][0])          # lo que llegó después abrió otra ráfaga
        self.assertIsNot(salidas[5][1], primera)

    def test_un_mensaje_despues_de_cerrada_abre_otra(self):
        r = rafagas.Rafagas()
        rafaga, posicion = r.entrar(TELEFONO, {"texto": "Hola"})
        self.assertTrue(r.esperar(rafaga, posicion, 0.05, 1.0))
        otra, posicion = r.entrar(TELEFONO, {"texto": "¿sigue disponible?"})
        self.assertIsNot(otra, rafaga)
        self.assertEqual(posicion, 0)

    def test_un_turno_a_la_vez_por_cliente(self):
        r = rafagas.Rafagas()
        adentro, maximos, candado = {}, {}, threading.Lock()

        def turno(telefono):
            with r.turno(telefono):
                with candado:
                    adentro[telefono] = adentro.get(telefono, 0) + 1
                    maximos[telefono] = max(maximos.get(telefono, 0), adentro[telefono])
                    maximos["todos"] = max(maximos.get("todos", 0), sum(adentro.values()))
                time.sleep(0.15)
                with candado:
                    adentro[telefono] -= 1
        hilos = [threading.Thread(target=turno, args=(t,)) for t in (TELEFONO, TELEFONO, OTRO)]
        for hilo in hilos:
            hilo.start()
            time.sleep(0.02)
        for hilo in hilos:
            hilo.join(5)
        self.assertEqual(maximos[TELEFONO], 1)      # el mismo cliente, nunca dos a la vez
        self.assertEqual(maximos["todos"], 2)       # otro cliente sí entra en paralelo
        self.assertEqual(r._candados, {})

    def test_texto_sin_repetidos_y_el_primer_anuncio(self):
        partes = [{"texto": " Hola "}, {"texto": "Hola"}, {"texto": ""}, {"texto": "¿precio?", "referral": {"source_id": "x"}},
                  {"texto": "ok", "referral": {"source_id": "y"}}]
        self.assertEqual(rafagas.texto(partes), "Hola\n¿precio?\nok")
        self.assertEqual(rafagas.referral(partes), {"source_id": "x"})
        self.assertIsNone(rafagas.referral([{"texto": "Hola"}]))

    def test_variables(self):
        with mock.patch.dict(os.environ, {"AGRUPAR_RAFAGAS": "", "RAFAGA_SILENCIO": "", "RAFAGA_MAXIMO": ""}):
            self.assertFalse(rafagas.activas())
            self.assertEqual((rafagas.silencio(), rafagas.maximo()), (rafagas.SILENCIO, rafagas.MAXIMO))
        with mock.patch.dict(os.environ, {"AGRUPAR_RAFAGAS": " ON ", "RAFAGA_SILENCIO": "5", "RAFAGA_MAXIMO": "2"}):
            self.assertTrue(rafagas.activas())
            self.assertEqual((rafagas.silencio(), rafagas.maximo()), (5.0, 5.0))   # el máximo nunca es menor
        for malo in ("abc", "0", "-1", "60"):
            with mock.patch.dict(os.environ, {"RAFAGA_SILENCIO": malo}):
                self.assertEqual(rafagas.silencio(), rafagas.SILENCIO, malo)


# =============================================================================== por /webhook
class WebhookTest(unittest.TestCase):
    def test_la_v1_responde_una_vez_con_los_dos_mensajes(self):
        e = Escena()
        (a, codigo_a, cuerpo_a), (b, codigo_b, cuerpo_b) = e.escribir("Hola", "Busco depa en Surco de 2 dormitorios")
        self.assertEqual((codigo_a, codigo_b), (200, 200))
        self.assertEqual(cuerpo_a["status"], "grouped")
        self.assertEqual(cuerpo_b["status"], "received")
        self.assertEqual(len(e.supabase.commits), 1)
        commit = e.supabase.commits[0]
        self.assertEqual(commit["p_message_id"], b)
        self.assertEqual(commit["p_inbound"]["content"], "Hola\nBusco depa en Surco de 2 dormitorios")
        self.assertEqual(len(e.al_cliente()), 1)
        # El absorbido se cierra con su propio token, después del commit del último.
        self.assertIn((a, f"token-{a}"), e.supabase.terminados)
        self.assertEqual(e.supabase.fallidos, [])

    def test_sin_agrupar_cada_mensaje_responde_como_hoy(self):
        e = Escena(agrupar="off")
        e.escribir("Hola", "Busco depa en Surco de 2 dormitorios", pausa=0.3)
        self.assertEqual(len(e.supabase.commits), 2)
        self.assertEqual([c["p_inbound"]["content"] for c in e.supabase.commits],
                         ["Hola", "Busco depa en Surco de 2 dormitorios"])

    def test_dos_clientes_a_la_vez_no_se_mezclan(self):
        e = Escena()
        e.escribir("Hola", (OTRO, "Buenas tardes"))
        contenidos = sorted(c["p_inbound"]["content"] for c in e.supabase.commits)
        self.assertEqual(contenidos, ["Buenas tardes", "Hola"])
        self.assertEqual(len(e.al_cliente(TELEFONO)), 1)
        self.assertEqual(len(e.al_cliente(OTRO)), 1)

    def test_el_mensaje_despues_del_silencio_es_otro_turno(self):
        e = Escena()
        e.escribir("Hola", "Busco depa en Surco", pausa=SILENCIO + 0.4)
        self.assertEqual(len(e.supabase.commits), 2)

    def test_si_el_turno_falla_meta_reintenta_todos(self):
        e = Escena(supabase=SupabaseConCierres(falla_el_commit=True))
        (a, codigo_a, _), (b, codigo_b, _) = e.escribir("Hola", "Busco depa en Surco")
        self.assertEqual((codigo_a, codigo_b), (500, 500))
        fallidos = {m for m, _, _ in e.supabase.fallidos}
        self.assertEqual(fallidos, {a, b})
        self.assertEqual(e.supabase.terminados, [])
        self.assertEqual(e.al_cliente(), [])

    def test_si_un_asesor_toma_la_conversacion_en_la_espera_nadie_responde(self):
        # Libre al llegar cada mensaje; en pausa cuando el último va a responder.
        e = Escena(pausado=(False, False, True))
        (a, _, _), (b, _, _) = e.escribir("Hola", "Busco depa en Surco")
        self.assertEqual(e.supabase.commits, [])
        self.assertEqual(e.al_cliente(), [])
        self.assertEqual(sorted(e.pausados), sorted([(a, "Hola"), (b, "Busco depa en Surco")]))
        self.assertEqual({m for m, _ in e.supabase.terminados}, {a, b})

    def test_el_agente_lee_la_rafaga_como_un_solo_mensaje(self):
        modelo = ModeloFalso([responder("¡Hola! 😊 Soy Cecilia, asistente virtual de CREENZIA Inversiones. ¿En qué distrito buscas?")])
        e = Escena(modo="on", modelo=modelo)
        e.escribir("Hola", "estoy buscando un depa")
        self.assertEqual(len(modelo.recibido), 1)
        ultimo = modelo.recibido[0][-1]
        self.assertEqual(ultimo["rol"], "usuario")
        self.assertTrue(ultimo["texto"].endswith("Hola\nestoy buscando un depa"), ultimo["texto"][-200:])
        self.assertEqual(e.al_cliente(), ["¡Hola! 😊 Soy Cecilia, asistente virtual de CREENZIA Inversiones. ¿En qué distrito buscas?"])
        self.assertEqual(len(e.supabase.commits), 1)

    def test_un_no_me_escriban_al_final_de_la_rafaga_cierra_sin_modelo(self):
        modelo = ModeloFalso()
        e = Escena(modo="on", modelo=modelo)
        e.escribir("Hola", "No me escriban más por favor")
        self.assertEqual(modelo.recibido, [])
        self.assertEqual(e.al_cliente(), [bucle.RESPUESTA_NO_CONTACTAR])
        self.assertEqual(e.supabase.session["stage"], "do_not_contact")


if __name__ == "__main__":
    unittest.main()
