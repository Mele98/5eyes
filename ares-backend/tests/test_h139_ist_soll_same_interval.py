"""H139 (Codex H-305, Auflage zu #1139 / H300-01): IST und SOLL im gleichen Intervall.

Befund: Seit H300-01 laeuft die IST-Kurve der Vermoegensentwicklung im ersten
Jahr nur ab Bewertungsstichtag (Dezember: 1 Restmonat). Die Engine rechnet fuer
IST *und* SOLL (Pfadsimulation, Monte Carlo, PDF) ein volles erstes Modelljahr.
Codex-Beispiel: CHF 100'000 zu 6 % -> ca. CHF 487 fuer einen Modellmonat gegen
CHF 6'000 fuer zwoelf. Wo IST und SOLL nebeneinander stehen, darf nicht die eine
Seite einen Monat und die andere zwoelf Monate rechnen.

Entscheid: Die Engine bleibt unveraendert (Allokation und Engine-Ausgabe
bitgleich; eine anteilige SOLL-Erstjahresrendite waere eine neue Engine-Version
und wuerde die 1-Jahres-Risikokennzahlen der MC verfaelschen). Jede IST-Reihe,
die neben SOLL steht (Asset Allocation: gestrichelte IST-Linie, IST-Grafik des
Vergleichs), rechnet im Intervall der Engine. Die IST-only-Ansicht der
Vermoegensentwicklung bleibt ab Stichtag anteilig und benennt beide Intervalle.

Vertraege:
1. Orakel Stichtag 01.12.: 1 Restmonat; IST-only 100'000 zu 6 % -> +486.76 CHF.
2. IST-Seite des Vergleichs = Engine: beide +6'000 CHF im ersten Jahr, auch am 01.12.
3. Beratungsvermoegen (IST-Seite des Vergleichs) nie anteilig, Gesamtvermoegen
   (IST-only) anteilig.
4. Die Hinweise benennen beide Intervalle; ohne Anteiligkeit kein Zusatz.
5. Kein Pfad mischt eine anteilige IST-Reihe mit einer SOLL-Differenz.
"""
from __future__ import annotations

from datetime import date
from pathlib import Path

from services.cashflow_timeline import valuation_year_months
from services.valuation_clock import bound_valuation_date
from tests.livetest_monolith_js import extract_function, html, run_js

FRONTEND = Path(__file__).resolve().parents[2] / "ares-desktop" / "frontend"
START_RAPPEN = 10_000_000  # CHF 100'000
RATE_BPS = 600  # 6 %
STICHTAG = date(2026, 12, 1)

_PRELUDE = (
    "function projectionYearLabels(r,y,l){return l;}"
    "function projectionSeriesCagrBps(){return 0;}"
)


def _engine_first_step(start_year: int) -> int:
    """Echte Engine-Funktion (deterministischer Pfad fuer IST *und* SOLL)."""
    from services.portfolio_engine import BUCKET_FIELDS
    from services.portfolio_engine_mc_simulation import _simulate_bucket_path

    zero = dict.fromkeys(BUCKET_FIELDS, 0)
    targets = {**zero, "equities": 10000}
    totals, _events = _simulate_bucket_path(
        start_values={**zero, "equities": START_RAPPEN},
        returns_by_asset={**zero, "equities": RATE_BPS},
        cashflow_series_rappen=[0],
        targets=targets, minimums=zero, maximums=dict.fromkeys(BUCKET_FIELDS, 10000),
        start_year=start_year, rebalance_mode="calendar",
    )
    return totals[1] - totals[0]


def _baseline_first_step(months_js: str) -> int:
    scenario = f"""
      var rows=[{{recurringNetRappen:0,capitalNetRappen:0,netCashflowRappen:0}}];
      var p=buildBaselineProjectionFromComponentSeries({START_RAPPEN},rows,{RATE_BPS},['2026','2027'],{{firstYearMonths:{months_js}}});
      return p.seriesRappen[1]-p.seriesRappen[0];
    """
    return run_js(["buildBaselineProjectionFromComponentSeries"], scenario, prelude=_PRELUDE)


def _comparison_ist_first_step() -> int:
    """Echte buildCurrentBaselineProjection (IST-Linie neben SOLL) bei Stichtag 01.12."""
    prelude = _PRELUDE + """
      function activeClientCashflowProjection(){return {start_year:2026,first_year_months:1,valuation_date:'2026-12-01'};}
      function projectionHorizonYears(){return 1;}
      function resultCashflowProjectionComponentSeries(){return [{recurringNetRappen:0,capitalNetRappen:0,netCashflowRappen:0}];}
      function simulationPayload(){return null;}
      function currentMixExpectedReturnBps(){return 600;}
      function currentRecurringNetCashflowRappen(){return 0;}
      function currentCapitalNetCashflowRappen(){return 0;}
      function currentAnnualNetCashflowRappen(){return 0;}
      function appCurrency(){return 'CHF';}
      function sameCcy(a){return a;}
      function cashflowSummaryCurrency(){return 'CHF';}
    """
    scenario = f"""
      var p=buildCurrentBaselineProjection({{advisory_wealth_rappen:{START_RAPPEN}}},1,['2026','2027']);
      return p.seriesRappen[1]-p.seriesRappen[0];
    """
    return run_js(
        ["buildCurrentBaselineProjection", "istBaselineWithGoalOutflows", "buildBaselineProjectionFromComponentSeries"],
        scenario, prelude=prelude,
    )


def test_oracle_stichtag_first_december_is_one_model_month():
    with bound_valuation_date(STICHTAG):
        assert valuation_year_months(2026) == 1
        assert valuation_year_months(2027) == 12  # anderes Startjahr: volles Jahr
    # IST-only (Vermoegensentwicklung): (1.06)^(1/12) auf CHF 100'000 = +486.76 CHF.
    expected = round(START_RAPPEN * (1.06 ** (1 / 12))) - START_RAPPEN
    assert expected == 48_676
    assert _baseline_first_step("1") == expected


def test_comparison_ist_uses_the_engine_interval_on_the_first_of_december():
    """IST neben SOLL: dieselbe Formel wie die Engine, beide CHF 6'000 -- nicht 487 gegen 6'000."""
    with bound_valuation_date(STICHTAG):
        engine = _engine_first_step(2026)
    assert engine == 600_000
    assert _comparison_ist_first_step() == engine
    assert _baseline_first_step("12") == engine


def test_advisory_scope_is_never_prorated_total_scope_is():
    scenario = """
      var labels=['2026','2027'];
      return [istFirstYearMonths(labels,'total'),istFirstYearMonths(labels,'advisory'),istFirstYearMonths(['2027','2028'],'total')];
    """
    prelude = "function activeClientCashflowProjection(){return {start_year:2026,first_year_months:1};}"
    assert run_js(["istFirstYearMonths"], scenario, prelude=prelude) == [1, 12, 12]
    # Die Beratungsvermoegens-Reihe des Vergleichs reicht den Scope durch.
    body = extract_function(html(), "buildCurrentWealthProjection")
    assert "firstYearMonths:istFirstYearMonths(labels,scope)" in body
    for fn in ("refreshBaselineChartFromClientData", "refreshBaselineChartFromClientDataForced"):
        assert "buildCurrentWealthProjection('advisory'" in extract_function(html(), fn), fn


def _note(projection_js: str) -> str:
    prelude = (
        "function activeClientCashflowProjection(){return " + projection_js + ";}"
        "function istProjectionBasisUnavailableReason(){return '';}"
    )
    scenario = """
      renderCurrentWealthOnlyProjectionSummary({labels:['2026','2027','2082'],projectedRappen:1,expectedReturnBps:91,currency:'CHF'});
      return document.getElementById('ub-projection-note').textContent;
    """
    return run_js(["renderCurrentWealthOnlyProjectionSummary", "projectionEndOfYearText"], scenario, prelude=prelude)


def test_notes_name_both_intervals():
    text = _note("{valuation_date:'2026-12-01',first_year_months:1}")
    assert "ab Stand 01.12.2026 (erstes Jahr anteilig: 1 von 12 Monaten)" in text
    assert "dort rechnen beide Seiten auch das erste Jahr mit voller Jahresrendite" in text
    full = _note("{valuation_date:'2026-01-01',first_year_months:12}")
    assert "ab Stand 01.01.2026 aus heutigem Mix" in full
    assert "anteilig" not in full and "voller Jahresrendite" not in full
    assert "mit dieser Ausgangslage verglichen" not in text + full  # alte, irrefuehrende Gleichsetzung
    page = (FRONTEND / "ares.html").read_text(encoding="utf-8")
    assert "Gleiche Achsen und Jahre wie Soll; beide Seiten auch im ersten Jahr mit voller Jahresrendite." in page


def test_no_path_mixes_prorated_ist_with_a_soll_difference():
    src = html()
    assert "function buildImprovedTotalProjectionFromStrategy(" not in src
    assert "{firstYearMonths:12}" in extract_function(src, "buildCurrentBaselineProjection")
