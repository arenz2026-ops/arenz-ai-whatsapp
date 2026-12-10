"""Permisos de las funciones SECURITY DEFINER de sql/: ninguna queda abierta a anon (sin sesión).

Una función SECURITY DEFINER corre con los permisos de su dueño. Si anon puede ejecutarla, cualquiera la llama por
/rest/v1/rpc. Cada una debe tener su `revoke ... from ... anon` en el mismo archivo que la define (así, correr ese archivo
en una base nueva no la deja abierta): explícito o en un bloque que recorre una lista de funciones con
`execute format('revoke all on function public.%s from public, anon, ...')`.
"""
import re
import unittest
from pathlib import Path

SQL = {p.name: p.read_text(encoding="utf-8") for p in sorted((Path(__file__).resolve().parent.parent / "sql").glob("*.sql"))}
DEFINICION = re.compile(r"create (?:or replace )?function public\.(\w+)\(([^)]*)\)(.*?)\$\$", re.S | re.I)


def definidas():
    """{(archivo, función)} de las funciones SECURITY DEFINER."""
    return {(archivo, m.group(1)) for archivo, texto in SQL.items() for m in DEFINICION.finditer(texto)
            if "security definer" in m.group(3).lower()}


def con_revoke_de_anon(texto):
    """Las funciones a las que este archivo les quita el permiso de anon."""
    nombres = set(re.findall(r"revoke [^;]*?on function public\.(\w+)\([^;]*\banon\b", texto, re.I))
    # Bloques que recorren una lista: foreach f in array array['nombre(args)', …] loop execute format('revoke …anon…')
    for lista, cuerpo in re.findall(r"foreach \w+ in array array\[(.*?)\] loop(.*?)end loop;", texto, re.S | re.I):
        if re.search(r"revoke all on function public\.%s from [^']*\banon\b", cuerpo, re.I):
            nombres |= set(re.findall(r"'(\w+)\(", lista))
    return nombres


class PermisosSqlTest(unittest.TestCase):
    def test_ninguna_security_definer_abierta_a_anon(self):
        abiertas = sorted(f"{archivo}: {nombre}" for archivo, nombre in definidas()
                          if nombre not in con_revoke_de_anon(SQL[archivo]))
        self.assertEqual(abiertas, [], "funciones SECURITY DEFINER sin revoke de anon")

    def test_la_prueba_ve_las_funciones(self):
        # Que el patrón no deje de reconocer definiciones o permisos sin que nadie lo note.
        nombres = {n for _, n in definidas()}
        self.assertGreater(len(nombres), 40)
        self.assertIn("crm_qual_enqueue_trg", nombres)
        self.assertIn("crm_search_get", con_revoke_de_anon(SQL["busquedas_activas.sql"]))   # bloque foreach
        self.assertIn("crm_inventory_search", con_revoke_de_anon(SQL["crm_inventario_correcciones.sql"]))  # explícito

    def test_los_disparadores_con_permiso_quitado(self):
        aplicar = SQL["seguridad_disparadores.sql"]
        for nombre in ("crm_qual_enqueue_trg", "lead_profiles_qualification_history", "inventory_link_trello_trg"):
            self.assertIn(f"revoke all on function public.{nombre}() from public, anon, authenticated;", aplicar)


if __name__ == "__main__":
    unittest.main()
