"""Pruebas del comando de la batería (scripts/bateria.py). No corre la batería: solo cómo arma cada combinación."""
import importlib.util
import os
import unittest

RUTA = os.path.join(os.path.dirname(__file__), "..", "scripts", "bateria.py")
_spec = importlib.util.spec_from_file_location("bateria", RUTA)
bateria = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(bateria)


class BateriaTest(unittest.TestCase):
    def test_las_nueve_combinaciones(self):
        combinaciones = bateria.combinaciones()
        self.assertEqual(len(combinaciones), 9)
        self.assertEqual(len(set(combinaciones)), 9)
        self.assertIn(("", "off"), combinaciones)
        self.assertIn(("on", "campana"), combinaciones)

    def test_cada_combinacion_fija_sus_interruptores_y_no_lleva_claves(self):
        base = {"PATH": "/bin", "OPENAI_API_KEY": "sk-real", "ANTHROPIC_API_KEY": "real", "SUPABASE_KEY": "real",
                "WHATSAPP_TOKEN": "real", "AGRUPAR_RAFAGAS": "on", "AGENTE_IA_PORCENTAJE": "10",
                "CONVERSACION_IA": "off", "AGENTE_IA": "on"}
        variables = bateria.entorno(("", "campana"), base)
        self.assertEqual((variables["CONVERSACION_IA"], variables["AGENTE_IA"]), ("", "campana"))
        self.assertEqual(variables["PATH"], "/bin")
        for clave in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "SUPABASE_KEY", "WHATSAPP_TOKEN", "AGRUPAR_RAFAGAS",
                      "AGENTE_IA_PORCENTAJE"):
            self.assertNotIn(clave, variables)

    def test_una_combinacion_desconocida_es_un_error(self):
        with self.assertRaises(SystemExit):
            bateria.main(["--combinacion", "quizas/siempre"])

    def test_nombre_legible(self):
        self.assertEqual(bateria.nombre(("", "off")), "CONVERSACION_IA=(vacío) AGENTE_IA=off")


if __name__ == "__main__":
    unittest.main()
