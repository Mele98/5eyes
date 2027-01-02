"""C-H378-01 (Codex H-378, P1): IST-Projektionshorizont aus EINER Regel,
kein Auffuellen fehlender Jahre mit dem Gegenwartssaldo.

Befund (Persona A): Ausgaben 48'000 + Steuer 6'000 + Hypothekarzins
600'000 x 140/10'000 = 62'400 jaehrlich, AHV 24'000 ab 2033 -> 38'400. Ohne
Lebensende (kein Geburtsdatum) lieferte ``cashflow-projection`` nur 2027-2033:
der Beginn der unbefristeten AHV galt als «letztes Cashflow-Ende». Die App
(``buildCurrentWealthProjection`` mit 16 Jahren) fuellte 2034 ff. mit dem
heutigen Saldo -62'400, die laufende AHV fehlte. Die Allokation rechnete mit
demselben Mandat bis Ende 2041.

Fix: ``services.ist_projection_horizon`` -- der IST-Horizont deckt mindestens
den Prognosehorizont der Allokation (dieselbe Herleitung), jedes Cashflow-Ende
und das Lebensende ab; eine unbefristete Rente endet nie an ihrem Beginn. Die
App nimmt nur berechnete Jahre, laedt eine laengere Reihe nach und endet sonst
mit dem Kundentext ``coverage_note`` (core.customer_terms).

Orakel: eigene Rechnung mit Fraction (nicht ueber die Produktfunktion), auf
zwei eingefrorenen Stichtagen (02.01. und 31.12.2027: erstes Jahr 12 bzw. 1
Restmonat).
"""
from __future__ import annotations

import datetime as dt
import json
import sys
import uuid
from fractions import Fraction
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
import time_machine
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from database import Base, get_db  # noqa: E402
from main import app  # noqa: E402
from models.users import User  # noqa: E402
from services.auth import get_current_user  # noqa: E402
from tests.livetest_monolith_js import run_js  # noqa: E402
from tests.risk_fixture_helpers import standard_risk_payload  # noqa: E402

ZURICH = ZoneInfo("Europe/Zurich")
START = 2027
# Stichtag -> Restmonate des ersten Jahres (H285-01: Stichtagsmonat mitgezaehlt).
DAYS = {"2027-01-02": 12, "2027-12-31": 1}
EXPENSE = 48_000_00
TAX = 6_000_00
MORTGAGE = 600_000_00
MORTGAGE_BPS = 140
AHV = 24_000_00
AHV_FROM = 2033
PURCHASE = 10_000_00  # Einkauf 2028, einmalige Ausgabe (Cashflow)
GOAL = 50_000_00      # Ziel 2028, GETRENNT (kein Cashflow)
# Anlagehorizont des Risikoprofils (Index 5, «Mehr als 12 Jahre») = 15 Jahre.
ALLOCATION_YEARS = 15


def oracle_net_rappen(year: int, first_year_months: int) -> int:
    """Netto-Cashflow eines Jahres, exakt mit Fraction."""
    interest = Fraction(MORTGAGE * MORTGAGE_BPS, 10_000)
    recurring = -(Fraction(EXPENSE) + Fraction(TAX) + interest)
    if year == START:
        recurring = recurring * Fraction(first_year_months, 12)
    net = recurring
    if year == 2028:
        net -= PURCHASE
    if year >= AHV_FROM:
        net += AHV
    assert net.denominator == 1, (year, net)  # alle Anteile hier rappengenau
    return int(net)


@pytest.fixture(params=sorted(DAYS))
def stichtag(request):
    day = dt.date.fromisoformat(request.param)
    with time_machine.travel(dt.datetime(day.year, day.month, day.day, 12, 0, tzinfo=ZURICH), tick=False):
        yield request.param


@pytest.fixture()
def api(tmp_path, stichtag):
    engine = create_engine(f"sqlite:///{tmp_path / 'h378.db'}", connect_args={"check_same_thread": False})
    sf = sessionmaker(autocommit=False, autoflush=False, expire_on_commit=False, bind=engine)
    Base.metadata.create_all(bind=engine)
    user = User(id="u-h378", username="h378", password_hash="h", full_name="Beraterin", role="advisor",
                is_active=1, created_at="2027-01-01T00:00:00Z", updated_at="2027-01-01T00:00:00Z")

    def override_db():
        with sf() as session:
            yield session

    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_current_user] = lambda: user
    try:
        with TestClient(app) as client:
            client.sf = sf
            client.user = user
            yield client
    finally:
        app.dependency_overrides.clear()
        engine.dispose()


def _client(api, *, mandate=True, **client_fields):
    resp = api.post("/clients", json={
        "client_number": "H378-" + uuid.uuid4().hex[:6], "first_name": "A", "last_name": "Persona",
        "advisor_id": api.user.id, "household_type": "Einzelperson", "tax_domicile": "CH",
        "data_classification": "synthetic", **client_fields,
    })
    assert resp.status_code == 201, resp.text
    cid = resp.json()["id"]
    mid = None
    if mandate:
        resp = api.post(f"/clients/{cid}/mandates", json={
            "mandate_number": "H378-M", "mandate_type": "Anlageberatung", "base_currency": "CHF"})
        assert resp.status_code == 201, resp.text
        mid = resp.json()["id"]
    return cid, mid


def _post(api, url, row):
    resp = api.post(url, json={**row, "data_classification": "synthetic"})
    assert resp.status_code == 201, f"{row.get('label')}: {resp.text}"
    return resp.json()


def _risk(api, mid):
    resp = api.post(f"/mandates/{mid}/risk-assessments",
                    json={**standard_risk_payload(income=4, oblig=1, savings=2, wealth=2, horizon=5),
                          "data_classification": "synthetic"})
    assert resp.status_code in (200, 201), resp.text


def persona_a(api):
    """Persona A aus H-378 (ohne Geburtsdatum, also ohne Lebensende)."""
    cid, mid = _client(api)
    for row in (
        {"cashflow_type": "Expense", "label": "Lebenshaltung", "amount_rappen": EXPENSE,
         "frequency": "jährlich", "nature": "wiederkehrend"},
        {"cashflow_type": "Expense", "label": "Steuern", "amount_rappen": TAX,
         "frequency": "jährlich", "nature": "wiederkehrend"},
        {"cashflow_type": "Income", "label": "AHV-Rente", "amount_rappen": AHV, "frequency": "jährlich",
         "nature": "wiederkehrend", "valid_from": f"{AHV_FROM}-01-01"},
        {"cashflow_type": "Expense", "label": "Einkauf Pensionskasse", "amount_rappen": PURCHASE,
         "frequency": "einmalig", "nature": "einmalig", "valid_from": "2028-03-01"},
    ):
        _post(api, f"/clients/{cid}/cashflows", row)
    for row in (
        {"label": "Depot", "position_type": "Depot", "assignment": "Beratungsvermögen",
         "current_value_rappen": 450_000_00, "currency": "CHF", "alloc_equities_bps": 5500,
         "alloc_bonds_bps": 3000, "alloc_real_estate_bps": 500, "alloc_liquidity_bps": 500,
         "alloc_alternatives_bps": 500},
        {"label": "Konto", "position_type": "Liquidität", "assignment": "Beratungsvermögen",
         "current_value_rappen": 80_000_00, "currency": "CHF", "liquidity_instrument": "Kontoguthaben"},
        {"label": "Haus", "position_type": "Immobilien", "assignment": "Anderes Vermögen",
         "current_value_rappen": 1_200_000_00, "currency": "CHF", "property_usage": "Selbstgenutzt"},
        {"label": "Hypothek", "position_type": "Hypothek", "assignment": "Verbindlichkeit",
         "current_value_rappen": MORTGAGE, "currency": "CHF", "mortgage_type": "Festhypothek",
         "mortgage_amortization_type": "Indirekt (Säule 3a)", "mortgage_interest_rate_bps": MORTGAGE_BPS,
         "mortgage_maturity_date": "2060-12-31"},
        {"label": "Säule 3a", "position_type": "Vorsorge", "assignment": "Anderes Vermögen",
         "current_value_rappen": 35_000_00, "currency": "CHF", "pension_type": "Säule 3a"},
    ):
        _post(api, f"/clients/{cid}/wealth-positions", row)
    _post(api, f"/mandates/{mid}/goals", {
        "goal_family": "Cashflow", "goal_type": "Einmalige_Ausgabe", "label": "Ziel 2028", "rank": 1,
        "target_amount_rappen": GOAL, "target_date": "2028-06-30", "hardness": "Hart", "value_mode": "nominal"})
    _risk(api, mid)
    return cid, mid


def _projection(api, cid, mid, horizon=None):
    query = f"?mandate_id={mid}" + (f"&horizon_years={horizon}" if horizon else "")
    resp = api.get(f"/clients/{cid}/cashflow-projection{query}")
    assert resp.status_code == 200, resp.text
    return resp.json()


# ---------------------------------------------------------------------------
# Server: Horizont aus EINER Regel, Jahreswerte rappengenau
# ---------------------------------------------------------------------------


def test_projection_covers_allocation_horizon_without_life_end(api, stichtag):
    cid, mid = persona_a(api)
    body = _projection(api, cid, mid)
    assert body["life_expectancy_year"] is None  # kein Geburtsdatum
    years = [row["year"] for row in body["years"]]
    # Vorher 2027..2033 (Beginn der AHV als «Ende»); jetzt = Prognosehorizont der Allokation.
    assert years == list(range(START, START + ALLOCATION_YEARS))
    assert body["coverage_note"] == (
        f"Die Cashflow-Projektion ist bis Ende {START + ALLOCATION_YEARS - 1} berechnet. "
        "Die Kurve endet dort; spätere Jahre werden nicht fortgeschrieben.")


@pytest.mark.parametrize("horizon", [None, 16, 30])
def test_projection_rows_match_fraction_oracle(api, stichtag, horizon):
    cid, mid = persona_a(api)
    body = _projection(api, cid, mid, horizon)
    months = DAYS[stichtag]
    assert body["first_year_months"] == months
    rows = body["years"]
    assert len(rows) == (horizon or ALLOCATION_YEARS)
    for row in rows:
        year = row["year"]
        assert row["net_rappen"] == oracle_net_rappen(year, months), year
        assert row["pension_payout_rappen"] == 0  # 3a ohne Bezug im Horizont
    by_year = {row["year"]: row for row in rows}
    # Hypothekarzins 600'000 x 140/10'000 = 8'400 als Ausgabe (volles Jahr).
    assert by_year[2029]["expense_rappen"] == EXPENSE + TAX + MORTGAGE * MORTGAGE_BPS // 10_000
    # Einkauf 2028 als Kapitalabfluss; das Ziel 2028 ist KEIN Cashflow (getrennt).
    assert by_year[2028]["capital_outflow_rappen"] == PURCHASE
    assert by_year[2028]["net_rappen"] == oracle_net_rappen(2028, months) == -72_400_00
    # AHV ab 2033 laeuft in jedem spaeteren Jahr weiter.
    assert all(by_year[y]["net_rappen"] == -38_400_00 for y in by_year if y >= AHV_FROM)


def test_allocation_uses_the_same_yearly_amounts(api, stichtag):
    """Abgleich Cashflow-Tabelle = Allokation (Engine-Eingaben), Jahr fuer Jahr;
    das Ziel 2028 laeuft getrennt als Ziel, nicht als Cashflow."""
    from models.mandates import Mandate
    from services.portfolio_engine import _load_allocation_inputs

    cid, mid = persona_a(api)
    table = [row["net_rappen"] for row in _projection(api, cid, mid)["years"]]
    with api.sf() as session:
        inputs = _load_allocation_inputs(session, session.get(Mandate, mid), simulation_prefs={}, cma=None)
        engine = [int(v) for v in inputs["cashflow_projection_series_rappen"]]
        goals = [(int(g.target_amount_rappen), str(g.target_date)[:4]) for g in inputs["goals"]]
    assert inputs["projection_horizon"]["years"] == ALLOCATION_YEARS
    assert engine == table == [oracle_net_rappen(START + i, DAYS[stichtag]) for i in range(ALLOCATION_YEARS)]
    assert goals == [(GOAL, "2028")]


def test_open_ended_rent_never_ends_the_horizon_at_its_start(api, stichtag):
    """Ohne Mandat und Lebensende: eine unbefristete Rente ab 2033 ergab 7 Jahre
    (2027-2033). Sie laeuft ueber den Horizont -> Standardhorizont 40."""
    cid, _ = _client(api, mandate=False)
    _post(api, f"/clients/{cid}/cashflows", {
        "cashflow_type": "Income", "label": "AHV-Rente", "amount_rappen": AHV, "frequency": "jährlich",
        "nature": "wiederkehrend", "valid_from": f"{AHV_FROM}-01-01"})
    rows = api.get(f"/clients/{cid}/cashflow-projection").json()["years"]
    assert len(rows) == 40 and rows[-1]["net_rappen"] == AHV


def test_dated_goal_beyond_risk_horizon_extends_the_ist_horizon(api, stichtag):
    """Dieselbe Herleitung wie die Allokation: ein Ziel 2050 verlaengert beide."""
    cid, mid = _client(api)
    _risk(api, mid)
    _post(api, f"/mandates/{mid}/goals", {
        "goal_family": "Cashflow", "goal_type": "Einmalige_Ausgabe", "label": "Ziel 2050", "rank": 1,
        "target_amount_rappen": GOAL, "target_date": "2050-06-30", "hardness": "Hart", "value_mode": "nominal"})
    rows = _projection(api, cid, mid)["years"]
    assert rows[-1]["year"] == 2050


def test_allocation_horizon_beyond_life_end_is_covered(api, stichtag):
    """Kurze Lebenserwartung (Jahrgang 1935), Anlagehorizont 15 Jahre: die
    Allokation rechnet 15 Jahre, die IST-Reihe deckt dieselben Jahre ab."""
    from services.mortality.horizon import planning_life_expectancy_year
    from types import SimpleNamespace

    cid, mid = _client(api, date_of_birth="1935-05-01", salutation="Herr")
    _risk(api, mid)
    body = _projection(api, cid, mid)
    life = planning_life_expectancy_year(client=SimpleNamespace(
        date_of_birth="1935-05-01", salutation="Herr", partner_date_of_birth=None, partner_salutation=None))
    assert body["life_expectancy_year"] == life < START + ALLOCATION_YEARS - 1
    assert body["years"][-1]["year"] == START + ALLOCATION_YEARS - 1


# ---------------------------------------------------------------------------
# App: buildCurrentWealthProjection mit der echten Datenreihe der API
# ---------------------------------------------------------------------------

NEEDED = (
    "wealthProjectionInputs", "mortgageLiabilityAndPledgedSeriesRappen", "buildCurrentWealthProjection",
    "projectionHorizonYears", "projectionYearLabels", "buildBaselineProjectionFromComponentSeries",
    "wealthScopePositions", "activeClientWealthPositions", "clientScopedItems", "clientScopedSummary",
    "clientScopedProjection", "activeClientCashflowSummary", "activeClientCashflowProjection",
    "activeClientCashflowProjectionRows", "summaryRecurringNetCashflowRappen", "summaryCapitalNetCashflowRappen",
    "summaryTotalNetCashflowRappen", "isExternalPensionPosition", "pensionProjectionRateBps",
    "inferPositionBucketMixBps", "currentCashflowProjectionComponentSeries", "cashflowProjectionComponentRow",
    "cashflowProjectionComponents", "istFirstYearMonths",
)
# Neuer Helfer; optional, damit der Nachweis am Basiskopf am Verhalten rot wird.
OPTIONAL = ("activeCashflowProjectionRowsFor",)

PRELUDE = r"""
var currentClientId=null, currentWealthPositions=[], currentCashflowProjection=null, currentCashflowSummary=null;
var BASIS=null, ASKED=[];
function getActiveMandateId(){return BASIS&&BASIS.mandate_id;}
function istProjectionServerBasisFor(){return BASIS;}
function loadIstHorizonOverride(){return null;}
function simulationPayload(){return null;}
function currentMandateHorizonRange(){return null;}
function projectionSeriesCagrBps(){return 0;}
function appCurrency(){return 'CHF';}
function ccyOf(c){return c||null;}
function sameCcy(a,b){return a===b?a:null;}
function positionsCurrency(){return 'CHF';}
function requestCashflowProjectionYears(n){ASKED.push(n);}
var strategyState=null;
"""


def _app_projection(api, cid, mid, projection, years):
    positions = api.get(f"/clients/{cid}/wealth-positions").json()
    summary = api.get(f"/clients/{cid}/cashflow-summary?mandate_id={mid}").json()
    # Renditen 0: das Orakel ist dann Start + kumulierte Netto-Cashflows (Verzehr
    # nur aus dem Finanzvermoegen, Boden >= 0); lokale Vorschau ohne Server-Snapshot.
    basis = {"mandate_id": mid, "cma": {"id": "cma-0", "version": 1}, "expected_return_bps": {
        "equities": 0, "bonds": 0, "real_estate": 0, "alternatives": 0, "liquidity": 0}}
    return run_js(NEEDED, (
        f"currentClientId={json.dumps(cid)};"
        f"currentWealthPositions={json.dumps(positions)};"
        f"currentCashflowSummary={json.dumps(summary)};"
        f"currentCashflowProjection={json.dumps(projection)};"
        f"BASIS={json.dumps(basis)};"
        f"var p=buildCurrentWealthProjection('total',{int(years)},null);"
        "return {labels:p.labels,series:p.seriesRappen,net:p.netCashflowSeriesRappen,asked:ASKED,"
        "note:p.coverageNote||null,unavailable:!!p.unavailable};"
    ), prelude=PRELUDE, optional=OPTIONAL)


def _oracle_wealth(n_years: int, months: int) -> list[int]:
    """Gesamtvermoegen bei Rendite 0: Boden (Haus - Hypothek) und 3a bleiben,
    das Finanzvermoegen (Depot + Konto) traegt die Netto-Cashflows. A1216-01:
    ist es aufgebraucht, bleibt der ungedeckte Rest als Finanzierungsluecke
    und wird abgezogen (wie die Engine); vorher kappte dieses Orakel auf 0 und
    pinnte damit den Fehler der App."""
    foundation = Fraction(1_200_000_00 - MORTGAGE) + 35_000_00
    net_financial = Fraction(450_000_00 + 80_000_00)  # Finanzvermoegen minus Luecke
    out = [int(net_financial + foundation)]
    for i in range(n_years):
        net_financial += oracle_net_rappen(START + i, months)
        out.append(int(net_financial + foundation))
    return out


@pytest.mark.parametrize("preview", [16, 30])
def test_app_curve_ends_at_the_series_and_asks_for_the_longer_one(api, stichtag, preview):
    cid, mid = persona_a(api)
    projection = _projection(api, cid, mid)  # automatischer Horizont: 15 Jahre
    out = _app_projection(api, cid, mid, projection, preview)
    assert not out["unavailable"]
    # Kein Jahr nach 2041 aus dem Gegenwartssaldo: die Kurve endet Ende 2041 ...
    assert out["labels"] == [str(START + i) for i in range(ALLOCATION_YEARS + 1)]
    assert out["net"] == [oracle_net_rappen(START + i, DAYS[stichtag]) for i in range(ALLOCATION_YEARS)]
    assert out["series"] == _oracle_wealth(ALLOCATION_YEARS, DAYS[stichtag])
    # ... mit dem Kundentext und der Bitte um die laengere Reihe.
    assert out["note"] == projection["coverage_note"]
    assert out["asked"] == [preview]


@pytest.mark.parametrize("preview", [16, 30])
def test_app_curve_with_reloaded_series_matches_oracle(api, stichtag, preview):
    cid, mid = persona_a(api)
    projection = _projection(api, cid, mid, preview)  # nachgeladene Reihe
    out = _app_projection(api, cid, mid, projection, preview)
    months = DAYS[stichtag]
    assert out["asked"] == [] and out["note"] is None
    assert out["net"] == [oracle_net_rappen(START + i, months) for i in range(preview)]
    assert out["net"][AHV_FROM - START + 1:] == [-38_400_00] * (preview - (AHV_FROM - START + 1))
    assert out["series"] == _oracle_wealth(preview, months)


def test_codex_reproduction_short_series_is_never_extended(api, stichtag):
    """Nachbau Codex: Reihe 2027-2033 (Stand vor dem Fix), Vorschau 16 Jahre.
    Vorher ab 2034 -62'400 (Gegenwartssaldo); jetzt endet die Kurve Ende 2033."""
    cid, mid = persona_a(api)
    projection = _projection(api, cid, mid, 7)
    out = _app_projection(api, cid, mid, projection, 16)
    assert out["labels"][-1] == "2034" and len(out["net"]) == 7
    assert -62_400_00 not in out["net"][AHV_FROM - START:]
    assert out["asked"] == [16]
    assert out["note"].startswith("Die Cashflow-Projektion ist bis Ende 2033 berechnet.")


def test_app_without_any_series_shows_no_curve(api, stichtag):
    """Ohne Datenreihe keine Kurve aus dem Saldo der Cashflow-Summe."""
    cid, mid = persona_a(api)
    out = _app_projection(api, cid, mid, None, 16)
    assert out["unavailable"] and out["series"] == [] and out["asked"] == [16]


# ---------------------------------------------------------------------------
# App: Nachladen, Allokationspfad ohne Auffuellen, Hinweis sichtbar
# ---------------------------------------------------------------------------

RELOAD_PRELUDE = r"""
var currentClientId='cl-a', currentMandateId='m-a', cashflowIndexationOn=true, cfCoverageAsked={}, CALLS=[], DRAWN=0, PENDING=[];
var currentCashflowProjection={client_id:'cl-a',start_year:2027,years:[{year:2027}]};
function activeMandateParam(mid){return mid?'mandate_id='+mid:'';}
function clientScopedProjection(p,cid){return p&&p.client_id===cid?p:null;}
function refreshBaselineChartFromClientData(){DRAWN++;}
function renderIstProjectionChart(){DRAWN++;}
var API={get:function(url){CALLS.push(url);return {then:function(f){PENDING.push(f);return {catch:function(){}};}};}};
function answer(resp){var f=PENDING.shift();f(resp);}
"""


# A1216-05: requestCashflowProjectionYears liegt im eigenen Modul (Budget ares-main-12.js).
_RELOAD_MODULE = (Path(__file__).resolve().parents[2] / "ares-desktop" / "frontend"
                  / "ist-projection-depletion.js").read_text(encoding="utf-8")


def _rows(n):
    return json.dumps({"client_id": "cl-a", "start_year": 2027, "years": [{"year": 2027 + i} for i in range(n)]})


def test_reload_requests_the_longer_series_once_and_redraws():
    out = run_js((), (
        "requestCashflowProjectionYears(30);requestCashflowProjectionYears(30);answer(" + _rows(30) + ");"
        "var first={calls:CALLS.slice(),len:currentCashflowProjection.years.length,drawn:DRAWN};"
        "cashflowIndexationOn=false;requestCashflowProjectionYears(31);answer(" + _rows(1) + ");"
        "requestCashflowProjectionYears(0);requestCashflowProjectionYears(61);"
        "return {first:first,calls:CALLS,len:currentCashflowProjection.years.length,drawn:DRAWN};"
    ), prelude=RELOAD_PRELUDE + _RELOAD_MODULE)
    assert out["first"] == {"calls": ["/clients/cl-a/cashflow-projection?mandate_id=m-a&horizon_years=30"],
                            "len": 30, "drawn": 2}
    # Kuerzere Antwort als verlangt: nichts ersetzt, nichts neu gezeichnet; 0/61 nie.
    assert out["calls"][1:] == ["/clients/cl-a/cashflow-projection?mandate_id=m-a&horizon_years=31&indexation=false"]
    assert out["len"] == 30 and out["drawn"] == 2


def test_reload_never_replaces_a_newer_series_and_waits_for_the_first_load():
    """Livetest H300-03: waehrend des Ladens (noch keine Reihe) keine Abfrage;
    kommt inzwischen eine neuere Reihe (Kundenwechsel, Mandat), bleibt sie."""
    out = run_js((), (
        "requestCashflowProjectionYears(16);"
        "currentCashflowProjection={client_id:'cl-a',start_year:2027,years:[{year:2027},{year:2028}]};"
        "answer(" + _rows(16) + ");"
        "var kept=currentCashflowProjection.years.length;"
        "currentCashflowProjection=null;requestCashflowProjectionYears(20);"
        "return {kept:kept,calls:CALLS.length,drawn:DRAWN};"
    ), prelude=RELOAD_PRELUDE + _RELOAD_MODULE)
    assert out == {"kept": 2, "calls": 1, "drawn": 0}


def test_reload_asks_with_the_mandate_the_loaded_series_was_fetched_for():
    """Livetest H300-03: die Ladeabfrage laeuft mit dem aktiven Mandat, bevor
    currentMandateId gesetzt ist; das Nachladen nimmt dasselbe Mandat."""
    out = run_js((), (
        "currentMandateId=null;currentCashflowProjection._mid='m-active';requestCashflowProjectionYears(16);"
        "currentCashflowProjection={client_id:'cl-a',years:[],_mid:undefined};currentMandateId='m-x';"
        "requestCashflowProjectionYears(17);return CALLS;"
    ), prelude=RELOAD_PRELUDE + _RELOAD_MODULE)
    assert out == ["/clients/cl-a/cashflow-projection?mandate_id=m-active&horizon_years=16",
                   "/clients/cl-a/cashflow-projection?horizon_years=17"]


RESULT_NEEDED = (
    "resultCashflowProjectionSeriesRappen", "resultCashflowProjectionComponentSeries",
    "resultUsesActiveClientProjection", "currentCashflowProjectionSeriesRappen",
    "currentCashflowProjectionComponentSeries", "cashflowProjectionComponentRow",
    "cashflowProjectionComponents", "activeClientCashflowProjection", "activeClientCashflowProjectionRows",
    "clientScopedProjection",
)
RESULT_OPTIONAL = ("activeProjectionCovers", "activeCashflowProjectionRowsFor", "currentAnnualNetCashflowRappen",
                   "currentRecurringNetCashflowRappen", "currentCapitalNetCashflowRappen")


def test_allocation_path_never_pads_with_the_present_cashflow():
    """SOLL/IST-Vergleich: deckt die Reihe die Simulationsjahre nicht ab, gilt
    die Engine-Reihe des Ergebnisses -- ebenfalls ohne Auffuellen."""
    out = run_js(RESULT_NEEDED, (
        "currentClientId='cl-a';"
        "currentCashflowProjection={client_id:'cl-a',start_year:2027,years:["
        "{year:2027,recurring_income_rappen:0,recurring_expense_rappen:6240000,capital_inflow_rappen:0,capital_outflow_rappen:0},"
        "{year:2028,recurring_income_rappen:0,recurring_expense_rappen:6240000,capital_inflow_rappen:0,capital_outflow_rappen:1000000}]};"
        "var r={mandate_id:'m-a',recurring_net_cashflow_rappen:-6240000,annual_net_cashflow_rappen:-6240000,"
        "cashflow_projection_series_rappen:[-6240000,-7240000,-3840000]};"
        "var labels=['2027','2028','2029','2030'];"
        "return {cover2:resultCashflowProjectionSeriesRappen(r,2,labels),"
        "engine3:resultCashflowProjectionSeriesRappen(r,3,labels),"
        "short4:resultCashflowProjectionSeriesRappen(r,4,labels),"
        "comp3:resultCashflowProjectionComponentSeries(r,3,labels).map(function(c){return c.netCashflowRappen;})};"
    ), prelude=("var currentClientId=null, currentCashflowProjection=null;\n"
                "function allocationPayloadMandateId(r){return r.mandate_id;}\nfunction getActiveMandateId(){return 'm-a';}"),
        optional=RESULT_OPTIONAL)
    assert out["cover2"] == [-6_240_000, -7_240_000]
    assert out["engine3"] == [-6_240_000, -7_240_000, -3_840_000] == out["comp3"]
    assert out["short4"] == [-6_240_000, -7_240_000, -3_840_000]  # kein 4. Jahr aus dem Saldo


def test_summary_note_shows_the_coverage_text():
    out = run_js(("renderCurrentWealthOnlyProjectionSummary", "projectionEndOfYearText"), (
        "return (renderCurrentWealthOnlyProjectionSummary({labels:['2027','2034'],projectedRappen:1,"
        "expectedReturnBps:0,coverageNote:'Die Cashflow-Projektion ist bis Ende 2033 berechnet.'}),"
        "document.getElementById('ub-projection-note').textContent);"
    ), prelude="function activeClientCashflowProjection(){return {};}")
    assert out.startswith("Bis Ende 2033 zeigt")
    assert out.endswith(" Die Cashflow-Projektion ist bis Ende 2033 berechnet.")


def test_terminal_fallback_never_extends_a_short_cashflow_series():
    """Gleiches Muster im Ersatzpfad ohne Simulation: eine Reihe mit zwei Jahren
    ergab 7 Jahre mit dem letzten Wert; jetzt endet die Rechnung mit der Reihe."""
    out = run_js(("projectionValueRappen", "projectionContributionAt"), (
        "return [projectionValueRappen(100000000,[-6240000,-7240000],500,7),"
        "projectionValueRappen(100000000,-6240000,0,3)];"
    ))
    f = Fraction(100_000_000)
    for flow in (-6_240_000, -7_240_000):  # 5 %, nur die zwei Jahre der Reihe
        f = f * Fraction(105, 100) + flow
    assert out == [int(f), 100_000_000 - 3 * 6_240_000] == [96_458_000, 81_280_000]
