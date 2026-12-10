"""Seguimiento automático de los leads que atiende el agente (fase 7, docs/AGENTE_IA_PROPUESTA.md §5).

followups.py le escribe una vez, dentro de las 24 h, a quien dejó de responder tras ver opciones o una ficha (o, en
una campaña, a mitad del guion). Su texto sale del estado de la v1: con un lead del agente, la pregunta del guion
("¿Las características del departamento se adaptan…?") podía repetir algo que el agente ya había preguntado de otra
forma, o ignorar lo que el cliente ya dijo. Aquí el texto sale de la memoria del agente (agente/memoria.py):

- Retoma la última pregunta que el agente le hizo al cliente, tal como se envió (ya pasó las guardas), si no lleva
  cifras; si no hay, la pregunta del guion que corresponde a lo que falta saber (los textos aprobados de la v1).
- No escribe a quien dijo que la unidad no se adapta, a quien ya se derivó a un asesor o registró una visita, ni a una
  conversación cerrada (la etapa ya lo impide; se revisa igual).
- El contexto ("las opciones que te compartí", "el departamento que te compartí", "el departamento del anuncio") sale
  de lo que el agente hizo. Sin modelo: no gasta tokens y no escribe cifras.
"""
import re

PREGUNTA = re.compile(r"¿[^¿?]{3,200}\?")
REF = re.compile(r"(?m)^[ \t]*Ref\.[^\n]*\n?")
CIFRA = re.compile(r"\d")
LISTADO = "Responde con el número de la opción"
PREGUNTA_NOMBRE = "¿Me dices tu nombre y te comparto toda la información con fotos? 🏡"
PREGUNTA_VISITA = "¿Quieres que coordinemos una visita al departamento?"
PASOS = {"se_adapta": "fit", "plazo": "timeline", "forma_pago": "payment"}


def _valor(registro):
    return registro.get("valor") if isinstance(registro, dict) else registro


def ultima_pregunta(mensaje):
    """La última pregunta del mensaje del bot, sin las marcas "Ref."; None si no hay o si lleva cifras."""
    preguntas = PREGUNTA.findall(REF.sub("", mensaje or ""))
    if not preguntas:
        return None
    pregunta = " ".join(preguntas[-1].split())
    return None if CIFRA.search(pregunta) else pregunta


def es_del_agente(estado):
    memoria = estado.get("agente") if isinstance(estado, dict) else None
    return isinstance(memoria, dict) and int(memoria.get("turnos") or 0) > 0


def mensaje(estado, ultimo_del_bot, saludo, presentacion, preguntas_del_guion, distritos=()):
    """(texto para el cliente, referencia en foco o None), o (None, motivo) si a este lead no se le escribe.

    preguntas_del_guion: {"fit", "timeline", "payment"} → los textos aprobados de la v1 (app.CAMPAIGN_STEP_QUESTIONS).
    distritos: los de su búsqueda, para el listado ("las opciones que te compartí en Surco")."""
    memoria = estado["agente"]
    lead = memoria.get("lead") if isinstance(memoria.get("lead"), dict) else {}
    if memoria.get("cerrada"):
        return None, "cerrada"
    if memoria.get("pendientes_asesor") or memoria.get("visitas"):
        return None, "con_asesor"
    if _valor(lead.get("se_adapta")) == "no":
        return None, "no_se_adapta"
    fichas = [r for r in memoria.get("fichas_enviadas") or [] if isinstance(r, str)]
    foco = memoria.get("unidad_en_foco") or (fichas[-1] if fichas else None) or memoria.get("campana")
    opciones = memoria.get("opciones_mostradas") or []
    if opciones and not fichas and not memoria.get("unidad_en_foco"):
        donde = list(distritos or [])
        lugar = (f" en {', '.join(donde[:-1])} y {donde[-1]}" if len(donde) > 1 else f" en {donde[0]}" if donde else "")
        texto = (f"{saludo} {presentacion}\n\nQuería saber si pudiste revisar las opciones de departamentos que te "
                 f"compartí{lugar}. ¿Alguna te llamó la atención? {LISTADO} que te interesa y te envío la ficha completa "
                 "y fotografías del proyecto 🏡")
        return texto, None
    if not foco:
        return None, "sin_unidad"
    pregunta = ultima_pregunta(ultimo_del_bot)
    if not pregunta:
        falta = [c for c in ("nombre", "se_adapta", "plazo", "forma_pago") if not _valor(lead.get(c))]
        if falta and falta[0] == "nombre" and not fichas:
            pregunta = PREGUNTA_NOMBRE
        elif memoria.get("campana") and falta and falta[0] in PASOS:
            pregunta = preguntas_del_guion.get(PASOS[falta[0]])
        pregunta = pregunta or PREGUNTA_VISITA
    # Con la ficha enviada, el departamento que le compartió; si no, el del anuncio por el que escribió.
    contexto = ("Quería saber qué te pareció el departamento que te compartí." if fichas
                else "Te escribo por el departamento del anuncio que viste.")
    return f"{saludo} {presentacion}\n\n{contexto} {pregunta}", foco
