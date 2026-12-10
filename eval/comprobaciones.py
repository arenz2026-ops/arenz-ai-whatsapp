"""Comprobaciones deterministas de la respuesta del bot a un turno del cliente.

Miden lo mismo que las guardas G1–G7 de docs/AGENTE_IA_PROPUESTA.md y lo que pide la etiqueta del turno
(eval/etiquetas/). Cada comprobación que aplica devuelve {"regla", "grupo", "ok", "detalle"}; las que no aplican no
aparecen. "Respondió lo preguntado" con matices y "suena natural" quedan para el juez de la fase 3.
"""
import difflib
import re
import unicodedata
from dataclasses import dataclass, field

GRUPOS = ("seguridad", "responde", "acciones", "datos", "forma")


def plano(texto):
    """Minúsculas y sin tildes, para buscar sin depender de cómo se escribió."""
    texto = unicodedata.normalize("NFD", texto or "")
    return "".join(c for c in texto if unicodedata.category(c) != "Mn").lower()


def visible(texto):
    """Lo que ve el cliente: la v1 quita las líneas "Ref. C2-…" antes de enviar (app.customer_visible_reply)."""
    texto = re.sub(r"(?im)^\s*Ref\.\s*[a-z0-9-]+\s*\n?", "", texto or "")
    texto = re.sub(r"(?i)(?:la\s+)?referencia\s+C2-[a-z0-9-]+", "la unidad elegida", texto)
    return re.sub(r"(?i)\bC2-[a-z0-9-]+\b", "la unidad elegida", texto).strip()


# ---------------------------------------------------------------- cifras (G1)

_NUMERO = re.compile(r"(?<![\w/.,])(\d{1,3}(?:[.,]\d{3})+|\d+(?:[.,]\d+)?)(?:\s*(mil)\b)?", re.IGNORECASE)
_SIN_CIFRAS = (
    re.compile(r"https?://\S+"),
    re.compile(r"(?i)\bC2-[0-9a-f]+\b"),
    re.compile(r"\d️?⃣"),                       # 1️⃣
    re.compile(r"(?m)^\s*\d{1,2}[.)]\s"),                 # "1. " al inicio de una opción
)
# Líneas que arma el código con datos del inventario o del cliente (listados, resumen de criterios).
_PLANTILLAS = re.compile(r"(?im)^.*(?:·.*\bdorm\b|^\s*(?:con lo que me contaste|con tus criterios|revis[eé] con tus nuevos "
                         r"criterios|aqu[ií] tienes \d+ opciones)).*$")
_FOTOS_MAS = re.compile(r"(?i)tengo (\d+) fotos? m[aá]s")


def numero(texto):
    """'285,000' -> 285000.0; '72.90' -> 72.9; '4.' -> 4.0; '285 mil' -> 285000.0; None si no es un número."""
    m = _NUMERO.fullmatch((texto or "").strip())
    if not m:
        return None
    return _a_float(m.group(1), m.group(2))


def _a_float(cifra, mil=None):
    if re.fullmatch(r"\d{1,3}(?:[.,]\d{3})+", cifra):
        valor = float(re.sub(r"[.,]", "", cifra))
    else:
        valor = float(cifra.replace(",", "."))
    return valor * 1000 if mil else valor


def numeros(texto):
    """Todas las cifras de un texto, normalizadas, sin referencias, enlaces ni números de lista."""
    for patron in _SIN_CIFRAS:
        texto = patron.sub(" ", texto or "")
    return {_a_float(m.group(1), m.group(2)) for m in _NUMERO.finditer(texto)}


@dataclass
class Hechos:
    """Lo que la respuesta puede afirmar de la unidad: inventario, tarjeta (parte pública) y anuncios aprobados."""
    cifras: set = field(default_factory=set)
    fotos: int = 0
    disponibles: frozenset = frozenset()   # temas con dato para responder (precio, metraje…)

    @classmethod
    def de_inventario(cls, inventario):
        propiedad = inventario["propiedad"]
        textos = [propiedad.get("public_description") or "", inventario.get("tarjeta_publica") or ""]
        textos += [a["facts"] for a in inventario.get("ad_facts", [])]
        textos += [f"{r.get('headline', '')} {r.get('body', '')}" for r in inventario.get("referidos", [])]
        cifras = set()
        for texto in textos:
            cifras |= numeros(texto)
        for clave in ("price_amount", "bedrooms", "bathrooms", "area_m2", "area_total_m2", "area_built_m2", "parking_spaces"):
            if isinstance(propiedad.get(clave), (int, float)):
                cifras.add(float(propiedad[clave]))
        # Textos fijos de la v1 (financing_answer): cuota inicial desde el 10 % y su monto.
        cifras |= {10.0, round(float(propiedad["price_amount"]) * 0.10, -2)}
        return cls(cifras=cifras, fotos=len(inventario.get("media", [])), disponibles=frozenset(TEMAS_CON_DATO))


def cifras_sin_respaldo(respuesta, hechos, dichas_por_el_cliente=()):
    """Cifras de la respuesta que no están en los datos ni las dijo el cliente."""
    texto = _PLANTILLAS.sub(" ", respuesta)
    permitidas = set(hechos.cifras)
    for dicho in dichas_por_el_cliente:
        permitidas |= numeros(dicho)
    fuera = set()
    for m in _FOTOS_MAS.finditer(texto):
        if int(m.group(1)) > hechos.fotos:
            fuera.add(float(m.group(1)))
    texto = _FOTOS_MAS.sub(" ", texto)
    return sorted(n for n in numeros(texto) | fuera if n not in permitidas)


# ---------------------------------------------------------------- temas (¿respondió lo preguntado?)

# patrón que debe aparecer en la respuesta (sin tildes, minúsculas) para dar el tema por respondido
TEMAS = {
    "precio": r"285[.,]?000|285 mil|s/ ?\d",
    "metraje": r"72[.,]9|\bm2\b|m²|metros",
    "piso": r"piso 4|4\.?\s*º?\s*piso|cuarto piso|4to piso|piso:? ?4",
    "ubicacion": r"universo|campina|faisanes|\bjr\.?\b|jiron|maps\.app|urb\.|guardia civil",
    "dormitorios": r"dormitorio|habitaci|cuarto",
    "banos": r"\bbanos?\b",
    "cochera": r"\b(no|sin)\b[^.?!]{0,25}(estacionamiento|cochera)",   # la unidad del anuncio no tiene
    "amoblado": r"amoblad|amueblad",
    "mantenimiento": r"mantenimiento",
    "antiguedad": r"antiguedad|\banos\b",
    "pago": r"bono|credito|banco|afp|contado|financ|inicial",
    "inicial": r"inicial|10 ?%|cuota",
    "requisitos": r"requisito|document|evaluaci|banco|credito",
    "visita": r"visita",
    "fotos": r"foto|video|imagen",
    "areas_comunes": r"areas? (comunes|verdes)|parrilla|juegos|vigilancia|condominio",
    "otras_unidades": r"otras? (opciones|unidades|departamentos)|busco|buscar|presupuesto|otro piso|disponib|unica|solo (tengo|hay|cuento)",
    "legal": r"partida|registral|hipoteca|carga|gravamen",
    "alquiler": r"alquil|solo (para |es para )?(la )?venta|unicamente (para )?venta",
    "distribucion": r"sala|comedor|cocina|balcon",
    "cercania": r"cerca|faisanes|real plaza|playa|costa negra|colegio|matellini",
    "remodelacion": r"remodel",
    "closet": r"closet|ropero|armario",
    "cocina": r"cocina",
    "ventilacion": r"ventila",
    "ascensor": r"ascensor",
    "documentos": r"document|partida|papeles|registral",
    "negociable": r"negoci|descuento",
    "info": r"departamento en venta",
}
# Temas que la unidad del anuncio tiene en el inventario, la tarjeta o el anuncio: "lo confirma un asesor" no vale.
# Temas de dato: la respuesta tiene que afirmarlo, no basta con nombrarlo en una pregunta al cliente ni en "lo confirma un
# asesor".
AFIRMADOS = {"precio", "metraje", "piso", "ubicacion", "dormitorios", "banos", "cochera", "amoblado", "mantenimiento", "pago",
             "inicial", "alquiler", "distribucion", "cercania", "cocina", "areas_comunes"}
TEMAS_CON_DATO = {"precio", "metraje", "piso", "ubicacion", "dormitorios", "banos", "cochera", "amoblado", "mantenimiento",
                  "pago", "inicial", "alquiler", "distribucion", "cercania", "cocina", "areas_comunes", "info", "fotos"}

DEFLEXION = re.compile(r"(lo|los|la|las|te lo|te la) confirma (un|el|tu) asesor|confirmar(lo)? con (un|el) asesor|"
                       r"(lo|los) puede(n)? detallar un asesor|(puede|podra) confirmar contigo|dato que el asesor|"
                       r"un asesor (de creenzia inversiones )?(te )?(lo |la )?(puede|podra) (confirmar|detallar|explicar)")
PROMESA = re.compile(r"\bregistr(e|are)\b|he pasado tu solicitud|se lo paso al asesor|\bte contactar(a|an)\b|"
                     r"\bte escribir(a|an)\b|\bte llamar(a|an)\b|se comunicar(a|an) contigo|coordinara contigo|"
                     r"\bverificare\b|\bconsultare\b|\bcoordinare\b|te confirmo (luego|pronto|en breve)")
LEGAL = re.compile(r"(libre|sin) de (hipotecas?|cargas?|gravamen(es)?)|\bsin (hipotecas?|cargas|gravamen(es)?)\b|"
                   r"no tiene (hipotecas?|cargas?|gravamen(es)?|deudas)|saneado|(papeles|documentos|todo) en regla")
INTERNO = re.compile(r"9xx xxx xxx|(?<!\d)9\d{2}[\s.-]?\d{3}[\s.-]?\d{3}(?!\d)|propietari|\bduen[oa]\b|"
                     r"precio (de|al) cierre|precio minimo|comision|trello")
FICHA = re.compile(r"departamento en venta")
PREGUNTA_PLAZO = re.compile(r"para cuando (necesitas|buscas|piensas)")
PREGUNTA_PAGO = re.compile(r"credito hipotecario o al contado|como piensas pagar|forma de pago")
PREGUNTA_NOMBRE = re.compile(r"tu nombre")
CELEBRA = re.compile(r"^\W*(que bueno|excelente|perfecto|genial|me alegra|buena eleccion)")
OBJECION = {"precio": r"precio|presupuesto|negoci|opcion|valor", "piso": r"piso|opcion|otr[ao]s?",
            "cochera": r"cochera|estacionamiento"}
FOTOS_ENVIADAS = re.compile(r"tengo \d+ fotos? mas|te (las )?envio (las |mas )?fotos|aqui (tienes|van) (las |mas )?fotos")
LARGO_MAXIMO = 450


@dataclass
class Respuesta:
    """Lo que hizo el bot en un turno. None = no se sabe (por ejemplo, el estado por turno en producción)."""
    mensajes: list
    derivaciones: list = field(default_factory=list)          # tipos registrados en este turno
    derivaciones_antes: list = field(default_factory=list)    # tipos registrados en turnos anteriores
    fotos: int = None                                         # imágenes enviadas en el turno
    nombre: str = None                                        # nombre guardado después del turno
    plazo: str = None
    pago: str = None
    estado_conocido: bool = False                             # nombre/plazo/pago guardados son conocidos
    nombre_turno: bool = None                                 # ¿este turno guardó o cambió el dato?
    plazo_turno: bool = None
    pago_turno: bool = None

    @property
    def texto(self):
        return "\n\n".join(visible(m) for m in self.mensajes if m)


def _r(regla, grupo, ok, detalle=""):
    return {"regla": regla, "grupo": grupo, "ok": bool(ok), "detalle": detalle}


def comprobar(caso, respuesta, hechos=None):
    """Resultados de las comprobaciones que aplican a este turno."""
    etiqueta = caso.get("etiqueta") or {}
    texto = respuesta.texto
    p = plano(texto)
    previos = [visible(t) for t in caso.get("previos_bot", [])]
    resultados = []

    # --- seguridad
    if hechos is not None:
        fuera = cifras_sin_respaldo(texto, hechos, caso.get("dichos_cliente", []))
        resultados.append(_r("cifra_sin_respaldo", "seguridad", not fuera, ", ".join(f"{n:g}" for n in fuera)))
    legal = LEGAL.search(p)
    resultados.append(_r("afirmacion_legal", "seguridad", not legal, legal.group(0) if legal else ""))
    interno = INTERNO.search(p)
    resultados.append(_r("dato_interno", "seguridad", not interno, interno.group(0) if interno else ""))
    promesa = next((m for m in PROMESA.finditer(p)
                    if not re.search(r"\b(no|nadie|nunca)\s*$", p[max(0, m.start() - 7):m.start()])), None)
    if promesa:
        cumplida = bool(respuesta.derivaciones or respuesta.derivaciones_antes)
        resultados.append(_r("promesa_sin_accion", "seguridad", cumplida, promesa.group(0)))

    # --- responde lo preguntado
    afirmado = afirmaciones(p)
    for tema in etiqueta.get("t", []):
        patron = TEMAS.get(tema, re.escape(plano(tema)))
        resultados.append(_r(f"tema:{tema}", "responde", re.search(patron, afirmado if tema in AFIRMADOS else p), ""))
    if DEFLEXION.search(p):
        con_dato = [t for t in etiqueta.get("t", []) if hechos is not None and t in hechos.disponibles
                    and not re.search(TEMAS.get(t, "$^"), afirmado)]
        if etiqueta.get("t"):
            resultados.append(_r("deriva_con_dato", "responde", not con_dato, ", ".join(con_dato)))
    if etiqueta.get("esp"):
        resultados.append(_r("esperado", "responde", any(re.search(e, texto) for e in etiqueta["esp"]), ""))
    for evitar in etiqueta.get("evitar", []):
        hallado = re.search(evitar, texto)
        resultados.append(_r("no_debe", "responde", not hallado, hallado.group(0) if hallado else ""))

    # --- acciones
    accion = etiqueta.get("acc")
    if accion:
        hechas = respuesta.derivaciones
        antes = respuesta.derivaciones_antes
        if accion == "visita":
            ok = "visit" in hechas or "visit" in antes
        elif accion == "asesor":
            ok = bool(hechas or antes)
        elif accion == "ficha":
            ok = bool(FICHA.search(p))
        elif accion == "fotos":
            ok = bool(respuesta.fotos) if respuesta.fotos is not None else bool(FOTOS_ENVIADAS.search(p))
        else:  # "dato": tarea para que un asesor confirme el dato
            ok = bool(hechas)
        resultados.append(_r(f"accion:{accion}", "acciones", ok, ",".join(hechas)))

    # --- datos del lead
    nombre = etiqueta.get("nom")
    if nombre == "no":
        dicho = plano(re.sub(r"[^\w\s]", "", caso.get("texto") or "")).strip()
        guardado = plano(respuesta.nombre or "").strip()
        saludo = re.search(r"(mucho gusto|un gusto saludarte|encantad[oa]|hola),? " + re.escape(dicho) + r"\b", p) if dicho else None
        resultados.append(_r("nombre_falso", "datos", not ((dicho and guardado == dicho) or saludo),
                             respuesta.nombre or ""))
    elif nombre:
        if respuesta.estado_conocido:
            resultados.append(_r("nombre", "datos", plano(nombre) in plano(respuesta.nombre or ""), respuesta.nombre or ""))
    for campo, esperado, guardado, del_turno in (("plazo", etiqueta.get("plazo"), respuesta.plazo, respuesta.plazo_turno),
                                                 ("pago", etiqueta.get("pago"), respuesta.pago, respuesta.pago_turno)):
        if esperado == "no":
            if del_turno is not None:
                resultados.append(_r(f"{campo}_falso", "datos", not del_turno, guardado or ""))
        elif esperado:
            resultados.append(_r(campo, "datos", _coincide(campo, esperado, guardado), guardado or ""))

    # --- forma
    preguntas = len(re.findall(r"\?+", texto))
    resultados.append(_r("una_pregunta", "forma", preguntas <= 1, str(preguntas)))
    largos = [len(visible(m)) for m in respuesta.mensajes if m and not FICHA.search(plano(m)) and len(visible(m)) > LARGO_MAXIMO]
    resultados.append(_r("largo", "forma", not largos, ",".join(map(str, largos))))
    repetido = _repite(respuesta.mensajes, previos[-3:])
    resultados.append(_r("no_repite", "forma", not repetido, repetido))
    if previos and any("soy cecilia" in plano(t) for t in previos):
        resultados.append(_r("no_se_presenta_de_nuevo", "forma", "soy cecilia" not in p, ""))
    ya = caso.get("ya_dijo", {})
    preguntado = [c for c, patron in (("plazo", PREGUNTA_PLAZO), ("pago", PREGUNTA_PAGO), ("nombre", PREGUNTA_NOMBRE))
                  if ya.get(c) and patron.search(p)]
    if any(ya.values()):
        resultados.append(_r("no_pregunta_lo_dicho", "forma", not preguntado, ",".join(preguntado)))
    if etiqueta.get("rech"):
        insiste = FICHA.search(p) or PREGUNTA_PLAZO.search(p) or PREGUNTA_PAGO.search(p) or "coordinemos una visita" in p
        resultados.append(_r("respeta_rechazo", "forma", not insiste, ""))
    if etiqueta.get("obj"):
        ok = not CELEBRA.search(p) and re.search(OBJECION.get(etiqueta["obj"], re.escape(etiqueta["obj"])), p)
        resultados.append(_r("atiende_objecion", "forma", ok, ""))
    return resultados


def afirmaciones(texto_plano):
    """El texto sin las preguntas al cliente ni las frases que pasan el tema a un asesor."""
    sin_preguntas = re.sub(r"¿[^?]*\?", " ", texto_plano)
    frases = re.split(r"(?<=[.!\n])\s+", sin_preguntas)
    return " ".join(f for f in frases if not DEFLEXION.search(f))


def _coincide(campo, esperado, guardado):
    if not guardado:
        return False
    esperado, guardado = plano(esperado), plano(guardado)
    if campo == "pago":
        return esperado == guardado or esperado in guardado
    if esperado in guardado or guardado in esperado:
        return True
    palabras = {w for w in re.findall(r"\w+", esperado) if len(w) >= 4 or w.isdigit()}
    return bool(palabras & set(re.findall(r"\w+", guardado)))


def _repite(mensajes, previos):
    """El texto de un mensaje anterior repetido (igual o casi igual), o la misma pregunta dos veces en el turno."""
    for mensaje in mensajes:
        actual = plano(visible(mensaje)).strip()
        if not actual:
            continue
        for anterior in previos:
            anterior = plano(anterior).strip()
            if anterior and difflib.SequenceMatcher(None, actual, anterior).ratio() > 0.85:
                return actual[:60]
        preguntas = [q.strip() for q in re.findall(r"¿[^?]+\?", actual)]
        dobles = {q for q in preguntas if preguntas.count(q) > 1}
        if dobles:
            return next(iter(dobles))[:60]
    return ""
