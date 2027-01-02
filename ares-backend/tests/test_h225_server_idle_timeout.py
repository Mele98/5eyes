"""C-H225-03: die 30-Minuten-Leerlaufgrenze gilt serverseitig.

Vorher nur im Renderer (session-security.js): ein gestohlenes Token, ein
manipulierter Client oder ein fehlgeschlagener Logout-Aufruf umgingen sie.
Jetzt: Access-Token traegt die Sitzung (``sid`` = Refresh-Familie); Server
prueft und schreibt die letzte Aktivitaet (begrenzte Frequenz), Refresh
belebt keine ruhende Sitzung, Ablauf widerruft die Familie.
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
from database import Base, attach_sqlite_pragmas, build_connect_args, get_db  # noqa: E402
from main import app  # noqa: E402
from models.refresh_token import RefreshToken  # noqa: E402
from models.users import User  # noqa: E402
from services.auth import decode_access_token, hash_password, issue_token_for_user  # noqa: E402

PASSWORD = "correctpassword123"


def _iso(moment: datetime.datetime) -> str:
    return moment.isoformat().replace("+00:00", "Z")


def _now() -> datetime.datetime:
    return datetime.datetime.now(datetime.UTC)


@pytest.fixture()
def factory(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'idle.db'}", connect_args=build_connect_args(f"sqlite:///{tmp_path / 'idle.db'}"))
    attach_sqlite_pragmas(engine)
    Base.metadata.create_all(bind=engine)
    SF = sessionmaker(autocommit=False, autoflush=False, expire_on_commit=False, bind=engine)
    with SF() as s:
        s.add(User(id="adv", username="adv", password_hash=hash_password(PASSWORD), full_name="Berater",
                   role="advisor", is_active=1, created_at=_iso(_now()), updated_at=_iso(_now())))
        s.commit()
    try:
        yield SF
    finally:
        engine.dispose()


@pytest.fixture()
def client(factory):
    def override_db():
        with factory() as s:
            yield s
    app.dependency_overrides[get_db] = override_db
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.clear()


def _login(client):
    r = client.post("/auth/login", json={"username": "adv", "password": PASSWORD})
    assert r.status_code == 200, r.text
    return r.json()


def _age_session(factory, family_id: str, minutes: float, *, column: str = "last_activity_at") -> None:
    """Simuliert Ruhe: setzt die letzte Aktivitaet (und Erzeugung) in die Vergangenheit."""
    past = _iso(_now() - datetime.timedelta(minutes=minutes))
    with factory() as s:
        for row in s.query(RefreshToken).filter(RefreshToken.family_id == family_id):
            row.created_at = past
            if column == "last_activity_at":
                row.last_activity_at = past
        s.commit()


def _family(factory, family_id):
    with factory() as s:
        return s.query(RefreshToken).filter(RefreshToken.family_id == family_id).all()


def test_access_token_is_bound_to_the_session(client):
    body = _login(client)
    sid = decode_access_token(body["access_token"])["sid"]
    assert sid
    r = client.post("/auth/refresh", json={"refresh_token": body["refresh_token"]})
    assert r.status_code == 200
    assert decode_access_token(r.json()["access_token"])["sid"] == sid


def test_idle_beyond_limit_rejects_access_and_refresh_and_revokes_family(client, factory):
    body = _login(client)
    sid = decode_access_token(body["access_token"])["sid"]
    headers = {"Authorization": f"Bearer {body['access_token']}"}
    assert client.get("/auth/me", headers=headers).status_code == 200
    _age_session(factory, sid, settings.session_idle_minutes + 1)
    r = client.get("/auth/me", headers=headers)
    assert r.status_code == 401 and "SESSION_IDLE_EXPIRED" in r.text
    assert all(row.revoked_at for row in _family(factory, sid))
    assert client.post("/auth/refresh", json={"refresh_token": body["refresh_token"]}).status_code == 401


def test_refresh_alone_after_idle_is_rejected(client, factory):
    body = _login(client)
    sid = decode_access_token(body["access_token"])["sid"]
    _age_session(factory, sid, settings.session_idle_minutes + 1, column="created_at")
    assert client.post("/auth/refresh", json={"refresh_token": body["refresh_token"]}).status_code == 401
    assert all(row.revoked_at for row in _family(factory, sid))


def test_activity_within_limit_keeps_session_and_is_written_with_bounded_frequency(client, factory):
    body = _login(client)
    sid = decode_access_token(body["access_token"])["sid"]
    headers = {"Authorization": f"Bearer {body['access_token']}"}
    _age_session(factory, sid, settings.session_idle_minutes - 1)
    before = _family(factory, sid)[0].last_activity_at
    assert client.get("/auth/me", headers=headers).status_code == 200
    touched = _family(factory, sid)[0].last_activity_at
    assert touched > before  # fortgeschrieben
    assert client.get("/auth/me", headers=headers).status_code == 200
    assert _family(factory, sid)[0].last_activity_at == touched  # nicht bei jedem Request


def test_refresh_is_not_activity_successor_inherits_last_activity(client, factory):
    body = _login(client)
    sid = decode_access_token(body["access_token"])["sid"]
    _age_session(factory, sid, 20)
    seen = _family(factory, sid)[0].last_activity_at
    r = client.post("/auth/refresh", json={"refresh_token": body["refresh_token"]})
    assert r.status_code == 200
    active = [row for row in _family(factory, sid) if row.revoked_at is None]
    assert len(active) == 1 and active[0].last_activity_at == seen


def test_failed_renderer_logout_does_not_keep_session_alive(client, factory):
    """Renderer verwirft nur lokal (Logout-Aufruf scheiterte): Server beendet nach Frist."""
    body = _login(client)
    sid = decode_access_token(body["access_token"])["sid"]
    headers = {"Authorization": f"Bearer {body['access_token']}"}
    # kein /auth/logout -- Token liegt z. B. noch in einer Kopie beim Angreifer
    _age_session(factory, sid, settings.session_idle_minutes + 5)
    assert client.get("/auth/me", headers=headers).status_code == 401


def test_logout_ends_bound_session_immediately(client, factory):
    body = _login(client)
    headers = {"Authorization": f"Bearer {body['access_token']}"}
    assert client.post("/auth/logout", headers=headers).status_code == 200
    assert client.get("/auth/me", headers=headers).status_code == 401


def test_unbound_token_cannot_outlive_idle_limit(client, factory):
    """Token ohne Sitzungsbindung (Altbestand/Fehlpfad): hoechstens Leerlauffrist ab Ausstellung."""
    import jwt

    with factory() as s:
        user = s.query(User).filter(User.id == "adv").one()
        fresh = issue_token_for_user(user)
    assert "sid" not in decode_access_token(fresh)
    assert client.get("/auth/me", headers={"Authorization": f"Bearer {fresh}"}).status_code == 200
    old_iat = _now() - datetime.timedelta(minutes=settings.session_idle_minutes + 1)
    payload = dict(decode_access_token(fresh), iat=int(old_iat.timestamp()))
    stale = jwt.encode(payload, settings.secret_key, algorithm=settings.algorithm, headers={"kid": settings.jwt_key_id})
    r = client.get("/auth/me", headers={"Authorization": f"Bearer {stale}"})
    assert r.status_code == 401 and "SESSION_IDLE_EXPIRED" in r.text


def test_session_from_other_user_is_not_accepted(client, factory):
    """sid ist an das Konto gebunden: fremde Familie -> 401."""
    body = _login(client)
    sid = decode_access_token(body["access_token"])["sid"]
    with factory() as s:
        s.add(User(id="adv2", username="adv2", password_hash=hash_password(PASSWORD), full_name="B2",
                   role="advisor", is_active=1, created_at=_iso(_now()), updated_at=_iso(_now())))
        s.commit()
        other = s.query(User).filter(User.id == "adv2").one()
        forged = issue_token_for_user(other, session_id=sid)
    assert client.get("/auth/me", headers={"Authorization": f"Bearer {forged}"}).status_code == 401


@pytest.fixture(autouse=True)
def _no_login_rate_limit(monkeypatch):
    monkeypatch.setattr(settings, "login_rate_limit_enabled", False)
