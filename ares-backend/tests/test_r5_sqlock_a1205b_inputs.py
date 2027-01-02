"""A1205b (Pruefer, REJECTED @abbce786): Pruefwert der Systempruefung ueber
ALLE Eingaben der ECHTEN Rechenphase, Sperre der Trigger-Zeilen, Zaehlung nach
dem tatsaechlichen RELEASE, typisierter 409 mit Aktion.

B1 (P1): Der Pruefwert umfasste 8 Tabellen; die Rechnung liest 22 (u. a.
Planungsannahmen, Zufluesse, Kunde, CMA, Policy, Hausmatrix, Produkte, Kurse,
FX). Pruefer-Probe: Inflation 150 -> 600 bps zwischen Rechnen und Schreiben,
die alte Bewertung wurde trotzdem geschrieben. Fix: ein Pruefwert aus dem
Katalog der Beratungs-Frische (``DEPENDENCY_SOURCES``) plus begruendete
Zusatzquellen (``services/system_review_inputs.py``).

Waechter: die Lesungen der ECHTEN Rechenphase (Foundation-Beispiel und eine
zweite Persona mit eigenem Fonds, Kursen, FX, Cashflow und Zufluss; kein Stub)
werden per SQL-Ereignis mitgeschnitten; jede gelesene Tabelle steht im
Pruefwert oder begruendet auf der Ausnahmeliste. Je gelesener Tabelle eine
Aenderung zwischen Rechnen und Schreiben -> ``SystemReviewInputsChanged``
(B8: toetet die Mutanten «Tabelle aus dem Pruefwert entfernt»).
Querschnitt: eine irrelevante Aenderung laesst die Pruefung gueltig.

Echte Datei-DB mit Produktionskonfiguration (WAL, busy_timeout); Aenderungen
ueber eine zweite, rohe Verbindung. Datum eingefroren (2027-01-02). Alle Namen
und Werte sind TESTWERTE.
"""
from __future__ import annotations

import re
import sys
import threading
import time
import uuid
from pathlib import Path

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import event, text
from sqlalchemy.orm import Session, sessionmaker

BACKEND_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = BACKEND_ROOT.parent
sys.path.insert(0, str(BACKEND_ROOT / "tests"))

from monolith_source import read_monolith_bundle  # noqa: E402
from test_r5_sqlock_refresh_concurrent_writes import (  # noqa: E402,F401
    TENANT, _frozen_day, _login_as, h, prod_client, prod_session_factory,
)
import services.review_engine as engine  # noqa: E402
import services.system_review_inputs as sri  # noqa: E402
from core.customer_terms import (  # noqa: E402
    DB_LOCK_CONTENTION_OUTCOME_OPEN_TEXT, SYSTEM_REVIEW_INPUTS_CHANGED_TEXT, SYSTEM_REVIEW_RETRY_ACTION_TEXT,
)
from models.clients import Client  # noqa: E402
from models.mandates import Mandate  # noqa: E402
from models.review import ReviewTrigger  # noqa: E402
from models.snapshots import DEPENDENCY_SOURCES  # noqa: E402
from models.tenant import Tenant  # noqa: E402
from models.users import User  # noqa: E402
from schemas.review import ANNUAL_REVIEW_ANCHOR_ENTRY_TYPES  # noqa: E402

ADVISOR = "advisor-a1205b"
FOUNDATION_TENANT = "main"
NOW = "2027-01-02T08:00:00.000Z"
_TABLES = re.compile(r'\b(?:FROM|JOIN)\s+"?([A-Za-z_][A-Za-z0-9_]*)"?', re.IGNORECASE)


# ---------------------------------------------------------------------------
# Welt: Foundation-Beispiel (echt) und zweite Persona
# ---------------------------------------------------------------------------

def _seed_foundation(SF) -> dict:
    from services.foundation_example import FOUNDATION_MANDATE_NUMBER, upsert_foundation_example_case

    with SF() as s:
        s.add(Tenant(id=FOUNDATION_TENANT, display_name="Firma", slug="firma", created_at=NOW, updated_at=NOW))
        adv = User(id=ADVISOR, username=ADVISOR, password_hash="h", full_name="Berater TESTWERT", role="advisor",
                   is_active=1, tenant_id=FOUNDATION_TENANT, created_at=NOW, updated_at=NOW)
        s.add(adv)
        s.commit()
        upsert_foundation_example_case(s, adv)
        s.commit()
        mandate = s.query(Mandate).filter(Mandate.mandate_number == FOUNDATION_MANDATE_NUMBER).one()
        return {"mandate_id": mandate.id, "client_id": mandate.client_id}


def _raw(SF):
    """Zweite, rohe Verbindung (am ORM vorbei, keine Ereignisse)."""
    return SF.kw["bind"].raw_connection()


def _columns(raw, table: str) -> list[str]:
    return [row[1] for row in raw.execute(f"PRAGMA table_info({table})").fetchall()]


def _copy_row(raw, table: str, where: str, params: dict, overrides: dict) -> str:
    cols = _columns(raw, table)
    row = raw.execute(f"SELECT {', '.join(cols)} FROM {table} WHERE {where} LIMIT 1", params).fetchone()
    assert row is not None, (table, where)
    values = dict(zip(cols, row))
    values.update(overrides)
    raw.execute(f"INSERT INTO {table} ({', '.join(cols)}) VALUES ({', '.join('?' for _ in cols)})",
                [values[c] for c in cols])
    return values["id"]


def _add_own_funds_persona(SF, world: dict) -> None:
    """Zweite Persona: eigener Fonds (Hausprodukt) im Lauf mit NAV-Reihe, Kurse
    eines Drittfonds, FX-Kurse, zusaetzlicher Cashflow und ein Zufluss."""
    raw = _raw(SF)
    try:
        params = {"mid": world["mandate_id"], "cid": world["client_id"]}
        pos = raw.execute(
            "SELECT p.id, p.product_id FROM recommendation_positions p JOIN recommendation_runs r ON r.id = p.run_id "
            "WHERE r.mandate_id = :mid ORDER BY p.target_weight_bps DESC LIMIT 2", params).fetchall()
        own = _copy_row(raw, "products", "id = :pid", {"pid": pos[0][1]}, {
            "id": "prod-a1205b-own", "isin": "CH0000A1205B", "symbol": None, "tenant_id": FOUNDATION_TENANT,
            "product_name": "TESTWERT Eigenfonds Aktien Schweiz", "is_house_product": 1,
            "internal_product_id": "TESTWERT-OWN-1", "created_at": NOW, "updated_at": NOW,
        })
        raw.execute("UPDATE recommendation_positions SET product_id = ? WHERE id = ?", (own, pos[0][0]))
        for product_id, base, source in ((own, 10_125, "nav_import"), (pos[1][1], 8_450, "yfinance")):
            for offset, day in enumerate(("2026-12-29", "2026-12-30", "2026-12-31")):
                raw.execute(
                    "INSERT INTO price_history (id, product_id, price_date, price_rappen, currency, source, fetched_at) "
                    "VALUES (?, ?, ?, ?, 'CHF', ?, ?)",
                    (str(uuid.uuid4()), product_id, day, base + 7 * offset, source, f"{day}T18:00:00.000Z"))
        for currency, x10000, e10 in (("EUR", 9_412, 9_412_345_678), ("USD", 8_871, 8_870_654_321)):
            raw.execute(
                "INSERT INTO fx_rates (id, currency, rate_x10000, rate_e10, valid_from, valid_until, is_current, source, "
                "created_at, updated_at) VALUES (?, ?, ?, ?, '2026-12-31', NULL, 1, 'Manual', ?, ?)",
                (f"fx-a1205b-{currency}", currency, x10000, e10, NOW, NOW))
        _copy_row(raw, "cashflows", "client_id = :cid AND deleted_at IS NULL", params, {
            "id": "cf-a1205b-extra", "label": "TESTWERT Zusatzausgabe", "amount_rappen": 1_234_500,
            "created_at": NOW, "updated_at": NOW,
        })
        raw.execute(
            "INSERT INTO wealth_inflows (id, client_id, tenant_id, mandate_id, label, source_type, amount_rappen, "
            "expected_year, is_recurring, value_mode, certainty, currency, is_active, created_at, updated_at) "
            "VALUES ('wi-a1205b', :cid, :tenant, :mid, 'TESTWERT Erbschaft', 'Erbschaft', 25000000, 2031, 0, "
            "'nominal', 'unsicher', 'CHF', 1, :now, :now)",
            {**params, "tenant": FOUNDATION_TENANT, "now": NOW})
        raw.commit()
    finally:
        raw.close()


@pytest.fixture(params=["foundation", "own_funds"])
def world(request, prod_session_factory) -> dict:
    SF = prod_session_factory
    out = _seed_foundation(SF)
    if request.param == "own_funds":
        _add_own_funds_persona(SF, out)
    return {**out, "SF": SF, "persona": request.param}


@pytest.fixture()
def foundation(prod_session_factory) -> dict:
    SF = prod_session_factory
    return {**_seed_foundation(SF), "SF": SF, "persona": "foundation"}


def _prepare(world):
    s = world["SF"]()
    mandate = s.get(Mandate, world["mandate_id"])
    plan = engine.prepare_system_review_refresh(s, mandate, ADVISOR)
    s.commit()  # Lesetransaktion beenden wie im Endpunkt
    assert plan.engine_checked, "echte Rechenphase muss die Engine laufen lassen"
    return s, mandate, plan


def _apply(session, mandate, plan):
    try:
        out = engine.apply_system_review_refresh(session, mandate, plan)
        session.commit()
        return out
    except BaseException:
        session.rollback()
        raise


def _system_triggers(SF, mandate_id) -> list[tuple]:
    with SF() as s:
        return sorted((t.trigger_name, t.status, t.triggered_value, t.next_due_at, t.generation)
                      for t in s.query(ReviewTrigger).filter(ReviewTrigger.mandate_id == mandate_id,
                                                             ReviewTrigger.is_system == 1))


# ---------------------------------------------------------------------------
# B1 Waechter: gelesene Tabellen der echten Rechenphase
# ---------------------------------------------------------------------------

def _tables_read_by_calculation(world, monkeypatch) -> tuple[set[str], object]:
    """Alle FROM/JOIN-Tabellen der echten ``prepare_system_review_refresh``,
    ohne die Lesungen des Pruefwerts selbst."""
    bind = world["SF"].kw["bind"]
    reads: set[str] = set()
    state = {"in_capture": False}
    real_version = engine.system_review_input_version

    def version(db, mandate):
        state["in_capture"] = True
        try:
            return real_version(db, mandate)
        finally:
            state["in_capture"] = False

    def listen(conn, cursor, statement, params, context, executemany):
        if not state["in_capture"]:
            reads.update(name.lower() for name in _TABLES.findall(statement))

    monkeypatch.setattr(engine, "system_review_input_version", version)
    event.listen(bind, "before_cursor_execute", listen)
    try:
        s, _mandate, plan = _prepare(world)
        s.close()
    finally:
        event.remove(bind, "before_cursor_execute", listen)
    return reads, plan


def test_guard_every_table_read_by_the_real_calculation_is_in_the_input_version(world, monkeypatch):
    reads, plan = _tables_read_by_calculation(world, monkeypatch)
    # Die echte Rechnung lief: Planungsannahmen, Hausmeinung, Kurse und FX gelesen.
    assert {"planning_assumptions", "capital_market_assumptions", "optimizer_policies", "house_matrix",
            "price_history", "fx_rates", "wealth_inflows", "clients"} <= reads, sorted(reads)
    assert plan.price_quality is not None
    covered = set(sri.system_review_input_tables())
    missing = reads - covered - set(sri.SYSTEM_REVIEW_READ_EXEMPT)
    assert not missing, f"gelesen, aber nicht im Pruefwert und nicht begruendet: {sorted(missing)}"
    # Was als «nicht gelesen» gefuehrt ist, wird tatsaechlich nicht gelesen.
    assert not reads & set(sri.SYSTEM_REVIEW_UNREAD_DEPENDENCY_SOURCES)


def test_input_version_is_the_freshness_catalog_plus_reasoned_extras():
    """Eine Quelle der Wahrheit: jede Frische-Quelle ist im Pruefwert oder
    begruendet nicht gelesen; Zusatzquellen und Ausnahmen tragen einen Grund."""
    tables = sri.system_review_input_tables()
    for name in DEPENDENCY_SOURCES:
        assert name in tables or name in sri.SYSTEM_REVIEW_UNREAD_DEPENDENCY_SOURCES, name
    assert not set(sri.SYSTEM_REVIEW_EXTRA_SOURCES) & set(DEPENDENCY_SOURCES)
    for reason in [*(x.reason for x in sri.SYSTEM_REVIEW_EXTRA_SOURCES.values()),
                   *sri.SYSTEM_REVIEW_READ_EXEMPT.values(), *sri.SYSTEM_REVIEW_UNREAD_DEPENDENCY_SOURCES.values()]:
        assert len(reason) > 20, reason
    # #1197: die Gebuehrenvereinbarung ist vorverdrahtet (wirkt, sobald die Tabelle im Schema ist).
    assert "mandate_fee_agreements" in sri.SYSTEM_REVIEW_EXTRA_SOURCES


# ---------------------------------------------------------------------------
# B1 Pruefer-Probe: Inflation 150 -> 600 bps
# ---------------------------------------------------------------------------

def test_a1205b_probe_inflation_change_between_calculation_and_write_is_never_written(foundation):
    world = foundation
    SF = world["SF"]
    s, mandate, plan = _prepare(world)
    before = _system_triggers(SF, world["mandate_id"])
    raw = _raw(SF)
    try:
        assert raw.execute("SELECT inflation_assumption_bps FROM planning_assumptions WHERE mandate_id = ?",
                           (world["mandate_id"],)).fetchall() == [(150,)]
        raw.execute("UPDATE planning_assumptions SET inflation_assumption_bps = 600 WHERE mandate_id = ?",
                    (world["mandate_id"],))
        raw.commit()
    finally:
        raw.close()
    with pytest.raises(engine.SystemReviewInputsChanged):
        _apply(s, mandate, plan)
    s.close()
    assert _system_triggers(SF, world["mandate_id"]) == before  # nichts geschrieben, nichts aufgeloest
    # Materialitaet: die frische Pruefung bewertet anders als der verworfene Plan.
    s2, _m2, fresh = _prepare(world)
    s2.close()
    assert fresh.endangered_goals != plan.endangered_goals


# ---------------------------------------------------------------------------
# B1/B8: je gelesener Tabelle eine Aenderung -> Neuanforderung
# ---------------------------------------------------------------------------

_RUNS = "SELECT id FROM recommendation_runs WHERE mandate_id = :mid"
_PRODUCTS = f"SELECT product_id FROM recommendation_positions WHERE run_id IN ({_RUNS})"
_POLICIES = "SELECT id FROM optimizer_policies WHERE is_current = 1"
#: Tabelle -> (Spalte, Zeilenauswahl[, neuer Wert]). Nur Zeilen, die die Rechnung liest.
MUTATIONS: dict[str, tuple] = {
    "tenants": ("longevity_planning_quantile_bps", "id = :tenant", 9000),
    "mandates": ("retirement_year", "id = :mid"),
    "clients": ("canton", "id = :cid"),
    "goals": ("target_amount_rappen", "mandate_id = :mid AND deleted_at IS NULL AND target_amount_rappen IS NOT NULL"),
    "target_allocations": ("band_equities_max_bps", "mandate_id = :mid AND is_current = 1"),
    "risk_assessments": ("risk_capacity_total", "mandate_id = :mid AND is_current = 1"),
    "risk_assessment_answers": ("answer_points",
                                "assessment_id IN (SELECT id FROM risk_assessments WHERE mandate_id = :mid)"),
    "wealth_positions": ("current_value_rappen", "client_id = :cid AND deleted_at IS NULL"),
    "cashflows": ("amount_rappen", "client_id = :cid AND deleted_at IS NULL"),
    "wealth_inflows": ("amount_rappen", "client_id = :cid"),
    "planning_assumptions": ("inflation_assumption_bps", "mandate_id = :mid"),
    "recommendation_runs": ("objective_summary", "mandate_id = :mid"),
    "recommendation_positions": ("target_weight_bps", f"run_id IN ({_RUNS})"),
    "optimizer_runs": ("objective_value_milli", "mandate_id = :mid"),
    "capital_market_assumptions": ("equity_ch_return_bps", "is_current = 1"),
    "optimizer_policies": ("max_real_estate_bps", "is_current = 1"),
    "house_matrix": ("equity_max_bps", f"policy_id IN ({_POLICIES})"),
    "building_blocks": ("risky_fraction_bps", f"policy_id IN ({_POLICIES})"),
    "products": ("ter_bps", f"id IN ({_PRODUCTS})"),
    "price_history": ("price_rappen", f"product_id IN ({_PRODUCTS})"),
    "fx_rates": ("rate_e10", "is_current = 1"),
}


def _bump(raw, table: str, params: dict, column: str, where: str, value=None):
    row = raw.execute(f"SELECT rowid, {column} FROM {table} WHERE {where} ORDER BY rowid LIMIT 1", params).fetchone()
    if row is None:
        return None
    rowid, old = row
    new = value if value is not None else (
        old + 1 if isinstance(old, int) else (f"{old} TESTWERT" if isinstance(old, str) else 1))
    assert new != old
    raw.execute(f"UPDATE {table} SET {column} = ? WHERE rowid = ?", (new, rowid))
    raw.commit()
    return lambda: (raw.execute(f"UPDATE {table} SET {column} = ? WHERE rowid = ?", (old, rowid)), raw.commit())


def _anchor_insert(raw, params: dict):
    anchor_type = sorted(ANNUAL_REVIEW_ANCHOR_ENTRY_TYPES)[0]
    raw.execute(
        "INSERT INTO advisory_log (tenant_id, id, mandate_id, advisor_id, entry_type, title, entry_date, status, "
        "client_signed, cost_disclosure_given, version, created_at, updated_at) VALUES (:tenant, 'al-a1205b-anchor', "
        ":mid, :adv, :etype, 'TESTWERT Jahresreview', '2027-01-02', 'Empfohlen', 0, 0, 1, :now, :now)",
        {**params, "tenant": FOUNDATION_TENANT, "adv": ADVISOR, "etype": anchor_type, "now": NOW})
    raw.commit()
    return lambda: (raw.execute("DELETE FROM advisory_log WHERE id = 'al-a1205b-anchor'"), raw.commit())


def test_every_read_input_changed_between_calculation_and_write_forces_a_new_check(world, monkeypatch):
    """Je Tabelle, die die echte Rechnung liest, eine Zeilenaenderung zwischen
    Rechnen und Schreiben: immer ``SystemReviewInputsChanged``; nach dem
    Zuruecksetzen ist derselbe Plan wieder gueltig (Positivkontrolle)."""
    SF = world["SF"]
    reads, _plan = _tables_read_by_calculation(world, monkeypatch)
    monkeypatch.undo()
    fingerprinted = (reads & set(sri.system_review_input_tables())) | {"advisory_log"}
    untested = fingerprinted - set(MUTATIONS) - {"advisory_log", "goal_revision_decisions",
                                                 "recommendation_holdings", "investment_preference_decisions"}
    assert not untested, f"gelesen und im Pruefwert, aber ohne Aenderungsprobe: {sorted(untested)}"
    s, mandate, plan = _prepare(world)
    params = {"mid": world["mandate_id"], "cid": world["client_id"], "tenant": FOUNDATION_TENANT}
    survived, tried = [], []
    raw = _raw(SF)
    try:
        for table in sorted(fingerprinted):
            if table == "advisory_log":
                revert = _anchor_insert(raw, params)
            elif table in MUTATIONS:
                revert = _bump(raw, table, params, *MUTATIONS[table])
            else:
                continue  # Tabelle ohne Zeile in dieser Persona (append-only, leer)
            if revert is None:
                continue
            tried.append(table)
            try:
                engine.apply_system_review_refresh(s, mandate, plan)
                survived.append(table)
            except engine.SystemReviewInputsChanged:
                pass
            finally:
                s.rollback()
                revert()
    finally:
        raw.close()
    assert not survived, f"Aenderung nicht erkannt: {survived}"
    assert {"mandates", "wealth_positions", "recommendation_runs", "planning_assumptions", "clients",
            "capital_market_assumptions", "optimizer_policies", "advisory_log"} <= set(tried), tried
    if world["persona"] == "own_funds":
        assert {"price_history", "fx_rates", "wealth_inflows", "products"} <= set(tried), tried
    # Positivkontrolle: alles zurueckgesetzt -> derselbe Plan wird geschrieben.
    _apply(s, mandate, plan)
    s.close()
    assert any(name == engine.SYSTEM_TRIGGER_REVIEW for name, *_ in _system_triggers(SF, world["mandate_id"]))


# ---------------------------------------------------------------------------
# Querschnitt: irrelevante Aenderungen loesen keine Neuanforderung aus
# ---------------------------------------------------------------------------

def test_irrelevant_changes_keep_the_check_valid(foundation):
    from services.audit import log

    world = foundation
    SF = world["SF"]
    other = h._seed_mandate(SF, suffix="a1205b-other", tenant_id=FOUNDATION_TENANT)
    s, mandate, plan = _prepare(world)
    raw = _raw(SF)
    try:
        # anderes Mandat: Ziel und Cashflow des anderen Kunden
        raw.execute("UPDATE goals SET label = label || ' TESTWERT' WHERE mandate_id = ?", (other["mandate_id"],))
        # Benutzer, Positionsnotiz (kein Beratungsinhalt), Protokolleintrag ohne Review-Anker
        raw.execute("UPDATE users SET full_name = 'Berater TESTWERT neu' WHERE id = ?", (ADVISOR,))
        raw.execute("UPDATE wealth_positions SET notes = 'TESTWERT Notiz' WHERE client_id = ?", (world["client_id"],))
        raw.execute(
            "INSERT INTO advisory_log (tenant_id, id, mandate_id, advisor_id, entry_type, title, entry_date, status, "
            "client_signed, cost_disclosure_given, version, created_at, updated_at) VALUES (?, 'al-a1205b-note', ?, "
            "?, 'Sonstiges', 'TESTWERT Telefonnotiz', '2027-01-02', 'Empfohlen', 0, 0, 1, ?, ?)",
            (FOUNDATION_TENANT, world["mandate_id"], ADVISOR, NOW, NOW))
        raw.commit()
    finally:
        raw.close()
    with SF() as other_session:  # Audit-Eintrag zum Mandat
        log(other_session, user_id=ADVISOR, user_name="Berater TESTWERT", table_name="clients",
            record_id=world["client_id"], action="UPDATE", field_name="canton", old_value="ZH", new_value="ZH",
            mandate_id=world["mandate_id"], client_id=world["client_id"])
        other_session.commit()
    triggers = _apply(s, mandate, plan)
    s.close()
    assert any(t.trigger_name == engine.SYSTEM_TRIGGER_REVIEW for t in triggers)


def test_day_change_between_calculation_and_write_forces_a_new_check(foundation):
    """P3: der Stichtag wird in der Rechenphase gesetzt; nach Mitternacht ist
    die Pruefung veraltet (Faelligkeiten «heute»)."""
    import time_machine

    world = foundation
    SF = world["SF"]
    s, mandate, plan = _prepare(world)
    assert plan.today == "2027-01-02"
    before = _system_triggers(SF, world["mandate_id"])
    with time_machine.travel("2027-01-03 12:00:00+01:00", tick=False):  # Mittag: in jeder Zeitzone Folgetag
        with pytest.raises(engine.SystemReviewInputsChanged):
            _apply(s, mandate, plan)
    s.close()
    assert _system_triggers(SF, world["mandate_id"]) == before


# ---------------------------------------------------------------------------
# B2: «Intervall aendern» / «Erledigen» parallel -- kein verlorenes Update
# ---------------------------------------------------------------------------

def _review_trigger(SF, mandate_id):
    with SF() as s:
        return s.query(ReviewTrigger).filter(ReviewTrigger.mandate_id == mandate_id,
                                             ReviewTrigger.trigger_type == "Zeit",
                                             ReviewTrigger.is_system == 1).one()


def test_frequency_change_in_flight_during_the_write_phase_is_never_overwritten(prod_session_factory, monkeypatch):
    """Der Berater aendert das Intervall, waehrend die Schreibphase beginnt
    (noch nicht festgeschrieben). Die Schreibphase wartet und verwirft den
    veralteten Plan; Intervall und Faelligkeit bleiben beim Stand des Beraters."""
    SF = prod_session_factory
    m = h._seed_mandate(SF, suffix="a1205bfreq", tenant_id=TENANT)
    monkeypatch.setattr(engine, "build_target_payload_from_allocation", lambda **k: {"buckets": [], "goal_analysis": []})
    with SF() as s:
        mandate = s.get(Mandate, m["mandate_id"])
        _apply(s, mandate, engine.prepare_system_review_refresh(s, mandate, m["advisor_id"]))
    sa = SF()
    ma = sa.get(Mandate, m["mandate_id"])
    plan = engine.prepare_system_review_refresh(sa, ma, m["advisor_id"])
    sa.commit()
    writer = SF()
    trig = writer.get(ReviewTrigger, _review_trigger(SF, m["mandate_id"]).id)
    trig.frequency = "halbjährlich"
    trig.next_due_at = "2027-03-31"
    writer.flush()  # Schreibsperre gehalten, noch nicht festgeschrieben
    outcome: dict = {}

    def write_phase():
        try:
            _apply(sa, ma, plan)
            outcome["result"] = "written"
        except engine.SystemReviewInputsChanged:
            outcome["result"] = "stale"
        except Exception as exc:  # noqa: BLE001 - Beleg im Assert
            outcome["result"] = repr(exc)

    worker = threading.Thread(target=write_phase)
    worker.start()
    time.sleep(0.5)
    writer.commit()
    writer.close()
    worker.join(30)
    sa.close()
    assert outcome == {"result": "stale"}, outcome
    final = _review_trigger(SF, m["mandate_id"])
    assert (final.frequency, final.next_due_at) == ("halbjährlich", "2027-03-31")


def test_resolve_is_bound_to_the_generation_it_read(prod_session_factory, prod_client, monkeypatch):
    """«Erledigen»: schreibt zwischen Lesen und Compare-and-Set ein anderer
    Vorgang den Trigger (neue Generation), gilt der gepruefte Stand nicht mehr
    -> 409, nichts ueberschrieben."""
    import routers.review as review_router

    SF = prod_session_factory
    m = h._seed_mandate(SF, suffix="a1205bres", tenant_id=TENANT)
    _login_as(m["advisor_id"])
    with SF() as s:
        s.add(ReviewTrigger(id="trig-a1205b", mandate_id=m["mandate_id"], trigger_type="Ereignis",
                            trigger_name="TESTWERT Ereignis", status="Ausgelöst", calendar_exported=0, is_system=0,
                            tenant_id=TENANT, created_at=NOW, updated_at=NOW))
        s.commit()
    real = review_router._get_trigger_or_404

    def stale_read(mandate_id, trigger_id, db):
        trigger = real(mandate_id, trigger_id, db)
        with SF() as other:  # anderer Vorgang schreibt dazwischen (Generation + 1)
            row = other.get(ReviewTrigger, trigger_id)
            row.triggered_value = "TESTWERT neuer Alarm"
            other.commit()
        return trigger

    monkeypatch.setattr(review_router, "_get_trigger_or_404", stale_read)
    r = prod_client.put(f"/mandates/{m['mandate_id']}/triggers/trig-a1205b/resolve",
                        json={"decision": "Erledigt", "triggered_notes": "TESTWERT"})
    assert r.status_code == 409, r.text
    with SF() as s:
        row = s.get(ReviewTrigger, "trig-a1205b")
        assert (row.status, row.triggered_value) == ("Ausgelöst", "TESTWERT neuer Alarm")


# ---------------------------------------------------------------------------
# B6: typisierter 409 mit Aktion; auch der direkte Aufrufer
# ---------------------------------------------------------------------------

def test_inputs_changed_is_a_typed_409_with_the_retry_action():
    err = engine.SystemReviewInputsChanged("intern")
    assert err.status_code == 409
    assert err.as_detail() == {
        "reason_code": "SYSTEM_REVIEW_INPUTS_CHANGED",
        "message": SYSTEM_REVIEW_INPUTS_CHANGED_TEXT,
        "retry_action_label": SYSTEM_REVIEW_RETRY_ACTION_TEXT,
    }
    assert "intern" not in str(err.as_detail())


def test_direct_caller_gets_the_typed_409_not_a_500(prod_session_factory, monkeypatch):
    """Inline-Weg (Allokation, Empfehlungslauf): veraltet in jeder Runde ->
    ``SystemReviewInputsChanged`` (DomainError 409), keine ungefangene RuntimeError."""
    from core.reason_codes import DomainError

    SF = prod_session_factory
    m = h._seed_mandate(SF, suffix="a1205binline", tenant_id=TENANT)
    monkeypatch.setattr(engine, "build_target_payload_from_allocation", lambda **k: {"buckets": [], "goal_analysis": []})
    calls = {"n": 0}
    real_capture = engine.capture_system_review_inputs

    def drifting(db, mandate):
        calls["n"] += 1
        inputs = real_capture(db, mandate)
        return engine.SystemReviewInputVersion(f"{inputs.input_version}-{calls['n']}", inputs.trigger_generations,
                                               inputs.today)

    monkeypatch.setattr(engine, "capture_system_review_inputs", drifting)
    with SF() as s:
        mandate = s.get(Mandate, m["mandate_id"])
        with pytest.raises(DomainError) as info:
            engine.refresh_system_review_triggers(s, mandate, m["advisor_id"])
    assert isinstance(info.value, engine.SystemReviewInputsChanged)
    assert info.value.status_code == 409 and calls["n"] == 2 * engine.SYSTEM_REVIEW_REFRESH_ATTEMPTS


def test_frontend_shows_the_409_with_the_server_text_and_a_retry_button():
    """Review-Tab: der Fehler der Systempruefung wird sichtbar (Satz des Servers,
    Knopf nur mit ``retry_action_label``); kein stilles console.warn mehr."""
    front = REPO_ROOT / "ares-desktop" / "frontend"
    main12 = (front / "ares-main-12.js").read_text(encoding="utf-8")
    module = (front / "review-refresh-notice.js").read_text(encoding="utf-8")
    html = read_monolith_bundle()
    start = main12.index("async function refreshReviewUI(mid){")
    body = main12[start:main12.index("\nfunction buildTriggerPayload", start)]
    assert "AresReviewRefreshNotice.run(" in body and "AresReviewRefreshNotice.show(refreshNotice" in body
    # Ein aelterer, spaeter fertiger Aufruf (z. B. vom Kundenwechsel) darf den
    # Hinweis eines neueren nicht wieder loeschen: nur der letzte zeichnet.
    assert "var seq=refreshReviewUI.seq=(refreshReviewUI.seq||0)+1;" in body
    assert "if(seq!==refreshReviewUI.seq||String(mid)!==" in body
    assert ".catch(function(e){\n      console.warn('refreshSystemReviewTriggers:'" not in body
    assert "retry_action_label" in module and "addEventListener('click'" in module
    # Text nur vom Server, kein Inline-Handler; einzige Ausnahme ist der gepinnte
    # Netzfehler-Satz (A1205c N6, Gleichheitstest in test_r5_sqlock_a1205c_followup.py).
    pinned = [line.strip() for line in module.splitlines() if "Prüfung erneut" in line]
    assert len(pinned) == 2 and all(line.startswith(("var UNREACHABLE_TEXT = ", "var RETRY_ACTION_TEXT = "))
                                    for line in pinned), pinned
    assert "onclick" not in module
    assert html.count('<script src="./review-refresh-notice.js"></script>') == 1
    assert '"frontend/review-refresh-notice.js"' in (REPO_ROOT / "ares-desktop" / "package.json").read_text(
        encoding="utf-8")


# ---------------------------------------------------------------------------
# B3: Zaehlung nach dem tatsaechlichen RELEASE (pysqlite ohne BEGIN)
# ---------------------------------------------------------------------------

def _savepoint_app(SF):
    from core.middleware import RequestContextMiddleware, install_exception_handlers

    app = FastAPI()
    app.add_middleware(RequestContextMiddleware)
    install_exception_handlers(app)

    def db():
        with SF() as s:
            yield s

    @app.post("/savepoint-first/{client_id}")
    def savepoint_first(client_id: str, s: Session = Depends(db)):
        s.execute(text("SELECT 1")).all()
        with s.begin_nested():  # erster Schreibschritt: SAVEPOINT, RELEASE schreibt fest
            s.execute(text("UPDATE clients SET canton = 'TI' WHERE id = :id"), {"id": client_id})
        s.execute(text("UPDATE clients SET last_name = 'Sp' WHERE id = :id"), {"id": client_id})
        s.commit()
        return {"ok": True}

    return app


def test_savepoint_release_that_committed_is_never_reported_as_not_saved(prod_session_factory):
    """Pruefer-Probe B3: SELECT, SAVEPOINT mit UPDATE, RELEASE (dauerhaft,
    pysqlite setzt vor SAVEPOINT kein BEGIN ab), danach Sperre -> OUTCOME_OPEN."""
    SF = prod_session_factory
    m = h._seed_mandate(SF, suffix="a1205bsp", tenant_id=TENANT)
    bind = SF.kw["bind"]
    holder = {"conn": None}

    def before(conn, cursor, statement, params, context, executemany):
        if "last_name = 'Sp'" in statement and holder["conn"] is None:
            raw = bind.raw_connection()
            raw.execute("BEGIN IMMEDIATE")
            holder["conn"] = raw
            conn.connection.dbapi_connection.execute("PRAGMA busy_timeout = 200")

    event.listen(bind, "before_cursor_execute", before)
    try:
        with TestClient(_savepoint_app(SF), raise_server_exceptions=False) as c:
            r = c.post(f"/savepoint-first/{m['client_id']}")
    finally:
        event.remove(bind, "before_cursor_execute", before)
        if holder["conn"] is not None:
            holder["conn"].rollback()
            holder["conn"].close()
    assert holder["conn"] is not None
    assert r.status_code == 503, r.text
    detail = r.json()["detail"]
    assert detail["reason_code"] == "DB_LOCK_CONTENTION_OUTCOME_OPEN", detail
    assert detail["message"] == DB_LOCK_CONTENTION_OUTCOME_OPEN_TEXT and detail["retry_safe"] is False
    with SF() as s:  # der SAVEPOINT-Schritt ist tatsaechlich dauerhaft
        row = s.get(Client, m["client_id"])
        assert row.canton == "TI" and row.last_name != "Sp"


def test_release_savepoint_event_hook_is_gone():
    """Der tote Haken (``release_savepoint`` feuert vor dem RELEASE) ist entfernt."""
    source = (BACKEND_ROOT / "core" / "middleware.py").read_text(encoding="utf-8")
    assert '"release_savepoint"' not in source
