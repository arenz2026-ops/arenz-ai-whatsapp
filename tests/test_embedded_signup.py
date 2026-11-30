import os, unittest
from unittest.mock import Mock, patch

os.environ.setdefault("VERIFY_TOKEN", "test-verify-token")
os.environ.setdefault("WHATSAPP_TOKEN", "test-whatsapp-token")
os.environ.setdefault("PHONE_NUMBER_ID", "123456")
os.environ.setdefault("APP_SECRET", "test-app-secret")
import app
import embedded_signup as es


def resp(ok=True, payload=None):
    r = Mock(); r.ok = ok; r.json.return_value = payload or {}; r.raise_for_status = Mock(); return r


class EmbeddedSignupTests(unittest.TestCase):
    def setUp(self):
        es._CACHE.update(at=None, row=None)
        self.client = app.app.test_client()
        self.env = patch.dict(os.environ, {"SUPABASE_URL": "https://db.example", "SUPABASE_KEY": "k"})
        self.env.start()

    def tearDown(self):
        self.env.stop(); es._CACHE.update(at=None, row=None)

    def test_page_embeds_app_and_config_ids(self):
        body = self.client.get("/conectar-whatsapp").get_data(as_text=True)
        self.assertIn(es.META_APP_ID, body); self.assertIn(es.ES_CONFIG_ID, body)
        self.assertIn('version: "v5"', body)

    @patch("embedded_signup.requests.post")
    @patch("embedded_signup.requests.get")
    def test_valid_signup_subscribes_and_stores(self, get, post):
        get.side_effect = [resp(payload={"access_token": "biz-token"}),
                           resp(payload={"owner_business_info": {"id": es.ALLOWED_BUSINESS_ID}})]
        post.side_effect = [resp(), resp()]
        r = self.client.post("/conectar-whatsapp/callback", json={"code": "c", "waba_id": "w1", "phone_number_id": "p1"})
        self.assertEqual(r.status_code, 200)
        self.assertIn("/w1/subscribed_apps", post.call_args_list[0].args[0])
        stored = post.call_args_list[1].kwargs["json"]
        self.assertEqual((stored["phone_number_id"], stored["access_token"]), ("p1", "biz-token"))

    @patch("embedded_signup.requests.post")
    @patch("embedded_signup.requests.get")
    def test_foreign_business_is_refused(self, get, post):
        get.side_effect = [resp(payload={"access_token": "t"}), resp(payload={"owner_business_info": {"id": "999"}})]
        r = self.client.post("/conectar-whatsapp/callback", json={"code": "c", "waba_id": "w", "phone_number_id": "p"})
        self.assertEqual(r.status_code, 400); post.assert_not_called()

    def test_missing_code_rejected(self):
        r = self.client.post("/conectar-whatsapp/callback", json={"waba_id": "w"})
        self.assertEqual(r.status_code, 400)

    @patch("embedded_signup.requests.post")
    @patch("embedded_signup.requests.get")
    def test_ids_recovered_when_session_info_missing(self, get, post):
        get.side_effect = [resp(payload={"access_token": "t"}),
                           resp(payload={"data": {"granular_scopes": [{"scope": "whatsapp_business_management", "target_ids": ["w7"]}]}}),
                           resp(payload={"data": [{"id": "p7"}]}),
                           resp(payload={"owner_business_info": {"id": es.ALLOWED_BUSINESS_ID}})]
        post.side_effect = [resp(), resp()]
        r = self.client.post("/conectar-whatsapp/callback", json={"code": "c"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(post.call_args_list[1].kwargs["json"]["phone_number_id"], "p7")

    @patch("embedded_signup.requests.get")
    def test_stored_connection_overrides_env(self, get):
        get.return_value = resp(payload=[{"phone_number_id": "p9", "access_token": "t9", "waba_id": "w"}])
        self.assertEqual(es.active_credentials("env-t", "env-p"), ("t9", "p9"))

    @patch("embedded_signup.time.monotonic", return_value=5.0)
    @patch("embedded_signup.requests.get")
    def test_stored_connection_read_right_after_boot(self, get, _monotonic):
        get.return_value = resp(payload=[{"phone_number_id": "p9", "access_token": "t9", "waba_id": "w"}])
        self.assertEqual(es.active_credentials("env-t", "env-p"), ("t9", "p9"))

    def test_env_used_without_supabase(self):
        with patch.dict(os.environ, {"SUPABASE_URL": ""}):
            self.assertEqual(es.active_credentials("env-t", "env-p"), ("env-t", "env-p"))


if __name__ == "__main__":
    unittest.main()


class ActivateNumberTests(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, {"SUPABASE_URL": "https://db.example", "SUPABASE_KEY": "k"}); self.env.start()

    def tearDown(self):
        self.env.stop()

    @patch("embedded_signup.requests.post")
    @patch("embedded_signup.requests.get")
    def test_registers_owned_number(self, get, post):
        get.side_effect = [resp(payload={"data": [{"id": "p1"}]})]
        post.side_effect = [resp(), resp(), resp()]
        ok, _, pin = es.activate_owned_number("2121586058704568", "p1", "tok")
        self.assertTrue(ok); self.assertEqual(len(pin), 6)
        self.assertEqual(post.call_args_list[2].kwargs["json"]["phone_number_id"], "p1")

    @patch("embedded_signup.requests.post")
    @patch("embedded_signup.requests.get")
    def test_refuses_foreign_number(self, get, post):
        get.side_effect = [resp(payload={"data": [{"id": "other"}]})]
        ok, _, _ = es.activate_owned_number("2121586058704568", "p1", "tok")
        self.assertFalse(ok); post.assert_not_called()

    @patch("embedded_signup.requests.get")
    def test_refuses_other_waba(self, get):
        ok, _, _ = es.activate_owned_number("w-other", "p1", "tok")
        self.assertFalse(ok); get.assert_not_called()


class AdminRoutesTests(unittest.TestCase):
    """Las rutas /admin de este módulo no hacen nada sin la clave: ni llaman a Meta ni leen el token."""
    CLAVE = "clave-ficticia-de-prueba-1234567890"
    RUTAS = (("post", "/admin/activar-numero"), ("get", "/admin/diagnostico-token"), ("head", "/admin/diagnostico-token"))

    def setUp(self):
        self.client = app.app.test_client()
        self.activate, self.token, self.get, self.post = (
            self.mocked(name) for name in ("activate_owned_number", "server_token", "requests.get", "requests.post"))

    def mocked(self, name):
        patcher = patch(f"embedded_signup.{name}")
        self.addCleanup(patcher.stop)
        return patcher.start()

    def call(self, method, path, configured, headers=None):
        body = {"json": {"waba_id": "w", "phone_number_id": "p"}} if method == "post" else {}
        with patch.dict(os.environ):
            os.environ.pop("ADMIN_TOKEN", None)
            if configured is not None:
                os.environ["ADMIN_TOKEN"] = configured
            return getattr(self.client, method)(path, headers=headers or {}, **body)

    def assert_closed(self, r):
        self.assertEqual(r.status_code, 401)
        self.assertNotIn("pin", r.get_data(as_text=True))
        for hook in (self.activate, self.token, self.get, self.post):
            hook.assert_not_called()

    def test_closed_without_the_right_token(self):
        for method, path in self.RUTAS:
            for headers in ({}, {"X-Admin-Token": ""}, {"X-Admin-Token": "otra"}, {"X-Admin-Token": self.CLAVE[:-1]},
                            {"X-Admin-Token": self.CLAVE + "x"}, {"X-Admin-Token": "clave-con-tilde-\xe1"},
                            {"X-Cron-Token": self.CLAVE}, {"Authorization": "Bearer " + self.CLAVE}):
                with self.subTest(path=path, method=method, headers=headers):
                    self.assert_closed(self.call(method, path, self.CLAVE, headers))

    def test_closed_when_not_configured(self):
        for method, path in self.RUTAS:
            for configured in (None, "", "   "):
                for headers in ({}, {"X-Admin-Token": ""}, {"X-Admin-Token": "   "}, {"X-Admin-Token": "None"}):
                    with self.subTest(path=path, method=method, configured=configured, headers=headers):
                        self.assert_closed(self.call(method, path, configured, headers))

    def test_token_in_the_url_does_not_open(self):
        for name in ("X-Admin-Token", "ADMIN_TOKEN", "token"):
            self.assert_closed(self.call("post", f"/admin/activar-numero?{name}={self.CLAVE}", self.CLAVE))
            self.assert_closed(self.call("get", f"/admin/diagnostico-token?{name}={self.CLAVE}", self.CLAVE))

    def test_activate_works_with_the_token(self):
        self.activate.return_value = (True, "listo", "000000")
        for configured in (self.CLAVE, f" {self.CLAVE}\n"):  # en Render es fácil pegar un espacio de más
            r = self.call("post", "/admin/activar-numero", configured, {"X-Admin-Token": self.CLAVE})
            self.assertEqual((r.status_code, r.get_json()["ok"]), (200, True))
        self.assertEqual(self.activate.call_count, 2)

    def test_diagnostics_works_with_the_token(self):
        self.token.return_value = "EAAficticio"
        self.get.return_value = resp(payload={"data": {"is_valid": True}, "id": "1", "name": "x"})
        r = self.call("get", "/admin/diagnostico-token", self.CLAVE, {"X-Admin-Token": self.CLAVE})
        self.assertEqual((r.status_code, r.get_json()["is_valid"]), (200, True))

    def test_every_admin_route_of_this_module_is_closed(self):
        rules = [r for r in app.app.url_map.iter_rules()
                 if r.endpoint.startswith("embedded_signup.") and r.rule.startswith("/admin")]
        self.assertGreaterEqual(len(rules), 2)
        for rule in rules:
            for method in rule.methods - {"OPTIONS"}:
                with self.subTest(rule=rule.rule, method=method):
                    self.assert_closed(self.call(method.lower(), rule.rule, self.CLAVE))

    def test_public_connect_page_stays_open(self):
        self.assertEqual(self.call("get", "/conectar-whatsapp", None).status_code, 200)


class CleanTokenTests(unittest.TestCase):
    def test_strips_paste_damage(self):
        for raw in (' EAAx\n', '"EAAx"', "Bearer EAAx", "EAA\nx"):
            self.assertEqual(es.clean_token(raw), "EAAx")
