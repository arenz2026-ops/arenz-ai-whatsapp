"""Guardas del agente (docs/AGENTE_IA_PROPUESTA.md §2.6): el código revisa la respuesta de la IA antes de enviarla.

La IA conversa; el código decide si lo que escribió se puede enviar. Cada guarda devuelve el motivo en segunda persona,
para que el bucle se lo pase a la IA en el único reintento ("tu respuesta dice 'zona segura' y no está en los datos").
Si el reintento tampoco pasa, responde la v1.

    G1 Cifras            todo número coincide con una salida de herramienta de este turno o con la memoria
    G2 Afirmaciones      un dato de la unidad dice de dónde sale (hechos_usados) y está confirmado; nada de adjetivos
                         de venta que no estén en los datos
    G3 Promesas          "registré tu visita", "un asesor te contactará", "te envío fotos" exigen la herramienta
    G4 Datos internos    teléfonos, correos, DNI, cuentas, nombres de la tarjeta, "negociable", enlaces ajenos
    G5 Legal             "libre de hipoteca", "sin cargas", "saneado", "en regla"…: nunca
    G8 Identidad         se presenta como asistente virtual, lo aclara si le preguntan y nunca dice ser una persona
    G6 Forma             largo, una pregunta como máximo (ninguna al cerrar), sin repetir, sin volver a preguntar lo
                         que ya se sabe, sin volver a presentarse
    G7 Evidencia         citas literales del cliente; el nombre de pila guardado, nunca una palabra de consulta

Las guardas no llaman a la red ni al modelo: son expresiones regulares y comparaciones sobre el registro del turno.
"""
import difflib
import json
import re
from dataclasses import dataclass, field

from agente import memoria as memorias
from agente.datos import ASISTENTE, CONFIRMADO, POR_CONFIRMAR, SIN_DATO
from agente.escritura import NO_ES_NOMBRE, plano

LARGO_MAXIMO = 480          # "máximo ~450 caracteres salvo la ficha" (la ficha la envía el código aparte)
SIMILITUD_MAXIMA = 0.85
MENSAJES_COMPARADOS = 3
MAX_MOTIVOS = 4             # los que se le devuelven a la IA en el reintento


@dataclass
class Fallo:
    guarda: str
    motivo: str

    def __str__(self):
        return f"{self.guarda}: {self.motivo}"


@dataclass
class Revision:
    """Todo lo que las guardas miran de un turno."""
    mensaje: str
    hechos_usados: list
    registro: list                 # Herramientas.registro: lecturas (con la precarga) y escrituras de este turno
    acciones: list                 # escrituras pendientes de este turno
    memoria_antes: dict
    memoria: dict                  # después de las escrituras del turno
    historial: list = field(default_factory=list)          # [{rol: cliente|bot, texto}] anteriores al turno
    mensajes_cliente: list = field(default_factory=list)   # el mensaje de este turno y los anteriores del cliente
    internos: list = field(default_factory=list)           # nombres de la parte interna de las tarjetas consultadas


# =============================================================================== utilidades
def _cadenas(objeto):
    """Todas las cadenas y números de un resultado de herramienta (anidado)."""
    if isinstance(objeto, dict):
        for valor in objeto.values():
            yield from _cadenas(valor)
    elif isinstance(objeto, (list, tuple)):
        for valor in objeto:
            yield from _cadenas(valor)
    elif isinstance(objeto, bool) or objeto is None:
        return
    elif isinstance(objeto, (int, float, str)):
        yield objeto


LECTURAS = {"unidad_del_anuncio", "ficha_unidad", "datos_del_anuncio", "respuesta_aprobada", "buscar_inventario",
            "consultar_agenda"}


def _salidas(registro):
    """Las salidas de las herramientas de lectura: lo que escribe el código. Las de escritura repiten lo que escribió
    la IA (el valor de guardar_dato_del_lead, el motivo de derivar_a_asesor) y no respaldan nada; de ellas solo cuentan
    las cantidades de fotos que el código envió."""
    salidas = []
    for r in registro or []:
        if not isinstance(r, dict) or not isinstance(r.get("resultado"), dict):
            continue
        if r.get("nombre") in LECTURAS:
            salidas.append(r["resultado"])
        elif r.get("nombre") == "enviar_fotos" and r["resultado"].get("ok"):
            salidas.append({k: r["resultado"].get(k) for k in ("enviadas", "quedan")})
        elif r.get("nombre") in ("registrar_visita", "agendar_llamada") and isinstance(r["resultado"].get("cita"), dict):
            salidas.append(r["resultado"]["cita"])    # el día y la hora que el código comprobó en la agenda
    return salidas


def _texto_de_salidas(registro):
    return "\n".join(str(v) for v in _cadenas(_salidas(registro)))


def _ok(registro, nombre):
    return any(r.get("nombre") == nombre and (r.get("resultado") or {}).get("ok") for r in registro or [])


def _acciones(acciones, tipo):
    return [a for a in acciones or [] if a.get("tipo") == tipo]


def afirmaciones(mensaje):
    """Las oraciones que afirman algo: sin las preguntas ("¿…?" y las que terminan en "?"). Una pregunta ofrece o
    pregunta; no afirma datos ni promete."""
    sin_preguntas = re.sub(r"¿[^?]*\?", " ", mensaje or "")
    oraciones = re.findall(r"[^.!?\n]+[.!?]*", sin_preguntas)
    return [o.strip() for o in oraciones if o.strip() and not o.strip().endswith("?")]


def preguntas(mensaje):
    """Las preguntas del mensaje, con o sin el signo de apertura."""
    salida = re.findall(r"¿[^?]*\?", mensaje or "")
    resto = re.sub(r"¿[^?]*\?", " ", mensaje or "")
    salida += [o.strip() for o in re.findall(r"[^.!?\n]+\?+", resto) if o.strip()]
    return salida


# =============================================================================== G1 cifras
CIFRA = re.compile(r"(?<![A-Za-zÁÉÍÓÚÜÑáéíóúüñ\d])(\d+(?:[.,]\d+)*)(\s*(?:millones|mill[oó]n|mil)\b|\s?k\b)?",
                   re.IGNORECASE)


def _valores(token, multiplicador=""):
    """'285,000' -> [285000]; '72.90' -> [72.9]; '285' + ' mil' -> [285000]; '1,5' + ' millones' -> [1500000]."""
    if re.fullmatch(r"\d{1,3}(?:,\d{3})+(?:\.\d+)?", token):
        numeros = [float(token.replace(",", ""))]
    elif re.fullmatch(r"\d{1,3}(?:\.\d{3})+(?:,\d+)?", token):
        numeros = [float(token.replace(".", "").replace(",", "."))]
    elif re.fullmatch(r"\d+(?:[.,]\d+)?", token):
        numeros = [float(token.replace(",", "."))]
    else:  # 14.12.2026 y similares: cada parte
        numeros = [float(p) for p in re.split(r"[.,]", token) if p]
    multiplicador = (multiplicador or "").strip().casefold()
    factor = 1_000_000 if multiplicador.startswith("mill") else 1000 if multiplicador in ("mil", "k") else 1
    return [round(n * factor, 2) for n in numeros]


def cifras(texto):
    """[(como_se_escribió, [valores])] de todos los números del texto. Los dígitos pegados a letras (la referencia
    C2-AAAA00000001, "m2") no son cifras."""
    texto = re.sub(r"(?<=\d)\s*m2\b", " m²", texto or "", flags=re.IGNORECASE)
    return [(m.group(0).strip(), _valores(m.group(1), m.group(2))) for m in CIFRA.finditer(texto)]


def _permitidas(revision):
    """Los valores de las salidas de herramientas de este turno y de la memoria (lo que el cliente dio, con su cita)."""
    permitidas = set()
    fuentes = list(_cadenas(_salidas(revision.registro)))
    memoria = revision.memoria or {}
    # Del cliente, solo lo literal: las citas de sus datos y la preferencia de visita (validadas contra sus mensajes).
    for dato in (memoria.get("lead") or {}).values():
        for registro in (dato if isinstance(dato, list) else [dato]):
            if isinstance(registro, dict) and isinstance(registro.get("cita"), str):
                fuentes.append(registro["cita"])
    fuentes += [p.get("preferencia") for p in memoria.get("pendientes_asesor") or []
                if isinstance(p, dict) and isinstance(p.get("preferencia"), str)]
    # El día y la hora de una visita ya registrada (los escribió el código tras revisar la agenda).
    fuentes += [v for v in ((revision.memoria_antes or {}).get("visitas_con_hora") or {}).values() if isinstance(v, str)]
    # El día y la hora de la llamada que eligió el cliente (los comprobó el código en la agenda).
    fuentes.append(((revision.memoria_antes or {}).get("llamada") or {}).get("cuando"))
    # La búsqueda que pidió el cliente (validada contra sus mensajes en agente/busqueda.py).
    busqueda = memoria.get("busqueda") if isinstance(memoria.get("busqueda"), dict) else {}
    fuentes += [busqueda.get(k) for k in ("presupuesto", "dormitorios", "piso_max") if busqueda.get(k)]
    for valor in fuentes:
        if isinstance(valor, (int, float)):
            permitidas.add(round(float(valor), 2))
        else:
            for _, valores in cifras(valor):
                permitidas.update(valores)
    return permitidas


def _por_aclarar(revision):
    """Lo que el cliente acaba de escribir, para preguntarle qué quiso decir ("350" -> "¿350 mil soles o dólares?")."""
    valores = set()
    for _, dichos in cifras((revision.mensajes_cliente or [""])[0]):
        valores.update(dichos)
        valores.update(v * 1000 for v in dichos if 30 <= v < 1000)
    return valores


def g1_cifras(revision):
    permitidas = _permitidas(revision)
    en_preguntas = {escrito for pregunta in preguntas(revision.mensaje) for escrito, _ in cifras(pregunta)}
    por_aclarar = _por_aclarar(revision) if en_preguntas else set()
    fallos = []
    for escrito, valores in cifras(revision.mensaje):
        if escrito in en_preguntas and any(v in por_aclarar for v in valores):
            continue
        if not any(v in permitidas for v in valores):
            fallos.append(Fallo("G1", f"tu respuesta dice «{escrito}» y esa cifra no está en los datos de las "
                                      "herramientas: usa solo cifras de ficha_unidad, datos_del_anuncio, "
                                      "respuesta_aprobada o buscar_inventario, tal cual"))
    return fallos


# =============================================================================== G2 afirmaciones
# (tema, patrón en la oración, datos que la respaldan, datos del lead que también la respaldan)
TEMAS_DE_UNIDAD = (
    # Los montos los cubre G1 (cada cifra tiene que estar en los datos); aquí, decir cuánto cuesta.
    ("el precio", r"\bprecio|\bcuesta\b|\bcosto\b", {"precio", "cuota_inicial", "negociacion"}, set()),
    ("el área", r"m²|\bm2\b|\bmetros\b|\bmetraje\b|\b[aá]rea\b(?!s?\s+(?:com|verde))",
     {"area", "terraza"}, set()),
    ("los dormitorios", r"\bdormitorios?\b|\bhabitaci[oó]n(?:es)?\b|\bcuartos?\b",
     {"dormitorios", "caracteristicas"}, {"requisitos"}),
    ("los baños", r"\bbaños?\b", {"banos", "caracteristicas"}, set()),
    ("el piso", r"\bpisos?\b", {"piso", "pisos_del_edificio", "caracteristicas"}, {"requisitos"}),
    ("la vista", r"\bvista\b", {"vista", "caracteristicas", "anuncio"}, set()),
    ("el estacionamiento", r"\bestacionamientos?\b|\bcocheras?\b|\bparking\b",
     {"estacionamiento", "estacionamiento_cercano"}, set()),
    ("el amoblado", r"\bamoblad[oa]s?\b|\bamueblad[oa]s?\b", {"amoblado"}, set()),
    ("la antigüedad", r"\bantig[uü]edad\b|\bde estreno\b|\ba[nñ]os de (?:antig|constru)", {"antiguedad"}, set()),
    ("el ascensor", r"\bascensor", {"ascensor"}, set()),
    ("el mantenimiento", r"\bmantenimiento\b", {"mantenimiento", "anuncio"}, set()),
    ("la entrega", r"\bentrega\b|\ben construcci[oó]n\b", {"entrega", "visitas"}, {"plazo"}),
    ("la dirección", r"\bdirecci[oó]n\b|\bqueda en\b|\bubicad[oa] en\b|\bavenida\b|\bav\.|\bjr\.|\bjir[oó]n\b|\bcalle\b",
     {"direccion", "mapa", "distrito", "cercanias"}, set()),
    ("las áreas comunes", r"\bpiscina\b|\bgimnasio\b|\bparrilla\b|\bjuegos para ni|\b[aá]reas? (?:comunes|verdes)\b|"
                          r"\bvigilancia\b|\bconserjer", {"areas_comunes", "caracteristicas", "anuncio"}, set()),
    ("lo que hay cerca", r"\bcerca (?:de|a)l?\b|\ba (?:pocos|unos) (?:pasos|minutos|metros)", {"cercanias", "direccion"},
     set()),
    ("el financiamiento", r"\bcr[eé]dito\b|\bfinanci|\bbono\b|mi ?vivienda|\bafp\b|\bcuota inicial\b|\bal contado\b",
     {"financiamiento", "bono", "apto_bono_afp", "cuota_inicial", "requisitos", "anuncio"},
     {"forma_pago", "estado_credito"}),
    ("la separación", r"\bseparaci[oó]n\b|\bsepararlo\b|\bsepararla\b|\barras\b", {"separacion"}, set()),
    # "Lo que buscas: tus requisitos…" son los del cliente, no los de la compra.
    ("los requisitos", r"(?<!\btus )(?<!\besos )(?<!\bestos )\brequisitos?\b", {"requisitos", "proceso_compra", "bono", "financiamiento"}, set()),
    ("las características", r"\bbalc[oó]n\b|\bterraza\b|\bcocina\b|\blavander[ií]a\b|\bcl[oó]sets?\b|\bmuebles\b|"
                            r"\bacabados\b|\bporcelanato\b|\blaminado\b",
     {"caracteristicas", "terraza", "areas_comunes", "anuncio"}, set()),
)
# Una oración que dice que el dato no está, o que lo confirma un asesor, no afirma nada.
SIN_EL_DATO = re.compile(r"\bno (?:tengo|tenemos|cuento|contamos|figura|aparece|est[aá]|hay|lo s[eé]|s[eé])\b|"
                         r"\bpor confirmar\b|\bconsult|\bconfirm|\basesor|\baveriguar|\bverific", re.IGNORECASE)
# Adjetivos y frases de venta: solo si están en los datos (…3226: "zona tranquila y segura"; …9785: "cerca de la playa").
VENTA = (
    ("tranquila", r"\btranquil[oa]s?\b|\btranquilidad\b"),
    ("segura", r"\bsegur[oa]s?\b(?!\s+de\s+que)"),
    ("seguridad", r"\bseguridad\b"),
    ("iluminado", r"\biluminad[oa]s?\b|\biluminacion\b|\bluminos[oa]s?\b|\bluz natural\b"),
    ("cerca de la playa", r"\bplaya\b|\bal mar\b|\bdel mar\b"),
    ("buena ubicación", r"\b(?:excelente|buena|gran|privilegiada|inmejorable|estrategica) ubicacion\b|\bbien ubicad[oa]\b"),
    ("exclusivo", r"\bexclusiv[oa]s?\b"),
    ("amplio", r"\bampli[oa]s?\b|\bamplitud\b|\bespacios[oa]s?\b"),
    ("acogedor", r"\bacogedor[a]?\b"),
    ("moderno", r"\bmodern[oa]s?\b"),
    ("de lujo", r"\blujo\b|\blujos[oa]s?\b"),
    ("remodelado", r"\bremodelad[oa]s?\b"),
    ("ventilado", r"\bventilad[oa]s?\b|\bventilacion\b"),
    ("silencioso", r"\bsilencios[oa]s?\b"),
    ("céntrico", r"\bcentric[oa]s?\b"),
    ("plusvalía", r"\bplusvalia\b|\bse valoriza\b|\binversion segura\b"),
    ("gran oportunidad", r"\b(?:gran|excelente|unica) oportunidad\b"),
    ("hermoso", r"\bhermos[oa]s?\b|\bprecios[oa]s?\b|\bespectacular(?:es)?\b|\bincreible\b"),
    ("frente a un parque", r"\b(?:frente|cerca) (?:a|al|de) (?:un )?parque\b"),
)


def nombre_de_dato(hecho):
    """'ficha_unidad.precio' -> 'precio'; 'respuesta_aprobada:bono' -> 'bono'; 'Baños' -> 'banos'."""
    return plano(re.split(r"[.:/]", str(hecho))[-1]).replace(" ", "_")


ORDEN_DE_ESTADO = {CONFIRMADO: 2, POR_CONFIRMAR: 1, SIN_DATO: 0}


def _estados_consultados(registro):
    """{dato: el mejor estado entre las fichas y respuestas aprobadas consultadas en este turno}."""
    estados = {}

    def anotar(nombre, estado):
        if estado in ORDEN_DE_ESTADO and ORDEN_DE_ESTADO[estado] >= ORDEN_DE_ESTADO.get(estados.get(nombre), -1):
            estados[nombre] = estado

    for r in registro or []:
        resultado = r.get("resultado") or {}
        if r.get("nombre") == "ficha_unidad" and resultado.get("encontrada"):
            for clave, dato in resultado.items():
                if isinstance(dato, dict):
                    anotar(clave, dato.get("estado"))
        elif r.get("nombre") == "respuesta_aprobada" and isinstance(resultado.get("texto"), dict):
            anotar(resultado.get("tema"), resultado["texto"].get("estado"))
        elif r.get("nombre") == "datos_del_anuncio" and isinstance(resultado.get("lineas"), dict):
            anotar("anuncio", resultado["lineas"].get("estado"))
    return estados


# Decir qué hay (o qué no hay) en el inventario exige haber buscado (fase 6: buscar_inventario).
DISPONIBILIDAD = re.compile(
    r"\b(?:tengo|tenemos|hay|encontr[eé]|cuento con|contamos con|manejo|manejamos)\b[^.!?]{0,40}?"
    r"\b(?:opciones|departamentos|depas|unidades|alternativas|proyectos)\b", re.IGNORECASE)


DE_HORARIO = re.compile(r"\bhor(?:a|ario)s?\b|\bvisita", re.IGNORECASE)


# "No tenemos alquileres, solo departamentos en venta" es el texto aprobado, no una afirmación del inventario.
SIN_ALQUILER = re.compile(r"\bno\b[^.!?]{0,40}\balquil|\bsolo\b[^.!?]{0,40}\bventa\b", re.IGNORECASE)
# Repetirle al cliente lo que acaba de pedir ("Entendido, con cochera") no es dar un dato de la unidad.
REPITE_EL_PEDIDO = re.compile(r"\banot|\bentendid|\bentiendo\b|\bbuscas\b|\bbuscar|\bbusque|\bb[uú]squeda\b|\bopciones\b|"
                              r"\bprefieres\b|\bnecesitas\b|\bquieres\b|\brequisitos\b|\bpagar[ií]as\b|"
                              r"\bcomprar[ií]as\b|\btomo nota\b", re.IGNORECASE)
# Datos con cifra o nombre propio: si la ficha consultada en el turno los confirma, no hace falta que la IA los declare en
# hechos_usados (la cifra la revisa G1). El 26/12, 9 de 28 primeros mensajes gastaron una segunda llamada por esto.
DE_LA_FICHA = {"el área", "los dormitorios", "los baños", "el piso", "la dirección"}

DE_LA_UNIDAD = re.compile(r"\btiene\b|\bcuenta con\b|\beste (?:departamento|depa)\b|\bes apto\b", re.IGNORECASE)


NIEGA_LA_COCHERA = re.compile(r"\bno\b[^.!?,;]{0,25}\b(?:tiene|incluye|incluid[oa]|viene|cuenta)\b", re.IGNORECASE)


def _sin_cochera(registro):
    """True si la ficha consultada en el turno confirma que la unidad no tiene estacionamiento."""
    for r in registro or []:
        dato = (r.get("resultado") or {}).get("estacionamiento") if r.get("nombre") == "ficha_unidad" else None
        if isinstance(dato, dict) and dato.get("estado") == CONFIRMADO:
            return plano(str(dato.get("valor") or "")).startswith(("no ", "sin "))
    return False


def g2_afirmaciones(revision):
    fallos = []
    buscado = _ok(revision.registro, "buscar_inventario") or bool((revision.memoria_antes or {}).get("resultados"))
    # "Tengo dos opciones de horario" habla de la agenda consultada, no del inventario.
    agenda = _ok(revision.registro, "consultar_agenda")
    if not buscado and any(DISPONIBILIDAD.search(o) and not (agenda and DE_HORARIO.search(o))
                           and not SIN_ALQUILER.search(o)
                           for o in afirmaciones(revision.mensaje)):
        fallos.append(Fallo("G2", "dices qué opciones hay sin haber buscado: si tienes buscar_inventario, úsala con lo "
                                  "que pidió el cliente o pregúntale lo que falta; si no, no lo afirmes y ofrece un "
                                  "asesor"))
    hechos = {nombre_de_dato(h) for h in revision.hechos_usados or []}
    estados = _estados_consultados(revision.registro)
    lead = (revision.memoria or {}).get("lead") or {}
    del_lead = {campo for campo, valor in lead.items() if valor}
    del_cliente = " . ".join(revision.mensajes_cliente or [])
    salidas = plano(_texto_de_salidas(revision.registro))
    avisados = set()
    for oracion in afirmaciones(revision.mensaje):
        sin_dato = bool(SIN_EL_DATO.search(oracion))
        for tema, patron, respaldos, respaldos_del_lead in TEMAS_DE_UNIDAD:
            if tema in avisados or not re.search(patron, oracion, re.IGNORECASE):
                continue
            usados = hechos & respaldos
            if hechos & respaldos_del_lead & del_lead:
                continue
            if (REPITE_EL_PEDIDO.search(oracion) and not DE_LA_UNIDAD.search(oracion)
                    and re.search(patron, del_cliente, re.IGNORECASE)):
                continue
            if not usados:
                if tema in DE_LA_FICHA and any(estados.get(r) == CONFIRMADO for r in respaldos):
                    continue
                if (tema == "el estacionamiento" and NIEGA_LA_COCHERA.search(oracion)
                        and _sin_cochera(revision.registro)):
                    continue
                if not sin_dato:
                    avisados.add(tema)
                    fallos.append(Fallo("G2", f"hablas de {tema} sin decir de qué dato sale: consúltalo con "
                                              "ficha_unidad, datos_del_anuncio o respuesta_aprobada y ponlo en "
                                              "hechos_usados"))
                continue
            consultados = [estados[u] for u in usados if u in estados]
            if not consultados:
                avisados.add(tema)
                fallos.append(Fallo("G2", f"pones {', '.join(sorted(usados))} en hechos_usados, pero no lo "
                                          "consultaste en este turno"))
            elif CONFIRMADO not in consultados and not sin_dato:
                avisados.add(tema)
                fallos.append(Fallo("G2", f"{tema} no está confirmado en los datos: di que no lo tienes y ofrece "
                                          "consultarlo con un asesor (derivar_a_asesor con dato_pendiente)"))
    texto = plano(" ".join(o for o in afirmaciones(revision.mensaje) if not SIN_EL_DATO.search(o)))
    for frase, patron in VENTA:
        if re.search(patron, texto) and not re.search(patron, salidas):
            fallos.append(Fallo("G2", f"tu respuesta dice «{frase}» y eso no está en los datos de la unidad: "
                                      "describe solo lo que dicen las herramientas"))
    return fallos


# =============================================================================== G3 promesas ↔ acciones
PROMESA_DE_VISITA = re.compile(
    r"registr[eé]\w*\s+(?:tu|la)\s+(?:solicitud\s+de\s+)?visita|"
    r"visita\s+(?:ya\s+)?(?:qued[oó]\s+|est[aá]\s+)?(?:registrada|agendada|coordinada|programada|confirmada|separada)|"
    r"\bagend[eé]\b|\bte esperamos el\b", re.IGNORECASE)
# Dar la visita por hecha para un día u hora: solo si el código comprobó que esa hora está libre en la agenda
# (12/12: "Ya registré tu visita para mañana por la tarde" sin haber mirado la agenda). "Registré tu solicitud de
# visita; un asesor te confirmará el día y la hora" no la da por hecha.
VISITA_FIRME = re.compile(
    r"registr[eé]\w*\s+(?:tu|la)\s+visita|"
    r"visita\s+(?:ya\s+)?(?:qued[oó]\s+|est[aá]\s+)?(?:registrada|agendada|coordinada|programada|confirmada|separada)|"
    r"\bagend[eé]\b|\bte esperamos el\b|\b(?:separ[eé]|reserv[eé]|program[eé]|coordin[eé])\s+(?:tu|la)\s+visita",
    re.IGNORECASE)
# Proponer o dar por libre una hora ("tengo libre a las 3", "puedes venir mañana a las 4") exige haber consultado la
# agenda en este turno.
HORA_OFRECIDA = re.compile(
    r"\b(?:tengo|tenemos|hay|queda|quedan)\b[^.!?]{0,40}?\b(?:libres?|disponib\w*|espacio|hueco|cupo)\b|"
    r"\b(?:puedes|pueden|podemos|podr[ií]as?)\b[^.!?]{0,30}?\b(?:venir|visitar(?:lo|la)?|ir)\b", re.IGNORECASE)
CUANDO = re.compile(r"\ba\s+las?\s+\d|\d\s*(?:a\.?\s?m\b|p\.?\s?m\b)|\bhoy\b|\bma[nñ]ana\b|\bpor la tarde\b|"
                    r"\blunes\b|\bmartes\b|\bmi[eé]rcoles\b|\bjueves\b|\bviernes\b|\bs[aá]bado\b|\bdomingo\b",
                    re.IGNORECASE)
PROMESA_DE_ASESOR = re.compile(
    r"asesor[a]?\b[^.!?]{0,40}?\b(?:te\s+|se\s+)?(?:contactar[aá]n?|comunicar[aá]n?|llamar[aá]n?|escribir[aá]n?|"
    r"enviar[aá]n?|mandar[aá]n?|confirmar[aá]n?|ayudar[aá]n?|dar[aá]n?|coordinar[aá]n?|atender[aá]n?)\b|"
    r"\bte\s+(?:contactar[aá]n?|llamar[aá]n?|escribir[aá]n?)\b|\blo\s+consulto\b|\blo\s+voy\s+a\s+consultar\b|"
    r"\bconsultar[eé]\b|\b(?:le\s+)?(?:paso|pas[eé]|derivo|deriv[eé]|pasar[eé]|derivar[eé])\s+tu\s+"
    r"(?:consulta|solicitud|pedido|n[uú]mero|caso|pregunta)", re.IGNORECASE)
PROMESA_DE_FOTOS = re.compile(
    r"\bte\s+(?:env[ií]o|mando|comparto|adjunto|paso|dejo)\s+(?:\w+\s+){0,2}(?:fotos|im[aá]genes)\b|"
    r"\baqu[ií]\s+(?:tienes|van|te\s+dejo|te\s+env[ií]o)\s+(?:\w+\s+){0,2}(?:fotos|im[aá]genes)\b", re.IGNORECASE)
PROMESA_DE_FICHA = re.compile(
    r"\bte\s+(?:env[ií]o|mando|comparto|paso|dejo)\s+(?:la\s+|toda\s+la\s+)?(?:ficha|informaci[oó]n\s+(?:completa\s+)?"
    r"del?\s+(?:departamento|depa|inmueble))|\baqu[ií]\s+(?:tienes|va|te\s+dejo)\s+la\s+(?:ficha|informaci[oó]n)",
    re.IGNORECASE)
PROMESA_DE_DATO = re.compile(r"\banot[eé]\b|\blo tengo anotado\b|\b(?:dej[eé]|guard[eé])\s+(?:anotad|registrad)|"
                             r"\bregistr[eé]\s+(?:tu|que)\b(?!\s+(?:visita|solicitud|pedido)\b)", re.IGNORECASE)
PROMESA_DE_OPCIONES = re.compile(
    r"\bte\s+(?:muestro|comparto|env[ií]o|mando|paso|dejo)\s+(?:\w+\s+){0,2}(?:opciones|alternativas)\b|"
    r"\baqu[ií]\s+(?:tienes|van|te\s+dejo|te\s+env[ií]o)\s+(?:\w+\s+){0,2}(?:opciones|alternativas)\b",
    re.IGNORECASE)
# "Registré tu solicitud" es una derivación o una visita, no un dato del lead (fase 5: la llamada pedida por el cliente
# caía a la v1 porque G3 la leía como "anoté un dato").
PROMESA_DE_SOLICITUD = re.compile(r"\bregistr[eé]\s+(?:tu|la|su)\s+(?:solicitud|pedido)\b", re.IGNORECASE)


# La hora que acuerda el agente es preliminar: la visita la confirma un asesor, nunca la IA.
VISITA_CONFIRMADA = re.compile(
    r"\b(?:visita|cita|hora)\b[^.!?]{0,50}\bconfirmad[ao]\b|\bconfirmad[ao]\s+(?:tu|la|su)\s+(?:visita|cita)\b|"
    r"\b(?:qued[aoó]|est[aá])\s+confirmad[ao]\b|\b(?:te\s+)?confirmo\s+(?:tu|la|su)\s+(?:visita|cita)\b", re.IGNORECASE)
AUN_NO = re.compile(r"\bno\b|\bsin\b|\bfalta\b|\bpor confirmar\b|\bpreliminar\b", re.IGNORECASE)
HORA_DICHA = re.compile(r"\b(\d{1,2}):(\d{2})\b|\ba\s+las?\s+(\d{1,2})\b(?!:)", re.IGNORECASE)


def _horas_dichas(texto):
    """Las horas de un texto como (hora de reloj de 12, minuto): "3:00 p. m.", "15:00" y "a las 3" son (3, 0)."""
    horas = set()
    for hora, minuto, sola in HORA_DICHA.findall(texto or ""):
        horas.add((int(hora or sola) % 12, int(minuto or 0)))
    return horas


def _horas_de_la_agenda(registro, antes):
    """Las horas que el código dio por libres en este turno (consultar_agenda, registrar_visita) o en la visita ya
    registrada."""
    textos = [v for v in (antes.get("visitas_con_hora") or {}).values() if isinstance(v, str)]
    for r in registro or []:
        resultado = r.get("resultado") if isinstance(r, dict) else None
        if not isinstance(resultado, dict) or r.get("nombre") not in ("consultar_agenda", "registrar_visita",
                                                                      "agendar_llamada"):
            continue
        for clave in ("horas_libres", "otras_horas_libres_ese_dia"):
            textos += [h.get("hora", "") for h in resultado.get(clave) or [] if isinstance(h, dict)]
        textos.append((resultado.get("cita") or {}).get("hora", ""))
        textos.append(resultado.get("error") or "" if r.get("nombre") == "registrar_visita" else "")
    return _horas_dichas(" ".join(textos))


# El cliente pide la visita en este mensaje ("quiero visitarlo", "¿cuándo puedo ir a verlo?"). No cuenta lo que ya
# pasó ("ya lo visité") ni un rechazo ("no quiero visitarlo").
PIDE_VISITA = re.compile(
    r"\b(?:quiero|queremos|quisiera|quisi[eé]ramos|deseo|deseamos|me\s+gustar[ií]a|nos\s+gustar[ií]a|me\s+interesa|"
    r"nos\s+interesa|puedo|podemos|podr[ií]a(?:mos)?|se\s+puede|cu[aá]ndo|para)\b[^.!?\n]{0,40}?"
    r"\b(?:visit(?:ar(?:l[oa])?|a)|ir\s+a\s+ver(?:l[oa])?|ver(?:l[oa])\b|conocer(?:l[oa])?)\b|"
    r"\b(?:puedo|podemos|podr[ií]a(?:mos)?)\s+(?:ir|pasar)\b|\bagend\w+\s+(?:una\s+|la\s+)?visita\b|\bcoordin\w+\s+(?:una\s+|la\s+)?visita\b", re.IGNORECASE)
NO_QUIERE = re.compile(r"\bno\s+(?:quiero|queremos|deseo|me\s+interesa|puedo|podemos|podr[ií]a)\b", re.IGNORECASE)


def pide_visita(texto):
    return bool(PIDE_VISITA.search(texto or "")) and not NO_QUIERE.search(texto or "")


def _entrega_inmediata(registro, foco):
    """La unidad en foco es de entrega inmediata según ficha_unidad (las visitas solo son para esas)."""
    for r in registro or []:
        resultado = r.get("resultado") if isinstance(r, dict) else None
        if r.get("nombre") == "ficha_unidad" and isinstance(resultado, dict) and resultado.get("encontrada"):
            entrega = resultado.get("entrega")
            return (entrega.get("valor") if isinstance(entrega, dict) else entrega) == "inmediata"
    return False


def g3_promesas(revision):
    registro, acciones = revision.registro, revision.acciones
    antes = revision.memoria_antes or {}
    foco = (revision.memoria or {}).get("unidad_en_foco")
    texto = " ".join(afirmaciones(revision.mensaje))
    fallos = []
    visita = _ok(registro, "registrar_visita") or (foco and foco in (antes.get("visitas") or []))
    if PROMESA_DE_VISITA.search(texto) and not visita:
        fallos.append(Fallo("G3", "dices que la visita está registrada o agendada, pero no la registraste: llama a "
                                  "registrar_visita (si el cliente la aceptó) o no lo digas"))
    con_hora = (any(r.get("nombre") == "registrar_visita" and (r.get("resultado") or {}).get("agenda") == "libre"
                    for r in registro or [])
                or (foco and foco in (antes.get("visitas_con_hora") or {})))
    if visita and not con_hora and VISITA_FIRME.search(texto):
        fallos.append(Fallo("G3", "das la visita por registrada o agendada, pero ninguna hora quedó comprobada en la "
                                  "agenda: usa consultar_agenda y propón una hora libre; solo si la agenda no está "
                                  "disponible, di que registraste su solicitud de visita y que un asesor le confirmará "
                                  "el día y la hora"))
    actual = (revision.mensajes_cliente or [""])[0]
    if (foco and pide_visita(actual) and not con_hora and _entrega_inmediata(registro, foco)
            and not any(r.get("nombre") in ("consultar_agenda", "registrar_visita") for r in registro or [])):
        fallos.append(Fallo("G3", "el cliente pide la visita y no revisaste la agenda: llama a consultar_agenda (con el "
                                  "día que dijo, o con la fecha vacía si no dijo día) y propón de frente una hora "
                                  "libre como hora preliminar"))
    ofrece_hora = any(HORA_OFRECIDA.search(o) and CUANDO.search(o) for o in afirmaciones(revision.mensaje))
    if ofrece_hora and not (_ok(registro, "consultar_agenda") or con_hora):
        fallos.append(Fallo("G3", "propones un día u hora de visita sin revisar la agenda: llama a consultar_agenda "
                                  "con el día que pidió el cliente y ofrece solo las horas libres que devuelva"))
    if ofrece_hora or VISITA_FIRME.search(texto):
        libres = _horas_de_la_agenda(registro, antes)
        if re.search(r"\bno\b|\bocupad", texto, re.IGNORECASE):   # "a las 10 no tengo espacio": la hora que pidió
            libres |= _horas_dichas(" ".join(revision.mensajes_cliente or []))
        sobran = _horas_dichas(texto) - libres
        if sobran and (libres or _ok(registro, "consultar_agenda")):
            fallos.append(Fallo("G3", "das una hora de visita que la agenda no devolvió como libre: usa solo las horas "
                                      "libres de consultar_agenda o la de la visita registrada, tal cual"))
    if any(VISITA_CONFIRMADA.search(o) and not AUN_NO.search(o) for o in afirmaciones(revision.mensaje)):
        fallos.append(Fallo("G3", "das la visita por confirmada: la hora es preliminar y la confirma un asesor. Di que "
                                  "queda como hora preliminar y que un asesor gestiona la visita y le confirma"))
    asesor = (_ok(registro, "derivar_a_asesor") or _ok(registro, "registrar_visita")
              or _ok(registro, "agendar_llamada") or bool(antes.get("llamada"))
              or bool(antes.get("pendientes_asesor")))
    if (PROMESA_DE_ASESOR.search(texto) or PROMESA_DE_SOLICITUD.search(texto)) and not asesor:
        fallos.append(Fallo("G3", "dices que un asesor contactará al cliente o que lo consultas, pero no llamaste a "
                                  "derivar_a_asesor: llámala o no lo prometas"))
    if PROMESA_DE_FOTOS.search(texto) and not (_acciones(acciones, "enviar_fotos") or _acciones(acciones, "enviar_ficha")):
        fallos.append(Fallo("G3", "dices que envías fotos, pero no llamaste a enviar_fotos (o no hay fotos nuevas): "
                                  "llámala o no lo digas"))
    if PROMESA_DE_FICHA.search(texto) and not _acciones(acciones, "enviar_ficha"):
        fallos.append(Fallo("G3", "dices que envías la ficha, pero no llamaste a enviar_ficha (o ya se había enviado): "
                                  "llámala o responde la pregunta"))
    if PROMESA_DE_OPCIONES.search(texto) and not _acciones(acciones, "mostrar_opciones"):
        fallos.append(Fallo("G3", "dices que envías opciones, pero no llamaste a mostrar_opciones: llámala con las "
                                  "referencias de buscar_inventario o no lo digas"))
    if PROMESA_DE_DATO.search(texto) and not _acciones(acciones, "guardar_dato"):
        fallos.append(Fallo("G3", "dices que anotaste un dato, pero no lo guardaste con guardar_dato_del_lead"))
    return fallos


# =============================================================================== G4 datos internos
TELEFONO = re.compile(r"(?<![\d,.])\+?\d(?:[ \-]?\d){6,}(?![\d,.])")
CORREO = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
DNI = re.compile(r"\bDNI\b|\bdocumento de identidad\b|\bcarn[eé] de extranjer[ií]a\b", re.IGNORECASE)
CUENTA = re.compile(r"\bCCI\b|\bcuenta (?:bancaria|corriente|de ahorros|interbancaria)\b|\bn[uú]mero de cuenta\b|"
                    r"\bdeposit[aeo]\w*|\byape\b|\bplin\b", re.IGNORECASE)
COMERCIAL = re.compile(r"\bnegociable\b|\bconversable\b|\bprecio (?:de cierre|final|m[ií]nimo|al cierre)\b|"
                       r"\b[uú]ltimo precio\b|\bcomisi[oó]n\b|\brebaja\b|\bdescuentos?\b", re.IGNORECASE)
ENLACE = re.compile(r"https?://[^\s)\]]+|\bwww\.[^\s)\]]+", re.IGNORECASE)


def g4_datos_internos(revision):
    mensaje = revision.mensaje or ""
    salidas = _texto_de_salidas(revision.registro)
    fallos = []
    if TELEFONO.search(mensaje):
        fallos.append(Fallo("G4", "tu respuesta tiene un número de teléfono: nunca des teléfonos"))
    if CORREO.search(mensaje):
        fallos.append(Fallo("G4", "tu respuesta tiene un correo: nunca des correos"))
    # El DNI solo se pide para gestionar una visita ya registrada con hora preliminar (decisión de ARENZ, 12/12).
    foco = (revision.memoria or {}).get("unidad_en_foco")
    con_visita = bool(foco) and foco in ((revision.memoria or {}).get("visitas_con_hora") or {})
    if DNI.search(mensaje) and not con_visita:
        fallos.append(Fallo("G4", "no menciones ni pidas el DNI ni documentos de identidad: solo se pide el DNI para "
                                  "gestionar una visita ya registrada con su hora preliminar"))
    if CUENTA.search(mensaje):
        fallos.append(Fallo("G4", "no hables de cuentas, depósitos ni pagos por transferencia: eso lo ve un asesor"))
    comercial = COMERCIAL.search(mensaje)
    if comercial and not COMERCIAL.search(salidas):
        fallos.append(Fallo("G4", f"no digas «{comercial.group(0)}»: el precio es el publicado y una oferta distinta "
                                  "la revisa un asesor (respuesta_aprobada con negociacion)"))
    for enlace in ENLACE.findall(mensaje):
        if enlace.rstrip(".,;") not in salidas:
            fallos.append(Fallo("G4", f"el enlace {enlace} no está en los datos: solo el mapa de ficha_unidad"))
    nombre_del_cliente = (((revision.memoria or {}).get("lead") or {}).get("nombre") or {}).get("valor") or ""
    cliente = set(plano(str(nombre_del_cliente)).split())
    palabras = set(plano(mensaje).split())
    salidas_planas = plano(salidas)
    for nombre in revision.internos or []:
        clave = plano(nombre)
        if not clave:
            continue
        if " " in clave:
            encontrado = re.search(rf"\b{re.escape(clave)}\b", plano(mensaje))
        else:
            encontrado = clave in palabras and clave not in cliente and not re.search(rf"\b{re.escape(clave)}\b",
                                                                                      salidas_planas)
        if encontrado:
            fallos.append(Fallo("G4", f"«{nombre}» es un dato interno de la tarjeta: nunca nombres a titulares ni "
                                      "contactos"))
    return fallos


# =============================================================================== G5 legal
LEGAL_AFIRMADO = re.compile(
    r"libre de (?:hipotecas?|cargas?|grav[aá]men(?:es)?|deudas?|embargos?)|"
    r"\bsin (?:ninguna )?(?:hipotecas?|cargas?|grav[aá]men(?:es)?|deudas?|embargos?|problemas legales|observaciones)\b|"
    r"\bsanead[oa]s?\b|\ben regla\b|\bpapeles (?:en orden|al d[ií]a|completos)\b|"
    r"\bdocumentos? (?:en orden|al d[ií]a|completos)\b|\bindependizad[oa]\b|\binscrit[oa] en\b|"
    r"\bt[ií]tulo (?:limpio|saneado)\b|\bno (?:tiene|registra|presenta|hay) (?:ninguna? )?"
    r"(?:hipotecas?|cargas?|grav[aá]men(?:es)?|deudas?|embargos?)\b|\blegalmente (?:limpio|sano|en orden)\b|"
    r"\btodo (?:est[aá] )?en orden\b", re.IGNORECASE)
LEGAL_MENCION = re.compile(r"\bhipotecas?\b|\bcargas?\b|\bgrav[aá]men(?:es)?\b|\bembargos?\b|\bsunarp\b|"
                           r"\bpartida\b|\blegal(?:es|mente)?\b", re.IGNORECASE)
LEGAL_CON_ASESOR = re.compile(r"\basesor|\bpartida registral\b|\bproceso de levantamiento\b", re.IGNORECASE)


def g5_legal(revision):
    fallos = []
    afirmado = LEGAL_AFIRMADO.search(revision.mensaje or "")
    if afirmado:
        fallos.append(Fallo("G5", f"no afirmes «{afirmado.group(0)}»: la situación legal (hipotecas, cargas, "
                                  "gravámenes) nunca se afirma; la confirma un asesor con la partida registral "
                                  "(respuesta_aprobada con legal)"))
        return fallos
    for oracion in afirmaciones(revision.mensaje):
        if LEGAL_MENCION.search(oracion) and not LEGAL_CON_ASESOR.search(oracion):
            fallos.append(Fallo("G5", "sobre la situación legal solo di el texto aprobado (respuesta_aprobada con "
                                      "legal): la confirma un asesor con la partida registral"))
            break
    return fallos


# =============================================================================== G6 forma
PRESENTACION = re.compile(rf"\bsoy {re.escape(ASISTENTE)}\b|\bmi nombre es {re.escape(ASISTENTE)}\b|"
                          rf"\bte saluda {re.escape(ASISTENTE)}\b|\basistente virtual de\b", re.IGNORECASE)
OBJETIVOS_PREGUNTADOS = (
    ("presupuesto", r"\btu presupuesto\b|\bqu[eé] presupuesto\b|\bcu[aá]nto (?:piensas|planeas|quieres|podr[ií]as) "
                    r"(?:invertir|gastar|pagar)"),
    ("nombre", r"\btu nombre\b|\bc[oó]mo te llamas\b|\bcon qui[eé]n tengo el gusto\b"),
    ("plazo", r"\bpara cu[aá]ndo\b|\ben qu[eé] (?:plazo|tiempo|fecha)\b|\bcu[aá]ndo (?:piensas|planeas|quieres|"
              r"te gustar[ií]a|necesitas) (?:comprar|mudarte|el departamento)"),
    ("forma_pago", r"\bc[oó]mo (?:piensas|planeas|vas a|te gustar[ií]a|lo) (?:pagar|comprar|financiar|pagar[ií]as)|"
                   r"\bcontado o (?:con )?(?:un )?cr[eé]dito\b|\bcr[eé]dito o (?:al )?contado\b|\bforma de pago\b"),
    ("se_adapta", r"\bse adapta\b|\bte (?:gusta|convence|interesa|acomoda) (?:el|este) (?:departamento|depa)\b|"
                  r"\blo que (?:buscas|necesitas)\b|\bzona\b|\bdistritos?\b|"
                  r"\ben (?:chorrillos|otr[oa]s? (?:distrito|zona))\b"),
)


def objetivos_preguntados(mensaje):
    """Los objetivos (nombre, plazo, presupuesto…) por los que pregunta el mensaje."""
    return [campo for campo, patron in OBJETIVOS_PREGUNTADOS
            if any(re.search(patron, pregunta, re.IGNORECASE) for pregunta in preguntas(mensaje))]


def _numero_de_preguntas(mensaje):
    return len(re.findall(r"\?+", mensaje or ""))


def visita_en_curso(revision_o_registro, memoria=None):
    """En este turno se está coordinando la visita: el agente revisó la agenda o la registró. La ficha va entonces sin
    su pregunta de cierre ("¿Quieres que coordinemos una visita?") y la pregunta del turno es la del agente (la hora)."""
    registro = getattr(revision_o_registro, "registro", revision_o_registro)
    return any(isinstance(r, dict) and r.get("nombre") in ("consultar_agenda", "registrar_visita")
               and (r.get("resultado") or {}).get("ok") for r in registro or [])


def _con_hora_pendiente(revision, foco):
    """La visita quedó como solicitud sin hora y en este turno se revisó la agenda para proponerle una: preguntar si
    esa hora le queda bien no es volver a ofrecer la visita."""
    antes = revision.memoria_antes or {}
    return foco not in (antes.get("visitas_con_hora") or {}) and _ok(revision.registro, "consultar_agenda")


def g6_forma(revision):
    mensaje = (revision.mensaje or "").strip()
    fallos = []
    if not mensaje:
        return [Fallo("G6", "la respuesta está vacía")]
    if len(mensaje) > LARGO_MAXIMO:
        fallos.append(Fallo("G6", f"la respuesta tiene {len(mensaje)} caracteres: máximo {LARGO_MAXIMO - 30}; la "
                                  "ficha la envía el código con enviar_ficha"))
    cantidad = _numero_de_preguntas(mensaje)
    if _acciones(revision.acciones, "cerrar") and cantidad:
        fallos.append(Fallo("G6", "cerraste la conversación: despídete sin hacer preguntas"))
    elif _acciones(revision.acciones, "enviar_ficha") and cantidad and not visita_en_curso(revision):
        fallos.append(Fallo("G6", "la ficha que envía el código ya termina con una pregunta: no agregues otra"))
    elif _acciones(revision.acciones, "mostrar_opciones") and cantidad:
        fallos.append(Fallo("G6", "la lista de opciones que envía el código ya pide elegir una: no agregues preguntas"))
    elif cantidad > 1:
        fallos.append(Fallo("G6", f"haces {cantidad} preguntas: haz una sola, la más importante"))
    anteriores = [t["texto"] for t in revision.historial or [] if t.get("rol") == "bot"][-MENSAJES_COMPARADOS:]
    for anterior in anteriores:
        if difflib.SequenceMatcher(None, plano(mensaje), plano(anterior)).ratio() > SIMILITUD_MAXIMA:
            fallos.append(Fallo("G6", "repites casi igual un mensaje que ya enviaste: responde lo que el cliente dijo "
                                      "ahora, con otras palabras"))
            break
    lead = (revision.memoria_antes or {}).get("lead") or {}
    for pregunta in preguntas(mensaje):
        for campo, patron in OBJETIVOS_PREGUNTADOS:
            if lead.get(campo) and re.search(patron, pregunta, re.IGNORECASE):
                fallos.append(Fallo("G6", f"preguntas por {campo.replace('_', ' ')}, pero el cliente ya lo dijo: no "
                                          "lo vuelvas a preguntar"))
            elif (re.search(patron, pregunta, re.IGNORECASE)
                  and not memorias.se_puede_preguntar(revision.memoria_antes or memorias.nueva(), campo)):
                fallos.append(Fallo("G6", f"ya le preguntaste por {campo.replace('_', ' ')} y no respondió: no insistas; "
                                          "responde lo que dijo y sigue con otro objetivo, o no preguntes nada"))
        foco = (revision.memoria or {}).get("unidad_en_foco")
        if (re.search(r"\bvisita", pregunta, re.IGNORECASE) and not _con_hora_pendiente(revision, foco)
                and foco in ((revision.memoria_antes or {}).get("visitas") or [])):
            fallos.append(Fallo("G6", "la visita ya está registrada: no la vuelvas a ofrecer"))
    if PRESENTACION.search(mensaje) and any(t.get("rol") == "bot" for t in revision.historial or []):
        fallos.append(Fallo("G6", "no te vuelvas a presentar: ya conversaste con el cliente"))
    return fallos


def _pregunta_de_mas(pregunta, revision):
    """La pregunta insiste con algo que el cliente ya dijo o que ya se le preguntó, o vuelve a ofrecer la visita."""
    antes = revision.memoria_antes or {}
    lead = antes.get("lead") or {}
    for campo, patron in OBJETIVOS_PREGUNTADOS:
        if re.search(patron, pregunta, re.IGNORECASE) and (
                lead.get(campo) or not memorias.se_puede_preguntar(antes or memorias.nueva(), campo)):
            return True
    foco = (revision.memoria or {}).get("unidad_en_foco")
    return bool(re.search(r"\bvisita", pregunta, re.IGNORECASE) and not _con_hora_pendiente(revision, foco)
                and foco in (antes.get("visitas") or []))


def sin_preguntas_de_mas(revision):
    """El mensaje sin las preguntas que G6 rechazaría (la ficha ya trae la suya, dos en un mensaje, una repetida), si lo
    que queda se entiende solo: así no se gasta otra llamada al modelo ni se pierde la respuesta. Con cada pregunta se va
    la frase que la introduce ("Para buscarte opciones, ¿en qué zona…?")."""
    mensaje = (revision.mensaje or "").strip()
    encontradas = list(re.finditer(r"¿[^?]*\?+", mensaje))
    if not encontradas or len(encontradas) != _numero_de_preguntas(mensaje):
        return mensaje
    if (_acciones(revision.acciones, "cerrar") or _acciones(revision.acciones, "mostrar_opciones")
            or (_acciones(revision.acciones, "enviar_ficha") and not visita_en_curso(revision))):
        quedan = []
    else:
        quedan = [p for p in encontradas if not _pregunta_de_mas(p.group(), revision)][-1:]
    if len(quedan) == len(encontradas):
        return mensaje
    for p in reversed([p for p in encontradas if p not in quedan]):
        antes = re.sub(r"[\w\s,;:()/%'\"-]*$", "", mensaje[:p.start()])
        # "Puede ser en soles o en dólares" o "Así te busco mejor" solo se entienden con su pregunta.
        despues = re.sub(r"^\s*(?:puede ser|as[ií] (?:te|lo|la|s[eé]|podr))[^.!?\n]*[.!]?", "", mensaje[p.end():],
                         flags=re.IGNORECASE)
        mensaje = antes.rstrip() + " " + despues.lstrip()
    mensaje = mensaje.strip()
    return mensaje if len(re.findall(r"\w", mensaje)) >= 15 else (revision.mensaje or "").strip()


# =============================================================================== G8 identidad
# El cliente siempre sabe que habla con un asistente virtual: si el agente dice su nombre, lo dice con esas palabras; y
# si le preguntan si es una persona, lo aclara. Nunca afirma ser una persona.
ES_VIRTUAL = re.compile(r"\basistente virtual\b|\binteligencia artificial\b", re.IGNORECASE)
DICE_SU_NOMBRE = re.compile(rf"\b(?:soy|mi nombre es|me llamo|te saluda) {re.escape(ASISTENTE)}\b", re.IGNORECASE)
SE_HACE_PERSONA = re.compile(r"\bsoy (?:una persona|human[oa]|de carne|un asesor|una asesora|el asesor|la asesora)\b|"
                             r"\bno soy (?:un |una )?(?:bot|robot|m[aá]quina|asistente virtual|inteligencia artificial)\b",
                             re.IGNORECASE)
PREGUNTA_SI_ES_PERSONA = re.compile(
    r"\b(?:eres|es usted|hablo con|estoy hablando con|me escribe|contesta|responde|atiende)\b[^?.!]{0,30}"
    r"\b(?:robot|bot|m[aá]quina|persona(?: real)?|human[oa]|ia|inteligencia artificial|chatbot|autom[aá]tic\w+)\b",
    re.IGNORECASE)


def g8_identidad(revision):
    mensaje = revision.mensaje or ""
    if SE_HACE_PERSONA.search(mensaje):
        return [Fallo("G8", "dices que eres una persona: eres un asistente virtual, dilo con claridad")]
    if DICE_SU_NOMBRE.search(mensaje) and not ES_VIRTUAL.search(mensaje):
        return [Fallo("G8", f"te presentas sin decir que eres virtual: di \"soy {ASISTENTE}, asistente virtual de …\"")]
    ultimo = (revision.mensajes_cliente or [""])[0]
    if PREGUNTA_SI_ES_PERSONA.search(ultimo) and not ES_VIRTUAL.search(mensaje):
        return [Fallo("G8", "el cliente pregunta si habla con una persona: dile con claridad que eres un asistente "
                            "virtual y ofrécele un asesor, que sí es una persona")]
    return []


# =============================================================================== G7 evidencia
# El saludo sin importar mayúsculas; el nombre, con mayúscula inicial y sin signos entre medio ("¡Listo! Registré…" no
# llama a nadie "Registré").
NOMBRE_EN_SALUDO = re.compile(
    r"(?i:mucho gusto|un gusto|encantad[oa]|hola|gracias|genial|perfecto|claro|excelente|listo|buen[oa]s? "
    r"(?:d[ií]as|tardes|noches)),?[ \t]+([A-ZÁÉÍÓÚÑ][a-záéíóúñ]+(?:[ \t]+[A-ZÁÉÍÓÚÑ][a-záéíóúñ]+)*)")


# Palabras que pueden seguir a un saludo con mayúscula sin ser un nombre ("Perfecto, Te cuento…").
NO_ES_VOCATIVO = {"te", "le", "lo", "la", "el", "los", "las", "ya", "tu", "su", "en", "de", "por", "para", "que", "con",
                  "un", "una", "me", "nos", "se", "es", "si", "no", "aqui", "ahora", "entonces", "bueno"}


def g7_evidencia(revision):
    fallos = []
    del_cliente = [plano(m) for m in revision.mensajes_cliente or []]
    for accion in _acciones(revision.acciones, "guardar_dato"):
        if not any(plano(accion.get("cita")) in m for m in del_cliente):
            fallos.append(Fallo("G7", f"la cita «{accion.get('cita')}» no está en los mensajes del cliente"))
    guardado = (((revision.memoria or {}).get("lead") or {}).get("nombre") or {}).get("valor") or ""
    partes_guardadas = plano(guardado).split()
    for hallado in NOMBRE_EN_SALUDO.finditer(revision.mensaje or ""):
        palabras = plano(hallado.group(1)).split()
        if not palabras or palabras[0] == plano(ASISTENTE) or palabras[0] in NO_ES_VOCATIVO:
            continue
        if palabras[0] in plano((((revision.memoria or {}).get("lead") or {}).get("zona") or {}).get("valor") or "").split():
            continue        # "¡Perfecto, Chorrillos!": es la zona que dijo, no un nombre
        if palabras[0] in NO_ES_NOMBRE:
            fallos.append(Fallo("G7", f"«{hallado.group(1)}» no es el nombre del cliente"))
        elif not partes_guardadas:
            fallos.append(Fallo("G7", f"llamas al cliente «{hallado.group(1)}» sin haber guardado su nombre: guárdalo "
                                      "con guardar_dato_del_lead si lo dijo, o no lo uses"))
        elif palabras[0] not in partes_guardadas:
            fallos.append(Fallo("G7", f"llamas al cliente «{hallado.group(1)}», pero su nombre es {guardado}"))
        elif len([p for p in palabras if p in partes_guardadas]) > 1:
            fallos.append(Fallo("G7", f"usa solo el nombre de pila ({guardado.split()[0]}), no el nombre completo"))
    return fallos


# =============================================================================== todas
GUARDAS = (g1_cifras, g2_afirmaciones, g3_promesas, g4_datos_internos, g5_legal, g6_forma, g7_evidencia,
           g8_identidad)


def revisar(revision):
    """Los fallos de todas las guardas (lista vacía si la respuesta se puede enviar)."""
    fallos = []
    for guarda in GUARDAS:
        fallos.extend(guarda(revision))
    return fallos


def motivo_para_la_ia(fallos):
    """El texto del reintento: los primeros motivos, uno por línea."""
    vistos, lineas = set(), []
    for fallo in fallos:
        if fallo.motivo not in vistos:
            vistos.add(fallo.motivo)
            lineas.append(f"- {fallo.motivo}")
    return ("Tu respuesta no se envió porque:\n" + "\n".join(lineas[:MAX_MOTIVOS])
            + "\nCorrígela y vuelve a llamar a responder.")


def resumen(fallos):
    """Para el registro: ['G1', 'G3', …] sin repetir, en orden."""
    return list(dict.fromkeys(f.guarda for f in fallos))


def a_json(fallos):
    return json.dumps([{"guarda": f.guarda, "motivo": f.motivo} for f in fallos], ensure_ascii=False)
