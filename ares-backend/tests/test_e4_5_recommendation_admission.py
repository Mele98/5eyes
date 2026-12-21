"""E4-5 (Audit H-284, Lastprobe E-4): ``recommendations/generate`` hatte keine
Zulassungsschranke. 16 parallele Laeufe belegten den ganzen Verbindungspool
(5 + 10) ueber 60 s, p95 61 s.

Der Endpoint nutzt jetzt denselben Mechanismus wie ``target-allocation/
generate`` (RESOURCE-003, services/solver_admission), aber mit eigenem
Zaehler und eigener Grenze ``recommendation_max_concurrent``: ueber der Grenze
429 mit ``Retry-After`` und deutscher Meldung, VOR jedem Datenladen.

Die Tests brauchen keine Datenbank: der Rechenteil des Endpoints ist ersetzt.
"""
from __future__ import annotations

import sys
import threading
from pathlib import Path

import pytest
from fastapi import HTTPException

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from config import Settings, settings  # noqa: E402
import routers.review as review_router  # noqa: E402
import services.solver_admission as solver_admission  # noqa: E402


@pytest.fixture(autouse=True)
def _reset_admission_state():
    solver_admission._in_flight = 0
    solver_admission._recommendation_in_flight = 0
    yield
    solver_admission._in_flight = 0
    solver_admission._recommendation_in_flight = 0


def _call_endpoint():
    return review_router.generate_recommendation_run_endpoint(
        "mandate-1", None, None, db=None, current_user=None
    )


def test_default_limit_is_positive_and_configurable():
    assert Settings.model_fields["recommendation_max_concurrent"].default == 4
    with pytest.raises(ValueError):
        Settings(recommendation_max_concurrent=0)


def test_endpoint_rejects_with_429_before_any_data_access(monkeypatch):
    monkeypatch.setattr(settings, "recommendation_max_concurrent", 2)

    def _must_not_load(*args, **kwargs):  # pragma: no cover - Fehlerfall
        raise AssertionError("abgelehnter Lauf darf keine Daten laden")

    monkeypatch.setattr(review_router, "_get_mandate_or_404", _must_not_load)
    solver_admission._recommendation_in_flight = 2  # Grenze erreicht

    with pytest.raises(HTTPException) as excinfo:
        _call_endpoint()

    assert excinfo.value.status_code == 429
    assert excinfo.value.headers == {"Retry-After": "5"}
    detail = excinfo.value.detail
    assert detail == (
        "Zu viele gleichzeitige Empfehlungsläufe – bitte kurz warten und erneut versuchen."
    )
    # Ein abgelehnter Lauf belegt keinen Slot.
    assert solver_admission._recommendation_in_flight == 2


def test_parallel_runs_never_exceed_limit_and_surplus_gets_429(monkeypatch):
    """Lastbild der Probe: 16 gleichzeitige Laeufe, Grenze 4."""
    limit, clients = 4, 16
    monkeypatch.setattr(settings, "recommendation_max_concurrent", limit)
    entered = threading.Semaphore(0)
    release = threading.Event()
    state_lock = threading.Lock()
    running = {"now": 0, "peak": 0}

    def _slow_run(mandate_id, body, request, db, current_user):
        with state_lock:
            running["now"] += 1
            running["peak"] = max(running["peak"], running["now"])
        entered.release()
        assert release.wait(timeout=30)
        with state_lock:
            running["now"] -= 1
        return "ok"

    monkeypatch.setattr(review_router, "_generate_recommendation_run_admitted", _slow_run)
    results: list[object] = []

    def _client():
        try:
            results.append(_call_endpoint())
        except HTTPException as exc:
            results.append(exc.status_code)

    threads = [threading.Thread(target=_client) for _ in range(clients)]
    for t in threads[:limit]:
        t.start()
    for _ in range(limit):
        assert entered.acquire(timeout=30)
    # Die Grenze ist belegt: jeder weitere Lauf wird sofort abgewiesen.
    for t in threads[limit:]:
        t.start()
    for t in threads[limit:]:
        t.join(timeout=30)
    assert results.count(429) == clients - limit
    release.set()
    for t in threads[:limit]:
        t.join(timeout=30)

    assert results.count("ok") == limit
    assert running["peak"] == limit
    assert solver_admission._recommendation_in_flight == 0
    # Nach der Freigabe ist wieder Platz.
    assert _call_endpoint() == "ok"


def test_slot_is_released_when_the_run_fails(monkeypatch):
    monkeypatch.setattr(settings, "recommendation_max_concurrent", 1)

    def _boom(*args, **kwargs):
        raise HTTPException(status_code=409, detail="fachliche Ablehnung")

    monkeypatch.setattr(review_router, "_generate_recommendation_run_admitted", _boom)
    for _ in range(3):
        with pytest.raises(HTTPException) as excinfo:
            _call_endpoint()
        assert excinfo.value.status_code == 409
    assert solver_admission._recommendation_in_flight == 0


def test_recommendation_and_solver_limits_are_independent(monkeypatch):
    monkeypatch.setattr(settings, "solver_max_concurrent", 1)
    monkeypatch.setattr(settings, "recommendation_max_concurrent", 1)
    monkeypatch.setattr(
        review_router, "_generate_recommendation_run_admitted", lambda *a, **k: "ok"
    )
    # Voller Solver sperrt keinen Empfehlungslauf aus ...
    with solver_admission.admit():
        assert _call_endpoint() == "ok"
    # ... und volle Empfehlungsschranke keinen Solver-Lauf.
    with solver_admission.admit_recommendation():
        with solver_admission.admit():
            assert solver_admission._in_flight == 1
        with pytest.raises(HTTPException) as excinfo:
            _call_endpoint()
        assert excinfo.value.status_code == 429


def test_rate_limit_error_is_an_explicit_part_of_the_eodhd_client_interface():
    """Auflage der Abnahme vom 15.12.2026: ``routers.review`` faengt
    ``RateLimitError`` ueber ``services.eodhd_client``. Das ist ein
    ausdruecklicher Re-Export (``__all__``), dieselbe Klasse wie im
    Marktdaten-Paket -- kein zufaelliger Mitimport, der still verschwinden kann."""
    import services.eodhd_client as eodhd_client
    from services.market_data.exceptions import RateLimitError

    assert "RateLimitError" in eodhd_client.__all__
    assert eodhd_client.RateLimitError is RateLimitError
    assert review_router.RateLimitError is RateLimitError


# ---------------------------------------------------------------------------
# Codex H-287 (17.12.2026), Auflage: "Schranke vor Fachladen, nicht vor
# Auth-Dependencies". Geprueft und bewusst so belassen (Begruendung im PR-Text):
# Anmeldung und Rolle werden VOR der Schranke geprueft, damit
#   * ein unangemeldeter Aufruf nie einen Slot belegt oder am 429 die Auslastung
#     abliest (401 geht vor 429),
#   * eine Rolle ohne Berechtigung 403 erhaelt statt "bitte erneut versuchen".
# Der abgewiesene Aufruf kostet genau die Lesezugriffe der Anmeldung und keine
# einzige Fachabfrage; seine Verbindung ist mit der Antwort zurueck im Pool.
# Die folgenden Tests halten diese Reihenfolge ueber den echten HTTP-Weg fest.
# ---------------------------------------------------------------------------
from sqlalchemy import text, event  # noqa: E402

from tests.test_jwt_claims_and_mass_revoke import _login, _seed_user, client, session_factory  # noqa: E402,F401

GENERATE_URL = "/mandates/mandate-e45/recommendations/generate"
AUTH_TABLES = ("users", "refresh_tokens", "tenants", "user_sessions", "auth_sessions", "audit_log")


def _statements_during(session_factory, call):  # noqa: F811
    engine = session_factory.kw["bind"]
    seen: list[str] = []

    def _record(_conn, _cursor, statement, *_rest):
        seen.append(" ".join(str(statement).split()))

    event.listen(engine, "before_cursor_execute", _record)
    try:
        response = call()
    finally:
        event.remove(engine, "before_cursor_execute", _record)
    return response, seen


def test_full_barrier_answers_unauthenticated_with_401_not_429(client, session_factory, monkeypatch):  # noqa: F811
    monkeypatch.setattr(settings, "recommendation_max_concurrent", 1)
    solver_admission._recommendation_in_flight = 1  # Grenze erreicht

    response = client.post(GENERATE_URL, json={})

    assert response.status_code in (401, 403), response.text  # nie 429: keine Auskunft ueber die Auslastung
    assert "Retry-After" not in response.headers
    assert solver_admission._recommendation_in_flight == 1


def test_full_barrier_answers_role_without_right_with_403_not_429(client, session_factory, monkeypatch):  # noqa: F811
    _seed_user(session_factory, "e45-kunde", role="client")
    # Integration E4-5 (#1081) x K-27 (#1022): ein Kundenkonto meldet sich erst an,
    # wenn es sein Passwort selbst gesetzt hat (CLIENT_ACTIVATION_REQUIRED).
    with session_factory() as db:
        db.execute(text("UPDATE users SET credentials_set_by = 'self' WHERE username = 'e45-kunde'"))
        db.commit()
    access, _refresh = _login(client, "e45-kunde")
    monkeypatch.setattr(settings, "recommendation_max_concurrent", 1)
    solver_admission._recommendation_in_flight = 1

    response = client.post(GENERATE_URL, json={}, headers={"Authorization": f"Bearer {access}"})

    assert response.status_code == 403, response.text
    assert solver_admission._recommendation_in_flight == 1


def test_rejected_run_costs_only_the_login_reads_and_returns_its_connection(client, session_factory, monkeypatch):  # noqa: F811
    _seed_user(session_factory, "e45-berater", role="advisor")
    access, _refresh = _login(client, "e45-berater")
    monkeypatch.setattr(settings, "recommendation_max_concurrent", 1)
    solver_admission._recommendation_in_flight = 1
    engine = session_factory.kw["bind"]

    response, statements = _statements_during(
        session_factory,
        lambda: client.post(GENERATE_URL, json={}, headers={"Authorization": f"Bearer {access}"}),
    )

    assert response.status_code == 429, response.text
    assert response.headers["Retry-After"] == "5"
    domain = [s for s in statements
              if s.upper().startswith(("SELECT", "INSERT", "UPDATE", "DELETE"))
              and not any(f" {table}" in s.lower() or f'"{table}"' in s.lower() for table in AUTH_TABLES)]
    assert domain == [], domain  # keine Fachabfrage (Mandat, Empfehlung, Produkte ...)
    assert 0 < len(statements) <= 12, statements  # nur die Anmeldung, grob begrenzt
    assert engine.pool.checkedout() == 0  # Verbindung mit der Antwort zurueck
    assert solver_admission._recommendation_in_flight == 1
