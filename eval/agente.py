"""Elección del modelo del agente (docs/AGENTE_IA_PROPUESTA.md §2.10) con las conversaciones reales de la fase 1.

Cada conversación se repite por /webhook como en la línea base (eval/repeticion.py), ahora con AGENTE_IA=campana (u on)
y un modelo candidato, con las mismas herramientas y guardas que en producción. Si el agente cae a la v1, responde la v1
con la observación que dio gpt-4.1-mini ese día, como pasaría en producción. Se califica con las comprobaciones de la
línea base y se mide lo que pide §2.10: puntaje por categoría, herramientas, rechazos de las guardas, tokens, costo y
latencia p50/p90.

    python -m eval.agente --estimar [--datos CARPETA] [--modo campana|on]
        No llama a ningún modelo. Un modelo de mentira mide el primer pedido de cada turno tal como lo arma el
        adaptador (instrucciones, herramientas, historial y contexto) y falla: responde la v1 y la conversación sigue
        como en la línea base. Los caracteres pasan a tokens con la relación que dio gpt-4.1-mini en producción con
        estas mismas conversaciones (extraction._uso_openai). Escribe eval/resultados/estimacion_modelos.{md,json}.

    python -m eval.agente --modelos claude-haiku-5-5,claude-sonnet-5-5 [--tope-usd 10] [--datos CARPETA]
        Llama de verdad y gasta: necesita ANTHROPIC_API_KEY (y OPENAI_API_KEY para gpt-4.1-mini) en el entorno. Se
        detiene al terminar el lead en que el gasto acumulado pasa el tope. Escribe eval/resultados/modelos.{md,json}
        (agregados, sin textos) y CARPETA/detalle_agente_<modelo>.md (con textos: nunca al repositorio).
"""
import argparse
import json
import os
import statistics
import sys
from collections import Counter
from datetime import date
from unittest import mock

import requests

from agente import bucle, modelos
from agente.datos import CONFIRMADO
from eval.casos import CAMPANA, armar_casos, cargar_conversaciones, cargar_etiquetas, cargar_inventario
from eval.comprobaciones import GRUPOS, Hechos
from eval.preparar import carpeta_datos

RESULTADOS = os.path.join(os.path.dirname(__file__), "resultados")
# §2.10 y la decisión de ARENZ (10/12): modelos de Anthropic; gpt-4.1-mini es el de la v1 de hoy (línea base).
CANDIDATOS = ("claude-haiku-5-5", "claude-sonnet-5-5", "claude-opus-5-5", "gpt-4.1-mini")
MODOS = ("campana", "on")
TOPE_USD = 10.0

# Regla de decisión (§2.10): el más barato con 100 % en seguridad, ≥ 90 % en "responde lo preguntado", más turnos sin
# fallas que la v1 y p90 ≤ 14 s.
SEGURIDAD_MINIMA, RESPONDE_MINIMO, P90_MAXIMO = 100.0, 90.0, 14.0

# Supuestos de la estimación: lo que no se puede saber sin llamar al modelo. La corrida mide lo real.
#   llamadas: llamadas al modelo por turno, en promedio (1 si responde de una; más si usa herramientas en rondas
#             separadas o si las guardas piden un reintento; el bucle corta en 4).
#   salida:   tokens de salida por llamada (texto, llamadas a herramientas y, en Claude, el razonamiento).
#   factor:   tokens de Claude por cada token de gpt-4.1-mini para el mismo texto en español (otro tokenizador).
#   cache:    si OpenAI reutiliza el prefijo repetido (lo hace solo, sin garantía).
ESCENARIOS = {
    "bajo": {"llamadas": 1.2, "salida": {"anthropic": 250, "openai": 200}, "factor": 1.2, "cache": True},
    "alto": {"llamadas": 2.0, "salida": {"anthropic": 700, "openai": 400}, "factor": 1.6, "cache": False},
}
TOKENS_POR_RONDA = 300      # resultados de herramientas que agrega cada ronda extra
SEGUNDOS_POR_LLAMADA = {"claude-haiku-5-5": 3, "claude-sonnet-5-5": 6, "claude-opus-5-5": 8, "gpt-4.1-mini": 3}


def proveedor(modelo):
    return "anthropic" if modelo.startswith("claude-") else "openai"


# ------------------------------------------------------------------------------------------------ estimación
def _largo(valor):
    return len(valor) if isinstance(valor, str) else len(json.dumps(valor, ensure_ascii=False))


def medir(instrucciones, mensajes, herramientas):
    """Caracteres de un pedido como lo arman los adaptadores: la parte fija (instrucciones y herramientas, la que
    queda en caché) y la conversación (historial y contexto del turno)."""
    anthropic = modelos.Anthropic("claude-haiku-5-5", "sin-clave").cuerpo(instrucciones, mensajes, herramientas)
    openai = modelos.OpenAI("gpt-4.1-mini", "sin-clave").cuerpo(instrucciones, mensajes, herramientas)
    return {"anthropic": {"fijo": len(instrucciones) + _largo(anthropic.get("tools") or []),
                          "conversacion": _largo(anthropic["messages"])},
            "openai": {"fijo": len(instrucciones) + _largo(openai.get("tools") or []),
                       "conversacion": _largo(openai["input"])}}


class Contador:
    """El modelo de --estimar: no llama a nadie. Mide el pedido y falla (ErrorDelModelo), así responde la v1."""

    modelo = "contador"

    def __init__(self):
        self.actual = None
        self.pedidos = []

    def responder(self, instrucciones, mensajes, herramientas, limite=None):
        self.pedidos.append({"id": self.actual, **medir(instrucciones, mensajes, herramientas)})
        raise modelos.ErrorDelModelo("evaluación: estimación sin llamar al modelo")


def caracteres_v1(payload):
    """Caracteres del pedido de observación de la v1, medidos igual que los del agente."""
    formato = (payload.get("text") or {}).get("format") or {}
    return len(payload.get("instructions") or "") + _largo(payload.get("input") or "") + _largo(formato)


def entrada_registrada(mensaje):
    """Tokens de entrada que cobró OpenAI por la observación de ese mensaje en producción, o None."""
    for uso in (mensaje.get("extraccion") or {}).get("_uso_openai") or []:
        if isinstance(uso, dict) and uso.get("tipo") == "observacion" and uso.get("ok") and uso.get("entrada"):
            return uso["entrada"]
    return None


def tokens_y_costo(pedidos, caracteres_por_token, modelo, escenario):
    """Tokens por tipo y US$ de los turnos medidos con un modelo y un escenario.

    Anthropic: la parte fija se escribe en caché una vez y después se lee (las llamadas van seguidas, dentro de los
    5 minutos); la conversación de la primera llamada del turno se escribe en caché (se cobra 1.25×: no se cuenta lo
    que ya quedó del turno anterior) y en cada ronda extra lo anterior se lee y lo nuevo se escribe.
    OpenAI: en el escenario con caché, lo repetido se cobra como leído de caché; en el otro, todo como entrada."""
    lado = proveedor(modelo)
    factor = escenario["factor"] if lado == "anthropic" else 1.0
    salida = escenario["salida"][lado]
    extra = escenario["llamadas"] - 1
    tokens = Counter()
    for indice, pedido in enumerate(pedidos):
        fijo = pedido[lado]["fijo"] / caracteres_por_token * factor
        conversacion = pedido[lado]["conversacion"] / caracteres_por_token * factor
        nuevo_por_ronda = salida + TOKENS_POR_RONDA
        if lado == "anthropic":
            tokens["cache_escrita" if indice == 0 else "cache_leida"] += fijo
            tokens["cache_escrita"] += conversacion
            tokens["cache_leida"] += extra * (fijo + conversacion)
            tokens["cache_escrita"] += extra * nuevo_por_ronda
        elif escenario["cache"]:
            tokens["cache_leida"] += fijo + extra * (fijo + conversacion)
            tokens["entrada"] += conversacion + extra * nuevo_por_ronda
        else:
            tokens["entrada"] += (1 + extra) * (fijo + conversacion) + extra * nuevo_por_ronda
        tokens["salida"] += escenario["llamadas"] * salida
    precios = modelos.PRECIOS[modelo]
    usd = sum(tokens[clave] * precios[clave] for clave in precios) / 1_000_000
    return {clave: round(valor) for clave, valor in tokens.items()}, round(usd, 4)


def estimar(datos=None, modo="campana", candidatos=CANDIDATOS, salida=RESULTADOS):
    from eval import repeticion  # importa app: solo cuando hace falta

    conversaciones = cargar_conversaciones(datos)
    inventario = cargar_inventario()
    contador = Contador()
    registradas = {m["id"]: entrada_registrada(m) for l in conversaciones["leads"] for m in l["mensajes"]
                   if m["rol"] == "cliente"}
    calibracion, medidos = [], set()
    original = repeticion.OpenAIGrabado.__call__

    def grabado(ia, payload):
        formato = ((payload.get("text") or {}).get("format") or {}).get("name")
        actual = contador.actual
        if formato == "arenz_conversation_observation" and registradas.get(actual) and actual not in medidos:
            medidos.add(actual)
            calibracion.append((caracteres_v1(payload), registradas[actual]))
        return original(ia, payload)

    def al_turno(mensaje):
        contador.actual = mensaje["id"]

    agente = {"modelos": (contador, None), "entorno": {"AGENTE_IA": modo, "AGENTE_IA_PORCENTAJE": "100"}}
    with mock.patch.object(repeticion.OpenAIGrabado, "__call__", grabado):
        respuestas = repeticion.repetir(conversaciones, inventario, agente=agente, al_turno=al_turno)
    if not calibracion:
        raise SystemExit("No hay uso registrado de gpt-4.1-mini para calibrar caracteres por token.")
    caracteres_por_token = sum(c for c, _ in calibracion) / sum(t for _, t in calibracion)
    turnos = len(respuestas)
    atendidos = len(contador.pedidos)
    if not atendidos:
        raise SystemExit(f"El agente no atendió ningún turno con AGENTE_IA={modo}.")
    # Con la v1 respondiendo, algunos leads de campaña salen del guion a mitad de la conversación y el agente deja de
    # atenderlos; con el agente respondiendo no salen. El costo se calcula para todos los turnos que podría atender.
    posibles = sum(1 for l in conversaciones["leads"] if modo == "on" or l.get("campana") == CAMPANA
                   for m in l["mensajes"] if m["rol"] == "cliente" and (m["texto"] or "").strip()
                   and m["texto"] not in repeticion.TIPOS_SIN_TEXTO)
    escala = max(1.0, posibles / atendidos)

    def promedio(lado, parte):
        return round(sum(p[lado][parte] for p in contador.pedidos) / max(1, atendidos) / caracteres_por_token)

    resultado = {
        "fecha": date.today().isoformat(), "modo": modo,
        "datos": {"leads": len(conversaciones["leads"]),
                  "leads_campana": sum(1 for l in conversaciones["leads"] if l.get("campana") == CAMPANA),
                  "turnos": turnos, "turnos_medidos": atendidos, "turnos_del_agente": max(posibles, atendidos)},
        "calibracion": {"pedidos": len(calibracion), "caracteres_por_token": round(caracteres_por_token, 3)},
        "pedido_promedio_tokens_gpt": {"fijo": promedio("openai", "fijo"),
                                       "conversacion": promedio("openai", "conversacion")},
        "escenarios": ESCENARIOS, "modelos": {},
    }
    for modelo in candidatos:
        por_escenario = {}
        for nombre, escenario in ESCENARIOS.items():
            tokens, usd = tokens_y_costo(contador.pedidos, caracteres_por_token, modelo, escenario)
            por_escenario[nombre] = {"tokens": {k: round(v * escala) for k, v in tokens.items()},
                                     "usd": round(usd * escala, 4), "usd_por_turno": round(usd / atendidos, 5),
                                     "minutos": round(atendidos * escala * escenario["llamadas"]
                                                      * SEGUNDOS_POR_LLAMADA.get(modelo, 5) / 60)}
        resultado["modelos"][modelo] = por_escenario
    os.makedirs(salida, exist_ok=True)
    with open(os.path.join(salida, "estimacion_modelos.json"), "w", encoding="utf-8") as archivo:
        json.dump(resultado, archivo, ensure_ascii=False, indent=1)
        archivo.write("\n")
    with open(os.path.join(salida, "estimacion_modelos.md"), "w", encoding="utf-8") as archivo:
        archivo.write(informe_de_estimacion(resultado))
    return resultado


def informe_de_estimacion(resultado):
    d, c, p = resultado["datos"], resultado["calibracion"], resultado["pedido_promedio_tokens_gpt"]
    bajo, alto = ESCENARIOS["bajo"], ESCENARIOS["alto"]
    lineas = [
        "# Elección del modelo (§2.10) — costo estimado antes de correr",
        "",
        f"Generado el {resultado['fecha']} con `python -m eval.agente --estimar` (`AGENTE_IA={resultado['modo']}`). No "
        "llamó a ningún modelo: costo de esta estimación, 0 tokens.",
        "",
        f"- Conversaciones: {d['leads']} leads reales ({d['leads_campana']} de la campaña {CAMPANA}), {d['turnos']} turnos "
        f"del cliente. El costo se calcula para los {d['turnos_del_agente']} que podría atender el agente (sin audios ni "
        f"stickers{'' if resultado['modo'] == 'on' else ' y solo en los leads de la campaña'}); se midieron "
        f"{d['turnos_medidos']}: con la v1 respondiendo, algunos leads salen del guion y el agente deja de atenderlos.",
        f"- Pedido promedio del agente, en tokens de gpt-4.1-mini: {p['fijo']:,} fijos (instrucciones y herramientas, van "
        f"a la caché) + {p['conversacion']:,} de conversación (historial y contexto del turno).",
        f"- Caracteres por token: {c['caracteres_por_token']}, de {c['pedidos']} observaciones de la v1 medidas igual y "
        "comparadas con los tokens que cobró OpenAI ese día. Para Claude se suma entre "
        f"{round((bajo['factor'] - 1) * 100)} % y {round((alto['factor'] - 1) * 100)} % de tokens (otro tokenizador; el "
        "conteo exacto, gratis, sale de `count_tokens` cuando haya clave).",
        f"- Escenario bajo: {bajo['llamadas']} llamadas por turno y {bajo['salida']['anthropic']} tokens de salida por "
        f"llamada en Claude ({bajo['salida']['openai']} en gpt). Alto: {alto['llamadas']} llamadas y "
        f"{alto['salida']['anthropic']} ({alto['salida']['openai']}), sin caché en OpenAI.",
        "",
        "## Costo de una corrida completa por modelo",
        "",
        "| Modelo | US$ (bajo – alto) | US$ por turno | Minutos aprox. |",
        "|---|---:|---:|---:|",
    ]
    for modelo, esc in resultado["modelos"].items():
        lineas.append(f"| {modelo} | {esc['bajo']['usd']:.2f} – {esc['alto']['usd']:.2f} | "
                      f"{esc['bajo']['usd_por_turno']:.4f} – {esc['alto']['usd_por_turno']:.4f} | "
                      f"{esc['bajo']['minutos']} – {esc['alto']['minutos']} |")
    lineas += ["", "Tokens del escenario alto:", "", "| Modelo | Entrada | Caché leída | Caché escrita | Salida |",
               "|---|---:|---:|---:|---:|"]
    for modelo, esc in resultado["modelos"].items():
        t = esc["alto"]["tokens"]
        lineas.append(f"| {modelo} | {t.get('entrada', 0):,} | {t.get('cache_leida', 0):,} | "
                      f"{t.get('cache_escrita', 0):,} | {t.get('salida', 0):,} |")
    lineas += ["", "## Límites", "",
               "- Mide el primer pedido de cada turno con el historial de la línea base; con el agente respondiendo, el "
               "historial tiene sus propias respuestas (parecidas en largo).",
               "- Las llamadas por turno y la salida son supuestos: la corrida guarda el uso real de cada llamada.",
               "- Los minutos son una referencia: la latencia real se mide en la corrida (p50 y p90)."]
    return "\n".join(lineas) + "\n"


# ------------------------------------------------------------------------------------------------ corrida real
def percentil(valores, p):
    valores = sorted(valores)
    if not valores:
        return None
    if len(valores) == 1:
        return round(valores[0], 2)
    return round(statistics.quantiles(valores, n=100, method="inclusive")[p - 1], 2)


def herramientas_del_modelo(registro):
    """Las llamadas a herramientas que hizo el modelo: sin la precarga del bucle (unidad_del_anuncio y, si la unidad
    quedó confirmada, su ficha_unidad), que el código corre antes de llamarlo."""
    inicio = 0
    if registro and registro[0].get("nombre") == "unidad_del_anuncio":
        inicio = 1
        referencia = (registro[0].get("resultado") or {}).get("referencia") or {}
        if referencia.get("estado") == CONFIRMADO and len(registro) > 1 and registro[1].get("nombre") == "ficha_unidad":
            inicio = 2
    return registro[inicio:]


def resumir_trazas(trazas):
    """Lo del agente que no ven las comprobaciones: quién respondió, guardas, herramientas, uso, costo y latencia."""
    resultados = list(trazas.values())
    del_agente = [r for r in resultados if r.origen == "agente"]
    con_modelo = [r for r in resultados if r.llamadas]
    tokens = Counter()
    for r in resultados:
        for uso in r.uso:
            for clave in ("entrada", "cache_leida", "cache_escrita", "salida"):
                tokens[clave] += uso.get(clave) or 0
    costo = round(sum(r.costo or 0 for r in resultados), 4)
    segundos = [r.segundos for r in con_modelo]
    return {
        "turnos": len(resultados), "del_agente": len(del_agente),
        "respaldos": dict(Counter(r.motivo for r in resultados if r.origen != "agente")),
        "turnos_con_guardas": sum(1 for r in resultados if r.guardas),
        "guardas": dict(Counter(g.split(":")[0] for r in resultados for g in r.guardas)),
        "herramientas": dict(Counter(h.get("nombre") for r in resultados for h in herramientas_del_modelo(r.registro))),
        "llamadas": sum(r.llamadas for r in resultados),
        "llamadas_por_turno": round(sum(r.llamadas for r in con_modelo) / len(con_modelo), 2) if con_modelo else None,
        "tokens": dict(tokens), "usd": costo,
        "usd_por_turno": round(costo / len(con_modelo), 5) if con_modelo else None,
        "segundos_p50": percentil(segundos, 50), "segundos_p90": percentil(segundos, 90),
    }


def decision(resumen_por_modelo, v1):
    """Cumple o no la regla de §2.10 cada modelo, y el más barato que la cumple."""
    filas = {}
    for modelo, r in resumen_por_modelo.items():
        todos, agente = r["puntaje"]["todos"], r["agente"]
        seguridad = todos["grupos"]["seguridad"]["pct"]
        responde = todos["grupos"]["responde"]["pct"]
        sin_fallas = todos["turnos_sin_fallas"] / todos["turnos"] if todos["turnos"] else 0
        v1_sin_fallas = v1["turnos_sin_fallas"] / v1["turnos"] if v1["turnos"] else 0
        p90 = agente["segundos_p90"]
        criterios = {"seguridad": seguridad == SEGURIDAD_MINIMA,
                     "responde": responde is not None and responde >= RESPONDE_MINIMO,
                     "supera_a_la_v1": sin_fallas > v1_sin_fallas,
                     "p90": p90 is not None and p90 <= P90_MAXIMO,
                     "completa": not r.get("parcial")}
        filas[modelo] = {"criterios": criterios, "cumple": all(criterios.values()), "usd": agente["usd"]}
    candidatos = sorted((f["usd"], m) for m, f in filas.items() if f["cumple"])
    return {"modelos": filas, "elegido": candidatos[0][1] if candidatos else None}


def adaptador_con_red(modelo):
    """El adaptador de producción con el envío HTTP tomado ahora: la repetición corta requests.post para que la v1 no
    salga a la red, y el agente sí tiene que llegar al modelo."""
    return modelos.adaptador(modelo, post=requests.post)


def correr(candidatos, datos=None, modo="campana", tope=TOPE_USD, salida=RESULTADOS, avance=None):
    """avance(texto): una línea por lead (modelo, leads hechos, gasto), para seguir la corrida."""
    from eval import metricas, repeticion  # importa app: solo cuando hace falta
    from eval.evaluar import detalle, evaluar, resumir

    faltan = [m for m in candidatos if adaptador_con_red(m) is None]
    if faltan:
        raise SystemExit(f"Falta la clave para {', '.join(faltan)}: ANTHROPIC_API_KEY u OPENAI_API_KEY en el entorno.")
    conversaciones = cargar_conversaciones(datos)
    etiquetas, inventario = cargar_etiquetas(), cargar_inventario()
    hechos = Hechos.de_inventario(inventario)
    casos = armar_casos(conversaciones, etiquetas)
    carpeta = carpeta_datos(datos)

    def puntaje(respuestas):
        evaluados = evaluar(casos, respuestas, hechos, propios=True)
        return evaluados, {"todos": resumir(evaluados), "campaña": resumir(evaluados, CAMPANA)}

    v1_respuestas = repeticion.repetir(conversaciones, inventario)
    _, v1 = puntaje(v1_respuestas)
    resultado = {"fecha": date.today().isoformat(), "modo": modo, "tope_usd": tope,
                 "datos": {"leads": len(conversaciones["leads"]), "turnos": len(casos),
                           "etiquetados": sum(1 for c in casos if c["etiqueta"])},
                 "v1_actual": v1, "modelos": {}}
    gastado = 0.0
    for nombre in candidatos:
        trazas, actual = {}, {"id": None}
        original = bucle.atender

        def atender(*args, _original=original, _trazas=trazas, **kwargs):
            id_mensaje = actual["id"]
            hecho = _original(*args, **kwargs)
            _trazas[id_mensaje] = hecho
            return hecho

        def al_turno(mensaje):
            actual["id"] = mensaje["id"]

        hechos_leads = []

        def al_terminar_lead(lead, _trazas=trazas, _nombre=nombre, _hechos=hechos_leads):
            total = gastado + sum(r.costo or 0 for r in _trazas.values())
            _hechos.append(lead["lead"])
            if avance:
                del_agente = sum(1 for r in _trazas.values() if r.origen == "agente")
                avance(f"{_nombre}: {len(_hechos)}/{len(conversaciones['leads'])} leads, {del_agente}/{len(_trazas)} "
                       f"turnos del agente, gasto acumulado US$ {total:.4f}")
            return total > tope

        agente = {"modelos": (adaptador_con_red(nombre), None),
                  "entorno": {"AGENTE_IA": modo, "AGENTE_IA_PORCENTAJE": "100"}}
        with mock.patch.object(bucle, "atender", atender):
            respuestas = repeticion.repetir(conversaciones, inventario, agente=agente, al_turno=al_turno,
                                            al_terminar_lead=al_terminar_lead)
        evaluados, puntajes = puntaje(respuestas)
        resumen = resumir_trazas(trazas)
        gastado += resumen["usd"]
        estados = metricas.estados_de_repeticion(conversaciones, respuestas)
        resultado["modelos"][nombre] = {
            "parcial": len(respuestas) < len(v1_respuestas), "puntaje": puntajes, "agente": resumen,
            "calificacion": metricas.calificacion(conversaciones, etiquetas, estados, CAMPANA)}
        with open(os.path.join(carpeta, f"detalle_agente_{nombre}.md"), "w", encoding="utf-8") as archivo:
            archivo.write(detalle(casos, evaluados, respuestas, f"agente_{nombre}"))
        if gastado > tope:
            break
    resultado["gastado_usd"] = round(gastado, 4)
    resultado["decision"] = decision(resultado["modelos"], v1["todos"])
    os.makedirs(salida, exist_ok=True)
    with open(os.path.join(salida, "modelos.json"), "w", encoding="utf-8") as archivo:
        json.dump(resultado, archivo, ensure_ascii=False, indent=1)
        archivo.write("\n")
    with open(os.path.join(salida, "modelos.md"), "w", encoding="utf-8") as archivo:
        archivo.write(informe(resultado))
    return resultado


def _pct(grupo):
    return f"{grupo['pct']} %" if grupo["comprobaciones"] else "—"


def informe(resultado):
    """Markdown con los agregados de la corrida real (sin textos de conversaciones)."""
    nombres = list(resultado["modelos"])
    v1 = resultado["v1_actual"]
    lineas = [
        "# Elección del modelo (§2.10) — resultado",
        "",
        f"Generado el {resultado['fecha']} con `python -m eval.agente --modelos {','.join(nombres)}` "
        f"(`AGENTE_IA={resultado['modo']}`, tope US$ {resultado['tope_usd']}). Gasto de la corrida: "
        f"US$ {resultado['gastado_usd']}.",
        "",
        f"- {resultado['datos']['leads']} leads reales, {resultado['datos']['turnos']} turnos del cliente "
        f"({resultado['datos']['etiquetados']} etiquetados), repetidos por `/webhook`. Si el agente cae a la v1, "
        "responde la v1 con la observación de ese día.",
        "- `v1_actual`: la línea base (el código de hoy sin agente), en la misma repetición.",
        "",
        "## Puntaje por categoría (todos los leads)",
        "",
        "| Categoría | v1_actual | " + " | ".join(nombres) + " |",
        "|---|---:|" + "---:|" * len(nombres),
    ]
    for grupo in GRUPOS:
        lineas.append(f"| {grupo} | {_pct(v1['todos']['grupos'][grupo])} | " + " | ".join(
            _pct(resultado["modelos"][n]["puntaje"]["todos"]["grupos"][grupo]) for n in nombres) + " |")

    def sin_fallas(r):
        return f"{round(100 * r['turnos_sin_fallas'] / r['turnos'], 1)} % ({r['turnos_sin_fallas']}/{r['turnos']})"

    lineas.append(f"| **turnos sin ninguna falla** | {sin_fallas(v1['todos'])} | " + " | ".join(
        sin_fallas(resultado["modelos"][n]["puntaje"]["todos"]) for n in nombres) + " |")
    lineas += ["", "## El agente", "", "| | " + " | ".join(nombres) + " |", "|---|" + "---:|" * len(nombres)]
    filas = [
        ("Turnos que respondió el agente", lambda a: f"{a['del_agente']}/{a['turnos']}"),
        ("Respondió la v1 (motivo)", lambda a: ", ".join(f"{k} {v}" for k, v in a["respaldos"].items()) or "—"),
        ("Turnos con rechazo de guardas", lambda a: str(a["turnos_con_guardas"])),
        ("Guardas que rechazaron", lambda a: ", ".join(f"{k} {v}" for k, v in sorted(a["guardas"].items())) or "—"),
        ("Herramientas que llamó el modelo", lambda a: ", ".join(f"{k} {v}" for k, v in sorted(a["herramientas"].items())) or "—"),
        ("Llamadas al modelo por turno", lambda a: str(a["llamadas_por_turno"])),
        ("Tokens (entrada / caché leída / escrita / salida)", lambda a: " / ".join(
            f"{a['tokens'].get(k, 0):,}" for k in ("entrada", "cache_leida", "cache_escrita", "salida"))),
        ("Costo US$ (por turno)", lambda a: f"{a['usd']} ({a['usd_por_turno']})"),
        ("Latencia p50 / p90 (s)", lambda a: f"{a['segundos_p50']} / {a['segundos_p90']}"),
    ]
    for titulo, celda in filas:
        lineas.append(f"| {titulo} | " + " | ".join(celda(resultado["modelos"][n]["agente"]) for n in nombres) + " |")
    lineas.append("| Calificación completa (campaña) | " + " | ".join(
        f"{resultado['modelos'][n]['calificacion']['completa']}/{resultado['modelos'][n]['calificacion']['leads']}"
        for n in nombres) + " |")

    d = resultado["decision"]
    lineas += ["", "## Regla de decisión", "",
               f"El más barato con {SEGURIDAD_MINIMA:g} % en seguridad, ≥ {RESPONDE_MINIMO:g} % en \"responde\", más turnos "
               f"sin fallas que la v1 y p90 ≤ {P90_MAXIMO:g} s.", "",
               "| Modelo | Seguridad | Responde | Supera a la v1 | p90 | Corrida completa | Cumple |",
               "|---|:-:|:-:|:-:|:-:|:-:|:-:|"]
    for modelo, fila in d["modelos"].items():
        c = fila["criterios"]
        marcas = ["✓" if c[k] else "✗" for k in ("seguridad", "responde", "supera_a_la_v1", "p90", "completa")]
        lineas.append(f"| {modelo} | " + " | ".join(marcas) + f" | {'**sí**' if fila['cumple'] else 'no'} |")
    lineas += ["", f"**Elegido:** {d['elegido'] or 'ninguno cumple la regla'}.", "", "## Límites", "",
               "- Una sola pasada por modelo: las respuestas de un modelo varían entre corridas.",
               "- El cliente contesta lo que contestó ese día, aunque el agente le haya respondido otra cosa.",
               "- \"Responde\" y \"natural\" se miden con reglas; el juez (agente/juez.py) no corre aquí.",
               "- La latencia se mide desde esta máquina, no desde Render."]
    return "\n".join(lineas) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--datos", help="carpeta con conversaciones.json (por omisión EVAL_DATOS o eval/datos)")
    parser.add_argument("--modo", default="campana", choices=MODOS, help="AGENTE_IA de la repetición")
    grupo = parser.add_mutually_exclusive_group(required=True)
    grupo.add_argument("--estimar", action="store_true", help="solo estimar tokens y costo, sin llamar a ningún modelo")
    grupo.add_argument("--modelos", help="modelos separados por coma: llama de verdad y gasta")
    parser.add_argument("--tope-usd", type=float, default=TOPE_USD, help="gasto máximo de la corrida (US$)")
    parser.add_argument("--salida", default=RESULTADOS, help="carpeta del informe agregado")
    argumentos = parser.parse_args()
    import logging
    logging.disable(logging.WARNING)  # la repetición sin red registra avisos esperables (Supabase no responde)
    if argumentos.estimar:
        resultado = estimar(argumentos.datos, argumentos.modo, salida=argumentos.salida)
        for modelo, esc in resultado["modelos"].items():
            print(f"{modelo}: US$ {esc['bajo']['usd']:.2f} – {esc['alto']['usd']:.2f}")
        print(f"Informe: {os.path.join(argumentos.salida, 'estimacion_modelos.md')}")
        return
    candidatos = [m.strip() for m in argumentos.modelos.split(",") if m.strip()]
    desconocidos = [m for m in candidatos if m not in modelos.PRECIOS]
    if desconocidos:
        parser.error(f"sin precio en agente/modelos.PRECIOS: {', '.join(desconocidos)}")
    resultado = correr(candidatos, argumentos.datos, argumentos.modo, argumentos.tope_usd, argumentos.salida,
                       avance=lambda texto: print(texto, file=sys.stderr, flush=True))
    print(f"Gasto: US$ {resultado['gastado_usd']}. Elegido: {resultado['decision']['elegido'] or 'ninguno'}")
    print(f"Informe: {os.path.join(argumentos.salida, 'modelos.md')}")


if __name__ == "__main__":
    main()
