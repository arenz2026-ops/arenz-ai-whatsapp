"""Audios del cliente (fase 7 del agente IA, docs/AGENTE_IA_PROPUESTA.md §5 y pregunta 10).

Hoy un audio recibe "Por ahora solo puedo leer mensajes de texto 🙏 ¿Me lo escribes, por favor?". Con
TRANSCRIBIR_AUDIOS=on el webhook baja el audio de WhatsApp (Graph API), lo transcribe con OpenAI (la misma
OPENAI_API_KEY de la v1; modelo AUDIOS_MODELO, por defecto gpt-4o-mini-transcribe, unos US$ 0.003 por minuto) y lo
atiende como si el cliente lo hubiera escrito: la v1 o el agente responden al texto. En el historial y en el CRM queda
con 🎤 delante, para que el asesor sepa que fue un audio.

Si algo falla (audio muy grande, formato que no se puede transcribir, error de red o transcripción vacía), queda como
hoy: se guarda el aviso del audio y se pide que lo escriba. Apagado por defecto: transcribir implica enviar la voz del
cliente a un proveedor (decisión de ARENZ).
"""
import os

import requests

MARCA = "🎤 "
MODELO = "gpt-4o-mini-transcribe"
MAX_BYTES = 3 * 1024 * 1024      # una nota de voz de WhatsApp (opus) pesa ~0.1 MB por minuto
MAX_TEXTO = 1500                 # caracteres de la transcripción que se atienden
LIMITE_SEGUNDOS = 15
GRAPH = "https://graph.facebook.com"
TRANSCRIPCIONES = "https://api.openai.com/v1/audio/transcriptions"
# Formatos que acepta la transcripción (WhatsApp manda casi siempre audio/ogg con opus).
EXTENSIONES = {"audio/ogg": "ogg", "audio/opus": "ogg", "audio/mpeg": "mp3", "audio/mp3": "mp3", "audio/mp4": "m4a",
               "audio/m4a": "m4a", "audio/x-m4a": "m4a", "audio/aac": "m4a", "audio/wav": "wav", "audio/x-wav": "wav",
               "audio/webm": "webm"}


class SinTranscripcion(Exception):
    """El audio no se pudo transcribir; `motivo` dice por qué (va a los registros, nunca al cliente)."""

    def __init__(self, motivo):
        super().__init__(motivo)
        self.motivo = motivo


def activos():
    return os.getenv("TRANSCRIBIR_AUDIOS", "off").strip().lower() == "on"


def modelo():
    return os.getenv("AUDIOS_MODELO", "").strip() or MODELO


def media_id(message):
    audio = message.get("audio") if isinstance(message, dict) else None
    identificador = audio.get("id") if isinstance(audio, dict) else None
    return identificador if isinstance(identificador, str) and identificador else None


def extension(mime):
    base = (mime or "").split(";")[0].strip().lower()
    return EXTENSIONES.get(base)


def descargar(identificador, token, version, http=requests):
    """(bytes, mime) del audio, en dos pasos como pide la Graph API: la URL del archivo y luego el archivo."""
    cabeceras = {"Authorization": f"Bearer {token}"}
    respuesta = http.get(f"{GRAPH}/{version}/{identificador}", headers=cabeceras, timeout=LIMITE_SEGUNDOS)
    respuesta.raise_for_status()
    datos = respuesta.json()
    url, mime = datos.get("url"), datos.get("mime_type") or ""
    tamano = datos.get("file_size")
    if not isinstance(url, str) or not url.startswith("https://"):
        raise SinTranscripcion("sin_url")
    if isinstance(tamano, int) and tamano > MAX_BYTES:
        raise SinTranscripcion("muy_grande")
    if not extension(mime):
        raise SinTranscripcion("formato")
    archivo = http.get(url, headers=cabeceras, timeout=LIMITE_SEGUNDOS)
    archivo.raise_for_status()
    contenido = archivo.content
    if not contenido:
        raise SinTranscripcion("vacio")
    if len(contenido) > MAX_BYTES:
        raise SinTranscripcion("muy_grande")
    return contenido, mime


def transcribir(contenido, mime, clave, modelo_=None, http=requests):
    """El texto del audio, en español, o SinTranscripcion."""
    if not clave:
        raise SinTranscripcion("sin_clave")
    nombre = f"audio.{extension(mime) or 'ogg'}"
    respuesta = http.post(TRANSCRIPCIONES, headers={"Authorization": f"Bearer {clave}"}, timeout=LIMITE_SEGUNDOS,
                          files={"file": (nombre, contenido, (mime or "audio/ogg").split(";")[0].strip())},
                          data={"model": modelo_ or modelo(), "language": "es", "response_format": "json"})
    respuesta.raise_for_status()
    try:
        texto = respuesta.json().get("text")
    except (ValueError, AttributeError):
        raise SinTranscripcion("respuesta") from None
    texto = " ".join(texto.split()) if isinstance(texto, str) else ""
    if not texto:
        raise SinTranscripcion("vacio")
    return texto[:MAX_TEXTO]


def texto_del_audio(message, token, version, clave, http=requests):
    """(texto o None, motivo o None). Nunca lanza: un audio que no se transcribe se atiende como hoy."""
    identificador = media_id(message)
    if not identificador:
        return None, "sin_id"
    if not token:
        return None, "sin_token"
    try:
        contenido, mime = descargar(identificador, token, version, http)
        return transcribir(contenido, mime, clave, http=http), None
    except SinTranscripcion as error:
        return None, error.motivo
    except (requests.RequestException, ValueError, TypeError, AttributeError) as error:
        return None, type(error).__name__
