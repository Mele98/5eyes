"""zb31 (Jahreswechsel 31.12.2026) / ADR-1b: Ausgangslage des Berichts am
gespeicherten Stichtag.

Befund: ``_derive_age`` und ``_derive_investment_horizon`` lasen
``date.today()``, waehrend Prognose, Zielspalten und Reserve-Nachrechnung
desselben Berichts unter dem gespeicherten Stichtag der Soll-Allokation laufen
(``_build_monte_carlo_paths_section``, ``_recompute_reserve_reasoning``).
Ein Reprint am 02.01.2027 eines Laufs vom 18.10.2026 zeigte deshalb
«Anlagehorizont 8 Jahre» (2035 - 2027) neben einer Prognose mit 9 Jahren
(2035 - 2026) und ein Alter, das nicht zum Stichtag passt.

Von Hand: Geburt 1970-11-30, Pensionsjahr 2035, Stichtag 2026-10-18:
Alter 55 (Geburtstag im Stichtagsjahr noch nicht erreicht), Horizont 9.
Wanduhr 2027-01-02: Alter 56, Horizont 8 -- die alte Rechnung.
"""
from __future__ import annotations

import datetime as _datetime
import sys
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

import services.advisory_report as ar  # noqa: E402
import services.valuation_clock as valuation_clock  # noqa: E402
from services.valuation_clock import bound_valuation_date  # noqa: E402

STICHTAG = date(2026, 10, 18)
WALL_CLOCKS = (date(2026, 10, 18), date(2026, 12, 31), date(2027, 1, 1), date(2027, 1, 2), date(2027, 12, 31))


def _pinned(day: date):
    class _Pinned(date):
        @classmethod
        def today(cls):
            return day

    return _Pinned


@pytest.fixture()
def report_inputs(monkeypatch):
    client = SimpleNamespace(date_of_birth="1970-11-30", country_of_residence="CH")
    mandate = SimpleNamespace(id="m-zb31", retirement_year=2035, base_currency="CHF", risk_profile_label="Ausgewogen")
    ta = SimpleNamespace(valuation_date=STICHTAG.isoformat())
    monkeypatch.setattr(ar, "_cached_current_ta", lambda db, m: ta)
    for name, value in (
        ("_derive_primary_goal_label", lambda db, m: "Vermoegensziel"),
        ("_derive_liquidity_need", lambda db, m: 0),
        ("_liquidity_need_currency", lambda db, m: "CHF"),
        ("_build_wealth_summary", lambda db, m, c: {}),
        ("_build_key_metrics", lambda db, m: {}),
    ):
        monkeypatch.setattr(ar, name, value)
    return client, mandate, ta


def _pin_wall_clock(monkeypatch, day: date) -> None:
    # beide Lesestellen: die alte (``from datetime import date`` in der
    # Funktion) und die einzige Engine-Lesestelle seit ADR-1b
    pinned = _pinned(day)
    monkeypatch.setattr(_datetime, "date", pinned)
    monkeypatch.setattr(valuation_clock, "date", pinned)


@pytest.mark.parametrize("wall", WALL_CLOCKS, ids=str)
def test_ausgangslage_age_and_horizon_use_the_stored_valuation_date(monkeypatch, report_inputs, wall):
    client, mandate, _ta = report_inputs
    _pin_wall_clock(monkeypatch, wall)
    info = ar._build_ausgangslage(None, mandate, client)["client_info"]
    assert (info["alter"], info["anlagehorizont_jahre"]) == (55, 9)


def test_ausgangslage_without_stored_valuation_date_keeps_the_wall_clock(monkeypatch, report_inputs):
    """Bestand ohne Stichtag (vor ADR-1b): Wanduhr wie bisher."""
    client, mandate, ta = report_inputs
    ta.valuation_date = None
    _pin_wall_clock(monkeypatch, date(2027, 1, 2))
    info = ar._build_ausgangslage(None, mandate, client)["client_info"]
    assert (info["alter"], info["anlagehorizont_jahre"]) == (56, 8)


def test_explicit_counterfactual_binding_moves_the_horizon(monkeypatch, report_inputs):
    """Positivkontrolle: ein anders gebundener Stichtag (ohne TA-Stichtag) wirkt."""
    client, mandate, ta = report_inputs
    ta.valuation_date = None
    with bound_valuation_date(date(2030, 1, 1)):
        info = ar._build_ausgangslage(None, mandate, client)["client_info"]
    assert info["anlagehorizont_jahre"] == 5
