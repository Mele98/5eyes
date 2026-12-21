"""E-4 (Audit H-284): bestaetigter Wechsel von ``deployment_mode`` auf einer
echten Installation.

Befund der Lastprobe: der Start mit ``deployment_mode=multi_tenant`` und der
vorgeschriebenen Bestaetigung brach ab -- der Manifest-Eintrag trug die Aktion
``DEPLOYMENT_MODE_CHANGED``, die in keiner CHECK-Liste von ``audit_log.action``
steht (Rohschema, SQLite-Neuaufbau, PostgreSQL). Die bisherigen Tests bauen
die Tabellen mit ``create_all`` (ohne CHECK) und sahen das nicht. Hier laeuft
der Wechsel auf einer Datenbank aus dem echten Startpfad (``init_db``).
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from config import settings  # noqa: E402
from database import (  # noqa: E402
    DEPLOYMENT_MANIFEST_ACTION,
    DEPLOYMENT_MANIFEST_TABLE,
    DEPLOYMENT_MODE_CHANGED,
    TenantDeploymentError,
)
from routers.tenants import enforce_deployment_mode_at_startup, recorded_deployment_mode  # noqa: E402


@pytest.fixture()
def real_install(tmp_path):
    """DB aus dem echten Startpfad (Rohschema mit CHECK + create_all + Runtime-Patch)."""
    import database as db_module

    engine = create_engine(f"sqlite:///{tmp_path / 'real_install.db'}", connect_args={"check_same_thread": False})
    db_module.init_db(engine)
    try:
        yield engine
    finally:
        engine.dispose()


def _manifest(engine) -> list[tuple[str, str, str]]:
    with sessionmaker(bind=engine)() as db:
        return [tuple(row) for row in db.execute(text(
            "SELECT action, old_value, new_value FROM audit_log WHERE table_name = :t ORDER BY sequence"
        ), {"t": DEPLOYMENT_MANIFEST_TABLE})]


def test_audit_check_is_active_on_the_real_install(real_install):
    """Gegenprobe: diese Datenbank lehnt eine unbekannte Aktion wirklich ab
    (sonst waere der Test unten aus dem falschen Grund gruen)."""
    from sqlalchemy.exc import IntegrityError

    from services.audit import log

    with sessionmaker(bind=real_install)() as db:
        with pytest.raises(IntegrityError):
            log(db, user_id="system", user_name="Test", table_name=DEPLOYMENT_MANIFEST_TABLE,
                record_id="deployment_mode", action=DEPLOYMENT_MODE_CHANGED, tenant_id="main")
            db.commit()


def test_confirmed_mode_change_starts_and_is_recorded_on_a_real_install(real_install, monkeypatch):
    monkeypatch.setattr(settings, "deployment_mode", "multi_tenant", raising=False)
    monkeypatch.setattr(settings, "deployment_mode_change_confirmation", "", raising=False)
    with pytest.raises(TenantDeploymentError) as exc:
        enforce_deployment_mode_at_startup(real_install)
    assert exc.value.code == DEPLOYMENT_MODE_CHANGED  # Sperrcode unveraendert
    assert _manifest(real_install) == []

    monkeypatch.setattr(settings, "deployment_mode_change_confirmation", "single_company->multi_tenant", raising=False)
    enforce_deployment_mode_at_startup(real_install)  # vor dem Fix: IntegrityError (CHECK)
    assert _manifest(real_install) == [(DEPLOYMENT_MANIFEST_ACTION, "single_company", "multi_tenant")]
    with sessionmaker(bind=real_install)() as db:
        assert recorded_deployment_mode(db) == "multi_tenant"

    # Folgestart ohne Bestaetigung: Modus ist festgehalten, kein zweiter Eintrag.
    monkeypatch.setattr(settings, "deployment_mode_change_confirmation", "", raising=False)
    enforce_deployment_mode_at_startup(real_install)
    assert len(_manifest(real_install)) == 1


def test_manifest_entry_keeps_the_audit_chain_intact(real_install, monkeypatch):
    from services.audit import verify_audit_chain

    monkeypatch.setattr(settings, "deployment_mode", "multi_tenant", raising=False)
    monkeypatch.setattr(settings, "deployment_mode_change_confirmation", "single_company->multi_tenant", raising=False)
    enforce_deployment_mode_at_startup(real_install)
    with sessionmaker(bind=real_install)() as db:
        result = verify_audit_chain(db)
    assert result["ok"] is True, result


def test_startup_step_uses_tenant_context_main_and_no_operator_bypass(real_install, monkeypatch):
    """Auflage der Abnahme vom 15.12.2026: der Startschritt traegt den
    Mandantenkontext 'main' und nie den Operator-Bypass (Session.info ist die
    Quelle, aus der jede neue Transaktion den Kontext uebernimmt)."""
    import routers.tenants as tenants_router

    seen: list[tuple[object, object]] = []
    real_log = tenants_router.log

    def log_spy(db, **kwargs):
        seen.append((db.info.get("tenant_id"), db.info.get("rls_bypass")))
        return real_log(db, **kwargs)

    monkeypatch.setattr(tenants_router, "log", log_spy)
    monkeypatch.setattr(settings, "deployment_mode", "multi_tenant", raising=False)
    monkeypatch.setattr(settings, "deployment_mode_change_confirmation", "single_company->multi_tenant", raising=False)
    enforce_deployment_mode_at_startup(real_install)
    assert seen == [("main", False)]


def test_manifest_action_is_allowed_by_every_check_list():
    from tests.test_c890_01_audit_action_drift import postgres_actions, rebuilt_actions, schema_actions

    for allowed in (schema_actions(), rebuilt_actions(), postgres_actions()):
        assert DEPLOYMENT_MANIFEST_ACTION in allowed
        assert DEPLOYMENT_MODE_CHANGED not in allowed  # deshalb nie als Aktion verwenden
