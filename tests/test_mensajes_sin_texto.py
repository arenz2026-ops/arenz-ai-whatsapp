"""Audios, imágenes y demás mensajes sin texto: se guardan con su anuncio y se pide que lo escriban."""
import hashlib
import hmac
import json
import os
import unittest
from contextlib import ExitStack
from datetime import datetime, timezone
from unittest import mock

import requests

for nombre, valor in (("VERIFY_TOKEN", "verify"), ("WHATSAPP_TOKEN", "wa"), ("PHONE_NUMBER_ID", "123"), ("APP_SECRET", "secret")):
    os.environ.setdefault(nombre, valor)

import app  # noqa: E402

TEL = "51900000001"
ANUNCIO = "120000000000000001"
AHORA = datetime(2026, 12, 1, 15, 30, tzinfo=timezone.utc)


class Memoria:
    url, headers = "https://x.supabase.co", {"apikey": "k"}

    def __init__(self):
        self.tomados, self.cerrados, self.fallidos, self.entregas, self.sesion = set(), [], [], [], None

    def claim_work(self, message_id):
        if message_id in self.tomados:
            return "duplicate", None
        self.tomados.add(message_id)
        return "claimed", "t-" + message_id

    def finish_work(self, message_id, token):
        self.cerrados.append((message_id, token))

    def fail_work(self, message_id, token, stage):
        self.fallidos.append((message_id, token, stage))

    def load_session(self, phone):
        return self.sesion

    def record_delivery(self, message_id, state, code=None):
        self.entregas.append((message_id, state))


class Caso(unittest.TestCase):
    def setUp(self):
        self.memoria, self.filas, self.referidos, self.enviados, self.atendidos = Memoria(), [], [], [], []
        self.pausado, self.asesores, self.falla_guardar = False, [], False

    def red(self, url, headers=None, json=None, timeout=None):
        respuesta = mock.Mock(status_code=201)
        respuesta.raise_for_status.return_value = None
        if "conversation_messages" in url:
            if self.falla_guardar:
                raise requests.ConnectionError()
            self.assertIn("on_conflict=message_key", url)
            self.assertIn("ignore-duplicates", headers["Prefer"])
            self.assertIn("return=representation", headers["Prefer"])
            nuevas = [fila for fila in json if fila["message_key"] not in {f["message_key"] for f in self.filas}]
            self.filas += nuevas
            respuesta.json.return_value = nuevas
        else:
            self.assertIn("crm_ad_referrals", url)
            self.referidos.append(json["source_id"])
        return respuesta

    def mensaje(self, tipo="audio", mid="wamid.1", anuncio=None, **extra):
        m = {"from": TEL, "id": mid, "type": tipo, tipo: {"id": "media"}, **extra}
        if anuncio:
            m["referral"] = {"source_id": anuncio, "source_type": "ad"}
        return m

    def entorno(self):
        pila = ExitStack()
        for parche in (mock.patch.object(app.requests, "post", side_effect=self.red),
                       mock.patch.object(app, "get_conversation_memory_store", return_value=self.memoria),
                       mock.patch.object(app, "crm_bot_paused", side_effect=lambda m, f: self.pausado),
                       mock.patch.object(app.advisor_notify, "advisor_phones", side_effect=lambda: self.asesores),
                       mock.patch.object(app, "handle_delivery_statuses", return_value=3),
                       mock.patch.object(app, "send_whatsapp_message", side_effect=lambda to, t: self.enviados.append((to, t)))):
            pila.enter_context(parche)
        return pila

    def atender(self, mensaje, now=AHORA):
        with self.entorno():
            return app.handle_unreadable_message(self.memoria, mensaje, now)

    def post(self, *mensajes, estados=None, objeto="whatsapp_business_account"):
        valor = {"messages": list(mensajes)}
        if estados:
            valor["statuses"] = estados
        raw = json.dumps({"object": objeto, "entry": [{"changes": [{"value": valor}]}]}).encode()
        firma = "sha256=" + hmac.new(app.APP_SECRET.encode(), raw, hashlib.sha256).hexdigest()
        with self.entorno():
            return app.app.test_client().post("/webhook", data=raw, headers={"Content-Type": "application/json", "X-Hub-Signature-256": firma})


class MensajeSinTextoTest(Caso):
    def test_se_guarda_se_registra_el_anuncio_y_se_responde(self):
        for tipo, que in (("audio", "un audio"), ("image", "una imagen"), ("video", "un video"), ("document", "un documento"),
                          ("location", "una ubicación"), ("contacts", "un contacto"), ("sticker", "un sticker"),
                          ("unsupported", "un mensaje que no se puede leer")):
            self.setUp()
            self.assertEqual(self.atender(self.mensaje(tipo, anuncio=ANUNCIO)), "received", tipo)
            entrante, saliente = self.filas
            self.assertEqual(entrante, {"phone": TEL, "message_key": "in:wamid.1", "direction": "inbound",
                                        "content": f"[El cliente envió {que}]", "extraction": None})
            self.assertEqual((saliente["phone"], saliente["direction"], saliente["content"]), (TEL, "outbound", self.enviados[0][1]))
            self.assertEqual(self.referidos, [ANUNCIO])
            self.assertEqual(self.enviados[0][0], TEL)
            self.assertIn(app.UNREADABLE_REPLY, self.enviados[0][1])
            self.assertEqual(self.memoria.cerrados, [("wamid.1", "t-wamid.1")])
            self.assertEqual(self.memoria.entregas, [("wamid.1", "sent")])

    def test_sin_anuncio_no_registra_anuncio(self):
        self.atender(self.mensaje())
        self.assertEqual(self.referidos, [])
        self.assertEqual(len(self.enviados), 1)

    def test_la_primera_vez_se_presenta(self):
        self.atender(self.mensaje())
        self.assertIn(app.ASSISTANT_NAME, self.enviados[0][1])
        self.assertIn(app.COMMERCIAL_BRAND, self.enviados[0][1])

    def test_en_una_conversacion_no_se_presenta_ni_toca_la_busqueda(self):
        self.memoria.sesion = {"stage": "qualification", "state": {}}
        self.atender(self.mensaje())
        self.assertEqual(self.enviados[0][1], app.UNREADABLE_REPLY)
        self.assertEqual({f["message_key"].split(":")[0] for f in self.filas}, {"in", "unreadable"})

    def test_si_no_se_lee_la_sesion_responde_sin_presentarse(self):
        with mock.patch.object(self.memoria, "load_session", side_effect=requests.ConnectionError()):
            self.assertEqual(self.atender(self.mensaje()), "received")
        self.assertEqual(self.enviados[0][1], app.UNREADABLE_REPLY)

    def test_un_album_recibe_un_solo_aviso_y_guarda_todo(self):
        for n in range(5):
            self.assertEqual(self.atender(self.mensaje("image", mid=f"wamid.{n}")), "received")
        self.assertEqual(len(self.enviados), 1)
        self.assertEqual(sum(f["direction"] == "inbound" for f in self.filas), 5)
        self.assertEqual(len(self.memoria.cerrados), 5)
        self.assertEqual(self.memoria.entregas, [("wamid.0", "sent")])

    def test_a_la_hora_siguiente_se_vuelve_a_avisar(self):
        self.atender(self.mensaje(), AHORA)
        self.atender(self.mensaje(mid="wamid.2"), AHORA.replace(hour=16))
        self.atender(self.mensaje(mid="wamid.3"), AHORA.replace(day=2))
        self.assertEqual(len(self.enviados), 3)

    def test_cada_cliente_recibe_su_aviso(self):
        self.atender(self.mensaje())
        self.atender({**self.mensaje(mid="wamid.2"), "from": "51900000002"})
        self.assertEqual([to for to, _ in self.enviados], [TEL, "51900000002"])

    def test_la_hora_real_si_no_se_indica(self):
        self.atender(self.mensaje(), None)
        self.assertRegex(self.filas[1]["message_key"], rf"^unreadable:{TEL}:20\d{{8}}$")

    def test_repetido_no_hace_nada(self):
        self.atender(self.mensaje())
        self.assertEqual(self.atender(self.mensaje()), "duplicate")
        self.assertEqual((len(self.enviados), len(self.filas)), (1, 2))

    def test_un_sticker_en_plena_conversacion_se_guarda_sin_responder(self):
        self.memoria.sesion = {"stage": "handoff", "state": {}}
        self.assertEqual(self.atender(self.mensaje("sticker")), "received")
        self.assertEqual([f["direction"] for f in self.filas], ["inbound"])
        self.assertEqual((self.enviados, self.memoria.entregas), ([], []))
        self.assertEqual(len(self.memoria.cerrados), 1)

    def test_con_el_bot_en_pausa_se_guarda_sin_responder(self):
        self.pausado = True
        self.assertEqual(self.atender(self.mensaje(anuncio=ANUNCIO)), "received")
        self.assertEqual([f["direction"] for f in self.filas], ["inbound"])
        self.assertEqual(self.referidos, [ANUNCIO])
        self.assertEqual(self.enviados, [])
        self.assertEqual(len(self.memoria.cerrados), 1)

    def test_al_asesor_tambien_se_le_responde_como_a_cualquier_cliente(self):
        self.asesores = [TEL]
        self.assertEqual(self.atender(self.mensaje(anuncio=ANUNCIO)), "received")
        self.assertEqual(len(self.enviados), 1)
        self.assertEqual(self.referidos, [ANUNCIO])
        self.assertIn("wamid.1", self.memoria.tomados)

    def test_sin_memoria_no_hace_nada(self):
        self.memoria = None
        self.assertEqual(self.atender(self.mensaje()), "duplicate")
        self.assertEqual(self.enviados, [])

    def test_si_no_se_pudo_guardar_se_marca_para_reintentar_y_no_responde(self):
        self.falla_guardar = True
        self.assertEqual(self.atender(self.mensaje(anuncio=ANUNCIO)), "failed")
        self.assertEqual(self.memoria.fallidos, [("wamid.1", "t-wamid.1", "unreadable")])
        self.assertEqual((self.enviados, self.referidos, self.memoria.cerrados), ([], [], []))

    def test_si_la_base_rechaza_el_mensaje_no_responde(self):
        rechazo = mock.Mock(status_code=400)
        rechazo.raise_for_status.side_effect = requests.HTTPError()
        rechazo.json.return_value = {"message": "error"}
        with self.entorno(), mock.patch.object(app.requests, "post", return_value=rechazo):
            self.assertEqual(app.handle_unreadable_message(self.memoria, self.mensaje(), AHORA), "failed")
        self.assertEqual(self.enviados, [])

    def test_si_falla_al_tomarlo_no_marca_nada(self):
        with mock.patch.object(self.memoria, "claim_work", side_effect=requests.ConnectionError()):
            self.assertEqual(self.atender(self.mensaje()), "failed")
        self.assertEqual(self.memoria.fallidos, [])

    def test_un_reintento_no_duplica_el_aviso(self):
        self.atender(self.mensaje())
        with mock.patch.object(self.memoria, "claim_work", return_value=("reclaimed", "t2")):
            self.assertEqual(self.atender(self.mensaje()), "received")
        self.assertEqual((len(self.enviados), len(self.filas)), (1, 2))

    def test_si_whatsapp_falla_el_mensaje_queda_guardado(self):
        for error in (requests.ConnectionError(), RuntimeError()):
            self.setUp()
            with self.entorno(), mock.patch.object(app, "send_whatsapp_message", side_effect=error):
                self.assertEqual(app.handle_unreadable_message(self.memoria, self.mensaje(), AHORA), "received")
            self.assertEqual(len(self.filas), 2)
            self.assertEqual(self.memoria.entregas, [])


class SeleccionTest(unittest.TestCase):
    def datos(self, *mensajes, objeto="whatsapp_business_account"):
        return {"object": objeto, "entry": [{"changes": [{"value": {"messages": list(mensajes)}}]}]}

    def m(self, tipo, **extra):
        return {"from": TEL, "id": "w", "type": tipo, **extra}

    def test_lo_que_se_sigue_ignorando(self):
        for mensaje in (self.m("text", text={"body": "hola"}), self.m("reaction", reaction={"emoji": "👍"}), self.m("button"),
                        self.m("interactive"), self.m("system"), self.m("order"), self.m("unsupported"),
                        self.m("unsupported", referral={"source_type": "ad"}), {"type": "audio", "id": "w"}, {"type": "audio", "from": TEL}):
            self.assertEqual(app.unreadable_messages(self.datos(mensaje)), [], mensaje)
            self.assertEqual(app.captioned_messages(self.datos(mensaje)), [], mensaje)

    def test_otro_objeto_o_datos_raros(self):
        for datos in (self.datos(self.m("audio"), objeto="page"), None, [], "x", {}, {"object": "whatsapp_business_account"},
                      {"object": "whatsapp_business_account", "entry": [{"changes": [{"value": {}}]}]}):
            self.assertEqual(app.unreadable_messages(datos), [])
            self.assertEqual(app.captioned_messages(datos), [])

    def test_no_soportado_solo_si_viene_de_un_anuncio(self):
        mensaje = self.m("unsupported", referral={"source_id": ANUNCIO})
        self.assertEqual(app.unreadable_messages(self.datos(mensaje)), [mensaje])

    def test_una_imagen_con_texto_se_atiende_como_texto(self):
        for tipo in ("image", "video", "document"):
            mensaje = self.m(tipo, referral={"source_id": ANUNCIO}, **{tipo: {"id": "1", "caption": "  ¿sigue disponible? "}})
            self.assertEqual(app.unreadable_messages(self.datos(mensaje)), [])
            (texto,) = app.captioned_messages(self.datos(mensaje))
            self.assertEqual((texto["type"], texto["text"], texto["from"], texto["id"], texto["referral"]),
                             ("text", {"body": "¿sigue disponible?"}, TEL, "w", {"source_id": ANUNCIO}))

    def test_un_texto_vacio_o_invalido_no_cuenta(self):
        for media in ({"caption": "   "}, {"caption": None}, {"caption": 5}, {}, None, "x"):
            mensaje = self.m("image", image=media)
            self.assertEqual(app.captioned_messages(self.datos(mensaje)), [], media)
            self.assertEqual(app.unreadable_messages(self.datos(mensaje)), [mensaje], media)

    def test_un_audio_no_tiene_texto(self):
        mensaje = self.m("audio", audio={"caption": "x"})
        self.assertEqual(app.unreadable_messages(self.datos(mensaje)), [mensaje])


class WebhookTest(Caso):
    def test_un_audio_se_atiende(self):
        r = self.post(self.mensaje(anuncio=ANUNCIO))
        self.assertEqual((r.status_code, r.get_json()), (200, {"status": "received", "processed": 1}))
        self.assertEqual(self.referidos, [ANUNCIO])
        self.assertEqual(len(self.enviados), 1)

    def test_repetido_responde_200(self):
        self.post(self.mensaje())
        r = self.post(self.mensaje())
        self.assertEqual((r.status_code, r.get_json()), (200, {"status": "duplicate", "processed": 0}))
        self.assertEqual(len(self.enviados), 1)

    def test_si_no_se_guardo_pide_reintento(self):
        self.falla_guardar = True
        self.assertEqual(self.post(self.mensaje()).status_code, 500)

    def test_con_estados_de_entrega_se_atienden_los_dos(self):
        estados = [{"id": "x", "status": "delivered", "recipient_id": TEL}]
        r = self.post(self.mensaje(), estados=estados)
        self.assertEqual(r.get_json()["status"], "received")
        self.assertEqual(self.post(estados=estados).get_json(), {"status": "statuses", "follow_ups": 3})

    def test_una_reaccion_se_ignora(self):
        self.assertEqual(self.post(self.mensaje("reaction")).get_json(), {"status": "ignored"})
        self.assertEqual((self.filas, self.enviados), ([], []))

    def test_imagen_con_texto_y_texto_normal_van_al_flujo_de_siempre(self):
        vistos = []

        def detener(*a, **k):
            vistos.append(a[1])
            raise requests.ConnectionError()

        for mensaje, texto in ((self.mensaje("image", image={"caption": "precio?"}), "precio?"),
                               (self.mensaje("text", mid="w2", text={"body": "hola"}), "hola")):
            with mock.patch.object(app, "generate_reply", side_effect=detener):
                self.post(mensaje)
            self.assertEqual(vistos[-1], texto)
        self.assertEqual(self.enviados, [])

    def test_un_audio_fallido_no_bloquea_el_texto_que_llego_con_el(self):
        self.falla_guardar = True
        vistos = []

        def detener(*a, **k):
            vistos.append(a[1])
            raise requests.ConnectionError()

        with mock.patch.object(app, "generate_reply", side_effect=detener):
            self.post(self.mensaje(), self.mensaje("text", mid="w2", text={"body": "hola"}))
        self.assertEqual(vistos, ["hola"])

    def test_firma_invalida_no_hace_nada(self):
        with self.entorno():
            r = app.app.test_client().post("/webhook", json={"object": "whatsapp_business_account", "entry": [
                {"changes": [{"value": {"messages": [self.mensaje()]}}]}]})
        self.assertEqual(r.status_code, 401)
        self.assertEqual((self.filas, self.enviados), ([], []))


if __name__ == "__main__":
    unittest.main()
