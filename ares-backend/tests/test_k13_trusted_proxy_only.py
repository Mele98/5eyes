"""K-13 (Kaeuferpruefung H-282): X-Forwarded-For war bei lokaler Gegenstelle
frei waehlbar -- Login-Bremse umgehbar, IP im Auditprotokoll faelschbar.

Zwei Ursachen, beide hier abgedeckt:
- uvicorn uebernimmt den Header in der Werkseinstellung von 127.0.0.1 direkt in
  ``scope["client"]`` (auf dem Desktop ist jede Gegenstelle lokal);
- ``trusted_proxy_count`` zaehlte Eintraege ab, ohne die Gegenstelle zu pruefen.

Jetzt zaehlt der Header nur von einer in ``trusted_proxies`` genannten
Gegenstelle (services.auth.extract_client_ip), sonst gilt die Gegenstelle der Verbindung.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

import main as main_module
from config import Settings, parse_trusted_proxies, settings
from database import Base, get_db
from main import app
from models.review import AuditLog
from services import auth as auth_service
from services.login_guard import login_attempt_guard

PW = "Sehr-Geheim-2026!x"


@pytest.fixture()
def session_factory(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'k13.db'}", connect_args={"check_same_thread": False})
    factory = sessionmaker(autocommit=False, autoflush=False, expire_on_commit=False, bind=engine)
    Base.metadata.create_all(bind=engine)
    try:
        yield factory
    finally:
        Base.metadata.drop_all(bind=engine)
        engine.dispose()


@pytest.fixture()
def db_override(session_factory):
    def override_db():
        with session_factory() as session:
            yield session

    app.dependency_overrides[get_db] = override_db
    yield
    app.dependency_overrides.clear()


@pytest.fixture(autouse=True)
def _guard_settings(monkeypatch):
    monkeypatch.setattr(settings, "login_rate_limit_enabled", True, raising=False)
    monkeypatch.setattr(settings, "login_max_attempts", 3, raising=False)
    monkeypatch.setattr(settings, "login_window_seconds", 300, raising=False)
    monkeypatch.setattr(settings, "login_lockout_seconds", 600, raising=False)
    login_attempt_guard._failures.clear()
    login_attempt_guard._locked_until.clear()
    yield
    login_attempt_guard._failures.clear()
    login_attempt_guard._locked_until.clear()


def _client(peer: str, *, asgi=app) -> TestClient:
    return TestClient(asgi, client=(peer, 50123))


def _bootstrap(client: TestClient) -> None:
    response = client.post("/auth/bootstrap-admin", json={"username": "root", "password": PW, "full_name": "Root"})
    assert response.status_code == 201, response.text


def _wrong_login(client: TestClient, username: str, forwarded_for: str | None) -> int:
    headers = {"X-Forwarded-For": forwarded_for} if forwarded_for else {}
    return client.post("/auth/login", json={"username": username, "password": "falsch"}, headers=headers).status_code


def _login_audit_ip(session_factory) -> str:
    with session_factory() as session:
        row = (
            session.query(AuditLog)
            .filter(AuditLog.action == "LOGIN")
            .order_by(AuditLog.created_at.desc())
            .first()
        )
        assert row is not None
        return row.ip_address


class _Request:
    def __init__(self, peer, forwarded_for=None):
        from types import SimpleNamespace

        self.client = SimpleNamespace(host=peer[0], port=peer[1]) if peer else None
        self.headers = {"x-forwarded-for": forwarded_for} if forwarded_for else {}


# -- Gegenstelle nicht vertrauenswuerdig: Header zaehlt nicht ---------------

def test_forged_header_from_local_peer_does_not_bypass_login_throttle(db_override):
    """Der Befund: wechselnder X-Forwarded-For von 127.0.0.1, je Versuch ein
    anderes Konto -- vorher 40 x 401, jetzt greift die Quellen-Sperre."""
    with _client("127.0.0.1") as client:
        _bootstrap(client)
        codes = [_wrong_login(client, f"konto{i}", f"10.1.1.{i}") for i in range(8)]
    assert codes[:3] == [401, 401, 401]
    assert set(codes[3:]) == {429}


def test_forged_header_from_local_peer_under_uvicorn_default_does_not_bypass_throttle(db_override):
    """Start mit uvicorns Werkseinstellung (ProxyHeadersMiddleware vertraut
    127.0.0.1): die Middleware ueberschreibt scope['client'] aus dem Header.
    Die Anwendung darf diese Adresse nicht als Quelle nehmen."""
    wrapped = ProxyHeadersMiddleware(app, trusted_hosts="127.0.0.1")
    with _client("127.0.0.1", asgi=wrapped) as client:
        _bootstrap(client)
        codes = [_wrong_login(client, f"konto{i}", f"10.1.1.{i}") for i in range(8)]
    assert codes[:3] == [401, 401, 401]
    assert set(codes[3:]) == {429}


@pytest.mark.parametrize("uvicorn_default", [False, True])
def test_forged_header_from_local_peer_never_reaches_audit_log(db_override, session_factory, uvicorn_default):
    asgi = ProxyHeadersMiddleware(app, trusted_hosts="127.0.0.1") if uvicorn_default else app
    with _client("127.0.0.1", asgi=asgi) as client:
        _bootstrap(client)
        response = client.post(
            "/auth/login", json={"username": "root", "password": PW}, headers={"X-Forwarded-For": "203.0.113.66"}
        )
        assert response.status_code == 200, response.text
    expected = auth_service.UNVERIFIED_PEER if uvicorn_default else "127.0.0.1"
    assert _login_audit_ip(session_factory) == expected


def test_proxy_count_alone_no_longer_trusts_the_header(monkeypatch):
    monkeypatch.setattr(settings, "trusted_proxy_count", 1, raising=False)
    assert auth_service.extract_client_ip(_Request(("198.51.100.4", 40000), "203.0.113.66")) == "198.51.100.4"


def test_header_from_peer_outside_the_trusted_list_is_ignored(monkeypatch):
    monkeypatch.setattr(settings, "trusted_proxies", "10.9.9.1", raising=False)
    assert auth_service.extract_client_ip(_Request(("10.9.9.2", 40000), "203.0.113.66")) == "10.9.9.2"
    assert auth_service.extract_client_ip(_Request(("127.0.0.1", 40000), "203.0.113.66")) == "127.0.0.1"


def test_desktop_entry_point_disables_uvicorn_proxy_headers(monkeypatch):
    captured = {}
    monkeypatch.setattr(main_module.uvicorn, "run", lambda *args, **kwargs: captured.update(kwargs))
    main_module.run()
    assert captured["proxy_headers"] is False


def test_container_start_disables_uvicorn_proxy_headers():
    container = BACKEND_ROOT / "container"
    assert '"--no-proxy-headers"]' in (container / "Dockerfile").read_text(encoding="utf-8").splitlines()[-1]
    smoke = (container / "ci_smoke.sh").read_text(encoding="utf-8")
    assert all("--no-proxy-headers" in line for line in smoke.splitlines() if "uvicorn main:app" in line)


# -- Gegenstelle ist ein konfigurierter Proxy: Header zaehlt ----------------

def test_trusted_proxy_header_is_honoured_for_throttle_and_audit(db_override, session_factory, monkeypatch):
    monkeypatch.setattr(settings, "trusted_proxies", "10.9.9.1", raising=False)
    with _client("10.9.9.1") as client:
        _bootstrap(client)
        attacker = [_wrong_login(client, f"konto{i}", "198.51.100.9") for i in range(5)]
        assert attacker == [401, 401, 401, 429, 429]
        # andere Quelle hinter demselben Proxy ist nicht mitgesperrt
        assert _wrong_login(client, "konto-x", "198.51.100.10") == 401
        response = client.post(
            "/auth/login", json={"username": "root", "password": PW}, headers={"X-Forwarded-For": "203.0.113.7"}
        )
        assert response.status_code == 200, response.text
    assert _login_audit_ip(session_factory) == "203.0.113.7"


@pytest.mark.parametrize(
    ("forwarded_for", "expected"),
    [
        ("203.0.113.7", "203.0.113.7"),
        # links davon erfindet der Aufrufer, was er will
        ("6.6.6.6, 203.0.113.7", "203.0.113.7"),
        ("6.6.6.6, 203.0.113.7, 10.9.8.20", "203.0.113.7"),  # zweiter eigener Proxy
        ("203.0.113.7:51234", "203.0.113.7"),
        ("[2001:db8::7]:443, 10.9.8.20", "2001:db8::7"),
        ("::ffff:203.0.113.7", "203.0.113.7"),
        ("10.9.8.20", "10.9.9.1"),  # nur eigene Proxies -> Gegenstelle
        ("irgendwas", "10.9.9.1"),  # unlesbar -> Gegenstelle
        (None, "10.9.9.1"),
    ],
)
def test_rightmost_untrusted_hop_is_the_client(monkeypatch, forwarded_for, expected):
    monkeypatch.setattr(settings, "trusted_proxies", "10.9.9.1,10.9.8.0/24", raising=False)
    assert auth_service.extract_client_ip(_Request(("10.9.9.1", 40000), forwarded_for)) == expected


def test_no_peer_yields_no_ip():
    assert auth_service.extract_client_ip(_Request(None, "203.0.113.66")) == ""


# -- Einstellung -------------------------------------------------------------

def test_trusted_proxies_default_is_empty():
    assert Settings.model_fields["trusted_proxies"].default == ""


@pytest.mark.parametrize("value", ["0.0.0.0/0", "::/0", "10.0.0.1,*", "proxy.intern"])
def test_trusted_proxies_rejects_trust_everyone_and_nonsense(value):
    with pytest.raises(ValueError):
        parse_trusted_proxies(value)
    with pytest.raises(ValueError):
        Settings.validate_trusted_proxies(value)


def test_proxy_count_without_trusted_proxies_refuses_to_start():
    stub = type("S", (), {"trusted_proxy_count": 1, "trusted_proxies": ""})()
    with pytest.raises(ValueError, match="trusted_proxies"):
        Settings.validate_proxy_count_needs_trusted_proxies(stub)
    stub.trusted_proxies = "10.0.0.5"
    assert Settings.validate_proxy_count_needs_trusted_proxies(stub) is stub
