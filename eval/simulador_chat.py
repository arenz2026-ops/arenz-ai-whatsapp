"""La pantalla de chat de «Propietarios» con dueños inventados: sin Supabase, sin WhatsApp y sin internet.

    python eval/simulador_chat.py 8765        # y abrir http://localhost:8765 (ingresa solo)

Sirve crm/index.html tal cual, con un Supabase simulado, y contesta /crm/propietarios/chat con el código de verdad
(agente/chat_propietarios.py). POST /sim/dueno {"id","texto"} hace que un dueño escriba; con "agente", también la respuesta."""
import itertools
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from agente import chat_propietarios as chats  # noqa: E402
from eval.simulador_propietarios import Almacen  # noqa: E402

CRM = Path(__file__).resolve().parent.parent / "crm" / "index.html"
ETAPAS = ["Identificado", "Permiso pedido", "En conversación", "Visita agendada", "Visita hecha", "Más adelante", "No contactar"]
CODIGOS = ["identificado", "permiso_pedido", "conversacion", "visita_agendada", "visita_hecha", "mas_adelante", "no_contactar"]
YO = {"id": "u1", "auth_user_id": "a1", "full_name": "Ana Ficticia", "role": "admin", "active": True}
SUPABASE = """window.supabase = { createClient: () => {
  const go = (path, body) => fetch(path, { method: "POST", body: JSON.stringify(body) }).then(r => r.json());
  const from = table => { const calls = []; const p = new Proxy({}, { get: (_, k) => k === "then" ? (a, b) => go("/sb/" + table, calls).then(a, b) : (...x) => { calls.push([k, ...x]); return p; } }); return p; };
  const ch = { on: () => ch, subscribe: f => { setTimeout(() => f("SUBSCRIBED"), 0); return ch; } };
  return { from, rpc: (n, a) => go("/rpc/" + n, a || {}), channel: () => ch, removeChannel() {}, realtime: { setAuth() {} },
    auth: { getSession: async () => ({ data: { session: { access_token: "t", user: { id: "a1" } } } }), onAuthStateChange() {}, signOut: async () => {} } };
} };"""


class Mundo:
    def __init__(self, conectado=True, origen="sistema", plantilla="APPROVED", modo="on"):
        self.conexion = {"phone_number_id": "9", "origin": origen} if conectado else None
        self.plantilla, self.modo, self.n, self.enviados = plantilla, modo, itertools.count(1), []
        self.falla = None
        hace = lambda **x: (datetime.now(timezone.utc) - timedelta(**x)).isoformat()  # noqa: E731
        base = {"property_type": "departamento", "currency": "PEN", "source": "cartel", "is_test": False, "fits": 0, "near": 0, "max_position": 1, "created_at": hace(days=3),
                "stage_changed_at": hace(days=1), "assigned_to": "u1", "agent_paused": False, "agent_state": {}, "last_contact_at": None}
        self.almacenes = {}
        for i, (nombre, distrito, etapa, permiso, charla) in enumerate([
                ("Rosa Inventada", "Chorrillos", "identificado", "sin_pedir", []),
                ("Luis Imaginario", "Barranco", "identificado", "si", []),
                ("Carmen Ficticia", "Surco", "conversacion", "si", [
                    ("persona", hace(hours=3), None), ("propietario", hace(hours=2, minutes=50), "Sí, dígame"),
                    ("agente", hace(hours=2, minutes=49), "Gracias. Soy el asistente virtual de CREENZIA Inversiones. ¿En qué calle o condominio queda el departamento?"),
                    ("propietario", hace(minutes=6), "En Calle Inventada 120. ¿Cuánto cobran de comisión?"),
                    ("agente", hace(minutes=5), "Eso se lo explica directamente el asesor, para no darle un dato equivocado. ¿Le queda bien que lo visite el sábado a las 10:00 a. m.?")]),
                ("Jorge Supuesto", "Lince", "conversacion", "si", [("persona", hace(days=3), None), ("propietario", hace(days=2), "Estoy de viaje, vuelvo la otra semana")]),
                ("Elena Simulada", "Miraflores", "permiso_pedido", "si", [("persona", hace(hours=5), None)]),
                ("Pedro Irreal", "San Borja", "no_contactar", "no", [])], 1):
            ficha = {**base, "id": f"00000000-0000-4000-8000-00000000000{i}", "phone": f"5190000000{i}", "full_name": nombre, "district": distrito, "stage_code": etapa, "permission": permiso}
            a = Almacen(ficha)
            for autor, cuando, texto in charla:
                a.guardar_mensaje(ficha["id"], autor, texto or chats.primer_mensaje(ficha, YO["full_name"]), f"k{next(self.n)}")
                a.mensajes[-1].update(created_at=cuando, owner_id=ficha["id"], **({} if autor == "propietario" else {"delivery_state": "leido", "kind": None if texto else "plantilla"}))
            self.almacenes[ficha["id"]] = a

    def publicar(self, cuerpo):
        import requests
        if self.falla:
            r = requests.Response()
            r.status_code, r._content = 400, json.dumps({"error": {"code": self.falla}}).encode()
            raise requests.HTTPError(response=r)
        self.enviados.append(cuerpo)
        r = requests.Response()
        r.status_code, r._content = 200, json.dumps({"messages": [{"id": f"wamid.{len(self.enviados)}"}]}).encode()
        return r

    def chat(self, cuerpo):
        a = self.almacenes[cuerpo["owner_id"]]
        a.reloj = datetime.now(timezone.utc)
        c = chats.Chat(a, self.conexion, lambda: self.plantilla, self.publicar, self.modo)
        if not cuerpo.get("tipo"):
            return c.ver(a.dueno_, YO["full_name"]), 200
        salida = c.enviar(a.dueno_, YO, cuerpo["tipo"], cuerpo.get("texto"), cuerpo.get("clave"))
        for m in a.mensajes:
            m.setdefault("owner_id", cuerpo["owner_id"])
        return salida

    def dueno(self, cuerpo):
        a = self.almacenes[cuerpo["id"]]
        for autor in ("propietario", "agente"):
            texto = cuerpo.get("texto" if autor == "propietario" else "agente")
            if texto:
                a.reloj = datetime.now(timezone.utc)
                a.guardar_mensaje(cuerpo["id"], autor, texto, f"k{next(self.n)}")
                a.mensajes[-1].update(owner_id=cuerpo["id"], **({"delivery_state": "entregado"} if autor == "agente" else {}))
        return {}, 200

    def tabla(self, nombre, llamadas):
        filtros = {c[1]: c[2] for c in llamadas if c[0] == "eq"}
        orden = {c[0]: c for c in llamadas}
        if nombre == "crm_owners" and "update" in orden:
            self.almacenes[filtros["id"]].actualizar(None, orden["update"][1])
            return [{"id": filtros["id"]}]
        if nombre == "crm_owner_messages":
            filas = [m for a in self.almacenes.values() for m in a.mensajes if filtros.get("owner_id") in (None, m.get("owner_id"))]
            return sorted(filas, key=lambda m: m["created_at"], reverse=True)
        return {"crm_users": [YO], "crm_owner_stages": [{"code": c, "name": n, "position": i, "hint": "", "is_closed": c == "no_contactar"} for i, (c, n) in enumerate(zip(CODIGOS, ETAPAS), 1)]}.get(nombre, [])


def servidor(mundo, puerto):
    class Manejador(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def responder(self, cuerpo, estado=200, tipo="application/json"):
            datos = cuerpo.encode() if isinstance(cuerpo, str) else json.dumps(cuerpo, default=str).encode()
            self.send_response(estado)
            self.send_header("Content-Type", tipo + "; charset=utf-8")
            self.send_header("Content-Length", str(len(datos)))
            self.end_headers()
            self.wfile.write(datos)

        def do_GET(self):
            if self.path == "/supabase.js":
                return self.responder(SUPABASE, tipo="text/javascript")
            pagina = CRM.read_text(encoding="utf-8").replace("https://cdn.jsdelivr.net/npm/@supabase/supabase-js@2/dist/umd/supabase.min.js", "/supabase.js")
            self.responder(pagina.replace('const BOT_URL = "https://arenz-ai-whatsapp-prod.onrender.com"', 'const BOT_URL = ""'), tipo="text/html")

        def do_POST(self):
            cuerpo = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
            if self.path == "/crm/propietarios/chat":
                return self.responder(*mundo.chat(cuerpo))
            if self.path == "/sim/dueno":
                return self.responder(*mundo.dueno(cuerpo))
            if self.path.startswith("/sb/"):
                return self.responder({"data": mundo.tabla(self.path[4:], cuerpo), "error": None})
            datos = [a.dueno_ for a in mundo.almacenes.values()] if self.path == "/rpc/crm_owner_board" else []
            self.responder({"data": datos, "error": None})
    return ThreadingHTTPServer(("127.0.0.1", puerto), Manejador)


if __name__ == "__main__":
    opciones = dict(p.split("=") for p in sys.argv[2:])
    if "conectado" in opciones:
        opciones["conectado"] = opciones["conectado"] == "si"
    os.environ.setdefault("AGENTE_PROPIETARIOS", "on")
    servidor(Mundo(**opciones), int(sys.argv[1]) if len(sys.argv) > 1 else 8765).serve_forever()
