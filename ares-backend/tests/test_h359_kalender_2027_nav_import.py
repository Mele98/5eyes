"""H-359 A1190-05: NAV-Import ueber den Jahreswechsel 2026/2027 (eingefrorenes Datum).

Bis 2026 bestaetigt, waere ab dem 01.01.2027 jeder taegliche NAV mit
``NAV_CALENDAR_UNPROVEN`` gesperrt worden. Mit der Kalenderpflege sind NYSE
2027/2028 und SIX 2027 belegt; SIX 2028 ist noch nicht veroeffentlicht und
bleibt fail-closed mit Datum.

Der NAV-Import (#1184) liegt nicht auf der Basis dieses PR (#1179): die Tests
laufen erst auf dem Integrationsstand mit (Modul fehlt -> uebersprungen).
Jede Probe auf einer frischen SQLite-Datei in tmp_path (nie Live-DB).
"""
from __future__ import annotations

import importlib.util
from datetime import date, datetime, timezone

import pytest

if importlib.util.find_spec("services.nav_history_import") is None:  # pragma: no cover - vor Integration
    pytest.skip("NAV-Import (#1184) nicht auf diesem Stand", allow_module_level=True)

from tests.test_d1_6_nav_import import _client, body, codes, dry, env, import_ok  # noqa: E402,F401
from tests.test_h352_nav_import_auflagen import US_ISIN, _add, _product, _us, _walk  # noqa: E402
from tests.test_h359_kalender_2027_2028 import FROZEN, _official_sessions  # noqa: E402

SIX = {"calendar": "XSWX", "reference": "Fondsvertrag § 18 (Bewertung an SIX-Handelstagen)",
       "valid_from": "2000-01-01"}


def _freeze(day):
    import time_machine

    return time_machine.travel(datetime(day.year, day.month, day.day, 12, 0, tzinfo=timezone.utc), tick=False)


@pytest.mark.parametrize("today", FROZEN)
def test_daily_nyse_fund_over_new_year_imports(env, today):
    call, factory = env
    _add(factory, _product("p-us", "t-a", isin=US_ISIN, asset_class="Aktien", currency="USD"))
    days = _official_sessions("XNYS", date(2026, 12, 1), today)
    assert date(2027, 1, 4) in days and date(2027, 1, 1) not in days
    payload = _us(_walk(days))
    with _freeze(today):
        report = dry(call, payload)
        assert report["ok"] is True, report["issues"][:3]
        assert codes(report) == []
        import_ok(call, payload)


@pytest.mark.parametrize("today", FROZEN)
def test_daily_six_fund_2027_imports_and_2028_stays_unproven(env, today):
    call, _factory = env
    days = _official_sessions("XSWX", date(2026, 12, 1), today)
    payload = body(_walk(days), valuation_calendars=[SIX])
    with _freeze(today):
        report = dry(call, payload)
    if today.year == 2027:
        assert report["ok"] is True, report["issues"][:3]
        assert codes(report) == []
    else:
        # SIX 2028 nicht veroeffentlicht: gesperrt mit dem ersten Tag 2028.
        assert report["ok"] is False
        unproven = [i for i in report["issues"] if i["code"] == "NAV_CALENDAR_UNPROVEN"]
        assert unproven and "2028" in unproven[0]["message"], report["issues"][:3]
        assert all(i["code"] == "NAV_CALENDAR_UNPROVEN" for i in report["issues"] if i["severity"] == "error")


@pytest.mark.parametrize("day,ok", [("2027-01-04", True), ("2027-01-01", False), ("2027-12-31", False),
                                    ("2027-12-30", True), ("2027-05-06", False)])
def test_six_valuation_days_2027(env, day, ok):
    call, _ = env
    with _freeze(date(2028, 6, 30)):
        report = dry(call, body([{"date": day, "nav": "100"}], valuation_calendars=[SIX]))
    assert report["ok"] is ok, report["issues"]
    if not ok:
        assert codes(report, "error") == ["NAV_DATE_NOT_VALUATION_DAY"]
