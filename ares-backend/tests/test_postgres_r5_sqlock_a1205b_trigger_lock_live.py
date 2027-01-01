"""A1205b B2 gegen ECHTES PostgreSQL: «Intervall aendern» parallel zur
Schreibphase der Systempruefung -- kein verlorenes Update.

Befund (Pruefer A1205b, Herleitung aus der PG-Sperrmatrix): die Schreibphase
sperrte nur das Mandat. «Intervall aendern» sperrt nur die Trigger-Zeile. Unter
READ COMMITTED las der Vergleich die alte Generation (der Berater hatte noch
nicht festgeschrieben), die Schreibphase rechnete die Faelligkeit mit dem alten
Intervall und ueberschrieb danach den festgeschriebenen Stand.

Fix: vor dem Vergleich ``SELECT ... FROM review_triggers ... FOR UPDATE``.
Zwei echte Verbindungen (zwei Engines), Barriere ueber ``pg_stat_activity``:
der Berater haelt die Zeilensperre, die Schreibphase wartet nachweislich auf
eine Sperre, erst dann schreibt der Berater fest. Erwartet:
``SystemReviewInputsChanged``, Intervall und Faelligkeit des Beraters bleiben.

Ohne ``POSTGRES_TEST_DATABASE_URL`` uebersprungen (im CI-Job ``postgres-rls``
gesetzt, eigener Schritt mit ``-v -rA``). Werte synthetisch.
"""
from __future__ import annotations

import threading
import time

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from models.mandates import Mandate
from models.review import ReviewTrigger
from services import review_engine as engine
from tests.test_postgres_r5_sqlock_two_firms_pool_live import NOW, TODAY, _session, pg, pytestmark  # noqa: F401


def test_frequency_change_in_flight_is_never_overwritten_by_the_write_phase(pg):
    from services.tenant_context import attach_tenant_context_reset, set_tenant_context

    # Ausgangslage: Systempruefung hat den Jahresreview-Trigger angelegt.
    a = _session(pg, "t-a")
    mandate = a.get(Mandate, "m-a")
    first = engine.SystemReviewRefreshPlan(now=NOW, today=TODAY, review_anchor=mandate.opened_at,
                                           inputs=engine.capture_system_review_inputs(a, mandate))
    a.commit()
    engine.apply_system_review_refresh(a, mandate, first)
    a.commit()
    trigger_id = a.query(ReviewTrigger.id).filter(ReviewTrigger.mandate_id == "m-a",
                                                  ReviewTrigger.trigger_type == "Zeit").scalar()
    # Rechenphase der veralteten Pruefung A (vor der Aenderung des Beraters).
    stale = engine.SystemReviewRefreshPlan(now=NOW, today=TODAY, review_anchor=mandate.opened_at,
                                           inputs=engine.capture_system_review_inputs(a, mandate))
    a.commit()
    pid_a = a.execute(text("SELECT pg_backend_pid()")).scalar()
    a.commit()

    second = create_engine(pg["app"].url.render_as_string(hide_password=False), future=True, pool_size=1,
                           max_overflow=0)
    attach_tenant_context_reset(second)
    advisor = sessionmaker(bind=second, expire_on_commit=False, autoflush=False)()
    set_tenant_context(advisor, "t-a")
    outcome: dict = {}
    try:
        trig = advisor.get(ReviewTrigger, trigger_id)
        trig.frequency = "halbjährlich"
        trig.next_due_at = "2027-03-31"
        advisor.flush()  # Zeilensperre gehalten, nicht festgeschrieben

        def write_phase():
            try:
                engine.apply_system_review_refresh(a, mandate, stale)
                a.commit()
                outcome["result"] = "written"
            except engine.SystemReviewInputsChanged:
                a.rollback()
                outcome["result"] = "stale"
            except Exception as exc:  # noqa: BLE001 - Beleg im Assert
                a.rollback()
                outcome["result"] = repr(exc)

        worker = threading.Thread(target=write_phase)
        worker.start()
        # Barriere: Schreibphase A wartet nachweislich auf eine Zeilensperre.
        waited = False
        with pg["owner"].connect() as probe:
            for _ in range(100):
                state = probe.execute(text(
                    "SELECT wait_event_type FROM pg_stat_activity WHERE pid = :pid"), {"pid": pid_a}).scalar()
                probe.rollback()
                if state == "Lock":
                    waited = True
                    break
                time.sleep(0.05)
        advisor.commit()
        worker.join(30)
        assert not worker.is_alive()
    finally:
        advisor.close()
        second.dispose()
        a.close()
    assert waited, "Schreibphase hat nicht auf die Trigger-Sperre gewartet"
    assert outcome == {"result": "stale"}, outcome
    with pg["owner"].connect() as conn:
        row = conn.execute(text("SELECT frequency, next_due_at FROM review_triggers WHERE id = :id"),
                           {"id": trigger_id}).one()
    assert tuple(row) == ("halbjährlich", "2027-03-31")


def test_a1205c_generation_and_mandate_counter_on_real_postgres(pg):
    """A1205c N4/N2 unter FORCE RLS (App-Rolle, Alembic head e3c8a1f6b2d9):
    (a) jedes UPDATE eines Review-Triggers erhoeht die Generation -- auch
    Roh-SQL und ``bulk_update_mappings`` ohne Generation (BEFORE-UPDATE-
    Trigger), der ORM-Weg genau um 1; (b) der Frische-Hook erhoeht den
    Aenderungszaehler des Mandats bei einer Katalogaenderung genau um 1."""
    from models.wealth import Goal

    s = _session(pg, "t-a")
    try:
        s.add(ReviewTrigger(id="trig-a1205c-pg", mandate_id="m-a", trigger_type="Ereignis", trigger_name="TESTWERT",
                            status="Aktiv", calendar_exported=0, is_system=0, tenant_id="t-a",
                            created_at=NOW, updated_at=NOW))
        s.commit()

        def gen():
            value = s.execute(text("SELECT generation FROM review_triggers WHERE id = 'trig-a1205c-pg'")).scalar()
            s.commit()
            return value

        g0 = gen()
        s.execute(text("update review_triggers set status = 'Erledigt' where id = 'trig-a1205c-pg'"))
        s.commit()
        g1 = gen()
        s.bulk_update_mappings(ReviewTrigger, [{"id": "trig-a1205c-pg", "status": "Aktiv"}])
        s.commit()
        g2 = gen()
        s.get(ReviewTrigger, "trig-a1205c-pg").status = "Erledigt"
        s.commit()
        g3 = gen()
        assert (g1 - g0, g2 - g1, g3 - g2) == (1, 1, 1), (g0, g1, g2, g3)

        def counter():
            value = s.execute(text("SELECT input_generation FROM mandates WHERE id = 'm-a'")).scalar()
            s.commit()
            return value

        c0 = counter()
        s.add(Goal(id="g-a1205c-pg", mandate_id="m-a", client_id="c-a", tenant_id="t-a", goal_family="Vermoegen",
                   goal_type="Vermoegensziel", label="TESTWERT Ziel", rank=9, goal_scope="Beratungsvermögen",
                   value_mode="nominal", target_wealth_rappen=50_000_00, target_date="2036-12-31",
                   is_ongoing=0, hardness="Primaer", is_active=1, created_at=NOW, updated_at=NOW))
        s.commit()
        assert counter() == c0 + 1
    finally:
        s.rollback()
        s.close()
