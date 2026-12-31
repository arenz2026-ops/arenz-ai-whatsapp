"""El chat de «Propietarios» (agente/chat_propietarios.py): qué se puede enviar, y que nada salga cuando no se debe. Sin red."""
import json
import os
import re
import unittest
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

import requests

from agente import chat_propietarios as c, propietarios as p
from eval.simulador_propietarios import Almacen
from tests import test_crm_sombra as pg

ROOT = Path(__file__).resolve().parent.parent
AHORA = datetime(2027, 1, 5, 15, 0, tzinfo=timezone.utc)
CONEXION = {"phone_number_id": "979", "access_token": "t", "waba_id": "w", "origin": "sistema"}
YO = {"id": "u1", "full_name": "Ana Ficticia"}
SI = {"permission": "si", "stage_code": "identificado", "district": "Chorrillos", "source": "cartel", "is_test": False}


def respuesta(cuerpo, estado=200):
    r = requests.Response()
    r.status_code, r._content = estado, json.dumps(cuerpo).encode()
    return r


class Base(unittest.TestCase):
    def chat(self, ficha=None, conexion=CONEXION, plantilla="APPROVED", modo="on", falla=None):
        self.almacen, self.enviados = Almacen({**SI, **(ficha or {})}), []
        self.almacen.reloj = AHORA

        def publicar(cuerpo):
            self.enviados.append(cuerpo)
            if falla:
                raise falla
            return respuesta({"messages": [{"id": "wamid.1"}]})
        return c.Chat(self.almacen, conexion, lambda: plantilla, publicar, modo, lambda: AHORA)

    def escribe(self, hace, texto="hola"):
        self.almacen.reloj = AHORA - hace
        self.almacen.guardar_mensaje("o1", "propietario", texto, uuid.uuid4().hex)
        self.almacen.reloj = AHORA

    def enviar(self, chat, tipo="primer", texto="", clave=None):
        return chat.enviar(self.almacen.dueno_, YO, tipo, texto, clave or str(uuid.uuid4()))


class PrimerMensajeTest(Base):
    def test_sale_como_plantilla_una_sola_vez(self):
        chat = self.chat()
        self.assertEqual(self.enviar(chat)[1], 200)
        [cuerpo] = self.enviados
        self.assertEqual((cuerpo["type"], cuerpo["template"]["name"], cuerpo["to"]), ("template", c.PLANTILLA, "51900000009"))
        self.assertEqual([x["text"] for x in cuerpo["template"]["components"][0]["parameters"]], ["Ana", "el cartel de venta de su departamento en Chorrillos"])
        [m] = self.almacen.mensajes
        self.assertEqual((m["delivery_state"], m["wa_id"], m["sent_by"], m["kind"]), ("enviado", "wamid.1", "u1", "plantilla"))
        self.assertIn("Hola, le saluda Ana, de CREENZIA Inversiones", m["body"])
        self.assertEqual((self.almacen.dueno_["stage_code"], self.almacen.dueno_["agent_paused"]), ("permiso_pedido", False))   # sigue el agente
        self.assertEqual(self.enviar(chat)[1], 409)
        self.assertEqual(len(self.enviados), 1)

    def test_no_sale(self):
        casos = [({"permission": "no"}, {}, "no lo contacten"), ({"stage_code": "no_contactar"}, {}, "no lo contacten"), ({"permission": "sin_pedir"}, {}, "aceptado antes"),
                 ({"permission": "pedido"}, {}, "aceptado antes"), ({"phone": "014451234"}, {}, "celular"), ({"phone": None}, {}, "celular"),
                 ({}, {"conexion": None}, "número conectado"), ({}, {"plantilla": "PENDING"}, "apruebe"), ({}, {"plantilla": None}, "No se pudo consultar"),
                 ({}, {"modo": "prueba"}, "modo prueba")]
        for ficha, extra, motivo in casos:
            chat = self.chat(ficha, **extra)
            cuerpo, estado = self.enviar(chat)
            self.assertEqual((estado, self.enviados, self.almacen.mensajes), (409, [], []), motivo)
            self.assertIn(motivo, cuerpo["error"])

    def test_dos_pestanas_a_la_vez_no_lo_mandan_dos_veces(self):
        chat = self.chat()
        with mock.patch.object(chat, "ver", return_value={"bloqueo": None, "primer": {"ok": True}, "primer_mensaje": "Hola"}), \
                mock.patch.object(self.almacen, "historial", return_value=[]):
            self.assertEqual([self.enviar(chat)[0]["status"] for _ in range(2)], ["enviado", "duplicado"])
        self.assertEqual(len(self.enviados), 1)

    def test_si_whatsapp_lo_rechaza_se_ve_y_se_puede_repetir(self):
        chat = self.chat(falla=requests.HTTPError(response=respuesta({"error": {"code": 132001}}, 400)))
        cuerpo, estado = self.enviar(chat)
        self.assertEqual((estado, self.almacen.mensajes[0]["delivery_state"], self.almacen.mensajes[0]["error_code"]), (502, "fallido", "132001"))
        self.assertIn("plantilla", cuerpo["error"])
        self.assertEqual(self.almacen.dueno_["stage_code"], "identificado")
        self.assertTrue(chat.ver(self.almacen.dueno_, "Ana")["primer"]["ok"])

    def test_si_no_se_sabe_si_salio_no_se_ofrece_repetirlo(self):
        chat = self.chat(falla=requests.Timeout())
        self.assertEqual(self.enviar(chat)[1], 504)
        self.assertFalse(chat.ver(self.almacen.dueno_, "Ana")["primer"]["ok"])


class TextoLibreTest(Base):
    def test_solo_dentro_de_las_24_horas(self):
        for hace, estado in ((timedelta(hours=23, minutes=59), 200), (timedelta(hours=24), 409), (timedelta(days=5), 409)):
            chat = self.chat({"stage_code": "conversacion"})
            self.escribe(hace)
            cuerpo, obtenido = self.enviar(chat, "texto", "Le llamo a las 5")
            self.assertEqual((obtenido, len(self.enviados)), (estado, 1 if estado == 200 else 0), hace)
        self.assertIn("24 horas", cuerpo["error"])

    def test_a_quien_no_ha_escrito_no(self):
        chat = self.chat()
        self.assertEqual(self.enviar(chat, "texto", "Hola")[1], 409)
        self.assertEqual(self.enviados, [])

    def test_pausa_al_agente_y_no_se_repite(self):
        chat = self.chat({"stage_code": "conversacion"})
        self.escribe(timedelta(minutes=2))
        clave = str(uuid.uuid4())
        self.assertEqual([self.enviar(chat, "texto", "Hola", clave)[0]["status"] for _ in range(2)], ["enviado", "duplicado"])
        self.assertEqual((len(self.enviados), self.enviados[0]["text"]["body"], self.almacen.dueno_["agent_paused"]), (1, "Hola", True))

    def test_solicitudes_raras(self):
        chat = self.chat()
        for tipo, texto, clave in (("texto", "", None), ("otro", "x", None), ("texto", "x" * 5000, None), ("primer", "", "x")):
            self.assertEqual(self.enviar(chat, tipo, texto, clave)[1], 400)
        self.assertEqual(self.enviados, [])


class RecepcionTest(Base):
    def test_un_boton_de_la_plantilla_y_el_no(self):
        self.enterContext(mock.patch.dict(os.environ, {"AGENTE_PROPIETARIOS": "on"}))
        chat = self.chat()
        self.enviar(chat)
        boton = {"id": "b1", "from": "51900000009", "type": "button", "button": {"text": "No, gracias", "payload": "No, gracias"}}
        clave = p.registrar({"canal": "propietarios", "tipo": "entrante", "telefono": "51900000009", "mensaje": boton}, self.almacen)
        self.assertTrue(clave)
        p.Atencion(self.almacen, [], None, lambda *_: respuesta({"messages": [{"id": "wamid.2"}]}), ahora=AHORA, dormir=lambda _: None).responder("51900000009", clave)
        self.assertEqual((self.almacen.dueno_["stage_code"], self.almacen.mensajes[-1]["body"]), ("no_contactar", p.RESPUESTA_NO_CONTACTAR))
        self.assertIn("no lo contacten", chat.ver(self.almacen.dueno_, "Ana")["bloqueo"])

    def test_los_avisos_de_entrega_no_retroceden(self):
        a = p.Almacen(mock.Mock(url="https://x", headers={}), http=mock.Mock())
        a.aviso_de_entrega("wamid.1", "entregado")
        a.aviso_de_entrega("wamid.1", "fallido", "131049")
        params = [x.kwargs["params"]["delivery_state"] for x in a.http.patch.call_args_list]
        self.assertEqual(params, ["in.(enviando,enviado)", "in.(enviando,enviado,entregado)"])
        self.assertIsNone(c.estado_de_entrega({"id": "x", "status": "otro"}))


class PantallaTest(unittest.TestCase):
    CRM = (ROOT / "crm" / "index.html").read_text(encoding="utf-8")

    def test_el_costo_y_el_texto_no_prometen_compradores(self):
        self.assertNotRegex(c.TEXTO_PLANTILLA, r"(?i)clientes|comprador|comisi")
        self.assertIn("cerca de S/ 0.23", self.CRM)

    def test_todo_lo_que_viene_de_whatsapp_va_escapado(self):
        self.assertIn("${esc(x.body)}", re.search(r"function ownBubbles\(chat\)\{(.*?)\n\}", self.CRM, re.S).group(1))


class RutaTest(Base):
    """POST /crm/propietarios/chat con la app de verdad."""

    def setUp(self):
        for nombre, valor in (("VERIFY_TOKEN", "verify"), ("WHATSAPP_TOKEN", "wa"), ("PHONE_NUMBER_ID", "123"), ("APP_SECRET", "secret")):
            os.environ.setdefault(nombre, valor)
        try:
            import app
        except ModuleNotFoundError as error:
            self.skipTest(str(error))
        self.app = app
        self.enterContext(mock.patch.dict(os.environ, {"AGENTE_PROPIETARIOS": "on"}))
        self.chat()
        self.almacen.por_id = lambda _: self.almacen.dueno_
        for objetivo, nombre, valor in ((app, "get_conversation_memory_store", lambda: mock.Mock(url="https://x", headers={})), (p, "Almacen", lambda *_: self.almacen),
                                        (app.embedded_signup, "owner_connection", lambda: CONEXION), (app.embedded_signup, "owner_template_status", lambda *_: "APPROVED")):
            self.enterContext(mock.patch.object(objetivo, nombre, valor))
        self.usuario = self.enterContext(mock.patch.object(app, "crm_user_from_token", return_value=YO))
        self.post = self.enterContext(mock.patch.object(app.requests, "post", return_value=respuesta({"messages": [{"id": "wamid.9"}]})))

    def pedir(self, **cuerpo):
        return self.app.app.test_client().post("/crm/propietarios/chat", json={"owner_id": str(uuid.uuid4()), **cuerpo},
                                               headers={"Authorization": "Bearer t", "Origin": self.app.CRM_ORIGIN})

    def test_consultar_no_envia(self):
        r = self.pedir()
        self.assertEqual((r.status_code, r.get_json()["primer"]["ok"], r.headers["Access-Control-Allow-Origin"]), (200, True, self.app.CRM_ORIGIN))
        self.post.assert_not_called()

    def test_envia_por_el_numero_de_propietarios(self):
        self.assertEqual(self.pedir(tipo="primer", clave=str(uuid.uuid4())).status_code, 200)
        [llamada] = self.post.call_args_list
        self.assertTrue(llamada.args[0].endswith("/979/messages"))
        self.assertEqual(llamada.kwargs["headers"]["Authorization"], "Bearer t")

    def test_sin_sesion_nada(self):
        self.usuario.return_value = None
        self.assertEqual(self.pedir(tipo="primer", clave=str(uuid.uuid4())).status_code, 403)
        self.post.assert_not_called()

    def test_sin_numero_de_propietarios_no_usa_el_de_compradores(self):
        with mock.patch.object(self.app.embedded_signup, "owner_connection", lambda: None):
            self.assertEqual(self.pedir(tipo="primer", clave=str(uuid.uuid4())).status_code, 409)
        self.post.assert_not_called()


@unittest.skipUnless(pg._postgres(), "sin PostgreSQL local")
class SqlTest(pg.SqlTest):
    def test_funciones_en_postgres(self):
        from tests.test_agente_propietarios import SQL as AGENTE
        from tests.test_crm_propietarios import BASE, SQL as EMBUDO
        propio = (ROOT / "sql" / "chat_propietarios.sql").read_text(encoding="utf-8")
        self.sql("do $$ begin create role service_role; exception when duplicate_object then null; end $$;")
        for texto in ((ROOT / "tests" / "sql" / "crm_base.sql").read_text(encoding="utf-8"), BASE, EMBUDO, AGENTE):
            self.sql(texto)
        self.sql("""insert into public.crm_owners(id, full_name, district) values ('00000000-0000-0000-0000-0000000000b1', 'Rosa', 'Chorrillos');
                    insert into public.crm_owner_messages(owner_id, author, body, message_key, delivery_state) values ('00000000-0000-0000-0000-0000000000b1', 'agente', 'hola', 'k0', 'enviado');""")
        self.sql(propio)
        self.sql(propio)
        self.assertIn("LISTO", self.sql("""
            insert into public.crm_owner_messages(owner_id, author, body, message_key, delivery_state, wa_id, kind) values ('00000000-0000-0000-0000-0000000000b1', 'persona', 'hola', 'k1', 'leido', 'w1', 'plantilla');
            insert into public.whatsapp_owner_connection(waba_id, phone_number_id, access_token) values ('w', '9', 't');
            do $$ begin
              assert (select count(*) from public.crm_owner_messages) = 2, 'mensajes';
              assert (select origin from public.whatsapp_owner_connection) = 'app', 'origen';
              begin insert into public.crm_owner_messages(owner_id, author, body, message_key, delivery_state) values ('00000000-0000-0000-0000-0000000000b1', 'persona', 'x', 'k2', 'raro'); raise exception 'FALLA';
              exception when check_violation then null; end;
            end $$;
            select 'LISTO';"""))


if __name__ == "__main__":
    unittest.main()
