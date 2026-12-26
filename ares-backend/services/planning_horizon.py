"""Lebensende-Jahr fuer Projektionshorizonte (Kunden-Router).

H-299 (Owner-Frage Q7, 21.12.2026): hier stand bis jetzt ein zweites,
flaches Modell -- Geburtsjahr + 83 (Herr) bzw. + 85 (sonst), ohne Bezug zum
heutigen Alter. Ein 82-jaehriger Kunde bekam damit 1 Jahr Restlaufzeit, ein
90-jaehriger gar keine; die Engine (Monte Carlo, Solver, Bericht) rechnete
gleichzeitig mit der BFS-Sterbetafel. Diese Datei rechnet nicht mehr selbst,
sondern delegiert an die eine Quelle
``services.mortality.horizon.planning_life_expectancy_year``.
"""

from __future__ import annotations

from typing import Any

from services.mortality.horizon import (
    LifeExpectancyUnavailableError,
    planning_horizon_basis,
    planning_life_expectancy_year,
)

__all__ = ["LifeExpectancyUnavailableError", "life_expectancy_year_for", "life_expectancy_basis_for"]


def life_expectancy_year_for(client: Any = None, mandate: Any = None) -> int | None:
    """Lebensende-Kalenderjahr des Haushalts (siehe planning_life_expectancy_year).

    Wirft LifeExpectancyUnavailableError, wenn eine Person erfasst ist, aber
    keine Sterbetafel anwendbar ist; None, wenn kein Geburtsjahr vorliegt.
    """
    return planning_life_expectancy_year(mandate, client=client)


def life_expectancy_basis_for(client: Any = None, mandate: Any = None) -> dict | None:
    """H300-03: versionierter Horizontdatensatz (siehe planning_horizon_basis)."""
    return planning_horizon_basis(mandate, client=client)
