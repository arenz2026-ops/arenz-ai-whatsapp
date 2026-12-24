"""Registro de herramientas del agente: especificación neutra (para cualquier proveedor), validación de argumentos y
ejecución.

Los esquemas son estrictos (todas las propiedades obligatorias, sin propiedades extra), como piden el modo `strict`
de OpenAI y de Anthropic; aun así el código valida cada llamada antes de ejecutarla y devuelve el error a la IA en
lugar de ejecutar algo mal formado. Una fuente caída (inventario, Supabase) no se disimula: la llamada responde
fuente_no_disponible y `fallo` queda en True, para que el bucle de la fase 3 vuelva a la v1.
"""
import copy
import json
import logging

from agente import agenda as agendas, busqueda, lectura
from agente.escritura import CAMPOS, MAX_FOTOS, MOTIVOS_DE_CIERRE, SIN_PREFERENCIA, TIPOS_DE_DERIVACION, Escritura

logger = logging.getLogger("arenz.agente")


def _objeto(propiedades):
    return {"type": "object", "properties": propiedades, "required": list(propiedades), "additionalProperties": False}


REFERENCIA = {"type": "string", "description": "Referencia pública de la unidad, p. ej. C2-D5ACE8F77103."}

ESPECIFICACIONES = [
    {"nombre": "unidad_del_anuncio",
     "descripcion": "La unidad por la que escribe el cliente (la que está en foco o la del anuncio de Meta). Úsala al "
                    "inicio antes de hablar de un departamento.",
     "parametros": _objeto({})},
    {"nombre": "ficha_unidad",
     "descripcion": "Todos los datos públicos de una unidad, cada uno con fuente y estado (confirmado, por_confirmar, "
                    "sin_dato). Toda cifra que digas sale de aquí; si un dato es sin_dato, dilo y ofrece un asesor.",
     "parametros": _objeto({"referencia": REFERENCIA})},
    {"nombre": "datos_del_anuncio",
     "descripcion": "Las líneas aprobadas del anuncio de la unidad (sin precio ni metraje, que están en ficha_unidad).",
     "parametros": _objeto({"referencia": REFERENCIA})},
    {"nombre": "respuesta_aprobada",
     "descripcion": "El texto aprobado para un tema (financiamiento, bono, cuota inicial, requisitos, legal, alquiler, "
                    "negociación, visitas…). Úsalo tal cual; si no hay texto, ofrece un asesor.",
     "parametros": _objeto({"tema": {"type": "string", "enum": list(lectura.TEMAS)},
                            "referencia": {"type": "string",
                                           "description": "Referencia de la unidad en foco, o cadena vacía."}})},
    {"nombre": "guardar_dato_del_lead",
     "descripcion": "Guarda un dato que el cliente dio, con la cita literal de su mensaje. El nombre solo si el "
                    "cliente lo dijo como su nombre. zona: el distrito o los distritos donde busca, separados por "
                    "comas. presupuesto: el monto que escribió, con su moneda si la dijo.",
     "parametros": _objeto({"campo": {"type": "string", "enum": list(CAMPOS)},
                            "valor": {"type": "string", "description": "El dato, breve."},
                            "cita": {"type": "string",
                                     "description": "Las palabras exactas del cliente que lo dicen."}})},
    {"nombre": "enviar_ficha",
     "descripcion": "Envía la ficha completa de la unidad (la escribe el código). No repitas sus datos en tu texto.",
     "parametros": _objeto({"referencia": REFERENCIA})},
    {"nombre": "enviar_fotos",
     "descripcion": f"Envía fotos aprobadas de la unidad que el cliente aún no recibió (de 1 a {MAX_FOTOS}).",
     "parametros": _objeto({"referencia": REFERENCIA,
                            "cantidad": {"type": "integer", "description": f"De 1 a {MAX_FOTOS}."}})},
    {"nombre": "consultar_agenda",
     "descripcion": "Revisa la agenda del asesor (un día, o los próximos si el cliente no dijo día) y devuelve las "
                    "horas libres para una visita. Úsala en cuanto el cliente pida visitar, y "
                    "siempre antes de proponer, aceptar o registrar un día u hora de visita: nunca ofrezcas una hora "
                    "que no salga de aquí.",
     "parametros": _objeto({"fecha": {"type": "string",
                                      "description": "El día que pidió el cliente, AAAA-MM-DD (del contexto del turno), o cadena "
                                                     "vacía si no dijo día: devuelve las primeras horas libres, "
                                                     "primero de sábado y domingo."},
                            "franja": {"type": "string", "enum": list(agendas.FRANJAS),
                                       "description": "manana (hasta la 1 p. m.), tarde o cualquiera."}})},
    {"nombre": "registrar_visita",
     "descripcion": "Registra la visita cuando el cliente la acepta (solo unidades de entrega inmediata). Con fecha y "
                    "hora, el código vuelve a revisar la agenda y solo la registra si esa hora sigue libre. Sin fecha "
                    "ni hora queda una solicitud que un asesor confirmará: no la des por agendada. Sin registrarla, "
                    "nunca digas que la visita está registrada o coordinada.",
     "parametros": _objeto({"referencia": REFERENCIA,
                            "preferencia": {"type": "string",
                                            "description": "Día u hora que dijo el cliente, literal, o "
                                                           f"{SIN_PREFERENCIA}."},
                            "fecha": {"type": "string",
                                      "description": "AAAA-MM-DD de la hora libre que eligió el cliente (de "
                                                     "consultar_agenda), o cadena vacía."},
                            "hora": {"type": "string",
                                     "description": "HH:MM (24 horas) de la hora libre que eligió el cliente (de "
                                                    "consultar_agenda), o cadena vacía."}})},
    {"nombre": "agendar_llamada",
     "descripcion": "Agenda la llamada del asesor a la hora que eligió el cliente (después de preguntarle \"¿a qué "
                    "hora te llamo?\"). El código revisa la agenda: si esa hora choca, devuelve horas cercanas libres "
                    "para proponerle. Sin llamarla, nunca digas que lo llamarán a una hora.",
     "parametros": _objeto({"fecha": {"type": "string",
                                      "description": "AAAA-MM-DD del día que eligió el cliente (del contexto del turno)."},
                            "hora": {"type": "string", "description": "HH:MM (24 horas) de la hora que eligió."},
                            "cita": {"type": "string",
                                     "description": "Las palabras exactas del cliente con el día o la hora."}})},
    {"nombre": "derivar_a_asesor",
     "descripcion": "Pide que un asesor contacte al cliente. Sin llamarla, nunca digas que un asesor se comunicará.",
     "parametros": _objeto({"tipo": {"type": "string", "enum": list(TIPOS_DE_DERIVACION)},
                            "motivo": {"type": "string", "description": "Una frase para el asesor."}})},
    {"nombre": "cerrar_conversacion",
     "descripcion": "Cierra la conversación cuando el cliente no sigue (lo pensará, no le interesa, solo alquila…).",
     "parametros": _objeto({"motivo": {"type": "string", "enum": list(MOTIVOS_DE_CIERRE)}})},
]
# Fase 6 (AGENTE_IA=on): solo se ofrecen con un Buscador (agente/busqueda.py).
DE_BUSQUEDA = [
    {"nombre": "buscar_inventario",
     "descripcion": "Busca departamentos en venta con lo que pidió el cliente. Cada criterio tiene que ser lo que él "
                    "dijo: si falta el distrito, el presupuesto o la moneda, pregúntalo en vez de suponerlo. Devuelve "
                    "hasta 3 opciones nuevas, el total y lo que no se puede confirmar.",
     "parametros": _objeto({
         "distritos": {"type": "array", "items": {"type": "string"},
                       "description": f"Hasta {busqueda.MAX_DISTRITOS} distritos de Lima que nombró el cliente; vacío "
                                      "solo si dijo que le da igual el distrito."},
         "presupuesto": {"type": "integer", "description": "El monto máximo que dijo el cliente (300 mil = 300000)."},
         "moneda": {"type": "string", "enum": list(busqueda.MONEDAS), "description": "PEN (soles) o USD (dólares)."},
         "dormitorios": {"type": "integer", "description": "Mínimo de dormitorios que pidió, o 0 si no lo dijo."},
         "cochera": {"type": "boolean", "description": "true solo si pidió cochera o estacionamiento."},
         "piso_max": {"type": "integer", "description": "Piso más alto que acepta, o 0 si no lo dijo."},
         "entrega": {"type": "string", "enum": list(busqueda.ENTREGAS),
                     "description": "inmediata (ya entregado), futura (en construcción) o cualquiera."}})},
    {"nombre": "mostrar_opciones",
     "descripcion": "Envía al cliente la lista numerada de opciones de buscar_inventario (la escribe el código, con "
                    "precio, dormitorios, área y entrega, y la pregunta para elegir). Tu mensaje la acompaña en una "
                    "frase, sin datos de las opciones y sin preguntas.",
     "parametros": _objeto({"referencias": {"type": "array", "items": {"type": "string"},
                                            "description": f"De 1 a {busqueda.MAX_OPCIONES} referencias de la "
                                                           "última búsqueda."}})},
]
POR_NOMBRE = {e["nombre"]: e for e in ESPECIFICACIONES + DE_BUSQUEDA}
ESCRITURA = {"guardar_dato_del_lead", "enviar_ficha", "enviar_fotos", "registrar_visita", "agendar_llamada",
             "derivar_a_asesor",
             "cerrar_conversacion", "mostrar_opciones"}
TIPOS = {"string": str, "integer": int, "boolean": bool, "object": dict, "array": list}


def validar(esquema, argumentos):
    """None si los argumentos cumplen el esquema (objeto plano con string, integer, boolean, enum y listas de un tipo);
    si no, el motivo."""
    if not isinstance(argumentos, dict):
        return "los argumentos deben ser un objeto JSON"
    propiedades = esquema.get("properties", {})
    sobran = sorted(set(argumentos) - set(propiedades))
    if sobran and esquema.get("additionalProperties") is False:
        return f"argumentos desconocidos: {', '.join(sobran)}"
    faltan = [p for p in esquema.get("required", []) if p not in argumentos]
    if faltan:
        return f"faltan argumentos: {', '.join(faltan)}"
    for nombre, regla in propiedades.items():
        valor = argumentos[nombre]
        tipo = TIPOS.get(regla.get("type"))
        if tipo and (not isinstance(valor, tipo) or (tipo is int and isinstance(valor, bool))):
            return f"{nombre} debe ser {regla.get('type')}"
        if "enum" in regla and valor not in regla["enum"]:
            return f"{nombre} debe ser uno de: {', '.join(map(str, regla['enum']))}"
        elemento = TIPOS.get((regla.get("items") or {}).get("type"))
        if tipo is list and elemento and not all(isinstance(v, elemento) for v in valor):
            return f"{nombre} debe ser una lista de {regla['items']['type']}"
    return None


class Herramientas:
    """Las herramientas de un turno, sobre un inventario y la memoria de la conversación.

    registro: cada llamada con sus argumentos y su resultado (las guardas de la fase 3 comprueban las cifras de la
    respuesta contra estos resultados). acciones: las escrituras pendientes (simuladas en la fase 2).
    """

    def __init__(self, inventario, memoria, mensajes_cliente, referido=None, nombre_valido=None, buscador=None,
                 agenda=None, ahora=None, distrito_valido=None):
        self.inventario = inventario
        self.agenda = agenda
        self.ahora = ahora
        self.memoria = memoria
        self.referido = referido
        self.buscador = buscador
        self.mensajes_cliente = [m for m in mensajes_cliente or [] if isinstance(m, str) and m.strip()]
        self.escritura = Escritura(inventario, memoria, mensajes_cliente, nombre_valido=nombre_valido, agenda=agenda,
                                   ahora=ahora, distrito_valido=distrito_valido)
        self.registro = []
        self.fallo = False

    @staticmethod
    def especificaciones():
        return copy.deepcopy(ESPECIFICACIONES)

    def ofrecidas(self):
        """Las herramientas de este turno: las de búsqueda solo con un Buscador (AGENTE_IA=on)."""
        return copy.deepcopy(ESPECIFICACIONES + (DE_BUSQUEDA if self.buscador else []))

    @property
    def acciones(self):
        return self.escritura.acciones

    def ejecutar(self, nombre, argumentos):
        """El resultado de la herramienta (siempre un dict serializable); nunca lanza."""
        if isinstance(argumentos, str):
            try:
                argumentos = json.loads(argumentos or "{}")
            except ValueError:
                argumentos = None
        especificacion = POR_NOMBRE.get(nombre)
        if especificacion in DE_BUSQUEDA and not self.buscador:
            especificacion = None
        if nombre == "registrar_visita" and isinstance(argumentos, dict):
            # Sin fecha ni hora es una solicitud sin hora revisada: nunca una visita agendada.
            argumentos = {"fecha": "", "hora": "", **argumentos}
        if not especificacion:
            resultado = {"ok": False, "error": f"herramienta desconocida: {nombre}"}
        else:
            motivo = validar(especificacion["parametros"], argumentos)
            if motivo:
                resultado = {"ok": False, "error": motivo}
            else:
                try:
                    resultado = self._llamar(nombre, argumentos)
                except Exception as error:  # noqa: BLE001 — una fuente caída no debe tumbar el turno
                    logger.warning("Herramienta %s sin fuente: %s", nombre, type(error).__name__)
                    self.fallo = True
                    resultado = {"ok": False, "error": "fuente_no_disponible"}
        self.registro.append({"nombre": nombre, "argumentos": argumentos, "resultado": resultado})
        return resultado

    def _llamar(self, nombre, argumentos):
        if nombre == "unidad_del_anuncio":
            return lectura.unidad_del_anuncio(self.inventario, self.memoria, self.referido)
        if nombre == "ficha_unidad":
            return lectura.ficha_unidad(self.inventario, argumentos["referencia"])
        if nombre == "datos_del_anuncio":
            return lectura.datos_del_anuncio(self.inventario, argumentos["referencia"])
        if nombre == "respuesta_aprobada":
            return lectura.respuesta_aprobada(self.inventario, argumentos["tema"], argumentos["referencia"])
        if nombre == "consultar_agenda":
            return agendas.consultar(self.agenda, argumentos["fecha"], argumentos["franja"], self.ahora)
        if nombre == "buscar_inventario":
            return busqueda.buscar_inventario(self.buscador, self.memoria, self.mensajes_cliente, **argumentos)
        if nombre == "mostrar_opciones":
            return busqueda.mostrar_opciones(self.inventario, self.memoria, self.escritura.acciones,
                                             argumentos["referencias"])
        return getattr(self.escritura, nombre)(**argumentos)
