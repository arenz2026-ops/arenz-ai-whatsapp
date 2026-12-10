"""Quita los datos personales de las conversaciones antes de usarlas en la evaluación.

- Cada lead pasa a llamarse con un seudónimo fijo (el mismo en todas las corridas), elegido por su código.
- Los nombres reales que se conocen (CRM, sesión, perfil de WhatsApp y los que se agreguen a mano) se cambian por el
  seudónimo en todos los mensajes de ese lead, también en los del bot y los asesores.
- Teléfonos, DNI y correos se tapan.

Lo que no es un nombre ("Precio", "Ubicación": así quedaron guardados dos leads) no se cambia, para no borrar la palabra
de la conversación.
"""
import hashlib
import re
import unicodedata

NOMBRES_F = ("Ana", "Lucía", "Rosa", "Carmen", "Elena", "Paola", "Gloria", "Teresa", "Silvia", "Diana", "Julia", "Norma",
             "Pilar", "Raquel", "Mónica", "Beatriz", "Irene", "Olga", "Liliana", "Susana")
NOMBRES_M = ("Pedro", "Raúl", "Óscar", "Víctor", "Mario", "Hernán", "Julio", "Andrés", "Ricardo", "Tomás", "Daniel",
             "Felipe", "Gustavo", "Ramiro", "Sergio", "Alberto", "Rubén", "Ernesto", "Fabián", "Iván")
APELLIDOS = ("Ramos", "Flores", "Quispe", "Vargas", "Rojas", "Mendoza", "Castillo", "Huamán", "Chávez", "Espinoza",
             "Torres", "Cáceres", "Paredes", "Salinas", "Navarro", "Aguilar", "Medina", "Valdivia", "Cornejo", "Palacios")

# Palabras que el bot guardó como nombre y no lo son, o que no se deben tocar aunque aparezcan en un nombre.
NO_SON_NOMBRES = {"precio", "ubicacion", "hola", "buenas", "buenos", "dias", "tardes", "noches", "gracias", "si", "no",
                  "ok", "de", "del", "la", "las", "los", "el", "y", "san", "santa", "dura", "lex", "info", "informacion",
                  "depa", "departamento", "chorrillos", "cecilia", "creenzia", "asesor", "asesora"}

TELEFONO = re.compile(r"(?<!\d)(?:\+?51[\s.-]?)?9\d{2}[\s.-]?\d{3}[\s.-]?\d{3}(?!\d)")
# Un número suelto: ni parte de otro ("285,000", "72.90") ni seguido de más cifras; la coma o el punto final sí valen.
DNI = re.compile(r"(?<!\d)(?<!\d[.,])\d{8}(?!\d|[.,]\d)")
CORREO = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
LARGO = re.compile(r"(?<!\d)(?<!\d[.,])\d{10,}(?!\d|[.,]\d)")


def sin_tildes(texto):
    return "".join(c for c in unicodedata.normalize("NFD", texto or "") if unicodedata.category(c) != "Mn").lower()


def _indice(lead, sal, n):
    return int(hashlib.sha256(f"{lead}:{sal}".encode()).hexdigest(), 16) % n


# Nombres de mujer frecuentes que no terminan en "a". Los poco comunes de un lead real no van aquí (el repositorio es
# público): van en femeninos.json, junto a la extracción.
FEMENINOS = {"carmen", "maribel", "soledad", "esperanza", "ines", "raquel", "isabel", "beatriz", "pilar", "luz", "rocio",
             "karin", "nelly", "ruth", "edith", "judith", "miriam", "lourdes", "mercedes", "dolores", "consuelo", "rosario",
             "marisol", "flor", "noemi", "abigail", "sol"}


def es_femenino(nombre, femeninos=()):
    primero = sin_tildes((nombre or "").split()[0]) if (nombre or "").split() else ""
    return primero.endswith("a") or primero in FEMENINOS or primero in {sin_tildes(f) for f in femeninos}


def seudonimo(lead, nombre_real=None, femeninos=()):
    """'Ana Flores' para un lead, siempre el mismo. El género sigue al del nombre real cuando se conoce, y nunca repite
    una palabra del nombre real (si no, el reemplazo lo dejaría a la vista)."""
    nombres = NOMBRES_F if es_femenino(nombre_real, femeninos) else NOMBRES_M
    reales = {sin_tildes(p) for p in re.findall(r"[^\W\d_]+", nombre_real or "")}

    def elegir(lista, sal):
        inicio = _indice(lead, sal, len(lista))
        return next(lista[(inicio + i) % len(lista)] for i in range(len(lista)) if sin_tildes(lista[(inicio + i) % len(lista)]) not in reales)

    return f"{elegir(nombres, 'n')} {elegir(APELLIDOS, 'a')}"


def piezas_de_nombre(*nombres):
    """Las palabras de los nombres reales que se deben reemplazar (sin palabras comunes ni de 2 letras)."""
    piezas = []
    for nombre in nombres:
        for pieza in re.findall(r"[^\W\d_]+", nombre or ""):
            if len(pieza) >= 3 and sin_tildes(pieza) not in NO_SON_NOMBRES and pieza not in piezas:
                piezas.append(pieza)
        # Los alias de WhatsApp ("perezgonzalesana", "pepito70") se cambian enteros.
        for alias in re.findall(r"\b[a-z]+\d+\b|\b[a-z]{12,}\b", nombre or ""):
            if alias not in piezas:
                piezas.append(alias)
    return piezas


def tapar_numeros(texto):
    texto = CORREO.sub("correo@ejemplo.com", texto or "")
    texto = TELEFONO.sub("9XX XXX XXX", texto)
    texto = LARGO.sub("#########", texto)
    return DNI.sub("########", texto)


class Anonimizador:
    """Reemplaza los nombres reales de cada lead por su seudónimo y tapa números personales."""

    def __init__(self, nombres_por_lead, fijos=None, femeninos=()):
        """nombres_por_lead: {lead: [nombres reales conocidos, el principal primero]}.
        fijos: {lead: {"nombre real de otra persona": "reemplazo"}} (un familiar, un contacto).
        femeninos: nombres de mujer poco comunes que no terminan en "a" (para el género del seudónimo)."""
        self.seudonimos, self.patrones = {}, {}
        fijos = fijos or {}
        for lead, nombres in nombres_por_lead.items():
            principal = next((n for n in nombres if piezas_de_nombre(n)), None)
            falso = seudonimo(lead, principal, femeninos)
            self.seudonimos[lead] = falso
            primero, apellido = falso.split(" ", 1)
            piezas = piezas_de_nombre(*nombres)
            otros = {sin_tildes(real): falso_otro for real, falso_otro in fijos.get(lead, {}).items()}
            if not piezas and not otros:
                continue
            # La primera pieza de cada nombre es nombre de pila; las demás, apellidos. Las más largas van primero para
            # que "Juan José" no deje "José" suelto.
            de_pila = {piezas_de_nombre(n)[0] for n in nombres if piezas_de_nombre(n)}
            reemplazos = {sin_tildes(p): (primero if p in de_pila else apellido) for p in piezas}
            reemplazos.update(otros)
            patron = re.compile(r"(?<![\w])(" + "|".join(re.escape(p) for p in sorted(reemplazos, key=len, reverse=True))
                                + r")(?![\w])")
            self.patrones[lead] = (patron, reemplazos)

    def nombre(self, lead):
        return self.seudonimos.get(lead) or seudonimo(lead)

    def texto(self, lead, texto):
        if texto is None:
            return None
        texto = tapar_numeros(unicodedata.normalize("NFC", texto))
        if lead not in self.patrones:
            return texto
        patron, reemplazos = self.patrones[lead]
        # Se busca sin tildes ni mayúsculas, carácter por carácter, y se reemplaza en el texto original por posición.
        plano = "".join(_plano(c) for c in texto)
        partes, fin = [], 0
        for m in patron.finditer(plano):
            partes += [texto[fin:m.start()], _con_mayuscula(reemplazos[m.group(1)], texto[m.start():m.end()])]
            fin = m.end()
        return "".join(partes) + texto[fin:]

    def valor(self, lead, valor):
        """Anonimiza también dentro de listas y diccionarios (la observación de la IA, el estado de la sesión)."""
        if isinstance(valor, str):
            return self.texto(lead, valor)
        if isinstance(valor, list):
            return [self.valor(lead, v) for v in valor]
        if isinstance(valor, dict):
            return {k: self.valor(lead, v) for k, v in valor.items()}
        return valor


def _plano(caracter):
    """Un carácter sin tilde y en minúscula; siempre uno, para que las posiciones coincidan con el original."""
    plano = sin_tildes(caracter)
    return plano if len(plano) == 1 else (plano[:1] or " ")


def _con_mayuscula(reemplazo, original):
    if original.isupper() and len(original) > 1:
        return reemplazo.upper()
    if original[:1].islower():
        return reemplazo.lower()
    return reemplazo
