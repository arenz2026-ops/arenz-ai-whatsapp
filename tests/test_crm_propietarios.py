"""Embudo de propietarios del CRM (sql/crm_propietarios.sql y crm/index.html), aparte del de compradores.

El SQL se prueba en un PostgreSQL local vacío cuando hay uno instalado (como en tests/test_crm_sombra.py)."""
import re
import unittest
from pathlib import Path

from tests import test_crm_sombra as pg

ROOT = Path(__file__).resolve().parent.parent
SQL = (ROOT / "sql" / "crm_propietarios.sql").read_text(encoding="utf-8")
CRM = (ROOT / "crm" / "index.html").read_text(encoding="utf-8")
BASE = """
alter table public.crm_leads add column stage_code text, add column is_test boolean not null default false, add column opted_out boolean not null default false;
create table public.crm_stages (code text primary key, is_closed boolean not null);
insert into public.crm_stages values ('calificado', false), ('cerrado_perdido', true);
create table public.crm_search_settings (id int primary key, usd_rate numeric);
insert into public.crm_search_settings values (1, 3.45);
create table public.crm_active_searches (id uuid primary key default gen_random_uuid(), lead_id uuid, status text, operation text,
  property_type text, district_keys text[], bedrooms int, budget_max numeric, currency text, payment_method text, parking_required boolean);
create table public.crm_tasks (id uuid primary key default gen_random_uuid(), lead_id uuid not null references public.crm_leads(id),
  assigned_to uuid, title text not null, detail text, due_at timestamptz, done_at timestamptz, created_by uuid, created_at timestamptz not null default now());
grant select, insert, update, delete on public.crm_tasks to authenticated;
create function public.crm_norm_district(p text) returns text language sql immutable as $$ select nullif(lower(trim(p)), '') $$;
create function public.crm_norm_ptype(p text) returns text language sql immutable as $$
  select case lower(trim(p)) when 'apartment' then 'departamento' else lower(trim(p)) end $$;
"""


class EstaticoTest(unittest.TestCase):
    def test_no_toca_a_los_compradores(self):
        sin_comentarios = re.sub(r"--.*", "", SQL)
        self.assertNotRegex(sin_comentarios, r"(?i)(update|insert into|delete from|alter table|drop table)\s+(if exists\s+)?public\.crm_(leads|stages|notes|active_searches|search_settings)\b")

    def test_tareas_y_calendario_reconocen_al_propietario(self):
        self.assertIn('x.owner_id ? "own:" + x.owner_id', CRM)
        self.assertIn('if (String(id).startsWith("own:")) return openOwner(', CRM)

    def test_la_barra_horizontal_se_ve_al_entrar(self):
        self.assertRegex(CRM, r'id="ownBoard"></div>\s*<div class="board-bar hidden" id="ownBar"')
        self.assertIn('["ownBoard","ownBar"]', CRM)
        self.assertIn("syncBoardBar();", re.search(r"function renderOwners\(\)\{(.*?)\n\}", CRM, re.S).group(1))

    def test_los_mensajes_no_llevan_la_palabra_vetada(self):
        bloque = re.search(r"const OWN_MSG = \{(.*?)\n\};", CRM, re.S).group(1)
        self.assertNotRegex(bloque, r"(?i)precalific")


@unittest.skipUnless(pg._postgres(), "sin PostgreSQL local")
class SqlTest(pg.SqlTest):
    def test_funciones_en_postgres(self):
        self.sql((ROOT / "tests" / "sql" / "crm_base.sql").read_text(encoding="utf-8"))
        self.sql(BASE)
        self.sql(SQL)
        self.sql(SQL)   # idempotente
        salida = self.sql((ROOT / "tests" / "sql" / "crm_propietarios_pruebas.sql").read_text(encoding="utf-8"))
        self.assertIn("TODAS LAS PRUEBAS PASARON", salida)


if __name__ == "__main__":
    unittest.main()
