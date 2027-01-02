"""C-H378-01 (Codex H-378, P1): EINE Regel fuer den IST-Projektionshorizont.

Befund: Ohne Lebensende (kein Geburtsdatum) zaehlte die Cashflow-Projektion den
Beginn einer unbefristeten Rente (AHV ab 2033) als «letztes Cashflow-Ende» und
endete 2033, waehrend die Allokation mit demselben Mandat bis Ende 2041 rechnete
(Anlagehorizont des Risikoprofils). Die App fuellte die fehlenden Jahre mit dem
heutigen Saldo (-62'400 statt -38'400 ab 2034).

Regel (Projektregel «IST-Horizont bis Lebensende bzw. letzter Cashflow, nicht
das Pensionsalter», ergaenzt um den Prognosehorizont der Allokation):

    Ende = spaetestes Jahr aus
      - Prognosehorizont der Allokation fuer das Mandat
        (``_simulation_horizon_derivation``: max(10, Risikoprofil, letztes
        datiertes Ziel, Lebenserwartung) -- dieselbe Funktion wie die Engine),
      - Ende jedes befristeten Cashflows (valid_until, inklusiv) bzw. Datum
        eines einmaligen, Beginn jedes Cashflows,
      - ``client.investment_horizon_end``,
      - Lebensende-Jahr (BFS-Sterbetafel bzw. Berater-Vorgabe).

Ein unbefristeter wiederkehrender Cashflow endet nie an seinem Beginn. Ist
ausser ihm keine Horizontquelle bekannt (kein Mandat, kein Lebensende, kein
Horizont-Ende), gilt der Standardhorizont ``default_years``. Damit deckt die
Cashflow-Tabelle (und die App-Kurve, die sie liest) immer mindestens die Jahre
der Allokation ab; die Jahreswerte stammen aus derselben Zeitachse.
"""

from __future__ import annotations

from models.wealth import Goal
from services.cashflow_timeline import _is_one_off_flow
from services.goal_revision_decision import included_goals_with_revisions
# Eine Horizontquelle fuer den Kunden-Router: Lebensende (BFS/Vorgabe) ueber
# services.planning_horizon, hier mitgefuehrt (kein zweiter Importweg).
from services.planning_horizon import LifeExpectancyUnavailableError, life_expectancy_basis_for
from services.portfolio_engine import _strictly_active_rows
from services.portfolio_engine_mc_simulation import _simulation_horizon_derivation

__all__ = ["LifeExpectancyUnavailableError", "allocation_horizon_years", "ist_projection_horizon_years",
           "life_expectancy_basis_for"]

DEFAULT_IST_HORIZON_YEARS = 40
MAX_IST_HORIZON_YEARS = 60


def _year(value) -> int | None:
    text = str(value or "").strip()
    if len(text) < 4:
        return None
    try:
        return int(text[:4])
    except ValueError:
        return None


def allocation_horizon_years(db, mandate) -> int | None:
    """Prognosehorizont der Allokation fuer ``mandate`` (Jahre ab Stichtagsjahr).

    Dieselben Ziele wie ``_load_allocation_inputs`` (aktiv, einbezogen, mit
    Revisionen) und dieselbe Herleitung. ``None`` ohne Mandat. Ein Ziel mit
    ungueltigem Aktiv-Flag sperrt wie in der Engine (ValueError)."""
    if mandate is None:
        return None
    rows = db.query(Goal).filter(
        Goal.mandate_id == mandate.id, Goal.deleted_at.is_(None),
    ).order_by(Goal.rank.asc()).all()
    goals = included_goals_with_revisions(db, _strictly_active_rows(rows, label="Ziel"))
    return int(_simulation_horizon_derivation(goals, mandate)["years"])


def ist_projection_horizon_years(
    *, client, cashflows, life_year: int | None, allocation_years: int | None, start_year: int,
    default_years: int = DEFAULT_IST_HORIZON_YEARS, cap: int = MAX_IST_HORIZON_YEARS,
) -> int:
    """Anzahl Kalenderjahre ab ``start_year`` (dem Startjahr der Projektion,
    inklusive), siehe Modul-Docstring."""
    today_year = int(start_year)
    ends: list[int] = []
    open_ended = False
    for cf in cashflows or []:
        until = _year(getattr(cf, "valid_until", None))
        start = _year(getattr(cf, "valid_from", None))
        if until:
            ends.append(until)
        if start:
            ends.append(start)
        if not until and not _is_one_off_flow(getattr(cf, "frequency", None), getattr(cf, "nature", None)):
            open_ended = True
    horizon_end = _year(getattr(client, "investment_horizon_end", None))
    if horizon_end:
        ends.append(horizon_end)
    if life_year:
        ends.append(int(life_year))
    if allocation_years:
        ends.append(today_year + int(allocation_years) - 1)
    if open_ended and not (life_year or horizon_end or allocation_years):
        ends.append(today_year + int(default_years) - 1)
    plausible = [y for y in ends if y > today_year]
    if plausible:
        return max(1, min(cap, max(plausible) - today_year + 1))
    return default_years
