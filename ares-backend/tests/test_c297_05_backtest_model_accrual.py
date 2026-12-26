"""Codex H-297 / C297-05 im Backtest: modellierter Zinsertrag (MODEL_ACCRUAL)
ist keine belegte Gesamtrendite.

Der Datenstapel (#1111) speichert Ertraege aus Zinssatzreihen als
``return_basis = "MODEL_ACCRUAL"`` statt ``"TR"``. Der Backtest darf solche
Reihen nicht als Gesamtrendite zusammenfassen und weist sie aus:
* ``return_basis`` ist nur «TR», wenn jede Zeile TR ist;
* ``return_basis_by_series`` / ``model_accrual_series`` nennen die Reihen;
* ein Hinweis in ``warnings`` (App und PDF zeigen ihn), sobald eine solche
  Reihe Gewicht hat -- auch fuer den Sub-Asset-Benchmark und fuer Altbestand,
  dessen Basis nur aus der Quellenangabe ableitbar ist.
"""
from __future__ import annotations

from tests.test_h292_bt01_backtest_fx import DE, _annual, _mandate, _run, sf  # noqa: F401

MIXED = {"equities": 6000, "bonds": 0, "real_estate": 0, "alternatives": 0, "liquidity": 4000}


def _seed_top(SF, years, liquidity_basis):
    for y in years:
        _annual(SF, y, {de: 500 for de in DE if de != "Liquiditaet"}, currency="CHF")
        _annual(SF, y, {"Liquiditaet": 100}, currency="CHF", basis=liquidity_basis)


def test_model_accrual_liquidity_is_not_reported_as_total_return(sf):
    mid = _mandate(sf, weights=MIXED)
    _seed_top(sf, range(2015, 2023), "MODEL_ACCRUAL")
    res = _run(sf, mid)
    assert res["return_basis"] != "TR"
    assert res["return_basis_by_series"]["liquidity"] == "MODEL_ACCRUAL"
    assert res["return_basis_by_series"]["equities"] == "TR"
    assert res["model_accrual_series"] == ["liquidity"]
    note = [w for w in res["warnings"] if "modellierter Zinsertrag" in w]
    assert note and note[0].startswith("Liquidität:"), res["warnings"]
    assert "keine beobachtete Gesamtrendite" in note[0]


def test_all_total_return_rows_stay_tr_without_note(sf):
    mid = _mandate(sf, weights=MIXED)
    _seed_top(sf, range(2015, 2023), "TR")
    res = _run(sf, mid)
    assert res["return_basis"] == "TR"
    assert res["model_accrual_series"] == []
    assert not [w for w in res["warnings"] if "modellierter Zinsertrag" in w]


def test_unweighted_model_accrual_series_gives_no_note(sf):
    mid = _mandate(sf)  # 100 % Aktien, Liquiditaet ohne Gewicht
    _seed_top(sf, range(2015, 2023), "MODEL_ACCRUAL")
    res = _run(sf, mid)
    assert res["model_accrual_series"] == ["liquidity"]  # Datenlage bleibt sichtbar
    assert not [w for w in res["warnings"] if "modellierter Zinsertrag" in w]


def test_sub_asset_benchmark_legacy_yield_accrual_row_is_flagged(sf):
    mid = _mandate(sf, weights=MIXED)
    _seed_top(sf, range(2015, 2023), "TR")
    for y in range(2015, 2023):
        # Altbestand: Spalten leer, Basis nur aus der Quelle ableitbar.
        _annual(sf, y, {"Liquiditaet_CHF": 80}, currency=None, basis=None, sub=True,
                source="backfill:test:geldmarkt:yield_accrual")
    res = _run(sf, mid, benchmark_sub_weights_bps={"Liquiditaet_CHF": 10000})
    meta = res["benchmark_sub_asset_meta"]
    assert meta is not None, res.get("benchmark_sub_asset_status")
    assert meta["return_basis"] == "MODEL_ACCRUAL"
    assert meta["model_accrual_series"] == ["Liquiditaet_CHF"]
    assert any(w.startswith("Sub-Asset-Benchmark – Liquidität CHF: modellierter Zinsertrag")
               for w in res["warnings"]), res["warnings"]
