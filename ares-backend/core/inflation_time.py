"""Teuerung eines Zielbetrags auf seine Faelligkeit (zielwk2, CIO 01.01.2027 Punkt 6).

EINE Konvention fuer alle Zieltypen (Einmalausgabe, Vermoegensziel,
Zahlungsstrom je Zahlung), fuer Solver, Reserve, Monte-Carlo und Anzeige:

* Zeit: exakte Laufzeit vom Bewertungsstichtag bis zur Faelligkeit in Jahren,
  Tageszaehlung ACT/365.25 (``(Faelligkeit - Stichtag).days / 365.25``, nie
  negativ). Gewaehlt statt Monate/12: stetig (ein Tag spaeter bewertet = ein
  Tag weniger Teuerung, keine Monatsspruenge und keine Tagesregel fuer
  «11 Monate 29 Tage»), und 365.25 gleicht Schaltjahre aus (1461 Tage = genau
  4 Jahre). Der Bewertungsstichtag ist frei waehlbar, Zahlungstermine sind es
  auch -- Monate/12 waere nur fuer Termine am Tag des Stichtags exakt.
* Pfad: ``series_bps[j]`` ist die Teuerung des j-ten Jahres nach dem
  Stichtag (Kapitalmarktannahmen, letzter Wert fortgeschrieben). Ganze Jahre
  werden aufgezinst, das angebrochene Jahr anteilig (linear):
  ``F(t) = prod_{j<n}(1 + s_j) * (1 + s_n * (t - n))``, ``n = floor(t)``.
  An ganzen Jahren ist F die jaehrliche Aufzinsung; gegenueber der
  geometrischen Unterjahresrechnung ``(1 + s_n)^(t-n)`` liegt F hoechstens um
  ``s^2 / 8`` hoeher (bei 1.5 %: 0.0028 %, CHF 28 je CHF 1 Mio.) und ist mit
  Fraction exakt nachrechenbar.

Vorher (Befund Pruefer A1207): Einmalausgabe und Stromraten je
Kalenderjahr-Bucket (Faelligkeit im Stichtagsjahr: 0 Jahre, 30.09.2028 bei
Stichtag 02.01.2027: 1 Jahr statt 1.74), Vermoegensziel ein Bucket mehr (Ziel
31.12.2035: 9 Jahre bei Stichtag 02.01.2027 und 31.12.2027).

Reines Blatt: keine Importe; Datumswerte kommen vom Aufrufer.
"""
from __future__ import annotations

DAYS_PER_YEAR = 365.25


def inflation_years(valuation, due) -> float:
    """Laufzeit in Jahren (ACT/365.25) vom Stichtag bis zur Faelligkeit, >= 0."""
    return max(0, (due - valuation).days) / DAYS_PER_YEAR


def inflation_factor(series_bps, years: float) -> float:
    """Kumulierter Teuerungsfaktor nach ``years`` Jahren (siehe Modul).
    Ohne Pfad oder bei ``years <= 0``: 1.0."""
    series = list(series_bps or [])
    if not series or years <= 0:
        return 1.0
    whole = int(years)
    factor = 1.0
    for j in range(whole):
        factor *= 1.0 + int(series[j] if j < len(series) else series[-1]) / 10000.0
    part = years - whole
    if part > 0:
        factor *= 1.0 + int(series[whole] if whole < len(series) else series[-1]) / 10000.0 * part
    return factor


def due_inflation_factor(series_bps, valuation, due) -> float:
    """Teuerungsfaktor heutige Kaufkraft -> Betrag bei Faelligkeit ``due``."""
    return inflation_factor(series_bps, inflation_years(valuation, due))


__all__ = ["DAYS_PER_YEAR", "due_inflation_factor", "inflation_factor", "inflation_years"]
