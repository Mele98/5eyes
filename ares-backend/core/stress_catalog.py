"""Historischer Stress-Replay-Katalog (H-306 rest2, Zusatzpunkt 6).

EINE Quelle fuer jede «historische Krise» in Ares: Backtest-/Depotcheck-
Stress (services.backtest_stress, Katalog-Hash ``stress_catalog_hash``) und
das Optimierer-Stresspanel (services.optimizer.stress_scenarios leitet seine
Faktorpfade hieraus ab). Reines Blatt (nur Standardbibliothek, keine
Seiteneffekte): Daten, Notierungswaehrungen und Phasengrenzen fuer die
Umrechnung in die Referenzwaehrung.
"""
from __future__ import annotations

from typing import Mapping

# H-317 (Quellenpruefung 25.12.2026, Koordinator-Entscheid Variante A): jeder
# Wert ist die belegte Rendite der Reihe, die auch der Backtest als Proxy der
# Anlageklasse verwendet (DEFAULT_SYMBOL_MAP, neutrale Namen wie
# return_provenance.PROXY_NEUTRAL_NAMES), in der Notierungswaehrung
# (STRESS_CATALOG_CURRENCY) und UNGESICHERT in die Referenzwaehrung umgerechnet:
# - Aktien: Aktien Welt (Industrielaender), Total Return netto USD (2000 und
#   1973/74 brutto, die Netto-Reihe beginnt erst am 29.12.2000)
# - Obligationen: Anleihen USA (Gesamtmarkt, Investment Grade), USD; 1973/74
#   Ersatzreihe lange US-Staatsanleihen (der Gesamtmarktindex beginnt 1976)
# - Immobilien: Immobilienaktien USA (REIT), Total Return USD
# - Alternative: Gold, USD (Ersatzreihe, wie der Backtest-Proxy)
# - Liquiditaet: Geldmarkt Schweiz, SARON taeglich aufgezinst (SNB-Daten);
#   1974 Euromarkt-Satz CHF 1 Monat (Jahresmittel), 1973 nicht belegbar -> 0
# Je Phase nennt ``sources`` pro Anlageklasse Proxy, Quelle und Quellenguete
# (``STRESS_SOURCE_QUALITIES``: ``primary`` = Primaerbeleg; ``secondary`` = vor
# der Kundenfreigabe Primaerbeleg nachholen, Kundendokumente zeigen
# «Sekundärquelle»; ``assumption`` = kein Beleg, gesetzter Ersatzwert, Kunden-
# dokumente nennen die Annahme -- Codex C-H333-03: Liquiditaet 1973 ist eine
# Annahme von 0 %, keine beobachtete Rendite). Kuerzel in ``source`` (Datenquellen):
# M-N/M-A MSCI-World-Factsheets (netto), W Wikipedia-Tabelle MSCI World brutto
# (sekundaer), Y Kursdaten der Proxy-Fonds URTH/AGG/VNQ/GLD (Yahoo, adjusted
# close, sekundaer), UA Jahrestabelle Bloomberg US Aggregate (Hartford Funds/
# Morningstar, sekundaer), IB Ibbotson/Sinquefield 1979 (CFA Institute),
# NR Nareit-Jahresrenditen FTSE Nareit Equity REITs, D Damodaran (NYU Stern)
# Gold (sekundaer), S1 SNB Historische Zeitreihen 4, S2 SNB-Datenportal SARON.
# Belegtabelle mit URLs und Abrufdatum:
# docs/ares-rebranding/handoffs-pending/H-317-stresskatalog-quellenpruefung.md.
# Covid: Phase 1 ist der Proxy exakt im Kursfenster 31.12.2019-23.3.2020;
# Phase 2 ist aus der belegten Jahresrendite 2020 abgeleitet
# ((1 + Jahr) / (1 + Phase 1) - 1), damit Fondskosten und Abweichungen der
# Proxy-Fonds das Jahr nicht schoenen. Gold-Phase 1 aus dem Gold-Proxy-Fonds.
# Erholungsmonate: vom Tiefpunkt bis zum Wiedererreichen des Vorkrisenhochs
# der Aktienreihe; Total Return, wo eine Tagesreihe belegt ist (Covid, 2022),
# sonst Kursindex ohne Dividenden (Dauer eher laenger).
#
# Format: jedes Szenario hat eine Phasenliste (Jahr, bucket -> return_bps).
# Engine multipliziert mit aktuellen Bucket-Weights, kumuliert.
#: Codex C-H333-03 (27.12.2026): Quellenguete je Zelle, abschliessend.
STRESS_SOURCE_QUALITIES = ("primary", "secondary", "assumption")
#: Version des Katalogs. Jede gespeicherte Analyse bindet den Katalog ueber
#: ``services.backtest_stress.stress_catalog_hash`` und zeigt ihre gespeicherten
#: Szenarien samt Hinweis unveraendert (``depot_check_snapshot.bound_inputs_note``
#: nennt einen seither geaenderten Katalog). Fruehere Versionen mit ihrem Hash:
STRESS_CATALOG_VERSION = "H-317/2026-12-27"
STRESS_CATALOG_PRIOR_HASHES: dict[str, str] = {
    # H-317 25.12.: Liquiditaet 1973 (Annahme 0 %) noch als «primary» klassifiziert
    "H-317/2026-12-25": "30a38a9b15747abc8a3ce36b5d05baa3bc2a60fe2428c3456cad44db61415ed6",
}

STRESS_CATALOG: list[dict] = [
    {
        "id": "dotcom_2000_2002",
        "label": "Dotcom-Crash 2000-2002",
        "period": "März 2000 – Okt 2002 (31 Monate)",
        "recovery_months": 49,
        "recovery_basis": "price",
        "annual_returns_bps": [
            {
                "year": 2000,
                "equities": -1292, "bonds": 1163, "real_estate": 2637, "alternatives": -544, "liquidity": 250,
                "sources": {
                    "equities": {"proxy": {"name": "Aktien Welt (Industrieländer)", "currency": "USD", "hedged": False, "window": "Kalenderjahr 2000"}, "source": "H-317 W 2000 (brutto)", "source_quality": "secondary"},
                    "bonds": {"proxy": {"name": "Anleihen USA (Gesamtmarkt, Investment Grade)", "currency": "USD", "hedged": False, "window": "Kalenderjahr 2000"}, "source": "H-317 UA 2000", "source_quality": "secondary"},
                    "real_estate": {"proxy": {"name": "Immobilienaktien USA (REIT)", "currency": "USD", "hedged": False, "window": "Kalenderjahr 2000"}, "source": "H-317 NR 2000", "source_quality": "primary"},
                    "alternatives": {"proxy": {"name": "Gold", "currency": "USD", "hedged": False, "window": "Kalenderjahr 2000"}, "source": "H-317 D 2000", "source_quality": "secondary"},
                    "liquidity": {"proxy": {"name": "Geldmarkt Schweiz", "currency": "CHF", "hedged": False, "window": "Kalenderjahr 2000"}, "source": "H-317 S2 2000", "source_quality": "primary"},
                },
            },
            {
                "year": 2001,
                "equities": -1682, "bonds": 844, "real_estate": 1393, "alternatives": 75, "liquidity": 291,
                "sources": {
                    "equities": {"proxy": {"name": "Aktien Welt (Industrieländer)", "currency": "USD", "hedged": False, "window": "Kalenderjahr 2001"}, "source": "H-317 M-N/M-A 2001 netto", "source_quality": "primary"},
                    "bonds": {"proxy": {"name": "Anleihen USA (Gesamtmarkt, Investment Grade)", "currency": "USD", "hedged": False, "window": "Kalenderjahr 2001"}, "source": "H-317 UA 2001", "source_quality": "secondary"},
                    "real_estate": {"proxy": {"name": "Immobilienaktien USA (REIT)", "currency": "USD", "hedged": False, "window": "Kalenderjahr 2001"}, "source": "H-317 NR 2001", "source_quality": "primary"},
                    "alternatives": {"proxy": {"name": "Gold", "currency": "USD", "hedged": False, "window": "Kalenderjahr 2001"}, "source": "H-317 D 2001", "source_quality": "secondary"},
                    "liquidity": {"proxy": {"name": "Geldmarkt Schweiz", "currency": "CHF", "hedged": False, "window": "Kalenderjahr 2001"}, "source": "H-317 S2 2001", "source_quality": "primary"},
                },
            },
            {
                "year": 2002,
                "equities": -1989, "bonds": 1026, "real_estate": 382, "alternatives": 2557, "liquidity": 95,
                "sources": {
                    "equities": {"proxy": {"name": "Aktien Welt (Industrieländer)", "currency": "USD", "hedged": False, "window": "Kalenderjahr 2002"}, "source": "H-317 M-N/M-A 2002 netto", "source_quality": "primary"},
                    "bonds": {"proxy": {"name": "Anleihen USA (Gesamtmarkt, Investment Grade)", "currency": "USD", "hedged": False, "window": "Kalenderjahr 2002"}, "source": "H-317 UA 2002", "source_quality": "secondary"},
                    "real_estate": {"proxy": {"name": "Immobilienaktien USA (REIT)", "currency": "USD", "hedged": False, "window": "Kalenderjahr 2002"}, "source": "H-317 NR 2002", "source_quality": "primary"},
                    "alternatives": {"proxy": {"name": "Gold", "currency": "USD", "hedged": False, "window": "Kalenderjahr 2002"}, "source": "H-317 D 2002", "source_quality": "secondary"},
                    "liquidity": {"proxy": {"name": "Geldmarkt Schweiz", "currency": "CHF", "hedged": False, "window": "Kalenderjahr 2002"}, "source": "H-317 S2 2002", "source_quality": "primary"},
                },
            },
        ],
    },
    {
        "id": "global_financial_crisis_2008",
        "label": "Globale Finanzkrise 2008",
        "period": "Jan 2008 – Mär 2009 (15 Monate)",
        "recovery_months": 60,
        "recovery_basis": "price",
        "annual_returns_bps": [
            {
                "year": 2008,
                "equities": -4071, "bonds": 524, "real_estate": -3773, "alternatives": 432, "liquidity": 158,
                "sources": {
                    "equities": {"proxy": {"name": "Aktien Welt (Industrieländer)", "currency": "USD", "hedged": False, "window": "Kalenderjahr 2008"}, "source": "H-317 M-N/M-A 2008 netto", "source_quality": "primary"},
                    "bonds": {"proxy": {"name": "Anleihen USA (Gesamtmarkt, Investment Grade)", "currency": "USD", "hedged": False, "window": "Kalenderjahr 2008"}, "source": "H-317 UA 2008", "source_quality": "secondary"},
                    "real_estate": {"proxy": {"name": "Immobilienaktien USA (REIT)", "currency": "USD", "hedged": False, "window": "Kalenderjahr 2008"}, "source": "H-317 NR 2008", "source_quality": "primary"},
                    "alternatives": {"proxy": {"name": "Gold", "currency": "USD", "hedged": False, "window": "Kalenderjahr 2008"}, "source": "H-317 D 2008", "source_quality": "secondary"},
                    "liquidity": {"proxy": {"name": "Geldmarkt Schweiz", "currency": "CHF", "hedged": False, "window": "Kalenderjahr 2008"}, "source": "H-317 S2 2008", "source_quality": "primary"},
                },
            },
            {
                "year": 2009,
                "equities": 2999, "bonds": 593, "real_estate": 2799, "alternatives": 2504, "liquidity": 2,
                "sources": {
                    "equities": {"proxy": {"name": "Aktien Welt (Industrieländer)", "currency": "USD", "hedged": False, "window": "Kalenderjahr 2009"}, "source": "H-317 M-N/M-A 2009 netto", "source_quality": "primary"},
                    "bonds": {"proxy": {"name": "Anleihen USA (Gesamtmarkt, Investment Grade)", "currency": "USD", "hedged": False, "window": "Kalenderjahr 2009"}, "source": "H-317 UA 2009", "source_quality": "secondary"},
                    "real_estate": {"proxy": {"name": "Immobilienaktien USA (REIT)", "currency": "USD", "hedged": False, "window": "Kalenderjahr 2009"}, "source": "H-317 NR 2009", "source_quality": "primary"},
                    "alternatives": {"proxy": {"name": "Gold", "currency": "USD", "hedged": False, "window": "Kalenderjahr 2009"}, "source": "H-317 D 2009", "source_quality": "secondary"},
                    "liquidity": {"proxy": {"name": "Geldmarkt Schweiz", "currency": "CHF", "hedged": False, "window": "Kalenderjahr 2009"}, "source": "H-317 S2 2009", "source_quality": "primary"},
                },
            },
        ],
    },
    {
        "id": "covid_2020",
        "label": "Covid-Crash 2020",
        "period": "Jan 2020 – Dez 2020 (Tiefpunkt 23.3.2020)",
        "recovery_months": 5,
        "recovery_basis": "total_return",
        "annual_returns_bps": [
            {
                "year": 2020,
                "period_label": "31.12.2019–23.3.2020 (Crash bis Tiefpunkt)",
                "equities": -3178, "bonds": 66, "real_estate": -3819, "alternatives": 238, "liquidity": -16,
                "sources": {
                    "equities": {"proxy": {"name": "Aktien Welt (Industrieländer)", "currency": "USD", "hedged": False, "window": "Phase 31.12.2019–23.3.2020"}, "source": "H-317 Y Proxy-Fonds 31.12.2019–23.3.2020", "source_quality": "secondary"},
                    "bonds": {"proxy": {"name": "Anleihen USA (Gesamtmarkt, Investment Grade)", "currency": "USD", "hedged": False, "window": "Phase 31.12.2019–23.3.2020"}, "source": "H-317 Y Proxy-Fonds 31.12.2019–23.3.2020", "source_quality": "secondary"},
                    "real_estate": {"proxy": {"name": "Immobilienaktien USA (REIT)", "currency": "USD", "hedged": False, "window": "Phase 31.12.2019–23.3.2020"}, "source": "H-317 Y Proxy-Fonds 31.12.2019–23.3.2020", "source_quality": "secondary"},
                    "alternatives": {"proxy": {"name": "Gold", "currency": "USD", "hedged": False, "window": "Phase 31.12.2019–23.3.2020"}, "source": "H-317 Y Proxy-Fonds 31.12.2019–23.3.2020", "source_quality": "secondary"},
                    "liquidity": {"proxy": {"name": "Geldmarkt Schweiz", "currency": "CHF", "hedged": False, "window": "Phase 31.12.2019–23.3.2020"}, "source": "H-317 S2 31.12.2019–23.3.2020", "source_quality": "primary"},
                },
            },
            {
                "year": 2020,
                "period_label": "23.3.–31.12.2020 (Erholung)",
                "equities": 6989, "bonds": 680, "real_estate": 4884, "alternatives": 2128, "liquidity": -54,
                "sources": {
                    "equities": {"proxy": {"name": "Aktien Welt (Industrieländer)", "currency": "USD", "hedged": False, "window": "Phase 23.3.–31.12.2020"}, "source": "H-317 M-N 2020 netto, abgeleitet", "source_quality": "secondary", "note": "Erholungsphase aus der belegten Jahresrendite 2020 abgeleitet"},
                    "bonds": {"proxy": {"name": "Anleihen USA (Gesamtmarkt, Investment Grade)", "currency": "USD", "hedged": False, "window": "Phase 23.3.–31.12.2020"}, "source": "H-317 UA 2020, abgeleitet", "source_quality": "secondary", "note": "Erholungsphase aus der belegten Jahresrendite 2020 abgeleitet"},
                    "real_estate": {"proxy": {"name": "Immobilienaktien USA (REIT)", "currency": "USD", "hedged": False, "window": "Phase 23.3.–31.12.2020"}, "source": "H-317 NR 2020, abgeleitet", "source_quality": "secondary", "note": "Erholungsphase aus der belegten Jahresrendite 2020 abgeleitet"},
                    "alternatives": {"proxy": {"name": "Gold", "currency": "USD", "hedged": False, "window": "Phase 23.3.–31.12.2020"}, "source": "H-317 D 2020, abgeleitet", "source_quality": "secondary", "note": "Erholungsphase aus der belegten Jahresrendite 2020 abgeleitet"},
                    "liquidity": {"proxy": {"name": "Geldmarkt Schweiz", "currency": "CHF", "hedged": False, "window": "Phase 23.3.–31.12.2020"}, "source": "H-317 S2 23.3.–31.12.2020", "source_quality": "primary"},
                },
            },
        ],
    },
    {
        "id": "bonds_crash_2022",
        "label": "Bond-Crash + Equity-Bear 2022",
        "period": "Jan 2022 – Okt 2022 (10 Monate)",
        "recovery_months": 14,
        "recovery_basis": "total_return",
        "annual_returns_bps": [
            {
                "year": 2022,
                "equities": -1814, "bonds": -1301, "real_estate": -2437, "alternatives": 55, "liquidity": -24,
                "sources": {
                    "equities": {"proxy": {"name": "Aktien Welt (Industrieländer)", "currency": "USD", "hedged": False, "window": "Kalenderjahr 2022"}, "source": "H-317 M-N/M-A 2022 netto", "source_quality": "primary"},
                    "bonds": {"proxy": {"name": "Anleihen USA (Gesamtmarkt, Investment Grade)", "currency": "USD", "hedged": False, "window": "Kalenderjahr 2022"}, "source": "H-317 UA 2022", "source_quality": "secondary"},
                    "real_estate": {"proxy": {"name": "Immobilienaktien USA (REIT)", "currency": "USD", "hedged": False, "window": "Kalenderjahr 2022"}, "source": "H-317 NR 2022", "source_quality": "primary"},
                    "alternatives": {"proxy": {"name": "Gold", "currency": "USD", "hedged": False, "window": "Kalenderjahr 2022"}, "source": "H-317 D 2022", "source_quality": "secondary"},
                    "liquidity": {"proxy": {"name": "Geldmarkt Schweiz", "currency": "CHF", "hedged": False, "window": "Kalenderjahr 2022"}, "source": "H-317 S2 2022", "source_quality": "primary"},
                },
            },
        ],
    },
    {
        "id": "stagflation_1973_1974",
        "label": "Ölkrise + Stagflation 1973-1974",
        "period": "Jan 1973 – Dez 1974 (Kalenderjahre; Ersatzreihen, US-Daten)",
        "recovery_months": 59,
        "recovery_basis": "price",
        "annual_returns_bps": [
            {
                "year": 1973,
                "equities": -1451, "bonds": -111, "real_estate": -1552, "alternatives": 7296, "liquidity": 0,
                "sources": {
                    "equities": {"proxy": {"name": "Aktien Welt (Industrieländer)", "currency": "USD", "hedged": False, "window": "Kalenderjahr 1973"}, "source": "H-317 W 1973 (brutto)", "source_quality": "secondary"},
                    "bonds": {"proxy": {"name": "Anleihen USA (Staatsanleihen, lange Laufzeit)", "currency": "USD", "hedged": False, "window": "Kalenderjahr 1973"}, "source": "H-317 IB 1973 (Ersatzreihe lange US-Staatsanleihen)", "source_quality": "primary", "note": "Ersatzreihen, US-Daten"},
                    "real_estate": {"proxy": {"name": "Immobilienaktien USA (REIT)", "currency": "USD", "hedged": False, "window": "Kalenderjahr 1973"}, "source": "H-317 NR 1973", "source_quality": "primary", "note": "Ersatzreihen, US-Daten"},
                    "alternatives": {"proxy": {"name": "Gold", "currency": "USD", "hedged": False, "window": "Kalenderjahr 1973"}, "source": "H-317 D 1973", "source_quality": "secondary"},
                    "liquidity": {"proxy": {"name": "Geldmarkt Schweiz", "currency": "CHF", "hedged": False, "window": "Kalenderjahr 1973"}, "source": "H-317 S1: kein CHF-Satz 1973 belegbar", "source_quality": "assumption", "note": "Geldmarkt Schweiz 1973 nicht belegbar, mit 0 % angesetzt"},
                },
            },
            {
                "year": 1974,
                "equities": -2448, "bonds": 435, "real_estate": -2140, "alternatives": 6615, "liquidity": 972,
                "sources": {
                    "equities": {"proxy": {"name": "Aktien Welt (Industrieländer)", "currency": "USD", "hedged": False, "window": "Kalenderjahr 1974"}, "source": "H-317 W 1974 (brutto)", "source_quality": "secondary"},
                    "bonds": {"proxy": {"name": "Anleihen USA (Staatsanleihen, lange Laufzeit)", "currency": "USD", "hedged": False, "window": "Kalenderjahr 1974"}, "source": "H-317 IB 1974 (Ersatzreihe lange US-Staatsanleihen)", "source_quality": "primary", "note": "Ersatzreihen, US-Daten"},
                    "real_estate": {"proxy": {"name": "Immobilienaktien USA (REIT)", "currency": "USD", "hedged": False, "window": "Kalenderjahr 1974"}, "source": "H-317 NR 1974", "source_quality": "primary", "note": "Ersatzreihen, US-Daten"},
                    "alternatives": {"proxy": {"name": "Gold", "currency": "USD", "hedged": False, "window": "Kalenderjahr 1974"}, "source": "H-317 D 1974", "source_quality": "secondary"},
                    "liquidity": {"proxy": {"name": "Geldmarkt Schweiz", "currency": "CHF", "hedged": False, "window": "Kalenderjahr 1974"}, "source": "H-317 S1 1974 (Euromarkt 1 Monat, Jahresmittel)", "source_quality": "primary", "note": "Geldmarkt Schweiz 1974: Jahresmittel des 1-Monats-Satzes"},
                },
            },
        ],
    },
]


# H-306 Rest 1 / H-317: Notierungswaehrung der Katalogwerte je Anlageklasse (die
# Proxy-Reihen oben: Aktien Welt, Anleihen USA, Immobilienaktien USA und Gold in
# USD ungesichert, Geldmarkt Schweiz in CHF; Beleg H-317). Bewusst ausserhalb von
# ``STRESS_CATALOG``; das Ergebnis traegt Waehrungen und verwendete Kurse
# (``fx_basis``) und bindet sie so in jeden Ergebnis-Hash.
STRESS_CATALOG_CURRENCY: dict[str, str] = {
    "equities": "USD",
    "bonds": "USD",
    "real_estate": "USD",
    "alternatives": "USD",
    "liquidity": "CHF",
}
# Phasengrenzen fuer die Umrechnung: Kalenderjahr = Jahresende Vorjahr bis
# Jahresende; Covid in zwei Phasen bis zum Tiefpunkt 23.3.2020 und danach
# (das Produkt beider Phasen ergibt die Jahresrendite, ebenso die Kurse).
_FX_WINDOWS: dict[str, tuple[tuple[str, str], ...]] = {
    "covid_2020": (("2019-12-31", "2020-03-23"), ("2020-03-23", "2020-12-31")),
}


def fx_windows(scenario: Mapping) -> tuple[tuple[str, str], ...]:
    """Beginn/Ende (ISO) jeder Katalogphase fuer die Kursumrechnung."""
    if scenario.get("id") in _FX_WINDOWS:
        return _FX_WINDOWS[scenario["id"]]
    return tuple(
        (f"{int(e['year']) - 1:04d}-12-31", f"{int(e['year']):04d}-12-31")
        for e in scenario.get("annual_returns_bps", [])
    )


def is_year_end_boundary(iso: str) -> bool:
    """Phasengrenze am Jahresende (31.12., Kalendergroesse: letzter Handelstag
    zaehlt). Jede andere Grenze ist ein unterjaehriger Ereignistag (Codex H-356)."""
    return str(iso).endswith("-12-31")


def stress_event_dates() -> tuple[str, ...]:
    """A1199-01: alle unterjaehrigen Ereignistage des Katalogs (sortiert, ohne
    Doppel), abgeleitet aus ``fx_windows`` -- nie eine feste Liste. Dort gilt
    nur die eigene Beobachtung (``observed``) genau an diesem Tag; der Nachlauf
    fuer Altbestand ohne Status nimmt sie auf."""
    return tuple(sorted({d for scenario in STRESS_CATALOG for window in fx_windows(scenario)
                         for d in window if not is_year_end_boundary(d)}))


# H-311 WM-03: Anzeige-Zeitraum je Szenario = die tatsaechliche Rechenbasis.
# 2000-02, 2008/09 und 2022 rechnen auf Kalenderjahren (Jahresende zu
# Jahresende, ``fx_windows``); die Katalog-Etiketten «März 2000 – Okt 2002»,
# «Jan 2008 – Mär 2009» bzw. «Jan 2022 – Okt 2022» versprachen einen Verlauf
# vom Hoch zum Tief, den die Jahreswerte nicht enthalten. Bewusst ausserhalb
# von ``STRESS_CATALOG`` (wie ``STRESS_CATALOG_CURRENCY``); Covid (zweiphasig
# bis zum Tiefpunkt) und 1973/74 (Etikett = Kalenderjahre, Ersatzreihen) bleiben
# beim Katalogwert.
_INTRA_YEAR_NOTE = "Jahreswerte; Verluste innerhalb der Jahre nicht erfasst"
# H-317: neutrale Proxy-Bezeichnung je Anlageklasse fuer Kundentexte (wie
# return_provenance.PROXY_NEUTRAL_NAMES der Backtest-Proxies; keine Index- oder
# Produktmarken). Alternative: Gold als Ersatzreihe (Koordinator-Entscheid 25.12.).
STRESS_CATALOG_PROXY_NAMES: dict[str, str] = {
    "equities": "Aktien Welt (Industrieländer)",
    "bonds": "Anleihen USA (Gesamtmarkt, Investment Grade)",
    "real_estate": "Immobilienaktien USA (REIT)",
    "alternatives": "Gold",
    "liquidity": "Geldmarkt Schweiz",
}
STRESS_PERIOD_DISPLAY: dict[str, str] = {
    "dotcom_2000_2002": f"Kalenderjahre 2000–2002 ({_INTRA_YEAR_NOTE})",
    "global_financial_crisis_2008": f"Kalenderjahre 2008–2009 ({_INTRA_YEAR_NOTE})",
    "bonds_crash_2022": "Kalenderjahr 2022 (Jahreswert; Verluste innerhalb des Jahres nicht erfasst)",
}


def scenario_period(scenario: Mapping) -> str:
    """Zeitraum, wie er gerechnet wird (Anzeige in App, PDF, Reporting)."""
    return STRESS_PERIOD_DISPLAY.get(str(scenario.get("id") or ""), scenario.get("period"))
