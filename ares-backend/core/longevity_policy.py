"""W4-4 (H-314): Planungsquantil der Lebensdauer als Firmeneinstellung.

Reines Blatt (nur Standardbibliothek): erlaubte Werte, Standard der Migration,
Vergleichsquantil und die eine Lesung der Verzehrwahrscheinlichkeit an einem
Planungsjahr aus derselben Monte-Carlo-Reihe. Kundentexte stehen in
``core.customer_terms``; die Rechnung des Horizonts (Ueberlebensfunktion,
letzter Ueberlebender) in ``services.mortality.horizon``.

Standard (Koordinator-Vorgabe 26.12.2026, Owner/IC-Entscheid E-13 offen):
``DEFAULT_LONGEVITY_QUANTILE_BPS`` ist der bisherige Standard, der Median
(Paar: letzte ueberlebende Person, Codex-Auflage #1135). Bestehende Laeufe und
die Golden-Fixtures bleiben damit bitgleich; der 80-%-Wert ist je Firma
waehlbar. Eine Aenderung dieses Standards ist ein Methodik-Entscheid.
"""
from __future__ import annotations

LONGEVITY_QUANTILE_MEDIAN_BPS = 5000
LONGEVITY_QUANTILE_P80_BPS = 8000
LONGEVITY_QUANTILE_P90_BPS = 9000
ALLOWED_LONGEVITY_QUANTILE_BPS = (
    LONGEVITY_QUANTILE_MEDIAN_BPS,
    LONGEVITY_QUANTILE_P80_BPS,
    LONGEVITY_QUANTILE_P90_BPS,
)
DEFAULT_LONGEVITY_QUANTILE_BPS = LONGEVITY_QUANTILE_MEDIAN_BPS
LONGEVITY_POLICY_VERSION = "2026-12-26.w4-4.v1"


def normalized_quantile_bps(value) -> int:
    """Gespeicherter Wert der Firma als bp. ``None`` (kein Firmendatensatz,
    z. B. Vorschau ohne Mandat) ist der Standard der Migration; jeder andere
    Wert ausserhalb der erlaubten Menge ist ein Fehler, nie ein stiller
    Ersatz."""
    if value is None:
        return DEFAULT_LONGEVITY_QUANTILE_BPS
    if isinstance(value, bool) or not isinstance(value, int) or value not in ALLOWED_LONGEVITY_QUANTILE_BPS:
        raise ValueError(f"Planungsquantil der Lebensdauer ungültig: {value!r}")
    return int(value)


def comparison_quantile_bps(planning_bps: int) -> int:
    """Das jeweils andere von Median und 80-%-Wert: zum Median der 80-%-Wert,
    zu 80 % bzw. 90 % der Median."""
    if int(planning_bps) == LONGEVITY_QUANTILE_MEDIAN_BPS:
        return LONGEVITY_QUANTILE_P80_BPS
    return LONGEVITY_QUANTILE_MEDIAN_BPS


def quantile_fraction(bps: int) -> float:
    return int(bps) / 10_000


def depletion_pct_at_year(cumulative_pct_by_column, start_year, year):
    """Verzehrwahrscheinlichkeit «bis Ende ``year`` aufgebraucht» in ganzen %.

    ``cumulative_pct_by_column[c]`` ist der Anteil der Pfade, deren Vermoegen
    spaetestens in Spalte ``c`` aufgebraucht ist; Spalte ``c`` ist der Stand
    Ende Kalenderjahr ``start_year + c - 1`` (Spalte 0 = Stichtag). Gelesen
    wird also Spalte ``year - start_year + 1``. ``None``, wenn das Jahr vor
    dem Start oder nach dem Ende der Simulation liegt -- nie ein
    hochgerechneter Wert."""
    if not isinstance(cumulative_pct_by_column, (list, tuple)) or year is None or start_year is None:
        return None
    index = int(year) - int(start_year) + 1
    if index < 1 or index >= len(cumulative_pct_by_column):
        return None
    return int(cumulative_pct_by_column[index])


def depletion_paths(cumulative_paths) -> tuple[list[int], int] | None:
    """C-H333-01: ``{"paths": N, "depleted": [k_0, ..]}`` gelesen und geprueft
    (N > 0, ganze Zahlen 0 <= k <= N, nicht fallend). ``None`` bei Altdaten
    ohne Zaehler oder bei einer unstimmigen Reihe -- dann wird keine Schranke
    behauptet."""
    if not isinstance(cumulative_paths, dict):
        return None
    paths, depleted = cumulative_paths.get("paths"), cumulative_paths.get("depleted")
    if isinstance(paths, bool) or not isinstance(paths, int) or paths <= 0 or not isinstance(depleted, (list, tuple)):
        return None
    if not depleted or any(isinstance(k, bool) or not isinstance(k, int) or not 0 <= k <= paths for k in depleted):
        return None
    if any(a > b for a, b in zip(depleted, depleted[1:])):
        return None
    return [int(k) for k in depleted], int(paths)


def depleted_paths_at_year(depleted, start_year, year) -> int | None:
    """Anzahl Pfade «bis Ende ``year`` aufgebraucht» -- dieselbe Spalte wie
    ``depletion_pct_at_year`` (``year - start_year + 1``), sonst ``None``."""
    if not isinstance(depleted, (list, tuple)) or year is None or start_year is None:
        return None
    index = int(year) - int(start_year) + 1
    if index < 1 or index >= len(depleted):
        return None
    return int(depleted[index])


def depletion_lower_bound_pct(depleted: int, paths: int) -> int:
    """C-H333-01: ganzzahlige Untergrenze in % = floor(100 * k / N), nie
    aufgerundet (996 von 1'000 -> 99, nicht 100)."""
    return (100 * int(depleted)) // int(paths)
