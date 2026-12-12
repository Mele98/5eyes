"""H-226 B5d live auf PostgreSQL (AC-65): RLS-Sitzungsvariablen wirken nur fuer Ares-Prozesse.

Ablauf wie beim Institut (Rollenmatrix ``provision_postgres_roles``, Migrator
ueber ``-c role=<p>_owner``, keine Superuser-Anmeldung der Prozesse). Belegt:

* eine vom Institut spaeter angelegte, voll berechtigte Datenbankrolle ohne
  Mitgliedschaft in ``<p>_runtime`` sieht und schreibt unter RLS nichts --
  auch wenn sie ``app.tenant_id`` oder ``app.rls_bypass`` selbst setzt; die
  App-Rolle mit denselben Variablen sieht die Zeile;
* eigener Suchpfad mit gefaelschtem ``pg_has_role`` bzw. gleichnamiger
  Vertrauensfunktion hilft nicht (Policies binden die Funktion per OID, die
  Funktion hat einen festen Suchpfad und ruft ``pg_catalog`` qualifiziert);
* Web/Worker starten nicht, wenn die Funktion ungebunden oder an eine andere
  Rolle gebunden ist oder die eigene Rolle nicht Mitglied ist;
* der Migrator verweigert eine fehlende Vertrauensrolle und eine, der er
  selbst nicht angehoert (sonst sperrte er sich fuer seine Bypass-Schritte aus);
* die Pruefung laeuft als InitPlan einmal je Abfrage, nicht je Zeile.

Uebersprungen ohne ``POSTGRES_TEST_DATABASE_URL``; im CI-Job ``postgres-rls``
Pflicht.
"""
from __future__ import annotations

import os
import sys
import uuid
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError

POSTGRES_URL = os.getenv("POSTGRES_TEST_DATABASE_URL")

pytestmark = pytest.mark.skipif(
    not POSTGRES_URL,
    reason="POSTGRES_TEST_DATABASE_URL nicht gesetzt; ohne echtes Postgres nicht pruefbar",
)

BACKEND_ROOT = Path(__file__).resolve().parents[1]
for _path in (str(BACKEND_ROOT), str(BACKEND_ROOT / "tests"), str(BACKEND_ROOT / "scripts")):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from config import settings  # noqa: E402
from services.postgres_rls import TRUST_FUNCTION, trust_function_sql  # noqa: E402
from services.server_profile import ServerProfileError, run_migrator, verify_server_schema  # noqa: E402
from tests.test_postgres_h226_b1b_role_matrix_live import _url, matrix  # noqa: E402,F401
from tests.test_tenant_database_boundary import _raw_insert  # noqa: E402

NOW = "2026-12-07T12:00:00.000Z"


@pytest.fixture()
def trust(matrix):  # noqa: F811
    """Zwei Firmen und ein Benutzer je Firma (als Migrator mit Bypass angelegt),
    dazu eine fremde, voll berechtigte Anmelderolle ohne Vertrauensmitgliedschaft."""
    names, schema = matrix["names"], matrix["schema"]
    rogue = f"{names.owner.rsplit('_', 1)[0]}_rogue"
    with matrix["migrator"].begin() as conn:
        conn.execute(text("SELECT set_config('app.rls_bypass', 'on', true)"))
        for tid in ("t-a", "t-b"):
            _raw_insert(conn, "tenants", id=tid, display_name=tid, slug=tid)
            _raw_insert(conn, "users", id=f"u-{tid}", username=f"u-{tid}", tenant_id=tid, role="advisor")
    with matrix["admin"].begin() as conn:
        conn.execute(text(f'CREATE ROLE "{rogue}" LOGIN NOSUPERUSER NOBYPASSRLS PASSWORD \'{matrix["password"]}\''))
        conn.execute(text(f'GRANT USAGE ON SCHEMA "{schema}" TO "{rogue}"'))
        conn.execute(text(f'GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA "{schema}" TO "{rogue}"'))
        conn.execute(text(f'GRANT EXECUTE ON ALL FUNCTIONS IN SCHEMA "{schema}" TO "{rogue}"'))
        conn.execute(text(f'CREATE SCHEMA "{rogue}_s" AUTHORIZATION "{rogue}"'))
    try:
        yield {**matrix, "rogue": rogue, "rogue_engine": matrix["login"](rogue)}
    finally:
        with matrix["admin"].begin() as conn:
            conn.execute(text(f'DROP SCHEMA IF EXISTS "{rogue}_s" CASCADE'))
            conn.execute(text(f'DROP OWNED BY "{rogue}" CASCADE'))
            conn.execute(text(f'DROP ROLE IF EXISTS "{rogue}"'))


def _count_users(engine, *, tenant=None, bypass=False, search_path=None) -> int:
    with engine.begin() as conn:
        schema = conn.execute(text("SELECT current_schema()")).scalar()
        if search_path:
            conn.execute(text(f"SET LOCAL search_path = {search_path}"))
        if tenant:
            conn.execute(text("SELECT set_config('app.tenant_id', :t, true)"), {"t": tenant})
        if bypass:
            conn.execute(text("SELECT set_config('app.rls_bypass', 'on', true)"))
        return conn.execute(text(f'SELECT count(*) FROM "{schema}".users')).scalar()


def test_trust_function_is_bound_to_the_runtime_role(trust):
    with trust["admin"].connect() as conn:
        row = conn.execute(text(
            "SELECT p.prosrc, p.prosecdef, p.proconfig::text, pg_get_userbyid(p.proowner) FROM pg_proc p "
            "JOIN pg_namespace n ON n.oid = p.pronamespace WHERE n.nspname = :s AND p.proname = :f"),
            {"s": trust["schema"], "f": TRUST_FUNCTION}).one()
    assert row[0].strip() == f"SELECT pg_catalog.pg_has_role(current_user, '{trust['names'].runtime}', 'MEMBER')"
    assert row[1] is False and "search_path=pg_catalog, pg_temp" in row[2] and row[3] == trust["names"].owner


@pytest.mark.parametrize("which", ["app", "worker"])
def test_ares_processes_see_their_tenant_and_bypass(trust, which):
    engine = trust["login"](getattr(trust["names"], which))
    assert _count_users(engine, tenant="t-a") == 1
    assert _count_users(engine, bypass=True) == 2
    assert _count_users(engine) == 0


def test_foreign_role_setting_the_session_variables_sees_and_writes_nothing(trust):
    rogue = trust["rogue_engine"]
    assert _count_users(rogue, tenant="t-a") == 0
    assert _count_users(rogue, bypass=True) == 0
    assert _count_users(rogue, tenant="t-a", bypass=True) == 0
    with pytest.raises(DBAPIError) as exc:
        with rogue.begin() as conn:
            conn.execute(text("SELECT set_config('app.rls_bypass', 'on', true)"))
            conn.execute(text("SELECT set_config('app.tenant_id', 't-a', true)"))
            conn.execute(text("INSERT INTO users (id, tenant_id, username, password_hash, full_name, role, "
                              "is_active, created_at, updated_at) VALUES ('x', 't-a', 'x', 'x', 'x', 'admin', 1, "
                              ":n, :n)"), {"n": NOW})
    assert "row-level security" in str(exc.value)
    with rogue.begin() as conn:
        conn.execute(text("SELECT set_config('app.rls_bypass', 'on', true)"))
        changed = conn.execute(text("UPDATE users SET full_name = 'gekapert'")).rowcount
        deleted = conn.execute(text("DELETE FROM users")).rowcount
    assert (changed, deleted) == (0, 0)
    assert _count_users(trust["login"](trust["names"].app), bypass=True) == 2


def test_own_search_path_with_forged_functions_does_not_help(trust):
    rogue, forged = trust["rogue_engine"], f'"{trust["rogue"]}_s"'
    with rogue.begin() as conn:
        conn.execute(text(f"CREATE FUNCTION {forged}.pg_has_role(name, text, text) RETURNS boolean "
                          "LANGUAGE sql AS 'SELECT true'"))
        conn.execute(text(f"CREATE FUNCTION {forged}.{TRUST_FUNCTION}() RETURNS boolean "
                          "LANGUAGE sql AS 'SELECT true'"))
    path = f'{forged}, "{trust["schema"]}", pg_catalog'
    assert _count_users(rogue, bypass=True, search_path=path) == 0
    assert _count_users(rogue, tenant="t-a", search_path=path) == 0


def test_the_check_runs_once_per_query_as_initplan(trust):
    with trust["login"](trust["names"].app).begin() as conn:
        conn.execute(text("SELECT set_config('app.tenant_id', 't-a', true)"))
        plan = "\n".join(r[0] for r in conn.execute(text("EXPLAIN SELECT * FROM users")))
    assert "InitPlan 1" in plan and "InitPlan 2" not in plan and "Filter: ($0 AND" in plan, plan


def _rebind(trust, role):
    with trust["migrator"].begin() as conn:
        conn.execute(text(trust_function_sql(role)))


def test_web_refuses_an_unbound_or_foreign_bound_function(trust, monkeypatch):
    app = trust["login"](trust["names"].app)
    for role in (None, trust["rogue"]):
        _rebind(trust, role)
        with pytest.raises(ServerProfileError) as exc:
            verify_server_schema(app)
        assert exc.value.reason_code == "SERVER_RLS_TRUST_UNBOUND"
    _rebind(trust, trust["names"].runtime)
    assert verify_server_schema(app)
    monkeypatch.setattr(settings, "db_rls_trust_role", trust["rogue"], raising=False)
    with pytest.raises(ServerProfileError) as exc:  # Konfiguration weicht von der Bindung ab
        verify_server_schema(app)
    assert exc.value.reason_code == "SERVER_RLS_TRUST_UNBOUND"


def test_web_refuses_a_process_role_outside_the_trust_role(trust):
    with pytest.raises(ServerProfileError) as exc:
        verify_server_schema(trust["rogue_engine"])
    assert exc.value.reason_code == "SERVER_RLS_TRUST_NOT_GRANTED"


def test_migrator_refuses_a_missing_or_foreign_trust_role(trust, monkeypatch):
    monkeypatch.setattr(settings, "process_role", "migrator")
    monkeypatch.setattr(settings, "db_rls_trust_role", f"fehlt_{uuid.uuid4().hex[:6]}", raising=False)
    with pytest.raises(ServerProfileError) as exc:
        run_migrator(trust["migrator"])
    assert exc.value.reason_code == "RLS_TRUST_ROLE_MISSING"
    monkeypatch.setattr(settings, "db_rls_trust_role", trust["rogue"], raising=False)
    with pytest.raises(ServerProfileError) as exc:  # Owner ist nicht Mitglied
        run_migrator(trust["migrator"])
    assert exc.value.reason_code == "RLS_TRUST_ROLE_NOT_GRANTED"
    monkeypatch.setattr(settings, "db_rls_trust_role", trust["names"].runtime, raising=False)
    assert run_migrator(trust["migrator"])["status"] == "migrated"  # idempotent, Bindung bleibt
    assert verify_server_schema(trust["login"](trust["names"].app))


def test_policies_carry_the_trust_check_everywhere(trust):
    with trust["admin"].connect() as conn:
        rows = conn.execute(text("SELECT tablename, policyname, coalesce(qual, '') || coalesce(with_check, '') "
                                 "FROM pg_policies WHERE schemaname = :s"), {"s": trust["schema"]}).all()
    assert rows and all(TRUST_FUNCTION in predicate for _t, _p, predicate in rows), \
        [(t, p) for t, p, predicate in rows if TRUST_FUNCTION not in predicate]


def test_unprovisioned_url_of_the_rogue_is_a_real_login(trust):
    """Positivkontrolle: die fremde Rolle kann sich anmelden und Tabellen ohne
    RLS lesen -- die Sperre oben stammt aus der Vertrauenspruefung, nicht aus
    fehlenden Rechten."""
    engine = create_engine(_url(POSTGRES_URL, user=trust["rogue"], password=trust["password"],
                                schema=trust["schema"]), future=True)
    try:
        with engine.connect() as conn:
            assert conn.execute(text("SELECT count(*) FROM tenants WHERE id IN ('t-a', 't-b')")).scalar() == 2
            assert conn.execute(text("SELECT current_user")).scalar() == trust["rogue"]
    finally:
        engine.dispose()


def test_web_refuses_without_configured_trust_role(trust, monkeypatch):
    monkeypatch.setattr(settings, "db_rls_trust_role", None, raising=False)
    with pytest.raises(ServerProfileError) as exc:
        verify_server_schema(trust["login"](trust["names"].app))
    assert exc.value.reason_code == "RLS_TRUST_ROLE_MISSING"


def test_migrator_refuses_before_any_schema_change(trust, monkeypatch):
    """Die Vorpruefung laeuft vor Alembic: bei fehlender Rolle wird init_db
    (Alembic, Backfills, Policies) gar nicht erst aufgerufen."""
    from services import server_profile

    calls = []
    monkeypatch.setattr(server_profile, "init_db", lambda engine: calls.append(engine))
    monkeypatch.setattr(settings, "process_role", "migrator")
    monkeypatch.setattr(settings, "db_rls_trust_role", f"fehlt_{uuid.uuid4().hex[:6]}", raising=False)
    with pytest.raises(ServerProfileError) as exc:
        run_migrator(trust["migrator"])
    assert exc.value.reason_code == "RLS_TRUST_ROLE_MISSING" and calls == []
