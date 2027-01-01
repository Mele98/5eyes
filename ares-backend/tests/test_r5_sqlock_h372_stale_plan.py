"""R5 sqlock / Codex H-372: eine veraltete Systempruefung loest nie einen
juengeren Alarm auf (C-H372-03); die 503-Meldung verspricht «nicht
gespeichert» nur bei vollstaendigem Rollback (C-H372-04).

Befund C-H372-03 (P1): Die Rechenphase merkt sich ``now`` und die
Zielbewertung; die Schreibphase las den Trigger nach dem Commit frisch, pruefte
aber weder die fachliche Version noch das Alter des Ergebnisses. Eine alte
Entwarnung A (12:00) loeste einen neueren Alarm B (12:01) auf: «Erledigt»,
Wert geloescht, ``updated_at`` lief rueckwaerts.

Fix: Vor der Berechnung werden fachliche Eingangsversion (Inhalts-Pruefwert
ueber Mandat, Allokation, Risikoprofil, Ziele, Review-Anker, Vermoegen,
Cashflows, Empfehlungslaeufe) und die Generation jedes System-Triggers
erfasst. Die kurze Schreibtransaktion nimmt zuerst die Sperre und vergleicht
dann atomar -- einschliesslich der ersten Anlage. Bei Abweichung wird nichts
geschrieben; der Endpunkt verwirft die Pruefung und fordert sie neu an.

Echte Datei-DB mit Produktionskonfiguration (WAL, busy_timeout), zwei
Sessions = zwei echte Verbindungen. Nur die lange Berechnung ist ersetzt
(Stub liest die Ziele aus der DB). Datum eingefroren (2027-01-02). Alle Namen
sind TESTWERTE.
"""
from __future__ import annotations

import ast
import sys
import threading
import time
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session

BACKEND_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND_ROOT / "tests"))

from test_r5_sqlock_refresh_concurrent_writes import (  # noqa: E402,F401
    TENANT, _frozen_day, _login_as, h, prod_client, prod_session_factory,
)
import services.review_engine as engine  # noqa: E402
from core.customer_terms import (  # noqa: E402
    DB_LOCK_CONTENTION_NOT_SAVED_TEXT, DB_LOCK_CONTENTION_OUTCOME_OPEN_TEXT, SYSTEM_REVIEW_INPUTS_CHANGED_TEXT,
)
from models.clients import Client  # noqa: E402
from models.mandates import Mandate  # noqa: E402
from models.review import AdvisoryLog, ReviewTrigger  # noqa: E402
from models.wealth import Cashflow, Goal  # noqa: E402

GOALS = engine.SYSTEM_TRIGGER_GOALS
ALARM = {"Pension": ("nicht_erreichbar", 1)}
ALL_CLEAR: dict = {}


@pytest.fixture()
def world(monkeypatch):
    """Zielanalyse-Stub: Status je Ziel aus ``world`` (Default «erreichbar»),
    Ziele aus der DB -- ein neues Ziel erscheint also in der naechsten Pruefung."""
    state = {"status": dict(ALL_CLEAR), "calls": 0}

    def payload(**kwargs):
        state["calls"] += 1
        goals = kwargs["db"].query(Goal).filter(Goal.mandate_id == kwargs["mandate"].id,
                                                Goal.deleted_at.is_(None)).order_by(Goal.rank).all()
        analysis = []
        for goal in goals:
            status, pct = state["status"].get(goal.label, ("erreichbar", 90))
            analysis.append({"label": goal.label, "status": status, "success_probability_pct": pct})
        return {"buckets": [], "goal_analysis": analysis}

    monkeypatch.setattr(engine, "_current_target_allocation_or_none",
                        lambda db, mandate_id: SimpleNamespace(id="alloc-h372", context_artifacts_required=0))
    monkeypatch.setattr(engine, "ensure_runtime_reference_data",
                        lambda *a, **k: (SimpleNamespace(id="policy-h372"), SimpleNamespace(id="cma-h372")))
    monkeypatch.setattr(engine, "build_target_payload_from_allocation", payload)
    return state


def _clock(monkeypatch, value: str) -> None:
    monkeypatch.setattr(engine, "_now", lambda: value)


def _prepare(SF, mandate_id, world, status, monkeypatch, now):
    """Rechenphase auf eigener Verbindung; Lesetransaktion danach beendet."""
    world["status"] = dict(status)
    _clock(monkeypatch, now)
    s = SF()
    mandate = s.get(Mandate, mandate_id)
    plan = engine.prepare_system_review_refresh(s, mandate, "adv")
    s.commit()
    return s, mandate, plan


def _apply(session, mandate, plan):
    try:
        engine.apply_system_review_refresh(session, mandate, plan)
        session.commit()
    except BaseException:
        session.rollback()
        raise
    finally:
        session.close()


def _goal_trigger(SF, mandate_id):
    with SF() as s:
        row = s.query(ReviewTrigger).filter(ReviewTrigger.mandate_id == mandate_id,
                                            ReviewTrigger.trigger_name == GOALS).one_or_none()
        return None if row is None else (row.status, row.triggered_value, row.updated_at, row.generation)


def test_codex_probe_raced372_old_all_clear_never_resolves_newer_alarm(prod_session_factory, world, monkeypatch):
    """Codex-Probe raced372.py als Test (echte ORM-Tabelle, getrennte Sessions)."""
    SF = prod_session_factory
    m = h._seed_mandate(SF, suffix="h372probe", tenant_id=TENANT)
    mid = m["mandate_id"]
    # 1. Langsame Pruefung A (12:00, Entwarnung) und Pruefung A0 (12:00, Bewertung
    #    unbekannt) -- beide VOR der ersten Anlage des Ziel-Triggers berechnet.
    sa, ma, plan_a = _prepare(SF, mid, world, ALL_CLEAR, monkeypatch, "2026-12-31T12:00:00.000Z")
    assert plan_a.engine_checked and plan_a.endangered_goals == []
    s0, m0, plan_0 = _prepare(SF, mid, world, ALL_CLEAR, monkeypatch, "2026-12-31T12:00:00.000Z")
    plan_0.endangered_goals = None
    assert _goal_trigger(SF, mid) is None
    # 2. B (12:01) mit Ziel «Pension» nicht erreichbar: legt den Trigger an.
    sb, mb, plan_b = _prepare(SF, mid, world, ALARM, monkeypatch, "2026-12-31T12:01:00.000Z")
    _apply(sb, mb, plan_b)
    alarm = _goal_trigger(SF, mid)
    assert alarm[:3] == ("Ausgelöst", "Pension: 1%", "2026-12-31T12:01:00.000Z")
    # 3. Gegenprobe: alter Plan mit unbekannter Bewertung laesst den Alarm stehen.
    with pytest.raises(engine.SystemReviewInputsChanged):
        _apply(s0, m0, plan_0)
    assert _goal_trigger(SF, mid) == alarm
    # 4. Alte Entwarnung A: Soll -- Alarm unveraendert (12:01), typisierter Konflikt.
    with pytest.raises(engine.SystemReviewInputsChanged):
        _apply(sa, ma, plan_a)
    assert _goal_trigger(SF, mid) == alarm
    # 5. Positivkontrolle: 12:02 neuer Alarm, 12:03 aktuelle Entwarnung loest ihn auf.
    sc, mc, plan_c = _prepare(SF, mid, world, ALARM, monkeypatch, "2026-12-31T12:02:00.000Z")
    _apply(sc, mc, plan_c)
    assert _goal_trigger(SF, mid)[:3] == ("Ausgelöst", "Pension: 1%", "2026-12-31T12:02:00.000Z")
    sd, md, plan_d = _prepare(SF, mid, world, ALL_CLEAR, monkeypatch, "2026-12-31T12:03:00.000Z")
    _apply(sd, md, plan_d)
    status, value, updated_at, generation = _goal_trigger(SF, mid)
    assert (status, value, updated_at) == ("Erledigt", None, "2026-12-31T12:03:00.000Z")
    assert generation > alarm[3]


def test_equal_timestamps_do_not_hide_a_newer_alarm(prod_session_factory, world, monkeypatch):
    """Uhrzeit allein schuetzt nicht: A und B mit identischem ``now``; die
    Generation des Triggers entscheidet."""
    SF = prod_session_factory
    m = h._seed_mandate(SF, suffix="h372tie", tenant_id=TENANT)
    mid = m["mandate_id"]
    same = "2026-12-31T12:00:00.000Z"
    s1, m1, first = _prepare(SF, mid, world, ALARM, monkeypatch, same)
    _apply(s1, m1, first)  # Trigger existiert (Ausgelöst)
    sa, ma, plan_a = _prepare(SF, mid, world, ALL_CLEAR, monkeypatch, same)
    sb, mb, plan_b = _prepare(SF, mid, world, ALARM, monkeypatch, same)
    _apply(sb, mb, plan_b)
    before = _goal_trigger(SF, mid)
    with pytest.raises(engine.SystemReviewInputsChanged):
        _apply(sa, ma, plan_a)
    assert _goal_trigger(SF, mid) == before and before[0] == "Ausgelöst"


def test_plan_without_input_version_writes_nothing(prod_session_factory, world, monkeypatch):
    SF = prod_session_factory
    m = h._seed_mandate(SF, suffix="h372none", tenant_id=TENANT)
    s, mandate, plan = _prepare(SF, m["mandate_id"], world, ALL_CLEAR, monkeypatch, "2026-12-31T12:00:00.000Z")
    plan.inputs = None
    with pytest.raises(engine.SystemReviewInputsChanged):
        _apply(s, mandate, plan)
    with SF() as check:
        assert check.query(ReviewTrigger).filter(ReviewTrigger.mandate_id == m["mandate_id"]).count() == 0


def _barrier_before_apply(monkeypatch, change):
    """Barriere VOR dem Schreiben von A: die erste Schreibphase wartet, bis die
    zweite Verbindung ``change`` festgeschrieben hat."""
    import routers.review as review_router

    real_apply = review_router.apply_system_review_refresh
    calls = {"n": 0}
    reached, release = threading.Event(), threading.Event()

    def gated(db, mandate, plan):
        calls["n"] += 1
        if calls["n"] == 1:
            reached.set()
            assert release.wait(30)
        return real_apply(db, mandate, plan)

    monkeypatch.setattr(review_router, "apply_system_review_refresh", gated)

    def run(client, mandate_id):
        result: dict = {}
        worker = threading.Thread(target=lambda: result.update(
            response=client.post(f"/mandates/{mandate_id}/triggers/system-refresh")))
        worker.start()
        try:
            assert reached.wait(30), "Schreibphase A nicht erreicht"
            change()
        finally:
            release.set()
            worker.join(60)
        assert not worker.is_alive()
        return result["response"], calls["n"]

    return run


def test_new_goal_between_calculation_and_write_is_never_resolved_away(
        prod_session_factory, prod_client, world, monkeypatch):
    """Neues, gefaehrdetes Ziel waehrend der Berechnung (ohne zweiten Refresh):
    A darf nicht «alles erreichbar» schreiben; die neu angeforderte Pruefung
    sieht das Ziel und loest Alarm aus."""
    SF = prod_session_factory
    m = h._seed_mandate(SF, suffix="h372goal", tenant_id=TENANT)
    mid = m["mandate_id"]
    _login_as(m["advisor_id"])
    world["status"] = {"Neues Ziel": ("nicht_erreichbar", 3)}

    def add_goal():
        with SF() as s:  # zweite, echte Verbindung
            s.add(Goal(id=f"goal-new-{uuid.uuid4().hex[:6]}", mandate_id=mid, client_id=m["client_id"],
                       goal_family="Vermoegen", goal_type="Vermoegensziel", label="Neues Ziel", rank=3,
                       goal_scope="Beratungsvermögen", value_mode="nominal", target_wealth_rappen=900_000_00,
                       target_date="2035-12-31", is_ongoing=0, hardness="Primaer", is_active=1,
                       created_at="2027-01-02T08:00:00.000Z", updated_at="2027-01-02T08:00:00.000Z"))
            s.commit()

    response, applies = _barrier_before_apply(monkeypatch, add_goal)(prod_client, mid)
    assert response.status_code == 200, response.text
    assert applies == 2  # veraltete Pruefung verworfen, einmal neu angefordert
    status, value, _, _ = _goal_trigger(SF, mid)
    assert (status, value) == ("Ausgelöst", "Neues Ziel: 3%")


def test_changed_review_anchor_between_calculation_and_write_wins(
        prod_session_factory, prod_client, world, monkeypatch):
    """Geaenderter Review-Anker waehrend der Berechnung: der Jahresreview-
    Trigger traegt den neuen Anker, nicht den der veralteten Pruefung."""
    SF = prod_session_factory
    m = h._seed_mandate(SF, suffix="h372anchor", tenant_id=TENANT)
    mid = m["mandate_id"]
    _login_as(m["advisor_id"])

    def add_anchor():
        with SF() as s:
            s.add(AdvisoryLog(id=str(uuid.uuid4()), mandate_id=mid, advisor_id=m["advisor_id"],
                              entry_type="Jahresreview", title="Jahresreview 2026", entry_date="2026-12-30",
                              status="Empfohlen", version=1, created_at="2027-01-02T08:00:00.000Z",
                              updated_at="2027-01-02T08:00:00.000Z"))
            s.commit()

    response, applies = _barrier_before_apply(monkeypatch, add_anchor)(prod_client, mid)
    assert response.status_code == 200, response.text
    assert applies == 2
    with SF() as s:
        review = s.query(ReviewTrigger).filter(ReviewTrigger.mandate_id == mid,
                                               ReviewTrigger.trigger_type == "Zeit",
                                               ReviewTrigger.is_system == 1).one()
        assert review.triggered_notes == "Letzter dokumentierter Review-Anker: 2026-12-30"
        assert review.next_due_at == "2027-12-30"


def test_newer_refresh_between_calculation_and_write_is_kept(
        prod_session_factory, prod_client, world, monkeypatch):
    """Zwei Verbindungen, Barriere vor A: dazwischen schreibt Pruefung B einen
    Alarm. A wird verworfen und neu angefordert; die neue Pruefung rechnet mit
    dem aktuellen Stand (hier weiterhin Alarm) -- der Alarm bleibt."""
    SF = prod_session_factory
    m = h._seed_mandate(SF, suffix="h372b", tenant_id=TENANT)
    mid = m["mandate_id"]
    _login_as(m["advisor_id"])
    world["status"] = dict(ALL_CLEAR)

    def refresh_b():
        world["status"] = dict(ALARM)
        with SF() as s:
            engine.refresh_system_review_triggers(s, s.get(Mandate, mid), m["advisor_id"])
            s.commit()

    response, applies = _barrier_before_apply(monkeypatch, refresh_b)(prod_client, mid)
    assert response.status_code == 200, response.text
    assert applies == 2
    assert _goal_trigger(SF, mid)[:2] == ("Ausgelöst", "Pension: 1%")


def test_inputs_changing_on_every_attempt_end_in_typed_409(prod_session_factory, prod_client, world, monkeypatch):
    """Aendern sich die Eingaben bei jedem Versuch, endet der Endpunkt nach
    der begrenzten Zahl Versuche mit 409 und Code -- nie mit einer Aufloesung."""
    import routers.review as review_router

    SF = prod_session_factory
    m = h._seed_mandate(SF, suffix="h372loop", tenant_id=TENANT)
    mid = m["mandate_id"]
    _login_as(m["advisor_id"])
    real_apply = review_router.apply_system_review_refresh
    calls = {"n": 0}

    def churn(db, mandate, plan):
        calls["n"] += 1
        with SF() as other:
            other.add(Cashflow(id=f"cf-{uuid.uuid4().hex[:8]}", client_id=m["client_id"], label="Bonus",
                               cashflow_type="Income", amount_rappen=1_000_00, currency="CHF",
                               frequency="jährlich", nature="wiederkehrend", is_active=1,
                               created_at="2027-01-02T08:00:00.000Z", updated_at="2027-01-02T08:00:00.000Z"))
            other.commit()
        return real_apply(db, mandate, plan)

    monkeypatch.setattr(review_router, "apply_system_review_refresh", churn)
    response = prod_client.post(f"/mandates/{mid}/triggers/system-refresh")
    assert response.status_code == 409, response.text
    detail = response.json()["detail"]
    assert detail["reason_code"] == "SYSTEM_REVIEW_INPUTS_CHANGED"
    assert detail["message"] == SYSTEM_REVIEW_INPUTS_CHANGED_TEXT
    assert calls["n"] == engine.SYSTEM_REVIEW_REFRESH_ATTEMPTS == 3
    with SF() as s:
        assert s.query(ReviewTrigger).filter(ReviewTrigger.mandate_id == mid).count() == 0


def test_calculation_holds_no_write_lock_and_write_phase_is_atomic(prod_session_factory, world, monkeypatch):
    """Kein globaler Schreiblock waehrend der Berechnung; in der Schreibphase
    liegt die Sperre schon VOR dem Vergleich: ein neues Ziel einer zweiten
    Verbindung genau zwischen Vergleich und Schreiben kann nicht festgeschrieben
    werden (sonst wuerde eine Entwarnung trotz neuem Ziel geschrieben)."""
    SF = prod_session_factory
    m = h._seed_mandate(SF, suffix="h372atomic", tenant_id=TENANT)
    s, mandate, plan = _prepare(SF, m["mandate_id"], world, ALL_CLEAR, monkeypatch, "2026-12-31T12:00:00.000Z")
    # Nach der Berechnung frei. A1205b B1: clients gehoert jetzt zum Pruefwert
    # (die Rechnung liest Kanton, Geburtsdatum, ...); der Anzeigename des
    # Beraters nicht (services/system_review_inputs.py).
    with SF() as other:
        other.execute(text("UPDATE users SET full_name = 'Berater TESTWERT frei' WHERE id = :id"),
                      {"id": m["advisor_id"]})
        other.commit()
    real_capture = engine.capture_system_review_inputs
    outcome: list[str] = []

    def capture_then_race(db, mandate_):
        version = real_capture(db, mandate_)
        raw = SF.kw["bind"].raw_connection()
        try:
            raw.execute("PRAGMA busy_timeout = 100")
            raw.execute(
                "INSERT INTO goals (id, mandate_id, client_id, goal_family, goal_type, label, rank, goal_scope, "
                "value_mode, is_ongoing, hardness, is_active, created_at, updated_at) VALUES "
                "('goal-race', ?, ?, 'Vermoegen', 'Vermoegensziel', 'Rennen', 9, 'Beratungsvermögen', "
                "'nominal', 0, 'Primaer', 1, '2027-01-02', '2027-01-02')", (m["mandate_id"], m["client_id"]))
            raw.commit()
            outcome.append("committed")
        except Exception as exc:  # noqa: BLE001 - erwartet: database is locked
            outcome.append(str(exc))
            raw.rollback()
        finally:
            raw.close()
        return version

    monkeypatch.setattr(engine, "capture_system_review_inputs", capture_then_race)
    try:
        engine.apply_system_review_refresh(s, mandate, plan)
        s.commit()
    finally:
        s.close()
    assert outcome == ["database is locked"], outcome
    with SF() as check:
        assert check.execute(text("SELECT full_name FROM users WHERE id = :id"),
                             {"id": m["advisor_id"]}).scalar() == "Berater TESTWERT frei"
        assert check.get(Goal, "goal-race") is None


def test_every_orm_and_bulk_write_bumps_the_generation(prod_session_factory, prod_client, monkeypatch):
    SF = prod_session_factory
    m = h._seed_mandate(SF, suffix="h372gen", tenant_id=TENANT)
    _login_as(m["advisor_id"])
    monkeypatch.setattr(engine, "build_target_payload_from_allocation", lambda **k: {"buckets": [], "goal_analysis": []})
    assert prod_client.post(f"/mandates/{m['mandate_id']}/triggers/system-refresh").status_code == 200
    with SF() as s:
        trig = s.query(ReviewTrigger).filter(ReviewTrigger.mandate_id == m["mandate_id"],
                                             ReviewTrigger.trigger_type == "Zeit").one()
        tid, g0 = trig.id, trig.generation
    r = prod_client.put(f"/mandates/{m['mandate_id']}/triggers/{tid}/frequency", json={"frequency": "halbjährlich"})
    assert r.status_code == 200, r.text
    with SF() as s:
        g1 = s.get(ReviewTrigger, tid).generation
        s.get(ReviewTrigger, tid).next_due_at = "2026-12-01"
        s.commit()
    with SF() as s:
        g2 = s.get(ReviewTrigger, tid).generation
    r = prod_client.put(f"/mandates/{m['mandate_id']}/triggers/{tid}/resolve",
                        json={"decision": "Erledigt", "triggered_notes": "TESTWERT"})
    assert r.status_code == 200, r.text
    with SF() as s:
        g3 = s.get(ReviewTrigger, tid).generation
    assert g0 < g1 < g2 < g3, (g0, g1, g2, g3)


def _is_review_trigger_ref(node) -> bool:
    """``ReviewTrigger`` oder ``ReviewTrigger.__table__`` (auch ``models.review.ReviewTrigger``)."""
    if isinstance(node, ast.Attribute) and node.attr == "__table__":
        node = node.value
    return (isinstance(node, ast.Name) and node.id == "ReviewTrigger") or (
        isinstance(node, ast.Attribute) and node.attr == "ReviewTrigger")


def _chain_calls(node):
    """Alle Aufrufe einer Methodenkette, vom letzten zum ersten."""
    while isinstance(node, ast.Call):
        yield node
        if not isinstance(node.func, ast.Attribute):
            return
        node = node.func.value


def _chain_has(node, callee: str) -> bool:
    return any(_callee_name(call) == callee and call.args and _is_review_trigger_ref(call.args[0])
               for call in _chain_calls(node))


def _callee_name(call) -> str | None:
    func = call.func
    return func.id if isinstance(func, ast.Name) else func.attr if isinstance(func, ast.Attribute) else None


def _sets_generation_key(node) -> bool:
    if isinstance(node, ast.Constant):
        return node.value == "generation"
    return isinstance(node, ast.Attribute) and node.attr == "generation"


def _bulk_update_offenders(source: str, name: str = "<src>") -> tuple[int, list[str]]:
    """A1205b B7: jeder Massen-UPDATE auf ``review_triggers`` setzt ``generation``.

    Erkannt: ``update(ReviewTrigger)`` bzw. ``update(ReviewTrigger.__table__)``
    (auch ``sa.update``/``sqlalchemy.update``) mit ``.values(...)``,
    ``db.query(ReviewTrigger)...update({...})`` und Roh-SQL «UPDATE review_triggers»."""
    seen, offenders = 0, []
    for node in ast.walk(ast.parse(source)):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
            continue
        if node.func.attr == "values":
            if _chain_has(node.func.value, "update"):
                seen += 1
                keys = {kw.arg for kw in node.keywords}
                dict_keys = [k for a in node.args if isinstance(a, ast.Dict) for k in a.keys]
                if "generation" not in keys and not any(_sets_generation_key(k) for k in dict_keys):
                    offenders.append(f"{name}:{node.lineno}")
        elif node.func.attr == "update":
            if _chain_has(node.func.value, "query"):
                seen += 1
                arg = node.args[0] if node.args else None
                if not (isinstance(arg, ast.Dict) and any(_sets_generation_key(k) for k in arg.keys)):
                    offenders.append(f"{name}:{node.lineno}")
    for line_no, line in enumerate(source.splitlines(), 1):
        if "UPDATE review_triggers" in line.replace('"', "").replace("'", "") and "generation" not in line:
            offenders.append(f"{name}:{line_no}")
    return seen, offenders


@pytest.mark.parametrize("snippet", [
    "db.execute(update(ReviewTrigger).where(ReviewTrigger.id == 1).values(status='x'))",
    "db.execute(update(ReviewTrigger.__table__).values(status='x'))",
    "db.execute(sa.update(ReviewTrigger).values({'status': 'x'}))",
    "db.query(ReviewTrigger).filter(ReviewTrigger.id == 1).update({'status': 'x'})",
    "db.query(models.review.ReviewTrigger).update({ReviewTrigger.status: 'x'}, synchronize_session=False)",
    "db.execute(text('UPDATE review_triggers SET status = 1'))",
])
def test_guard_bulk_update_detects_every_form(snippet):
    """Positivkontrolle des Waechters: jede Schreibform ohne Generation ist rot."""
    seen_or_line = _bulk_update_offenders(snippet)
    assert seen_or_line[1], snippet


@pytest.mark.parametrize("snippet", [
    "db.execute(update(ReviewTrigger).values(status='x', generation=ReviewTrigger.generation + 1))",
    "db.query(ReviewTrigger).update({'status': 'x', ReviewTrigger.generation: ReviewTrigger.generation + 1})",
    "db.query(Goal).update({'status': 'x'})",
])
def test_guard_bulk_update_accepts_generation_and_other_tables(snippet):
    assert not _bulk_update_offenders(snippet)[1], snippet


def test_guard_every_bulk_update_of_review_triggers_sets_the_generation():
    """Waechter: jeder Massen-UPDATE auf ``review_triggers`` im Produktcode
    setzt ``generation`` (Massen-UPDATEs umgehen das ORM-Ereignis)."""
    offenders, seen = [], 0
    for path in list((BACKEND_ROOT / "routers").glob("*.py")) + list((BACKEND_ROOT / "services").rglob("*.py")) \
            + list((BACKEND_ROOT / "core").glob("*.py")) + list((BACKEND_ROOT / "models").glob("*.py")) \
            + list((BACKEND_ROOT / "scripts").rglob("*.py")):
        source = path.read_text(encoding="utf-8-sig")
        if "ReviewTrigger" not in source and "review_triggers" not in source:
            continue
        count, found = _bulk_update_offenders(source, path.name)
        seen += count
        offenders += found
    assert seen >= 1 and not offenders, (seen, offenders)


# ---------------------------------------------------------------------------
# C-H372-04: «nicht gespeichert» nur bei nachweislich vollstaendigem Rollback
# ---------------------------------------------------------------------------

def _contract_app(SF, *, ledger=True):
    """Pruefvertrag mit den echten Bausteinen (RequestContextMiddleware,
    zentrale Handler): ein Endpunkt mit zwei Transaktionen."""
    from core.middleware import RequestContextMiddleware, install_exception_handlers

    app = FastAPI()
    if ledger:
        app.add_middleware(RequestContextMiddleware)
    install_exception_handlers(app)

    def db():
        with SF() as s:
            yield s

    @app.post("/two-step/{client_id}")
    def two_step(client_id: str, s: Session = Depends(db)):
        s.execute(text("UPDATE clients SET canton = 'TI' WHERE id = :id"), {"id": client_id})
        s.commit()  # erste Transaktion festgeschrieben
        s.execute(text("UPDATE clients SET last_name = 'Zwei' WHERE id = :id"), {"id": client_id})
        s.commit()
        return {"ok": True}

    @app.post("/one-step/{client_id}")
    def one_step(client_id: str, s: Session = Depends(db)):
        s.execute(text("SELECT 1")).all()
        s.commit()  # Commit ohne Schreiben zaehlt nicht
        s.execute(text("UPDATE clients SET last_name = 'Eins' WHERE id = :id"), {"id": client_id})
        s.commit()
        return {"ok": True}

    return app


def _hold_lock_on_second_write(SF, monkeypatch, marker: str):
    """Eine fremde Verbindung nimmt die Schreibsperre, sobald die zu pruefende
    Anfrage ihre ``marker``-Anweisung absetzt -- deterministisch, ohne Zeitrennen."""
    from sqlalchemy import event

    bind = SF.kw["bind"]
    holder = {"conn": None}

    def before(conn, cursor, statement, params, context, executemany):
        if marker in statement and holder["conn"] is None:
            raw = bind.raw_connection()
            raw.execute("UPDATE tenants SET display_name = display_name WHERE 1 = 0")
            holder["conn"] = raw
            conn.connection.dbapi_connection.execute("PRAGMA busy_timeout = 200")

    event.listen(bind, "before_cursor_execute", before)
    return holder, lambda: (event.remove(bind, "before_cursor_execute", before),
                            holder["conn"] and (holder["conn"].rollback(), holder["conn"].close()))


def test_lock_after_an_earlier_commit_is_never_reported_as_not_saved(prod_session_factory, monkeypatch):
    """Gegenprobe Codex: erste Transaktion festgeschrieben, zweite scheitert an
    der Sperre. Erwartet: neutraler Satz, Code OUTCOME_OPEN, kein «nicht
    gespeichert», ``retry_safe`` falsch -- und der erste Commit bleibt sichtbar."""
    SF = prod_session_factory
    m = h._seed_mandate(SF, suffix="h372two", tenant_id=TENANT)
    holder, cleanup = _hold_lock_on_second_write(SF, monkeypatch, "last_name = 'Zwei'")
    try:
        with TestClient(_contract_app(SF), raise_server_exceptions=False) as c:
            r = c.post(f"/two-step/{m['client_id']}")
    finally:
        cleanup()
    assert holder["conn"] is not None
    assert r.status_code == 503, r.text
    assert r.headers.get("Retry-After") == "3"
    detail = r.json()["detail"]
    assert detail["reason_code"] == "DB_LOCK_CONTENTION_OUTCOME_OPEN"
    assert detail["message"] == DB_LOCK_CONTENTION_OUTCOME_OPEN_TEXT
    assert detail["retry_safe"] is False
    assert "nicht gespeichert" not in r.text
    with SF() as s:
        row = s.get(Client, m["client_id"])
        assert row.canton == "TI" and row.last_name != "Zwei"


def test_lock_without_any_written_commit_says_not_saved(prod_session_factory, monkeypatch):
    SF = prod_session_factory
    m = h._seed_mandate(SF, suffix="h372one", tenant_id=TENANT)
    holder, cleanup = _hold_lock_on_second_write(SF, monkeypatch, "last_name = 'Eins'")
    try:
        with TestClient(_contract_app(SF), raise_server_exceptions=False) as c:
            r = c.post(f"/one-step/{m['client_id']}")
    finally:
        cleanup()
    assert r.status_code == 503, r.text
    detail = r.json()["detail"]
    assert detail["reason_code"] == "DB_LOCK_CONTENTION_NOT_SAVED"
    assert detail["message"] == DB_LOCK_CONTENTION_NOT_SAVED_TEXT
    assert detail["retry_safe"] is True
    with SF() as s:
        assert s.get(Client, m["client_id"]).last_name != "Eins"


def test_lock_without_ledger_promises_nothing(prod_session_factory, monkeypatch):
    """Ohne Zaehlung (kein Anfrage-Kontext) ist kein Rollback belegt: neutral."""
    SF = prod_session_factory
    m = h._seed_mandate(SF, suffix="h372noledger", tenant_id=TENANT)
    holder, cleanup = _hold_lock_on_second_write(SF, monkeypatch, "last_name = 'Eins'")
    try:
        with TestClient(_contract_app(SF, ledger=False), raise_server_exceptions=False) as c:
            r = c.post(f"/one-step/{m['client_id']}")
    finally:
        cleanup()
    assert r.status_code == 503, r.text
    assert r.json()["detail"]["reason_code"] == "DB_LOCK_CONTENTION_OUTCOME_OPEN"
    assert "nicht gespeichert" not in r.text


def test_lock_outside_a_request_promises_nothing():
    from core.middleware import db_lock_contention_error

    err = db_lock_contention_error(nothing_committed=False)
    assert err.as_detail()["reason_code"] == "DB_LOCK_CONTENTION_OUTCOME_OPEN"
    assert "nicht gespeichert" not in err.as_detail()["message"]


def test_write_ledger_never_touches_an_invalidated_connection(prod_session_factory):
    """CI-Befund SQLCipher: das Rollback-Ereignis einer ungueltig gemachten
    Verbindung darf nicht neu verbinden (PendingRollbackError), auch nicht in
    einer Anfrage mit Zaehlung."""
    from core.middleware import request_write_ledger

    bind = prod_session_factory.kw["bind"]
    for in_request in (False, True):
        with request_write_ledger() if in_request else _nullcontext():
            c = bind.connect()
            c.exec_driver_sql("SELECT 1").all()
            c.invalidate()
            c.close()


class _nullcontext:
    def __enter__(self):
        return None

    def __exit__(self, *exc):
        return False
