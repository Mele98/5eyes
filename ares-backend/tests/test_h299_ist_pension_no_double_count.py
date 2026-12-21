"""H-299 (Owner-Frage Q9, Dario): die IST-Projektion zaehlte externe Vorsorge doppelt.

Befund: ``wealthProjectionInputs`` legte eine externe Vorsorge-Position (3a-Konto,
"Anderes Vermögen") in denselben Verzehrtopf wie Konto und Depot. Im Bezugsjahr
liefert die Cashflow-Projektion (Ledger ``pension_transfers``) den Netto-Bezug
zusaetzlich als Zufluss -- die Position selbst blieb aber im Topf. Ergebnis fuer
Dario (3a CHF 35'000, Bezug 2063, netto CHF 31'500): Ende 2081 CHF 37'478 zu viel.
Ausserdem wuchs das 3a mit dem Mischsatz des ganzen Topfs statt mit seinem
eigenen Fortschreibungssatz (Konto 0 %).

Erwartung (wie die Engine, ``_pension_series``): die Vorsorge laeuft als eigene,
gebundene Serie mit ihrem Satz bis einschliesslich Bezugsjahr und faellt danach
weg; nur der Netto-Bezug kommt ins freie Vermoegen.

Verhaltenstest mit den echten Monolith-Funktionen: Szenario mit 3a minus
Szenario ohne 3a (gleicher Netto-Bezug als Zufluss) = genau der gebundene Wert
bis zum Bezugsjahr, danach 0.
"""
from __future__ import annotations

import json

from tests.livetest_monolith_js import run_js

START = 2026
PAYOUT_YEAR = 2063
YEARS = 56
OFFSET = PAYOUT_YEAR - START  # 37
PENSION = 35_000 * 100
NET_PAYOUT = 31_500 * 100

NEEDED = (
    "wealthProjectionInputs", "mortgageLiabilityAndPledgedSeriesRappen", "buildCurrentWealthProjection",
    "projectionHorizonYears", "projectionYearLabels", "buildBaselineProjectionFromComponentSeries",
    "wealthScopePositions", "activeClientWealthPositions", "clientScopedItems", "clientScopedSummary",
    "clientScopedProjection", "activeClientCashflowSummary", "activeClientCashflowProjection",
    "summaryRecurringNetCashflowRappen", "summaryCapitalNetCashflowRappen", "summaryTotalNetCashflowRappen",
    "isExternalPensionPosition", "pensionProjectionRateBps", "inferPositionBucketMixBps",
    "currentCashflowProjectionComponentSeries", "cashflowProjectionComponentRow", "cashflowProjectionComponents",
)

PRELUDE = r"""
var currentClientId='cl-d', currentWealthPositions=[], currentCashflowProjection=null;
var currentCashflowSummary={client_id:'cl-d',recurring_net_rappen:700000,capital_net_rappen:0,amount_currency:'CHF'};
var BASIS=null;
function getActiveMandateId(){return 'm-d';}
function istProjectionServerBasisFor(){return BASIS;}
function loadIstHorizonOverride(){return null;}
function simulationPayload(){return null;}
function currentMandateHorizonRange(){return null;}
function projectionSeriesCagrBps(){return 0;}
function appCurrency(){return 'CHF';}
function ccyOf(c){return c||null;}
function sameCcy(a,b){return a===b?a:null;}
function positionsCurrency(){return 'CHF';}
var strategyState=null;
"""


def _scenario(with_pension: bool):
    positions = [
        {"id": "wp-konto", "client_id": "cl-d", "position_type": "Liquidität", "assignment": "Beratungsvermögen",
         "current_value_rappen": 65_000 * 100, "currency": "CHF", "alloc_liquidity_bps": 10000},
        {"id": "wp-depot", "client_id": "cl-d", "position_type": "Depot", "assignment": "Beratungsvermögen",
         "current_value_rappen": 25_000 * 100, "currency": "CHF", "alloc_equities_bps": 6000, "alloc_bonds_bps": 4000},
    ]
    if with_pension:
        positions.append({"id": "wp-3a", "client_id": "cl-d", "position_type": "Vorsorge",
                          "assignment": "Anderes Vermögen", "pension_type": "Säule 3a",
                          "current_value_rappen": PENSION, "currency": "CHF"})
    rows = []
    for offset in range(YEARS):
        year = START + offset
        salary = 6_500_000 if year <= PAYOUT_YEAR else 0
        cost = 5_800_000 if year <= PAYOUT_YEAR else 0
        payout = NET_PAYOUT if year == PAYOUT_YEAR else 0
        rows.append({"year": year, "recurring_income_rappen": salary, "capital_inflow_rappen": 0,
                     "income_rappen": salary + payout, "recurring_expense_rappen": cost,
                     "capital_outflow_rappen": 0, "expense_rappen": cost,
                     "net_rappen": salary - cost + payout, "pension_payout_rappen": payout})
    transfers = [{"year": PAYOUT_YEAR, "source_position_id": "wp-3a", "gross_withdrawal_rappen": PENSION,
                  "lumpsum_tax_rappen": PENSION - NET_PAYOUT, "net_advisory_inflow_rappen": NET_PAYOUT,
                  "origin": "auto"}] if with_pension else []
    projection = {"client_id": "cl-d", "start_year": START, "years": rows, "pension_transfers": transfers}
    total = sum(p["current_value_rappen"] for p in positions)
    basis = {"mandate_id": "m-d", "cma": {"id": "cma", "version": 1},
             "expected_return_bps": {"equities": 660, "bonds": 220, "real_estate": 450, "alternatives": 120,
                                     "liquidity": 80},
             "total_base_rappen": total, "foundation_in_net_wealth_rappen": 0,
             "projection_basis": {"start_rappen": total, "foundation_in_net_wealth_rappen": 0}}
    scenario = (
        "currentWealthPositions=" + json.dumps(positions) + ";"
        "currentCashflowProjection=" + json.dumps(projection) + ";"
        "BASIS=" + json.dumps(basis) + ";"
        "var p=buildCurrentWealthProjection('total',null,null);"
        "return {series:p.seriesRappen,unavailable:!!p.unavailable};"
    )
    return run_js(NEEDED, scenario, prelude=PRELUDE)


def test_pension_is_bound_until_payout_and_not_counted_twice():
    with_pension = _scenario(True)
    without = _scenario(False)
    assert not with_pension["unavailable"] and not without["unavailable"]
    a, b = with_pension["series"], without["series"]
    assert len(a) == len(b) == YEARS + 1
    diff = [x - y for x, y in zip(a, b)]
    # Bis und mit Bezugsjahr: gebundenes 3a-Konto, 0 % (eigener Satz, kein Mischsatz).
    assert diff[: OFFSET + 1] == [PENSION] * (OFFSET + 1)
    # Nach dem Bezug: nur der Netto-Bezug zaehlt (in beiden Szenarien gleich).
    assert diff[OFFSET + 1:] == [0] * (YEARS - OFFSET)


def test_without_payout_in_horizon_pension_stays_bound_at_its_own_rate():
    """Kein Bezug im Horizont: das 3a bleibt bis Horizontende gebunden (0 %)."""
    out = run_js(NEEDED, (
        "currentWealthPositions=[{id:'wp-3a',client_id:'cl-d',position_type:'Vorsorge',"
        "assignment:'Anderes Vermögen',pension_type:'Säule 3a',current_value_rappen:3500000,currency:'CHF'},"
        "{id:'wp-depot',client_id:'cl-d',position_type:'Depot',assignment:'Beratungsvermögen',"
        "current_value_rappen:2500000,currency:'CHF',alloc_equities_bps:10000}];"
        "currentCashflowProjection={client_id:'cl-d',start_year:2026,years:[{year:2026},{year:2027}],pension_transfers:[]};"
        "currentCashflowSummary={client_id:'cl-d',recurring_net_rappen:0,capital_net_rappen:0};"
        "BASIS={mandate_id:'m-d',cma:{id:'c'},expected_return_bps:{equities:1000,bonds:0,real_estate:0,"
        "alternatives:0,liquidity:0},total_base_rappen:6000000,foundation_in_net_wealth_rappen:0,projection_basis:{}};"
        "var p=buildCurrentWealthProjection('total',null,null);return p.seriesRappen;"
    ), prelude=PRELUDE)
    # Depot 25'000 mit 10 % (nur das Depot rentiert), 3a 35'000 flach.
    assert out == [6_000_000, 2_750_000 + 3_500_000, 3_025_000 + 3_500_000]
