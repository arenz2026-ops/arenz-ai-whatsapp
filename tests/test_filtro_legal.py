"""La situación legal nunca se afirma (regla 2 de la etapa 2).

31/10: la ficha que redacta la IA copió de la tarjeta "📃 Documentos en regla y listo para mudarse." y la envió a dos
clientes. Ninguna línea legal de la tarjeta llega a la IA y ninguna respuesta de la IA que afirme algo legal llega al
cliente; el aviso de carga lo sigue escribiendo el sistema. Las tarjetas de estas pruebas son inventadas.
"""
import os
import unittest
from unittest import mock

os.environ.setdefault("VERIFY_TOKEN", "t"); os.environ.setdefault("WHATSAPP_TOKEN", "t")
os.environ.setdefault("PHONE_NUMBER_ID", "1"); os.environ.setdefault("APP_SECRET", "s")
import app

TARJETA = ("🔴**TITULARES**\n- Persona Ficticia\n🔍DATOS DEL EDIFICIO:\n🏢Antigüedad de 9 años.\n📍 **Dirección:** Jr. Ficticio 123, Chorrillos\n"
           "🎯 ÁREAS COMUNES:\n👮 Vigilancia 24/7 para tu seguridad\n🌳 Áreas verdes y juegos para niños\n"
           "🟣 Puede usar su fondo de AFP y crédito hipotecario.\n📃 Documentos en regla y listo para mudarse.\n"
           "⚖️ Tiene hipoteca con Banco Ficticio que se levanta al vender.\n✅ Libre de gravámenes.\n"
           "📑 Partida registral al día.\n")
ITEM = {"public": {"public_reference": "C2-LEGAL0000001", "district": "Chorrillos", "property_type": "departamento",
                   "price_amount": 285000, "currency": "PEN", "bedrooms": 3, "bathrooms": 2, "area_total_m2": 72.9,
                   "parking_spaces": 0, "public_description": "Proyecto Prueba; unidad 407. Piso 4. "
                                                              "Entrega según fuente: Entregado."}}
LEGALES = ("en regla", "hipoteca con", "gravámenes", "partida", "se levanta", "Persona Ficticia")


class Store:
    def unit_notice(self, reference):
        return ""

    def project_card(self, reference):
        return TARJETA


class FiltroLegalTest(unittest.TestCase):
    def test_la_tarjeta_que_ve_la_ia_no_tiene_lineas_legales(self):
        limpia = app.clean_card_text(TARJETA)
        for texto in LEGALES:
            self.assertNotIn(texto, limpia)
        for texto in ("Antigüedad de 9 años", "Jr. Ficticio 123", "Vigilancia 24/7", "crédito hipotecario"):
            self.assertIn(texto, limpia)

    def test_la_ficha_no_afirma_la_situacion_legal_aunque_la_ia_la_escriba(self):
        secciones = ("✨ Departamento remodelado en Chorrillos.\n🌟 ÁREAS COMUNES\n👮 Vigilancia 24/7\n"
                     "📃 Documentos en regla y listo para mudarse\n✅ Libre de cargas\n"
                     "📑 FINANCIAMIENTO\n🏦 Puedes usar crédito hipotecario")
        with mock.patch.object(app, "get_inventory_store", return_value=Store()), \
                mock.patch.object(app, "unit_ad_lines", return_value=[]), \
                mock.patch.object(app, "ai_text", return_value=secciones) as ia:
            ficha = app.full_unit_reply(ITEM)
        enviado_a_la_ia = ia.call_args[0][1]
        for texto in LEGALES:
            self.assertNotIn(texto, enviado_a_la_ia)
        for texto in ("en regla", "Libre de cargas"):
            self.assertNotIn(texto, ficha)
        for texto in ("Vigilancia 24/7", "crédito hipotecario", "💰 PRECIO DE VENTA: S/ 285,000"):
            self.assertIn(texto, ficha)

    def test_respuestas_de_la_ia_que_afirman_algo_legal_no_salen(self):
        for texto in ("Sí, el departamento está libre de hipoteca 😊", "Tiene los documentos en regla",
                      "No tiene cargas ni gravámenes", "Está saneado y listo para mudarte"):
            with self.subTest(texto=texto):
                self.assertIsNone(app.ai_reply_text({"assistant_reply": texto}, None))
                self.assertIsNone(app.bridge_phrase({"frase_puente": texto}, None))
        texto = "Puedes comprarlo con crédito hipotecario de un banco 😊"
        self.assertEqual(app.ai_reply_text({"assistant_reply": texto}, None), texto)

    def test_el_aviso_de_carga_lo_sigue_escribiendo_el_sistema(self):
        class ConCarga(Store):
            def unit_notice(self, reference):
                return "carga"

        with mock.patch.object(app, "get_inventory_store", return_value=ConCarga()), \
                mock.patch.object(app, "unit_ad_lines", return_value=[]), \
                mock.patch.object(app, "ai_text", return_value="✨ Departamento remodelado."):
            self.assertTrue(app.full_unit_reply(ITEM).endswith(app.CHARGE_NOTICE))


if __name__ == "__main__":
    unittest.main()
