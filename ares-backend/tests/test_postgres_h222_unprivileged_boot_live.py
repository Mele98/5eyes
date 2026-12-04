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


# ── Codex H-220 C-H220-RLS-01: Mitgliedschaft in der Owner-Rolle ─────────────

@pytest.fixture()
def owner_role_member(provisioned, monkeypatch):
    """Tabellen gehoeren einer eigenen Owner-Rolle (NOSUPERUSER, NOBYPASSRLS);
    die App-Rolle wird Mitglied dieser Rolle (gefaehrliche Fehlkonfiguration)."""
    from config import settings

    owner, app = provisioned
    token = uuid.uuid4().hex[:8]
    owner_role = f"h222_own_{token}"
    app_role = make_url(str(app.url)).username
    with owner.begin() as conn:
        conn.execute(text(f"CREATE ROLE {_qi(owner_role)} NOLOGIN NOSUPERUSER NOBYPASSRLS"))
        for (table,) in conn.execute(text(
            "SELECT tablename FROM pg_tables WHERE schemaname = current_schema()"
        )).all():
            conn.execute(text(f"ALTER TABLE {_qi(table)} OWNER TO {_qi(owner_role)}"))
        conn.execute(text(f"GRANT {_qi(owner_role)} TO {_qi(app_role)}"))
    monkeypatch.setattr(settings, "app_env", "production", raising=False)
    try:
        yield owner, app, owner_role, app_role
    finally:
        with owner.begin() as conn:
            conn.execute(text(f"REVOKE {_qi(owner_role)} FROM {_qi(app_role)}"))
            for (table,) in conn.execute(text(
                "SELECT tablename FROM pg_tables WHERE schemaname = current_schema()"
            )).all():
                conn.execute(text(f"ALTER TABLE {_qi(table)} OWNER TO CURRENT_USER"))
            conn.execute(text(f"DROP ROLE IF EXISTS {_qi(owner_role)}"))


def _clients_policy(owner) -> tuple:
    with owner.connect() as conn:
        return conn.execute(text(
            "SELECT qual, with_check FROM pg_policies WHERE schemaname = current_schema() "
            "AND tablename = 'clients' AND policyname = 'tenant_isolation'"
        )).one()


def test_owner_role_member_is_rejected_before_any_ddl(owner_role_member):
    from services.postgres_rls import PostgresOwnerMembershipRejected

    owner, app, _owner_role, _app_role = owner_role_member
    with owner.begin() as conn:
        conn.execute(text("SET LOCAL app.rls_bypass = 'on'"))
        conn.execute(text("DROP POLICY tenant_isolation ON clients"))
        conn.execute(text(
            "CREATE POLICY tenant_isolation ON clients USING (true OR current_setting('app.tenant_id', true) "
            "= current_setting('app.rls_bypass', true)) WITH CHECK (true)"
        ))
    weakened = _clients_policy(owner)

    def boot():
        with pytest.raises(PostgresOwnerMembershipRejected, match="Mitglied der Tabellen-Owner-Rolle"):
            ensure_postgres_rls_policies(app)

    assert _ddl_count(app, boot) == 0
    assert _clients_policy(owner) == weakened  # unveraendert, nicht "repariert" und nicht weiter geschwaecht
    with pytest.raises(PostgresOwnerMembershipRejected):
        ensure_postgres_tenant_not_null(app, table_names=NOT_NULL_TABLES)


def test_after_revoke_the_unprivileged_exact_check_boots_without_ddl(owner_role_member):
    owner, app, owner_role, app_role = owner_role_member
    with owner.begin() as conn:
        conn.execute(text(f"REVOKE {_qi(owner_role)} FROM {_qi(app_role)}"))
    assert _ddl_count(app, lambda: ensure_postgres_rls_policies(app)) == 0
    assert _ddl_count(app, lambda: ensure_postgres_tenant_not_null(app, table_names=NOT_NULL_TABLES)) == 0


# ── H-222 (PostgreSQL-Knopf-Sweep): autorisierte Schreibzugriffe auf globale Zeilen ──

def _global_and_foreign_products(owner):
    from sqlalchemy.orm import sessionmaker

    from models.review import Product
    from models.tenant import Tenant

    now = "2026-12-04T08:00:00Z"
    with sessionmaker(bind=owner)() as s:
        s.execute(text("SELECT set_config('app.rls_bypass', 'on', false)"))
        for tid in ("main", "fremd-h222"):
            if s.get(Tenant, tid) is None:
                s.add(Tenant(id=tid, display_name=tid, slug=f"{tid}-slug", created_at=now, updated_at=now))
        s.flush()
        s.add(Product(id="p-global", tenant_id=None, product_name="Global", product_type="ETF",
                      asset_class="Aktien", currency="CHF", is_active=1, created_at=now, updated_at=now))
        s.add(Product(id="p-fremd", tenant_id="fremd-h222", product_name="Fremd", product_type="ETF",
                      asset_class="Aktien", currency="CHF", is_active=1, created_at=now, updated_at=now))
        s.commit()


def test_global_reference_write_needs_grant_and_bypass_stays_flush_scoped(provisioned):
    import pytest as _pytest
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy.orm.exc import StaleDataError

    from models.review import Product
    from services.tenant_context import grant_global_reference_write, set_tenant_context

    owner, app = provisioned
    _global_and_foreign_products(owner)
    SF = sessionmaker(bind=app, autoflush=False)

    with SF() as s:  # ohne Freigabe: globale Zeile lesbar, aber nicht schreibbar
        set_tenant_context(s, "main")
        s.get(Product, "p-global").product_name = "Versuch"
        with _pytest.raises(StaleDataError):
            s.flush()
        s.rollback()

    with SF() as s:  # mit Freigabe: Schreiben gelingt, Bypass nur waehrend des Flushs
        set_tenant_context(s, "main")
        grant_global_reference_write(s)
        s.get(Product, "p-global").product_name = "Global neu"
        s.flush()
        assert s.execute(text("SELECT current_setting('app.rls_bypass', true)")).scalar() == "off"
        assert s.execute(text("SELECT count(*) FROM products WHERE id = 'p-fremd'")).scalar() == 0
        s.commit()
    with owner.connect() as conn:
        conn.execute(text("SELECT set_config('app.rls_bypass', 'on', false)"))
        assert conn.execute(text("SELECT product_name FROM products WHERE id = 'p-global'")).scalar() == "Global neu"
