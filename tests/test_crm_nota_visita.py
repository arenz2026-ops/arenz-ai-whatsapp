"""Plantillas «Nota de visita» y «Propuesta» en la ficha del comprador (crm/index.html)."""
import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path

CRM = (Path(__file__).resolve().parent.parent / "crm" / "index.html").read_text(encoding="utf-8")


class EstaticoTest(unittest.TestCase):
    def test_los_dos_botones_estan_junto_a_guardar(self):
        fila = re.search(r'id="noteAdd".*', CRM).group(0)
        self.assertIn('data-notetpl="visita"', fila)
        self.assertIn('data-notetpl="propuesta"', fila)

    def test_la_plantilla_no_guarda_sola(self):
        manejador = re.search(r'querySelectorAll\("\[data-notetpl\]"\).*?\n  \}\);', CRM, re.S).group(0)
        self.assertNotIn("sb.", manejador)


@unittest.skipUnless(shutil.which("node"), "requiere node")
class PlantillaTest(unittest.TestCase):
    def evaluar(self, expresion):
        codigo = re.search(r"const NOTE_TPL = \{.*?(?=\nfunction noteHTML)", CRM, re.S).group(0)
        r = subprocess.run(["node", "-e", f"{codigo}\nconsole.log(JSON.stringify({expresion}))"], capture_output=True, text=True, check=True)
        return json.loads(r.stdout)

    def test_empieza_con_fecha_y_hora(self):
        t = self.evaluar('noteTemplate("visita", new Date(2026, 11, 26, 11, 5))')
        self.assertTrue(t.startswith("26/12 11:05 - Visita realizada.\nINMUEBLE: "))

    def test_no_se_confunde_con_una_nota_de_filtro(self):
        for tipo in ("visita", "propuesta"):
            t = self.evaluar(f'noteTemplate("{tipo}")')
            self.assertNotRegex(t, r"(?m)(QU[ÉE]|D[ÓO]NDE|CU[ÁA]NTO|C[ÓO]MO|CU[ÁA]NDO)\s*:")

    def test_quita_los_campos_vacios(self):
        n = self.evaluar('cleanNoteTemplate(noteTemplate("visita", new Date(2026, 11, 26, 11, 5)).replace("LES GUSTÓ: ", "LES GUSTÓ: los balcones"))')
        self.assertEqual(n, "26/12 11:05 - Visita realizada.\nLES GUSTÓ: los balcones")

    def test_sin_llenar_no_hay_nota(self):
        self.assertEqual(self.evaluar('cleanNoteTemplate(noteTemplate("propuesta"))'), "")

    def test_una_nota_normal_queda_igual(self):
        self.assertEqual(self.evaluar('cleanNoteTemplate(" 26/12 ~11:00 - Llamada.\\nQUÉ: 3 dorm. ")'), "26/12 ~11:00 - Llamada.\nQUÉ: 3 dorm.")


if __name__ == "__main__":
    unittest.main()
