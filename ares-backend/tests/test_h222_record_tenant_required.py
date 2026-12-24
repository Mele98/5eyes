"""H-222: Im Mehrmandanten-Betrieb legt ein Konto ohne Mandant keine
mandantenpflichtigen Datensaetze an. Vorher entstand unter SQLite ein fuer alle
Firmen unsichtbarer Waisen-Kunde (tenant_id NULL), unter PostgreSQL-RLS ein 500.
Jetzt typisiert 409 RECORD_TENANT_REQUIRED; mit Mandant unveraendert 201."""
from __future__ import annotations

from config import settings
from models.clients import Client
from models.users import User
from tests.test_wave13_tenant_access_enforcement import (  # noqa: F401
    _now,
    _reset_login_guard,
    _seed_user,
    _tenant,
    client,
    session_factory,
)

BODY = {"client_number": "K-H222", "first_name": "Eva", "last_name": "Muster", "data_classification": "synthetic"}


def _token(client, uid):
    return client.post("/auth/login", json={"username": uid, "password": "pw12345678"}).json()["access_token"]


def test_tenantless_account_in_multi_tenant_mode_gets_typed_409(client, session_factory, monkeypatch):
    monkeypatch.setattr(settings, "strict_tenant_isolation", True, raising=False)
    _seed_user(session_factory, "ohne-firma", "pw12345678", None)
    with session_factory() as s:
        u = s.get(User, "ohne-firma")
        u.role = "admin"
        s.commit()
    r = client.post("/clients", headers={"Authorization": f"Bearer {_token(client, 'ohne-firma')}"},
                    json={**BODY, "advisor_id": "ohne-firma"})
    assert r.status_code == 409, r.text
    assert r.json()["detail"]["reason_code"] == "RECORD_TENANT_REQUIRED"
    with session_factory() as s:
        assert s.query(Client).count() == 0  # keine Waise


def test_account_with_tenant_still_creates_client(client, session_factory, monkeypatch):
    monkeypatch.setattr(settings, "strict_tenant_isolation", True, raising=False)
    with session_factory() as s:
        s.add(_tenant("firma-a"))
        s.commit()
    _seed_user(session_factory, "mit-firma", "pw12345678", "firma-a")
    r = client.post("/clients", headers={"Authorization": f"Bearer {_token(client, 'mit-firma')}"},
                    json={**BODY, "advisor_id": "mit-firma"})
    assert r.status_code == 201, r.text
    with session_factory() as s:
        assert s.get(Client, r.json()["id"]).tenant_id == "firma-a"


def test_tenantless_admin_cannot_create_firm_user_in_multi_tenant_mode(client, session_factory, monkeypatch):
    """Ersatzpruefung H-222 P2: kein Firmenkonto mit tenant_id NULL (vorher Waise /
    PG-500). Mit Mandant bleibt das Anlegen moeglich."""
    from models.users import User as _U

    monkeypatch.setattr(settings, "strict_tenant_isolation", True, raising=False)
    _seed_user(session_factory, "admin-ohne", "pw12345678", None)
    with session_factory() as s:
        s.get(User, "admin-ohne").role = "admin"
        s.commit()
    body = {"username": "neu-ohne", "password": "Passwort-H222-1", "full_name": "Neu", "role": "advisor"}
    r = client.post("/users", headers={"Authorization": f"Bearer {_token(client, 'admin-ohne')}"}, json=body)
    assert r.status_code == 409, r.text
    assert r.json()["detail"]["reason_code"] == "RECORD_TENANT_REQUIRED"
    with session_factory() as s:
        assert s.query(_U).filter(_U.username == "neu-ohne").count() == 0
