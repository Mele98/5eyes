"""Volle Kalenderjahre eines Tagesbacktests (Codex H-333 C-H333-02).

Eine einzige Entscheidung je Jahr, gespeichert im Ergebnis
(``period_dates["year_coverage"]``) und von Jahresrenditen, Teiljahrhinweis,
Mindestdauer und Kennzahlensperre gemeinsam gelesen.

Ein Jahr Y ist voll, wenn alle Bedingungen belegt sind:

* jede benoetigte Kursreihe hat einen bekannten Handelsplatz, und dessen
  Kalender (``services.trading_calendar``) ist fuer Y-1 und Y bestaetigt;
* alle Plaetze haben denselben letzten Handelstag L(Y-1) und L(Y);
* die Basis des Jahres (letzte Beobachtung vor dem 1.1.) ist L(Y-1);
* die letzte Beobachtung im Jahr ist L(Y);
* jeder benoetigte Devisenkurs ist an Basis- und Schlusstag tatsaechlich
  erfasst (kein fortgeschriebener Kurs an einer Jahresgrenze).

Sonst ist Y ein Teiljahr; jeder Grund steht als Code in ``reasons``. Es gibt
keine Toleranz und keinen geratenen Kalender.
"""
from __future__ import annotations

from datetime import date as Date
from typing import Iterable, Mapping, Sequence

from services.trading_calendar import (
    CALENDAR_CONFIRMED_THROUGH_YEAR,
    TRADING_CALENDAR_VERSION,
    last_trading_day,
)

YEAR_COVERAGE_VERSION = "h333-02/v1"

REASON_CALENDAR_UNKNOWN = "calendar_unknown"
REASON_CALENDAR_NOT_CONFIRMED = "calendar_not_confirmed"
REASON_VENUES_DISAGREE = "venues_disagree"
REASON_START_NOT_PREVIOUS_YEAR_END = "start_not_previous_year_end"
REASON_END_NOT_LAST_TRADING_DAY = "end_not_last_trading_day"
REASON_FX_NOT_OBSERVED = "fx_not_observed"
# Gruende, die den Kalender betreffen (nicht die Kursdaten): Sperrgrund
# BACKTEST_TRADING_CALENDAR_MISSING statt «Zeitraum zu kurz» (H-334 P2-5).
CALENDAR_REASONS = frozenset({REASON_CALENDAR_UNKNOWN, REASON_CALENDAR_NOT_CONFIRMED,
                              REASON_VENUES_DISAGREE})


def calendar_blocked_years(coverage: Mapping | None) -> list[int]:
    """Jahre, die allein oder auch wegen des Kalenders keine vollen Jahre sind."""
    return [y["year"] for y in (coverage or {}).get("years") or ()
            if not y.get("full") and CALENDAR_REASONS & set(y.get("reasons") or ())]


def _joint_last_trading_day(venues: Iterable[str | None], year: int) -> tuple[Date | None, str | None]:
    """(L(Y), Grund) ueber alle Plaetze; ``None`` mit Grund, wenn nicht belegt."""
    known = set(venues)
    if not known or None in known:
        return None, REASON_CALENDAR_UNKNOWN
    days = {last_trading_day(v, year) for v in known}
    if None in days:
        return None, REASON_CALENDAR_NOT_CONFIRMED
    if len(days) > 1:
        return None, REASON_VENUES_DISAGREE
    return days.pop(), None


def daily_year_coverage(
    dates: Sequence[Date],
    venues: Mapping[str, str | None],
    fx_observed: Mapping[str, Iterable[str]] | None = None,
) -> dict:
    """Entscheidung je Kalenderjahr der Tagesachse ``[Anker, erster Kurstag, ...]``.

    ``venues``: Handelsplatz je benoetigter Kursreihe (``None`` = unbekannt).
    ``fx_observed``: je benoetigter Waehrung die ISO-Daten mit erfasstem Kurs.

    Returns ``{"version", "calendar_version", "calendar_confirmed_through_year",
    "venues", "fx_currencies", "years": [{"year", "full", "from_date", "to_date",
    "expected_from_date", "expected_to_date", "reasons", "fx_missing",
    "series_without_calendar"}]}``. ``years`` enthaelt
    jedes Jahr mit mindestens einer Rendite (der Anker allein ist Basis).
    """
    fx_sets = {ccy: frozenset(ds) for ccy, ds in sorted((fx_observed or {}).items())}
    venue_list = [venues[k] for k in sorted(venues)]
    years: list[dict] = []
    if len(dates) >= 2:
        last_by_year: dict[int, Date] = {}
        for d in dates[1:]:
            last_by_year[d.year] = d
        prev = dates[0]
        for year in sorted(last_by_year):
            end = last_by_year[year]
            reasons: list[str] = []
            exp_start, why_start = _joint_last_trading_day(venue_list, year - 1)
            exp_end, why_end = _joint_last_trading_day(venue_list, year)
            for why in (why_start, why_end):
                if why and why not in reasons:
                    reasons.append(why)
            if exp_start is not None and prev != exp_start:
                reasons.append(REASON_START_NOT_PREVIOUS_YEAR_END)
            if exp_end is not None and end != exp_end:
                reasons.append(REASON_END_NOT_LAST_TRADING_DAY)
            fx_missing = [{"currency": ccy, "date": d.isoformat()}
                          for ccy, obs in fx_sets.items() for d in (prev, end)
                          if d.isoformat() not in obs]
            if fx_missing:
                reasons.append(REASON_FX_NOT_OBSERVED)
            years.append({
                "year": year,
                "full": not reasons,
                "from_date": prev.isoformat(),
                "to_date": end.isoformat(),
                "expected_from_date": exp_start.isoformat() if exp_start else None,
                "expected_to_date": exp_end.isoformat() if exp_end else None,
                "reasons": reasons,
                # H-334 P2-6: konkret fehlende Devisentage und Reihen ohne Kalender.
                "fx_missing": fx_missing,
                "series_without_calendar": sorted(k for k, v in venues.items() if v is None),
            })
            prev = end
    return {
        "version": YEAR_COVERAGE_VERSION,
        "calendar_version": TRADING_CALENDAR_VERSION,
        "calendar_confirmed_through_year": CALENDAR_CONFIRMED_THROUGH_YEAR,
        "venues": {k: venues[k] for k in sorted(venues)},
        "fx_currencies": sorted(fx_sets),
        "years": years,
    }


def full_years(coverage: Mapping | None) -> frozenset[int]:
    """Volle Jahre laut gespeicherter Entscheidung (ohne Entscheidung: keine)."""
    return frozenset(y["year"] for y in (coverage or {}).get("years") or () if y.get("full"))


def partial_years(coverage: Mapping | None) -> list[dict]:
    """Teiljahre ``[{"year", "from_date", "to_date", "expected_from_date",
    "expected_to_date", "reasons", "fx_missing", "series_without_calendar"}]``
    fuer Hinweis und PDF."""
    return [
        {k: y.get(k) for k in ("year", "from_date", "to_date", "expected_from_date",
                               "expected_to_date", "reasons", "fx_missing",
                               "series_without_calendar")}
        for y in (coverage or {}).get("years") or () if not y.get("full")
    ]
