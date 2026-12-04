"""H-222 (PostgreSQL-Ende-zu-Ende-Lauf): App-Start mit der vorgeschriebenen Rolle.

``_assert_rls_effective_role`` verlangt fuer staging/production eine Rolle
NOSUPERUSER, NOBYPASSRLS, **nicht Tabellen-Owner**. Der Start fuehrte aber bei
jedem Boot DDL aus (``ALTER TABLE ... ENABLE ROW LEVEL SECURITY``,
``SET NOT NULL``) -- mit dieser Rolle startete Ares nie. Jetzt:

* Owner richtet ein (unveraendert);
* App-Rolle prueft nur: vollstaendig eingerichtet -> kein DDL, Start geht;
* fehlt etwas (Policy entfernt, NOT NULL fehlt) -> typisiert
  ``PostgresSchemaNotProvisioned`` statt halb eingerichtetem Betrieb.

Uebersprungen ohne ``POSTGRES_TEST_DATABASE_URL`` (CI-Job ``postgres-rls``).
"""
from __future__ import annotations

import os
import sys
import uuid
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

POSTGRES_URL = os.getenv("POSTGRES_TEST_DATABASE_URL")

pytestmark = pytest.mark.skipif(
    not POSTGRES_URL,
    reason="POSTGRES_TEST_DATABASE_URL nicht gesetzt; ohne echtes Postgres nicht pruefbar",
)

BACKEND_ROOT = Path(__file__).resolve().parents[1]
for _path in (str(BACKEND_ROOT), str(BACKEND_ROOT / "tests")):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from services.postgres_rls import (  # noqa: E402
    PostgresSchemaNotProvisioned,
    ensure_postgres_rls_policies,
    ensure_postgres_tenant_not_null,
)
from tests.test_postgres_mandate_evidence_tenant_boundary_live import _alembic_cfg, _qi, _scoped_url  # noqa: E402

NOT_NULL_TABLES = ("users", "clients", "mandates", "protocol_bausteine")


@pytest.fixture()
def provisioned():
    import psycopg  # noqa: F401 -- bei gesetzter URL Pflicht
    from alembic import command

    assert POSTGRES_URL is not None
    token = uuid.uuid4().hex[:10]
    schema, role, password = f"h222_{token}", f"h222_app_{token}", f"pw_{token}"
    admin = create_engine(POSTGRES_URL, future=True)
    with admin.begin() as conn:
        conn.execute(text(f"CREATE SCHEMA {_qi(schema)}"))
    scoped = _scoped_url(POSTGRES_URL, schema)
    owner = create_engine(scoped, future=True)
    app = None
    try:
        command.upgrade(_alembic_cfg(scoped), "head")
        ensure_postgres_tenant_not_null(owner, table_names=NOT_NULL_TABLES)
        ensure_postgres_rls_policies(owner)
        with owner.begin() as conn:
            conn.execute(text(f"CREATE ROLE {_qi(role)} LOGIN NOSUPERUSER NOBYPASSRLS PASSWORD '{password}'"))
            conn.execute(text(f"GRANT USAGE ON SCHEMA {_qi(schema)} TO {_qi(role)}"))
            conn.execute(text(f"GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA {_qi(schema)} TO {_qi(role)}"))
        app = create_engine(
            make_url(scoped).set(username=role, password=password).render_as_string(hide_password=False), future=True)
        yield owner, app
    finally:
        if app is not None:
            app.dispose()
        owner.dispose()
        with admin.begin() as conn:
            conn.execute(text(f"DROP SCHEMA IF EXISTS {_qi(schema)} CASCADE"))
            conn.execute(text(f"DROP ROLE IF EXISTS {_qi(role)}"))
        admin.dispose()


def _ddl_count(engine, call) -> int:
    from sqlalchemy import event

    seen = []

    def hook(_conn, _cursor, statement, *_rest):
        # Die Praedikat-Probe auf einer TEMP-Tabelle (pg_temp.ares_rls_probe) ist kein
        # Eingriff ins Schema; jede andere Struktur-Anweisung zaehlt.
        if statement.lstrip().upper().startswith(("ALTER", "CREATE", "DROP")) and "ares_rls_probe" not in statement:
            seen.append(statement)

    event.listen(engine, "before_cursor_execute", hook)
    try:
        call()
    finally:
        event.remove(engine, "before_cursor_execute", hook)
    return len(seen)


def test_app_role_boot_steps_run_without_ddl_when_provisioned(provisioned):
    _owner, app = provisioned
    assert _ddl_count(app, lambda: ensure_postgres_tenant_not_null(app, table_names=NOT_NULL_TABLES)) == 0
    assert _ddl_count(app, lambda: ensure_postgres_rls_policies(app)) == 0


def test_owner_still_applies_policies(provisioned):
    owner, _app = provisioned
    assert _ddl_count(owner, lambda: ensure_postgres_rls_policies(owner, table_names=("clients",))) > 0


def test_missing_policy_fails_closed_for_app_role(provisioned):
    owner, app = provisioned
    with owner.begin() as conn:
        conn.execute(text("DROP POLICY tenant_isolation ON clients"))
    with pytest.raises(PostgresSchemaNotProvisioned, match="clients"):
        ensure_postgres_rls_policies(app)


def test_rls_not_forced_fails_closed_for_app_role(provisioned):
    owner, app = provisioned
    with owner.begin() as conn:
        conn.execute(text("ALTER TABLE mandates NO FORCE ROW LEVEL SECURITY"))
    with pytest.raises(PostgresSchemaNotProvisioned, match="mandates"):
        ensure_postgres_rls_policies(app)


def test_missing_not_null_fails_closed_for_app_role(provisioned):
    owner, app = provisioned
    with owner.begin() as conn:
        conn.execute(text("ALTER TABLE protocol_bausteine ALTER COLUMN tenant_id DROP NOT NULL"))
    with pytest.raises(PostgresSchemaNotProvisioned, match="protocol_bausteine"):
        ensure_postgres_tenant_not_null(app, table_names=NOT_NULL_TABLES)


def test_weakened_policy_with_same_name_fails_closed(provisioned):
    """Ersatzpruefung H-222 P2: gleicher Name, erwaehnt beide GUCs, laesst aber alles
    durch -- vorher akzeptiert, jetzt exakter Praedikat-Vergleich."""
    owner, app = provisioned
    with owner.begin() as conn:
        conn.execute(text("DROP POLICY tenant_isolation ON clients"))
        conn.execute(text(
            "CREATE POLICY tenant_isolation ON clients "
            "USING (true OR current_setting('app.tenant_id', true) = current_setting('app.rls_bypass', true)) "
            "WITH CHECK (true OR current_setting('app.tenant_id', true) = current_setting('app.rls_bypass', true))"
        ))
    with pytest.raises(PostgresSchemaNotProvisioned, match="clients"):
        ensure_postgres_rls_policies(app)


def test_reference_table_with_restrictive_or_role_bound_policy_fails_closed(provisioned):
    owner, app = provisioned
    with owner.begin() as conn:
        conn.execute(text("ALTER POLICY tenant_reference_select ON products TO CURRENT_USER"))
    with pytest.raises(PostgresSchemaNotProvisioned, match="products"):
        ensure_postgres_rls_policies(app)


def test_seed_columns_are_bigint_after_migration(provisioned):
    """H-222: Optimierungs-Seeds (~1.8e18) passen nach ``alembic upgrade head`` in
    PostgreSQL (vorher integer = 32 Bit -> NumericValueOutOfRange)."""
    owner, _app = provisioned
    with owner.connect() as conn:
        types = dict(conn.execute(text(
            "SELECT table_name || '.' || column_name, data_type FROM information_schema.columns "
            "WHERE table_schema = current_schema() AND column_name IN ('seed', 'validation_seed', 'optimization_seed')"
        )).all())
    assert types == {
        "optimizer_runs.seed": "bigint",
        "optimizer_runs.validation_seed": "bigint",
        "target_allocations.optimization_seed": "bigint",
    }
