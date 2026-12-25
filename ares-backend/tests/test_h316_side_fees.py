"""H-316 (Owner-Konzept H-315): Vermoegensverwaltungsgebuehr je Vergleichsseite.

Unabhaengiges Handrechnungs-Orakel (H-315 §6, H-316 §7.1) -- ``Fraction`` ohne
Produktimport -- und die Produktfunktionen dagegen:

* IST 110 bp zzgl. MWST 8.1 % = 118.91 bp, SOLL 95 bp zzgl. MWST 8.1 % = 102.695 bp
* Backtest (Jahresende, (1+r)(1-c)): IST 1'037'514.45 / 1'025'177.37,
  SOLL 1'039'217.025 / 1'028'544.79 (Jahr 1 = 5 %, Jahr 2 = 0 %)
* Prognose (Satz auf Vermoegen zu Jahresbeginn, W(1+r-c)): IST 1'038'109.00 /
  1'025'764.85, SOLL 1'039'730.50 / 1'029'052.99
"""
from __future__ import annotations

import json
import sys
from fractions import Fraction
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
for _p in (BACKEND, BACKEND / "tests"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

W0 = 100_000_000  # CHF 1 Mio. in Rappen
IST_A, SOLL_A, VAT = 110, 95, 810
RETURNS = (Fraction(5, 100), Fraction(0))


# ── Orakel (kein Produktcode) ────────────────────────────────────────────────

def _eff(annual: int, vat: int) -> Fraction:
    return Fraction(annual) * (10_000 + vat) / 10_000


def _bt_oracle(c_bps: Fraction) -> list[Fraction]:
    out, w = [], Fraction(W0)
    for r in RETURNS:
        w = w * (1 + r) * (1 - c_bps / 10_000)
        out.append(w)
    return out


def _round_half_even(x: Fraction) -> int:
    return round(x)


def _forecast_oracle(c_bps: Fraction, returns=RETURNS) -> tuple[list[int], list[int]]:
    fees, values, w = [], [], W0
    for r in returns:
        fee = _round_half_even(Fraction(w) * c_bps / 10_000)
        w = _round_half_even(Fraction(w) * (1 + r)) - fee
        fees.append(fee)
        values.append(w)
    return fees, values


def test_oracle_itself_matches_h315():
    assert _eff(IST_A, VAT) == Fraction("118.91") and _eff(SOLL_A, VAT) == Fraction("102.695")
    assert W0 * _eff(IST_A, VAT) / 10_000 == 1_189_100 and W0 * _eff(SOLL_A, VAT) / 10_000 == 1_026_950
    ist, soll = _bt_oracle(_eff(IST_A, VAT)), _bt_oracle(_eff(SOLL_A, VAT))
    assert ist[0] == Fraction("103751445") and round(ist[1]) == 102_517_737
    assert soll[0] == Fraction("103921702.5") and round(soll[1]) == 102_854_479
    fees, values = _forecast_oracle(_eff(IST_A, VAT))
    assert fees == [1_189_100, 1_234_415] and values == [103_810_900, 102_576_485]
    fees, values = _forecast_oracle(_eff(SOLL_A, VAT))
    assert fees == [1_026_950, 1_067_751] and values == [103_973_050, 102_905_299]


# ── Kern (core.fee_agreement) ────────────────────────────────────────────────

from core import fee_agreement as fa  # noqa: E402


def _qf(fee):
    return Fraction(*fa.side_effective_q(fee))


def _ist(annual=IST_A, vat_status="plus_vat", vat=VAT, origin="client_statement", as_of="2026-11-30"):
    raw = {"annual_bps": annual, "vat_status": vat_status, "fee_origin": origin}
    if vat is not None:
        raw["vat_rate_bps"] = vat
    if as_of is not None:
        raw["as_of"] = as_of
    return fa.normalize_side_fee(raw, side="ist")


def _soll():
    return fa.side_fee_from_agreement("soll", origin="agreed_mandate", annual_bps=SOLL_A,
                                      vat_status="included", vat_rate_bps=VAT)


def test_effective_rates_and_texts():
    ist = fa.side_fee_from_canonical("ist", _ist())
    assert _qf(ist) == _eff(IST_A, VAT)
    assert _qf(_soll()) == _eff(SOLL_A, VAT)
    assert fa.side_fee_text(ist) == (
        "1.10 % p.a. zzgl. MWST 8.1 % = 1.19 % p.a. (laut Kundenunterlagen vom 30.11.2026)")
    assert fa.side_fee_text(_soll()) == "0.95 % p.a. zzgl. MWST 8.1 % = 1.03 % p.a. gemäss Vereinbarung"
    incl = fa.side_fee_from_canonical("ist", _ist(vat_status="incl_vat", vat=None))
    none = fa.side_fee_from_canonical("ist", _ist(vat_status="no_vat", vat=None))
    assert _qf(incl) == _qf(none) == 110


def test_equivalence_only_with_both_sides():
    ist = fa.side_fee_from_canonical("ist", _ist())
    eq = fa.comparison_equivalence(ist, _soll(), convention=fa.CONVENTION_YEAR_END)
    assert eq["equivalent"] and eq["allow_value_added_claim"]
    assert eq["label"].startswith("Beide Seiten nach Vermögensverwaltungsgebühr: heutiges Depot 1.10 %")
    bench = fa.side_fee("benchmark", origin=fa.FEE_ORIGIN_NONE)
    neq = fa.comparison_equivalence(_soll(), bench, convention=fa.CONVENTION_YEAR_END)
    assert not neq["equivalent"] and not neq["allow_net_claim"]
    assert neq["label"] == ("Vergleich nicht gleichwertig: Ares-Strategie nach Gebühren, Benchmark vor Gebühren. "
                            "Die Differenz ist kein Ergebnis nach Gebühren beider Seiten.")
    # symmetrisch
    assert fa.comparison_equivalence(bench, _soll(), convention=fa.CONVENTION_YEAR_END)["equivalent"] is False
    # MWST der Strategie unbestimmt -> nicht gleichwertig
    open_vat = fa.side_fee_from_agreement("soll", origin="agreed_mandate", annual_bps=95,
                                          vat_status="rate_missing", vat_rate_bps=None)
    assert not fa.comparison_equivalence(ist, open_vat, convention=fa.CONVENTION_YEAR_END)["equivalent"]


@pytest.mark.parametrize("raw, code", [
    ({"annual_bps": 600, "vat_status": "no_vat", "fee_origin": "assumed_user_input"}, "SIDE_FEE_RATE_OUT_OF_RANGE"),
    ({"annual_bps": -1, "vat_status": "no_vat", "fee_origin": "assumed_user_input"}, "SIDE_FEE_RATE_OUT_OF_RANGE"),
    ({"annual_bps": 1.5, "vat_status": "no_vat", "fee_origin": "assumed_user_input"}, "SIDE_FEE_RATE_OUT_OF_RANGE"),
    ({"annual_bps": 110, "vat_status": "plus_vat", "fee_origin": "assumed_user_input"}, "SIDE_FEE_VAT_RATE_REQUIRED"),
    ({"annual_bps": 110, "vat_status": "no_vat", "vat_rate_bps": 810, "fee_origin": "assumed_user_input"},
     "SIDE_FEE_VAT_RATE_NOT_ALLOWED"),
    ({"annual_bps": 110, "vat_status": "no_vat", "fee_origin": "client_statement"}, "SIDE_FEE_AS_OF_REQUIRED"),
    ({"annual_bps": 110, "vat_status": "no_vat", "fee_origin": "agreed_mandate"}, "SIDE_FEE_ORIGIN_NOT_ALLOWED"),
    ({"annual_bps": 110, "vat_status": "no_vat", "fee_origin": "assumed_user_input", "product_costs_bps": 20},
     "SIDE_FEE_PRODUCT_COSTS_NOT_ALLOWED"),
    ({"annual_bps": 110, "vat_status": "no_vat", "fee_origin": "assumed_user_input", "extra": 1}, "SIDE_FEE_INVALID"),
])
def test_input_is_validated_never_clamped(raw, code):
    with pytest.raises(fa.SideFeeInvalid) as exc:
        fa.normalize_side_fee(raw, side="ist")
    assert exc.value.reason_code == code


def test_future_as_of_and_stored_json_fail_closed():
    with pytest.raises(fa.SideFeeInvalid) as exc:
        fa.normalize_side_fee({"annual_bps": 1, "vat_status": "no_vat", "fee_origin": "client_statement",
                               "as_of": "2027-01-01"}, side="ist", today="2026-12-25")
    assert exc.value.reason_code == "SIDE_FEE_AS_OF_IN_FUTURE"
    canonical = _ist()
    assert fa.parse_side_fee_json(fa.side_fee_json(canonical), side="ist") == canonical
    assert fa.parse_side_fee_json(None, side="ist") is None
    for bad in ("{", '{"annual_bps": 1.0}', "[]", '{"annual_bps": 1, "vat_status": "no_vat", "fee_origin": "client_statement", "as_of": "2026-02-30"}'):
        with pytest.raises(fa.SideFeeInvalid):
            fa.parse_side_fee_json(bad, side="ist")


def test_blended_ist_fee_oracle():
    depot = {"wp_id": "d1", "label": "Depot A", "value_rappen": 60_000_000, "fee": _ist()}
    blend = fa.blended_ist_fee([depot], 100_000_000)
    assert blend["status"] == "recorded"
    assert Fraction(blend["effective_bps"]) == Fraction("71.346")
    assert blend["annual_cost_rappen"] == 713_460
    single = fa.blended_ist_fee([dict(depot, value_rappen=W0)], W0)
    assert single["annual_cost_rappen"] == 1_189_100  # CHF 11'891.00 (11'000 + MWST 891)
    partial = fa.blended_ist_fee([depot, {"wp_id": "d2", "label": "Depot B", "value_rappen": 1, "fee": None}], W0)
    assert partial["status"] == "partial" and partial["effective_bps"] is None
    invalid = fa.blended_ist_fee([dict(depot, fee=None, invalid=True)], W0)
    assert invalid["status"] == "invalid" and invalid["effective_bps"] is None
    assert fa.blended_ist_fee([], W0)["status"] == "not_recorded"


def test_forecast_basis_unchanged_without_provider_fee():
    basis = _soll_basis()
    assert basis["status"] == fa.FORECAST_COST_NET
    none = fa.blended_ist_fee([{"wp_id": "d", "label": "D", "value_rappen": W0, "fee": None}], W0)
    assert fa.with_current_side_fee(basis, none) == basis  # Context-Hash/Seed bitgleich
    assert fa.current_side_rate(basis, 0.0102695) == 0.0102695
    comp = fa.forecast_comparison(basis)
    assert not comp["equivalent"] and comp["ist_rule"] == "same_fee_as_soll"
    assert comp["label"].startswith("IST mit derselben Mandatsgebühr wie SOLL gerechnet")
    recorded = fa.blended_ist_fee([{"wp_id": "d", "label": "D", "value_rappen": W0, "fee": _ist()}], W0)
    with_ist = fa.with_current_side_fee(basis, recorded)
    assert fa.current_side_rate(with_ist, 0.0) == float(Fraction("118.91") / 10_000)
    assert "(SOLL und IST gleich" not in with_ist["note"]
    assert "Kostenbasis IST: nach Vermögensverwaltungsgebühr des heutigen Anbieters" in with_ist["note"]
    assert fa.forecast_comparison(with_ist)["equivalent"]
    assert fa.forecast_cost_fields(with_ist)["comparison_equivalent"] is True


# ── Produktrechnung gegen das Orakel ─────────────────────────────────────────

def _bucket_returns(*rates_bps):
    return [(2020 + i, {"bonds": r}) for i, r in enumerate(rates_bps)]


@pytest.mark.parametrize("annual, exact", [
    (IST_A, ("1037514.45", "1025177.3657")), (SOLL_A, ("1039217.025", "1028544.7858")),
])
def test_backtest_year_end_convention_oracle(annual, exact):
    from services.backtest_strategy import compound_wealth_path

    side = fa.side_fee_from_agreement("soll", origin="agreed_mandate", annual_bps=annual,
                                      vat_status="included", vat_rate_bps=VAT)
    out = compound_wealth_path(W0, {"bonds": 10_000}, _bucket_returns(500, 0), rebalance=True,
                               fee_bps_per_year=fa.side_effective_bps(side))
    path = [v for _y, v in out["wealth_path_rappen"]]
    oracle = _bt_oracle(_eff(annual, VAT))
    for got, want, chf in zip(path[1:], oracle, exact):
        assert abs(Fraction(got) - want) <= Fraction(1, 2)
        assert abs(Fraction(got, 100) - Fraction(chf)) <= Fraction(1, 100)


def test_benchmark_40bp_no_vat_year_one():
    from services.backtest_strategy import compound_wealth_path

    bench = fa.side_fee_from_canonical("benchmark", fa.normalize_side_fee(
        {"annual_bps": 40, "vat_status": "no_vat", "fee_origin": "assumed_user_input"}, side="benchmark"))
    out = compound_wealth_path(W0, {"bonds": 10_000}, _bucket_returns(500), rebalance=True,
                               fee_bps_per_year=fa.side_effective_bps(bench))
    assert out["wealth_path_rappen"][1][1] == 104_580_000  # CHF 1'045'800.00


def _mc_run(cost_basis, return_bps=500, years=3):
    import test_r00c_forecast_mandate_fees as r00c
    from services import portfolio_engine as pe
    import services.portfolio_engine_mc_simulation as mc

    summary = pe.PortfolioSummary(
        amounts_rappen={key: (W0 if key == "bonds" else 0) for key in pe.BUCKET_FIELDS}, total_rappen=W0)
    original = mc._monte_carlo_simulations
    mc._monte_carlo_simulations = lambda prefs: 5
    try:
        return pe._run_allocation_monte_carlo(
            advisory_summary=summary, cashflow_projection_series_rappen=[0] * years,
            goal_inflation_series_bps=[0] * years,
            targets={key: (10_000 if key == "bonds" else 0) for key in pe.BUCKET_FIELDS},
            minimums={key: 0 for key in pe.BUCKET_FIELDS}, maximums={key: 10_000 for key in pe.BUCKET_FIELDS},
            cma=r00c._cma(return_bps=return_bps, vol_bps=0), goals=[],
            advisory_wealth_rappen=W0, total_wealth_rappen=W0, policy=None, mandate_id="m-h316",
            simulation_prefs={"transactionCostBps": 0, "rebalanceMode": "calendar"},
            start_year=2026, target_total_rappen=W0, cost_basis=cost_basis,
        )
    finally:
        mc._monte_carlo_simulations = original


def _soll_basis():
    return fa.forecast_cost_basis(json.dumps({"default_advisory_fee_bps": SOLL_A, "management_fee_bps": 0,
                                              "custody_fee_bps": 0, "platform_fee_bps": 0,
                                              "onboarding_fee_bps": 0, "entry_fee_bps": 0}),
                                  {"liable": True, "rate_bps": VAT})


def _with_ist(basis):
    blend = fa.blended_ist_fee([{"wp_id": "d", "label": "Depot", "value_rappen": W0, "fee": _ist()}], W0)
    return fa.with_current_side_fee(basis, blend)


def test_forecast_ist_pays_its_own_provider_fee_oracle():
    """H-315 §6 Mutation 1: ohne Wirkung der IST-Gebuehr waere IST = SOLL-Reihe."""
    out = _mc_run(_with_ist(_soll_basis()))
    _fees, ist_oracle = _forecast_oracle(_eff(IST_A, VAT), returns=(Fraction(5, 100),) * 3)
    _fees, soll_oracle = _forecast_oracle(_eff(SOLL_A, VAT), returns=(Fraction(5, 100),) * 3)
    assert ist_oracle[0] == 103_810_900 and soll_oracle[0] == 103_973_050  # CHF 1'038'109.00 / 1'039'730.50
    ist = out["current_p50_series_rappen"]
    soll = out["target_p50_series_rappen"]
    assert [abs(a - b) <= 1 for a, b in zip(ist[1:], ist_oracle)] == [True] * 3, (ist, ist_oracle)
    assert [abs(a - b) <= 1 for a, b in zip(soll[1:], soll_oracle)] == [True] * 3, (soll, soll_oracle)


def test_forecast_soll_paths_and_seed_bit_identical_with_ist_fee():
    base = _mc_run(_soll_basis())
    with_ist = _mc_run(_with_ist(_soll_basis()))
    assert base["seed"] == with_ist["seed"]
    for key in base:
        if key.startswith("target_") and key.endswith("_series_rappen"):
            assert base[key] == with_ist[key], key
    assert base["current_p50_series_rappen"] != with_ist["current_p50_series_rappen"]


def test_forecast_deterministic_current_line_uses_provider_fee():
    import test_r00c_forecast_mandate_fees as r00c
    from services import portfolio_engine as pe
    from services.portfolio_engine_mc_simulation import build_deterministic_projection

    summary = pe.PortfolioSummary(
        amounts_rappen={key: (W0 if key == "bonds" else 0) for key in pe.BUCKET_FIELDS}, total_rappen=W0)
    simulation, _scope = build_deterministic_projection(
        advisory_summary=summary, cashflow_projection_series_rappen=[0] * 2,
        cma=r00c._cma(return_bps=500, vol_bps=0),
        targets={key: (10_000 if key == "bonds" else 0) for key in pe.BUCKET_FIELDS},
        minimums={key: 0 for key in pe.BUCKET_FIELDS}, maximums={key: 10_000 for key in pe.BUCKET_FIELDS},
        start_year=2026, simulation_prefs={"transactionCostBps": 0, "rebalanceMode": "calendar"},
        target_total_rappen=W0, cost_basis=_with_ist(_soll_basis()),
    )
    _fees, ist_oracle = _forecast_oracle(_eff(IST_A, VAT), returns=(Fraction(5, 100),) * 2)
    current = simulation["current_mix_series_rappen"]
    assert all(abs(a - b) <= 1 for a, b in zip(current[1:], ist_oracle)), (current, ist_oracle)


def test_provider_fee_depot_rule_equals_advisory_depot_rule():
    from itertools import product
    from types import SimpleNamespace

    from core.external_holdings_rule import is_advisory_depot

    for ptype, deleted, active, assignment in product(
            ("Depot", "Konto", ""), (None, "2026-01-01"), (1, 0, None),
            ("Beratungsvermögen", "Beratungsvermoegen", " Beratungsvermögen ", "Übriges Vermögen", None)):
        p = SimpleNamespace(position_type=ptype, deleted_at=deleted, is_active=active, assignment=assignment)
        assert fa.is_provider_fee_depot(p) == is_advisory_depot(p), (ptype, deleted, active, assignment)


def test_input_hash_part_empty_without_fee():
    from types import SimpleNamespace
    assert fa.provider_fee_hash_part(SimpleNamespace(provider_fee_json=None)) == ()
    assert fa.provider_fee_hash_part(SimpleNamespace()) == ()
    part = fa.provider_fee_hash_part(SimpleNamespace(provider_fee_json=fa.side_fee_json(_ist())))
    assert part[0] == "provider_fee" and '"annual_bps":110' in part[1]
    assert fa.provider_fee_hash_part(SimpleNamespace(provider_fee_json="{")) == ("provider_fee", "invalid")


# ── A/B: netto je Policy nach ihrer EIGENEN Vereinbarung (H-316 §5.4) ────────

def _fee_model(advisory_bps):
    return json.dumps({"default_advisory_fee_bps": advisory_bps, "management_fee_bps": 0, "custody_fee_bps": 0,
                       "platform_fee_bps": 0, "onboarding_fee_bps": 0, "entry_fee_bps": 0})


def test_ab_net_return_oracle_per_own_policy():
    vat = {"liable": True, "rate_bps": VAT}
    a = fa.policy_net_return("policy_a", _fee_model(120), vat, 500)
    b = fa.policy_net_return("policy_b", _fee_model(95), vat, 500)
    assert 500 - Fraction(120 * 10810, 10_000) == Fraction("370.28") and a["expected_return_net_bps"] == 370
    assert 500 - _eff(95, VAT) == Fraction("397.305") and b["expected_return_net_bps"] == 397
    comp = fa.policy_comparison(a, b)
    assert comp["fee_equivalence"]["equivalent"] and comp["expected_return_net_delta_bps"] == 27
    none = fa.policy_net_return("policy_a", None, vat, 500)
    assert none["expected_return_net_bps"] is None
    comp = fa.policy_comparison(none, b)
    assert comp["expected_return_net_delta_bps"] is None
    assert comp["fee_equivalence"]["label"].startswith("Vergleich nicht gleichwertig: Strategiemodell A vor Gebühren, Strategiemodell B nach Gebühren.")


def test_f7_fee_agreement_parity_with_the_run():
    """N2/F7: Vereinbarung des Laufs weicht von der Kostenbasis der Prognose ab ->
    nicht gleichwertig, «neu berechnen»; gleiche Vereinbarung (auch anders
    serialisiert) oder kein Lauf -> keine Aussage."""
    basis = _with_ist(_soll_basis())
    fields = fa.forecast_cost_fields(basis)
    assert fields["comparison_equivalent"] is True
    same = json.dumps({"entry_fee_bps": 0, "onboarding_fee_bps": 0, "platform_fee_bps": 0,
                       "custody_fee_bps": 0, "management_fee_bps": 0, "default_advisory_fee_bps": SOLL_A})
    assert fa.with_fee_parity(fields, basis, same) == fields
    assert fa.with_fee_parity(fields, basis, None) == fields
    changed = fa.with_fee_parity(fields, basis, same.replace(f": {SOLL_A}", ": 120"))
    assert changed["comparison_equivalent"] is False and changed["fee_agreement_changed"] is True
    assert changed["comparison_label"] == (
        "Vergleich nicht gleichwertig: Gebührenvereinbarung seit der Strategieberechnung geändert – "
        "Strategie neu berechnen.")
