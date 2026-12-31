"""AUTH-05 (2026-07-22): /auth/bootstrap-admin hatte kein Rate-Limit — ein
oeffentlicher, unauthentifizierter Endpoint der einen Admin-Account anlegt
war beliebig oft aufrufbar (Brute-Force/DoS auf die Ersteinrichtung). Fix:
Wiederverwendung des bestehenden login_attempt_guard-Musters, IP-basierter
Guard-Key (analog zu den Invite-Endpoints)."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from database import Base, get_db
from main import app
from models.users import User
from services.login_guard import login_attempt_guard


@pytest.fixture()
def session_factory(tmp_path):
    engine = create_engine(
        f"sqlite:///{tmp_path / 'test_auth05.db'}",
        connect_args={"check_same_thread": False},
    )
    SF = sessionmaker(autocommit=False, autoflush=False, expire_on_commit=False, bind=engine)
    Base.metadata.create_all(bind=engine)
    try:
        yield SF
    finally:
        Base.metadata.drop_all(bind=engine)
        engine.dispose()


@pytest.fixture()
def client(session_factory):
    def override_db():
        with session_factory() as s:
            yield s
    app.dependency_overrides[get_db] = override_db
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.clear()


@pytest.fixture(autouse=True)
def _reset_persistent_login_guard():
    """Der Guard ist DB-persistent + prozessweit geteilt (AUTH-03) —
    zwischen diesen Tests (und anderen Modulen) zuruecksetzen."""
    login_attempt_guard._failures.clear()
    login_attempt_guard._locked_until.clear()
    yield
    login_attempt_guard._failures.clear()
    login_attempt_guard._locked_until.clear()


def test_bootstrap_admin_first_call_succeeds(client):
    r = client.post("/auth/bootstrap-admin", json={
        "username": "root", "password": "pw12345678", "full_name": "Root",
    })
    assert r.status_code == 201
    assert "access_token" in r.json()


def test_bootstrap_admin_rate_limited_after_repeated_attempts(client, monkeypatch):
    from config import settings
    monkeypatch.setattr(settings, "login_rate_limit_enabled", True, raising=False)
    monkeypatch.setattr(settings, "login_max_attempts", 3, raising=False)
    monkeypatch.setattr(settings, "login_window_seconds", 300, raising=False)
    monkeypatch.setattr(settings, "login_lockout_seconds", 600, raising=False)

    # Erster Aufruf legt den Admin an (Ersteinrichtung noch offen) -> 201.
    r0 = client.post("/auth/bootstrap-admin", json={
        "username": "root", "password": "pw12345678", "full_name": "Root",
    })
    assert r0.status_code == 201

    # Ersteinrichtung ist jetzt abgeschlossen -> jeder weitere Versuch 409,
    # zaehlt aber gegen das Rate-Limit (Brute-Force/DoS-Schutz).
    for _ in range(settings.login_max_attempts - 1):
        r = client.post("/auth/bootstrap-admin", json={
            "username": "root2", "password": "pw12345678", "full_name": "Root2",
        })
        assert r.status_code == 409

    # Nach Erreichen des Limits: 429 statt 409.
    locked = client.post("/auth/bootstrap-admin", json={
        "username": "root3", "password": "pw12345678", "full_name": "Root3",
    })
    assert locked.status_code == 429
    assert "Retry-After" in locked.headers


def test_bootstrap_admin_lockout_is_per_source_not_global(client, monkeypatch):
    """Der Lockout haengt am Guard-Key (IP via X-Forwarded-For) — eine andere
    Quelle darf durch den Lockout einer anderen NICHT blockiert werden.

    AUTH-03 / K-13: X-Forwarded-For wird nur vertraut, wenn die Gegenstelle
    ein konfigurierter Reverse-Proxy ist (trusted_proxies) -- genau das
    simuliert dieser Test (Serverbetrieb hinter einem eigenen Proxy). Die
    Werkseinstellung (kein Proxy) wird separat in
    test_bootstrap_admin_xff_spoofing_does_not_bypass_rate_limit_by_default
    geprueft."""
    from config import settings
    monkeypatch.setattr(settings, "login_rate_limit_enabled", True, raising=False)
    monkeypatch.setattr(settings, "login_max_attempts", 2, raising=False)
    monkeypatch.setattr(settings, "login_window_seconds", 300, raising=False)
    monkeypatch.setattr(settings, "login_lockout_seconds", 600, raising=False)
    monkeypatch.setattr(settings, "trusted_proxies", "10.9.9.1", raising=False)
    client = TestClient(app, client=("10.9.9.1", 50123))  # Anfragen kommen vom Proxy

    attacker_headers = {"X-Forwarded-For": "10.0.0.9"}
    r0 = client.post(
        "/auth/bootstrap-admin",
        json={"username": "root", "password": "pw12345678", "full_name": "Root"},
        headers=attacker_headers,
    )
    assert r0.status_code == 201
    r1 = client.post(
        "/auth/bootstrap-admin",
        json={"username": "root2", "password": "pw12345678", "full_name": "Root2"},
        headers=attacker_headers,
    )
    assert r1.status_code == 409
    r2 = client.post(
        "/auth/bootstrap-admin",
        json={"username": "root3", "password": "pw12345678", "full_name": "Root3"},
        headers=attacker_headers,
    )
    assert r2.status_code == 429

    other_headers = {"X-Forwarded-For": "10.0.0.10"}
    r3 = client.post(
        "/auth/bootstrap-admin",
        json={"username": "root4", "password": "pw12345678", "full_name": "Root4"},
        headers=other_headers,
    )
    # Bereits abgeschlossene Ersteinrichtung -> 409, NICHT 429 (andere Quelle
    # ist nicht gesperrt).
    assert r3.status_code == 409


def test_bootstrap_admin_xff_spoofing_does_not_bypass_rate_limit_by_default(client, monkeypatch):
    """AUTH-03 (Mega-Audit 2026-08-04): Ohne konfigurierten Reverse-Proxy
    (trusted_proxies leer, Werkseinstellung) darf ein Angreifer NICHT durch
    einen frei waehlbaren X-Forwarded-For-Header pro Request einen neuen
    Guard-Key erschleichen und damit das Rate-Limit umgehen."""
    from config import settings
    monkeypatch.setattr(settings, "login_rate_limit_enabled", True, raising=False)
    monkeypatch.setattr(settings, "login_max_attempts", 2, raising=False)
    monkeypatch.setattr(settings, "login_window_seconds", 300, raising=False)
    monkeypatch.setattr(settings, "login_lockout_seconds", 600, raising=False)
    assert settings.trusted_proxies == ""

    r0 = client.post(
        "/auth/bootstrap-admin",
        json={"username": "root", "password": "pw12345678", "full_name": "Root"},
        headers={"X-Forwarded-For": "10.0.0.9"},
    )
    assert r0.status_code == 201
    r1 = client.post(
        "/auth/bootstrap-admin",
        json={"username": "root2", "password": "pw12345678", "full_name": "Root2"},
        headers={"X-Forwarded-For": "10.0.0.9"},
    )
    assert r1.status_code == 409

    # Angreifer wechselt den XFF-Header pro Request -- OHNE vertrauenswuerdigen
    # Proxy darf das KEINEN frischen Guard-Key erzeugen: bleibt gesperrt.
    spoofed = client.post(
        "/auth/bootstrap-admin",
        json={"username": "root3", "password": "pw12345678", "full_name": "Root3"},
        headers={"X-Forwarded-For": "203.0.113.42"},
    )
    assert spoofed.status_code == 429


def test_concurrent_bootstrap_requests_create_exactly_one_admin(session_factory, monkeypatch):
    """AUTH-05 (Mega-Audit 2026-08-04): _bootstrap_required() (Check) und
    db.add(admin)+commit() (Write) waren zwei getrennte Schritte -- zwei
    nahezu gleichzeitige Requests konnten beide den Check bestehen, bevor
    irgendeiner committet, und wuerden dann zwei "erste" Admins anlegen.

    Ruft bootstrap_admin() direkt (nicht via TestClient/HTTP) mit zwei
    ECHTEN, unabhaengigen DB-Sessions aus zwei echten Threads auf --
    TestClient ueber mehrere Threads gleichzeitig ist nicht garantiert
    threadsicher, die reine Funktion + eigene Sessions schon. Ein
    threading.Barrier zwingt beide Threads, den Check so gleichzeitig wie
    moeglich zu erreichen; ohne den _bootstrap_admin_lock waere das ein
    exploitierbares Zeitfenster fuer zwei "erste" Admins."""
    import threading

    from fastapi import HTTPException

    from routers.auth import bootstrap_admin
    from schemas.users import BootstrapAdminRequest

    class _FakeClient:
        def __init__(self, host):
            self.host = host

    class _FakeRequest:
        def __init__(self, host):
            self.headers = {}
            self.client = _FakeClient(host)

    barrier = threading.Barrier(2)
    outcomes: list[str] = []
    lock = threading.Lock()

    def _attempt(username, host):
        barrier.wait(timeout=5)
        with session_factory() as db:
            body = BootstrapAdminRequest(username=username, password="pw12345678", full_name="Root")
            try:
                bootstrap_admin(body, _FakeRequest(host), db=db)
                with lock:
                    outcomes.append("201")
            except HTTPException as exc:
                with lock:
                    outcomes.append(str(exc.status_code))

    t1 = threading.Thread(target=_attempt, args=("root_thread_a", "10.1.1.1"))
    t2 = threading.Thread(target=_attempt, args=("root_thread_b", "10.1.1.2"))
    t1.start()
    t2.start()
    t1.join(timeout=10)
    t2.join(timeout=10)

    assert sorted(outcomes) == ["201", "409"], outcomes

    with session_factory() as s:
        admin_count = s.query(User).filter(User.role == "admin").count()
    assert admin_count == 1
