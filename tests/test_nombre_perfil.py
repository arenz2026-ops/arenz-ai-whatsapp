"""Nombre de perfil de WhatsApp (push name) para la ficha del CRM CREENZIA."""
import os
import pathlib
import unittest
from datetime import datetime, timezone
from unittest import mock

import requests

for nombre, valor in (("VERIFY_TOKEN", "verify"), ("WHATSAPP_TOKEN", "wa"), ("PHONE_NUMBER_ID", "123"), ("APP_SECRET", "secret")):
    os.environ.setdefault(nombre, valor)

import app  # noqa: E402

AHORA = datetime(2026, 12, 6, 17, 0, tzinfo=timezone.utc)
SQL = (pathlib.Path(__file__).resolve().parents[1] / "sql" / "nombre_perfil_whatsapp.sql").read_text(encoding="utf-8")


def webhook(contacts, messages):
    return {"object": "whatsapp_business_account",
            "entry": [{"changes": [{"value": {"contacts": contacts, "messages": messages}}]}]}


class Memoria:
    url, headers = "https://x.supabase.co", {"apikey": "k"}


class FilasTest(unittest.TestCase):
    def test_toma_el_nombre_de_perfil(self):
        data = webhook([{"wa_id": "51900000001", "profile": {"name": "  Prueba   Nombre "}}],
                       [{"from": "51900000001", "id": "wamid.1", "type": "text", "text": {"body": "Hola"}}])
        self.assertEqual(app.whatsapp_profile_rows(data, AHORA),
                         [{"phone": "51900000001", "profile_name": "Prueba Nombre", "last_seen_at": AHORA.isoformat()}])

    def test_sin_wa_id_usa_el_remitente_unico(self):
        data = webhook([{"profile": {"name": "Sara Jiménez"}}], [{"from": "51931894383", "id": "wamid.2"}])
        self.assertEqual(app.whatsapp_profile_rows(data, AHORA)[0]["phone"], "51931894383")

    def test_ignora_lo_que_no_es_un_nombre(self):
        for data in (webhook([{"wa_id": "519", "profile": {}}], []), webhook([{"wa_id": "519", "profile": {"name": "   "}}], []),
                     webhook([], [{"from": "519", "id": "x"}]), {"object": "page"}, None, {"object": "whatsapp_business_account", "entry": [None]}):
            self.assertEqual(app.whatsapp_profile_rows(data, AHORA), [])

    def test_un_estado_de_entrega_no_trae_nombre(self):
        data = {"object": "whatsapp_business_account", "entry": [{"changes": [{"value": {"statuses": [{"id": "wamid.3"}]}}]}]}
        self.assertEqual(app.whatsapp_profile_rows(data), [])


class GuardadoTest(unittest.TestCase):
    DATA = webhook([{"wa_id": "51900000001", "profile": {"name": "Prueba Nombre"}}], [{"from": "51900000001", "id": "wamid.1"}])

    def test_upsert_por_telefono(self):
        with mock.patch.object(app.requests, "post") as post:
            self.assertTrue(app.record_whatsapp_profiles(Memoria(), self.DATA))
        url = post.call_args.args[0]
        self.assertTrue(url.endswith("/rest/v1/crm_whatsapp_profiles?on_conflict=phone"))
        self.assertIn("merge-duplicates", post.call_args.kwargs["headers"]["Prefer"])
        self.assertEqual(post.call_args.kwargs["json"][0]["profile_name"], "Prueba Nombre")

    def test_una_falla_no_frena_la_respuesta(self):
        with mock.patch.object(app.requests, "post", side_effect=requests.ConnectionError()):
            self.assertFalse(app.record_whatsapp_profiles(Memoria(), self.DATA))
        with mock.patch.object(app.requests, "post") as post:
            self.assertFalse(app.record_whatsapp_profiles(None, self.DATA))
            post.assert_not_called()


class MigracionTest(unittest.TestCase):
    def test_nunca_pisa_un_nombre_puesto(self):
        self.assertIn("coalesce(btrim(full_name), '') = ''", SQL)

    def test_origenes(self):
        self.assertIn("check (full_name_source in ('whatsapp_profile', 'chat', 'manual'))", SQL)

    def test_respaldo_antes_de_tocar(self):
        self.assertLess(SQL.index("crm_leads_backup_20261206"), SQL.index("set full_name_source = 'manual'"))


if __name__ == "__main__":
    unittest.main()
