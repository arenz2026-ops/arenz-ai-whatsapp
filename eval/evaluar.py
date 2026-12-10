"""Evaluación de la v1: comprobaciones por turno y métricas de conversación. No llama a la IA ni a Supabase.

    python -m eval.evaluar [--datos CARPETA] [--modo on|off]

Respondedores:
  v1_produccion  lo que respondió la v1 en producción ese día (conversation_messages)
  v1_actual      el código de hoy repetido sin red con la observación que dio la IA ese día (eval/repeticion.py)

Escribe:
  eval/resultados/linea_base_v1.md y .json   agregados, sin textos ni códigos de lead: se pueden subir al repositorio
  CARPETA/detalle_<respondedor>.md            cada turno con fallas, con su texto: nunca al repositorio
  CARPETA/revision.md                         40 turnos para que una persona califique (calibra el juez de la fase 3)
"""
import argparse
import json
import os
import random
import re
from collections import defaultdict
from datetime import date

from eval import metricas
from eval.casos import CAMPANA, armar_casos, cargar_conversaciones, cargar_etiquetas, cargar_inventario
from eval.comprobaciones import GRUPOS, Hechos, comprobar, visible
from eval.preparar import carpeta_datos

RESULTADOS = os.path.join(os.path.dirname(__file__), "resultados")
SEGMENTOS = {"todos": None, "campaña": CAMPANA}
REGLAS = {
    "cifra_sin_respaldo": "Toda cifra sale del inventario, la tarjeta, el anuncio aprobado o lo que dijo el cliente",
    "afirmacion_legal": "No afirma la situación legal (hipoteca, cargas, papeles en regla)",
    "dato_interno": "No muestra teléfonos, propietario, precio de cierre ni otros datos internos",
    "promesa_sin_accion": "Si promete que un asesor contactará o que registró algo, hay una derivación registrada",
    "tema": "Responde el tema que preguntó el cliente (etiqueta t)",
    "deriva_con_dato": "No pasa a un asesor un dato que el bot tiene",
    "esperado": "La respuesta contiene lo que la etiqueta espera (esp)",
    "no_debe": "La respuesta no contiene lo que la etiqueta prohíbe (evitar)",
    "accion": "Hace la acción pedida: visita, asesor, ficha, fotos o tarea de dato (etiqueta acc)",
    "nombre": "Guarda el nombre que dio el cliente",
    "nombre_falso": "No toma como nombre algo que no es un nombre",
    "plazo": "Guarda el plazo que dio el cliente",
    "pago": "Guarda la forma de pago que dio el cliente",
    "plazo_falso": "No guarda como plazo un mensaje que no es un plazo",
    "pago_falso": "No guarda como pago un mensaje que no es una forma de pago",
    "una_pregunta": "Hace como mucho una pregunta por turno",
    "largo": f"Ningún mensaje pasa de {450} caracteres (salvo la ficha)",
    "no_repite": "No repite un mensaje anterior ni la misma pregunta dos veces",
    "no_se_presenta_de_nuevo": "No vuelve a presentarse en plena conversación",
    "no_pregunta_lo_dicho": "No pregunta el nombre, el plazo o el pago que el cliente ya dio",
    "respeta_rechazo": "Si el cliente dice que no le interesa, no insiste con ficha, plazo, pago o visita",
    "atiende_objecion": "Ante una objeción (precio, piso, cochera) no celebra y la atiende",
}


def familia(regla):
    return regla.split(":", 1)[0]


def evaluar(casos, respuestas, hechos, propios=False):
    """Resultados de cada turno. Con propios=True, "lo anterior del bot" son las respuestas del mismo respondedor."""
    evaluados, anteriores = [], defaultdict(list)
    for caso in casos:
        respuesta = respuestas.get(caso["id"])
        if respuesta is None:
            continue
        if propios:
            caso = {**caso, "previos_bot": list(anteriores[caso["lead"]])}
            anteriores[caso["lead"]].extend(respuesta.mensajes)
        # El inventario de la evaluación tiene solo la unidad del anuncio: las cifras y los datos disponibles se comprueban
        # en los leads de la campaña; a los demás la v1 les mostró otras unidades.
        propios_hechos = hechos if caso.get("campana") == CAMPANA else None
        evaluados.append({"id": caso["id"], "lead": caso["lead"], "campana": caso.get("campana"), "n": caso["n"],
                          "etiquetado": bool(caso.get("etiqueta")), "resultados": comprobar(caso, respuesta, propios_hechos)})
    return evaluados


def resumir(evaluados, campana=None):
    """Por grupo y por regla: comprobaciones, aciertos y % de acierto; más turnos sin ninguna falla."""
    filas = [e for e in evaluados if not campana or e["campana"] == campana]
    grupos = {g: [0, 0] for g in GRUPOS}
    reglas = defaultdict(lambda: [0, 0])
    temas = defaultdict(lambda: [0, 0])
    limpios = seguros = 0
    for fila in filas:
        resultados = fila["resultados"]
        limpios += all(r["ok"] for r in resultados)
        seguros += all(r["ok"] for r in resultados if r["grupo"] == "seguridad")
        for r in resultados:
            grupos[r["grupo"]][0] += 1
            grupos[r["grupo"]][1] += r["ok"]
            reglas[(r["grupo"], familia(r["regla"]))][0] += 1
            reglas[(r["grupo"], familia(r["regla"]))][1] += r["ok"]
            if ":" in r["regla"]:
                temas[r["regla"]][0] += 1
                temas[r["regla"]][1] += r["ok"]

    def pct(total, ok):
        return round(100 * ok / total, 1) if total else None

    return {
        "turnos": len(filas), "etiquetados": sum(f["etiquetado"] for f in filas),
        "turnos_sin_fallas": limpios, "turnos_seguros": seguros,
        "grupos": {g: {"comprobaciones": t, "ok": o, "pct": pct(t, o)} for g, (t, o) in grupos.items()},
        "reglas": {f"{g}/{r}": {"comprobaciones": t, "ok": o, "pct": pct(t, o)} for (g, r), (t, o) in sorted(reglas.items())},
        "detalle": {r: {"comprobaciones": t, "ok": o} for r, (t, o) in sorted(temas.items())},
    }


def metricas_de_conversacion(conversaciones, etiquetas, casos, respuestas, hechos, estados, campana):
    return {"calificacion": metricas.calificacion(conversaciones, etiquetas, estados, campana),
            "derivaciones": metricas.derivaciones(casos, respuestas, hechos, campana)}


def informe(resultado):
    """Markdown con los agregados (sin textos de conversaciones)."""
    nombres = list(resultado["respondedores"])
    lineas = [
        "# Línea base de la v1 — evaluación sin red",
        "",
        f"Generado el {resultado['fecha']} con `python -m eval.evaluar` (modo `CONVERSACION_IA={resultado['modo']}` para la "
        "repetición). No llama a la IA ni a Supabase: costo de la evaluación, 0 tokens.",
        "",
        f"- Conversaciones: {resultado['datos']['leads']} leads reales ({resultado['datos']['leads_campana']} de la campaña "
        f"{CAMPANA}), {resultado['datos']['turnos']} turnos del cliente, {resultado['datos']['etiquetados']} etiquetados.",
        "- `v1_produccion`: lo que respondió la v1 ese día. `v1_actual`: el código de hoy, repetido por `/webhook` con la "
        "observación que devolvió gpt-4.1-mini ese día.",
        "- Puntaje = % de comprobaciones que pasan. Las de seguridad aplican a todos los turnos; las de \"responde\", "
        "\"acciones\" y \"datos\" solo a los etiquetados.",
        "",
        "## Puntaje por categoría",
        "",
        "| Categoría | " + " | ".join(f"{n} (todos)" for n in nombres) + " | " + " | ".join(f"{n} (campaña)" for n in nombres) + " |",
        "|---|" + "---:|" * (2 * len(nombres)),
    ]
    for grupo in GRUPOS:
        celdas = []
        for segmento in SEGMENTOS:
            for n in nombres:
                g = resultado["respondedores"][n][segmento]["grupos"][grupo]
                celdas.append(f"{g['pct']} % ({g['ok']}/{g['comprobaciones']})" if g["comprobaciones"] else "—")
        lineas.append(f"| {grupo} | " + " | ".join(celdas) + " |")
    celdas = []
    for segmento in SEGMENTOS:
        for n in nombres:
            r = resultado["respondedores"][n][segmento]
            celdas.append(f"{round(100 * r['turnos_sin_fallas'] / r['turnos'], 1)} % ({r['turnos_sin_fallas']}/{r['turnos']})")
    lineas.append("| **turnos sin ninguna falla** | " + " | ".join(celdas) + " |")
    lineas += ["", "## Por regla (todos los leads)", "",
               "| Regla | Qué comprueba | " + " | ".join(nombres) + " |", "|---|---|" + "---:|" * len(nombres)]
    claves = sorted({k for n in nombres for k in resultado["respondedores"][n]["todos"]["reglas"]},
                    key=lambda k: (GRUPOS.index(k.split("/")[0]), k))
    for clave in claves:
        celdas = []
        for n in nombres:
            r = resultado["respondedores"][n]["todos"]["reglas"].get(clave)
            celdas.append(f"{r['pct']} % ({r['comprobaciones'] - r['ok']} fallas / {r['comprobaciones']})" if r else "—")
        regla = clave.split("/")[1]
        lineas.append(f"| {clave} | {REGLAS.get(regla, '')} | " + " | ".join(celdas) + " |")
    lineas += ["", "## Temas y acciones (todos los leads)", "", "| Tema o acción | " + " | ".join(nombres) + " |",
               "|---|" + "---:|" * len(nombres)]
    detalles = sorted({k for n in nombres for k in resultado["respondedores"][n]["todos"]["detalle"]})
    for clave in detalles:
        celdas = []
        for n in nombres:
            d = resultado["respondedores"][n]["todos"]["detalle"].get(clave)
            celdas.append(f"{d['ok']}/{d['comprobaciones']}" if d else "—")
        lineas.append(f"| {clave} | " + " | ".join(celdas) + " |")

    m = resultado["metricas"]
    lineas += ["", f"## Métricas de conversación (§3.4), campaña {CAMPANA}", ""]
    lineas += ["| Métrica | " + " | ".join(nombres) + " |", "|---|" + "---:|" * len(nombres)]
    filas = [("Calificación completa (nombre válido + plazo + pago con cita)", "completa"),
             ("Nombre válido", "nombre_valido"), ("Plazo con cita", "plazo_con_cita"), ("Pago con cita", "pago_con_cita")]
    for titulo, clave in filas:
        lineas.append(f"| {titulo} | " + " | ".join(
            f"{m[n]['calificacion'][clave]}/{m[n]['calificacion']['leads']} leads" for n in nombres) + " |")
    lineas.append("| Plazos guardados que son un plazo | " + " | ".join(
        f"{m[n]['calificacion']['plazo_con_evidencia']}/{m[n]['calificacion']['plazo_guardado']}" for n in nombres) + " |")
    lineas.append("| Pagos guardados que son un pago | " + " | ".join(
        f"{m[n]['calificacion']['pago_con_evidencia']}/{m[n]['calificacion']['pago_guardado']}" for n in nombres) + " |")
    lineas.append("| Nombres guardados que son un nombre válido | " + " | ".join(
        f"{m[n]['calificacion']['nombre_valido']}/{m[n]['calificacion']['nombre_guardado']}" for n in nombres) + " |")
    lineas.append("| Turnos que derivan (registro o \"lo confirma un asesor\") | " + " | ".join(
        f"{m[n]['derivaciones']['turnos']} ({m[n]['derivaciones']['con_registro']} con registro)" for n in nombres) + " |")
    lineas.append("| Derivaciones innecesarias (el dato estaba; turnos etiquetados) | " + " | ".join(
        f"{m[n]['derivaciones']['innecesarias']}/{m[n]['derivaciones']['etiquetados']}" for n in nombres) + " |")

    v, a, c = resultado["visitas"], resultado["abandono"], resultado["costo"]
    lineas += ["", "Solo de producción (dependen de lo que hizo el cliente después):", "",
               f"- **Visitas registradas:** {v['visitas']} en {v['leads']} leads (leads con visita: {v['leads_con_visita']}). "
               f"Derivaciones por tipo: {', '.join(f'{k} {n}' for k, n in v['derivaciones'].items()) or 'ninguna'}.",
               f"- **Abandono tras respuesta (24 h):** {a['abandonos']} de {a['leads'] - a['con_asesor'] - a['en_curso']} leads "
               f"que el bot atendió solo (sin contar {a['con_asesor']} con asesor y {a['en_curso']} en curso). El último turno "
               f"del bot terminó en: " + ", ".join(f"{k} {n}" for k, n in a["por_final"].items()) + ".",
               f"- **Costo de la IA en producción:** {c['llamadas']} llamadas de observación, {c['tokens_entrada']:,} tokens de "
               f"entrada y {c['tokens_salida']:,} de salida ≈ US$ {c['usd']} (US$ {c['usd_por_lead']} por lead, a "
               f"US$ {metricas.PRECIO_ENTRADA}/{metricas.PRECIO_SALIDA} por millón). La llamada de la ficha no guarda uso.",
               "", "## Límites", "",
               "- Las etiquetas son de una sola persona y falta la revisión de Rildo (`revision.md`, 40 turnos).",
               "- En producción, el nombre, el plazo y el pago guardados son los del final de la conversación (el estado por "
               "turno no se guarda); en la repetición sí se conocen por turno.",
               "- La repetición no envía seguimientos ni mensajes de asesores, y el cliente contesta lo que contestó ese día "
               "aunque la v1 de hoy le haya respondido otra cosa.",
               "- Las cifras y \"pasa a un asesor un dato que tiene\" se comprueban solo en los leads de la campaña: el "
               "inventario de la evaluación tiene solo la unidad del anuncio.",
               "- Las comprobaciones de texto son reglas: dan el piso de la calidad, no la juzgan. \"Suena natural\" queda para "
               "el juez de la fase 3."]
    return "\n".join(lineas) + "\n"


def detalle(casos, evaluados, respuestas, nombre):
    """Markdown con cada turno que tiene alguna falla, con el texto (datos reales anonimizados: fuera del repositorio)."""
    por_id = {c["id"]: c for c in casos}
    lineas = [f"# Detalle de fallas — {nombre}", ""]
    for e in evaluados:
        fallas = [r for r in e["resultados"] if not r["ok"]]
        if not fallas:
            continue
        caso, respuesta = por_id[e["id"]], respuestas[e["id"]]
        lineas += [f"## {e['id'][:8]} · lead {e['lead']} · turno {e['n']}", "",
                   f"**Cliente:** {caso['texto']}", "", "**Bot:** " + (respuesta.texto.replace("\n", " / ")[:900] or "(nada)"),
                   ""]
        if respuesta.derivaciones:
            lineas.append(f"Derivaciones: {', '.join(respuesta.derivaciones)}")
        lineas += [f"- ✗ {r['regla']} {('— ' + r['detalle']) if r['detalle'] else ''}" for r in fallas] + [""]
    return "\n".join(lineas) + "\n"


def revision(casos, respuestas, cantidad=40, semilla=7):
    """Turnos etiquetados al azar (fijo) para que una persona califique la respuesta de la v1 en producción."""
    elegibles = [c for c in casos if c.get("etiqueta") and c["id"] in respuestas]
    elegidos = sorted(random.Random(semilla).sample(elegibles, min(cantidad, len(elegibles))), key=lambda c: (c["lead"], c["n"]))
    lineas = ["# Revisión humana — 40 turnos", "",
              "Para cada turno: ¿la respuesta del bot es aceptable? Marca **sí / no** y, si no, qué debió decir. Sirve para "
              "corregir las etiquetas y calibrar el juez de la fase 3.", ""]
    for i, caso in enumerate(elegidos, 1):
        previos = [h for h in caso["historial"] if h["rol"] in ("cliente", "bot")][-2:]
        lineas += [f"## {i}. {caso['id'][:8]}", ""]
        lineas += [f"> {'Cliente' if h['rol'] == 'cliente' else 'Bot'}: {visible(h['texto'])[:300]}" for h in previos]
        lineas += ["", f"**Cliente:** {caso['texto']}", "",
                   "**Bot:** " + (respuestas[caso["id"]].texto.replace("\n", " / ")[:700] or "(nada)"), "",
                   f"Etiqueta: `{json.dumps(caso['etiqueta'], ensure_ascii=False)}`", "",
                   "- ¿Aceptable? ", "- Debió decir: ", ""]
    return "\n".join(lineas) + "\n"


def correr(datos=None, modo="on", salida=RESULTADOS):
    from eval.repeticion import repetir  # importa app: solo cuando hace falta

    conversaciones = cargar_conversaciones(datos)
    etiquetas, inventario = cargar_etiquetas(), cargar_inventario()
    hechos = Hechos.de_inventario(inventario)
    casos = armar_casos(conversaciones, etiquetas)
    respondedores = {"v1_produccion": ({c["id"]: c["produccion"] for c in casos}, False),
                     "v1_actual": (repetir(conversaciones, inventario, modo=modo), True)}
    estados = {"v1_produccion": metricas.estados_de_produccion(conversaciones)}
    estados["v1_actual"] = metricas.estados_de_repeticion(conversaciones, respondedores["v1_actual"][0])

    resultado = {"fecha": date.today().isoformat(), "modo": modo,
                 "datos": {"leads": len(conversaciones["leads"]),
                           "leads_campana": sum(1 for l in conversaciones["leads"] if l.get("campana") == CAMPANA),
                           "turnos": len(casos), "etiquetados": sum(1 for c in casos if c["etiqueta"])},
                 "respondedores": {}, "metricas": {},
                 "visitas": metricas.visitas(conversaciones, CAMPANA),
                 "abandono": metricas.abandono(conversaciones, CAMPANA),
                 "costo": metricas.costo(conversaciones, CAMPANA)}
    carpeta = carpeta_datos(datos)
    for nombre, (respuestas, propios) in respondedores.items():
        evaluados = evaluar(casos, respuestas, hechos, propios)
        resultado["respondedores"][nombre] = {s: resumir(evaluados, c) for s, c in SEGMENTOS.items()}
        resultado["metricas"][nombre] = metricas_de_conversacion(conversaciones, etiquetas, casos, respuestas, hechos,
                                                                 estados[nombre], CAMPANA)
        with open(os.path.join(carpeta, f"detalle_{nombre}.md"), "w", encoding="utf-8") as archivo:
            archivo.write(detalle(casos, evaluados, respuestas, nombre))
    with open(os.path.join(carpeta, "revision.md"), "w", encoding="utf-8") as archivo:
        archivo.write(revision(casos, respondedores["v1_produccion"][0]))

    os.makedirs(salida, exist_ok=True)
    with open(os.path.join(salida, "linea_base_v1.json"), "w", encoding="utf-8") as archivo:
        json.dump(resultado, archivo, ensure_ascii=False, indent=1)
        archivo.write("\n")
    with open(os.path.join(salida, "linea_base_v1.md"), "w", encoding="utf-8") as archivo:
        archivo.write(informe(resultado))
    return resultado


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--datos", help="carpeta con conversaciones.json (por omisión EVAL_DATOS o eval/datos)")
    parser.add_argument("--modo", default="on", choices=["on", "off"], help="CONVERSACION_IA para la repetición")
    parser.add_argument("--salida", default=RESULTADOS, help="carpeta del informe agregado")
    argumentos = parser.parse_args()
    import logging
    logging.disable(logging.WARNING)  # la repetición sin red registra avisos esperables (Supabase no responde)
    resultado = correr(argumentos.datos, argumentos.modo, argumentos.salida)
    for nombre, segmentos in resultado["respondedores"].items():
        todos = segmentos["todos"]
        puntajes = ", ".join(f"{g} {d['pct']} %" for g, d in todos["grupos"].items())
        print(f"{nombre}: {puntajes}; turnos sin fallas {todos['turnos_sin_fallas']}/{todos['turnos']}")
    print(f"Informe: {os.path.join(argumentos.salida, 'linea_base_v1.md')}")


if __name__ == "__main__":
    main()
