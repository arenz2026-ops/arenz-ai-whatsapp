"""El chat de «Propietarios» en el CRM: una persona escribe al dueño y ve lo que contesta el agente.

situacion() decide qué se puede enviar y por qué; la pantalla muestra ese texto y enviar() vuelve a comprobarlo, así que
un botón mal habilitado no basta para que salga un mensaje.

Reglas de WhatsApp (Meta):
  - a quien no ha escrito en las últimas 24 horas solo se le puede enviar una plantilla aprobada;
  - antes del primer mensaje, la persona debe haber aceptado que le escriban (permiso «Sí» en la ficha).
Reglas nuestras: un solo primer mensaje; a «No contactar», nada; nunca se usa el número de los compradores.
"""
import logging
import os
import re
from datetime import datetime, timedelta, timezone

import requests

from agente.datos import MARCA

logger = logging.getLogger("arenz.propietarios")

VENTANA = timedelta(hours=24)
LARGO_MAXIMO = 4096
PLANTILLA, IDIOMA = "primer_contacto_propietario", "es"
# El texto que se presenta a Meta. {{1}}: quién escribe; {{2}}: de dónde salió el contacto. Botones: «Sí, dígame» y «No, gracias».
TEXTO_PLANTILLA = (f"Hola, le saluda {{{{1}}}}, de {MARCA}. Le escribo por {{{{2}}}}. ¿Me permite hacerle dos preguntas sobre su inmueble? "
                   "Si prefiere que no, responda «No, gracias» y no lo volvemos a contactar.")
MOTIVOS = {131047: "Pasaron más de 24 horas desde su último mensaje: WhatsApp no permite texto libre.",
           131026: "El mensaje no se pudo entregar: el número quizá no tiene WhatsApp.",
           131049: "WhatsApp decidió no entregarlo para no saturar a esa persona. No lo repitas hoy.",
           131050: "Esta persona no acepta mensajes de marketing de este número.",
           131042: "Falta el método de pago en la cuenta de Meta.",
           132001: "La plantilla no existe o todavía no está aprobada en Meta.",
           132015: "Meta pausó la plantilla por baja calidad."}
ORDEN = ("enviando", "enviado", "entregado", "leido")


def nombre_de_plantilla():
    return os.getenv("PROPIETARIOS_PLANTILLA", "").strip() or PLANTILLA


def telefono_de_whatsapp(telefono):
    """51 y nueve cifras, o None si no es un celular peruano."""
    numero = re.sub(r"\D", "", telefono or "")
    numero = "51" + numero if re.fullmatch(r"9\d{8}", numero) else numero
    return numero if re.fullmatch(r"519\d{8}", numero) else None


def variables(dueno, quien):
    """Los dos datos de la plantilla. Solo lo que está en la ficha."""
    tipo = dueno.get("property_type") or "inmueble"
    suyo = f"su {tipo}{' en ' + dueno['district'] if dueno.get('district') else ''}"
    origen = {"cartel": f"el cartel de venta de {suyo}", "anuncio": f"el anuncio de venta de {suyo}"}.get(dueno.get("source"), f"la venta de {suyo}")
    limpio = lambda t: " ".join(str(t).split())[:120]  # noqa: E731 — Meta rechaza saltos de línea en las variables
    return [limpio((quien or "el equipo").split()[0] if quien else "el equipo"), limpio(origen)]


def primer_mensaje(dueno, quien):
    texto = TEXTO_PLANTILLA
    for i, valor in enumerate(variables(dueno, quien), 1):
        texto = texto.replace(f"{{{{{i}}}}}", valor)
    return texto


def _momento(valor):
    momento = datetime.fromisoformat(str(valor).replace("Z", "+00:00"))
    return momento if momento.tzinfo else momento.replace(tzinfo=timezone.utc)


def situacion(dueno, mensajes, conexion, plantilla, modo, ahora=None):
    """Qué se puede enviar ahora. mensajes: del más antiguo al más nuevo. plantilla: su estado en Meta, o None si no se pudo ver.

    {bloqueo, primer: {ok, motivo}, texto: {ok, motivo, hasta}, origen, agente}. bloqueo: por qué no se puede nada."""
    ahora = ahora or datetime.now(timezone.utc)
    salida = {"bloqueo": None, "primer": {"ok": False, "motivo": None}, "texto": {"ok": False, "motivo": None, "hasta": None},
              "origen": (conexion or {}).get("origin"), "agente": modo, "falta_permiso": dueno.get("permission") != "si"}
    if dueno.get("permission") == "no" or dueno.get("stage_code") == "no_contactar":
        salida["bloqueo"] = "Pidió que no lo contacten. No se le puede escribir."
    elif not telefono_de_whatsapp(dueno.get("phone")):
        salida["bloqueo"] = "Falta un celular peruano de nueve cifras en la ficha."
    elif not conexion:
        salida["bloqueo"] = "Todavía no hay un número conectado para propietarios. Cuando lo haya, desde aquí le escribes y ves lo que contesta."
    elif modo == "prueba" and not dueno.get("is_test"):
        salida["bloqueo"] = "El agente está en modo prueba: solo se escribe a fichas marcadas «Es una prueba»."
    if salida["bloqueo"]:
        return salida
    suyos = [m for m in mensajes if m["author"] == "propietario"]
    nuestros = [m for m in mensajes if m["author"] != "propietario" and m.get("delivery_state") != "fallido"]
    if suyos:
        hasta = _momento(suyos[-1]["created_at"]) + VENTANA
        salida["texto"].update(ok=hasta > ahora, hasta=hasta.isoformat())
        if hasta <= ahora:
            salida["texto"]["motivo"] = "Pasaron más de 24 horas desde su último mensaje: WhatsApp no permite texto libre. Llámalo; cuando te escriba, se abre otra vez."
        salida["primer"]["motivo"] = "Ya conversan."
        return salida
    salida["texto"]["motivo"] = "Todavía no ha escrito: hasta que conteste, WhatsApp solo permite el primer mensaje aprobado."
    if nuestros:
        salida["primer"]["motivo"] = "Ya se le escribió. Si no contesta, no se insiste."
    elif plantilla != "APPROVED":
        salida["primer"]["motivo"] = ("No se pudo consultar la plantilla en Meta. Intenta en un momento." if plantilla is None else
                                      "Falta que Meta apruebe el primer mensaje (la plantilla).")
    elif salida["falta_permiso"]:
        salida["primer"]["motivo"] = "Meta exige que haya aceptado antes que le escribas. Anota cómo aceptó."
    else:
        salida["primer"]["ok"] = True
    return salida


class Chat:
    """almacen: propietarios.Almacen. conexion: fila de whatsapp_owner_connection o None. publicar(cuerpo): lo manda a WhatsApp y
    devuelve la respuesta; lanza requests.HTTPError si no lo aceptó."""

    def __init__(self, almacen, conexion, estado_plantilla, publicar, modo, ahora=None):
        self.almacen, self.conexion, self.estado_plantilla, self.publicar, self.modo = almacen, conexion, estado_plantilla, publicar, modo
        self.ahora = ahora or (lambda: datetime.now(timezone.utc))

    def ver(self, dueno, quien):
        mensajes = self.almacen.historial(dueno["id"])
        hace_falta = self.conexion and not any(m["author"] == "propietario" for m in mensajes)
        salida = situacion(dueno, mensajes, self.conexion, self.estado_plantilla() if hace_falta else None, self.modo, self.ahora())
        return {**salida, "primer_mensaje": primer_mensaje(dueno, quien)}

    def enviar(self, dueno, usuario, tipo, texto, clave):
        """(cuerpo, estado HTTP). clave: la genera la pantalla, una por pulsación; repetida, no se envía otra vez."""
        if tipo not in ("primer", "texto") or not re.fullmatch(r"[0-9a-fA-F-]{36}", clave or ""):
            return {"error": "Solicitud no válida."}, 400
        texto = (texto or "").strip()
        if tipo == "texto" and not texto:
            return {"error": "Escribe el mensaje."}, 400
        if len(texto) > LARGO_MAXIMO:
            return {"error": "El mensaje es demasiado largo."}, 400
        ver = self.ver(dueno, usuario["full_name"])
        if ver["bloqueo"] or not ver[tipo]["ok"]:
            return {"error": ver["bloqueo"] or ver[tipo]["motivo"], "situacion": ver}, 409
        telefono = telefono_de_whatsapp(dueno["phone"])
        cuerpo = {"messaging_product": "whatsapp", "recipient_type": "individual", "to": telefono}
        if tipo == "primer":
            texto = ver["primer_mensaje"]
            cuerpo.update(type="template", template={"name": nombre_de_plantilla(), "language": {"code": IDIOMA}, "components": [
                {"type": "body", "parameters": [{"type": "text", "text": v} for v in variables(dueno, usuario["full_name"])]}]})
        else:
            cuerpo.update(type="text", text={"body": texto, "preview_url": False})
        # Para el primer mensaje la clave es del dueño, no de la pulsación: dos pestañas a la vez no lo mandan dos veces.
        previos = sum(1 for m in self.almacen.historial(dueno["id"]) if m["author"] != "propietario") if tipo == "primer" else 0
        llave = f"crm:primer:{dueno['id']}:{previos}" if tipo == "primer" else "crm:" + clave.lower()
        if not self.almacen.reservar(dueno["id"], texto, llave, usuario["id"], "plantilla" if tipo == "primer" else None):
            return {"status": "duplicado"}, 200
        if tipo == "texto":      # antes de enviar: si el dueño contesta al instante, el agente ya no se cruza
            self.almacen.actualizar(dueno["id"], {"agent_paused": True})
        try:
            respuesta = self.publicar(cuerpo)
        except requests.RequestException as error:
            codigo = codigo_de(error)
            logger.warning("Chat de propietarios: no enviado (%s)", codigo or type(error).__name__)
            incierto = codigo is None and not isinstance(error, requests.HTTPError)
            self.almacen.resultado(llave, "enviando" if incierto else "fallido", None, str(codigo or type(error).__name__))
            if incierto:
                return {"error": "No llegó la respuesta de WhatsApp: puede que el mensaje haya salido. Revisa el chat antes de repetirlo."}, 504
            return {"error": MOTIVOS.get(codigo, "WhatsApp no aceptó el mensaje.")}, 502
        self.almacen.resultado(llave, "enviado", id_de(respuesta), None)
        campos = {"last_contact_at": self.ahora().isoformat()}
        if tipo == "primer" and dueno.get("stage_code") == "identificado":
            campos["stage_code"] = "permiso_pedido"
        self.almacen.actualizar(dueno["id"], campos)
        return {"status": "enviado"}, 200


def codigo_de(error):
    try:
        return int(error.response.json()["error"]["code"])
    except (AttributeError, ValueError, TypeError, KeyError):
        return None


def id_de(respuesta):
    """El id que WhatsApp le dio al mensaje, o None."""
    try:
        valor = respuesta.json()["messages"][0]["id"]
        return valor if isinstance(valor, str) else None
    except (AttributeError, ValueError, TypeError, KeyError, IndexError):
        return None


def estado_de_entrega(estado):
    """(estado nuestro, código de error) de un aviso de Meta, o None si no interesa."""
    nuestro = {"sent": "enviado", "delivered": "entregado", "read": "leido", "failed": "fallido"}.get(estado.get("status"))
    if not nuestro or not estado.get("id"):
        return None
    errores = estado.get("errors") or [{}]
    return nuestro, str(errores[0].get("code") or "") or None


