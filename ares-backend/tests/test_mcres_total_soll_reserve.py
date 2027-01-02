"""A1196-01 (H-367, P1): der SOLL auf dem Gesamtvermoegen haelt die
Liquiditaetsreserve als Liquiditaet -- wie der SOLL auf dem Beratungsvermoegen.

Befund: ``total_target_start`` investierte die ganze Finanzbasis inklusive der
Reserve nach der SAA (``_target_bucket_values(financial_summary.total_rappen,
...)``), der Beratungs-SOLL dagegen nur die Strategiebasis (A - E) und fuehrt
die Reserve als Bargeldkonto ohne Rendite (``_external_reserve_account``), das
nur gemaess Ledger in die Strategie fliesst. Das Strategiedokument sagt S. 11
«SOLL (Gesamtvermoegen): die Liquiditaetsreserve bleibt Liquiditaet», S. 16
zeigte den Gesamt-SOLL mit investierter Reserve (Abstand Gesamt- minus
Beratungs-SOLL im Median 3'809'701 statt 3'470'000, im P90 6'729'750).

Invariante (wie beim IST): ohne Finanzvermoegen ausserhalb der Beratung ist
Gesamt-SOLL minus Beratungs-SOLL je Pfad, Quantil, Jahr und Scope genau die
deterministische Fundament- und Vorsorgereihe (Immobilie + Vorsorge +
verpfaendete Guthaben - Hypothek), auf den Rappen.
"""
from __future__ import annotations

import sys
from fractions import Fraction
from pathlib import Path

import pytest

TESTS_DIR = Path(__file__).resolve().parent
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))

from test_a4_report_tax_parity import ZH, _contract  # noqa: E402
from test_a6_wealth_goal_priority_scope import _goal  # noqa: E402
from test_a7_scope_reserve_releases import _ledger  # noqa: E402
from test_h316_side_fees import _soll_basis  # noqa: E402
from test_k01_goal_success_with_outflows import _cma as _cma_k01  # noqa: E402

import services.portfolio_engine_mc_simulation as mc  # noqa: E402
from services.portfolio_engine import BUCKET_FIELDS, PortfolioSummary  # noqa: E402

HORIZON = 10
ADVISORY = {"equities": 600_000_00, "bonds": 250_000_00, "liquidity": 150_000_00}
RESERVE = 200_000_00
PROPERTY = 2_400_000_00
MORTGAGE = 900_000_00
PENSION = 1_970_000_00
# 301 Pfade: q * (n - 1) ist fuer P10/P50/P90 ganzzahlig -> das Quantil ist
# ein Pfadwert, ohne Gleitkomma-Interpolation (``_percentile``), +-0 Rappen.
SIMS = 301


def _cma(equity_return_bps: int = 0, equity_vol_bps: int = 0):
    cma = _cma_k01(equity_return_bps, equity_vol_bps)
    cma.inflation_path_json = '{"2026": 0}'  # CCX P5 / M-2: expliziter Pfad (fail-closed ohne)
    return cma


TARGETS = {"equities": 6000, "bonds": 3000, "real_estate": 500, "liquidity": 500}


def _summary(amounts: dict) -> PortfolioSummary:
    full = {key: int(amounts.get(key, 0)) for key in BUCKET_FIELDS}
    return PortfolioSummary(amounts_rappen=full, total_rappen=sum(full.values()))


def _foundation(*, growth=True) -> dict:
    return {
        "property_series_rappen": [PROPERTY + (1_000_000_00 * t // 100 if growth else 0) for t in range(HORIZON + 1)],
        "liability_series_rappen": [MORTGAGE - (10_000_00 * t if growth else 0) for t in range(HORIZON + 1)],
        "pledged_asset_series_rappen": [0] * (HORIZON + 1),
        "pension_series_rappen": [PENSION + (50_000_00 * t if growth else 0) for t in range(HORIZON + 1)],
    }


def _foundation_net(foundation: dict) -> list[int]:
    return [
        p + q + v - debt for p, q, v, debt in zip(
            foundation["property_series_rappen"], foundation["pledged_asset_series_rappen"],
            foundation["pension_series_rappen"], foundation["liability_series_rappen"],
        )
    ]


CASES = {
    "plain": {},
    "ledger_goals": {
        "reserve_ledger": _ledger(destination="b", year_index=2, amount=120_000_00),
        "goals": [
            _goal("b", "Einmalige_Ausgabe", rank=2, amount=150_000_00, target_date="2028-06-30"),
            _goal("haus", "Einmalige_Ausgabe", rank=1, amount=100_000_00, target_date="2030-06-30"),
            _goal("familie", "Vermögensziel", rank=3, wealth=4_500_000_00, target_date="2035-12-31",
                  scope="Gesamtvermögen"),
        ],
    },
    "fee_bands": {
        "cost_basis": _soll_basis(),
        "simulation_prefs": {"transactionCostBps": 15, "rebalanceMode": "bands"},
    },
}
TAX_CASE = {
    "cost_basis": _soll_basis(),
    "wealth_tax_contract": _contract(ZH, HORIZON),
    "simulation_prefs": {"transactionCostBps": 15, "rebalanceMode": "bands"},
}


def _kwargs(case: str, *, foundation: dict | None = None, reserve: int = RESERVE, cma=None) -> dict:
    extra = dict(CASES[case])
    foundation = foundation or _foundation()
    goals = extra.pop("goals", [])
    advisory = _summary(ADVISORY)
    return dict(
        advisory_summary=advisory,
        cashflow_projection_series_rappen=[-20_000_00] * HORIZON,
        targets={key: TARGETS.get(key, 0) for key in BUCKET_FIELDS},
        minimums={key: max(0, TARGETS.get(key, 0) - 500) for key in BUCKET_FIELDS},
        maximums={key: min(10_000, TARGETS.get(key, 0) + 500) for key in BUCKET_FIELDS},
        cma=cma or _cma(500, 1500),
        start_year=2026,
        simulation_prefs=extra.pop("simulation_prefs", {"transactionCostBps": 0, "rebalanceMode": "calendar"}),
        target_total_rappen=advisory.total_rappen - reserve,
        total_summary=_summary({**ADVISORY, "real_estate": foundation["property_series_rappen"][0]}),
        total_liabilities_rappen=foundation["liability_series_rappen"][0],
        external_foundation_projection=foundation,
        goals=goals,
        goal_inflation_series_bps=[0] * HORIZON,
        **extra,
    )


def _mc(monkeypatch, case: str, sims: int = SIMS, **overrides) -> dict:
    monkeypatch.setattr(mc, "_monte_carlo_simulations", lambda _prefs: sims)
    kwargs = _kwargs(case, **overrides)
    total = kwargs["advisory_summary"].total_rappen
    return mc._run_allocation_monte_carlo(
        **kwargs, advisory_wealth_rappen=total,
        total_wealth_rappen=total + PROPERTY + PENSION - MORTGAGE,
        policy=None, mandate_id="m-mcres",
    )


@pytest.mark.parametrize("case", sorted(CASES))
def test_mc_total_soll_minus_advisory_soll_is_the_foundation_series(monkeypatch, case):
    """Orakel wie die IST-Zeile in H-367 §2: Abstand = Fundament + Vorsorge, +-0 Rappen."""
    out = _mc(monkeypatch, case)
    net = _foundation_net(_foundation())
    for quantile in ("p10", "p50", "p90"):
        ist = [a - b for a, b in zip(out[f"total_current_{quantile}_series_rappen"],
                                     out[f"current_{quantile}_series_rappen"])]
        soll = [a - b for a, b in zip(out[f"total_target_{quantile}_series_rappen"],
                                      out[f"target_{quantile}_series_rappen"])]
        assert ist == net, (quantile, "IST-Kontrolle", ist, net)
        assert soll == net, (quantile, soll, net)


def test_mc_per_path_and_per_scope_invariant(monkeypatch):
    """Je Pfad, Jahr und Prioritaets-Scope (nicht nur je Quantil)."""
    captured = {}
    original = mc._monte_carlo_goal_summary

    def _spy(goal, **kwargs):
        if kwargs.get("goal_scope", {}).get("reserve_balance") is not None:
            captured["paths"] = kwargs["path_values_by_year"]
            captured["total_paths"] = kwargs["total_path_values_by_year"]
            captured["scope"] = kwargs["goal_scope"]["paths"]
            captured["total_scope"] = kwargs["goal_scope"]["total_paths"]
        return original(goal, **kwargs)

    monkeypatch.setattr(mc, "_monte_carlo_goal_summary", _spy)
    _mc(monkeypatch, "ledger_goals", sims=250)  # je Pfad: keine Quantil-Interpolation im Spiel
    net = _foundation_net(_foundation())
    assert len(captured["scope"]) >= 2  # mindestens zwei Rang-Scopes
    pairs = [(captured["paths"], captured["total_paths"])] + list(zip(captured["scope"], captured["total_scope"]))
    for advisory, total in pairs:
        for year, (adv_column, total_column) in enumerate(zip(advisory, total)):
            assert len(adv_column) == len(total_column) == 250
            assert {t - a for a, t in zip(adv_column, total_column)} == {net[year]}, year


@pytest.mark.parametrize("case", sorted(CASES))
def test_deterministic_total_soll_minus_advisory_soll_is_the_foundation_series(case):
    kwargs = _kwargs(case)
    payload, scopes = mc.build_deterministic_projection(**kwargs)
    net = _foundation_net(_foundation())
    ist = [a - b for a, b in zip(payload["total_mix_current_series_rappen"], payload["current_mix_series_rappen"])]
    soll = [a - b for a, b in zip(payload["total_mix_target_series_rappen"], payload["target_mix_series_rappen"])]
    assert ist == net
    assert soll == net
    for advisory, total in zip(scopes["target"], scopes["total_target"]):
        assert [t - a for a, t in zip(advisory, total)] == net
    assert [t - a for a, t in zip(scopes["base_target"], scopes["base_total_target"])] == net


def test_with_wealth_tax_total_soll_drifts_like_total_ist_only(monkeypatch):
    """Mit Vermoegenssteuer traegt der Gesamtpfad den Steuerbetrag seines
    Beratungs-Pfads (A-4, ``_deduct_amount_from_bucket_values``): die
    anteilige Rundung je Bucket weicht vom multiplikativen Abzug des
    Beratungs-Pfads um Rappen ab -- beim IST genauso (vorbestehend, nicht
    A1196-01). Die Reserve darf darueber hinaus nichts beitragen: hoechstens
    1 Rappen je Jahr, auf SOLL wie auf IST. Vorher: Hunderttausende Franken."""
    monkeypatch.setitem(CASES, "tax", TAX_CASE)
    paid, transfers = [], []
    real_tax, real_take = mc._deduct_path_wealth_tax, mc._deduct_amount_from_bucket_values

    def tax_spy(values, deficit, tax, year_index):
        out = real_tax(values, deficit, tax, year_index)
        paid.append(out)
        return out

    in_fee = [False]
    real_fee = mc._deduct_annual_fee

    def fee_spy(*args, **kwargs):  # Mandatskosten laufen ueber denselben Abzug
        in_fee[0] = True
        try:
            return real_fee(*args, **kwargs)
        finally:
            in_fee[0] = False

    def take_spy(values, amount):
        before = dict(values)
        rest = real_take(values, amount)
        transfers.append((before, int(amount), dict(values), rest, in_fee[0]))
        return rest

    monkeypatch.setattr(mc, "_deduct_path_wealth_tax", tax_spy)
    monkeypatch.setattr(mc, "_deduct_amount_from_bucket_values", take_spy)
    monkeypatch.setattr(mc, "_deduct_annual_fee", fee_spy)
    out = _mc(monkeypatch, "tax")
    # C-H385-01: Rundungsreste je Bucket und Schritt exakt abgeglichen -- jeder
    # Steuerschritt eines Gesamtpfads: nach = round(vor * (1 - Anteil)) je Bucket,
    # Bucket-Abzuege + Rest ins Defizit = uebernommener Betrag (Nettovermoegen
    # sinkt um genau die Steuer seines Beratungspfads), und die uebernommenen
    # Betraege sind genau die bezahlten Steuern der Beratungspfade.
    for before, amount, after, rest, _fee in transfers:
        gross = sum(before.values())
        assert amount > 0 and gross > 0
        factor = 1.0 - min(amount, gross) / gross
        assert after == {k: int(round(max(0, v) * factor)) for k, v in before.items()}
        assert (gross - sum(after.values())) + rest == amount
    # (ein Beratungspfad kann mehrere Gesamtpfade speisen: Haupt- und Scope-Pfad)
    taxes = {a for _, a, _, _, fee in transfers if not fee}
    assert taxes and taxes <= {x for x in paid if x > 0}
    net = _foundation_net(_foundation())
    for quantile in ("p10", "p50", "p90"):
        for side in ("current", "target"):
            drift = [a - b - n for a, b, n in zip(out[f"total_{side}_{quantile}_series_rappen"],
                                                  out[f"{side}_{quantile}_series_rappen"], net)]
            assert drift[0] == 0, (side, quantile)  # t = 0 exakt
            # Rest: Wachstum der rundungsverschobenen Buckets (fallgebundene Alarmgrenze).
            assert all(abs(d) <= year for year, d in enumerate(drift)), (side, quantile, drift)


def _fraction_oracle(years: int, *, reserve: int) -> int:
    """Kleinpersona: 1 Mio. Aktien, Reserve ``reserve`` (Cash, 0 %), Aktien
    5 % ohne Vola, kein Cashflow, Immobilie 2.4 Mio. flach, keine Hypothek,
    keine Vorsorge. SOLL-Gesamt Ende Jahr ``years`` in Rappen."""
    invested = Fraction(1_000_000_00 - reserve)
    for _ in range(years):
        invested = invested * Fraction(105, 100)
    return int(invested) + reserve + PROPERTY


def _kleinpersona(monkeypatch, *, deterministic: bool):
    foundation = {
        "property_series_rappen": [PROPERTY] * (HORIZON + 1),
        "liability_series_rappen": [0] * (HORIZON + 1),
        "pledged_asset_series_rappen": [0] * (HORIZON + 1),
    }
    advisory = _summary({"equities": 1_000_000_00})
    kwargs = dict(
        advisory_summary=advisory, cashflow_projection_series_rappen=[0] * HORIZON,
        targets={key: (10_000 if key == "equities" else 0) for key in BUCKET_FIELDS},
        minimums={key: 0 for key in BUCKET_FIELDS}, maximums={key: 10_000 for key in BUCKET_FIELDS},
        cma=_cma(500, 0), start_year=2026,
        simulation_prefs={"transactionCostBps": 0, "rebalanceMode": "calendar"},
        target_total_rappen=1_000_000_00 - RESERVE,
        total_summary=_summary({"equities": 1_000_000_00, "real_estate": PROPERTY}),
        total_liabilities_rappen=0, external_foundation_projection=foundation,
        goals=[_goal("familie", "Vermögensziel", rank=1, wealth=3_900_000_00, target_date="2035-12-31",
                     scope="Gesamtvermögen")],
        goal_inflation_series_bps=[0] * HORIZON,
    )
    if deterministic:
        return mc.build_deterministic_projection(**kwargs)[0]
    monkeypatch.setattr(mc, "_monte_carlo_simulations", lambda _prefs: 21)
    return mc._run_allocation_monte_carlo(
        **kwargs, advisory_wealth_rappen=1_000_000_00, total_wealth_rappen=1_000_000_00 + PROPERTY,
        policy=None, mandate_id="m-mcres-klein",
    )


def test_kleinpersona_fraction_oracle_reserve_stays_cash(monkeypatch):
    """800'000 x 1.05^10 + 200'000 Reserve + 2.4 Mio. Immobilie = 3'903'115.70
    (vorher 1 Mio. x 1.05^10 + 2.4 Mio. = 4'028'894.63, Reserve investiert)."""
    new = _fraction_oracle(HORIZON, reserve=RESERVE)
    old = _fraction_oracle(HORIZON, reserve=0)
    assert new == 390_311_570 and old == 402_889_462
    out = _kleinpersona(monkeypatch, deterministic=False)
    payload = _kleinpersona(monkeypatch, deterministic=True)
    for year in range(HORIZON + 1):
        oracle = _fraction_oracle(year, reserve=RESERVE)
        # Rundung je Jahr (int(round()) je Bucket): hoechstens 1 Rappen pro Jahr.
        assert abs(out["total_target_p50_series_rappen"][year] - oracle) <= year, year
        assert abs(payload["total_mix_target_series_rappen"][year] - oracle) <= year, year
    # Gesamtvermoegensziel 3.9 Mio.: knapp erreicht mit Reserve als Cash (3'903'115),
    # Ueberschuss 3'115 statt 128'894 bei investierter Reserve.
    row = next(r for r in out["goal_summaries"] if r["goal_id"] == "familie")
    assert row["success_rate_pct"] == 100
    assert abs(row["projected_value_p50_rappen"] - new) <= HORIZON


def test_without_reserve_the_total_soll_is_unchanged(monkeypatch):
    """Ohne Reserve (A = A - E) ist der neue Pfad bit-identisch zum alten:
    Gesamt-SOLL = Beratungs-SOLL + Fundament auch vorher."""
    out = _mc(monkeypatch, "plain", reserve=0)
    net = _foundation_net(_foundation())
    assert [a - b for a, b in zip(out["total_target_p50_series_rappen"], out["target_p50_series_rappen"])] == net


def test_total_paths_without_foundation_contract_keep_the_reserve_as_cash(monkeypatch):
    """Direkte Aufrufer ohne Fundament-Vertrag (Rueckwaertskompatibilitaet):
    Gesamtbasis = Beratungsbasis -> Gesamt-SOLL = Beratungs-SOLL, je Jahr."""
    kwargs = _kwargs("ledger_goals")
    kwargs.pop("external_foundation_projection")
    kwargs.update(total_summary=_summary(ADVISORY), total_liabilities_rappen=0)
    payload, scopes = mc.build_deterministic_projection(**kwargs)
    assert payload["total_mix_target_series_rappen"] == payload["target_mix_series_rappen"]
    assert scopes["total_target"] == scopes["target"]
    monkeypatch.setattr(mc, "_monte_carlo_simulations", lambda _prefs: SIMS)
    out = mc._run_allocation_monte_carlo(
        **kwargs, advisory_wealth_rappen=kwargs["advisory_summary"].total_rappen,
        total_wealth_rappen=kwargs["advisory_summary"].total_rappen, policy=None, mandate_id="m-mcres-legacy",
    )
    for quantile in ("p10", "p50", "p90"):
        assert out[f"total_target_{quantile}_series_rappen"] == out[f"target_{quantile}_series_rappen"], quantile
