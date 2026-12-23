"""Ficha comercial del inventario (23/12/2026): solo características y ubicación, sin referencia ni pregunta final."""
import os
import unittest
from unittest.mock import patch

for nombre, valor in (("VERIFY_TOKEN", "verify"), ("WHATSAPP_TOKEN", "wa"), ("PHONE_NUMBER_ID", "123"), ("APP_SECRET", "secret")):
    os.environ.setdefault(nombre, valor)

import app  # noqa: E402

MAPA = "https://maps.app.goo.gl/ButkYBthHhT4nvww8"
TARJETA = f"📍DIRECCIÓN: Calle A 200, Ate\n📍UBICACIÓN: [{MAPA}]({MAPA} \"smartCard-inline\")\n🍳 Cocina cerrada"
ITEM = {"public": {"public_reference": "C2-C92F1CF87F41", "district": "Ate", "property_type": "departamento",
                   "price_amount": 190000, "currency": "PEN", "bedrooms": 3, "bathrooms": 2, "area_total_m2": 61.81,
                   "parking_spaces": 0, "public_description": "Proyecto Condominio Paseo Sol; unidad 404. Piso 4."},
        "delivery": "inmediata"}


def ficha(tarjeta=TARJETA, ia=None, aviso="", **opciones):
    with patch.object(app, "project_card_text", return_value=tarjeta), patch.object(app, "ai_text", return_value=ia), \
            patch.object(app, "unit_notice_text", return_value=aviso), patch.object(app, "ad_for_ficha", return_value=""):
        return app.full_unit_reply(ITEM, **opciones)


class FichaAsesorTest(unittest.TestCase):
    def test_sin_referencia_ni_pregunta_y_con_enlace(self):
        texto = ficha(for_advisor=True)
        self.assertNotIn("Ref.", texto)
        self.assertNotIn("C2-", texto)
        self.assertNotIn("¿", texto)
        self.assertIn("🏡 CARACTERÍSTICAS DEL DEPARTAMENTO", texto)
        self.assertTrue(texto.endswith(MAPA))

    def test_el_enlace_no_se_repite_si_la_ia_ya_lo_puso(self):
        texto = ficha(ia=f"✨ Lindo.\n\n🗺️ GOOGLE MAPS\n🗺️ {MAPA}", for_advisor=True)
        self.assertEqual(texto.count(MAPA), 1)

    def test_tarjeta_sin_enlace_no_inventa_uno(self):
        self.assertNotIn("http", ficha(tarjeta="📍DIRECCIÓN: Jr. Intisuyo 499", for_advisor=True))

    def test_el_aviso_de_carga_se_mantiene(self):
        self.assertIn("carga", ficha(aviso=app.CHARGE_NOTICE, for_advisor=True))

    def test_el_agente_conserva_su_pregunta_y_su_referencia_interna(self):
        texto = ficha()
        self.assertIn("coordinemos una visita", texto)
        self.assertIn("Ref. C2-C92F1CF87F41", texto)
        self.assertIn(MAPA, texto)

    def test_enlaces_reconocidos(self):
        for enlace in ("https://share.google/Wx6qAXgDnutzRiND0", "https://www.google.com/maps/search/?api=1&query=Av.+X+793"):
            self.assertEqual(app.card_map_link(f"UBICACIÓN: [{enlace}]({enlace})"), enlace)


if __name__ == "__main__":
    unittest.main()
