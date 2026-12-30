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
