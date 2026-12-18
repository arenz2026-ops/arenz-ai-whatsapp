"""OpenAI sin crédito (15/12/2026): lectura del mensaje, respuestas de respaldo y revisión de fotos pasan a Claude."""
import json
import os
import unittest
from unittest import mock

for nombre, valor in (("VERIFY_TOKEN", "verify"), ("WHATSAPP_TOKEN", "wa"), ("PHONE_NUMBER_ID", "123"), ("APP_SECRET", "secret")):
    os.environ.setdefault(nombre, valor)

import app  # noqa: E402
import trello_photos  # noqa: E402


class R:
    def __init__(self, status, body):
        self.status_code, self.body = status, body

    def raise_for_status(self):
        if self.status_code >= 400:
            raise app.requests.HTTPError(response=self)

    def json(self):
        return self.body


SIN_CREDITO = R(429, {"error": {"code": "credit_balance_exhausted"}})


def claude(texto):
    return R(200, {"content": [{"type": "text", "text": texto}], "usage": {"input_tokens": 10, "output_tokens": 5}})


ESQUEMA = {"type": "object", "properties": {"district": {"type": ["string", "null"]}}, "required": ["district"],
           "additionalProperties": False}
PEDIDO = {"model": "gpt-4.1", "instructions": "extrae", "input": [{"role": "user", "content": "busco en Lince"}],
          "max_output_tokens": 300, "text": {"format": {"type": "json_schema", "name": "x", "strict": True, "schema": ESQUEMA}}}


class OpenAIaClaudeTest(unittest.TestCase):
    def test_sin_credito_responde_claude_con_la_forma_de_openai(self):
        with mock.patch.object(app, "OPENAI_API_KEY", "k"), mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "a"}), \
             mock.patch.object(app.requests, "post", side_effect=[SIN_CREDITO, claude('{"district": "Lince"}')]) as post:
            respuesta = app.post_openai_response(PEDIDO)
        respuesta.raise_for_status()
        self.assertEqual(json.loads(app.response_output_text(respuesta.json())), {"district": "Lince"})
        enviado = post.call_args.kwargs["json"]
        self.assertEqual(enviado["model"], "claude-haiku-5-5")
        self.assertEqual(enviado["system"], "extrae")
        self.assertEqual(enviado["output_config"]["format"]["schema"], ESQUEMA)
        self.assertEqual(enviado["messages"], [{"role": "user", "content": "busco en Lince"}])

    def test_si_claude_rechaza_el_esquema_lo_pide_en_las_instrucciones(self):
        with mock.patch.object(app, "OPENAI_API_KEY", "k"), mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "a"}), \
             mock.patch.object(app.requests, "post", side_effect=[SIN_CREDITO, R(400, {}), claude('Aquí: {"district": null}')]) as post:
            respuesta = app.post_openai_response(PEDIDO)
        self.assertEqual(json.loads(app.response_output_text(respuesta.json())), {"district": None})
        self.assertNotIn("output_config", post.call_args.kwargs["json"])
        self.assertIn("esquema", post.call_args.kwargs["json"]["system"])

    def test_sin_ninguna_ia_falla_como_antes(self):
        with mock.patch.object(app, "OPENAI_API_KEY", "k"), mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": ""}), \
             mock.patch.object(app.requests, "post", return_value=SIN_CREDITO):
            self.assertEqual(app.post_openai_response(PEDIDO).status_code, 429)

    def test_respuesta_de_respaldo_con_claude(self):
        with mock.patch.object(app, "OPENAI_API_KEY", ""), mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "a"}), \
             mock.patch.object(app.requests, "post", return_value=claude("¿En qué distrito buscas?")):
            self.assertEqual(app.generate_ai_reply("51999", "hola", "base"), "¿En qué distrito buscas?")

    def test_revision_de_fotos_con_claude(self):
        http = mock.Mock()
        http.post.side_effect = [SIN_CREDITO, claude('{"categoria": "foto", "motivo": "sala"}')]
        revisor = trello_photos.ImageReviewer("k", session=http)
        with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "a"}):
            self.assertEqual(trello_photos.review_photo(revisor, b"jpeg"), ("foto", True))
        imagen = http.post.call_args.kwargs["json"]["messages"][0]["content"][0]
        self.assertEqual(imagen["type"], "image")

    def test_foto_sin_ninguna_ia_queda_retenida(self):
        http = mock.Mock()
        http.post.return_value = SIN_CREDITO
        with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": ""}):
            self.assertEqual(trello_photos.review_photo(trello_photos.ImageReviewer("k", session=http), b"j"),
                             ("revisar", False))


if __name__ == "__main__":
    unittest.main()
