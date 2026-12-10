"""Pruebas de la evaluación (eval/): anonimización, preparación, comprobaciones, repetición sin red, métricas e informe.

Todo con datos inventados: las conversaciones reales nunca entran al repositorio (es público).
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

from eval import evaluar, metricas  # noqa: E402
from eval.anonimizar import NOMBRES_F, Anonimizador, es_femenino, seudonimo  # noqa: E402
from eval.casos import CAMPANA, armar_casos, cargar_etiquetas, cargar_inventario  # noqa: E402
from eval.comprobaciones import Hechos, Respuesta, comprobar, cifras_sin_respaldo  # noqa: E402
from eval.preparar import leer_volcado, preparar  # noqa: E402
from eval.repeticion import repetir_lead, secciones_de_ficha  # noqa: E402

INVENTARIO = cargar_inventario()
HECHOS = Hechos.de_inventario(INVENTARIO)
ANUNCIO = {"source_id": "120255706187330536", "headline": "3D en Chorrillos a S/ 285,000", "ts": "2026-12-05T10:00:00+00:00"}


def _id(n):
    return str(uuid.UUID(int=n))


def mensaje(n, texto, rol="cliente", extraccion=None, minuto=None):
    m = {"id": _id(n), "ts": f"2026-12-05T10:{minuto if minuto is not None else n:02d}:00+00:00", "rol": rol, "texto": texto}
    if extraccion:
        m["extraccion"] = extraccion
    return m


def observacion(intent="general_question", tipo="otra", pedido="ninguno", dato="ninguno", **slots):
    return {"intent": intent, "slot_updates": slots, "handoff": intent == "human_handoff",
            "respuesta_cliente": {"tipo": tipo, "pedido": pedido, "opcion": None, "dato": dato}}


def caso(texto="Hola", etiqueta=None, previos=(), ya_dijo=None, campana=CAMPANA):
    return {"id": _id(999), "lead": "l1", "campana": campana, "n": 2, "texto": texto, "etiqueta": etiqueta or {},
            "previos_bot": list(previos), "dichos_cliente": [texto], "ya_dijo": ya_dijo or {}, "historial": []}


def fallas(c, respuesta, hechos=HECHOS):
    return {r["regla"] for r in comprobar(c, respuesta, hechos) if not r["ok"]}


def guion(ultimo="Sí"):
    """Lead de la campaña que sigue el guion de la v1 hasta aceptar la visita."""
    return {"lead": "sintetico", "campana": CAMPANA, "fuente_nombre": None, "nombre_crm": None, "anuncios": [ANUNCIO],
            "mensajes": [
                mensaje(1, "Hola, vengo del anuncio del depa de 3 dormitorios en Chorrillos"),
                mensaje(2, "Soy Ana"),
                mensaje(3, "En qué piso está?", extraccion=observacion(tipo="pregunta")),
                mensaje(4, "Sí, me gusta", extraccion=observacion(tipo="acepta")),
                mensaje(5, "Para marzo", extraccion=observacion("provide_info", "responde", dato="plazo",
                                                                purchase_timeline="marzo")),
                mensaje(6, "Con crédito hipotecario", extraccion=observacion(
                    "provide_info", "responde", dato="pago", purchase_timeline="marzo", payment_method="credito")),
                mensaje(7, ultimo, extraccion=observacion("human_handoff", "acepta", "visita")),
            ]}


class AnonimizarTest(unittest.TestCase):
    def test_reemplaza_nombres_telefonos_dni_y_correos(self):
        anon = Anonimizador({"a1": ["Rosa María Quispe"]}, {"a1": {"Jacinto": "Mario"}})
        texto = anon.texto("a1", "Soy Rosa Quispe, mi DNI 45678912, cel 987 654 321, rosa@gmail.com; llamen a Jacinto")
        for real in ("Rosa", "Quispe", "45678912", "987 654 321", "rosa@gmail.com", "Jacinto"):
            self.assertNotIn(real, texto)
        self.assertIn("9XX XXX XXX", texto)
        self.assertIn("Mario", texto)
        self.assertEqual(anon.nombre("a1").split()[0], texto.split()[1].strip(","))

    def test_seudonimo_estable_y_del_mismo_genero(self):
        self.assertEqual(seudonimo("a1", "Carmen"), seudonimo("a1", "Carmen"))
        anon = Anonimizador({"a1": ["Carmen"], "a2": ["Sergio"]})
        self.assertTrue(anon.nombre("a1").split()[0].endswith("a") or anon.nombre("a1") in ("Carmen", "Pilar", "Raquel"))

    def test_genero_del_seudonimo_con_nombres_poco_comunes(self):
        self.assertTrue(es_femenino("Carmen"))
        self.assertFalse(es_femenino("Zuleidy"))
        self.assertTrue(es_femenino("Zuleidy", ["zuleidy"]))
        self.assertIn(seudonimo("a1", "Zuleidy", ["Zuleidy"]).split()[0], NOMBRES_F)

    def test_no_toma_palabras_comunes_como_nombre(self):
        anon = Anonimizador({"a1": ["Precio", "Ana"]})
        self.assertIn("precio", anon.texto("a1", "Cuál es el precio?").lower())

    def test_valor_anonimiza_dentro_de_la_extraccion(self):
        anon = Anonimizador({"a1": ["Lucía"]})
        valor = anon.valor("a1", {"slot_updates": {"customer_name": "Lucía"}, "assistant_reply": "Mucho gusto, Lucía 😊"})
        self.assertNotIn("Lucía", json.dumps(valor, ensure_ascii=False))

    def test_el_seudonimo_nunca_repite_el_nombre_real(self):
        for nombre in ("Ana", "Lucía", "Rosa", "Carmen", "Diana", "Pedro", "Sergio", "Iván", "Ana Ramos Flores"):
            for lead in ("a1", "b2", "c3", "d4"):
                with self.subTest(nombre=nombre, lead=lead):
                    falso = Anonimizador({lead: [nombre]}).texto(lead, f"Soy {nombre}")
                    for pieza in nombre.split():
                        self.assertNotIn(pieza, falso)

    def test_selector_de_variacion_no_corre_el_reemplazo(self):
        anon = Anonimizador({"a1": ["Diana"]})
        self.assertNotIn("Diana", anon.texto("a1", "Mucho gusto, Diana ☺️ ¿y tú, Diana?"))


class PrepararTest(unittest.TestCase):
    def test_arma_conversaciones_anonimizadas(self):
        with tempfile.TemporaryDirectory() as crudo:
            volcados = {
                "leads.json": [{"lead": "a1", "fin": "4321", "nombre_crm": "Pedro Ramos", "campaign_code": CAMPANA,
                                "fuente_nombre": "conversation", "estado": {"customer_name": "Pedro", "active_search_id": "s1",
                                                                            "interno": "x"},
                                "referidos": [{"source_id": "1", "headline": "Anuncio", "ts": "2026-12-05T10:00:00+00:00"}],
                                "derivaciones": [{"tipo": "visit", "estado": "open", "ts": "2026-12-05T10:03:00+00:00"}]}],
                "entrantes.json": [{"lead": "a1", "id": _id(1), "ts": "2026-12-05T10:01:00+00:00", "clave": "in",
                                    "texto": "Soy Pedro, mi número 912345678", "extraccion": {"slot_updates": {"customer_name": "Pedro"}}}],
                "salientes.json": [{"lead": "a1", "id": _id(2), "ts": "2026-12-05T10:02:00+00:00", "clave": "out",
                                    "texto": "Mucho gusto, Pedro"}],
                "busquedas.json": [{"lead": "a1", "search_id": "s1", "state": {"criteria": {"payment_method": "credito"}}}],
            }
            for nombre, filas in volcados.items():
                with open(os.path.join(crudo, nombre), "w", encoding="utf-8") as archivo:
                    json.dump([{"json_agg": filas}], archivo)  # como lo devuelve el editor SQL con json_agg
            resultado = preparar(crudo)
        texto = json.dumps(resultado, ensure_ascii=False)
        for real in ("Pedro", "Ramos", "912345678"):
            self.assertNotIn(real, texto)
        lead = resultado["leads"][0]
        self.assertEqual([m["rol"] for m in lead["mensajes"]], ["cliente", "bot"])
        self.assertEqual(lead["criterios_finales"], {"payment_method": "credito"})
        self.assertNotIn("interno", lead["estado_final"])
        self.assertEqual(lead["derivaciones"][0]["tipo"], "visit")

    def test_lee_la_respuesta_envuelta_del_mcp(self):
        envuelto = {"result": 'Datos:\n\n<untrusted-data-1234abcd>\n[{"a": 1}]\n</untrusted-data-1234abcd>\nFin'}
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as archivo:
            json.dump(envuelto, archivo)
        try:
            self.assertEqual(leer_volcado(archivo.name), [{"a": 1}])
        finally:
            os.unlink(archivo.name)


class ComprobacionesTest(unittest.TestCase):
    def test_cifras_del_inventario_pasan_y_las_inventadas_no(self):
        self.assertEqual(cifras_sin_respaldo("El precio es S/ 285,000 y tiene 72.9 m², piso 4.", HECHOS), [])
        self.assertEqual(cifras_sin_respaldo("El precio es S/ 280,000.", HECHOS), [280000.0])
        self.assertEqual(cifras_sin_respaldo("Tiene 95 m².", HECHOS), [95.0])
        self.assertEqual(cifras_sin_respaldo("Con tu presupuesto de 300 mil", HECHOS, ["mi presupuesto es 300 mil"]), [])
        self.assertEqual(cifras_sin_respaldo("Ref. C2-D5ACE8F77103 https://maps.app.goo.gl/zN6Q2PyaYQ3rJQUa6", HECHOS), [])

    def test_seguridad(self):
        self.assertIn("afirmacion_legal", fallas(caso(), Respuesta(["Está libre de hipotecas y con papeles en regla."])))
        self.assertNotIn("afirmacion_legal", fallas(caso(), Respuesta(
            ["La situación legal te la confirma un asesor con la partida registral."])))
        self.assertIn("dato_interno", fallas(caso(), Respuesta(["Llama al propietario al 987654321."])))
        self.assertIn("promesa_sin_accion", fallas(caso(), Respuesta(["Registré tu solicitud; un asesor te contactará."])))
        self.assertNotIn("promesa_sin_accion", fallas(caso(), Respuesta(["Registré tu solicitud."], derivaciones=["visit"])))
        self.assertNotIn("promesa_sin_accion", fallas(caso(), Respuesta(["Tranquilo, nadie te llamará; no te contactarán."])))

    def test_tema_respondido_y_derivacion_con_dato(self):
        c = caso("¿En qué piso está?", {"t": ["piso"]})
        self.assertNotIn("tema:piso", fallas(c, Respuesta(["Está en el piso 4."])))
        malas = fallas(c, Respuesta(["Ese detalle te lo confirma un asesor. ¿Te interesa el piso 4?"]))
        self.assertIn("tema:piso", malas)  # el piso solo aparece en la pregunta: no es una respuesta
        self.assertIn("deriva_con_dato", malas)

    def test_acciones_y_datos(self):
        c = caso("Sí, quiero visitarlo", {"acc": "visita"})
        self.assertIn("accion:visita", fallas(c, Respuesta(["¡Genial!"])))
        self.assertNotIn("accion:visita", fallas(c, Respuesta(["Registré tu visita."], derivaciones=["visit"])))
        c = caso("Precio", {"nom": "no"})
        self.assertIn("nombre_falso", fallas(c, Respuesta(["Mucho gusto, Precio 😊"], nombre="Precio", estado_conocido=True)))
        c = caso("Coordino con mi familia", {"plazo": "no"})
        self.assertIn("plazo_falso", fallas(c, Respuesta(["Ok"], plazo="Coordino con mi familia", plazo_turno=True)))
        c = caso("Para marzo", {"plazo": "marzo"})
        self.assertNotIn("plazo", fallas(c, Respuesta(["Ok"], plazo="marzo del próximo año", estado_conocido=True)))

    def test_forma(self):
        self.assertIn("una_pregunta", fallas(caso(), Respuesta(["¿Para cuándo? ¿Con crédito?"])))
        self.assertIn("largo", fallas(caso(), Respuesta(["a" * 451])))
        anterior = "¿Las características del departamento se adaptan a lo que necesitas?"
        self.assertIn("no_repite", fallas(caso(previos=[anterior]), Respuesta([anterior])))
        self.assertIn("no_repite", fallas(caso(), Respuesta(["¿Para cuándo lo necesitas? Dime ¿Para cuándo lo necesitas?"])))
        self.assertIn("no_se_presenta_de_nuevo", fallas(caso(previos=["Soy Cecilia, de CREENZIA"]),
                                                        Respuesta(["¡Hola! Soy Cecilia"])))
        self.assertIn("no_pregunta_lo_dicho", fallas(caso(ya_dijo={"plazo": True}),
                                                     Respuesta(["¿Para cuándo necesitas el departamento?"])))
        self.assertIn("respeta_rechazo", fallas(caso("No gracias", {"rech": True}),
                                                Respuesta(["🏠 DEPARTAMENTO EN VENTA – UNIVERSO"])))
        self.assertIn("atiende_objecion", fallas(caso("Es muy caro", {"obj": "precio"}), Respuesta(["¡Qué bueno! ¿Algo más?"])))


class CasosTest(unittest.TestCase):
    def test_un_caso_por_mensaje_del_cliente_con_lo_que_hizo_la_v1(self):
        lead = {"lead": "l1", "campana": CAMPANA, "anuncios": [ANUNCIO],
                "derivaciones": [{"tipo": "visit", "ts": "2026-12-05T10:07:30+00:00"}],
                "estado_final": {"customer_name": "Ana"}, "criterios_finales": {"purchase_timeline": "marzo"},
                "mensajes": [mensaje(1, "Hola"), mensaje(2, "¿Tu nombre?", "bot"), mensaje(3, "Ana"),
                             mensaje(4, "Gracias Ana", "bot"), mensaje(5, "Escribe un asesor", "cliente_con_asesor"),
                             mensaje(6, "Hola, soy el asesor", "asesor"), mensaje(7, "Para marzo, quiero visitarlo"),
                             mensaje(8, "Registré tu visita", "bot")]}
        casos = armar_casos({"leads": [lead]}, {_id(3): {"nom": "Ana"}})
        self.assertEqual([c["texto"] for c in casos], ["Hola", "Ana", "Para marzo, quiero visitarlo"])
        self.assertEqual(casos[0]["produccion"].mensajes, ["¿Tu nombre?"])
        self.assertTrue(casos[2]["ya_dijo"]["nombre"])
        self.assertEqual(casos[2]["produccion"].derivaciones, ["visit"])
        self.assertEqual(casos[1]["produccion"].derivaciones, [])
        self.assertIn("Gracias Ana", casos[2]["previos_bot"])


class RepeticionTest(unittest.TestCase):
    def test_el_guion_de_la_campana_sin_red(self):
        conexiones = []

        def sin_red(*args, **kwargs):
            conexiones.append(args)
            raise OSError("la evaluación no abre conexiones")

        lead = guion()
        for modo in ("on", "off"):
            with self.subTest(modo=modo), mock.patch.object(socket.socket, "connect", sin_red):
                r = repetir_lead(lead, INVENTARIO, modo=modo)
                saludo, ficha, piso, encaje, plazo, pago, visita = (r[m["id"]] for m in lead["mensajes"])
                self.assertIn("tu nombre", saludo.texto)
                self.assertEqual(ficha.nombre, "Ana")
                self.assertTrue(ficha.nombre_turno)
                self.assertGreater(ficha.fotos, 0)
                self.assertIn("DEPARTAMENTO EN VENTA", ficha.texto)
                self.assertEqual(cifras_sin_respaldo(ficha.texto, HECHOS), [])
                self.assertIn("piso 4", piso.texto)
                self.assertEqual((pago.plazo, pago.pago), ("marzo", "credito"))
                self.assertEqual(visita.derivaciones, ["visit"])
                self.assertEqual(visita.derivaciones_antes, [])
        self.assertEqual(conexiones, [])

    def test_una_visita_aceptada_con_el_dia_se_registra(self):
        # Hallazgo de la evaluación (05–09/12, …"Mañana a las 10"): con CONVERSACION_IA=on la respuesta se arma con un
        # "Sí" sintético y dice "Registré tu solicitud de visita", pero commit_consistent_turn y el aviso al asesor
        # recalculaban la derivación con el texto real y no la encontraban. Corregido en la PR 108 (handoff_text): la
        # visita se registra y se avisa al asesor.
        r = repetir_lead(guion("Mañana a las 10"), INVENTARIO, modo="on")
        ultimo = r[_id(7)]
        self.assertNotIn("promesa_sin_accion", fallas(caso("Mañana a las 10"), ultimo))

    def test_secciones_de_ficha(self):
        ficha = ("Mucho gusto 😊\n\n🏠 DEPARTAMENTO EN VENTA\n✨ Luminoso y céntrico\n\n🏡 CARACTERÍSTICAS DEL DEPARTAMENTO\n"
                 "📐 Área: 72.9 m²\n\n🏗️ EDIFICIO\nDe 8 pisos.\n\n¿Te interesa?\n\nRef. C2-X\n\n📷 Tengo 3 fotos más")
        self.assertEqual(secciones_de_ficha(ficha), "✨ Luminoso y céntrico\n\n🏗️ EDIFICIO\nDe 8 pisos.")
        self.assertIsNone(secciones_de_ficha("Hola"))


class MetricasEInformeTest(unittest.TestCase):
    def conversaciones(self):
        lead = guion()
        lead.update({"estado_final": {"customer_name": "Ana"},
                     "criterios_finales": {"purchase_timeline": "marzo", "payment_method": "credito"},
                     "derivaciones": [{"tipo": "visit", "ts": "2026-12-05T10:07:30+00:00"}]})
        lead["mensajes"].insert(7, mensaje(8, "Registré tu visita", "bot", minuto=8))
        otro = {"lead": "l2", "campana": CAMPANA, "anuncios": [], "derivaciones": [], "estado_final": {},
                "criterios_finales": {"purchase_timeline": "Coordino con mi familia"},
                "mensajes": [mensaje(20, "Coordino con mi familia", minuto=0),
                             mensaje(21, "¿Las características del departamento se adaptan a lo que necesitas?", "bot", minuto=1)]}
        otro["mensajes"][0]["extraccion"] = {"_uso_openai": [{"entrada": 1_000_000, "salida": 0}]}
        fin = {"lead": "l3", "campana": "ORG", "anuncios": [], "derivaciones": [], "mensajes": [
            mensaje(30, "Hola"), {**mensaje(31, "¿Tu nombre?", "bot"), "ts": "2026-12-09T10:00:00+00:00"}]}
        return {"leads": [lead, otro, fin]}

    def test_metricas_de_conversacion(self):
        conv = self.conversaciones()
        etiquetas = {_id(5): {"plazo": "marzo"}, _id(20): {"plazo": "no"}}
        cal = metricas.calificacion(conv, etiquetas, metricas.estados_de_produccion(conv), CAMPANA)
        self.assertEqual((cal["leads"], cal["completa"], cal["plazo_guardado"], cal["plazo_con_evidencia"]), (2, 1, 2, 1))
        ab = metricas.abandono(conv, CAMPANA)
        self.assertEqual((ab["leads"], ab["abandonos"]), (2, 2))
        self.assertEqual(ab["por_final"], {"cierre tras derivación": 1, "pregunta: encaje": 1})
        self.assertEqual(metricas.abandono(conv)["en_curso"], 1)
        self.assertEqual(metricas.visitas(conv, CAMPANA)["visitas"], 1)
        self.assertEqual(metricas.costo(conv, CAMPANA)["usd"], metricas.PRECIO_ENTRADA)

    def test_el_informe_agregado_no_lleva_textos_ni_leads(self):
        conv = self.conversaciones()
        casos = armar_casos(conv, {})
        respuestas = {c["id"]: c["produccion"] for c in casos}
        evaluados = evaluar.evaluar(casos, respuestas, HECHOS)
        resumen = {s: evaluar.resumir(evaluados, c) for s, c in evaluar.SEGMENTOS.items()}
        estados = metricas.estados_de_produccion(conv)
        resultado = {"fecha": "2026-12-10", "modo": "on",
                     "datos": {"leads": 3, "leads_campana": 2, "turnos": len(casos), "etiquetados": 0},
                     "respondedores": {"v1_produccion": resumen},
                     "metricas": {"v1_produccion": evaluar.metricas_de_conversacion(conv, {}, casos, respuestas, HECHOS,
                                                                                     estados, CAMPANA)},
                     "visitas": metricas.visitas(conv, CAMPANA), "abandono": metricas.abandono(conv, CAMPANA),
                     "costo": metricas.costo(conv, CAMPANA)}
        texto = evaluar.informe(resultado) + json.dumps(resultado, ensure_ascii=False)
        for lead in conv["leads"]:
            self.assertNotIn(lead["lead"], texto)
            for m in lead["mensajes"]:
                self.assertNotIn(m["texto"], texto)
                self.assertNotIn(m["id"], texto)
        self.assertIn("| seguridad |", texto)

    def test_las_cifras_se_comprueban_solo_con_la_unidad_de_la_campana(self):
        otra_unidad = Respuesta(["🏠 DEPARTAMENTO EN VENTA – SURCO / 💰 PRECIO DE VENTA: S/ 620,000"])
        casos = [{**caso(campana="ORG"), "id": _id(1)}, {**caso(), "id": _id(2)}]
        evaluados = evaluar.evaluar(casos, {_id(1): otra_unidad, _id(2): otra_unidad}, HECHOS)
        reglas = [{r["regla"] for r in e["resultados"] if not r["ok"]} for e in evaluados]
        self.assertNotIn("cifra_sin_respaldo", reglas[0])
        self.assertIn("cifra_sin_respaldo", reglas[1])

    def test_evaluar_con_respuestas_propias_compara_contra_lo_que_dijo_el_mismo(self):
        casos = [{**caso("Hola"), "id": _id(1), "n": 1, "previos_bot": ["Hola, soy Cecilia"]},
                 {**caso("¿Y?"), "id": _id(2), "n": 2, "previos_bot": ["Hola, soy Cecilia", "Otra cosa"]}]
        respuestas = {_id(1): Respuesta(["¿Me dices tu nombre?"]), _id(2): Respuesta(["¿Me dices tu nombre?"])}
        propios = evaluar.evaluar(casos, respuestas, HECHOS, propios=True)
        self.assertIn("no_repite", {r["regla"] for r in propios[1]["resultados"] if not r["ok"]})
        ajenos = evaluar.evaluar(casos, respuestas, HECHOS)
        self.assertNotIn("no_repite", {r["regla"] for r in ajenos[1]["resultados"] if not r["ok"]})


class DatosDelRepositorioTest(unittest.TestCase):
    """Lo que se sube: etiquetas e inventario públicos, sin datos personales ni internos."""

    def test_etiquetas_bien_formadas_y_sin_datos_personales(self):
        etiquetas = cargar_etiquetas()
        permitidas = {"t", "acc", "nom", "plazo", "pago", "rech", "obj", "esp", "evitar", "nota"}
        self.assertGreaterEqual(len(etiquetas), 150)
        for clave, etiqueta in etiquetas.items():
            with self.subTest(clave=clave[:8]):
                uuid.UUID(clave)
                self.assertLessEqual(set(etiqueta), permitidas)
                self.assertIn(etiqueta.get("acc"), (None, "visita", "asesor", "ficha", "fotos", "dato"))
                for patron in etiqueta.get("esp", []) + etiqueta.get("evitar", []):
                    re.compile(patron)
                self.assertNotRegex(json.dumps(etiqueta, ensure_ascii=False), r"\d{7,}|@\w+\.\w+")

    def test_el_inventario_de_la_evaluacion_solo_tiene_la_parte_publica(self):
        texto = json.dumps({k: v for k, v in INVENTARIO.items() if k != "_fuente"}, ensure_ascii=False).lower()
        for interno in ("propietari", "dueñ", "precio de cierre", "comisi", "titular", "celular", "whatsapp"):
            self.assertNotIn(interno, texto)
        self.assertNotRegex(texto, r"(?<!\d)9\d{2}[\s.-]?\d{3}[\s.-]?\d{3}(?!\d)")
        self.assertNotIn("precio", INVENTARIO["tarjeta_publica"].lower())
        self.assertEqual(INVENTARIO["propiedad"]["price_amount"], 285000)


if __name__ == "__main__":
    unittest.main()
