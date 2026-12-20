"""Benutzerkonten: doppelter Benutzername / doppelte E-Mail -> 409 statt 500.

Reproduktion gegen 53792250 (Kopf der Kette #992):
  * ``POST /users`` und ``POST /users/invite`` mit dem Benutzernamen eines
    GELÖSCHTEN Kontos (zurückgezogene Einladung): die Vorprüfung blendete
    gelöschte Konten aus, der UNIQUE-Index nicht -> ``IntegrityError`` -> 500.
  * doppelte E-Mail: kein 500, aber auch keine Prüfung -- 201, zwei Konten
    derselben Firma mit derselben Adresse (Anlegen, Einladen, Ändern).
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

TESTS_ROOT = Path(__file__).resolve().parent
if str(TESTS_ROOT) not in sys.path:
    sys.path.insert(0, str(TESTS_ROOT))

from test_c890_01_compliance_reviewer_role import (  # noqa: E402,F401
    NOW, PW, TENANT, _auth, client, session_factory,
)

from models.users import User  # noqa: E402
from services.auth import create_access_token, hash_password  # noqa: E402

NEW_PW = "Initialpasswort-K-1"
EMAIL_MESSAGE = "Diese E-Mail-Adresse wird in Ihrer Firma bereits von einem anderen Benutzerkonto verwendet."


def _create(client, headers, username, email=None, **extra):
    body = {"username": username, "password": NEW_PW, "full_name": username.upper(), "role": "advisor"}
    if email is not None:
        body["email"] = email
    body.update(extra)
    return client.post("/users", headers=headers, json=body)


def _invite(client, headers, username, email=None):
    body = {"username": username, "full_name": username.upper(), "role": "advisor"}
    if email is not None:
        body["email"] = email
    return client.post("/users/invite", headers=headers, json=body)


def _revoked_invite(client, admin, username="frueher"):
    invited = _invite(client, admin, username)
    assert invited.status_code == 201, invited.text
    assert client.delete(f"/users/{invited.json()['user_id']}/invite", headers=admin).status_code == 200


def _foreign_admin(session_factory) -> dict:
    with session_factory() as db:
        db.add(User(id="adm-f", username="adm-f", password_hash=hash_password(PW), full_name="ADM-F",
                    role="admin", is_active=1, tenant_id="t-fremd", email="fremd@andere-firma.ch",
                    created_at=NOW, updated_at=NOW))
        db.commit()
    return {"Authorization": "Bearer " + create_access_token({"sub": "adm-f", "tid": "t-fremd"})}


# ---------------------------------------------------------------------------
# Benutzername: systemweit, auch gegen gelöschte Konten (UNIQUE-Index)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("route", ["create", "invite"])
def test_username_of_a_deleted_account_is_409_not_500(client, session_factory, route):
    admin = _auth(client, "adm-1")
    _revoked_invite(client, admin)
    r = _create(client, admin, "frueher") if route == "create" else _invite(client, admin, "frueher")
    assert r.status_code == 409, r.text
    assert r.json()["detail"] == "Benutzername bereits vergeben"
    with session_factory() as db:
        assert db.query(User).filter(User.username == "frueher").count() == 1


def test_username_of_another_firm_is_409(client, session_factory):
    foreign = _foreign_admin(session_factory)
    r = _create(client, foreign, "adv-1")
    assert r.status_code == 409 and r.json()["detail"] == "Benutzername bereits vergeben"


def test_unique_index_race_is_409_not_500(client, session_factory, monkeypatch):
    """Beide Anfragen bestehen die Vorprüfung; die zweite trifft den Index."""
    import routers.auth as auth_router

    monkeypatch.setattr(auth_router, "assert_username_free", lambda *a, **k: None, raising=False)
    admin = _auth(client, "adm-1")
    for call in (lambda: _create(client, admin, "adv-1"), lambda: _invite(client, admin, "adv-1")):
        r = call()
        assert r.status_code == 409 and r.json()["detail"] == "Benutzername bereits vergeben"
    # die Sitzung ist nach dem Rollback weiter benutzbar
    assert _create(client, admin, "neu-nach-race").status_code == 201


# ---------------------------------------------------------------------------
# E-Mail: eindeutig innerhalb der Firma
# ---------------------------------------------------------------------------


def test_duplicate_email_on_create_and_invite_is_409(client, session_factory):
    admin = _auth(client, "adm-1")
    assert _create(client, admin, "erste", "Anna.Beispiel@testfirma.ch").status_code == 201
    for r in (_create(client, admin, "zweite", "anna.beispiel@TESTFIRMA.ch"),
              _invite(client, admin, "dritte", "anna.beispiel@testfirma.ch")):
        assert r.status_code == 409, r.text
        assert r.json()["detail"] == EMAIL_MESSAGE
    with session_factory() as db:
        assert db.query(User).filter(User.username.in_(["zweite", "dritte"])).count() == 0
    # ohne E-Mail und mit anderer Adresse bleibt das Anlegen möglich
    assert _create(client, admin, "vierte").status_code == 201
    assert _create(client, admin, "fuenfte").status_code == 201
    assert _invite(client, admin, "sechste", "bea.beispiel@testfirma.ch").status_code == 201


def test_duplicate_email_on_update_is_409(client, session_factory):
    admin = _auth(client, "adm-1")
    first = _create(client, admin, "erste", "anna@testfirma.ch").json()
    second = _create(client, admin, "zweite", "bea@testfirma.ch").json()
    r = client.put(f"/users/{second['id']}", headers=admin, json={"email": "ANNA@testfirma.ch"})
    assert r.status_code == 409 and r.json()["detail"] == EMAIL_MESSAGE
    with session_factory() as db:
        assert db.get(User, second["id"]).email == "bea@testfirma.ch"
    # das eigene Konto kollidiert nicht mit sich selbst; andere Felder bleiben änderbar
    assert client.put(f"/users/{first['id']}", headers=admin,
                      json={"email": "anna@testfirma.ch", "full_name": "Anna B."}).status_code == 200
    assert client.put(f"/users/{second['id']}", headers=admin, json={"email": "bea.neu@testfirma.ch"}).status_code == 200


def test_email_of_a_deleted_account_is_free_again(client, session_factory):
    admin = _auth(client, "adm-1")
    invited = _invite(client, admin, "geht-wieder", "wechsel@testfirma.ch").json()
    assert client.delete(f"/users/{invited['user_id']}/invite", headers=admin).status_code == 200
    assert _create(client, admin, "nachfolge", "wechsel@testfirma.ch").status_code == 201


def test_email_check_does_not_cross_firm_boundaries(client, session_factory):
    """Keine Auskunft über Adressen einer anderen Firma: dort ist die Adresse frei."""
    admin, foreign = _auth(client, "adm-1"), _foreign_admin(session_factory)
    assert _create(client, admin, "erste", "geteilt@beispiel.ch").status_code == 201
    assert _create(client, foreign, "fremd-erste", "geteilt@beispiel.ch").status_code == 201
    # und in der eigenen Firma der fremden Seite greift die Prüfung wieder
    r = _create(client, foreign, "fremd-zweite", "fremd@andere-firma.ch")
    assert r.status_code == 409 and r.json()["detail"] == EMAIL_MESSAGE
