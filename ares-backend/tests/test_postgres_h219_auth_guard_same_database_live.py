"""H-219 / C-H219-01 live auf PostgreSQL: App und Login-Guard auf derselben DB.

Echte Alembic-Kette in ein Wegwerf-Schema, Boot-RLS-Plan, danach laufen App-
Sessions UND Guard ueber die normale App-Rolle (LOGIN NOSUPERUSER NOBYPASSRLS),
aber ueber zwei getrennte Engines (= getrennte Verbindungen):

* Erfolg: Login, 2FA-Aktivierung und 2FA-Login liefern 200 -- der Guard
  schreibt nach dem App-Replay-Eintrag, ohne zu blockieren;
* Fehler: falsches Passwort und ungueltiger Refresh liefern 401, die Zaehler
  sind wirklich persistiert (Positivkontrolle ueber eine dritte Verbindung),
  die Sperre greift nach ``login_max_attempts`` mit 429;
* Ausfall: der App-Rolle wird das Schreiben in die Guard-Tabellen entzogen ->
  503 ``AUTHENTICATION_GUARD_UNAVAILABLE``, kein Access-/Refresh-Token, keine
  Login-Markierung.

Uebersprungen ohne ``POSTGRES_TEST_DATABASE_URL``; im CI-Job ``postgres-rls``
ist die Variable gesetzt und der Test Pflicht.
"""
from __future__ import annotations

import datetime
import os
import sys
import time
import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker

POSTGRES_URL = os.getenv("POSTGRES_TEST_DATABASE_URL")

pytestmark = pytest.mark.skipif(
    not POSTGRES_URL,
    reason="POSTGRES_TEST_DATABASE_URL nicht gesetzt; ohne echtes Postgres nicht pruefbar",
)

BACKEND_ROOT = Path(__file__).resolve().parents[1]
for _path in (str(BACKEND_ROOT), str(BACKEND_ROOT / "tests")):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from config import settings  # noqa: E402
from database import get_db  # noqa: E402
from main import app  # noqa: E402
from models.refresh_token import RefreshToken  # noqa: E402
from models.tenant import DEFAULT_TENANT_ID, Tenant  # noqa: E402
from models.users import User  # noqa: E402
from services import totp  # noqa: E402
from services.auth import hash_password  # noqa: E402
from services.login_guard import login_attempt_guard  # noqa: E402
from services.postgres_rls import ensure_postgres_rls_policies  # noqa: E402
from services.tenant_context import attach_tenant_context_reset, set_tenant_context  # noqa: E402
from tests.test_postgres_mandate_evidence_tenant_boundary_live import (  # noqa: E402
    _alembic_cfg,
    _qi,
    _scoped_url,
)

PASSWORD = "Passwort-H219-PG-1"
GUARD_TABLES = ("login_attempts", "login_lockouts")


def _now() -> str:
    return datetime.datetime.now(datetime.UTC).isoformat().replace("+00:00", "Z")


@pytest.fixture()
def pg_auth(monkeypatch):
    import psycopg  # noqa: F401 -- bei gesetzter URL Pflicht: fehlender Treiber ist ein Fehler, kein Skip
    from alembic import command

    assert POSTGRES_URL is not None
    token = uuid.uuid4().hex[:12]
    schema, role, password = f"h219_{token}", f"h219_app_{token}", f"pw_{token}"
    admin = create_engine(POSTGRES_URL, future=True)
    with admin.begin() as conn:
        conn.execute(text(f"CREATE SCHEMA {_qi(schema)}"))
    scoped = _scoped_url(POSTGRES_URL, schema)
    owner = create_engine(scoped, future=True)
    app_engine = guard_engine = None
    try:
        command.upgrade(_alembic_cfg(scoped), "head")
        with sessionmaker(bind=owner, autoflush=False)() as seed:
            if seed.get(Tenant, DEFAULT_TENANT_ID) is None:
                seed.add(Tenant(id=DEFAULT_TENANT_ID, display_name="Standard", slug=f"std-{token}",
                                created_at=_now(), updated_at=_now()))
                seed.commit()
        with owner.begin() as conn:
            ensure_postgres_rls_policies(conn)
            conn.execute(text(f"CREATE ROLE {_qi(role)} LOGIN NOSUPERUSER NOBYPASSRLS PASSWORD '{password}'"))
            conn.execute(text(f"GRANT USAGE ON SCHEMA {_qi(schema)} TO {_qi(role)}"))
            conn.execute(text(
                f"GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA {_qi(schema)} TO {_qi(role)}"))
            conn.execute(text(f"GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA {_qi(schema)} TO {_qi(role)}"))
        app_url = make_url(scoped).set(username=role, password=password).render_as_string(hide_password=False)
        # Zwei getrennte Engines derselben App-Rolle: App-Sessions und Guard
        # teilen die Datenbank, aber nie eine Verbindung oder Transaktion.
        app_engine = create_engine(app_url, future=True)
        attach_tenant_context_reset(app_engine)
        guard_engine = create_engine(app_url, future=True)
        SF = sessionmaker(bind=app_engine, autocommit=False, autoflush=False, expire_on_commit=False)

        monkeypatch.setattr(settings, "login_rate_limit_enabled", True, raising=False)
        monkeypatch.setattr(settings, "login_max_attempts", 3, raising=False)
        monkeypatch.setattr(settings, "login_window_seconds", 60, raising=False)
        monkeypatch.setattr(settings, "login_lockout_seconds", 600, raising=False)
        monkeypatch.setattr(login_attempt_guard, "_engine", guard_engine)
        login_attempt_guard._failures.clear()
        login_attempt_guard._locked_until.clear()

        def override_db():
            with SF() as session:
                yield session

        app.dependency_overrides[get_db] = override_db
        try:
            with TestClient(app) as client:
                yield client, SF, owner, scoped, role
        finally:
            app.dependency_overrides.clear()
            login_attempt_guard._failures.clear()
            login_attempt_guard._locked_until.clear()
    finally:
        for engine in (app_engine, guard_engine):
            if engine is not None:
                engine.dispose()
        owner.dispose()
        with admin.begin() as conn:
            conn.execute(text(f"DROP SCHEMA IF EXISTS {_qi(schema)} CASCADE"))
            conn.execute(text(f"DROP ROLE IF EXISTS {_qi(role)}"))
        admin.dispose()


def _seed(SF, uid: str) -> None:
    with SF() as session:
        set_tenant_context(session, DEFAULT_TENANT_ID)
        session.add(User(id=uid, username=uid, password_hash=hash_password(PASSWORD), full_name=uid,
                         role="advisor", is_active=1, tenant_id=DEFAULT_TENANT_ID,
                         created_at=_now(), updated_at=_now()))
        session.commit()


def _login(client, uid: str, password: str = PASSWORD, **extra):
    return client.post("/auth/login", json={"username": uid, "password": password, **extra})


def _guard_rows(scoped: str) -> tuple[int, int]:
    """Dritte, unabhaengige Verbindung: was hat der Guard wirklich persistiert?"""
    probe = create_engine(scoped, future=True)
    try:
        with probe.connect() as conn:
            attempts = conn.execute(text("SELECT count(*) FROM login_attempts")).scalar_one()
            locks = conn.execute(text("SELECT count(*) FROM login_lockouts")).scalar_one()
        return int(attempts), int(locks)
    finally:
        probe.dispose()


def _user(SF, uid: str):
    with SF() as session:
        set_tenant_context(session, DEFAULT_TENANT_ID)
        user = session.get(User, uid)
        tokens = session.query(RefreshToken).filter(RefreshToken.user_id == uid).count()
        return user.last_login_at, tokens


def test_postgres_h219_guard_runs_as_normal_app_role(pg_auth):
    _client, _SF, _owner, _scoped, role = pg_auth
    with login_attempt_guard._engine.connect() as conn:
        current, superuser, bypass = conn.execute(text(
            "SELECT current_user, rolsuper, rolbypassrls FROM pg_roles WHERE rolname = current_user"
        )).one()
    assert current == role and superuser is False and bypass is False


def test_postgres_h219_guard_success_same_database(pg_auth, monkeypatch):
    client, SF, _owner, scoped, _role = pg_auth
    _seed(SF, "pg-ok")
    assert _login(client, "pg-ok", password="falsch-falsch-1").status_code == 401
    assert _guard_rows(scoped)[0] == 2  # Positivkontrolle: Identitaets- und Quell-Bucket persistiert

    ok = _login(client, "pg-ok")
    assert ok.status_code == 200, ok.text
    assert ok.json()["access_token"] and ok.json()["refresh_token"]
    assert _guard_rows(scoped)[0] == 1  # Erfolg loescht nur den Identitaets-Bucket

    rotated = client.post("/auth/refresh", json={"refresh_token": ok.json()["refresh_token"]})
    assert rotated.status_code == 200, rotated.text  # Vor-Login-Lesung + Rotation unter RLS
    me = client.get("/auth/me", headers={"Authorization": f"Bearer {rotated.json()['access_token']}"})
    assert me.status_code == 200 and me.json()["username"] == "pg-ok"  # Token-Pruefung unter RLS

    headers = {"Authorization": f"Bearer {ok.json()['access_token']}"}
    secret = client.post("/auth/2fa/setup", headers=headers).json()["secret"]
    enabled = client.post("/auth/2fa/enable", headers=headers,
                          json={"code": totp.totp_at(secret, time.time()), "current_password": PASSWORD})
    assert enabled.status_code == 200, enabled.text  # Replay-Eintrag + register_success

    later = time.time() + 60
    monkeypatch.setattr(time, "time", lambda: later)
    second = _login(client, "pg-ok", totp_code=totp.totp_at(secret, time.time()))
    assert second.status_code == 200, second.text  # 2FA-Login mit Replay-Eintrag + register_success
    last_login, tokens = _user(SF, "pg-ok")
    assert last_login is not None and tokens >= 2


def test_postgres_h219_guard_failure_same_database(pg_auth):
    client, SF, _owner, scoped, _role = pg_auth
    _seed(SF, "pg-fail")
    for _ in range(3):
        assert _login(client, "pg-fail", password="falsch-falsch-1").status_code == 401
    attempts, locks = _guard_rows(scoped)
    assert attempts == 6 and locks >= 1  # Zaehler und Sperre liegen wirklich in PostgreSQL

    locked = _login(client, "pg-fail")
    assert locked.status_code == 429, locked.text  # auch das richtige Passwort bleibt gesperrt
    assert "access_token" not in locked.json()

    before = _guard_rows(scoped)[0]
    refresh = client.post("/auth/refresh", json={"refresh_token": "ungueltig-" + uuid.uuid4().hex})
    assert refresh.status_code == 401, refresh.text
    assert _guard_rows(scoped)[0] == before + 1  # Refresh-Fehler zaehlt im eigenen Bucket


@pytest.mark.parametrize("privileges", ["INSERT, UPDATE, DELETE", "ALL"])
def test_postgres_h219_guard_unavailable_blocks_token(pg_auth, privileges):
    """Schreib- oder auch Leseausfall des Guards: immer typisiertes 503, nie Token."""
    client, SF, owner, scoped, role = pg_auth
    _seed(SF, "pg-down")
    with owner.begin() as conn:
        for table in GUARD_TABLES:
            conn.execute(text(f"REVOKE {privileges} ON {_qi(table)} FROM {_qi(role)}"))

    for response in (_login(client, "pg-down"), _login(client, "pg-down", password="falsch-falsch-1")):
        assert response.status_code == 503, response.text
        body = response.json()
        assert body["detail"]["reason_code"] == "AUTHENTICATION_GUARD_UNAVAILABLE"
        assert "access_token" not in body and "refresh_token" not in body
        assert "permission denied" not in response.text.lower() and "login_attempts" not in response.text

    last_login, tokens = _user(SF, "pg-down")
    assert last_login is None and tokens == 0
    assert _guard_rows(scoped) == (0, 0)



def test_postgres_h219_tenant_context_survives_commit(pg_auth):
    """Ein ``commit()`` mitten im Request gibt die Verbindung an den Pool zurueck
    (GUC-Reset). Die naechste Transaktion derselben Session muss den Mandanten
    wieder tragen -- sonst sieht sie unter FORCE RLS keine Zeile."""
    _client, SF, _owner, _scoped, _role = pg_auth
    _seed(SF, "pg-ctx")
    with SF() as session:
        set_tenant_context(session, DEFAULT_TENANT_ID)
        session.commit()
        assert session.execute(text("SELECT count(*) FROM users WHERE id = 'pg-ctx'")).scalar_one() == 1
        session.rollback()
        assert session.execute(text("SELECT count(*) FROM users WHERE id = 'pg-ctx'")).scalar_one() == 1


def test_postgres_h219_negative_control_without_reapply_commit_loses_tenant(pg_auth, monkeypatch):
    """Gegenprobe: ohne Wiederanwendung nach ``begin`` ist der Mandant nach dem
    Commit weg (genau der Fehler, der den Login auf PostgreSQL brach)."""
    from sqlalchemy import event
    from sqlalchemy.orm import Session

    from services import tenant_context

    _client, SF, _owner, _scoped, _role = pg_auth
    _seed(SF, "pg-ctx-neg")
    event.remove(Session, "after_begin", tenant_context._reapply_context_after_begin)
    try:
        with SF() as session:
            set_tenant_context(session, DEFAULT_TENANT_ID)
            session.commit()
            assert session.execute(text("SELECT count(*) FROM users WHERE id = 'pg-ctx-neg'")).scalar_one() == 0
    finally:
        event.listen(Session, "after_begin", tenant_context._reapply_context_after_begin)


def test_postgres_h219_negative_control_login_without_auth_lookup_sees_no_user(pg_auth, monkeypatch):
    """Gegenprobe: ohne die eng begrenzte Vor-Login-Lesung findet die normale
    App-Rolle unter FORCE RLS keinen Benutzer (Login waere unmoeglich)."""
    import contextlib

    import services.auth as auth_service

    client, SF, _owner, _scoped, _role = pg_auth
    _seed(SF, "pg-neg")
    monkeypatch.setattr(auth_service, "operator_bypass", lambda _db: contextlib.nullcontext())
    assert _login(client, "pg-neg").status_code == 401


# ── Ersatzpruefung (Review R1-1 bis R1-3) ───────────────────────────────────

def _seed_account(owner, uid: str, *, role: str, tenant_id):
    """Konto direkt ueber den Owner anlegen (Betreiberkonten haben keinen Mandanten)."""
    with sessionmaker(bind=owner, autoflush=False)() as session:
        session.execute(text("SELECT set_config('app.rls_bypass', 'on', false)"))
        if tenant_id and session.get(Tenant, tenant_id) is None:
            session.add(Tenant(id=tenant_id, display_name=tenant_id, slug=f"{tenant_id}-slug",
                               created_at=_now(), updated_at=_now()))
            session.flush()
        session.add(User(id=uid, username=uid, password_hash=hash_password(PASSWORD), full_name=uid,
                         role=role, is_active=1, tenant_id=tenant_id, created_at=_now(), updated_at=_now()))
        session.commit()


@pytest.mark.parametrize("role,tenant", [("super_admin", None), ("super_admin", DEFAULT_TENANT_ID), ("admin", None)])
def test_postgres_h219_operator_and_tenantless_accounts_can_log_in(pg_auth, role, tenant):
    """R1-1: Betreiber-/Systemkonten sahen ihre eigene Zeile nach der Bindung
    nicht mehr -> StaleDataError (500) beim Schreiben von last_login_at."""
    client, _SF, owner, _scoped, _role = pg_auth
    uid = f"op-{role}-{tenant or 'none'}".replace("_", "-")
    _seed_account(owner, uid, role=role, tenant_id=tenant)
    ok = _login(client, uid)
    assert ok.status_code == 200, ok.text
    me = client.get("/auth/me", headers={"Authorization": f"Bearer {ok.json()['access_token']}"})
    assert me.status_code == 200, me.text


def test_postgres_h219_bootstrap_admin_on_empty_database(pg_auth):
    """R1-3: der Admin-Insert der Ersteinrichtung wurde unter RLS abgewiesen."""
    client, SF, _owner, _scoped, _role = pg_auth
    assert client.get("/auth/bootstrap-status").json().get("setup_required") is True
    created = client.post("/auth/bootstrap-admin", json={
        "username": "erster-admin", "password": "Passwort-H219-Boot-1", "full_name": "Erster Admin"})
    assert created.status_code == 201, created.text
    assert created.json()["access_token"]
    assert client.get("/auth/bootstrap-status").json().get("setup_required") is False
    again = client.post("/auth/bootstrap-admin", json={
        "username": "zweiter-admin", "password": "Passwort-H219-Boot-2", "full_name": "Zweiter"})
    assert again.status_code == 409, again.text


def test_postgres_h219_calendar_feed_resolves_token_under_rls(pg_auth):
    """R1-3: der oeffentliche Kalender-Feed fand das Konto unter RLS nie (immer 404)."""
    from services.review_calendar_feed import issue_calendar_feed_token

    client, SF, _owner, _scoped, _role = pg_auth
    _seed(SF, "pg-cal")
    with SF() as session:
        set_tenant_context(session, DEFAULT_TENANT_ID)
        token = issue_calendar_feed_token(session.get(User, "pg-cal"))
        session.commit()
    feed = client.get(f"/calendar/reviews.ics?token={token}")
    assert feed.status_code == 200, feed.text
    assert "BEGIN:VCALENDAR" in feed.text
    assert client.get("/calendar/reviews.ics?token=falsch").status_code == 404


def test_postgres_h219_failed_bypass_is_not_reapplied_after_rollback(pg_auth):
    """R1-2: schlug das Einschalten des Bypass in einer bereits fehlerhaften
    Transaktion fehl, blieb Session.info['rls_bypass'] wahr und after_begin
    schaltete ihn nach dem Rollback wieder ein (alle Mandanten sichtbar)."""
    from sqlalchemy.exc import DBAPIError

    from services.tenant_context import operator_bypass

    _client, SF, owner, _scoped, _role = pg_auth
    _seed(SF, "pg-own")
    _seed_account(owner, "pg-fremd", role="advisor", tenant_id="anderer-mandant-h219")
    with SF() as session:
        set_tenant_context(session, "anderer-mandant-h219")
        with pytest.raises(DBAPIError):
            session.execute(text("SELECT 1/0"))
        with pytest.raises(DBAPIError):
            with operator_bypass(session):
                pass
        session.rollback()
        assert session.info.get("rls_bypass") is False
        visible = session.execute(text("SELECT id FROM users ORDER BY id")).scalars().all()
        assert visible == ["pg-fremd"]


def test_postgres_h222_password_reset_by_unique_email_under_rls(pg_auth, monkeypatch):
    """H-222: Reset per eindeutiger E-Mail funktioniert unter RLS (Vor-Login-Lesung +
    Bindung); eine mandantenuebergreifend doppelte E-Mail setzt bei keinem Konto einen Token."""
    import routers.auth as auth_router

    client, SF, owner, _scoped, _role = pg_auth
    sent: list[str] = []
    monkeypatch.setattr(settings, "public_base_url", "https://ares.example.test")
    monkeypatch.setattr(auth_router, "send_password_reset_email", lambda to, *_a, **_k: sent.append(to) or True)
    _seed(SF, "pg-reset")
    with owner.begin() as conn:
        conn.execute(text("UPDATE users SET email = 'reset@example.test' WHERE id = 'pg-reset'"))
    assert client.post("/auth/password-reset/request", json={"email": "reset@example.test"}).status_code == 200
    assert sent == ["reset@example.test"]
    _seed_account(owner, "pg-dup-a", role="advisor", tenant_id=DEFAULT_TENANT_ID)
    _seed_account(owner, "pg-dup-b", role="advisor", tenant_id="anderer-mandant-h222")
    with owner.begin() as conn:
        conn.execute(text("UPDATE users SET email = 'doppelt@example.test' WHERE id IN ('pg-dup-a', 'pg-dup-b')"))
    assert client.post("/auth/password-reset/request", json={"email": "doppelt@example.test"}).status_code == 200
    assert sent == ["reset@example.test"]
    with owner.connect() as conn:
        hashes = conn.execute(text(
            "SELECT id, reset_token_hash FROM users WHERE id IN ('pg-reset', 'pg-dup-a', 'pg-dup-b') ORDER BY id"
        )).all()
    assert [(i, h is not None) for i, h in hashes] == [("pg-dup-a", False), ("pg-dup-b", False), ("pg-reset", True)]


def _age_family_as_owner(owner, sid: str, minutes: float) -> None:
    from datetime import datetime, timedelta, timezone

    past = (datetime.now(timezone.utc) - timedelta(minutes=minutes)).isoformat().replace("+00:00", "Z")
    with owner.begin() as conn:
        conn.execute(text("SELECT set_config('app.rls_bypass', 'on', true)"))
        conn.execute(text("UPDATE refresh_tokens SET created_at = :p, last_activity_at = :p WHERE family_id = :s"),
                     {"p": past, "s": sid})


def _family_state(owner, sid: str):
    with owner.begin() as conn:
        conn.execute(text("SELECT set_config('app.rls_bypass', 'on', true)"))
        return conn.execute(text(
            "SELECT last_activity_at, revoked_at FROM refresh_tokens WHERE family_id = :s ORDER BY created_at"
        ), {"s": sid}).all()


@pytest.mark.parametrize("role,tenant", [("advisor", DEFAULT_TENANT_ID), ("super_admin", None)])
def test_postgres_h225_server_idle_limit_under_rls(pg_auth, role, tenant):
    """C-H225-03 unter FORCE RLS und App-Rolle: Aktivitaet wird geschrieben,
    Leerlauf ueber der Frist -> 401 und Familie widerrufen."""
    from services.auth import decode_access_token

    client, _SF, owner, _scoped, _role = pg_auth
    uid = f"idle-{role}".replace("_", "-")
    _seed_account(owner, uid, role=role, tenant_id=tenant)
    ok = _login(client, uid)
    assert ok.status_code == 200, ok.text
    sid = decode_access_token(ok.json()["access_token"])["sid"]
    headers = {"Authorization": f"Bearer {ok.json()['access_token']}"}

    _age_family_as_owner(owner, sid, 5)
    before = _family_state(owner, sid)[0][0]
    assert client.get("/auth/me", headers=headers).status_code == 200
    after = _family_state(owner, sid)[0][0]
    assert after > before  # Schreiben der Aktivitaet unter RLS

    _age_family_as_owner(owner, sid, settings.session_idle_minutes + 1)
    r = client.get("/auth/me", headers=headers)
    assert r.status_code == 401 and "SESSION_IDLE_EXPIRED" in r.text
    assert all(revoked for _seen, revoked in _family_state(owner, sid))
    assert client.post("/auth/refresh", json={"refresh_token": ok.json()["refresh_token"]}).status_code == 401
