"""El cliente que llega de un anuncio de Meta recibe la ficha de esa unidad (01/12, anuncios del Universo)."""
import os
import unittest
from unittest import mock

os.environ.setdefault("VERIFY_TOKEN", "t"); os.environ.setdefault("WHATSAPP_TOKEN", "t")
os.environ.setdefault("PHONE_NUMBER_ID", "1"); os.environ.setdefault("APP_SECRET", "s")

import app  # noqa: E402
import banco_conversaciones as banco  # noqa: E402


class AdUnitTest(unittest.TestCase):
    def test_lee_distrito_dormitorios_y_metraje_del_anuncio(self):
        store = mock.Mock()
        store.ad_unit.return_value = {"public_reference": "C2-D5ACE8F77103"}
        for anuncio in (banco.ANUNCIO_UNIVERSO, banco.ANUNCIO_UNIVERSO_2):
            self.assertEqual(app.ad_unit_row(store, anuncio), {"public_reference": "C2-D5ACE8F77103"})
            store.ad_unit.assert_called_with("Chorrillos", 3, 72.9)

    def test_sin_anuncio_o_sin_datos_no_consulta(self):
        store = mock.Mock()
        self.assertIsNone(app.ad_unit_row(store, None))
        self.assertIsNone(app.ad_unit_row(store, {"source_id": "1", "body": "Depas en Chorrillos desde 2 dormitorios"}))
        store.ad_unit.assert_not_called()

    def test_supabase_caido_sigue_la_conversacion_normal(self):
        store = mock.Mock()
        store.ad_unit.side_effect = app.requests.ConnectionError
        self.assertIsNone(app.ad_unit_row(store, banco.ANUNCIO_UNIVERSO))

    def test_consulta_una_sola_unidad_activa(self):
        store = app.InventoryStore("https://x.supabase.co", "k")
        with mock.patch.object(app.requests, "get") as get:
            get.return_value.json.return_value = [{"public_reference": "A"}, {"public_reference": "B"}]
            self.assertIsNone(store.ad_unit("Chorrillos", 3, 72.9), "dos coincidencias: no se adivina")
            params = get.call_args.kwargs["params"]
        self.assertEqual((params["bedrooms"], params["lifecycle_state"]), ("eq.3", "eq.active_confirmed"))
        self.assertEqual(params["and"], "(area_m2.gte.72.85,area_m2.lte.72.95)")

    def test_anuncio_sin_metraje_por_precio(self):
        """07/12: "3D en Chorrillos a S/ 285,000" sin metraje; con el precio exacto basta (si es única)."""
        store = mock.Mock()
        store.ad_unit_by_price.return_value = {"public_reference": "C2-D5ACE8F77103"}
        self.assertEqual(app.ad_unit_row(store, banco.ANUNCIO_SIN_METRAJE), {"public_reference": "C2-D5ACE8F77103"})
        store.ad_unit_by_price.assert_called_with("Chorrillos", 3, 285000.0)
        store.ad_unit.assert_not_called()

    def test_anuncio_sin_metraje_ni_precio_unico_usa_la_campana(self):
        inventario = banco.InventarioFalso()
        with mock.patch.object(banco.InventarioFalso, "campanas", frozenset({"C2-D5ACE8F77103"})):
            fila = app.ad_unit_row(inventario, banco.ANUNCIO_SIN_METRAJE)
        self.assertEqual(fila["public_reference"], "C2-D5ACE8F77103")
        self.assertIsNone(app.ad_unit_row(inventario, banco.ANUNCIO_SIN_METRAJE), "sin campaña activa no se adivina")

    def test_un_anuncio_que_no_se_resuelve_no_bloquea_a_los_demas(self):
        """07/12: el anuncio nuevo sin metraje hacía que el texto prellenado tampoco reconociera el anuncio anterior."""
        inventario = banco.InventarioFalso()
        with mock.patch.object(banco.InventarioFalso, "recent_ads", return_value=[banco.ANUNCIO_SIN_METRAJE, banco.ANUNCIO_UNIVERSO]):
            fila = app.ad_unit_from_text(inventario, "Hola, vengo del anuncio del depa de 3 dormitorios en Chorrillos")
        self.assertEqual(fila["public_reference"], "C2-D5ACE8F77103")

    def test_el_webhook_pasa_el_anuncio(self):
        mensaje = {"id": "wamid-1", "from": banco.TELEFONO, "type": "text", "text": {"body": "Hola, vengo del anuncio"},
                   "referral": banco.ANUNCIO_UNIVERSO}
        memoria = mock.Mock()
        memoria.claim_work.return_value = ("claimed", "token")
        memoria.load_session.return_value = None
        with mock.patch.object(app, "get_conversation_memory_store", return_value=memoria), \
                mock.patch.object(app, "crm_bot_paused", return_value=False), \
                mock.patch.object(app, "record_ad_referral"), \
                mock.patch.object(app, "plan_turn", side_effect=RuntimeError("alto")) as plan, \
                mock.patch.object(app, "valid_meta_signature", return_value=True):
            app.app.test_client().post("/webhook", json={"object": "whatsapp_business_account",
                                                         "entry": [{"changes": [{"value": {"messages": [mensaje]}}]}]})
        self.assertEqual(plan.call_args.kwargs["referral"], banco.ANUNCIO_UNIVERSO)


if __name__ == "__main__":
    unittest.main()
