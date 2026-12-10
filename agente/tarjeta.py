"""Saneamiento de la tarjeta de Trello: solo la parte pública de la descripción llega a la IA.

La tarjeta mezcla datos públicos del inmueble (edificio, dirección, mapa, cercanías, áreas comunes, descripción) con datos
internos (titulares, teléfonos y contactos de visita, empresa desarrolladora, comentarios, precio de cierre,
"negociable", comisiones, situación legal). La v1 corta la cabecera interna y borra algunas líneas (app.clean_card_text);
aquí se va más lejos, en tres capas:

1. Secciones: el texto se lee por secciones reconocidas por su encabezado. Lo anterior al primer encabezado público, las
   secciones internas y las secciones que no se reconocen se descartan enteras.
2. Líneas: dentro de las secciones públicas se descarta toda línea con palabras internas, legales o de pago, con un
   teléfono o un correo, con montos de dinero o con metrajes. El precio y el área salen del inventario; los de la
   tarjeta pueden ser de otra tipología o estar desactualizados (Universo 407: tarjeta S/ 285,000 "negociable",
   inventario S/ 295,000 el 01/12).
3. Características: además, ninguna línea con cifras. Piso, dormitorios, baños y metraje son datos del inventario; una
   cifra de la tarjeta podría contradecirlo.

La situación legal (hipotecas, cargas, gravámenes) nunca sale de aquí: la confirma un asesor con la partida registral, y
el aviso de carga de la unidad viene de su client_notice (agente/lectura.py).
"""
import re

LIMITE_LINEAS = 12
LIMITE_CARACTERES = 160

# Encabezados reconocidos por cómo empiezan (sin emojis, viñetas ni markdown).
SECCIONES = (
    ("interna", re.compile(
        r"(?:informaci[oó]n del proyecto|empresa|constructora|inmobiliaria|t[ií]tulares?|propietari|due[ñn]|contactos?\b|"
        r"n[uú]mero de contacto|comentarios?|observaci|notas?\b|precios?\b|financ|formas? de pago|pagos?\b|separaci|"
        r"comisi|legal|document|partida|cargas?\b|grav[aá]men|hipotec|datos internos|internos?\b|visitas?\b)",
        re.IGNORECASE)),
    ("edificio", re.compile(r"datos del? edificio|edificio\b", re.IGNORECASE)),
    ("direccion", re.compile(r"direcci[oó]n", re.IGNORECASE)),
    ("ubicacion", re.compile(r"ubicaci[oó]n|mapa", re.IGNORECASE)),
    ("cercanias", re.compile(r"cerca\b|entorno|alrededores|referencias?\b", re.IGNORECASE)),
    ("areas_comunes", re.compile(r"[aá]reas? comunes|zonas? comunes|amenities", re.IGNORECASE)),
    ("descripcion", re.compile(r"descripci[oó]n|caracter[ií]sticas|distribuci[oó]n|t[ií]tulo del inmueble|acabados",
                               re.IGNORECASE)),
)
PUBLICAS = {"edificio", "direccion", "ubicacion", "cercanias", "areas_comunes", "descripcion"}

# Personas, contactos, comentarios internos y condiciones comerciales: nunca al cliente.
INTERNA = re.compile(
    r"t[ií]tular|propietari|due[ñn]o|contacto|tel[eé]fono|celular|whats\s*app|wsp\b|correo|e-?mail|"
    r"empresa desarrolladora|constructora|comentario|observaci|intern[oa]|confidencial|"
    r"precio|cierre|negociab|comisi[oó]n|ratio|descuento|oferta|"
    r"llaves?\b|clave|c[oó]digo de acceso|portero|vigilante",
    re.IGNORECASE)
# Situación legal: nunca se afirma ("Documentos en regla", en la tarjeta de Universo 407); la confirma un asesor con la
# partida registral.
LEGAL = re.compile(r"embargo|hipotec|grav[aá]men|\bcargas?\b|partida|registral|legal|sunarp|independiz|saneamiento|"
                   r"saneado|document|en regla|t[ií]tulo de propiedad|inscri", re.IGNORECASE)
# Pago y financiamiento: salen de los textos aprobados y del anuncio, no de la tarjeta.
PAGO = re.compile(r"separaci|\bpagos?\b|cuota|\bbancos?\b|financ|\bbono\b|mi\s*vivienda|\bafp\b|cr[eé]dito",
                  re.IGNORECASE)
TELEFONO = re.compile(r"(?<!\d)\+?\d(?:[\s.\-()]*\d){6,}(?!\d)")
CORREO = re.compile(r"\S+@\S+")
MONTO = re.compile(r"S/\.?\s*\d|US\$|\$\s*\d|\d[\d.,]*\s*(?:soles|d[oó]lares|lucas|mil\b|k\b)|\d\s*%|por ciento",
                   re.IGNORECASE)
AREA = re.compile(r"\d\s*(?:m²|m2\b|mt²|mt2\b|mts?\b|metros)", re.IGNORECASE)
DIGITO = re.compile(r"\d")
MAPA = re.compile(r"https://(?:maps\.app\.goo\.gl|goo\.gl/maps|(?:www\.)?google\.[a-z.]+/maps)/[^\s)\]\"]+")
ENLACE = re.compile(r"\[([^\]]*)\]\(([^)\s]+)[^)]*\)")
EMOJI = re.compile("[\U0001F000-\U0001FAFF←-⇿⌀-⏿①-➿⤀-⥿⬀-⯿"
                   "️‍⃣]")
ANTIGUEDAD = re.compile(r"antig[üu]edad\W*(?:de\s+)?(\d{1,3})\s*a[nñ]os", re.IGNORECASE)
ESTRENO = re.compile(r"de estreno|a estrenar|\bestreno\b", re.IGNORECASE)
PISOS = re.compile(r"edificio de (\d{1,2}) pisos|\b(\d{1,2}) pisos\b", re.IGNORECASE)
ASCENSOR = re.compile(r"(sin\s+)?ascensor", re.IGNORECASE)


def limpiar(linea):
    """Sin markdown, emojis ni viñetas; los enlaces quedan como su URL."""
    texto = ENLACE.sub(lambda m: m.group(2) if m.group(2).startswith("http") else m.group(1), linea or "")
    texto = EMOJI.sub(" ", texto)
    texto = re.sub(r"[*_`>#]+", "", texto)
    texto = re.sub(r"^\s*(?:[-•·–—]+|\d{1,2}[.)])\s+", "", texto)
    texto = re.sub(r"^[^\w¿¡(\"'“]+", "", texto)
    return re.sub(r"\s+", " ", texto).strip(" .;,")


def _mayusculas(texto):
    letras = [c for c in texto if c.isalpha()]
    return len(letras) >= 4 and all(c.isupper() for c in letras)


def encabezado(linea):
    """("seccion", nombre, valor) si la línea abre una sección ("🎯DESCRIPCIÓN", "📍UBICACIÓN: <url>", "### Entorno");
    ("campo", nombre, valor) si es un dato suelto con nombre ("📍 **Dirección:** Jr. …", "Precio: S/ …"), que no cambia
    de sección; None si es contenido."""
    crudo = (linea or "").strip()
    texto = limpiar(crudo)
    if not texto:
        return None
    cabeza, dos_puntos, valor = texto.partition(":")
    cabeza, valor = cabeza.strip(), valor.strip()
    destacada = (crudo.startswith("#") or "🔴" in crudo or _mayusculas(cabeza)
                 or bool(re.fullmatch(r"\W*\*\*[^*]+\*\*\W*", crudo)))
    conocida = next((nombre for nombre, patron in SECCIONES if patron.match(cabeza)), None)
    if conocida and dos_puntos and valor and not destacada:
        return "campo", conocida, valor
    if conocida and (destacada or dos_puntos or any(p.fullmatch(cabeza) for _, p in SECCIONES)):
        return "seccion", conocida, valor
    if destacada and len(cabeza.split()) <= 7:
        return "seccion", "desconocida", ""
    return None


def secciones(tarjeta):
    """{sección pública: [líneas limpias]}; lo interno, lo previo al primer encabezado público y lo desconocido se
    descartan."""
    resultado, actual = {}, None
    for linea in (tarjeta or "").splitlines():
        abre = encabezado(linea)
        if abre:
            tipo, nombre, valor = abre
            if tipo == "seccion":
                actual = nombre
            # Un campo suelto vale aunque esté en otra sección pública ("Dirección:" dentro de DATOS DEL EDIFICIO), pero
            # no dentro de una sección interna ni antes del primer encabezado público.
            if valor and nombre in PUBLICAS and (tipo == "seccion" or actual in PUBLICAS):
                resultado.setdefault(nombre, []).append(valor)
            continue
        texto = limpiar(linea)
        if texto and actual in PUBLICAS:
            resultado.setdefault(actual, []).append(texto)
    return resultado


def linea_publica(texto, cifras=True, pago=False):
    """False si la línea tiene algo interno o legal, un teléfono, un correo, un monto, un metraje o una frase que solo
    presenta una lista ("…cercanía a todo lo necesario:"); también si habla de pago (salvo pago=True, para las
    cercanías: "bancos y mercados") y, con cifras=False, si tiene cualquier número."""
    return not (INTERNA.search(texto) or LEGAL.search(texto) or TELEFONO.search(texto) or CORREO.search(texto)
                or MONTO.search(texto) or AREA.search(texto) or texto.rstrip().endswith(":")
                or (not pago and PAGO.search(texto)) or (not cifras and DIGITO.search(texto)))


def _corta(lineas):
    vistas, salida = set(), []
    for linea in lineas:
        linea = linea[:LIMITE_CARACTERES].strip()
        clave = linea.casefold()
        if linea and clave not in vistas:
            vistas.add(clave)
            salida.append(linea)
    return salida[:LIMITE_LINEAS]


def datos_de_tarjeta(tarjeta):
    """Los datos públicos de la tarjeta, ya saneados:

    {antiguedad, pisos_edificio, ascensor, direccion, mapa, cercanias[], areas_comunes[], caracteristicas[]}.
    Un dato ausente es None (o lista vacía); nunca se completa.
    """
    partes = secciones(tarjeta)
    edificio = [l for l in partes.get("edificio", []) if linea_publica(l)]
    descripcion = [l for l in partes.get("descripcion", []) if linea_publica(l)]
    todas = edificio + descripcion + partes.get("areas_comunes", [])

    antiguedad = None
    for linea in edificio + descripcion:
        hallada = ANTIGUEDAD.search(linea)
        if hallada:
            antiguedad = f"{int(hallada.group(1))} años"
            break
        if re.search(r"antig[üu]edad", linea, re.IGNORECASE) and ESTRENO.search(linea):
            antiguedad = "de estreno"
            break
    pisos = next((int(m.group(1) or m.group(2)) for l in edificio for m in [PISOS.search(l)] if m), None)
    ascensor = None
    for linea in todas:
        hallado = ASCENSOR.search(linea)
        if hallado and linea_publica(linea):
            ascensor = "sin ascensor" if hallado.group(1) else "con ascensor"
            break

    direccion = next((l for l in partes.get("direccion", []) if l and not INTERNA.search(l) and not LEGAL.search(l)
                      and not TELEFONO.search(l) and not CORREO.search(l) and not MONTO.search(l)), None)
    ubicacion = partes.get("ubicacion", [])
    mapa = next((m.group(0) for l in ubicacion + partes.get("direccion", []) for m in [MAPA.search(l)] if m), None)
    cercanias = [l for l in partes.get("cercanias", []) + [u for u in ubicacion if not MAPA.search(u)]
                 if linea_publica(l, pago=True)]
    areas_comunes = [l for l in partes.get("areas_comunes", []) if linea_publica(l)]
    # Lo descriptivo sin cifras: antigüedad y pisos ya se extrajeron; piso, dormitorios, baños y área son del inventario.
    caracteristicas = [l for l in edificio + descripcion
                       if linea_publica(l, cifras=False) and not re.search(r"antig[üu]edad", l, re.IGNORECASE)
                       and not re.match(r"(?:direcci|ubicaci)", l, re.IGNORECASE)]
    return {
        "antiguedad": antiguedad,
        "pisos_edificio": pisos,
        "ascensor": ascensor,
        "direccion": direccion[:LIMITE_CARACTERES] if direccion else None,
        "mapa": mapa,
        "cercanias": _corta(cercanias),
        "areas_comunes": _corta(areas_comunes),
        "caracteristicas": _corta(caracteristicas),
    }


# --------------------------------------------------------------------------- datos internos (para la guarda G4)
PERSONA = re.compile(r"(?:t[ií]tular(?:es)?|propietari[oa]s?|due[ñn][oa]s?|contactos?|encargad[oa]|portero|"
                     r"administrador[a]?|vendedor[a]?)\b\s*:?\s*(.*)", re.IGNORECASE)
NOMBRE_COMPUESTO = re.compile(r"[A-ZÁÉÍÓÚÑ][a-záéíóúñ]+(?:\s+(?:(?:de|del|la|las|los)\s+)*[A-ZÁÉÍÓÚÑ][a-záéíóúñ]+)+")
NOMBRE_SUELTO = re.compile(r"\b[A-ZÁÉÍÓÚÑ][a-záéíóúñ]{2,}\b")
TRATAMIENTOS = {"Sr", "Sra", "Srta", "Don", "Doña", "Ing", "Dr", "Dra", "Lic", "Portero", "Portera", "Vigilante",
                "Titular", "Titulares", "Propietario", "Propietaria", "Dueño", "Dueña", "Contacto", "Encargado",
                "Encargada", "Administrador", "Administradora", "Vendedor", "Vendedora"}


def datos_internos(tarjeta):
    """Los nombres de personas de la parte interna de la tarjeta (titulares, contactos, comentarios), que la respuesta
    al cliente nunca puede contener. Se buscan en las secciones internas o desconocidas, en lo previo al primer
    encabezado público y en toda línea que nombre a un titular, dueño o contacto. Los teléfonos, correos y montos no
    hacen falta aquí: la guarda los bloquea por su forma."""
    nombres, actual = [], "interna"
    for linea in (tarjeta or "").splitlines():
        abre = encabezado(linea)
        if abre and abre[0] == "seccion":
            actual = abre[1]
        texto = limpiar(linea)
        if not texto:
            continue
        persona = PERSONA.search(texto)
        if actual not in PUBLICAS or persona:
            compuestos = NOMBRE_COMPUESTO.findall(texto)
            nombres += [n for n in compuestos if not set(n.split()) <= TRATAMIENTOS]
            if persona:
                nombres += [n for n in NOMBRE_SUELTO.findall(persona.group(1)) if n not in TRATAMIENTOS]
    vistos, salida = set(), []
    for nombre in nombres:
        nombre = " ".join(p for p in nombre.split() if p not in TRATAMIENTOS)
        if nombre and nombre.casefold() not in vistos:
            vistos.add(nombre.casefold())
            salida.append(nombre)
    return salida
