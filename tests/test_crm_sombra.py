"""Pestaña «Sombra» del CRM (sql/crm_sombra_revision.sql y crm/index.html): revisar al agente IA al lado de la v1.

Las funciones de SQL se prueban de verdad en un PostgreSQL local vacío (tests/sql/crm_sombra_revision_pruebas.sql)
cuando hay uno instalado, como en los runners de GitHub; si no, esa prueba se salta. Lo demás es estático.
"""
import glob
import os
import re
import shutil
import socket
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SQL = (ROOT / "sql" / "crm_sombra_revision.sql").read_text(encoding="utf-8")
SOMBRA = (ROOT / "sql" / "agente_sombra.sql").read_text(encoding="utf-8")
CRM = (ROOT / "crm" / "index.html").read_text(encoding="utf-8")


def funcion(nombre):
    m = re.search(rf"create or replace function public\.{nombre}\((.*?)\)\s*returns.*?end \$\$;", SQL, re.S)
    assert m, nombre
    return m.group(0), re.findall(r"\b(p_\w+)\b", m.group(1))


class EstaticoTest(unittest.TestCase):
    def test_solo_el_administrador_y_sin_anon(self):
        for nombre in ("crm_shadow_list", "crm_shadow_review"):
            cuerpo, _ = funcion(nombre)
            self.assertIn("security definer set search_path = ''", cuerpo)
            self.assertIn("if not public.crm_is_admin() then raise exception 'Solo el administrador'", cuerpo)
            self.assertRegex(SQL, rf"revoke all on function public\.{nombre}\([^)]*\) from public, anon;")
            self.assertRegex(SQL, rf"grant execute on function public\.{nombre}\([^)]*\) to authenticated;")
        self.assertNotRegex(SQL, r"grant\s+(select|all|update)[^;]*agente_sombra[^;]*to\s+(anon|authenticated)")

    def test_solo_cambia_las_columnas_de_revision(self):
        cuerpo, _ = funcion("crm_shadow_review")
        sets = re.search(r"update public\.agente_sombra\s+set(.*?)\s+where", cuerpo, re.S).group(1)
        self.assertEqual(set(re.findall(r"^\s*(\w+) =", sets, re.M)), {"revision", "revision_nota", "revisado_por"})
        self.assertNotRegex(SQL, r"(?i)\b(delete|truncate|insert)\b")

    def test_las_revisiones_son_las_de_la_tabla(self):
        permitidas = re.search(r"revision text check \(revision in \(([^)]*)\)\)", SOMBRA).group(1)
        cuerpo, _ = funcion("crm_shadow_review")
        self.assertIn(f"not in ({permitidas})", cuerpo)
        botones = re.search(r"const SH_REV = \[(.*?)\];", CRM, re.S).group(1)
        self.assertEqual(re.findall(r'\["(\w+)"', botones), re.findall(r"'(\w+)'", permitidas))

    def test_el_crm_llama_con_los_parametros_del_sql(self):
        for nombre in ("crm_shadow_list", "crm_shadow_review"):
            _, parametros = funcion(nombre)
            llamada = re.search(rf'sb\.rpc\("{nombre}", \{{(.*?)\}}\)', CRM, re.S)
            self.assertIsNotNone(llamada, nombre)
            self.assertEqual(re.findall(r"(p_\w+):", llamada.group(1)), parametros)

    def test_la_pestana_solo_la_ve_el_administrador(self):
        self.assertRegex(CRM, r'<button role="tab" data-view="shadow"[^>]*id="tabShadow" class="hidden">')
        self.assertIn('$("tabShadow").classList.toggle("hidden", S.me.role !== "admin");', CRM)

    def test_cada_pestana_tiene_su_vista(self):
        pestanas = re.findall(r'<button role="tab" data-view="(\w+)"', CRM)
        lista = re.search(r'\[((?:"\w+",?)+)\]\.forEach\(v => \$\("view-"\+v\)', CRM).group(1)
        self.assertEqual(re.findall(r'"(\w+)"', lista), pestanas)
        for pestana in pestanas:
            self.assertIn(f'<div id="view-{pestana}"', CRM)

    def test_lo_que_viene_de_la_base_se_escapa(self):
        tarjeta = re.search(r"function shadowCard\(t\)\{(.*?)\n\}", CRM, re.S).group(1)
        barra = re.search(r"function shadowReviewBar\(t\)\{(.*?)\n\}", CRM, re.S).group(1)
        for codigo in (tarjeta, barra):
            for expresion in re.findall(r"\$\{([^{}]*(?:\{[^{}]*\}[^{}]*)*)\}", codigo):
                if re.search(r"\b(t|m|a|g)\.\w+", expresion) and "esc(" not in expresion and "?" not in expresion \
                        and not re.fullmatch(r"\s*\w+\s*", expresion):
                    self.fail(f"sin esc(): ${{{expresion}}}")


def _postgres():
    """La carpeta de initdb, psql y pg_ctl, o None."""
    for initdb in sorted(glob.glob("/usr/lib/postgresql/*/bin/initdb"), reverse=True) + [shutil.which("initdb") or ""]:
        carpeta = os.path.dirname(initdb)
        if initdb and all(os.path.exists(os.path.join(carpeta, p)) for p in ("initdb", "pg_ctl", "postgres")):
            return carpeta
    return None


@unittest.skipUnless(_postgres(), "sin PostgreSQL local")
@unittest.skipIf(os.environ.get("CONVERSACION_IA", "") or os.environ.get("AGENTE_IA", "off") not in ("", "off"),
                 "no depende de los interruptores: corre una vez, en la primera combinación de la batería")
class SqlTest(unittest.TestCase):
    def setUp(self):
        bin_ = _postgres()
        psql = os.path.join(bin_, "psql") if os.path.exists(os.path.join(bin_, "psql")) else shutil.which("psql")
        if not psql:
            self.skipTest("sin psql")
        # initdb no corre como root: en ese caso, como el usuario postgres (los .sql van por la entrada estándar).
        self.como = []
        if os.geteuid() == 0:
            if not shutil.which("runuser"):
                self.skipTest("root sin runuser")
            self.como = ["runuser", "-u", "postgres", "--"]
        self.dir = tempfile.mkdtemp(prefix="pg-crm-")
        if self.como:
            shutil.chown(self.dir, "postgres")
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            self.port = str(s.getsockname()[1])
        self.bin, self.psql = bin_, psql
        datos = os.path.join(self.dir, "datos")
        self._run([os.path.join(bin_, "initdb"), "-D", datos, "-A", "trust", "-U", "postgres"])
        self._run([os.path.join(bin_, "pg_ctl"), "-D", datos, "-w", "-l", os.path.join(self.dir, "log"),
                   "-o", f"-k {self.dir} -p {self.port} -c listen_addresses=", "start"])
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.addCleanup(self._run, [os.path.join(bin_, "pg_ctl"), "-D", datos, "-m", "fast", "stop"])

    def _run(self, comando, entrada=None):
        r = subprocess.run(self.como + comando, input=entrada, capture_output=True, text=True, timeout=120)
        if r.returncode:
            raise AssertionError(f"{comando[0]} falló:\n{r.stdout}\n{r.stderr}")
        return r.stdout

    def sql(self, texto):
        return self._run([self.psql, "-h", self.dir, "-p", self.port, "-U", "postgres", "-d", "postgres",
                          "-v", "ON_ERROR_STOP=1", "-q", "-At"], entrada=texto)

    def test_funciones_en_postgres(self):
        tabla = re.search(r"-- ============ Turnos ============\n(.*?)-- ============ Cola", SOMBRA, re.S).group(1)
        self.sql((ROOT / "tests" / "sql" / "crm_base.sql").read_text(encoding="utf-8"))
        self.sql(tabla)
        self.sql(SQL)
        self.sql(SQL)   # idempotente
        salida = self.sql((ROOT / "tests" / "sql" / "crm_sombra_revision_pruebas.sql").read_text(encoding="utf-8"))
        self.assertIn("TODAS LAS PRUEBAS PASARON", salida)


if __name__ == "__main__":
    unittest.main()
