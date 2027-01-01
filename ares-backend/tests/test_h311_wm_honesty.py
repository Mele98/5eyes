"""H-311 (Pruefer wmstd, 24.12.2026): jede Kundenaussage sagt genau, was
gerechnet wird. Keine neue Rechenmethode, keine Zahl aendert sich.

WM-01 Glossar/Methodentext zur Verteilungsform folgt den CMA-Tail-Momenten.
WM-02 kein «Emittentenklumpen»/«Einzelemittent», wo kein Emittent geprueft wird.
WM-03 Stress-Zeitraeume 2000-02/2008/2022 = Kalenderjahre (Rechenbasis).
WM-09 Backtest-Hinweis: Rueckschau, keine Transaktions-/Rebalancingkosten, keine Steuern.
WM-13 Kostenausweis nennt, was enthalten und was nicht erfasst ist.
WM-17 Faecher nominal, Zielwerte mit Wertbasis.
WM-18 Sortino/IR/Calmar «nicht messbar» (None mit Grund) statt 0.
WM-19 Erfolgswahrscheinlichkeit in ganzen Prozent (nur Anzeige).
WM-21 Glossar Max. Drawdown: Median, nicht Erwartungswert.
"""
from __future__ import annotations

import re
from datetime import date
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

import pytest

BACKEND = Path(__file__).resolve().parents[1]
REPO = BACKEND.parent
FRONTEND = REPO / "ares-desktop" / "frontend"
REPORTING = FRONTEND / "reporting" / "src"

_OLD_TAIL_CLAIM = "häufigeren Extremverlusten als eine Normalverteilung"
_BUCKETS = ("equities", "bonds", "real_estate", "alternatives")


def _cma(**moments):
    fields = {}
    for b in _BUCKETS:
        fields[f"{b}_skewness_bps"] = None
        fields[f"{b}_excess_kurt_bps"] = None
    fields.update(moments)
    return SimpleNamespace(**fields)


def _flat(text: str) -> str:
    return re.sub(r"\s+", " ", text)


# ---------------------------------------------------------------- WM-01

@pytest.mark.parametrize("cma, applied, expected", [
    (None, True, "unknown"),
    (_cma(), True, "lognormal"),                       # nie geschaetzt (NULL)
    (_cma(**{f"{b}_skewness_bps": 0 for b in _BUCKETS}), True, "lognormal"),  # explizit 0
    (_cma(equities_skewness_bps=-5000), False, "lognormal"),  # Tail-Modell aus
    (_cma(**{f"{b}_excess_kurt_bps": 10000 for b in _BUCKETS}), True, "tail"),
    (_cma(equities_skewness_bps=-5000), True, "partial"),
    (_cma(equities_skewness_bps=-5000), None, "unknown"),
])
def test_wm01_tail_state_follows_what_is_computed(cma, applied, expected):
    from services.return_moments import tail_distribution_state

    assert tail_distribution_state(cma, tail_applied=applied) == expected


def _std_text(state):
    from services.pdf.components.static_texts import kennzahlen_definitions

    return dict(kennzahlen_definitions(tail_state=state))["Standardabweichung"]


def test_wm01_glossary_lognormal_says_lognormal_and_drops_fat_tail_claim():
    text = _flat(_std_text("lognormal"))
    assert "lognormale Renditen ohne zusätzliche Schiefe und ohne Fat Tails" in text
    assert "Extremverluste können deshalb unterschätzt sein" in text
    assert _OLD_TAIL_CLAIM not in text


def test_wm01_glossary_keeps_todays_sentence_only_with_tail_moments():
    assert _OLD_TAIL_CLAIM in _flat(_std_text("tail"))
    for state in ("lognormal", "partial", "unknown", None):
        assert _OLD_TAIL_CLAIM not in _flat(_std_text(state)), state


def test_wm01_glossary_default_list_makes_no_fat_tail_claim():
    from services.pdf.components.static_texts import KENNZAHLEN_DEFINITIONS

    assert _OLD_TAIL_CLAIM not in _flat(dict(KENNZAHLEN_DEFINITIONS)["Standardabweichung"])


def test_wm01_router_reads_tail_flag_from_model_basis():
    from routers.pdf_reports import _tail_distribution_state as _router_state
    from services.portfolio_engine import tail_distribution_state

    def _tail_distribution_state(cma, payload):
        return _router_state(cma, payload, tail_distribution_state)

    moments = _cma(**{f"{b}_skewness_bps": -3000 for b in _BUCKETS})
    cf = {"monte_carlo": {"model_basis": {"tail_model": "bounded_cornish_fisher_moment_calibrated_v2"}}}
    off = {"monte_carlo": {"model_basis": {"tail_model": "lognormal_arithmetic_moments_v2"}}}
    assert _tail_distribution_state(moments, cf) == "tail"
    assert _tail_distribution_state(moments, off) == "lognormal"
    assert _tail_distribution_state(_cma(), cf) == "lognormal"
    assert _tail_distribution_state(moments, {}) == "unknown"


def test_wm01_method_sentence_without_moments_is_lognormal():
    from services.portfolio_engine_mc_simulation import (
        path_simulation_method_sentence,
        path_simulation_projection_sentence,
    )

    for fn in (path_simulation_method_sentence, path_simulation_projection_sentence):
        plain = fn({}, _cma())
        assert "ohne zusätzliche Schiefe und ohne Fat Tails" in plain
        assert "Cornish-Fisher-Korrektur für" not in plain
        with_tail = fn({}, _cma(**{f"{b}_excess_kurt_bps": 5000 for b in _BUCKETS}))
        assert "Cornish-Fisher-Korrektur für Schiefe und Wölbung" in with_tail


def _ctx():
    from services.pdf.base import PDFContext

    return PDFContext(
        mandate_name="Hans Muster", advisor_name="Anna Berater", advisor_org="Muster AG",
        report_date=date(2026, 12, 24), audit_hash="abc123def456789012345678", locale="de-CH",
    )


def _pdf_text(pdf: bytes) -> str:
    from pypdf import PdfReader

    return _flat(" ".join(page.extract_text() or "" for page in PdfReader(BytesIO(pdf)).pages))


@pytest.mark.parametrize("state, present, absent", [
    ("lognormal", "lognormale Renditen ohne zusätzliche Schiefe", _OLD_TAIL_CLAIM),
    ("tail", _OLD_TAIL_CLAIM, "lognormale Renditen ohne zusätzliche Schiefe"),
])
def test_wm01_anlagestrategie_pdf_prints_state_text(state, present, absent):
    from services.pdf.base import AnlagestrategieData
    from services.pdf.reportlab_renderer import ReportLabRenderer

    data = AnlagestrategieData(
        target_allocation_bps={"equities": 5000, "bonds": 4000, "real_estate": 0,
                               "alternatives": 0, "liquidity": 1000},
        cma_expected_return_bps=400, cma_expected_vol_bps=900, horizon_years=10,
        tail_distribution_state=state,
    )
    text = _pdf_text(ReportLabRenderer().render_anlagestrategie(_ctx(), data))
    assert present in text
    assert absent not in text


# ---------------------------------------------------------------- WM-21

def test_wm21_max_drawdown_glossary_says_median():
    from services.pdf.components.static_texts import KENNZAHLEN_DEFINITIONS

    text = _flat(dict(KENNZAHLEN_DEFINITIONS)["Max. Drawdown"])
    assert "erwarteten grössten" not in text
    assert "Median des grössten simulierten Verlusts" in text


# ---------------------------------------------------------------- WM-02

def test_wm02_depotcheck_promise_names_only_what_is_checked():
    from services.advisory_report import _build_pruefpunkte

    block = next(b for b in _build_pruefpunkte()["bloecke"] if b["key"] == "konzentrationsrisiken")
    text = block["beschreibung"]
    assert "Emittentenklumpen" not in text
    assert "Herfindahl-Index" in text
    assert "Emittenten über mehrere Produkte hinweg werden nicht geprüft" in text


def test_wm02_no_issuer_claims_in_customer_or_advisor_texts():
    pattern = re.compile(r"Emittentenklumpen|Einzelemittent|Unbekannter Emittent|'Emittent ≤")
    offenders = []
    roots = [BACKEND / "services", BACKEND / "routers", BACKEND / "core"]
    files = [p for r in roots for p in r.rglob("*.py")]
    files += [p for p in FRONTEND.glob("*.js")]
    files += [p for p in REPORTING.rglob("*.tsx") if ".test." not in p.name]
    for path in files:
        if "node_modules" in path.parts or "vendor" in path.parts:
            continue
        if pattern.search(path.read_text(encoding="utf-8", errors="ignore")):
            offenders.append(str(path.relative_to(REPO)))
    from tests.monolith_source import read_monolith_bundle

    if pattern.search(read_monolith_bundle()):
        offenders.append("ares-desktop/frontend/ares.html (Bundle)")
    assert offenders == []


# ---------------------------------------------------------------- WM-03

def test_wm03_stress_periods_name_calendar_years_numbers_unchanged():
    from core.stress_catalog import STRESS_CATALOG
    from services.backtest_stress import _compute_scenario_path, stress_catalog_hash

    class _Fx:  # Referenzwaehrung USD: Katalogwerte ohne Umrechnung
        reference_currency = "USD"

        def ratio(self, *_a):
            return 1.0

    weights = {"equities": 6000, "bonds": 3000, "liquidity": 1000}
    by_id = {sc["id"]: sc for sc in STRESS_CATALOG}
    expected = {
        "dotcom_2000_2002": "Kalenderjahre 2000–2002",
        "global_financial_crisis_2008": "Kalenderjahre 2008–2009",
        "bonds_crash_2022": "Kalenderjahr 2022",
    }
    for sid, prefix in expected.items():
        out = _compute_scenario_path(by_id[sid], weights, _Fx())
        assert out["period"].startswith(prefix), out["period"]
        assert "nicht erfasst" in out["period"]
        assert "Monate" not in out["period"]
    # Covid (bis zum Tiefpunkt) und 1973/74 (Kalenderjahre) unveraendert.
    assert _compute_scenario_path(by_id["covid_2020"], weights, _Fx())["period"] == by_id["covid_2020"]["period"]
    # Zahlen (H-317, belegte Werte): GFC 2008 = 0.6*-40.71% + 0.3*5.24% + 0.1*1.58% = -22.70 %
    gfc = _compute_scenario_path(by_id["global_financial_crisis_2008"], weights, _Fx())
    assert gfc["annual_breakdown"][0]["return_bps"] == -2270
    # Hash -- siehe auch test_core_evidence_golden_hashes.
    # Integration 3d: Stand #1158 (Covid-Etikett), #1162 aendert ihn nicht; vorher ff21ca82...
    # H-317: bewusst neu (belegte Werte, proxy/source je Zelle); vorher 6a521179... (#1158).
    # Codex C-H333-03: 1973 Liquiditaet «assumption»; vorher 30a38a9b...
    assert stress_catalog_hash() == "a91da739e780ae9345cb24e34ea9ae0217fbe08e41f7c523faafcfc8dc402816"


def test_wm03_optimizer_stress_panel_uses_same_period():
    from services.optimizer.stress_scenarios import _catalog_meta

    assert _catalog_meta("global_financial_crisis_2008")["period"].startswith("Kalenderjahre 2008–2009")


# ---------------------------------------------------------------- WM-09

def test_wm09_backtest_notices_name_hindsight_costs_and_taxes():
    from core.customer_terms import NOTICE_KEYS, required_notices

    notices = required_notices(currency="CHF", resolution_used="annual")
    assert [n["key"] for n in notices] == list(NOTICE_KEYS)
    text = {n["key"]: n["text"] for n in notices}["method_limits"]
    assert "rückwirkend" in text
    assert "Transaktions- und Rebalancingkosten sind nicht abgezogen" in text
    assert "Steuern des Anlegers sind nicht berücksichtigt" in text


# ---------------------------------------------------------------- WM-13

def _cost_payload():
    return {
        "currency": "CHF", "advisory_wealth_rappen": 100_000_000,
        "cost_items": [], "totals": {"one_time_rappen": 0, "annual_rappen": 0, "first_year_rappen": 0},
        "warnings": [],
    }


def _plain_texts(flowables) -> str:
    from reportlab.platypus import KeepTogether, Paragraph, Table

    out = []
    for f in flowables:
        if isinstance(f, Paragraph):
            out.append(f.getPlainText())
        elif isinstance(f, KeepTogether):
            out.append(_plain_texts(f._content))
        elif isinstance(f, Table):
            out.append(_plain_texts([c for row in f._cellvalues for c in row]))
        elif isinstance(f, (list, tuple)):
            out.append(_plain_texts(f))
    return " ".join(out)


def test_wm13_cost_pdf_names_included_and_not_captured_kinds():
    from services.pdf.components.kostenausweis import build_kostenausweis_flowables
    from services.pdf.components.advisory_palette import make_advisory_styles

    flow = build_kostenausweis_flowables(_cost_payload(), make_advisory_styles())
    texts = _plain_texts(flow)
    assert "Umfang des Ausweises." in texts
    for kind in ("Ausgabe- und Rücknahmekommissionen", "Ausstiegs- und Saldierungskosten",
                 "Performance Fees", "produktinterne Transaktionskosten ausserhalb der TER",
                 "Rebalancings"):
        assert kind in texts, kind


def test_wm13_reporting_and_desktop_name_the_scope():
    from core.customer_terms import COST_SCOPE_INCLUDED_NO_ORIGIN as COST_SCOPE_INCLUDED  # fee6d
    from services.pdf.components.kostenausweis import COST_SCOPE_NOT_CAPTURED

    tsx = (REPORTING / "pages" / "Kostenausweis.tsx").read_text(encoding="utf-8")
    assert f"'{COST_SCOPE_INCLUDED}'" in tsx
    assert f"'{COST_SCOPE_NOT_CAPTURED}'" in tsx
    assert "{data.scope_included || COST_SCOPE_INCLUDED} {COST_SCOPE_NOT_CAPTURED}" in tsx  # fee6d: Serversatz
    from tests.monolith_source import read_monolith_bundle

    html = read_monolith_bundle()
    assert "Nicht erfasst: Ausgabe-, Rücknahme-, Ausstiegskosten, Performance Fees" in html


# ---------------------------------------------------------------- WM-17

def test_wm17_fan_is_labelled_nominal_in_pdf_and_reporting():
    from services.pdf.components.mc_paths_chart import fan_value_basis_note

    assert fan_value_basis_note("CHF") == "Werte nominal in CHF des jeweiligen Jahres (nicht teuerungsbereinigt)."
    tsx = (REPORTING / "components" / "MonteCarloPathsChart.tsx").read_text(encoding="utf-8")
    assert "`Werte nominal${unit} des jeweiligen Jahres (nicht teuerungsbereinigt).`" in tsx
    assert "fanValueBasisNote(currency)" in tsx


def test_wm17_goal_target_carries_value_mode():
    from services.advisory_report import _goal_value_mode
    from core.customer_terms import entered_amount_text
    from core.presentation_rounding import goal_value_formatters

    def _goal_target_text(goal, currency):  # zielwk2: eine Quelle (core.customer_terms)
        amount = goal_value_formatters(currency)[0]
        return entered_amount_text(goal["target_amount_rappen"], goal["target_value_mode"], amount=amount) or amount(0)

    assert _goal_value_mode(SimpleNamespace(value_mode="real")) == "real"
    assert _goal_value_mode(SimpleNamespace(value_mode=None)) == "nominal"
    assert _goal_value_mode(None) is None
    real = _goal_target_text({"target_amount_rappen": 6_000_000, "target_value_mode": "real"}, "CHF")
    assert real.endswith(" real") and "60'000" in real
    nominal = _goal_target_text({"target_amount_rappen": 6_000_000, "target_value_mode": "nominal"}, "CHF")
    assert nominal.endswith("60'000")  # nominal = Regel, Hinweis beim Faecher
    assert _goal_target_text({"target_amount_rappen": 0, "target_value_mode": "real"}, "CHF").endswith("0")


# ---------------------------------------------------------------- WM-18

def test_wm18_expected_metrics_ir_not_measurable_instead_of_sharpe_copy():
    from services.risk_metrics_kpi import compute_extended_risk_metrics

    out = compute_extended_risk_metrics(return_bps=500, vol_bps=1000, risk_free_bps=100)
    assert out["information_ratio_x100"] is None
    assert "nicht messbar" in out["extended_risk_metrics_reasons"]["information_ratio_x100"]
    zero = compute_extended_risk_metrics(return_bps=500, vol_bps=0, risk_free_bps=100)
    assert zero["sortino_ratio_x100"] is None and zero["calmar_ratio_x100"] is None


# ---------------------------------------------------------------- WM-19

def test_wm19_success_probability_whole_percent_display_only():
    from services.pdf.components.goal_achievability import _prob_cell

    assert _prob_cell(0.764).replace(" ", " ").replace("\xa0", " ") in ("76 %", "76%")
    assert _prob_cell(0.746).replace(" ", " ").replace("\xa0", " ") in ("75 %", "75%")
    src = (BACKEND / "services" / "pdf" / "documents" / "advisory_report.py").read_text(encoding="utf-8")
    # H-318c P2-5: ganze Prozent ueber format_bps_as_probability (wie
    # format_bps_as_pct mit decimals=0, aber nie «100 %»/«0 %» bei 9950..9999
    # bzw. 1..50 bps).
    assert 'format_bps_as_probability(g.get("probability_bps"))' in src
    assert 'format_bps_as_probability(metrics.get("zielerreichung_bps"))' in src
    goals = (REPORTING / "pages" / "Goals.tsx").read_text(encoding="utf-8")
    assert "formatBpsAsProbability(g.probability_bps)" in goals
    from core.presentation_rounding import format_bps_as_probability

    assert format_bps_as_probability(7640).replace("\xa0", " ") == "76 %"
    assert format_bps_as_probability(7460).replace("\xa0", " ") == "75 %"



# ---------------------------------------------------------------------------
# Trockenlauf 3d: Korrelations-Quelle als Klartext, Maschinenfeld bleibt
# ---------------------------------------------------------------------------


def test_correlation_source_note_is_plain_text_machine_field_kept():
    from types import SimpleNamespace

    from services.methodology_audit import _build_correlation_disclosure

    disclosure = _build_correlation_disclosure(
        SimpleNamespace(jurisdiction="CH", correlation_matrix_json=None)
    )
    policy = disclosure["bucket_correlation"]["policy"]
    assert policy["source"] == "default:swiss_market_correlation_v1"
    text = " ".join(disclosure["notes"])
    assert "Standard-Korrelationsannahme Schweizer Markt (Vorlagewerte)" in text
    for raw in ("default:", "swiss_market_correlation", "ch_bucket_correlation_default", "Default-Policy"):
        assert raw not in text, raw
