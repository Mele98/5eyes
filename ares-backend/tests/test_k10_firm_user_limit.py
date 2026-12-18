"""K-10 (Kaeuferpruefung H-282): Benutzergrenze der eigenen Firma.

Befund: eine neue Firma startet mit ``max_users=1``. Im Einzelfirmenbetrieb
ist die Betreiber-API (``PUT /tenants/{id}``) abgeschaltet und ``PUT
/tenants/me`` nahm ``max_users`` nicht an -- niemand konnte die Grenze
anheben; der zweite Benutzer scheiterte dauerhaft mit 409 (der Pruefer
musste in die Datenbank eingreifen).

Jetzt hebt der Firmen-Admin die Grenze selbst an, hoechstens bis zur
installierten Lizenz (``settings.licensed_max_users``), auditiert.
"""
from __future__ import annotations

import datetime
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from config import settings  # noqa: E402
from database import Base, get_db  # noqa: E402
from main import app  # noqa: E402
from models.review import AuditLog  # noqa: E402
from models.tenant import DEFAULT_TENANT_ID, Tenant  # noqa: E402
from models.users import User  # noqa: E402
from services.auth import get_current_user  # noqa: E402

LICENSED = 3
FRONTEND = BACKEND_ROOT.parent / "ares-desktop" / "frontend"
PASSWORD = "Sicheres-Passwort-2026!"


def _now() -> str:
    return datetime.datetime.now(datetime.UTC).isoformat().replace("+00:00", "Z")


@pytest.fixture()
def session_factory(tmp_path):
    engine = create_engine(
        f"sqlite:///{tmp_path / 'k10.db'}", connect_args={"check_same_thread": False},
    )
    sf = sessionmaker(autocommit=False, autoflush=False, expire_on_commit=False, bind=engine)
    Base.metadata.create_all(bind=engine)
    try:
        yield sf
    finally:
        Base.metadata.drop_all(bind=engine)
        engine.dispose()


@pytest.fixture()
def firm(session_factory, monkeypatch):
    """Zustand nach der Ersteinrichtung: Firma 'main' mit einem Benutzer
    (der Admin), Lizenz fuer ``LICENSED`` Benutzer, Einzelfirmenbetrieb."""
    monkeypatch.setattr(settings, "deployment_mode", "single_company", raising=False)
    monkeypatch.setattr(settings, "licensed_max_users", LICENSED, raising=False)
    now = _now()
    with session_factory() as db:
        db.add(Tenant(
            id=DEFAULT_TENANT_ID, display_name="Muster & Partner AG", slug="main",
            hosting_tier="tier1", license_status="active", max_users=1,
            is_active=1, created_at=now, updated_at=now,
        ))
        db.add(User(
            id="admin-1", username="admin", password_hash="h", full_name="Anna Admin",
            role="admin", is_active=1, tenant_id=DEFAULT_TENANT_ID, created_at=now, updated_at=now,
        ))
        db.commit()
    return session_factory


@pytest.fixture()
def client(firm):
    def override_db():
        with firm() as s:
            yield s

    def current_admin():
        with firm() as s:
            return s.get(User, "admin-1")

    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_current_user] = current_admin
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.clear()


def _create_user(client, username: str, role: str = "advisor"):
    return client.post("/users", json={
        "username": username, "password": PASSWORD, "full_name": f"Person {username}", "role": role,
    })


def _max_users(sf) -> int | None:
    with sf() as db:
        return db.get(Tenant, DEFAULT_TENANT_ID).max_users


# ---------------------------------------------------------------------------
# Der Befund und der neue Weg
# ---------------------------------------------------------------------------

def test_second_user_is_refused_until_the_admin_raises_the_limit(client, firm):
    refused = _create_user(client, "berater1")
    assert refused.status_code == 409
    assert "max_users" in refused.json()["detail"]

    me = client.get("/tenants/me").json()
    assert (me["max_users"], me["current_users"], me["licensed_max_users"]) == (1, 1, LICENSED)

    raised = client.put("/tenants/me", json={"max_users": 2})
    assert raised.status_code == 200, raised.text
    assert raised.json()["max_users"] == 2 and _max_users(firm) == 2

    created = _create_user(client, "berater1")
    assert created.status_code == 201, created.text
    # Die neue Grenze gilt ebenso hart wie die alte.
    assert _create_user(client, "berater2").status_code == 409


def test_limit_above_the_installed_licence_is_refused(client, firm):
    response = client.put("/tenants/me", json={"max_users": LICENSED + 1})
    assert response.status_code == 409
    detail = response.json()["detail"]
    assert f"höchstens {LICENSED} Benutzer" in detail and "grössere Lizenz" in detail
    assert _max_users(firm) == 1
    # Genau die Lizenzgrenze ist zulaessig.
    assert client.put("/tenants/me", json={"max_users": LICENSED}).status_code == 200
    assert _max_users(firm) == LICENSED


def test_licence_bounds_the_whole_firm_not_a_single_request(client, firm):
    assert client.put("/tenants/me", json={"max_users": LICENSED}).status_code == 200
    for index in range(LICENSED - 1):
        assert _create_user(client, f"berater{index}").status_code == 201
    assert _create_user(client, "zuviel").status_code == 409
    assert client.put("/tenants/me", json={"max_users": LICENSED + 1}).status_code == 409
    assert _create_user(client, "zuviel").status_code == 409


@pytest.mark.parametrize("value", [0, -1, "viele", 2.5])
def test_invalid_limits_are_rejected_by_the_schema(client, firm, value):
    assert client.put("/tenants/me", json={"max_users": value}).status_code == 422
    assert _max_users(firm) == 1


def test_limit_cannot_drop_below_active_users(client, firm):
    assert client.put("/tenants/me", json={"max_users": 2}).status_code == 200
    assert _create_user(client, "berater1").status_code == 201
    response = client.put("/tenants/me", json={"max_users": 1})
    assert response.status_code == 409
    assert "aktiv: 2" in response.json()["detail"]
    assert _max_users(firm) == 2


def test_external_reviewer_does_not_count_against_the_limit(client, firm):
    """OWN-LIC-01 bleibt: die externe Pruefperson ist keine Nutzerlizenz."""
    now = _now()
    with firm() as db:
        db.add(User(
            id="rev-1", username="pruefung", password_hash="h", full_name="Externe Prüfung",
            role="compliance_reviewer", is_active=1, tenant_id=DEFAULT_TENANT_ID,
            created_at=now, updated_at=now,
        ))
        db.commit()
    assert client.get("/tenants/me").json()["current_users"] == 1
    assert client.put("/tenants/me", json={"max_users": 1}).status_code == 200


def test_change_is_audited_with_old_and_new_value(client, firm):
    assert client.put("/tenants/me", json={"max_users": 3}).status_code == 200
    with firm() as db:
        rows = db.query(AuditLog).filter(AuditLog.field_name == "tenant.max_users").all()
    assert [(r.table_name, r.record_id, r.old_value, r.new_value, r.user_id) for r in rows] == [
        ("tenants", DEFAULT_TENANT_ID, "1", "3", "admin-1"),
    ]
    # Gleicher Wert erneut: keine Aenderung, kein zweiter Eintrag.
    assert client.put("/tenants/me", json={"max_users": 3}).status_code == 200
    with firm() as db:
        assert db.query(AuditLog).filter(AuditLog.field_name == "tenant.max_users").count() == 1


def test_refused_change_writes_no_audit_entry(client, firm):
    assert client.put("/tenants/me", json={"max_users": LICENSED + 5}).status_code == 409
    with firm() as db:
        assert db.query(AuditLog).filter(AuditLog.field_name == "tenant.max_users").count() == 0


def test_other_self_service_fields_still_work_without_max_users(client, firm):
    response = client.put("/tenants/me", json={"display_name": "Muster Vermögen AG"})
    assert response.status_code == 200
    assert response.json()["display_name"] == "Muster Vermögen AG" and _max_users(firm) == 1
    assert client.put("/tenants/me", json={"max_users": None}).status_code == 200
    assert _max_users(firm) == 1


def test_non_admin_cannot_raise_the_limit(client, firm):
    now = _now()
    with firm() as db:
        db.add(User(
            id="adv-9", username="berater9", password_hash="h", full_name="Bea Berater",
            role="advisor", is_active=1, tenant_id=DEFAULT_TENANT_ID, created_at=now, updated_at=now,
        ))
        db.get(Tenant, DEFAULT_TENANT_ID).max_users = 2
        db.commit()

    def current_advisor():
        with firm() as s:
            return s.get(User, "adv-9")

    app.dependency_overrides[get_current_user] = current_advisor
    assert client.put("/tenants/me", json={"max_users": 3}).status_code == 403
    assert _max_users(firm) == 2


def test_multi_tenant_operation_keeps_the_limit_with_the_operator(client, firm, monkeypatch):
    monkeypatch.setattr(settings, "deployment_mode", "multi_tenant", raising=False)
    assert client.get("/tenants/me").json()["licensed_max_users"] is None
    response = client.put("/tenants/me", json={"max_users": 2})
    assert response.status_code == 403
    assert "Betreiber" in response.json()["detail"]
    assert _max_users(firm) == 1


def test_licence_setting_defaults_and_bounds():
    from config import Settings

    field = Settings.model_fields["licensed_max_users"]
    # Codex H-287 (C-H283-13-02): kein erfundener Zahlenwert als Default.
    assert field.default is None
    with pytest.raises(Exception):
        Settings(licensed_max_users=0)
    assert Settings(licensed_max_users=7).licensed_max_users == 7


# ---------------------------------------------------------------------------
# Codex H-287 (C-H283-13-02): ohne Lizenzwert typisiert gesperrt (fail-closed)
# ---------------------------------------------------------------------------

BLOCK = "LICENSE_USER_LIMIT_UNCONFIGURED"


@pytest.fixture()
def unlicensed(client, firm, monkeypatch):
    """Einzelfirmenbetrieb, der Betreiber hat keinen Lizenzwert gesetzt."""
    monkeypatch.setattr(settings, "licensed_max_users", None, raising=False)
    return client


def test_unconfigured_licence_reports_the_typed_block_and_no_number(unlicensed, firm):
    me = unlicensed.get("/tenants/me")
    assert me.status_code == 200, me.text
    body = me.json()
    assert body["licensed_max_users"] is None
    assert body["user_limit_block"] == BLOCK
    assert (body["max_users"], body["current_users"]) == (1, 1)


@pytest.mark.parametrize("wanted", [1, 2, 5, 6])
def test_unconfigured_licence_blocks_every_limit_change(unlicensed, firm, wanted):
    response = unlicensed.put("/tenants/me", json={"max_users": wanted})
    assert response.status_code == 409, response.text
    detail = response.json()["detail"]
    assert detail["code"] == BLOCK
    assert "keine Benutzerlizenz hinterlegt" in detail["message"]
    assert _max_users(firm) == 1
    with firm() as db:
        assert db.query(AuditLog).filter(AuditLog.field_name == "tenant.max_users").count() == 0
    # Die bestehende Grenze gilt weiter hart.
    assert _create_user(unlicensed, "berater1").status_code == 409


@pytest.mark.parametrize("junk", [0, -3, True, "5", 2.0])
def test_non_integer_licence_values_count_as_unconfigured(client, firm, monkeypatch, junk):
    monkeypatch.setattr(settings, "licensed_max_users", junk, raising=False)
    assert client.get("/tenants/me").json()["user_limit_block"] == BLOCK
    assert client.put("/tenants/me", json={"max_users": 2}).status_code == 409
    assert _max_users(firm) == 1


def test_unconfigured_licence_leaves_other_firm_fields_editable(unlicensed, firm):
    response = unlicensed.put("/tenants/me", json={"display_name": "Muster Vermögen AG"})
    assert response.status_code == 200, response.text
    assert response.json()["display_name"] == "Muster Vermögen AG"
    assert unlicensed.put("/tenants/me", json={"max_users": None}).status_code == 200


def test_configured_licence_reports_no_block(client, firm):
    body = client.get("/tenants/me").json()
    assert body["licensed_max_users"] == LICENSED and body["user_limit_block"] is None


def test_multi_tenant_reports_no_licence_block(client, firm, monkeypatch):
    monkeypatch.setattr(settings, "deployment_mode", "multi_tenant", raising=False)
    monkeypatch.setattr(settings, "licensed_max_users", None, raising=False)
    assert client.get("/tenants/me").json()["user_limit_block"] is None
    assert client.put("/tenants/me", json={"max_users": 2}).status_code == 403


def test_first_start_works_without_a_licence_value(session_factory, monkeypatch):
    """Erststart: der erste Admin entsteht auch ohne Lizenzwert; die Firma
    bleibt bei einem Benutzer, das Anheben ist typisiert gesperrt."""
    monkeypatch.setattr(settings, "deployment_mode", "single_company", raising=False)
    monkeypatch.setattr(settings, "licensed_max_users", None, raising=False)
    now = _now()
    with session_factory() as db:
        db.add(Tenant(
            id=DEFAULT_TENANT_ID, display_name="Default Tenant", slug="main",
            hosting_tier="tier1", license_status="active", max_users=1,
            is_active=1, created_at=now, updated_at=now,
        ))
        db.commit()

    def override_db():
        with session_factory() as s:
            yield s

    app.dependency_overrides[get_db] = override_db
    try:
        with TestClient(app) as c:
            created = c.post("/auth/bootstrap-admin", json={
                "username": "ersteradmin", "password": PASSWORD, "full_name": "Erster Admin",
                "company_name": "Muster & Partner AG",
            })
            assert created.status_code == 201, created.text
            with session_factory() as db:
                admin = db.query(User).filter(User.username == "ersteradmin").one()
                assert admin.role == "admin" and admin.is_active == 1
                admin_id = admin.id

            def current_admin():
                with session_factory() as s:
                    return s.get(User, admin_id)

            app.dependency_overrides[get_current_user] = current_admin
            me = c.get("/tenants/me")
            assert me.status_code == 200, me.text
            assert me.json()["user_limit_block"] == BLOCK and me.json()["current_users"] == 1
            blocked = c.put("/tenants/me", json={"max_users": 2})
            assert blocked.status_code == 409 and blocked.json()["detail"]["code"] == BLOCK
    finally:
        app.dependency_overrides.clear()


def test_firm_panel_explains_the_missing_licence_value():
    source = (FRONTEND / "advisor-guidance.js").read_text(encoding="utf-8")
    assert "t.user_limit_block === 'LICENSE_USER_LIMIT_UNCONFIGURED'" in source
    assert "keine Benutzerlizenz hinterlegt" in source
    # Kein Zahlenwert als Ersatz im Frontend.
    block = source.split("function firmUsersBlock", 1)[1].split("async function saveFirmUserLimit", 1)[0]
    assert "|| 5" not in block and "|| 1)" not in block


# ---------------------------------------------------------------------------
# Oberflaeche (statisch): der Weg ist in Administration > Firma erreichbar
# ---------------------------------------------------------------------------



def test_firm_panel_offers_the_user_limit_up_to_the_licence():
    source = (FRONTEND / "advisor-guidance.js").read_text(encoding="utf-8")
    assert 'id="firm-max-users"' in source and 'id="btn-firm-users-save"' in source
    assert "API.put('/tenants/me', {max_users: want})" in source
    # Die Obergrenze kommt vom Server, nicht aus dem Frontend.
    assert "t.licensed_max_users" in source
    assert "addEventListener('click', saveFirmUserLimit)" in source
    for text in ("Benutzerlizenzen", "Benutzerzahl speichern", "grössere Lizenz nötig", "höchstens"):
        assert text in source


def test_limit_hint_no_longer_sends_the_admin_to_an_operator():
    source = (FRONTEND / "ares-main-05.js").read_text(encoding="utf-8")
    assert "erst nach Erhöhung durch den Operator" not in source
    assert "Limit erreicht — Benutzerzahl unter Administration › Firma erhöhen" in source
