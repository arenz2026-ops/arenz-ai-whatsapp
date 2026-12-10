"""La batería completa de pruebas (docs/AGENTE_IA_PROPUESTA.md §3.5): las mismas pruebas con cada combinación de los
interruptores, en paralelo.

    CONVERSACION_IA ∈ {"", off, on}  ×  AGENTE_IA ∈ {off, campana, on}

Sin red ni claves: Meta, Supabase y los modelos son simulados en las pruebas. Las variables de las claves se vacían para
que ninguna prueba pueda llamar de verdad a un proveedor desde la máquina de quien la corre.

    python scripts/bateria.py                    # las 9 combinaciones
    python scripts/bateria.py -k rafagas         # solo las pruebas cuyo nombre coincide (unittest -k)
    python scripts/bateria.py --combinacion on/campana

Termina con código 1 si alguna combinación falla y muestra su salida.
"""
import argparse
import os
import re
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONVERSACION_IA = ("", "off", "on")
AGENTE_IA = ("off", "campana", "on")
# Las pruebas nunca deben llegar a un proveedor real, aunque quien las corre tenga sus claves en el entorno.
SIN_CLAVES = ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "WHATSAPP_TOKEN", "SUPABASE_KEY", "SUPABASE_URL", "CRON_TOKEN")
# Interruptores que cambian el comportamiento y que la batería fija por combinación (el resto, como en producción).
INTERRUPTORES = ("AGENTE_IA_PORCENTAJE", "AGENTE_MODELO", "AGENTE_MODELO_RESPALDO", "AGENTE_JUEZ_MODELO",
                 "AGRUPAR_RAFAGAS", "TRANSCRIBIR_AUDIOS")


def combinaciones():
    return [(conversacion, agente) for conversacion in CONVERSACION_IA for agente in AGENTE_IA]


def nombre(combinacion):
    conversacion, agente = combinacion
    return f"CONVERSACION_IA={conversacion or '(vacío)'} AGENTE_IA={agente}"


def entorno(combinacion, base=None):
    conversacion, agente = combinacion
    variables = {k: v for k, v in (base if base is not None else os.environ).items()
                 if k not in SIN_CLAVES and k not in INTERRUPTORES}
    variables.update(CONVERSACION_IA=conversacion, AGENTE_IA=agente, PYTHONDONTWRITEBYTECODE="1")
    return variables


def correr(combinacion, filtro=None):
    """(combinación, ok, resumen, salida) de una pasada de unittest."""
    comando = [sys.executable, "-m", "unittest", "discover", "-s", "tests"]
    if filtro:
        comando += ["-k", filtro]
    inicio = time.monotonic()
    proceso = subprocess.run(comando, cwd=RAIZ, env=entorno(combinacion), capture_output=True, text=True)
    salida = proceso.stdout + proceso.stderr
    corridas = re.search(r"^Ran (\d+) tests?", salida, re.MULTILINE)
    final = re.search(r"^(OK|FAILED)\b.*$", salida, re.MULTILINE)
    resumen = (f"{corridas.group(1) if corridas else '?'} pruebas, {final.group(0) if final else 'sin resultado'}, "
               f"{time.monotonic() - inicio:.0f} s")
    return combinacion, proceso.returncode == 0, resumen, salida


def main(argumentos=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("-k", dest="filtro", help="solo las pruebas cuyo nombre coincide (se pasa a unittest -k)")
    parser.add_argument("--combinacion", help="una sola, como on/campana o /off (CONVERSACION_IA vacío)")
    parser.add_argument("--paralelo", type=int, default=min(9, os.cpu_count() or 1), help="procesos a la vez")
    opciones = parser.parse_args(argumentos)
    elegidas = combinaciones()
    if opciones.combinacion:
        conversacion, _, agente = opciones.combinacion.partition("/")
        elegidas = [(conversacion, agente)]
        if elegidas[0] not in combinaciones():
            parser.error(f"combinación desconocida: {opciones.combinacion}")
    with ThreadPoolExecutor(max_workers=max(1, opciones.paralelo)) as hilos:
        resultados = list(hilos.map(lambda c: correr(c, opciones.filtro), elegidas))
    fallidas = [r for r in resultados if not r[1]]
    for combinacion, ok, resumen, _ in resultados:
        print(f"{'✓' if ok else '✗'} {nombre(combinacion)}: {resumen}")
    for combinacion, _, _, salida in fallidas:
        print(f"\n===== {nombre(combinacion)} =====\n{salida[-6000:]}")
    print(f"\n{len(resultados) - len(fallidas)}/{len(resultados)} combinaciones pasan.")
    return 1 if fallidas else 0


if __name__ == "__main__":
    sys.exit(main())
