"""H-224 Sicherheits-Vollaudit: Regressionen der Haertungen (ohne Desktop-Startgeheimnis,
das in test_h224_desktop_launch_guard.py liegt).

- Anmeldeschutz: zweites, langes Fenster (ASVS V2.2.1 <= 100 Fehlversuche/Stunde).
- Passwortwechsel: Fehlversuche beim aktuellen Passwort zaehlen und sperren.
- Refresh-Token-Familie: absolute Hoechstdauer ab Anmeldung (ASVS V3.3.2).
- 2FA ist im Server-Betrieb (Produktion + PostgreSQL) Pflicht.
- PostgreSQL ausserhalb des Rechners nur mit TLS (Produktion).
- Protokoll: Kundenportal-Konto ohne Klarnamen.
- Loeschung: weitere Freitexte/Identitaetsfelder geschwaerzt, leere Felder bleiben leer.
- Einladungs-Token im Request-Log geschwaerzt.
"""
from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, text

BACKEND_ROOT = Path(__file__).resolve().parents[1]
for _p in (str(BACKEND_ROOT), str(BACKEND_ROOT / "tests")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from config import Settings, _postgres_tls_problem, settings  # noqa: E402
from services.login_guard import LoginAttemptGuard  # noqa: E402


class _Clock:
    def __init__(self):
        self.now = datetime(2026, 12, 4, 12, 0, tzinfo=timezone.utc)

    def __call__(self):
        return self.now


def test_long_window_locks_slow_guessing(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'guard.db'}")
    guard = LoginAttemptGuard(engine=engine)
    clock = _Clock()
    monkeypatch.setattr(LoginAttemptGuard, "_now", staticmethod(clock))
    monkeypatch.setattr(settings, "login_rate_limit_enabled", True)
    # Langsames Raten: 4 Fehlversuche je Minute bleiben unter dem 60-s-Limit (5).
    decision = None
    for minute in range(5):
        for second in (0, 10, 20, 30):
            clock.now = datetime(2026, 12, 4, 12, minute, second, tzinfo=timezone.utc)
            decision = guard.register_failure("berater")
    assert decision is not None and decision.allowed is False  # 20. Fehlversuch in der Stunde sperrt
    assert decision.retry_after_seconds >= settings.login_long_lockout_seconds
    clock.now = clock.now + timedelta(minutes=30)
    assert guard.check("berater").allowed is False  # Sperre haelt ueber das kurze Fenster hinaus
    engine.dispose()


def test_short_window_unchanged_for_bursts(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'guard2.db'}")
    guard = LoginAttemptGuard(engine=engine)
    clock = _Clock()
    monkeypatch.setattr(LoginAttemptGuard, "_now", staticmethod(clock))
    monkeypatch.setattr(settings, "login_rate_limit_enabled", True)
    results = [guard.register_failure("burst").allowed for _ in range(settings.login_max_attempts)]
    assert results[-1] is False and all(results[:-1])
    engine.dispose()


def test_refresh_family_has_absolute_end(tmp_path, monkeypatch):
    from sqlalchemy.orm import sessionmaker

    from database import Base
    from models.refresh_token import RefreshToken
    from services import refresh_tokens as rt

    engine = create_engine(f"sqlite:///{tmp_path / 'rt.db'}")
    Base.metadata.create_all(engine, tables=[RefreshToken.__table__])
    db = sessionmaker(bind=engine)()
    user = SimpleNamespace(id="u-1")
    first = rt.issue_refresh_token(db, user)
    db.flush()
    start = rt._parse_iso(first.row.created_at)
    end = rt._parse_iso(first.row.expires_at)
    assert end - start <= timedelta(hours=settings.refresh_token_absolute_hours, seconds=5)
    # Fortsetzung der Familie verlaengert NICHT ueber die Obergrenze ab Anmeldung.
    db.query(RefreshToken).filter(RefreshToken.id == first.row.id).update(
        {"created_at": (start - timedelta(hours=11)).isoformat().replace("+00:00", "Z")})
    db.flush()
    nxt = rt.issue_refresh_token(db, user, family_id=first.row.family_id)
    assert rt._parse_iso(nxt.row.expires_at) <= start + timedelta(hours=1, seconds=5)
    db.close()
    engine.dispose()


def test_two_factor_required_in_production_server_mode():
    base = dict(app_env="production", secret_key="s" * 64, optimizer_mode="stochastic",
                cors_origins=["https://ares.example.test"], strict_tenant_isolation=True)
    server = Settings(database_url="postgresql://u:p@db.example.test/ares?sslmode=verify-full", **base)
    assert server.two_factor_required is True
    assert Settings(app_env="development").two_factor_required is False
    assert Settings(app_env="development", require_2fa=True).two_factor_required is True


@pytest.mark.parametrize("mode", ["disable", "allow", "prefer", "require", "verify-ca", "VERIFY-CA"])
def test_remote_postgres_without_identity_check_is_refused(mode):
    """C-H225-04: Verschluesselung allein genuegt nicht; Hostidentitaet muss geprueft werden."""
    problem = _postgres_tls_problem(f"postgresql://u:p@db.example.test/ares?sslmode={mode}")
    assert problem is not None and "DB_TLS_IDENTITY_REQUIRED" in problem
    with pytest.raises(ValueError, match="verify-full"):
        Settings(app_env="production", secret_key="s" * 64, optimizer_mode="stochastic",
                 cors_origins=["https://ares.example.test"], strict_tenant_isolation=True,
                 database_url=f"postgresql://u:p@db.example.test/ares?sslmode={mode}")


def test_remote_postgres_requires_tls_in_production():
    assert _postgres_tls_problem("postgresql://u:p@db.example.test/ares") is not None
    assert _postgres_tls_problem(
        "postgresql://u:p@db.example.test/ares?sslmode=verify-full&sslrootcert=/etc/ares/ca.pem") is None
    assert _postgres_tls_problem("postgresql://u@localhost/ares?sslmode=disable") is None
    assert _postgres_tls_problem("postgresql://u@/ares?host=/var/run/postgresql") is None
    assert _postgres_tls_problem("postgresql://u:p@db.example.test/ares?sslmode=verify-full") is None
    assert _postgres_tls_problem("postgresql+psycopg://u@127.0.0.1:5432/ares") is None
    assert _postgres_tls_problem("sqlite:///x.db") is None
    with pytest.raises(ValueError, match="verify-full"):
        Settings(app_env="production", secret_key="s" * 64, optimizer_mode="stochastic",
                 cors_origins=["https://ares.example.test"], strict_tenant_isolation=True,
                 database_url="postgresql://u:p@db.example.test/ares")


def test_invite_token_is_redacted_in_request_log_path():
    from core.middleware import _LOG_INVITE_TOKEN_PATH, _loggable_path
    from services.maintenance import _INVITE_TOKEN_PATH_PATTERN

    assert _LOG_INVITE_TOKEN_PATH.pattern == _INVITE_TOKEN_PATH_PATTERN.pattern
    assert _loggable_path("/auth/invite/Abc-123_xyz") == "/auth/invite/***REDACTED***"
    assert _loggable_path("/auth/invite/accept") == "/auth/invite/accept"


def test_client_portal_actor_is_not_named_in_audit_log(tmp_path):
    from sqlalchemy.orm import sessionmaker

    from database import Base, ensure_audit_log_triggers
    from models.review import AuditLog
    from models.users import User
    from services.audit import CLIENT_PORTAL_AUDIT_NAME, log

    engine = create_engine(f"sqlite:///{tmp_path / 'a.db'}")
    Base.metadata.create_all(engine)
    ensure_audit_log_triggers(engine)
    db = sessionmaker(bind=engine)()
    now = "2026-12-04T00:00:00.000Z"
    db.add(User(id="cu-1", username="kunde", password_hash="h", full_name="Eva Muster", role="client",
                is_active=1, created_at=now, updated_at=now))
    db.add(User(id="adv-1", username="berater", password_hash="h", full_name="Max Berater", role="advisor",
                is_active=1, created_at=now, updated_at=now))
    db.commit()
    log(db, user_id="cu-1", user_name="Eva Muster", table_name="clients", record_id="c-1", action="PORTAL_VIEW")
    log(db, user_id="adv-1", user_name="Max Berater", table_name="clients", record_id="c-1", action="UPDATE")
    db.commit()
    names = dict(db.query(AuditLog.user_id, AuditLog.user_name).all())
    assert names == {"cu-1": CLIENT_PORTAL_AUDIT_NAME, "adv-1": "Max Berater"}
    db.close()
    engine.dispose()
