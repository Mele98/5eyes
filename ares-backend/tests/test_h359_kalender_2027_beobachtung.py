"""H-359 A1190-05 (c): Beobachtungsstatus neuer Tageskurse ab 2027.

Mit #1190 (w41b) traegt jeder Tageskurs ``observation``; ein Tag ohne
Kalenderbeleg bleibt NULL. Mit der Kalenderpflege ist ein Balken vom 4.1.2027
an der NYSE und der SIX «observed», der Neujahrstag «carried», ein SIX-Balken
2028 (Kalender nicht veroeffentlicht) weiterhin NULL.

``bar_observation`` liegt nicht auf der Basis dieses PR (#1179): die Tests
laufen erst auf dem Integrationsstand mit #1190 (sonst uebersprungen).
"""
from __future__ import annotations

from datetime import date
from types import SimpleNamespace

import pytest

from services.market_data import asset_class_price_backfill as backfill
from tests.market_data_fake_support import issued

if not hasattr(backfill, "bar_observation"):  # pragma: no cover - vor Integration mit #1190
    pytest.skip("Beobachtungsstatus (#1190) nicht auf diesem Stand", allow_module_level=True)


def _bar(day, volume=1000):
    return SimpleNamespace(date=day, close=100, adjusted_close=100, volume=volume)


@pytest.mark.parametrize("venue,day,expected", [
    ("XNYS", date(2027, 1, 4), "observed"),
    ("XSWX", date(2027, 1, 4), "observed"),
    ("XNYS", date(2027, 1, 1), "carried"),
    ("XSWX", date(2027, 12, 31), "carried"),
    ("XNYS", date(2027, 12, 31), "observed"),
    ("XNYS", date(2028, 6, 30), "observed"),
    ("XSWX", date(2028, 6, 30), None),  # SIX 2028 nicht veroeffentlicht
    ("XNYS", date(2029, 1, 3), None),  # ausserhalb der Reichweite
])
def test_observation_status_from_the_2027_2028_calendar(venue, day, expected):
    assert backfill.bar_observation(_bar(day), venue) == expected


def test_import_path_writes_observed_for_new_year_2027():
    """Importpfad (#1190 ``_fresh_series``): Anbieterbalken NYSE (URTH) und SIX
    (^SSMI) um den Jahreswechsel; 4.1.2027 beobachtet, Neujahr fortgeschrieben."""
    import datetime
    from decimal import Decimal

    from services.market_data.base import Bar

    def bar(symbol, day, close, ccy):
        c = Decimal(close)
        return issued(Bar(symbol=symbol, date=datetime.date.fromisoformat(day), open=c, high=c, low=c, close=c,
                   adjusted_close=c, currency=ccy, volume=10, source="yfinance"))

    fresh, *_r = backfill._fresh_series("Aktien", [bar("URTH", "2026-12-31", "100", "USD"),
                                                   bar("URTH", "2027-01-01", "100", "USD"),
                                                   bar("URTH", "2027-01-04", "101", "USD")], expected_symbol=None)
    assert {d: fresh[d][3] for d in sorted(fresh)} == {
        "2026-12-31": "observed", "2027-01-01": "carried", "2027-01-04": "observed"}
    fresh, *_r = backfill._fresh_series("Aktien", [bar("^SSMI", "2027-01-04", "12000", "CHF"),
                                                   bar("^SSMI", "2028-01-04", "12100", "CHF")], expected_symbol=None)
    assert fresh["2027-01-04"][3] == "observed" and fresh["2028-01-04"][3] is None
