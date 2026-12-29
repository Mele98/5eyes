"""H-294 C294-06: Tagespfad -- der Ankertag ist keine Jahresrendite, Teilperioden
stehen gesondert, nur vollstaendige Kalenderjahre zaehlen.

Codex H-333 C-H333-02: welche Jahre voll sind, entscheidet der Handelskalender
(services.backtest_year_coverage, tests/test_cdx02_trading_calendar_year_end.py);
``compute_metrics_daily`` uebernimmt die Entscheidung (``full_years``) und
rechnet ohne Entscheidung kein Jahr als voll."""
from __future__ import annotations

from services.backtest_strategy import compute_metrics_daily


def test_anchor_just_before_year_end_counts_no_year():
    m = compute_metrics_daily([(2020.999, 100), (2021.01, 101)], [100], risk_free_bps=0)
    assert m["years_count"] == 0
    assert m["win_rate_x100"] is None and m["best_year_label"] is None
    assert [p["year"] for p in m["partial_periods"]] == [2021]


def test_mid_year_start_is_partial_full_next_year_counts():
    path = [(2020.5, 100), (2020.999, 110), (2021.5, 99), (2021.999, 121)]
    m = compute_metrics_daily(path, [1000, -1000, 2222], risk_free_bps=0, full_years={2021})
    assert m["years_count"] == 1
    assert m["best_year_label"] == m["worst_year_label"] == 2021
    assert m["best_year_bps"] == 1000  # 110 -> 121
    assert [(p["year"], p["return_bps"]) for p in m["partial_periods"]] == [(2020, 1000)]


def test_full_years_from_early_january_count():
    # H-318a F-3: Basis 02.01.2020 (kein Vortag) laesst die Rendite des 02.01.
    # aus -- 2020 ist ein Teiljahr; 2021 (Basis Ende 2020) zaehlt voll.
    path = [(2020.003, 100), (2020.997, 110), (2021.997, 99)]
    m = compute_metrics_daily(path, [1000, -1000], risk_free_bps=0, full_years={2021})
    assert m["years_count"] == 1 and m["positive_years"] == 0 and m["negative_years"] == 1
    assert [(p["year"], p["return_bps"]) for p in m["partial_periods"]] == [(2020, 1000)]


def test_full_years_only_from_the_calendar_decision():
    path = [(2019.997, 100), (2020.997, 110), (2021.997, 99)]
    m = compute_metrics_daily(path, [1000, -1000], risk_free_bps=0, full_years={2020, 2021})
    assert m["years_count"] == 2 and m["partial_periods"] == []
    # Ohne Entscheidung (kein Kalender) ist kein Jahr voll -- nie aus dem Datum geraten.
    m = compute_metrics_daily(path, [1000, -1000], risk_free_bps=0)
    assert m["years_count"] == 0 and m["best_year_bps"] is None
    assert [p["year"] for p in m["partial_periods"]] == [2020, 2021]
