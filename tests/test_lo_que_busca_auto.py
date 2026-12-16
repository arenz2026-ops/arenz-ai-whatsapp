"""«Lo que busca» regenerado desde notas, tareas y WhatsApp (qualification_auto.py) y unidades completadas con su
tarjeta de Trello (inventory_trello.py)."""
import json
import os
import pathlib
import unittest
from unittest import mock

for nombre, valor in (("VERIFY_TOKEN", "verify"), ("WHATSAPP_TOKEN", "wa"), ("PHONE_NUMBER_ID", "123"), ("APP_SECRET", "secret")):
    os.environ.setdefault(nombre, valor)

import app  # noqa: E402
import inventory_trello  # noqa: E402
import qualification_auto as qa  # noqa: E402

RAIZ = pathlib.Path(__file__).resolve().parents[1]
SQL = (RAIZ / "sql" / "crm_lo_que_busca_automatico.sql").read_text(encoding="utf-8")
SQL_INV = (RAIZ / "sql" / "inventario_trello_completar.sql").read_text(encoding="utf-8")

FUENTES_MARUJITA = {
    "lead": {"nombre": "Marujita Torres Tuanama", "etapa": "en_calificacion"},
    "perfil_actual": {"donde": {"districts": ["Chorrillos"]}, "cuanto": {"budget_max": 30000, "currency": "PEN"}},
    "notas": [{"fecha": "2026-12-07T21:56:31Z", "texto": "Busca para vivir en Chorrillos, Jesús María, Magdalena o Lince "
               "(no Cercado). 3 dormitorios (aceptaría 2), cochera indispensable. Cuota inicial aprox. S/ 30,000."}],
    "tareas": [], "whatsapp": [],
}

RESPUESTA_IA = {
    "que": {"operation": "compra", "property_type": "departamento", "bedrooms": 3, "bedrooms_min": 2, "area_min_m2": 80,
            "parking_required": True, "floor_max": None, "floor_pref": None, "age_max_years": None, "age_pref": None,
            "uso": "vivir", "notes": None},
    "donde": {"districts": ["Chorrillos", "Jesús María", "Magdalena del Mar", "Lince", "Santa Cruz"], "notes": "cerca de Matellini"},
    "cuanto": {"currency": "PEN", "budget_min": None, "budget_max": None, "inicial": 30000, "cuota_mensual": None, "notes": ""},
    "como": {"payment_method": "credito", "bank": None, "credit_status": None, "notes": None},
    "cuando": {"purchase_timeline": None, "delivery_preference": None, "notes": None},
    "resumen_cambios": "agrega Jesús María, Magdalena y Lince; 30,000 es la inicial",
}


class Respuesta:
    status_code = 200

    def __init__(self, body):
        self.body = body

    def raise_for_status(self):
        pass

    def json(self):
        return self.body


class Http:
    def __init__(self, result):
        self.result, self.calls = result, []

    def post(self, url, json=None, timeout=None, headers=None):
        self.calls.append(json)
        self.urls = getattr(self, "urls", []) + [(url, headers)]
        return Respuesta({"stop_reason": "end_turn", "content": [{"type": "thinking", "thinking": ""},
                                                                {"type": "text", "text": __import__("json").dumps(self.result)}]})


class Cola:
    def __init__(self, sources):
        self.fuentes, self.aplicado, self.terminados = sources, [], []

    def claim(self, limit):
        return [{"phone": "51917109977", "reasons": ["nota"], "last_at": "2026-12-09T22:00:00Z"}]

    def sources(self, phone):
        return self.fuentes

    def apply(self, phone, qualification, reasons):
        self.aplicado.append((phone, qualification, reasons))

    def done(self, phone, last_at, error=None):
        self.terminados.append((phone, last_at, error))


class RegeneraTest(unittest.TestCase):
    def test_lee_notas_y_guarda_todos_los_distritos(self):
        cola, http = Cola(FUENTES_MARUJITA), Http(RESPUESTA_IA)
        res = qa.run(cola, "sk-test", "claude-haiku-5-5", app.canonical_district, http=http)
        self.assertEqual(res[0][1], "ok")
        _, q, reasons = cola.aplicado[0]
        self.assertEqual(q["donde"]["districts"], ["Chorrillos", "Jesús María", "Magdalena", "Lince"])
        self.assertIn("Santa Cruz", q["donde"]["notes"])          # lo que no es distrito va a las notas
        self.assertEqual(q["cuanto"], {"currency": "PEN", "inicial": 30000})   # la inicial no es presupuesto
        self.assertTrue(q["que"]["parking_required"])
        self.assertNotIn("floor_max", q["que"])                   # sin vacíos
        self.assertEqual(reasons, ["nota"])
        self.assertEqual(cola.terminados, [("51917109977", "2026-12-09T22:00:00Z", None)])
        enviado = http.calls[0]
        self.assertIn("Jesús María", enviado["messages"][0]["content"])   # la nota llega a la IA
        self.assertEqual(enviado["output_config"]["format"], {"type": "json_schema", "schema": qa.SCHEMA})
        self.assertEqual(enviado["model"], "claude-haiku-5-5")
        url, cabeceras = http.urls[0]
        self.assertEqual(url, "https://api.anthropic.com/v1/messages")   # Claude, ya no OpenAI (sin crédito desde el 14/12)
        self.assertEqual(cabeceras["x-api-key"], "sk-test")
        self.assertNotIn("temperature", enviado)

    def test_sin_perfil_actual_y_bot_marcado_como_oferta(self):
        texto = qa.build_input(dict(FUENTES_MARUJITA, whatsapp=[{"fecha": "2026-12-05", "de": "bot", "texto": "Área: 72.9 m²"}]))
        self.assertNotIn("Perfil actual", texto)
        self.assertNotIn("30000", texto.split("Línea de tiempo")[0])     # el perfil viejo no llega a la IA
        self.assertIn("WhatsApp · bot (oferta)", texto)

    def test_si_el_modelo_preferido_falla_usa_el_de_respaldo(self):
        class Http2(Http):
            def post(self, url, json=None, timeout=None, headers=None):
                self.calls.append(json)
                if json["model"] == "claude-haiku-5-5":
                    r = Respuesta({}); r.status_code = 529; return r
                return super().post(url, json, timeout, headers)
        cola, http = Cola(FUENTES_MARUJITA), Http2(RESPUESTA_IA)
        qa.run(cola, "sk", qa.DEFAULT_MODELS, app.canonical_district, http=http)
        self.assertEqual(http.calls[0]["model"], "claude-haiku-5-5")
        self.assertEqual(http.calls[-1]["model"], "claude-sonnet-5-5")
        self.assertEqual(len(cola.aplicado), 1)

    def test_error_http_guarda_codigo_y_motivo(self):
        class Http429(Http):
            def post(self, url, json=None, timeout=None, headers=None):
                self.calls.append(json)
                r = Respuesta({"type": "error", "error": {"type": "rate_limit_error", "message": "Rate limited"}})
                r.status_code = 429
                return r
        cola, http = Cola(FUENTES_MARUJITA), Http429(RESPUESTA_IA)
        res = qa.run(cola, "sk", qa.DEFAULT_MODELS, app.canonical_district, http=http)
        self.assertEqual(res[0][1], "error")
        self.assertEqual(len(http.calls), 2)                       # 429 también prueba el modelo de respaldo
        error = cola.terminados[0][2]
        self.assertIn("HTTP 429", error)
        self.assertIn("rate_limit_error", error)
        self.assertNotIn("sk", error)

    def test_rechazo_o_corte_queda_para_reintentar(self):
        class Rechazo(Http):
            def post(self, url, json=None, timeout=None, headers=None):
                return Respuesta({"stop_reason": "refusal", "content": []})
        cola = Cola(FUENTES_MARUJITA)
        res = qa.run(cola, "sk", "claude-haiku-5-5", http=Rechazo({}))
        self.assertEqual(res[0][1], "error")
        self.assertIn("refusal", cola.terminados[0][2])
        self.assertEqual(cola.aplicado, [])

    def test_sin_fuentes_no_llama_a_la_ia(self):
        cola, http = Cola({"perfil_actual": {}, "notas": [], "tareas": [], "whatsapp": []}), Http(RESPUESTA_IA)
        res = qa.run(cola, "sk-test", "m", http=http)
        self.assertEqual(res[0][1], "sin_fuentes")
        self.assertEqual(http.calls, [])
        self.assertEqual(cola.aplicado, [])

    def test_error_de_la_ia_queda_para_reintentar(self):
        class Falla(Http):
            def post(self, *a, **k):
                raise app.requests.ConnectionError("x")
        cola = Cola(FUENTES_MARUJITA)
        res = qa.run(cola, "sk-test", "m", http=Falla({}))
        self.assertEqual(res[0][1], "error")
        self.assertEqual(cola.terminados[0][2], "ConnectionError")

    def test_instrucciones_separan_oferta_de_busqueda(self):
        self.assertIn("OFERTA NO ES BÚSQUEDA", qa.INSTRUCTIONS)
        self.assertIn("precio del anuncio", qa.INSTRUCTIONS)

    def test_esquema_estricto_completo(self):
        def revisa(schema):
            # Claude rechaza muchos tipos unión: ni listas de tipos ni anyOf, y pocos opcionales (máx. 24).
            self.assertNotIsInstance(schema.get("type"), list)
            self.assertNotIn("anyOf", schema)
            self.assertNotIn(None, schema.get("enum", []))
            self.assertNotIn("_optional", schema)
            if schema.get("type") == "object":
                self.assertFalse(schema["additionalProperties"])
                for nombre, sub in schema["properties"].items():
                    if sub.get("type") in ("string", "array", "object"):
                        self.assertIn(nombre, schema["required"])     # los textos siempre vienen ("" si no se sabe)
                    else:
                        opcionales.append(nombre)
                    revisa(sub)
        opcionales = []
        revisa(qa.SCHEMA)
        self.assertLessEqual(len(opcionales), 12)

    def test_rango_invertido_se_ordena(self):
        q = qa.clean({"cuanto": {"budget_min": 300000, "budget_max": 200000}})
        self.assertEqual(q["cuanto"], {"budget_min": 200000, "budget_max": 300000})


class LineaDeTiempoTest(unittest.TestCase):
    def test_la_nota_mas_reciente_va_al_final_y_marcada(self):
        texto = qa.build_input({"perfil_actual": {"donde": {"districts": ["Surco"]}},
                                "notas": [{"fecha": "2026-12-10T00:06:00Z", "texto": "2 dorm. en Barranco (no Surco)"}],
                                "tareas": [], "whatsapp": [{"fecha": "2026-11-18T10:00:00Z", "de": "cliente", "texto": "3 dorm. en Surco"}]})
        lineas = texto.splitlines()
        self.assertIn("WhatsApp · cliente: 3 dorm. en Surco", lineas[-2])
        self.assertIn("Nota del asesor (llamada) · MÁS RECIENTE: 2 dorm. en Barranco", lineas[-1])

    def test_cierre_sin_respuesta_no_es_error(self):
        class Memoria:
            def rpc(self, name, payload):
                raise ValueError("204 sin cuerpo")
        qa.Store(Memoria()).done("519", "2026-12-10T00:00:00Z")


class EndpointTest(unittest.TestCase):
    def setUp(self):
        self.client = app.app.test_client()

    def test_sin_clave_no_entra(self):
        with mock.patch.dict(os.environ, {"CRON_TOKEN": "t" * 40}), mock.patch.object(app, "get_conversation_memory_store", return_value=None):
            self.assertEqual(self.client.post("/tareas/lo-que-busca").status_code, 403)
            self.assertEqual(self.client.post("/tareas/inventario-trello").status_code, 403)

    def test_procesa_la_cola(self):
        with mock.patch.dict(os.environ, {"CRON_TOKEN": "t" * 40}), \
             mock.patch.object(app, "get_conversation_memory_store", return_value=object()), \
             mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "sk-ant"}), \
             mock.patch("qualification_auto.run", return_value=[("519", "ok", ""), ("518", "ok", "")]):
            r = self.client.post("/tareas/lo-que-busca", headers={"X-Cron-Token": "t" * 40})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_json()["results"], {"ok": 2})


class SqlTest(unittest.TestCase):
    def test_notas_tareas_y_whatsapp_alimentan_la_cola(self):
        for trigger in ("crm_notes_qual_queue", "crm_tasks_qual_queue", "conversation_messages_qual_queue"):
            self.assertIn(f"create trigger {trigger}", SQL)
        self.assertIn("'whatsapp_asesor'", SQL)
        self.assertIn("'whatsapp_cliente'", SQL)

    def test_la_cola_nunca_bloquea(self):
        self.assertIn("exception when others then", SQL)

    def test_funciones_solo_con_clave_de_servicio(self):
        for fn in ("crm_qual_queue_claim(int)", "crm_qual_sources(text)", "crm_qual_apply_auto(text, jsonb, text[])"):
            self.assertIn(f"revoke all on function public.{fn} from public, anon, authenticated;", SQL)
            self.assertIn(f"grant execute on function public.{fn} to service_role;", SQL)

    def test_historial_con_origen(self):
        self.assertIn("add column if not exists source text", SQL)
        self.assertIn("'auto'", SQL)


TARJETA_PR68 = """# _INFORMACIÓN DEL INMUEBLE_
🔴**UBICACIÓN DEL DEPARTAMENTO DENTRO DEL CONDOMINIO**

- Departamento ubicado en el Piso 4

🔴**UBICACIÓN DEL ESTACIONAMIENTO.**

- No tiene

🔍 **DATOS DEL EDIFICIO:**
🏢 Antigüedad de 12 años
📍 **DIRECCIÓN:** Jirón Cap. Maximiliano Velarde 245, Santiago de Surco
"""

TARJETA_PR69 = """🔴**UBICACIÓN DEL DEPARTAMENTO DENTRO DEL CONDOMINIO**

- Departamento 705 - Piso 7, Condominio Paseo San Martín (vista interior)

🔴**UBICACIÓN DEL ESTACIONAMIENTO.**

- Estacionamiento N° 74 - Primer piso, Edificio E-1

🏢 Antigüedad de 8 años.
📍 **DIRECCIÓN:** Av. 10 de Junio N° 1020 - Dpto. 705, San Martín de Porres
"""


class TarjetaTest(unittest.TestCase):
    def test_pr68_sin_estacionamiento(self):
        self.assertEqual(inventory_trello.parse_card(TARJETA_PR68),
                         {"address": "Jirón Cap. Maximiliano Velarde 245, Santiago de Surco", "parking_spaces": 0, "age_years": 12})

    def test_pr69_con_estacionamiento_y_unidad(self):
        self.assertEqual(inventory_trello.parse_card(TARJETA_PR69),
                         {"address": "Av. 10 de Junio N° 1020 - Dpto. 705, San Martín de Porres", "parking_spaces": 1,
                          "unit": "705", "age_years": 8})

    def test_por_confirmar_no_se_guarda(self):
        facts = inventory_trello.parse_card("🔴UBICACIÓN DEL ESTACIONAMIENTO.\n- Por confirmar\nDIRECCIÓN: Por confirmar")
        self.assertEqual(facts, {})

    def test_run(self):
        class S:
            aplicado = []
            def pending(self):
                return [{"source_reference": "lista:proretorno:pr68::", "short_link": "A2Xhbh4V",
                         "faltan": ["dirección", "estacionamiento", "n.º de unidad", "antigüedad"]},
                        {"source_reference": "lista:gdc:casabarranco195::101", "short_link": "A2Xhbh4V", "faltan": ["dirección"]}]
            def apply(self, ref, facts):
                self.aplicado.append((ref, facts)); return {"ok": True, "completado": ["dirección", "estacionamiento"]}
        class T:
            def card(self, link):
                return {"desc": TARJETA_PR68}
        s = S()
        self.assertEqual(inventory_trello.run(s, T()), {"revisadas": 2, "completadas": 2, "sin_datos": 0, "errores": 0})
        self.assertEqual(s.aplicado[0][1]["parking_spaces"], 0)
        self.assertEqual(list(s.aplicado[1][1]), ["address"])      # proyecto nuevo: solo la dirección

    def test_sql_toma_el_enlace_de_cualquier_columna(self):
        self.assertIn("s.r::text ~ 'trello\\.com/c/", SQL_INV)
        self.assertIn("where u.trello_url is null", SQL_INV)         # no pisa enlaces cargados a mano
        self.assertIn("on conflict (proyecto) do nothing", SQL_INV)  # ni direcciones
        self.assertNotRegex(SQL_INV, r"done := done \|\| '")         # text[] || 'texto' falla en Postgres


if __name__ == "__main__":
    unittest.main()
