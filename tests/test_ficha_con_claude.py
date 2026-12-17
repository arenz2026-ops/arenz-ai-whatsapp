"""Ficha comercial con Claude cuando OpenAI falla (cuenta sin crédito desde el 15/12/2026)."""
import os
import unittest
from unittest import mock

for nombre, valor in (("VERIFY_TOKEN", "verify"), ("WHATSAPP_TOKEN", "wa"), ("PHONE_NUMBER_ID", "123"), ("APP_SECRET", "secret")):
    os.environ.setdefault(nombre, valor)

import app  # noqa: E402


class R:
    def __init__(self, status, body):
        self.status_code, self.body = status, body

    def raise_for_status(self):
        if self.status_code >= 400:
            raise app.requests.HTTPError(response=self)

    def json(self):
        return self.body


SIN_CREDITO = R(429, {"error": {"code": "credit_balance_exhausted"}})
CLAUDE_OK = R(200, {"content": [{"type": "text", "text": "📍 UBICACIÓN\n📍 Av. Ingenieros 943"}], "stop_reason": "end_turn"})


class FichaConClaudeTest(unittest.TestCase):
    def test_si_openai_no_tiene_credito_escribe_claude(self):
        with mock.patch.object(app, "OPENAI_API_KEY", "k"), mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "a"}), \
             mock.patch.object(app, "post_openai_response", return_value=SIN_CREDITO), \
             mock.patch.object(app.requests, "post", return_value=CLAUDE_OK) as post:
            texto = app.ai_text("reglas", "tarjeta", 1000)
        self.assertIn("Av. Ingenieros 943", texto)
        enviado = post.call_args.kwargs["json"]
        self.assertEqual(enviado["model"], "claude-haiku-5-5")
        self.assertEqual(enviado["system"], "reglas")
        self.assertEqual(post.call_args.kwargs["headers"]["x-api-key"], "a")

    def test_si_haiku_falla_usa_sonnet(self):
        with mock.patch.object(app, "OPENAI_API_KEY", ""), mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "a"}), \
             mock.patch.object(app.requests, "post", side_effect=[R(529, {}), CLAUDE_OK]) as post:
            self.assertIn("UBICACIÓN", app.ai_text("r", "c", 100))
        self.assertEqual(post.call_args.kwargs["json"]["model"], "claude-sonnet-5-5")

    def test_sin_ninguna_ia_la_ficha_sale_con_los_datos_fijos(self):
        with mock.patch.object(app, "OPENAI_API_KEY", ""), mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": ""}):
            self.assertIsNone(app.ai_text("r", "c", 100))

    def test_openai_con_credito_sigue_igual(self):
        ok = R(200, {"output": [{"type": "message", "content": [{"type": "output_text", "text": "texto openai"}]}]})
        with mock.patch.object(app, "OPENAI_API_KEY", "k"), mock.patch.object(app, "post_openai_response", return_value=ok), \
             mock.patch.object(app.requests, "post") as post:
            self.assertEqual(app.ai_text("r", "c", 100), "texto openai")
        post.assert_not_called()


if __name__ == "__main__":
    unittest.main()
