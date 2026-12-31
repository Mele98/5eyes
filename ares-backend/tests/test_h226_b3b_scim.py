"""H-226 B3b: SCIM 2.0 (Anlage, Deaktivierung) durch den Verzeichnisdienst.

Echte HTTP-Aufrufe gegen ``/scim/v2`` als Machine Principal (DPoP, Scope
``identities:provision``). Belegt (TB-03):

* AC-07: Deaktivieren sperrt sofort -- bestehende Access- und Refresh-Tokens
  der Person werden ungueltig, Anmeldung ueber das Unternehmens-Login danach
  gesperrt;
* AC-41: Aufruf nur mit sendergebundenem Token; ein Nachweis gilt einmal;
* AC-42/AC-43: SCIM setzt keine Rolle und kein anderes Ares-Feld (nur
  ``active``); Rolle nur aus der Gruppenabbildung bei der Anmeldung;
* AC-44: Deaktivierungen je Mandant und Stunde begrenzt; Ueberschreitung
  aendert nichts;
* AC-45: jede Aenderung steht mit ``machine:<client_id>`` in der Auditkette;
* AC-46: nur Benutzer des eigenen Mandanten sichtbar/aenderbar; der
  Verzeichnisdienst muss am Mandanten des Unternehmens-Logins haengen.
"""
from __future__ import annotations

import json
import time

import pytest
from sqlalchemy import text

from config import _scim_problem, settings
from models.identity import UserIdentity
from models.users import User
from services import machine_auth
from services.auth import create_access_token
from tests.test_h226_b4a_machine_principal import (  # noqa: F401
    BASE_URL,
    access_token,
    dpop_proof,
    env,
    keys,
)

ISSUER = "https://idp.institut.example/realms/bank"
NOW = "2026-12-07T09:00:00.000Z"


@pytest.fixture()
def scim(env, monkeypatch):  # noqa: F811
    for key, value in {"scim_enabled": True, "scim_max_deactivations_per_hour": 2, "oidc_enabled": True,
                       "oidc_issuer": ISSUER, "oidc_tenant_id": "t-a"}.items():
        monkeypatch.setattr(settings, key, value, raising=False)
    with env.factory() as db:
        machine_auth.register_machine_client(db, tenant_id="t-a", client_id="dir-a", display_name="Verzeichnis A",
                                             scopes=["identities:provision"], requested_by="o", approved_by="s")
        machine_auth.register_machine_client(db, tenant_id="t-b", client_id="dir-b", display_name="Verzeichnis B",
                                             scopes=["identities:provision"], requested_by="o", approved_by="s")
        db.add(User(id="u-b", tenant_id="t-b", username="fremd.b", password_hash="x", full_name="Fremd",
                    role="advisor", is_active=1, created_at=NOW, updated_at=NOW))
        db.commit()
    return env


def call(env, method, path, body=None, *, client_id="dir-a", scope="identities:provision"):
    token = access_token(env.keys, client_id=client_id, scope=scope)
    proof = dpop_proof(env.keys.client, token, method=method, url=f"{BASE_URL}{path.split('?')[0]}")
    headers = {"Authorization": f"DPoP {token}", "DPoP": proof}
    return env.client.request(method, path, headers=headers, json=body)


def create(env, user_name="max.muster", subject="emp-3003", **extra):
    body = {"schemas": ["urn:ietf:params:scim:schemas:core:2.0:User"], "userName": user_name,
            "externalId": subject, "displayName": "Max Muster", "active": True, **extra}
    return call(env, "POST", "/scim/v2/Users", body)


def patch_active(env, user_id, active, **kw):
    body = {"schemas": ["urn:ietf:params:scim:api:messages:2.0:PatchOp"],
            "Operations": [{"op": "replace", "path": "active", "value": active}]}
    return call(env, "PATCH", f"/scim/v2/Users/{user_id}", body, **kw)


def test_create_links_identity_without_role_and_is_audited(scim):
    response = create(scim)
    assert response.status_code == 201, response.text
    assert response.headers["content-type"].startswith("application/scim+json")
    resource = response.json()
    assert resource["externalId"] == "emp-3003" and resource["active"] is True
    with scim.factory() as db:
        user = db.get(User, resource["id"])
        link = db.query(UserIdentity).filter_by(user_id=user.id).one()
        audit = db.execute(text("SELECT user_id, action FROM audit_log WHERE record_id = :u"), {"u": user.id}).all()
    assert user.tenant_id == "t-a" and user.role == "readonly"
    assert (link.issuer, link.subject) == (ISSUER, "emp-3003")
    assert [tuple(a) for a in audit] == [("machine:dir-a", "CREATE")]
    duplicate = create(scim, user_name="anderer.name")
    assert duplicate.status_code == 409 and duplicate.json()["scimType"] == "uniqueness"


@pytest.mark.parametrize("extra", [{"roles": [{"value": "admin"}]}, {"groups": [{"value": "5c2e-admins"}]},
                                   {"password": "x"}, {"userType": "admin"}])
def test_scim_never_sets_roles_or_other_ares_fields(scim, extra):
    response = create(scim, **extra)
    assert response.status_code == 400 and response.json()["scimType"] == "mutability"
    with scim.factory() as db:
        assert db.query(User).filter_by(username="max.muster").count() == 0


@pytest.mark.parametrize("operation", [
    {"op": "replace", "path": "displayName", "value": "Neu"},
    {"op": "add", "path": "roles", "value": [{"value": "admin"}]},
    {"op": "replace", "path": "active", "value": "false"},
])
def test_patch_allows_only_active(scim, operation):
    user_id = create(scim).json()["id"]
    body = {"schemas": ["urn:ietf:params:scim:api:messages:2.0:PatchOp"], "Operations": [operation]}
    response = call(scim, "PATCH", f"/scim/v2/Users/{user_id}", body)
    assert response.status_code == 400 and response.json()["scimType"] == "mutability"


def test_deactivation_ends_all_sessions_immediately(scim):
    user_id = create(scim).json()["id"]
    with scim.factory() as db:
        db.execute(text("UPDATE users SET role = 'advisor' WHERE id = :u"), {"u": user_id})
        db.commit()
    human = create_access_token({"sub": user_id, "tid": "t-a", "iat": int(time.time()) - 5})
    assert scim.client.get("/auth/me", headers={"Authorization": f"Bearer {human}"}).status_code == 200
    response = patch_active(scim, user_id, False)
    assert response.status_code == 200 and response.json()["active"] is False
    assert scim.client.get("/auth/me", headers={"Authorization": f"Bearer {human}"}).status_code == 401
    with scim.factory() as db:
        row = db.execute(text("SELECT user_id, field_name, old_value, new_value FROM audit_log "
                              "WHERE record_id = :u AND action = 'UPDATE'"), {"u": user_id}).one()
    assert tuple(row) == ("machine:dir-a", "is_active", "1", "0")


def test_delete_only_deactivates(scim):
    user_id = create(scim).json()["id"]
    assert call(scim, "DELETE", f"/scim/v2/Users/{user_id}").status_code == 204
    with scim.factory() as db:
        user = db.get(User, user_id)
        assert user is not None and user.is_active == 0


def test_bulk_deactivation_is_capped_and_changes_nothing_beyond(scim):
    ids = [create(scim, user_name=f"p{i}", subject=f"emp-{i}").json()["id"] for i in range(3)]
    assert patch_active(scim, ids[0], False).status_code == 200
    assert call(scim, "DELETE", f"/scim/v2/Users/{ids[1]}").status_code == 204
    response = patch_active(scim, ids[2], False)
    assert response.status_code == 429 and response.json()["reason_code"] == "SCIM_BULK_LIMIT_REACHED"
    with scim.factory() as db:
        assert db.get(User, ids[2]).is_active == 1


def test_other_tenant_is_invisible_and_directory_must_match_login_tenant(scim):
    assert call(scim, "GET", "/scim/v2/Users/u-b").status_code == 404
    assert patch_active(scim, "u-b", False).status_code == 404
    listed = call(scim, "GET", '/scim/v2/Users?filter=userName eq "fremd.b"').json()
    assert listed["totalResults"] == 0
    response = call(scim, "GET", "/scim/v2/Users", client_id="dir-b")
    assert response.status_code == 403 and response.json()["reason_code"] == "SCIM_TENANT_MISMATCH"


def test_list_and_filter(scim):
    create(scim)
    by_name = call(scim, "GET", '/scim/v2/Users?filter=userName eq "max.muster"').json()
    by_ext = call(scim, "GET", '/scim/v2/Users?filter=externalId eq "emp-3003"').json()
    assert by_name["totalResults"] == by_ext["totalResults"] == 1
    bad = call(scim, "GET", '/scim/v2/Users?filter=displayName co "Max"')
    assert bad.status_code == 400 and bad.json()["scimType"] == "invalidFilter"


def test_scope_and_sender_binding_are_required(scim):
    response = call(scim, "GET", "/scim/v2/Users", client_id="crm-a", scope="clients:read")
    assert response.status_code == 403 and response.json()["detail"]["reason_code"] == "MACHINE_SCOPE_MISSING"
    token = access_token(scim.keys, client_id="dir-a", scope="identities:provision")
    bearer = scim.client.get("/scim/v2/Users", headers={"Authorization": f"Bearer {token}"})
    assert bearer.status_code == 401


def test_service_provider_config_publishes_the_subset(scim):
    config = call(scim, "GET", "/scim/v2/ServiceProviderConfig").json()
    assert config["bulk"]["supported"] is False and config["x-ares-supported"]["mutable"] == ["active"]


def test_disabled_scim_and_startup_matrix(scim, monkeypatch):
    monkeypatch.setattr(settings, "scim_enabled", False, raising=False)
    assert call(scim, "GET", "/scim/v2/Users").status_code == 503
    from types import SimpleNamespace

    base = dict(scim_enabled=True, machine_access=True, oidc_enabled=True, scim_max_deactivations_per_hour=5)
    assert _scim_problem(SimpleNamespace(**base)) is None
    assert str(_scim_problem(SimpleNamespace(**{**base, "oidc_enabled": False}))).startswith(
        "SCIM_REQUIRES_IDENTITY_STACK")
    assert str(_scim_problem(SimpleNamespace(**{**base, "scim_max_deactivations_per_hour": None}))).startswith(
        "SCIM_BULK_POLICY_MISSING")
    assert json.dumps(base)


def test_reactivation_does_not_revive_old_sessions(scim):
    """AC-07: Deaktivieren widerruft Access- und Refresh-Tokens selbst dann
    endgueltig, wenn das Konto spaeter wieder aktiviert wird."""
    from services.refresh_tokens import issue_refresh_token

    user_id = create(scim).json()["id"]
    with scim.factory() as db:
        db.execute(text("UPDATE users SET role = 'advisor' WHERE id = :u"), {"u": user_id})
        db.commit()
        refresh = issue_refresh_token(db, db.get(User, user_id))
        db.commit()
    access = create_access_token({"sub": user_id, "tid": "t-a", "iat": int(time.time()) - 5})
    assert patch_active(scim, user_id, False).status_code == 200
    with scim.factory() as db:  # Refresh-Familien ausdruecklich widerrufen, nicht nur ueber die Grenze
        assert db.execute(text("SELECT revoked_at FROM refresh_tokens WHERE user_id = :u"),
                          {"u": user_id}).scalar() is not None
    assert patch_active(scim, user_id, True).json()["active"] is True
    assert scim.client.get("/auth/me", headers={"Authorization": f"Bearer {access}"}).status_code == 401
    raw = refresh.raw_token
    assert scim.client.post("/auth/refresh", json={"refresh_token": raw}).status_code == 401
