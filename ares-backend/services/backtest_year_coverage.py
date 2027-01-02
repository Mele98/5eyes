"""Volle Kalenderjahre eines Tagesbacktests (Codex H-333 C-H333-02).

Eine einzige Entscheidung je Jahr, gespeichert im Ergebnis
(``period_dates["year_coverage"]``) und von Jahresrenditen, Teiljahrhinweis,
Mindestdauer und Kennzahlensperre gemeinsam gelesen.

Ein Jahr Y ist voll, wenn alle Bedingungen belegt sind:

* jede benoetigte Kursreihe hat einen bekannten Handelsplatz, und dessen
  Kalender (``services.trading_calendar``) ist fuer Y-1 und Y bestaetigt
  (ein Bewertungskalender gilt erst ab seinem Gueltig-ab-Datum);
* H-345 N6: jede Reihe wird an ihrem EIGENEN letzten Handelstag L_i(Y)
  bewertet (letzter Bewertungskurs je Instrument am Periodenende). Der
  Jahresschluss der Achse ist E(Y) = max_i L_i(Y); eine Reihe mit frueherem
  L_i(Y) traegt dort ihren Kurs vom L_i(Y) (``backtest_data``), ein
  abweichender Kurs zwischen L_i(Y) und E(Y) ist ein Widerspruch;
* die Basis des Jahres (letzte Beobachtung vor dem 1.1.) ist E(Y-1);
* die letzte Beobachtung im Jahr ist E(Y);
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
    CALENDAR_CONFIRMED_THROUGH_YEAR_BY_VENUE,
    TRADING_CALENDAR_VERSION,
    calendar_base_venue,
    last_trading_day,
    recheck_overdue,
    year_end_unproven_closure,
)

YEAR_COVERAGE_VERSION = "h345-n6/v2"

REASON_CALENDAR_UNKNOWN = "calendar_unknown"
REASON_CALENDAR_NOT_CONFIRMED = "calendar_not_confirmed"
# Nicht mehr erzeugt (H-345 N6: Bewertung je Reihe); bleibt fuer gespeicherte
# Ergebnisse lesbar.
REASON_VENUES_DISAGREE = "venues_disagree"
REASON_CALENDAR_NOT_VALID = "calendar_not_valid"
# H-349: der letzte Handelstag haengt an einem Schliesstag mit «Beleg offen».
REASON_CLOSURE_UNPROVEN = "calendar_closure_unproven"
# CIO-Entscheid A1208b-03: bestaetigtes Jahr begonnen, ohne erneuten Abgleich
# im Vorjahres-Q4 (alle Plaetze, ``trading_calendar.recheck_overdue``) --
# seine Tage sind unbestimmt.
REASON_CALENDAR_RECHECK_OVERDUE = "calendar_recheck_overdue"
REASON_YEAR_END_PRICE_CONFLICT = "year_end_price_conflict"
REASON_START_NOT_PREVIOUS_YEAR_END = "start_not_previous_year_end"
REASON_END_NOT_LAST_TRADING_DAY = "end_not_last_trading_day"
REASON_FX_NOT_OBSERVED = "fx_not_observed"
# Gruende, die den Kalender betreffen (nicht die Kursdaten): Sperrgrund
# BACKTEST_TRADING_CALENDAR_MISSING statt «Zeitraum zu kurz» (H-334 P2-5).
CALENDAR_REASONS = frozenset({REASON_CALENDAR_UNKNOWN, REASON_CALENDAR_NOT_CONFIRMED,
                              REASON_CALENDAR_NOT_VALID, REASON_VENUES_DISAGREE,
                              REASON_CLOSURE_UNPROVEN, REASON_CALENDAR_RECHECK_OVERDUE})


def calendar_blocked_years(coverage: Mapping | None) -> list[int]:
    """Jahre, die allein oder auch wegen des Kalenders keine vollen Jahre sind."""
    return [y["year"] for y in (coverage or {}).get("years") or ()
            if not y.get("full") and CALENDAR_REASONS & set(y.get("reasons") or ())]


def series_year_ends(venues: Mapping[str, str | None], year: int,
                     valid_from: Mapping[str, Date] | None = None) -> tuple[dict[str, Date] | None, str | None]:
    """H-345 N6: letzter Handelstag L_i(Y) je Reihe, oder ``None`` mit Grund
    (Kalender unbekannt, nicht bestaetigt, Bewertungskalender noch nicht
    gueltig)."""
    if not venues or None in venues.values():
        return None, REASON_CALENDAR_UNKNOWN
    if any(year_end_unproven_closure(v, year) is not None for v in venues.values()):
        return None, REASON_CLOSURE_UNPROVEN
    days = {k: last_trading_day(v, year) for k, v in venues.items()}
    if None in days.values():
        if any(days[k] is None and recheck_overdue(calendar_base_venue(v), year) for k, v in venues.items()):
            return None, REASON_CALENDAR_RECHECK_OVERDUE
        return None, REASON_CALENDAR_NOT_CONFIRMED
    for k, since in (valid_from or {}).items():
        if k in days and since is not None and days[k] < since:
            return None, REASON_CALENDAR_NOT_VALID
    return days, None


def _joint_year_end(venues: Mapping[str, str | None], year: int,
                    valid_from: Mapping[str, Date] | None) -> tuple[Date | None, str | None]:
    """(E(Y), Grund): Jahresschluss der Achse = spaetester L_i(Y)."""
    days, why = series_year_ends(venues, year, valid_from)
    return (max(days.values()), None) if days else (None, why)


def daily_year_coverage(
    dates: Sequence[Date],
    venues: Mapping[str, str | None],
    fx_observed: Mapping[str, Iterable[str]] | None = None,
    *,
    valid_from: Mapping[str, Date] | None = None,
    year_end_conflicts: Mapping[int, Sequence[str]] | None = None,
) -> dict:
    """Entscheidung je Kalenderjahr der Tagesachse ``[Anker, erster Kurstag, ...]``.

    ``venues``: Kalender je benoetigter Kursreihe (``None`` = unbekannt).
    ``fx_observed``: je benoetigter Waehrung die ISO-Daten mit erfasstem Kurs.
    ``valid_from``: Gueltig-ab eines Bewertungskalenders je Reihe.
    ``year_end_conflicts``: je Jahr die Reihen mit abweichendem Kurs zwischen
    ihrem L_i(Y) und E(Y) (``backtest_data``).

    Returns ``{"version", "calendar_version", "calendar_confirmed_through_year",
    "venues", "fx_currencies", "years": [{"year", "full", "from_date", "to_date",
    "expected_from_date", "expected_to_date", "reasons", "fx_missing",
    "series_without_calendar", "series_year_end"}]}``. ``years`` enthaelt
    jedes Jahr mit mindestens einer Rendite (der Anker allein ist Basis).
    """
    fx_sets = {ccy: frozenset(ds) for ccy, ds in sorted((fx_observed or {}).items())}
    series = {k: venues[k] for k in sorted(venues)}
    conflicts = {int(y): sorted(v) for y, v in (year_end_conflicts or {}).items()}
    years: list[dict] = []
    if len(dates) >= 2:
        last_by_year: dict[int, Date] = {}
        for d in dates[1:]:
            last_by_year[d.year] = d
        prev = dates[0]
        for year in sorted(last_by_year):
            end = last_by_year[year]
            reasons: list[str] = []
            exp_start, why_start = _joint_year_end(series, year - 1, valid_from)
            exp_end, why_end = _joint_year_end(series, year, valid_from)
            own_end, _why = series_year_ends(series, year, valid_from)
            for why in (why_start, why_end):
                if why and why not in reasons:
                    reasons.append(why)
            if exp_start is not None and prev != exp_start:
                reasons.append(REASON_START_NOT_PREVIOUS_YEAR_END)
            if exp_end is not None and end != exp_end:
                reasons.append(REASON_END_NOT_LAST_TRADING_DAY)
            if conflicts.get(year) or conflicts.get(year - 1):
                reasons.append(REASON_YEAR_END_PRICE_CONFLICT)
            fx_missing = [{"currency": ccy, "date": d.isoformat()}
                          for ccy, obs in fx_sets.items() for d in (prev, end)
                          if d.isoformat() not in obs]
            if fx_missing:
                reasons.append(REASON_FX_NOT_OBSERVED)
            # H-352: die konkreten Schliesstage mit «Beleg offen», an denen der
            # Jahresschluss haengt (Meldung nennt den Tag, nicht nur das Jahr).
            open_days = sorted({d.isoformat() for y in (year - 1, year) for v in series.values() if v
                                for d in (year_end_unproven_closure(v, y),) if d is not None})
            years.append({
                **({"unproven_closures": open_days} if open_days else {}),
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
                # H-345 N6: Bewertungstag je Reihe am Jahresende (Pruefspur).
                "series_year_end": {k: d.isoformat() for k, d in (own_end or {}).items()},
                "year_end_conflicts": sorted(set(conflicts.get(year, ())) | set(conflicts.get(year - 1, ()))),
            })
            prev = end
    return {
        "version": YEAR_COVERAGE_VERSION,
        "calendar_version": TRADING_CALENDAR_VERSION,
        "calendar_confirmed_through_year": CALENDAR_CONFIRMED_THROUGH_YEAR,
        # H-359: Reichweite je Platz der Reihen (die Gesamtzahl ist das an allen
        # Plaetzen bestaetigte Jahr).
        "calendar_confirmed_through_year_by_venue": {
            v: CALENDAR_CONFIRMED_THROUGH_YEAR_BY_VENUE[v]
            for v in sorted({calendar_base_venue(x) for x in series.values() if x} - {None})},
        "venues": series,
        "fx_currencies": sorted(fx_sets),
        "years": years,
    }


def full_years(coverage: Mapping | None) -> frozenset[int]:
    """Volle Jahre laut gespeicherter Entscheidung (ohne Entscheidung: keine)."""
    return frozenset(y["year"] for y in (coverage or {}).get("years") or () if y.get("full"))


def partial_years(coverage: Mapping | None) -> list[dict]:
    """Teiljahre ``[{"year", "from_date", "to_date", "expected_from_date",
    "expected_to_date", "reasons", "fx_missing", "series_without_calendar",
    "year_end_conflicts"}]`` fuer Hinweis und PDF."""
    return [
        {k: y.get(k) for k in ("year", "from_date", "to_date", "expected_from_date",
                               "expected_to_date", "reasons", "fx_missing",
                               "series_without_calendar", "year_end_conflicts")}
        | ({"unproven_closures": list(y["unproven_closures"])} if y.get("unproven_closures") else {})
        for y in (coverage or {}).get("years") or () if not y.get("full")
    ]


METRICS_BLOCK_CALENDAR = "calendar"
METRICS_BLOCK_INCOMPLETE = "incomplete"
METRICS_BLOCK_TOO_SHORT = "too_short"


def metrics_block_cause(coverage: Mapping | None, full_count: int, min_full_years: int) -> tuple[str, list[dict]]:
    """H-341 P2-C: warum fehlen die Kennzahlen (``full_count < min_full_years``)?

    * ``calendar``: die Kalender-Teiljahre allein haetten die Mindestdauer
      erreicht -- der Kalender ist der Grund (Teile = diese Teiljahre);
    * ``incomplete``: alle Teiljahre zusammen haetten sie erreicht -- die
      Daten sind unvollstaendig (z. B. Devisenkurs), nicht der Zeitraum;
    * ``too_short``: auch mit allen Teiljahren zu kurz -- der Zeitraum.
    Ein angebrochenes erstes oder letztes Jahr (die Reihe beginnt oder endet
    im Jahr, sonst kein Grund) ist der Rand des Zeitraums, kein Datenmangel."""
    parts = partial_years(coverage)
    years = [y["year"] for y in (coverage or {}).get("years") or ()]
    edges = {years[0], years[-1]} if years else set()
    data_parts = [p for p in parts
                  if not (p["year"] in edges and set(p.get("reasons") or ()) <= _EDGE_REASONS)]
    calendar_parts = [p for p in parts if CALENDAR_REASONS & set(p.get("reasons") or ())]
    if calendar_parts and full_count + len(calendar_parts) >= min_full_years:
        return METRICS_BLOCK_CALENDAR, calendar_parts
    if data_parts and full_count + len(data_parts) >= min_full_years:
        return METRICS_BLOCK_INCOMPLETE, data_parts
    return METRICS_BLOCK_TOO_SHORT, parts


_EDGE_REASONS = frozenset({REASON_START_NOT_PREVIOUS_YEAR_END, REASON_END_NOT_LAST_TRADING_DAY})
