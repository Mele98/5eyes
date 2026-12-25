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

# Historische jährliche Returns pro Asset-Klasse während echter Drawdown-Perioden.
# Referenzreihen und ihre Behandlung in der Umrechnung (STRESS_CATALOG_CURRENCY
# unten, H-310a): die Werte gelten als in der Notierungswaehrung gemessen und
# werden UNGESICHERT in die Referenzwaehrung des Mandats umgerechnet.
# - Equity: globaler Aktienindex der Industrielaender (Total Return, netto), USD
# - Bonds: globaler Obligationenindex (Aggregate), behandelt als USD-Reihe ohne
#   Waehrungsabsicherung
# - Real Estate: globaler Index boersenkotierter Immobilien, behandelt als
#   USD-Reihe ohne Waehrungsabsicherung
# - Alternatives: globaler Hedge-Fund-Index, USD
# - Liquidity: Geldmarkt-Referenzsatz CHF (1 Monat)
# Belegblatt je Reihe (Notierungswaehrung, Absicherung) ist IC-/Owner-Punkt vor
# der Kundenfreigabe der Stresszahlen; waere eine Reihe abgesichert oder in CHF
# notiert, waere die Umrechnung zu aendern (Zahl, nicht nur Kommentar).
#
# Format: jeder scenario hat eine years-Liste mit (jahr, dict(bucket → return_bps)).
# Engine multipliziert mit aktuellen Bucket-Weights, kumuliert.
STRESS_CATALOG: list[dict] = [
    {
        "id": "dotcom_2000_2002",
        "label": "Dotcom-Crash 2000-2002",
        "period": "März 2000 – Okt 2002 (31 Monate)",
        "recovery_months": 56,  # bis die Aktien-Leitindizes das Vorkrisenniveau wieder erreichten
        "annual_returns_bps": [
            # equities, bonds, real_estate, alternatives, liquidity (bps)
            {"year": 2000, "equities": -1300, "bonds": 1100, "real_estate": 500, "alternatives": 800, "liquidity": 350},
            {"year": 2001, "equities": -1700, "bonds": 800, "real_estate": -100, "alternatives": 200, "liquidity": 300},
            {"year": 2002, "equities": -2000, "bonds": 950, "real_estate": 400, "alternatives": -150, "liquidity": 200},
        ],
    },
    {
        "id": "global_financial_crisis_2008",
        "label": "Globale Finanzkrise 2008",
        "period": "Jan 2008 – Mär 2009 (15 Monate)",
        "recovery_months": 36,
        "annual_returns_bps": [
            {"year": 2008, "equities": -4200, "bonds": 1000, "real_estate": -3700, "alternatives": -2300, "liquidity": 200},
            {"year": 2009, "equities": 3000, "bonds": 700, "real_estate": 3500, "alternatives": 1600, "liquidity": 50},
        ],
    },
    {
        "id": "covid_2020",
        "label": "Covid-Crash 2020",
        "period": "Jan 2020 – Dez 2020 (Tiefpunkt 23.3.2020)",
        "recovery_months": 5,
        # Kontrollrunde 2026-09-24: vorher EIN einziger volljaehriger Netto-
        # Eintrag (Crash+Erholung bereits zusammengefasst). _compute_scenario_
        # path() vergleicht Peak/Trough nur ZWISCHEN den Eintraegen dieser
        # Liste, nie innerhalb eines einzelnen Eintrags -- ein "Crash"-
        # Szenario, dessen einziger Eintrag per saldo bereits positiv war
        # (Vollerholung binnen desselben Kalenderjahres), zeigte dadurch
        # max_drawdown_bps=0. Fuer ein Szenario, das explizit als "Crash"
        # beworben wird (und in Beratungsgespraechen zur Risikoaufklaerung
        # dient), fachlich irrefuehrend -- live reproduziert.
        #
        # Fix: in zwei Phasen aufgeteilt (Peak-to-Trough Feb-Maerz, dann
        # Erholung bis Jahresende), damit der tatsaechliche Tiefpunkt erfasst
        # wird. Die Crash-Phase nutzt oeffentlich dokumentierte Peak-to-
        # Trough-Groessenordnungen (Equities: globale bzw. US-Aktien-Leitindizes
        # ca. -34% vom 19.2. bis 23.3.2020; kotierte Immobilien wurden ueberdurch-
        # schnittlich hart getroffen, ca. -35%; Bonds/globaler Obligationenindex nur
        # moderat, ca. -3%; Alternatives/Hedge-Fund-Index ca. -10%; Liquiditaet ~0%).
        # H-310a: Phase 1 gilt in der Rechnung (Kursfenster _FX_WINDOWS) vom
        # 31.12.2019 bis zum Tiefpunkt 23.3.2020, Phase 2 vom 23.3. bis 31.12.2020;
        # die Etiketten nennen genau diese Fenster. Der Crash-Wert ist die
        # Peak-to-Trough-Groessenordnung, als Naeherung fuer Jahresbeginn bis Tiefpunkt.
        # Die Erholungsphase wird daraus RECHNERISCH abgeleitet, sodass der
        # bereits zuvor bestehende (und nicht neu zu verifizierende)
        # Jahresend-Nettostand JEDER Asset-Klasse exakt erhalten bleibt --
        # nur der bisher unsichtbare Tiefpunkt waehrend des Jahres wird jetzt
        # korrekt erfasst. Empfehlung: Crash-Phase-Werte vor produktivem
        # Einsatz in echten Kundengespraechen gegen die eigene Datenquelle
        # verifizieren.
        "annual_returns_bps": [
            {
                "year": 2020,
                "period_label": "31.12.2019–23.3.2020 (Crash bis Tiefpunkt)",
                "equities": -3400, "bonds": -300, "real_estate": -3500,
                "alternatives": -1000, "liquidity": -5,
            },
            {
                "year": 2020,
                "period_label": "23.3.–31.12.2020 (Erholung)",
                "equities": 7424, "bonds": 1082, "real_estate": 4154,
                "alternatives": 1889, "liquidity": -5,
            },
        ],
    },
    {
        "id": "bonds_crash_2022",
        "label": "Bond-Crash + Equity-Bear 2022",
        "period": "Jan 2022 – Okt 2022 (10 Monate)",
        "recovery_months": 14,
        "annual_returns_bps": [
            {"year": 2022, "equities": -1800, "bonds": -1300, "real_estate": -2400, "alternatives": -400, "liquidity": 100},
        ],
    },
    {
        "id": "stagflation_1973_1974",
        "label": "Ölkrise + Stagflation 1973-1974",
        "period": "Jan 1973 – Dez 1974 (24 Monate)",
        "recovery_months": 84,  # langer Bear-Markt
        "annual_returns_bps": [
            {"year": 1973, "equities": -1700, "bonds": -300, "real_estate": -700, "alternatives": 4000, "liquidity": 750},  # alts = Gold-Boom
            {"year": 1974, "equities": -2800, "bonds": 100, "real_estate": -1700, "alternatives": 6500, "liquidity": 800},
        ],
    },
]


# H-306 Rest 1: Notierungswaehrung der Katalogwerte je Anlageklasse (die
# Referenzreihen oben: globale Aktien-, Obligationen-, Immobilien- und
# Hedge-Fund-Indizes in USD ungesichert, Geldmarkt in CHF). Annahme laut Quellenangabe des
# Katalogs, Bestaetigung gegen die Datenquelle ist Owner-/IC-Punkt. Bewusst
# ausserhalb von ``STRESS_CATALOG`` (Katalog-Hash unveraendert); das Ergebnis traegt
# Waehrungen und verwendete Kurse (``fx_basis``) und bindet sie so in jeden
# Ergebnis-Hash.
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


# H-311 WM-03: Anzeige-Zeitraum je Szenario = die tatsaechliche Rechenbasis.
# 2000-02, 2008/09 und 2022 rechnen auf Kalenderjahren (Jahresende zu
# Jahresende, ``fx_windows``); die Katalog-Etiketten «März 2000 – Okt 2002»,
# «Jan 2008 – Mär 2009» bzw. «Jan 2022 – Okt 2022» versprachen einen Verlauf
# vom Hoch zum Tief, den die Jahreswerte nicht enthalten. Bewusst ausserhalb
# von ``STRESS_CATALOG`` (Katalog-Hash und alle Zahlen unveraendert, wie
# ``STRESS_CATALOG_CURRENCY``); Covid (zweiphasig bis zum Tiefpunkt) und
# 1973/74 (Etikett = Kalenderjahre) bleiben beim Katalogwert.
_INTRA_YEAR_NOTE = "Jahreswerte; Verluste innerhalb der Jahre nicht erfasst"
STRESS_PERIOD_DISPLAY: dict[str, str] = {
    "dotcom_2000_2002": f"Kalenderjahre 2000–2002 ({_INTRA_YEAR_NOTE})",
    "global_financial_crisis_2008": f"Kalenderjahre 2008–2009 ({_INTRA_YEAR_NOTE})",
    "bonds_crash_2022": "Kalenderjahr 2022 (Jahreswert; Verluste innerhalb des Jahres nicht erfasst)",
}


def scenario_period(scenario: Mapping) -> str:
    """Zeitraum, wie er gerechnet wird (Anzeige in App, PDF, Reporting)."""
    return STRESS_PERIOD_DISPLAY.get(str(scenario.get("id") or ""), scenario.get("period"))
