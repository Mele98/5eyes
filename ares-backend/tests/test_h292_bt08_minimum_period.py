"""H-292 BT-08 (D4): Kennzahlen erst ab 5 vollen Kalenderjahren.

Befund: Ein Einjahres-Backtest wies Volatilitaet 0,00 % und Sharpe 0,00 als
Zahlen aus; der gewaehlte Ausschnitt wurde nicht neben dem verfuegbaren
Zeitraum gezeigt. Jetzt: unter 5 vollen Jahren keine Kennzahlen (None,
PDF «—»), typisierter Grund BACKTEST_PERIOD_TOO_SHORT, Zeitraum immer im
Ergebnis (gewaehlt, verwendet, verfuegbar).
"""
from __future__ import annotations

import re
from datetime import date

from core.reason_codes import ReasonCode
import services.backtest_strategy as bts
from services.pdf.components.backtest_metrics import make_backtest_metrics_table
from tests.test_h292_bt01_backtest_fx import DE, _annual, _daily, _dense, _mandate, _run, sf  # noqa: F401


def _seed(sf, years):
    for y in years:
        _annual(sf, y, {de: 500 + 100 * (y % 7) for de in DE}, currency="CHF")


def test_short_period_has_no_metrics_but_typed_reason(sf):
    mid = _mandate(sf)
    _seed(sf, range(2015, 2025))
    res = _run(sf, mid, start_year=2021, end_year=2021, benchmark_weights_bps={"equities": 10000},
               strategy_fee_bps=100)
    m = res["soll"]["rebalanced"]["metrics"]
    assert m["years_count"] == 1
    for key in ("cagr_bps", "vol_bps", "sharpe_x100", "max_drawdown_bps", "best_year_bps", "win_rate_x100"):
        assert m[key] is None, key
    assert res["benchmark"]["rebalanced"]["metrics"]["cagr_bps"] is None
    assert res["soll"]["gross"]["rebalanced"]["metrics"]["vol_bps"] is None
    assert res["metrics_status"]["reason_code"] == ReasonCode.BACKTEST_PERIOD_TOO_SHORT
    assert any("Zeitraum zu kurz für Kennzahlen" in w for w in res["warnings"])
    assert res["soll"]["rebalanced"]["wealth_path_rappen"]  # Verlauf bleibt sichtbar
    assert res["period"] == {
        "start_year": 2021, "end_year": 2021,
        "requested_start_year": 2021, "requested_end_year": 2021,
        "available_start_year": 2015, "available_end_year": 2024,
        "full_calendar_years": 1, "min_full_years_for_metrics": 5,
    }


def test_five_full_years_show_metrics(sf):
    mid = _mandate(sf)
    _seed(sf, range(2015, 2020))
    res = _run(sf, mid)
    assert res["metrics_status"] is None
    assert res["soll"]["rebalanced"]["metrics"]["cagr_bps"] is not None
    assert res["period"]["full_calendar_years"] == 5


def test_daily_short_period_is_gated(sf):
    mid = _mandate(sf)
    _daily(sf, "CHF", _dense([("2023-01-02", 100_00), ("2023-06-30", 110_00), ("2023-12-29", 120_00)]))
    res = _run(sf, mid, resolution="daily")
    # H-318a F-3: Basis 02.01.2023 (kein Vortag) -> 2023 ist ein Teiljahr.
    assert res["metrics_status"]["full_calendar_years"] == 0
    assert res["soll"]["rebalanced"]["metrics"]["vol_bps"] is None


def test_full_calendar_years_daily():
    # C-H333-02: volle Jahre aus dem Handelskalender (NYSE): letzter Handelstag
    # 2017 = 29.12., 2022 = 30.12. Basis 02.01.2018 laesst die Rendite des
    # 02.01. aus (2018 Teiljahr), Ende 30.11.2022 ebenso.
    from services.backtest_year_coverage import daily_year_coverage, full_years

    nyse_year_ends = [date(2018, 12, 31), date(2019, 12, 31), date(2020, 12, 31), date(2021, 12, 31)]

    def n(anchor, last):
        mid = [date(y, 6, 30) for y in range(2018, last.year + 1) if anchor < date(y, 6, 30) < last]
        dates = sorted({anchor, last, *mid, *nyse_year_ends})
        return len(full_years(daily_year_coverage(dates, {"equities": "XNYS"})))

    assert n(date(2017, 12, 29), date(2022, 12, 30)) == 5
    assert n(date(2018, 1, 2), date(2022, 12, 30)) == 4
    assert n(date(2018, 3, 1), date(2022, 12, 30)) == 4
    assert n(date(2018, 1, 2), date(2022, 11, 30)) == 3


def test_pdf_shows_dash_not_zero_for_suppressed_metrics():
    metrics = {k: None for k in ("cagr_bps", "vol_bps", "sharpe_x100", "max_drawdown_bps",
                                 "best_year_bps", "worst_year_bps", "win_rate_x100")}
    metrics.update(total_return_bps=500, start_value_rappen=100_00, end_value_rappen=105_00,
                   years_count=1, positive_years=1)
    table = make_backtest_metrics_table(metrics)
    texts = [c.text for row in table._cellvalues for c in row if hasattr(c, "text")]
    # Platzhalter: «—» bzw. «nicht messbar» (H-294 C294-03, Darstellung #1102),
    # nie eine Zahl.
    plain = [re.sub(r"<[^>]+>", "", t).strip() for t in texts]
    assert sum(t in ("—", "nicht messbar") for t in plain) == 7, plain
