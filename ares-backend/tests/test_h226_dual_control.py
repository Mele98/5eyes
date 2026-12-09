"""C-H260-01: Vier-Augen-Entscheide als zwei getrennte, angemeldete Handlungen.

Echte HTTP-Aufrufe unter ``/admin/dual-control`` mit Login-Tokens zweier
Personen (gleiche Claims wie der Login: ``sub``, ``tid``). Belegt:

* kein Aufruf nimmt Akteursnamen entgegen -- es zaehlt nur das angemeldete
  Konto; Feldhoheit, Registrierung und Wieder-Freigabe eines Integrations-
  clients gibt es nur so (CLI ohne Personenangaben);
* erfundene, inaktive, geloeschte, kompromittierte, fremde und nicht
  zugelassene Konten sowie dieselbe Person (Konto oder Unternehmensidentitaet)
  sperren; ohne Regel des Instituts ist jede Aktion gesperrt;
* Antragsdaten sind fest, der Status wechselt genau einmal (Trigger), keine
  Loeschung; Freigabe nur mit zwei Personen (CHECK);
* die Feldhoheitszeile bindet Antrag und beide Benutzer;
* Ablauf und geaenderter Stand sperren die Freigabe.
"""
from __future__ import annotations

import json

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError

from config import settings
from core.reason_codes import DomainError
from models.identity import UserIdentity
from models.machine_auth import MachineClient
from models.users import User
from services import dual_control, integration_kernel
from tests.test_h226_b4a_machine_principal import env, keys  # noqa: F401
from tests.test_h226_b5a_integration_kernel import kernel  # noqa: F401

ACTIONS = ("field_authority", "machine_client_register", "machine_client_reactivate", "webhook_subscribe",
           "webhook_reactivate", "kek_version_register")
POLICY = json.dumps({"request_ttl_seconds": 3600, "roles": {action: ["admin"] for action in ACTIONS}})
ISSUER = "https://idp.bank.example"
NOW = "2026-12-09T08:00:00.000Z"


def add_person(db, uid, tenant="t-a", *, role="admin", subject=None, active=1):
    db.add(User(id=uid, tenant_id=tenant, username=uid, password_hash="x", full_name=uid, role=role,
                is_active=active, created_at=NOW, updated_at=NOW))
    db.flush()
    if subject is not False:
        db.add(UserIdentity(id=f"id-{uid}", user_id=uid, tenant_id=tenant, issuer=ISSUER,
                            subject=subject or f"sub-{uid}", created_at=NOW))
    db.flush()


def ensure_officers(db, tenant="t-a"):
    for name in ("officer-a", "officer-b"):
        uid = f"{name}-{tenant}"
        if db.get(User, uid) is None:
            add_person(db, uid, tenant)


def approve_action(factory, action, params, tenant="t-a"):
    """Antrag durch Person A, Freigabe durch Person B (Dienstebene, zwei
    Sitzungen). Verlangt eine gesetzte Vier-Augen-Regel."""
    with factory() as db:
        ensure_officers(db, tenant)
        db.commit()
    with factory() as db:
        request = dual_control.create_request(db, db.get(User, f"officer-a-{tenant}"), action, params)
        db.commit()
        request_id = request.id
    with factory() as db:
        _request, result = dual_control.approve_request(db, db.get(User, f"officer-b-{tenant}"), request_id)
        db.commit()
    return result


def token_for(uid, tenant="t-a"):
    from services.auth import create_access_token

    return {"Authorization": "Bearer " + create_access_token({"sub": uid, "tid": tenant})}


@pytest.fixture()
def four_eyes(kernel, monkeypatch):  # noqa: F811
    monkeypatch.setattr(settings, "dual_control_policy", POLICY, raising=False)
    with kernel.factory() as db:
        ensure_officers(db)
        add_person(db, "advisor-a", role="advisor")
        add_person(db, "officer-other", "t-b")
        db.commit()
    return kernel


FIELD = {"source_client_id": "crm-a-write", "object_type": "client", "field": "first_name", "action": "grant"}


def _create(env, uid="officer-a-t-a", body=None):
    return env.client.post("/admin/dual-control/requests", headers=token_for(uid),
                           json=body or {"action": "field_authority", "params": FIELD})


def _decide(env, request_id, uid, verb="approve", tenant="t-a"):
    return env.client.post(f"/admin/dual-control/requests/{request_id}/{verb}", headers=token_for(uid, tenant))


def _reason(response):
    return response.json()["detail"]["reason_code"]


def test_two_authenticated_people_grant_field_authority_bound_to_the_request(four_eyes):
    created = _create(four_eyes)
    assert created.status_code == 201, created.text
    request_id = created.json()["id"]
    assert created.json()["status"] == "pending" and created.json()["requested_by"] == "officer-a-t-a"
    with four_eyes.factory() as db:
        assert integration_kernel.granted_fields(db, "t-a", "crm-a-write", "client") == set()
    same = _decide(four_eyes, request_id, "officer-a-t-a")
    assert same.status_code == 403 and _reason(same) == "DUAL_CONTROL_SAME_PERSON"
    approved = _decide(four_eyes, request_id, "officer-b-t-a")
    assert approved.status_code == 200, approved.text
    assert approved.json()["status"] == "approved" and approved.json()["decided_by"] == "officer-b-t-a"
    with four_eyes.factory() as db:
        assert integration_kernel.granted_fields(db, "t-a", "crm-a-write", "client") == {"first_name"}
        row = db.execute(text("SELECT request_id, requested_by, approved_by FROM api_field_authority_events")).one()
        audit = db.execute(text("SELECT user_id, action, field_name FROM audit_log "
                                "WHERE table_name = 'dual_control_requests' ORDER BY sequence")).all()
    assert tuple(row) == (request_id, "officer-a-t-a", "officer-b-t-a")
    assert [tuple(a) for a in audit] == [("officer-a-t-a", "CREATE", "field_authority:request"),
                                         ("officer-b-t-a", "APPROVE", "field_authority:approve")]
    again = _decide(four_eyes, request_id, "officer-b-t-a")
    assert again.status_code == 409 and _reason(again) == "DUAL_CONTROL_NOT_PENDING"


def test_no_call_accepts_actor_claims(four_eyes):
    claimed = _create(four_eyes, body={"action": "field_authority", "params": FIELD, "approved_by": "officer-b-t-a"})
    assert claimed.status_code == 422
    smuggled = _create(four_eyes, body={"action": "field_authority",
                                        "params": {**FIELD, "requested_by": "x", "approved_by": "y"}})
    assert smuggled.status_code == 422
    assert not hasattr(integration_kernel, "set_field_authority")
    anonymous = four_eyes.client.post("/admin/dual-control/requests", json={"action": "field_authority",
                                                                           "params": FIELD})
    assert anonymous.status_code in (401, 403)
    forged = four_eyes.client.post("/admin/dual-control/requests", headers=token_for("nicht-vorhanden-a"),
                                   json={"action": "field_authority", "params": FIELD})
    assert forged.status_code == 401


@pytest.mark.parametrize("approver, setup, code", [
    ("advisor-a", None, None),  # vorgelagerte Rollensperre (nur Firmen-Admin)
    ("officer-b-t-a", "UPDATE users SET compromised_since = '2026-12-01' WHERE id = 'officer-b-t-a'",
     "DUAL_CONTROL_ACTOR_NOT_ELIGIBLE"),
    ("officer-b-t-a", "UPDATE users SET is_active = 0 WHERE id = 'officer-a-t-a'", "DUAL_CONTROL_ACTOR_NOT_ELIGIBLE"),
    ("officer-b-t-a", "UPDATE users SET role = 'advisor' WHERE id = 'officer-a-t-a'",
     "DUAL_CONTROL_ACTOR_NOT_ELIGIBLE"),
    ("officer-b-t-a", "INSERT INTO user_identities (id, user_id, tenant_id, issuer, subject, created_at) VALUES "
     "('id-2', 'officer-a-t-a', 't-a', 'https://idp.bank.example', 'sub-zweit', 'x')",
     "DUAL_CONTROL_ACTOR_NOT_ELIGIBLE"),
])
def test_ineligible_or_changed_actors_are_refused(four_eyes, approver, setup, code):
    request_id = _create(four_eyes).json()["id"]
    if setup:
        with four_eyes.factory() as db:
            db.execute(text(setup))
            db.commit()
    response = _decide(four_eyes, request_id, approver)
    assert response.status_code == 403, response.text
    if code is not None:
        assert _reason(response) == code, response.text
    with four_eyes.factory() as db:
        assert integration_kernel.granted_fields(db, "t-a", "crm-a-write", "client") == set()


def test_requester_moved_to_another_tenant_blocks_the_approval(four_eyes):
    """Konten ohne Unternehmensidentitaet (Desktop): wechselt der Antragsteller
    den Mandanten, ist er fuer den Antrag nicht mehr berechtigt."""
    with four_eyes.factory() as db:
        add_person(db, "lokal-a", subject=False)
        add_person(db, "lokal-b", subject=False)
        db.commit()
        request = dual_control.create_request(db, db.get(User, "lokal-a"), "field_authority", FIELD)
        db.commit()
        db.execute(text("UPDATE users SET tenant_id = 't-b' WHERE id = 'lokal-a'"))
        db.commit()
        with pytest.raises(DomainError) as exc:
            dual_control.approve_request(db, db.get(User, "lokal-b"), request.id)
    assert str(exc.value.reason_code) == "DUAL_CONTROL_ACTOR_NOT_ELIGIBLE"


def test_foreign_tenant_cannot_see_or_decide(four_eyes):
    request_id = _create(four_eyes).json()["id"]
    response = _decide(four_eyes, request_id, "officer-other", tenant="t-b")
    assert response.status_code == 404 and _reason(response) == "DUAL_CONTROL_REQUEST_UNKNOWN"
    listed = four_eyes.client.get("/admin/dual-control/requests", headers=token_for("officer-other", "t-b"))
    assert listed.status_code == 200 and listed.json()["items"] == []
    own = four_eyes.client.get("/admin/dual-control/requests", headers=token_for("officer-b-t-a"))
    assert [item["id"] for item in own.json()["items"]] == [request_id]
    advisor = four_eyes.client.get("/admin/dual-control/requests", headers=token_for("advisor-a"))
    assert advisor.status_code == 403


def test_same_person_with_a_second_account_is_refused(four_eyes, monkeypatch):
    """Zweitkonto derselben Person (gleiche Unternehmensidentitaet) und Konto
    ohne Unternehmensidentitaet im Serverprofil sperren."""
    original = dual_control.person_reference
    with four_eyes.factory() as db:
        add_person(db, "officer-a-alias", subject=False)
        db.commit()
        request = dual_control.create_request(db, db.get(User, "officer-a-t-a"), "field_authority", FIELD)
        db.commit()
        alias = db.get(User, "officer-a-alias")
        monkeypatch.setattr(dual_control, "person_reference",
                            lambda _db, user: f"oidc:{ISSUER}|sub-officer-a-t-a")
        with pytest.raises(DomainError) as same:
            dual_control.approve_request(db, alias, request.id)
        assert str(same.value.reason_code) == "DUAL_CONTROL_SAME_PERSON"
    monkeypatch.setattr(dual_control, "person_reference", original)
    monkeypatch.setattr(settings, "server_profile", True, raising=False)
    with four_eyes.factory() as db:
        assert dual_control.person_reference(db, db.get(User, "officer-a-alias")) is None
        with pytest.raises(DomainError) as missing:
            dual_control.approve_request(db, db.get(User, "officer-a-alias"), request.id)
        assert str(missing.value.reason_code) == "DUAL_CONTROL_ACTOR_NOT_ELIGIBLE"


def test_without_institute_policy_every_action_is_blocked(four_eyes, monkeypatch):
    for value in ("", "{}", json.dumps({"request_ttl_seconds": 60, "roles": {}}),
                  json.dumps({"request_ttl_seconds": 0, "roles": {"field_authority": ["admin"]}}),
                  json.dumps({"request_ttl_seconds": 60, "roles": {"field_authority": []}}),
                  # andere Rollen als der Firmen-Admin waeren wegen der Rollensperre wirkungslos
                  json.dumps({"request_ttl_seconds": 60, "roles": {"field_authority": ["admin", "advisor"]}})):
        monkeypatch.setattr(settings, "dual_control_policy", value, raising=False)
        response = _create(four_eyes)
        assert response.status_code == 503 and _reason(response) == "DUAL_CONTROL_POLICY_MISSING", value


def test_role_gate_comes_before_the_institute_policy(four_eyes, monkeypatch):
    """H-212-Matrix: Unberechtigte erhalten 403 auch ohne Instituts-Regel (nie
    5xx); der Firmen-Admin sieht die Liste weiterhin, Antraege bleiben gesperrt."""
    monkeypatch.setattr(settings, "dual_control_policy", "", raising=False)
    for verb, path in (("get", "/admin/dual-control/requests"), ("post", "/admin/dual-control/requests"),
                       ("post", "/admin/dual-control/requests/x/approve"),
                       ("post", "/admin/dual-control/requests/x/reject")):
        response = getattr(four_eyes.client, verb)(path, headers=token_for("advisor-a"),
                                                    **({"json": {"action": "field_authority", "params": FIELD}}
                                                       if verb == "post" else {}))
        assert response.status_code == 403, (path, response.text)
    listed = four_eyes.client.get("/admin/dual-control/requests", headers=token_for("officer-a-t-a"))
    assert listed.status_code == 200 and listed.json() == {"items": []}
    assert _create(four_eyes).status_code == 503


def test_expired_request_and_changed_state_are_refused(four_eyes, monkeypatch):
    request_id = _create(four_eyes).json()["id"]
    real_time = dual_control.time.time
    monkeypatch.setattr(dual_control.time, "time", lambda: real_time() + 7200)
    expired = _decide(four_eyes, request_id, "officer-b-t-a")
    assert expired.status_code == 409 and _reason(expired) == "DUAL_CONTROL_EXPIRED"
    monkeypatch.setattr(dual_control.time, "time", real_time)
    with four_eyes.factory() as db:
        db.query(MachineClient).filter(MachineClient.client_id == "core-a").one().status = "suspended"
        db.commit()
    reactivate = _create(four_eyes, body={"action": "machine_client_reactivate", "params": {"client_id": "core-a"}})
    assert reactivate.status_code == 201, reactivate.text
    with four_eyes.factory() as db:
        db.query(MachineClient).filter(MachineClient.client_id == "core-a").one().status = "revoked"
        db.commit()
    changed = _decide(four_eyes, reactivate.json()["id"], "officer-b-t-a")
    assert changed.status_code == 409 and _reason(changed) == "DUAL_CONTROL_STATE_CHANGED"


def test_withdrawn_request_cannot_be_approved(four_eyes):
    request_id = _create(four_eyes).json()["id"]
    withdrawn = _decide(four_eyes, request_id, "officer-a-t-a", verb="reject")
    assert withdrawn.status_code == 200 and withdrawn.json()["status"] == "rejected"
    late = _decide(four_eyes, request_id, "officer-b-t-a")
    assert late.status_code == 409 and _reason(late) == "DUAL_CONTROL_NOT_PENDING"


def test_decisions_are_final_and_four_eyes_is_a_database_rule(four_eyes):
    request_id = _create(four_eyes).json()["id"]
    with four_eyes.factory() as db:
        for statement in ("UPDATE dual_control_requests SET payload = '{}'",
                          "UPDATE dual_control_requests SET requested_by_user_id = 'officer-b-t-a'",
                          "DELETE FROM dual_control_requests"):
            with pytest.raises(DBAPIError):
                db.execute(text(statement))
            db.rollback()
        with pytest.raises(IntegrityError):
            db.execute(text("UPDATE dual_control_requests SET status = 'approved', decided_by_user_id = "
                            "'officer-a-t-a', decided_person = requested_person, decided_at = 'x'"))
        db.rollback()
    assert _decide(four_eyes, request_id, "officer-b-t-a").status_code == 200
    with four_eyes.factory() as db, pytest.raises(DBAPIError):
        db.execute(text("UPDATE dual_control_requests SET status = 'rejected'"))


def test_machine_clients_are_registered_and_reactivated_only_with_four_eyes(four_eyes):
    params = {"client_id": "crm-neu", "display_name": "CRM neu", "scopes": ["clients:read"]}
    request_id = _create(four_eyes, body={"action": "machine_client_register", "params": params}).json()["id"]
    with four_eyes.factory() as db:
        assert db.query(MachineClient).filter(MachineClient.client_id == "crm-neu").one_or_none() is None
    approved = _decide(four_eyes, request_id, "officer-b-t-a")
    assert approved.status_code == 200, approved.text
    with four_eyes.factory() as db:
        client = db.query(MachineClient).filter(MachineClient.client_id == "crm-neu").one()
        assert (client.tenant_id, client.status, client.requested_by, client.approved_by) == (
            "t-a", "active", "officer-a-t-a", "officer-b-t-a")
    duplicate = _create(four_eyes, body={"action": "machine_client_register", "params": params})
    assert duplicate.status_code == 409 and _reason(duplicate) == "MACHINE_CLIENT_EXISTS"
    bad_scope = _create(four_eyes, body={"action": "machine_client_register",
                                         "params": {**params, "client_id": "x", "scopes": ["admin:all"]}})
    assert bad_scope.status_code == 422


def test_cli_takes_no_person_claims_and_cannot_reactivate(four_eyes, monkeypatch):
    import scripts.machine_clients as cli

    monkeypatch.setattr(cli, "_session", lambda: four_eyes.factory())
    for argv in (["register", "--tenant", "t-a", "--client-id", "x", "--name", "x", "--scope", "clients:read",
                  "--requested-by", "a", "--approved-by", "b"],
                 ["status", "--client-id", "core-a", "--set", "active"]):
        with pytest.raises(SystemExit):
            cli.main(argv)
    assert cli.main(["status", "--client-id", "core-a", "--set", "suspended"]) == 0
