"""H-314 W4-3: Kostenwirkung ueber die Zeit (Renditeminderung), ex ante.

Reines Blatt (nur Standardbibliothek): EINE Rechenstelle fuer die Tabelle
«Wirkung der Kosten über die Zeit» des Kostenausweises (API, App, PDF und
Reporting lesen ``cost_impact_over_time``, keiner rechnet nach).

Formeln (H-314 W4-3 §2), deterministisch, ohne Ein- und Auszahlungen:
* N_0 = V_0; G_T = V_0 * (1 + mu)^T (brutto, ohne Kosten)
* Jahr 1: Kosten_1 = K_einmalig + F_MWST(V_0) + TER * V_0 (+ Transaktions-
  kosten * V_0) -- genau die «Gesamtkosten im ersten Jahr» des Ausweises
  (``first_year_rappen``, eine Quelle: der Aufrufer uebergibt das Total der
  Kostenzeilen, sonst wird es hier aus denselben Saetzen gerechnet)
* ab Jahr 2: Kosten_t = F_MWST(N_t) + TER * N_t (+ Transaktionskosten * N_t)
* N_{t+1} = (N_t - Kosten_t) * (1 + mu) -- Abzug zu Jahresbeginn
  (``FORECAST_COST_DEDUCTION_RULE``, wie die Prognose)
* Differenz G_T - N_T («inkl. entgangener Rendite»), bezahlte Kosten
  sum_t Kosten_t, Renditeminderung RIY_T = (G_T/V_0)^(1/T) - (N_T/V_0)^(1/T)

Bei konstantem Satz c (ohne einmalige Kosten und ohne Staffel) gilt
RIY = c * (1 + mu): die Renditeminderung ist groesser als der Kostensatz, weil
die Kosten zu Jahresbeginn anfallen und die Rendite darauf entgeht. Mit
Staffel oder Mindestgebuehr gilt das nicht (der Satz sinkt mit dem Vermoegen).

Die Jahresgebuehr F_MWST(B) kommt als Funktion vom Aufrufer
(``core.fee_schedule.annual_fee_float`` mit Vereinbarung und MWST): ein Blatt
importiert kein anderes Projektmodul (Architektur-Ratsche), die Formel steht
nur dort. Die MWST gilt nur auf die Dienstleistung, nie auf die TER.
"""
from __future__ import annotations

from typing import Any, Callable, Iterable

COST_IMPACT_VERSION = "cost_impact_over_time_v1"
REASON_RETURN_ASSUMPTION_MISSING = "COST_IMPACT_RETURN_ASSUMPTION_MISSING"
REASON_TER_INCOMPLETE = "COST_IMPACT_TER_INCOMPLETE"
STANDARD_HORIZONS = (1, 5, 10)


#: Lieferant der Eingaben (µ, Horizont, Freigabe der CMA) je Lauf, registriert
#: von ``services.portfolio_engine_payload`` (dort liegen CMA- und Horizont-
#: Quelle der Prognose). Der Kostenausweis liest nur hierueber -- keine Kante
#: Kostenausweis -> Engine. Ohne Registrierung: keine Renditeannahme.
_INPUTS_PROVIDER: list = []
NO_INPUTS = {"mu_bps": None, "horizon_years": None, "ic_released": True}


def register_inputs_provider(provider: Callable[..., dict]) -> None:
    _INPUTS_PROVIDER[:] = [provider]


def run_inputs(*args: Any) -> dict[str, Any]:
    """``provider(db, mandate, run, target_allocation)`` oder ``NO_INPUTS``."""
    if not _INPUTS_PROVIDER:
        return dict(NO_INPUTS)
    return _INPUTS_PROVIDER[0](*args)


def _rappen(value: float) -> int:
    """Kaufmaennisch auf Rappen (halbe Rappen weg von null)."""
    return int(value + 0.5) if value >= 0 else -int(-value + 0.5)


def horizons_with(horizon_years: Any) -> list[int]:
    """{1, 5, 10, Anlagehorizont}, aufsteigend ohne Doppel."""
    out = set(STANDARD_HORIZONS)
    if isinstance(horizon_years, int) and not isinstance(horizon_years, bool) and horizon_years >= 1:
        out.add(int(horizon_years))
    return sorted(out)


def cost_impact_table(
    v0_rappen: int,
    one_time_rappen: int,
    mu_bps: int | None,
    annual_fee: Callable[[float], float],
    ter_bps: int,
    transaction_bps: int | None,
    horizons: Iterable[int],
    first_year_rappen: int | None = None,
) -> dict[str, Any]:
    """Tabelle je Horizont T: ``gross_rappen`` (G_T), ``net_rappen`` (N_T),
    ``difference_rappen`` (G_T - N_T), ``paid_costs_rappen`` (sum Kosten_t),
    ``riy_bps_x100`` (Renditeminderung in Hundertstel-bp).

    Ohne ``mu_bps`` nur Jahr 1 mit den bezahlten Kosten (sie haengen nicht von
    der Rendite ab); Grund ``COST_IMPACT_RETURN_ASSUMPTION_MISSING``."""
    v0 = float(v0_rappen)
    horizons = sorted({int(t) for t in horizons if int(t) >= 1})
    rows: list[dict[str, Any]] = []
    out: dict[str, Any] = {
        "version": COST_IMPACT_VERSION,
        "v0_rappen": int(v0_rappen),
        "one_time_rappen": int(one_time_rappen),
        "mu_bps": mu_bps,
        "ter_bps": int(ter_bps),
        "transaction_cost_bps": transaction_bps,
        "transaction_costs_recorded": transaction_bps is not None,
        "reason_code": None,
        "rows": rows,
    }
    if v0 <= 0 or not horizons:
        return out
    linear = (int(ter_bps) + int(transaction_bps or 0)) / 10_000.0

    def year_cost(n: float) -> float:
        return annual_fee(n) + linear * n

    first_year = (float(first_year_rappen) if first_year_rappen is not None
                  else float(one_time_rappen) + year_cost(v0))
    if mu_bps is None:
        out["reason_code"] = REASON_RETURN_ASSUMPTION_MISSING
        rows.append({"years": 1, "gross_rappen": None, "net_rappen": None, "difference_rappen": None,
                     "paid_costs_rappen": _rappen(first_year), "riy_bps_x100": None})
        return out
    growth = 1.0 + int(mu_bps) / 10_000.0
    n = v0
    paid = 0.0
    last = horizons[-1]
    wanted = set(horizons)
    for t in range(1, last + 1):
        cost = first_year if t == 1 else year_cost(n)
        paid += cost
        n = (n - cost) * growth
        if t in wanted:
            g = v0 * growth ** t
            riy = (g / v0) ** (1.0 / t) - (max(n, 0.0) / v0) ** (1.0 / t)
            rows.append({"years": t, "gross_rappen": _rappen(g), "net_rappen": _rappen(n),
                         "difference_rappen": _rappen(g - n), "paid_costs_rappen": _rappen(paid),
                         "riy_bps_x100": _rappen(riy * 1_000_000)})
    return out


__all__ = [
    "COST_IMPACT_VERSION",
    "REASON_RETURN_ASSUMPTION_MISSING",
    "REASON_TER_INCOMPLETE",
    "STANDARD_HORIZONS",
    "cost_impact_table",
    "horizons_with",
    "register_inputs_provider",
    "run_inputs",
]
