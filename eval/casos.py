"""Casos de evaluación: un caso por mensaje del cliente, con su historial, su etiqueta y lo que hizo la v1 en producción."""
import json
import os

from eval.comprobaciones import Respuesta, plano
from eval.preparar import carpeta_datos

AQUI = os.path.dirname(__file__)
RUTA_ETIQUETAS = os.path.join(AQUI, "etiquetas", "universo.json")
RUTA_INVENTARIO = os.path.join(AQUI, "inventario_universo.json")
CAMPANA = "MVP-UNI407"
DATOS_DEL_LEAD = ("nombre", "plazo", "pago")


def cargar_conversaciones(datos=None):
    ruta = os.path.join(carpeta_datos(datos), "conversaciones.json")
    if not os.path.exists(ruta):
        raise SystemExit(f"No está {ruta}. Ver eval/README.md: extraer (solo lectura) y correr python -m eval.preparar.")
    with open(ruta, encoding="utf-8") as archivo:
        return json.load(archivo)


def cargar_etiquetas(ruta=RUTA_ETIQUETAS):
    with open(ruta, encoding="utf-8") as archivo:
        return json.load(archivo)["etiquetas"]


def cargar_inventario(ruta=RUTA_INVENTARIO):
    with open(ruta, encoding="utf-8") as archivo:
        return json.load(archivo)


def armar_casos(conversaciones, etiquetas):
    """[{id, lead, campana, n, texto, ts, etiqueta, historial, previos_bot, dichos_cliente, ya_dijo, produccion}]."""
    casos = []
    for lead in conversaciones["leads"]:
        mensajes = lead["mensajes"]
        clientes = [i for i, m in enumerate(mensajes) if m["rol"] in ("cliente", "cliente_con_asesor")]
        ya_dijo = dict.fromkeys(DATOS_DEL_LEAD, False)
        extraccion_anterior = {}
        n = 0
        for posicion, indice in enumerate(clientes):
            mensaje = mensajes[indice]
            if mensaje["rol"] != "cliente":
                continue  # el bot estaba en pausa: respondió un asesor
            n += 1
            fin = clientes[posicion + 1] if posicion + 1 < len(clientes) else len(mensajes)
            siguiente_ts = mensajes[fin]["ts"] if fin < len(mensajes) else "9999"
            etiqueta = etiquetas.get(mensaje["id"], {})
            for campo, clave in (("nombre", "nom"), ("plazo", "plazo"), ("pago", "pago")):
                if etiqueta.get(clave) and etiqueta[clave] != "no":
                    ya_dijo[campo] = True
            historial = [{"rol": m["rol"], "texto": m["texto"]} for m in mensajes[:indice]]
            respuesta = [m["texto"] for m in mensajes[indice + 1:fin] if m["rol"] == "bot"]
            extraccion = mensaje.get("extraccion") or {}
            casos.append({
                "id": mensaje["id"], "lead": lead["lead"], "campana": lead.get("campana"), "n": n, "primero": n == 1,
                "texto": mensaje["texto"], "ts": mensaje["ts"], "etiqueta": etiqueta,
                "anuncio": (lead.get("anuncios") or [{}])[0].get("source_id"),
                "historial": historial,
                "previos_bot": [m["texto"] for m in mensajes[:indice] if m["rol"] in ("bot", "seguimiento")],
                "dichos_cliente": [m["texto"] for m in mensajes[:indice + 1] if m["rol"].startswith("cliente")],
                "ya_dijo": dict(ya_dijo),
                "produccion": respuesta_de_produccion(lead, mensaje, respuesta, siguiente_ts, extraccion, extraccion_anterior),
            })
            if extraccion:
                extraccion_anterior = extraccion
    return casos


def respuesta_de_produccion(lead, mensaje, textos, siguiente_ts, extraccion, extraccion_anterior):
    """Lo que hizo la v1 en producción en ese turno.

    Las derivaciones salen de handoff_requests por hora. El nombre, el plazo y el pago guardados son los del estado
    final (el estado por turno no se guarda); que el turno guardó el plazo o el pago se deduce del estado final (la v1
    guardaba el mensaje tal cual) y de la observación de la IA comparada con la del turno anterior.
    """
    ts = mensaje["ts"]
    derivaciones = [d["tipo"] for d in lead.get("derivaciones", []) if ts <= d["ts"] < siguiente_ts]
    antes = [d["tipo"] for d in lead.get("derivaciones", []) if d["ts"] < ts]
    criterios = lead.get("criterios_finales") or {}
    texto = plano(mensaje["texto"] or "").strip()

    def del_turno(clave):
        final = plano(str(criterios.get(clave) or "")).strip()
        if final and texto and final[:40] == texto[:40]:
            return True
        ahora = (extraccion.get("slot_updates") or {}).get(clave)
        antes_valor = (extraccion_anterior.get("slot_updates") or {}).get(clave)
        return bool(ahora) and ahora != antes_valor

    return Respuesta(mensajes=textos, derivaciones=derivaciones, derivaciones_antes=antes,
                     nombre=(lead.get("estado_final") or {}).get("customer_name"),
                     plazo=criterios.get("purchase_timeline"), pago=criterios.get("payment_method"),
                     plazo_turno=del_turno("purchase_timeline"), pago_turno=del_turno("payment_method"),
                     estado_conocido=True)
