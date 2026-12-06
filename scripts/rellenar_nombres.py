"""Relleno único de crm_leads.full_name con el nombre que el cliente dio en el chat (05/12).

Uso (con SUPABASE_URL y SUPABASE_KEY de servicio en el entorno):
    python scripts/rellenar_nombres.py            # modo prueba: solo muestra la lista propuesta
    python scripts/rellenar_nombres.py --aplicar  # escribe, solo en leads sin nombre o con el nombre de perfil de WhatsApp

Fuentes, en orden: el nombre que el bot ya guardó en la sesión (customer_name); si no, un mensaje del cliente que sea
solo un nombre propio y llegue después de que el bot pidió el nombre, o un "me llamo …" / "soy …" en cualquier mensaje.
Nunca pisa un nombre cargado a mano: la escritura exige, en la misma petición, full_name vacío o con origen
"whatsapp_profile" (el nombre del chat reemplaza al de perfil). Queda con full_name_source = "chat".
"""
import argparse
import os
import sys

import requests

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
for _key, _value in {"VERIFY_TOKEN": "x", "WHATSAPP_TOKEN": "x", "PHONE_NUMBER_ID": "x", "APP_SECRET": "x"}.items():
    os.environ.setdefault(_key, _value)
import app  # noqa: E402


def proponer_nombre(customer_name, mensajes):
    """(nombre, fuente) para un lead, o (None, None). mensajes: [{'direction', 'content'}] en orden de llegada."""
    # La sesión también se filtra: el bot anterior llegó a guardar "Precio" como nombre.
    validado = app.bare_name(customer_name) if isinstance(customer_name, str) else None
    if validado:
        return validado, "sesión del bot"
    pidio = False
    for mensaje in mensajes:
        contenido = mensaje.get("content") or ""
        if mensaje.get("direction") == "outbound":
            pidio = pidio or app.NAME_ASK_MARK in contenido
            continue
        intro = app.NAME_INTRO_PATTERN.search(contenido)
        if intro and intro.group("intro").casefold() != "soy":
            nombre = app.bare_name(f"{intro.group('intro')} {intro.group('name')}")
            if nombre:
                return nombre, f"«{contenido[:60]}»"
        if pidio:
            nombre = app.bare_name(contenido)
            if nombre:
                return nombre, f"«{contenido[:60]}»"
    return None, None


def proponer(leads, sesiones, mensajes_por_telefono, incluir_pruebas=False):
    """[(lead, nombre, fuente)] para los leads con full_name vacío que tienen un nombre en el chat."""
    propuestas = []
    for lead in leads:
        perfil = lead.get("full_name_source") == "whatsapp_profile"
        if ((lead.get("full_name") or "").strip() and not perfil) or (lead.get("is_test") and not incluir_pruebas):
            continue
        nombre, fuente = proponer_nombre(sesiones.get(lead["phone"]), mensajes_por_telefono.get(lead["phone"], []))
        if nombre and nombre != (lead.get("full_name") or "").strip():
            propuestas.append((lead, nombre, fuente))
    return propuestas


def leer(url, headers):
    def get(tabla, params):
        respuesta = requests.get(f"{url}/rest/v1/{tabla}", headers=headers, params=params, timeout=30)
        respuesta.raise_for_status()
        return respuesta.json()
    leads = [l for l in get("crm_leads", {"select": "id,phone,full_name,full_name_source,is_test",
                                    "or": "(full_name.is.null,full_name.eq.,full_name_source.eq.whatsapp_profile)"})]
    telefonos = ",".join(f'"{l["phone"]}"' for l in leads)
    if not telefonos:
        return [], {}, {}
    sesiones = {s["phone"]: (s.get("state") or {}).get("customer_name")
                for s in get("conversation_sessions", {"select": "phone,state", "phone": f"in.({telefonos})"})}
    mensajes = {}
    for m in get("conversation_messages", {"select": "phone,direction,content,created_at", "phone": f"in.({telefonos})",
                                           "order": "created_at.asc,direction.asc"}):
        mensajes.setdefault(m["phone"], []).append(m)
    return leads, sesiones, mensajes


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--aplicar", action="store_true", help="escribe los nombres (sin esto, solo muestra la lista)")
    parser.add_argument("--incluir-pruebas", action="store_true", help="incluye los leads marcados como prueba")
    args = parser.parse_args()
    url, key = os.environ["SUPABASE_URL"].rstrip("/"), os.environ["SUPABASE_KEY"]
    headers = {"apikey": key, "Authorization": f"Bearer {key}", "Content-Type": "application/json"}
    propuestas = proponer(*leer(url, headers), incluir_pruebas=args.incluir_pruebas)
    for lead, nombre, fuente in propuestas:
        print(f"{'[prueba] ' if lead.get('is_test') else ''}+{lead['phone']}: {nombre}   ← {fuente}")
    print(f"{len(propuestas)} nombres propuestos.")
    if not args.aplicar:
        print("Modo prueba: no se escribió nada. Para escribir: --aplicar")
        return
    escritos = 0
    for lead, nombre, _ in propuestas:
        respuesta = requests.patch(f"{url}/rest/v1/crm_leads", headers={**headers, "Prefer": "return=representation"},
                                   params={"id": f"eq.{lead['id']}",
                                           "or": "(full_name.is.null,full_name.eq.,full_name_source.eq.whatsapp_profile)"},
                                   json={"full_name": nombre, "full_name_source": "chat"}, timeout=30)
        respuesta.raise_for_status()
        escritos += len(respuesta.json())
    print(f"{escritos} nombres escritos (los que ya tenían nombre no se tocaron).")


if __name__ == "__main__":
    main()
