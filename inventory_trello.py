"""Completa con la tarjeta de Trello los datos básicos de las unidades de las listas de precios.

Caso PR68 (Proretorno, 09/12): la unidad llegó al inventario sin dirección, sin n.º de unidad, sin enlace a Trello y con
estacionamiento «Por confirmar», aunque la tarjeta dice «No tiene». La base ahora toma el enlace de Trello de cualquier
columna de la lista (sql/inventario_trello_completar.sql); aquí se lee cada tarjeta y se completa lo que falte:
dirección, n.º de unidad, estacionamiento y antigüedad. Nada de lo ya cargado se pisa.

Las tarjetas del tablero «Intermediación Inmobiliaria» siguen una plantilla:
    🔴UBICACIÓN DEL DEPARTAMENTO DENTRO DEL CONDOMINIO / - Departamento 705 - Piso 7 ...
    🔴UBICACIÓN DEL ESTACIONAMIENTO. / - No tiene | - Estacionamiento N° 74 ...
    📍 DIRECCIÓN: Av. 10 de Junio N° 1020 - Dpto. 705, San Martín de Porres
    🏢 Antigüedad de 8 años
"""
import logging
import re

import requests

logger = logging.getLogger("arenz.inventory_trello")
TRELLO_API = "https://api.trello.com/1"

_MARKS = re.compile(r"[*_#`>\U0001F300-\U0001FAFF☀-➿️‍]")


def _lines(desc):
    return [_MARKS.sub("", line).strip(" -•\t") for line in (desc or "").splitlines()]


def _section(lines, title):
    """Primera línea con contenido después del título de una sección de la plantilla."""
    for i, line in enumerate(lines):
        if re.search(title, line, re.IGNORECASE):
            for nxt in lines[i + 1:i + 4]:
                if nxt:
                    return nxt
    return ""


def parse_card(desc):
    lines = _lines(desc)
    text = "\n".join(lines)
    facts = {}

    match = re.search(r"DIRECCI[ÓO]N\s*:\s*(.+)", text, re.IGNORECASE)
    if match:
        address = re.sub(r"\s+", " ", match.group(1)).strip(" .")
        if address and not re.fullmatch(r"(por (confirmar|consultar)|x+|-+)", address, re.IGNORECASE):
            facts["address"] = address[:200]

    parking = _section(lines, r"UBICACI[ÓO]N DEL ESTACIONAMIENTO")
    if re.match(r"(no tiene|sin estacionamiento|no incluye|ninguno)", parking, re.IGNORECASE):
        facts["parking_spaces"] = 0
    elif re.search(r"estacionamiento|cochera|n[°º]\s*\d+|s[óo]tano", parking, re.IGNORECASE) \
            and not re.search(r"por (confirmar|consultar)", parking, re.IGNORECASE):
        count = len(re.findall(r"estacionamiento", parking, re.IGNORECASE))
        facts["parking_spaces"] = max(1, count)

    unit = None
    location = _section(lines, r"UBICACI[ÓO]N DEL DEPARTAMENTO")
    for source in (location, facts.get("address", "")):
        match = re.search(r"(?:dpto\.?|departamento|depa\.?|unidad)\s*(?:n[°º]\s*)?([A-Z]?-?\d{2,4}[A-Z]?)\b", source, re.IGNORECASE)
        if match:
            unit = match.group(1).upper()
            break
    if unit:
        facts["unit"] = unit

    match = re.search(r"antig[üu]edad\s*(?:de|:)?\s*(\d{1,2})\s*a[ñn]os", text, re.IGNORECASE)
    if match:
        facts["age_years"] = int(match.group(1))
    elif re.search(r"\bestreno\b|\bnuevo\b", _section(lines, r"DATOS DEL EDIFICIO"), re.IGNORECASE):
        facts["age_years"] = 0
    return facts


class TrelloCards:
    def __init__(self, key, token, session=None):
        self.key, self.token = key, token
        self.http = session or requests.Session()

    def card(self, short_link):
        response = self.http.get(f"{TRELLO_API}/cards/{short_link}", timeout=20,
                                 params={"key": self.key, "token": self.token, "fields": "name,desc,closed"})
        response.raise_for_status()
        return response.json()


class Store:
    def __init__(self, memory):
        self.memory = memory

    def pending(self):
        return self.memory.rpc("inventory_trello_pending", {}) or []

    def apply(self, source_reference, facts):
        return self.memory.rpc("inventory_apply_trello_facts", {"p_source_reference": source_reference, "p_facts": facts})


FIELDS = {"dirección": "address", "n.º de unidad": "unit", "estacionamiento": "parking_spaces", "antigüedad": "age_years"}


def run(store, trello, log=logger):
    """Devuelve {'revisadas': n, 'completadas': n, 'sin_datos': n, 'errores': n}.

    Solo se guarda lo que la base pide para esa unidad (`faltan`): en un proyecto nuevo, la tarjeta es del proyecto y
    solo aporta la dirección; el estacionamiento y el n.º de unidad se toman únicamente en unidades de segundo uso.
    """
    counts = {"revisadas": 0, "completadas": 0, "sin_datos": 0, "errores": 0}
    cards = {}
    for row in store.pending():
        short_link = row.get("short_link")
        wanted = {FIELDS[x] for x in row.get("faltan") or [] if x in FIELDS}
        if not short_link or not wanted:
            continue
        counts["revisadas"] += 1
        try:
            if short_link not in cards:
                cards[short_link] = parse_card(trello.card(short_link).get("desc"))
            facts = {k: v for k, v in cards[short_link].items() if k in wanted}
            result = store.apply(row["source_reference"], facts) if facts else None
            if result and result.get("completado"):
                counts["completadas"] += 1
                log.info("Inventario completado desde Trello: card=%s campos=%s", short_link, ",".join(result["completado"]))
            else:
                counts["sin_datos"] += 1
        except (requests.RequestException, ValueError, KeyError) as error:
            counts["errores"] += 1
            log.warning("Inventario Trello: card=%s error=%s", short_link, type(error).__name__)
    return counts
