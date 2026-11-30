import os, unittest

os.environ.setdefault("VERIFY_TOKEN", "test-verify-token")
os.environ.setdefault("WHATSAPP_TOKEN", "test-whatsapp-token")
os.environ.setdefault("PHONE_NUMBER_ID", "123456")
os.environ.setdefault("APP_SECRET", "test-app-secret")
import app


class MarcaWebTests(unittest.TestCase):
    def test_portada_solo_muestra_la_marca_comercial(self):
        # El texto fijo es lo que ve el cliente aunque el entorno cambie la marca del bot.
        r = app.app.test_client().get("/")
        body = r.get_data(as_text=True)
        self.assertEqual(r.status_code, 200)
        self.assertIn("<title>CREENZIA Inversiones | Servicios Inmobiliarios</title>", body)
        self.assertIn("<h1>CREENZIA Inversiones</h1>", body)
        self.assertNotIn("arenz", body.lower())
        self.assertIn('href="/privacy"', body)


if __name__ == "__main__":
    unittest.main()
