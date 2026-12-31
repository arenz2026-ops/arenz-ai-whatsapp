"""El webhook con dos números a la vez: compradores (123) y captación (979). Sin red."""
import hashlib
import hmac
import json
import os
import unittest
from unittest import mock

for nombre, valor in (("VERIFY_TOKEN", "verify"), ("WHATSAPP_TOKEN", "wa"), ("PHONE_NUMBER_ID", "123"), ("APP_SECRET", "secret")):
    os.environ.setdefault(nombre, valor)

import app  # noqa: E402
import embedded_signup as es  # noqa: E402
from eval.simulador_propietarios import FICHA, Almacen  # noqa: E402

DUENO, CLIENTE = "51900000009", "51911111111"


class Memoria:
    url, headers = "https://x.supabase.co", {"apikey": "k"}

    def __init__(self):
        self.tomados = []

    def claim_work(self, message_id):
        self.tomados.append(message_id)
        return "claimed", "t"

    def finish_work(self, *_):
        return True

    def fail_work(self, *_):
        return None


class DosNumerosTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(mock.patch.dict(os.environ, {"AGENTE_PROPIETARIOS": "on"}))
        self.almacen, self.memoria, self.compradores, self.lanzados = Almacen({**FICHA, "is_test": False}), Memoria(), [], []
        for objetivo, valor in ((app, "get_conversation_memory_store"), (app, "owner_store")):
            self.enterContext(mock.patch.object(objetivo, valor, lambda v=valor: self.memoria if v != "owner_store" else self.almacen))
        self.almacen.memoria = self.memoria
        self.enterContext(mock.patch.object(app, "APP_SECRET", "secret"))
        self.enterContext(mock.patch.object(app, "crm_bot_paused", lambda *_: False))
        self.enterContext(mock.patch.object(app, "record_ad_referral", lambda *_: False))
        self.perfiles = self.enterContext(mock.patch.object(app, "record_whatsapp_profiles"))
        self.enterContext(mock.patch.object(app, "webhook_turn", lambda memory, token, mid, sender, *a, **k: self.compradores.append(sender)))
        self.enterContext(mock.patch("agente.propietarios.lanzar", lambda atencion, telefono, clave: self.lanzados.append(telefono)))
        self.enterContext(mock.patch.object(es, "active_credentials", lambda *_: ("wa", "123")))
        self.conexion = self.enterContext(mock.patch.object(es, "owner_connection", return_value={"access_token": "t9", "phone_number_id": "979", "waba_id": "w"}))
        self.cliente = app.app.test_client()

    def llega(self, numero, de, campo="messages", **valor):
        valor = valor or {"messages": [{"id": f"w-{de}", "from": de, "type": "text", "text": {"body": "hola"}}],
                          "contacts": [{"wa_id": de, "profile": {"name": "X"}}]}
        cuerpo = json.dumps({"object": "whatsapp_business_account", "entry": [{"changes": [
            {"field": campo, "value": {"metadata": {"phone_number_id": numero}, **valor}}]}]}).encode()
        firma = "sha256=" + hmac.new(b"secret", cuerpo, hashlib.sha256).hexdigest()
        return self.cliente.post("/webhook", data=cuerpo, content_type="application/json", headers={"X-Hub-Signature-256": firma}).status_code

    def test_un_cliente_de_c2_que_escribe_al_979_no_recibe_nada(self):
        self.assertEqual(self.llega("979", CLIENTE), 200)
        self.assertEqual((self.compradores, self.lanzados, self.almacen.mensajes), ([], [], []))
        self.assertNotIn(CLIENTE, json.dumps(self.perfiles.call_args.args[1]))

    def test_un_propietario_contactado_que_escribe_al_979(self):
        self.assertEqual(self.llega("979", DUENO), 200)
        self.assertEqual((self.compradores, self.lanzados), ([], [DUENO]))

    def test_los_compradores_siguen_igual_en_su_numero(self):
        self.assertEqual(self.llega("123", CLIENTE), 200)
        self.assertEqual((self.compradores, self.lanzados), ([CLIENTE], []))
        self.conexion.assert_not_called()

    def test_con_el_agente_apagado_el_979_sigue_protegido(self):
        with mock.patch.dict(os.environ, {"AGENTE_PROPIETARIOS": "off"}):
            for quien in (CLIENTE, DUENO):
                self.assertEqual(self.llega("979", quien), 200)
            self.assertEqual(self.llega("123", DUENO), 200)
        # Lo del dueño registrado queda para el chat del CRM; nadie le contesta solo, y del cliente no queda rastro.
        self.assertEqual((self.compradores, self.lanzados, [m["body"] for m in self.almacen.mensajes]), ([DUENO], [], ["hola"]))

    def test_los_avisos_de_entrega_del_979_no_llegan_a_los_compradores(self):
        self.almacen.aviso_de_entrega = mock.Mock()
        with mock.patch.object(app, "handle_delivery_statuses") as compradores:
            self.llega("979", DUENO, statuses=[{"id": "wamid.1", "status": "failed", "errors": [{"code": 131049}]}])
        self.almacen.aviso_de_entrega.assert_called_once_with("wamid.1", "fallido", "131049")
        compradores.assert_not_called()

    def test_si_no_se_sabe_de_que_numero_es_no_se_atiende(self):
        import requests
        self.conexion.side_effect = requests.ConnectionError()
        self.assertEqual(self.llega("979", CLIENTE), 500)
        self.assertEqual(self.compradores, [])

    def test_lo_que_se_envia_desde_la_app(self):
        eco = {"message_echoes": [{"id": "e1", "from": "51979000000", "to": DUENO, "type": "text", "text": {"body": "Hola"}},
                                  {"id": "e2", "from": "51979000000", "to": CLIENTE, "type": "text", "text": {"body": "Hola"}}]}
        self.assertEqual(self.llega("979", DUENO, "smb_message_echoes", **eco), 200)
        self.assertEqual([(m["author"], m["body"]) for m in self.almacen.mensajes], [("persona", "Hola")])

    def test_la_foto_de_un_asesor_va_a_captacion(self):
        foto = {"messages": [{"id": "f1", "from": CLIENTE, "type": "image", "image": {"id": "img"}}]}
        with mock.patch.object(app.advisor_notify, "advisor_phones", return_value=[CLIENTE]), \
                mock.patch.object(app, "handle_listing_photo") as leida, mock.patch.object(app, "handle_unreadable_message") as ilegible:
            self.assertEqual(self.llega("123", CLIENTE, **foto), 200)
        self.assertEqual((leida.call_count, ilegible.call_count), (1, 0))


def respuesta(cuerpo=None, estado=200):
    r = mock.Mock(ok=estado < 400, status_code=estado)
    r.json.return_value = cuerpo if cuerpo is not None else {}
    return r


class ConexionTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(mock.patch.dict(os.environ, {"SUPABASE_URL": "https://db.example", "SUPABASE_KEY": "k"}))
        self.limpiar()
        self.addCleanup(self.limpiar)

    @staticmethod
    def limpiar():
        es._CACHE.update(at=None, row=None)
        es._CACHE_PROPIETARIOS.update(at=None, row=None)

    def conectar(self, numero_id):
        with mock.patch("embedded_signup.requests.get") as get, mock.patch("embedded_signup.requests.post", return_value=respuesta()) as post, \
                mock.patch.object(es, "stored_connection", return_value={"phone_number_id": "123"}):
            get.side_effect = [respuesta({"access_token": "t"}), respuesta({"owner_business_info": {"id": es.ALLOWED_BUSINESS_ID}})]
            r = app.app.test_client().post("/conectar-whatsapp/callback", json={"code": "c", "waba_id": "w", "phone_number_id": numero_id, "numero": "propietarios"})
        return r.status_code, [c.args[0] for c in post.call_args_list]

    def test_conectar_el_979_no_toca_el_numero_de_compradores(self):
        estado, urls = self.conectar("979")
        self.assertEqual(estado, 200)
        self.assertIn("whatsapp_owner_connection", urls[-1])
        self.assertFalse(any("/whatsapp_connection" in u for u in urls))

    def test_no_acepta_el_numero_de_compradores(self):
        self.assertEqual(self.conectar("123"), (400, []))

    def test_la_pagina_lleva_el_destino(self):
        cliente = app.app.test_client()
        self.assertIn('numero: "propietarios"', cliente.get("/conectar-whatsapp?numero=propietarios").get_data(as_text=True))
        self.assertIn('numero: ""', cliente.get("/conectar-whatsapp?numero=x").get_data(as_text=True))

    def test_sin_la_tabla_no_hay_numero_y_un_fallo_no_se_confunde_con_eso(self):
        with mock.patch("embedded_signup.requests.get", return_value=respuesta(estado=404)):
            self.assertIsNone(es.owner_connection())
        self.limpiar()
        with mock.patch("embedded_signup.requests.get", side_effect=es.requests.ConnectionError()):
            self.assertRaises(es.requests.ConnectionError, es.owner_connection)


if __name__ == "__main__":
    unittest.main()
