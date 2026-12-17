"""E-4 (Audit H-284, Lastprobe): zwei gleichzeitige Generates fuer ein Mandat
ohne bisherige Soll-Allokation.

Live-Befund auf PostgreSQL: 6 von 6 Versuchen endeten fuer den Verlierer mit
``500 Interner Serverfehler`` (``UniqueViolation`` auf
``ux_target_alloc_one_current`` beim ``flush()`` im Service). Die Zeilensperre
(``FOR UPDATE`` auf der bisherigen aktuellen Zeile) schuetzt nur, wenn es eine
bisherige Zeile gibt; der ``IntegrityError``-Zweig des Endpunkts umfasste nur
die Schritte NACH dem Service.

Nachstellung ohne Threads, deterministisch: der Verlierer sieht bei seiner
Abfrage "aktuelle Allokation" keine Zeile (Stand seiner Transaktion), waehrend
der Gewinner inzwischen gespeichert hat. Genau das liefert der gepatchte
Lesezugriff; der Unique-Index und der ``flush()`` sind echt.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest
from sqlalchemy import text

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from tests.test_e2e_thierry_goessi_walkthrough import (  # noqa: E402,F401  (Fixtures)
    _create_client_and_mandate,
    _seed_cashflows,
    _seed_goals,
    _seed_risk_profile,
    _seed_wealth,
    advisor_user,
    session_factory,
)

CONFLICT = "Eine andere Soll-Allokation wurde gleichzeitig generiert -- bitte Seite neu laden und erneut versuchen."


@pytest.fixture()
def api(session_factory, advisor_user):
    from fastapi.testclient import TestClient

    from database import get_db
    from main import app
    from services.auth import get_current_user

    def override_db():
        with session_factory() as session:
            yield session

    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_current_user] = lambda: advisor_user
    try:
        # raise_server_exceptions=False: ein unbehandelter Fehler ist wie im Betrieb ein 500.
        with TestClient(app, raise_server_exceptions=False) as client:
            yield client
    finally:
        app.dependency_overrides.clear()


def _current_rows(session_factory, mandate_id: str) -> list[tuple]:
    with session_factory() as db:
        return [tuple(r) for r in db.execute(text(
            "SELECT id, version FROM target_allocations WHERE mandate_id = :m AND is_current = 1 AND deleted_at IS NULL"
        ), {"m": mandate_id})]


def test_losing_parallel_first_generate_is_a_409_not_a_500(api, advisor_user, session_factory, monkeypatch):
    client_id, mandate_id = _create_client_and_mandate(api, advisor_user)
    _seed_cashflows(api, client_id)
    _seed_wealth(api, client_id)
    _seed_goals(api, mandate_id)
    _seed_risk_profile(api, mandate_id)

    winner = api.post(f"/mandates/{mandate_id}/target-allocation/generate", json={})
    assert winner.status_code == 200, winner.text
    before = _current_rows(session_factory, mandate_id)
    assert len(before) == 1

    # Der Verlierer: seine Abfrage der aktuellen Zeile (mit FOR UPDATE) fand
    # nichts, weil der Gewinner erst danach gespeichert hat.
    import services.portfolio_engine as engine

    original = engine._current_target_allocation_or_none
    blind_calls = []

    def blind_for_update(db, mandate_id_, *, for_update=False):
        if for_update:
            blind_calls.append(mandate_id_)
            return None
        return original(db, mandate_id_, for_update=for_update)

    monkeypatch.setattr(engine, "_current_target_allocation_or_none", blind_for_update)
    loser = api.post(f"/mandates/{mandate_id}/target-allocation/generate", json={})
    assert blind_calls == [mandate_id]  # Gegenprobe: der nachgestellte Pfad wurde wirklich durchlaufen
    assert loser.status_code == 409, loser.text  # vor dem Fix: 500
    assert loser.json()["detail"] == CONFLICT

    # Der Stand des Gewinners ist unveraendert, es gibt genau eine aktuelle Zeile.
    assert _current_rows(session_factory, mandate_id) == before

    # Danach laeuft ein normaler Lauf wieder (keine vergiftete Sitzung, kein Rest).
    monkeypatch.setattr(engine, "_current_target_allocation_or_none", original)
    again = api.post(f"/mandates/{mandate_id}/target-allocation/generate", json={})
    assert again.status_code == 200, again.text
    assert len(_current_rows(session_factory, mandate_id)) == 1
