"""Arma las conversaciones anonimizadas para la evaluación a partir de la extracción de solo lectura (eval/extraer.sql).

    python -m eval.preparar --crudo CARPETA [--datos eval/datos]

CARPETA tiene leads.json, entrantes.json, salientes.json y busquedas.json: el resultado de cada consulta de
eval/extraer.sql, tal cual lo devuelve el editor SQL de Supabase (o el MCP). Opcional: nombres_extra.json,
{lead: ["nombre real", ...]} con nombres del cliente que el CRM no tiene (un diminutivo), o {lead: {"nombre": "reemplazo"}}
para otras personas (un familiar, un contacto); y femeninos.json, ["nombre", ...] con nombres de mujer poco comunes que no
terminan en "a". Esa carpeta tiene datos personales: no se sube a git ni se comparte.

Escribe DATOS/conversaciones.json, sin nombres reales, teléfonos, DNI ni correos.
"""
import argparse
import json
import os
import re
from datetime import datetime, timezone

from eval.anonimizar import Anonimizador

ROLES = {"in": "cliente", "paused": "cliente_con_asesor", "out": "bot", "unreadable": "bot", "followup": "seguimiento",
         "crm": "asesor"}
# Lo que se conserva del estado de la sesión y de la búsqueda (lo demás es interno de la v1).
ESTADO_SESION = ("customer_name", "name_asked", "name_reasked", "campaign", "followup_sent_at", "ad_text",
                 "pending_question")


def carpeta_datos(argumento=None):
    return argumento or os.environ.get("EVAL_DATOS") or os.path.join(os.path.dirname(__file__), "datos")


def leer_volcado(ruta):
    """El arreglo JSON de una consulta. Acepta el arreglo solo, la fila con json_agg o la respuesta envuelta del MCP."""
    texto = open(ruta, encoding="utf-8").read().strip()
    if texto.startswith('{"result"'):
        texto = json.loads(texto)["result"]
    abre = re.search(r"\n\n<untrusted-data-[0-9a-f-]+>\n", texto)
    if abre:
        texto = texto[abre.end():texto.rindex("\n</untrusted-data-")].strip()
    datos = json.loads(texto)
    if isinstance(datos, list) and len(datos) == 1 and isinstance(datos[0], dict) and len(datos[0]) == 1:
        unico = next(iter(datos[0].values()))
        if isinstance(unico, list):
            return unico
    return datos


def preparar(crudo):
    leads = leer_volcado(os.path.join(crudo, "leads.json"))
    entrantes = leer_volcado(os.path.join(crudo, "entrantes.json"))
    salientes = leer_volcado(os.path.join(crudo, "salientes.json"))
    busquedas = leer_volcado(os.path.join(crudo, "busquedas.json"))
    ruta_extra = os.path.join(crudo, "nombres_extra.json")
    extra = json.load(open(ruta_extra, encoding="utf-8")) if os.path.exists(ruta_extra) else {}
    ruta_femeninos = os.path.join(crudo, "femeninos.json")
    femeninos = json.load(open(ruta_femeninos, encoding="utf-8")) if os.path.exists(ruta_femeninos) else []

    nombres, fijos = {}, {}
    for lead in leads:
        estado = lead.get("estado") or {}
        propio = extra.get(lead["lead"], [])
        if isinstance(propio, dict):
            fijos[lead["lead"]], propio = propio, []
        nombres[lead["lead"]] = [n for n in (lead.get("nombre_crm"), estado.get("customer_name"), *propio) if n]
    anon = Anonimizador(nombres, fijos, femeninos)

    busqueda_por_lead = {}
    for busqueda in sorted(busquedas, key=lambda b: b.get("updated_at") or ""):
        busqueda_por_lead[busqueda["lead"]] = busqueda  # la última actualizada
    activas = {lead["lead"]: (lead.get("estado") or {}).get("active_search_id") for lead in leads}
    for busqueda in busquedas:
        if busqueda.get("search_id") and busqueda["search_id"] == activas.get(busqueda["lead"]):
            busqueda_por_lead[busqueda["lead"]] = busqueda

    mensajes = {}
    for m in entrantes + salientes:
        mensajes.setdefault(m["lead"], []).append({
            "id": m["id"], "ts": m["ts"], "rol": ROLES.get(m.get("clave"), "bot"),
            "texto": anon.texto(m["lead"], m.get("texto")),
            **({"extraccion": anon.valor(m["lead"], m["extraccion"])} if m.get("extraccion") else {}),
        })

    salida = []
    for lead in sorted(leads, key=lambda l: min((m["ts"] for m in mensajes.get(l["lead"], [])), default="")):
        codigo = lead["lead"]
        if codigo not in mensajes:
            continue
        estado = lead.get("estado") or {}
        busqueda = (busqueda_por_lead.get(codigo) or {}).get("state") or {}
        salida.append({
            "lead": codigo,
            "fin": lead.get("fin"),
            "seudonimo": anon.nombre(codigo),
            "campana": lead.get("campaign_code"),
            "fuente_nombre": lead.get("fuente_nombre"),
            "nombre_crm": anon.texto(codigo, lead.get("nombre_crm")),
            "opted_out": bool(lead.get("opted_out")),
            "bot_paused": bool(lead.get("bot_paused")),
            "anuncios": [{"source_id": r.get("source_id"), "headline": r.get("headline"), "ts": r.get("ts")}
                         for r in lead.get("referidos") or []],
            "derivaciones": [{"tipo": d.get("tipo"), "estado": d.get("estado"), "ts": d.get("ts"), "ref": d.get("ref")}
                             for d in lead.get("derivaciones") or []],
            "estado_final": anon.valor(codigo, {k: estado[k] for k in ESTADO_SESION if k in estado}),
            "criterios_finales": anon.valor(codigo, busqueda.get("criteria") or {}),
            "mensajes": sorted(mensajes[codigo], key=lambda m: m["ts"]),
        })
    return {"generado": datetime.now(timezone.utc).isoformat(timespec="seconds"), "leads": salida}


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--crudo", required=True, help="carpeta con la extracción (datos personales, fuera de git)")
    parser.add_argument("--datos", help="carpeta de salida (por omisión EVAL_DATOS o eval/datos)")
    args = parser.parse_args()
    datos = carpeta_datos(args.datos)
    os.makedirs(datos, exist_ok=True)
    conversaciones = preparar(args.crudo)
    ruta = os.path.join(datos, "conversaciones.json")
    with open(ruta, "w", encoding="utf-8") as archivo:
        json.dump(conversaciones, archivo, ensure_ascii=False, indent=1)
    total = sum(len(l["mensajes"]) for l in conversaciones["leads"])
    print(f"{len(conversaciones['leads'])} leads, {total} mensajes -> {ruta}")


if __name__ == "__main__":
    main()
