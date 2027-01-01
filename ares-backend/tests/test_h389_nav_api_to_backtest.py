"""H-389 (#1201 P3): Produkttest API -> Import -> Freigabe -> Backtest.

Eigener Fonds: NAV-Reihe per API (Probelauf, Staging und Freigabe durch eine
zweite Person, ``tests.test_d1_6_nav_import``), danach rechnet der Backtest
der Soll-Strategie mit genau dieser Reihe -- Jahresrenditen bruchgenau gegen
ein unabhaengiges Fraction-Orakel und Endvermoegen auf den Rappen. Der
Benchmark liest die NAV nie; der Depot-Check zeigt sie im Leistungsteil.
Stichtag eingefroren (02.01.2027).
"""
from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone
from fractions import Fraction
from types import SimpleNamespace

import pytest

from models.mandates import Mandate
from tests.test_d1_6_nav_import import _client, body, env, import_ok  # noqa: F401 - Fixtures und Helfer
from tests.test_pk36_nav_im_backtest import YEARS, _classes, _end, _mandate, _oracle_end_wealth

NOW = "2026-12-27T08:00:00.000Z"
BENCH = {"equities": 5000, "bonds": 4500, "real_estate": 0, "alternatives": 0, "liquidity": 500}


@pytest.fixture(autouse=True)
def _frozen(time_machine):
    time_machine.move_to(datetime(2027, 1, 2, 9, 0, tzinfo=timezone.utc), tick=False)


def _six_days(first: date, last: date) -> list[date]:
    """Handelstage laut Kalender der Schweizer Boerse (Bewertungskalender des Fonds)."""
    from services.trading_calendar import is_trading_day
    out, d = [], first
    while d <= last:
        if is_trading_day("XSWX", d) is True:
            out.append(d)
        d += timedelta(days=1)
    return out


def _nav_rows() -> tuple[list[dict], dict[date, Fraction]]:
    rows, navs, nav = [], {}, Fraction(100)
    for i, d in enumerate(_six_days(date(2018, 12, 3), date(2023, 12, 29))):
        nav += Fraction(3 if i % 5 else -7, 100)  # +0.03 / -0.07 CHF je Tag, deterministisch
        cents = nav.numerator * 100 // nav.denominator
        rows.append({"date": d.isoformat(), "nav": f"{cents // 100}.{cents % 100:02d}"})
        navs[d] = Fraction(rows[-1]["nav"])
    return rows, navs


def test_nav_from_the_api_reaches_the_backtest_to_the_rappen(env):
    from models.review import Product, RecommendationPosition
    from routers.pdf_reports import _build_depotcheck_performance
    from services.backtest_strategy import run_strategy_backtest

    call, factory = env
    with factory() as s:
        for pid, cls in (("p-other", "Obligationen"), ("p-liq", "Liquidität"), ("p-eq", "Aktien")):
            if s.get(Product, pid) is None:
                s.add(Product(id=pid, tenant_id="t-a", isin=None, product_name=pid, product_type="Fonds",
                              asset_class=cls, currency="CHF", is_active=1, created_at=NOW, updated_at=NOW))
        s.commit()
    rows, navs = _nav_rows()
    payload = body(rows)
    payload["return_basis"] = "TR"
    payload["valuation_calendars"] = [dict(payload["valuation_calendars"][0], valid_from="2018-01-01")]

    # API: Staging durch adm-a, Freigabe durch adm-b (Vier-Augen)
    staged, done = import_ok(call, payload)
    assert staged["status"] == "staged" and done["status"] == "approved", (staged, done)

    _classes(factory)
    mid = _mandate(factory, positions=(("p-a", 3000), ("p-other", 1000), ("p-eq", 5500), ("p-liq", 500)))
    with factory() as s:
        res = run_strategy_backtest(s, s.get(Mandate, mid), benchmark_weights_bps=BENCH)
    assert res.get("blocked") is None, res.get("blocked")

    # Orakel: Jahresrendite = NAV am letzten Bewertungstag / Vorjahr - 1 (Bruch)
    fund = res["fund_series"][0]
    year_end = {y: max(d for d in navs if d.year == y) for y in range(2018, 2024)}
    oracle = {y: navs[year_end[y]] / navs[year_end[y - 1]] - 1 for y in YEARS}
    assert {int(k): Fraction(v) for k, v in fund["returns_exact"].items()} == oracle
    # Endvermoegen (rebalanciert, ohne Kosten) auf den Rappen
    assert _end(res) - round(_oracle_end_wealth(oracle)) == 0

    # Depot-Check: die NAV-Reihe steht im Leistungsteil
    gate = SimpleNamespace(is_hidden=False, advisor_message=None, to_payload=lambda: {"is_hidden": False})
    with factory() as s:
        perf = _build_depotcheck_performance(s.get(Mandate, mid), s, gate,
                                             benchmark={"weights_bps": BENCH, "status": {"status": "available"}})
    assert (perf or {}).get("fund_series_rows")

    # Benchmark liest die NAV nie: ohne eigenen Fonds bitgleich, SOLL nicht
    with factory() as s:
        for pos in s.query(RecommendationPosition).filter(RecommendationPosition.product_id == "p-a"):
            pos.product_id = "p-other"
        s.commit()
        res_without = run_strategy_backtest(s, s.get(Mandate, mid), benchmark_weights_bps=BENCH)
    assert json.dumps(res["benchmark"], sort_keys=True, default=str) == json.dumps(
        res_without["benchmark"], sort_keys=True, default=str)
    assert _end(res) != _end(res_without) and not res_without.get("fund_series")
