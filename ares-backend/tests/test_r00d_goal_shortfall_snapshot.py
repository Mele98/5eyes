"""R-00d (H-307 Q4/Q16): Fehlbetrag je Ziel aus EINEM persistierten Snapshot.

Befund: Die App zeigte je Ziel den Fehlbetrag im unguenstigen Szenario (P25)
aus der Simulation des Lesezeitpunkts; Beratungs- und Anlagestrategie-PDF
hatten keine Quelle dafuer (routers/pdf_reports.py GOAL-ANALYSIS-PDF-DEAD-
SOURCE-001), die Zielkennzahlen waren je Kanal verschieden etikettiert.

Vertrag:
* Generate friert je Ziel ``shortfall_p25_rappen``, Waehrung, Stand,
  Bezugsgroesse, ``evaluation_status``, Etikett und Kostenbasis ein
  (``target_allocations.goal_shortfall_snapshot_json``), gebunden ueber eine
  Hash-Referenz in ``effective_constraints`` (Context-Hash).
* App, Reporting-App, Beratungsbericht-PDF und Anlagestrategie-PDF lesen
  denselben Snapshot -- gleicher Wert (+-1 CHF), gleiches Etikett; keine
  Neuberechnung im Lesekanal.
* Nicht bewertet -> "nicht bewertet", kein Snapshot -> "nicht verfügbar";
  nie 0 als Ersatz.
* «Warum dieses Ziel knapp ist» im Beratungsbericht nur fuer knappe bzw.
  nicht erreichbare Ziele und nur aus vorhandenen Angaben.

Gegenproben (Mutation, im Bericht der PR): Persistenz entfernt -> die
Paritaetstests sind rot; PDF rechnet aus der Simulation statt zu lesen ->
``test_channels_read_the_snapshot_not_a_recomputation`` ist rot.
"""
from __future__ import annotations

import io
import json
import re
import shutil
import subprocess

import pytest

from core.goal_metric_contract import (
    GOAL_METRIC_LABELS,
    GOAL_SHORTFALL_LABEL,
    GOAL_SHORTFALL_SNAPSHOT_VERSION,
    build_goal_shortfall_snapshot,
    goal_shortfall_cell_text,
    goal_shortfall_entries,
    goal_shortfall_note,
)
from tests.test_ccx_p1_snapshot_hash import session_factory  # noqa: F401
from tests.test_ccx_p4_allocation_publish import _mandate, _published
from tests.test_ccx_p5_channel_envelope import _anlagestrategie
from tests.test_h12_ccx_hygiene import _user
from tests.test_h301_goal_due_after_path_end import _FRONTEND, _function_source

# Kundentexte als Literal (nicht aus dem Modul), damit der Test an der Aussage rot wird.
LABEL = "Fehlbetrag im ungünstigen Szenario (P25)"
TIGHT_TITLE = "Warum dieses Ziel knapp ist"

PENSION_SHORTFALL = 12_345_67   # CHF 12'345.67 -> Anzeige CHF 12'346
READ_TIME_SENTINEL = 777_777_00  # Simulation zur Lesezeit (darf nie erscheinen)


def _fmt(rappen: int, currency: str = "CHF") -> str:
    return f"{currency} {rappen}"


# ── Vertrag (Blatt) ─────────────────────────────────────────────────────────


def _row(**over):
    row = {"goal_id": "g1", "label": "Haus", "rank": 1, "value_mode": "real",
           "evaluation_status": "evaluated", "pessimistic_shortfall_rappen": 5_000_00}
    row.update(over)
    return row


def test_snapshot_freezes_value_currency_as_of_basis_status_and_label():
    snap = build_goal_shortfall_snapshot(
        [_row()], currency="chf", as_of="2026-12-23",
        model_basis={"basis_id": "implementation_projection_v2", "return_measure": "gross_twr_pre_rebalancing_cost",
                     "transaction_cost_bps": 15, "cost_basis_id": "net-fees/1", "other": "x"},
        simulations=2500, seed=7)
    assert snap["version"] == GOAL_SHORTFALL_SNAPSHOT_VERSION
    assert (snap["currency"], snap["as_of"], snap["value_basis"], snap["metric_label"]) == (
        "CHF", "2026-12-23", "nominal_at_due", LABEL)
    assert snap["cost_basis"] == {"cost_basis_id": "net-fees/1", "return_measure": "gross_twr_pre_rebalancing_cost",
                                  "transaction_cost_bps": 15}
    assert snap["goals"] == [{"goal_id": "g1", "label": "Haus", "rank": 1, "target_value_mode": "real",
                              "evaluation_status": "evaluated", "not_evaluated_reason": None,
                              "shortfall_p25_rappen": 5_000_00}]


def test_snapshot_carries_the_simulation_cost_basis_identifier():
    from services.goal_analysis_snapshot import goal_shortfall_snapshot_json

    mc = {"model_basis": {"return_measure": "x"}, "simulations": 10, "seed": 1,
          "cost_basis": {"version": "mandate_cost_basis_v1", "status": "net", "fee_agreement_sha256": "ab" * 32,
                         "label": "nach Mandatsgebühren 1.00 % p.a."}}
    snap = json.loads(goal_shortfall_snapshot_json([_row()], mc, currency="CHF", as_of="2026-12-23"))
    assert snap["cost_basis"] == {"cost_basis_id": "mandate_cost_basis_v1", "cost_basis": "net",
                                  "fee_basis": "ab" * 32, "return_measure": "x"}
    note = goal_shortfall_note(goal_shortfall_entries(json.dumps(snap)).values())
    assert "Kostenbasis: mandate_cost_basis_v1" in note


@pytest.mark.parametrize("over,reason", [
    ({"evaluation_status": "not_evaluated", "pessimistic_shortfall_rappen": None,
      "not_evaluated_reason": "due_after_path_end"}, "due_after_path_end"),
    ({"evaluation_status": None, "pessimistic_shortfall_rappen": None}, "no_simulation_value"),  # ohne MC-Zeile
    ({"pessimistic_shortfall_rappen": None}, "no_simulation_value"),
    ({"pessimistic_shortfall_rappen": -1}, "no_simulation_value"),
    ({"pessimistic_shortfall_rappen": True}, "no_simulation_value"),
    ({"pessimistic_shortfall_rappen": 12.5}, "no_simulation_value"),
])
def test_unevaluated_goal_is_never_stored_as_zero(over, reason):
    goal = build_goal_shortfall_snapshot([_row(**over)], currency="CHF", as_of="2026-12-23")["goals"][0]
    assert goal["evaluation_status"] == "not_evaluated"
    assert goal["shortfall_p25_rappen"] is None and goal["not_evaluated_reason"] == reason
    entry = goal_shortfall_entries(json.dumps({**build_goal_shortfall_snapshot(
        [_row(**over)], currency="CHF", as_of="2026-12-23")}))["g1"]
    assert goal_shortfall_cell_text(entry, _fmt) == "nicht bewertet"


def test_evaluated_zero_is_a_value_and_missing_snapshot_is_unavailable():
    raw = json.dumps(build_goal_shortfall_snapshot([_row(pessimistic_shortfall_rappen=0)],
                                                   currency="CHF", as_of="2026-12-23"))
    assert goal_shortfall_cell_text(goal_shortfall_entries(raw)["g1"], _fmt) == "CHF 0"
    assert goal_shortfall_cell_text(None, _fmt) == "nicht verfügbar"
    assert build_goal_shortfall_snapshot([], currency="CHF", as_of="2026-12-23") is None


@pytest.mark.parametrize("raw", [None, "", "{", json.dumps({"version": "ares-goal-shortfall/0", "goals": []}),
                                 json.dumps([1, 2])])
def test_unreadable_or_foreign_snapshot_yields_no_entries(raw):
    assert goal_shortfall_entries(raw) == {}


def test_inconsistent_entry_reads_as_not_evaluated():
    snap = build_goal_shortfall_snapshot([_row()], currency="CHF", as_of="2026-12-23")
    snap["goals"][0]["shortfall_p25_rappen"] = -5
    assert goal_shortfall_entries(json.dumps(snap))["g1"]["evaluation_status"] == "not_evaluated"
    snap["goals"][0].update(shortfall_p25_rappen=10, evaluation_status="not_evaluated")
    assert goal_shortfall_entries(json.dumps(snap))["g1"]["shortfall_p25_rappen"] is None


def test_each_goal_metric_has_its_own_label_and_note_names_basis():
    assert len(set(GOAL_METRIC_LABELS.values())) == len(GOAL_METRIC_LABELS) == 3
    assert GOAL_SHORTFALL_LABEL == LABEL
    raw = json.dumps(build_goal_shortfall_snapshot([_row()], currency="EUR", as_of="2026-12-23",
                                                   model_basis={"cost_basis_id": "net-fees/1"}))
    note = goal_shortfall_note(goal_shortfall_entries(raw).values())
    for part in (LABEL, "75 %", "Währung EUR", "Stand 23.12.2026", "nominal, zum Zeitpunkt der Fälligkeit",
                 "Kostenbasis: net-fees/1", "«nicht bewertet»"):
        assert part in note, part
    assert goal_shortfall_note([None]) is None


def test_pdf_explanations_do_not_call_the_nominal_shortfall_a_present_value():
    """Die Erlaeuterungen nennen den gespeicherten Wert richtig: nominal zur
    Faelligkeit, nicht «aus heutiger Perspektive benötigt» (abgezinst)."""
    from pathlib import Path

    backend = Path(__file__).resolve().parents[1]
    for rel in ("services/pdf/components/static_texts.py", "services/pdf/documents/anlagestrategie.py"):
        src = (backend / rel).read_text(encoding="utf-8")
        assert "zusätzliches Kapital aus" not in src, rel
        assert "Fehlbetrag ungünstig (P25)" not in src, rel
        assert "nominaler Betrag zum Zeitpunkt der Fälligkeit" in src, rel


def test_channel_labels_equal_the_contract_label():
    """App (Spaltenkopf) und Reporting-App nennen dieselbe Groesse gleich."""
    js = (_FRONTEND / "goal-analysis-integrity.js").read_text(encoding="utf-8")
    assert "Fehlbetrag im ung\\u00fcnstigen Szenario (P25)" in js
    goals_page = (_FRONTEND / "reporting" / "src" / "pages" / "Goals.tsx").read_text(encoding="utf-8")
    assert f"const SHORTFALL_LABEL = '{LABEL}';" in goals_page


# ── Kanalparitaet (Generate -> App, Reporting, Beratungsbericht-PDF, Anlagestrategie-PDF) ──


def _inject_generate_values(monkeypatch, values: dict[str, int | None]):
    """Setzt den SOLL-Fehlbetrag der Simulation je Ziel-Label (None = nicht bewertet)."""
    import services.portfolio_engine as engine

    original = engine._merge_goal_analysis_with_monte_carlo

    def merged(goal_analysis, monte_carlo, **kw):
        rows = original(goal_analysis, monte_carlo, **kw)
        if kw.get("summaries_key", "goal_summaries") != "goal_summaries":
            return rows
        out = []
        for row in rows:
            label = str(row.get("label") or "")
            if label in values:
                value = values[label]
                row = {**row, "pessimistic_shortfall_rappen": value,
                       "evaluation_status": "evaluated" if value is not None else "not_evaluated",
                       "not_evaluated_reason": None if value is not None else "due_after_path_end"}
            out.append(row)
        return out

    monkeypatch.setattr(engine, "_merge_goal_analysis_with_monte_carlo", merged)


def _pdf_text(response) -> str:
    pypdf = pytest.importorskip("pypdf")
    body = response if isinstance(response, (bytes, bytearray)) else (getattr(response, "body", None) or b"")
    return "\n".join((page.extract_text() or "") for page in pypdf.PdfReader(io.BytesIO(body)).pages)


_AMOUNT = re.compile(r"CHF\s?(\d{1,3}(?:['’]\d{3})*)")


def _amounts_in(text: str) -> set[int]:
    return {int(m.replace("'", "").replace("’", "")) for m in _AMOUNT.findall(text)}


def _node_app_cells(rows: list[dict]) -> list[str]:
    """Classic-App: echte renderGoalAchievementSollIst-Quelle mit dem App-Payload."""
    integrity = (_FRONTEND / "goal-analysis-integrity.js").read_text(encoding="utf-8")
    stubs = ("var escapeHtml=function(s){return String(s==null?'':s);};"
             "var formatRappen=function(r,c){return c+' '+Math.round(Number(r||0)/100);};"
             "var fmtProbPct=function(v){return Math.round(Number(v))+' %';};"
             "var GOAL_SUCCESS_PROBABILITY_TOOLTIP='t';var goalStatusView=function(){return {tone:'x'};};"
             "var goalAmpelLegendHtml=function(){return '';};var renderForecastFeeScopeNotes=function(){};"
             "var FORECAST_FEE_SCOPE_NOTE='';")
    script = (stubs + _function_source(integrity, "renderGoalAchievementSollIst") + ";"
              + "var el={style:{}};var document={getElementById:function(){return el;}};"
              + f"renderGoalAchievementSollIst({{goal_analysis:{json.dumps(rows)},current_goal_analysis:{json.dumps(rows)}}});"
              + "console.log(el.innerHTML);")
    proc = subprocess.run(["node", "-e", script], capture_output=True, text=True, encoding="utf-8")
    assert proc.returncode == 0, proc.stderr[-2000:]
    cells = re.findall(r'title="Fehlbetrag im ungünstigen Szenario \(P25\), SOLL / IST">([^<]*) / ', proc.stdout)
    assert len(cells) == len(rows), proc.stdout[-2000:]
    return cells


def _channels(session_factory, mid, advisor_id):
    from models.allocation import TargetAllocation
    from routers.allocation import get_current_allocation_payload
    from routers.pdf_reports import _build_anlagestrategie_data
    from services.advisory_report import _build_goal_based_investing
    from services.pdf.documents.advisory_report import render_advisory_report_pdf

    with session_factory() as db:
        mandate = _mandate(db, mid)
        user = _user(db, advisor_id)
        ta = db.query(TargetAllocation).filter(TargetAllocation.mandate_id == mid,
                                               TargetAllocation.is_current == 1).one()
        stored = json.loads(ta.goal_shortfall_snapshot_json) if ta.goal_shortfall_snapshot_json else None
        app = get_current_allocation_payload(mandate_id=mid, db=db, current_user=user)
        app = app if isinstance(app, dict) else app.model_dump()
        report = _build_goal_based_investing(db, mandate)
        strategy_data = _build_anlagestrategie_data(mandate, db)
        strategy_pdf = _pdf_text(_anlagestrategie(db, mid, user))
        advisory_pdf = _pdf_text(render_advisory_report_pdf(db, mandate, user))
    return {"stored": stored, "app": app, "report": report, "strategy_data": strategy_data,
            "strategy_pdf": strategy_pdf, "advisory_pdf": advisory_pdf}


def _row_text(text: str, label: str, labels) -> str:
    """Zielzeile der Fehlbetrags-Tabelle im PDF-Text: ab dem Tabellenkopf
    (endet auf «Szenario (P25)» bzw. die Spalte danach) das
    Ziel-Label bis vor das naechste Ziel. Liest pypdf 6 (eine Zeile je Zelle)
    und pypdf >= 7.2 (eine Zeile je Tabellenzeile) gleich."""
    flat = " ".join(text.split())
    starts = [m.end() for m in re.finditer(
        r"Szenario \(P25\) (?:Erfolgs-Wkt\. \(nach Priorität\) )?(?=RANG |"
        + "|".join(map(re.escape, labels)) + ")", flat)]
    assert starts, flat[:3000]
    body = flat[starts[0]:]
    at = body.index(label)
    rest = body[at + len(label):]
    stops = [rest.find(other) for other in labels if other != label and rest.find(other) >= 0]
    stops += [rest.find(stop) for stop in (" RANG ", " Erfolgswahrscheinlichkeit", " Fehlbetrag im") if rest.find(stop) >= 0]
    return label + rest[:min(stops) if stops else 300]


def _assert_parity(ch: dict, expected: dict[str, int | None]):
    stored = ch["stored"]
    assert stored and stored["version"] == GOAL_SHORTFALL_SNAPSHOT_VERSION, "Persistenz fehlt"
    stored_by_label = {g["label"]: g for g in stored["goals"]}
    assert {k: v["shortfall_p25_rappen"] for k, v in stored_by_label.items()} == expected
    app_rows = {g["label"]: g for g in ch["app"]["goal_analysis"]}
    report_rows = {g["label"]: g for g in ch["report"]["goals"]}
    strategy_rows = {g["label"]: g for g in ch["strategy_data"].goal_shortfall}
    app_cells = dict(zip(app_rows, _node_app_cells(list(app_rows.values())))) if shutil.which("node") else {}
    for label, value in expected.items():
        for channel, rows in (("app", app_rows), ("reporting", report_rows), ("anlagestrategie", strategy_rows)):
            entry = rows[label]["goal_shortfall"]
            assert entry and entry["shortfall_p25_rappen"] == value, (channel, label, entry)
            assert entry["metric_label"] == LABEL and entry["currency"] == "CHF", (channel, entry)
            assert entry["as_of"] == stored["as_of"] and entry["value_basis"] == "nominal_at_due", (channel, entry)
            assert entry["evaluation_status"] == ("evaluated" if value is not None else "not_evaluated")
        for channel, text in (("beratungsbericht-pdf", ch["advisory_pdf"]), ("anlagestrategie-pdf", ch["strategy_pdf"])):
            line = _row_text(text, label, list(expected))
            if value is None:
                assert "nicht bewertet" in line, (channel, line)
            else:
                assert any(abs(amount - value / 100) <= 1 for amount in _amounts_in(line)), (channel, line)
            assert READ_TIME_SENTINEL // 100 not in _amounts_in(text), channel
        if app_cells:
            cell = app_cells[label]
            if value is None:
                assert cell == "nicht bewertet", cell
            else:
                assert abs(int(cell.split()[-1]) - value / 100) <= 1, cell
    for text in (ch["advisory_pdf"], ch["strategy_pdf"]):
        flat = " ".join(text.split())
        assert "Währung CHF" in flat and "Bezugsgrösse nominal, zum Zeitpunkt der Fälligkeit" in flat
        assert "75 % der simulierten Verläufe" in flat


def test_all_channels_show_the_persisted_shortfall(session_factory, monkeypatch):
    _inject_generate_values(monkeypatch, {"Pension": PENSION_SHORTFALL, "Eigenheim Anzahlung": None})
    advisor_id, _approver, mid, *_rest = _published(session_factory, "r00d-par")
    monkeypatch.undo()
    ch = _channels(session_factory, mid, advisor_id)
    _assert_parity(ch, {"Pension": PENSION_SHORTFALL, "Eigenheim Anzahlung": None})
    with session_factory() as db:
        from models.allocation import TargetAllocation

        ta = db.query(TargetAllocation).filter(TargetAllocation.mandate_id == mid,
                                               TargetAllocation.is_current == 1).one()
        from services.goal_analysis_snapshot import goal_analysis_hash

        reference = json.loads(ta.effective_constraints_json)["goal_shortfall_snapshot"]
        assert reference == {"version": "goal_shortfall_snapshot_v1",
                             "hash": goal_analysis_hash(ta.goal_shortfall_snapshot_json)}


def test_real_engine_values_are_identical_in_all_channels(session_factory):
    """Ohne Eingriff: der echte Simulationswert (hier gedeckt = 0) steht in
    allen Kanaelen gleich -- als Wert, nicht als Strich oder Ersatz."""
    advisor_id, _approver, mid, *_rest = _published(session_factory, "r00d-real")
    ch = _channels(session_factory, mid, advisor_id)
    expected = {g["label"]: g["shortfall_p25_rappen"] for g in ch["stored"]["goals"]}
    assert expected and all(isinstance(v, int) for v in expected.values()), expected
    _assert_parity(ch, expected)


def test_channels_read_the_snapshot_not_a_recomputation(session_factory, monkeypatch):
    """Mutation 'neu gerechnet statt gelesen': die Simulation zur Lesezeit
    liefert einen anderen Fehlbetrag -- kein Kanal darf ihn zeigen."""
    _inject_generate_values(monkeypatch, {"Pension": PENSION_SHORTFALL, "Eigenheim Anzahlung": None})
    advisor_id, _approver, mid, *_rest = _published(session_factory, "r00d-read")
    monkeypatch.undo()
    _inject_generate_values(monkeypatch, {"Pension": READ_TIME_SENTINEL, "Eigenheim Anzahlung": READ_TIME_SENTINEL})
    ch = _channels(session_factory, mid, advisor_id)
    # Die Simulation zur Lesezeit lief wirklich mit dem anderen Wert ...
    assert {g["pessimistic_shortfall_rappen"] for g in ch["app"]["goal_analysis"]} == {READ_TIME_SENTINEL}
    # ... gezeigt wird trotzdem der gespeicherte.
    _assert_parity(ch, {"Pension": PENSION_SHORTFALL, "Eigenheim Anzahlung": None})


def test_without_snapshot_no_channel_invents_a_shortfall(session_factory, monkeypatch):
    """Ohne gespeicherten Snapshot (Bestand) zeigt kein Kanal einen Betrag."""
    import services.portfolio_engine as engine

    monkeypatch.setattr(engine, "goal_shortfall_snapshot_json", lambda *a, **k: None)
    advisor_id, _approver, mid, *_rest = _published(session_factory, "r00d-none")
    monkeypatch.undo()
    ch = _channels(session_factory, mid, advisor_id)
    assert ch["stored"] is None
    assert all(g["goal_shortfall"] is None for g in ch["app"]["goal_analysis"])
    assert all(g["goal_shortfall"] is None for g in ch["report"]["goals"])
    assert ch["strategy_data"].goal_shortfall == []
    assert "Zielanalyse in diesem Bericht nicht verfügbar" in " ".join(ch["strategy_pdf"].split())
    assert "nicht verfügbar" in _row_text(ch["advisory_pdf"], "Pension", ["Pension", "Eigenheim Anzahlung"])


def test_tampered_or_invalidated_snapshot_is_not_published(session_factory, monkeypatch):
    from sqlalchemy import text

    from models.allocation import TargetAllocation
    from services.goal_analysis_snapshot import (
        STATUS_INVALIDATED,
        verify_goal_shortfall_snapshot,
    )
    from services.goal_lifecycle_transitions import invalidate_goal_achievability_evidence
    from services.portfolio_engine_allocation_integrity import bound_goal_shortfall_snapshot

    _inject_generate_values(monkeypatch, {"Pension": PENSION_SHORTFALL})
    _advisor, _approver, mid, *_rest = _published(session_factory, "r00d-tamper")
    monkeypatch.undo()
    with session_factory() as db:
        ta = db.query(TargetAllocation).filter(TargetAllocation.mandate_id == mid,
                                               TargetAllocation.is_current == 1).one()
        assert {e["shortfall_p25_rappen"] for e in bound_goal_shortfall_snapshot(ta).values()} >= {PENSION_SHORTFALL}
        tampered = ta.goal_shortfall_snapshot_json.replace(str(PENSION_SHORTFALL), "1")
        db.execute(text("UPDATE target_allocations SET goal_shortfall_snapshot_json = :v WHERE id = :i"),
                   {"v": tampered, "i": ta.id})
        db.commit()
    with session_factory() as db:
        ta = db.query(TargetAllocation).filter(TargetAllocation.mandate_id == mid,
                                               TargetAllocation.is_current == 1).one()
        assert bound_goal_shortfall_snapshot(ta) == {}
        with pytest.raises(ValueError):
            verify_goal_shortfall_snapshot(ta, json.loads(ta.effective_constraints_json))
        assert invalidate_goal_achievability_evidence(db, mid) == 1
        db.commit()
    with session_factory() as db:
        ta = db.query(TargetAllocation).filter(TargetAllocation.mandate_id == mid,
                                               TargetAllocation.is_current == 1).one()
        assert ta.goal_shortfall_snapshot_json is None
        assert verify_goal_shortfall_snapshot(ta, json.loads(ta.effective_constraints_json)) == STATUS_INVALIDATED
        assert bound_goal_shortfall_snapshot(ta) == {}


# ── «Warum dieses Ziel knapp ist» (Beratungsbericht) ────────────────────────


def _gbi(goals):
    return {"goals": goals, "goal_achievement_score_bps": None, "plan_solvency": None,
            "monte_carlo_paths": {}, "shortfall_note": None}


def _entry(value):
    raw = json.dumps(build_goal_shortfall_snapshot(
        [_row(goal_id="g", pessimistic_shortfall_rappen=value,
              evaluation_status="evaluated" if value is not None else "not_evaluated")],
        currency="CHF", as_of="2026-12-23"))
    return goal_shortfall_entries(raw)["g"]


def _goal(label, status, *, shortfall=None, summary=None):
    from core.goal_metric_contract import goal_status_display

    return {"goal_id": label, "label": label, "goal_type": "Vermögensziel", "target_amount_rappen": 100_000_00,
            "target_date": "2036-12-31", "hardness": "hart", "probability_bps": 6000,
            **goal_status_display(status), "outside_simulation_horizon": False, "evaluation_note": None,
            "evaluation_scope": "priority_funded", "failure_cause_summary": summary,
            "goal_shortfall": shortfall}


def _goals_text(gbi) -> str:
    from reportlab.platypus import Paragraph

    from services.pdf.documents.advisory_report import _build_goals_flowables
    from services.pdf.components.advisory_palette import make_advisory_styles

    return " ".join(f.getPlainText() for f in _build_goals_flowables(gbi, make_advisory_styles())
                    if isinstance(f, Paragraph))


def test_tight_goal_section_uses_only_present_facts():
    summary = [{"kind": "liquiditaetsengpass", "label": "Liquiditätsengpass – verfügbares Vermögen im 4. Planjahr aufgebraucht",
                "share_bps": 7500}, {"kind": "zielschwelle", "label": "Zielbetrag zum Fälligkeitszeitpunkt nicht vollständig erreicht",
                                     "share_bps": 2500}]
    text = _goals_text(_gbi([
        _goal("Haus", "knapp", shortfall=_entry(12_345_67), summary=summary),
        _goal("Reise", "nicht_erreichbar", shortfall=_entry(None)),
        _goal("Rente", "erreichbar", shortfall=_entry(5_00), summary=summary),
        _goal("Boot", "knapp"),  # weder Snapshot noch Ursachen -> kein Satz
    ]))
    assert TIGHT_TITLE in text
    section = text[text.index(TIGHT_TITLE):]
    assert f"Haus: {LABEL}: CHF 12" in section
    assert "Häufigstes erstes Ereignis in den verfehlten Verläufen: Liquiditätsengpass" in section
    assert "(75 %)" in section
    assert f"Reise: {LABEL}: nicht bewertet." in section
    assert "Rente:" not in section.split("Verfehlte Verläufe")[0]
    assert "Boot:" not in section
    for word in ("weil", "verursacht"):
        assert word not in section.split("Verfehlte Verläufe")[0]


def test_no_tight_goal_no_section():
    assert TIGHT_TITLE not in _goals_text(_gbi([_goal("Rente", "erreichbar", shortfall=_entry(0))]))
