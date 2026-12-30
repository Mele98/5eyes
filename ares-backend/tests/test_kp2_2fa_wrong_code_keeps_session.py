"""K-P2 (H-282): "falscher 2FA-Code meldet ab" und "kein freiwilliger Passwortwechsel".

Vorher lehnten /auth/2fa/enable, /2fa/disable und /2fa/recovery/regenerate
einen falschen Code bzw. ein falsches aktuelles Passwort mit 401 ab. Die
Oberflaeche (API.fetch) wertet 401 als abgelaufene Sitzung: stiller Refresh,
zweiter Versuch mit demselben falschen Code, dann Abmeldung. Jetzt: 400 wie
bei /auth/change-password -- die Sitzung bleibt gueltig, der Fehlversuchszaehler
und die 429-Sperre (je Benutzer, ``2fa-mgmt:<id>``) bleiben unveraendert.

Der freiwillige Passwortwechsel nutzt den bestehenden Endpunkt
/auth/change-password (aktuelles Passwort Pflicht, zentrale Policy, Sperre
``pw-change:<id>``, regulaerer Wechsel beendet alle Sitzungen); die Tests hier
halten diesen Vertrag fest, auf den die neue Oberflaeche baut.
"""
from __future__ import annotations

import time

from models.users import User
from services import totp
from tests.test_h219_auth_guard_fail_closed import (  # noqa: F401  (Fixtures)
    _guard_on, _login, _seed, client, session_factory,
)

PW = "Passwort-H219-1"


def _headers(client, uid, password=PW):
    token = _login(client, uid, password).json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


def _wrong(secret: str) -> str:
    real = totp.totp_at(secret, time.time())
    return "000000" if real != "000000" else "111111"


def _session_alive(client, headers) -> bool:
    return client.get("/auth/me", headers=headers).status_code == 200


def test_wrong_code_on_enable_is_rejected_without_ending_the_session(client, session_factory):
    _seed(session_factory, "kp2a")
    headers = _headers(client, "kp2a")
    secret = client.post("/auth/2fa/setup", headers=headers).json()["secret"]
    wrong = client.post("/auth/2fa/enable", headers=headers, json={"code": _wrong(secret), "current_password": PW})
    assert wrong.status_code == 400, wrong.text
    assert wrong.json()["detail"] == "2FA-Code falsch"
    assert _session_alive(client, headers)
    ok = client.post("/auth/2fa/enable", headers=headers,
                     json={"code": totp.totp_at(secret, time.time()), "current_password": PW})
    assert ok.status_code == 200, ok.text


def test_wrong_current_password_on_enable_is_400(client, session_factory):
    _seed(session_factory, "kp2b")
    headers = _headers(client, "kp2b")
    secret = client.post("/auth/2fa/setup", headers=headers).json()["secret"]
    r = client.post("/auth/2fa/enable", headers=headers,
                    json={"code": totp.totp_at(secret, time.time()), "current_password": "falsch-falsch"})
    assert r.status_code == 400 and r.json()["detail"] == "Aktuelles Passwort ist falsch."
    assert _session_alive(client, headers)


def test_wrong_code_on_disable_and_regenerate_is_400_and_changes_nothing(client, session_factory):
    _seed(session_factory, "kp2c")
    headers = _headers(client, "kp2c")
    secret = client.post("/auth/2fa/setup", headers=headers).json()["secret"]
    assert client.post("/auth/2fa/enable", headers=headers,
                       json={"code": totp.totp_at(secret, time.time()), "current_password": PW}).status_code == 200
    with session_factory() as s:
        before = s.get(User, "kp2c").totp_recovery_codes
    for path in ("/auth/2fa/disable", "/auth/2fa/recovery/regenerate"):
        r = client.post(path, headers=headers, json={"code": _wrong(secret), "current_password": PW})
        assert r.status_code == 400 and r.json()["detail"] == "2FA-Code falsch", (path, r.text)
        assert _session_alive(client, headers)
    with session_factory() as s:
        user = s.get(User, "kp2c")
        assert user.totp_enabled == 1 and user.totp_recovery_codes == before


def test_rate_limit_for_factor_actions_stays_intact(client, session_factory):
    """5 Fehlversuche (login_max_attempts=5) sperren die Faktorverwaltung:
    danach 429 mit Retry-After, selbst mit richtigem Code. Die Sitzung bleibt."""
    _seed(session_factory, "kp2d")
    headers = _headers(client, "kp2d")
    secret = client.post("/auth/2fa/setup", headers=headers).json()["secret"]
    statuses = [client.post("/auth/2fa/enable", headers=headers,
                            json={"code": _wrong(secret), "current_password": PW}).status_code for _ in range(5)]
    assert statuses == [400] * 5
    locked = client.post("/auth/2fa/enable", headers=headers,
                         json={"code": totp.totp_at(secret, time.time()), "current_password": PW})
    assert locked.status_code == 429 and int(locked.headers["Retry-After"]) > 0
    assert _session_alive(client, headers)
    with session_factory() as s:
        assert not s.get(User, "kp2d").totp_enabled


def test_voluntary_password_change_contract(client, session_factory):
    _seed(session_factory, "kp2e")
    headers = _headers(client, "kp2e")
    wrong = client.post("/auth/change-password", headers=headers,
                        json={"current_password": "falsch-falsch", "new_password": "Neues-Passwort-2026!"})
    assert wrong.status_code == 400 and _session_alive(client, headers)
    short = client.post("/auth/change-password", headers=headers,
                        json={"current_password": PW, "new_password": "kurz"})
    assert short.status_code == 422 and _session_alive(client, headers)
    ok = client.post("/auth/change-password", headers=headers,
                     json={"current_password": PW, "new_password": "Neues-Passwort-2026!"})
    assert ok.status_code == 200, ok.text
    # Regulaerer Wechsel: alle Sitzungen enden (wie beim Zuruecksetzen per Link).
    assert client.get("/auth/me", headers=headers).status_code == 401
    assert _login(client, "kp2e", PW).status_code == 401
    assert _login(client, "kp2e", "Neues-Passwort-2026!").status_code == 200


def test_voluntary_password_change_is_rate_limited(client, session_factory):
    _seed(session_factory, "kp2f")
    headers = _headers(client, "kp2f")
    for _ in range(5):
        r = client.post("/auth/change-password", headers=headers,
                        json={"current_password": "falsch-falsch", "new_password": "Neues-Passwort-2026!"})
        assert r.status_code == 400
    locked = client.post("/auth/change-password", headers=headers,
                         json={"current_password": PW, "new_password": "Neues-Passwort-2026!"})
    assert locked.status_code == 429


def test_frontend_password_change_module_contract():
    from pathlib import Path

    desktop = Path(__file__).resolve().parents[2] / "ares-desktop"
    src = (desktop / "frontend" / "password-change.js").read_text(encoding="utf-8")
    assert src.count("API.post('/auth/change-password', { current_password: current, new_password: next })") == 1
    assert "innerHTML" not in src and "insertAdjacentHTML" not in src
    for fid in ("cpw-current", "cpw-new", "cpw-confirm"):
        assert f"field('{fid}'" in src
    assert "label.setAttribute('for', id);" in src
    # Server hat die Tokens widerrufen: lokal raeumen statt "Sitzung abgelaufen".
    assert "await API.setToken(null);" in src and "await API.setRefreshToken(null);" in src
    loader = (desktop / "frontend" / "desktop-api.js").read_text(encoding="utf-8")
    assert loader.count("script.src = './password-change.js';") == 1
    assert '"frontend/password-change.js"' in (desktop / "package.json").read_text(encoding="utf-8")
