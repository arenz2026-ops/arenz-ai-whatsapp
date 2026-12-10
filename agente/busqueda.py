"""Búsqueda en el inventario para el agente (docs/AGENTE_IA_PROPUESTA.md §2.3, fase 6).

buscar_inventario (lectura) envuelve app.InventoryStore.find_matches: las mismas reglas de elegibilidad de la v1
(unidad activa, aprobada, disponibilidad confirmada en los últimos 7 días, colaboración confirmada si es de un tercero),
solo departamentos en venta. Devuelve hasta 3 unidades con sus datos públicos, el total y lo que no se puede confirmar.

Los criterios tienen que salir de lo que escribió el cliente, como las citas de guardar_dato_del_lead: un presupuesto,
una moneda, un distrito o un número de dormitorios que el cliente no dijo no se buscan (la herramienta responde con el
motivo y la IA pregunta). Así la búsqueda que queda en el CRM es la del cliente, no una suposición de la IA.

mostrar_opciones (escritura) deja pendiente la lista numerada de opciones, que escribe el código (listado()), como la
ficha: la IA nunca escribe precios, áreas ni unidades. La lista lleva las marcas "Ref." que usa la v1 para saber qué
opciones vio el cliente ("la 2"), y termina con la misma pregunta que el listado de la v1 (el seguimiento automático la
reconoce).

Aquí no se importa app.py: el webhook pasa un Buscador con el inventario y la función de distritos de la v1.
"""
import re

from agente import lectura
from agente.datos import CONFIRMADO, numero, precio
from agente.escritura import plano

MONEDAS = ("PEN", "USD")
ENTREGAS = ("inmediata", "futura", "cualquiera")
MAX_DISTRITOS = 3            # como la v1 (validated_slot_updates)
MAX_OPCIONES = 3             # como la v1 (INVENTORY_MAX_RESULTS)
MAX_RESULTADOS = 30          # referencias que se recuerdan para mostrar más opciones
PRESUPUESTO_MINIMO, PRESUPUESTO_MAXIMO = 1000, 10_000_000
CIERRE_DEL_LISTADO = ("Responde con el número de la opción que te interesa y te envío la ficha completa y fotografías "
                      "del proyecto.")
NOTA_DE_TERCEROS = ("Las publicadas por terceros no son captaciones de {marca}: reconfirmamos disponibilidad con el "
                    "anunciante antes de coordinar una visita.")

SOLES = re.compile(r"\bsoles?\b|\bs/|\bpen\b|\blucas?\b", re.IGNORECASE)
DOLARES = re.compile(r"d[oó]lar|\$|\busd\b|\bverdes\b", re.IGNORECASE)
COCHERA = re.compile(r"cochera|estacionamiento|parking|garaje|garage", re.IGNORECASE)
CUALQUIER_DISTRITO = re.compile(
    r"cualquier (?:distrito|zona|lugar|sitio)|no importa (?:el |la )?(?:distrito|zona|lugar)|"
    r"me da igual (?:el |la )?(?:distrito|zona)|todos los distritos|en todo lima|donde sea|en qu[eé] distritos?",
    re.IGNORECASE)
PALABRAS = {"un": 1, "uno": 1, "una": 1, "dos": 2, "tres": 3, "cuatro": 4, "cinco": 5, "seis": 6, "siete": 7, "ocho": 8,
            "nueve": 9, "diez": 10}
PISO = re.compile(r"\bPiso (\d{1,2})\.")
SIGLAS = {"sjl", "sjm", "smp", "jm"}


class Buscador:
    """El inventario (app.InventoryStore o InventarioDelCliente) y cómo la v1 reconoce un distrito
    (app.canonical_district: alias, tildes y errores de tipeo)."""

    def __init__(self, inventario, distrito_canonico):
        self.inventario = inventario
        self.distrito_canonico = distrito_canonico
        self._mencionados = {}

    def distrito(self, texto):
        try:
            return self.distrito_canonico(texto) if isinstance(texto, str) and texto.strip() else None
        except Exception:  # noqa: BLE001 — un nombre raro no es un distrito
            return None

    def mencionados(self, mensajes):
        """Los distritos que nombró el cliente en sus mensajes (cada frase de 1 a 4 palabras, como la v1 los lee)."""
        clave = tuple(mensajes)
        if clave not in self._mencionados:
            hallados = set()
            for mensaje in mensajes:
                palabras = re.findall(r"[a-záéíóúüñ]+", (mensaje or "").casefold())
                for largo in (4, 3, 2, 1):
                    for inicio in range(0, max(0, len(palabras) - largo + 1)):
                        frase = " ".join(palabras[inicio:inicio + largo])
                        distrito = self.distrito(frase)
                        # Una palabra corta solo si es el distrito o su sigla: "como" no es Comas.
                        if distrito and (largo > 1 or len(frase) >= 5 or plano(distrito) == frase
                                         or frase in SIGLAS):
                            hallados.add(distrito)
            self._mencionados[clave] = hallados
        return self._mencionados[clave]


# --------------------------------------------------------------------------- evidencia
def _cifras_del_cliente(mensajes):
    from agente.guardas import cifras  # aquí, para no importar las guardas al cargar el módulo
    valores = set()
    for mensaje in mensajes:
        # "300 000" es una sola cifra; "S/300,000" también.
        texto = re.sub(r"(?<=\d)[  ](?=\d{3}\b)", "", mensaje or "")
        for _, encontrados in cifras(texto):
            valores.update(encontrados)
    return valores


def _dijo_el_numero(n, mensajes):
    if n in _cifras_del_cliente(mensajes):
        return True
    palabras = set(re.findall(r"[a-z]+", plano(" ".join(mensajes))))
    return any(PALABRAS.get(p) == n for p in palabras)


def _moneda_dicha(mensajes):
    texto = " ".join(mensajes)
    return {m for m, patron in (("PEN", SOLES), ("USD", DOLARES)) if patron.search(texto)}


def _error(motivo):
    return {"ok": False, "error": motivo}


def criterios_validos(buscador, mensajes, distritos, presupuesto, moneda, dormitorios, cochera, piso_max, entrega,
                      previa=None):
    """(criterios normalizados, None) o (None, motivo para la IA).

    previa: la búsqueda que ya quedó guardada (de un turno anterior o de la v1); sus valores valen como dichos aunque
    el mensaje del cliente ya no esté en el historial."""
    previa = previa if isinstance(previa, dict) else {}
    if not isinstance(distritos, list) or not all(isinstance(d, str) for d in distritos):
        return None, "distritos debe ser una lista de nombres"
    if len(distritos) > MAX_DISTRITOS:
        return None, f"busca en {MAX_DISTRITOS} distritos como máximo: pregúntale cuáles prefiere"
    canonicos, mencionados = [], buscador.mencionados(mensajes)
    for nombre in distritos:
        distrito = buscador.distrito(nombre)
        if not distrito:
            return None, f"«{nombre}» no es un distrito de Lima que conozca: pregúntale al cliente en qué distrito busca"
        if distrito not in mencionados and distrito not in (previa.get("distritos") or []):
            return None, (f"el cliente no nombró {distrito}: busca solo en los distritos que dijo, o pregúntale en cuáles "
                          "busca")
        if distrito not in canonicos:
            canonicos.append(distrito)
    cualquiera = not canonicos
    if cualquiera and not any(CUALQUIER_DISTRITO.search(m or "") for m in mensajes) and \
            not (previa and not previa.get("distritos")):
        return None, "falta el distrito: pregúntale en qué distrito o zona busca"
    if isinstance(presupuesto, bool) or not isinstance(presupuesto, int) or presupuesto <= 0:
        return None, "falta el presupuesto: pregúntale cuánto piensa invertir (en soles o en dólares)"
    if not PRESUPUESTO_MINIMO <= presupuesto <= PRESUPUESTO_MAXIMO:
        return None, "ese presupuesto no parece un monto de compra: confírmalo con el cliente"
    if presupuesto != previa.get("presupuesto") and presupuesto not in _cifras_del_cliente(mensajes):
        return None, ("el cliente no dijo ese presupuesto: usa el monto que escribió, tal cual (300 mil = 300000), o "
                      "pregúntaselo; no lo supongas")
    if moneda not in MONEDAS:
        return None, "la moneda es PEN (soles) o USD (dólares)"
    dichas = _moneda_dicha(mensajes) | ({previa["moneda"]} if previa.get("moneda") else set())
    if moneda not in dichas:
        return None, ("el cliente no dijo si su presupuesto es en soles o en dólares: pregúntaselo" if not dichas
                      else f"el cliente habló de {'soles' if 'PEN' in dichas else 'dólares'}, no de la moneda que usaste")
    if isinstance(dormitorios, bool) or not isinstance(dormitorios, int) or not 0 <= dormitorios <= 10:
        return None, "dormitorios: un número de 1 a 10, o 0 si el cliente no lo dijo"
    if dormitorios and dormitorios != previa.get("dormitorios") and not _dijo_el_numero(dormitorios, mensajes):
        return None, "el cliente no dijo cuántos dormitorios: usa 0 o pregúntaselo"
    if not isinstance(cochera, bool):
        return None, "cochera: true solo si el cliente la pidió"
    if cochera and not previa.get("cochera") and not any(COCHERA.search(m or "") for m in mensajes):
        return None, "el cliente no pidió cochera: usa false"
    if isinstance(piso_max, bool) or not isinstance(piso_max, int) or not 0 <= piso_max <= 60:
        return None, "piso_max: el piso más alto que acepta el cliente, o 0 si no lo dijo"
    if piso_max and piso_max != previa.get("piso_max") and not _dijo_el_numero(piso_max, mensajes):
        return None, "el cliente no dijo hasta qué piso: usa 0 o pregúntaselo"
    if entrega not in ENTREGAS:
        return None, f"entrega: {', '.join(ENTREGAS)}"
    return {"distritos": canonicos, "presupuesto": presupuesto, "moneda": moneda, "dormitorios": dormitorios,
            "cochera": cochera, "piso_max": piso_max, "entrega": entrega}, None


def a_criterios_v1(criterios):
    """Los criterios de la búsqueda en la forma de la v1 (find_matches y conversation_searches.state.criteria)."""
    salida = {"operation": "compra", "property_type": "departamento", "districts": list(criterios["distritos"]),
              "budget_max": criterios["presupuesto"], "currency": criterios["moneda"]}
    if not criterios["distritos"]:
        salida["any_district"] = True
    if criterios.get("dormitorios"):
        salida["bedrooms"] = criterios["dormitorios"]
    if criterios.get("cochera"):
        salida["parking_required"] = True
    if criterios.get("entrega") in ("inmediata", "futura"):
        salida["delivery_preference"] = criterios["entrega"]
    return salida


# --------------------------------------------------------------------------- unidades
def piso(item):
    hallado = PISO.search((item.get("public") or {}).get("public_description") or "")
    return int(hallado.group(1)) if hallado else None


def entrega(item):
    dato = lectura._entrega(item, (item.get("public") or {}).get("public_description") or "")
    return dato["valor"] if dato["estado"] == CONFIRMADO else "por confirmar"


def de_un_tercero(item):
    return (item.get("public") or {}).get("provenance") == "third_party"


def opcion(item):
    """Lo que la IA puede decir de una opción (datos públicos, como el listado de la v1)."""
    public = item["public"]
    proyecto, _ = lectura.proyecto_y_unidad(public)
    area = public.get("area_total_m2") or public.get("area_m2")
    estacionamiento = lectura._estacionamiento(public, [])
    salida = {
        "referencia": public["public_reference"],
        "proyecto": proyecto,
        "distrito": public.get("district"),
        "precio": precio(public["price_amount"], public.get("currency")),
        "dormitorios": numero(public["bedrooms"]) if public.get("bedrooms") is not None else None,
        "area": f"{numero(area)} m²" if area else None,
        "piso": piso(item),
        "entrega": entrega(item),
        "estacionamiento": estacionamiento["valor"] if estacionamiento["estado"] == CONFIRMADO else "por confirmar",
    }
    if de_un_tercero(item):
        salida["publicada_por_un_tercero"] = True
    return salida


def buscar_inventario(buscador, memoria, mensajes, **argumentos):
    """La herramienta de lectura. Deja en la memoria la búsqueda (para el CRM y la v1) y las referencias halladas
    (para mostrar_opciones)."""
    criterios, motivo = criterios_validos(buscador, mensajes, previa=memoria.get("busqueda"), **argumentos)
    if motivo:
        return _error(motivo)
    hallados, _ = buscador.inventario.find_matches(a_criterios_v1(criterios))
    resumen = getattr(hallados, "summary", None)
    encontrados = list(hallados or [])
    filtros = criterios["entrega"] != "cualquiera" or criterios["piso_max"]
    if criterios["entrega"] != "cualquiera":
        encontrados = [i for i in encontrados if (i.get("delivery") or "por_confirmar") == criterios["entrega"]]
    sin_piso = 0
    if criterios["piso_max"]:
        sin_piso = len([i for i in encontrados if piso(i) is None])
        encontrados = [i for i in encontrados if piso(i) is None or piso(i) <= criterios["piso_max"]]
    previa = {k: v for k, v in (memoria.get("busqueda") or {}).items() if k != "fuente"}
    nueva = previa != criterios
    memoria["busqueda"] = criterios
    if nueva:
        memoria["opciones_mostradas"] = []
    referencias = [i["public"]["public_reference"] for i in encontrados]
    memoria["resultados"] = referencias[:MAX_RESULTADOS]
    vistas = set(memoria.get("opciones_mostradas") or [])
    nuevas = [i for i in encontrados if i["public"]["public_reference"] not in vistas]
    por_entrega = {}
    for item in encontrados:
        clave = item.get("delivery") or "por_confirmar"
        por_entrega[clave] = por_entrega.get(clave, 0) + 1
    total = len(encontrados)
    if resumen and not filtros:
        conteo = {k: resumen.get(k, 0) for k in ("inmediata", "futura", "por_confirmar")}
        total, por_entrega = sum(conteo.values()), {k: v for k, v in conteo.items() if v}
    resultado = {"ok": True, "criterios": {**criterios, "presupuesto": precio(criterios["presupuesto"],
                                                                                criterios["moneda"])},
                 "total": total, "por_entrega": por_entrega, "opciones": [opcion(i) for i in nuevas[:MAX_OPCIONES]],
                 "quedan": max(0, len(nuevas) - MAX_OPCIONES)}
    por_confirmar = []
    if criterios["cochera"] and any(opcion(i)["estacionamiento"] == "por confirmar" for i in nuevas[:MAX_OPCIONES]):
        por_confirmar.append("estacionamiento: en algunas opciones no está confirmado")
    if sin_piso:
        por_confirmar.append("piso: en algunas opciones no figura el piso")
    if por_confirmar:
        resultado["por_confirmar"] = por_confirmar
    if not total:
        resultado["nota"] = ("No hay opciones verificadas con esos criterios: dilo con claridad y propón ampliar el "
                             "distrito o el presupuesto, o un asesor (derivar_a_asesor con sin_resultados).")
    elif not nuevas:
        resultado["nota"] = "Ya le mostraste todas las opciones de esta búsqueda: propón ampliarla o un asesor."
    else:
        resultado["nota"] = ("Para mostrarlas usa mostrar_opciones con sus referencias (el código escribe la lista). "
                             "No escribas tú precios, áreas ni datos de las opciones.")
    return resultado


# --------------------------------------------------------------------------- lista que escribe el código
def mostrar_opciones(inventario, memoria, acciones, referencias):
    if not isinstance(referencias, list) or not 1 <= len(referencias) <= MAX_OPCIONES:
        return _error(f"de 1 a {MAX_OPCIONES} referencias")
    referencias = list(dict.fromkeys(r.strip() for r in referencias if isinstance(r, str) and r.strip()))
    halladas = memoria.get("resultados") or []
    for referencia in referencias:
        if referencia not in halladas:
            return _error(f"{referencia} no salió en la última búsqueda: usa las referencias de buscar_inventario")
        if not inventario.unit_item(referencia):
            return _error(f"{referencia} ya no está activa en el inventario")
    if not referencias:
        return _error("indica las referencias de buscar_inventario")
    mostradas = memoria.setdefault("opciones_mostradas", [])
    for referencia in referencias:
        if referencia not in mostradas:
            mostradas.append(referencia)
    acciones.append({"tipo": "mostrar_opciones", "referencias": referencias})
    return {"ok": True, "numeros": {r: mostradas.index(r) + 1 for r in referencias},
            "hecho": ("El código enviará la lista numerada con los datos de cada opción y la pregunta para elegir. "
                      "Acompáñala con una frase corta, sin datos de las opciones y sin preguntas.")}


def listado(inventario, memoria, referencias, marca):
    """(lo que ve el cliente, lo que se guarda con las marcas Ref.) de la lista de opciones, en el formato del listado
    de la v1 (app.brief_listing)."""
    mostradas = memoria.get("opciones_mostradas") or []
    visibles, guardadas, terceros = [], [], False
    for referencia in referencias:
        item = inventario.unit_item(referencia)
        if not item:
            raise LookupError(referencia)
        datos = opcion(item)
        titulo = f"{mostradas.index(referencia) + 1 if referencia in mostradas else len(visibles) + 1}. " \
                 f"{datos['proyecto'] or 'Departamento'} · {datos['distrito']}"
        partes = [datos["precio"]]
        if datos["dormitorios"]:
            partes.append(f"{datos['dormitorios']} dorm")
        if datos["area"]:
            partes.append(datos["area"])
        partes.append("entrega inmediata" if datos["entrega"] == "inmediata" else
                      datos["entrega"].replace("en construcción, ", "") if datos["entrega"] != "por confirmar"
                      else "entrega por confirmar")
        if datos.get("publicada_por_un_tercero"):
            partes.append("publicada por un tercero")
            terceros = True
        linea = " · ".join(partes)
        visibles.append(f"{titulo}\n{linea}")
        guardadas.append(f"{titulo}\n{linea} · Ref. {referencia}")
    cola = [NOTA_DE_TERCEROS.format(marca=marca)] if terceros else []
    visible = "\n\n".join(visibles + cola + [CIERRE_DEL_LISTADO])
    guardado = "\n\n".join(guardadas + cola + [CIERRE_DEL_LISTADO])
    return visible, guardado
