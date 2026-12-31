"""H-306 rest2 Punkt 1 + Zusatzpunkt 6: Optimierer-Stresspanel.

Punkt 1: die Krisenpfade des Solvers (Panel «Stress-Tests (historisch)»,
Begruendungszeilen «Stress '...'») waren Lokalwerte und mit «CHF» beschriftet.
Jetzt dieselbe Regel wie der Backtest-Stress (#1150): ungesichert umrechnen,
f_ref = f_lokal * FX_Ende / FX_Beginn je Katalogphase, Kurse aus ``StressFx``
(Quelle, Frischegrenzen, Praezision wie der Backtest); ohne Kurs typisiert nicht
ausweisen, nie ein Lokalwert.

Zusatzpunkt 6: es gibt EINEN historischen Stresskatalog (core.stress_catalog).
Gleiche Krise = gleiche Zahl im Optimierer-Panel und im Backtest-/Depotcheck-
Stress.

Orakel: Katalogrenditen und Kurse sind unten als Zahlen ausgeschrieben und
werden hier von Hand multipliziert -- kein Rechenweg aus dem Produktcode.
"""
from __future__ import annotations

import json

import numpy as np
import pytest

from tests.stress_fx_helpers import mark_event_days_observed
from tests.stress_fx_helpers import CHF_BOND_CUSTOMER_REASONS, install_stress_model_release  # h357b
from tests.test_h292_bt01_backtest_fx import _fx, sf  # noqa: F401

# Katalog «Globale Finanzkrise 2008» (2008, 2009), ausgeschrieben.
# H-317: belegte Werte (Aktien Welt netto -40.71 % / +29.99 %, Geldmarkt
# Schweiz aufgezinst +1.58 % / +0.02 %; vorher -42 % / +30 %, +2 % / +0.5 %).
EQ_2008 = (-0.4071, 0.2999)
LIQ_2008 = (0.0158, 0.0002)
# USD/CHF bzw. EUR/CHF an den Phasengrenzen (x10000).
USD = {"2007-12-31": 11300, "2008-12-31": 10600, "2009-12-31": 10300}
EUR = {"2007-12-31": 16500, "2008-12-31": 14900, "2009-12-31": 14800}
YEARS = ("2007-12-31", "2008-12-31", "2009-12-31")
ALL_EQ = np.array([1.0, 0.0, 0.0, 0.0, 0.0])
GFC = "global_financial_crisis_2008"
BUCKETS = ("equities", "bonds", "real_estate", "alternatives", "liquidity")


def _seed(sf, usd=USD, eur=None):  # noqa: F811
    _fx(sf, "USD", list(usd.items()))
    if eur:
        _fx(sf, "EUR", list(eur.items()))
    mark_event_days_observed(sf)  # A1199-01: Ereignistag beobachtet (wie der Kursabgleich)


def _stress_fx(sf, ccy):  # noqa: F811
    from services.backtest_stress import StressFx

    with sf() as s:
        return StressFx(s, ccy)


def _eval(stress_set, weights=ALL_EQ):
    from services.optimizer.stress_scenarios import evaluate_stress_set

    return evaluate_stress_set(
        stress_set, weights=weights, initial_wealth_rappen=1_000_000_00,
        cashflow_series_rappen=[0] * 5, liability_path_rappen=None, horizon_years=5,
    )


# ---------------------------------------------------------------------------
# Punkt 1: Referenzwaehrung
# ---------------------------------------------------------------------------


def test_chf_reference_converts_usd_factors_with_year_end_rates(sf):  # noqa: F811
    from services.optimizer.stress_scenarios import convert_stress_scenarios

    _seed(sf)
    st = convert_stress_scenarios(_stress_fx(sf, "CHF"))
    path = st.scenarios[GFC]
    for i in range(2):
        oracle = (1 + EQ_2008[i]) * (USD[YEARS[i + 1]] / USD[YEARS[i]])
        assert path[i, 0] == pytest.approx(oracle, abs=1e-12)
        assert path[i, 4] == pytest.approx(1 + LIQ_2008[i], abs=1e-12)  # Liquiditaet CHF
    # 100 % Aktien: 0.5929 * 1.2999 * (1.03 / 1.13) - 1 = -29.75 %
    oracle_cum = 0.5929 * 1.2999 * (1.03 / 1.13) - 1.0
    res = _eval(st)[GFC]
    assert res["cumulative_return_bps"] == round(oracle_cum * 10000) == -2975
    # Tiefpunkt nach 2008: 0.5929 * 1.06/1.13 -> 44.38 %
    assert res["max_drawdown_bps"] == round((1 - 0.5929 * 1.06 / 1.13) * 10000)
    assert res["available"] is True and res["currency_converted"] is True
    assert res["reference_currency"] == "CHF" and res["label"] == "Globale Finanzkrise 2008"
    # Lokalwert waere 0.5929 * 1.2999 - 1 = -22.93 % -- darf nicht erscheinen.
    assert res["cumulative_return_bps"] != -2293


def test_eur_reference_converts_usd_and_chf_buckets(sf):  # noqa: F811
    from services.optimizer.stress_scenarios import convert_stress_scenarios

    _seed(sf, eur=EUR)
    st = convert_stress_scenarios(_stress_fx(sf, "EUR"))
    path = st.scenarios[GFC]
    for i in range(2):
        a, b = YEARS[i], YEARS[i + 1]
        usd_eur = (USD[b] / EUR[b]) / (USD[a] / EUR[a])
        chf_eur = (1 / EUR[b]) / (1 / EUR[a])
        assert path[i, 0] == pytest.approx((1 + EQ_2008[i]) * usd_eur, abs=1e-12)
        assert path[i, 4] == pytest.approx((1 + LIQ_2008[i]) * chf_eur, abs=1e-12)
    res = _eval(st, np.array([0.0, 0.0, 0.0, 0.0, 1.0]))[GFC]
    oracle = 1.0158 * 1.0002 * (16500 / 14800) - 1.0
    assert res["cumulative_return_bps"] == round(oracle * 10000)
    assert res["reference_currency"] == "EUR"


def test_missing_rates_are_typed_unavailable_never_local_values(sf):  # noqa: F811
    from core.stress_catalog import STRESS_CATALOG
    from services.optimizer.stress_scenarios import convert_stress_scenarios, stress_reasoning_lines

    _seed(sf)  # nur 2007-2009: alle anderen Krisen ohne Kurse
    st = convert_stress_scenarios(_stress_fx(sf, "CHF"))
    evals = _eval(st)
    assert list(evals) == [sc["id"] for sc in STRESS_CATALOG]
    for name, entry in evals.items():
        if name == GFC:
            continue
        assert entry["available"] is False and entry["reason_code"] == "BACKTEST_FX_RATE_MISSING"
        assert "cumulative_return_bps" not in entry and "max_drawdown_bps" not in entry
        assert "Wechselkurs" in entry["message"] and entry["label"]
    lines = stress_reasoning_lines(evals)
    assert any(line.startswith("Stress 'covid_2020' nicht ausgewiesen") for line in lines)
    assert any("CHF (vs. gleicher Verlauf ohne Krise; ungesichert umgerechnet)" in line for line in lines)


def test_stale_year_end_rate_blocks_scenario(sf):  # noqa: F811
    from services.optimizer.stress_scenarios import convert_stress_scenarios

    stale = dict(USD)
    del stale["2008-12-31"]
    stale["2008-12-15"] = 10600  # 16 Tage alt > 10 Tage Frischegrenze
    _seed(sf, usd=stale)
    st = convert_stress_scenarios(_stress_fx(sf, "CHF"))
    assert GFC not in st.scenarios
    (blocked,) = [u for u in st.unavailable if u["scenario_name"] == GFC]
    assert blocked["reason_code"] == "BACKTEST_FX_RATE_MISSING"


def test_without_fx_basis_no_numbers():
    from services.optimizer.stress_scenarios import stress_reasoning_lines

    assert _eval(None) is None
    (line,) = stress_reasoning_lines(None)
    assert line.startswith("Stress-Auswertung nicht ausgewiesen")


def test_solver_uses_context_stress_set_and_reference_currency():
    from dataclasses import replace

    from services.optimizer.solver import build_optimizer_context, run_solver
    from services.optimizer.stress_scenarios import STRESS_SCENARIOS, StressScenarioSet
    from tests.test_optimizer_stress_scenarios import _solver_kwargs

    kwargs = _solver_kwargs()
    ctx = build_optimizer_context(**kwargs)
    # Ohne Kursbasis: keine Zahlen, eine Begruendungszeile.
    res = run_solver(**kwargs, optimizer_context=ctx)
    assert res.stress_evaluations is None
    assert any(line.startswith("Stress-Auswertung nicht ausgewiesen") for line in res.reasoning)
    assert not any(line.startswith("Stress '") for line in res.reasoning)
    # Mit Set in EUR: Werte aus den uebergebenen Pfaden, Beschriftung EUR.
    st = StressScenarioSet(reference_currency="EUR", scenarios={GFC: STRESS_SCENARIOS[GFC] * 0.5})
    res = run_solver(**kwargs, optimizer_context=replace(ctx, stress_scenario_set=st))
    entry = res.stress_evaluations[GFC]
    assert entry["reference_currency"] == "EUR" and entry["max_drawdown_bps"] > 5000
    assert any(line.startswith(f"Stress '{GFC}'") and " EUR " in line for line in res.reasoning)
    assert not any(" CHF " in line for line in res.reasoning if line.startswith("Stress '"))


def test_stored_legacy_stress_is_not_shown_as_numbers():
    from services.optimizer.stress_scenarios import is_unconverted_stress_line, stored_stress_in_reference_currency

    legacy = {"financial_crisis_2008": {"scenario_name": "financial_crisis_2008", "cumulative_return_bps": -1475,
                                        "max_drawdown_bps": 3800, "crisis_impact_end_wealth_rappen": -1}}
    out = stored_stress_in_reference_currency(legacy)["financial_crisis_2008"]
    assert out["available"] is False and "cumulative_return_bps" not in out
    assert is_unconverted_stress_line("Stress 'x': Portfolio kumuliert -14.8%, Max. Drawdown (Portfolio) 38.0%, "
                                      "Krisen-Effekt auf End-Vermoegen -1 CHF (vs. gleicher Verlauf ohne Krise).")
    assert not is_unconverted_stress_line("Stress 'x': Portfolio kumuliert -29.1%, ... CHF (vs. gleicher Verlauf "
                                          "ohne Krise; ungesichert umgerechnet).")


# ---------------------------------------------------------------------------
# Zusatzpunkt 6: ein Katalog, gleiche Krise = gleiche Zahl
# ---------------------------------------------------------------------------


def test_optimizer_paths_are_the_replay_catalog():
    from core.stress_catalog import STRESS_CATALOG
    from services.backtest_stress import _SCENARIOS, stress_catalog_hash
    from services.optimizer.stress_scenarios import STRESS_SCENARIOS

    assert _SCENARIOS is STRESS_CATALOG
    # Katalog-Hash (Golden in test_core_evidence_golden_hashes). H-310a: neu, weil
    # die Covid-Etiketten jetzt die Kursfenster nennen (nur Text, keine Zahl).
    # H-317: bewusst neu (belegte Werte der Backtest-Proxies, proxy/source je Zelle);
    # vorher 6a521179... (#1158). Codex C-H333-03: 1973 Liquiditaet «assumption»; vorher 30a38a9b...
    assert stress_catalog_hash() == "a91da739e780ae9345cb24e34ea9ae0217fbe08e41f7c523faafcfc8dc402816"
    # 2008 ausgeschrieben (H-317): Aktien -40.71 %, Obligationen +5.24 %, Immobilien -37.73 %,
    # Alternative (Gold) +4.32 %, Geldmarkt Schweiz +1.58 %.
    gfc = STRESS_SCENARIOS[GFC]
    assert gfc[0].tolist() == pytest.approx([0.5929, 1.0524, 0.6227, 1.0432, 1.0158])
    assert set(STRESS_SCENARIOS) == {sc["id"] for sc in STRESS_CATALOG}


@pytest.mark.parametrize("ccy, released", [("CHF", False), ("CHF", True), ("EUR", False)])
def test_same_crisis_same_numbers_optimizer_and_backtest(sf, ccy, released, monkeypatch, tmp_path):  # noqa: F811
    """Optimierer-Panel und Backtest-/Depotcheck-Stress (compute_stress_bundle)
    zeigen fuer dieselbe Gewichtung dieselben Krisenzahlen -- h357b: vor und
    nach der Freigabe der Modellreihe (dieselbe Pruefung in beiden Kanaelen)."""
    if released:
        install_stress_model_release(monkeypatch, tmp_path)
    from core.stress_catalog import STRESS_CATALOG, fx_windows
    from services.backtest_stress import compute_stress_bundle
    from services.optimizer.stress_scenarios import convert_stress_scenarios

    dates = sorted({d for sc in STRESS_CATALOG for w in fx_windows(sc) for d in w})
    _fx(sf, "USD", [(d, 10000 + 37 * i) for i, d in enumerate(dates)])
    _fx(sf, "EUR", [(d, 15000 - 53 * i) for i, d in enumerate(dates)])
    mark_event_days_observed(sf)  # A1199-01
    weights_bps = {"equities": 4500, "bonds": 3000, "real_estate": 1000, "alternatives": 500, "liquidity": 1000}
    bundle = compute_stress_bundle(weights_bps, _stress_fx(sf, ccy))
    evals = _eval(convert_stress_scenarios(_stress_fx(sf, ccy)),
                  np.array([weights_bps[b] / 10000 for b in BUCKETS]))
    assert bundle["scenarios"]
    if ccy == "CHF":
        # d1chf2 (H-354 P2-D): Obligationen = Anleihen Schweiz in beiden Kanaelen;
        # ohne Jahreswert in beiden «nicht berechnet» mit demselben Grund.
        # d1chf3: Modellreihe; h357b: nur mit Freigabe, sonst «Modell nicht freigegeben».
        assert [sc["id"] for sc in bundle["scenarios"]] == (
            ["global_financial_crisis_2008", "covid_2020", "bonds_crash_2022"] if released else ["bonds_crash_2022"])
        expected = {sid: code for sid, code in CHF_BOND_CUSTOMER_REASONS.items()
                    if not (released and code == "STRESS_MODEL_NOT_RELEASED")}
        assert {u["id"]: u["reason_code"] for u in bundle["unavailable_scenarios"]} == expected
        for u in bundle["unavailable_scenarios"]:
            opt = evals[u["id"]]
            assert opt["available"] is False and opt["reason_code"] == u["reason_code"], u["id"]
            assert opt["message"] == u["message"]
        assert {u["id"] for u in bundle["unavailable_scenarios"]} == {
            n for n, e in evals.items() if not e["available"]}
        assert next(iter(evals.values()))["source_note"] == bundle["source_note"]
    else:
        assert not bundle["unavailable_scenarios"]
    for sc in bundle["scenarios"]:
        opt = evals[sc["id"]]
        assert opt["available"] is True, sc["id"]
        assert opt["cumulative_return_bps"] == sc["cumulative_return_bps"], sc["id"]
        assert opt["max_drawdown_bps"] == sc["max_drawdown_bps"], sc["id"]
        assert opt["label"] == sc["label"]


def test_optimizer_panel_chf_without_bonds_keeps_all_catalog_scenarios(sf):  # noqa: F811
    """d1chf2: ohne Obligationen-Gewicht gelten die Katalogzellen (alle Szenarien)."""
    from core.stress_catalog import STRESS_CATALOG, fx_windows
    from services.backtest_stress import compute_stress_bundle
    from services.optimizer.stress_scenarios import convert_stress_scenarios

    dates = sorted({d for sc in STRESS_CATALOG for w in fx_windows(sc) for d in w})
    _fx(sf, "USD", [(d, 10000 + 37 * i) for i, d in enumerate(dates)])
    mark_event_days_observed(sf)  # [INT] int4e (#1186 x #1199 A1199-01): Ereignistag beobachtet
    weights_bps = {"equities": 7500, "bonds": 0, "real_estate": 1000, "alternatives": 500, "liquidity": 1000}
    bundle = compute_stress_bundle(weights_bps, _stress_fx(sf, "CHF"))
    evals = _eval(convert_stress_scenarios(_stress_fx(sf, "CHF")),
                  np.array([weights_bps[b] / 10000 for b in BUCKETS]))
    assert len(bundle["scenarios"]) == len(STRESS_CATALOG) and all(e["available"] for e in evals.values())
    for sc in bundle["scenarios"]:
        assert evals[sc["id"]]["cumulative_return_bps"] == sc["cumulative_return_bps"], sc["id"]


def test_engine_generate_persists_reference_currency_stress(monkeypatch, tmp_path):
    """Kette Engine -> Optimierer -> Persistenz mit Kursen (CHF-Mandat).
    h357b: mit Freigabe der Modellreihe (GFC rechnet mit ihr)."""
    install_stress_model_release(monkeypatch, tmp_path)
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    import services.portfolio_engine as pe
    from database import Base
    from models.allocation import TargetAllocation
    from models.mandates import Mandate
    from services.backtest_stress import StressFx, compute_stress_bundle
    from tests.test_optimizer_phase6 import _seed_mandate, generate_target_allocation

    engine = create_engine(f"sqlite:///{tmp_path / 'p.db'}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    SF = sessionmaker(autocommit=False, autoflush=False, expire_on_commit=False, bind=engine)
    try:
        monkeypatch.setattr(pe.settings, "optimizer_mode", "stochastic")
        advisor_id, _cid, mid, _aid, _gid = _seed_mandate(SF)
        _seed(SF)
        with SF() as s:
            mandate = s.query(Mandate).filter(Mandate.id == mid).first()
            result = generate_target_allocation(s, mandate, advisor_id, preferences=None,
                                                stress_fx=StressFx(s, "CHF"))
            s.commit()
            stress = result.get("stress_evaluations")
            assert stress is not None, result.get("reasoning")
            fc = stress[GFC]
            w = result["target_allocation"]
            weights = [getattr(w, f"target_{b}_bps") / 10000 for b in BUCKETS]
            # d1chf2 (H-354 P2-D): CHF-Strategie mit Obligationen -> Obligationen
            # Schweiz wie im Backtest-Stress; d1chf3 (B-1): GFC mit der Modellreihe,
            # 2000-2002 und 1973/74 ohne Reihe «nicht berechnet».
            assert weights[BUCKETS.index("bonds")] > 0
            # Kurse nur fuer die Fenster der Finanzkrise geseedet: die anderen
            # Szenarien fehlen mangels Kurs oder Reihe.
            assert fc["available"] is True and fc["reference_currency"] == "CHF", fc
            # (ohne Kurs fuer diese Fenster nennt der Grund zuerst den Kurs)
            for sid in ("dotcom_2000_2002", "covid_2020", "bonds_crash_2022", "stagflation_1973_1974"):
                assert stress[sid]["available"] is False
                assert stress[sid]["reason_code"] == "BACKTEST_FX_RATE_MISSING", stress[sid]
            weights_bps = {b: getattr(w, f"target_{b}_bps") for b in BUCKETS}
            bundle = {sc["id"]: sc for sc in compute_stress_bundle(weights_bps, StressFx(s, "CHF"))["scenarios"]}
            assert list(bundle) == [GFC]
            assert abs(fc["cumulative_return_bps"] - bundle[GFC]["cumulative_return_bps"]) <= 1
            ta = s.query(TargetAllocation).filter(TargetAllocation.id == w.id).first()
            assert json.loads(ta.stress_evaluations_json) == stress
            # Kursprobe der Optimierer-Umrechnung auf derselben Strategie ohne Obligationen
            from services.optimizer.stress_scenarios import convert_stress_scenarios
            no_bonds = list(weights)
            no_bonds[0] += no_bonds[BUCKETS.index("bonds")]
            no_bonds[BUCKETS.index("bonds")] = 0.0
            fc = _eval(convert_stress_scenarios(StressFx(s, "CHF")), np.array(no_bonds))[GFC]
            assert fc["available"] is True and fc["reference_currency"] == "CHF"
            weights = no_bonds
            # H-317: belegte Katalogwerte 2008/2009 (vorher -42/10/-37/-23/2 und 30/7/35/16/0.5 %).
            cat = {0: (-0.4071, 0.0524, -0.3773, 0.0432, 0.0158), 1: (0.2999, 0.0593, 0.2799, 0.2504, 0.0002)}
            idx = 1.0
            for i in range(2):
                fx = USD[YEARS[i + 1]] / USD[YEARS[i]]
                idx *= sum(wj * (1 + rj) * (fx if j < 4 else 1.0)
                           for j, (wj, rj) in enumerate(zip(weights, cat[i])))
            # Gerundete Gewichte vs. Solver-Gewichte: hoechstens 2 bp Abstand.
            assert abs(fc["cumulative_return_bps"] - round((idx - 1) * 10000)) <= 2
    finally:
        engine.dispose()


def test_generate_router_passes_mandate_currency_fx():
    """Der Strategie-Router reicht StressFx in der Referenzwaehrung des Mandats."""
    import inspect

    import routers.allocation as ra

    assert "stress_fx=StressFx(db, mandate.base_currency)" in inspect.getsource(ra)
