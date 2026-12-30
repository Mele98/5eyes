"""Sprint U-96 (2026-06-05): Erweiterte Risikokennzahlen Sortino/Calmar/Information-Ratio.

Pure-Math-Modul ohne DB-/Modell-Abhaengigkeiten. Wird vom portfolio_engine
in den existierenden Metrics-Block eingebettet. Saemtliche Kennzahlen sind
**forward-looking** und basieren auf CMA-Erwartungswerten — *nicht* auf
realisierten Historien (es gibt nicht genuegend Performance-Daten in der
Beratungs-Software).

Konventionen (uebernommen aus portfolio_engine):
  - Alle Inputs/Outputs in **bps** (1 bp = 0.01%)
  - Ratios werden mit Faktor 100 skaliert (sharpe_ratio_x100, sortino_x100, ...)
    weil das Aggregator-Schema Integer-Felder benoetigt
  - Bei nicht berechenbaren Werten (Division durch 0, ungueltige Inputs)
    -> 0 zurueck (Aggregator zeigt dann "—")

Doku der mathematischen Annahmen:
  - **Sortino**: nutzt Downside-Deviation. Bei Normalverteilungs-Annahme
    ist downside_vol ≈ vol / sqrt(2). Wir nehmen diese konservative
    Approximation (Berater sieht "ungefähr halb so volatil wie Sharpe-Vol").
  - **Calmar**: jaehrliche Rendite / erwarteter Max-Drawdown. Wenn
    expected_max_drawdown nicht uebergeben wird, schaetzen wir es
    konservativ als 2*vol (Brownian-Motion-Bound fuer 10-Jahr-Horizont
    bei 95% Wahrscheinlichkeit).
  - **Information-Ratio**: (portfolio_return - benchmark_return) /
    tracking_error_vol. Wenn kein Benchmark uebergeben wird, verwenden
    wir die Risk-Free-Rate als degenerierten Benchmark (-> aequivalent
    zu Sharpe, aber expliziter Naming).

Kontrollrunde 2026-09-21 (Risk-Metrics-KPI-Audit)
--------------------------------------------------
Zwei Korrekturen:
  - Rundung: `int(round(x*100))` liess jeden ECHT berechneten Ratio-Wert
    in (-0.5, 0.5) x100-Einheiten auf dieselbe 0-Sentinel kollabieren,
    die dieses Modul fuer "nicht berechenbar" reserviert (Docstring oben)
    -- der Aggregator zeigt dann faelschlich "—" statt eines echten,
    kleinen Werts. Betrifft gerade konservative/Sicherheits-Profile
    (net_return_bps ≈ risk_free_bps). Neuer Helper _round_ratio_x100
    unterscheidet "exakt 0.0" (bleibt 0) von "echt ungleich 0, rundet
    aber auf 0" (wird auf +-1 aufgerundet).
  - Calmar-Drawdown-Schaetzung: die Brownian-Bound-Formel fuer
    horizon_years >= 2 UND die flache 2x-Heuristik fuer horizon_years < 2
    trafen sich nicht am Rand -- bei horizon_years=2 lieferte die Formel
    einen KLEINEREN Wert als die 1-Jahr-Heuristik, wodurch der geschaetzte
    Drawdown beim Uebergang 1->2 Jahre sank statt zu steigen (widerspricht
    der eigenen Modell-Praemisse: laengerer Horizont = mehr Raum fuer eine
    Brownsche Bewegung zum Wandern = nie kleinerer erwarteter Drawdown).
    Fix: horizon_years wird vor der Formel auf mindestens 2 geklemmt --
    dieselbe, bereits etablierte Formel liefert dann durchgehend monoton
    wachsende Werte, ohne eine zweite, abweichende Heuristik zu erfinden.
"""
from __future__ import annotations

import math


# Faktor fuer Downside-Vol-Approximation unter Normalverteilung:
# downside_vol ≈ vol / sqrt(2)
_GAUSSIAN_DOWNSIDE_FACTOR = 1.0 / math.sqrt(2.0)


def _round_ratio_x100(value: float) -> int:
    """Rundet einen x100-skalierten Ratio-Wert, ohne einen ECHTEN (ungleich
    0) Wert auf die "nicht berechenbar"-Sentinel 0 kollabieren zu lassen.
    0 bedeutet in diesem Modul ausschliesslich "nicht berechenbar" (siehe
    Divisions-Guards in den drei compute_*-Funktionen), nie "berechnet,
    aber sehr klein". Ein echter Wert in (-0.5, 0.5) wird auf +-1 (kleinste
    von 0 unterscheidbare Groesse) aufgerundet; exakt 0.0 bleibt 0."""
    if value == 0:
        return 0
    rounded = int(round(value))
    if rounded == 0:
        return 1 if value > 0 else -1
    return rounded


def compute_sortino_ratio_x100(
    return_bps: int,
    vol_bps: int,
    risk_free_bps: int,
    *,
    downside_factor: float = _GAUSSIAN_DOWNSIDE_FACTOR,
) -> int:
    """Sortino-Ratio unter Normalverteilungs-Annahme.

    sortino = (return - risk_free) / downside_vol
    downside_vol ≈ vol * downside_factor (default 1/sqrt(2))

    Args:
        return_bps: Netto-Rendite in bps
        vol_bps: Gesamt-Volatilitaet in bps
        risk_free_bps: Risk-Free-Rate (typisch CMA.liquidity_return_bps)
        downside_factor: Konfigurierbarer Faktor fuer downside_vol/vol.
            Default 1/sqrt(2) ≈ 0.7071 (Gaussian).

    Returns:
        Sortino * 100 als Integer. 0 wenn nicht berechenbar.
    """
    if vol_bps <= 0:
        return 0
    if downside_factor <= 0:
        return 0
    downside_vol = vol_bps * downside_factor
    if downside_vol <= 0:
        return 0
    return _round_ratio_x100(((return_bps - risk_free_bps) / downside_vol) * 100)


def compute_calmar_ratio_x100(
    annual_return_bps: int,
    expected_max_drawdown_bps: int | None,
    *,
    vol_bps: int | None = None,
    horizon_years: int = 10,
) -> int:
    """Calmar-Ratio = jaehrliche Rendite / Max-Drawdown.

    Wenn expected_max_drawdown_bps None ist und vol_bps gegeben, schaetzen
    wir den Drawdown via Brownian-Motion-Bound:
        max_dd_bps ≈ 2 * vol_bps * sqrt(ln(horizon_years)/2)
    (konservativer 95%-Bound fuer 10-Jahr-Horizont ergibt ~2*vol).

    Args:
        annual_return_bps: jaehrliche Rendite in bps (typisch net_return_bps)
        expected_max_drawdown_bps: erwarteter Max-DD in bps; bei None wird
            via vol_bps geschaetzt
        vol_bps: Vola fuer Drawdown-Schaetzung (nur wenn dd None)
        horizon_years: fuer Drawdown-Schaetzung (default 10)

    Returns:
        Calmar * 100 als Integer. 0 wenn nicht berechenbar.
    """
    dd = expected_max_drawdown_bps
    if dd is None:
        if vol_bps is None or vol_bps <= 0:
            return 0
        # horizon_years < 2 auf 2 geklemmt (siehe Modul-Docstring Kontrollrunde
        # 2026-09-21): vermeidet den Bruch der Monotonie am Rand, ohne eine
        # zweite, abweichende Drawdown-Heuristik einzufuehren.
        effective_horizon = max(horizon_years, 2)
        dd = int(round(2 * vol_bps * math.sqrt(math.log(effective_horizon) / 2)))
    if dd <= 0:
        return 0
    return _round_ratio_x100((annual_return_bps / dd) * 100)


def compute_information_ratio_x100(
    portfolio_return_bps: int,
    benchmark_return_bps: int,
    tracking_error_vol_bps: int,
) -> int:
    """Information-Ratio = (Portfolio - Benchmark) / Tracking-Error.

    Args:
        portfolio_return_bps: Rendite des Portfolios
        benchmark_return_bps: Rendite des Benchmarks (z.B. risk_free fuer
            Sharpe-aequivalent oder default-SAA)
        tracking_error_vol_bps: Volatilitaet der Excess-Returns (Portfolio - Benchmark)

    Returns:
        Information-Ratio * 100 als Integer. 0 wenn nicht berechenbar.
    """
    if tracking_error_vol_bps <= 0:
        return 0
    excess = portfolio_return_bps - benchmark_return_bps
    return _round_ratio_x100((excess / tracking_error_vol_bps) * 100)


# H-311 WM-18: «nicht messbar» mit Grund statt einer 0, die wie ein Wert
# aussieht. Die Einzelfunktionen oben behalten ihre 0-Sentinel (reine
# Rechenhelfer); der konsolidierte Block, der in die Kennzahlen geht, liefert
# None und nennt den Grund.
REASON_NO_VOLATILITY = (
    "Keine Volatilität: ein Abwärtsrisiko ist nicht messbar."
)
REASON_NO_DRAWDOWN = (
    "Kein Maximalverlust bestimmbar: die Calmar-Ratio ist nicht messbar."
)
REASON_NO_BENCHMARK = (
    "Kein Benchmark und kein Tracking Error vorhanden: die Information Ratio "
    "ist nicht messbar."
)


def compute_extended_risk_metrics(
    *,
    return_bps: int,
    vol_bps: int,
    risk_free_bps: int,
    expected_max_drawdown_bps: int | None = None,
    benchmark_return_bps: int | None = None,
    tracking_error_vol_bps: int | None = None,
    horizon_years: int = 10,
) -> dict[str, object]:
    """Konsolidierte Berechnung der 3 erweiterten KPIs in einem Aufruf.

    - Sortino: Normalverteilungs-Approximation (siehe oben); ohne Volatilitaet
      None.
    - Calmar: max_drawdown nicht gegeben -> Brownian-Bound-Schaetzung; ohne
      bestimmbaren Drawdown None.
    - Information Ratio: nur mit Benchmark UND Tracking Error. Frueher fiel
      sie ohne beides auf risk_free/vol zurueck und war damit die Sharpe-Ratio
      unter anderem Namen -- jetzt None (H-311 WM-18).

    ``extended_risk_metrics_reasons``: Grund je nicht messbarer Kennzahl.
    """
    reasons: dict[str, str] = {}
    sortino_x100: int | None = None
    if vol_bps > 0:
        sortino_x100 = compute_sortino_ratio_x100(return_bps, vol_bps, risk_free_bps)
    else:
        reasons["sortino_ratio_x100"] = REASON_NO_VOLATILITY
    calmar_x100: int | None = None
    dd_known = (
        expected_max_drawdown_bps > 0 if expected_max_drawdown_bps is not None
        else (vol_bps or 0) > 0
    )
    if dd_known:
        calmar_x100 = compute_calmar_ratio_x100(
            return_bps, expected_max_drawdown_bps,
            vol_bps=vol_bps, horizon_years=horizon_years,
        )
    else:
        reasons["calmar_ratio_x100"] = REASON_NO_DRAWDOWN
    information_x100: int | None = None
    if (
        benchmark_return_bps is not None
        and tracking_error_vol_bps is not None
        and tracking_error_vol_bps > 0
    ):
        information_x100 = compute_information_ratio_x100(
            return_bps, benchmark_return_bps, tracking_error_vol_bps,
        )
    else:
        reasons["information_ratio_x100"] = REASON_NO_BENCHMARK
    return {
        "sortino_ratio_x100": sortino_x100,
        "calmar_ratio_x100": calmar_x100,
        "information_ratio_x100": information_x100,
        "extended_risk_metrics_reasons": reasons,
    }
