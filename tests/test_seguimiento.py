"""Seguimiento automático ARENZ (followups.py): a quién, cuándo y con qué mensaje."""
import os
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

import app
import banco_conversaciones as banco
import followups

# 15:00 en Lima: horario comercial.
AHORA = datetime(2026, 11, 2, 20, 0, tzinfo=timezone.utc)


def sesion(etapa="qualified", horas=21, **estado):
    return {"phone": "51911111111", "stage": etapa, "state": estado, "summary": "",
            "updated_at": (AHORA - timedelta(hours=horas)).isoformat()}


class TiendaFalsa:
    def __init__(self, sesiones, previous, escribio=False):
        self.sesiones, self.escribio = sesiones, escribio
        self.memory = mock.Mock()
        self.memory.load_session.return_value = previous
        self.guardados = []

    def due_sessions(self, now, config):
        return [s for s in self.sesiones if not followups.already_followed(s)]

    def claim(self, session, now):
        return not self.escribio

    def record(self, phone, previous, stored, now):
        self.guardados.append(stored)


def con_nombre(previous, nombre):
    previous["state"]["customer_name"] = nombre
    return previous


class MensajeTest(unittest.TestCase):
    def test_tras_un_listado_pregunta_por_las_opciones(self):
        previous = con_nombre(banco.historial("qualified", banco.CRITERIOS_PL, "sí", banco.LISTADO_PL), "César")
        texto, guardado = followups.followup_message(previous)
        self.assertTrue(texto.startswith("Hola César, ¿cómo estás? 😊 Soy Cecilia"))
        self.assertIn("opciones de departamentos que te compartí en Pueblo Libre", texto)
        self.assertIn("Responde con el número de la opción", texto)
        self.assertEqual(texto, guardado)

    def test_tras_una_ficha_ofrece_la_visita_y_guarda_la_referencia(self):
        previous = banco.historial("property_detail", banco.CRITERIOS_PL, "1", banco.FICHA_LIBERTADOR)
        texto, guardado = followups.followup_message(previous)
        self.assertTrue(texto.startswith("Hola, ¿cómo estás? 😊"))
        self.assertIn("¿Quieres que coordinemos una visita al departamento?", texto)
        self.assertIn("Ref. C2-268EAF11F560", guardado)
        self.assertNotIn("C2-", app.customer_visible_reply(texto))

    def test_un_si_al_seguimiento_pide_la_visita(self):
        previous = banco.historial("property_detail", banco.CRITERIOS_PL, "1", banco.FICHA_LIBERTADOR)
        _, guardado = followups.followup_message(previous)
        tras = banco.historial("property_detail", banco.CRITERIOS_PL, "1", banco.FICHA_LIBERTADOR, "", guardado)
        self.assertEqual(app.bot_offer(tras), "visita")

    def test_sin_listado_ni_ficha_no_hay_seguimiento(self):
        self.assertIsNone(followups.followup_message(banco.historial("qualified", {}, "hola", app.INTRODUCTION)))


class CampanaTest(unittest.TestCase):
    """03/12: el lead de la campaña que deja de responder recibe un mensaje que retoma la pregunta pendiente."""

    def test_sin_nombre_aun(self):
        previous = {"stage": "qualification", "state": {"campaign": {"ref": "C2-D5ACE8F77103", "step": "name"}}}
        texto, guardado = followups.followup_message(previous)
        self.assertIn("tu nombre", texto)
        self.assertNotIn("C2-", texto)

    def test_retoma_la_pregunta_pendiente(self):
        for paso, pregunta in app.CAMPAIGN_STEP_QUESTIONS.items():
            previous = con_nombre(banco.historial("property_detail", {}, "Sí", "Perfecto 👍 " + pregunta), "Mayli")
            previous["state"]["campaign"] = {"ref": "C2-D5ACE8F77103", "step": paso}
            texto, guardado = followups.followup_message(previous)
            self.assertTrue(texto.startswith("Hola Mayli"), paso)
            self.assertTrue(texto.endswith(pregunta), paso)
            self.assertIn("Ref. C2-D5ACE8F77103", guardado, "la referencia queda en la memoria, no en el mensaje")
            self.assertNotIn("C2-", texto)


class EnvioTest(unittest.TestCase):
    def setUp(self):
        self.previous = banco.historial("qualified", banco.CRITERIOS_PL, "sí", banco.LISTADO_PL)

    def test_envia_y_guarda_una_vez(self):
        tienda, enviar = TiendaFalsa([sesion()], self.previous), mock.Mock()
        resultado = followups.run(tienda, now=AHORA, send=enviar)
        self.assertEqual(resultado[0][1], "enviado")
        enviar.assert_called_once()
        self.assertEqual(len(tienda.guardados), 1)

    def test_no_insiste_si_ya_hubo_seguimiento(self):
        ya = sesion(followup_sent_at=(AHORA - timedelta(hours=2)).isoformat())
        enviar = mock.Mock()
        self.assertEqual(followups.run(TiendaFalsa([ya], self.previous), now=AHORA, send=enviar), [])
        enviar.assert_not_called()

    def test_si_el_cliente_escribio_mientras_tanto_no_envia(self):
        enviar = mock.Mock()
        resultado = followups.run(TiendaFalsa([sesion()], self.previous, escribio=True), now=AHORA, send=enviar)
        self.assertEqual(resultado[0][1], "cliente_escribio")
        enviar.assert_not_called()

    def test_fuera_de_horario_no_envia(self):
        noche = datetime(2026, 11, 3, 3, 0, tzinfo=timezone.utc)  # 22:00 en Lima
        enviar = mock.Mock()
        self.assertEqual(followups.run(TiendaFalsa([sesion()], self.previous), now=noche, send=enviar), [])
        enviar.assert_not_called()

    def test_simular_no_envia_ni_marca(self):
        tienda, enviar = TiendaFalsa([sesion()], self.previous), mock.Mock()
        tienda.claim = mock.Mock()
        resultado = followups.run(tienda, now=AHORA, dry_run=True, send=enviar)
        self.assertEqual(resultado[0][1], "simulado")
        enviar.assert_not_called(); tienda.claim.assert_not_called()

    def test_consulta_solo_etapas_y_ventana_validas(self):
        memoria = mock.Mock(url="https://x.supabase.co", headers={})
        respuesta = mock.Mock(); respuesta.json.return_value = []
        with mock.patch.object(followups.requests, "get", return_value=respuesta) as get:
            followups.FollowupStore(memoria).due_sessions(AHORA, followups.settings())
        consulta = get.call_args_list[0]  # la segunda lectura es la de decisiones del CRM
        params = dict((k, v) for k, v in consulta.kwargs["params"] if k != "updated_at")
        # La etapa de calificación entra solo para leads de campaña (is_due); los demás siguen con listado o ficha.
        self.assertEqual(params["stage"], "in.(property_detail,qualification,qualified)")
        ventana = [v for k, v in consulta.kwargs["params"] if k == "updated_at"]
        self.assertEqual(ventana, [f"lt.{(AHORA - timedelta(hours=1)).isoformat()}",
                                   f"gt.{(AHORA - timedelta(hours=23.5)).isoformat()}"])

    def test_cuando_corresponde(self):
        config = followups.settings()
        campana = {"campaign": {"ref": "C2-D5ACE8F77103", "step": "fit"}}
        casos = [(sesion("property_detail", 2, **campana), True, "campaña: tras 1 h"),
                 (sesion("qualification", 2, campaign={"ref": "C2-D5ACE8F77103", "step": "name"}), True, "campaña: solo el nombre"),
                 (sesion("property_detail", 0.5, **campana), False, "campaña: antes de 1 h"),
                 (sesion("property_detail", 2), False, "ficha normal: antes de 20 h"),
                 (sesion("property_detail", 21), True, "ficha normal: tras 20 h"),
                 (sesion("qualification", 21), False, "calificación normal: nunca"),
                 (sesion("property_detail", 2, campaign={"ref": "C2-D5ACE8F77103", "step": "done"}), False, "guion terminado")]
        for s, esperado, motivo in casos:
            self.assertEqual(followups.is_due(s, AHORA, config), esperado, motivo)

    def test_la_marca_exige_que_el_cliente_no_haya_escrito(self):
        memoria = mock.Mock(url="https://x.supabase.co", headers={})
        respuesta = mock.Mock(); respuesta.json.return_value = []
        s = sesion(customer_name="Ana")
        with mock.patch.object(followups.requests, "patch", return_value=respuesta) as patch:
            self.assertFalse(followups.FollowupStore(memoria).claim(s, AHORA))
        self.assertEqual(patch.call_args.kwargs["params"]["updated_at"], f"eq.{s['updated_at']}")
        self.assertEqual(patch.call_args.kwargs["json"]["state"]["customer_name"], "Ana")


class ScriptTest(unittest.TestCase):
    def test_apagado_por_defecto(self):
        import importlib.util
        ruta = os.path.join(os.path.dirname(os.path.dirname(__file__)), "scripts", "enviar_seguimientos.py")
        spec = importlib.util.spec_from_file_location("enviar_seguimientos", ruta)
        modulo = importlib.util.module_from_spec(spec); spec.loader.exec_module(modulo)
        with mock.patch.dict(os.environ, {"SEGUIMIENTO_AUTOMATICO": ""}), \
                mock.patch.object(modulo.sys, "argv", ["x"]), mock.patch.object(modulo.followups, "run") as run:
            modulo.main()
        run.assert_not_called()


class TareaProgramadaTest(unittest.TestCase):
    def setUp(self):
        self.client = app.app.test_client()

    def llamar(self, token="secreto", **env):
        with mock.patch.dict(os.environ, {"CRON_TOKEN": "secreto", "SEGUIMIENTO_AUTOMATICO": "on", **env}):
            return self.client.post("/tareas/seguimientos", headers={"X-Cron-Token": token})

    def test_sin_token_correcto_no_hace_nada(self):
        with mock.patch.object(followups, "run") as run:
            self.assertEqual(self.llamar("otro").status_code, 403)
            self.assertEqual(self.llamar(CRON_TOKEN="").status_code, 503)
        run.assert_not_called()

    def test_clave_de_supabase(self):
        """pg_cron llama con la clave de la bóveda; el bot la valida con una función de Supabase."""
        clave = "k" * 64
        memoria = mock.Mock()
        memoria.rpc.side_effect = lambda nombre, datos: nombre == "followups_cron_token_valid" and datos["p_token"] == clave
        with mock.patch.object(app, "get_conversation_memory_store", return_value=memoria), \
                mock.patch.object(followups, "run", return_value=[]) as run:
            self.assertEqual(self.llamar(clave, CRON_TOKEN="").status_code, 200)
            self.assertEqual(self.llamar("x" * 64, CRON_TOKEN="").status_code, 403)
            self.assertEqual(self.llamar("corta", CRON_TOKEN="").status_code, 403)
        self.assertEqual(run.call_count, 1)

    def test_supabase_caido_no_abre_la_puerta(self):
        memoria = mock.Mock()
        memoria.rpc.side_effect = app.requests.ConnectionError
        with mock.patch.object(app, "get_conversation_memory_store", return_value=memoria), \
                mock.patch.object(followups, "run") as run:
            self.assertEqual(self.llamar("k" * 64, CRON_TOKEN="").status_code, 403)
        run.assert_not_called()

    def test_apagado_no_envia(self):
        with mock.patch.object(followups, "run") as run:
            self.assertEqual(self.llamar(SEGUIMIENTO_AUTOMATICO="off").get_json(), {"status": "off"})
        run.assert_not_called()

    def test_encendido_ejecuta_y_resume_sin_telefonos(self):
        with mock.patch.object(app, "get_conversation_memory_store", return_value=mock.Mock()), \
                mock.patch.object(followups, "run", return_value=[("51911111111", "enviado", "x"), ("51922222222", "cliente_escribio", None)]):
            respuesta = self.llamar()
        self.assertEqual(respuesta.get_json(), {"status": "ok", "results": {"enviado": 1, "cliente_escribio": 1}})
        self.assertNotIn("519", respuesta.get_data(as_text=True))


if __name__ == "__main__":
    unittest.main()
