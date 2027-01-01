"""H-314 W4-2: relative Backtest-Kennzahlen, Jahresrenditetabelle, Standardfenster.

Reines Blatt (nur Standardbibliothek): eine Rechenstelle fuer Tracking Error,
Information Ratio und Differenz der CAGR (API, App und PDF lesen das Ergebnis,
keiner rechnet nach). ``services.backtest_strategy`` exportiert die Funktionen
unter denselben Namen (Andockstelle der Spezifikation) und ruft sie auf, wenn
Strategie- und Benchmark-Pfad vorliegen. Eigenes Blatt statt neuer Modulkante
des Backtest-Service (Architektur-Ratsche).

Konventionen (H-314 W4-2 §2):
* aktive Rendite je Periode a_t = r_S,t - r_B,t aus den exakten Renditen (bp,
  Gleitkomma); gerundet wird nur die Ausgabe (``int(round(.))``);
* Tracking Error TE = s(a) * sqrt(P) mit der Stichproben-Standardabweichung
  (n - 1) und P = 1 (Jahreswerte) bzw. 252 (Tageswerte);
* Information Ratio IR = mean(a) * P / TE = mean(a) / s(a) * sqrt(P) -- dieselbe
  Konvention wie die Sharpe-Ratio (arithmetisches Mittel der Periodenwerte);
* Differenz CAGR = CAGR_S - CAGR_B als einfache Differenz der exakten Werte.
"""
from __future__ import annotations

from typing import Any, Sequence

REASON_RELATIVE_NOT_MEASURABLE = "BACKTEST_RELATIVE_NOT_MEASURABLE"
REASON_TE_ZERO = "BACKTEST_TE_ZERO"
#: H-324 P2-6: TE unter 0.005 bp p.a. gilt als 0 (Gleitkommarauschen, z. B.
#: konstante aktive Rendite) -- sonst entstuende eine riesige IR aus Rauschen.
TE_ZERO_TOLERANCE_BPS = 0.005
REASON_ROLLING_WINDOW_SHORT = "BACKTEST_ROLLING_WINDOW_SHORT"
# H-340 C-H340-04: genug volle Jahre, aber nicht zusammenhaengend bis zum Ende.
REASON_ROLLING_WINDOW_GAP = "BACKTEST_ROLLING_WINDOW_GAP"
# Unter so vielen Jahreswerten sind TE und IR statistisch unsicher (W4-2 §11).
FEW_YEARS_THRESHOLD = 10
ROLLING_WINDOWS = (("rolling_5", 5), ("rolling_10", 10))
WINDOW_KEYS = ("standard", "rolling_5", "rolling_10")


def _cagr(returns_bps: Sequence[float], years: float) -> float | None:
    growth = 1.0
    for r in returns_bps:
        growth *= 1.0 + float(r) / 10_000.0
    if years <= 0:
        return None
    if growth <= 0:
        return -1.0
    return growth ** (1.0 / years) - 1.0


def compute_relative_metrics(
    strategy_returns_exact: Sequence[float],
    benchmark_returns_exact: Sequence[float],
    periods_per_year: int,
    *,
    span_years: float | None = None,
) -> dict[str, Any]:
    """Relative Kennzahlen zweier gleich langer Renditereihen derselben Perioden
    (bp, exakt). ``span_years``: Laufzeit in Jahren fuer die CAGR (Tageswerte:
    exakter Datumsabstand); ohne Angabe n / P.

    Ergebnis: ``periods``, ``active_mean_bps`` (exakt, mean(a) * P),
    ``te_bps``, ``ir_x100``, ``cagr_diff_bps`` (ganzzahlig gerundet) sowie
    ``reason_code`` (None = messbar) und ``ir_status`` (None oder
    ``{"reason_code": ...}``: Information Ratio nicht definiert)."""
    if len(strategy_returns_exact) != len(benchmark_returns_exact):
        raise ValueError("Strategie und Benchmark brauchen dieselben Perioden.")
    n = len(strategy_returns_exact)
    p = int(periods_per_year)
    out: dict[str, Any] = {
        "periods": n, "periods_per_year": p, "active_mean_bps": None, "te_bps": None,
        "ir_x100": None, "cagr_diff_bps": None, "reason_code": None, "ir_status": None,
    }
    if n < 2:
        out["reason_code"] = REASON_RELATIVE_NOT_MEASURABLE
        out["ir_status"] = {"reason_code": REASON_RELATIVE_NOT_MEASURABLE}
        return out
    active = [float(s) - float(b) for s, b in zip(strategy_returns_exact, benchmark_returns_exact)]
    mean = sum(active) / n
    # Quadratwurzel als ``** 0.5`` (Blatt ohne ``math``, Architektur-Ratsche).
    sd = (sum((x - mean) ** 2 for x in active) / (n - 1)) ** 0.5
    te = sd * p ** 0.5
    out["active_mean_bps"] = mean * p
    out["te_bps"] = int(round(te))
    if te < TE_ZERO_TOLERANCE_BPS:
        out["te_bps"] = 0
        out["ir_status"] = {"reason_code": REASON_TE_ZERO}
    else:
        out["ir_x100"] = int(round(mean * p / te * 100))
    years = float(span_years) if span_years is not None else n / p
    cagr_s = _cagr(strategy_returns_exact, years)
    cagr_b = _cagr(benchmark_returns_exact, years)
    if cagr_s is not None and cagr_b is not None:
        out["cagr_diff_bps"] = int(round((cagr_s - cagr_b) * 10_000))
        out["cagr_strategy_bps"] = int(round(cagr_s * 10_000))
        out["cagr_benchmark_bps"] = int(round(cagr_b * 10_000))
    return out


def last_contiguous_block(years: Sequence[int]) -> list[int]:
    """H-340 C-H340-04: letzter lueckenloser Block voller Jahre (bis zum letzten)."""
    ordered = sorted(set(int(y) for y in years))
    block: list[int] = []
    for year in reversed(ordered):
        if block and year != block[0] - 1:
            break
        block.insert(0, year)
    return block


def standard_windows(common_years: Sequence[int]) -> dict[str, Any]:
    """Feste Fenster (W4-2 §2, E-9). ``standard`` = Spanne der gemeinsamen vollen
    Kalenderjahre (Werte: ganze Laufzeit); ``gap_years`` nennt die fehlenden Jahre
    darin. Die letzten 5 und 10 Jahre stammen NUR aus dem letzten lueckenlosen
    Block (H-340 C-H340-04); reicht er nicht, ist das Rollfenster ``None`` mit
    Grund (zu kurz bzw. Luecke)."""
    years = sorted(set(int(y) for y in common_years))
    block = last_contiguous_block(years)
    out: dict[str, Any] = {"full_years": len(years), "standard": None, "rolling_5": None,
                           "rolling_10": None, "status": {}, "gap_years": [],
                           "contiguous": (block[0], block[-1]) if block else None}
    if years:
        out["standard"] = (years[0], years[-1])
        out["gap_years"] = sorted(set(range(years[0], years[-1] + 1)) - set(years))
    for key, length in ROLLING_WINDOWS:  # ohne volles Jahr: jedes Rollfenster mit Grund
        if len(block) >= length:
            out[key] = (block[-length], block[-1])
        elif len(years) >= length:
            out["status"][key] = {"reason_code": REASON_ROLLING_WINDOW_GAP, "full_years": len(years),
                                  "contiguous_years": len(block), "block": (block[0], block[-1]),
                                  "gap_years": list(out["gap_years"]), "required_years": length}
        else:
            out["status"][key] = {"reason_code": REASON_ROLLING_WINDOW_SHORT, "full_years": len(years),
                                  "required_years": length}
    return out


def annual_return_table(
    years: Sequence[int],
    strategy_gross: Sequence[float],
    strategy_net: Sequence[float],
    benchmark_gross: Sequence[float] | None,
    benchmark_net: Sequence[float] | None,
) -> dict[str, Any]:
    """Jahresrenditen je vollem Kalenderjahr (bp, aus exakten Werten gerundet)
    und Differenz a_t = r_S - r_B aus den exakten Werten. ``rounding_note``:
    in mindestens einer Zeile weicht die gerundete Differenz um 1 bp von der
    Differenz der gerundeten Werte ab (Fussnote, Regel H-314 §0)."""
    rows = []
    note = False
    for i, year in enumerate(years):
        row: dict[str, Any] = {"year": int(year),
                               "strategy_gross_bps": int(round(strategy_gross[i])),
                               "strategy_net_bps": int(round(strategy_net[i]))}
        if benchmark_gross is not None and benchmark_net is not None:
            row["benchmark_gross_bps"] = int(round(benchmark_gross[i]))
            row["benchmark_net_bps"] = int(round(benchmark_net[i]))
            for basis, s, b in (("gross", strategy_gross[i], benchmark_gross[i]),
                                ("net", strategy_net[i], benchmark_net[i])):
                diff = int(round(float(s) - float(b)))
                row[f"active_{basis}_bps"] = diff
                if diff != int(round(float(s))) - int(round(float(b))):
                    note = True
        rows.append(row)
    return {"rows": rows, "rounding_note": note}
