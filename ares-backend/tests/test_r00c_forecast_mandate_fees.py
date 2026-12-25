"""R-00c (H-307 Q2): Prognose, Monte Carlo und Optimierer netto der Mandatsgebuehren.

Befund (am Code bestaetigt): ``simulate_wealth_paths``, die Berichtssimulation
``_run_allocation_monte_carlo`` und die deterministische Hauptlinie rechneten
mit den Bruttorenditen der Kapitalmarktannahmen. Die Mandatsgebuehren der
Gebuehrenvereinbarung (``optimizer_policies.fee_model_json`` =
``RecommendationRun.fee_assumptions_json``, Quelle des Kostenausweises und des
Backtests) fehlten: Erfolgswahrscheinlichkeiten und Endvermoegen zu hoch.

Orakel (unabhaengig, ohne Produktcode): sigma = 0, mu = 3 %, Kosten 1.2 % p.a.
-> Jahresfaktor 1.03 - 0.012 = 1.018, CAGR 1.80 % (+-0.1 bp), Endwert
W0 * 1.018**T. Mit sigma > 0 auf identischen Seeds (gepaart, H-301 Punkt 4):
Endwert je Pfad netto <= brutto, Erfolgsquote netto <= brutto.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from sqlalchemy.orm import configure_mappers  # noqa: E402

from database import Base  # noqa: E402,F401
from models import allocation, clients, mandates, profiling, review, snapshots, users, wealth  # noqa: E402,F401

configure_mappers()

import services.portfolio_engine_mc_simulation as mc  # noqa: E402
from core.fee_agreement import (  # noqa: E402
    FORECAST_COST_GROSS,
    FORECAST_COST_NET,
    forecast_annual_cost_rate,
    forecast_cost_basis,
)
from models.allocation import CapitalMarketAssumption  # noqa: E402
from services.optimizer import solver  # noqa: E402
from services.optimizer.scenario_engine import simulate_wealth_paths  # noqa: E402
from services.portfolio_engine import BUCKET_FIELDS, PortfolioSummary, _run_allocation_monte_carlo  # noqa: E402

START = 100_000_000  # CHF 1 Mio. in Rappen
YEARS = 10
COMPLETE_120 = json.dumps({
    "default_advisory_fee_bps": 80, "management_fee_bps": 0, "custody_fee_bps": 40,
    "platform_fee_bps": 0, "onboarding_fee_bps": 0, "entry_fee_bps": 0,
})


# ── unabhaengiges Orakel (kein Produktcode) ──────────────────────────────────

def _oracle_end(w0: float, mu: float, cost: float, years: int) -> float:
    value = w0
    for _ in range(years):
        value = value * (1.0 + mu - cost)
    return value


def _oracle_cagr_bps(mu: float, cost: float) -> float:
    return ((1.0 + mu - cost) - 1.0) * 10_000.0


def test_oracle_itself():
    assert _oracle_cagr_bps(0.03, 0.012) == pytest.approx(180.0, abs=1e-9)
    assert _oracle_end(1.0, 0.03, 0.012, 10) == pytest.approx(1.018 ** 10, rel=1e-12)


# ── Kostenbasis: eine Quelle, nichts erfunden ────────────────────────────────

def test_cost_basis_from_complete_fee_agreement():
    basis = forecast_cost_basis(COMPLETE_120)
    assert basis["status"] == FORECAST_COST_NET
    assert basis["annual_cost_bps"] == 120
    assert basis["reason_code"] is None
    assert [c["key"] for c in basis["components"]] == ["default_advisory_fee_bps", "management_fee_bps",
                                                       "custody_fee_bps", "platform_fee_bps"]
    assert forecast_annual_cost_rate(basis) == pytest.approx(0.012, abs=0)
    # Ohne uebergebenen MWST-Status sichtbar «ohne MWST» (R-00c Nachtrag).
    assert basis["label"] == "nach Mandatsgebühren gemäss Vereinbarung (Firmen-Policy, nicht mandatsspezifisch) 1.20 % p.a. ohne MWST"
    assert "MWST-Status der Firma nicht übergeben" in basis["note"]
    assert "Produktkosten (TER) sind nicht abgezogen" in basis["note"]
    assert basis["version"] == "mandate_cost_basis_v1"
    assert len(basis["fee_agreement_sha256"]) == 64


@pytest.mark.parametrize(("raw", "code", "why"), [
    (None, "FORECAST_FEES_NOT_RECORDED", "keine Gebührenvereinbarung erfasst"),
    ("", "FORECAST_FEES_NOT_RECORDED", "keine Gebührenvereinbarung erfasst"),
    ('{"default_advisory_fee_bps": 80}', "FORECAST_FEE_AGREEMENT_INCOMPLETE", "Gebührenvereinbarung unvollständig"),
    ('{"default_advisory_fee_bps": 0.8}', "FORECAST_FEE_AGREEMENT_INVALID", "Gebührenvereinbarung ungültig"),
    ('{"unknown_fee_bps": 5}', "FORECAST_FEE_AGREEMENT_INVALID", "Gebührenvereinbarung ungültig"),
    ("kein json", "FORECAST_FEE_AGREEMENT_INVALID", "Gebührenvereinbarung ungültig"),
])
def test_missing_or_unusable_agreement_stays_gross_and_says_so(raw, code, why):
    basis = forecast_cost_basis(raw)
    assert basis["status"] == FORECAST_COST_GROSS
    assert basis["reason_code"] == code
    assert basis["annual_cost_bps"] == 0
    assert forecast_annual_cost_rate(basis) == 0.0
    assert basis["label"] == f"vor Mandatsgebühren ({why})"
    assert basis["label"] in basis["note"]


def test_transaction_costs_are_shown_not_deducted_and_legacy_aliases_read():
    raw = json.dumps({
        "advisory_fee_bps": 100, "management_fee_bps": 0, "depot_fee_bps": 25, "platform_fee_bps": 0,
        "onboarding_fee_bps": 0, "entry_fee_bps": 0, "transaction_cost_bps": 30,
    })
    basis = forecast_cost_basis(raw)
    assert basis["status"] == FORECAST_COST_NET
    assert basis["annual_cost_bps"] == 125  # Aliase wie Kostenausweis/Backtest
    assert basis["transaction_cost_bps"] == 30
    assert basis["transaction_costs_included"] is False


# ── Szenario-Engine (Optimierer/Solver-Pfade) ────────────────────────────────

def _flat_paths(n_paths: int, years: int, mu: float) -> np.ndarray:
    paths = np.zeros((n_paths, years, 5), dtype=np.float64)
    paths[:, :, :] = 1.0 + mu  # sigma = 0: jeder Bucket waechst exakt mit mu
    return paths


def test_simulate_wealth_paths_sigma_zero_oracle():
    weights = np.array([1.0, 0.0, 0.0, 0.0, 0.0])
    wealth = simulate_wealth_paths(
        initial_wealth_rappen=START, weights=weights, return_paths=_flat_paths(4, YEARS, 0.03),
        cashflow_series_rappen=[0] * YEARS, annual_cost_rate=0.012, retain_scope_context=False,
    )
    expected = _oracle_end(START, 0.03, 0.012, YEARS)
    assert np.allclose(wealth[:, -1], expected, rtol=1e-12, atol=1e-3)
    cagr_bps = ((wealth[0, -1] / START) ** (1.0 / YEARS) - 1.0) * 10_000.0
    assert abs(cagr_bps - 180.0) < 0.1


def test_solver_factors_and_twr_are_net_of_the_same_rate():
    ctx = SimpleNamespace(return_paths=_flat_paths(3, YEARS, 0.03), annual_cost_rate=0.012)
    w = np.array([1.0, 0.0, 0.0, 0.0, 0.0])
    factors = solver._portfolio_return_factors(ctx, w)
    assert np.allclose(factors, 1.018, rtol=0, atol=1e-15)
    twr = solver._annualized_twr_bps_per_path(ctx, w)
    assert np.all(np.abs(twr - 180.0) < 0.1)
    gross = solver._portfolio_return_factors(SimpleNamespace(return_paths=ctx.return_paths, annual_cost_rate=0.0), w)
    assert np.allclose(gross, 1.03, rtol=0, atol=1e-15)


def test_paired_seeds_net_never_above_gross_in_scenario_engine():
    rng = np.random.default_rng(20261223)
    paths = np.exp(rng.normal(0.03, 0.15, size=(2000, YEARS, 5)))
    weights = np.array([0.6, 0.3, 0.05, 0.05, 0.0])
    cash = [-6_000_000] * YEARS
    gross = simulate_wealth_paths(initial_wealth_rappen=START, weights=weights, return_paths=paths,
                                  cashflow_series_rappen=cash, retain_scope_context=False)
    net = simulate_wealth_paths(initial_wealth_rappen=START, weights=weights, return_paths=paths,
                                cashflow_series_rappen=cash, annual_cost_rate=0.012, retain_scope_context=False)
    assert np.all(net[:, -1] <= gross[:, -1])
    assert np.mean(net[:, -1] >= 50_000_000) <= np.mean(gross[:, -1] >= 50_000_000)
    assert np.mean(net[:, -1] >= 50_000_000) < np.mean(gross[:, -1] >= 50_000_000)  # wirkt wirklich


# ── Berichtssimulation (App, Bericht, PDF) ───────────────────────────────────

@pytest.fixture(autouse=True)
def _valuation_date_first_of_january():
    from datetime import date

    from services.valuation_clock import bound_valuation_date

    with bound_valuation_date(date(2026, 1, 1)):
        yield


def _cma(*, return_bps: int, vol_bps: int) -> CapitalMarketAssumption:
    values = {}
    for key in ("bonds_chf_ig", "bonds_fx_hedged", "equity_ch", "equity_intl",
                "real_estate_ch", "alternatives_gold", "liquidity"):
        values[f"{key}_return_bps"] = return_bps
        values[f"{key}_vol_bps"] = vol_bps if key != "liquidity" else 0
    cma = CapitalMarketAssumption(
        id="cma-r00c", assumption_set_name="R00c", version=1, valid_from="2026-01-01", is_current=1,
        correlation_matrix_json="", sub_asset_class_assumptions_json="",
        created_by="test", created_at="2026-01-01T00:00:00.000Z", updated_at="2026-01-01T00:00:00.000Z", **values,
    )
    cma.inflation_path_json = '{"2026": 0}'
    return cma


def _goal(amount_rappen: int):
    return SimpleNamespace(
        id="g-wealth", label="Vermögensziel", goal_type="Vermoegensziel", goal_family="Vermoegen",
        goal_scope="Beratungsvermoegen", rank=1, weight_bps=10_000, hardness="Primaer",
        value_mode="nominal", probability_pct=None, target_amount_rappen=0,
        target_wealth_rappen=amount_rappen, target_return_bps=0, frequency=None,
        start_date=None, target_date=f"{2026 + YEARS - 1}-12-31", horizon_years=YEARS - 1, is_ongoing=0,
    )


def _run(*, cost_basis, vol_bps=0, sims=20, goals=(), bucket="bonds", cashflows=None):
    summary = PortfolioSummary(
        amounts_rappen={key: (START if key == bucket else 0) for key in BUCKET_FIELDS}, total_rappen=START,
    )
    original = mc._monte_carlo_simulations
    mc._monte_carlo_simulations = lambda prefs: sims
    try:
        cashflows = list(cashflows if cashflows is not None else [0] * YEARS)
        return _run_allocation_monte_carlo(
            advisory_summary=summary, cashflow_projection_series_rappen=cashflows,
            goal_inflation_series_bps=[0] * len(cashflows),
            targets={key: (10_000 if key == bucket else 0) for key in BUCKET_FIELDS},
            minimums={key: 0 for key in BUCKET_FIELDS}, maximums={key: 10_000 for key in BUCKET_FIELDS},
            cma=_cma(return_bps=300, vol_bps=vol_bps), goals=list(goals),
            advisory_wealth_rappen=START, total_wealth_rappen=START,
            policy=None, mandate_id="m-r00c",
            simulation_prefs={"transactionCostBps": 0, "rebalanceMode": "calendar"},
            start_year=2026, target_total_rappen=START, cost_basis=cost_basis,
        )
    finally:
        mc._monte_carlo_simulations = original


def test_report_monte_carlo_sigma_zero_oracle():
    out = _run(cost_basis=forecast_cost_basis(COMPLETE_120))
    expected_end = _oracle_end(START, 0.03, 0.012, YEARS)
    assert abs(out["target_p50_series_rappen"][-1] - expected_end) <= YEARS  # Rundung je Jahr <= 1 Rappen
    assert abs(out["current_p50_series_rappen"][-1] - expected_end) <= YEARS  # IST gleich belastet
    assert out["target_annualized_return_p50_bps"] == 180
    assert out["cost_basis"]["status"] == FORECAST_COST_NET


def test_report_monte_carlo_without_agreement_is_gross_and_labelled():
    out = _run(cost_basis=forecast_cost_basis(None))
    assert abs(out["target_p50_series_rappen"][-1] - _oracle_end(START, 0.03, 0.0, YEARS)) <= YEARS
    assert out["target_annualized_return_p50_bps"] == 300
    assert out["cost_basis"]["reason_code"] == "FORECAST_FEES_NOT_RECORDED"
    assert out["cost_basis"]["label"] == "vor Mandatsgebühren (keine Gebührenvereinbarung erfasst)"


def test_gross_without_cost_basis_is_bit_identical_to_gross_basis():
    legacy = _run(cost_basis=None, vol_bps=1200, sims=40)
    gross = _run(cost_basis=forecast_cost_basis(None), vol_bps=1200, sims=40)
    gross.pop("cost_basis")
    gross.pop("comparison_label")  # H-316: Vergleichssatz nur mit Kostenbasis
    assert legacy == gross


def test_report_monte_carlo_paired_success_net_not_above_gross():
    goal = _goal(125_000_000)
    gross = _run(cost_basis=forecast_cost_basis(None), vol_bps=1200, sims=400, goals=[goal])
    net = _run(cost_basis=forecast_cost_basis(COMPLETE_120), vol_bps=1200, sims=400, goals=[goal])
    assert gross["seed"] == net["seed"]  # identische Pfade (gepaart)
    p_gross = gross["goal_summaries"][0]["success_rate_pct"]
    p_net = net["goal_summaries"][0]["success_rate_pct"]
    assert p_net <= p_gross
    assert p_net < p_gross  # Kosten wirken auf die Erfolgsquote
    for key in ("target_p10_series_rappen", "target_p50_series_rappen", "target_p90_series_rappen"):
        assert all(n <= g for n, g in zip(net[key], gross[key])), key


def test_deterministic_main_line_matches_oracle():
    from services.portfolio_engine_mc_simulation import build_deterministic_projection

    summary = PortfolioSummary(
        amounts_rappen={key: (START if key == "bonds" else 0) for key in BUCKET_FIELDS}, total_rappen=START,
    )
    simulation, _scope = build_deterministic_projection(
        advisory_summary=summary, cashflow_projection_series_rappen=[0] * YEARS,
        cma=_cma(return_bps=300, vol_bps=0),
        targets={key: (10_000 if key == "bonds" else 0) for key in BUCKET_FIELDS},
        minimums={key: 0 for key in BUCKET_FIELDS}, maximums={key: 10_000 for key in BUCKET_FIELDS},
        start_year=2026, simulation_prefs={"transactionCostBps": 0, "rebalanceMode": "calendar"},
        target_total_rappen=START, cost_basis=forecast_cost_basis(COMPLETE_120),
    )
    assert abs(simulation["target_mix_series_rappen"][-1] - _oracle_end(START, 0.03, 0.012, YEARS)) <= YEARS
    assert simulation["projection_basis"].endswith("_after_mandate_fees")


# ── Kanaele: derselbe Text in Bericht, PDF und App ───────────────────────────

def test_report_fan_and_reporting_basis_carry_the_cost_basis():
    from services.monte_carlo_paths import report_fan_from_artifact
    from services.portfolio_engine_model_basis import _reporting_cost_basis

    net_basis = forecast_cost_basis(COMPLETE_120)
    out = _run(cost_basis=net_basis)
    fan = report_fan_from_artifact({"monte_carlo": out, "external_reserve_rappen": 0})
    assert fan["cost_disclosure"] == net_basis["note"]
    assert fan["cost_basis_status"] == FORECAST_COST_NET
    reporting = _reporting_cost_basis(out["cost_basis"])
    assert reporting["annual_cost_bps"] == 120
    assert reporting["cost_basis_version"] == "mandate_cost_basis_v1"
    assert reporting["return_measure"] == "twr_after_mandate_fees_pre_rebalancing_cost"
    # brutto: Reporting-Basis unveraendert (bestehende Basen bleiben verified)
    assert _reporting_cost_basis(forecast_cost_basis(None)) == {}
    gross_fan = report_fan_from_artifact({"monte_carlo": _run(cost_basis=forecast_cost_basis(None)),
                                          "external_reserve_rappen": 0})
    assert gross_fan["cost_basis_reason_code"] == "FORECAST_FEES_NOT_RECORDED"
    assert "vor Mandatsgebühren (keine Gebührenvereinbarung erfasst)" in gross_fan["cost_disclosure"]


def _pdf_text_of(flowables) -> str:
    from io import BytesIO

    from pypdf import PdfReader
    from reportlab.lib.pagesizes import A4
    from reportlab.platypus import SimpleDocTemplate

    buffer = BytesIO()
    SimpleDocTemplate(buffer, pagesize=A4).build(list(flowables))
    return " ".join(" ".join((p.extract_text() or "") for p in PdfReader(BytesIO(buffer.getvalue())).pages).split())


@pytest.mark.parametrize("raw", [COMPLETE_120, None])
def test_pdf_states_the_same_cost_basis(raw):
    from services.pdf.components.advisory_palette import make_advisory_styles
    from services.pdf.components.risiko_metriken import make_forecast_fee_scope_note
    from services.pdf.documents.advisory_report import _build_ausgangslage_flowables, _build_goals_flowables

    basis = forecast_cost_basis(raw)
    styles = make_advisory_styles()
    fan = {"cost_disclosure": basis["note"]}
    key = _pdf_text_of(_build_ausgangslage_flowables(
        {"client_info": {"referenzwaehrung": "CHF"}, "wealth_summary": {}, "key_metrics": {"zielerreichung_bps": 8200}},
        styles, cost_note=basis["note"],
    ))
    goals = _pdf_text_of(_build_goals_flowables(
        {"monte_carlo_paths": fan, "goals": [{"goal_id": "g-1", "label": "Hauskauf", "goal_type": "Einmalige_Ausgabe",
                                              "target_amount_rappen": 500_000_00, "probability_bps": 8200,
                                              "status": "erreichbar"}]},
        styles,
    ))
    strategy = _pdf_text_of([make_forecast_fee_scope_note(basis["note"])])
    for text in (key, goals, strategy):
        assert basis["label"] in text
        assert basis["note"] in text


def test_app_shows_the_server_cost_basis():
    import shutil
    import subprocess

    node = shutil.which("node")
    if node is None:
        pytest.skip("node nicht installiert")
    source = (BACKEND_ROOT.parent / "ares-desktop" / "frontend" / "goal-analysis-integrity.js").read_text(encoding="utf-8")
    basis = forecast_cost_basis(None)
    script = source + "\n" + (
        "console.log(JSON.stringify({net:forecastFeeScopeNote({monte_carlo:{cost_basis:%s}}),"
        "gross:forecastFeeScopeNote({monte_carlo:{cost_basis:%s}}),legacy:forecastFeeScopeNote({})}));"
    ) % (json.dumps(forecast_cost_basis(COMPLETE_120)), json.dumps(basis))
    out = json.loads(subprocess.run([node, "-e", script], capture_output=True, text=True, encoding="utf-8",
                                    check=True).stdout)
    assert out["net"] == forecast_cost_basis(COMPLETE_120)["note"]
    assert out["gross"] == basis["note"]
    assert "vor Mandatsgebühren (keine Gebührenvereinbarung erfasst)" in out["gross"]
    assert out["legacy"].startswith("Kosten in der Prognose:")
