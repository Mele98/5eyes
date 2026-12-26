"""K-14 (Kaeuferpruefung H-282): ein Firmen-Admin schaltete im Mehrfirmenbetrieb
ueber ``POST /admin/optimizer-policies?activate=true`` eine Policy fuer ALLE
Firmen scharf. Der direkte Weg (``POST .../{id}/activate``) war seit H-224
dem Plattformbetreiber vorbehalten; Anlegen hing noch an ``require_admin``.

Jetzt gilt fuer Anlegen dieselbe Abhaengigkeit wie fuer Aktivieren, Aendern
und Klonen (``require_admin_global_reference_writer``).
"""
from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

BACKEND_ROOT = Path(__file__).resolve().parents[1]
TESTS_ROOT = Path(__file__).resolve().parent
for path in (BACKEND_ROOT, TESTS_ROOT):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from config import settings
from database import get_db
from main import app
from models.allocation import OptimizerPolicy
from models.users import User
from services.auth import get_current_user
from test_optimizer_policy_activation_engine_feasibility import FEASIBLE_ROW, _payload
from test_optimizer_shadow_mode import session_factory  # noqa: F401

NOW = "2026-12-12T10:00:00.000Z"


def _ensure_user(session_factory, role: str, tenant_id: str | None) -> SimpleNamespace:
    user_id = f"k14-{role}"
    with session_factory() as session:
        if not session.query(User).filter(User.id == user_id).first():
            session.add(User(id=user_id, username=user_id, password_hash="x", full_name=f"K14 {role}",
                             role=role, is_active=1, tenant_id=tenant_id, created_at=NOW, updated_at=NOW))
            session.commit()
    return SimpleNamespace(id=user_id, full_name=f"K14 {role}", email=f"{role}@test.local", role=role,
                           tenant_id=tenant_id, is_active=1)


@pytest.fixture()
def client(session_factory):
    def override_get_db():
        db = session_factory()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()


def _login(session_factory, role: str, tenant_id: str | None = "firma-b") -> None:
    user = _ensure_user(session_factory, role, tenant_id)
    app.dependency_overrides[get_current_user] = lambda: user


def _current(session_factory) -> list[tuple[str, str]]:
    with session_factory() as session:
        return [(p.id, p.policy_name) for p in session.query(OptimizerPolicy).filter(OptimizerPolicy.is_current == 1)]


def _names(session_factory) -> set[str]:
    with session_factory() as session:
        return {p.policy_name for p in session.query(OptimizerPolicy)}


def test_tenant_admin_cannot_create_and_activate_a_global_policy(client, session_factory, monkeypatch):
    # Ausgangslage: der Plattformbetreiber hat eine Policy aktiv.
    _login(session_factory, "super_admin", tenant_id=None)
    monkeypatch.setattr(settings, "strict_tenant_isolation", True)
    seeded = client.post("/admin/optimizer-policies", params={"activate": "true"},
                         json=_payload("K14 Plattform", [FEASIBLE_ROW]))
    assert seeded.status_code == 201, seeded.text
    before = _current(session_factory)
    assert [name for _, name in before] == ["K14 Plattform"]

    _login(session_factory, "admin")
    # der direkte Weg war und bleibt gesperrt ...
    direct = client.post(f"/admin/optimizer-policies/{before[0][0]}/activate")
    assert direct.status_code == 403, direct.text
    # ... und der Umweg ueber Anlegen+Aktivieren jetzt auch.
    response = client.post("/admin/optimizer-policies", params={"activate": "true"},
                           json=_payload("POLICY FIRMA B", [FEASIBLE_ROW]))
    assert response.status_code == 403, response.text
    assert response.json()["detail"] == "Globale Referenzdaten erfordern den Plattformbetreiber."
    assert _current(session_factory) == before
    assert "POLICY FIRMA B" not in _names(session_factory)


def test_tenant_admin_cannot_create_a_global_draft_either(client, session_factory, monkeypatch):
    monkeypatch.setattr(settings, "strict_tenant_isolation", True)
    _login(session_factory, "admin")
    response = client.post("/admin/optimizer-policies", json=_payload("ENTWURF FIRMA B", [FEASIBLE_ROW]))
    assert response.status_code == 403, response.text
    assert "ENTWURF FIRMA B" not in _names(session_factory)


def test_platform_admin_still_creates_and_activates_in_multi_tenant_mode(client, session_factory, monkeypatch):
    monkeypatch.setattr(settings, "strict_tenant_isolation", True)
    _login(session_factory, "super_admin", tenant_id=None)
    response = client.post("/admin/optimizer-policies", params={"activate": "true"},
                           json=_payload("K14 Plattform", [FEASIBLE_ROW]))
    assert response.status_code == 201, response.text
    assert _current(session_factory) == [(response.json()["id"], "K14 Plattform")]


def test_single_tenant_admin_behaviour_is_unchanged(client, session_factory):
    assert settings.strict_tenant_isolation is False
    _login(session_factory, "admin", tenant_id=None)
    draft = client.post("/admin/optimizer-policies", json=_payload("K14 Entwurf", [FEASIBLE_ROW]))
    assert draft.status_code == 201, draft.text
    assert _current(session_factory) == [] or "K14 Entwurf" not in [n for _, n in _current(session_factory)]
    active = client.post("/admin/optimizer-policies", params={"activate": "true"},
                         json=_payload("K14 Aktiv", [FEASIBLE_ROW]))
    assert active.status_code == 201, active.text
    assert _current(session_factory) == [(active.json()["id"], "K14 Aktiv")]
