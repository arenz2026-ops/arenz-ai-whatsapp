"""Ficha comercial completa (17/12/2026): Santo Cristo salía solo con el resumen; la tarjeta tiene mucho más."""
import os
import unittest

for nombre, valor in (("VERIFY_TOKEN", "verify"), ("WHATSAPP_TOKEN", "wa"), ("PHONE_NUMBER_ID", "123"), ("APP_SECRET", "secret")):
    os.environ.setdefault(nombre, valor)

import app  # noqa: E402

RESPUESTA = """✨ Departamento en perfecto estado de conservación, con buena iluminación natural.

🛋️ DETALLES DEL DEPARTAMENTO
🍳 Cocina cerrada con muebles altos y bajos
🧺 Lavandería
📹 Intercomunicador instalado

💧 MANTENIMIENTO
💧 Aprox. S/ 300 al mes, incluye agua

💰 Precio: S/ 420,000
🌟 ÁREAS COMUNES
🏊 Piscina, gimnasio, zona de parrillas y zona de niños"""


class FichaCompletaTest(unittest.TestCase):
    def test_el_mantenimiento_conserva_su_monto(self):
        _, secciones = app.ficha_ai_sections(RESPUESTA)
        self.assertIn("Aprox. S/ 300 al mes, incluye agua", secciones)
        self.assertIn("Intercomunicador instalado", secciones)
        self.assertIn("Piscina, gimnasio", secciones)

    def test_el_precio_de_la_ia_se_sigue_quitando(self):
        _, secciones = app.ficha_ai_sections(RESPUESTA)
        self.assertNotIn("420,000", secciones)

    def test_las_instrucciones_piden_todas_las_secciones(self):
        reglas = app.FICHA_RULES
        for seccion in ("DETALLES DEL DEPARTAMENTO", "MANTENIMIENTO", "ÁREAS COMUNES", "ENTORNO Y CONECTIVIDAD", "FINANCIAMIENTO"):
            self.assertIn(seccion, reglas)
        self.assertIn("no te quedes en el resumen", reglas)


if __name__ == "__main__":
    unittest.main()
