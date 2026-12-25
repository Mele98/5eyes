"""H-224 (Sicherheits-Vollaudit): Startgeheimnis und Host-Allowlist.

Die Desktop-Oberflaeche laeuft aus file:// (Ursprung "null"). Denselben
Ursprung hat jedes sandboxed iframe einer fremden Webseite; vorher beantwortete
das lokale Backend dessen Anfragen samt Credentials (u.a. bootstrap-admin im
Erststart-Fenster) und pruefte keinen Host (DNS-Rebinding).
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from config import Settings  # noqa: E402
from core.middleware import DesktopLaunchGuardMiddleware  # noqa: E402
from main import app  # noqa: E402

TOKEN = "f" * 64


def _client(**kw):
    return TestClient(DesktopLaunchGuardMiddleware(app, **kw), raise_server_exceptions=False)


def test_without_configuration_the_guard_is_inert():
    client = _client(token="", trusted_hosts=[])
    assert client.get("/health/live").status_code == 200
    assert client.post("/auth/login", json={}).status_code == 422


def test_requests_without_launch_token_are_rejected():
    client = _client(token=TOKEN, trusted_hosts=["testserver"])
    r = client.post("/auth/bootstrap-admin", json={}, headers={"Origin": "null"})
    assert r.status_code == 403 and r.json()["detail"]["code"] == "DESKTOP_LAUNCH_TOKEN_REQUIRED"
    assert client.get("/auth/me", headers={"X-Ares-Launch": "falsch"}).status_code == 403


def test_own_requests_with_token_pass_and_health_preflight_are_exempt():
    client = _client(token=TOKEN, trusted_hosts=["testserver"])
    assert client.get("/auth/me", headers={"X-Ares-Launch": TOKEN}).status_code == 401  # erreicht die App
    assert client.get("/health/live").status_code == 200
    pre = client.options("/auth/login", headers={
        "Origin": "null", "Access-Control-Request-Method": "POST", "Access-Control-Request-Headers": "content-type"})
    assert pre.status_code == 200


def test_foreign_host_header_is_rejected_by_default_allowlist():
    client = _client(token=TOKEN)  # Standard: 127.0.0.1 / localhost
    r = client.get("/health/live", headers={"Host": "attacker.example"})
    assert r.status_code == 400 and r.json()["detail"]["code"] == "HOST_NOT_ALLOWED"
    assert client.get("/health/live", headers={"Host": "127.0.0.1:8123"}).status_code == 200
    assert client.get("/health/live", headers={"Host": "localhost."}).status_code == 200


def _prod_env(monkeypatch):
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("SECRET_KEY", "strong-random-key-1234567890abcdefghij")
    monkeypatch.setenv("DB_USE_SQLCIPHER", "true")
    monkeypatch.setenv("DB_KEY", "strong-db-key-abc1234567890-0123456789ab")


def test_production_null_origin_requires_launch_token(monkeypatch):
    _prod_env(monkeypatch)
    monkeypatch.setenv("CORS_ORIGINS", '["null"]')
    monkeypatch.delenv("DESKTOP_LAUNCH_TOKEN", raising=False)
    with pytest.raises(ValidationError, match="desktop_launch_token"):
        Settings()
    monkeypatch.setenv("DESKTOP_LAUNCH_TOKEN", TOKEN)
    assert Settings().desktop_launch_token == TOKEN


def test_production_server_without_null_needs_no_token(monkeypatch):
    _prod_env(monkeypatch)
    monkeypatch.setenv("CORS_ORIGINS", '["https://ares.example.ch"]')
    monkeypatch.setenv("CORS_ALLOW_ORIGIN_REGEX", "")
    monkeypatch.delenv("DESKTOP_LAUNCH_TOKEN", raising=False)
    assert Settings().desktop_launch_token is None
