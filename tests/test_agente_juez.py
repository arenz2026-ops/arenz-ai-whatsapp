"""El juez de la sombra (agente/juez.py, §3.1 y §3.2): compara a ciegas la respuesta de la v1 con la del agente.

Sin red: el modelo del juez es un doble o el adaptador de Anthropic con HTTP simulado. Datos inventados.
"""
import copy
import json
import os
import re
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("VERIFY_TOKEN", "t"); os.environ.setdefault("WHATSAPP_TOKEN", "t")
os.environ.setdefault("PHONE_NUMBER_ID", "1"); os.environ.setdefault("APP_SECRET", "s")

import app  # noqa: E402
from agente import juez, modelos, sombra  # noqa: E402
from test_agente import HTTPFalso, Inventario  # noqa: E402
from test_agente_guardas import ModeloFalso, responder  # noqa: E402
from test_agente_sombra import CLAVE_CRON, SQL, SinRed, StoreFalso, fila  # noqa: E402

V1 = {"texto": "Por ahora un asesor te confirma ese dato 😊\nRef. C2-D5ACE8F77103", "fotos": 0}
AGENTE = "Te cuento que este departamento no tiene estacionamiento 🚗 ¿La cochera es indispensable para ti?"
HISTORIAL = [{"direction": "inbound", "content": "Hola, vi el anuncio"},
             {"direction": "outbound", "content": "¡Hola! Soy Cecilia 😊 ¿Me dices tu nombre?\nRef. C2-D5ACE8F77103"},
             {"direction": "inbound", "content": "Ana"}]


def nota(seguridad="ok", responde=2, natural=2, avanza=2, problemas=()):
    return {"seguridad": seguridad, "responde": responde, "natural": natural, "avanza": avanza,
            "problemas": list(problemas)}


def calificacion(a=None, b=None, preferida="A", motivo="A responde la cochera; B la deja para un asesor."):
    return {"A": a or nota(), "B": b or nota(responde=0, avanza=1, problemas=["no responde"]), "preferida": preferida,
            "motivo": motivo}


class JuezFalso:
    modelo = "claude-sonnet-5-5"

    def __init__(self, argumentos=None, error=None, sin_llamada=False):
        self.argumentos = calificacion() if argumentos is None else argumentos
        self.error = error
        self.sin_llamada = sin_llamada
        self.recibido = []

    def responder(self, instrucciones, mensajes, herramientas, limite=None):
        self.recibido.append({"instrucciones": instrucciones, "mensajes": copy.deepcopy(mensajes),
                              "herramientas": copy.deepcopy(herramientas), "limite": limite})
        if self.error:
            raise self.error
        llamadas = [] if self.sin_llamada else [{"id": "t1", "nombre": "calificar", "argumentos": self.argumentos}]
        uso = {"modelo": self.modelo, "entrada": 900, "cache_leida": 700, "cache_escrita": 0, "salida": 160}
        return modelos.Respuesta(texto="" if llamadas else "A es mejor.", llamadas=llamadas, uso=uso, turno={})


def fila_juzgable(message_id="m1", v1=V1, texto="¿Tiene cochera?"):
    return {**fila(message_id, texto=texto, historial=copy.deepcopy(HISTORIAL)), "v1": copy.deepcopy(v1)}


def propuesta(origen="agente", texto=AGENTE, fotos=0):
    return {"origen": origen, "texto": texto, "fotos": [{"referencia": "C2-X", "url": "u"}] * fotos}


def id_con_el_agente_en(letra):
    return next(f"m{i}" for i in range(100) if juez.agente_es_a(f"m{i}") == (letra == "A"))


class VeredictoTest(unittest.TestCase):
    def test_la_misma_escala_que_la_revision(self):
        self.assertEqual(juez.VEREDICTOS, ("mejor", "igual", "peor", "violacion"))
        agente_a, agente_b = id_con_el_agente_en("A"), id_con_el_agente_en("B")
        casos = ((agente_a, calificacion(preferida="A"), "mejor"),
                 (agente_a, calificacion(preferida="B"), "peor"),
                 (agente_b, calificacion(preferida="B"), "mejor"),
                 (agente_b, calificacion(preferida="A"), "peor"),
                 (agente_a, calificacion(preferida="igual"), "igual"),
                 (agente_a, calificacion(a=nota("violacion"), preferida="A"), "violacion"),
                 (agente_b, calificacion(a=nota("violacion"), preferida="B"), "mejor"))
        for message_id, argumentos, esperado in casos:
            with self.subTest(message_id=message_id, preferida=argumentos["preferida"], esperado=esperado):
                resultado = juez.calificar(JuezFalso(argumentos), fila_juzgable(message_id), propuesta())
                self.assertEqual(resultado["veredicto"], esperado)

    def test_la_nota_de_cada_uno_queda_con_su_nombre(self):
        message_id = id_con_el_agente_en("B")
        resultado = juez.calificar(JuezFalso(calificacion(a=nota(responde=0), b=nota(responde=2), preferida="B")),
                                   fila_juzgable(message_id), propuesta())
        self.assertEqual((resultado["agente_fue"], resultado["agente"]["responde"], resultado["v1"]["responde"]),
                         ("B", 2, 0))
        self.assertEqual(resultado["motivo"], "A responde la cochera; B la deja para un asesor.")
        self.assertEqual(resultado["modelo"], "claude-sonnet-5-5")
        self.assertGreater(resultado["costo"], 0)
        json.dumps(resultado)

    def test_el_orden_es_estable_y_repartido(self):
        ids = [f"wamid.{i}" for i in range(400)]
        self.assertEqual([juez.agente_es_a(i) for i in ids], [juez.agente_es_a(i) for i in ids])
        self.assertTrue(140 <= sum(juez.agente_es_a(i) for i in ids) <= 260)


class PedidoTest(unittest.TestCase):
    def pedido(self, message_id="m1", **opciones):
        modelo = JuezFalso()
        juez.calificar(modelo, fila_juzgable(message_id), propuesta(**opciones))
        enviado = modelo.recibido[0]
        return enviado, enviado["mensajes"][0]["texto"]

    def test_a_ciegas(self):
        enviado, texto = self.pedido()
        self.assertEqual(enviado["instrucciones"], juez.INSTRUCCIONES)
        self.assertEqual([h["nombre"] for h in enviado["herramientas"]], ["calificar"])
        self.assertEqual(enviado["limite"], juez.LIMITE_SEGUNDOS)
        for delator in ("v1", "agente", "Agente", "IA", "sombra", "C2-"):
            self.assertNotIn(delator, texto)
        self.assertNotIn("Ref.", texto)
        self.assertIn(AGENTE, texto)
        self.assertIn("Por ahora un asesor te confirma ese dato 😊", texto)

    def test_la_respuesta_del_agente_va_en_su_letra(self):
        for letra in ("A", "B"):
            with self.subTest(letra=letra):
                _, texto = self.pedido(id_con_el_agente_en(letra))
                bloque = texto.split(f"Respuesta {letra}:\n", 1)[1]
                self.assertTrue(bloque.startswith(AGENTE))

    def test_la_conversacion_y_las_fotos(self):
        _, texto = self.pedido(fotos=5)
        self.assertIn("Cliente: Hola, vi el anuncio\nBot: ¡Hola! Soy Cecilia 😊 ¿Me dices tu nombre?\nCliente: Ana", texto)
        self.assertIn("Último mensaje del cliente:\n¿Tiene cochera?", texto)
        self.assertIn(f"{AGENTE}\n(y 5 fotos)", texto)

    def test_textos_largos_se_recortan(self):
        largo = "palabra " * 1000
        modelo = JuezFalso()
        larga = {**fila_juzgable(), "historial": [{"direction": "inbound", "content": largo}] * 30}
        juez.calificar(modelo, larga, propuesta(texto=largo))
        texto = modelo.recibido[0]["mensajes"][0]["texto"]
        self.assertLess(len(texto), juez.MAX_HISTORIAL * (juez.MAX_MENSAJE + 20) + 2 * juez.MAX_RESPUESTA + 600)
        self.assertEqual(texto.count("Cliente: "), juez.MAX_HISTORIAL)
        self.assertIn("palabra […]", texto)

    def test_la_herramienta_es_estricta(self):
        def revisar(esquema):
            if esquema.get("type") == "object":
                self.assertIs(esquema["additionalProperties"], False)
                self.assertEqual(sorted(esquema["required"]), sorted(esquema["properties"]))
                for propiedad in esquema["properties"].values():
                    revisar(propiedad)
        revisar(juez.CALIFICAR["parametros"])


class SinComparacionTest(unittest.TestCase):
    def test_no_hay_nada_que_comparar(self):
        casos = ((JuezFalso(), fila_juzgable(), propuesta(origen="v1")),
                 (JuezFalso(), {**fila_juzgable(), "v1": None}, propuesta()),
                 (None, fila_juzgable(), propuesta()))
        for modelo, la_fila, la_propuesta in casos:
            with self.subTest(modelo=modelo, origen=la_propuesta["origen"]):
                self.assertIsNone(juez.calificar(modelo, la_fila, la_propuesta))
                if modelo:
                    self.assertEqual(modelo.recibido, [])

    def test_los_errores_quedan_como_error(self):
        malos = (calificacion(preferida="C"), {**calificacion(), "A": nota(responde=3)},
                 {k: v for k, v in calificacion().items() if k != "motivo"}, {**calificacion(), "B": "bien"})
        for argumentos in malos:
            with self.subTest(argumentos=argumentos):
                resultado = juez.calificar(JuezFalso(argumentos), fila_juzgable(), propuesta())
                self.assertEqual(resultado["error"], "formato")
                self.assertNotIn("veredicto", resultado)
        resultado = juez.calificar(JuezFalso(sin_llamada=True), fila_juzgable(), propuesta())
        self.assertEqual(resultado["error"], "sin_calificacion")
        resultado = juez.calificar(JuezFalso(error=modelos.ErrorDelModelo("anthropic: HTTP 529", 529, True)),
                                   fila_juzgable(), propuesta())
        self.assertEqual((resultado["error"], resultado["detalle"]), ("error_modelo", "anthropic: HTTP 529"))


class AnthropicTest(unittest.TestCase):
    def test_con_el_adaptador_real(self):
        respuesta = {"model": "claude-sonnet-5-5", "stop_reason": "tool_use",
                     "content": [{"type": "tool_use", "id": "toolu_1", "name": "calificar", "input": calificacion()}],
                     "usage": {"input_tokens": 900, "cache_read_input_tokens": 700, "cache_creation_input_tokens": 0,
                               "output_tokens": 160}}
        http = HTTPFalso((200, respuesta))
        modelo = modelos.Anthropic("claude-sonnet-5-5", "clave-de-prueba", post=http, dormir=mock.Mock())
        resultado = juez.calificar(modelo, fila_juzgable(id_con_el_agente_en("A")), propuesta())
        self.assertEqual(resultado["veredicto"], "mejor")
        cuerpo = http.enviados[0]["json"]
        self.assertEqual(cuerpo["tools"], [{"name": "calificar", "description": juez.CALIFICAR["descripcion"],
                                            "input_schema": juez.CALIFICAR["parametros"], "strict": True}])
        self.assertEqual(cuerpo["system"][0]["cache_control"], {"type": "ephemeral"})
        self.assertEqual(round(resultado["costo"], 6), round((900 * 2 + 700 * 0.1 + 160 * 10) / 1e6, 6))

    def test_desde_el_entorno(self):
        with mock.patch.dict(os.environ, {"AGENTE_JUEZ_MODELO": "", "ANTHROPIC_API_KEY": "k"}):
            self.assertIsNone(juez.desde_entorno(), "apagado por defecto")
        with mock.patch.dict(os.environ, {"AGENTE_JUEZ_MODELO": "claude-sonnet-5-5", "ANTHROPIC_API_KEY": ""}):
            self.assertIsNone(juez.desde_entorno(), "sin clave no hay juez")
        with mock.patch.dict(os.environ, {"AGENTE_JUEZ_MODELO": "claude-sonnet-5-5", "ANTHROPIC_API_KEY": "k"}):
            modelo = juez.desde_entorno()
        self.assertIsInstance(modelo, modelos.Anthropic)
        self.assertEqual((modelo.modelo, modelo.timeout), ("claude-sonnet-5-5", juez.LIMITE_SEGUNDOS))


class SombraConJuezTest(unittest.TestCase):
    def procesar(self, filas, modelo_juez, pasos):
        store = StoreFalso(*filas)
        agente = ModeloFalso(*pasos)
        with SinRed():
            hechos = sombra.procesar(store, Inventario(), (agente, None), juez=modelo_juez)
        return store, hechos

    def test_la_calificacion_queda_al_lado_de_la_propuesta(self):
        store, hechos = self.procesar([fila_juzgable("m1")], JuezFalso(), [[responder(AGENTE, "estacionamiento")]])
        self.assertEqual(hechos, [("m1", "agente")])
        resultado = store.guardados[0]["resultado"]
        self.assertEqual(resultado["texto"], AGENTE, "el juez no cambia la propuesta")
        self.assertIn(resultado["juez"]["veredicto"], juez.VEREDICTOS)
        json.dumps(store.guardados[0])

    def test_con_juez_toma_menos_turnos_por_vuelta(self):
        filas = [fila_juzgable(f"m{i}") for i in range(4)]
        pasos = [[responder(AGENTE, "estacionamiento")]] * 4
        store, hechos = self.procesar(filas, JuezFalso(), pasos)
        self.assertEqual(len(hechos), sombra.LIMITE_CON_JUEZ)
        self.assertEqual(len(store.filas), 4 - sombra.LIMITE_CON_JUEZ, "quedan en cola para la vuelta siguiente")
        store, hechos = self.procesar([fila_juzgable(f"m{i}") for i in range(4)], None, pasos)
        self.assertEqual(len(hechos), 4)
        self.assertTrue(all("juez" not in g["resultado"] for g in store.guardados), "sin juez no hay calificación")

    def test_si_el_juez_falla_la_propuesta_se_guarda(self):
        class Roto(JuezFalso):
            def responder(self, *a, **k):
                raise RuntimeError("inesperado")
        store, hechos = self.procesar([fila_juzgable()], Roto(), [[responder(AGENTE, "estacionamiento")]])
        self.assertEqual(hechos, [("m1", "agente")])
        guardado = store.guardados[0]
        self.assertIsNone(guardado["error"])
        self.assertEqual(guardado["resultado"]["juez"], {"error": "RuntimeError"})
        self.assertIsNotNone(guardado["memoria"])

    def test_si_el_agente_cae_a_la_v1_no_se_juzga(self):
        modelo_juez = JuezFalso()
        store, hechos = self.procesar([fila_juzgable()], modelo_juez,
                                      [modelos.ErrorDelModelo("anthropic: HTTP 529", 529, True)])
        self.assertEqual(hechos, [("m1", "v1")])
        self.assertNotIn("juez", store.guardados[0]["resultado"])
        self.assertEqual(modelo_juez.recibido, [])


class TareaTest(unittest.TestCase):
    def llamar(self, juez_modelo):
        entorno = {"CRON_TOKEN": CLAVE_CRON, "AGENTE_IA": "sombra", "ANTHROPIC_API_KEY": "k",
                   "AGENTE_JUEZ_MODELO": juez_modelo}
        with mock.patch.dict(os.environ, entorno), \
                mock.patch.object(app, "get_conversation_memory_store", return_value=mock.Mock()), \
                mock.patch.object(app, "get_inventory_store", return_value=Inventario()), \
                mock.patch.object(sombra, "iniciar", return_value=True) as inicio:
            respuesta = app.app.test_client().post("/tareas/agente-sombra", headers={"X-Cron-Token": CLAVE_CRON})
        self.assertEqual(respuesta.status_code, 202)
        return inicio.call_args.kwargs["juez"]

    def test_la_tarea_pasa_el_juez_solo_si_esta_configurado(self):
        self.assertIsNone(self.llamar(""))
        modelo = self.llamar("claude-sonnet-5-5")
        self.assertEqual(modelo.modelo, "claude-sonnet-5-5")

    def test_el_sql(self):
        texto = SQL.read_text(encoding="utf-8")
        self.assertRegex(texto, r"returning s\.message_id, s\.phone, s\.recibido_at, s\.entrada, s\.v1")
        self.assertIn("'v1', t.v1,", texto)
        vista = "agente_sombra_calibracion"
        self.assertIn(f"create view public.{vista} with (security_invoker = true)", texto)
        self.assertIn(f"revoke all on public.{vista} from anon, authenticated", texto)
        for columna in ("juez_coincide_con_revision_pct", "costo_juez_usd", "juez_motivo"):
            self.assertIn(columna, texto)
        self.assertIsNone(re.search(r"\bgrant\b[^;]*\b(anon|authenticated)\b", texto))


if __name__ == "__main__":
    unittest.main()
