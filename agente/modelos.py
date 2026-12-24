"""Adaptador delgado de modelos (docs/AGENTE_IA_PROPUESTA.md §2.10): OpenAI (Responses API) y Anthropic (Messages
API) con la misma interfaz, por HTTP con `requests`, como el resto de la app.

La conversación se pasa en un formato neutro y cada adaptador la traduce:

    {"rol": "usuario", "texto": "..."}
    {"rol": "asistente", "texto": "...", "llamadas": [{"id", "nombre", "argumentos"}], "crudo": [...], "proveedor": "..."}
    {"rol": "herramientas", "resultados": [{"id", "contenido", "error"}]}

`responder()` devuelve una Respuesta con el texto, las llamadas a herramientas, el uso de tokens y `turno`, el mensaje
del asistente que se agrega a la conversación para la ronda siguiente. `turno["crudo"]` guarda la salida del proveedor
tal cual: Anthropic exige recibir de vuelta, sin cambios, los bloques de razonamiento (thinking) de la ronda anterior.

Errores: ErrorDelModelo, con `reintentable`. El adaptador reintenta pocas veces y rápido (WhatsApp no espera); si
igual falla, el bucle de la fase 3 vuelve a la v1. Un rechazo del modelo o una salida cortada también son errores: una
respuesta a medias no se envía.

Las claves se leen del entorno (OPENAI_API_KEY, ANTHROPIC_API_KEY, en Render) y nunca se registran.
"""
import json
import logging
import os
import threading
import time
from dataclasses import dataclass, field

import requests

logger = logging.getLogger("arenz.agente")

ANTHROPIC_URL = "https://api.anthropic.com/v1/messages"
ANTHROPIC_VERSION = "2026-10-21"
# Respaldo del lado del servidor si Sonnet 5.5 rechaza una solicitud por sus clasificadores (Haiku 5.5 no lo tiene).
ANTHROPIC_RESPALDO_BETA = "server-side-fallback-2026-07-01"
OPENAI_URL = "https://api.openai.com/v1/responses"
REINTENTABLES = {408, 409, 429, 500, 502, 503, 504, 529}
INICIO_POR_EL_BOT = "[La conversación la inició el bot con el mensaje siguiente.]"
# Segundos mínimos para que valga la pena llamar (o reintentar) dentro del tope del turno.
MINIMO_POR_LLAMADA = 1.0
PRIMER_INTENTO = 9.0        # segundos: con el modelo listo, una llamada tarda de 3 a 6
CADA_CUANTO = 3 * 3600      # segundos sin uso tras los que se hace una llamada corta para mantenerlo listo
ESPERA_AL_PREPARAR = 60     # segundos: la primera llamada del día puede tardar; aquí nadie está esperando
_ultimo_uso = {}            # modelo -> time.monotonic() de su última respuesta en este proceso
_preparando = threading.Lock()

# US$ por millón de tokens, precios de lista a la fecha (a confirmar con la factura): entrada, entrada leída de caché,
# entrada escrita en caché (5 minutos) y salida.
PRECIOS = {
    "gpt-4.1-mini": {"entrada": 0.40, "cache_leida": 0.10, "cache_escrita": 0.40, "salida": 1.60},
    "claude-haiku-5-5": {"entrada": 0.10, "cache_leida": 0.01, "cache_escrita": 0.125, "salida": 0.50},
    "claude-sonnet-5-5": {"entrada": 2.00, "cache_leida": 0.10, "cache_escrita": 2.50, "salida": 10.00},
    "claude-opus-5-5": {"entrada": 4.00, "cache_leida": 0.20, "cache_escrita": 5.00, "salida": 20.00},
}
# Decisión de ARENZ (10/12): modelos de Anthropic. Haiku 5.5 responde; Sonnet 5.5 entra solo si Haiku falla o rechaza la
# solicitud (Haiku no tiene respaldo del lado del servidor). AGENTE_MODELO y AGENTE_MODELO_RESPALDO los cambian en
# Render; AGENTE_MODELO_RESPALDO vacío deja al agente sin respaldo (responde la v1).
MODELO_POR_DEFECTO = "claude-haiku-5-5"
RESPALDO_POR_DEFECTO = "claude-sonnet-5-5"


class ErrorDelModelo(Exception):
    def __init__(self, mensaje, estado=None, reintentable=False):
        super().__init__(mensaje)
        self.estado = estado
        self.reintentable = reintentable


@dataclass
class Respuesta:
    texto: str
    llamadas: list
    uso: dict
    turno: dict
    fin: str = "fin"          # fin | herramientas
    segundos: float = 0.0
    extra: dict = field(default_factory=dict)


def precios_de(modelo):
    """Los precios de PRECIOS para un modelo, también con el nombre fechado que devuelve el proveedor
    (gpt-4.1-mini-2025-04-14); None si no está en la tabla."""
    modelo = modelo or ""
    if modelo in PRECIOS:
        return PRECIOS[modelo]
    return next((precios for nombre, precios in PRECIOS.items() if modelo.startswith(nombre + "-")), None)


def costo(uso):
    """US$ de una llamada según PRECIOS; None si el modelo no está en la tabla."""
    precios = precios_de(uso.get("modelo"))
    if not precios:
        return None
    return sum((uso.get(clave) or 0) * precios[clave] for clave in precios) / 1_000_000


class Adaptador:
    LIMITE_DE_SALIDA = "max_tokens"
    proveedor = ""
    url = ""

    def __init__(self, modelo, clave, timeout=12, reintentos=1, espera=0.5, max_salida=4096, post=None,
                 dormir=time.sleep):
        self.modelo = modelo
        self.clave = clave
        self.timeout = timeout
        self.reintentos = reintentos
        self.espera = espera
        self.max_salida = max_salida
        self._post = post
        self.dormir = dormir

    # --------------------------------------------------------------------- interfaz
    def responder(self, instrucciones, mensajes, herramientas, limite=None):
        """Una ronda: instrucciones fijas, la conversación neutra y las especificaciones de herramientas.

        limite: segundos que le quedan al turno (el bucle corta en 20 s). Ningún intento espera más que eso, y no se
        reintenta si no alcanza el tiempo."""
        inicio = time.monotonic()
        datos = self._enviar(self.cuerpo(instrucciones, mensajes, herramientas),
                             fin=inicio + limite if limite is not None else None)
        respuesta = self.leer(datos)
        respuesta.segundos = round(time.monotonic() - inicio, 3)
        return respuesta

    # --------------------------------------------------------------------- HTTP
    def cabeceras(self):
        raise NotImplementedError

    def cuerpo(self, instrucciones, mensajes, herramientas):
        raise NotImplementedError

    def leer(self, datos):
        raise NotImplementedError

    def sin_compilar(self, cuerpo):
        """El mismo pedido, sin lo que el proveedor tiene que compilar antes de responder (lo cambia Anthropic)."""
        return cuerpo

    def _enviar(self, cuerpo, fin=None):
        post = self._post or requests.post
        for intento in range(self.reintentos + 1):
            espera = self.espera * (2 ** intento)
            timeout = self.timeout
            if fin is not None:
                timeout = min(timeout, fin - time.monotonic())
                if intento < self.reintentos:
                    timeout = min(timeout, PRIMER_INTENTO)      # que quede tiempo para el reintento
                if timeout < MINIMO_POR_LLAMADA:
                    raise ErrorDelModelo(f"{self.proveedor}: sin tiempo para llamar al modelo")
            try:
                respuesta = post(self.url, headers=self.cabeceras(), json=cuerpo, timeout=timeout)
            except requests.RequestException as error:
                fallo = ErrorDelModelo(f"{self.proveedor}: sin conexión ({type(error).__name__})", reintentable=True)
                if isinstance(error, requests.Timeout):
                    cuerpo = self.sin_compilar(cuerpo)
            else:
                if respuesta.status_code < 400:
                    _ultimo_uso[self.modelo] = time.monotonic()
                    try:
                        return respuesta.json()
                    except ValueError:
                        raise ErrorDelModelo(f"{self.proveedor}: la respuesta no es JSON") from None
                fallo = ErrorDelModelo(f"{self.proveedor}: HTTP {respuesta.status_code} {self._tipo_de_error(respuesta)}",
                                       estado=respuesta.status_code,
                                       reintentable=respuesta.status_code in REINTENTABLES)
                espera = self._espera_indicada(respuesta, espera)
            espera = min(espera, 2.0)
            sin_tiempo = fin is not None and fin - time.monotonic() - espera < MINIMO_POR_LLAMADA
            if not fallo.reintentable or intento == self.reintentos or sin_tiempo:
                raise fallo
            logger.warning("%s; reintento %s", fallo, intento + 1)
            self.dormir(espera)
        raise ErrorDelModelo(f"{self.proveedor}: sin respuesta")  # no se llega aquí

    @staticmethod
    def _tipo_de_error(respuesta):
        """El tipo de error de la API (rate_limit_error, overloaded_error, model_not_found…), sin el mensaje."""
        try:
            error = respuesta.json().get("error") or {}
        except (ValueError, AttributeError):
            return ""
        return str(error.get("type") or error.get("code") or "") if isinstance(error, dict) else ""

    @staticmethod
    def _espera_indicada(respuesta, espera):
        try:
            return float((getattr(respuesta, "headers", None) or {}).get("retry-after", espera))
        except (TypeError, ValueError):
            return espera

    @staticmethod
    def _json(contenido):
        return contenido if isinstance(contenido, str) else json.dumps(contenido, ensure_ascii=False, default=str)


class Anthropic(Adaptador):
    """Messages API. Herramientas estrictas, tool_choice auto (Sonnet 5.5 rechaza forzar una herramienta), razonamiento
    adaptativo por defecto con esfuerzo bajo, y caché del prompt: un punto fijo al final de las instrucciones (que
    cubre herramientas e instrucciones) y el automático al final de la conversación."""

    proveedor = "anthropic"
    url = ANTHROPIC_URL

    def sin_compilar(self, cuerpo):
        """Sin `strict`, la API no compila los esquemas de las herramientas antes de responder. Los argumentos los valida
        igual el código (herramientas.validar)."""
        if not cuerpo.get("tools"):
            return cuerpo
        return {**cuerpo, "tools": [{k: v for k, v in h.items() if k != "strict"} for h in cuerpo["tools"]]}

    def __init__(self, modelo, clave, esfuerzo="low", **opciones):
        super().__init__(modelo, clave, **opciones)
        self.esfuerzo = esfuerzo

    def _respaldo_del_servidor(self):
        return self.modelo == "claude-sonnet-5-5"

    def cabeceras(self):
        cabeceras = {"x-api-key": self.clave, "anthropic-version": ANTHROPIC_VERSION, "content-type": "application/json"}
        if self._respaldo_del_servidor():
            cabeceras["anthropic-beta"] = ANTHROPIC_RESPALDO_BETA
        return cabeceras

    def mensajes(self, mensajes):
        salida = []
        for mensaje in mensajes:
            rol = mensaje.get("rol")
            if rol == "usuario":
                salida.append({"role": "user", "content": mensaje.get("texto") or ""})
            elif rol == "asistente":
                if mensaje.get("proveedor") == self.proveedor and mensaje.get("crudo"):
                    contenido = mensaje["crudo"]
                else:
                    contenido = ([{"type": "text", "text": mensaje["texto"]}] if mensaje.get("texto") else []) + [
                        {"type": "tool_use", "id": l["id"], "name": l["nombre"], "input": l.get("argumentos") or {}}
                        for l in mensaje.get("llamadas") or []]
                if contenido:
                    salida.append({"role": "assistant", "content": contenido})
            elif rol == "herramientas":
                salida.append({"role": "user", "content": [
                    {"type": "tool_result", "tool_use_id": r["id"], "content": self._json(r.get("contenido")),
                     **({"is_error": True} if r.get("error") else {})}
                    for r in mensaje.get("resultados") or []]})
        if salida and salida[0]["role"] != "user":
            salida.insert(0, {"role": "user", "content": INICIO_POR_EL_BOT})
        return salida

    def cuerpo(self, instrucciones, mensajes, herramientas):
        cuerpo = {
            "model": self.modelo,
            "max_tokens": self.max_salida,
            "system": [{"type": "text", "text": instrucciones, "cache_control": {"type": "ephemeral"}}],
            "messages": self.mensajes(mensajes),
            "cache_control": {"type": "ephemeral"},
            "output_config": {"effort": self.esfuerzo},
        }
        if herramientas:
            cuerpo["tools"] = [{"name": h["nombre"], "description": h["descripcion"], "input_schema": h["parametros"],
                                "strict": True} for h in herramientas]
            cuerpo["tool_choice"] = {"type": "auto"}
        if self._respaldo_del_servidor():
            cuerpo["fallbacks"] = "default"
        return cuerpo

    def leer(self, datos):
        motivo = datos.get("stop_reason")
        if motivo == "refusal":
            raise ErrorDelModelo("anthropic: el modelo rechazó la solicitud")
        if motivo == "max_tokens":
            raise ErrorDelModelo("anthropic: la respuesta se cortó por el límite de salida")
        contenido = datos.get("content") or []
        texto = "".join(b.get("text") or "" for b in contenido if b.get("type") == "text").strip()
        llamadas = [{"id": b.get("id"), "nombre": b.get("name"), "argumentos": b.get("input")}
                    for b in contenido if b.get("type") == "tool_use"]
        uso = datos.get("usage") or {}
        uso = {"modelo": datos.get("model") or self.modelo, "entrada": uso.get("input_tokens"),
               "cache_leida": uso.get("cache_read_input_tokens"), "cache_escrita": uso.get("cache_creation_input_tokens"),
               "salida": uso.get("output_tokens")}
        turno = {"rol": "asistente", "texto": texto, "llamadas": llamadas, "crudo": contenido,
                 "proveedor": self.proveedor}
        return Respuesta(texto=texto, llamadas=llamadas, uso=uso, turno=turno,
                         fin="herramientas" if llamadas else "fin")


class OpenAI(Adaptador):
    """Responses API, sin guardar nada en OpenAI (store=false), con herramientas estrictas y tool_choice auto."""

    LIMITE_DE_SALIDA = "max_output_tokens"
    proveedor = "openai"
    url = OPENAI_URL

    def cabeceras(self):
        return {"Authorization": f"Bearer {self.clave}", "Content-Type": "application/json"}

    def entrada(self, mensajes):
        salida = []
        for mensaje in mensajes:
            rol = mensaje.get("rol")
            if rol == "usuario":
                salida.append({"role": "user", "content": mensaje.get("texto") or ""})
            elif rol == "asistente":
                if mensaje.get("proveedor") == self.proveedor and mensaje.get("crudo"):
                    salida.extend(mensaje["crudo"])
                    continue
                if mensaje.get("texto"):
                    salida.append({"role": "assistant", "content": mensaje["texto"]})
                salida.extend({"type": "function_call", "call_id": l["id"], "name": l["nombre"],
                               "arguments": self._json(l.get("argumentos") or {})}
                              for l in mensaje.get("llamadas") or [])
            elif rol == "herramientas":
                salida.extend({"type": "function_call_output", "call_id": r["id"],
                               "output": self._json(r.get("contenido"))}
                              for r in mensaje.get("resultados") or [])
        return salida

    def cuerpo(self, instrucciones, mensajes, herramientas):
        cuerpo = {"model": self.modelo, "store": False, "max_output_tokens": self.max_salida,
                  "instructions": instrucciones, "input": self.entrada(mensajes)}
        if herramientas:
            cuerpo["tools"] = [{"type": "function", "name": h["nombre"], "description": h["descripcion"],
                                "parameters": h["parametros"], "strict": True} for h in herramientas]
            cuerpo["tool_choice"] = "auto"
        return cuerpo

    def leer(self, datos):
        if datos.get("status") == "incomplete":
            motivo = (datos.get("incomplete_details") or {}).get("reason")
            raise ErrorDelModelo(f"openai: respuesta incompleta ({motivo})")
        salida = datos.get("output") or []
        partes = [c for item in salida if item.get("type") == "message" for c in item.get("content") or []]
        if any(c.get("type") == "refusal" for c in partes):
            raise ErrorDelModelo("openai: el modelo rechazó la solicitud")
        texto = "".join(c.get("text") or "" for c in partes if c.get("type") == "output_text").strip()
        llamadas = []
        for item in salida:
            if item.get("type") == "function_call":
                try:
                    argumentos = json.loads(item.get("arguments") or "{}")
                except ValueError:
                    argumentos = item.get("arguments")  # Herramientas.ejecutar lo rechaza con el motivo
                llamadas.append({"id": item.get("call_id"), "nombre": item.get("name"), "argumentos": argumentos})
        uso = datos.get("usage") or {}
        leida = (uso.get("input_tokens_details") or {}).get("cached_tokens") or 0
        uso = {"modelo": datos.get("model") or self.modelo,
               "entrada": (uso.get("input_tokens") or 0) - leida if uso.get("input_tokens") is not None else None,
               "cache_leida": leida, "cache_escrita": 0, "salida": uso.get("output_tokens")}
        turno = {"rol": "asistente", "texto": texto, "llamadas": llamadas, "crudo": salida, "proveedor": self.proveedor}
        return Respuesta(texto=texto, llamadas=llamadas, uso=uso, turno=turno,
                         fin="herramientas" if llamadas else "fin")


def mantener_listo(adaptadores, instrucciones, herramientas, cada=CADA_CUANTO, reloj=time.monotonic):
    """Una llamada corta a cada modelo que lleva `cada` segundos sin uso, con las mismas instrucciones y herramientas de
    un turno. Del 14 al 24/12, 6 de los 13 primeros mensajes tras varias horas sin uso agotaron los 20 s del turno; con
    uso reciente, ninguno de 30: Anthropic compila los esquemas estrictos y guarda el resultado hasta 24 h desde el
    último uso. Nunca lanza. Devuelve los modelos que respondieron."""
    listos = []
    if not _preparando.acquire(blocking=False):
        return listos
    try:
        for modelo in [m for m in adaptadores if m is not None]:
            ultimo = _ultimo_uso.get(modelo.modelo)
            if ultimo is not None and reloj() - ultimo < cada:
                continue
            cuerpo = {**modelo.cuerpo(instrucciones, [{"rol": "usuario", "texto": "Hola"}], herramientas),
                      modelo.LIMITE_DE_SALIDA: 16}
            try:
                respuesta = (modelo._post or requests.post)(modelo.url, headers=modelo.cabeceras(), json=cuerpo,
                                                            timeout=ESPERA_AL_PREPARAR)
                if respuesta.status_code >= 400:
                    raise ErrorDelModelo(f"HTTP {respuesta.status_code}")
            except Exception as error:  # noqa: BLE001 — es una preparación: el turno siguiente se atiende igual
                logger.warning("Agente: no se pudo preparar %s (%s)", modelo.modelo, type(error).__name__)
                continue
            _ultimo_uso[modelo.modelo] = reloj()
            listos.append(modelo.modelo)
    finally:
        _preparando.release()
    if listos:
        logger.info("Agente: modelos listos: %s", ", ".join(listos))
    return listos


def adaptador(modelo, **opciones):
    """El adaptador para un modelo, con su clave del entorno; None si falta la clave."""
    if modelo.startswith("claude-"):
        clave = os.getenv("ANTHROPIC_API_KEY", "")
        return Anthropic(modelo, clave, **opciones) if clave else None
    clave = os.getenv("OPENAI_API_KEY", "")
    return OpenAI(modelo, clave, **opciones) if clave else None


def desde_entorno():
    """(principal, respaldo) según AGENTE_MODELO y AGENTE_MODELO_RESPALDO; cualquiera puede ser None."""
    principal = os.getenv("AGENTE_MODELO", "").strip() or MODELO_POR_DEFECTO
    respaldo = os.getenv("AGENTE_MODELO_RESPALDO", RESPALDO_POR_DEFECTO).strip()
    return adaptador(principal), (adaptador(respaldo) if respaldo and respaldo != principal else None)
