"""Datos verificados en visita (10/12/2026): Jr. Universo 305, C-407 (C2-D5ACE8F77103).

Rildo verificó en persona la vista, la luz y ventilación, los balcones, los baños y el patio para niños. El bot debe
responder con esos datos cuando el cliente pregunta por luz, ventilación, tragaluz, vista o baños.
"""
import os
import unittest
from unittest import mock

for nombre, valor in (("VERIFY_TOKEN", "verify"), ("WHATSAPP_TOKEN", "wa"), ("PHONE_NUMBER_ID", "123"), ("APP_SECRET", "secret")):
    os.environ.setdefault(nombre, valor)

import app  # noqa: E402

REF = "C2-D5ACE8F77103"
ANUNCIO = ("Depa remodelado de 3 dormitorios en Chorrillos.\nSala comedor con balcón.\n"
           "Cocina independiente con puerta desde el pasillo, mostrador con vista a la sala y muebles altos y bajos.\n"
           "2 baños, remodelado y listo para mudarse.\nCondominio con áreas verdes y juegos para niños.")
VERIFICADOS = [
    {"attribute": "cocina", "sentence": "La cocina es independiente, con puerta desde el pasillo y muebles altos y bajos, y tiene un mostrador con vista hacia la sala: no es un ambiente totalmente cerrado."},
    {"attribute": "vista", "sentence": "Vista interna: da a un lindero con un retiro de unos 3 metros, con casas bajas, sin edificios contiguos que tapen."},
    {"attribute": "iluminacion", "sentence": "No tiene tragaluz como tal, pero sí balcón en la sala y balcón en el dormitorio principal. Tiene iluminación y ventilación natural de sobra."},
    {"attribute": "balcon", "sentence": "Tiene balcón en la sala y balcón en el dormitorio principal."},
    {"attribute": "banos", "sentence": "Tiene 2 baños."},
    {"attribute": "patio_ninos", "sentence": "En el primer piso hay un patio para niños."},
]


class Respuesta:
    def __init__(self, body):
        self.body = body

    def raise_for_status(self):
        pass

    def json(self):
        return self.body


def respuestas(pregunta):
    def get(url, **kw):
        return Respuesta(VERIFICADOS if "inventory_unit_attributes" in url else [{"facts": ANUNCIO}])
    store = app.InventoryStore.__new__(app.InventoryStore)
    store.url, store.headers = "https://x.supabase.co", {}
    with mock.patch.object(app, "get_inventory_store", return_value=store), \
         mock.patch.object(app.requests, "get", side_effect=get):
        return " ".join(app.ad_lines_for(REF, pregunta))


class DatosVisitaTest(unittest.TestCase):
    def test_luz_y_ventilacion(self):
        for pregunta in ("¿Tiene buena luz?", "¿es iluminado?", "¿qué tal la ventilación?", "¿es oscuro?"):
            with self.subTest(pregunta=pregunta):
                self.assertIn("iluminación y ventilación natural de sobra", respuestas(pregunta))

    def test_tragaluz(self):
        texto = respuestas("¿tiene tragaluz?")
        self.assertIn("No tiene tragaluz como tal", texto)
        self.assertIn("balcón en el dormitorio principal", texto)

    def test_vista(self):
        for pregunta in ("¿qué vista tiene?", "¿da a la calle?", "¿tiene edificios al lado?"):
            with self.subTest(pregunta=pregunta):
                texto = respuestas(pregunta)
                self.assertIn("Vista interna", texto)
                self.assertNotIn("cocina", texto.lower())   # el mostrador "con vista a la sala" no es la vista

    def test_banos(self):
        self.assertIn("2 baños", respuestas("¿cuántos baños tiene?"))

    def test_patio_para_ninos(self):
        self.assertIn("patio para niños", respuestas("¿hay juegos para niños?"))


if __name__ == "__main__":
    unittest.main()
