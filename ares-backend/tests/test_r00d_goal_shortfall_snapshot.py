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
TIGHT_TITLE = "Warum Ziele knapp oder nicht erreichbar sind"  # H-318c P2-2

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
                              "shortfall_p25_rappen": 5_000_00,
                              # H-310c: Quelle, Bindung und Bezugsgroesse
                              "source": "simulation", "success_probability_ppm": None,
                              "reference_kind": "goal_amount_nominal", "reference_rappen": None,
                              # CIO 31.12. (Offen-P2-1 / P3-3): neue Felder, ohne Wert in der Zeile None
                              "target_today_rappen": None, "target_due_rappen": None,
                              "payment_span_years": None,
                              # mcq2 (P25): neues Feld; ohne Anzeigewert der Zeile None
                              # (die Zelle zeigt dann den Rohwert)
                              "shortfall_p25_display_rappen": None}]


def test_snapshot_carries_the_simulation_cost_basis_identifier():
    from services.goal_analysis_snapshot import goal_shortfall_snapshot_json

    mc = {"model_basis": {"return_measure": "x"}, "simulations": 10, "seed": 1,
          "cost_basis": {"version": "mandate_cost_basis_v1", "status": "net", "fee_agreement_sha256": "ab" * 32,
                         "label": "nach Mandatsgebühren 1.00 % p.a."}}
    snap = json.loads(goal_shortfall_snapshot_json([_row()], mc, currency="CHF", as_of="2026-12-23"))
    assert snap["cost_basis"] == {"cost_basis_id": "mandate_cost_basis_v1", "cost_basis": "net",
                                  "fee_basis": "ab" * 32, "return_measure": "x",
                                  "cost_basis_label": "nach Mandatsgebühren 1.00 % p.a."}
    note = goal_shortfall_note(goal_shortfall_entries(json.dumps(snap)).values())
    # [INT] 3d: Klartext der Prognose, nie die Kennung oder der Hash.
    assert "Kostenbasis: nach Mandatsgebühren 1.00 % p.a." in note
    assert "mandate_cost_basis_v1" not in note and "ab" * 32 not in note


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
                 "«nicht bewertet»"):
        assert part in note, part
    assert "net-fees/1" not in note  # [INT] 3d: Kennung nie im Kundentext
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
                # H-310c: der Snapshot friert den Fehlbetrag der gezeigten
                # Auswertung ein (``shortfall_p25_rappen`` + Quelle).
                row = {**row, "pessimistic_shortfall_rappen": value, "shortfall_p25_rappen": value,
                       "shortfall_source": row.get("success_probability_source") or "simulation",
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
             "var fmtProb=function(p){return p==null?'\u2014':AresRounding.formatProbability(p,{typography:'plain'});};"
             "var GOAL_SUCCESS_PROBABILITY_TOOLTIP='t';var goalStatusView=function(){return {tone:'x'};};"
             "var goalAmpelLegendHtml=function(){return '';};var renderForecastFeeScopeNotes=function(){};"
             "var FORECAST_FEE_SCOPE_NOTE='';")
    # [INT] 3c (#1154 x #1152): renderGoalAchievementSollIst ruft seit R-00c
    # forecastFeeScopeNote (gleiche Datei); echte Quelle mitladen statt Stub.
    from tests.monolith_source import rounding_module_source  # mcq3 (B8): AresRounding wie in ares.html

    script = (rounding_module_source() + stubs + _function_source(integrity, "forecastFeeScopeNote") + ";"
              + _function_source(integrity, "goalSuccessProbability") + ";"
              + _function_source(integrity, "renderGoalAchievementSollIst") + ";"
              + "var el={style:{}};var document={getElementById:function(){return el;}};"
              + f"renderGoalAchievementSollIst({{goal_analysis:{json.dumps(rows)},current_goal_analysis:{json.dumps(rows)}}});"
              + "console.log(el.innerHTML);")
    proc = subprocess.run(["node", "-"], input=script, capture_output=True, text=True, encoding="utf-8")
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
                assert abs(int(cell.split()[1]) - value / 100) <= 1, cell
                # H-310c (7.1): Zahlungsstrom = Summe aller fehlenden Zahlungen.
                assert cell.endswith("(Summe)") == (label == "Pension"), cell
    for text in (ch["advisory_pdf"], ch["strategy_pdf"]):
        flat = " ".join(text.split())
        i = flat.find("Differenz zwischen Zielbetrag")
        assert "Währung CHF" in flat and "Bezugsgrösse nominal, zum Zeitpunkt der Fälligkeit" in flat, flat[i - 100:i + 400]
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
        # mcq3 (B1): ein Eintrag der Nachbewertung gilt nur mit der Simulation, zu der er
        # gehoert (ohne sie: keiner) -- der Leser bekommt sie wie jeder Kanal.
        from services.advisory_report import _strategy_payload_for_report
        from services.monte_carlo_paths import resolve_allocation_cma
        from services.portfolio_engine import build_target_payload_from_allocation

        mc = _strategy_payload_for_report(db, _mandate(db, mid), build=build_target_payload_from_allocation,
                                          resolve_cma=resolve_allocation_cma)["monte_carlo"]
        assert bound_goal_shortfall_snapshot(ta) == {}
        assert {e["shortfall_p25_rappen"] for e in bound_goal_shortfall_snapshot(ta, mc).values()} >= {PENSION_SHORTFALL}
        tampered = ta.goal_shortfall_snapshot_json.replace(str(PENSION_SHORTFALL), "1")
        db.execute(text("UPDATE target_allocations SET goal_shortfall_snapshot_json = :v WHERE id = :i"),
                   {"v": tampered, "i": ta.id})
        db.commit()
    with session_factory() as db:
        ta = db.query(TargetAllocation).filter(TargetAllocation.mandate_id == mid,
                                               TargetAllocation.is_current == 1).one()
        assert bound_goal_shortfall_snapshot(ta, mc) == {}
        with pytest.raises(ValueError):
            verify_goal_shortfall_snapshot(ta, json.loads(ta.effective_constraints_json))
        assert invalidate_goal_achievability_evidence(db, mid) == 1
        db.commit()
    with session_factory() as db:
        ta = db.query(TargetAllocation).filter(TargetAllocation.mandate_id == mid,
                                               TargetAllocation.is_current == 1).one()
        assert ta.goal_shortfall_snapshot_json is None
        assert verify_goal_shortfall_snapshot(ta, json.loads(ta.effective_constraints_json)) == STATUS_INVALIDATED
        assert bound_goal_shortfall_snapshot(ta, mc) == {}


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


_SUMMARY = [
    {"kind": "liquiditaetsengpass", "label": "Liquiditätsengpass – verfügbares Vermögen im 4. Planjahr aufgebraucht",
     "share_bps": 7500},
    {"kind": "zielschwelle", "label": "Zielbetrag zum Fälligkeitszeitpunkt nicht vollständig erreicht", "share_bps": 2500},
]


def test_tight_goal_section_is_one_section_with_one_paragraph_per_goal():
    """CIO 24.12. Punkt 5: «Warum dieses Ziel knapp ist» und «Verfehlte
    Verläufe nach erstem Ereignis» sind EIN Abschnitt; jedes Ziel genau ein
    Absatz, das erste Ereignis steht nicht doppelt."""
    text = _goals_text(_gbi([
        _goal("Haus", "knapp", shortfall=_entry(12_345_67), summary=_SUMMARY),
        _goal("Reise", "nicht_erreichbar", shortfall=_entry(None)),
        _goal("Rente", "erreichbar", shortfall=_entry(5_00), summary=_SUMMARY),
        _goal("Boot", "knapp"),  # weder Snapshot noch Ereignisse -> kein Absatz
    ]))
    assert text.count(TIGHT_TITLE) == 1
    assert "Verfehlte Verläufe nach erstem Ereignis" not in text
    section = text[text.index(TIGHT_TITLE):]
    assert section.count("Haus:") == 1 and section.count("Rente:") == 1 and section.count("Reise:") == 1
    assert "Boot:" not in section
    assert section.count("Liquiditätsengpass – verfügbares Vermögen im 4. Planjahr aufgebraucht") == 2  # Haus + Rente
    assert "Häufigstes erstes Ereignis" not in section
    assert (f"Haus: {LABEL}: CHF 12'346. In den simulierten Verläufen, in denen das Ziel verfehlt wird, "
            "tritt zuerst ein: Liquiditätsengpass – verfügbares Vermögen im 4. Planjahr aufgebraucht (75\u00a0%); "
            "Zielbetrag zum Fälligkeitszeitpunkt nicht vollständig erreicht (25\u00a0%).") in section
    # Rente ist erreichbar: keine Fehlbetrags-Aussage, nur die Verlaeufe.
    assert "Rente: In den simulierten Verläufen" in section
    for word in ("weil ", "verursacht", "aufgrund", "wegen "):
        assert word not in section.lower(), word


def test_not_evaluated_tight_goal_names_its_reason():
    """CIO 24.12. Punkt 4: ein nicht erreichbares Ziel ohne bezifferbaren
    Fehlbetrag nennt den Grund statt nur «nicht bewertet»."""
    raw = json.dumps(build_goal_shortfall_snapshot(
        [_row(goal_id="g", pessimistic_shortfall_rappen=None, evaluation_status="not_evaluated",
              not_evaluated_reason="due_after_path_end")], currency="CHF", as_of="2026-12-23"))
    entry = goal_shortfall_entries(raw)["g"]
    text = _goals_text(_gbi([_goal("Reise", "nicht_erreichbar", shortfall=entry),
                             _goal("Boot", "knapp", shortfall=_entry(None))]))
    assert (f"Reise: {LABEL}: nicht bewertet (die Fälligkeit liegt nach dem Ende der simulierten Verläufe)."
            in text), text
    assert f"Boot: {LABEL}: nicht bewertet (für dieses Ziel liegt kein Simulationswert vor)." in text


def test_without_tight_goal_the_section_keeps_its_event_title():
    text = _goals_text(_gbi([_goal("Rente", "erreichbar", shortfall=_entry(0), summary=_SUMMARY)]))
    assert TIGHT_TITLE not in text
    assert text.count("Verfehlte Verläufe nach erstem Ereignis") == 1
    assert TIGHT_TITLE not in _goals_text(_gbi([_goal("Rente", "erreichbar", shortfall=_entry(0))]))


# ── Tabellen-Typografie Beratungsbericht (CIO 24.12. Punkte 1-3) ────────────


def _table_goals():
    return [
        {**_goal("Eigenheim Anzahlung", "knapp", shortfall=_entry(84_210_55)),
         "goal_type": "Vermögensziel", "hardness": "Opportunistisch", "target_amount_rappen": 1_500_000_00,
         "target_date": "2036-12-31", "probability_bps": 6000},
        {**_goal("Ruhestand", "erreichbar", shortfall=_entry(0)), "goal_type": "Pensionsausgabe",
         "hardness": "hart", "target_amount_rappen": 24_000_00, "target_date": "2056-12-15", "probability_bps": 10000},
        {**_goal("Weltreise", "nicht_erreichbar", shortfall=None), "goal_type": "Einmalige_Ausgabe",
         "hardness": "primär", "target_amount_rappen": 80_000_00, "target_date": "2029-06-01", "probability_bps": 1234},
    ]


def _goals_table_cells():
    from services.pdf.components.advisory_palette import make_advisory_styles
    from services.pdf.documents.advisory_report import _goals_table

    table = _goals_table(_table_goals(), make_advisory_styles())
    return table, table._cellvalues, list(table._colWidths)


def _cell_text(cell) -> str:
    return cell.getPlainText() if hasattr(cell, "getPlainText") else ""


def test_goal_table_numbers_use_tabular_figures_of_the_text_font_not_monospace():
    from reportlab.pdfbase.pdfmetrics import stringWidth

    from services.pdf.fonts import editorial_font_names

    names = editorial_font_names()
    _table, cells, _widths = _goals_table_cells()
    for row in cells[1:]:
        for col in (1, 2, 4, 5):  # zielwk2: Typ/Hartheit in der Ziel-Zelle
            assert row[col].style.fontName == names.sans_tabular, (col, row[col].style.fontName)
            assert row[col].style.fontName != names.mono
            assert row[col].style.alignment == 2  # rechtsbuendig
    # gleich breite Ziffern in der Tabellen-Variante, Grundschrift unveraendert proportional
    assert len({round(stringWidth(d, names.sans_tabular, 10), 3) for d in "0123456789"}) == 1
    assert len({round(stringWidth(d, names.sans_bold_tabular, 10), 3) for d in "0123456789"}) == 1
    assert len({round(stringWidth(d, names.sans, 10), 3) for d in "0123456789"}) > 1


def test_tabular_digits_are_the_fonts_own_tnum_glyphs():
    from reportlab.pdfbase import pdfmetrics

    from services.pdf.fonts import editorial_font_names, tabular_digit_glyphs

    names = editorial_font_names()
    base, tab = pdfmetrics.getFont(names.sans), pdfmetrics.getFont(names.sans_tabular)
    assert tab.face is not base.face and tab.face.name != base.face.name
    expected = tabular_digit_glyphs(base.face)
    assert {c: tab.face.charToGlyph[c] for c in range(48, 58)} == expected
    assert all(base.face.charToGlyph[c] != expected[c] for c in range(48, 58))


def test_goal_table_dates_are_swiss_format():
    _table, cells, _widths = _goals_table_cells()
    assert [_cell_text(row[1]) for row in cells[1:]] == ["31.12.2036", "15.12.2056", "01.06.2029"]
    # Typ ohne technischen Unterstrich; zielwk2 (CIO 8): Typ · Hartheit als
    # zweite Zeile der Ziel-Zelle (keine eigene Spalte mehr)
    assert [[_cell_text(p) for p in row[0]][1] for row in cells[1:]] == [
        "Vermögensziel · Opportunistisch", "Pensionsausgabe · hart", "Einmalige Ausgabe · primär"]


def test_goal_table_never_breaks_inside_a_word():
    """Jede Zelle umbrechen wie ReportLab es tut: jede Zeile besteht nur aus
    ganzen Woertern der Zelle (Betrag/Prozent gelten als ein Wort)."""
    table, cells, widths = _goals_table_cells()
    checked = 0
    for r, row in enumerate(cells):
        for c, value in enumerate(row):
            for cell in (value if isinstance(value, list) else [value]):
                if not hasattr(cell, "getPlainText"):
                    continue
                words = set(cell.getPlainText().split(" "))
                cell.wrap(widths[c] - 8, 10_000)
                for line in cell.blPara.lines:
                    tokens = line[1] if isinstance(line, tuple) else ["".join(f.text for f in line.words)]
                    for token in " ".join(tokens).split(" "):
                        assert not token or token in words, (r, c, token, words)
                checked += 1
    assert checked == 6 + 3 * 6  # Kopf 6; je Zeile Ziel-Zelle 2 Absaetze (Label, Typ · Hartheit) + 4
    # Betrag und Prozent stehen auf einer Zeile
    for row in cells[1:]:
        for c in (2, 4, 5):
            if not any(ch.isdigit() for ch in _cell_text(row[c])):
                continue
            row[c].wrap(widths[c] - 8, 10_000)
            assert len(row[c].blPara.lines) == 1, _cell_text(row[c])
    from services.pdf.components.advisory_palette import MARGIN_LEFT, MARGIN_RIGHT, PAGE_SIZE

    assert sum(widths) <= PAGE_SIZE[0] - MARGIN_LEFT - MARGIN_RIGHT + 1e-6
    assert table is not None


# ── Plausibilitaet im echten Generate-Lauf (CIO 24.12. Punkt 4) ─────────────


def test_status_probability_and_shortfall_agree_in_a_real_generate_run(session_factory):
    """Echter Lauf (isolierte DB) mit vier realistischen Zielen: Status,
    Erfolgs-Wkt. und Fehlbetrag stammen aus derselben priorisierten Auswertung.
    Ein Ziel unter 75 % hat einen bezifferten Fehlbetrag (das P25 liegt unter
    dem Ziel), ab 75 % ist er 0; ein nicht erreichbares Ziel ist beziffert."""
    from datetime import date, timedelta

    from models.wealth import Goal
    from services.advisory_report import _build_goal_based_investing
    from services.pdf.documents.advisory_report import render_advisory_report_pdf
    from tests.test_ccx_p1_snapshot_hash import _finalizable_run, _finalize
    from tests.test_ccx_p4_allocation_publish import _publish, _second_approver
    from tests.test_finalize_mandate_lock import _seed_realistic_mandate

    advisor_id, cid, mid, aid, _gid = _seed_realistic_mandate(session_factory, suffix="r00d-real4")
    today = date.today()
    with session_factory() as s:
        now = s.query(Goal).filter(Goal.mandate_id == mid).first().created_at
        common = dict(mandate_id=mid, client_id=cid, goal_scope="Beratungsvermögen", value_mode="nominal",
                      is_ongoing=0, is_active=1, created_at=now, updated_at=now)
        s.add(Goal(id="goal-r00d-house", goal_family="Vermögen", goal_type="Vermögensziel",
                   label="Hauskauf Zürich", rank=3, weight_bps=1500, target_wealth_rappen=950_000_00,
                   target_date=(today + timedelta(days=365 * 7)).isoformat(), hardness="Primär", **common))
        s.add(Goal(id="goal-r00d-trip", goal_family="Cashflow", goal_type="Einmalige_Ausgabe",
                   label="Weltreise", rank=4, weight_bps=500, target_amount_rappen=60_000_00,
                   target_date=(today + timedelta(days=365 * 3 + 100)).isoformat(), hardness="Opportunistisch",
                   **common))
        s.commit()
    _a, mid, aid, run_id = _finalizable_run(session_factory, "r00d-real4", mandate=(advisor_id, mid, aid))
    _finalize(session_factory, advisor_id, mid, run_id)
    _publish(session_factory, mid, _second_approver(session_factory, advisor_id))
    with session_factory() as db:
        mandate = _mandate(db, mid)
        goals = _build_goal_based_investing(db, mandate)["goals"]
        text = " ".join(_pdf_text(render_advisory_report_pdf(db, mandate, _user(db, advisor_id))).split())
    assert len(goals) == 4
    statuses = {g["label"]: g["status"] for g in goals}
    assert "nicht_erreichbar" in statuses.values() and "erreichbar" in statuses.values(), statuses
    for g in goals:
        entry = g["goal_shortfall"]
        assert entry and entry["evaluation_status"] == "evaluated", g["label"]
        below = g["probability_bps"] < 7500
        assert below == (entry["shortfall_p25_rappen"] > 0), (g["label"], g["probability_bps"], entry)
        if g["status"] in ("knapp", "nicht_erreichbar"):
            assert entry["shortfall_p25_rappen"] > 0, g["label"]
            amounts = _amounts_in(_row_text(text, g["label"], [x["label"] for x in goals]))
            # mcq2 (P25): gedruckt wird der auf die Genauigkeit (>= 2 SE) gerundete Betrag.
            shown = entry["shortfall_p25_display_rappen"]
            assert shown > 0 and abs(shown - entry["shortfall_p25_rappen"]) <= max(shown // 10, 100)
            assert any(abs(a - shown / 100) <= 1 for a in amounts), (g["label"], amounts)
    assert text.count(TIGHT_TITLE) == 1


# ── Kunden-PDFs: keine Schreibmaschinenschrift, keine englischen Titel (CIO 24.12.) ──

_MONO = re.compile(r"(?i)mono|courier")
_ENGLISH = re.compile(r"\b(?:Advisory|Report|Disclaimer)\b")


def _embedded_fonts(data: bytes) -> set[str]:
    from pypdf import PdfReader

    names: set[str] = set()
    for page in PdfReader(io.BytesIO(data)).pages:
        for ref in ((page.get("/Resources") or {}).get("/Font") or {}).values():
            font = ref.get_object()
            names.add(str(font.get("/BaseFont") or ""))
            for child in font.get("/DescendantFonts") or []:
                names.add(str(child.get_object().get("/BaseFont") or ""))
    return {n for n in names if n}


def test_pdf_code_has_no_monospace_font_reference():
    """Quelltext-Waechter: kein Kunden-PDF-Baustein greift auf DM Mono/Courier
    zu (die Registrierung in services/pdf/fonts.py bleibt fuer Altbestand)."""
    from pathlib import Path

    backend = Path(__file__).resolve().parents[1]
    offenders = []
    for path in [*(backend / "services" / "pdf").rglob("*.py"), backend / "routers" / "pdf_reports.py"]:
        if path.name == "fonts.py":
            continue
        for no, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if re.search(r"FONT_MONO|caption_mono|DMMono|Courier|\.mono\b", line):
                offenders.append(f"{path.relative_to(backend)}:{no}")
    assert not offenders, offenders


def test_customer_pdfs_embed_no_monospace_and_carry_german_titles(session_factory):
    from services.pdf.documents.advisory_report import render_advisory_report_pdf

    advisor_id, _approver, mid, *_rest = _published(session_factory, "r00d-fonts")
    with session_factory() as db:
        mandate, user = _mandate(db, mid), _user(db, advisor_id)
        advisory = render_advisory_report_pdf(db, mandate, user)
        strategy = _anlagestrategie(db, mid, user).body
    for name, data in (("beratungsbericht", advisory), ("anlagestrategie", strategy)):
        fonts = _embedded_fonts(data)
        assert fonts and not [f for f in fonts if _MONO.search(f)], (name, fonts)
        assert not _ENGLISH.findall(_pdf_text(data)), (name, sorted(set(_ENGLISH.findall(_pdf_text(data)))))
    assert any("tnum" in f for f in _embedded_fonts(advisory))
    from pypdf import PdfReader

    assert PdfReader(io.BytesIO(advisory)).metadata.title.startswith("Ares Beratungsbericht — ")
    text = _pdf_text(advisory)
    assert "Beratungsbericht  ·  " in text or "Beratungsbericht · " in " ".join(text.split())
    assert "Ares Beratungsbericht" in text


def test_goal_headline_shows_weighted_and_plan_side_by_side_with_definitions():
    """CIO 24.12. Punkt 3: gewichtete Erfolgswahrscheinlichkeit und
    Plan-Solvenz gleich gross nebeneinander, je mit Definition."""
    from core.goal_metric_contract import (
        GOAL_WEIGHTED_SUCCESS_LABEL, GOAL_WEIGHTED_SUCCESS_NOTE, PLAN_SOLVENCY_LABEL, PLAN_SOLVENCY_NOTE,
    )
    from services.pdf.components.advisory_palette import make_advisory_styles
    from services.pdf.documents.advisory_report import _build_goals_flowables
    from reportlab.platypus import Table

    # mcq4 (N5): die Anzeige liest die exakte Wahrscheinlichkeit (bps daraus abgeleitet).
    gbi = {**_gbi([_goal("Haus", "nicht_erreichbar", shortfall=_entry(1_00))]), "goal_achievement_score_bps": 8900,
           "goal_achievement_score_probability": 0.89,
           "plan_solvency": {"label": PLAN_SOLVENCY_LABEL, "probability_bps": 2000, "probability": 0.2}}
    flow = _build_goals_flowables(gbi, make_advisory_styles())
    head = next(f for f in flow if isinstance(f, Table) and len(f._cellvalues[0]) == 3)
    left, _gap, right = head._cellvalues[0]
    texts = [[p.getPlainText() for p in col] for col in (left, right)]
    assert texts[0] == [GOAL_WEIGHTED_SUCCESS_LABEL.upper(), "89 %", GOAL_WEIGHTED_SUCCESS_NOTE]
    assert texts[1] == [PLAN_SOLVENCY_LABEL.upper(), "20 %", PLAN_SOLVENCY_NOTE]
    assert left[1].text == right[1].text.replace("20 %", "89 %")  # gleiche Groesse/Schrift
    assert head._colWidths[0] == head._colWidths[2]
    # Plan-Solvenz genau einmal (GOAL-ACHIEVABILITY-ATTRIBUTION-001)
    all_text = " ".join(_goals_text(gbi).split())
    assert all_text.count("Plan-Solvenz (alle Ziele gemeinsam):") == 0


def test_headline_texts_are_equal_in_app_reporting_and_contract():
    from core.goal_metric_contract import (
        GOAL_WEIGHTED_SUCCESS_LABEL, GOAL_WEIGHTED_SUCCESS_NOTE, PLAN_SOLVENCY_LABEL, PLAN_SOLVENCY_NOTE,
    )

    page = (_FRONTEND / "reporting" / "src" / "pages" / "Goals.tsx").read_text(encoding="utf-8")
    for value in (GOAL_WEIGHTED_SUCCESS_LABEL, GOAL_WEIGHTED_SUCCESS_NOTE, PLAN_SOLVENCY_LABEL, PLAN_SOLVENCY_NOTE):
        assert value in page, value
    js = re.sub(r"\\u([0-9a-fA-F]{4})", lambda m: chr(int(m.group(1), 16)),
                (_FRONTEND / "goal-analysis-integrity.js").read_text(encoding="utf-8"))
    for value in (GOAL_WEIGHTED_SUCCESS_NOTE, PLAN_SOLVENCY_NOTE):
        assert value in js, value


@pytest.mark.skipif(shutil.which("node") is None, reason="node fehlt")
def test_app_headline_tile_shows_both_values_equally():
    integrity = (_FRONTEND / "goal-analysis-integrity.js").read_text(encoding="utf-8")
    script = (
        "var escapeHtml=function(s){return String(s==null?'':s);};"
        "var fmtNumber=function(v){return String(Math.round(v));};"
        "var fmtProbPct=function(v){return String(Math.round(v))+'\\u00a0%';};"
        "var fmtProb=function(p){return String(Math.round(p*100))+'\\u00a0%';};"
        "var goalSuccessTileText=function(s){return s&&s.weightedBps!=null?Math.round(s.weightedBps/100)+'\\u00a0%':'\\u2014';};"
        "var allocationPlanSolvency=function(r){return (r.goal_achievability||[]).filter(function(x){return x.evaluation_scope==='joint_plan';})[0]||null;};"
        "function Node(){this.children=[];this.style={};this.attrs={};this.textContent='';this.title='';}"
        "Node.prototype.appendChild=function(c){this.children.push(c);return c;};"
        "Node.prototype.setAttribute=function(k,v){this.attrs[k]=v;};"
        "var label={textContent:'Erfolgs-Wkt. · Plan-Solvenz',title:''};var el=new Node();el.previousElementSibling=label;"
        "var document={getElementById:function(){return el;},createElement:function(){return new Node();}};"
        "var strategyState={allocation:{goal_achievability:[{evaluation_scope:'priority_funded',probability:0.26},"
        "{evaluation_scope:'joint_plan',probability:0.202}]}};"
        + _function_source(integrity, "goalHeadlineCell") + ";"
        + _function_source(integrity, "renderGoalHeadlineTile") + ";"
        + "var GOAL_WEIGHTED_SUCCESS_NOTE='w';var PLAN_SOLVENCY_NOTE='p';"
        + "renderGoalHeadlineTile({weightedBps:8900});"
        + "var row=el.children[0];console.log(JSON.stringify([row.children.map(function(c){"
        + "return [c.attrs['data-kpi'],c.children[0].textContent,c.children[1].textContent,c.title];}),label.textContent]));"
    )
    proc = subprocess.run(["node", "-e", script], capture_output=True, text=True, encoding="utf-8")
    assert proc.returncode == 0, proc.stderr[-2000:]
    cells, label = json.loads(proc.stdout)
    # beide Werte gleich gross nebeneinander (gleiche Zellstruktur), je mit Definition
    assert cells == [["weighted", "89\u00a0%", "je Ziel (gewichtet)", "w"],
                     ["plan", "20\u00a0%", "alle Ziele gemeinsam", "p"]]
    assert label == "Erfolgs-Wkt. · Plan-Solvenz"
    main09 = (_FRONTEND / "ares-main-09.js").read_text(encoding="utf-8")
    assert "function setGoalSuccessTile(summary){renderGoalHeadlineTile(summary);}" in main09


def test_failure_share_percent_never_breaks_between_number_and_sign():
    """Echte Seite 12: «(100 %)» brach zwischen Zahl und Prozentzeichen um."""
    from services.pdf.components.advisory_palette import make_advisory_styles
    from services.pdf.documents.advisory_report import _build_goals_flowables

    flow = _build_goals_flowables(_gbi([_goal("Haus", "knapp", shortfall=_entry(12_345_67), summary=_SUMMARY)]),
                                  make_advisory_styles())
    raw = " ".join(p.getPlainText() for p in _walk_paragraphs(flow))
    assert "(75 %)" in raw and "(25 %)" in raw
    assert "(75 %)" not in raw


def _walk_paragraphs(flowables):
    from reportlab.platypus import Paragraph

    for f in flowables:
        if isinstance(f, Paragraph):
            yield f
        for attr in ("_content", "_cellvalues"):
            inner = getattr(f, attr, None)
            if inner:
                flat = []
                for item in inner:
                    flat.extend(item if isinstance(item, (list, tuple)) else [item])
                yield from _walk_paragraphs([x for x in flat if not isinstance(x, str)])
