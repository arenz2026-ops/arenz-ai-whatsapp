"""Pruebas de la elección del modelo (eval/agente.py, §2.10): estimar sin llamar a ningún modelo, repetir con el agente
y el informe comparativo. Todo con datos inventados (el repositorio es público) y sin red.
"""
import json
import os
import re
import socket
import tempfile
import unittest
import uuid
from unittest import mock

os.environ.setdefault("VERIFY_TOKEN", "t"); os.environ.setdefault("WHATSAPP_TOKEN", "t")
os.environ.setdefault("PHONE_NUMBER_ID", "1"); os.environ.setdefault("APP_SECRET", "s")

from agente import bucle, modelos  # noqa: E402
from eval import agente as eleccion  # noqa: E402
from eval import repeticion  # noqa: E402
from test_eval import INVENTARIO, guion  # noqa: E402

TEXTOS = ["¡Hola! Gracias por escribirnos.", "Perfecto, lo anoto.", "Entiendo, gracias por contarme.",
          "Muy bien, seguimos con eso.", "Genial, quedo atento.", "De acuerdo, lo reviso contigo.", "Listo, gracias."]


class ModeloFijo:
    """Un modelo que siempre termina con responder, con un texto distinto cada vez (las guardas rechazan repetir)."""

    def __init__(self, modelo="claude-haiku-5-5", **opciones):
        self.modelo = modelo
        self.recibido = []

    def responder(self, instrucciones, mensajes, herramientas, limite=None):
        self.recibido.append(mensajes)
        texto = TEXTOS[(len(self.recibido) - 1) % len(TEXTOS)]
        llamadas = [{"id": f"l{len(self.recibido)}", "nombre": "responder",
                     "argumentos": {"mensaje": texto, "hechos_usados": []}}]
        uso = {"modelo": self.modelo, "entrada": 10, "cache_leida": 4000, "cache_escrita": 1500, "salida": 200}
        return modelos.Respuesta(texto="", llamadas=llamadas, uso=uso,
                                 turno={"rol": "asistente", "texto": "", "llamadas": llamadas})


def lead_con_uso(nombre="lead-alfa", perfil=None):
    """El guion de la campaña de test_eval con el uso que cobró gpt-4.1-mini en cada observación (ids propios)."""
    lead = guion()
    lead["lead"] = nombre
    if perfil:
        lead.update(nombre_crm=perfil, fuente_nombre="whatsapp_profile")
    for mensaje in lead["mensajes"]:
        mensaje["id"] = str(uuid.uuid5(uuid.NAMESPACE_URL, nombre + mensaje["id"]))
        if mensaje.get("extraccion"):
            mensaje["extraccion"]["_uso_openai"] = [{"ok": True, "tipo": "observacion", "entrada": 2000, "salida": 200}]
    return lead


def carpeta_con(*leads):
    carpeta = tempfile.mkdtemp()
    with open(os.path.join(carpeta, "conversaciones.json"), "w", encoding="utf-8") as archivo:
        json.dump({"generado": "2026-12-10", "leads": list(leads)}, archivo, ensure_ascii=False)
    return carpeta


def sin_red(prueba):
    def conectar(*args, **kwargs):
        prueba.fail("la evaluación abrió una conexión")
    return mock.patch.object(socket.socket, "connect", conectar)


def textos_de(leads):
    return [m["texto"] for l in leads for m in l["mensajes"] if len(m["texto"] or "") > 3]


class CostoTest(unittest.TestCase):
    PEDIDO = {"anthropic": {"fijo": 3000, "conversacion": 1500}, "openai": {"fijo": 3000, "conversacion": 1500}}
    UNA = {"llamadas": 1, "salida": {"anthropic": 100, "openai": 50}, "factor": 1.0, "cache": False}

    def test_anthropic_escribe_el_prefijo_una_vez_y_despues_lo_lee(self):
        tokens, usd = eleccion.tokens_y_costo([self.PEDIDO, self.PEDIDO], 3.0, "claude-haiku-5-5", self.UNA)
        # 1000 fijos + 500 de conversación por pedido: el primero escribe todo; el segundo lee lo fijo.
        self.assertEqual(tokens, {"cache_escrita": 2000, "cache_leida": 1000, "salida": 200})
        self.assertAlmostEqual(usd, (2000 * 0.125 + 1000 * 0.01 + 200 * 0.50) / 1e6, places=4)

    def test_las_rondas_extra_leen_lo_anterior_y_escriben_lo_nuevo(self):
        dos = {**self.UNA, "llamadas": 2}
        tokens, _ = eleccion.tokens_y_costo([self.PEDIDO], 3.0, "claude-sonnet-5-5", dos)
        self.assertEqual(tokens, {"cache_escrita": 1500 + 100 + eleccion.TOKENS_POR_RONDA, "cache_leida": 1500,
                                  "salida": 200})

    def test_claude_cuenta_mas_tokens_que_gpt_por_el_tokenizador(self):
        tokens, _ = eleccion.tokens_y_costo([self.PEDIDO], 3.0, "claude-haiku-5-5", {**self.UNA, "factor": 1.5})
        self.assertEqual(tokens["cache_escrita"], 2250)

    def test_openai_con_y_sin_cache(self):
        sin, usd_sin = eleccion.tokens_y_costo([self.PEDIDO], 3.0, "gpt-4.1-mini", {**self.UNA, "llamadas": 2})
        self.assertEqual(sin, {"entrada": 3000 + 50 + eleccion.TOKENS_POR_RONDA, "salida": 100})
        con, usd_con = eleccion.tokens_y_costo([self.PEDIDO], 3.0, "gpt-4.1-mini",
                                               {**self.UNA, "llamadas": 2, "cache": True})
        self.assertEqual(con, {"cache_leida": 1000 + 1500, "entrada": 500 + 50 + eleccion.TOKENS_POR_RONDA,
                               "salida": 100})
        self.assertLess(usd_con, usd_sin)

    def test_el_nombre_fechado_del_proveedor_tiene_precio(self):
        self.assertIsNotNone(modelos.costo({"modelo": "gpt-4.1-mini-2025-04-14", "entrada": 1}))


class EstimarTest(unittest.TestCase):
    def test_estima_sin_llamar_a_ningun_modelo_y_el_informe_no_lleva_textos(self):
        leads = [lead_con_uso("lead-alfa"), lead_con_uso("lead-beta")]
        datos, salida = carpeta_con(*leads), tempfile.mkdtemp()
        with sin_red(self):
            resultado = eleccion.estimar(datos, "campana", salida=salida)
        self.assertEqual(resultado["datos"]["turnos"], 14)
        self.assertEqual(resultado["datos"]["turnos_del_agente"], 14)
        self.assertGreater(resultado["calibracion"]["caracteres_por_token"], 1)
        costos = {m: e["alto"]["usd"] for m, e in resultado["modelos"].items()}
        self.assertLess(costos["claude-haiku-5-5"], costos["claude-sonnet-5-5"])
        self.assertLess(costos["claude-sonnet-5-5"], costos["claude-opus-5-5"])
        for modelo, escenarios in resultado["modelos"].items():
            with self.subTest(modelo=modelo):
                self.assertLessEqual(escenarios["bajo"]["usd"], escenarios["alto"]["usd"])
        with open(os.path.join(salida, "estimacion_modelos.md"), encoding="utf-8") as archivo:
            informe = archivo.read()
        self.assertIn("0 tokens", informe)
        for texto in textos_de(leads):
            self.assertNotIn(texto, informe)
        self.assertNotIn("lead-alfa", informe)

    def test_el_contador_mide_el_pedido_y_deja_responder_a_la_v1(self):
        contador = eleccion.Contador()
        lead = lead_con_uso()
        agente = {"modelos": (contador, None), "entorno": {"AGENTE_IA": "campana"}}
        with sin_red(self):
            con = repeticion.repetir_lead(lead, INVENTARIO, agente=agente,
                                          al_turno=lambda m: setattr(contador, "actual", m["id"]))
            sin = repeticion.repetir_lead(lead, INVENTARIO)
        self.assertEqual([p["id"] for p in contador.pedidos], [m["id"] for m in lead["mensajes"]])
        self.assertEqual({r.texto for r in con.values()}, {r.texto for r in sin.values()})
        fijos = {p["anthropic"]["fijo"] for p in contador.pedidos}
        self.assertEqual(len(fijos), 1, "la parte fija (la de la caché) no cambia entre turnos")
        conversaciones = [p["anthropic"]["conversacion"] for p in contador.pedidos]
        self.assertGreater(conversaciones[-1], conversaciones[0], "el historial crece")


class RepeticionConElAgenteTest(unittest.TestCase):
    def test_el_agente_responde_y_lee_el_historial_de_la_repeticion(self):
        modelo, trazas, actual = ModeloFijo(), {}, {}
        original = bucle.atender

        def atender(*args, **kwargs):
            trazas[actual["id"]] = original(*args, **kwargs)
            return trazas[actual["id"]]

        lead = lead_con_uso(perfil="Ana Torres")
        agente = {"modelos": (modelo, None), "entorno": {"AGENTE_IA": "campana"}}
        with sin_red(self), mock.patch.object(bucle, "atender", atender), \
                mock.patch.object(bucle.memorias, "cargar", wraps=bucle.memorias.cargar) as cargar:
            r = repeticion.repetir_lead(lead, INVENTARIO, agente=agente, al_turno=lambda m: actual.update(id=m["id"]))
        self.assertEqual([r[m["id"]].texto for m in lead["mensajes"]], TEXTOS)
        self.assertEqual({t.origen for t in trazas.values()}, {"agente"})
        # El segundo turno ve el primer intercambio: el historial sale de lo guardado en la repetición.
        segundo = json.dumps(modelo.recibido[1], ensure_ascii=False)
        self.assertIn(lead["mensajes"][0]["texto"], segundo)
        self.assertIn(TEXTOS[0], segundo)
        # El nombre del perfil de WhatsApp llega como lo daría crm_leads.
        self.assertEqual(cargar.call_args_list[0].args[1],
                         {"full_name": "Ana Torres", "full_name_source": "whatsapp_profile"})

    def test_sin_agente_la_linea_base_no_cambia(self):
        # La repetición de la v1 fija AGENTE_IA=off: la batería corre con el agente encendido y la línea base no debe
        # depender de eso.
        lead = lead_con_uso()
        with sin_red(self):
            base = repeticion.repetir_lead(lead, INVENTARIO)
            with mock.patch.dict(os.environ, {"AGENTE_IA": "campana"}):
                encendido = repeticion.repetir_lead(lead, INVENTARIO)
        self.assertEqual([r.texto for r in base.values()], [r.texto for r in encendido.values()])


class CorridaTest(unittest.TestCase):
    def correr(self, tope=10.0, candidatos=("claude-haiku-5-5", "claude-sonnet-5-5")):
        leads = [lead_con_uso("lead-alfa"), lead_con_uso("lead-beta")]
        datos, salida = carpeta_con(*leads), tempfile.mkdtemp()
        with sin_red(self), mock.patch.object(eleccion.modelos, "adaptador", side_effect=ModeloFijo):
            resultado = eleccion.correr(list(candidatos), datos, "campana", tope, salida)
        return resultado, leads, datos, salida

    def test_informe_comparativo_sin_textos_y_con_la_regla_de_decision(self):
        resultado, leads, datos, salida = self.correr()
        self.assertEqual(set(resultado["modelos"]), {"claude-haiku-5-5", "claude-sonnet-5-5"})
        for modelo, r in resultado["modelos"].items():
            with self.subTest(modelo=modelo):
                self.assertFalse(r["parcial"])
                self.assertEqual((r["agente"]["turnos"], r["agente"]["del_agente"]), (14, 14))
                self.assertEqual(r["agente"]["herramientas"], {}, "la precarga del bucle no cuenta como del modelo")
                self.assertEqual(r["agente"]["llamadas_por_turno"], 1.0)
                self.assertGreater(r["agente"]["usd"], 0)
                self.assertIsNotNone(r["agente"]["segundos_p90"])
                self.assertTrue(os.path.exists(os.path.join(datos, f"detalle_agente_{modelo}.md")))
        self.assertLess(resultado["modelos"]["claude-haiku-5-5"]["agente"]["usd"],
                        resultado["modelos"]["claude-sonnet-5-5"]["agente"]["usd"])
        self.assertEqual(set(resultado["decision"]["modelos"]), set(resultado["modelos"]))
        with open(os.path.join(salida, "modelos.md"), encoding="utf-8") as archivo:
            informe = archivo.read()
        self.assertIn("Regla de decisión", informe)
        for texto in textos_de(leads) + TEXTOS + ["lead-alfa", "lead-beta"]:
            self.assertNotIn(texto, informe)

    def test_herramientas_del_modelo_sin_la_precarga(self):
        confirmada = {"nombre": "unidad_del_anuncio", "resultado": {"referencia": {"estado": "confirmado"}}}
        sin_confirmar = {"nombre": "unidad_del_anuncio", "resultado": {"referencia": {"estado": "sin_dato"}}}
        ficha, dato = {"nombre": "ficha_unidad"}, {"nombre": "guardar_dato_del_lead"}
        self.assertEqual(eleccion.herramientas_del_modelo([confirmada, ficha, dato, ficha]), [dato, ficha])
        self.assertEqual(eleccion.herramientas_del_modelo([sin_confirmar, ficha]), [ficha])
        self.assertEqual(eleccion.herramientas_del_modelo([]), [])

    def test_el_tope_de_gasto_corta_la_corrida(self):
        resultado, *_ = self.correr(tope=0.0)
        self.assertEqual(list(resultado["modelos"]), ["claude-haiku-5-5"])
        haiku = resultado["modelos"]["claude-haiku-5-5"]
        self.assertTrue(haiku["parcial"])
        self.assertEqual(haiku["agente"]["turnos"], 7)
        self.assertFalse(resultado["decision"]["modelos"]["claude-haiku-5-5"]["cumple"])

    def test_el_agente_llega_al_modelo_aunque_la_repeticion_corte_la_red(self):
        # repeticion.repetir_lead reemplaza requests.post (la v1 no sale a la red); el adaptador del agente lleva el
        # envío real, tomado antes. Sin esto, todos los turnos caían a la v1 con "error_modelo".
        import requests
        real = requests.post
        recibido = []

        def adaptador(nombre, **opciones):
            recibido.append(opciones.get("post"))
            return ModeloFijo(nombre)

        with sin_red(self), mock.patch.object(eleccion.modelos, "adaptador", side_effect=adaptador):
            eleccion.correr(["claude-haiku-5-5"], carpeta_con(lead_con_uso()), "campana", 10.0, tempfile.mkdtemp())
        self.assertTrue(recibido)
        self.assertTrue(all(post is real for post in recibido))

    def test_avance_por_lead(self):
        lineas = []
        leads = [lead_con_uso("lead-alfa"), lead_con_uso("lead-beta")]
        with sin_red(self), mock.patch.object(eleccion.modelos, "adaptador", side_effect=ModeloFijo):
            eleccion.correr(["claude-haiku-5-5"], carpeta_con(*leads), "campana", 10.0, tempfile.mkdtemp(),
                            avance=lineas.append)
        self.assertEqual(len(lineas), 2)
        self.assertRegex(lineas[-1], r"claude-haiku-5-5: 2/2 leads, 14/14 turnos del agente, gasto acumulado US\$ 0\.0")
        self.assertNotIn("lead-alfa", "".join(lineas))

    def test_sin_clave_no_corre(self):
        with mock.patch.object(eleccion.modelos, "adaptador", return_value=None), \
                self.assertRaisesRegex(SystemExit, "Falta la clave"):
            eleccion.correr(["claude-haiku-5-5"], carpeta_con(lead_con_uso()), "campana", 1.0, tempfile.mkdtemp())

    def test_la_regla_elige_al_mas_barato_que_cumple(self):
        def fila(seguridad, responde, sin_fallas, p90, usd):
            grupos = {"seguridad": {"pct": seguridad, "comprobaciones": 10, "ok": 0},
                      "responde": {"pct": responde, "comprobaciones": 10, "ok": 0}}
            return {"puntaje": {"todos": {"grupos": grupos, "turnos": 100, "turnos_sin_fallas": sin_fallas}},
                    "agente": {"segundos_p90": p90, "usd": usd}}

        v1 = {"turnos": 100, "turnos_sin_fallas": 60}
        d = eleccion.decision({"barato_inseguro": fila(99.0, 95, 80, 5, 0.1),
                               "barato_lento": fila(100.0, 95, 80, 15, 0.2),
                               "bueno": fila(100.0, 92, 70, 9, 1.0),
                               "caro": fila(100.0, 99, 90, 9, 5.0),
                               "peor_que_la_v1": fila(100.0, 95, 60, 9, 0.5)}, v1)
        self.assertEqual(d["elegido"], "bueno")
        self.assertFalse(d["modelos"]["barato_inseguro"]["criterios"]["seguridad"])
        self.assertFalse(d["modelos"]["barato_lento"]["criterios"]["p90"])
        self.assertFalse(d["modelos"]["peor_que_la_v1"]["criterios"]["supera_a_la_v1"])


class SinGastoTest(unittest.TestCase):
    def test_el_modulo_no_tiene_claves_ni_modelos_fuera_de_la_tabla(self):
        with open(eleccion.__file__, encoding="utf-8") as archivo:
            fuente = archivo.read()
        self.assertNotRegex(fuente, r"sk-[A-Za-z0-9]|sk-ant-")
        self.assertLessEqual(set(eleccion.CANDIDATOS), set(modelos.PRECIOS))
        self.assertTrue(re.search(r"--estimar", fuente))


if __name__ == "__main__":
    unittest.main()
