"""A1216 (Pruefer A1216 an #1216, H-404): IST-Vermoegensentwicklung der App.

A1216-01 (P1, CIO-Entscheid 02.01.2027, alle Kanaele): Die App kappte das
verzehrbare Vermoegen jaehrlich auf 0 (``Math.max(0, ...)`` in
``buildBaselineProjectionFromComponentSeries``); die Finanzierungsluecke
verschwand, die Kachel «Ist Terminal» zeigte CHF 635'000 statt 572'017.
Jetzt fuehrt die App die Luecke wie die Engine mit (DECUM-DEFICIT-001,
``_simulate_bucket_path``: ein Zufluss tilgt zuerst die Luecke) und zieht sie
vom Wert ab. Kachel, Kurve, Tooltip und Hinweis zeigen «aufgebraucht bis Ende
JJJJ» und die Luecke jaehrlich und kumuliert; nie ein negatives Vermoegen. Texte
nur aus ``core.depletion_display.ist_depletion_terms`` (Server-Feld
``depletion_terms``).

A1216-03: der IST-Horizont nimmt die Zielauswahl der Engine
(``allocation_goals``, inkl. ``_validate_active_goal_inputs``), keine Kopie.
A1216-04: Jahresachse nach der Reihe (``start_year``), nicht nach der Wanduhr.
A1216-05: Nachlade-Schluessel mit Mandat, nach Fehler ein begrenzter weiterer
Versuch, Horizontbeschriftung nach dem Nachladen.

Orakel: eigene Rechnung mit Fraction ueber die Serverreihe (nicht ueber die
Produktfunktion), Stichtage 02.01.2027, 31.12.2027 und 02.01.2028 eingefroren.
"""
from __future__ import annotations

import datetime as dt
import json
import re
from fractions import Fraction
from pathlib import Path

import pytest
import time_machine
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from database import Base, get_db
from main import app
from models.users import User
from services.auth import get_current_user
from tests.livetest_monolith_js import html, run_js
from tests.test_c_h378_01_ist_projection_horizon import (
    AHV, AHV_FROM, EXPENSE, MORTGAGE, MORTGAGE_BPS, NEEDED, OPTIONAL, PRELUDE, PURCHASE, TAX, ZURICH, _projection,
    persona_a,
)

FRONTEND = Path(__file__).resolve().parents[2] / "ares-desktop" / "frontend"
MODULE = FRONTEND / "ist-projection-depletion.js"
# Stichtag -> (Startjahr, Restmonate des ersten Jahres).
DAYS = {"2027-01-02": (2027, 12), "2027-12-31": (2027, 1), "2028-01-02": (2028, 12)}
# Server-CMA der Pruefer-Oberflaeche (H-404); Liquiditaet wertet nicht auf (0 %, wie die Engine).
CMA = {"equities": 660, "bonds": 220, "real_estate": 450, "alternatives": 120, "liquidity": 80}
FOUNDATION = 1_200_000_00 - MORTGAGE + 35_000_00  # Haus netto Hypothek + Saeule 3a (Satz 0)
DEPOT, KONTO = 450_000_00, 80_000_00


def _module() -> str:
    return MODULE.read_text(encoding="utf-8")


def _half_up(x: Fraction) -> int:
    return int((x + Fraction(1, 2)).__floor__())


def _consumable_rate() -> Fraction:
    """Satz des Finanzvermoegens: Depot 55/30/5/5/5 zu CMA (Liquiditaet 0), Konto 0;
    gewichtet und auf ganze bp gerundet wie die App (round(Summe/Bestand))."""
    depot = Fraction(5500 * CMA["equities"] + 3000 * CMA["bonds"] + 500 * CMA["real_estate"]
                     + 500 * CMA["alternatives"], 10_000)
    return Fraction(_half_up(DEPOT * depot / (DEPOT + KONTO)), 10_000)


def _net(year: int, start: int, months: int) -> int:
    """Netto-Cashflow, exakt (Fraction), unabhaengig von der Serverrechnung."""
    recurring = -(Fraction(EXPENSE) + TAX + Fraction(MORTGAGE * MORTGAGE_BPS, 10_000))
    if year == start:
        recurring *= Fraction(months, 12)
    net = recurring - (PURCHASE if year == 2028 else 0) + (AHV if year >= AHV_FROM else 0)
    assert net.denominator == 1
    return int(net)


def _oracle(nets: list[int], months: int) -> tuple[list[int], list[int]]:
    """Gesamtvermoegen = Finanzvermoegen + Boden - Finanzierungsluecke (Rappen).
    Die Luecke waechst nicht mit; ein Zufluss tilgt sie zuerst (Engine-Regel)."""
    rate = _consumable_rate()
    consumable, gap = Fraction(DEPOT + KONTO), 0
    series, gaps = [int(consumable) + FOUNDATION], [0]
    for i, net in enumerate(nets):
        if i == 0 and months != 12:  # Teiljahr: Wurzel nicht rational -> Float nur im ersten Jahr
            grown = round(float(consumable) * (1 + float(rate)) ** (months / 12))
        else:
            grown = _half_up(consumable * (1 + rate))
        raw = grown + net - gap
        gap, consumable = max(0, -raw), Fraction(max(0, raw))
        series.append(int(consumable) + FOUNDATION - gap)
        gaps.append(gap)
    return series, gaps


@pytest.fixture(params=sorted(DAYS))
def stichtag(request):
    day = dt.date.fromisoformat(request.param)
    with time_machine.travel(dt.datetime(day.year, day.month, day.day, 12, 0, tzinfo=ZURICH), tick=False):
        yield request.param


@pytest.fixture()
def api(tmp_path, stichtag):
    engine = create_engine(f"sqlite:///{tmp_path / 'a1216.db'}", connect_args={"check_same_thread": False})
    assert str(tmp_path).replace("\\", "/").lower() in str(engine.url).replace("\\", "/").lower()
    sf = sessionmaker(autocommit=False, autoflush=False, expire_on_commit=False, bind=engine)
    Base.metadata.create_all(bind=engine)
    user = User(id="u-a1216", username="a1216", password_hash="h", full_name="Beraterin", role="advisor",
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


DOM = r"""
document.createElement=function(){return __mkEl('neu');};
['ub-ist-terminal','aa-proj-current-wealth','ub-projection-note'].forEach(function(id){
  document.getElementById(id).parentNode={insertBefore:function(el){__els[el.id]=el;el.parentNode=this;}};});
"""


def _run_app(api, cid, mid, projection, years, tail):
    positions = api.get(f"/clients/{cid}/wealth-positions").json()
    summary = api.get(f"/clients/{cid}/cashflow-summary?mandate_id={mid}").json()
    basis = {"mandate_id": mid, "cma": {"id": "cma-a1216", "version": 1}, "expected_return_bps": CMA}
    return run_js(NEEDED + ("renderCurrentWealthOnlyProjectionSummary", "projectionEndOfYearText"), (
        f"currentClientId={json.dumps(cid)};currentWealthPositions={json.dumps(positions)};"
        f"currentCashflowSummary={json.dumps(summary)};currentCashflowProjection={json.dumps(projection)};"
        f"BASIS={json.dumps(basis)};var p=buildCurrentWealthProjection('total',{int(years)},null);" + tail
    ), prelude=PRELUDE + _module() + DOM, optional=OPTIONAL)


# ---------------------------------------------------------------------------
# A1216-01: Rechnung (App = Fraction-Orakel = Engine)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("gap", [1, 49, 50, 149, 150, 249, 250, 6_298_326, 123_456_789, 100_000_050])
def test_depleted_gap_text_uses_the_house_format(gap):
    from core.depletion_display import DEPLETED_GAP_TEMPLATE, depleted_gap_text
    from services.pdf.components.swiss_numbers import format_chf_rappen

    assert DEPLETED_GAP_TEMPLATE == "aufgebraucht bis Ende {year} · Finanzierungslücke CHF {gap}"
    assert depleted_gap_text(2040, gap) == f"aufgebraucht bis Ende 2040 · Finanzierungslücke CHF {format_chf_rappen(gap, with_unit=False)}"


def test_depleted_gap_text_rejects_a_negative_gap():
    from core.depletion_display import depleted_gap_text

    with pytest.raises(ValueError):
        depleted_gap_text(2040, -1)


def test_server_sends_the_depletion_terms_of_the_one_source(api, stichtag):
    from core.depletion_display import ist_depletion_terms

    cid, mid = persona_a(api)
    terms = _projection(api, cid, mid)["depletion_terms"]
    assert terms == ist_depletion_terms()
    assert terms["financial_depleted"] == "Finanzvermögen aufgebraucht bis Ende {year}"
    assert terms["gap_cumulative"] == "Finanzierungslücke kumuliert bis Ende {year}: {amount}"
    joined = " ".join(terms.values())
    assert "ß" not in joined and not re.search(r"oe|ue|ae", joined, re.IGNORECASE)


def test_app_carries_the_funding_gap_like_the_oracle(api, stichtag):
    start, months = DAYS[stichtag]
    cid, mid = persona_a(api)
    projection = _projection(api, cid, mid, 17)  # 17 Jahre: an jedem Stichtag mit Luecke
    nets = [row["net_rappen"] for row in projection["years"]]
    assert nets == [_net(start + i, start, months) for i in range(len(nets))]  # Serverreihe = Orakel
    out = _run_app(api, cid, mid, projection, len(nets),
                   "return {s:p.seriesRappen,g:p.fundingGapCumulativeRappen,k:p.seriesK,d:p.depletionIndex,"
                   "t:p.projectedRappen};")
    series, gaps = _oracle(nets, months)
    assert out["s"] == series and out["g"] == gaps and out["t"] == series[-1]
    assert min(out["k"]) >= 0  # Grafik nie unter null
    first = next(i for i, g in enumerate(gaps) if g > 0)
    assert out["d"] == first
    if stichtag == "2027-01-02":  # Testwerte H-404 (Pruefer, echte Oberflaeche)
        assert gaps[14] - gaps[13] == 2_458_326 and gaps[15] - gaps[14] == 3_840_000
        assert series[15] == 57_201_674 and first == 14


@pytest.mark.parametrize("day", ["2027-01-02", "2028-01-02"])
def test_app_gap_equals_the_engine_bucket_path(tmp_path, day):
    """Volles erstes Jahr: Finanzvermoegen minus Luecke der App = Engine-Pfad
    (``_simulate_bucket_path``, ein Bucket mit dem Satz des Finanzvermoegens)."""
    from services.portfolio_engine import BUCKET_FIELDS
    from services.portfolio_engine_mc_simulation import _simulate_bucket_path

    start, months = DAYS[day]
    nets = [_net(start + i, start, months) for i in range(15)]
    rate = _consumable_rate()
    engine, _ = _simulate_bucket_path(
        start_values={k: (DEPOT + KONTO if k == "equities" else 0) for k in BUCKET_FIELDS},
        returns_by_asset={k: (int(rate * 10_000) if k == "equities" else 0) for k in BUCKET_FIELDS},
        cashflow_series_rappen=nets, targets={k: (10_000 if k == "equities" else 0) for k in BUCKET_FIELDS},
        minimums={k: 0 for k in BUCKET_FIELDS}, maximums={k: 10_000 for k in BUCKET_FIELDS},
        start_year=start, rebalance_mode="none")
    series, _ = _oracle(nets, months)
    assert [v - FOUNDATION for v in series] == engine
    assert engine[-1] < 0  # die Luecke ist im Engine-Pfad negativ gefuehrt


SYN_PRELUDE = r"""
var TERMS=null;
function projectionYearLabels(r,y,l){return l;}
function projectionSeriesCagrBps(){return 0;}
function activeClientCashflowProjection(){return TERMS?{depletion_terms:TERMS}:{};}
"""


def _syn(flows, start=1_000_000, tail="return p;", terms=True):
    from core.depletion_display import ist_depletion_terms

    labels = [str(2027 + i) for i in range(len(flows) + 1)]
    comps = json.dumps([{"recurringNetRappen": f, "capitalNetRappen": 0, "netCashflowRappen": f} for f in flows])
    return run_js(("buildBaselineProjectionFromComponentSeries",), (
        f"TERMS={json.dumps(ist_depletion_terms() if terms else None)};"
        f"var p=buildBaselineProjectionFromComponentSeries({start},{comps},0,{json.dumps(labels)},"
        "{consumableReturnBps:0});p.currency='CHF';" + tail
    ), prelude=SYN_PRELUDE + _module() + DOM)


def test_inflow_repays_the_gap_first_like_the_engine():
    from services.portfolio_engine import BUCKET_FIELDS
    from services.portfolio_engine_mc_simulation import _simulate_bucket_path

    flows = [-400_000, -400_000, -400_000, 300_000, -50_000]
    out = _syn(flows)
    engine, _ = _simulate_bucket_path(
        start_values={k: (1_000_000 if k == "liquidity" else 0) for k in BUCKET_FIELDS},
        returns_by_asset={k: 0 for k in BUCKET_FIELDS}, cashflow_series_rappen=flows,
        targets={k: (10_000 if k == "liquidity" else 0) for k in BUCKET_FIELDS},
        minimums={k: 0 for k in BUCKET_FIELDS}, maximums={k: 10_000 for k in BUCKET_FIELDS},
        start_year=2027, rebalance_mode="none")
    assert out["seriesRappen"] == engine == [1_000_000, 600_000, 200_000, -200_000, 100_000, 50_000]
    assert out["fundingGapCumulativeRappen"] == [0, 0, 0, 200_000, 0, 0]


# ---------------------------------------------------------------------------
# A1216-01: Darstellung (Kachel, Hinweis, Tooltip, Kurve) aus den Server-Vorlagen
# ---------------------------------------------------------------------------

SHOW = (
    "renderCurrentWealthOnlyProjectionSummary(p);var ds={__ist:p};"
    "return {tile:document.getElementById('ub-ist-terminal').textContent,"
    "gap:(document.getElementById('ub-ist-gap')||{}).textContent,"
    "note:document.getElementById('ub-projection-note').textContent,"
    "dep:(document.getElementById('ub-projection-depletion')||{}).textContent,"
    "tips:p.labels.map(function(_,i){return istDepletionTooltipLines(ds,i)||null;}),k:p.seriesK};"
)


def test_tile_note_and_tooltip_show_depletion_and_gap(api):
    """Persona A, 02.01.2027: «Finanzvermoegen aufgebraucht bis Ende 2040»,
    Luecke 2040 = 24'583, 2041 = 38'400, kumuliert 62'983, Terminal 572'017."""
    cid, mid = persona_a(api)
    projection = _projection(api, cid, mid)
    if projection["start_year"] != 2027 or projection["first_year_months"] != 12:
        pytest.skip("Testwerte H-404 gelten fuer den Stichtag 02.01.2027")
    from core.depletion_display import depleted_gap_text

    out = _run_app(api, cid, mid, projection, 15, SHOW)
    assert out["tile"] == "CHF 572'017"
    assert out["gap"] == depleted_gap_text(2040, 6_298_326) == "aufgebraucht bis Ende 2040 · Finanzierungslücke CHF 62'983"
    assert "aufgebraucht" not in out["note"]  # eigener Absatz statt Anhang an den Hinweis
    assert out["dep"] == (
        "Finanzvermögen aufgebraucht bis Ende 2040. Geplante Ausgaben, die das Finanzvermögen nicht mehr "
        "deckt, sind als Finanzierungslücke ausgewiesen und vom Wert abgezogen; die Grafik zeigt kein "
        "Vermögen unter null. Finanzierungslücke 2040: CHF 24'583; Finanzierungslücke kumuliert bis Ende "
        "2041: CHF 62'983.")
    assert out["tips"][:14] == [None] * 14
    assert out["tips"][14] == ["Finanzvermögen aufgebraucht bis Ende 2040", "Finanzierungslücke 2040: CHF 24'583",
                               "Finanzierungslücke kumuliert bis Ende 2040: CHF 24'583"]
    assert out["tips"][15] == ["Finanzierungslücke 2041: CHF 38'400",
                               "Finanzierungslücke kumuliert bis Ende 2041: CHF 62'983"]
    # Angezeigte Summe geht auf: 24'583 + 38'400 = 62'983.
    assert 24_583 + 38_400 == 62_983
    assert out["k"][-1] == 572  # Kurve = Wert nach Abzug der Luecke (Tausend CHF)


def test_no_negative_wealth_is_ever_shown_and_same_year_as_the_pdf_rule():
    from core.depletion_display import depleted_gap_text, depletion_note

    out = _syn([-400_000] * 4, tail=SHOW.replace("renderCurrentWealthOnlyProjectionSummary(p);", (
        "document.getElementById('ub-ist-terminal').textContent='CHF -6\\'000';renderIstDepletionSummary(p);"
        "renderIstDepletionComparison(p);var aa=document.getElementById('aa-proj-current-wealth').textContent;"
    )).replace("return {", "return {aa:aa,s:p.seriesRappen,"))
    assert out["s"] == [1_000_000, 600_000, 200_000, -200_000, -600_000]
    labels = [str(2027 + i) for i in range(5)]
    phrase = depletion_note(labels, out["s"])  # PDF/Kachel-Regel (core.depletion_display)
    assert phrase == "Vermögen aufgebraucht bis Ende 2029"
    # statt «CHF -6'000»: Verzehrjahr (Engine-Reihe, nicht Wanduhr) und Luecke bis Horizontende
    assert out["tile"] == out["aa"] == depleted_gap_text(2029, 600_000)
    assert out["k"] == [10, 6, 2, 0, 0]
    assert out["gap"] == ""  # kein zweiter Ausweis unter dem Verzehrtext
    assert out["tips"][3] == [phrase, "Finanzierungslücke 2029: CHF 2'000",
                              "Finanzierungslücke kumuliert bis Ende 2029: CHF 2'000"]
    assert not any("-" in line for tip in out["tips"] if tip for line in tip)


def test_gap_from_start_without_financial_wealth():
    out = _syn([-100_000, -100_000], start=0, tail=SHOW.replace(
        "renderCurrentWealthOnlyProjectionSummary(p);", "renderIstDepletionSummary(p);"))
    assert out["tips"][1] == ["Finanzierungslücke ab 2027", "Finanzierungslücke 2027: CHF 1'000",
                              "Finanzierungslücke kumuliert bis Ende 2027: CHF 1'000"]
    assert out["gap"] == ""
    assert out["tile"] == "Finanzierungslücke ab 2027 · Finanzierungslücke kumuliert bis Ende 2028: CHF 2'000"


def test_without_server_terms_the_tile_fails_closed():
    out = _syn([-400_000] * 4, terms=False, tail=(
        "document.getElementById('ub-ist-terminal').textContent='CHF 0';renderIstDepletionSummary(p);"
        "return [document.getElementById('ub-ist-terminal').textContent,istDepletionTooltipLines({__ist:p},3)||null];"))
    assert out == ["—", None]


def test_frontend_has_no_second_text_source():
    """Die Worte stehen nur in core.depletion_display; Modul und Tooltip setzen
    nur Jahr und Betrag ein. Der alte Tooltip-Satz ohne Jahr und Betrag ist weg."""
    code = re.sub(r"/\*.*?\*/|//[^\n]*", "", _module(), flags=re.S)
    assert not re.search(r"aufgebraucht|Finanzierungsl|Verm(ö|oe)gen|Sockel", code, re.IGNORECASE)
    bundle = html()
    assert "nur noch Immobilien-Sockel" not in bundle and "'⚠ Vermögen aufgebraucht'" not in bundle
    assert "istDepletionTooltipLines(ctx&&ctx.dataset,ctx&&ctx.dataIndex)" in bundle
    assert html().count('<script src="./ist-projection-depletion.js"></script>') == 1


# ---------------------------------------------------------------------------
# A1216-03: eine Zielauswahl (Engine), kein Duplikat
# ---------------------------------------------------------------------------


def test_ist_horizon_uses_the_engine_goal_selection_and_validation(api, stichtag):
    """Ein Ziel mit unbekanntem Zieltyp sperrt die Engine (GoalInputError); der
    IST-Horizont nahm es vorher ohne Pruefung mit (200). Jetzt dieselbe Sperre."""
    import services.ist_projection_horizon as iph
    from services import portfolio_engine

    cid, mid = persona_a(api)
    assert api.get(f"/clients/{cid}/cashflow-projection?mandate_id={mid}").status_code == 200
    with api.sf() as session:
        session.execute(text("UPDATE goals SET goal_type='Unbekannt' WHERE mandate_id=:m"), {"m": mid})
        session.commit()
    resp = api.get(f"/clients/{cid}/cashflow-projection?mandate_id={mid}")
    assert resp.status_code == 422 and "unbekannter Zieltyp" in resp.text
    assert iph.allocation_goals is portfolio_engine.allocation_goals


# ---------------------------------------------------------------------------
# A1216-04: Jahresachse nach der Reihe, nicht nach der Wanduhr
# ---------------------------------------------------------------------------

CLOCK_2028 = r"""
var __RealDate=Date;
Date=function(a){return arguments.length?new __RealDate(a):new __RealDate('2028-01-01T00:00:00Z');};
Date.now=function(){return new __RealDate('2028-01-01T00:00:00Z').getTime();};
var CP=null;
function activeClientCashflowProjection(){return CP;}
function simulationPayload(){return null;}
"""


def test_year_axis_follows_the_series_start_year_not_the_wall_clock():
    out = run_js(("projectionYearLabels",), (
        "CP={start_year:2027,years:[{year:2027},{year:2028}]};var a=projectionYearLabels(null,2,null);"
        "CP=null;var b=projectionYearLabels(null,2,null);return [a,b,new Date().getFullYear()];"
    ), prelude=CLOCK_2028)
    assert out == [["2027", "2028", "2029"], ["2028", "2029", "2030"], 2028]


# ---------------------------------------------------------------------------
# A1216-05: Nachladen (Mandat im Schluessel, begrenzter Neuversuch, Beschriftung)
# ---------------------------------------------------------------------------

RELOAD = r"""
var currentClientId='cl-a', currentMandateId='m-a', cashflowIndexationOn=true, CALLS=[], DRAWN=0, PENDING=[];
var currentCashflowProjection={client_id:'cl-a',start_year:2027,years:[{year:2027}],_mid:'m-a'};
function activeMandateParam(mid){return mid?'mandate_id='+mid:'';}
function clientScopedProjection(p,cid){return p&&p.client_id===cid?p:null;}
function refreshBaselineChartFromClientData(){DRAWN++;}
function renderIstProjectionChart(){DRAWN++;}
function loadIstHorizonOverride(){return null;}
function lifeExpectancyNa(){return '';}
var API={get:function(url){CALLS.push(url);var h={};PENDING.push(h);
  return {then:function(f){h.ok=f;return {catch:function(g){h.err=g;}};}};}};
function answer(resp){var h=PENDING.shift();h.ok(resp);}
function fail(){var h=PENDING.shift();h.err(new Error('netz'));}
"""


def _series(n, mid):
    return json.dumps({"client_id": "cl-a", "start_year": 2027, "_mid": mid,
                       "years": [{"year": 2027 + i} for i in range(n)]})


def test_reload_key_contains_the_mandate():
    out = run_js((), (
        "requestCashflowProjectionYears(16);answer(" + _series(16, "m-a") + ");"
        "currentCashflowProjection=" + _series(15, "m-b") + ";requestCashflowProjectionYears(16);"
        "return CALLS;"
    ), prelude=RELOAD + _module())
    assert out == ["/clients/cl-a/cashflow-projection?mandate_id=m-a&horizon_years=16",
                   "/clients/cl-a/cashflow-projection?mandate_id=m-b&horizon_years=16"]


def test_reload_retries_once_after_an_error_and_never_loops():
    out = run_js((), (
        "requestCashflowProjectionYears(16);requestCashflowProjectionYears(16);fail();"
        "var afterFirst={calls:CALLS.length,drawn:DRAWN};"
        "requestCashflowProjectionYears(16);fail();requestCashflowProjectionYears(16);requestCashflowProjectionYears(16);"
        "return {afterFirst:afterFirst,calls:CALLS.length,drawn:DRAWN,pending:PENDING.length};"
    ), prelude=RELOAD + _module())
    # waehrend der Abfrage keine zweite; nach dem Fehler genau ein weiterer Versuch, danach Ruhe.
    assert out == {"afterFirst": {"calls": 1, "drawn": 0}, "calls": 2, "drawn": 0, "pending": 0}


def test_horizon_label_follows_the_reloaded_series():
    out = run_js(("updateHorizonEffectiveLabel",), (
        "updateHorizonEffectiveLabel();var before=document.getElementById('cf-horizon-eff').textContent;"
        "currentCashflowProjection=" + _series(15, "m-a") + ";updateHorizonEffectiveLabel();"
        "before=document.getElementById('cf-horizon-eff').textContent;"
        "requestCashflowProjectionYears(16);answer(" + _series(16, "m-a") + ");"
        "return [before,document.getElementById('cf-horizon-eff').textContent,DRAWN];"
    ), prelude=RELOAD + _module())
    assert out == ["= bis 2041 (15 J.) · auto", "= bis 2042 (16 J.) · auto", 2]
