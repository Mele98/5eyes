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
des Produkts). H-341/H-345: NYSE und LSE ab 1985, SIX ab 1998
(``CALENDAR_FIRST_YEAR_BY_VENUE``), 1985-1999 Tag fuer Tag gegen
exchange_calendars und pandas_market_calendars geprueft
(tests/fixtures/trading_calendar_reference_1985_1999.json). Tests:
tests/test_cdx02_trading_calendar_year_end.py,
tests/test_h341_annual_year_end_and_calendar.py.

Stichtag: Der Kalender ist versioniert (``TRADING_CALENDAR_VERSION``). Die
Reichweite gilt je Platz (``CALENDAR_CONFIRMED_THROUGH_YEAR_BY_VENUE``, H-359
A1190-05): ein Jahr ist nur bestaetigt, wenn die Boerse ihren Handelskalender
dafuer veroeffentlicht hat und die Regeln Tag fuer Tag mit ihm uebereinstimmen
(Fundstelle je Platz und Jahr in ``CALENDAR_YEAR_SOURCES``, Links im Runbook).
Spaetere Jahre gelten als nicht bestaetigt: ``last_trading_day`` und
``is_trading_day`` liefern ``None``, das Jahr ist ein Teiljahr.
``CALENDAR_CONFIRMED_THROUGH_YEAR`` ist das letzte Jahr, das an allen Plaetzen
bestaetigt ist. Ein Kalender wird nie geraten; ein unbekannter Handelsplatz
ergibt ``None``. Verkuerzte Handelstage (Halbtage) sind Handelstage; das
Modell fuehrt nur Schliesstage.
"""
from __future__ import annotations

from datetime import date as Date
from datetime import datetime, timedelta
from functools import lru_cache
from zoneinfo import ZoneInfo

from core.customer_terms import TRADING_VENUE_LABELS

TRADING_CALENDAR_VERSION = "ares-trading-calendar/2026-12-30"
CALENDAR_FIRST_YEAR = 1985

VENUE_NYSE = "XNYS"  # New York Stock Exchange (auch NYSE Arca: gleiche Feiertage)
VENUE_SIX = "XSWX"  # SIX Swiss Exchange
VENUE_LSE = "XLON"  # London Stock Exchange
VENUE_XETRA = "XETR"  # Xetra (Deutsche Boerse)
VENUES = (VENUE_NYSE, VENUE_SIX, VENUE_LSE, VENUE_XETRA)
# H-341: erstes belegtes Jahr je Platz. NYSE und LSE ab 1985 (Regeln und
# Sondertage unten, Tag fuer Tag gegen zwei unabhaengige Referenzen geprueft:
# exchange_calendars 4.13.4 und pandas_market_calendars, Testdaten
# tests/fixtures/trading_calendar_reference_1985_1999.json).
# SIX ab 1998 (H-345 N2): echte SMI-Schlusskurse zeigen Handel am 24. und
# 31.12.1996 und 1997 (31.12.1996 = 3942.2 nach 3948.3 am 30.12.; 31.12.1997 =
# 6265.5 nach 6267.6), entgegen der Regel «24./31.12. geschlossen» und
# entgegen beiden Bibliotheken. Ab 1998 gibt es keinen Kurs am 31.12. mehr.
# Fuer die Regel 1996/1997 fehlt ein Primaerbeleg (Handelskalender der SIX
# bzw. offizielle Schlussstaende) -> der Kalender beginnt 1998, erstes
# Renditejahr 1999. Zwei uebereinstimmende Bibliotheken sind keine
# Primaerquelle. Xetra startete Ende 1997 -> ab 2000 wie bisher.
CALENDAR_FIRST_YEAR_BY_VENUE = {VENUE_NYSE: 1985, VENUE_LSE: 1985, VENUE_SIX: 1998, VENUE_XETRA: 2000}
# H-359 A1190-05: letztes bestaetigtes Jahr je Platz (Jahrespflege 30.12.2026).
# Bis 2026 gegen die Referenzbibliotheken geprueft (tests/fixtures); 2027 und
# 2028 gegen die von der Boerse veroeffentlichten Kalender (Fundstelle je Jahr
# in ``CALENDAR_YEAR_SOURCES``). SIX: der Handelskalender 2028 ist noch nicht
# veroeffentlicht (nur 2026 und 2027) -> 2028 bleibt unbestaetigt, nie aus der
# Regel geraten.
CALENDAR_CONFIRMED_THROUGH_YEAR_BY_VENUE = {VENUE_NYSE: 2028, VENUE_LSE: 2028, VENUE_SIX: 2027,
                                            VENUE_XETRA: 2028}
# Letztes Jahr, das an allen Plaetzen bestaetigt ist (Kennzahl der Pflege).
CALENDAR_CONFIRMED_THROUGH_YEAR = min(CALENDAR_CONFIRMED_THROUGH_YEAR_BY_VENUE.values())
# Fundstelle je Platz und Jahr ab 2027 (abgerufen 30.12.2026, Wortlaut bzw.
# Kalenderblatt Tag fuer Tag gegen die Regeln geprueft). Links stehen im
# Runbook docs/HANDELSKALENDER_JAHRESPFLEGE.md (Code ohne Host-Literale,
# Egress-Manifest). Halbtage (LSE 12:30, NYSE 13:00, Xetra 30.12.2027) sind
# Handelstage und aendern keinen letzten Handelstag.
CALENDAR_YEAR_SOURCES: dict[tuple[str, int], str] = {
    **{(VENUE_NYSE, y): "primaer: NYSE «Holidays & Trading Hours» (Feiertagstabelle 2027-2029); NYSE Rule 7.2 "
                        "(SEC Release No. 34-93183, SR-NYSE-2021-56)" for y in (2027, 2028)},
    (VENUE_SIX, 2027): "primaer: SIX Swiss Exchange «Trading Calendar 2027» (Trading Guide S. 38)",
    **{(VENUE_LSE, y): "primaer: London Stock Exchange «Business days» (Bank holidays and their impact on our "
                       "trading services, 2026-2029)" for y in (2027, 2028)},
    (VENUE_XETRA, 2027): "primaer: Deutsche Boerse «Trading Calendar 2027» (Xetra und Boerse Frankfurt); "
                         "Tabelle «Non-trading days» 2027-2033",
    (VENUE_XETRA, 2028): "primaer: Deutsche Boerse «Trading Calendar and Trading Hours», Tabelle "
                         "«Non-trading days» 2027-2033 (Vorbehalt der Boerse: «Changes for future years are not "
                         "excluded»)",
}
# Pflege-Vorlauf: ab diesem Tag (Monat, Tag) des letzten bestaetigten Jahres
# muss das Folgejahr bestaetigt werden (Hinweis in der Administration und
# woechentlicher Wartungslauf scripts/calendar_maintenance_check.py).
CALENDAR_MAINTENANCE_LEAD = (10, 1)
# A1208b-03 (CIO, 01.01.2027): eine Regel fuer alle Plaetze. Jedes bestaetigte
# Jahr ab 2027 (Fundstelle in ``CALENDAR_YEAR_SOURCES``) wird im vierten
# Quartal des Vorjahres (ab ``CALENDAR_MAINTENANCE_LEAD``) erneut gegen den
# veroeffentlichten Jahreskalender abgeglichen -- die Boersen behalten sich
# Aenderungen vor. ``CALENDAR_YEAR_CHECKED_ON`` haelt den letzten Abgleich je
# Platz und Jahr; ein Abgleich vor dem Vorjahres-Q4 zaehlt nicht. Faellig wird
# der Abgleich in ``calendar_maintenance_status`` (Hinweis in der
# Administration, woechentlicher Wartungslauf). Hat das Jahr begonnen
# (Kalendertag Europe/Zurich), ohne dass abgeglichen wurde, sind seine Tage an
# diesem Platz unbestimmt: weder offen noch geschlossen
# (``venue_holidays``/``is_trading_day``/``last_trading_day`` -> ``None``),
# Rechnungen, die sie brauchen, sperren typisiert
# (``backtest_year_coverage.REASON_CALENDAR_RECHECK_OVERDUE``). Jahre vor 2027
# sind gegen die Referenzbibliotheken geprueft und begonnen, fuer sie gilt die
# Regel nicht. Nach dem Abgleich das Datum hier und die Fundstelle in
# ``CALENDAR_YEAR_SOURCES`` nachfuehren.
# A1208c-04: ein eigener Eintrag je Platz und Jahr (kein abgeleiteter
# Vorgabewert -- ein neu ergaenztes Jahr erbt kein Abgleichdatum; ohne Eintrag
# gilt es als nie abgeglichen).
CALENDAR_YEAR_CHECKED_ON: dict[tuple[str, int], Date] = {
    (VENUE_NYSE, 2027): Date(2026, 12, 30),
    (VENUE_NYSE, 2028): Date(2026, 12, 30),
    (VENUE_SIX, 2027): Date(2026, 12, 30),
    (VENUE_LSE, 2027): Date(2026, 12, 30),
    (VENUE_LSE, 2028): Date(2026, 12, 30),
    (VENUE_XETRA, 2027): Date(2026, 12, 30),
    (VENUE_XETRA, 2028): Date(2026, 12, 30),
}
CALENDAR_TZ = ZoneInfo("Europe/Zurich")


def calendar_today() -> Date:
    """Kalendertag fuer Pflegestand und Vorbehalt: Europe/Zurich, nie UTC
    (Lehre A1197b). Die einzige Uhr des Kalenders."""
    return datetime.now(CALENDAR_TZ).date()


def recheck_due_from(year: int) -> Date:
    """Beginn des Abgleichs fuer ``year``: Pflege-Vorlauf (1.10.) des Vorjahres."""
    return Date(year - 1, *CALENDAR_MAINTENANCE_LEAD)


def recheck_pending(venue: str, year: int) -> bool:
    """Ist das bestaetigte Jahr ``year`` am Platz ``venue`` seit dem Beginn
    des Vorjahres-Q4 nicht erneut abgeglichen (A1208b-03)?"""
    if (venue, year) not in CALENDAR_YEAR_SOURCES:
        return False
    checked = CALENDAR_YEAR_CHECKED_ON.get((venue, year))
    return checked is None or checked < recheck_due_from(year)


def recheck_overdue(venue: str, year: int, today: Date | None = None) -> bool:
    """Hat das Jahr ``year`` begonnen, ohne dass es am Platz ``venue`` erneut
    abgeglichen wurde? Dann sind seine Tage unbestimmt (A1208b-03)."""
    return recheck_pending(venue, year) and (today or calendar_today()) >= Date(year, 1, 1)


# H-341 P2-F: Klartext je Platz fuer Meldungen in Administration und Beratung
# (nie der MIC-Code im Text); Texte in core.customer_terms (A1208c-04).
VENUE_LABELS = {venue: TRADING_VENUE_LABELS[venue] for venue in (VENUE_NYSE, VENUE_SIX, VENUE_LSE, VENUE_XETRA)}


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


# Ausserordentliche Schliesstage (Wochentage) laut Boerse. NYSE: historische
# Liste der ausserordentlichen Schliessungen; LSE: koenigliche Proklamationen
# nach dem Banking and Financial Dealings Act 1971 (zusaetzliche bzw.
# verschobene Bank Holidays). Fundstelle je Tag: ``SPECIAL_DAY_SOURCES``.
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
# H-349 P3-5: der 3.10.2015 war ein Samstag (kein Schliesstag an einem Wochentag).
_XETRA_UNITY_DAY_CLOSED = frozenset({2014, 2016, 2017, 2018, 2019})


# H-345 N10: Fundstelle je Sondertag (abgerufen 28.12.2026). «Primaer» =
# Boerse bzw. amtliches Mitteilungsblatt; «sekundaer» = Presse/Behoerde, weil
# die historische NYSE-Liste («closings.pdf») nicht mehr abrufbar ist.
# «Beleg offen» = kein abrufbarer Beleg gefunden; Gegenprobe sind dann nur
# exchange_calendars 4.13.4 und pandas_market_calendars (Tag fuer Tag gleich,
# tests/fixtures), keine Primaerquelle -- bei der Jahrespflege nachtragen.
# Links stehen in docs/HANDELSKALENDER_JAHRESPFLEGE.md (Code ohne Host-Literale,
# Egress-Manifest); hier die Fundstelle mit Notice-Nummer bzw. Titel.
_GAZETTE = "Notice "
_OPEN = "Beleg offen (nur Gegenprobe der zwei Referenzbibliotheken)"
SPECIAL_DAY_SOURCES: dict[tuple[str, Date], str] = {
    (VENUE_NYSE, Date(1985, 9, 27)): "sekundaer: Presse (AP/CBS News) zur Schliessung wegen Hurrikan Gloria",
    # H-352: Rueckblick im selben NBC-Artikel wie 11.6.2004 («On April 27, 1994, the
    # exchange closed for Nixon's funeral»); eine Boersenquelle fehlt weiterhin.
    (VENUE_NYSE, Date(1994, 4, 27)): "sekundaer: NBC News, Artikel wbna5157726 (Rueckblick auf 27.4.1994)",
    **{(VENUE_NYSE, Date(2001, 9, d)): "sekundaer: Fox Business «NYSE closings are rare, a historic look back»"
       for d in (11, 12, 13, 14)},
    (VENUE_NYSE, Date(2004, 6, 11)): "sekundaer: NBC News, Artikel wbna5157726",
    (VENUE_NYSE, Date(2007, 1, 2)): "sekundaer: NBC News, Artikel wbna16384589",
    **{(VENUE_NYSE, Date(2012, 10, d)): "sekundaer: Fox Business (wie 11.9.2001); SIFMA «US Historical Holiday "
                                        "Market Recommendations»"
       for d in (29, 30)},
    (VENUE_NYSE, Date(2018, 12, 5)): "sekundaer: Fortune 1.12.2018 «NYSE closed Wednesday» (Bush); "
                                     "SIFMA (wie 29.10.2012)",
    (VENUE_NYSE, Date(2025, 1, 9)): "primaer: ICE/NYSE-Pressemitteilung vom 30.12.2024",
    (VENUE_LSE, Date(1995, 5, 8)): "sekundaer: Hansard, schriftliche Antwort vom 12.7.1994; London Gazette "
                                   "Ausgabe 53715 S. 9221 (Text nicht lesbar)",
    (VENUE_LSE, Date(1999, 12, 31)): "primaer: London Gazette 55541 vom 2.7.1999, " + _GAZETTE + "L-55541-3",
    (VENUE_LSE, Date(2002, 6, 3)): "primaer: London Gazette, " + _GAZETTE + "L-56043-1001",
    (VENUE_LSE, Date(2002, 6, 4)): "primaer: London Gazette, " + _GAZETTE + "L-56043-1001",
    (VENUE_LSE, Date(2011, 4, 29)): "primaer: London Gazette 59637 vom 17.12.2010, " + _GAZETTE + "L-59637-1268656",
    (VENUE_LSE, Date(2012, 6, 4)): "primaer: London Gazette, " + _GAZETTE + "L-59806-1377705",
    (VENUE_LSE, Date(2012, 6, 5)): "primaer: London Gazette, " + _GAZETTE + "L-59806-1377705",
    (VENUE_LSE, Date(2020, 5, 8)): "primaer: Belfast Gazette, " + _GAZETTE + "3326938",
    (VENUE_LSE, Date(2022, 6, 2)): "primaer: London Gazette, " + _GAZETTE + "3673202",
    (VENUE_LSE, Date(2022, 6, 3)): "primaer: London Gazette, " + _GAZETTE + "3673202",
    (VENUE_LSE, Date(2022, 9, 19)): "primaer: London Gazette, " + _GAZETTE + "4158896",
    (VENUE_LSE, Date(2023, 5, 8)): "primaer: London Gazette, " + _GAZETTE + "4203714",
    # H-352: Gruppenweite Kundeninformation der Deutschen Boerse «Removal of
    # Giovannini-Barrier 7 and Whit Monday 2007», Kapitel Xetra (Beschluss der
    # FWB-Geschaeftsfuehrung: «in 2007 only, trading will be closed on Whit Monday»).
    (VENUE_XETRA, Date(2007, 5, 28)): "sekundaer (Gruppe Deutsche Boerse): Eurex-Rundschreiben 030/07, "
                                      "Anhang «Group-wide Customer Information», Kapitel Xetra",
    (VENUE_XETRA, Date(2015, 5, 25)): "sekundaer (Gruppe Deutsche Boerse): Eurex-Rundschreiben 164/2014",
    (VENUE_XETRA, Date(2016, 5, 16)): "sekundaer (Gruppe Deutsche Boerse): Eurex-Rundschreiben 004/2016",
    (VENUE_XETRA, Date(2016, 10, 3)): "sekundaer (Gruppe Deutsche Boerse): Eurex-Rundschreiben 004/2016",
    (VENUE_XETRA, Date(2017, 6, 5)): "sekundaer (Gruppe Deutsche Boerse): Eurex-Rundschreiben 128/2016",
    (VENUE_XETRA, Date(2017, 10, 3)): "sekundaer (Gruppe Deutsche Boerse): Eurex-Rundschreiben 128/2016",
    (VENUE_XETRA, Date(2017, 10, 31)): "sekundaer (Gruppe Deutsche Boerse): Eurex-Rundschreiben 128/2016",
    (VENUE_XETRA, Date(2018, 5, 21)): "sekundaer (Gruppe Deutsche Boerse): Eurex-Rundschreiben 148/2017",
    # H-352: Beschluss «am 3. Oktober 2018 ... an der FWB kein Handel».
    (VENUE_XETRA, Date(2018, 10, 3)): "sekundaer (Gruppe Deutsche Boerse): Eurex-Rundschreiben 055/2018",
}
# Regel «Martin Luther King Jr. Day ab 1998» (NYSE), H-352: Regelaenderung
# SR-NYSE-97-22 (Rule 51.10 «Holidays», «The Exchange will observe the holiday
# on the third Monday in January»), mit Einreichung am 20.6.1997 wirksam; der
# erste solche Montag danach ist der 19.1.1998. Fundstellen im Wortlaut
# geprueft (Links im Runbook): SEC Release No. 34-38818, Federal Register
# Bd. 62 S. 38179 vom 16.7.1997; SEC-Pressemitteilung 97-45 vom 5.6.1997;
# Gegenprobe NASD Notice to Members 97-93 (Schliessung 19.1.1998).
MLK_RULE_SOURCE = ("primaer: SEC Release No. 34-38818 (SR-NYSE-97-22), Federal Register 62 FR 38179 "
                   "vom 16.7.1997; SEC-Pressemitteilung 97-45 vom 5.6.1997; sekundaer: NASD NtM 97-93")


def special_days() -> list[tuple[str, Date]]:
    """Alle ausserordentlichen bzw. verschobenen Schliesstage je Platz (fuer die
    Fundstellen-Pruefung)."""
    out = [(VENUE_NYSE, d) for d in _NYSE_SPECIAL] + [(VENUE_LSE, d) for d in _LSE_SPECIAL]
    out += [(VENUE_LSE, d) for d in (*_LSE_SPRING_MOVED.values(), *_LSE_EARLY_MAY_MOVED.values())]
    for year in sorted(_XETRA_WHIT_MONDAY_CLOSED):
        out.append((VENUE_XETRA, _easter(year) + timedelta(days=50)))
    out += [(VENUE_XETRA, Date(y, 10, 3)) for y in sorted(_XETRA_UNITY_DAY_CLOSED)]
    out.append((VENUE_XETRA, Date(2017, 10, 31)))
    return sorted(set(out))


def special_day_source(venue: str, day: Date) -> str:
    """Fundstelle eines Sondertags; ohne Eintrag ``_OPEN`` (nie leer)."""
    return SPECIAL_DAY_SOURCES.get((venue, day), _OPEN)


_RULES = {VENUE_NYSE: _nyse, VENUE_SIX: _six, VENUE_LSE: _lse, VENUE_XETRA: _xetra}


@lru_cache(maxsize=None)
def _special_day_set() -> frozenset[tuple[str, Date]]:
    return frozenset(special_days())


def closure_unproven(venue: str, day: Date) -> bool:
    """H-349: Schliesstag nur mit «Beleg offen» (Sondertag ohne Fundstelle bzw.
    NYSE-Regel Martin Luther King Jr. Day ab 1998)? Ein solcher Tag gilt im
    Code NICHT als bestaetigter Schliesstag: ``is_trading_day`` liefert
    ``None`` und ein letzter Handelstag, der von ihm abhaengt, ist nicht
    belegt (``last_trading_day`` -> ``None``, das Jahr sperrt mit Grund)."""
    if (venue, day) in _special_day_set():
        return special_day_source(venue, day).startswith(_OPEN)
    return (venue == VENUE_NYSE and day.year >= 1998 and day == _nth_weekday(day.year, 1, 0, 3)
            and MLK_RULE_SOURCE.startswith(_OPEN))


def undetermined_day(calendar: str | None, day: Date) -> bool:
    """H-352: ist ``day`` im Kalender ``calendar`` (Handelsplatz oder
    Bewertungskalender ``NAV-CAL:<MIC>+DEC31``) ein Schliesstag mit «Beleg
    offen» -- weder bestaetigter Schliesstag noch bestaetigter Handelstag?

    Regel fuer die Verbraucher: Hat eine Reihe an einem solchen Tag selbst
    einen beobachteten Kurs bzw. NAV, ist er fuer diese Reihe ein Bewertungstag
    (die Reihe belegt ihn selbst). Ohne Kurs zaehlt er weder als Luecke noch
    als bestaetigter Schliesstag: er ist «unbestimmt» und wird mit Datum
    gemeldet. Am Jahresende bleibt die Sperre (``year_end_unproven_closure``)."""
    kind = _valuation_base(calendar) if isinstance(calendar, str) else None
    if kind is None or kind[1] is None:
        return False
    if kind[0] and (day.month, day.day) == (12, 31):
        return False
    holidays = venue_holidays(kind[1], day.year)
    return holidays is not None and day in holidays and closure_unproven(kind[1], day)


def year_end_unproven_closure(venue: str, year: int) -> Date | None:
    """Der Schliesstag mit «Beleg offen», von dem der letzte Handelstag des
    Jahres abhaengt (zwischen ihm und dem 31.12.); ``None`` = keiner."""
    holidays = venue_holidays(venue, year) if venue in _RULES else None
    if holidays is None:
        return None
    d = Date(year, 12, 31)
    while d.weekday() >= 5 or d in holidays:
        if d in holidays and closure_unproven(venue, d):
            return d
        d -= timedelta(days=1)
    return None


@lru_cache(maxsize=None)
def _venue_holidays_by_rule(venue: str, year: int) -> frozenset[Date] | None:
    rule = _RULES.get(venue)
    if rule is None or not (CALENDAR_FIRST_YEAR_BY_VENUE[venue] <= year
                            <= CALENDAR_CONFIRMED_THROUGH_YEAR_BY_VENUE[venue]):
        return None
    return frozenset(d for d in rule(year) if d.year == year and d.weekday() < 5)


def venue_holidays(venue: str, year: int) -> frozenset[Date] | None:
    """Schliesstage (Montag bis Freitag) eines Platzes im Jahr; ``None`` =
    Platz unbekannt oder Jahr ausserhalb ``CALENDAR_FIRST_YEAR_BY_VENUE`` bis
    ``CALENDAR_CONFIRMED_THROUGH_YEAR_BY_VENUE`` (H-359: Reichweite je Platz),
    oder erneuter Abgleich ueberfaellig (``recheck_overdue``, A1208b-03: die
    Tage des Jahres sind dann unbestimmt). Das wird je Aufruf gegen
    ``calendar_today`` geprueft, nie aus dem Cache."""
    if recheck_overdue(venue, year):
        return None
    return _venue_holidays_by_rule(venue, year)


venue_holidays.cache_clear = _venue_holidays_by_rule.cache_clear  # Tests (Regeln gepatcht)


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


def calendar_base_venue(calendar: str | None) -> str | None:
    """Handelsplatz (MIC) eines Kalenders bzw. Bewertungskalenders
    ``NAV-CAL:<MIC>+DEC31``; ``None`` = keiner (``NAV-CAL:CALENDAR_DAYS``,
    unbekannt)."""
    kind = _valuation_base(calendar) if isinstance(calendar, str) else None
    return kind[1] if kind is not None else None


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
    if day in holidays and closure_unproven(venue, day):
        return None  # H-349: «Beleg offen» ist kein bestaetigter Schliesstag
    return day.weekday() < 5 and day not in holidays


def last_trading_day(venue: str, year: int) -> Date | None:
    """Letzter Handels- bzw. Bewertungstag des Jahres; ``None`` = nicht
    belegt (nie geraten), auch wenn er von einem Schliesstag mit «Beleg offen»
    abhaengt (H-349)."""
    kind = _valuation_base(venue) if isinstance(venue, str) else None
    if kind is not None and kind[0]:
        return Date(year, 12, 31)
    holidays = venue_holidays(venue, year)
    if holidays is None:
        return None
    if year_end_unproven_closure(venue, year) is not None:
        return None
    d = Date(year, 12, 31)
    while d.weekday() >= 5 or d in holidays:
        d -= timedelta(days=1)
    return d


def calendar_maintenance_status(today: Date) -> dict:
    """H-334 P2-4, H-359: Pflegestand des Kalenders zum Datum ``today``.

    Je Platz: ``confirmation_due`` ab dem ``CALENDAR_MAINTENANCE_LEAD``
    (1.10.) des letzten bestaetigten Jahres -- das Folgejahr muss dann
    bestaetigt werden (Checkliste docs/HANDELSKALENDER_JAHRESPFLEGE.md);
    ``overdue``: das Folgejahr hat begonnen und ist noch nicht bestaetigt (es
    zaehlt bis dahin als Teiljahr, neue Tageskurse sind nicht belegt). Gesamt
    gilt der frueheste Platz; ``due_venues`` nennt die faelligen Plaetze.
    ``recheck_years`` (A1208b-03): bestaetigte Jahre ohne erneuten Abgleich
    (``recheck_pending``), faellig ab dem 1.10. des Vorjahres; ``overdue`` ab
    Beginn des Jahres selbst -- dann sind seine Tage unbestimmt
    (``recheck_overdue``)."""
    month, day = CALENDAR_MAINTENANCE_LEAD
    venues = {}
    for venue in VENUES:
        confirmed = CALENDAR_CONFIRMED_THROUGH_YEAR_BY_VENUE[venue]
        venues[venue] = {
            "label": VENUE_LABELS[venue],
            "confirmed_through_year": confirmed,
            "next_year": confirmed + 1,
            "confirmation_due": today >= Date(confirmed, month, day),
            "overdue": today.year > confirmed,
            "recheck_years": [
                {"year": year, "due_from": recheck_due_from(year).isoformat(),
                 "overdue": recheck_overdue(venue, year, today)}
                for (v, year) in sorted(CALENDAR_YEAR_SOURCES)
                if v == venue and recheck_pending(v, year) and today >= recheck_due_from(year)
            ],
        }
    confirmed = CALENDAR_CONFIRMED_THROUGH_YEAR
    due_venues = [v for v in VENUES if venues[v]["confirmation_due"] or venues[v]["recheck_years"]]
    return {
        "calendar_version": TRADING_CALENDAR_VERSION,
        "confirmed_through_year": confirmed,
        "next_year": confirmed + 1,
        "confirmation_due": today >= Date(confirmed, month, day) or bool(due_venues),
        "overdue": today.year > confirmed,
        "due_venues": due_venues,
        "venues": venues,
    }
