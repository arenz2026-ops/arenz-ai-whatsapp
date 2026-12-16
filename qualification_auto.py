"""«Lo que busca» (filtro de los 5) regenerado desde TODAS las fuentes del lead.

Hasta el 09/12 la calificación solo la escribía el bot con lo que el cliente le escribía por WhatsApp. Lo que el asesor
sabía por una llamada (nota), por una tarea o por un mensaje que él mismo envió no llegaba al resumen: José Medina Vidal,
Marujita Torres, Edgar y Leila Durand quedaron con el dato original del bot.

Ahora cada nota, tarea o mensaje (cliente o asesor) pone al lead en una cola (sql/crm_lo_que_busca_automatico.sql).
Supabase llama cada minuto a /tareas/lo-que-busca; aquí se toman los leads pendientes, se leen sus fuentes en orden de
fecha (crm_qual_sources), la IA devuelve el filtro de los 5 completo y vigente, y crm_qual_apply_auto lo guarda: la
versión anterior queda en el historial de la ficha.
"""
import json
import logging
import time

import requests

from agente.modelos import ANTHROPIC_URL, ANTHROPIC_VERSION

logger = logging.getLogger("arenz.qualification_auto")

PAYMENT_METHODS = ["contado", "credito", "credito + contado", "contado o credito", "fovipol", "por_definir"]


def _nullable(kind, extra=None):
    """Un dato que puede no saberse, sin tipos unión: la salida estructurada de Claude rechaza más de unos pocos
    (HTTP 400 del 16/12 con 26). Un texto desconocido va vacío (""); un número, entero o sí/no desconocido se omite.
    clean() descarta ambos, así que en la ficha queda igual que un null."""
    schema = {"type": kind}
    if extra:
        schema.update(extra)
    if "enum" in schema:
        schema["enum"] = ["" if x is None else x for x in schema["enum"]]
    if kind != "string":
        schema["_optional"] = True
    return schema


def _group(properties):
    required = [k for k, v in properties.items() if not v.pop("_optional", False)]
    return {"type": "object", "additionalProperties": False, "required": required, "properties": properties}


SCHEMA = _group({
    "que": _group({
        "operation": _nullable("string", {"enum": ["compra", "alquiler", None]}),
        "property_type": _nullable("string", {"enum": ["departamento", "casa", "oficina", "terreno", "local", None]}),
        "bedrooms": _nullable("integer"),
        "bedrooms_min": _nullable("integer"),
        "area_min_m2": _nullable("number"),
        "parking_required": _nullable("boolean"),
        "floor_max": _nullable("integer"),
        "floor_pref": _nullable("string"),
        "age_max_years": _nullable("integer"),
        "age_pref": _nullable("string"),
        "uso": _nullable("string"),
        "notes": _nullable("string"),
    }),
    "donde": _group({
        "districts": {"type": "array", "items": {"type": "string"}},
        "notes": _nullable("string"),
    }),
    "cuanto": _group({
        "currency": _nullable("string", {"enum": ["PEN", "USD", None]}),
        "budget_min": _nullable("number"),
        "budget_max": _nullable("number"),
        "inicial": _nullable("number"),
        "cuota_mensual": _nullable("number"),
        "notes": _nullable("string"),
    }),
    "como": _group({
        "payment_method": _nullable("string", {"enum": PAYMENT_METHODS + [None]}),
        "bank": _nullable("string"),
        "credit_status": _nullable("string"),
        "notes": _nullable("string"),
    }),
    "cuando": _group({
        "purchase_timeline": _nullable("string"),
        "delivery_preference": _nullable("string", {"enum": ["inmediata", "futura", None]}),
        "notes": _nullable("string"),
    }),
    "resumen_cambios": {"type": "string"},
})

INSTRUCTIONS = (
    "Eres el registro comercial de una inmobiliaria en Lima. Recibes TODAS las fuentes de un cliente (lead): las notas que el asesor registró tras cada llamada, las tareas del asesor y la conversación de WhatsApp con "
    "el cliente (mensajes del cliente, del bot y del asesor). Reconstruye el filtro de los 5 COMPLETO y vigente: QUÉ, "
    "DÓNDE, CUÁNTO, CÓMO y CUÁNDO. Las notas y tareas las escribió el asesor con lo que el cliente le dijo por teléfono: "
    "valen igual que lo que el cliente escribe.\n"
    "Las fuentes llegan en una sola línea de tiempo, de la más antigua a la más reciente; la última entrada viene "
    "marcada como MÁS RECIENTE.\n"
    "Reglas:\n"
    "- Lo más reciente manda. Si una fuente posterior da un dato distinto (dormitorios, presupuesto, plazo, entrega, "
    "forma de pago), ese dato reemplaza al anterior aunque lo anterior se haya repetido muchas veces. Si una fuente "
    "posterior da la lista de distritos que busca, esa lista es la vigente: un distrito que ya no menciona o que "
    "descarta («no Surco», «ya no Lince») sale. Solo si la fuente posterior dice que amplía («también acepta») se "
    "suman a los anteriores.\n"
    "- Los mensajes de prueba o de conversaciones viejas no pesan más que una nota reciente del asesor.\n"
    "- OFERTA NO ES BÚSQUEDA: el bot y el asesor muchas veces describen un inmueble que se le ofrece (área, piso, "
    "antigüedad, baños, vista, precio, estacionamiento, urbanización). Eso es la oferta, no lo que busca el cliente: "
    "nunca lo pongas como requisito ni en notes. Un dato es requisito solo si el cliente lo pidió o lo puso como "
    "condición («mínimo 80 m²», «hasta 300 mil», «máximo tercer piso»), o si la nota del asesor lo registra como lo "
    "que el cliente busca. Que el cliente consulte por un anuncio no hace del precio del anuncio su presupuesto.\n"
    "- Si el cliente acepta varias formas de pago («contado o banco»), usa contado o credito, no solo una.\n"
    "- DÓNDE: TODOS los distritos que el cliente acepta, no solo el primero. Usa nombres de distrito de Lima o Callao "
    "(Surco para Santiago de Surco, Magdalena para Magdalena del Mar, Cercado de Lima, San Juan de Miraflores, San "
    "Martín de Porres). No incluyas distritos que descartó, donde vive o trabaja, ni los de inmuebles que solo se le "
    "ofrecieron. Zonas, urbanizaciones o referencias (Matellini, Cedros de Villa, cerca de la playa) van en notes.\n"
    "- CUÁNTO: el presupuesto del cliente, nunca el precio de una opción que se le ofreció. La cuota inicial va en "
    "inicial y la cuota mensual en cuota_mensual, nunca como presupuesto. Montos como números (300 mil = 300000). "
    "Moneda PEN o USD.\n"
    "- QUÉ: bedrooms es el número de dormitorios que pide (si da un rango, el mayor) y bedrooms_min el mínimo que "
    "acepta. parking_required: true si el estacionamiento es indispensable, false si no lo necesita, null si no se sabe. "
    "floor_max es el piso más alto que acepta; floor_pref, la preferencia de piso en palabras. age_max_years es la "
    "antigüedad máxima en años; age_pref, lo que dijo de la antigüedad (nuevo, seminuevo, no muy antiguo). area_min_m2, "
    "el área mínima. uso: para vivir, inversión, etc.\n"
    "- CÓMO: forma de pago (contado, credito, credito + contado, contado o credito, fovipol, por_definir), banco y "
    "estado del crédito.\n"
    "- CUÁNDO: el plazo de compra o mudanza en palabras breves; delivery_preference = inmediata si quiere entrega "
    "inmediata o no acepta proyectos en construcción, futura si acepta en planos.\n"
    "- notes: solo detalles útiles de ese bloque que no tienen campo propio, breves. Nunca nombres del asesor ni "
    "teléfonos.\n"
    "- Los mensajes marcados «WhatsApp · bot (oferta)» los escribe la inmobiliaria: casi siempre describen el inmueble "
    "ofrecido. De ellos no sale ningún requisito del cliente.\n"
    "- No inventes: si un dato nunca se dio, deja el texto vacío (\"\") o no incluyas el número, entero o sí/no.\n"
    "- resumen_cambios: una línea con lo principal que pide el cliente.\n"
    "Devuelve únicamente el JSON del esquema."
)


FUENTE = {"nota": "Nota del asesor (llamada)", "tarea": "Tarea del asesor", "cliente": "WhatsApp · cliente",
          "asesor": "WhatsApp · asesor", "bot": "WhatsApp · bot (oferta)"}


def timeline(sources):
    """Notas, tareas y WhatsApp en una sola línea de tiempo; la última entrada se marca como la más reciente."""
    items = []
    for note in sources.get("notas") or []:
        items.append({"fecha": note.get("fecha"), "fuente": FUENTE["nota"], "texto": note.get("texto")})
    for task in sources.get("tareas") or []:
        text = " — ".join(x for x in [task.get("titulo"), task.get("detalle")] if x)
        if task.get("hecha"):
            text += " (tarea cerrada)"
        items.append({"fecha": task.get("fecha"), "fuente": FUENTE["tarea"], "texto": text})
    for message in sources.get("whatsapp") or []:
        items.append({"fecha": message.get("fecha"), "fuente": FUENTE.get(message.get("de"), "WhatsApp"), "texto": message.get("texto")})
    items = [x for x in items if x.get("texto")]
    items.sort(key=lambda x: str(x.get("fecha") or ""))
    if items:
        items[-1] = dict(items[-1], fuente=items[-1]["fuente"] + " · MÁS RECIENTE")
    return items


def build_input(sources):
    return ("Lead: " + json.dumps(sources.get("lead") or {}, ensure_ascii=False, default=str) + "\n\n"
            "Línea de tiempo (de la más antigua a la más reciente):\n"
            + "\n".join(f"[{x['fecha']}] {x['fuente']}: {x['texto']}" for x in timeline(sources)))


# Desde el 16/12 «Lo que busca» lo hace Claude (Messages API) con la clave ANTHROPIC_API_KEY de Render: la cuenta de
# OpenAI se quedó sin crédito el 14/12 y desde entonces la cola fallaba con 429. Haiku 5.5 es el modelo por defecto
# (bajo costo); Sonnet 5.5 solo entra como respaldo si Haiku falla.
DEFAULT_MODELS = ["claude-haiku-5-5", "claude-sonnet-5-5"]
EFFORT = "medium"
MAX_TOKENS = 8000
# gunicorn corta la petición a los 30 s: cada llamada tiene 20 s y no se empieza otra pasados 8 s de la vuelta.
HTTP_TIMEOUT = 20
RUN_LIMIT, RUN_BUDGET_SECONDS = 1, 8  # una ficha por minuto: cada llamada tarda ~10 s y las no procesadas gastaban intentos


def build_payload(sources, model):
    return {
        "model": model, "max_tokens": MAX_TOKENS,
        "system": [{"type": "text", "text": INSTRUCTIONS, "cache_control": {"type": "ephemeral"}}],
        "messages": [{"role": "user", "content": build_input(sources)}],
        "output_config": {"effort": EFFORT, "format": {"type": "json_schema", "schema": SCHEMA}},
    }


def headers(api_key):
    return {"x-api-key": api_key, "anthropic-version": ANTHROPIC_VERSION, "content-type": "application/json"}


def output_text(body):
    """El JSON que devolvió Claude. Si se negó o se cortó, ValueError: queda en la cola para reintentar."""
    if not isinstance(body, dict):
        return ""
    reason = body.get("stop_reason")
    if reason in ("refusal", "max_tokens"):
        raise ValueError(f"respuesta incompleta de la IA (stop_reason={reason})")
    return "".join(b.get("text") or "" for b in body.get("content") or []
                   if isinstance(b, dict) and b.get("type") == "text")


def clean(result, canonical_district=None):
    """Del JSON de la IA, los cinco bloques listos para guardar: sin vacíos, con distritos canónicos."""
    out = {}
    for group in ("que", "donde", "cuanto", "como", "cuando"):
        block = result.get(group) if isinstance(result.get(group), dict) else {}
        kept = {}
        for key, value in block.items():
            if value is None or value == "" or value == []:
                continue
            if isinstance(value, str):
                value = value.strip()
                if not value:
                    continue
            kept[key] = value
        if group == "donde" and kept.get("districts"):
            districts, unknown = [], []
            for name in kept["districts"]:
                found = canonical_district(name) if canonical_district else name
                if found and found not in districts:
                    districts.append(found)
                elif not found:
                    unknown.append(str(name))
            if districts:
                kept["districts"] = districts
            else:
                kept.pop("districts")
            if unknown:
                kept["notes"] = "; ".join([x for x in [kept.get("notes"), ", ".join(unknown)] if x])
        if group == "cuanto" and kept.get("budget_max") is not None and kept.get("budget_min") is not None \
                and kept["budget_min"] > kept["budget_max"]:
            kept["budget_min"], kept["budget_max"] = kept["budget_max"], kept["budget_min"]
        if kept:
            out[group] = kept
    return out


class Store:
    """Acceso a Supabase con la clave de servicio (la de ConversationMemoryStore)."""

    def __init__(self, memory):
        self.memory = memory

    def claim(self, limit):
        return self.memory.rpc("crm_qual_queue_claim", {"p_limit": limit}) or []

    def sources(self, phone):
        return self.memory.rpc("crm_qual_sources", {"p_phone": phone}) or {}

    def apply(self, phone, qualification, reasons):
        return self.memory.rpc("crm_qual_apply_auto", {"p_phone": phone, "p_q": qualification, "p_reasons": reasons})

    def done(self, phone, last_at, error=None):
        try:
            self.memory.rpc("crm_qual_queue_done", {"p_phone": phone, "p_last_at": last_at, "p_error": error})
        except ValueError:
            pass   # la función no devuelve nada (204): el cierre ya quedó hecho


class RegenerationError(requests.HTTPError):
    """Falla de la IA con el código HTTP y el tipo de error del proveedor, sin la clave ni el texto del cliente."""


def error_detail(response):
    detail = f"HTTP {response.status_code}"
    try:
        error = (response.json() or {}).get("error") or {}
    except ValueError:
        error = {}
    if isinstance(error, dict):
        code = error.get("code") or error.get("type")
        message = str(error.get("message") or "")[:160]
        detail += "".join(f" {x}" for x in [code, message and f"({message})"] if x)
    return detail


def regenerate(store, phone, reasons, api_key, model, canonical_district=None, http=None):
    sources = store.sources(phone)
    has_text = sources.get("notas") or sources.get("tareas") or sources.get("whatsapp")
    if not has_text:
        return "sin_fuentes", None
    models = [m for m in dict.fromkeys(model if isinstance(model, (list, tuple)) else [model]) if m]
    failures = []
    for i, name in enumerate(models):
        response = (http or requests).post(ANTHROPIC_URL, json=build_payload(sources, name), timeout=HTTP_TIMEOUT,
                                           headers=headers(api_key))
        if response.status_code < 400:
            break
        failures.append(f"{name}: {error_detail(response)}")
        # Si el modelo preferido no está disponible o está saturado para esta clave, se usa el siguiente.
        if response.status_code in (400, 403, 404, 429, 500, 502, 503, 529) and i < len(models) - 1:
            continue
        # Antes solo quedaba «HTTPError» en el registro y en la cola, sin código ni motivo (falla del 14/12).
        raise RegenerationError("; ".join(failures), response=response)
    if failures:
        logger.info("Lo que busca: modelo de respaldo usado tras %s", "; ".join(failures))
    text = output_text(response.json())
    result = json.loads(text)
    qualification = clean(result, canonical_district)
    if not qualification:
        return "vacio", result.get("resumen_cambios")
    store.apply(phone, qualification, list(reasons or []))
    return "ok", result.get("resumen_cambios")


def run(store, api_key, model, canonical_district=None, limit=4, budget_seconds=45, log=logger, http=None):
    """Procesa la cola. Devuelve [(phone, resultado, resumen)]."""
    started, results = time.monotonic(), []
    if not api_key:
        return results
    for row in store.claim(limit):
        phone, reasons, last_at = row.get("phone"), row.get("reasons") or [], row.get("last_at")
        if time.monotonic() - started > budget_seconds:
            store.done(phone, last_at, "sin tiempo en esta vuelta")
            results.append((phone, "pospuesto", None))
            continue
        try:
            outcome, summary = regenerate(store, phone, reasons, api_key, model, canonical_district, http)
            store.done(phone, last_at)
            results.append((phone, outcome, summary))
            log.info("Lo que busca regenerado: outcome=%s reasons=%s", outcome, ",".join(reasons))
        except (requests.RequestException, ValueError, KeyError, TypeError) as error:
            detail = type(error).__name__ + (f": {error}" if isinstance(error, (RegenerationError, ValueError, KeyError)) else "")
            log.warning("Lo que busca no regenerado: error=%s", detail[:400])
            try:
                store.done(phone, last_at, detail)
            except requests.RequestException:
                pass
            results.append((phone, "error", None))
    return results
