"""Modo sombra del agente (docs/AGENTE_IA_PROPUESTA.md §2.8 y §3.2).

Con AGENTE_IA=sombra la v1 sigue respondiendo a todos. El webhook, después de enviar la respuesta de la v1, deja en la
tabla agente_sombra una foto del turno: el mensaje del cliente, el estado de la sesión ANTES del turno y lo que
respondió la v1. Cada minuto, si hay turnos en cola, Supabase llama a /tareas/agente-sombra (sql/agente_sombra.sql) y
el bot corre aquí el agente, en un hilo, y guarda su propuesta al lado de la respuesta de la v1.

La sombra:
  - nunca envía: este módulo no recibe ni importa nada que hable con WhatsApp;
  - lee la agenda del asesor (agente/agenda.py) para proponer una hora de visita, pero no escribe en ella;
  - nunca ejecuta las escrituras del agente: quedan en el resultado como simuladas (datos del lead, visitas,
    derivaciones) y no tocan conversation_sessions, crm_leads ni handoff_requests;
  - lleva su propia memoria del agente por teléfono (agente_sombra_memoria). El historial que ve es el real, con las
    respuestas de la v1: cada turno responde a "si el agente tomara la conversación aquí, ¿qué diría?";
  - procesa los turnos de un mismo teléfono en orden (la memoria avanza turno a turno) y como mucho 3 intentos por
    turno; un error de la sombra nunca llega al cliente ni a la v1;
  - con AGENTE_JUEZ_MODELO, un juez compara a ciegas la respuesta de la v1 con la del agente (agente/juez.py) y su
    calificación queda en resultado.juez. Entonces toma menos turnos por vuelta, para que todo quepa en el tiempo.

Con AGENTE_IA=campana u on la sombra no corre: el agente responde de verdad a los leads de campaña (agente/campana.py).
"""
import copy
import logging
import threading
import time

from agente import bucle, juez as jueces
from agente.ficha import Fichas

logger = logging.getLogger("arenz.agente")

LIMITE_POR_VUELTA = 4       # turnos por llamada de pg_cron (una por minuto)
LIMITE_CON_JUEZ = 2         # con el juez: hasta 20 s del agente y 20 s del juez por turno
PRESUPUESTO_SEGUNDOS = 150  # la vuelta no empieza un turno nuevo pasado este tiempo
# Lo que no hace falta para el turno del agente y pesa en la foto: las búsquedas guardadas de la v1.
CLAVE_ENSAYO = "ensayo_historial"
CLAVES_PESADAS = ("searches", "legacy_searches")
CAMPOS_DEL_REFERIDO = ("headline", "body", "source_id", "source_type", "source_url")

# Las fichas las escribe el código, sin IA: se guardan por proceso y se regeneran solo si cambian los datos.
_FICHAS = {}


def foto_del_turno(previous, texto, referido=None, saludo_de_asesor=False):
    """Lo que la sombra necesita para repetir el turno más tarde: el estado de la sesión antes del turno (sin las
    búsquedas de la v1), lo que escribió el cliente y el anuncio del que vino.

    saludo_de_asesor: el mensaje es el saludo de un número de asesor (app.is_advisor_checkin), que la v1 no atiende
    como cliente; queda marcado para poder filtrarlo en la revisión."""
    estado = previous.get("state") if isinstance(previous, dict) else None
    estado = {k: copy.deepcopy(v) for k, v in estado.items() if k not in CLAVES_PESADAS} if isinstance(estado, dict) else {}
    estado.pop("agente", None)
    anuncio = None
    if isinstance(referido, dict):
        anuncio = {k: referido[k] for k in CAMPOS_DEL_REFERIDO if isinstance(referido.get(k), str) and referido[k]}
    foto = {"texto": texto or "", "estado": estado, "referido": anuncio or None}
    if saludo_de_asesor:
        foto["saludo_de_asesor"] = True
    return foto


def respuesta_v1(plan):
    """Lo que respondió la v1 en ese turno, para verlo al lado del agente."""
    plan = plan if isinstance(plan, dict) else {}
    return {"texto": plan.get("stored") or plan.get("text") or "", "fotos": len(plan.get("photos") or [])}


def _ok(llamada):
    salida = llamada.get("resultado")
    return not (isinstance(salida, dict) and salida.get("ok") is False)


def resumen(resultado):
    """La propuesta del agente tal como se guarda (agente_sombra.resultado). Las escrituras quedan simuladas."""
    plan = resultado.plan or {}
    return {
        "origen": resultado.origen,
        "motivo": resultado.motivo,
        "detalle": resultado.detalle or None,
        "texto": plan.get("text") or "",
        "mensaje": resultado.mensaje or "",
        "ficha": bool(resultado.ficha),
        "fotos": [{"referencia": f.get("reference"), "url": f.get("url")} for f in resultado.fotos],
        "escrituras_simuladas": copy.deepcopy(resultado.escrituras),
        "hechos_usados": list(resultado.hechos_usados),
        "guardas": list(resultado.guardas),
        "herramientas": [{"nombre": r.get("nombre"), "ok": _ok(r)} for r in resultado.registro],
        "modelo": resultado.modelo or None,
        "llamadas": resultado.llamadas,
        "uso": copy.deepcopy(resultado.uso),
        "costo": resultado.costo or 0,
        "segundos": resultado.segundos,
    }


class Store:
    """La cola de la sombra en Supabase, con la clave de servicio (la de app.ConversationMemoryStore)."""

    def __init__(self, memory):
        self.memory = memory

    def _sin_respuesta(self, funcion, datos):
        try:
            self.memory.rpc(funcion, datos)
        except ValueError:
            pass    # la función no devuelve nada (204): ya quedó hecho

    def encolar(self, message_id, telefono, entrada, v1):
        self._sin_respuesta("agente_sombra_encolar", {"p_message_id": message_id, "p_phone": telefono,
                                                      "p_entrada": entrada, "p_v1": v1})
        return True

    def tomar(self, limite=LIMITE_POR_VUELTA):
        filas = self.memory.rpc("agente_sombra_tomar", {"p_limite": limite})
        return filas if isinstance(filas, list) else []

    def guardar(self, message_id, resultado=None, memoria=None, error=None):
        self._sin_respuesta("agente_sombra_guardar", {"p_message_id": message_id, "p_resultado": resultado,
                                                      "p_memoria": memoria, "p_error": error})


def turno(fila, inventario, principal, respaldo=None, nombre_valido=None, fichas=None, **opciones):
    """El turno del agente para una fila de la cola: el estado de la v1 antes del turno con la memoria de la sombra.

    Un ensayo (entrada.ensayo) repite una conversación completa: el historial no es el de la v1 sino el del propio agente,
    que se lleva en la memoria de la sombra (CLAVE_ENSAYO). Su teléfono es inventado ("ensayo-…"), así que no toca la
    memoria de ningún cliente."""
    entrada = fila.get("entrada") if isinstance(fila.get("entrada"), dict) else {}
    estado = copy.deepcopy(entrada.get("estado")) if isinstance(entrada.get("estado"), dict) else {}
    estado.pop("agente", None)
    if isinstance(fila.get("memoria"), dict):
        estado["agente"] = copy.deepcopy(fila["memoria"])
    lead = fila.get("lead") if isinstance(fila.get("lead"), dict) else None
    historial = fila.get("historial") if isinstance(fila.get("historial"), list) else []
    if entrada.get("ensayo"):
        previa = fila.get("memoria") if isinstance(fila.get("memoria"), dict) else {}
        historial = previa.get(CLAVE_ENSAYO) if isinstance(previa.get(CLAVE_ENSAYO), list) else []
    # recibido_at: el turno se atiende después (hasta 2 días, con los reintentos); la antigüedad de un adjunto del
    # historial se mide contra el momento en que llegó el mensaje.
    return bucle.atender(principal, inventario, estado, entrada.get("texto") or "", filas=historial, lead_crm=lead,
                         referido=entrada.get("referido"), modelo_de_respaldo=respaldo, nombre_valido=nombre_valido,
                         fichas=fichas or Fichas(inventario, _FICHAS), ahora=fila.get("recibido_at"), **opciones)


def memoria_del_ensayo(fila, resultado):
    """La memoria que sigue en un ensayo: la del agente (o la anterior, si ese turno cayó a la v1) con lo que se dijeron."""
    entrada = fila.get("entrada") or {}
    previa = fila.get("memoria") if isinstance(fila.get("memoria"), dict) else {}
    nueva = (resultado.estado or {}).get("agente") if resultado.origen == "agente" else None
    dichos = [{"direction": "inbound", "content": entrada.get("texto") or ""}]
    if resultado.origen == "agente":
        dichos.append({"direction": "outbound", "content": (resultado.plan or {}).get("stored") or resultado.mensaje})
    anteriores = previa.get(CLAVE_ENSAYO) if isinstance(previa.get(CLAVE_ENSAYO), list) else []
    return {**(nueva or previa), CLAVE_ENSAYO: (anteriores + dichos)[-14:]}


def calificacion(juez, fila, propuesta):
    """La calificación del juez para la propuesta, o None. Nunca lanza: la propuesta se guarda igual."""
    if juez is None:
        return None
    try:
        return jueces.calificar(juez, fila, propuesta)
    except Exception as error:  # noqa: BLE001 — sin calificación, pero con la propuesta del agente
        logger.warning("Agente sombra: el juez falló (%s)", type(error).__name__)
        return {"error": type(error).__name__}


def procesar(store, inventario, modelos, nombre_valido=None, limite=LIMITE_POR_VUELTA,
             presupuesto=PRESUPUESTO_SEGUNDOS, reloj=time.monotonic, juez=None, **opciones):
    """Una vuelta de la cola. Devuelve [(message_id, resultado)] con resultado agente | v1 | error | pospuesto.

    juez: el adaptador del modelo del juez (agente/juez.py), o None si está apagado."""
    principal, respaldo = modelos
    inicio, hechos = reloj(), []
    if juez is not None:
        limite = min(limite, LIMITE_CON_JUEZ)
    for fila in store.tomar(limite):
        message_id = fila.get("message_id")
        if reloj() - inicio > presupuesto:
            store.guardar(message_id, error="sin tiempo en esta vuelta")
            hechos.append((message_id, "pospuesto"))
            continue
        try:
            resultado = turno(fila, inventario, principal, respaldo, nombre_valido, **opciones)
            memoria = (resultado.estado or {}).get("agente") if resultado.origen == "agente" else None
            if (fila.get("entrada") or {}).get("ensayo"):
                memoria = memoria_del_ensayo(fila, resultado)
            propuesta = resumen(resultado)
            juzgada = calificacion(juez, fila, propuesta)
            if juzgada is not None:
                propuesta["juez"] = juzgada
            store.guardar(message_id, propuesta, memoria)
            hechos.append((message_id, resultado.origen))
        except Exception as error:  # noqa: BLE001 — la sombra registra el error y sigue con el turno siguiente
            logger.warning("Agente sombra: turno no procesado (%s)", type(error).__name__)
            try:
                store.guardar(message_id, error=type(error).__name__)
            except Exception:  # noqa: BLE001
                logger.warning("Agente sombra: no se pudo registrar el error")
            hechos.append((message_id, "error"))
    if hechos:
        cuenta = {}
        for _, hecho in hechos:
            cuenta[hecho] = cuenta.get(hecho, 0) + 1
        logger.info("Agente sombra: %s", " ".join(f"{k}={v}" for k, v in sorted(cuenta.items())))
    return hechos


_candado = threading.Lock()
_estado = {"status": "idle", "inicio": None, "fin": None, "resultado": None}


def estado():
    return dict(_estado)


def iniciar(store, inventario, modelos, nombre_valido=None, en_hilo=True, juez=None, agenda=None,
            distrito_valido=None):
    """Corre procesar() en un hilo: un turno puede tardar hasta 20 s y gunicorn corta las peticiones a los 30 s. Una
    sola vuelta a la vez por proceso; False si ya hay una en curso."""
    if not _candado.acquire(blocking=False):
        return False

    def trabajo():
        _estado.update(status="running", inicio=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), fin=None,
                       resultado=None)
        try:
            hechos = procesar(store, inventario, modelos, nombre_valido, juez=juez, agenda=agenda,
                              distrito_valido=distrito_valido)
            _estado.update(status="done", resultado=[h for _, h in hechos])
        except Exception as error:  # noqa: BLE001 — p. ej. Supabase no responde al tomar la cola
            logger.warning("Agente sombra: vuelta fallida (%s)", type(error).__name__)
            _estado.update(status="error", resultado={"error": type(error).__name__})
        finally:
            _estado["fin"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            _candado.release()

    if en_hilo:
        threading.Thread(target=trabajo, name="agente-sombra", daemon=True).start()
    else:
        trabajo()
    return True
