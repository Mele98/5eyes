"""H-375 F1 (mcq): Anzeige an die Praezision der Simulation binden.

Reines Stdlib-Blattmodul (FAN_OUT_EXEMPT_LEAVES, nur ``typing``). Rechenwerte bleiben ungerundet (Payload, Ziele,
Schwellen, Persistenz); gerundet wird nur hier, an der Anzeige -- dieselbe
Regel fuer App, Bericht und Anlagestrategie. Die Simulation liefert die
Grundlagen im Block ``monte_carlo.display_precision`` (Policy unten), jeder
Kanal liest nur diesen Block und formatiert mit denselben Funktionen
(Python hier, App ``frontend/mc-precision.js``, Golden-Vektor
``core/mc_precision_golden.json``).

Regeln (Policy ``ares-mc-precision/1``)
--------------------------------------
1. Faecherwerte (P5 bis P90, Endwerte): Standardfehler je Quantil und
   Spalte. Ab 2'000 Pfaden per Batch-Means (20 Teilstichproben aus ganzen
   antithetischen Paaren), darunter verteilungsfrei aus den
   Ordnungsstatistiken (95-%-Band des Quantils, ``SE = Halbbreite / 1.96``,
   vorsichtig). Die Rundungsstufe ist die kleinste Stufe der Reihe 1-2-5
   (CHF 1'000, 2'000, 5'000, 10'000, ...), die mindestens 2 SE betraegt, je
   Quantil und Spalte (der Median ist viel genauer als P90). Gemessen ueber
   30 Seeds in H-377.
2. Aufbrauchjahr (Median unter null): eindeutig nur, wenn das
   Wilson-95-%-Intervall des Anteils aufgebrauchter Pfade in der Spalte ueber
   50 % und in der Vorspalte unter 50 % liegt. Sonst «um JJJJ/JJJJ» (die zwei
   Jahre, zwischen denen die Simulation nicht sicher unterscheidet), bei drei
   und mehr unsicheren Jahren «zwischen JJJJ und JJJJ» (mcq2, A5). Die Spalte
   kommt aus der ungerundeten Reihe (A4).
3. Wahrscheinlichkeiten (Zielerreichung, Verzehr-Risiko): ganze Prozent;
   die Genauigkeit nennt der Text als 95-%-Band «± x Prozentpunkte» aus dem
   Wilson-Intervall bei 50 % (die breiteste Stelle).
"""
from __future__ import annotations

from typing import Sequence

MC_PRECISION_POLICY = "ares-mc-precision/1"
Z_95 = 1.959963984540054
# Stufenreihe in Rappen: 1-2-5 ab CHF 1'000.
_LADDER_BASE_RAPPEN = 100_000
_LADDER_FACTORS = (1, 2, 5)
_SERIES_SCOPES = ("total_target", "total_current", "target", "current")


def _sqrt(value: float) -> float:
    return float(value) ** 0.5


def _floor(value: float) -> int:
    whole = int(value)
    return whole - 1 if whole > value else whole


def _ceil(value: float) -> int:
    whole = int(value)
    return whole + 1 if whole < value else whole


def quantile_order_bounds(n: int, q: float, z: float = Z_95) -> tuple[int, int]:
    """Indizes (0-basiert) der Ordnungsstatistiken, die das 95-%-Band des
    ``q``-Quantils bei ``n`` Pfaden begrenzen (Binomial-Normalnaeherung)."""
    if n <= 1:
        return 0, max(0, n - 1)
    centre = q * (n - 1)
    spread = z * _sqrt(n * q * (1.0 - q))
    lower = max(0, int(_floor(centre - spread)))
    upper = min(n - 1, int(_ceil(centre + spread)))
    return lower, upper


def quantile_standard_error(sorted_values: Sequence[float], q: float) -> float:
    """SE des ``q``-Quantils aus aufsteigend sortierten Pfadwerten."""
    n = len(sorted_values)
    if n <= 1:
        return 0.0
    lower, upper = quantile_order_bounds(n, q)
    return (float(sorted_values[upper]) - float(sorted_values[lower])) / (2.0 * Z_95)


def display_step_rappen(standard_error_rappen: float) -> int:
    """Kleinste Stufe der Reihe 1-2-5 (ab CHF 1'000) mit Stufe >= 2 SE."""
    need = 2.0 * max(0.0, float(standard_error_rappen))
    scale = _LADDER_BASE_RAPPEN
    while True:
        for factor in _LADDER_FACTORS:
            step = factor * scale
            if step >= need:
                return step
        scale *= 10


def round_to_step(value_rappen, step_rappen) -> int | None:
    """Kaufmaennisch (Gleichstand vom Nullpunkt weg) auf ``step_rappen``;
    ``None`` bleibt ``None``; ohne Stufe der Wert selbst."""
    if value_rappen is None:
        return None
    value = int(value_rappen)
    step = int(step_rappen or 0)
    if step <= 1:
        return value
    sign = -1 if value < 0 else 1
    units = (abs(value) * 2 + step) // (2 * step)
    return sign * units * step


def round_amount_to_step(value_rappen, step_rappen) -> int | None:
    """mcq2 (P25): Betrag >= 0 fuer die Anzeige auf die Stufe; 0 bleibt exakt 0,
    ein positiver Betrag wird nie zu 0 (mindestens eine Stufe)."""
    if value_rappen is None:
        return None
    value = int(value_rappen)
    if value <= 0:
        return 0 if value == 0 else round_to_step(value, step_rappen)
    step = int(step_rappen or 0)
    return max(step, round_to_step(value, step)) if step > 1 else value


def scalar_display_step_bps(standard_error_bps: float) -> int:
    """mcq2 (A3): Stufe der Reihe 1-2-5 in bp (ab 1 bp) mit Stufe >= 2 SE --
    fuer VaR, CVaR, Volatilitaet und Drawdown (dieselbe Regel wie die Betraege)."""
    need = 2.0 * max(0.0, float(standard_error_bps))
    scale = 1
    while True:
        for factor in _LADDER_FACTORS:
            if factor * scale >= need:
                return factor * scale
        scale *= 10


def round_bps_to_step(value_bps, step_bps) -> int | None:
    """Kennzahl in bp auf die Stufe (kaufmaennisch, wie ``round_to_step``)."""
    return round_to_step(value_bps, step_bps)


def wilson_interval(successes: int, n: int, z: float = Z_95) -> tuple[float, float]:
    """Wilson-Score-Intervall eines Anteils (0..1)."""
    if n <= 0:
        return 0.0, 1.0
    p = successes / n
    denom = 1.0 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * _sqrt(p * (1.0 - p) / n + z * z / (4.0 * n * n)) / denom
    return max(0.0, centre - half), min(1.0, centre + half)


def probability_band_pp(n: int) -> float:
    """Halbbreite des 95-%-Bands einer Wahrscheinlichkeit in Prozentpunkten
    an der breitesten Stelle (50 %)."""
    low, high = wilson_interval(n // 2, n) if n > 0 else (0.0, 1.0)
    return (high - low) * 50.0


def probability_band_text(n: int) -> str:
    """«± 0.7» (Prozentpunkte, eine Nachkommastelle, kaufmaennisch)."""
    tenths = _floor(probability_band_pp(n) * 10.0 + 0.5)
    return f"± {tenths // 10}.{tenths % 10}"


def depletion_ambiguous_column(column: int, negative_paths_by_column: Sequence[int], n: int,
                               quantile: float = 0.5) -> int | None:
    """Regel 2: ``column`` ist die erste Spalte, in der das ``quantile``-
    Quantil unter null faellt (Darstellungsregel ``core.depletion_display``),
    also mehr als ``quantile`` der Pfade unter null liegen. Liefert die
    Nachbarspalte, von der die Simulation sie NICHT sicher unterscheidet
    (Wilson-95-%-Intervall des Anteils schliesst ``quantile`` ein), sonst
    ``None``: das Jahr ist eindeutig."""
    counts = [int(v) for v in negative_paths_by_column or ()]
    if n <= 0 or not 0 <= column < len(counts):
        return None
    if column > 0:
        _, high_before = wilson_interval(counts[column - 1], n)
        if high_before >= quantile:
            return column - 1
    low_here, _ = wilson_interval(counts[column], n)
    if low_here <= quantile and column + 1 < len(counts):
        return column + 1
    return None


def depletion_uncertain_range(column: int, negative_paths_by_column: Sequence[int], n: int,
                              quantile: float = 0.5) -> tuple[int, int]:
    """mcq2 (A1212 A5): alle Spalten, die die Simulation nicht sicher vom
    Aufbrauchjahr ``column`` unterscheidet -- beide Richtungen, beliebig weit.
    Links: Spalte ``j`` gehoert dazu, solange das Wilson-Intervall in ``j``
    ``quantile`` erreicht (das Quantil koennte schon dort unter null sein).
    Rechts: ``j + 1`` gehoert dazu, solange das Intervall in ``j`` nicht ueber
    ``quantile`` liegt (das Quantil koennte dort noch nicht unter null sein).
    Rueckgabe ``(erste, letzte)``; ``erste == letzte`` = Jahr eindeutig."""
    counts = [int(v) for v in negative_paths_by_column or ()]
    if n <= 0 or not 0 <= column < len(counts):
        return column, column
    first = column
    while first > 0 and wilson_interval(counts[first - 1], n)[1] >= quantile:
        first -= 1
    last = column
    while last + 1 < len(counts) and wilson_interval(counts[last], n)[0] <= quantile:
        last += 1
    return first, last


DEPLETION_QUANTILES = (("p50", 0.50), ("p25", 0.25), ("p10", 0.10), ("p90", 0.90))


def depletion_columns(quantile_series: dict, negative_paths_by_column: Sequence[int], n: int) -> dict:
    """Je Quantil die erste Spalte strikt unter null (mcq2, A1212 A4: auf der
    UNGERUNDETEN Reihe), die naechste nicht sicher unterscheidbare
    Nachbarspalte ``alt`` und der ganze unsichere Bereich ``first``..``last``:
    ``{"p50": {"column": c, "alt": a|None, "first": f, "last": l, "open_end": b}}``.

    mcq3 (B4): ``open_end`` = der unsichere Bereich reicht bis an das Ende der
    Simulation und schliesst dort ``quantile`` noch ein (Wilson-Untergrenze der
    letzten Spalte <= q): ob das Quantil innerhalb des Horizonts ueberhaupt
    aufgebraucht ist, ist offen -- die Anzeige nennt dann nur die belegte
    Untergrenze («nach JJJJ»), nie ein Jahr oder einen Bereich mit Ende."""
    counts = [int(v) for v in negative_paths_by_column or ()]
    out: dict = {}
    for key, q in DEPLETION_QUANTILES:
        series = quantile_series.get(key) or []
        column = next((c for c, v in enumerate(series) if v is not None and v < 0), None)
        if column is not None:
            first, last = depletion_uncertain_range(column, negative_paths_by_column, n, q)
            open_end = bool(n > 0 and counts and last == len(counts) - 1 and wilson_interval(counts[last], n)[0] <= q)
            out[key] = {"column": column, "alt": depletion_ambiguous_column(column, negative_paths_by_column, n, q),
                        "first": first, "last": last, "open_end": open_end}
    return out


def depletion_year_range(entry) -> tuple[int, int] | None:
    """(erste, letzte) Spalte eines Eintrags aus ``depletion_columns``; Altlauf
    ohne Bereich: Spalte und Nachbarspalte."""
    if not isinstance(entry, dict) or not isinstance(entry.get("column"), int):
        return None
    column = int(entry["column"])
    first, last = entry.get("first"), entry.get("last")
    if isinstance(first, int) and isinstance(last, int) and first <= column <= last:
        return first, last
    alt = entry.get("alt")
    if isinstance(alt, int) and not isinstance(alt, bool) and alt != column:
        return min(column, alt), max(column, alt)
    return column, column


def display_step(precision, scope: str, quantile_key: str, column: int) -> int:
    if not isinstance(precision, dict):
        return 0
    steps = (precision.get(f"{scope}_fan_steps_rappen") or {}).get(quantile_key) or []
    return int(steps[column]) if 0 <= column < len(steps) else 0


KPI_KEYS = tuple(f"{scope}_{name}" for scope in ("target", "current")
                 for name in ("var_95_1y_bps", "cvar_95_1y_bps", "volatility_1y_bps", "max_drawdown_p50_bps"))


def display_kpi_bps(monte_carlo, key: str) -> int | None:
    """mcq2 (A3): skalare MC-Kennzahl (VaR, CVaR, Volatilitaet, Drawdown) fuer
    die Anzeige auf ihre Stufe >= 2 SE; ohne Praezisionsblock unveraendert.
    Eine Funktion fuer Bericht und Anlagestrategie (App: mcDisplayView)."""
    mc = monte_carlo if isinstance(monte_carlo, dict) else {}
    value = mc.get(key)
    if value is None or isinstance(value, bool):
        return None
    steps = (mc.get("display_precision") or {}).get("kpi_steps_bps") or {}
    return round_to_step(int(value), int(steps.get(key) or 0))


def _series_key(key: str) -> tuple[str, str] | None:
    """``target_p50_series_rappen`` -> ``("target", "p50")``; sonst None."""
    suffix = "_series_rappen"
    if not key.endswith(suffix):
        return None
    head = key[: -len(suffix)]
    for scope in _SERIES_SCOPES:
        quantile = head[len(scope) + 1:]
        if head.startswith(scope + "_p") and quantile[1:].isdigit() and len(quantile) > 1:
            return scope, quantile
    return None


def display_series(monte_carlo, key: str) -> list[int]:
    """Faecher-Reihe ``key`` (z. B. ``target_p50_series_rappen``) gerundet fuer
    die Anzeige; ohne Praezisionsblock (Altlauf) unveraendert."""
    mc = monte_carlo if isinstance(monte_carlo, dict) else {}
    values = [int(v or 0) for v in (mc.get(key) or [])]
    parsed = _series_key(key)
    if parsed is None:
        return values
    scope, quantile_key = parsed
    precision = mc.get("display_precision")
    return [round_to_step(v, display_step(precision, scope, quantile_key, c)) for c, v in enumerate(values)]
