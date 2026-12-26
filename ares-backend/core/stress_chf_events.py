"""H-314 W4-1: Fenster der CHF-historischen Ereignisse E1/E2 (reines Blatt).

Gespeichert sind nur die Fenster (Stichtage der Phasengrenzen) und ihre
Belege -- **keine Renditen**. Die Renditen je Anlageklasse entstehen aus den
Tageskursen des Ares-Kursspeichers (``asset_class_price_history``), die
Umrechnung in Franken aus den Tageskursen (``asset_class_fx_history``), je
Szenario genau eine Kursquelle (``services/backtest_stress.py``). Fehlt ein
Kurs genau an einer Phasengrenze, wird das Szenario nicht ausgewiesen
(``STRESS_HISTORY_DATA_MISSING``), nie mit einem Ersatzwert.

Belege der Stichtage (amtliche bzw. öffentliche Quellen, abgerufen 26.12.2026):

* E1 Phase a 30.6.2011 -> 10.8.2011: EZB-Referenzkurs EUR/CHF 1.2071 am
  30.6.2011 und 1.0451 am 10.8.2011, dem tiefsten Referenzkurs des Sommers
  2011 (USD/CHF-Kreuzkurs am selben Tag ebenfalls am Tiefst: 0.7274). Die
  Spezifikation H-314 schlug den 9.8.2011 vor (1.0594); die Daten zeigen den
  Tiefpunkt einen Tag später, deshalb gilt der 10.8.2011.
  Quelle: EZB, Reihen EXR.D.CHF.EUR.SP00.A / EXR.D.USD.EUR.SP00.A,
  https://data-api.ecb.europa.eu/service/data/EXR/D.CHF+USD.EUR.SP00.A
* E1 Phase b 10.8.2011 -> 6.9.2011: Am 6.9.2011 legt die SNB den Mindestkurs
  von CHF 1.20 je Euro fest (Medienmitteilung «Swiss National Bank sets
  minimum exchange rate at CHF 1.20 per euro», 6.9.2011,
  https://www.snb.ch/en/publications/communication/press-releases/2011/pre_20110906);
  EZB-Referenzkurs EUR/CHF 6.9.2011: 1.2036.
* E2 14.1.2015 -> 16.1.2015: Am 15.1.2015 hebt die SNB den Mindestkurs auf
  (Medienmitteilung «Swiss National Bank discontinues minimum exchange rate
  and lowers interest rate to -0.75%», 15.1.2015,
  https://www.snb.ch/en/publications/communication/press-releases/2015/pre_20150115).
  EZB-Referenzkurs EUR/CHF 14.1.2015 1.2010, 15.1.2015 1.0280, 16.1.2015
  1.0128. Der Schweizer Aktienmarkt fiel am 15.1. um rund 8.7 % und am
  Folgetag um weitere 5.96 % (Schlusskurs 7'899.59; Pressemeldungen vom
  16.1.2015) -- deshalb umfasst das Fenster zwei Handelstage.

Alle Stichtage sind Handelstage in der Schweiz und in den USA.
"""
from __future__ import annotations

CHF_EVENT_WINDOWS_VERSION = "2026-12.w4-1.v1"

#: Nur für Mandate mit dieser Referenzwährung (sonst Reason-Code).
CHF_EVENT_REFERENCE_CURRENCY = "CHF"

CHF_EVENT_WINDOWS = (
    {
        "id": "E1",
        "phases": (
            {"key": "a", "start": "2011-06-30", "end": "2011-08-10"},
            {"key": "b", "start": "2011-08-10", "end": "2011-09-06"},
        ),
    },
    {
        "id": "E2",
        "phases": (
            {"key": "a", "start": "2015-01-14", "end": "2015-01-16"},
        ),
    },
)


def chf_event_dates() -> tuple[str, ...]:
    """Alle Stichtage der Phasengrenzen (sortiert, ohne Doppel)."""
    return tuple(sorted({d for w in CHF_EVENT_WINDOWS for p in w["phases"] for d in (p["start"], p["end"])}))
