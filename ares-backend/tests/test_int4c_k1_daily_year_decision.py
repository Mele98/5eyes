"""int4c [INT] K1 (H-336 K1, #1175 x #1178): EINE Jahresentscheidung im Tagesmodus.

#1175 (H-340 C-H340-03) fuehrt die Weiche ``_daily_full_year_decision`` ein:
eine Liste voller Jahre fuer Kennzahlen, Jahreszeilen, Fenster, Teiljahre und
Periodenzaehler, auf beiden Vergleichsseiten und in allen Varianten. #1178
(C-H333-02) entscheidet volle Jahre aus dem Handelskalender
(``daily_year_coverage``). Nach dem Merge lief der Tageslauf an der Weiche
vorbei; die Weiche selbst lieferte ``None`` (Datumsregel). Jetzt ist die
Kalenderentscheidung die Weiche.

Ende-zu-Ende im Tagesmodus mit echtem Kalender (XNYS, Referenzkalender des
Tests, nicht das Produkt), ohne Monkeypatch:
* lueckenlos 2017-2024: 8 volle Jahre, Jahreszeilen, Fenster und Zaehler gleich;
* fehlt der letzte Handelstag 2020, sind 2020 (Ende) und 2021 (Basis)
  Teiljahre: «Letzte 5 Jahre» (2020-2024) ist kein lueckenloses Fenster,
  «Ganze Laufzeit» nennt 8 Kalenderjahre, davon 6 volle.
"""
from __future__ import annotations

from datetime import date

from tests.test_cdx02_trading_calendar_year_end import CLOSED, _seed, _sessions
from tests.test_h292_bt01_backtest_fx import _mandate, _run, sf  # noqa: F401
from tests.test_h310a_backtest_daily_truth import BALANCED, _random_walk

BENCH = {"equities": 6000, "bonds": 4000}


def _last_session(year: int) -> date:
    d = date(year, 12, 31)
    while d.weekday() >= 5 or d in CLOSED["XNYS"]:
        d = date.fromordinal(d.toordinal() - 1)
    return d


def _oracle_full_years(days: list[date]) -> list[int]:
    """Unabhaengig vom Produkt: Jahr Y voll, wenn der letzte Handelstag von Y-1
    (Basis) und der von Y (Ende) in der Reihe liegen."""
    have = set(days)
    return [y for y in range(days[0].year + 1, days[-1].year + 1)
            if _last_session(y - 1) in have and _last_session(y) in have]


def _case(SF, *, drop=()):
    days = [d for d in _sessions("XNYS", date(2016, 12, 30), date(2024, 12, 31)) if d not in drop]
    _seed(SF, _random_walk(days, 1175), source="backfill:URTH")
    res = _run(SF, _mandate(SF, weights=BALANCED), resolution="daily", benchmark_weights_bps=dict(BENCH))
    assert res["resolution_used"] == "daily"
    return days, res


def _decided(res) -> list[int]:
    return [y["year"] for y in res["period_dates"]["year_coverage"]["years"] if y["full"]]


def _assert_one_decision(res, expected: list[int]) -> None:
    assert _decided(res) == expected
    assert [r["year"] for r in res["annual_table"]["rows"]] == expected
    assert res["period"]["full_calendar_years"] == len(expected)
    assert not {p["year"] for p in res["partial_years"]} & set(expected)
    for side in ("soll", "benchmark"):
        view = res[side]
        for block in [view] + ([view["gross"]] if view.get("gross") else []):
            for key in ("rebalanced", "no_rebalance"):
                assert block[key]["metrics"]["years_count"] == len(expected), (side, key)


def test_daily_mode_with_calendar_fills_years_windows_and_counter(sf):
    days, res = _case(sf)
    expected = _oracle_full_years(days)
    assert expected == list(range(2017, 2025))
    _assert_one_decision(res, expected)
    assert res["partial_years"] == []
    win = res["windows"]
    assert (win["standard"]["start_year"], win["standard"]["end_year"]) == (2017, 2024)
    assert (win["rolling_5"]["start_year"], win["rolling_5"]["end_year"], win["rolling_5"]["years"]) == (2020, 2024, 5)
    assert res["relative_metrics"]["available"] is True
    assert res["relative_metrics"]["rolling_5"]["gross"]["te_bps"] is not None
    assert res["metrics_status"] is None


def test_daily_mode_partial_year_in_the_middle_breaks_the_last_five_years(sf):
    gap = _last_session(2020)
    days, res = _case(sf, drop={gap})
    expected = _oracle_full_years(days)
    assert expected == [2017, 2018, 2019, 2022, 2023, 2024]
    _assert_one_decision(res, expected)
    assert sorted(p["year"] for p in res["partial_years"]) == [2020, 2021]
    win = res["windows"]
    assert win["rolling_5"]["start_year"] is None
    assert win["rolling_5"]["reason_code"] == "BACKTEST_ROLLING_WINDOW_GAP"
    assert res["relative_metrics"]["rolling_5"]["gross"] is None
    assert win["standard"]["gap_years"] == [2020, 2021]
    assert win["standard"]["span_text"] == "2017–2024 (8 Kalenderjahre, davon 6 volle)"
    assert res["metrics_status"] is None  # 6 volle Jahre >= 5
