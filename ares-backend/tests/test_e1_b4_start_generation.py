"""E-1, B4 (Codex H-285-Antwort Punkt 4, Urteil H-287 vom 17.12.2026).

Befund: Die Desktop-Grenze verglich nur Zeiten (``iat < Prozessstart``, beide
in ganzen Sekunden). Wurde ein Token im alten App-Lauf in genau der Sekunde
ausgestellt, in der das neue Backend startet, lag es nicht UNTER der Grenze
und galt im neuen Lauf weiter. Ein ``<=`` waere falsch (traefe eigene Tokens
der Startsekunde).

Fix: Bindung an die Startgeneration des Prozesses, ohne Uhr -- Claim ``dgen``
im Access-Token, Hash-Menge im Arbeitsspeicher fuer Refresh-Tokens.

Gegenprobe wie von Codex verlangt: gleiche Uhrzeit, zwei Generationen, nur die
neue gilt; Server ohne Desktop-Token unveraendert.
"""
from __future__ import annotations

import jwt

from config import settings
from services import session_revocation
from tests.test_jwt_claims_and_mass_revoke import _login, _me, _refresh, _seed_user, client, session_factory  # noqa: F401

LAUNCH = "e1-b4-launch-secret"


def _desktop(client, monkeypatch):  # noqa: F811
    monkeypatch.setattr(settings, "desktop_launch_token", LAUNCH, raising=False)
    client.headers.update({"X-Ares-Launch": LAUNCH, "Host": "127.0.0.1"})


def _claims(token: str) -> dict:
    return jwt.decode(token, options={"verify_signature": False})


def _restart_in_the_same_second(monkeypatch, issued_at: int) -> None:
    """Neuer Backend-Prozess, gestartet in der Sekunde ``issued_at``: neue
    Startgeneration, leerer Arbeitsspeicher, Zeitgrenze = dieselbe Sekunde."""
    monkeypatch.setattr(session_revocation, "PROCESS_GENERATION", "generation-nach-neustart", raising=False)
    monkeypatch.setattr(session_revocation, "_GENERATION_REFRESH_HASHES", set(), raising=False)
    monkeypatch.setattr(session_revocation, "PROCESS_STARTED_TS", float(issued_at), raising=False)


def test_same_second_two_generations_only_the_new_one_is_valid(client, session_factory, monkeypatch):  # noqa: F811
    _desktop(client, monkeypatch)
    _seed_user(session_factory, "b4-user")
    old_access, old_refresh = _login(client, "b4-user")
    assert _me(client, old_access).status_code == 200
    iat = int(_claims(old_access)["iat"])

    _restart_in_the_same_second(monkeypatch, iat)
    # Die Zeitgrenze allein unterscheidet die beiden Laeufe nicht (der Befund).
    assert not (iat < session_revocation.desktop_launch_floor_ts())

    assert _me(client, old_access).status_code == 401  # vor dem Fix: 200
    assert _refresh(client, old_refresh).status_code == 401  # vor dem Fix: 200

    new_access, new_refresh = _login(client, "b4-user")
    assert int(_claims(new_access)["iat"]) >= iat
    assert _me(client, new_access).status_code == 200
    renewed = _refresh(client, new_refresh)
    assert renewed.status_code == 200, renewed.text
    assert _me(client, renewed.json()["access_token"]).status_code == 200
    # Das alte Token bleibt abgelehnt, auch nachdem der neue Lauf Tokens ausgestellt hat.
    assert _me(client, old_access).status_code == 401


def test_desktop_token_without_generation_claim_is_rejected(client, session_factory, monkeypatch):  # noqa: F811
    """Ein gueltig signiertes Token ohne ``dgen`` (z. B. aus einem Lauf vor
    diesem Fix) gilt in der Desktop-App nicht."""
    _desktop(client, monkeypatch)
    _seed_user(session_factory, "b4-legacy")
    access, _refresh_token = _login(client, "b4-legacy")
    payload = jwt.decode(access, settings.secret_key, algorithms=[settings.algorithm],
                         audience=settings.jwt_audience, issuer=settings.jwt_issuer)
    assert payload["dgen"] == session_revocation.PROCESS_GENERATION
    payload.pop("dgen")
    legacy = jwt.encode(payload, settings.secret_key, algorithm=settings.algorithm, headers={"kid": settings.jwt_key_id})
    assert _me(client, access).status_code == 200
    assert _me(client, legacy).status_code == 401


def test_generation_is_not_the_launch_secret():
    assert LAUNCH not in session_revocation.PROCESS_GENERATION
    assert len(session_revocation.PROCESS_GENERATION) >= 16


def test_server_mode_is_unchanged(client, session_factory, monkeypatch):  # noqa: F811
    """Ohne Launch-Token: kein Claim, keine Generationspruefung -- ein Token
    ueberlebt den Prozesswechsel (mehrere Webprozesse, Neustart des Dienstes)."""
    monkeypatch.setattr(settings, "desktop_launch_token", None, raising=False)
    _seed_user(session_factory, "b4-server")
    access, refresh = _login(client, "b4-server")
    assert "dgen" not in _claims(access)

    _restart_in_the_same_second(monkeypatch, int(_claims(access)["iat"]))

    assert _me(client, access).status_code == 200
    assert _refresh(client, refresh).status_code == 200
