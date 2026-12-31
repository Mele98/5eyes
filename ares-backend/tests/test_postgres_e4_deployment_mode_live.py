"""E-4 (Audit H-284): Moduswechsel beim Start unter PostgreSQL mit FORCE RLS.

Der Start laeuft ohne Benutzer und damit ohne Mandantenkontext. Mit der
vorgeschriebenen App-Rolle (NOSUPERUSER, NOBYPASSRLS, nicht Tabellen-Owner)
sah ``enforce_deployment_mode_at_startup`` deshalb keine Zeile des Audit-
Manifests und durfte keine schreiben: jeder Start im Modus ``multi_tenant``
brach ab (live in der Lastprobe: ``new row violates row-level security policy
for table "audit_log"``). Dazu lehnte der CHECK ``ck_audit_log_action_allowed``
die Aktion des Eintrags ab. Beides wird hier mit echter Rolle gefahren.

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

from config import settings  # noqa: E402
from database import (  # noqa: E402
    DEPLOYMENT_MANIFEST_ACTION,
    DEPLOYMENT_MANIFEST_TABLE,
    DEPLOYMENT_MODE_CHANGED,
    TenantDeploymentError,
    create_app_engine,
)
from routers.tenants import enforce_deployment_mode_at_startup  # noqa: E402
from services.postgres_rls import ensure_postgres_rls_policies, ensure_postgres_tenant_not_null  # noqa: E402
from tests.test_postgres_mandate_evidence_tenant_boundary_live import _alembic_cfg, _qi, _scoped_url  # noqa: E402

NOT_NULL_TABLES = ("users", "clients", "mandates", "protocol_bausteine")
NOW = "2026-12-15T08:00:00.000Z"


@pytest.fixture()
def provisioned():
    import psycopg  # noqa: F401 -- bei gesetzter URL Pflicht
    from alembic import command

    assert POSTGRES_URL is not None
    token = uuid.uuid4().hex[:10]
    schema, role, password = f"e4_{token}", f"e4_app_{token}", f"pw_{token}"
    admin = create_engine(POSTGRES_URL, future=True)
    with admin.begin() as conn:
        conn.execute(text(f"CREATE SCHEMA {_qi(schema)}"))
    scoped = _scoped_url(POSTGRES_URL, schema)
    owner = create_engine(scoped, future=True)
    app = None
    try:
        command.upgrade(_alembic_cfg(scoped), "head")
        from sqlalchemy.orm import sessionmaker

        from models.tenant import Tenant

        with sessionmaker(bind=owner)() as db:
            for tid in ("main", "zweite-firma"):
                if db.get(Tenant, tid) is None:
                    db.add(Tenant(id=tid, display_name=f"Firma {tid}", slug=tid, max_users=5, is_active=1,
                                  created_at=NOW, updated_at=NOW))
            db.commit()
        ensure_postgres_tenant_not_null(owner, table_names=NOT_NULL_TABLES)
        ensure_postgres_rls_policies(owner)
        with owner.begin() as conn:
            conn.execute(text(f"CREATE ROLE {_qi(role)} LOGIN NOSUPERUSER NOBYPASSRLS PASSWORD '{password}'"))
            conn.execute(text(f"GRANT USAGE ON SCHEMA {_qi(schema)} TO {_qi(role)}"))
            conn.execute(text(f"GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA {_qi(schema)} TO {_qi(role)}"))
            conn.execute(text(f"GRANT USAGE, SELECT, UPDATE ON ALL SEQUENCES IN SCHEMA {_qi(schema)} TO {_qi(role)}"))
        # Engine wie im Produkt (Kontext-Reset beim Zurueckgeben an den Pool).
        app = create_app_engine(
            database_url=make_url(scoped).set(username=role, password=password).render_as_string(hide_password=False))
        yield owner, app
    finally:
        if app is not None:
            app.dispose()
        owner.dispose()
        with admin.begin() as conn:
            conn.execute(text(f"DROP SCHEMA IF EXISTS {_qi(schema)} CASCADE"))
            conn.execute(text(f"DROP ROLE IF EXISTS {_qi(role)}"))
        admin.dispose()


def _manifest(owner) -> list[tuple[str, str, str, str]]:
    with owner.begin() as conn:
        conn.execute(text("SELECT set_config('app.rls_bypass', 'on', true)"))
        return [tuple(row) for row in conn.execute(text(
            "SELECT action, old_value, new_value, tenant_id FROM audit_log WHERE table_name = :t ORDER BY sequence"
        ), {"t": DEPLOYMENT_MANIFEST_TABLE})]


def test_app_role_is_bound_by_rls(provisioned):
    """Gegenprobe: ohne Kontext sieht die App-Rolle keine Audit-Zeile und darf
    keine schreiben -- der Start braucht also wirklich einen Kontext (Mandant 'main')."""
    _owner, app = provisioned
    with app.connect() as conn:
        assert conn.execute(text("SELECT current_setting('is_superuser')")).scalar() == "off"
        with pytest.raises(Exception, match="row-level security"):
            conn.execute(text(
                "INSERT INTO audit_log (id, user_id, user_name, table_name, record_id, action, created_at, tenant_id) "
                "VALUES ('e4-probe', 'system', 'Probe', 'deployment_manifest', 'deployment_mode', 'UPDATE', :now, 'main')"
            ), {"now": NOW})


def test_confirmed_mode_change_starts_with_the_app_role(provisioned, monkeypatch):
    owner, app = provisioned
    monkeypatch.setattr(settings, "deployment_mode", "multi_tenant", raising=False)
    monkeypatch.setattr(settings, "deployment_mode_change_confirmation", "", raising=False)
    with pytest.raises(TenantDeploymentError) as exc:
        enforce_deployment_mode_at_startup(app)
    assert exc.value.code == DEPLOYMENT_MODE_CHANGED

    monkeypatch.setattr(settings, "deployment_mode_change_confirmation", "single_company->multi_tenant", raising=False)
    enforce_deployment_mode_at_startup(app)  # vor dem Fix: CHECK-Verstoss bzw. RLS-Verstoss
    assert _manifest(owner) == [(DEPLOYMENT_MANIFEST_ACTION, "single_company", "multi_tenant", "main")]

    # Folgestart ohne Bestaetigung: der festgehaltene Modus wird unter RLS gelesen.
    monkeypatch.setattr(settings, "deployment_mode_change_confirmation", "", raising=False)
    enforce_deployment_mode_at_startup(app)
    assert len(_manifest(owner)) == 1


def test_startup_step_runs_in_tenant_context_main_without_operator_bypass(provisioned, monkeypatch):
    """Auflage der Abnahme vom 15.12.2026 (geringstes Recht): der Startschritt
    liest und schreibt im Mandantenkontext 'main'; der Operator-Bypass ist zu
    keinem Zeitpunkt an (vor dem Lesen, beim Schreiben)."""
    import routers.tenants as tenants_router

    owner, app = provisioned
    seen: list[tuple[str, str, str]] = []

    def _probe(db, where):
        row = db.execute(text(
            "SELECT coalesce(current_setting('app.tenant_id', true), ''), "
            "coalesce(current_setting('app.rls_bypass', true), '')")).one()
        seen.append((where, row[0], row[1]))

    real_recorded, real_log = tenants_router.recorded_deployment_mode, tenants_router.log

    def recorded_spy(db):
        _probe(db, "read")
        return real_recorded(db)

    def log_spy(db, **kwargs):
        _probe(db, "write")
        return real_log(db, **kwargs)

    monkeypatch.setattr(tenants_router, "recorded_deployment_mode", recorded_spy)
    monkeypatch.setattr(tenants_router, "log", log_spy)
    monkeypatch.setattr(settings, "deployment_mode", "multi_tenant", raising=False)
    monkeypatch.setattr(settings, "deployment_mode_change_confirmation", "single_company->multi_tenant", raising=False)
    enforce_deployment_mode_at_startup(app)

    assert [where for where, _t, _b in seen] == ["read", "write"]
    assert all(tenant == "main" and bypass in ("", "off") for _w, tenant, bypass in seen), seen
    assert _manifest(owner) == [(DEPLOYMENT_MANIFEST_ACTION, "single_company", "multi_tenant", "main")]


def test_single_company_gate_counts_every_company_without_bypass(provisioned, monkeypatch):
    """Ohne Bypass darf die Firmenzahl nicht auf den eigenen Mandanten schrumpfen:
    zwei Firmen im Modus single_company brechen den Start weiterhin ab."""
    from database import TENANT_COUNT_INVALID

    _owner, app = provisioned
    monkeypatch.setattr(settings, "deployment_mode", "single_company", raising=False)
    monkeypatch.setattr(settings, "deployment_mode_change_confirmation", "", raising=False)
    with pytest.raises(TenantDeploymentError) as exc:
        enforce_deployment_mode_at_startup(app)
    assert exc.value.code == TENANT_COUNT_INVALID


def test_startup_session_leaves_no_context_on_the_pooled_connection(provisioned, monkeypatch):
    """Der Kontext des Startschritts darf nicht an spaetere Anfragen vererbt werden."""
    _owner, app = provisioned
    monkeypatch.setattr(settings, "deployment_mode", "multi_tenant", raising=False)
    monkeypatch.setattr(settings, "deployment_mode_change_confirmation", "single_company->multi_tenant", raising=False)
    enforce_deployment_mode_at_startup(app)
    with app.connect() as conn:
        assert (conn.execute(text("SELECT current_setting('app.rls_bypass', true)")).scalar() or "") in ("", "off")
        assert (conn.execute(text("SELECT current_setting('app.tenant_id', true)")).scalar() or "") == ""
        assert conn.execute(text("SELECT COUNT(*) FROM audit_log")).scalar() == 0
