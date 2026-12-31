"""PK-17 (H-323 B3 / H-361): Mindestscore fuer Vermoegensverwaltungsmandate als
Firmeneinstellung -- die eine Regel (reines Blatt, nur Standardbibliothek).

LB-A sperrt unter einem Score von 26 % jede Optimierung und jedes VV-Mandat
(TG S. 8). Ares kannte bisher nur die Kapitalschutz-Loesung: Score 0 ergibt
Bucket 1 (``services/risk_assessment_semantics.py``), die Firma konnte keine
Schwelle setzen. Mit dieser Regel waehlt die Firma:

* ``tenants.min_risk_score_for_mandate_bps`` = NULL (Standard): keine Schwelle,
  heutiges Verhalten (Kapitalschutz), bitgleich.
* ein Wert in Basispunkten der Score-Skala 0..100 (2600 = Score 26 auf der Skala 0..100):
  ein Vermoegensverwaltungsmandat mit wirksamem Score darunter wird typisiert
  abgelehnt (409, ``RISK_SCORE_BELOW_FIRM_MINIMUM``,
  ``services.risk_assessment_semantics.assert_minimum_risk_score_for_assessment``).
  Eine Anlageberatung bleibt moeglich (Owner-Entscheid in H-323).

Vergleich exakt ganzzahlig: ``100 * score_x10 < schwelle_bps`` (keine
Rundung, kein Gleitkomma). Die Schwelle wird ueber ``mandate.tenant`` gelesen
(keine eigene Query, wie der Planungsstandard der Lebensdauer, W4-4).
"""
from __future__ import annotations

from typing import Any

DISCRETIONARY_MANDATE_TYPE = "Vermögensverwaltung"
MIN_RISK_SCORE_MAX_BPS = 10000


def normalized_min_risk_score_bps(value: Any) -> int | None:
    """Gespeicherter Wert -> Schwelle in bps oder None (keine Schwelle).
    0 bedeutet ebenfalls «keine Schwelle» (jeder Score erreicht 0)."""
    if value is None or isinstance(value, bool):
        return None
    try:
        bps = int(value)
    except (TypeError, ValueError):
        return None
    if bps <= 0:
        return None
    if bps > MIN_RISK_SCORE_MAX_BPS:
        raise ValueError("Mindestscore: höchstens 10000 bp (Score 100).")
    return bps


def firm_min_risk_score_bps(mandate: Any) -> int | None:
    """Schwelle der Firma des Mandats (None = keine)."""
    tenant = getattr(mandate, "tenant", None) if mandate is not None else None
    return normalized_min_risk_score_bps(getattr(tenant, "min_risk_score_for_mandate_bps", None))


def score_below_minimum(score_x10: int, threshold_bps: int | None) -> bool:
    """Exakt: 100 * score_x10 < schwelle (Score 25 bei 2600 -> True, 26 -> False)."""
    if threshold_bps is None:
        return False
    return 100 * int(score_x10) < int(threshold_bps)


def is_discretionary_mandate(mandate: Any) -> bool:
    return str(getattr(mandate, "mandate_type", "") or "").strip() == DISCRETIONARY_MANDATE_TYPE


def min_risk_score_state(mandate: Any, score_x10: int | None) -> str | None:
    """«below» / «met» fuer das Risikoprofil-PDF; None ohne Schwelle oder ohne
    Score (Dokument bitgleich zu heute). Keine Punktewerte im Kundendokument."""
    threshold = firm_min_risk_score_bps(mandate)
    if threshold is None or score_x10 is None:
        return None
    return "below" if score_below_minimum(score_x10, threshold) else "met"


__all__ = [
    "DISCRETIONARY_MANDATE_TYPE",
    "MIN_RISK_SCORE_MAX_BPS",
    "firm_min_risk_score_bps",
    "is_discretionary_mandate",
    "min_risk_score_state",
    "normalized_min_risk_score_bps",
    "score_below_minimum",
]
