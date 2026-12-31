"""K-25a: Sharpe-Ratio mit dem risikofreien Satz aus der wirksamen CMA.

Befund (Käuferprüfung H-282): App-Projektion, Anlagestrategie-PDF und der
Rückfall im Backtest rechneten mit festen 80 bps. Massgebend ist die
Liquiditätsrendite der Kapitalmarktannahmen, mit der die Engine rechnet.
Nachrechnung: Sharpe = (mu - 125) / sigma exakt bei einer Liquiditätsrendite
von 1.25 %; ohne Satz gibt es keine Sharpe-Ratio (kein Ersatzwert).
"""
from __future__ import annotations

import datetime
import json
import shutil
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest
from reportlab.platypus import Paragraph, Table
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from database import Base  # noqa: E402
from models.allocation import CapitalMarketAssumption  # noqa: E402
from schemas.allocation import MonteCarloResponse  # noqa: E402
from services.backtest_strategy import (  # noqa: E402
    _resolve_risk_free_reference,
    compute_metrics,
    compute_metrics_daily,
)
from services.pdf.base import AnlagestrategieData  # noqa: E402
from services.pdf.components.backtest_metrics import make_backtest_metrics_table  # noqa: E402
from services.pdf.components.sollist_vergleich import make_sollist_kennzahlen_table  # noqa: E402
from services.sharpe_reference import (  # noqa: E402
    REASON_NO_CMA,
    REASON_NO_VALUE,
    risk_free_reference_from_cma,
    sharpe_ratio,
)
from tests.monolith_source import FRONTEND_DIR, read_monolith_bundle  # noqa: E402

MU, SIGMA, RF = 437, 912, 125  # bps: Rendite, Volatilität, Liquiditätsrendite 1.25 %


def _now() -> str:
    return datetime.datetime.now(datetime.UTC).isoformat().replace("+00:00", "Z")


@pytest.fixture()
def session_factory(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'k25a.db'}", connect_args={"check_same_thread": False})
    factory = sessionmaker(autocommit=False, autoflush=False, expire_on_commit=False, bind=engine)
    Base.metadata.create_all(bind=engine)
    try:
        yield factory
    finally:
        Base.metadata.drop_all(bind=engine)
        engine.dispose()


def _text(flowables) -> str:
    parts: list[str] = []
    for flowable in flowables:
        if isinstance(flowable, Paragraph):
            parts.append(flowable.getPlainText())
        elif isinstance(flowable, Table):
            for row in flowable._cellvalues:
                parts.extend(c.getPlainText() if isinstance(c, Paragraph) else str(c) for c in row)
    return "\n".join(parts)


# ---------------------------------------------------------------- Quelle ----


def test_reference_takes_liquidity_return_of_the_cma_and_names_the_source():
    cma = SimpleNamespace(liquidity_return_bps=RF, assumption_set_name="Haus 2026", jurisdiction="CH")
    ref = risk_free_reference_from_cma(cma)
    assert ref["risk_free_bps"] == 125
    assert ref["risk_free_source"] == "Liquiditätsrendite der Kapitalmarktannahmen «Haus 2026» (CH)"
    assert ref["risk_free_missing_reason"] is None
    # Nachrechnung: (437 - 125) / 912 = 0.342105...
    assert sharpe_ratio(MU, SIGMA, ref["risk_free_bps"]) == (MU - 125) / SIGMA
    assert sharpe_ratio(MU, SIGMA, ref["risk_free_bps"]) != (MU - 80) / SIGMA


def test_reference_is_fail_closed_without_cma_or_value():
    assert risk_free_reference_from_cma(None) == {
        "risk_free_bps": None, "risk_free_source": None, "risk_free_missing_reason": REASON_NO_CMA,
    }
    missing = risk_free_reference_from_cma(SimpleNamespace(liquidity_return_bps=None))
    assert missing["risk_free_bps"] is None
    assert missing["risk_free_missing_reason"] == REASON_NO_VALUE
    assert sharpe_ratio(MU, SIGMA, None) is None


def test_zero_and_negative_rates_are_values_not_gaps():
    assert risk_free_reference_from_cma(SimpleNamespace(liquidity_return_bps=0))["risk_free_bps"] == 0
    negative = risk_free_reference_from_cma(SimpleNamespace(liquidity_return_bps=-75))
    assert negative["risk_free_bps"] == -75
    assert sharpe_ratio(MU, SIGMA, -75) == (MU + 75) / SIGMA


# ------------------------------------------------------------- Backtest ----


def test_backtest_resolves_rate_from_effective_cma_without_default(session_factory):
    now = _now()
    with session_factory() as s:
        empty = _resolve_risk_free_reference(s)
        assert empty["risk_free_bps"] is None  # frueher: 80 bps Ersatzwert
        assert empty["risk_free_missing_reason"] == REASON_NO_CMA
        s.add(CapitalMarketAssumption(
            id=str(uuid.uuid4()), valid_from=now, is_current=1, liquidity_return_bps=RF,
            assumption_set_name="Haus 2026", created_by="t", created_at=now, updated_at=now,
        ))
        s.commit()
        ref = _resolve_risk_free_reference(s)
        assert ref["risk_free_bps"] == 125
        assert "Haus 2026" in ref["risk_free_source"]


def test_backtest_uses_the_cma_of_the_mandate_jurisdiction(session_factory):
    now = _now()
    with session_factory() as s:
        for jurisdiction, rate in (("CH", 40), ("DE", 210)):
            s.add(CapitalMarketAssumption(
                id=str(uuid.uuid4()), valid_from=now, is_current=1, liquidity_return_bps=rate,
                jurisdiction=jurisdiction, created_by="t", created_at=now, updated_at=now,
            ))
        s.commit()
        de = SimpleNamespace(jurisdiction="DE", tenant_id=None)
        ch = SimpleNamespace(jurisdiction=None, tenant_id=None)
        assert _resolve_risk_free_reference(s, de)["risk_free_bps"] == 210  # frueher fest "CH"
        assert _resolve_risk_free_reference(s, ch)["risk_free_bps"] == 40


def test_backtest_metrics_sharpe_exact_and_none_without_rate():
    path = [(2019, 100_000_00), (2020, 110_000_00), (2021, 104_500_00), (2022, 117_040_00)]
    returns = [1000, -500, 1200]
    with_rate = compute_metrics(path, returns, risk_free_bps=RF)
    # [INT] H-294 C294-02: Mittel / Standardabweichung der Ueberrenditen
    # (vorher CAGR minus Satz durch Volatilitaet).
    excess = [r - 125 for r in returns]
    mean = sum(excess) / len(excess)
    sd = (sum((e - mean) ** 2 for e in excess) / (len(excess) - 1)) ** 0.5
    expected = int(round(mean / sd * 100))
    assert with_rate["sharpe_x100"] == expected
    assert with_rate["risk_free_bps"] == 125
    assert with_rate["sharpe_x100"] != compute_metrics(path, returns, risk_free_bps=80)["sharpe_x100"]
    without = compute_metrics(path, returns, risk_free_bps=None)
    assert without["sharpe_x100"] is None
    assert without["cagr_bps"] == with_rate["cagr_bps"]  # uebrige Kennzahlen bleiben
    daily = compute_metrics_daily(
        [(2020.0, 100_000_00), (2020.5, 103_000_00), (2021.0, 101_000_00), (2021.5, 108_000_00)],
        [300, -194, 693], risk_free_bps=None,
    )
    assert daily["sharpe_x100"] is None


def test_metric_functions_have_no_default_rate():
    with pytest.raises(TypeError):
        compute_metrics([(2020, 1), (2021, 2)], [10])  # type: ignore[call-arg]
    with pytest.raises(TypeError):
        compute_metrics_daily([(2020.0, 1), (2021.0, 2)], [10])  # type: ignore[call-arg]


def test_backtest_pdf_table_shows_rate_or_dash():
    metrics = {"sharpe_x100": 34, "risk_free_bps": RF}
    text = _text([make_backtest_metrics_table(metrics)])
    assert "Sharpe-Ratio (risikofrei 1.25 %, Liquiditätsrendite der Kapitalmarktannahmen)" in text
    assert "0.34" in text
    none = _text([make_backtest_metrics_table({"sharpe_x100": None, "risk_free_bps": None})])
    # [INT] #1102/H-294 C294-03: «nicht messbar» statt «—», Zeile «Jahresend-Drawdown».
    sharpe_line = none.split("Sharpe-Ratio")[1].split("Maximaler Verlust (Jahresendwerte)")[0]  # pk69c
    assert sharpe_line.strip() == "nicht messbar"


# ------------------------------------------------------------------- PDF ----


def _kennzahlen(**overrides):
    kwargs = dict(
        target_median_end_rappen=250_000_00, target_p90_end_rappen=320_000_00,
        target_p10_end_rappen=190_000_00, current_median_end_rappen=230_000_00,
        current_p90_end_rappen=300_000_00, current_p10_end_rappen=170_000_00,
        target_cagr_bps=MU, current_cagr_bps=300,
        target_volatility_1y_bps=SIGMA, current_volatility_1y_bps=800,
    )
    kwargs.update(overrides)
    return make_sollist_kennzahlen_table(**kwargs)


def test_pdf_sharpe_uses_the_passed_rate_and_shows_rate_and_source():
    text = _text(_kennzahlen(
        risk_free_bps=RF,
        risk_free_source="Liquiditätsrendite der Kapitalmarktannahmen «Haus 2026» (CH)",
    ))
    # (437 - 125) / 912 = 0.3421 -> 0.34; (300 - 125) / 800 = 0.21875 -> 0.22
    assert "Rendite/Risiko (Sharpe, risikofrei 1.25 %)" in text
    sharpe_cells = text.split("Rendite/Risiko (Sharpe, risikofrei 1.25 %)")[1].split("\n")[1:3]
    assert sharpe_cells == ["0.34", "0.22"]
    # mit festen 80 bps waeren es 0.39 und 0.28
    # pk69e (A1182b P3-6): im Kunden-PDF ohne internen Namen des Annahmen-Sets;
    # die Berater-App zeigt die volle Quelle (unten).
    assert "Risikofreier Satz 1.25 %: Liquiditätsrendite der Kapitalmarktannahmen." in text
    assert "Haus 2026" not in text


def test_pdf_shows_no_sharpe_and_the_reason_without_rate():
    text = _text(_kennzahlen())  # kein Satz uebergeben: kein Default mehr
    sharpe_cells = text.split("Rendite/Risiko (Sharpe)")[1].split("\n")[1:3]
    assert sharpe_cells == ["—", "—"]
    assert "Sharpe-Ratio nicht ausgewiesen:" in text
    assert "0.8 %" not in text
    with_reason = _text(_kennzahlen(risk_free_missing_reason=REASON_NO_VALUE))
    assert REASON_NO_VALUE in with_reason


def test_pdf_formula_and_reason_match_the_shared_definition():
    from services.pdf.components import sollist_vergleich as component
    from services.sharpe_reference import REASON_NOT_IN_RUN

    assert component._REASON_NOT_IN_RUN == REASON_NOT_IN_RUN
    for args in ((MU, SIGMA, RF), (MU, SIGMA, None), (None, SIGMA, RF), (MU, 0, RF), (MU, SIGMA, -75)):
        assert component._sharpe_ratio(*args) == sharpe_ratio(*args)


def test_pdf_data_has_no_default_rate():
    data = AnlagestrategieData(target_allocation_bps={}, cma_expected_return_bps=0, cma_expected_vol_bps=0,
                               horizon_years=10)
    assert data.risk_free_bps is None


# ---------------------------------------------------------------- Engine ----


def test_monte_carlo_payload_carries_rate_and_source_of_its_cma():
    import inspect

    from services import portfolio_engine_mc_simulation as mc_module

    source = inspect.getsource(mc_module._run_allocation_monte_carlo)
    assert "**risk_free_reference_from_cma(cma)," in source
    fields = MonteCarloResponse.model_fields
    for name in ("risk_free_bps", "risk_free_source", "risk_free_missing_reason",
                 "target_volatility_1y_bps", "current_volatility_1y_bps"):
        assert name in fields, name
        assert fields[name].default is None


def test_generated_strategy_reports_cma_rate_end_to_end(session_factory, monkeypatch):
    """Ganzer Lauf: Liquiditätsrendite 1.25 % in der CMA -> Lauf weist 125 bps
    aus, und die Sharpe-Ratio aus Median-Rendite und simulierter Volatilität
    ist exakt (mu - 125) / sigma."""
    import services.portfolio_engine as pe
    import services.portfolio_engine_house_matrix as hm
    from models.clients import Client
    from models.mandates import Mandate
    from models.profiling import RiskAssessment
    from models.users import User
    from models.wealth import Goal, WealthPosition
    from tests.risk_fixture_helpers import (
        CURRENT_RISK_SCHEMA_MARKERS,
        add_current_risk_answers,
        derive_current_risk_fields,
    )

    monkeypatch.setattr(hm, "RUNTIME_SEED_FEE_MODEL_JSON", '{"default_advisory_fee_bps": 75}')
    now = _now()
    client_id, mandate_id, assessment_id = (str(uuid.uuid4()) for _ in range(3))
    with session_factory() as s:
        s.add(User(id="adv", username="adv", password_hash="h", full_name="Adv", role="advisor",
                   is_active=1, created_at=now, updated_at=now))
        s.add(Client(id=client_id, client_number="C-1", first_name="T", last_name="X",
                     advisor_id="adv", created_at=now, updated_at=now))
        s.add(Mandate(id=mandate_id, client_id=client_id, mandate_number="M-1",
                      mandate_type="Anlageberatung", opened_at=now, created_at=now, updated_at=now))
        s.add(WealthPosition(
            id=str(uuid.uuid4()), client_id=client_id, currency="CHF", is_active=1,
            created_at=now, updated_at=now, label="Depot", position_type="Depot",
            assignment="Beratungsvermögen", current_value_rappen=1_000_000_00,
            alloc_equities_bps=5000, alloc_bonds_bps=3500, alloc_real_estate_bps=500,
            alloc_alternatives_bps=500, alloc_liquidity_bps=500,
        ))
        s.add(Goal(
            id=str(uuid.uuid4()), client_id=client_id, mandate_id=mandate_id, rank=1, weight_bps=5000,
            goal_scope="Beratungsvermögen", value_mode="nominal", hardness="Primär", is_ongoing=0,
            is_active=1, created_at=now, updated_at=now, goal_family="Vermögen",
            goal_type="Vermögensziel", label="V", target_wealth_rappen=1_400_000_00,
            target_date=f"{datetime.date.today().year + 12}-12-31",
        ))
        s.add(RiskAssessment(
            id=assessment_id, mandate_id=mandate_id, version=1, is_current=1, valid_from=now[:10],
            **derive_current_risk_fields(
                q_income_points=4, q_obligations_points=4, q_savings_points=9, q_wealth_points=9,
                investment_horizon_label="Mehr als 12 Jahre", q_investment_goal_points=3,
                q_risk_preference_points=3, q_risk_behavior_points=3,
            ),
            is_overridden=0, **CURRENT_RISK_SCHEMA_MARKERS, assessed_at=now, assessed_by="adv",
            created_at=now, updated_at=now,
        ))
        s.flush()
        add_current_risk_answers(s, assessment_id, now)
        s.commit()
        pe.ensure_runtime_reference_data(s, "adv")
        s.commit()
        for row in s.query(CapitalMarketAssumption).filter_by(is_current=1):
            row.liquidity_return_bps = RF
        s.commit()
        mandate = s.query(Mandate).filter(Mandate.id == mandate_id).one()
        prefs = {k: {} for k in ("policy", "tilts", "product", "limits", "geo", "assetClasses")}
        prefs["simulation"] = {"monteCarloRuns": 500}
        result = pe.generate_target_allocation(s, mandate, "adv", preferences=prefs)
        s.commit()
    mc = result["monte_carlo"]
    assert mc["risk_free_bps"] == 125
    assert mc["risk_free_source"].startswith("Liquiditätsrendite der Kapitalmarktannahmen")
    assert mc["risk_free_missing_reason"] is None
    mu, sigma = mc["target_annualized_return_p50_bps"], mc["target_volatility_1y_bps"]
    assert sigma > 0
    assert sharpe_ratio(mu, sigma, mc["risk_free_bps"]) == (mu - 125) / sigma
    # Das API-Schema reicht Satz, Quelle und die simulierte Volatilität durch.
    api = MonteCarloResponse.model_validate(mc).model_dump()
    assert (api["risk_free_bps"], api["target_volatility_1y_bps"]) == (125, sigma)
    assert api["risk_free_source"] == mc["risk_free_source"]


# -------------------------------------------------------------------- App ----


def _node(code: str):
    if shutil.which("node") is None:
        pytest.skip("node binary not available")
    with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as handle:
        handle.write(code)
        path = handle.name
    try:
        out = subprocess.run(["node", path], capture_output=True, text=True, encoding="utf-8", timeout=60)
    finally:
        Path(path).unlink(missing_ok=True)
    assert out.returncode == 0, out.stderr
    # Bildschirm-Typografie setzt geschuetzte Leerzeichen vor "%"; fuer den
    # Textvergleich auf normale Leerzeichen abbilden.
    line = out.stdout.strip().splitlines()[-1].replace("\u202f", " ").replace("\u00a0", " ")
    return json.loads(line)


APP_HARNESS = r"""
var NODES={};
function mk(id){var n={id:id,textContent:'',style:{},children:[],appendChild:function(c){this.children.push(c);if(c.id)NODES[c.id]=c;}};if(id)NODES[id]=n;return n;}
var head=mk('head'),row={firstElementChild:head};
mk('aa-proj-sharpe').parentNode=row;mk('aa-proj-current-sharpe').parentNode=row;
var window={matchMedia:function(){return {matches:false};}};
var document={documentElement:{},querySelectorAll:function(){return [];},
  getElementById:function(id){return NODES[id]||null;},createElement:function(){return mk('');}};
function getComputedStyle(){return {getPropertyValue:function(){return '#ffffff';}};}
"""


def _app(script: str):
    code = (
        (FRONTEND_DIR / "presentation-rounding.js").read_text(encoding="utf-8") + APP_HARNESS
        + (FRONTEND_DIR / "aa-chart.js").read_text(encoding="utf-8")
        + "\nvar __r=(function(){" + script + "})();\nconsole.log(JSON.stringify(__r));"
    )
    return _node(code)


def test_app_sharpe_uses_run_rate_exactly():
    out = _app(
        "var mc={target_annualized_return_p50_bps:437,current_annualized_return_p50_bps:300,"
        "current_volatility_1y_bps:800,risk_free_bps:125,"
        "risk_free_source:'Liquiditätsrendite der Kapitalmarktannahmen «Haus 2026» (CH)'};"
        "var r=aaSharpeApply(mc,912);"
        "return {r:r,soll:NODES['aa-proj-sharpe'].textContent,ist:NODES['aa-proj-current-sharpe'].textContent,"
        "note:NODES['aa-proj-sharpe-rate'].textContent,label:aaSharpeLabel(mc),"
        "raw:aaSharpeRatio(437,912,125),neg:aaSharpeRatio(437,912,-75),zero:aaSharpeRatio(437,912,0)};"
    )
    assert out["raw"] == (437 - 125) / 912
    assert out["r"] == [(437 - 125) / 912, (300 - 125) / 800]
    assert (out["soll"], out["ist"]) == ("0.34", "0.22")  # mit festen 80 bps: 0.39 / 0.28
    assert out["note"] == (
        "Risikofreier Satz 1.25 %: Liquiditätsrendite der Kapitalmarktannahmen «Haus 2026» (CH)."
    )
    assert out["label"].startswith("Sharpe-Ratio (risikofrei 1.25 %; Liquiditätsrendite")
    assert out["neg"] == (437 + 75) / 912
    assert out["zero"] == 437 / 912


def test_app_shows_no_sharpe_and_reason_without_rate():
    out = _app(
        "var mc={target_annualized_return_p50_bps:437,current_annualized_return_p50_bps:300,"
        "current_volatility_1y_bps:800};var r=aaSharpeApply(mc,912);"
        "var mc2={risk_free_bps:null,risk_free_missing_reason:'Grund X'};aaSharpeApply(mc2,912);"
        "return {r:r,soll:NODES['aa-proj-sharpe'].textContent,note:aaSharpeNote(mc),note2:aaSharpeNote(mc2),"
        "label:aaSharpeLabel(mc),nullmu:aaSharpeRatio(null,912,125)};"
    )
    assert out["r"] == [None, None]
    assert out["soll"] == "—"
    assert out["note"].startswith("Sharpe-Ratio nicht ausgewiesen: Der Berechnungslauf enthält keinen")
    assert out["note2"] == "Sharpe-Ratio nicht ausgewiesen: Grund X"
    assert out["label"] == "Sharpe-Ratio"
    assert out["nullmu"] is None


def test_app_has_no_fixed_rate_left():
    bundle = read_monolith_bundle()
    assert "_RF_BPS" not in bundle
    assert "risikofrei 0.8" not in bundle
    assert "aaSharpeApply(mc,_tVol)" in bundle
    # [INT] #1102: null-Kennzahlen generisch «nicht messbar» (row.k), Sharpe-Titel mit Satz.
    assert "{k:'sharpe_x100', label:aaSharpeLabel(data)," in bundle
    assert "var na = c.metrics[row.k] == null" in bundle


def test_historical_rate_is_labelled_as_such_not_as_cma():
    """[INT] K-25a x H-292 BT-05: im Backtest ist der Satz die historische
    Liquiditaetsrendite derselben Periode (Mittel p.a.), nicht die CMA."""
    path = [(2019, 100_000_00), (2020, 110_000_00), (2021, 104_500_00), (2022, 117_040_00)]
    m = compute_metrics(path, [1000, -500, 1200], risk_free_bps=[100, 50, 150])
    assert m["risk_free_bps"] == 100
    assert m["risk_free_basis"] == "historical_liquidity_same_period"
    text = _text([make_backtest_metrics_table(m)])
    assert "Sharpe-Ratio (risikofrei Ø 1.00 %, historische Liquiditätsrendite derselben Periode)" in text
    assert "Kapitalmarktannahmen" not in text
    without = compute_metrics(path, [1000, -500, 1200], risk_free_bps=None)
    assert without["metric_notes"]["sharpe_x100"] == "Kein risikofreier Satz: Sharpe-Ratio nicht ausgewiesen."
