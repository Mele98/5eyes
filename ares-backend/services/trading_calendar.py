"""Handelskalender je Handelsplatz (Codex H-333 C-H333-02).

Ein Kalenderjahr eines Tagesbacktests ist nur dann voll, wenn seine Basis der
letzte Handelstag des Vorjahres und seine letzte Beobachtung der letzte
Handelstag des Jahres ist. Welcher Tag das ist, sagt allein der Kalender des
Handelsplatzes der Kursreihe, nie eine Datumsheuristik («ab 28.12.»).

Quelle der Regeln: die veroeffentlichten Handelskalender der Boersen (NYSE
«Holidays and Trading Hours», SIX «Trading Calendar», London Stock Exchange
«Business days», Deutsche Boerse «Trading calendar Xetra»), als Regeln
festgehalten und fuer 2000 bis 2030 Tag fuer Tag gegen eine unabhaengige
Referenz geprueft, ohne Abweichung (Open-Source-Bibliothek exchange_calendars
4.13.4; ihre Schliesstage liegen als Testdaten in
tests/fixtures/trading_calendar_reference_2000_2030.json, keine Abhaengigkeit
des Produkts). H-341: NYSE und LSE ab 1985, SIX ab 1996
(``CALENDAR_FIRST_YEAR_BY_VENUE``), 1985-1999 Tag fuer Tag gegen
exchange_calendars und pandas_market_calendars geprueft
(tests/fixtures/trading_calendar_reference_1985_1999.json). Tests:
tests/test_cdx02_trading_calendar_year_end.py, tests/test_h341_calendar_1985.py.

Stichtag: Der Kalender ist versioniert (``TRADING_CALENDAR_VERSION``). Jahre
nach ``CALENDAR_CONFIRMED_THROUGH_YEAR`` gelten als nicht bestaetigt (ein
ausserordentlicher Schliesstag, eine Regelaenderung ist dort noch nicht
bekannt): ``last_trading_day`` liefert ``None``, das Jahr ist ein Teiljahr.
Ein Kalender wird nie geraten; ein unbekannter Handelsplatz ergibt ``None``.
"""
from __future__ import annotations

from datetime import date as Date
from datetime import timedelta
from functools import lru_cache

TRADING_CALENDAR_VERSION = "ares-trading-calendar/2026-12-27b"
CALENDAR_FIRST_YEAR = 1985
CALENDAR_CONFIRMED_THROUGH_YEAR = 2026

VENUE_NYSE = "XNYS"  # New York Stock Exchange (auch NYSE Arca: gleiche Feiertage)
VENUE_SIX = "XSWX"  # SIX Swiss Exchange
VENUE_LSE = "XLON"  # London Stock Exchange
VENUE_XETRA = "XETR"  # Xetra (Deutsche Boerse)
VENUES = (VENUE_NYSE, VENUE_SIX, VENUE_LSE, VENUE_XETRA)
# H-341: erstes belegtes Jahr je Platz. NYSE und LSE ab 1985 (Regeln und
# Sondertage unten, Tag fuer Tag gegen zwei unabhaengige Referenzen geprueft:
# exchange_calendars 4.13.4 und pandas_market_calendars, Testdaten
# tests/fixtures/trading_calendar_reference_1985_1999.json). SIX ab 1996: der
# elektronische Handel der SIX (damals Swiss Exchange) begann im August 1996;
# davor handelten die Boersen Zuerich, Basel und Genf mit eigenen Kalendern.
# Fuer die Jahre vor 1996 liegt kein Primaerbeleg vor -> nicht verlaengert
# (die Referenzen stimmen 1985-1999 zwar mit der Regel ueberein, sind aber
# keine Primaerquelle). Xetra startete Ende 1997 -> ab 2000 wie bisher.
CALENDAR_FIRST_YEAR_BY_VENUE = {VENUE_NYSE: 1985, VENUE_LSE: 1985, VENUE_SIX: 1996, VENUE_XETRA: 2000}
# H-341 P2-F: Klartext je Platz fuer Meldungen in Administration und Beratung
# (nie der MIC-Code im Text).
VENUE_LABELS = {VENUE_NYSE: "New Yorker Börse", VENUE_SIX: "SIX Swiss Exchange",
                VENUE_LSE: "Londoner Börse", VENUE_XETRA: "Xetra"}


def venue_label(venue: str | None) -> str:
    """Klartext eines Platzes bzw. Bewertungskalenders (H-341 P2-F)."""
    if venue in VENUE_LABELS:
        return VENUE_LABELS[venue]
    if isinstance(venue, str) and venue.startswith("NAV-CAL:"):
        return "Bewertungskalender des Fonds"
    return "unbekannter Handelsplatz"


def _easter(year: int) -> Date:
    """Ostersonntag (gregorianisch, Algorithmus von Meeus/Jones/Butcher)."""
    a, b, c = year % 19, year // 100, year % 100
    d, e = b // 4, b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = c // 4, c % 4
    ll = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * ll) // 451
    month = (h + ll - 7 * m + 114) // 31
    day = (h + ll - 7 * m + 114) % 31 + 1
    return Date(year, month, day)


def _nth_weekday(year: int, month: int, weekday: int, n: int) -> Date:
    """n-ter Wochentag (0 = Montag) im Monat; n = -1: letzter."""
    if n > 0:
        d = Date(year, month, 1)
        d += timedelta(days=(weekday - d.weekday()) % 7)
        return d + timedelta(weeks=n - 1)
    d = Date(year + (month == 12), month % 12 + 1, 1) - timedelta(days=1)
    return d - timedelta(days=(d.weekday() - weekday) % 7)


def _us_observed(d: Date) -> Date:
    """Samstag -> Freitag davor, Sonntag -> Montag danach."""
    return d - timedelta(days=1) if d.weekday() == 5 else d + timedelta(days=1) if d.weekday() == 6 else d


def _uk_observed(d: Date) -> Date:
    """Samstag/Sonntag -> naechster Montag."""
    return d + timedelta(days=(7 - d.weekday()) % 7) if d.weekday() >= 5 else d


# Ausserordentliche Schliesstage (Wochentage) laut Boerse.
# Quelle NYSE: «NYSE Group -- Closings of the Exchange» (historische Liste der
# ausserordentlichen Schliessungen); LSE: koenigliche Proklamationen nach dem
# Banking and Financial Dealings Act 1971 (zusaetzliche bzw. verschobene Bank
# Holidays), Schliesstage der Boerse London.
_NYSE_SPECIAL = frozenset({
    Date(1985, 9, 27),  # Hurrikan Gloria (NYSE-Schliessungsliste)
    Date(1994, 4, 27),  # Staatstrauer Nixon (NYSE-Schliessungsliste)
    Date(2001, 9, 11), Date(2001, 9, 12), Date(2001, 9, 13), Date(2001, 9, 14),  # Anschlaege
    Date(2004, 6, 11),  # Staatstrauer Reagan
    Date(2007, 1, 2),  # Staatstrauer Ford
    Date(2012, 10, 29), Date(2012, 10, 30),  # Sturm Sandy
    Date(2018, 12, 5),  # Staatstrauer G. H. W. Bush
    Date(2025, 1, 9),  # Staatstrauer Carter
})
_LSE_SPECIAL = frozenset({
    Date(1999, 12, 31),  # Jahrtausendwechsel (Proklamation, zusaetzlicher Bank Holiday)
    Date(2002, 6, 3),  # Goldenes Thronjubilaeum
    Date(2011, 4, 29),  # Koenigliche Hochzeit
    Date(2012, 6, 5),  # Diamantenes Thronjubilaeum
    Date(2022, 6, 3),  # Platin-Thronjubilaeum
    Date(2022, 9, 19),  # Staatsbegraebnis
    Date(2023, 5, 8),  # Kroenung
})
# Spring Bank Holiday verschoben (Jubilaeen) statt letzter Montag im Mai.
_LSE_SPRING_MOVED = {2002: Date(2002, 6, 4), 2012: Date(2012, 6, 4), 2022: Date(2022, 6, 2)}
# Early May Bank Holiday verschoben (Jahrestag Kriegsende) statt erster Montag im Mai.
# 1995: 50 Jahre Kriegsende (VE-Day), Proklamation verschob den 1.5. auf den 8.5.
_LSE_EARLY_MAY_MOVED = {1995: Date(1995, 5, 8), 2020: Date(2020, 5, 8)}


def _nyse(year: int) -> set[Date]:
    easter = _easter(year)
    out = {
        _nth_weekday(year, 2, 0, 3),  # Washington's Birthday
        easter - timedelta(days=2),  # Karfreitag
        _nth_weekday(year, 5, 0, -1),  # Memorial Day
        _us_observed(Date(year, 7, 4)),  # Independence Day
        _nth_weekday(year, 9, 0, 1),  # Labor Day
        _nth_weekday(year, 11, 3, 4),  # Thanksgiving
        _us_observed(Date(year, 12, 25)),  # Weihnachten
    }
    # Neujahr: Sonntag -> Montag; faellt es auf einen Samstag, bleibt der
    # 31.12. des Vorjahres ein Handelstag (NYSE-Regel).
    new_year = Date(year, 1, 1)
    if new_year.weekday() < 6:
        out.add(new_year)
    else:
        out.add(new_year + timedelta(days=1))
    if year >= 1998:  # Martin Luther King Jr. Day: an der NYSE erst seit 1998 geschlossen
        out.add(_nth_weekday(year, 1, 0, 3))
    if year >= 2022:  # Juneteenth seit 2022
        out.add(_us_observed(Date(year, 6, 19)))
    return out | {d for d in _NYSE_SPECIAL if d.year == year}


def _six(year: int) -> set[Date]:
    easter = _easter(year)
    return {
        Date(year, 1, 1), Date(year, 1, 2),  # Neujahr, Berchtoldstag
        easter - timedelta(days=2), easter + timedelta(days=1),  # Karfreitag, Ostermontag
        Date(year, 5, 1),  # Tag der Arbeit
        easter + timedelta(days=39), easter + timedelta(days=50),  # Auffahrt, Pfingstmontag
        Date(year, 8, 1),  # Bundesfeier
        Date(year, 12, 24), Date(year, 12, 25), Date(year, 12, 26), Date(year, 12, 31),
    }


def _lse(year: int) -> set[Date]:
    easter = _easter(year)
    out = {
        _uk_observed(Date(year, 1, 1)),
        easter - timedelta(days=2), easter + timedelta(days=1),
        _LSE_EARLY_MAY_MOVED.get(year, _nth_weekday(year, 5, 0, 1)),
        _LSE_SPRING_MOVED.get(year, _nth_weekday(year, 5, 0, -1)),
        _nth_weekday(year, 8, 0, -1),  # Summer Bank Holiday
    }
    christmas, boxing = Date(year, 12, 25), Date(year, 12, 26)
    if christmas.weekday() == 5:  # Sa -> Mo 27., Boxing Day So -> Di 28.
        out |= {Date(year, 12, 27), Date(year, 12, 28)}
    elif christmas.weekday() == 6:  # So -> Di 27. (Boxing Day Mo 26.)
        out |= {Date(year, 12, 26), Date(year, 12, 27)}
    elif boxing.weekday() == 5:  # Fr 25., Boxing Day Sa -> Mo 28.
        out |= {christmas, Date(year, 12, 28)}
    else:
        out |= {christmas, boxing}
    return out | {d for d in _LSE_SPECIAL if d.year == year}


def _xetra(year: int) -> set[Date]:
    easter = _easter(year)
    out = {
        Date(year, 1, 1),
        easter - timedelta(days=2), easter + timedelta(days=1),
        Date(year, 5, 1),
        Date(year, 12, 24), Date(year, 12, 25), Date(year, 12, 26), Date(year, 12, 31),
    }
    if year in _XETRA_WHIT_MONDAY_CLOSED:
        out.add(easter + timedelta(days=50))  # Pfingstmontag
    if year in _XETRA_UNITY_DAY_CLOSED:
        out.add(Date(year, 10, 3))  # Tag der Deutschen Einheit
    if year == 2017:
        out.add(Date(2017, 10, 31))  # Reformationstag (500 Jahre, einmalig)
    return out


# Xetra hat Pfingstmontag und 3. Oktober nur in einzelnen Jahren geschlossen
# (Handelskalender der Deutschen Boerse des jeweiligen Jahres).
_XETRA_WHIT_MONDAY_CLOSED = frozenset({2007, 2015, 2016, 2017, 2018, 2019, 2020, 2021})
_XETRA_UNITY_DAY_CLOSED = frozenset({2014, 2015, 2016, 2017, 2018, 2019})


_RULES = {VENUE_NYSE: _nyse, VENUE_SIX: _six, VENUE_LSE: _lse, VENUE_XETRA: _xetra}


@lru_cache(maxsize=None)
def venue_holidays(venue: str, year: int) -> frozenset[Date] | None:
    """Schliesstage (Montag bis Freitag) eines Platzes im Jahr; ``None`` =
    Platz unbekannt oder Jahr ausserhalb ``CALENDAR_FIRST_YEAR_BY_VENUE`` bis
    ``CALENDAR_CONFIRMED_THROUGH_YEAR``."""
    rule = _RULES.get(venue)
    if rule is None or not CALENDAR_FIRST_YEAR_BY_VENUE[venue] <= year <= CALENDAR_CONFIRMED_THROUGH_YEAR:
        return None
    return frozenset(d for d in rule(year) if d.year == year and d.weekday() < 5)


# H-341 (D1-6): Bewertungskalender eigener Fonds. Ein Fonds-NAV folgt dem
# Bewertungskalender laut Fondsvertrag, nicht zwingend dem Boersenkalender
# (viele CH-Fonds rechnen einen NAV per 31.12., obwohl die SIX dann
# geschlossen ist). Erklaert wird er beim Import in der Quellenangabe wie ein
# Handelsplatz (``<Quelle>@<Kalender>``):
#   * ``NAV-CAL:CALENDAR_DAYS`` -- Bewertung an jedem Kalendertag;
#   * ``NAV-CAL:<MIC>+DEC31``   -- Bewertung an den Handelstagen des Platzes
#     <MIC> und zusaetzlich per 31.12. (auch an einem Wochenende).
# Der letzte Bewertungstag eines Jahres ist in beiden Faellen der 31.12.; die
# Regel steht im Fondsvertrag, eine jaehrliche Kalenderbestaetigung braucht
# es dafuer nicht. Die Quelle (Fondsvertrag/Prospekt) haelt der Import fest.
VALUATION_CALENDAR_PREFIX = "NAV-CAL:"
VALUATION_CALENDAR_DAYS = "NAV-CAL:CALENDAR_DAYS"
_VALUATION_DEC31_SUFFIX = "+DEC31"


def valuation_calendar_with_year_end(venue: str) -> str:
    """Bewertungskalender «Handelstage von ``venue`` plus 31.12.»."""
    if venue not in _RULES:
        raise ValueError(f"Handelsplatz ohne hinterlegten Kalender: {venue!r}")
    return f"{VALUATION_CALENDAR_PREFIX}{venue}{_VALUATION_DEC31_SUFFIX}"


def _valuation_base(calendar: str) -> tuple[bool, str | None] | None:
    """(Bewertungskalender?, Basisplatz) -- ``None`` = unbekannter Kalender."""
    if calendar in _RULES:
        return False, calendar
    if calendar == VALUATION_CALENDAR_DAYS:
        return True, None
    if calendar.startswith(VALUATION_CALENDAR_PREFIX) and calendar.endswith(_VALUATION_DEC31_SUFFIX):
        base = calendar[len(VALUATION_CALENDAR_PREFIX):-len(_VALUATION_DEC31_SUFFIX)]
        if base in _RULES:
            return True, base
    return None


def is_known_calendar(calendar: str | None) -> bool:
    """Handelsplatz (MIC) oder Bewertungskalender mit hinterlegter Regel?"""
    return isinstance(calendar, str) and _valuation_base(calendar) is not None


def is_trading_day(venue: str, day: Date) -> bool | None:
    """``True``/``False`` laut Kalender; ``None`` = nicht belegt."""
    kind = _valuation_base(venue) if isinstance(venue, str) else None
    if kind is not None and kind[0]:
        if kind[1] is None or (day.month, day.day) == (12, 31):
            return True
        venue = kind[1]
    holidays = venue_holidays(venue, day.year)
    if holidays is None:
        return None
    return day.weekday() < 5 and day not in holidays


def last_trading_day(venue: str, year: int) -> Date | None:
    """Letzter Handels- bzw. Bewertungstag des Jahres; ``None`` = nicht
    belegt (nie geraten)."""
    kind = _valuation_base(venue) if isinstance(venue, str) else None
    if kind is not None and kind[0]:
        return Date(year, 12, 31)
    holidays = venue_holidays(venue, year)
    if holidays is None:
        return None
    d = Date(year, 12, 31)
    while d.weekday() >= 5 or d in holidays:
        d -= timedelta(days=1)
    return d


def calendar_maintenance_status(today: Date) -> dict:
    """H-334 P2-4: Pflegestand des Kalenders zum Datum ``today``.

    ``confirmation_due``: ab dem 1.12. des letzten bestaetigten Jahres muss das
    Folgejahr bestaetigt werden (Checkliste docs/
    HANDELSKALENDER_JAHRESPFLEGE.md). ``overdue``: das Folgejahr hat begonnen
    und ist noch nicht bestaetigt -- es zaehlt bis dahin als Teiljahr."""
    confirmed = CALENDAR_CONFIRMED_THROUGH_YEAR
    return {
        "calendar_version": TRADING_CALENDAR_VERSION,
        "confirmed_through_year": confirmed,
        "next_year": confirmed + 1,
        "confirmation_due": today >= Date(confirmed, 12, 1),
        "overdue": today.year > confirmed,
    }
