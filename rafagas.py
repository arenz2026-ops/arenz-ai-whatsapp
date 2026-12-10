"""Ráfagas de mensajes del cliente (fase 7 del agente IA, docs/AGENTE_IA_PROPUESTA.md §1.2 y §5).

Varios clientes escriben en 2 o 3 mensajes seguidos ("Hola" / "vi el anuncio" / "¿tiene cochera?"). Sin esto el bot
responde cada uno: el primero recibe la presentación y la pregunta del guion, y el segundo se toma como la respuesta a
esa pregunta, que el cliente todavía no había leído. En los 30 días al 10/12, 32 de 367 mensajes de clientes (9 %) se
guardaron a menos de 15 s de una respuesta del bot; ningún par de turnos se solapó (gunicorn atiende uno a la vez).

Con AGRUPAR_RAFAGAS=on cada mensaje espera RAFAGA_SILENCIO segundos (3 por defecto) sin otro mensaje del mismo
cliente, y nunca más de RAFAGA_MAXIMO (10) desde el primero. Si llega otro, el más nuevo junta la ráfaga y responde
una sola vez, con los textos en líneas separadas, como un solo mensaje del cliente. Los anteriores no responden: su
pedido HTTP espera a que el turno termine y devuelve lo mismo, para que, si el turno falla, Meta los reintente todos.

Necesita que gunicorn atienda más de un pedido a la vez (GUNICORN_CMD_ARGS="--threads 8" en Render): con un solo
hilo, el segundo mensaje no entra hasta que el primero termina y no hay nada que juntar. Todo vive en un proceso (un
worker): con varios workers, dos mensajes del mismo cliente podrían caer en procesos distintos.

Siempre activo, con o sin AGRUPAR_RAFAGAS: un candado por teléfono (`turno`). Dos turnos del mismo cliente nunca se
procesan a la vez, porque cada commit guarda la sesión completa y el segundo pisaría lo que guardó el primero.
"""
import os
import threading
import time
from contextlib import contextmanager

SILENCIO = 3.0     # segundos sin otro mensaje del mismo cliente para dar la ráfaga por terminada
MAXIMO = 10.0      # segundos desde el primer mensaje: pasado esto se responde aunque siga escribiendo
ESPERA_DEL_RESTO = 90.0   # lo más que espera un mensaje absorbido a que responda el último


def activas():
    return os.getenv("AGRUPAR_RAFAGAS", "off").strip().lower() == "on"


def _segundos(nombre, defecto):
    try:
        valor = float(os.getenv(nombre, ""))
    except ValueError:
        return defecto
    return valor if 0 < valor <= 30 else defecto


def silencio():
    return _segundos("RAFAGA_SILENCIO", SILENCIO)


def maximo():
    return max(_segundos("RAFAGA_MAXIMO", MAXIMO), silencio())


class Rafaga:
    """Los mensajes de un cliente que se responden juntos. `partes`: lo que el webhook necesita de cada uno."""

    def __init__(self, telefono, ahora):
        self.telefono = telefono
        self.partes = []
        self.inicio = self.ultima = ahora
        self.cerrada = False
        self.terminada = threading.Event()
        self.resultado = None      # "ok" o "error", lo pone quien responde

    def terminar(self, resultado):
        self.resultado = resultado
        self.terminada.set()


class Rafagas:
    """Las ráfagas abiertas y los candados por teléfono de este proceso."""

    def __init__(self, reloj=time.monotonic):
        self._reloj = reloj
        self._condicion = threading.Condition()
        self._abiertas = {}
        self._candados = {}

    def entrar(self, telefono, parte):
        """Suma la parte a la ráfaga abierta del cliente (o abre una) y devuelve (ráfaga, posición)."""
        with self._condicion:
            rafaga = self._abiertas.get(telefono)
            if rafaga is None:
                rafaga = self._abiertas[telefono] = Rafaga(telefono, self._reloj())
            rafaga.partes.append(parte)
            rafaga.ultima = self._reloj()
            self._condicion.notify_all()
            return rafaga, len(rafaga.partes) - 1

    def esperar(self, rafaga, posicion, silencio_=None, maximo_=None):
        """True si a esta parte le toca responder la ráfaga (es la última y el cliente dejó de escribir); False si
        llegó otra después y la absorbió. Al devolver True la ráfaga queda cerrada: lo que llegue después abre otra."""
        silencio_ = silencio() if silencio_ is None else silencio_
        maximo_ = maximo() if maximo_ is None else maximo_
        with self._condicion:
            while True:
                if len(rafaga.partes) > posicion + 1:
                    return False
                ahora = self._reloj()
                falta = min(rafaga.ultima + silencio_, rafaga.inicio + maximo_) - ahora
                if falta <= 0:
                    rafaga.cerrada = True
                    if self._abiertas.get(rafaga.telefono) is rafaga:
                        del self._abiertas[rafaga.telefono]
                    return True
                self._condicion.wait(falta)

    @contextmanager
    def turno(self, telefono):
        """Un turno a la vez por cliente, en este proceso."""
        with self._condicion:
            candado, usos = self._candados.get(telefono, (None, 0))
            candado = candado or threading.Lock()
            self._candados[telefono] = (candado, usos + 1)
        candado.acquire()
        try:
            yield
        finally:
            candado.release()
            with self._condicion:
                candado_, usos = self._candados[telefono]
                if usos <= 1:
                    del self._candados[telefono]
                else:
                    self._candados[telefono] = (candado_, usos - 1)


def texto(partes, marca=None):
    """Los textos de la ráfaga, en el orden en que llegaron, uno por línea (sin repetir uno reenviado igual).
    marca: lo que va delante de cada audio transcrito en lo que se guarda (audios.MARCA); sin marca, el texto que se
    atiende."""
    vistos, lineas = set(), []
    for parte in partes:
        linea = (parte.get("texto") or "").strip()
        if linea and linea not in vistos:
            vistos.add(linea)
            lineas.append(f"{marca}{linea}" if marca and parte.get("audio") else linea)
    return "\n".join(lineas)


def referral(partes):
    """El anuncio por el que escribe: el de la primera parte que lo trae."""
    for parte in partes:
        if parte.get("referral"):
            return parte["referral"]
    return None


RAFAGAS = Rafagas()
