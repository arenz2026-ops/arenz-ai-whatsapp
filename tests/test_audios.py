"""Pruebas de la fase 7 del agente IA: audios transcritos (audios.py, TRANSCRIBIR_AUDIOS).

Nada sale a la red: la Graph API y la transcripción son dobles. Los teléfonos y textos son inventados.
"""
import os
import unittest
from unittest import mock

os.environ.setdefault("VERIFY_TOKEN", "t"); os.environ.setdefault("WHATSAPP_TOKEN", "t")
os.environ.setdefault("PHONE_NUMBER_ID", "1"); os.environ.setdefault("APP_SECRET", "s")

import requests  # noqa: E402

import app  # noqa: E402
import audios  # noqa: E402
from test_rafagas import Escena, SupabaseConCierres  # noqa: E402

AUDIO = {"type": "audio", "audio": {"id": "media-prueba-1", "mime_type": "audio/ogg; codecs=opus", "voice": True}}
DICHO = "Hola, busco un depa en Surco de 2 dormitorios"


class Respuesta:
    def __init__(self, json=None, content=b"", status=200):
        self._json, self.content, self.status_code = json, content, status

    def json(self):
        if isinstance(self._json, Exception):
            raise self._json
        return self._json

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"{self.status_code}")


class HTTPFalso:
    """Graph API (dos GET) y transcripción (un POST)."""

    def __init__(self, meta=None, archivo=b"OggS-audio", transcripcion=None, status_post=200):
        self.meta = {"url": "https://lookaside.prueba/audio", "mime_type": "audio/ogg; codecs=opus", "file_size": 2048,
                     **(meta or {})}
        self.archivo, self.status_post = archivo, status_post
        self.transcripcion = {"text": f"  {DICHO}  "} if transcripcion is None else transcripcion
        self.gets, self.posts = [], []

    def get(self, url, headers=None, timeout=None):
        self.gets.append((url, headers, timeout))
        if url.startswith(audios.GRAPH):
            return Respuesta(json=self.meta)
        return Respuesta(content=self.archivo)

    def post(self, url, headers=None, timeout=None, files=None, data=None):
        self.posts.append({"url": url, "headers": headers, "files": files, "data": data})
        return Respuesta(json=self.transcripcion, status=self.status_post)


# =============================================================================== el módulo
class ModuloTest(unittest.TestCase):
    def test_interruptor_y_modelo(self):
        with mock.patch.dict(os.environ, {"TRANSCRIBIR_AUDIOS": "", "AUDIOS_MODELO": ""}):
            self.assertFalse(audios.activos())
            self.assertEqual(audios.modelo(), "gpt-4o-mini-transcribe")
        with mock.patch.dict(os.environ, {"TRANSCRIBIR_AUDIOS": " On ", "AUDIOS_MODELO": "whisper-1"}):
            self.assertTrue(audios.activos())
            self.assertEqual(audios.modelo(), "whisper-1")

    def test_id_y_formato(self):
        self.assertEqual(audios.media_id(AUDIO), "media-prueba-1")
        for malo in ({}, {"audio": {}}, {"audio": {"id": ""}}, {"audio": "x"}, None):
            self.assertIsNone(audios.media_id(malo))
        self.assertEqual(audios.extension("audio/ogg; codecs=opus"), "ogg")
        self.assertEqual(audios.extension("audio/mpeg"), "mp3")
        self.assertIsNone(audios.extension("audio/amr"))
        self.assertIsNone(audios.extension(None))

    def test_baja_el_audio_en_dos_pasos_con_el_token(self):
        http = HTTPFalso()
        contenido, mime = audios.descargar("media-prueba-1", "tok", "v26.0", http)
        self.assertEqual((contenido, mime), (b"OggS-audio", "audio/ogg; codecs=opus"))
        self.assertEqual([g[0] for g in http.gets], [f"{audios.GRAPH}/v26.0/media-prueba-1", "https://lookaside.prueba/audio"])
        self.assertTrue(all(g[1] == {"Authorization": "Bearer tok"} and g[2] == audios.LIMITE_SEGUNDOS for g in http.gets))

    def test_lo_que_no_se_baja(self):
        casos = {"sin_url": HTTPFalso(meta={"url": None}), "muy_grande": HTTPFalso(meta={"file_size": audios.MAX_BYTES + 1}),
                 "formato": HTTPFalso(meta={"mime_type": "audio/amr"}), "vacio": HTTPFalso(archivo=b"")}
        casos["http"] = HTTPFalso(meta={"url": "http://lookaside.prueba/audio"})
        for motivo, http in casos.items():
            with self.assertRaises(audios.SinTranscripcion, msg=motivo) as error:
                audios.descargar("m", "tok", "v26.0", http)
            self.assertEqual(error.exception.motivo, "sin_url" if motivo == "http" else motivo)
        grande = HTTPFalso(meta={"file_size": None}, archivo=b"x" * (audios.MAX_BYTES + 1))
        with self.assertRaises(audios.SinTranscripcion):
            audios.descargar("m", "tok", "v26.0", grande)

    def test_transcribe_en_espanol_con_la_clave(self):
        http = HTTPFalso()
        self.assertEqual(audios.transcribir(b"OggS", "audio/ogg; codecs=opus", "clave", "gpt-4o-mini-transcribe", http), DICHO)
        enviado = http.posts[0]
        self.assertEqual(enviado["url"], audios.TRANSCRIPCIONES)
        self.assertEqual(enviado["headers"], {"Authorization": "Bearer clave"})
        self.assertEqual(enviado["files"]["file"], ("audio.ogg", b"OggS", "audio/ogg"))
        self.assertEqual(enviado["data"], {"model": "gpt-4o-mini-transcribe", "language": "es", "response_format": "json"})

    def test_transcripciones_que_no_sirven(self):
        with self.assertRaises(audios.SinTranscripcion):
            audios.transcribir(b"x", "audio/ogg", "", http=HTTPFalso())
        for respuesta, motivo in (({"text": "   "}, "vacio"), ({}, "vacio"), (ValueError("no es json"), "respuesta")):
            with self.assertRaises(audios.SinTranscripcion) as error:
                audios.transcribir(b"x", "audio/ogg", "k", http=HTTPFalso(transcripcion=respuesta))
            self.assertEqual(error.exception.motivo, motivo)
        largo = audios.transcribir(b"x", "audio/ogg", "k", http=HTTPFalso(transcripcion={"text": "a " * 2000}))
        self.assertEqual(len(largo), audios.MAX_TEXTO)

    def test_texto_del_audio_nunca_lanza(self):
        self.assertEqual(audios.texto_del_audio(AUDIO, "tok", "v26.0", "k", HTTPFalso()), (DICHO, None))
        self.assertEqual(audios.texto_del_audio({"type": "audio"}, "tok", "v26.0", "k", HTTPFalso()), (None, "sin_id"))
        self.assertEqual(audios.texto_del_audio(AUDIO, "", "v26.0", "k", HTTPFalso()), (None, "sin_token"))
        self.assertEqual(audios.texto_del_audio(AUDIO, "tok", "v26.0", "k", HTTPFalso(status_post=500)), (None, "HTTPError"))
        roto = HTTPFalso()
        roto.get = mock.Mock(side_effect=requests.ConnectionError("sin red"))
        self.assertEqual(audios.texto_del_audio(AUDIO, "tok", "v26.0", "k", roto), (None, "ConnectionError"))


# =============================================================================== por /webhook
class GuardadoDeAvisos:
    def __init__(self):
        self.filas = []

    def __call__(self, memory, phone, key, direction, content):
        self.filas.append((key, direction, content))
        return True


class WebhookTest(unittest.TestCase):
    def escena(self, transcripcion=(DICHO, None), activos="on", agrupar="off", **kwargs):
        self.texto_del_audio = mock.Mock(return_value=transcripcion)
        self.avisos = GuardadoDeAvisos()
        parches = [mock.patch.object(audios, "texto_del_audio", self.texto_del_audio),
                   mock.patch.object(app, "save_message_once", self.avisos)]
        for parche in parches:
            parche.start()
            self.addCleanup(parche.stop)
        return Escena(agrupar=agrupar, entorno={"TRANSCRIBIR_AUDIOS": activos}, **kwargs)

    def test_el_audio_se_atiende_como_texto_y_queda_con_el_microfono(self):
        e = self.escena()
        [(mid, codigo, _)] = e.escribir(AUDIO)
        self.assertEqual(codigo, 200)
        self.assertEqual(len(e.supabase.commits), 1)
        commit = e.supabase.commits[0]
        self.assertEqual(commit["p_inbound"]["content"], audios.MARCA + DICHO)
        self.assertEqual(len(e.al_cliente()), 1)
        self.assertNotIn(app.UNREADABLE_REPLY, e.al_cliente()[0])
        uso = commit["p_inbound"]["extraction"].get("_uso_openai", [])
        self.assertIn("audio", [u["tipo"] for u in uso])
        # Se transcribe después de reclamar el mensaje: un reintento de Meta no se paga dos veces.
        self.assertEqual(e.supabase.reclamados, [mid])
        self.assertEqual(self.texto_del_audio.call_count, 1)

    def test_si_no_se_transcribe_pide_que_lo_escriba_como_hoy(self):
        e = self.escena(transcripcion=(None, "formato"))
        [(mid, codigo, _)] = e.escribir(AUDIO)
        self.assertEqual(codigo, 200)
        self.assertEqual(e.supabase.commits, [])
        self.assertEqual(len(e.al_cliente()), 1)
        self.assertIn(app.UNREADABLE_REPLY, e.al_cliente()[0])
        self.assertIn((f"in:{mid}", "inbound", "[El cliente envió un audio]"), self.avisos.filas)
        self.assertEqual(e.supabase.reclamados, [mid])           # el aviso usa el mismo reclamo
        self.assertIn((mid, f"token-{mid}"), e.supabase.terminados)

    def test_apagado_el_audio_sigue_como_hoy(self):
        e = self.escena(activos="off")
        e.escribir(AUDIO)
        self.texto_del_audio.assert_not_called()
        self.assertEqual(e.supabase.commits, [])
        self.assertIn(app.UNREADABLE_REPLY, e.al_cliente()[0])

    def test_con_el_bot_pausado_se_guarda_la_transcripcion(self):
        e = self.escena(pausado=(True,))
        [(mid, _, _)] = e.escribir(AUDIO)
        self.assertEqual(e.al_cliente(), [])
        self.assertEqual(e.pausados, [(mid, audios.MARCA + DICHO)])

    def test_en_una_rafaga_el_audio_se_junta_con_el_texto(self):
        e = self.escena(agrupar="on")
        e.escribir("Hola", AUDIO)
        self.assertEqual(len(e.supabase.commits), 1)
        self.assertEqual(e.supabase.commits[0]["p_inbound"]["content"], f"Hola\n{audios.MARCA}{DICHO}")
        self.assertEqual(len(e.al_cliente()), 1)

    def test_el_costo_del_audio_absorbido_queda_en_el_turno_que_responde(self):
        e = self.escena(agrupar="on")
        e.escribir(AUDIO, "¿tiene cochera?")
        self.assertEqual(len(e.supabase.commits), 1)
        commit = e.supabase.commits[0]
        self.assertEqual(commit["p_inbound"]["content"], f"{audios.MARCA}{DICHO}\n¿tiene cochera?")
        uso = commit["p_inbound"]["extraction"].get("_uso_openai", [])
        self.assertEqual([u["tipo"] for u in uso].count("audio"), 1)

    def test_si_falla_el_guardado_del_aviso_meta_reintenta(self):
        e = self.escena(transcripcion=(None, "vacio"), supabase=SupabaseConCierres())
        with mock.patch.object(app, "save_message_once", side_effect=requests.ConnectionError("supabase caído")):
            [(mid, codigo, _)] = e.escribir(AUDIO)
        self.assertEqual(codigo, 500)
        self.assertIn(mid, [m for m, _, _ in e.supabase.fallidos])
        self.assertEqual(e.al_cliente(), [])


if __name__ == "__main__":
    unittest.main()
