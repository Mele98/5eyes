"""H-328 (Koordinator-Entscheid 27.12.2026): Backtest und Benchmark nur mit Gesamtrenditen.

Befund: Eine Kursreihe (PR) unterschaetzt ausschuettende Anlagen massiv (AGG
2021-2025 in CHF -24 % statt -12 %, H-328 Fall D). Bisher wurde sie nur
ausgewiesen, nicht gesperrt.

Vertrag, in beiden Aufloesungen:
* jede Reihe mit Gewicht > 0 (SOLL, Benchmark, Sub-Asset-Benchmark) muss eine
  belegte Gesamtrendite sein (``TR``) oder ein Modellertrag aus einem
  Geldmarktsatz (``MODEL_ACCRUAL``);
* ``PR`` gilt nur fuer Instrumente ohne Ausschuettung
  (``PRICE_EQUALS_TOTAL_RETURN_SYMBOLS``, je Symbol belegt, nicht je Klasse);
  die Anzeige nennt sie «ohne Ausschüttungen»;
* sonst ``BACKTEST_SERIES_PRICE_RETURN_ONLY`` mit Kundentext; eine geschaetzte
  (``TR_EST``) und eine unbekannte Basis (Altbestand) sperren wie PR;
* Reihen ohne Gewicht sperren nicht.
"""
from __future__ import annotations

import pytest

from tests.test_h292_bt01_backtest_fx import DE, _annual, _mandate, _run, sf  # noqa: F401
from tests.test_h328_daily_provenance import DAYS3, TR_PROV, _rows

BONDS = {"equities": 0, "bonds": 10000, "real_estate": 0, "alternatives": 0, "liquidity": 0}
GOLD = {"equities": 0, "bonds": 0, "real_estate": 0, "alternatives": 10000, "liquidity": 0}
EQ = {"equities": 10000, "bonds": 0, "real_estate": 0, "alternatives": 0, "liquidity": 0}
CODE = "BACKTEST_SERIES_PRICE_RETURN_ONLY"
YEARS = range(2021, 2026)
_BPS = {"Aktien": 900, "Obligationen": -150, "Immobilien": 400, "Alternative": 1200, "Liquiditaet": 80}


def _annual_years(SF, bonds_basis="TR", bonds_source="test", gold_basis="TR", gold_source="test"):
    for y in YEARS:
        _annual(SF, y, {k: v for k, v in _BPS.items() if k not in ("Obligationen", "Alternative")},
                currency="CHF")
        _annual(SF, y, {"Obligationen": _BPS["Obligationen"]}, currency="CHF", basis=bonds_basis,
                source=bonds_source)
        _annual(SF, y, {"Alternative": _BPS["Alternative"]}, currency="CHF", basis=gold_basis,
                source=gold_source)


def _notice(res, key="return_basis"):
    return next(n["text"] for n in res["required_notices"] if n["key"] == key)


def _assert_customer_text(text):
    assert "BACKTEST_" not in text and "price_return" not in text and "TR_EST" not in text
    assert "fehlt eine belegte Gesamtrendite" in text and "nicht gerechnet" in text


# --- Jahresmodus -------------------------------------------------------------
@pytest.mark.parametrize("basis,source,cause", [
    ("PR", "backfill:AGG:price_return", "price_return"),
    ("TR_EST", "test", "estimated"),
    (None, "backfill:AGG", "unknown"),  # Altbestand: Basis nicht belegt
])
def test_annual_weighted_series_without_total_return_blocks(sf, basis, source, cause):
    _annual_years(sf, bonds_basis=basis, bonds_source=source)
    res = _run(sf, _mandate(sf, weights=BONDS), start_year=2021, end_year=2025, strategy_fee_bps=0)
    assert res["blocked"]["reason_code"] == CODE
    assert res["soll"] is None and res["benchmark"] is None
    assert res["blocked"]["series"] == [{"series": "bonds", "cause": cause, "period": list(YEARS)}]
    text = res["blocked"]["message"]
    assert "Obligationen (2021–2025)" in text
    _assert_customer_text(text)


def test_annual_price_return_of_unweighted_series_does_not_block(sf):
    _annual_years(sf, bonds_basis="PR", bonds_source="backfill:AGG:price_return")
    res = _run(sf, _mandate(sf, weights=EQ), start_year=2021, end_year=2025, strategy_fee_bps=0)
    assert res.get("blocked") is None
    assert res["soll"]["rebalanced"]["annual_returns_bps"] == [900] * 5


def test_annual_benchmark_weight_counts_like_strategy_weight(sf):
    _annual_years(sf, bonds_basis="PR", bonds_source="backfill:AGG:price_return")
    res = _run(sf, _mandate(sf, weights=EQ), start_year=2021, end_year=2025, strategy_fee_bps=0,
               benchmark_weights_bps={**EQ, "equities": 6000, "bonds": 4000})
    assert res["blocked"]["reason_code"] == CODE


def test_annual_price_return_of_non_distributing_instrument_counts_as_total_return(sf):
    _annual_years(sf, gold_basis="PR", gold_source="backfill:GLD:price_return")
    res = _run(sf, _mandate(sf, weights=GOLD), start_year=2021, end_year=2025, strategy_fee_bps=0)
    assert res.get("blocked") is None
    assert res["return_basis_by_series"]["alternatives"] == "PR"  # Rohbasis bleibt
    assert res["price_equals_total_return_series"] == ["alternatives"]
    assert res["return_basis_series"] == [["Alternative", "PR_NO_DISTRIBUTION"]]
    assert "ohne Ausschüttungen (entspricht der Gesamtrendite)" in _notice(res)
    assert res["soll"]["rebalanced"]["annual_returns_bps"] == [1200] * 5


def test_same_symbol_rule_is_per_instrument_not_per_asset_class(sf):
    # Alternative mit einem ausschuettenden Proxy als Kursrendite: sperrt.
    _annual_years(sf, gold_basis="PR", gold_source="backfill:PSP:price_return")
    res = _run(sf, _mandate(sf, weights=GOLD), start_year=2021, end_year=2025, strategy_fee_bps=0)
    assert res["blocked"]["reason_code"] == CODE


def test_money_market_rate_accrual_is_accepted(sf):
    for y in YEARS:
        _annual(sf, y, {k: v for k, v in _BPS.items() if k != "Liquiditaet"}, currency="CHF")
        _annual(sf, y, {"Liquiditaet": 80}, currency="CHF", basis="MODEL_ACCRUAL",
                source="backfill:^IRX:yield_accrual")
    res = _run(sf, _mandate(sf, weights={**EQ, "equities": 0, "liquidity": 10000}),
               start_year=2021, end_year=2025, strategy_fee_bps=0)
    assert res.get("blocked") is None


def test_sub_asset_benchmark_with_price_index_is_not_computed(sf):
    """CH-Large hat ohne Bloomberg nur den Kursindex (H-328 P1-3)."""
    _annual_years(sf)
    for y in YEARS:
        _annual(sf, y, {"Aktien_CH_Large": 1500}, currency="CHF", basis="PR", sub=True,
                source="backfill:yfinance:^SSMI")
        _annual(sf, y, {"Aktien_CH_SmallMid": 1700}, currency="CHF", sub=True,
                source="backfill:yfinance:^SPIEX")
    res = _run(sf, _mandate(sf, weights=EQ), start_year=2021, end_year=2025, strategy_fee_bps=0,
               benchmark_sub_weights_bps={"Aktien_CH_Large": 5000, "Aktien_CH_SmallMid": 5000})
    assert res.get("blocked") is None and res["soll"] is not None  # Strategie bleibt
    assert res["benchmark_sub_asset"] is None
    status = res["benchmark_sub_asset_status"]
    assert status["reason_code"] == CODE
    assert status["series"][0]["series"] == "Aktien_CH_Large"
    from services.backtest_strategy import SUB_ASSET_LABELS_DE

    assert f"Für {SUB_ASSET_LABELS_DE['Aktien_CH_Large']} (2021–2025)" in status["message"]
    assert SUB_ASSET_LABELS_DE["Aktien_CH_SmallMid"] not in status["message"]  # TR-Reihe sperrt nicht
    assert "Sub-Asset-Benchmark wird deshalb nicht gerechnet" in status["message"]


# --- Tagesmodus --------------------------------------------------------------
def _daily_all(SF, bonds_prov, gold_prov=None):
    for cls in DE:
        prov = bonds_prov if cls == "Obligationen" else (gold_prov if cls == "Alternative" and gold_prov
                                                          else {**TR_PROV, "symbol": cls})
        # H-343 (C-H343-04): Quelle und Symbol je Zeile stimmen ueberein.
        source = f"backfill:{prov['symbol']}" if prov.get("symbol") else "backfill:X"
        _rows(SF, cls, [(d, 100_00 + i, {"raw_close_rappen": 100_00 + i}) for i, d in enumerate(DAYS3)],
              source=source, **prov)


@pytest.mark.parametrize("prov,cause", [
    ({**TR_PROV, "provider": "stooq", "symbol": "AGG", "return_basis": "PR", "adjustment_as_of": None},
     "price_return"),
    ({"provider": None, "symbol": None, "return_basis": None, "adjustment_as_of": None}, "unknown"),
])
def test_daily_weighted_series_without_total_return_blocks(sf, prov, cause):
    _daily_all(sf, prov)
    res = _run(sf, _mandate(sf, weights=BONDS), resolution="daily")
    assert res["resolution_used"] == "daily"
    assert res["blocked"]["reason_code"] == CODE
    assert res["blocked"]["series"] == [{"series": "bonds", "cause": cause,
                                         "period": ["2023-01-02", "2023-01-04"]}]
    assert "Obligationen (02.01.2023–04.01.2023)" in res["blocked"]["message"]
    _assert_customer_text(res["blocked"]["message"])


def test_daily_price_return_of_non_distributing_instrument_counts_as_total_return(sf):
    # H-337 P2-4: Positivliste je (Reihe, Anbieter, Symbol) -- GLD vom Standardanbieter.
    gold = {**TR_PROV, "provider": "yfinance", "symbol": "GLD", "return_basis": "PR", "adjustment_as_of": None}
    _daily_all(sf, {**TR_PROV, "symbol": "AGG"}, gold_prov=gold)
    res = _run(sf, _mandate(sf, weights=GOLD), resolution="daily")
    assert res.get("blocked") is None
    assert res["return_basis_series"] == [["Alternative", "PR_NO_DISTRIBUTION"]]
    assert "ohne Ausschüttungen" in _notice(res)


def test_daily_unweighted_price_return_series_does_not_block(sf):
    _daily_all(sf, {**TR_PROV, "provider": "stooq", "symbol": "AGG", "return_basis": "PR",
                    "adjustment_as_of": None})
    res = _run(sf, _mandate(sf, weights=EQ), resolution="daily")
    assert res.get("blocked") is None


def test_pdf_shows_the_block_reason_like_the_app(sf):
    """G4: das PDF des gesperrten Backtests zeigt denselben Grund wie die App."""
    from models.mandates import Mandate
    from routers.pdf_reports import _build_backtest_data

    _annual_years(sf, bonds_basis="PR", bonds_source="backfill:AGG:price_return")
    mid = _mandate(sf, weights=BONDS)
    res = _run(sf, mid, start_year=2021, end_year=2025, strategy_fee_bps=0)
    with sf() as s:
        data = _build_backtest_data(s.get(Mandate, mid), s, start_year=2021, end_year=2025,
                                    benchmark_weights_bps=None, resolution="annual", strategy_fee_bps=0)
    assert dict(data.blocked)["reason_code"] == CODE
    assert dict(data.blocked)["message"] == res["blocked"]["message"]
    assert res["blocked"]["message"] in " ".join(str(w) for w in (data.warnings or []))
