"""Agenda del asesor para las visitas: el agente la revisa antes de ofrecer o registrar una hora.

La agenda son las tareas pendientes con fecha y hora del CRM (crm_tasks con done_at vacío): ahí están las visitas, las
llamadas y los seguimientos del asesor. El agente la lee (con la clave de servicio de app.ConversationMemoryStore) y
solo escribe una cosa: cuando el cliente acepta una hora libre, deja la visita como tarea a esa hora, marcada como
preliminar y por confirmar (tarea_de_visita y Agenda.crear_visita), para que nadie más reciba la misma hora. Solo en un
turno que el agente respondió de verdad (AGENTE_IA=campana u on): en la sombra la tarea queda simulada. Nunca mueve ni
cierra tareas, y la tarea no lleva el DNI de nadie.

Cómo se decide si hay hueco (todo en hora de Lima):
  - las visitas se ofrecen entre las 9:00 a. m. y las 6:00 p. m., a la hora en punto o a la media, y cada una ocupa
    60 minutos (DURACION_VISITA);
  - una tarea cuyo título empieza con "Visita" ocupa 60 minutos desde su hora; cualquier otra tarea pendiente (llamar,
    escribir, revisar WhatsApp) ocupa 15 (DURACION_TAREA);
  - una hora está libre si sus 60 minutos no se cruzan con ninguna tarea pendiente, empieza al menos 2 horas después
    de ahora (ANTICIPACION) y cae dentro de los próximos 14 días (DIAS_MAXIMO).

Si la agenda no se puede leer (sin Supabase, error de red), el estado es no_disponible: el agente no confirma ninguna
hora; registra la solicitud y dice que un asesor confirmará el día y la hora.
"""
import logging
import re
from datetime import date, datetime, time, timedelta, timezone

import requests

logger = logging.getLogger("arenz.agente")

LIMA = timezone(timedelta(hours=-5))     # Perú no tiene horario de verano
DURACION_VISITA = 60                     # minutos
DURACION_TAREA = 15
ANTICIPACION = 120                       # minutos entre ahora y la primera hora que se ofrece
DIAS_MAXIMO = 14
PRIMERA_HORA, ULTIMA_HORA = 9, 18        # las visitas empiezan desde las 9:00 y terminan a más tardar a las 18:00
FRANJAS = {"manana": (PRIMERA_HORA, 13), "tarde": (13, ULTIMA_HORA), "cualquiera": (PRIMERA_HORA, ULTIMA_HORA)}
MAX_HORAS = 4                            # horas libres que se le dan a la IA por consulta
DIAS_PROPUESTOS, HORAS_POR_DIA = 2, 2    # sin día pedido: hasta dos días (sábado y domingo primero), dos horas de cada uno
ES_VISITA = re.compile(r"^\s*visita\b", re.IGNORECASE)
DIAS = ("lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo")

PREFIJO_TAREA = "Visita preliminar por confirmar"   # empieza con "Visita": ocupa su hora en la agenda (ES_VISITA)
TAREA_DEL_CRM = "Coordinar visita"                  # la tarea que crm_sync_phone abre con la solicitud de visita del bot

LIBRE, OCUPADA, NO_DISPONIBLE = "libre", "ocupada", "no_disponible"
SIN_REVISAR = ("No se pudo revisar la agenda: no confirmes ni propongas ninguna hora. Registra la solicitud con "
               "registrar_visita (fecha y hora vacías) y di que un asesor confirmará el día y la hora.")


def en_lima(momento=None):
    """El momento (datetime con zona, texto ISO o None = ahora) en hora de Lima."""
    if isinstance(momento, str):
        try:
            momento = datetime.fromisoformat(momento.strip().replace("Z", "+00:00"))
        except ValueError:
            momento = None
    if not isinstance(momento, datetime):
        momento = datetime.now(timezone.utc)
    if momento.tzinfo is None:
        momento = momento.replace(tzinfo=timezone.utc)
    return momento.astimezone(LIMA)


def texto_de_dia(dia):
    """'domingo 13/12'."""
    return f"{DIAS[dia.weekday()]} {dia.day}/{dia.month}"


def texto_de_hora(hora):
    """time(15, 0) -> '3:00 p. m.'."""
    return f"{hora.hour % 12 or 12}:{hora.minute:02d} {'a. m.' if hora.hour < 12 else 'p. m.'}"


def calendario(ahora=None, dias=7):
    """Las líneas del contexto del turno: hoy y los próximos días con su fecha, para que la IA no calcule fechas."""
    ahora = en_lima(ahora)
    hoy = ahora.date()
    proximos = ", ".join(f"{'mañana ' if i == 1 else ''}{DIAS[(hoy + timedelta(days=i)).weekday()]} = "
                         f"{(hoy + timedelta(days=i)).isoformat()}" for i in range(1, dias + 1))
    return [f"Hoy es {DIAS[hoy.weekday()]} {hoy.isoformat()}, {texto_de_hora(ahora.time())} (hora de Lima).",
            f"Próximos días (para consultar_agenda): {proximos}."]


def leer_fecha(fecha):
    try:
        return date.fromisoformat((fecha or "").strip())
    except ValueError:
        return None


def leer_hora(hora):
    coincide = re.fullmatch(r"([01]?\d|2[0-3]):([0-5]\d)", (hora or "").strip())
    return time(int(coincide.group(1)), int(coincide.group(2))) if coincide else None


class Agenda:
    """Lectura de las tareas pendientes del CRM. memory: app.ConversationMemoryStore (url y headers de Supabase)."""

    def __init__(self, memory, pedir=requests.get, publicar=requests.post, corregir=requests.patch):
        self.url = getattr(memory, "url", None)
        self.headers = getattr(memory, "headers", None)
        self.pedir, self.publicar, self.corregir = pedir, publicar, corregir

    def _filas(self, tabla, parametros):
        respuesta = self.pedir(f"{self.url}/rest/v1/{tabla}", headers=self.headers, timeout=8, params=parametros)
        respuesta.raise_for_status()
        filas = respuesta.json()
        return filas if isinstance(filas, list) else []

    def crear_visita(self, telefono, tarea):
        """Deja en la agenda la visita con hora preliminar (tarea: la de tarea_de_visita). Devuelve "creada",
        "actualizada" (era la tarea "Coordinar visita" que el CRM abre sola con la solicitud del bot: se le pone la hora
        en vez de dejar dos tareas), "ya_estaba" o "sin_lead". Lanza si Supabase falla: quien llama lo registra y sigue,
        porque la solicitud de visita del turno ya quedó guardada."""
        if not self.url or not self.headers:
            raise RuntimeError("sin Supabase")
        titulo, cuando = (tarea or {}).get("title"), (tarea or {}).get("due_at")
        if not titulo or not cuando or not telefono:
            raise ValueError("tarea de visita incompleta")
        leads = self._filas("crm_leads", [("select", "id,assigned_to"), ("phone", f"eq.{telefono}"), ("limit", "1")])
        if not leads:
            return "sin_lead"
        lead = leads[0]
        pendientes = self._filas("crm_tasks", [("select", "id,title,due_at"), ("lead_id", f"eq.{lead['id']}"),
                                               ("done_at", "is.null"), ("limit", "100")])
        inicio = en_lima(cuando)
        for fila in pendientes:
            if (fila.get("title") or "").startswith(PREFIJO_TAREA) and fila.get("due_at") \
                    and en_lima(str(fila["due_at"])) == inicio:
                return "ya_estaba"
        cuerpo = {"title": titulo, "detail": tarea.get("detail"), "due_at": cuando}
        cabeceras = {**self.headers, "Content-Type": "application/json", "Prefer": "return=minimal"}
        referencia = tarea.get("referencia")
        abierta = next((f for f in pendientes if referencia and f.get("title") == f"{TAREA_DEL_CRM} · {referencia}"), None)
        if abierta:
            respuesta = self.corregir(f"{self.url}/rest/v1/crm_tasks", headers=cabeceras, timeout=8,
                                      params=[("id", f"eq.{abierta['id']}"), ("done_at", "is.null")], json=cuerpo)
            respuesta.raise_for_status()
            return "actualizada"
        respuesta = self.publicar(f"{self.url}/rest/v1/crm_tasks", headers=cabeceras, timeout=8,
                                  json={**cuerpo, "lead_id": lead["id"], "assigned_to": lead.get("assigned_to")})
        respuesta.raise_for_status()
        return "creada"

    def tareas(self, desde, hasta):
        """[{title, due_at}] pendientes con hora entre desde y hasta (datetime con zona). Lanza si Supabase falla."""
        if not self.url or not self.headers:
            raise RuntimeError("sin Supabase")
        respuesta = self.pedir(
            f"{self.url}/rest/v1/crm_tasks", headers=self.headers, timeout=8,
            params=[("select", "title,due_at"), ("done_at", "is.null"), ("due_at", f"gte.{desde.isoformat()}"),
                    ("due_at", f"lt.{hasta.isoformat()}"), ("order", "due_at.asc"), ("limit", "500")])
        respuesta.raise_for_status()
        filas = respuesta.json()
        return filas if isinstance(filas, list) else []


def tarea_de_visita(referencia, inicio, nombre=None, preferencia=None):
    """La tarea que deja en la agenda una visita con hora preliminar: {title, detail, due_at, referencia}.

    El título solo lleva "(cliente)" entre paréntesis y el nombre que dio el cliente, si lo dio. El detalle dice que la
    hora es preliminar y que falta confirmarla; no lleva el nombre de ningún asesor ni el DNI de nadie."""
    nombre = " ".join((nombre or "").replace("(", " ").replace(")", " ").split())[:60]
    detalle = [f"Hora preliminar, por confirmar: {texto_de_dia(inicio.date())} a las {texto_de_hora(inicio.time())}.",
               "El cliente aceptó esta hora por WhatsApp con el agente. Falta gestionar la visita y confirmarle la hora, "
               "o moverla.", f"Ref. {referencia}."]
    preferencia = " ".join((preferencia or "").split())[:120]
    if preferencia and preferencia != "sin_preferencia":
        detalle.append(f"El cliente escribió: {preferencia}")
    return {"title": f"{PREFIJO_TAREA}{' con ' + nombre if nombre else ''} (cliente)", "detail": " ".join(detalle),
            "due_at": inicio.isoformat(), "referencia": referencia}


def ocupado(tareas):
    """[(inicio, fin)] en hora de Lima de las tareas pendientes."""
    tramos = []
    for tarea in tareas or []:
        if not isinstance(tarea, dict) or not tarea.get("due_at"):
            continue
        try:
            inicio = datetime.fromisoformat(str(tarea["due_at"]).replace("Z", "+00:00"))
        except ValueError:
            continue
        if inicio.tzinfo is None:
            inicio = inicio.replace(tzinfo=timezone.utc)
        inicio = inicio.astimezone(LIMA)
        minutos = DURACION_VISITA if ES_VISITA.search(tarea.get("title") or "") else DURACION_TAREA
        tramos.append((inicio, inicio + timedelta(minutes=minutos)))
    return tramos


def _se_cruza(inicio, tramos):
    fin = inicio + timedelta(minutes=DURACION_VISITA)
    return any(inicio < termina and empieza < fin for empieza, termina in tramos)


def _motivo_de_rechazo(dia, hora, ahora):
    """Por qué esa fecha u hora no se puede ofrecer, sin mirar las tareas; None si se puede."""
    hoy = ahora.date()
    if dia < hoy:
        return "esa fecha ya pasó"
    if dia > hoy + timedelta(days=DIAS_MAXIMO):
        return f"solo se coordinan visitas dentro de los próximos {DIAS_MAXIMO} días; para más adelante, un asesor"
    if hora is None:
        return None
    inicio = datetime.combine(dia, hora, LIMA)
    if hora.minute not in (0, 30):
        return "las visitas empiezan a la hora en punto o a la media"
    if hora.hour < PRIMERA_HORA or inicio + timedelta(minutes=DURACION_VISITA) > datetime.combine(
            dia, time(ULTIMA_HORA, 0), LIMA):
        return (f"las visitas son entre las {texto_de_hora(time(PRIMERA_HORA, 0))} y las "
                f"{texto_de_hora(time(ULTIMA_HORA, 0))}")
    if inicio < ahora + timedelta(minutes=ANTICIPACION):
        return "esa hora es demasiado pronto: se necesita al menos 2 horas de anticipación"
    return None


def _tramos_del_dia(agenda, dia):
    inicio = datetime.combine(dia, time(0, 0), LIMA)
    return ocupado(agenda.tareas(inicio - timedelta(hours=2), inicio + timedelta(days=1)))


def _libres(dia, franja, tramos, ahora):
    desde, hasta = FRANJAS[franja]
    horas = []
    for hora in range(desde, hasta):
        candidata = time(hora, 0)
        if _motivo_de_rechazo(dia, candidata, ahora) is None and not _se_cruza(datetime.combine(dia, candidata, LIMA),
                                                                             tramos):
            horas.append(candidata)
    return horas


def _horas(horas):
    return [{"hora": h.strftime("%H:%M"), "texto": texto_de_hora(h)} for h in horas[:MAX_HORAS]]


def consultar(agenda, fecha, franja, ahora=None):
    """Lo que devuelve la herramienta consultar_agenda. Nunca lanza.

    estado: libre (con las horas libres de esa franja), ocupada (sin hueco en la franja; trae las horas libres del
    resto del día, si hay) o no_disponible (no se pudo leer la agenda, o la fecha no se puede ofrecer)."""
    ahora = en_lima(ahora)
    if franja not in FRANJAS:
        return {"ok": False, "error": f"franja debe ser una de: {', '.join(FRANJAS)}"}
    if not (fecha or "").strip():
        return proximas(agenda, franja, ahora)
    dia = leer_fecha(fecha)
    if dia is None:
        return {"ok": False, "error": "fecha debe ser AAAA-MM-DD (mira los próximos días del contexto), o vacía si el "
                                      "cliente no dijo día"}
    motivo = _motivo_de_rechazo(dia, None, ahora)
    if motivo:
        return {"ok": False, "error": motivo}
    if agenda is None:
        return {"ok": True, "estado": NO_DISPONIBLE, "indicacion": SIN_REVISAR}
    try:
        tramos = _tramos_del_dia(agenda, dia)
    except Exception as error:  # noqa: BLE001 — sin agenda no se confirma nada; el turno sigue
        logger.warning("Agenda no disponible: %s", type(error).__name__)
        return {"ok": True, "estado": NO_DISPONIBLE, "indicacion": SIN_REVISAR}
    libres = _libres(dia, franja, tramos, ahora)
    salida = {"ok": True, "dia": texto_de_dia(dia), "fecha": dia.isoformat(),
              "duracion_de_la_visita": "1 hora"}
    if libres:
        salida.update(estado=LIBRE, horas_libres=_horas(libres),
                      indicacion="Propón al cliente una o dos de estas horas y pregúntale cuál prefiere. Cuando elija, "
                                 "registrar_visita con esa fecha y esa hora.")
        return salida
    otras = [h for h in _libres(dia, "cualquiera", tramos, ahora)] if franja != "cualquiera" else []
    salida.update(estado=OCUPADA, horas_libres=[], otras_horas_libres_ese_dia=_horas(otras),
                  indicacion=("Ese horario no tiene hueco. " + (
                      "Ofrece las otras horas libres de ese día o pregunta por otro día." if otras
                      else "Ese día no tiene hueco: pregunta por otro día y vuelve a consultar.")
                      + " No digas que la visita está registrada."))
    return salida


def proximas(agenda, franja="cualquiera", ahora=None):
    """consultar_agenda sin fecha: el cliente pidió la visita sin decir día (12/12: "quiero visitarlo" recibió "un
    asesor te confirmará el día y la hora" en vez de una hora). Devuelve las primeras horas libres de los próximos
    días, primero sábados y domingos (los días preferidos para visitar); si ninguno tiene hueco, de los otros días.
    Nunca lanza."""
    ahora = en_lima(ahora)
    if agenda is None:
        return {"ok": True, "estado": NO_DISPONIBLE, "indicacion": SIN_REVISAR}
    dias = [ahora.date() + timedelta(days=i) for i in range(DIAS_MAXIMO + 1)]
    orden = [d for d in dias if d.weekday() >= 5] + [d for d in dias if d.weekday() < 5]
    encontrados = []
    try:
        for dia in orden:
            if len(encontrados) >= DIAS_PROPUESTOS or (encontrados and dia.weekday() < 5):
                break
            libres = _libres(dia, franja, _tramos_del_dia(agenda, dia), ahora)
            if libres:
                encontrados.append((dia, libres[:HORAS_POR_DIA]))
    except Exception as error:  # noqa: BLE001 — sin agenda no se propone nada; el turno sigue
        logger.warning("Agenda no disponible: %s", type(error).__name__)
        return {"ok": True, "estado": NO_DISPONIBLE, "indicacion": SIN_REVISAR}
    if not encontrados:
        return {"ok": True, "estado": OCUPADA, "horas_libres": [],
                "indicacion": (f"No hay hueco en los próximos {DIAS_MAXIMO} días. Registra la solicitud con "
                               "registrar_visita (fecha y hora vacías) y di que un asesor confirmará el día y la hora.")}
    horas = [{"dia": texto_de_dia(dia), "fecha": dia.isoformat(), "hora": h.strftime("%H:%M"),
              "texto": texto_de_hora(h)} for dia, libres in encontrados for h in libres]
    return {"ok": True, "estado": LIBRE, "duracion_de_la_visita": "1 hora", "horas_libres": horas,
            "indicacion": ("El cliente no dijo día: propón de frente la primera de estas horas, con su día, como hora "
                           "preliminar, y pregúntale si le queda bien (puedes nombrar una segunda como alternativa). "
                           "No le preguntes qué día prefiere. Cuando acepte, registrar_visita con esa fecha y esa hora.")}


def verificar(agenda, fecha, hora, ahora=None):
    """(estado, dato) para registrar_visita con una hora: (libre, inicio), (ocupada, motivo con las horas libres del
    día) o (no_disponible, None). Nunca lanza."""
    ahora = en_lima(ahora)
    dia, hora = leer_fecha(fecha), leer_hora(hora)
    if dia is None or hora is None:
        return OCUPADA, "fecha debe ser AAAA-MM-DD y hora HH:MM (24 horas), las dos de consultar_agenda"
    motivo = _motivo_de_rechazo(dia, hora, ahora)
    if motivo:
        return OCUPADA, motivo
    if agenda is None:
        return NO_DISPONIBLE, None
    try:
        tramos = _tramos_del_dia(agenda, dia)
    except Exception as error:  # noqa: BLE001
        logger.warning("Agenda no disponible: %s", type(error).__name__)
        return NO_DISPONIBLE, None
    inicio = datetime.combine(dia, hora, LIMA)
    if _se_cruza(inicio, tramos):
        libres = ", ".join(h["texto"] for h in _horas(_libres(dia, "cualquiera", tramos, ahora)))
        return OCUPADA, ("esa hora ya está ocupada en la agenda; " + (
            f"horas libres el {texto_de_dia(dia)}: {libres}. Ofrécelas al cliente" if libres
            else f"el {texto_de_dia(dia)} no tiene hueco: pregunta por otro día y usa consultar_agenda"))
    return LIBRE, inicio
