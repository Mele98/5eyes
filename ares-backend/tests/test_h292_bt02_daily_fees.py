"""H-292 BT-02 (D2): Kosten im Tagesmodus wie im Jahresmodus.

Befund: ``resolution=daily`` ignorierte strategy_fee_bps/benchmark_fee_bps
(Netto == Brutto, keine Kostenfelder), die App beschriftete trotzdem «Netto».
Jetzt: dieselben Jahreskosten zeitanteilig abgegrenzt (volles Jahr = (1-f)
wie im Jahresmodus), Kostenfelder, Brutto-Block und Kostenbasis im Ergebnis.
"""
from __future__ import annotations

from datetime import date

from services.backtest_strategy import BUCKETS, compound_daily_path, compound_wealth_path
from tests.test_h292_bt01_backtest_fx import DE, _annual, _daily, _dense, _mandate, _run, sf  # noqa: F401

W = {"equities": 6000, "bonds": 4000, "real_estate": 0, "alternatives": 0, "liquidity": 0}


def test_full_year_daily_fee_equals_annual_fee():
    flat = {b: 0 for b in BUCKETS}
    series = [(date(2021, 6, 30), flat), (date(2021, 12, 31), flat)]
    daily = compound_daily_path(100_000_00, W, date(2020, 12, 31), series, rebalance=True,
                                fee_bps_per_year=200)
    annual = compound_wealth_path(100_000_00, W, [(2021, flat)], rebalance=True, fee_bps_per_year=200)
    assert abs(daily["wealth_path_rappen"][-1][1] - annual["wealth_path_rappen"][-1][1]) <= 1
    assert daily["fee_bps_per_year"] == 200


def test_daily_backtest_applies_fees_and_reports_them(sf):
    mid = _mandate(sf)
    _daily(sf, "CHF", _dense([("2023-01-02", 100_00), ("2023-06-30", 110_00), ("2023-12-29", 120_00)]))
    gross = _run(sf, mid, resolution="daily")
    net = _run(sf, mid, resolution="daily", strategy_fee_bps=200,
               benchmark_weights_bps={"equities": 10000}, benchmark_fee_bps=100)
    g_end = gross["soll"]["rebalanced"]["metrics"]["end_value_rappen"]
    n_end = net["soll"]["rebalanced"]["metrics"]["end_value_rappen"]
    assert n_end < g_end
    assert net["strategy_fee_bps"] == 200 and net["benchmark_fee_bps"] == 100
    assert net["soll"]["gross"]["rebalanced"]["metrics"]["end_value_rappen"] == g_end
    assert "gross" in net["benchmark"]
    # C305-01 (Codex H-305): freie Eingabe ist eine Annahme, nie «net».
    assert net["cost_basis"] == {"strategy": "assumed", "benchmark": "assumed"}
    assert net["fee_origin"] == {"strategy": "assumed_user_input", "benchmark": "assumed_user_input"}
    assert net["cost_source"] == "eingabe"
    assert gross["cost_basis"] == {"strategy": "gross", "benchmark": "gross"}
    assert gross["cost_source"] is None


# --- D2 strikt (Vertrag mit BT-07/PDF): «Netto» nur aus der Gebührenvereinbarung ---
import json  # noqa: E402
from pathlib import Path  # noqa: E402

from models.allocation import OptimizerPolicy  # noqa: E402

AGREEMENT = {"default_advisory_fee_bps": 80, "custody_fee_bps": 20, "management_fee_bps": 0,
             "platform_fee_bps": 0, "onboarding_fee_bps": 0, "entry_fee_bps": 0}


def _set_agreement(SF, agreement):
    with SF() as s:
        pol = s.query(OptimizerPolicy).filter(OptimizerPolicy.is_current == 1).one()
        pol.fee_model_json = json.dumps(agreement) if agreement is not None else None
        s.commit()


def _end(res):
    return res["soll"]["rebalanced"]["wealth_path_rappen"][-1][1]


def test_fee_agreement_is_the_net_basis(sf):
    mid = _mandate(sf)
    _daily(sf, "CHF", _dense([("2023-01-02", 100_00), ("2023-06-30", 110_00), ("2023-12-29", 120_00)]))
    gross = _run(sf, mid, resolution="daily")
    assert gross["fee_basis"] == "gross" and gross["strategy_fee_bps"] == 0
    _set_agreement(sf, AGREEMENT)
    _annual(sf, 2023, {de: 500 for de in DE}, currency="CHF")
    for resolution in ("daily", "annual"):
        res = _run(sf, mid, resolution=resolution)
        assert res["resolution_used"] == resolution
        assert res["fee_basis"] == "fee_agreement"
        assert res["strategy_fee_bps"] == 100  # 80 Beratung + 20 Depot (jährliche Sätze)
        # C305-01: ohne Empfehlungslauf ist es die Vereinbarung der Firma.
        assert res["cost_source"] == "firmenvereinbarung"
        assert res["fee_origin"]["strategy"] == "firm_policy_not_mandate_specific"
        assert res["cost_basis"]["strategy"] == "net"
    net = _run(sf, mid, resolution="daily")
    assert _end(net) < _end(gross)


def test_free_input_is_never_net(sf):
    mid = _mandate(sf)
    _set_agreement(sf, AGREEMENT)
    _daily(sf, "CHF", _dense([("2023-01-02", 100_00), ("2023-06-30", 110_00), ("2023-12-29", 120_00)]))
    res = _run(sf, mid, resolution="daily", strategy_fee_bps=150)
    assert res["fee_basis"] == "user_input" and res["strategy_fee_bps"] == 150
    assert res["fee_basis"] != "fee_agreement"
    # App: «Netto»/«gemäss Vereinbarung» nur bei fee_basis == "fee_agreement".
    # Jede «Netto»-Anzeige der App haengt an fee_basis == "fee_agreement"
    # (eigene Zeile hier, bzw. Server-Pflichthinweise aus #1102).
    js = (Path(__file__).resolve().parents[2] / "ares-desktop/frontend/ares-main-12.js").read_text(encoding="utf-8")
    assert "<b>Netto p.a.</b>" not in js
    netto = [ln for ln in js.splitlines() if "Netto" in ln and "<b>" in ln]
    assert all("data.fee_basis==='fee_agreement'" in ln for ln in netto), netto
    assert netto or "data.required_notices" in js


def test_incomplete_agreement_stays_gross(sf):
    mid = _mandate(sf)
    _set_agreement(sf, {"default_advisory_fee_bps": 80})  # übrige Sätze weder Wert noch «nicht anwendbar»
    _daily(sf, "CHF", _dense([("2023-01-02", 100_00), ("2023-06-30", 110_00), ("2023-12-29", 120_00)]))
    res = _run(sf, mid, resolution="daily")
    assert res["fee_basis"] == "gross" and res["strategy_fee_bps"] == 0
