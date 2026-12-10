"""Datos verificados de la unidad (inventory_unit_attributes) por encima del texto del anuncio.

Caso Jr. Universo 305 (C2-D5ACE8F77103): Carmen preguntó si la cocina está separada de la sala y el bot respondió
«Cocina cerrada y con muebles» (línea del anuncio). La cocina tiene puerta desde el pasillo y un mostrador con vista a
la sala: no es un ambiente 100 % cerrado.
"""
import os
import pathlib
import unittest
from unittest import mock

for nombre, valor in (("VERIFY_TOKEN", "verify"), ("WHATSAPP_TOKEN", "wa"), ("PHONE_NUMBER_ID", "123"), ("APP_SECRET", "secret")):
    os.environ.setdefault(nombre, valor)

import app  # noqa: E402

ANUNCIO = ["Depa remodelado de 3 dormitorios en Chorrillos.\nSala comedor con balcón.\nCocina cerrada y con muebles.\n2 baños."]
COCINA = ("La cocina es independiente, con puerta desde el pasillo y muebles altos y bajos, y tiene un mostrador con "
          "vista hacia la sala: no es un ambiente totalmente cerrado.")
SQL = (pathlib.Path(__file__).resolve().parents[1] / "sql" / "crm_inventario_atributos.sql").read_text(encoding="utf-8")


class Respuesta:
    def __init__(self, body):
        self.body = body

    def raise_for_status(self):
        pass

    def json(self):
        return self.body


class DatosVerificadosTest(unittest.TestCase):
    def test_el_dato_verificado_reemplaza_la_linea_del_anuncio(self):
        textos = app.with_verified_attributes(ANUNCIO, {"cocina": COCINA})
        self.assertEqual(textos[0], COCINA)
        self.assertNotIn("Cocina cerrada", "\n".join(textos))
        self.assertIn("Sala comedor con balcón.", textos[1])          # lo demás del anuncio sigue

    def test_sin_datos_verificados_el_anuncio_queda_igual(self):
        self.assertEqual(app.with_verified_attributes(ANUNCIO, {}), ANUNCIO)

    def test_ad_facts_trae_el_dato_verificado(self):
        def get(url, **kw):
            return Respuesta([{"attribute": "cocina", "sentence": COCINA}] if "inventory_unit_attributes" in url
                             else [{"facts": ANUNCIO[0]}])
        store = app.InventoryStore.__new__(app.InventoryStore)
        store.url, store.headers = "https://x.supabase.co", {}
        with mock.patch.object(app.requests, "get", side_effect=get):
            textos = store.ad_facts("C2-D5ACE8F77103")
        self.assertEqual(textos[0], COCINA)
        self.assertNotIn("Cocina cerrada", "\n".join(textos))

    def test_si_la_tabla_falla_se_usa_el_anuncio(self):
        def get(url, **kw):
            if "inventory_unit_attributes" in url:
                raise app.requests.ConnectionError("x")
            return Respuesta([{"facts": ANUNCIO[0]}])
        store = app.InventoryStore.__new__(app.InventoryStore)
        store.url, store.headers = "https://x.supabase.co", {}
        with mock.patch.object(app.requests, "get", side_effect=get):
            self.assertEqual(store.ad_facts("C2-D5ACE8F77103"), ANUNCIO)

    def test_sql_carga_la_cocina_del_universo(self):
        self.assertIn("C2-D5ACE8F77103", SQL)
        self.assertIn("puerta desde el pasillo", SQL)
        self.assertIn("create table if not exists public.inventory_unit_attributes", SQL)


if __name__ == "__main__":
    unittest.main()
