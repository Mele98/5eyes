"""E-1 (Evidenzbericht 2026-12-14): nach einem Neustart der Desktop-App war die
Sitzung ohne Anmeldung wiederhergestellt (Refresh-Token verschluesselt im
Profil). Bank-Default: eine Anmeldung gilt nur fuer den laufenden App-Start.

Serverseitig (diese Datei): die Desktop-App startet ihr Backend je App-Start
neu und setzt dabei ein neues ``desktop_launch_token``. Mit gesetztem Launch-
Token gilt jedes Access-Token (``iat``) und jeder Refresh-Token
(``created_at``) aus der Zeit VOR dem Start dieses Backend-Prozesses als
widerrufen -- auch wenn der Client ihn noch besitzt. Im selben Lauf bleibt
die Anmeldung gueltig (Neuladen, stille Erneuerung). Server-/Dev-Betrieb ohne
Launch-Token bleibt unveraendert.

Clientseitig: ``ares-desktop/tests/main.smoke.test.js`` (Token nur im Speicher
des Hauptprozesses, Dateien frueherer Laeufe werden beim Start geloescht).
"""
from __future__ import annotations

import datetime

import pytest

from config import settings
from models.refresh_token import RefreshToken
from services import session_revocation
from tests.test_jwt_claims_and_mass_revoke import _login, _me, _seed_user, client, session_factory  # noqa: F401

LAUNCH = "e1-test-launch-secret"


def _desktop(monkeypatch):
    monkeypatch.setattr(settings, "desktop_launch_token", LAUNCH, raising=False)




def _headers():
    return {"X-Ares-Launch": LAUNCH, "Host": "127.0.0.1"}


@pytest.fixture()
def desktop_client(client, monkeypatch):  # noqa: F811
    _desktop(monkeypatch)
    client.headers.update(_headers())
    return client


def test_previous_run_refresh_token_is_rejected_after_restart(desktop_client, session_factory, monkeypatch):  # noqa: F811
    _seed_user(session_factory, "e1-user")
    access, refresh = _login(desktop_client, "e1-user")
    assert _me(desktop_client, access).status_code == 200  # im selben Lauf angemeldet
    with session_factory() as s:
        row = s.query(RefreshToken).filter(RefreshToken.user_id == "e1-user").one()
        # Anmeldung im frueheren Lauf: vor dem Start des neuen Backend-Prozesses.
        earlier = datetime.datetime.now(datetime.UTC) - datetime.timedelta(minutes=10)
        row.created_at = earlier.isoformat().replace("+00:00", "Z")
        s.commit()
    monkeypatch.setattr(session_revocation, "PROCESS_STARTED_TS",
                        float(int(datetime.datetime.now(datetime.UTC).timestamp())) - 60, raising=False)
    response = desktop_client.post("/auth/refresh", json={"refresh_token": refresh})
    assert response.status_code == 401, response.text


def test_previous_run_access_token_is_rejected_after_restart(desktop_client, session_factory, monkeypatch):  # noqa: F811
    _seed_user(session_factory, "e1-user2")
    access, _refresh = _login(desktop_client, "e1-user2")
    assert _me(desktop_client, access).status_code == 200
    # Naechster App-Start: Backend-Prozess startet nach der Anmeldung.
    monkeypatch.setattr(session_revocation, "PROCESS_STARTED_TS",
                        float(int(datetime.datetime.now(datetime.UTC).timestamp())) + 5, raising=False)
    assert _me(desktop_client, access).status_code == 401


def test_same_run_refresh_keeps_working(desktop_client, session_factory):  # noqa: F811
    _seed_user(session_factory, "e1-user3")
    access, refresh = _login(desktop_client, "e1-user3")
    renewed = desktop_client.post("/auth/refresh", json={"refresh_token": refresh})
    assert renewed.status_code == 200, renewed.text
    assert _me(desktop_client, renewed.json()["access_token"]).status_code == 200


def test_server_mode_without_launch_token_has_no_process_floor(monkeypatch):
    monkeypatch.setattr(settings, "desktop_launch_token", None, raising=False)
    monkeypatch.setattr(settings, "token_revoked_before", None, raising=False)
    assert session_revocation.global_revoked_before_ts() is None
    _desktop(monkeypatch)
    assert session_revocation.global_revoked_before_ts() == session_revocation.PROCESS_STARTED_TS
