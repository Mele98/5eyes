"""H-226 B1 / AC-27, AC-56, AC-58: privilegierte Zugriffe.

Ares bietet keinen Weg, auf dem eine Betriebs- oder Supportperson
Kundeninhalte liest (Minimierung durch Abwesenheit):

* das Betreiberkonto (super_admin) erhaelt keine Kundendaten: Liste leer,
  Detail verweigert -- auch nicht von Kunden der eigenen Firma (AC-27, AC-56);
* die Rollenmatrix kennt keine Datenbankrolle fuer Personen und der Owner
  hat keinen Login (``test_h226_b1b_role_provisioning.py``, Live-Test);
* was der Betreiber tun darf (Mandantenverwaltung), ist mit Akteur in der
  hashverketteten Auditkette nachvollziehbar (AC-58).

Direkte Plattformzugriffe ausserhalb von Ares (Datenbank-Superuser des
Instituts) protokolliert das Institut gemaess ``ops.privileged_read_audit_policy``.
"""
from __future__ import annotations

import datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import models  # noqa: F401  (alle Tabellen registrieren)
from config import settings
from database import Base, get_db
from models.clients import Client
from models.review import AuditLog
from models.tenant import DEFAULT_TENANT_ID, Tenant
from models.users import User

NOW = datetime.datetime(2026, 12, 6, tzinfo=datetime.UTC).isoformat()


@pytest.fixture()
def env(tmp_path, monkeypatch):
    from main import app
    from services.auth import get_current_user

    engine = create_engine(f"sqlite:///{tmp_path / 'b1d.db'}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    with factory() as db:
        db.add(Tenant(id=DEFAULT_TENANT_ID, display_name="Firma", slug="firma", hosting_tier="tier1",
                      license_status="active", max_users=5, is_active=1, created_at=NOW, updated_at=NOW))
        db.add(User(id="u-adv", username="berater", email="b@example.invalid", full_name="Berater",
                    role="advisor", password_hash="x", is_active=1, tenant_id=DEFAULT_TENANT_ID,
                    created_at=NOW, updated_at=NOW))
        db.flush()
        db.add(Client(id="c-1", tenant_id=DEFAULT_TENANT_ID, client_number="K-B1D", first_name="Eva",
                      last_name="Muster", advisor_id="u-adv", created_at=NOW, updated_at=NOW))
        db.commit()
    operator = User(id="u-op", username="betrieb", email="op@example.invalid", full_name="Betrieb",
                    role="super_admin", password_hash="x", is_active=1, tenant_id=DEFAULT_TENANT_ID,
                    created_at=NOW, updated_at=NOW)

    def override_db():
        with factory() as session:
            yield session

    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_current_user] = lambda: operator
    try:
        yield TestClient(app), factory
    finally:
        app.dependency_overrides.clear()
        engine.dispose()


def test_operator_receives_no_client_content(env):
    client, _ = env
    listing = client.get("/clients")
    assert listing.status_code == 200 and listing.json() == []
    detail = client.get("/clients/c-1")
    assert detail.status_code in (403, 404), detail.text
    assert "Muster" not in detail.text and "Eva" not in detail.text


def test_operator_receives_no_client_content_via_search(env):
    client, _ = env
    found = client.get("/clients", params={"search": "Muster"})
    assert found.status_code == 200 and found.json() == []


def test_operator_actions_are_audited_with_actor(env, monkeypatch):
    client, factory = env
    monkeypatch.setattr(settings, "deployment_mode", "multi_tenant", raising=False)
    monkeypatch.setattr(settings, "tenant_admin_ui_enabled", True, raising=False)
    response = client.post("/tenants", json={"display_name": "Zweite Firma", "slug": "zweite",
                                             "hosting_tier": "tier2"})
    assert response.status_code == 201, response.text
    tenant_id = response.json()["id"]
    with factory() as db:
        rows = db.query(AuditLog).filter(AuditLog.table_name == "tenants", AuditLog.record_id == tenant_id).all()
    assert [(r.action, r.user_id) for r in rows] == [("CREATE", "u-op")]
    assert rows[0].integrity_hash


def test_positive_control_advisor_sees_the_same_client(env):
    """Gleiche Umgebung, Beraterkonto: der Kunde ist sichtbar -- die leere
    Betreiberliste liegt an der Rolle, nicht an der Testumgebung."""
    from main import app
    from services.auth import get_current_user

    client, factory = env
    with factory() as db:
        advisor = db.get(User, "u-adv")
    app.dependency_overrides[get_current_user] = lambda: advisor
    listing = client.get("/clients")
    assert listing.status_code == 200
    assert [c["id"] for c in listing.json()] == ["c-1"]
