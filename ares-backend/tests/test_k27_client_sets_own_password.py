"""K-27 (Käuferprüfung H-282): der Berater kennt das Passwort des Kundenportals nie.

- Portalzugang anlegen: kein Passwortfeld (422), kein Passwort in der Antwort;
  ausgegeben wird ein einmaliger, 72 Stunden gültiger Aktivierungslink, in der
  DB nur als SHA-256.
- Der Kunde setzt das Passwort selbst (``POST /auth/invite/accept``); der Link
  ist danach verbraucht, abgelaufene Links gelten nicht.
- Vor der Aktivierung: keine Anmeldung, keine Portalsicht, keine Signatur.
- Altkonto mit vom Berater gesetztem Passwort: Anmeldung, Passwortwechsel und
  Signatur gesperrt, bis ein neuer Aktivierungslink eingelöst ist.
- Kein Mitarbeiterweg zum Kundenpasswort (Admin-Reset, E-Mail umstellen,
  Einladung neu senden).
- Die Signatur hält die Herkunft der Zugangsdaten als Nachweis fest.
"""
from __future__ import annotations

import hashlib
import json
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

TESTS_ROOT = Path(__file__).resolve().parent
if str(TESTS_ROOT) not in sys.path:
    sys.path.insert(0, str(TESTS_ROOT))

from test_c890_01_compliance_reviewer_role import (  # noqa: E402,F401
    NOW, PW, TENANT, _auth, client, session_factory,
)
from test_risk_profile_signing import _risk_assessment  # noqa: E402

from models.client_login import ClientLogin  # noqa: E402
from models.profiling import RiskAssessment  # noqa: E402
from models.review import AuditLog  # noqa: E402
from models.users import User  # noqa: E402
from services.auth import create_access_token, hash_password, verify_password  # noqa: E402

CLIENT_PW = "Vom-Kunden-gesetzt-27"
SIGN = "/client-portal/mandates/m-1/risk-profile/sign"


def _create(client, **extra):
    body = {"username": "kundin-27", "email": "eva.muster@kunde.example"}
    body.update(extra)
    return client.post("/clients/c-1/client-login", headers=_auth(client, "adv-1"), json=body)


def _activate(client, token, password=CLIENT_PW):
    return client.post("/auth/invite/accept", json={"token": token, "password": password})


def _bearer(token: str) -> dict:
    return {"Authorization": "Bearer " + token}


def _seed_risk_profile(session_factory):
    with session_factory() as db:
        db.add(_risk_assessment("ra-27", "m-1"))
        db.commit()


def _legacy_account(session_factory, password="Vom-Berater-gewaehlt-1"):
    """Bestand vor K-27: Konto mit vom Berater gesetztem Passwort (Herkunft leer)."""
    with session_factory() as db:
        db.add(User(id="alt-1", username="altkunde", password_hash=hash_password(password),
                    full_name="Alt Kundin", role="client", is_active=1, tenant_id=TENANT,
                    email="alt@kunde.example", created_at=NOW, updated_at=NOW))
        db.add(ClientLogin(id="cl-alt", user_id="alt-1", client_id="c-1", created_by="adv-1",
                           created_at=NOW, is_active=1, tenant_id=TENANT))
        db.commit()
    return password


# ---------------------------------------------------------------------------
# Der Berater kann das Passwort weder setzen noch erfahren
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("field", ["password", "new_password", "initial_password", "password_hash", "Password"])
def test_create_refuses_any_password_field(client, session_factory, field):
    r = _create(client, **{field: "Vom-Berater-gewaehlt-1"})
    assert r.status_code == 422, r.text
    assert r.json()["detail"]["reason_code"] == "CLIENT_PASSWORD_NOT_SETTABLE_BY_STAFF"
    assert "setzt das Passwort selbst" in r.json()["detail"]["message"]
    with session_factory() as db:
        assert db.query(User).filter(User.role == "client").count() == 0
        assert db.query(ClientLogin).count() == 0


def test_create_issues_hashed_short_lived_activation_and_no_password(client, session_factory):
    before = datetime.now(timezone.utc)
    r = _create(client)
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["status"] == "activation_pending" and body["link_delivery"] == "anzeige"
    token = body["activation_token"]
    assert token and len(token) >= 40 and body["activation_link"].endswith("?invite=" + token)
    assert not [key for key in body if "password" in key.lower()]
    expires = datetime.fromisoformat(body["activation_expires_at"].replace("Z", "+00:00"))
    assert timedelta(hours=71, minutes=59) < expires - before <= timedelta(hours=72, seconds=5)
    with session_factory() as db:
        user = db.get(User, body["user_id"])
        # nur der Hash liegt in der DB; der Klartext steht in keiner Spalte.
        assert user.invite_token_hash == hashlib.sha256(token.encode()).hexdigest()
        assert token not in json.dumps({c.name: getattr(user, c.name) for c in User.__table__.columns}, default=str)
        assert token not in " ".join(str(a.new_value) for a in db.query(AuditLog).all())
        assert user.credentials_set_by is None and user.activated_at is None and user.invited_by == "adv-1"
        # kein Passwort, das der Berater kennen koennte
        assert not verify_password("", user.password_hash)
        issued = db.query(AuditLog).filter(AuditLog.field_name == "client_activation").one()
        assert issued.action == "INVITE"
        assert json.loads(issued.new_value)["link_delivery"] == "anzeige"
        assert json.loads(issued.new_value)["recipient"] == "e***@kunde.example"


def test_link_goes_only_by_mail_when_mail_is_configured(client, session_factory, monkeypatch):
    from services import client_portal_access as access

    sent = []
    monkeypatch.setattr(access, "mail_configured", lambda: True)
    monkeypatch.setattr(access, "send_client_activation_email", lambda *a: sent.append(a) or True)
    body = _create(client).json()
    assert (body["activation_token"], body["activation_link"]) == (None, None)
    assert body["link_delivery"] == "nur_email" and body["email_sent"] is True
    assert sent and sent[0][0] == "eva.muster@kunde.example" and "?invite=" in sent[0][2]


def test_no_staff_path_sets_or_takes_over_the_client_password(client, session_factory):
    uid = _create(client).json()["user_id"]
    admin = _auth(client, "adm-1")
    r = client.put(f"/users/{uid}/password", headers=admin, json={"new_password": "Vom-Admin-gesetzt-1"})
    assert r.status_code == 403 and r.json()["detail"]["reason_code"] == "CLIENT_PASSWORD_NOT_SETTABLE_BY_STAFF"
    r = client.put(f"/users/{uid}", headers=admin, json={"email": "admin@testfirma.ch"})
    assert r.status_code == 403 and r.json()["detail"]["reason_code"] == "CLIENT_PASSWORD_NOT_SETTABLE_BY_STAFF"
    assert client.post(f"/users/{uid}/invite/resend", headers=admin).status_code == 409
    assert client.post("/users", headers=admin, json={
        "username": "kunde-x", "password": "Vom-Admin-gesetzt-1", "full_name": "K X", "role": "client",
    }).status_code == 422
    with session_factory() as db:
        user = db.get(User, uid)
        assert user.email == "eva.muster@kunde.example"
        assert not verify_password("Vom-Admin-gesetzt-1", user.password_hash)


# ---------------------------------------------------------------------------
# Aktivierung: einmalig, befristet
# ---------------------------------------------------------------------------


def test_client_sets_own_password_and_token_is_single_use(client, session_factory):
    body = _create(client).json()
    assert client.post("/auth/login", json={"username": "kundin-27", "password": CLIENT_PW}).status_code == 401
    r = _activate(client, body["activation_token"])
    assert r.status_code == 200, r.text
    assert client.get("/client-portal/me", headers=_bearer(r.json()["access_token"])).status_code == 200
    with session_factory() as db:
        user = db.get(User, body["user_id"])
        assert user.credentials_set_by == "self" and user.activated_at and user.invite_token_hash is None
        assert verify_password(CLIENT_PW, user.password_hash)
    # zweite Verwendung desselben Links: abgelehnt, Passwort bleibt das des Kunden
    again = _activate(client, body["activation_token"], password="Zweiter-Versuch-27")
    assert again.status_code == 404
    assert client.post("/auth/login", json={"username": "kundin-27", "password": CLIENT_PW}).status_code == 200
    assert client.post("/auth/login", json={"username": "kundin-27", "password": "Zweiter-Versuch-27"}).status_code == 401


def test_expired_activation_token_is_refused(client, session_factory):
    body = _create(client).json()
    with session_factory() as db:
        user = db.get(User, body["user_id"])
        user.invite_expires_at = (datetime.now(timezone.utc) - timedelta(minutes=1)).strftime(
            "%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
        db.commit()
    assert _activate(client, body["activation_token"]).status_code == 410
    with session_factory() as db:
        assert db.get(User, body["user_id"]).credentials_set_by is None


def test_reissue_invalidates_old_link_password_and_sessions(client, session_factory):
    first = _create(client).json()
    access = _activate(client, first["activation_token"]).json()["access_token"]
    assert client.get("/client-portal/me", headers=_bearer(access)).status_code == 200
    r = client.post("/clients/c-1/client-login/activation", headers=_auth(client, "adv-1"))
    assert r.status_code == 200, r.text
    second = r.json()
    assert second["activation_token"] and second["activation_token"] != first["activation_token"]
    assert not [key for key in second if "password" in key.lower()]
    # altes Passwort, alte Sitzung und alter Link gelten nicht mehr
    assert client.get("/client-portal/me", headers=_bearer(access)).status_code == 401
    assert client.post("/auth/login", json={"username": "kundin-27", "password": CLIENT_PW}).status_code == 401
    assert _activate(client, first["activation_token"]).status_code == 404
    assert _activate(client, second["activation_token"], password="Neu-vom-Kunden-27").status_code == 200


def test_reissue_is_limited_to_own_clients_and_existing_access(client, session_factory):
    assert client.post("/clients/c-1/client-login/activation", headers=_auth(client, "adv-1")).status_code == 404
    _create(client)
    with session_factory() as db:
        db.add(User(id="adv-2", username="adv-2", password_hash=hash_password(PW), full_name="ADV-2",
                    role="advisor", is_active=1, tenant_id=TENANT, created_at=NOW, updated_at=NOW))
        db.commit()
    assert client.post("/clients/c-1/client-login/activation", headers=_auth(client, "adv-2")).status_code == 404


# ---------------------------------------------------------------------------
# Vor der Aktivierung wird nichts signiert
# ---------------------------------------------------------------------------


def test_signing_before_activation_is_refused(client, session_factory):
    _seed_risk_profile(session_factory)
    uid = _create(client).json()["user_id"]
    # Selbst mit einem gültigen Token für das noch nicht aktivierte Konto: gesperrt.
    pending = _bearer(create_access_token({"sub": uid, "tid": TENANT}))
    for method, path in (("POST", SIGN), ("GET", "/client-portal/me"),
                         ("POST", "/client-portal/onsite-signature/tx-1/confirm")):
        r = client.request(method, path, headers=pending, json={})
        assert r.status_code == 403, (path, r.text)
        assert r.json()["detail"]["reason_code"] == "CLIENT_ACTIVATION_REQUIRED"
    with session_factory() as db:
        assert db.get(RiskAssessment, "ra-27").client_signed_at is None


def test_signature_records_client_set_credential_as_evidence(client, session_factory):
    _seed_risk_profile(session_factory)
    body = _create(client).json()
    access = _activate(client, body["activation_token"]).json()["access_token"]
    r = client.post(SIGN, headers=_bearer(access))
    assert r.status_code == 200, r.text
    evidence = r.json()["signer_credential"]
    assert evidence["schema"] == "ClientCredentialEvidenceV1"
    assert evidence["credentials_set_by"] == "self" and evidence["advisor_could_know_password"] is False
    assert evidence["activation_issued_by"] == "adv-1" and evidence["activated_at"]
    assert evidence["activation_audit"] == {
        "table_name": "users", "record_id": body["user_id"], "action": "INVITE",
        "field_name": "client_activation"}
    assert evidence["second_factor_enabled"] is False
    with session_factory() as db:
        row = db.query(AuditLog).filter(
            AuditLog.table_name == "risk_assessments", AuditLog.field_name == "client_signed").one()
        assert json.loads(row.new_value)["signer_credential"] == evidence
        assert row.user_id == body["user_id"]
        # der verwiesene Audit-Eintrag nennt Aussteller und Zustellweg des Links
        issued = db.query(AuditLog).filter_by(**evidence["activation_audit"]).one()
        assert issued.user_id == "adv-1" and json.loads(issued.new_value)["link_delivery"] == "anzeige"


def test_service_refuses_portal_signoff_without_credential_evidence(session_factory):
    from core.reason_codes import DomainError
    from models.mandates import Mandate
    from services import risk_profile_signoff as signoff

    _seed_risk_profile(session_factory)
    with session_factory() as db:
        with pytest.raises(DomainError) as exc:
            signoff.record_signoff(db, mandate=db.get(Mandate, "m-1"), actor=db.get(User, "adv-1"),
                                   method=signoff.METHOD_PORTAL, note=None, ip_address=None)
        assert exc.value.status_code == 403 and exc.value.reason_code == "CLIENT_ACTIVATION_REQUIRED"
        assert db.get(RiskAssessment, "ra-27").client_signed_at is None


# ---------------------------------------------------------------------------
# Altkonten mit vom Berater gesetztem Passwort
# ---------------------------------------------------------------------------


def test_legacy_account_is_forced_to_reactivate_and_cannot_sign(client, session_factory):
    _seed_risk_profile(session_factory)
    old_pw = _legacy_account(session_factory)
    # Anmeldung mit dem (dem Berater bekannten) Altpasswort: gesperrt.
    r = client.post("/auth/login", json={"username": "altkunde", "password": old_pw})
    assert r.status_code == 403 and r.json()["detail"]["reason_code"] == "CLIENT_ACTIVATION_REQUIRED"
    assert "Aktivierungslink" in r.json()["detail"]["message"]
    # Auch eine noch laufende Sitzung signiert nicht und kann das Altpasswort
    # nicht per Passwortwechsel zu einem "selbst gesetzten" machen.
    session = _bearer(create_access_token({"sub": "alt-1", "tid": TENANT}))
    assert client.post(SIGN, headers=session).status_code == 403
    for path, body, method in (
        ("/auth/change-password", {"current_password": old_pw, "new_password": "Neu-via-Altpasswort-1"}, "POST"),
        ("/users/alt-1/password", {"new_password": "Neu-via-Altpasswort-1"}, "PUT"),
    ):
        r = client.request(method, path, headers=session, json=body)
        assert r.status_code == 403 and r.json()["detail"]["reason_code"] == "CLIENT_ACTIVATION_REQUIRED", path
    assert client.get("/auth/me", headers=session).status_code == 200
    with session_factory() as db:
        assert db.get(RiskAssessment, "ra-27").client_signed_at is None
        assert db.get(User, "alt-1").credentials_set_by is None
    # Der Weg zurück: neuer Aktivierungslink, der Kunde setzt das Passwort selbst.
    token = client.post("/clients/c-1/client-login/activation",
                        headers=_auth(client, "adv-1")).json()["activation_token"]
    assert client.get("/auth/me", headers=session).status_code == 401  # alte Sitzung beendet
    assert client.post("/auth/login", json={"username": "altkunde", "password": old_pw}).status_code == 401
    # Der Sitzungswiderruf vergleicht mit dem sekundengenauen ``iat`` des Tokens:
    # eine Aktivierung in derselben Sekunde wie die Ausstellung gibt es real nicht.
    time.sleep(1.1)
    access = _activate(client, token).json()["access_token"]
    signed = client.post(SIGN, headers=_bearer(access))
    assert signed.status_code == 200, signed.text
    assert signed.json()["signer_credential"]["credentials_set_by"] == "self"


def test_staff_set_password_marker_never_counts_as_self_set(session_factory):
    from types import SimpleNamespace
    from services.auth import client_credential_block

    ok = dict(role="client", credentials_set_by="self", invite_token_hash=None, must_change_password=0)
    assert client_credential_block(SimpleNamespace(**ok)) is None
    for change in ({"credentials_set_by": None}, {"credentials_set_by": "adv-1"},
                   {"invite_token_hash": "abc"}, {"must_change_password": 1}):
        assert client_credential_block(SimpleNamespace(**{**ok, **change})) == "CLIENT_ACTIVATION_REQUIRED"
    assert client_credential_block(SimpleNamespace(role="advisor", credentials_set_by=None)) is None
