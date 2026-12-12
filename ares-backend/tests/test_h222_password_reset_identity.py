"""H-222 (Ersatzpruefung, Notiz): Passwort-Reset trifft nie ein zufaelliges Konto.

Der Benutzername ist systemweit eindeutig, die E-Mail nicht. Vorher waehlte die
Vor-Login-Lesung bei mehrfach vergebener E-Mail per ``.first()`` ein beliebiges
Konto. Jetzt: Benutzername zuerst; per E-Mail nur bei genau einem aktiven Konto.
Die Antwort bleibt in jedem Fall generisch (keine Konto-Enumeration).
"""
from __future__ import annotations

import sys
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

import routers.auth as auth_router  # noqa: E402
from config import settings  # noqa: E402
from tests.test_h219_auth_guard_fail_closed import (  # noqa: E402,F401
    _guard_on,
    _reset_hash,
    _seed,
    client,
    session_factory,
)


def _request(client, **body):
    return client.post("/auth/password-reset/request", json=body)


def _sent(monkeypatch):
    sent: list[str] = []
    monkeypatch.setattr(settings, "public_base_url", "https://ares.example.test")
    monkeypatch.setattr(auth_router, "send_password_reset_email", lambda to, *_a, **_k: sent.append(to) or True)
    return sent


def test_duplicate_email_resets_no_account(client, session_factory, monkeypatch):
    sent = _sent(monkeypatch)
    _seed(session_factory, "dup1", email="geteilt@example.test")
    _seed(session_factory, "dup2", email="geteilt@example.test")
    generic = _request(client, email="geteilt@example.test")
    assert generic.status_code == 200
    assert sent == []
    assert _reset_hash(session_factory, "dup1") is None and _reset_hash(session_factory, "dup2") is None
    # Antwort identisch zu einem unbekannten Konto (keine Enumeration).
    assert generic.json() == _request(client, email="niemand@example.test").json()


def test_unique_email_and_username_still_reset(client, session_factory, monkeypatch):
    sent = _sent(monkeypatch)
    _seed(session_factory, "solo", email="solo@example.test")
    assert _request(client, email="solo@example.test").status_code == 200
    assert _reset_hash(session_factory, "solo") is not None and sent == ["solo@example.test"]
    _seed(session_factory, "dup3", email="zwei@example.test")
    _seed(session_factory, "dup4", email="zwei@example.test")
    assert _request(client, username="dup4").status_code == 200  # Benutzername ist eindeutig
    assert _reset_hash(session_factory, "dup4") is not None and _reset_hash(session_factory, "dup3") is None


def test_username_wins_over_someone_elses_email(client, session_factory, monkeypatch):
    """Ein Konto, dessen E-Mail zufaellig wie ein fremder Benutzername lautet,
    erhaelt nie dessen Reset."""
    sent = _sent(monkeypatch)
    _seed(session_factory, "chef", email="chef@example.test")
    _seed(session_factory, "andere", email="chef")
    assert _request(client, username="chef").status_code == 200
    assert sent == ["chef@example.test"]
    assert _reset_hash(session_factory, "andere") is None
