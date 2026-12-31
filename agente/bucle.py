"""El bucle del agente (docs/AGENTE_IA_PROPUESTA.md §2.2 y §2.7): un turno de WhatsApp de principio a fin, sin enviar
nada ni escribir en Supabase.

    1. Memoria del lead (agente/memoria.py) e historial (últimos 12 mensajes).
    2. Precarga: la unidad en foco y su ficha_unidad van en el contexto, así la mayoría de los turnos es una sola
       llamada al modelo.
    3. Modelo ⇄ herramientas, como máximo MAX_LLAMADAS llamadas (3 rondas + 1 reintento). Las escrituras quedan
       pendientes en Herramientas.acciones; nada se ejecuta todavía.
    4. El modelo termina con la herramienta responder {mensaje, hechos_usados}.
    5. Guardas G1–G7 (agente/guardas.py). Si fallan, un reintento con el motivo; si vuelven a fallar, responde la v1.
    6. Resultado: el plan (texto, ficha escrita por el código, fotos aprobadas), las escrituras pendientes y el estado
       nuevo de conversation_sessions (memoria del agente + campos de la v1).

Responde la v1 (Resultado.origen == "v1", con el motivo) cuando no hay modelo, el proveedor falla (se prueba el modelo
de respaldo si hay tiempo), se pasan los 20 s, una herramienta pierde su fuente, la salida no es válida, se agotan las
rondas o las guardas fallan dos veces. En ese caso no hay escrituras ni estado: la v1 decide el turno como hoy.

Aquí no se importa app.py: quien llama (el webhook, en la fase 4) pasa el inventario y corre la v1 si hace falta.
"""
import copy
import json
import logging
import re
import time
from dataclasses import dataclass, field

from agente import busqueda, guardas, instrucciones, memoria as memorias, tarjeta
from agente.datos import ANUNCIO, CAMPANA, CONFIRMADO, MARCA
from agente.escritura import MAX_FOTOS
from agente.ficha import Fichas, sin_pregunta_de_cierre
from agente.herramientas import DE_BUSQUEDA, ESPECIFICACIONES, Herramientas, validar
from agente.modelos import ErrorDelModelo, costo

logger = logging.getLogger("arenz.agente")

LIMITE_SEGUNDOS = 20.0      # §2.9: tope del turno; pasado, responde la v1
MAX_LLAMADAS = 4            # 3 rondas con herramientas + 1 reintento por las guardas
MINIMO_PARA_LLAMAR = 1.5    # segundos: con menos no vale la pena otra llamada

RESPONDER = {
    "nombre": "responder",
    "descripcion": "Tu respuesta final al cliente. Llámala una sola vez, al final, cuando ya tengas los datos. El código "
                   "revisa cifras, datos internos, promesas y forma antes de enviarla.",
    "parametros": {
        "type": "object",
        "properties": {
            "mensaje": {"type": "string", "description": "El mensaje de WhatsApp para el cliente."},
            "hechos_usados": {"type": "array", "items": {"type": "string"},
                              "description": "Los nombres de los datos que usaste (precio, area, piso, "
                                             "estacionamiento, bono…); vacío si no usaste datos de la unidad."},
        },
        "required": ["mensaje", "hechos_usados"],
        "additionalProperties": False,
    },
}

# Motivos de respaldo a la v1 (se registran para la evaluación y el informe de la sombra).
SIN_MODELO, SIN_TEXTO, ERROR_MODELO, TIEMPO = "sin_modelo", "sin_texto", "error_modelo", "tiempo"
HERRAMIENTA, SALIDA_INVALIDA, RONDAS, GUARDAS = "herramienta", "salida_invalida", "rondas", "guardas"

# "No me escriban": un pedido de no ser contactado lo cierra el código, sin modelo, con el texto aprobado de la v1
# (app.customer_pause_reply) y la etapa do_not_contact (motivo no_contactar). Solo formas que piden
# no recibir mensajes: "el asesor no me escribió" o "no escribí bien" no lo son. Si a la vez pide otro medio
# ("no me escriban, llámenme"), decide el modelo: puede ser un pedido de llamada.
NO_CONTACTAR = re.compile(
    r"\bno\s+(?:me|nos)\s+(?:(?:vuelvas?|vuelvan|sigas?|sigan)\s+(?:a\s+)?)?"
    r"(?:escrib(?:a|as|an|ir|iendo)|contact(?:e|es|en|ar|ando)|mand(?:e|es|en)\s+m[aá]s)\b"
    r"|\bdej(?:a|e|en)\s+de\s+(?:escribir|contactar|mandar|enviar)(?:me|nos)\b"
    r"|\bno\s+(?:quiero|deseo)\s+(?:que\s+me\s+(?:sigan\s+)?(?:escrib|contact)\w*|recibir\s+m[aá]s\s+mensajes)",
    re.IGNORECASE)
OTRO_MEDIO = re.compile(r"\bll[aá]m\w*|\bcorreo\b|\be-?mail\b|\bvisit\w*", re.IGNORECASE)
RESPUESTA_NO_CONTACTAR = f"Entendido. Respetaré tu decisión y cierro esta consulta. Gracias por escribir a {MARCA}."


@dataclass
class Resultado:
    origen: str                         # agente | v1
    motivo: str = None                  # por qué respondió la v1
    detalle: str = ""                   # el error del proveedor, sin datos del cliente
    mensaje: str = ""                   # lo que escribió la IA y pasó las guardas
    ficha: str = None                   # la ficha escrita por el código, si se envía en este turno
    listado: str = None                 # la lista de opciones escrita por el código (lo que ve el cliente)
    listado_guardado: str = None        # la misma lista con las marcas "Ref." de la v1 (lo que queda en el historial)
    fotos: list = field(default_factory=list)       # [{reference, url}] solo aprobadas
    escrituras: list = field(default_factory=list)  # acciones pendientes, para el commit atómico del webhook
    estado: dict = None                 # conversation_sessions.state después del turno
    plan: dict = None                   # en la forma de la v1: {text, stored, photos}
    hechos_usados: list = field(default_factory=list)
    modelo: str = ""
    llamadas: int = 0
    uso: list = field(default_factory=list)
    costo: float = 0.0
    segundos: float = 0.0
    guardas: list = field(default_factory=list)     # fallos de las guardas en este turno ("G1: …")
    registro: list = field(default_factory=list)    # llamadas a herramientas (para la evaluación)

    @property
    def respaldo(self):
        return self.origen == "v1"


class _Respaldo(Exception):
    def __init__(self, motivo, detalle=""):
        super().__init__(motivo)
        self.motivo = motivo
        self.detalle = detalle


class _Turno:
    """Lo que se acumula durante el turno, entre intentos y modelos."""

    def __init__(self, reloj, limite):
        self.reloj = reloj
        self.inicio = reloj()
        self.limite = limite
        self.llamadas = 0
        self.uso = []
        self.guardas = []
        self.registro = []
        self.modelo = ""

    def restante(self):
        return self.limite - (self.reloj() - self.inicio)

    def segundos(self):
        return round(self.reloj() - self.inicio, 3)


class LecturasDelTurno:
    """El inventario durante un turno: cada dato se pide una sola vez a Supabase y se reutiliza en la precarga, las
    guardas y la ficha. Cada lectura es una consulta por red: el 26/12, un turno con ficha hacía unas 16 y tardaba 5 s
    más que uno sin ella con la misma respuesta del modelo. No guarda nada entre turnos."""
    REPETIDAS = {"unit_item", "card_row", "ad_facts", "active_campaign_references"}

    def __init__(self, inventario):
        self._inventario = inventario
        self._leido = {}

    def __getattr__(self, nombre):
        funcion = getattr(self._inventario, nombre)
        if nombre not in self.REPETIDAS:
            return funcion

        def leer(*argumentos):
            clave = (nombre, *argumentos)
            if clave not in self._leido:
                self._leido[clave] = funcion(*argumentos)
            return copy.deepcopy(self._leido[clave])
        return leer

    def photos_for_reference(self, referencia, limit=5):
        """Las fotos aprobadas ya vienen con la unidad (unit_item), en su orden: no hace falta pedirlas otra vez."""
        medios = ((self.unit_item(referencia) or {}).get("public") or {}).get("media")
        if medios is None:
            return self._inventario.photos_for_reference(referencia, limit=limit)
        return [m["media_url"] for m in medios if m.get("media_type") == "photo"][:limit]


def _conversacion(historial):
    """El historial en el formato neutro de agente/modelos.py, sin dos mensajes seguidos del mismo rol."""
    salida = []
    for turno in historial:
        rol = "usuario" if turno["rol"] == "cliente" else "asistente"
        if salida and salida[-1]["rol"] == rol:
            salida[-1]["texto"] += "\n" + turno["texto"]
        else:
            salida.append({"rol": rol, "texto": turno["texto"]})
    return salida


def _precargar(herramientas, memoria):
    """La unidad por la que escribe el cliente y su ficha_unidad, registradas como salidas de herramienta del turno.

    Con un Buscador (AGENTE_IA=on), un lead sin unidad en foco escribe sin anuncio: no se adivina una campaña, se le
    pregunta qué busca."""
    if herramientas.buscador and not memoria.get("unidad_en_foco"):
        unidad = {"referencia": {"valor": None, "fuente": None, "estado": "sin_dato"}, "candidatas": [],
                  "nota": "El cliente no escribe por un anuncio: pregúntale qué busca (distrito, presupuesto y "
                          "dormitorios) y usa buscar_inventario."}
        herramientas.registro.append({"nombre": "unidad_del_anuncio", "argumentos": {}, "resultado": unidad})
        return unidad, None
    unidad = herramientas.ejecutar("unidad_del_anuncio", {})
    referencia = unidad.get("referencia") if isinstance(unidad, dict) else None
    if not isinstance(referencia, dict) or referencia.get("estado") != CONFIRMADO:
        return unidad, None
    ficha = herramientas.ejecutar("ficha_unidad", {"referencia": referencia["valor"]})
    if ficha.get("encontrada"):
        memoria["unidad_en_foco"] = referencia["valor"]
        memoria["distrito_en_foco"] = (ficha.get("distrito") or {}).get("valor")
        if referencia.get("fuente") in (CAMPANA, ANUNCIO) and not memoria.get("campana"):
            memoria["campana"] = referencia["valor"]
    return unidad, ficha


def _internos(inventario, registro, cache):
    """Los nombres internos de las tarjetas de las unidades consultadas en el turno (para la guarda G4)."""
    nombres = []
    for llamada in registro:
        referencia = (llamada.get("argumentos") or {}).get("referencia") if isinstance(llamada.get("argumentos"),
                                                                                       dict) else None
        if llamada.get("nombre") != "ficha_unidad" or not referencia:
            continue
        if referencia not in cache:
            try:
                fila = inventario.card_row(referencia) or {}
            except Exception as error:  # noqa: BLE001 — sin la tarjeta no se puede revisar G4: responde la v1
                raise _Respaldo(HERRAMIENTA, type(error).__name__) from None
            cache[referencia] = tarjeta.datos_internos(fila.get("card_desc") or "")
        nombres += cache[referencia]
    return nombres


def _argumentos(llamada):
    argumentos = llamada.get("argumentos")
    if isinstance(argumentos, str):
        try:
            argumentos = json.loads(argumentos or "{}")
        except ValueError:
            return None
    return argumentos


def _ofertas(mensaje):
    """Lo que se ofrece en las preguntas del mensaje (visita, fotos, asesor), para no insistir."""
    ofrecido = []
    for pregunta in guardas.preguntas(mensaje):
        texto = pregunta.casefold()
        for clave, palabra in (("visita", "visita"), ("fotos", "foto"), ("asesor", "asesor"), ("llamada", "te llamo"),
                               ("llamada", "puedo llamar")):
            if palabra in texto:
                ofrecido.append(clave)
    return ofrecido


def _fotos_de_la_ficha(inventario, memoria, referencia):
    """La tanda de fotos aprobadas que acompaña a la ficha (las que el cliente aún no recibió)."""
    aprobadas = list(inventario.photos_for_reference(referencia, limit=50) or [])
    ya = memoria.setdefault("fotos_enviadas", {}).setdefault(referencia, [])
    nuevas = [u for u in aprobadas if u not in ya][:MAX_FOTOS]
    ya.extend(nuevas)
    return nuevas


def _resultado(turno, inventario, estado, texto, memoria, herramientas, argumentos, fichas):
    mensaje = argumentos["mensaje"].strip()
    hechos = [str(h) for h in argumentos.get("hechos_usados") or []]
    ficha, fotos, listado, listado_guardado = None, [], None, None
    try:
        for accion in herramientas.acciones:
            if accion["tipo"] == "mostrar_opciones":
                listado, listado_guardado = busqueda.listado(inventario, memoria, accion["referencias"], MARCA)
            elif accion["tipo"] == "enviar_ficha":
                ficha = fichas.ficha(accion["referencia"])
                if ficha and (guardas.visita_en_curso(herramientas.registro)
                              or accion["referencia"] in (memoria.get("visitas") or [])):
                    ficha = sin_pregunta_de_cierre(ficha)   # ya pidió la visita: no se le vuelve a ofrecer
                fotos += [{"reference": accion["referencia"], "url": u}
                          for u in _fotos_de_la_ficha(inventario, memoria, accion["referencia"])]
            elif accion["tipo"] == "enviar_fotos":
                fotos += [{"reference": accion["referencia"], "url": u} for u in accion["urls"]]
    except Exception as error:  # noqa: BLE001 — sin ficha o sin fotos el turno no se puede cumplir
        raise _Respaldo(HERRAMIENTA, type(error).__name__) from None
    dicho = memoria.setdefault("dicho", [])
    for hecho in hechos + (["precio", "estacionamiento", "amoblado", "operacion"] if ficha else []):
        clave = guardas.nombre_de_dato(hecho)
        if clave and clave not in dicho:
            dicho.append(clave)
    for campo in guardas.objetivos_preguntados(mensaje):
        memoria.setdefault("preguntado", {}).setdefault(campo, []).append(int(memoria.get("turnos") or 0))
    memoria.setdefault("ofrecido", []).extend(_ofertas(mensaje) + (_ofertas(ficha) if ficha else []))
    saliente = "\n\n".join(p for p in (mensaje, listado_guardado, ficha) if p)
    visible = "\n\n".join(p for p in (mensaje, listado, ficha) if p)
    return Resultado(
        origen="agente", mensaje=mensaje, ficha=ficha, listado=listado, listado_guardado=listado_guardado, fotos=fotos,
        escrituras=copy.deepcopy(herramientas.acciones), estado=memorias.a_estado_v1(memoria, estado, texto, saliente),
        plan={"text": visible, "stored": saliente, "photos": fotos}, hechos_usados=hechos, modelo=turno.modelo,
        llamadas=turno.llamadas, uso=turno.uso, costo=round(sum(costo(u) or 0 for u in turno.uso), 6),
        segundos=turno.segundos(), guardas=[str(f) for f in turno.guardas], registro=turno.registro)


def pedido_fijo(con_busqueda=False):
    """La parte del pedido que no cambia entre clientes ni turnos: (instrucciones, herramientas). La usa también la
    llamada que mantiene listo el modelo (modelos.mantener_listo): tiene que ser idéntica a la de un turno."""
    herramientas = ESPECIFICACIONES + (DE_BUSQUEDA if con_busqueda else [])
    sistema = instrucciones.INSTRUCCIONES_CON_BUSQUEDA if con_busqueda else instrucciones.INSTRUCCIONES
    return sistema, copy.deepcopy(herramientas) + [copy.deepcopy(RESPONDER)]


def _intento(turno, adaptador, inventario, estado, texto, base, historial, mensajes_cliente, referido, nombre_valido,
             fichas, buscador=None, agenda=None, ahora=None, distrito_valido=None):
    """Un intento completo con un modelo. Devuelve el Resultado o lanza _Respaldo."""
    turno.modelo = getattr(adaptador, "modelo", "")
    memoria = copy.deepcopy(base)
    herramientas = Herramientas(inventario, memoria, mensajes_cliente, referido=referido, nombre_valido=nombre_valido,
                                buscador=buscador, agenda=agenda, ahora=ahora, distrito_valido=distrito_valido)
    turno.registro = herramientas.registro
    unidad, ficha = _precargar(herramientas, memoria)
    if herramientas.fallo:
        raise _Respaldo(HERRAMIENTA, "precarga")
    primer_contacto = not any(t["rol"] == "bot" for t in historial)
    conversacion = _conversacion(historial)
    ultimo = {"rol": "usuario", "texto": instrucciones.contexto(memoria, unidad, ficha, primer_contacto, texto,
                                                               busqueda=bool(buscador), ahora=ahora)}
    if conversacion and conversacion[-1]["rol"] == "usuario":
        conversacion[-1]["texto"] += "\n\n" + ultimo["texto"]
    else:
        conversacion.append(ultimo)
    sistema, especificaciones = pedido_fijo(bool(buscador))
    internos_cache = {}
    reintentado = False
    while True:
        if turno.llamadas >= MAX_LLAMADAS:
            raise _Respaldo(RONDAS)
        restante = turno.restante()
        if restante < MINIMO_PARA_LLAMAR:
            raise _Respaldo(TIEMPO)
        try:
            respuesta = adaptador.responder(sistema, conversacion, especificaciones,
                                            limite=restante)
        except ErrorDelModelo as error:
            raise _Respaldo(ERROR_MODELO, str(error)) from None
        turno.llamadas += 1
        turno.uso.append(respuesta.uso)
        if turno.restante() < 0:
            raise _Respaldo(TIEMPO)
        conversacion.append(respuesta.turno)

        final, resultados = None, []
        for llamada in respuesta.llamadas:
            if llamada.get("nombre") == "responder":
                if final is None:
                    final = llamada
                else:
                    resultados.append({"id": llamada.get("id"), "error": True,
                                       "contenido": {"ok": False, "error": "llama a responder una sola vez"}})
                continue
            salida = herramientas.ejecutar(llamada.get("nombre"), llamada.get("argumentos"))
            resultados.append({"id": llamada.get("id"), "contenido": salida, "error": salida.get("ok") is False})
        if herramientas.fallo:
            raise _Respaldo(HERRAMIENTA, "fuente_no_disponible")

        if final is None and not respuesta.llamadas:
            if not respuesta.texto:
                raise _Respaldo(SALIDA_INVALIDA, "respuesta vacía")
            argumentos = {"mensaje": respuesta.texto, "hechos_usados": []}
        elif final is None:
            conversacion.append({"rol": "herramientas", "resultados": resultados})
            continue
        else:
            argumentos = _argumentos(final)

        problema = validar(RESPONDER["parametros"], argumentos)
        if problema:
            fallos = [guardas.Fallo("formato", f"responder: {problema}")]
        else:
            revision = guardas.Revision(
                mensaje=argumentos["mensaje"], hechos_usados=argumentos["hechos_usados"],
                registro=herramientas.registro, acciones=herramientas.acciones, memoria_antes=base, memoria=memoria,
                historial=historial, mensajes_cliente=mensajes_cliente,
                internos=_internos(inventario, herramientas.registro, internos_cache))
            revision.mensaje = argumentos["mensaje"] = guardas.sin_preguntas_de_mas(revision)
            fallos = guardas.revisar(revision)
        if not fallos:
            return _resultado(turno, inventario, estado, texto, memoria, herramientas, argumentos, fichas)
        turno.guardas.extend(fallos)
        if reintentado:
            raise _Respaldo(GUARDAS, ", ".join(guardas.resumen(fallos)))
        reintentado = True
        motivo = guardas.motivo_para_la_ia(fallos)
        if final is not None:
            resultados.append({"id": final.get("id"), "error": True, "contenido": {"ok": False, "error": motivo}})
            conversacion.append({"rol": "herramientas", "resultados": resultados})
        else:
            conversacion.append({"rol": "usuario", "texto": f"[Sistema] {motivo}"})


def atender(modelo, inventario, estado, texto, filas=None, lead_crm=None, referido=None, modelo_de_respaldo=None,
            nombre_valido=None, fichas=None, reloj=time.monotonic, limite=LIMITE_SEGUNDOS, buscador=None, foco=None,
            ahora=None, agenda=None, distrito_valido=None):
    """Un turno del agente.

    modelo, modelo_de_respaldo: adaptadores de agente/modelos.py (o cualquier objeto con responder()); None si falta
    la clave. inventario: el contrato de app.InventoryStore. estado: conversation_sessions.state. texto: el mensaje
    del cliente. filas: conversation_messages de la conversación, más antiguas primero. lead_crm: la fila de crm_leads
    (full_name y full_name_source). referido: el referral de Meta (headline, body). nombre_valido: validación adicional
    del nombre (app.bare_name). fichas: agente.ficha.Fichas con su almacén, para reutilizar la ficha guardada.
    buscador: agente.busqueda.Buscador (AGENTE_IA=on): ofrece buscar_inventario y mostrar_opciones. foco: la unidad
    del anuncio por el que escribe un lead sin campaña, si el agente aún no tiene una unidad en foco. ahora: cuándo llegó
    el mensaje (la sombra lo atiende después); con eso se sabe si un adjunto del historial es de recién o de hace días.
    agenda: agente.agenda.Agenda (las tareas pendientes del CRM); sin ella el agente no confirma ninguna hora de visita.
    distrito_valido: app.canonical_district, para guardar la zona donde busca el cliente con el nombre del distrito.
    """
    turno = _Turno(reloj, limite)
    inventario = LecturasDelTurno(inventario)
    fichas = Fichas(inventario, fichas.almacen if fichas else None)
    texto = (texto or "").strip()
    if not texto:
        return _a_la_v1(turno, SIN_TEXTO)
    modelos = [m for m in (modelo, modelo_de_respaldo) if m is not None]
    if not modelos:
        return _a_la_v1(turno, SIN_MODELO)
    base = memorias.cargar(estado, lead_crm)
    if NO_CONTACTAR.search(texto) and not OTRO_MEDIO.search(texto):
        return _no_contactar(turno, inventario, estado, texto, base, fichas)
    if foco and not base.get("unidad_en_foco"):
        base["unidad_en_foco"] = foco
    historial = memorias.historial(filas, ahora=ahora)
    if historial and historial[-1]["rol"] == "cliente" and historial[-1]["texto"] == texto:
        historial = historial[:-1]   # el webhook ya guardó el mensaje entrante
    # Un aviso de adjunto no es algo que el cliente escribió: no sirve de cita.
    mensajes_cliente = [texto] + [t["texto"] for t in reversed(historial)
                                  if t["rol"] == "cliente" and not t.get("aviso")]
    respaldo = None
    for adaptador in modelos:
        try:
            resultado = _intento(turno, adaptador, inventario, estado, texto, base, historial, mensajes_cliente,
                                 referido, nombre_valido, fichas, buscador, agenda, ahora, distrito_valido)
        except _Respaldo as motivo:
            respaldo = motivo
            if motivo.motivo != ERROR_MODELO:
                break
            logger.warning("Agente: el modelo %s falló (%s)", turno.modelo, motivo.detalle)
            continue
        _registrar(resultado)
        return resultado
    return _a_la_v1(turno, respaldo.motivo, respaldo.detalle)


def _no_contactar(turno, inventario, estado, texto, base, fichas):
    """El cierre de un pedido de no ser contactado: sin modelo y siempre igual."""
    memoria = copy.deepcopy(base)
    herramientas = Herramientas(inventario, memoria, [texto])
    turno.registro = herramientas.registro
    if herramientas.ejecutar("cerrar_conversacion", {"motivo": "no_le_interesa"}).get("ok") is False:
        return _a_la_v1(turno, HERRAMIENTA, "cierre")
    memoria["cerrada"] = "no_contactar"   # campana.CIERRE_SIN_CONTACTO: este motivo solo lo pone el código, no la IA
    resultado = _resultado(turno, inventario, estado, texto, memoria, herramientas,
                           {"mensaje": RESPUESTA_NO_CONTACTAR, "hechos_usados": []}, fichas)
    _registrar(resultado)
    return resultado


def _a_la_v1(turno, motivo, detalle=""):
    resultado = Resultado(origen="v1", motivo=motivo, detalle=detalle, modelo=turno.modelo, llamadas=turno.llamadas,
                          uso=turno.uso, costo=round(sum(costo(u) or 0 for u in turno.uso), 6),
                          segundos=turno.segundos(), guardas=[str(f) for f in turno.guardas],
                          registro=turno.registro)
    _registrar(resultado)
    return resultado


def _registrar(resultado):
    """Una línea por turno, sin texto del cliente ni del bot."""
    logger.info("Agente: origen=%s motivo=%s modelo=%s llamadas=%s segundos=%.2f costo=%.5f guardas=%s escrituras=%s",
                resultado.origen, resultado.motivo or "-", resultado.modelo or "-", resultado.llamadas,
                resultado.segundos, resultado.costo or 0,
                ",".join(dict.fromkeys(g.split(":")[0] for g in resultado.guardas)) or "-",
                ",".join(a.get("tipo", "?") for a in resultado.escrituras) or "-")
