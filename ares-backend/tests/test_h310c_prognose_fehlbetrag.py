"""H-310c (Pruefer pruefC, 24.12.): Prognosekosten (#1152) und Zielfehlbetrag (#1154).

Je Befund ein Test, der ohne den Fix rot ist:

* 6.5 Reproduzierbarkeit: ein gespeicherter Lauf ohne ``mandate_cost_basis``
  (vor R-00c gerechnet) wird brutto nachgerechnet, sichtbar «Lauf vor
  Einführung der Kostenbasis berechnet – vor Mandatsgebühren», nie mit der
  heutigen Gebührenvereinbarung der Policy.
* 6.3 Paritaet: der SOLL-Pfad zahlt die Mandatskosten auf derselben Basis wie
  der Kostenausweis (ganzes Beratungsvermoegen = Strategiepfad + Reservekonto),
  im Bericht und im Optimierer.
* 6.6 Ersatz-Kontexte: ohne Kontext des Laufs keine Bruttobewertung.
* 7.5 Eine Auswertung: Erfolgswahrscheinlichkeit, Status und Fehlbetrag P25
  je Ziel aus derselben (Optimierer-)Pfadmenge -- Eigenschaftstest ueber viele
  zufaellige Faelle; «knapp» nie mit «CHF 0» im Abschnitt «Warum ...».
* 7.1 Bezugsgroesse: Zahlungsstrom = Summe aller fehlenden Zahlungen.
* 7.3 Snapshot beim Lesen an Seed, Pfadzahl, Kostenbasis und
  Erfolgswahrscheinlichkeit gebunden.
* Glossar im Bruttolauf «vor Mandatsgebühren».
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

TESTS_DIR = Path(__file__).resolve().parent
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))

from core.fee_agreement import (  # noqa: E402
    FORECAST_COST_BASIS_NOT_RECORDED,
    forecast_annual_cost_rate,
    forecast_cost_basis,
    forecast_fee_on_reserve,
    stored_forecast_cost_basis,
)
from services.optimizer.goal_attribution import (  # noqa: E402
    goal_shortfall_per_path,
    publish_goal_achievability,
    weighted_shortfall_p25,
)
from services.optimizer.goal_liabilities import GoalLiability  # noqa: E402

COMPLETE_120 = json.dumps({
    "default_advisory_fee_bps": 80, "management_fee_bps": 0, "custody_fee_bps": 40,
    "platform_fee_bps": 0, "onboarding_fee_bps": 0, "entry_fee_bps": 0,
})
VAT_810 = {"liable": True, "rate_bps": 810}


# ── 6.5 Altlauf ohne gespeicherte Kostenbasis ───────────────────────────────


@pytest.mark.parametrize("stored", [None, {}, {"engine_version": "stochastic_core_v2"}, {"mandate_cost_basis": None}])
def test_legacy_run_is_gross_with_its_own_reason_never_the_policy(stored):
    basis = stored_forecast_cost_basis(stored)
    assert basis["status"] == "gross_before_mandate_fees"
    assert basis["reason_code"] == FORECAST_COST_BASIS_NOT_RECORDED
    assert basis["label"] == "vor Mandatsgebühren (Lauf vor Einführung der Kostenbasis berechnet)"
    assert "Lauf vor Einführung der Kostenbasis berechnet – vor Mandatsgebühren" in basis["note"]
    assert forecast_annual_cost_rate(basis) == 0.0


def test_stored_basis_is_replayed_verbatim():
    net = forecast_cost_basis(COMPLETE_120, VAT_810)
    assert stored_forecast_cost_basis({"mandate_cost_basis": net}) == net


def test_read_path_never_derives_the_basis_from_the_live_policy():
    """Quelltext der Lese-Strecke: die Kostenbasis kommt nur aus den
    gespeicherten Constraints (Mutation: alte ``or forecast_cost_basis(policy)``-
    Zeile -> rot)."""
    source = (TESTS_DIR.parent / "services" / "portfolio_engine.py").read_text(encoding="utf-8")
    line = next(row for row in source.splitlines() if row.strip().startswith("cost_basis = ") and "_stored_constraints" in row)
    assert "stored_forecast_cost_basis(_stored_constraints)" in line
    assert "fee_model_json" not in line and "forecast_cost_basis(getattr(policy" not in line


# ── 6.3 Kostenbasis mit Reservekonto ────────────────────────────────────────


def test_net_basis_charges_the_reserve_account_and_says_so():
    net = forecast_cost_basis(COMPLETE_120, VAT_810)
    assert forecast_fee_on_reserve(net) is True
    assert "einschliesslich Reservekonto" in net["note"] and "(SOLL und IST gleich" in net["note"]
    legacy_net = {**net, "deduction_rule": "annual_rate_on_start_of_year_wealth_geometric_v1"}
    assert forecast_fee_on_reserve(legacy_net) is False  # v1-Lauf: unveraendert nachgerechnet
    assert forecast_fee_on_reserve(forecast_cost_basis(None)) is False


def test_report_path_fee_base_includes_the_reserve_account():
    """Hand-Orakel ueber die Jahres-Schritt-Funktion des Scope-Pfads: Satz x
    (Strategiepfad + Reservekonto) zu Jahresbeginn."""
    from services.portfolio_engine_mc_simulation import _scope_year_step

    state = [{"equities": 200_000_00, "bonds": 0, "real_estate": 0, "alternatives": 0, "liquidity": 0}, 0]
    fee_out: list[int] = []
    _scope_year_step(state, {"equities": 1.0}, 0, rebalance=None, fee_rate=0.012972, fee_out=fee_out,
                     fee_base_extra=300_000_00)
    assert fee_out == [648_600]  # 0.012972 x CHF 500'000 = CHF 6'486
    assert sum(state[0].values()) == 200_000_00 - 648_600


def test_deterministic_projection_fee_base_includes_the_reserve_account():
    from services.portfolio_engine_mc_simulation import _simulate_bucket_path

    start = {"equities": 0, "bonds": 0, "real_estate": 0, "alternatives": 0, "liquidity": 200_000_00}
    targets = {"equities": 0, "bonds": 0, "real_estate": 0, "alternatives": 0, "liquidity": 10_000}
    paid: list[int] = []
    _simulate_bucket_path(
        start_values=start, returns_by_asset={k: 0 for k in start}, cashflow_series_rappen=[0],
        targets=targets, minimums=targets, maximums=targets, start_year=2026, rebalance_mode="none",
        annual_cost_rate=0.012972, fee_paid_out=paid, fee_base_extra_rappen=[300_000_00, 0],
    )
    assert paid == [648_600]


def test_optimizer_charges_the_reserve_account_like_the_cost_disclosure():
    from mortality.test_optimizer_context import _MockCMA, _MockHouseMatrixRow
    from test_a10_scope_reserve_balance_parity import _floor_ledger, _wealth_2028
    from test_a7_scope_reserve_releases import HORIZON, RESERVE, START

    from services.optimizer import solver

    balance = _floor_ledger().balance_series(HORIZON)

    def context(rate, reserve):
        return solver.build_optimizer_context(
            cma=_MockCMA(), goals=[_wealth_2028(wealth=950_000_00)], house_matrix_row=_MockHouseMatrixRow(),
            score_x10=50, advisory_wealth_rappen=START - RESERVE, cashflow_series_rappen=[0] * HORIZON,
            horizon_years=HORIZON, n_paths=50, seed=42, reserve_balance_series_rappen=reserve, annual_cost_rate=rate,
        )

    charged = context(0.012972, balance).cashflow_series_rappen
    assert list(charged) == [-int(round(balance[t] * 0.012972)) for t in range(HORIZON)]
    assert list(context(0.0, balance).cashflow_series_rappen) == [0] * HORIZON  # brutto: bitgleich
    assert list(context(0.012972, None).cashflow_series_rappen) == [0] * HORIZON  # ohne Reserve: bitgleich


# ── 6.6 Ersatz-Kontexte ─────────────────────────────────────────────────────


def _fallback_kwargs():
    return dict(
        optimizer_result=SimpleNamespace(context=None, seed=7, status="converged",
                                         weights_bps={"equities": 10_000}),
        active_weights_bps={"equities": 10_000}, cma=object(), goals=[], house_matrix_row=SimpleNamespace(
            max_risky_fraction_bps=10_000), assessment=None, advisory_wealth_rappen=1,
        cashflow_projection_series_rappen=[0] * 10, inflation_series_bps=None, building_blocks_rows=None,
    )


def test_fallback_contexts_never_evaluate_without_the_run_context(monkeypatch):
    from services import portfolio_engine_optimizer_integration as integration
    from services.optimizer import solver

    built, evaluated = [], []

    def forbidden(**kwargs):
        built.append(kwargs)  # Fehler werden im Produktcode geschluckt -> Aufruf zaehlen
        raise RuntimeError("Ersatzkontext ohne Kostensatz gebaut")

    monkeypatch.setattr(solver, "build_optimizer_context", forbidden)
    monkeypatch.setattr(solver, "evaluate_weights", lambda *a, **k: evaluated.append(a))
    assert integration._build_optimizer_explainability(optimizer_mode="stochastic", **_fallback_kwargs()) == ([], [])
    integration._build_shadow_comparison_with_evaluations(optimizer_mode="shadow_stochastic", **_fallback_kwargs())
    assert built == [] and evaluated == []


# ── 7.5 Eine Auswertung: Eigenschaftstest ───────────────────────────────────


def _liability(goal_id, kind, *, rank=1, amount=0, year=3, path=None):
    return GoalLiability(
        goal_id=goal_id, label=goal_id, goal_type="x", target_kind=kind, target_amount_rappen=int(amount),
        target_year_index=int(year), liability_path_rappen=list(path or []), rank=rank,
    )


def _random_case(rng):
    n_paths = int(rng.choice([4, 8, 40, 400, 2500]))
    years = int(rng.integers(3, 12))
    drift = rng.normal(0.0, 1.0)
    paths = np.cumsum(rng.normal(drift * 20_000, 60_000, size=(n_paths, years + 1)), axis=1) + rng.uniform(-50_000, 200_000)
    goals = [
        _liability("w", "wealth_at_t", amount=rng.uniform(0, 400_000), year=int(rng.integers(1, years + 1))),
        _liability("c", "cashflow_in_year", path=[0] * (years - 1) + [rng.uniform(1, 90_000)]),
        _liability("s", "outflow_stream", path=[rng.uniform(1, 40_000) if t >= 1 else 0 for t in range(years)]),
        _liability("s2", "outflow_stream", path=[rng.uniform(0, 30_000) for _ in range(years)]),
    ]
    weights = None if rng.random() < 0.4 else rng.uniform(0.05, 3.0, size=n_paths)
    return paths, goals, weights


def _assert_invariants(rows):
    for row in rows:
        if row.get("goal_id") is None or row.get("shortfall_p25_rappen") is None:
            continue
        p, shortfall = row["probability"], row["shortfall_p25_rappen"]
        assert isinstance(shortfall, int) and shortfall >= 0
        assert (p >= 0.75) == (shortfall == 0), (row["goal_id"], p, shortfall)
        if row.get("status") == "knapp" and shortfall == 0:
            assert p >= 0.75


def test_property_probability_and_shortfall_come_from_the_same_paths():
    """1'000 zufaellige Faelle (Pfadzahl 4..2'500, gewichtet/ungewichtet,
    Vermoegens-, Einmal- und Stromziele, Gleichrang): Erfolg >= 75 % <=>
    Fehlbetrag P25 = 0, Erfolg < 75 % <=> Fehlbetrag P25 > 0."""
    rng = np.random.default_rng(310)
    seen = {"zero": 0, "positive": 0}
    for _ in range(1_000):
        paths, goals, weights = _random_case(rng)
        rows = publish_goal_achievability(paths, goals, 100_000_00, weights=weights)
        _assert_invariants(rows)
        for row in rows:
            if row.get("shortfall_p25_rappen") is not None:
                seen["zero" if row["shortfall_p25_rappen"] == 0 else "positive"] += 1
    assert seen["zero"] > 200 and seen["positive"] > 200, seen  # beide Seiten wirklich belegt


@pytest.mark.parametrize("successes,expected_zero", [(6, True), (5, False), (8, True), (0, False)])
def test_exact_boundary_at_75_percent(successes, expected_zero):
    """8 Pfade: genau 6 erreicht = 75 % -> 0; 5 = 62.5 % -> Fehlbetrag > 0."""
    target = 100_000.0
    column = np.array([target + 1] * successes + [target - 1_000 * (i + 1) for i in range(8 - successes)])
    paths = np.column_stack([np.zeros(8), column])
    rows = publish_goal_achievability(paths, [_liability("w", "wealth_at_t", amount=target, year=1)], 1)
    row = rows[0]
    assert row["probability"] == successes / 8
    assert (row["shortfall_p25_rappen"] == 0) is expected_zero
    _assert_invariants(rows)


def test_shortfall_oracle_unweighted_and_weighted():
    shortfall = np.array([0.0, 0.0, 10.0, 20.0, 30.0, 40.0, 50.0, 60.0])
    # ungewichtet: kleinster Wert v mit Anteil(<= v) >= 75 % -> 6. Wert = 40
    assert weighted_shortfall_p25(shortfall, None) == 40
    # gewichtet: die zwei 0-Pfade tragen 80 % der Masse -> 0
    weights = np.array([4.0, 4.0, 0.25, 0.25, 0.25, 0.25, 0.5, 0.5])
    assert weighted_shortfall_p25(shortfall, weights) == 0
    assert weighted_shortfall_p25(np.array([0.0, 0.0, 0.0, 0.3]), None) == 0
    assert weighted_shortfall_p25(np.array([0.0, 0.3, 0.3, 0.3]), None) == 1  # nie auf 0 gerundet


def test_stream_shortfall_is_the_sum_of_missing_payments_and_equal_rank_shares_it():
    paths = np.array([[0.0, 10.0, -30.0, -100.0]])
    own = _liability("a", "outflow_stream", path=[50.0, 50.0, 50.0])
    peer = _liability("b", "outflow_stream", path=[50.0, 50.0, 150.0])
    values, reference = goal_shortfall_per_path(paths, own, [own, peer])
    # Jahr 2: Defizit 30 von 100 Gruppenfaelligkeit -> eigener Anteil 15;
    # Jahr 3: NEUES Defizit 70 (100 - 30 aus Jahr 2) von 200 -> eigener Anteil
    # 17.5. S-02 (CIO 31.12.): dieselbe Regel wie Faecher (Defizitzuwachs,
    # C-H283-K01-01); vorher zaehlte das Defizit aus Jahr 2 in Jahr 3 noch
    # einmal (25 statt 17.5, Fehlbetrag 40 > fehlende Zahlungen 32.5).
    assert values.tolist() == [32.5] and reference == 150


# ── 7.5 Kanal-Text, 7.1 Bezugsgroesse, 7.3 Bindung ──────────────────────────


def _entry(**over):
    entry = {"evaluation_status": "evaluated", "shortfall_p25_rappen": 0, "currency": "CHF",
             "reference_kind": "goal_amount_nominal", "label": "Eigenheim", "source": "optimizer",
             "success_probability_ppm": 790_000}
    entry.update(over)
    return entry


def _chf(rappen, currency):
    return f"{currency} {int(round(rappen / 100)):,}".replace(",", "'")


def test_tight_goal_with_full_p25_coverage_never_prints_chf_zero():
    from services.goal_failure_causes import TIGHT_WITHOUT_SHORTFALL_SENTENCE, tight_goal_explanation

    from core.goal_metric_contract import goal_shortfall_cell_text

    goal = {"status": "knapp", "goal_shortfall": _entry()}
    text = tight_goal_explanation(goal, shortfall_text=goal_shortfall_cell_text(goal["goal_shortfall"], _chf),
                                  format_share=str)
    assert "CHF 0" not in text and TIGHT_WITHOUT_SHORTFALL_SENTENCE in text
    goal = {"status": "knapp", "goal_shortfall": _entry(shortfall_p25_rappen=373_886)}
    text = tight_goal_explanation(goal, shortfall_text=goal_shortfall_cell_text(goal["goal_shortfall"], _chf),
                                  format_share=str)
    assert "CHF 3'739" in text


def test_stream_shortfall_names_its_reference_in_every_channel_text():
    from core.goal_metric_contract import goal_shortfall_cell_text, goal_shortfall_note

    stream = _entry(label="Pension", shortfall_p25_rappen=37_803_385, reference_kind="payment_stream_total_nominal",
                    reference_rappen=180_117_200, as_of="2026-10-18", cost_basis={})
    assert goal_shortfall_cell_text(stream, _chf) == "CHF 378'034 (Summe)"
    assert goal_shortfall_cell_text(_entry(shortfall_p25_rappen=373_886), _chf) == "CHF 3'739"
    note = goal_shortfall_note(entry for entry in [stream])  # Kanaele reichen Generatoren
    assert "Summe aller fehlenden Zahlungen, nominal" in note and "Jahresbetrag" in note
    assert "Pension: CHF 1'801'172" in note


def test_snapshot_entry_is_bound_to_source_and_probability():
    from core.goal_metric_contract import goal_shortfall_bound_to, goal_shortfall_snapshot_matches_simulation

    assert goal_shortfall_bound_to(_entry(), source="optimizer", probability=0.79)
    assert not goal_shortfall_bound_to(_entry(), source="simulation", probability=0.79)
    assert not goal_shortfall_bound_to(_entry(), source="optimizer", probability=0.74)
    assert goal_shortfall_bound_to(_entry(evaluation_status="not_evaluated"), source=None, probability=None)
    raw = json.dumps({"seed": 7, "simulations": 2500, "cost_basis": {"cost_basis": "gross_before_mandate_fees"}})
    mc = {"seed": 7, "simulations": 2500, "cost_basis": {"status": "gross_before_mandate_fees"}}
    assert goal_shortfall_snapshot_matches_simulation(raw, mc)
    assert not goal_shortfall_snapshot_matches_simulation(raw, {**mc, "seed": 8})
    assert not goal_shortfall_snapshot_matches_simulation(raw, {**mc, "simulations": 2000})
    assert not goal_shortfall_snapshot_matches_simulation(raw, {**mc, "cost_basis": {"status": "net_of_mandate_fees"}})


# ── Glossar ─────────────────────────────────────────────────────────────────


def test_glossary_follows_the_cost_basis_of_the_run():
    from services.pdf.components.static_texts import kennzahlen_definitions

    def cagr(status):
        return dict(kennzahlen_definitions(status))["Median Rendite CAGR"]

    assert "nach Mandatsgebühren" in cagr("net_of_mandate_fees")
    for status in ("gross_before_mandate_fees", None):
        assert "vor Mandatsgebühren" in cagr(status) and "nach Mandatsgebühren" not in cagr(status)
