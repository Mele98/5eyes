"""H-318c (Pruefer B3, Vermoegensprognose): Korrekturen P1-1..P1-5 und P2.

Je Befund ein Test, der am Basis-Kopf (tester/2026-12-24d @ 6aeba82f) rot ist.
Der Engine-Test (``test_household_change_*``) erzeugt das Fundament-Mandat
einmal (Temp-DB, isoliert) und prueft Horizont-Orakel, Veraltet-Grund und den
Querschnitt (irrelevante Partneraenderung bleibt frisch).
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

TESTS_ROOT = Path(__file__).resolve().parent
if str(TESTS_ROOT) not in sys.path:
    sys.path.insert(0, str(TESTS_ROOT))

FRONTEND = Path(__file__).resolve().parents[2] / "ares-desktop" / "frontend"

from datetime import date as _date  # noqa: E402

from tests.import_day_clock import fixed_import_clock  # noqa: E402

#: zb33 (Zeitbombe 01.01.2027): Das Horizont-Orakel des Engine-Tests
#: (``(offset_before, offset_after) == (48, 59)``, Paar 1976 / Partnerin 1978
#: bzw. 1990) zaehlt ab dem Bezugsjahr 2026; an der Wanduhr 2027 ist das
#: Bezugsjahr ein anderes. Fester Stichtag im Bezugsjahr; Werte unveraendert.
_fixed_clock = fixed_import_clock(_date(2026, 12, 22))


# --------------------------------------------------------------------- P1-1

@pytest.mark.parametrize("value", ["2064-03-01", "1890-01-01"])
def test_p1_1_partner_birth_date_is_validated_like_the_main_date(value):
    from pydantic import ValidationError

    from schemas.clients import ClientCreate, ClientUpdate

    with pytest.raises(ValidationError) as update_exc:
        ClientUpdate(partner_date_of_birth=value)
    assert "partner_date_of_birth" in str(update_exc.value)
    with pytest.raises(ValidationError):
        ClientCreate(first_name="A", last_name="B", partner_date_of_birth=value)
    assert ClientUpdate(partner_date_of_birth="1978-04-05").partner_date_of_birth == "1978-04-05"


def _couple(partner_dob: str):
    client = SimpleNamespace(
        date_of_birth="1976-09-18", salutation="Herr",
        partner_date_of_birth=partner_dob, partner_salutation="Frau",
        partner_first_name="Claudia", partner_last_name="Beispiel",
    )
    mandate = SimpleNamespace(
        client=client, client_birth_year=1976, client_sex="M", life_expectancy_year=None,
        jurisdiction="CH", use_mortality_simulation=1, valuation_date=None,
    )
    return mandate, client


def test_p1_1_existing_implausible_partner_is_disclosed_not_silent():
    from services.mortality.horizon import (
        PARTNER_BIRTH_DATE_IMPLAUSIBLE_NOTE,
        household_horizon_note,
        life_expectancy_year_from_mandate,
    )

    bad, bad_client = _couple("2064-03-01")
    single = SimpleNamespace(**{**vars(bad), "client": SimpleNamespace(
        date_of_birth="1976-09-18", salutation="Herr", partner_date_of_birth=None,
        partner_salutation=None, partner_first_name=None, partner_last_name=None,
    )})
    # Vorher: Lebensende 2115 (Partnerin «2064»); jetzt Einzelperson + Hinweis.
    assert life_expectancy_year_from_mandate(bad, client=bad_client) == life_expectancy_year_from_mandate(
        single, client=single.client,
    )
    assert household_horizon_note(bad, client=bad_client) == PARTNER_BIRTH_DATE_IMPLAUSIBLE_NOTE
    ok, ok_client = _couple("1978-04-05")
    assert household_horizon_note(ok, client=ok_client) is None


def test_p1_1_horizon_sentence_carries_the_hint(monkeypatch):
    import services.portfolio_engine_mc_simulation as sim

    monkeypatch.setattr(sim, "_risk_profile_horizon_years", lambda mandate: 0)
    mandate, _client = _couple("2064-03-01")
    sentence = sim._simulation_horizon_derivation([], mandate)["sentence"]
    assert "Geburtsdatum des Partners unplausibel" in sentence


# --------------------------------------------------------------------- P1-2 / P2-9 (Engine)

def _set_partner(s, mandate, **fields):
    for key, value in fields.items():
        setattr(mandate.client, key, value)
    s.commit()


def test_household_change_marks_recommendation_stale_with_reason(tmp_path, monkeypatch):
    """Orakel: Partnerin 1978 -> 1990 verlaengert den Horizont (P80 last
    survivor); die Empfehlung ist veraltet mit typisiertem Grund. Querschnitt:
    Partner-Vorname bleibt frisch. P2-9: zusaetzliche Cashflow-Aenderung wird
    neben dem Haushalt genannt."""
    from sqlalchemy import create_engine
    from sqlalchemy.orm import configure_mappers, sessionmaker

    from database import Base
    from models import allocation, clients, mandates, profiling, review, snapshots, users, wealth  # noqa: F401
    from models import tenant as _tenant  # noqa: F401
    from models.allocation import TargetAllocation
    from models.mandates import Mandate
    from models.users import User
    from models.wealth import Cashflow
    from services.allocation_input_staleness import (
        allocation_inputs_stale_cause,
        allocation_inputs_stale_reason,
    )
    from services.foundation_example import FOUNDATION_MANDATE_NUMBER, upsert_foundation_example_case
    from services.mortality.horizon import HOUSEHOLD_STALE_CAUSE, expected_death_year_offset_from_mandate
    from services.portfolio_engine import generate_target_allocation

    configure_mappers()
    engine = create_engine(f"sqlite:///{tmp_path / 'h318c.db'}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    s = sessionmaker(autocommit=False, autoflush=False, expire_on_commit=False, bind=engine)()
    try:
        adv = User(id="advisor-1", username="advisor", password_hash="h", full_name="Advisor",
                   role="advisor", is_active=1,
                   created_at="2026-03-27T00:00:00.000Z", updated_at="2026-03-27T00:00:00.000Z")
        s.add(adv)
        s.commit()
        upsert_foundation_example_case(s, adv)
        s.commit()
        mandate = s.query(Mandate).filter(Mandate.mandate_number == FOUNDATION_MANDATE_NUMBER).one()
        mandate.tax_jurisdiction = None
        mandate.tax_overrides_json = None
        mandate.tax_estimate_in_cashflow_enabled = 0
        mandate.use_mortality_simulation = 1
        # P2-10: ohne Mandatsfelder -- die Simulation liest Client-Geburtsdatum/Anrede.
        mandate.client_birth_year = None
        mandate.client_sex = None
        s.commit()
        offset_before = expected_death_year_offset_from_mandate(mandate, client=mandate.client)
        generate_target_allocation(db=s, mandate=mandate, user_id=adv.id, preferences=None)
        s.commit()
        ta = s.query(TargetAllocation).filter(
            TargetAllocation.mandate_id == mandate.id, TargetAllocation.is_current == 1,
        ).one()
        assert allocation_inputs_stale_cause(s, mandate, ta) is None  # Positivkontrolle

        # Querschnitt: Vorname der Partnerin ist horizont-irrelevant -> frisch.
        _set_partner(s, mandate, partner_first_name="Claudia Maria")
        assert allocation_inputs_stale_cause(s, mandate, ta) is None

        # Partner-Geburtsdatum: Horizont-Orakel und typisierter Grund.
        _set_partner(s, mandate, partner_date_of_birth="1990-04-05")
        offset_after = expected_death_year_offset_from_mandate(mandate, client=mandate.client)
        assert (offset_before, offset_after) == (48, 59)
        assert allocation_inputs_stale_cause(s, mandate, ta) == {  # [INT] 4a: #1167 nennt die Waehrungen mit
            "kind": "household", "text": HOUSEHOLD_STALE_CAUSE, "currencies": []}
        reason = allocation_inputs_stale_reason(s, mandate, ta)
        assert reason.cause_text == HOUSEHOLD_STALE_CAUSE

        # P2-9: zusaetzlich ein Cashflow geaendert -> beide Gruende.
        cf = s.query(Cashflow).filter(Cashflow.client_id == mandate.client_id).first()
        cf.amount_rappen = int(cf.amount_rappen or 0) + 100_00
        s.commit()
        both = allocation_inputs_stale_cause(s, mandate, ta)
        assert both["kind"] == "household"
        assert both["text"] == HOUSEHOLD_STALE_CAUSE + "; zudem Vermögen, Cashflows oder Ziele geändert"

        # Zurueck auf 1978 und Cashflow zurueck -> wieder frisch; Anrede der
        # Hauptperson (Geschlecht -> Tafel) macht veraltet.
        cf.amount_rappen = int(cf.amount_rappen) - 100_00
        _set_partner(s, mandate, partner_date_of_birth="1978-04-05")
        assert allocation_inputs_stale_cause(s, mandate, ta) is None
        _set_partner(s, mandate, salutation="Frau")
        assert allocation_inputs_stale_cause(s, mandate, ta) == {  # [INT] 4a: #1167 nennt die Waehrungen mit
            "kind": "household", "text": HOUSEHOLD_STALE_CAUSE, "currencies": []}
        _set_partner(s, mandate, salutation="Herr")

        # Alte Hash-Variante (foundation/legacy, ohne Projektionskontext): nie
        # still frisch. Simuliert: der gespeicherte Pruefwert ist genau der
        # Foundation-Wert (Aufruf ohne projection_context), die projektions-
        # gebundenen Varianten weichen ab.
        import services.portfolio_engine as pe

        original = pe._compute_input_snapshot_hash
        stored = ta.input_snapshot_hash

        def as_foundation_era(**kwargs):
            if "projection_context" not in kwargs and "all_positions" in kwargs:
                return stored
            if kwargs.get("projection_context"):
                return "projection-bound-" + original(**kwargs)
            return original(**kwargs)

        monkeypatch.setattr(pe, "_compute_input_snapshot_hash", as_foundation_era)
        unbound = allocation_inputs_stale_cause(s, mandate, ta)
        monkeypatch.undo()
        assert unbound is not None and unbound["kind"] == "calculation_basis"
        assert "band Planungshorizont" in unbound["text"]
    finally:
        s.close()
        engine.dispose()


def test_p1_2_household_hash_field_only_when_differing_from_mandate_baseline():
    from services.mortality.horizon import mortality_table_snapshot_fields

    mandate, _ = _couple("1978-04-05")
    fields = mortality_table_snapshot_fields(mandate)
    assert fields["mortality_household"] == [[1976, "M"], [1978, "F"]]
    single = SimpleNamespace(**{**vars(mandate), "client": None})
    assert "mortality_household" not in mortality_table_snapshot_fields(single)


# --------------------------------------------------------------------- P1-3

FAN = {
    "time_axis": ["2026", "2027", "2028", "2029", "2030"],
    "p50": [100.0, 60.0, 10.0, -20.0, -50.0],
    "p25": [100.0, 40.0, -5.0, -40.0, -80.0],
    "p10": [100.0, 20.0, -30.0, -60.0, -90.0],
}


def test_p1_3_depletion_years_per_quantile_and_note():
    from core.depletion_display import fan_depletion_note, fan_depletion_points

    points = {p["key"]: p["year"] for p in fan_depletion_points(FAN)}
    # H-321 P2-2: Jahr der Achse (Spalte c = Stand Ende Jahr time_axis[0] + c - 1).
    assert points == {"p50": "2028", "p25": "2027", "p10": "2027"}
    note = fan_depletion_note(FAN)
    assert note.startswith(
        "Vermögen im Median aufgebraucht bis Ende 2028 (ungünstige Verläufe: P25 bis Ende 2027, P10 bis Ende 2027)."
    )
    assert "endet bei null" in note
    assert fan_depletion_note({**FAN, "p50": [1, 1, 1, 1, 1], "p25": [1] * 5, "p10": [1] * 5}) is None


def test_p1_3_pdf_fan_never_draws_below_the_plot_area():
    from reportlab.graphics.shapes import Group, Polygon, PolyLine

    from services.pdf.components.mc_paths_chart import build_mc_paths_drawing

    fan = {**FAN, "p5": [100.0, 10.0, -60.0, -90.0, -120.0], "p75": [100.0, 80.0, 50.0, 20.0, 5.0],
           "p90": [100.0, 90.0, 70.0, 40.0, 20.0], "p95": [100.0, 95.0, 80.0, 60.0, 30.0]}
    drawing = build_mc_paths_drawing(fan, [], currency="CHF")
    assert drawing is not None
    ys: list[float] = []

    def walk(node):
        for child in getattr(node, "contents", []):
            if isinstance(child, Group):
                walk(child)
            elif isinstance(child, (Polygon, PolyLine)):
                ys.extend(child.points[1::2])

    walk(drawing)
    # pad_bottom = 15 mm = Nulllinie; der Verzehr-Marker sitzt 0.5 pt auf der Achse.
    assert ys and min(ys) >= 15 * 2.834645669 - 0.51


def test_p1_3_app_sentence_matches_the_clamped_axis():
    source = (FRONTEND / "advisor-guidance.js").read_text(encoding="utf-8")
    assert "Werte unter null zeigen" not in source
    assert "Die Grafik endet bei null; danach Finanzierungslücke." in source
    from monolith_source import read_monolith_bundle

    bundle = read_monolith_bundle()
    axis = bundle[bundle.index("function _projAxisConfig"):][:1500]
    assert "Math.max(0" in axis


# --------------------------------------------------------------------- P1-4

def test_p1_4_key_metrics_carry_plan_solvency_and_new_label():
    from services.advisory_report import _bind_key_metric_plan_solvency

    payload = {"ausgangslage": {"key_metrics": {"zielerreichung_bps": 6700}},
               "goal_based_investing": {"plan_solvency": {"probability_bps": 200}}}
    _bind_key_metric_plan_solvency(payload)
    assert payload["ausgangslage"]["key_metrics"]["plan_solvency_bps"] == 200
    src = (Path(__file__).resolve().parents[1] / "services" / "pdf" / "documents" / "advisory_report.py").read_text(encoding="utf-8")
    assert "Erfolgs-Wkt. gesamt" not in src
    from monolith_source import read_monolith_bundle

    assert "Erfolgs-Wkt. gesamt" not in read_monolith_bundle()


# --------------------------------------------------------------------- P1-5

def test_p1_5_objective_and_fallback_in_customer_words():
    from config import objective_customer_text, reasoning_reports_variant_fallback, variant_fallback_sentence

    sentence = variant_fallback_sentence("min_volatility")
    assert sentence == (
        "Die gewählte Variante ‹möglichst geringe Schwankung› hat das Risiko gegenüber der "
        "Standard-Strategie nicht verringert; deshalb wird die Standard-Strategie empfohlen."
    )
    assert objective_customer_text("max_drawdown", fallback=True).endswith(variant_fallback_sentence("max_drawdown"))
    assert objective_customer_text("goal_shortfall", fallback=False) == "Optimierungsziel: Zielerreichung (Standard-Strategie)."
    assert reasoning_reports_variant_fallback([sentence]) is True
    assert reasoning_reports_variant_fallback(["Risikovariante: keine Verbesserung des Drawdowns ..."]) is True  # Altlauf
    assert reasoning_reports_variant_fallback(["anderes"]) is False


def test_p1_5_report_section_8_names_objective_from_stored_run():
    from services.advisory_report import _bind_strategy_objective, strategy_objective_text

    ta = SimpleNamespace(
        effective_constraints_json=json.dumps({"optimization_model_basis": {"objective": {"mode": "max_drawdown"}}}),
        optimizer_reasoning_json=json.dumps(["x", "Die gewählte Variante ‹möglichst geringer Wertrückgang› hat ..."]),
    )
    text = strategy_objective_text(ta)
    assert text.startswith("Optimierungsziel: möglichst geringer Wertrückgang. Die gewählte Variante")
    payload = {"asset_allocation": {"soll_ausgeblendet": False}}
    _bind_strategy_objective(payload, ta)
    assert payload["asset_allocation"]["strategy_objective_text"] == text
    stale = {"asset_allocation": {"soll_ausgeblendet": True}}
    _bind_strategy_objective(stale, ta)
    assert stale["asset_allocation"]["strategy_objective_text"] is None


def test_p1_5_pdf_section_8_renders_the_objective_text():
    from services.pdf.components.advisory_palette import make_advisory_styles
    from services.pdf.documents.advisory_report import _build_asset_allocation_flowables

    text = "Optimierungsziel: möglichst geringe Schwankung. Die gewählte Variante ‹möglichst geringe Schwankung› hat ..."
    flow = _build_asset_allocation_flowables(
        {"items": [], "anmerkungen": "", "strategy_objective_text": text}, make_advisory_styles(),
    )
    assert any(text[:40] in getattr(f, "text", "") for f in flow)


# --------------------------------------------------------------------- P2

def _four_goals():
    sf = lambda amt: {"evaluation_status": "evaluated", "shortfall_p25_rappen": amt, "currency": "CHF"}  # noqa: E731
    return [
        dict(goal_id="a", label="Eigenmittel Ferienhaus 2028", goal_type="Einmalige_Ausgabe", hardness="hart",
             target_date="2028-09-30", target_amount_rappen=60_000_000, status="erreichbar",
             probability_bps=9_990, goal_shortfall=sf(0)),
        dict(goal_id="b", label="Familienvermögen 2035", goal_type="Vermögensziel", hardness="primär",
             target_date="2035-12-31", target_amount_rappen=850_000_000, target_value_mode="real",
             status="nicht_erreichbar", probability_bps=600, goal_shortfall=sf(348_185_300)),
        dict(goal_id="c", label="Einkommensbrücke Pension", goal_type="Pensionsausgabe", hardness="primär",
             target_date="2042-12-31", target_amount_rappen=18_000_000, target_value_mode="real",
             status="erreichbar", probability_bps=9_800,
             goal_shortfall={**sf(0), "reference_kind": "payment_stream_total_nominal"}),
        dict(goal_id="d", label="Mindestrendite Beratungsvermögen", goal_type="Renditeziel", hardness="opportunistisch",
             target_date="2035-12-31", target_amount_rappen=0, target_return_bps=450, status="nicht_erreichbar",
             probability_bps=3_200,
             goal_shortfall={"evaluation_status": "not_evaluated", "not_evaluated_reason": "no_amount_target"}),
    ]


def _lines(paragraph, width):
    paragraph.wrap(width, 10_000)
    bl = paragraph.blPara
    if bl.kind == 0:
        return [" ".join(x[1]) for x in bl.lines]
    return ["".join(getattr(f, "text", "") for f in line.words) for line in bl.lines]


def test_p2_1_goal_table_never_breaks_inside_a_word_or_amount():
    from reportlab.platypus import Paragraph, Table

    from services.pdf.components.advisory_palette import make_advisory_styles
    from services.pdf.documents.advisory_report import _goals_table

    table = _goals_table(_four_goals(), make_advisory_styles())
    pad = table._cellStyles[1][0].leftPadding + table._cellStyles[1][0].rightPadding

    def paragraphs(cell):
        if isinstance(cell, list):
            for c in cell:
                yield from paragraphs(c)
        elif isinstance(cell, Table):
            for row in cell._cellvalues:
                for c in row:
                    yield from paragraphs(c)
        elif isinstance(cell, Paragraph):
            yield cell

    for row in table._cellvalues:
        for c, cell in enumerate(row):
            inner = 12.0 if isinstance(cell, Table) else 0.0
            for p in paragraphs(cell):
                # Kein Wort/Betrag ueber zwei Zeilen: Zeilen wieder verbunden = Woerter.
                words = p.getPlainText().split(" ")
                lines = _lines(p, table._colWidths[c] - pad - inner)
                assert " ".join(lines).split(" ") == words, (c, lines)


def test_p2_2_tight_heading_fits_several_goals():
    from services.goal_failure_causes import TIGHT_GOAL_SECTION_TITLE

    assert TIGHT_GOAL_SECTION_TITLE == "Warum Ziele knapp oder nicht erreichbar sind"


def test_p2_3_horizon_reasoning_has_umlauts():
    from services.mortality.horizon import mortality_planning_horizon_note

    mandate, client = _couple("1978-04-05")
    note = mortality_planning_horizon_note(mandate, reference_year=2026, client=client) or ""
    assert "Mortalitäts-Horizont" in note and "oe" not in note.replace("Poe", "")
    from services.foundation_example import _upsert_foundation_example_case  # noqa: F401
    src = (Path(__file__).resolve().parents[1] / "services" / "foundation_example.py").read_text(encoding="utf-8")
    assert "Familienvermoegen" not in src and "Einkommensbruecke" not in src


def test_p2_4_horizon_sentence_names_calendar_years(monkeypatch):
    import services.portfolio_engine_mc_simulation as sim
    from services.valuation_clock import bound_valuation_date
    import datetime

    with bound_valuation_date(datetime.date(2026, 12, 25)):
        out = sim._simulation_horizon_derivation([], None, fixed_years=49)
    assert out["sentence"].startswith("Prognosehorizont bis Ende 2074 (49 Kalenderjahre 2026–2074)")


@pytest.mark.parametrize("bps,text", [(9_950, "> 99 %"), (9_999, "> 99 %"), (10_000, "100 %"),
                                      (50, "< 1 %"), (1, "< 1 %"), (0, "0 %"), (51, "1 %"), (6_700, "67 %")])
def test_p2_5_probability_never_rounds_to_certainty(bps, text):
    from core.presentation_rounding import format_bps_as_probability

    assert format_bps_as_probability(bps) == text


def test_p2_5_report_bps_keep_near_certainty_off_100():
    from services.advisory_report import _probability_bps

    assert [_probability_bps(p) for p in (1.0, 0.99996, 0.0, 0.00004, 0.5)] == [10000, 9999, 0, 1, 5000]


def test_p2_5_probability_bounds_in_app_formatter():
    import shutil
    import subprocess

    if shutil.which("node") is None:
        pytest.skip("node fehlt")
    script = (
        f"var R=require({json.dumps(str(FRONTEND / 'presentation-rounding.js'))});"
        "console.log(JSON.stringify([99.5,100,0.5,0,73.5].map(function(v){return R.formatProbabilityPct(v,{typography:'plain'});})));"
    )
    proc = subprocess.run(["node", "-e", script], capture_output=True, text=True, encoding="utf-8")
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout) == ["> 99 %", "100 %", "< 1 %", "0 %", "74 %"]


def test_p2_7_ist_path_rule_in_customer_text():
    from services.pdf.components.sollist_vergleich import IST_PATH_METHOD_NOTE, make_sollist_kennzahlen_table

    flow = make_sollist_kennzahlen_table(
        target_median_end_rappen=1, target_p90_end_rappen=1, target_p10_end_rappen=1,
        current_median_end_rappen=1, current_p90_end_rappen=1, current_p10_end_rappen=1,
        target_cagr_bps=100, current_cagr_bps=100, target_volatility_1y_bps=100, current_volatility_1y_bps=100,
    )
    assert "Zuflüsse werden der Liquidität gutgeschrieben" in IST_PATH_METHOD_NOTE
    assert any("Zuflüsse werden der" in p.getPlainText() for p in flow[1:])


def test_p2_8_single_person_method_key():
    from services.mortality.horizon import planning_horizon_basis

    single = SimpleNamespace(client=None, client_birth_year=1976, client_sex="M", life_expectancy_year=None,
                             jurisdiction="CH", use_mortality_simulation=1, valuation_date=None)
    basis = planning_horizon_basis(single, reference_year=2026)
    assert basis["method"] == "quantile_single_person"


def test_p2_10_mortality_validation_reads_the_client_person():
    from services.mandate_model_inputs import validate_mortality_model_inputs

    mandate, _ = _couple("1978-04-05")
    mandate.client_birth_year = None
    mandate.client_sex = None
    validate_mortality_model_inputs(mandate, reference_year=2026)  # vorher: MandateModelInputError


def test_mindestrendite_shows_target_return_and_no_shortfall_contradiction():
    from core.goal_metric_contract import goal_shortfall_cell_text
    from services.pdf.documents.advisory_report import _goal_target_cell

    goal = _four_goals()[3]
    assert _goal_target_cell(goal, "CHF") == "4.50\xa0%\xa0p.a."
    assert goal_shortfall_cell_text(goal["goal_shortfall"], lambda r, c: "x") == "entfällt (kein Betrag)"
