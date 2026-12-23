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


PRADERAS = {"public": {**ITEM["public"], "public_reference": "C2-BDB72C8052EF", "district": "Chorrillos", "price_amount": 376000,
                       "bathrooms": None, "area_total_m2": 63.9, "parking_spaces": None,
                       "public_description": "Proyecto LAS PRADERAS; unidad D-220. Piso 2. Vista Interior. "
                                             "Entrega según fuente: Oct-27."}, "delivery": "futura"}
COCHERA = {"cochera_desde": 45700, "cochera_moneda": "PEN", "cochera_leido_at": "2026-12-24T01:51:00+00:00"}


def ficha(tarjeta=TARJETA, ia=None, aviso="", item=ITEM, extras=None, **opciones):
    with patch.object(app, "project_card_text", return_value=tarjeta), patch.object(app, "ai_text", return_value=ia), \
            patch.object(app, "unit_notice_text", return_value=aviso), patch.object(app, "ad_for_ficha", return_value=""), \
            patch.object(app, "unit_extras", return_value=extras or {}):
        return app.full_unit_reply(item, **opciones)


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

    def test_cochera_aparte_con_precio_y_dia_de_lima(self):
        texto = ficha(tarjeta="", item=PRADERAS, extras=COCHERA, for_advisor=True)
        self.assertIn("🚗 Estacionamiento: se vende aparte, desde S/ 45,700 (precio al 23/12/2026)", texto)
        self.assertNotIn("por confirmar", texto)
        self.assertNotIn("ascensor", texto)

    def test_sin_estacionamiento_no_cambia_y_dice_sin_ascensor(self):
        extras = {**COCHERA, "observaciones": "Edificio sin ascensor. Según la tarjeta, sin cargas vigentes. Titular: Ana."}
        texto = ficha(extras=extras, for_advisor=True)
        self.assertIn("🚗 Sin estacionamiento incluido", texto)
        self.assertIn("🏢 Piso: 4\n🛗 Edificio sin ascensor", texto)
        for interno in ("cargas", "Titular", "Ana", "tarjeta"):
            self.assertNotIn(interno, texto)

    def test_ascensor_de_la_tarjeta_y_sin_repetir_a_la_ia(self):
        texto = ficha(tarjeta=TARJETA + "\n🏢 Edificio sin ascensor", for_advisor=True,
                      ia="✨ Lindo.\n\n🏗️ CARACTERÍSTICAS DEL EDIFICIO\n🏢 Edificio sin ascensor\n🏢 12 años")
        self.assertEqual(texto.count("sin ascensor"), 1)
        self.assertIn("12 años", texto)

    def test_formas_reales_del_ascensor(self):
        for fuente, esperado in (("- **Ascensores:** 4 ascensores de alta velocidad.", "con"), ("- **Ascensores:** 2 unidades.", "con"),
                                 ("**Ascensores:** **3 unidades** con sistema de ahorro", "con"), ("🌇 Piso 11 con ascensor", "con"),
                                 ("🛗 **2 ascensores**, Vigilancia 24/7", "con"), ("🏢 Edificio sin ascensor", "sin"),
                                 ("Solo tiene escaleras, no tiene ascensor (piso 4).", "sin")):
            self.assertEqual(app.ficha_elevator_line(fuente), f"🛗 Edificio {esperado} ascensor", fuente)
        for fuente in ("", None, "Ascensor en evaluación", "Sin ascensor. Edificio con ascensor"):
            self.assertEqual(app.ficha_elevator_line(fuente), "")

    def test_el_agente_no_cambia(self):
        texto = ficha(tarjeta="🏢 Edificio sin ascensor", item=PRADERAS, extras=COCHERA)
        self.assertIn("🚗 Estacionamiento: por confirmar", texto)
        self.assertNotIn("ascensor", texto)


if __name__ == "__main__":
    unittest.main()
