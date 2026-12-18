"""H-226 B4b (AC-28): verteiltes Rate-Limit der Maschinenzugaenge.

Grenzwerte je Client+Route und je Mandant (Institutswert machine.rate_limits),
gezaehlt in ``machine_rate_windows`` (atomares Upsert, gemeinsam fuer alle
Replikate). Ueberschreitung -> 429 ``MACHINE_RATE_LIMITED`` mit Retry-After;
ein anderer Mandant bleibt unberuehrt; neues Minutenfenster gibt frei; ohne
Grenzwerte startet der Maschinenzugang nicht (Konfigurationsmatrix in B4a).
"""
from __future__ import annotations

import time

import pytest

from config import settings
from services import machine_auth
from tests.test_h226_b4a_machine_principal import Keys, env, keys, ok_request, reason  # noqa: F401


@pytest.fixture()
def limited(env, monkeypatch):  # noqa: F811
    monkeypatch.setattr(settings, "machine_rate_limit_client_route_per_minute", 2, raising=False)
    monkeypatch.setattr(settings, "machine_rate_limit_tenant_per_minute", 3, raising=False)
    # Vergangene, auf das Minutenraster bezogene Uhr (Token-Pruefung nutzt die echte Zeit):
    # now % 60 == 10, damit Retry-After == 50.
    real = int(time.time())
    clock = {"now": float(real - real % 60 - 230)}
    monkeypatch.setattr(machine_auth, "_now", lambda: clock["now"])
    return env, clock


def _iat(clock):
    return int(clock["now"])


def test_client_route_limit_returns_429_with_retry_after(limited):
    env, clock = limited
    assert ok_request(env, iat=_iat(clock)).status_code == 200
    assert ok_request(env, iat=_iat(clock)).status_code == 200
    response = ok_request(env, iat=_iat(clock))
    assert response.status_code == 429 and reason(response) == "MACHINE_RATE_LIMITED"
    assert response.headers["Retry-After"] == "50"


def test_other_tenant_is_not_affected(limited):
    env, clock = limited
    for _ in range(3):
        ok_request(env, iat=_iat(clock))
    response = ok_request(env, iat=_iat(clock), client_id="crm-b")
    assert response.status_code == 200, response.text


def test_tenant_limit_spans_all_clients_of_the_tenant(limited):
    env, clock = limited
    with env.factory() as db:
        machine_auth.register_machine_client(db, tenant_id="t-a", client_id="crm-a2", display_name="CRM A2",
                                             scopes=["clients:read"], requested_by="ops-1", approved_by="sec-1")
        db.commit()
    assert ok_request(env, iat=_iat(clock)).status_code == 200
    assert ok_request(env, iat=_iat(clock)).status_code == 200
    assert ok_request(env, iat=_iat(clock), client_id="crm-a2").status_code == 200
    response = ok_request(env, iat=_iat(clock), client_id="crm-a2")
    assert response.status_code == 429 and reason(response) == "MACHINE_RATE_LIMITED"


def test_next_window_releases_and_old_windows_are_removed(limited):
    env, clock = limited
    for _ in range(3):
        ok_request(env, iat=_iat(clock))
    clock["now"] += 60
    assert ok_request(env, iat=_iat(clock)).status_code == 200
    clock["now"] += 120
    assert ok_request(env, iat=_iat(clock)).status_code == 200
    from sqlalchemy import text

    now = int(clock["now"])
    with env.factory() as db:  # sehr alt (weg) und eine Stunde alt (bleibt: SCIM-Stundenfenster)
        db.execute(text("INSERT INTO machine_rate_windows VALUES ('alt', :w, 1), ('stunde', :h, 1)"),
                   {"w": now - 3 * 3600, "h": now - 3600})
        db.commit()
    assert ok_request(env, iat=_iat(clock)).status_code == 200
    with env.factory() as db:
        buckets = set(db.execute(text("SELECT bucket FROM machine_rate_windows")).scalars().all())
    assert "alt" not in buckets and "stunde" in buckets


def test_missing_limits_block_at_runtime(limited, monkeypatch):
    env, clock = limited
    monkeypatch.setattr(settings, "machine_rate_limit_tenant_per_minute", None, raising=False)
    response = ok_request(env, iat=_iat(clock))
    assert response.status_code == 503 and reason(response) == "RATE_LIMIT_POLICY_MISSING"
