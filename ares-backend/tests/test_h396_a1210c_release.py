"""H-396 (Pruefer A1210c zu #1210): Auflagen nach der Nachpruefung.

Befund -> Fix (Kurzfassung; Einzelheiten im PR-Kommentar):

* A1210c-01 (P2) Widerruf per Roh-SQL mit dem frueheren Siegel rueckgaengig.
  Fix: Das Siegel bindet die Kennung des Audit-Eintrags, der den Stand
  protokolliert; beim Lesen holt DIESELBE Abfrage den juengsten
  Status-Eintrag. Gueltig nur mit Siegel UND Status = letzter Audit-Status.
  Das Siegel verlaesst das Register nicht mehr (API, gespeicherte Bindung).
* A1210c-02 (P2) Methodologie des Berichts gab gespeicherte Solver-Stresszeilen
  ungegated aus (Berater-API und Kundenportal). Fix: EINE Regel
  ``stored_solver_reasoning`` (Kundenfreigabe + Modell-Gate + Widerruf) fuer
  jede Ausgabe; im Kundenkanal entfaellt die Begruendung ganz.
* P3: A1210c-04 Quellenwaechter (tests/test_h306_bt_rest.py), -05 DSG-Vermerk,
  -06 Doppelsatz im Stresshinweis, -07 Kundenbegriff statt «nicht
  IC-freigegeben», -17 Administration zeigt Namen statt UUIDs.

Eigene SQLite-Datei je Test, echte Datensaetze, keine Pruefung gepatcht.
Datum eingefroren (2027-01-02).
"""
from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest
from sqlalchemy import text

from tests.stress_fx_helpers import (
    install_stress_model_release,
    install_validation_package,
    make_operator,
    record_stress_model_release,
    release_db,
    release_terms,
)

T = "stress_model_release_decisions"


@pytest.fixture(autouse=True)
def _frozen_date(time_machine):
    time_machine.move_to(datetime(2027, 1, 2, 9, 0, tzinfo=timezone.utc), tick=False)


@pytest.fixture
def db(tmp_path):
    engine, factory = release_db(tmp_path)
    session = factory()
    yield session
    session.close()
    engine.dispose()


@pytest.fixture
def model(monkeypatch, tmp_path):
    return install_validation_package(monkeypatch, tmp_path)


def _status(db):
    from services.stress_model_release import stress_model_release_status
    db.expire_all()
    return stress_model_release_status(db)


def _row(db, rid):
    return dict(db.execute(text(f"SELECT * FROM {T} WHERE id=:i"), {"i": rid}).mappings().one())


def _drop_update_trigger(db):
    db.execute(text(f"DROP TRIGGER IF EXISTS trg_{T}_update"))


def _propose(db, model, email="a@example.ch"):
    from services.stress_model_release import propose_stress_model_release
    row = propose_stress_model_release(
        db, make_operator(db, email), committee="Anlagekomitee (Test)", decided_on="2027-01-02",
        decision_reference="ic-protokoll:IC-2027-001", terms=release_terms(model))
    db.commit()
    return row


def _replay(db, rid, snapshot):
    """Roh-SQL: den frueheren Stand samt Siegel zurueckschreiben."""
    _drop_update_trigger(db)
    cols = ("status", "decided_by", "decided_by_role", "decided_at", "revoked_by", "revoked_at",
            "revocation_reason", "seal_key_id", "seal_sha256")
    db.execute(text(f"UPDATE {T} SET " + ", ".join(f"{c}=:{c}" for c in cols) + " WHERE id=:id"),
               {**{c: snapshot[c] for c in cols}, "id": rid})
    db.commit()


# ---------------------------------------------------------------------------
# A1210c-01: frueherer Stand samt Siegel ist kein gueltiger Stand
# ---------------------------------------------------------------------------

def test_replaying_the_released_state_with_its_seal_does_not_undo_a_revocation(db, model):
    """Probe p01 des Pruefers: Widerruf -> Roh-SQL auf den freigegebenen Stand
    mit DESSEN Siegel -> keine Freigabe (fail-closed)."""
    from models.users import User
    from services.stress_model_release import revoke_stress_model_release
    row, _a, approver = record_stress_model_release(db, model)
    released = _row(db, row.id)
    assert _status(db)["released"] is True
    revoke_stress_model_release(db, db.get(User, approver.id), row.id, reason="Fehler")
    db.commit()
    assert _status(db)["status"] == "revoked"
    _replay(db, row.id, released)
    assert _row(db, row.id)["seal_sha256"] == released["seal_sha256"]
    got = _status(db)
    assert got["released"] is False and got["status"] == "ledger_invalid"
    assert "Siegel" in got["reason"]


def test_a_forged_audit_entry_does_not_make_the_replayed_state_valid(db, model):
    """Audit nachziehen (ein kettenkonformer Eintrag «released») hilft nicht:
    dessen Kennung bindet kein Siegel."""
    from models.users import User
    from services.audit import log as audit_log
    from services.stress_model_release import revoke_stress_model_release
    row, _a, approver = record_stress_model_release(db, model)
    released = _row(db, row.id)
    revoke_stress_model_release(db, db.get(User, approver.id), row.id, reason="Fehler")
    db.commit()
    _replay(db, row.id, released)
    audit_log(db, user_id=approver.id, user_name="x", table_name=T, record_id=row.id, action="UPDATE",
              field_name="status", old_value="revoked", new_value="released")
    db.commit()
    got = _status(db)
    assert got["released"] is False and got["status"] == "ledger_invalid"


def test_replaying_a_rejected_proposal_back_to_pending_is_invalid(db, model):
    """Dasselbe fuer abgelehnt -> Antrag (das Antragssiegel stand im Admin-JSON)."""
    from services.stress_model_release import decide_stress_model_release
    row = _propose(db, model)
    pending = _row(db, row.id)
    decide_stress_model_release(db, make_operator(db, "b@example.ch"), row.id, approve=False)
    db.commit()
    _replay(db, row.id, pending)
    got = _status(db)
    assert got["status"] == "ledger_invalid"


def test_the_state_must_equal_the_latest_audit_status(db, model):
    """Zweite Bedingung unabhaengig vom Siegel: Siegel gueltig, aber der
    juengste Audit-Eintrag nennt einen anderen Status -> fail-closed."""
    row, _a, _b = record_stress_model_release(db, model)
    db.execute(text("DROP TRIGGER IF EXISTS trg_audit_log_no_update"))
    db.execute(text("UPDATE audit_log SET new_value='revoked' WHERE table_name=:t AND record_id=:r "
                    "AND new_value='released'"), {"t": T, "r": row.id})
    db.commit()
    got = _status(db)
    assert got["released"] is False and got["status"] == "ledger_invalid"
    assert "Audit" in got["reason"]


def test_a_release_without_its_audit_entry_is_invalid(db, model):
    """Fehlt der Audit-Eintrag des Stands, gilt der Stand nicht (fail-closed)."""
    row, _a, _b = record_stress_model_release(db, model)
    db.execute(text("DROP TRIGGER IF EXISTS trg_audit_log_no_delete"))
    db.execute(text("DELETE FROM audit_log WHERE table_name=:t AND record_id=:r"), {"t": T, "r": row.id})
    db.commit()
    assert _status(db)["status"] == "ledger_invalid"


def test_a_valid_release_survives_other_audit_entries(db, model):
    """Fremde Audit-Eintraege (andere Tabelle, anderer Datensatz) aendern nichts."""
    from services.audit import log as audit_log
    row, author, _b = record_stress_model_release(db, model)
    audit_log(db, user_id=author.id, user_name="x", table_name="mandates", record_id=row.id, action="UPDATE",
              field_name="status", old_value="a", new_value="b")
    audit_log(db, user_id=author.id, user_name="x", table_name=T, record_id="andere-id", action="UPDATE",
              field_name="status", old_value="released", new_value="revoked")
    db.commit()
    assert _status(db)["released"] is True


def test_the_seal_leaves_the_register_neither_by_api_nor_by_binding(db, model):
    """Das Siegel steht weder im Freigabestand (API/Administration) noch in
    der gespeicherten Bindung eines Modellwerts."""
    from services.backtest_stress import _model_binding
    from services.stress_model_release import stress_model_admin_view, stress_model_release_status
    row = _propose(db, model)
    pending_seal = _row(db, row.id)["seal_sha256"]
    assert pending_seal not in repr(stress_model_admin_view(db))
    from services.stress_model_release import decide_stress_model_release
    decide_stress_model_release(db, make_operator(db, "b@example.ch"), row.id, approve=True)
    db.commit()
    seal = _row(db, row.id)["seal_sha256"]
    status = stress_model_release_status(db, customer=True)
    assert status["released"] is True
    for out in (status, stress_model_admin_view(db), _model_binding(status)):
        assert seal not in repr(out)
    assert set(_model_binding(status)) == {"model_version", "model_sha256", "release_id"}


def test_the_audit_check_costs_no_extra_query(db, model):
    """Register, Konten und Audit-Stand in EINER Abfrage (Budget 50 ohne Reserve)."""
    from sqlalchemy import event
    from services.stress_model_release import stress_model_release_status
    record_stress_model_release(db, model)
    db.commit()
    statements = []

    def _count(_conn, _cursor, statement, *_a):
        statements.append(statement)

    engine = db.get_bind()
    event.listen(engine, "after_cursor_execute", _count)
    try:
        db.expire_all()
        assert stress_model_release_status(db)["released"] is True
    finally:
        event.remove(engine, "after_cursor_execute", _count)
    assert len(statements) == 1 and "audit_log" in statements[0]


def test_install_stress_model_release_helper_still_releases(monkeypatch, tmp_path):
    rel = install_stress_model_release(monkeypatch, tmp_path)
    assert rel["status"]["released"] is True


# ---------------------------------------------------------------------------
# A1210c-02: Methodologie des Berichts ueber dasselbe Gate
# ---------------------------------------------------------------------------
_LINE = ("Stress 'covid_2020': Portfolio kumuliert -20.7%, Max. Drawdown (Portfolio) 22.5%, "
         "Krisen-Effekt auf End-Vermoegen -300'000 CHF (vs. gleicher Verlauf ohne Krise).")
_OTHER = "Solver konvergiert nach 3 Starts"


def _report_reasoning(s, mandate, advisor):
    from services.advisory_report import compute_advisory_report
    out = {}
    for cf in (False, True):
        s.commit()  # neue Transaktion: Freigabestand neu gelesen
        rep = (compute_advisory_report(s, mandate, client_facing=True) if cf
               else compute_advisory_report(s, mandate, advisor=advisor))
        lr = (rep.get("recommendation_methodology") or {}).get("latest_run") or {}
        out[cf] = list(lr.get("reasoning") or [])
    return out


@pytest.fixture
def report_db(db, model, monkeypatch):
    """Mandat mit gespeichertem Optimiererlauf; Modellwert an die heute
    gueltige Freigabe gebunden (echte Datensaetze, dieselbe DB)."""
    import uuid
    from models.allocation import OptimizerRun
    from services.backtest_stress import _model_binding
    from services.stress_model_release import stress_model_release_status
    from tests import test_aggregator_n1_baseline as agg
    mandate, _client, advisor = agg._seed_realistic_mandate(db)
    db.commit()
    row, _a, approver = record_stress_model_release(db, model)
    tag = _model_binding(stress_model_release_status(db, customer=True))
    stored = {"covid_2020": {"available": True, "cumulative_return_bps": -2070, "stress_model": tag}}
    db.add(OptimizerRun(
        id=str(uuid.uuid4()), mandate_id=mandate.id, run_at="2027-01-02T08:00:00Z", optimizer_mode="stochastic",
        role="active", method="stochastic", status="converged", created_at="2027-01-02T08:00:00Z", seed=1,
        n_paths=10, n_iterations=1, n_starts_attempted=1, weights_bps_json="{}",
        reasoning_json=json.dumps([_LINE, _OTHER]), stress_evaluations_json=json.dumps(stored)))
    db.commit()
    return {"mandate": mandate, "advisor": advisor, "row": row, "approver": approver}


def test_methodology_reasoning_without_customer_release_has_no_stress_lines(db, report_db, monkeypatch):
    import config
    monkeypatch.setattr(config.settings, "backtest_customer_release", False, raising=False)
    out = _report_reasoning(db, report_db["mandate"], report_db["advisor"])
    assert out[False] == [_OTHER]
    assert out[True] == []


def test_methodology_reasoning_follows_the_model_release_and_its_revocation(db, report_db, monkeypatch):
    """Probe p12 des Pruefers: gueltige Freigabe -> Beraterkanal mit Zeile;
    Widerruf -> ohne; Kundenkanal nie eine Solver-Begruendung."""
    import config
    from models.users import User
    from services.stress_model_release import revoke_stress_model_release
    monkeypatch.setattr(config.settings, "backtest_customer_release", True, raising=False)
    out = _report_reasoning(db, report_db["mandate"], report_db["advisor"])
    assert out[False] == [_LINE, _OTHER] and out[True] == []
    revoke_stress_model_release(db, db.get(User, report_db["approver"].id), report_db["row"].id, reason="Fehler")
    db.commit()
    out = _report_reasoning(db, report_db["mandate"], report_db["advisor"])
    assert out[False] == [_OTHER] and out[True] == []


def test_every_reader_of_stored_solver_json_goes_through_the_gate():
    """Waechter (AST): Attribute ``reasoning_json``/``optimizer_reasoning_json``/
    ``stress_evaluations_json`` werden ausserhalb der freigegebenen Leser nicht
    gelesen. Neue Leser muessen ueber ``stored_solver_reasoning`` bzw.
    ``gate_stored_solver_stress*`` gehen und hier begruendet stehen."""
    import ast
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    fields = {"reasoning_json", "optimizer_reasoning_json", "stress_evaluations_json"}
    allowed = {
        # Gate selbst und die eine Regel
        "services/stress_model_release.py",
        # Schreiber (Persistenz), keine Ausgabe
        "services/portfolio_engine.py", "services/portfolio_engine_optimizer_integration.py",
        "services/manual_target_allocation.py",
        # Router: _gate_solver_stress_model / _withhold_solver_stress (Gate)
        "routers/allocation.py",
        # Methodologie: stored_solver_reasoning
        "services/recommendation_audit.py",
        # nur abgeleitete Angaben (Zielfunktions-Rueckfall, IS-Status), keine Zeile
        "services/advisory_report.py",
        # nur «messages» mit severity=conflict, keine Stresszeile
        "routers/pdf_reports.py",
    }
    found = {}
    for path in list(root.glob("services/**/*.py")) + list(root.glob("routers/**/*.py")) + list(root.glob("core/**/*.py")):
        rel = path.relative_to(root).as_posix()
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            name = None
            if isinstance(node, ast.Attribute) and node.attr in fields and isinstance(node.ctx, ast.Load):
                name = node.attr
            elif (isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "getattr"
                  and len(node.args) >= 2 and isinstance(node.args[1], ast.Constant) and node.args[1].value in fields):
                name = node.args[1].value
            if name:
                found.setdefault(rel, set()).add(name)
    assert set(found) <= allowed, sorted(set(found) - allowed)


# ---------------------------------------------------------------------------
# P3
# ---------------------------------------------------------------------------

def test_a_shared_scenario_note_appears_once_with_all_its_scenarios():
    """A1210c-06: der Modellsatz Obligationen stand je Szenario einmal."""
    from core.customer_terms import STRESS_BOND_MODEL_NOTE, STRESS_BOND_MODEL_REST_NOTE, stress_note

    def _sc(label, notes):
        return {"label": label, "annual_returns_bps": [
            {"year": 2000 + i, "sources": {"bonds": {"note": n}}} for i, n in enumerate(notes)]}
    catalog = [_sc("Globale Finanzkrise 2008", [STRESS_BOND_MODEL_NOTE, STRESS_BOND_MODEL_REST_NOTE]),
               _sc("Covid-Crash 2020", [STRESS_BOND_MODEL_NOTE])]
    text = stress_note("CHF", {}, catalog, {})
    assert text.count(STRESS_BOND_MODEL_NOTE) == 1
    assert "• Globale Finanzkrise 2008 und Covid-Crash 2020: " + STRESS_BOND_MODEL_NOTE in text
    assert "• Globale Finanzkrise 2008: " + STRESS_BOND_MODEL_REST_NOTE in text
    # ohne gemeinsamen Hinweis unveraendert ein Punkt je Szenario
    solo = stress_note("CHF", {}, [_sc("A", ["n1", "n2"]), _sc("B", ["n3"])], {})
    assert "• A: n1; n2." in solo and "• B: n3." in solo


def test_the_parameter_release_note_is_a_customer_term():
    """A1210c-07: kein interner Governance-Begriff im Kunden-PDF; eine Quelle."""
    from core.customer_terms import HYPO_RELEASE_TEXT, IC_UNRELEASED_FOOTER
    from core.risk_parameter_set import IC_UNRELEASED_LABEL
    assert IC_UNRELEASED_FOOTER == IC_UNRELEASED_LABEL == "Vorlagewerte – noch nicht freigegeben"
    assert "IC" not in HYPO_RELEASE_TEXT.format(fusstext=IC_UNRELEASED_FOOTER)


def test_the_dsg_note_says_nothing_is_withheld_from_the_disclosure():
    """A1210c-05: die Auskunft haelt nichts zurueck; kein Spaltenname."""
    from core.customer_terms import DSG_STRESS_MODEL_WITHHELD_TEXT as t
    assert "zurückgehalten" not in t and "_json" not in t
    assert t.startswith("In Beratungsunterlagen nicht gezeigt") and "vollständig enthalten" in t


def test_the_admin_view_names_both_accounts_from_the_ledger_join(db, model):
    """A1210c-17: Anzeigename und E-Mail aus demselben JOIN, kein UUID allein."""
    from services.stress_model_release import ACCOUNT_UNREADABLE, _account_label, stress_model_admin_view
    row, author, approver = record_stress_model_release(db, model)
    view = stress_model_admin_view(db)
    assert view["release"]["created_by_label"] == f"{author.full_name} ({author.email})"
    assert view["release"]["decided_by_label"] == f"{approver.full_name} ({approver.email})"
    assert _account_label(None, "x", "y") == ACCOUNT_UNREADABLE
    from tests.test_h389_a1210b_release import _render_panel
    lines = _render_panel({**view, "windows": [], "calibration": None})
    release_line = next(x for x in lines if x.startswith("Gremium "))
    assert author.email in release_line and approver.email in release_line
    assert author.id not in release_line and approver.id not in release_line
