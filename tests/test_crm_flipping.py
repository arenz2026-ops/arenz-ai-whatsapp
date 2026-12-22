"""Conexión del embudo de propietarios con el flipping de MI MINA (sql/crm_flipping.sql y crm/index.html).

El SQL se probó contra la base en una transacción que se deshace (tests/sql/crm_flipping_pruebas.sql)."""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SQL = (ROOT / "sql" / "crm_flipping.sql").read_text(encoding="utf-8")
CRM = (ROOT / "crm" / "index.html").read_text(encoding="utf-8")


class FlippingTest(unittest.TestCase):
    def test_solo_agrega(self):
        cuerpo = "\n".join(l for l in SQL.splitlines() if not l.lstrip().startswith("--"))
        self.assertNotRegex(cuerpo, r"(?i)\b(alter|drop)\s+table\s+(if exists\s+)?public\.crm_(owners|tasks|leads|owner_stages|owner_notes|owner_history)\b")
        self.assertNotRegex(cuerpo, r"(?i)\b(update|delete\s+from|truncate)\s+public\.crm_(owners|tasks|leads)\b")
        self.assertNotIn("agente_sombra", cuerpo)

    def test_rls_y_permisos(self):
        for t in ("crm_owner_flips", "crm_flip_access"):
            self.assertIn("alter table public.%s enable row level security" % t, SQL)
        self.assertIn("revoke all on public.crm_flip_access from public, anon, authenticated", SQL)
        self.assertIn("revoke insert, update, delete, truncate on public.crm_owner_flips from authenticated", SQL)
        self.assertEqual(SQL.count("security definer set search_path = ''") + SQL.count("security definer\nset search_path = ''"), 3)

    def test_sin_datos_personales(self):
        sel = re.search(r"select o\.id,(.*?)from public\.crm_owners", SQL, re.S).group(1)
        for campo in ("full_name", "phone", "address", "registry_number", "titleholders", "source_url", "source_note"):
            self.assertNotIn(campo, sel)

    def test_sin_claves_en_el_codigo(self):
        self.assertNotRegex(SQL, r"[0-9a-f]{64}")
        self.assertNotIn("service_role", SQL)

    def test_crm_muestra_codigo_y_tolera_fallo(self):
        self.assertIn('sb.from("crm_owner_flips").select("owner_id,flip_code,status")', CRM)
        self.assertIn("if (!fl.error)", CRM)
        self.assertIn("tags.push(flipTag(o))", CRM)


if __name__ == "__main__":
    unittest.main()
