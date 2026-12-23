"""Inventario C2 como programa (crm/inventario.html): lectura del inventario y ficha comercial para el equipo."""
import unittest
from unittest import mock

import io
import zipfile

import requests

import app

FILA = {"property_id": "p1", "public_reference": "C2-8230F7D88B3A", "operation": "compra", "property_type": "departamento",
        "district": "Surco", "zone": None, "public_location_reference": None, "price_amount": 420000, "currency": "PEN",
        "bedrooms": 3, "bathrooms": 2, "area_m2": 74.58, "area_total_m2": 74.58, "area_built_m2": None,
        "terrace_area_m2": None, "parking_spaces": 1, "features": [], "lifecycle_state": "active_confirmed",
        "public_description": "Proyecto Santo Cristo; unidad 304. Piso 3. Vista INTERNA. Entrega según fuente: Entregado. "
                              "Estacionamiento no confirmado como incluido en el precio.",
        "availability_confirmed_at": "2026-11-16T17:30:58+00:00", "approved_at": "2026-10-22T00:00:00+00:00",
        "provenance": "partner", "verification_status": "verified", "collaboration_confirmed_at": None,
        "source_name": "lista_precios"}


def respuesta(json=None, status=200):
    r = mock.Mock()
    r.json.return_value = json if json is not None else []
    r.status_code = status
    r.raise_for_status.side_effect = None if status < 400 else requests.HTTPError(response=r)
    return r


class InventarioCrmTest(unittest.TestCase):
    def setUp(self):
        self.client = app.app.test_client()
        self.memory = mock.Mock(url="https://x.supabase.co", headers={"apikey": "k"})
        self.store = mock.Mock(url="https://x.supabase.co", headers={"apikey": "k"})
        self.store._approved_media.return_value = {"p1": [
            {"media_type": "photo", "media_url": "https://x.supabase.co/storage/v1/object/public/inmuebles/a_01.jpg"},
            {"media_type": "video", "media_url": "https://x/v.mp4"},
            {"media_type": "photo", "media_url": "https://arenz/static/fotos/b/2d-02.png?v=1"}]}

    def post(self, path, **kw):
        return self.client.post(path, headers={"Authorization": "Bearer t", "Origin": app.CRM_ORIGIN}, **kw)

    def test_sin_sesion_no_entrega_datos(self):
        with mock.patch.object(app, "get_conversation_memory_store", return_value=self.memory), \
             mock.patch.object(app, "crm_user_from_token", return_value=None), \
             mock.patch.object(app.requests, "get") as get:
            r = self.post("/crm/inventario")
        self.assertEqual(r.status_code, 403)
        get.assert_not_called()

    def test_lee_todas_las_paginas(self):
        pagina = [{"ref": f"C2-{i:012X}"} for i in range(app.INVENTARIO_PAGE)]
        with mock.patch.object(app, "get_conversation_memory_store", return_value=self.memory), \
             mock.patch.object(app, "crm_user_from_token", return_value={"id": "u"}), \
             mock.patch.object(app.requests, "get", side_effect=[respuesta(pagina), respuesta([{"ref": "C2-X"}])]) as get:
            r = self.post("/crm/inventario")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(len(r.get_json()["rows"]), app.INVENTARIO_PAGE + 1)
        self.assertEqual(get.call_args_list[1].kwargs["params"]["offset"], app.INVENTARIO_PAGE)
        self.assertEqual(r.headers.get("Access-Control-Allow-Origin"), app.CRM_ORIGIN)

    def inventario_tale(self, resumen):
        filas = [{"ref": "C2-A", "proyecto": "LAS PRADERAS", "fuente": "power_bi_tale", "estacionamiento": "Por confirmar"},
                 {"ref": "C2-B", "proyecto": "LAS PRADERAS", "fuente": "lista_precios", "estacionamiento": "Por confirmar"},
                 {"ref": "C2-C", "proyecto": "OTRO", "fuente": "power_bi_tale", "estacionamiento": "Por confirmar"}]
        with mock.patch.object(app, "get_conversation_memory_store", return_value=self.memory), \
             mock.patch.object(app, "crm_user_from_token", return_value={"id": "u"}), \
             mock.patch.object(app.requests, "get", side_effect=[respuesta(filas), resumen]):
            r = self.post("/crm/inventario")
        self.assertEqual(r.status_code, 200)
        return [fila["estacionamiento"] for fila in r.get_json()["rows"]]

    def test_cochera_aparte_solo_en_los_proyectos_de_tale(self):
        resumen = respuesta([{"proyecto": "LAS PRADERAS", "moneda": "PEN", "desde": 45700}])
        self.assertEqual(self.inventario_tale(resumen), ["Aparte, desde S/ 45,700", "Por confirmar", "Por confirmar"])

    def test_si_falla_el_resumen_de_cocheras_el_inventario_sale_igual(self):
        self.assertEqual(self.inventario_tale(respuesta(status=500)), ["Por confirmar"] * 3)

    def test_ficha_es_la_del_bot(self):
        with mock.patch.object(app, "get_conversation_memory_store", return_value=self.memory), \
             mock.patch.object(app, "get_inventory_store", return_value=self.store), \
             mock.patch.object(app, "crm_user_from_token", return_value={"id": "u"}), \
             mock.patch.object(app.requests, "get", return_value=respuesta([FILA])), \
             mock.patch.object(app, "full_unit_reply", return_value="FICHA DEL BOT") as ficha:
            r = self.post("/crm/ficha", json={"ref": "C2-8230F7D88B3A"})
        self.assertEqual(r.get_json()["text"], "FICHA DEL BOT")
        self.assertEqual(r.get_json()["photos"], 2)
        item = ficha.call_args.args[0]
        self.assertEqual(item["public"]["public_reference"], "C2-8230F7D88B3A")
        self.assertEqual(item["delivery"], "inmediata")

    def test_ficha_rechaza_referencias_raras(self):
        with mock.patch.object(app, "get_conversation_memory_store", return_value=self.memory), \
             mock.patch.object(app, "get_inventory_store", return_value=self.store), \
             mock.patch.object(app.requests, "get") as get:
            r = self.post("/crm/ficha", json={"ref": "C2-1' or 1=1"})
        self.assertEqual(r.status_code, 400)
        get.assert_not_called()

    def zip_post(self, user={"id": "u"}, get=None):
        self.store.unit_row.return_value = FILA
        with mock.patch.object(app, "get_conversation_memory_store", return_value=self.memory), \
             mock.patch.object(app, "get_inventory_store", return_value=self.store), \
             mock.patch.object(app, "crm_user_from_token", return_value=user), \
             mock.patch.object(app.requests, "get", side_effect=get) as g:
            return self.post("/crm/ficha/fotos", json={"ref": "C2-8230F7D88B3A"}), g

    def test_zip_con_las_fotos_aprobadas(self):
        def foto(url, timeout):
            r = respuesta(); r.content = b"IMG:" + url.encode(); return r
        r, get = self.zip_post(get=foto)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.mimetype, "application/zip")
        self.assertEqual(r.headers["X-Fotos"], "2")
        names = zipfile.ZipFile(io.BytesIO(r.data)).namelist()
        self.assertEqual(names, ["C2-8230F7D88B3A_01.jpg", "C2-8230F7D88B3A_02.png"])
        self.assertEqual(get.call_count, 2)

    def test_zip_sin_sesion_no_descarga(self):
        r, get = self.zip_post(user=None)
        self.assertEqual(r.status_code, 403)
        get.assert_not_called()

    def test_zip_omite_fotos_caidas(self):
        def foto(url, timeout):
            if "static" in url:
                raise requests.ConnectionError()
            r = respuesta(); r.content = b"x"; return r
        r, _ = self.zip_post(get=foto)
        self.assertEqual(zipfile.ZipFile(io.BytesIO(r.data)).namelist(), ["C2-8230F7D88B3A_01.jpg"])

    def test_enlace_directo_para_la_web(self):
        self.store.unit_row.return_value = FILA
        def foto(url, timeout):
            r = respuesta(); r.content = b"x"; return r
        with mock.patch.object(app, "get_inventory_store", return_value=self.store), \
             mock.patch.object(app.requests, "get", side_effect=foto):
            r = self.client.get("/fotos/C2-8230F7D88B3A.zip")
            malo = self.client.get("/fotos/C2-xx.zip")
        self.assertEqual(r.status_code, 200)
        self.assertIn("attachment", r.headers["Content-Disposition"])
        self.assertEqual(len(zipfile.ZipFile(io.BytesIO(r.data)).namelist()), 2)
        self.assertEqual(malo.status_code, 400)


if __name__ == "__main__":
    unittest.main()
