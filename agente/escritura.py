"""Herramientas de escritura del agente (docs/AGENTE_IA_PROPUESTA.md §2.3).

La IA pide; el código valida y deja una acción pendiente en `Escritura.acciones`. Aquí nada se ejecuta: no se escribe en
Supabase ni se envía nada por WhatsApp. Con AGENTE_IA=campana, el webhook ejecuta las acciones de un turno que pasó las
guardas, en el mismo commit atómico de la v1 (agente/campana.py); en la sombra quedan simuladas. La memoria de la conversación sí se actualiza en el momento, para
que el resto del turno vea lo guardado (una ficha ya enviada no se vuelve a pedir, una foto no se repite).

Cada herramienta devuelve {"ok": True, ...} con lo que de verdad se hizo ("hecho"), para que la respuesta de la IA
prometa exactamente eso, o {"ok": False, "error": ...} con el motivo, para que no prometa nada.
"""
import re
import unicodedata

from agente import agenda as agendas
from agente.datos import MARCA, precio

CAMPOS = ("nombre", "plazo", "forma_pago", "estado_credito", "se_adapta", "requisito", "objecion",
          "preferencia_visita", "dni_visitantes", "zona", "presupuesto")
DNI = re.compile(r"(?<!\d)\d{8}(?!\d)")
TIPOS_DE_DERIVACION = ("llamada", "asesor", "dato_pendiente", "negociacion", "legal", "sin_resultados")
MOTIVOS_DE_CIERRE = ("lo_pensara", "no_le_interesa", "solo_alquiler", "fuera_de_lima", "otro")
MAX_FOTOS = 5
SIN_PREFERENCIA = "sin_preferencia"

# Palabras de consulta o de respuesta que no son nombres: 05/12, "Precio" quedó como nombre de un cliente (…1136).
NO_ES_NOMBRE = {
    "precio", "precios", "costo", "cuanto", "ubicacion", "direccion", "donde", "informacion", "info", "detalles",
    "foto", "fotos", "video", "departamento", "depa", "dpto", "casa", "visita", "visitar", "cochera", "estacionamiento",
    "metraje", "area", "piso", "pisos", "dormitorio", "dormitorios", "bano", "banos", "credito", "contado", "hipotecario",
    "banco", "bono", "afp", "inicial", "cuota", "hola", "buenas", "buenos", "dias", "tardes", "noches", "gracias", "ok",
    "okey", "si", "no", "claro", "listo", "perfecto", "genial", "quiero", "quisiera", "interesa", "interesado",
    "interesada", "consulta", "pregunta", "asesor", "asesora", "agente", "corredor", "cliente", "senor", "senora", "sr",
    "sra", "srta", "joven", "amigo", "amiga", "manana", "hoy", "ahora", "pronto", "lima", "chorrillos", "surco",
    "miraflores", "barranco", "lince", "venta", "alquiler", "compra", "comprar", "soles", "dolares", "mil", "anuncio",
    "publicacion", "disponible", "vendido", "mas", "otra", "otro", "nada", "bien", "excelente", "chevere", "bacan",
}
CONECTORES = {"de", "del", "la", "las", "los", "y"}
PALABRA_DE_NOMBRE = re.compile(r"[A-Za-zÁÉÍÓÚÜÑáéíóúüñ'\-]{2,20}")

PLAZOS = (
    ("sin_definir", r"no s[eé]\b|evaluando|todav[ií]a no|a[uú]n no|por definir|depende|viendo"),
    ("inmediato", r"\bya\b|\bahora\b|inmediat|lo antes posible|cuanto antes|urgente|este mes|apuro|de frente"),
    ("1_3_meses", r"\b(?:1|un|uno|2|dos|3|tres)\s*mes|pr[oó]ximo mes|siguiente mes"),
    ("3_6_meses", r"\b(?:4|cuatro|5|cinco|6|seis)\s*meses|medio a[nñ]o"),
    ("6_12_meses", r"\b(?:7|8|9|10|11|12|siete|ocho|nueve|diez|once|doce)\s*meses|fin(?:ales)? de a[nñ]o|este a[nñ]o"),
    ("mas_de_un_ano", r"pr[oó]ximo a[nñ]o|\b(?:un|1|dos|2)\s*a[nñ]os?\b|\b20(?:2[7-9]|3\d)\b"),
)
FORMAS_DE_PAGO = (
    ("por_definir", r"no s[eé]\b|evaluando|depende|por definir|todav[ií]a no"),
    ("mixto", r"ambos|mixto|parte\b.*\bparte|ahorros? y (?:cr[eé]dito|banco)|(?:cr[eé]dito|banco).* y .*contado"),
    ("credito_hipotecario", r"cr[eé]dito|hipotec|\bbanco|financ|pr[eé]stamo"),
    ("contado", r"contado|efectivo|\bcash\b|ahorros|recursos propios"),
)
ESTADOS_DE_CREDITO = (
    ("no_califica", r"no califico|me rechaz|no me (?:aprob|dieron)"),
    ("aprobado", r"aprobad|precalific|pre-?aprobad|ya (?:tengo|me dieron) el cr[eé]dito"),
    ("en_tramite", r"tr[aá]mite|evaluaci[oó]n|evaluando|en proceso|solicit"),
    ("sin_iniciar", r"no he|a[uú]n no|todav[ií]a no|sin iniciar|no tengo|por iniciar"),
)
ENCAJE = (
    ("parcial", r"\bpero\b|aunque|m[aá]s o menos|depende|casi"),
    ("no", r"^\s*no\b|no se adapta|no me sirve|no me gusta|no me interesa|muy peque|no es lo que"),
    ("si", r"^\s*s[ií]\b|me gusta|me encanta|se adapta|perfecto|me sirve|me interesa|est[aá] bien|excelente"),
)
NORMALIZADORES = {"plazo": PLAZOS, "forma_pago": FORMAS_DE_PAGO, "estado_credito": ESTADOS_DE_CREDITO, "se_adapta": ENCAJE}
# Una pregunta nunca es la respuesta a otra pregunta: "¿Tiene cochera?" no es un requisito ni un "no se adapta", y
# "¿Se puede con crédito?" no es la forma de pago. Las objeciones y la preferencia de visita sí pueden venir como
# pregunta ("¿No es muy caro?", "¿Puede ser el sábado?").
NO_DESDE_PREGUNTA = {"nombre", "plazo", "forma_pago", "estado_credito", "se_adapta", "requisito"}
INTERROGATIVA = re.compile(r"^\s*(?:y\s+)?(?:qué|cómo|cuánto|cuánta|cuántos|cuántas|cuál|cuáles|dónde|cuándo)\b",
                           re.IGNORECASE)


def plano(texto):
    """Sin tildes, en minúsculas y con un solo espacio entre palabras: para comparar citas con lo que escribió el
    cliente aunque la IA cambie una tilde o un signo."""
    sin_tildes = "".join(c for c in unicodedata.normalize("NFD", (texto or "").casefold())
                         if unicodedata.category(c) != "Mn")
    return " ".join(re.findall(r"[a-z0-9ñ]+", sin_tildes))


def es_pregunta(cita, mensajes):
    """True si la cita sale de una pregunta del cliente: la oración que la contiene lleva signo de interrogación o
    empieza con una palabra interrogativa con tilde ("cuánto cuesta")."""
    buscado = plano(cita)
    for mensaje in mensajes or []:
        for oracion in re.findall(r"[^.!?\n]+[.!?]*", mensaje or ""):
            if buscado and buscado in plano(oracion):
                return "?" in oracion or "¿" in oracion or bool(INTERROGATIVA.match(oracion.lstrip(" ¡¿")))
    return False


def normalizar(campo, valor, cita=""):
    """La etiqueta fija del valor (plazo, forma de pago, estado del crédito, encaje), o None si no se reconoce."""
    opciones = NORMALIZADORES.get(campo)
    if not opciones:
        return None
    etiquetas = [etiqueta for etiqueta, _ in opciones]
    if valor in etiquetas:
        return valor
    for texto in (valor, cita):
        for etiqueta, patron in opciones:
            if re.search(patron, texto or "", re.IGNORECASE):
                return etiqueta
    return None


def nombre_propio(valor):
    """'ana maría' -> 'Ana María'; None si no parece un nombre de persona (1 a 4 palabras con letras, sin palabras de
    consulta ni de otras respuestas)."""
    palabras = (valor or "").strip(" .,!¡").split()
    if not palabras or len(palabras) > 6 or not all(PALABRA_DE_NOMBRE.fullmatch(p) for p in palabras):
        return None
    reales = [p for p in palabras if p.casefold() not in CONECTORES]
    if not 1 <= len(reales) <= 4 or palabras[0].casefold() in CONECTORES or palabras[-1].casefold() in CONECTORES:
        return None
    if any(plano(p) in NO_ES_NOMBRE for p in reales):
        return None
    return " ".join(p.casefold() if p.casefold() in CONECTORES else p[:1].upper() + p[1:].lower() for p in palabras)


class Escritura:
    """Valida y registra las escrituras que pide la IA durante un turno, sin ejecutarlas.

    mensajes_cliente: lo que escribió el cliente en este turno y en el historial reciente; toda cita y toda preferencia
    de visita tienen que estar ahí, literal.
    nombre_valido: validación adicional del nombre (en la fase 3, app.bare_name de la v1).
    agenda: la agenda del asesor (agente/agenda.py); registrar_visita solo acepta una hora que esté libre ahí.
    distrito_valido: el distrito canónico de un nombre o None (app.canonical_district), para guardar la zona.
    """

    def __init__(self, inventario, memoria, mensajes_cliente, nombre_valido=None, agenda=None, ahora=None,
                 distrito_valido=None):
        self.inventario = inventario
        self.distrito_valido = distrito_valido
        self.agenda = agenda      # agente.agenda.Agenda, o None: sin agenda no se confirma ninguna hora
        self.ahora = ahora        # cuándo llegó el mensaje (la sombra lo atiende después)
        self.memoria = memoria
        self.mensajes_cliente = [m for m in mensajes_cliente or [] if isinstance(m, str) and m.strip()]
        self.nombre_valido = nombre_valido
        self.acciones = []

    # ------------------------------------------------------------------ utilidades
    def _citado(self, texto):
        buscado = plano(texto)
        return bool(buscado) and any(buscado in plano(m) for m in self.mensajes_cliente)

    def _unidad(self, referencia):
        referencia = (referencia or "").strip()
        return (referencia, self.inventario.unit_item(referencia)) if referencia else (referencia, None)

    @staticmethod
    def _error(motivo):
        return {"ok": False, "error": motivo}

    # ------------------------------------------------------------------ herramientas
    def guardar_dato_del_lead(self, campo, valor, cita):
        valor, cita = (valor or "").strip(), (cita or "").strip()
        if campo not in CAMPOS:
            return self._error(f"campo desconocido; usa uno de: {', '.join(CAMPOS)}")
        if not valor or not cita:
            return self._error("valor y cita son obligatorios")
        if len(valor) > 120 or len(cita) > 300:
            return self._error("valor o cita demasiado largos")
        if not self._citado(cita):
            return self._error("la cita tiene que copiar literalmente lo que escribió el cliente")
        if campo in NO_DESDE_PREGUNTA and es_pregunta(cita, self.mensajes_cliente):
            return self._error("eso es una pregunta del cliente, no una respuesta: respóndela y no la guardes como dato")
        lead = self.memoria["lead"]
        normalizado = None
        if campo == "dni_visitantes":
            return self._guardar_dni(valor, cita)
        if campo == "zona":
            return self._guardar_zona(valor, cita)
        if campo == "presupuesto":
            return self._guardar_presupuesto(valor, cita)
        if campo == "nombre":
            actual = lead.get("nombre") or {}
            if actual.get("fuente") == "manual":
                return self._error("el nombre lo cargó un asesor: no se cambia")
            normalizado = nombre_propio(valor)
            if not normalizado or (self.nombre_valido and not self.nombre_valido(normalizado)):
                return self._error("eso no es un nombre de persona; no lo guardes")
            if not all(plano(p) in plano(cita).split() for p in normalizado.split() if p.casefold() not in CONECTORES):
                return self._error("el nombre tiene que estar en la cita")
        else:
            normalizado = normalizar(campo, valor, cita)
            if campo == "plazo":
                valor, normalizado = self._plazo_con_ano(valor, cita, normalizado)
        registro = {"valor": normalizado or valor, "texto": valor, "cita": cita, "fuente": "cliente"}
        if campo in ("requisito", "objecion"):
            lista = lead.setdefault(campo + "s" if campo == "requisito" else "objeciones", [])
            if all(plano(r.get("texto")) != plano(valor) for r in lista):
                lista.append(registro)
        else:
            lead[campo] = registro
        self.acciones.append({"tipo": "guardar_dato", "campo": campo, "valor": registro["valor"], "texto": valor,
                              "cita": cita})
        return {"ok": True, "campo": campo, "guardado": registro["valor"]}

    def _plazo_con_ano(self, valor, cita, normalizado):
        """"Marzo de 2027" dicho en diciembre de 2026 no es "en más de un año": si el año es este o el siguiente, queda lo
        que dijo el cliente. Un año suelto completa el mes que ya había dado."""
        if re.search(r"\beste a[nñ]o\b|\bfin(?:ales)? de a[nñ]o\b", cita or "", re.IGNORECASE):
            # Lo que falta del año, no "6 a 12 meses": en diciembre, "este año" es ya.
            faltan = 12 - agendas.en_lima(self.ahora).month
            return valor, ("inmediato" if not faltan else "1_3_meses" if faltan <= 3 else
                           "3_6_meses" if faltan <= 6 else "6_12_meses")
        ano = re.search(r"\b(20\d{2})\b", f"{valor} {cita}")
        if not ano or int(ano.group(1)) > agendas.en_lima(self.ahora).year + 1:
            return valor, normalizado
        anterior = (self.memoria["lead"].get("plazo") or {}).get("texto") or ""
        if re.fullmatch(r"\D{0,8}20\d{2}\D{0,3}", valor) and anterior and ano.group(1) not in anterior:
            valor = f"{anterior} {ano.group(1)}"
        return valor, None

    def _guardar_zona(self, valor, cita):
        """Los distritos o zonas donde busca el cliente. Se suman a los que ya dijo: el asesor necesita todos."""
        nombres = [n.strip(" .") for n in re.split(r",|/|;|\s+[oyu]\s+", valor) if n.strip(" .")]
        distritos = []
        for nombre in nombres[:5]:
            distrito = self.distrito_valido(nombre) if self.distrito_valido else None
            distritos.append(distrito or nombre)
        if not distritos:
            return self._error("indica el distrito o la zona que dijo el cliente")
        anteriores = (self.memoria["lead"].get("zona") or {}).get("distritos") or []
        todos = list(dict.fromkeys([*anteriores, *distritos]))
        registro = {"valor": ", ".join(todos), "distritos": todos, "texto": valor, "cita": cita, "fuente": "cliente"}
        self.memoria["lead"]["zona"] = registro
        self.acciones.append({"tipo": "guardar_dato", "campo": "zona", "valor": registro["valor"], "texto": valor,
                              "cita": cita})
        return {"ok": True, "campo": "zona", "guardado": registro["valor"]}

    def _guardar_presupuesto(self, valor, cita):
        """El monto que escribió el cliente, con su moneda si la dijo. Ni el monto ni la moneda se suponen."""
        from agente.busqueda import DOLARES, SOLES
        from agente.guardas import cifras  # aquí, para no importar las guardas al cargar el módulo
        texto = re.sub(r"(?<=\d)[ \u00a0](?=\d{3}\b)", "", cita)
        montos = [v for _, valores in cifras(texto) for v in valores]
        if not montos:
            return self._error("el cliente no escribió un monto en esa cita")
        monto = max(montos)
        if monto < 10_000:
            return self._error("ese monto no parece un presupuesto de compra (¿habla de miles, o de un alquiler?): "
                               "pregúntaselo antes de guardarlo")
        moneda = "USD" if DOLARES.search(cita) else "PEN" if SOLES.search(cita) else None
        anterior = self.memoria["lead"].get("presupuesto") or {}
        if not moneda and anterior.get("monto") == monto:
            moneda = anterior.get("moneda")
        limpio = precio(monto, moneda) if moneda else f"{int(monto):,}"
        self.memoria["lead"]["presupuesto"] = {"valor": limpio, "monto": monto, "moneda": moneda, "texto": valor,
                                               "cita": cita, "fuente": "cliente"}
        self.acciones.append({"tipo": "guardar_dato", "campo": "presupuesto", "valor": limpio, "texto": valor,
                              "cita": cita})
        salida = {"ok": True, "campo": "presupuesto", "guardado": limpio}
        if not moneda:
            salida["falta"] = "no dijo la moneda: pregúntale si es en soles o en dólares y vuelve a guardarlo"
        return salida

    def _guardar_dni(self, valor, cita):
        """El DNI de quienes irán a la visita, solo para el trámite de ingreso al inmueble. Se guarda en la memoria del
        lead y en ningún otro sitio: el código no lo envía a nadie ni lo usa para evaluar al cliente, y el número no
        va a las acciones ni a la traza del turno."""
        if not self.memoria.get("visitas"):
            return self._error("el DNI solo se pide después de registrar la visita")
        numeros = list(dict.fromkeys(DNI.findall(valor)))
        if not numeros or re.sub(r"[\d\s,;y.-]", "", valor):
            return self._error("valor: solo los números de DNI (8 dígitos cada uno), separados por comas")
        if len(numeros) > 4 or any(n not in DNI.findall(cita) for n in numeros):
            return self._error("cada DNI tiene que estar en la cita, tal como lo escribió el cliente (máximo 4)")
        anteriores = ((self.memoria["lead"].get("dni_visitantes") or {}).get("valor") or "").split(", ")
        todos = [n for n in dict.fromkeys([*anteriores, *numeros]) if n][:4]
        self.memoria["lead"]["dni_visitantes"] = {"valor": ", ".join(todos), "fuente": "cliente"}
        self.acciones.append({"tipo": "guardar_dato", "campo": "dni_visitantes", "valor": f"recibido ({len(todos)})",
                              "texto": f"recibido ({len(todos)})", "cita": ""})
        return {"ok": True, "campo": "dni_visitantes", "guardado": f"{len(todos)} DNI",
                "hecho": "DNI recibido. Agradece y di que un asesor gestiona la visita y le confirma. No repitas los "
                         "números ni digas que la visita está confirmada."}

    def enviar_ficha(self, referencia):
        referencia, item = self._unidad(referencia)
        if not item:
            return self._error("la unidad no está activa en el inventario")
        enviadas = self.memoria.setdefault("fichas_enviadas", [])
        self.memoria["unidad_en_foco"] = referencia
        if referencia in enviadas:
            return {"ok": True, "ya_enviada": True,
                    "hecho": "La ficha ya se envió en esta conversación: no la repitas; responde lo que pregunta."}
        enviadas.append(referencia)
        self.acciones.append({"tipo": "enviar_ficha", "referencia": referencia})
        return {"ok": True, "hecho": "El código enviará la ficha completa de la unidad. No repitas sus datos."}

    def enviar_fotos(self, referencia, cantidad):
        referencia, item = self._unidad(referencia)
        if not item:
            return self._error("la unidad no está activa en el inventario")
        if isinstance(cantidad, bool) or not isinstance(cantidad, int) or not 1 <= cantidad <= MAX_FOTOS:
            return self._error(f"cantidad entre 1 y {MAX_FOTOS}")
        aprobadas = list(self.inventario.photos_for_reference(referencia, limit=50) or [])
        if not aprobadas:
            return self._error("la unidad no tiene fotos aprobadas para clientes; ofrece un asesor")
        ya = self.memoria.setdefault("fotos_enviadas", {}).setdefault(referencia, [])
        nuevas = [u for u in aprobadas if u not in ya][:cantidad]
        if not nuevas:
            return self._error("ya se enviaron todas las fotos aprobadas; ofrece un asesor para más imágenes y planos")
        ya.extend(nuevas)
        self.memoria["unidad_en_foco"] = referencia
        self.acciones.append({"tipo": "enviar_fotos", "referencia": referencia, "urls": nuevas})
        return {"ok": True, "enviadas": len(nuevas), "quedan": len([u for u in aprobadas if u not in ya])}

    def registrar_visita(self, referencia, preferencia, fecha="", hora=""):
        """La visita con una hora solo queda registrada si esa hora está libre en la agenda del asesor
        (agente/agenda.py). Sin hora, o si la agenda no se pudo leer, queda una solicitud: el día y la hora los
        confirma un asesor y la IA no puede darla por agendada (guarda G3)."""
        referencia, item = self._unidad(referencia)
        if not item:
            return self._error("la unidad no está activa en el inventario")
        if item.get("delivery") != "inmediata":
            return self._error("solo se registran visitas de unidades de entrega inmediata; ofrece planos y brochure "
                               "con un asesor")
        preferencia = (preferencia or "").strip()
        if not preferencia or len(preferencia) > 120:
            return self._error(f"indica el día u hora que dijo el cliente, o {SIN_PREFERENCIA}")
        if preferencia != SIN_PREFERENCIA and not self._citado(preferencia):
            return self._error("la preferencia tiene que ser lo que escribió el cliente, literal")
        fecha, hora = (fecha or "").strip(), (hora or "").strip()
        if bool(fecha) != bool(hora):
            return self._error("fecha y hora van juntas (las de consultar_agenda) o las dos vacías")
        estado, inicio = None, None
        if hora:
            estado, dato = agendas.verificar(self.agenda, fecha, hora, self.ahora)
            if estado == agendas.OCUPADA:
                return self._error(dato)
            inicio = dato if estado == agendas.LIBRE else None
        visitas = self.memoria.setdefault("visitas", [])
        con_hora = self.memoria.setdefault("visitas_con_hora", {})
        self.memoria["unidad_en_foco"] = referencia
        if referencia in visitas and (not inicio or referencia in con_hora):
            hecho = (f"La visita de la referencia {referencia} ya estaba registrada"
                     + (f" para el {con_hora[referencia]}" if referencia in con_hora else
                        "; un asesor confirmará el día y la hora") + ".")
            return {"ok": True, "ya_registrada": True, "agenda": "libre" if referencia in con_hora else "sin_hora",
                    "hecho": hecho}
        if referencia not in visitas:
            visitas.append(referencia)
        accion = {"tipo": "registrar_visita", "referencia": referencia, "preferencia": preferencia}
        pendiente = {"tipo": "visita", "referencia": referencia, "preferencia": preferencia}
        if inicio:
            cita = {"dia": agendas.texto_de_dia(inicio.date()), "hora": agendas.texto_de_hora(inicio.time())}
            con_hora[referencia] = f"{cita['dia']} a las {cita['hora']}"
            accion.update(inicio=inicio.isoformat(), cuando=con_hora[referencia])
            nombre = (self.memoria["lead"].get("nombre") or {}).get("valor")
            # La tarea que quedará en la agenda del CRM a esa hora (agente/agenda.py). Aquí no se escribe nada: la crea
            # el webhook si el turno se envía; en la sombra queda simulada.
            accion.update(tarea=agendas.tarea_de_visita(referencia, inicio, nombre, preferencia))
            pendiente.update(cuando=con_hora[referencia])
            self.memoria.setdefault("pendientes_asesor", []).append(pendiente)
            self.acciones.append(accion)
            return {"ok": True, "agenda": "libre", "cita": cita,
                    "hecho": (f"Visita registrada con hora preliminar: {con_hora[referencia]} (libre en la agenda). "
                              "Dile al cliente ese día y esa hora como hora preliminar, y que un asesor de "
                              f"{MARCA} gestiona la visita y se la confirma. Nunca digas que la visita está "
                              "confirmada: la confirma un asesor.")}
        self.memoria.setdefault("pendientes_asesor", []).append(pendiente)
        self.acciones.append(accion)
        motivo = ("no se pudo revisar la agenda" if estado == agendas.NO_DISPONIBLE else "sin una hora revisada en la agenda")
        return {"ok": True, "agenda": "sin_hora",
                "hecho": (f"Solicitud de visita registrada para la referencia {referencia}, {motivo}. Di que registraste "
                          f"su solicitud de visita y que un asesor de {MARCA} le confirmará el día y la hora. No digas "
                          "que la visita está registrada, agendada o confirmada para un día u hora.")}

    def agendar_llamada(self, fecha, hora, cita):
        """La llamada a la hora que eligió el cliente (16/12): solo si esa hora está libre en la agenda del asesor. La
        tarea del CRM la crea el webhook después de guardar el turno (agente/campana.py); en la sombra queda simulada."""
        cita = (cita or "").strip()
        if not cita or len(cita) > 200:
            return self._error("cita: las palabras exactas del cliente con el día o la hora que eligió")
        if not self._citado(cita):
            return self._error("la cita tiene que copiar literalmente lo que escribió el cliente")
        estado, dato = agendas.verificar_llamada(self.agenda, fecha, hora, self.ahora)
        if estado == agendas.OCUPADA:
            return self._error(dato)
        if estado == agendas.NO_DISPONIBLE:
            return self._error("no se pudo revisar la agenda: no le confirmes la hora; llama a derivar_a_asesor con "
                               "tipo llamada y la hora que pidió en el motivo, y di que un asesor le escribirá para "
                               "coordinar la llamada")
        inicio = dato
        cita_hora = {"dia": agendas.texto_de_dia(inicio.date()), "hora": agendas.texto_de_hora(inicio.time())}
        cuando = f"{cita_hora['dia']} a las {cita_hora['hora']}"
        anterior = (self.memoria.get("llamada") or {}).get("inicio")
        if anterior == inicio.isoformat():
            return {"ok": True, "ya_agendada": True, "cita": cita_hora,
                    "hecho": f"La llamada ya estaba agendada para el {cuando}."}
        lead = self.memoria["lead"]
        nombre = (lead.get("nombre") or {}).get("valor")
        filtro = [(etiqueta, (lead.get(campo) or {}).get("texto") or (lead.get(campo) or {}).get("valor"))
                  for campo, etiqueta in (("se_adapta", "se adapta"), ("plazo", "plazo"),
                                          ("forma_pago", "forma de pago"), ("estado_credito", "crédito"),
                                          ("zona", "zona"), ("presupuesto", "presupuesto"))]
        busqueda = self.memoria.get("busqueda") if isinstance(self.memoria.get("busqueda"), dict) else {}
        if busqueda:
            filtro.insert(0, ("busca", ", ".join(str(v) for v in (
                ", ".join(busqueda.get("distritos") or []), busqueda.get("presupuesto"), busqueda.get("moneda"),
                f"{busqueda['dormitorios']}+ dorm." if busqueda.get("dormitorios") else None) if v)))
        foco = self.memoria.get("unidad_en_foco")
        if foco:
            filtro.insert(0, ("unidad", foco))
        self.memoria["llamada"] = {"inicio": inicio.isoformat(), "cuando": cuando}
        self.acciones.append({"tipo": "agendar_llamada", "inicio": inicio.isoformat(), "cuando": cuando,
                              "tarea": agendas.tarea_de_llamada(inicio, nombre, filtro, cita)})
        return {"ok": True, "agenda": "libre", "cita": cita_hora,
                "hecho": (f"Llamada agendada para el {cuando}. Confírmale al cliente ese día y esa hora en una frase "
                          f"(te llamamos de {MARCA}) y agradécele; no le hagas otra pregunta.")}

    def derivar_a_asesor(self, tipo, motivo):
        motivo = (motivo or "").strip()
        if tipo not in TIPOS_DE_DERIVACION:
            return self._error(f"tipo desconocido; usa uno de: {', '.join(TIPOS_DE_DERIVACION)}")
        if not motivo or len(motivo) > 300:
            return self._error("explica el motivo en una frase")
        referencia = self.memoria.get("unidad_en_foco")
        pendientes = self.memoria.setdefault("pendientes_asesor", [])
        hecho = f"Solicitud registrada: un asesor de {MARCA} se comunicará con el cliente."
        if any(p.get("tipo") == tipo and p.get("referencia") == referencia for p in pendientes):
            return {"ok": True, "ya_derivado": True, "hecho": hecho}
        pendientes.append({"tipo": tipo, "referencia": referencia, "motivo": motivo})
        self.acciones.append({"tipo": "derivar", "subtipo": tipo, "motivo": motivo, "referencia": referencia})
        return {"ok": True, "hecho": hecho}

    def cerrar_conversacion(self, motivo):
        if motivo not in MOTIVOS_DE_CIERRE:
            return self._error(f"motivo desconocido; usa uno de: {', '.join(MOTIVOS_DE_CIERRE)}")
        self.memoria["cerrada"] = motivo
        self.acciones.append({"tipo": "cerrar", "motivo": motivo})
        return {"ok": True, "hecho": "Conversación cerrada; despídete sin hacer más preguntas."}
