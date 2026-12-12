"""H-226 B1b live auf PostgreSQL: Rollenmatrix mit minimalen Rechten.

Ablauf wie beim Institut: ``provision_postgres_roles`` Phase ``roles`` als DBA,
Migrator meldet sich als ``<p>_migrator`` an und arbeitet ueber
``options=-c role=<p>_owner`` (niemand loggt sich als Owner ein), danach Phase
``grants``. Geprueft wird jede Rolle positiv und negativ:

* alle Objekte gehoeren ``<p>_owner``; keine Rolle ist Superuser/BYPASSRLS/
  CREATEROLE/CREATEDB; ``PUBLIC`` hat kein Recht an Schema oder Tabellen;
* app/worker: Web-Pruefung gruen, Schreiben ja, ``CREATE TABLE`` nein;
* keine Datenbankrolle fuer Personen: nur owner und runtime (ohne Login),
  migrator, app, worker existieren mit dem Praefix;
* Default-Privileges: eine spaeter vom Migrator angelegte Tabelle ist fuer
  app nutzbar, fuer PUBLIC nicht;
* die Phasen sind idempotent (zweiter Lauf ohne Fehler).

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
from sqlalchemy.engine import make_url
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

import provision_postgres_roles as prov  # noqa: E402
from config import settings  # noqa: E402
from database import _expected_alembic_head  # noqa: E402
from services.server_profile import run_migrator, verify_server_schema  # noqa: E402

SERVER_VALUES = {
    "server_profile": True,
    "process_role": "migrator",
    "db_pool_size": 2,
    "db_max_overflow": 0,
    "db_connect_timeout_seconds": 5,
    "db_statement_timeout_ms": 60000,
    "db_lock_timeout_ms": 10000,
    "db_idle_in_transaction_timeout_ms": 60000,
    "schema_compatible_revisions": "",
    "kek_provider": "local",
    "kek_local_keyring": '{"t1": "AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8="}',
    "kek_current_version": "t1",
}


def _url(base: str, *, user: str, password: str, schema: str, role: str | None = None) -> str:
    options = f"-csearch_path={schema}" + (f" -crole={role}" if role else "")
    url = make_url(base).set(username=user, password=password)
    query = {k: v for k, v in url.query.items() if k != "options"}
    query["options"] = options
    return url.set(query=query).render_as_string(hide_password=False)


def _apply(conn, statements):
    for statement in statements:
        conn.execute(text(statement))


@pytest.fixture()
def matrix(monkeypatch):
    import psycopg  # noqa: F401 -- bei gesetzter URL Pflicht

    assert POSTGRES_URL is not None
    for key, value in SERVER_VALUES.items():
        monkeypatch.setattr(settings, key, value, raising=False)
    token = uuid.uuid4().hex[:10]
    schema, prefix, password = f"h226m_{token}", f"h226m_{token}", f"pw_{token}"
    names = prov.RoleNames.from_prefix(prefix)
    monkeypatch.setattr(settings, "db_rls_trust_role", names.runtime, raising=False)  # H-226 B5d
    admin = create_engine(POSTGRES_URL, future=True)
    engines = []

    def login(role: str, *, as_role: str | None = None):
        eng = create_engine(_url(POSTGRES_URL, user=role, password=password, schema=schema, role=as_role),
                            future=True)
        engines.append(eng)
        return eng

    try:
        with admin.begin() as conn:
            _apply(conn, prov.roles_phase_sql(schema, names))
            for role in names.all():
                if role not in (names.owner, names.runtime):
                    conn.execute(text(f'ALTER ROLE "{role}" PASSWORD \'{password}\''))
        migrator = login(names.migrator, as_role=names.owner)
        migrated = run_migrator(migrator)
        with admin.begin() as conn:
            tables = prov._existing_tables(conn, schema)
            _apply(conn, prov.grants_phase_sql(schema, names, tables))
        monkeypatch.setattr(settings, "process_role", "web")
        yield {"admin": admin, "names": names, "schema": schema, "login": login, "password": password,
               "migrated": migrated, "migrator": migrator, "tables": tables}
    finally:
        for eng in engines:
            eng.dispose()
        with admin.begin() as conn:
            conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
            for role in reversed(names.all()):
                exists = conn.execute(text("SELECT 1 FROM pg_roles WHERE rolname = :r"), {"r": role}).first()
                if exists:
                    conn.execute(text(f'DROP OWNED BY "{role}" CASCADE'))
                    conn.execute(text(f'DROP ROLE "{role}"'))
        admin.dispose()


def _denied(engine, sql: str) -> bool:
    try:
        with engine.begin() as conn:
            conn.execute(text(sql))
    except DBAPIError as exc:
        return getattr(exc.orig, "sqlstate", None) == "42501"  # insufficient_privilege
    return False


def test_migrator_reaches_head_through_owner_role(matrix):
    assert matrix["migrated"] == {"status": "migrated", "revision": _expected_alembic_head()}
    with matrix["migrator"].connect() as conn:
        session_user, current_user = conn.execute(text("SELECT session_user, current_user")).one()
    assert session_user == matrix["names"].migrator
    assert current_user == matrix["names"].owner


def test_every_object_belongs_to_owner_and_no_role_is_privileged(matrix):
    names = matrix["names"]
    with matrix["admin"].connect() as conn:
        owners = set(conn.execute(text(
            "SELECT DISTINCT pg_get_userbyid(c.relowner) FROM pg_class c JOIN pg_namespace n "
            "ON n.oid = c.relnamespace WHERE n.nspname = :s"), {"s": matrix["schema"]}).scalars())
        flags = conn.execute(text(
            "SELECT rolname, rolsuper, rolbypassrls, rolcreaterole, rolcreatedb, rolreplication, rolcanlogin "
            "FROM pg_roles WHERE rolname = ANY(:r)"), {"r": list(names.all())}).all()
    assert owners == {names.owner}
    assert len(flags) == 5
    for name, sup, bypass, createrole, createdb, repl, login in flags:
        assert not (sup or bypass or createrole or createdb or repl), name
        assert login == (name not in (names.owner, names.runtime)), name


def test_public_has_no_privilege(matrix):
    with matrix["admin"].connect() as conn:
        schema_acl = conn.execute(text(
            "SELECT has_schema_privilege('public', :s, 'USAGE') OR has_schema_privilege('public', :s, 'CREATE')"
        ), {"s": matrix["schema"]}).scalar()
        table_grants = conn.execute(text(
            "SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace, "
            "LATERAL aclexplode(coalesce(c.relacl, acldefault('r', c.relowner))) a "
            "WHERE n.nspname = :s AND a.grantee = 0"), {"s": matrix["schema"]}).scalar()
    assert schema_acl is False
    assert table_grants == 0


@pytest.mark.parametrize("which", ["app", "worker"])
def test_app_and_worker_write_but_never_ddl(matrix, which):
    eng = matrix["login"](getattr(matrix["names"], which))
    assert verify_server_schema(eng)
    with eng.connect() as conn:
        assert conn.execute(text("SELECT has_schema_privilege(current_schema(), 'CREATE')")).scalar() is False
        assert conn.execute(text("SELECT has_table_privilege('mandates', 'INSERT')")).scalar() is True
    assert _denied(eng, "CREATE TABLE h226_forbidden (id int)")
    assert _denied(eng, "ALTER TABLE clients DISABLE ROW LEVEL SECURITY")
    assert _denied(eng, "DROP TABLE audit_log")


def test_default_privileges_cover_tables_created_later(matrix):
    with matrix["migrator"].begin() as conn:
        conn.execute(text("CREATE TABLE h226_later (id int primary key)"))
    app = matrix["login"](matrix["names"].app)
    with app.begin() as conn:
        conn.execute(text("INSERT INTO h226_later (id) VALUES (1)"))
    with matrix["admin"].connect() as conn:
        public_select = conn.execute(text(
            "SELECT has_table_privilege('public', :t, 'SELECT')"), {"t": f"{matrix['schema']}.h226_later"}).scalar()
    assert public_select is False


def test_phases_are_idempotent(matrix):
    with matrix["admin"].begin() as conn:
        _apply(conn, prov.roles_phase_sql(matrix["schema"], matrix["names"]))
        _apply(conn, prov.grants_phase_sql(matrix["schema"], matrix["names"], matrix["tables"]))


def test_migrator_without_owner_role_is_refused(matrix):
    from services.server_profile import SERVER_MIGRATOR_NOT_SCHEMA_OWNER, ServerProfileError

    plain = matrix["login"](matrix["names"].migrator)  # ohne -c role=<owner>
    with pytest.raises(ServerProfileError) as exc:
        run_migrator(plain)
    assert exc.value.reason_code == SERVER_MIGRATOR_NOT_SCHEMA_OWNER


def test_superuser_migrator_login_is_refused_in_hardened_env(matrix):
    from services.server_profile import (
        SERVER_MIGRATOR_SUPERUSER_LOGIN,
        ServerProfileError,
        check_migrator_identity,
    )

    with matrix["admin"].connect() as conn:
        if not conn.execute(text("SELECT rolsuper FROM pg_roles WHERE rolname = current_user")).scalar():
            pytest.skip("Testverbindung ist kein Superuser")
    with pytest.raises(ServerProfileError) as exc:
        check_migrator_identity(matrix["admin"], hardened=True)
    assert exc.value.reason_code == SERVER_MIGRATOR_SUPERUSER_LOGIN
    # Die echte Migrator-Rolle besteht dieselbe Pruefung auch gehaertet.
    check_migrator_identity(matrix["migrator"], hardened=True)


@pytest.mark.parametrize("which", ["app", "worker"])
def test_runtime_roles_are_not_owner_nosuperuser_nobypassrls(matrix, which):
    """AC-21: Laufzeitrollen sind NOSUPERUSER und NOBYPASSRLS, besitzen kein
    Objekt (not owner) und sind auch nicht Mitglied der Owner-Rolle -- sonst
    erreichten sie ueber SET ROLE den DDL-Pfad und koennten RLS umschreiben."""
    role = getattr(matrix["names"], which)
    with matrix["admin"].connect() as conn:
        sup, bypass = conn.execute(text(
            "SELECT rolsuper, rolbypassrls FROM pg_roles WHERE rolname = :r"), {"r": role}).one()
        owned = conn.execute(text(
            "SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname = :s AND pg_get_userbyid(c.relowner) = :r"), {"s": matrix["schema"], "r": role}).scalar()
        member_of_owner = conn.execute(text("SELECT pg_has_role(:r, :o, 'MEMBER')"),
                                       {"r": role, "o": matrix["names"].owner}).scalar()
    assert (sup, bypass, owned, member_of_owner) == (False, False, 0, False)


def test_no_database_role_for_persons(matrix):
    """AC-27/AC-57: mit dem Praefix existieren nur die vier Prozessrollen und
    die Vertrauensrolle (B5d, ohne Login); die einzigen Anmelderollen sind
    migrator, app und worker."""
    prefix = matrix["names"].owner.rsplit("_", 1)[0]
    with matrix["admin"].connect() as conn:
        rows = conn.execute(text(
            "SELECT rolname, rolcanlogin FROM pg_roles WHERE rolname LIKE :p ORDER BY rolname"),
            {"p": prefix + "\_%"}).all()
    names = matrix["names"]
    assert dict(rows) == {names.app: True, names.migrator: True, names.owner: False, names.worker: True,
                          names.runtime: False}
