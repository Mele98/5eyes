"""H-219 Abnahme: Login-Schutz fail-closed, duale Buckets, Datensparsamkeit,
zentrale Passwort-Policy, frische Wiederanmeldung fuer 2FA-Verwaltung und
Reset-Token erst nach angenommenem Versand.

Gegenproben: jeder der drei Guard-Fehlerpfade wieder auf "erlaubt" gesetzt,
der IP-Reset beim Erfolg wieder eingebaut oder eine Router-eigene Laengenzahl
macht mindestens einen Test hier rot (siehe H-219-Antwort).
"""
from __future__ import annotations

import datetime
import logging
import re
import sys
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import sessionmaker

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

import routers.auth as auth_router  # noqa: E402
import services.login_guard as lg  # noqa: E402
from config import Settings, settings  # noqa: E402
from database import Base, get_db  # noqa: E402
from main import app  # noqa: E402
from models.refresh_token import RefreshToken  # noqa: E402
from models.users import User  # noqa: E402
from services import totp  # noqa: E402
from services.auth import hash_password  # noqa: E402
from services.login_guard import LoginAttemptGuard, login_attempt_guard  # noqa: E402
from schemas.common import PASSWORD_MAX_BYTES, PASSWORD_MIN_CHARS, password_policy_violation  # noqa: E402


def _now() -> str:
    return datetime.datetime.now(datetime.UTC).isoformat().replace("+00:00", "Z")


@pytest.fixture()
def session_factory(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'h219.db'}", connect_args={"check_same_thread": False})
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
def _guard_on(monkeypatch):
    monkeypatch.setattr(settings, "login_rate_limit_enabled", True, raising=False)
    monkeypatch.setattr(settings, "login_max_attempts", 5, raising=False)
    monkeypatch.setattr(settings, "login_window_seconds", 60, raising=False)
    monkeypatch.setattr(settings, "login_lockout_seconds", 600, raising=False)
    login_attempt_guard._failures.clear()
    login_attempt_guard._locked_until.clear()
    yield
    login_attempt_guard._failures.clear()
    login_attempt_guard._locked_until.clear()


def _seed(SF, uid, password="Passwort-H219-1", email=None, totp_secret=None):
    with SF() as s:
        s.add(User(id=uid, username=uid, password_hash=hash_password(password), full_name=uid, email=email,
                   role="advisor", is_active=1, created_at=_now(), updated_at=_now(),
                   totp_secret=totp_secret, totp_enabled=1 if totp_secret else 0))
        s.commit()


def _login(client, uid, password="Passwort-H219-1", **extra):
    return client.post("/auth/login", json={"username": uid, "password": password, **extra})


class _Boom:
    def begin(self):
        raise OperationalError("SELECT geheim", {}, Exception("db weg"))


def _unavailable(op):
    def _raise(*_a, **_k):
        raise lg.guard_unavailable(op)
    return _raise


def _assert_typed_503(response):
    assert response.status_code == 503, response.text
    detail = response.json()["detail"]
    assert detail["reason_code"] == "AUTHENTICATION_GUARD_UNAVAILABLE"
    assert "access_token" not in response.json()
    assert "geheim" not in response.text and "db weg" not in response.text and "SELECT" not in response.text


def _refresh_rows(SF, uid):
    with SF() as s:
        return s.query(RefreshToken).filter(RefreshToken.user_id == uid).count()


# ── SG1-G1: fail-closed in allen drei Operationen, kein Token ────────────────

def test_guard_storage_down_blocks_login_without_token(client, session_factory, monkeypatch):
    _seed(session_factory, "fc1")
    monkeypatch.setattr(login_attempt_guard, "_engine", _Boom())
    _assert_typed_503(_login(client, "fc1"))
    _assert_typed_503(_login(client, "fc1", password="falsch-falsch"))
    assert _refresh_rows(session_factory, "fc1") == 0


def test_register_failure_error_is_visible_before_401(client, session_factory, monkeypatch):
    _seed(session_factory, "fc2")
    monkeypatch.setattr(login_attempt_guard, "register_failure", _unavailable("register_failure"))
    _assert_typed_503(_login(client, "fc2", password="falsch-falsch"))


def test_register_success_error_blocks_token(client, session_factory, monkeypatch):
    _seed(session_factory, "fc3")
    monkeypatch.setattr(login_attempt_guard, "register_success", _unavailable("register_success"))
    _assert_typed_503(_login(client, "fc3"))
    assert _refresh_rows(session_factory, "fc3") == 0
    with session_factory() as s:
        assert s.get(User, "fc3").last_login_at is None


def test_positive_controls_login_wrong_password_and_lockout(client, session_factory):
    _seed(session_factory, "fc4")
    assert _login(client, "fc4").status_code == 200
    for _ in range(4):
        assert _login(client, "fc4", password="falsch-falsch").status_code == 401
    assert _login(client, "fc4", password="falsch-falsch").status_code == 401  # 5. Fehlversuch sperrt
    locked = _login(client, "fc4")
    assert locked.status_code == 429 and int(locked.headers["Retry-After"]) > 0


def test_self_probe_writes_reads_and_removes_only_its_own_row(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'probe.db'}")
    guard = LoginAttemptGuard(engine=engine)
    guard.register_failure("bestand")
    guard.self_probe()
    with engine.connect() as conn:
        keys = [r[0] for r in conn.execute(text("SELECT key FROM login_attempts"))]
        locks = conn.execute(text("SELECT COUNT(*) FROM login_lockouts")).scalar_one()
    assert keys == [LoginAttemptGuard._normalize("bestand")] and locks == 0
    with pytest.raises(lg.LoginGuardUnavailable):
        LoginAttemptGuard(engine=_Boom()).self_probe()
    engine.dispose()


def test_production_and_packaged_refuse_disabled_login_guard(monkeypatch):
    monkeypatch.delattr(sys, "frozen", raising=False)
    with pytest.raises(ValueError, match="login_rate_limit_enabled"):
        Settings(app_env="production", secret_key="s" * 64, optimizer_mode="stochastic",
                 database_url="postgresql://u:p@db.invalid/ares", strict_tenant_isolation=True,
                 cors_origins=["https://ares.example.test"], login_rate_limit_enabled=False)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setenv("DESKTOP_LAUNCH_TOKEN", "a" * 64)  # H-224: setzt die EXE je Start
    with pytest.raises(ValueError, match="login_rate_limit_enabled"):
        Settings(app_env="development", login_rate_limit_enabled=False)
    Settings(app_env="development")  # Positivkontrolle: Standard ist aktiv
    monkeypatch.delattr(sys, "frozen", raising=False)
    Settings(app_env="development", login_rate_limit_enabled=False)  # Entwicklung/Tests duerfen


def test_startup_reason_is_registered_in_backend_and_shell():
    from core.startup_status import STARTUP_REASONS
    root = BACKEND_ROOT.parent / "ares-desktop"
    assert STARTUP_REASONS["AUTHENTICATION_GUARD_UNAVAILABLE"] == ("auth_guard_unavailable", True)
    assert "AUTHENTICATION_GUARD_UNAVAILABLE: ['auth_guard_unavailable', true]" in (root / "startup-status.js").read_text(encoding="utf-8")
    assert "AUTHENTICATION_GUARD_UNAVAILABLE: {" in (root / "main.js").read_text(encoding="utf-8")
    main_src = (BACKEND_ROOT / "main.py").read_text(encoding="utf-8")
    assert main_src.index("run_login_guard_startup_probe()") > main_src.index("init_db()")


# ── SG1-G2: duale Buckets, kein IP-Reset durch fremden Erfolg ────────────────

def test_own_success_no_longer_resets_the_shared_source_bucket(client, session_factory):
    """Vorher: 4 Fehlversuche auf fremde Konten, dann eigene erfolgreiche
    Anmeldung -> IP-Zaehler geloescht -> unbegrenzt weiterprobieren."""
    _seed(session_factory, "angreifer")
    for victim in ("opfer1", "opfer2", "opfer3", "opfer4"):
        assert _login(client, victim, password="falsch-falsch").status_code == 401
    assert _login(client, "angreifer").status_code == 200
    assert _login(client, "opfer5", password="falsch-falsch").status_code == 401  # 5. Fehlversuch der Quelle
    assert _login(client, "opfer6", password="falsch-falsch").status_code == 429


def test_identity_bucket_holds_across_changing_source_addresses(client, session_factory, monkeypatch):
    _seed(session_factory, "wander")
    addresses = iter(f"198.51.100.{i}" for i in range(1, 50))
    monkeypatch.setattr(auth_router, "_extract_client_ip", lambda _request: next(addresses))
    for _ in range(5):
        assert _login(client, "wander", password="falsch-falsch").status_code == 401
    assert _login(client, "wander").status_code == 429


def test_users_behind_one_address_keep_separate_identity_counters(client, session_factory):
    _seed(session_factory, "kollegin")
    _seed(session_factory, "kollege")
    for _ in range(3):
        assert _login(client, "kollegin", password="falsch-falsch").status_code == 401
    assert _login(client, "kollege").status_code == 200  # eigener Erfolg, eigener Bucket
    assert _login(client, "kollegin").status_code == 200


def test_unknown_and_known_accounts_answer_identically_and_both_hash(client, session_factory, monkeypatch):
    _seed(session_factory, "bekannt")
    calls = []
    real = auth_router.verify_password
    monkeypatch.setattr(auth_router, "verify_password", lambda pw, h: calls.append(1) or real(pw, h))
    known = _login(client, "bekannt", password="falsch-falsch")
    unknown = _login(client, "gibtsnicht", password="falsch-falsch")
    assert (known.status_code, known.json()) == (unknown.status_code, unknown.json())
    assert len(calls) == 2  # unbekanntes Konto durchlaeuft denselben bcrypt-Aufwand


# ── C-G1-21: keine Rohkennung in Guard-Tabelle oder Log ──────────────────────

def test_no_raw_identity_in_guard_table_or_log(client, session_factory, caplog):
    nasty = "Evil\r\nINJECT@example.test" + "x" * 300
    with caplog.at_level(logging.WARNING):
        assert _login(client, nasty, password="falsch-falsch").status_code == 401
    log_text = "\n".join(r.getMessage() for r in caplog.records)
    assert "INJECT" not in log_text and "Evil" not in log_text and "testclient" not in log_text
    assert re.search(r"identity_ref=[0-9a-f]{12}", log_text)
    engine = lg._get_guard_engine()
    with engine.connect() as conn:
        keys = [r[0] for r in conn.execute(text("SELECT key FROM login_attempts"))]
    assert keys and all(k.startswith("h1:") and "inject" not in k.lower() and "testclient" not in k for k in keys)


# ── SG1-G3: eine Passwort-Policy auf allen Pfaden ────────────────────────────

def test_policy_boundaries_and_multibyte():
    assert password_policy_violation("a" * (PASSWORD_MIN_CHARS - 1))[0] == "password_too_short"
    assert password_policy_violation("a" * PASSWORD_MIN_CHARS) is None
    assert password_policy_violation("ä" * (PASSWORD_MAX_BYTES // 2)) is None  # genau 72 Byte
    assert password_policy_violation("ä" * (PASSWORD_MAX_BYTES // 2 + 1))[0] == "password_too_long"


def test_no_setting_path_keeps_its_own_length_number():
    """Mutationsschutz: kein Router/Schema prueft die Passwortlaenge selbst."""
    router_pattern = re.compile(r"len\(\(?(?:body\.)?(?:new_)?password[^)]*\)\)?\s*[<>]")
    for rel in ("routers/auth.py", "routers/clients.py"):
        src = (BACKEND_ROOT / rel).read_text(encoding="utf-8")
        assert not router_pattern.search(src), rel
        if rel == "routers/clients.py":
            # K-27: dieser Router setzt gar kein Passwort mehr (der Kunde setzt es
            # selbst ueber /auth/invite/accept, dort greift die zentrale Policy).
            assert "hash_password(" not in src and "password_hash=hash" not in src, rel
            continue
        assert "password_policy_violation(" in src, rel
    schema = (BACKEND_ROOT / "schemas" / "users.py").read_text(encoding="utf-8")
    bodies = re.findall(r"def validate_password\(cls, value: str\) -> str:\n(.*?)\n\n", schema, re.S)
    assert len(bodies) == 4 and all(b.strip() == "return _enforce_password_policy(value)" for b in bodies)
    assert '"password_too_short"' not in schema and "> 72" not in schema


@pytest.mark.parametrize("password,ok", [("123456789", False), ("1234567890", True), ("ä" * 37, False)])
def test_same_verdict_on_change_reset_and_schema_paths(client, session_factory, password, ok):
    from pydantic import ValidationError
    from schemas.users import InviteAccept, UserCreate, UserPasswordReset
    from services.account_recovery import ensure_account_recovery_columns, issue_reset_token

    for model, kwargs in ((UserCreate, {"username": "u", "full_name": "U"}), (UserPasswordReset, {}),
                          (InviteAccept, {"token": "t"})):
        field = "new_password" if model is UserPasswordReset else "password"
        try:
            model(**{field: password, **kwargs})
            verdict = True
        except ValidationError:
            verdict = False
        assert verdict is ok, model.__name__
    _seed(session_factory, "pol")
    token = client.post("/auth/login", json={"username": "pol", "password": "Passwort-H219-1"}).json()["access_token"]
    changed = client.post("/auth/change-password", headers={"Authorization": f"Bearer {token}"},
                          json={"current_password": "Passwort-H219-1", "new_password": password})
    assert (changed.status_code == 200) is ok, changed.text
    _seed(session_factory, "pol2")
    with session_factory() as s:
        ensure_account_recovery_columns(s)
        user = s.get(User, "pol2")
        reset = issue_reset_token(user)
        s.commit()
    confirmed = client.post("/auth/password-reset/confirm", json={"token": reset, "new_password": password})
    assert (confirmed.status_code == 200) is ok, confirmed.text


# ── SG1-G4: frische Wiederanmeldung fuer die Faktorverwaltung ────────────────

def _enable_2fa(client, uid, password="Passwort-H219-1"):
    token = _login(client, uid, password).json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}
    secret = client.post("/auth/2fa/setup", headers=headers).json()["secret"]
    enabled = client.post("/auth/2fa/enable", headers=headers,
                          json={"code": totp.totp_at(secret, time.time()), "current_password": password})
    assert enabled.status_code == 200, enabled.text
    return headers, secret, enabled.json()["recovery_codes"]


def test_stolen_bearer_alone_cannot_rotate_recovery_codes(client, session_factory, monkeypatch):
    _seed(session_factory, "dieb")
    headers, secret, codes = _enable_2fa(client, "dieb")
    later = time.time() + 60
    monkeypatch.setattr(time, "time", lambda: later)
    code = totp.totp_at(secret, time.time())
    assert client.post("/auth/2fa/recovery/regenerate", headers=headers).status_code == 422
    wrong = client.post("/auth/2fa/recovery/regenerate", headers=headers,
                        json={"code": code, "current_password": "geraten-geraten"})
    assert wrong.status_code == 400  # K-P2: abgelehnte Eingabe, Sitzung bleibt (vorher 401)
    with session_factory() as s:
        before = s.get(User, "dieb").totp_recovery_codes
    ok = client.post("/auth/2fa/recovery/regenerate", headers=headers,
                     json={"code": code, "current_password": "Passwort-H219-1"})
    assert ok.status_code == 200 and set(ok.json()["recovery_codes"]).isdisjoint(codes)
    replay = client.post("/auth/2fa/recovery/regenerate", headers=headers,
                         json={"code": code, "current_password": "Passwort-H219-1"})
    assert replay.status_code == 400  # derselbe Code: hoechstens eine Rotation
    with session_factory() as s:
        assert s.get(User, "dieb").totp_recovery_codes != before


def test_enable_and_disable_require_current_password(client, session_factory, monkeypatch):
    _seed(session_factory, "faktor")
    token = _login(client, "faktor").json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}
    secret = client.post("/auth/2fa/setup", headers=headers).json()["secret"]
    no_pw = client.post("/auth/2fa/enable", headers=headers,
                        json={"code": totp.totp_at(secret, time.time()), "current_password": "falsch-falsch"})
    assert no_pw.status_code == 400  # K-P2: abgelehnte Eingabe, Sitzung bleibt (vorher 401)
    headers, secret, _codes = _enable_2fa(client, "faktor")
    later = time.time() + 60
    monkeypatch.setattr(time, "time", lambda: later)
    denied = client.post("/auth/2fa/disable", headers=headers,
                         json={"code": totp.totp_at(secret, time.time()), "current_password": "falsch-falsch"})
    assert denied.status_code == 400  # K-P2: abgelehnte Eingabe, Sitzung bleibt (vorher 401)
    with session_factory() as s:
        assert s.get(User, "faktor").totp_enabled


def test_frontend_sends_password_and_builds_field_without_html_sinks():
    root = BACKEND_ROOT.parent / "ares-desktop"
    module = (root / "frontend" / "twofa-reauth.js").read_text(encoding="utf-8")
    for endpoint in ("/auth/2fa/enable", "/auth/2fa/disable", "/auth/2fa/recovery/regenerate"):
        assert f"API.post('{endpoint}', body)" in module
    assert "current_password" in module and "innerHTML" not in module and "insertAdjacentHTML" not in module
    loader = (root / "frontend" / "desktop-api.js").read_text(encoding="utf-8")
    assert loader.count("script.src = './twofa-reauth.js';") == 1
    assert '"frontend/twofa-reauth.js"' in (root / "package.json").read_text(encoding="utf-8")


# ── SG1-G5: Reset-Token erst nach angenommenem Versand ───────────────────────

def _reset_hash(SF, uid):
    with SF() as s:
        return s.get(User, uid).reset_token_hash


def test_undeliverable_reset_stores_no_token_and_keeps_previous(client, session_factory, monkeypatch):
    monkeypatch.setattr(settings, "public_base_url", "https://ares.example.test")
    _seed(session_factory, "rs1", email="rs1@example.test")
    monkeypatch.setattr(auth_router, "send_password_reset_email", lambda *a, **k: True)
    first = client.post("/auth/password-reset/request", json={"username": "rs1"})
    delivered = _reset_hash(session_factory, "rs1")
    assert delivered
    monkeypatch.setattr(auth_router, "send_password_reset_email", lambda *a, **k: False)
    second = client.post("/auth/password-reset/request", json={"username": "rs1"})
    assert _reset_hash(session_factory, "rs1") == delivered  # vorheriger, zugestellter Reset bleibt
    assert first.json() == second.json()


def test_missing_trusted_base_stores_no_token(client, session_factory, monkeypatch):
    monkeypatch.setattr(settings, "public_base_url", None)
    monkeypatch.setattr(settings, "strict_tenant_isolation", True, raising=False)
    _seed(session_factory, "rs2", email="rs2@example.test")
    sent = []
    monkeypatch.setattr(auth_router, "send_password_reset_email", lambda *a, **k: sent.append(a) or True)
    response = client.post("/auth/password-reset/request", json={"username": "rs2"})
    assert response.status_code == 200 and sent == []
    assert _reset_hash(session_factory, "rs2") is None


# ── CI-Befund #965: App und Guard teilen im Produkt EINE SQLite-Datei ────────
# Der Replay-Eintrag (UPDATE auf users, auch bei 0 Zeilen) haelt in SQLite die
# Schreibsperre der App-Transaktion; ein Guard-Schreibzugriff ueber die eigene
# Verbindung wartete bis zum Timeout. Fail-open hatte das verdeckt (Zaehler
# wurden nie geloescht), fail-closed machte daraus 503. Fix: App-Transaktion vor
# jedem Guard-Schreibzugriff nach dem Replay-Eintrag abschliessen.

@pytest.fixture()
def shared_db(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'shared.db'}",
                           connect_args={"check_same_thread": False, "timeout": 2})
    SF = sessionmaker(autocommit=False, autoflush=False, expire_on_commit=False, bind=engine)
    Base.metadata.create_all(bind=engine)
    monkeypatch.setattr(login_attempt_guard, "_engine", engine)

    def override_db():
        with SF() as s:
            yield s
    app.dependency_overrides[get_db] = override_db
    with TestClient(app) as c:
        yield c, SF
    app.dependency_overrides.clear()
    engine.dispose()


def test_shared_sqlite_file_2fa_flows_do_not_deadlock_the_guard(shared_db, monkeypatch):
    client, SF = shared_db
    _seed(SF, "geteilt")
    headers, secret, _codes = _enable_2fa(client, "geteilt")  # enable: Replay-Eintrag + register_success
    later = time.time() + 60
    monkeypatch.setattr(time, "time", lambda: later)
    code = totp.totp_at(secret, time.time())
    ok = _login(client, "geteilt", totp_code=code)
    assert ok.status_code == 200, ok.text  # Login mit Replay-Eintrag + register_success
    replay = _login(client, "geteilt", totp_code=code)
    assert replay.status_code == 401, replay.text  # Replay -> 401 (nicht 503)
    even_later = time.time() + 60
    monkeypatch.setattr(time, "time", lambda: even_later)
    regen = client.post("/auth/2fa/recovery/regenerate", headers=headers,
                        json={"code": totp.totp_at(secret, time.time()), "current_password": "Passwort-H219-1"})
    assert regen.status_code == 200, regen.text
