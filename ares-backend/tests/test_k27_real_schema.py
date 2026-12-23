"""K-27 gegen das ECHTE Schema (``init_db()`` wie bei einer Erstinstallation).

``Base.metadata.create_all()`` kennt die CHECK-Liste der Audit-Aktionen nicht.
Eine Audit-Aktion ausserhalb dieser Liste endete im Betrieb als 422
``DB_CHECK_CONSTRAINT_VIOLATION`` -- es liesse sich kein Portalzugang anlegen.
Dieser Test legt den Zugang an, stellt den Link neu aus und aktiviert ihn, jeweils
mit den echten CHECKs und Triggern.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import configure_mappers, sessionmaker

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from models import allocation, clients, mandates, profiling, review, snapshots, tenant, users, wealth  # noqa: F401,E501

configure_mappers()

from database import get_db  # noqa: E402
from main import app  # noqa: E402
from models.client_login import ClientLogin  # noqa: E402
from models.clients import Client  # noqa: E402
from models.review import AuditLog  # noqa: E402
from models.users import User  # noqa: E402
from services.auth import get_current_user, hash_password  # noqa: E402

NOW = "2026-12-12T10:00:00.000Z"


@pytest.fixture()
def session_factory(tmp_path, monkeypatch):
    import database as db_module
    from config import settings

    db_path = tmp_path / "k27.db"
    engine = create_engine(f"sqlite:///{db_path}", connect_args={"check_same_thread": False})

    @event.listens_for(engine, "connect")
    def _foreign_keys_on(dbapi_connection, _record):
        dbapi_connection.execute("PRAGMA foreign_keys=ON")

    monkeypatch.setattr(db_module, "engine", engine)
    monkeypatch.setattr(settings, "db_path", str(db_path))
    db_module.init_db()
    factory = sessionmaker(autocommit=False, autoflush=False, expire_on_commit=False, bind=engine)
    with factory() as session:
        session.add(User(id="k27-adv", username="k27-adv", password_hash="x", full_name="K27 Berater",
                         role="advisor", is_active=1, created_at=NOW, updated_at=NOW))
        session.flush()
        session.add(Client(id="k27-client", client_number="C-k27", first_name="Vera", last_name="Muster",
                           advisor_id="k27-adv", created_at=NOW, updated_at=NOW))
        session.commit()
    try:
        yield factory
    finally:
        engine.dispose()


@pytest.fixture()
def client(session_factory):
    from services.login_guard import login_attempt_guard

    def override_get_db():
        db = session_factory()
        try:
            yield db
        finally:
            db.close()

    with session_factory() as session:
        advisor = session.get(User, "k27-adv")
    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_current_user] = lambda: advisor
    login_attempt_guard._failures.clear()
    login_attempt_guard._locked_until.clear()
    # raise_server_exceptions=False: ein unbehandelter Fehler erscheint wie im Betrieb als 500.
    yield TestClient(app, raise_server_exceptions=False)
    app.dependency_overrides.clear()


def _activation_rows(session_factory):
    with session_factory() as db:
        return db.query(AuditLog).filter(AuditLog.field_name == "client_activation").order_by(AuditLog.created_at).all()


def test_create_reissue_and_activate_against_the_real_schema(client, session_factory):
    created = client.post("/clients/k27-client/client-login",
                          json={"username": "k27-kundin", "email": "vera@kunde.example"})
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["status"] == "activation_pending" and body["activation_token"]
    rows = _activation_rows(session_factory)
    assert [(r.action, r.table_name, r.record_id, r.user_id) for r in rows] == [
        ("INVITE", "users", body["user_id"], "k27-adv")]
    assert json.loads(rows[0].new_value)["link_delivery"] == "anzeige"

    reissued = client.post("/clients/k27-client/client-login/activation")
    assert reissued.status_code == 200, reissued.text
    assert len(_activation_rows(session_factory)) == 2
    assert json.loads(_activation_rows(session_factory)[-1].new_value)["reason"] == "neuer_link"

    # Aktivierung laeuft ohne Anmeldung -- die Vertretung des Beraters stoert nicht.
    stale = client.post("/auth/invite/accept",
                        json={"token": body["activation_token"], "password": "Vom-Kunden-gesetzt-27"})
    assert stale.status_code == 404
    accepted = client.post("/auth/invite/accept",
                           json={"token": reissued.json()["activation_token"], "password": "Vom-Kunden-gesetzt-27"})
    assert accepted.status_code == 200, accepted.text
    with session_factory() as db:
        user = db.get(User, body["user_id"])
        assert user.credentials_set_by == "self" and user.activated_at and user.invite_token_hash is None
        assert db.query(ClientLogin).filter_by(client_id="k27-client", is_active=1).count() == 1
        assert db.query(AuditLog).filter_by(record_id=user.id, action="INVITE_ACCEPT").count() == 1


def test_password_field_and_legacy_login_against_the_real_schema(client, session_factory):
    refused = client.post("/clients/k27-client/client-login", json={"username": "k27-x", "password": "Vom-Berater-1"})
    assert refused.status_code == 422
    assert refused.json()["detail"]["reason_code"] == "CLIENT_PASSWORD_NOT_SETTABLE_BY_STAFF"
    with session_factory() as db:
        db.add(User(id="k27-alt", username="k27-alt", password_hash=hash_password("Vom-Berater-gewaehlt-1"),
                    full_name="Alt Kundin", role="client", is_active=1, created_at=NOW, updated_at=NOW))
        db.flush()
        db.add(ClientLogin(id="k27-cl-alt", user_id="k27-alt", client_id="k27-client", created_by="k27-adv",
                           created_at=NOW, is_active=1))
        db.commit()
    login = client.post("/auth/login", json={"username": "k27-alt", "password": "Vom-Berater-gewaehlt-1"})
    assert login.status_code == 403 and login.json()["detail"]["reason_code"] == "CLIENT_ACTIVATION_REQUIRED"
