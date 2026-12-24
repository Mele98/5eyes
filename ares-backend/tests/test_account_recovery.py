"""#25 2FA-Recovery-Codes + #27 Passwort-Reset (Self-Service)."""
from __future__ import annotations

import sys
import time
import datetime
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
from services.auth import hash_password
from services import totp
from services.account_recovery import issue_reset_token, ensure_account_recovery_columns


def _now() -> str:
    return datetime.datetime.now(datetime.UTC).isoformat().replace("+00:00", "Z")


@pytest.fixture()
def session_factory(tmp_path):
    engine = create_engine(
        f"sqlite:///{tmp_path / 'test_recovery.db'}",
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
def _reset_login_attempt_guard():
    """login_attempt_guard ist ein prozessweiter Singleton, dessen Zaehler
    IP-basiert sind (siehe routers/auth.py::_login_guard_key) -- ohne
    Reset zwischen Tests akkumulieren alle /auth/password-reset/request-
    Aufrufe dieser Datei auf demselben Test-Client-IP-Schluessel und
    tripppen irgendwann 429 unabhaengig vom (eindeutigen) Test-Username."""
    from services.login_guard import login_attempt_guard
    login_attempt_guard._failures.clear()
    login_attempt_guard._locked_until.clear()
    yield
    login_attempt_guard._failures.clear()
    login_attempt_guard._locked_until.clear()


def _seed_user(SF, uid, password, email=None):
    with SF() as s:
        s.add(User(
            id=uid, username=uid, password_hash=hash_password(password),
            full_name=uid, email=email, role="advisor", is_active=1,
            created_at=_now(), updated_at=_now(),
        ))
        s.commit()


def _headers(client, uid, pw, totp_secret=None, monkeypatch=None):
    body = {"username": uid, "password": pw}
    if totp_secret:
        # Kontrollrunde 2026-09-21: dieser Helper laeuft typischerweise
        # unmittelbar nach _enable_2fa(), dessen Enable-Code (seit dem
        # Anti-Replay-Fix in /2fa/enable) den aktuellen Server-Zeitschritt
        # bereits als totp_last_counter hinterlegt hat (services.auth.
        # _totp_replay_check_and_record berechnet den Zeitschritt aus der
        # tatsaechlichen Request-Zeit, NICHT aus dem im Code kodierten
        # Zeitschritt). Ein zweiter Login im selben Millisekunden-Abstand
        # saehe denselben Zeitschritt und wuerde faelschlich als Replay
        # gelten -- ein anderer Code-Offset allein loest das NICHT, es muss
        # echte Zeit vergehen. Mit uebergebenem monkeypatch-Fixture wird die
        # Zeit um einen vollen Zeitschritt vorgespult (bleibt dank der
        # +/-1-Drift-Toleranz in services/totp.py::verify() weiterhin ein
        # gueltiger Code).
        if monkeypatch is not None:
            future = time.time() + 30
            monkeypatch.setattr(time, "time", lambda: future)
        body["totp_code"] = totp.totp_at(totp_secret, time.time())
    tok = client.post("/auth/login", json=body).json()["access_token"]
    return {"Authorization": f"Bearer {tok}"}


def _enable_2fa(client, uid, pw):
    """Vollflow setup->enable; gibt (secret, recovery_codes) zurueck."""
    h = _headers(client, uid, pw)
    secret = client.post("/auth/2fa/setup", headers=h).json()["secret"]
    code = totp.totp_at(secret, time.time())
    body = client.post("/auth/2fa/enable", headers=h, json={"code": code, "current_password": pw}).json()
    return secret, body["recovery_codes"]


# ── #27 Passwort-Reset ───────────────────────────────────────────────────────

def test_reset_request_is_generic_and_issues_token(client, session_factory, monkeypatch):
    import routers.auth as auth_router
    monkeypatch.setattr(auth_router, "send_password_reset_email", lambda *a, **kw: True)
    _seed_user(session_factory, "r1", "pw")
    r = client.post("/auth/password-reset/request", json={"username": "r1"})
    assert r.status_code == 200
    with session_factory() as s:
        assert s.query(User).filter_by(id="r1").first().reset_token_hash
    # Unbekanntes Konto -> ebenfalls generisch 200 (keine Enumeration).
    r2 = client.post("/auth/password-reset/request", json={"username": "does-not-exist"})
    assert r2.status_code == 200


# ── 2026-07-25 (Generalaudit): Host-Header-Injection -> Password-Reset-
# Poisoning. Der Reset-Link wurde bisher aus dem (Client-kontrollierten!)
# Host-Header konstruiert -- ein Angreifer konnte auf dem OEFFENTLICHEN
# /auth/password-reset/request-Endpoint einen gueltigen Reset-Token fuer ein
# fremdes Konto ausloesen UND den Link auf eine Phishing-Domain umleiten,
# indem er den Host-Header manipuliert. Fix: config.public_base_url wird,
# wenn konfiguriert, IMMER bevorzugt (Header komplett ignoriert).

def test_reset_link_ignores_attacker_host_header_when_public_base_url_configured(
    client, session_factory, monkeypatch,
):
    from config import settings
    import services.mailer as mailer_mod

    monkeypatch.setattr(settings, "public_base_url", "https://trusted.example.test")
    _seed_user(session_factory, "r2", "pw", email="victim@example.test")

    captured = {}

    def _fake_send(to_email, full_name, link):
        captured["link"] = link
        return True

    monkeypatch.setattr(mailer_mod, "send_password_reset_email", _fake_send)
    import routers.auth as auth_router
    monkeypatch.setattr(auth_router, "send_password_reset_email", _fake_send)

    r = client.post(
        "/auth/password-reset/request",
        json={"username": "r2"},
        headers={"Host": "evil-attacker.test", "X-Forwarded-Host": "evil-attacker.test"},
    )
    assert r.status_code == 200
    assert captured["link"].startswith("https://trusted.example.test/")
    assert "evil-attacker.test" not in captured["link"]


def test_reset_link_falls_back_to_host_header_when_public_base_url_unset(
    client, session_factory, monkeypatch,
):
    from config import settings
    monkeypatch.setattr(settings, "public_base_url", None)
    _seed_user(session_factory, "r3", "pw", email="user3@example.test")

    captured = {}

    def _fake_send(to_email, full_name, link):
        captured["link"] = link
        return True

    import routers.auth as auth_router
    monkeypatch.setattr(auth_router, "send_password_reset_email", _fake_send)

    r = client.post("/auth/password-reset/request", json={"username": "r3"})
    assert r.status_code == 200
    # Backwards-Compat: unveraendertes Fallback-Verhalten (kein public_base_url
    # konfiguriert -- z.B. lokaler Tier-1-Desktop-Betrieb, kein Angriffsvektor).
    assert "/app/ares.html?reset=" in captured["link"]


def test_reset_link_not_sent_when_strict_mode_and_public_base_url_unset(
    client, session_factory, monkeypatch,
):
    """RECOV-001 (Codex-Audit 2026-08-27): sobald das Deployment tatsaechlich
    Multi-Tenant/extern erreichbar ist (hier simuliert per
    strict_tenant_isolation), ist der Host-Header-Fallback NICHT mehr
    harmlos -- ohne konfiguriertes public_base_url darf die Mail gar nicht
    erst mit einer potenziell vergifteten Origin versendet werden."""
    from config import settings
    monkeypatch.setattr(settings, "public_base_url", None)
    monkeypatch.setattr(settings, "strict_tenant_isolation", True, raising=False)
    _seed_user(session_factory, "r4", "pw", email="user4@example.test")

    import routers.auth as auth_router
    send_calls = []
    monkeypatch.setattr(
        auth_router, "send_password_reset_email",
        lambda *a, **kw: send_calls.append((a, kw)) or True,
    )

    r = client.post(
        "/auth/password-reset/request",
        json={"username": "r4"},
        headers={"Host": "evil-attacker.test"},
    )
    assert r.status_code == 200  # Anti-Enumeration bleibt gewahrt
    assert send_calls == []  # aber die Mail wurde NICHT versendet


def test_reset_link_not_sent_when_serve_main_frontend_and_public_base_url_unset(
    client, session_factory, monkeypatch,
):
    """Gleicher Fall wie oben, aber ueber das serve_main_frontend-Signal
    (Browser-/Tunnel-Hosting) statt strict_tenant_isolation."""
    from config import settings
    monkeypatch.setattr(settings, "public_base_url", None)
    monkeypatch.setattr(settings, "serve_main_frontend", True, raising=False)
    _seed_user(session_factory, "r5", "pw", email="user5@example.test")

    import routers.auth as auth_router
    send_calls = []
    monkeypatch.setattr(
        auth_router, "send_password_reset_email",
        lambda *a, **kw: send_calls.append((a, kw)) or True,
    )

    r = client.post(
        "/auth/password-reset/request",
        json={"username": "r5"},
        headers={"Host": "evil-attacker.test"},
    )
    assert r.status_code == 200
    assert send_calls == []


def test_reset_link_still_sent_in_strict_mode_when_public_base_url_configured(
    client, session_factory, monkeypatch,
):
    """Strict-Modus ist kein pauschales Versand-Verbot -- mit korrekt
    konfiguriertem public_base_url funktioniert der Versand wie gewohnt."""
    from config import settings
    monkeypatch.setattr(settings, "public_base_url", "https://trusted.example.test")
    monkeypatch.setattr(settings, "strict_tenant_isolation", True, raising=False)
    _seed_user(session_factory, "r6", "pw", email="user6@example.test")

    captured = {}
    import routers.auth as auth_router
    monkeypatch.setattr(
        auth_router, "send_password_reset_email",
        lambda to_email, full_name, link: captured.update(link=link) or True,
    )

    r = client.post("/auth/password-reset/request", json={"username": "r6"})
    assert r.status_code == 200
    assert captured["link"].startswith("https://trusted.example.test/")


def test_reset_confirm_sets_new_password_and_is_single_use(client, session_factory):
    _seed_user(session_factory, "r2", "oldpw")
    with session_factory() as s:
        ensure_account_recovery_columns(s)
        u = s.query(User).filter_by(id="r2").first()
        token = issue_reset_token(u)
        u.updated_at = _now()
        s.commit()
    r = client.post("/auth/password-reset/confirm", json={"token": token, "new_password": "newpw12345"})
    assert r.status_code == 200
    assert client.post("/auth/login", json={"username": "r2", "password": "oldpw"}).status_code == 401
    assert client.post("/auth/login", json={"username": "r2", "password": "newpw12345"}).status_code == 200
    # Token ist verbraucht -> zweiter Versuch scheitert.
    r2 = client.post("/auth/password-reset/confirm", json={"token": token, "new_password": "another1234"})
    assert r2.status_code == 400


def test_reset_confirm_rejects_invalid_token(client, session_factory):
    _seed_user(session_factory, "r3", "pw")
    r = client.post("/auth/password-reset/confirm", json={"token": "garbage", "new_password": "newpw12345"})
    assert r.status_code == 400


def test_reset_confirm_rejects_short_password(client, session_factory):
    _seed_user(session_factory, "r4", "pw")
    with session_factory() as s:
        u = s.query(User).filter_by(id="r4").first()
        token = issue_reset_token(u)
        s.commit()
    r = client.post("/auth/password-reset/confirm", json={"token": token, "new_password": "short"})
    assert r.status_code == 400


# ── #25 2FA-Recovery-Codes ───────────────────────────────────────────────────

def test_enable_returns_recovery_codes(client, session_factory):
    _seed_user(session_factory, "u1", "pw")
    _secret, codes = _enable_2fa(client, "u1", "pw")
    assert isinstance(codes, list) and len(codes) == 10
    assert all("-" in c for c in codes)


def test_login_with_recovery_code_works_and_is_single_use(client, session_factory):
    _seed_user(session_factory, "u2", "pw")
    _secret, codes = _enable_2fa(client, "u2", "pw")
    rc = codes[0]
    # Falscher/abwesender TOTP, aber gueltiger Recovery-Code -> Login ok.
    r = client.post("/auth/login", json={"username": "u2", "password": "pw", "totp_code": rc})
    assert r.status_code == 200
    # Derselbe Code ein zweites Mal -> abgelehnt (single-use).
    r2 = client.post("/auth/login", json={"username": "u2", "password": "pw", "totp_code": rc})
    assert r2.status_code == 401


def test_regenerate_invalidates_old_codes(client, session_factory, monkeypatch):
    _seed_user(session_factory, "u3", "pw")
    secret, codes = _enable_2fa(client, "u3", "pw")
    h = _headers(client, "u3", "pw", secret, monkeypatch)
    # H-219 C-G1-20: Rotation nur mit aktuellem Passwort und frischem Code
    # (naechster Zeitschritt, der Login-Code ist bereits verbraucht).
    further = time.time() + 30
    monkeypatch.setattr(time, "time", lambda: further)
    body = {"code": totp.totp_at(secret, time.time()), "current_password": "pw"}
    new = client.post("/auth/2fa/recovery/regenerate", headers=h, json=body).json()["recovery_codes"]
    assert set(new).isdisjoint(set(codes))
    # Alter Code greift nicht mehr.
    assert client.post("/auth/login", json={"username": "u3", "password": "pw", "totp_code": codes[0]}).status_code == 401
    # Neuer Code greift.
    assert client.post("/auth/login", json={"username": "u3", "password": "pw", "totp_code": new[0]}).status_code == 200


def test_recovery_status_counts_remaining(client, session_factory, monkeypatch):
    _seed_user(session_factory, "u4", "pw")
    secret, codes = _enable_2fa(client, "u4", "pw")
    h = _headers(client, "u4", "pw", secret, monkeypatch)
    st = client.get("/auth/2fa/recovery/status", headers=h).json()
    assert st["enabled"] is True and st["remaining"] == 10
    # Einen verbrauchen -> remaining sinkt.
    client.post("/auth/login", json={"username": "u4", "password": "pw", "totp_code": codes[0]})
    st2 = client.get("/auth/2fa/recovery/status", headers=h).json()
    assert st2["remaining"] == 9


def test_disable_clears_recovery_codes(client, session_factory, monkeypatch):
    _seed_user(session_factory, "u5", "pw")
    secret, codes = _enable_2fa(client, "u5", "pw")
    h = _headers(client, "u5", "pw", secret, monkeypatch)
    # Kontrollrunde 2026-09-21: weiterer Zeitschritt fuer den Disable-Code --
    # totp_last_counter/-hash werden endpointuebergreifend (Login, 2fa/
    # enable, 2fa/disable) auf demselben User-Feld verfolgt, sonst kollidiert
    # dieser Code mit dem soeben von _headers() verwendeten Login-Code.
    further = time.time() + 30
    monkeypatch.setattr(time, "time", lambda: further)
    code = totp.totp_at(secret, time.time())
    assert client.post("/auth/2fa/disable", headers=h, json={"code": code, "current_password": "pw"}).status_code == 200
    with session_factory() as s:
        assert not s.query(User).filter_by(id="u5").first().totp_recovery_codes


def test_regenerate_requires_2fa_active(client, session_factory):
    _seed_user(session_factory, "u6", "pw")
    h = _headers(client, "u6", "pw")
    r = client.post("/auth/2fa/recovery/regenerate", headers=h,
                    json={"code": "000000", "current_password": "pw"})
    assert r.status_code == 400


def test_recovery_columns_in_startup_migration():
    """Regression: das User-Modell selektiert reset_token_hash/totp_recovery_codes bei
    JEDEM Query (inkl. Login). Auf bestehenden DBs MUSS ensure_runtime_columns sie beim
    Start ergaenzen, sonst crasht der Login (OperationalError: no such column)."""
    db_src = (Path(__file__).resolve().parents[1] / "database.py").read_text(encoding="utf-8")
    for col in ("reset_token_hash", "reset_token_expires_at", "totp_recovery_codes"):
        assert f"('{col}', 'TEXT')" in db_src, f"{col} fehlt in ensure_runtime_columns (Startup-Migration)"
