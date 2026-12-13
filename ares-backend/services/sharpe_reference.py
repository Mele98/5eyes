"""K-25a: risikofreier Referenzsatz der Sharpe-Ratio aus der wirksamen CMA.

Die Sharpe-Ratio rechnete an drei Stellen mit festen 80 bps (Projektion in der
App, Anlagestrategie-PDF, Rueckfall im Backtest). Der risikofreie Satz ist aber
eine Kapitalmarktannahme: massgebend ist die Liquiditaets-/Geldmarktrendite
``liquidity_return_bps`` derselben CMA-Zeile, mit der die Engine die Anlageklasse
Liquiditaet rechnet (Jurisdiktion des Mandats, Gueltigkeitsfenster,
Firmen-Override). Es gibt keinen Ersatzwert: fehlt die CMA oder der Wert, wird
keine Sharpe-Ratio ausgewiesen und der Grund genannt.

Die reine Ableitung aus einer CMA-Zeile liegt in ``services.return_moments``
(von der Simulation ohne neuen Import nutzbar); hier die Aufloesung je Mandat.
"""
from __future__ import annotations

from typing import Any

from services.jurisdiction.resolve import (
    resolve_effective_cma_or_none,
    resolve_mandate_jurisdiction,
)
from services.return_moments import (  # noqa: F401  (Re-Export)
    REASON_NO_CMA,
    REASON_NO_VALUE,
    REASON_NOT_IN_RUN,
    RISK_FREE_CMA_FIELD,
    risk_free_reference_from_cma,
    sharpe_ratio,
)


def resolve_risk_free_reference(db: Any, mandate: Any = None) -> dict:
    """Wirksame CMA des Mandats ueber denselben Resolver wie die Engine."""
    jurisdiction = resolve_mandate_jurisdiction(mandate) if mandate is not None else None
    cma = resolve_effective_cma_or_none(db, jurisdiction, getattr(mandate, "tenant_id", None))
    return risk_free_reference_from_cma(cma)
