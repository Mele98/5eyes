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


class InvalidMinRiskScoreError(ValueError):
    """C-H376-03: gespeicherter Mindestscore ist keine Ganzzahl 0..10000 (bool,
    Text, Float, ausserhalb). Fail-closed: «Schwelle ungueltig» sperrt jedes
    VV-Mandat der Firma, statt die Schwelle still aufzuheben (vorher: -1, True
    und "x" -> keine Schwelle, 2600.9 -> 2600)."""

    code = "RISK_SCORE_FIRM_MINIMUM_INVALID"


def normalized_min_risk_score_bps(value: Any) -> int | None:
    """Gespeicherter Wert -> Schwelle in bps oder None (keine Schwelle).

    Vertrag: NULL und 0 bedeuten «keine Schwelle» (jeder Score erreicht 0);
    zulaessig ist sonst nur eine echte Ganzzahl 1..10000 (``type(value) is
    int``, kein bool). Jeder andere Wert ist ungueltig -> ``InvalidMinRiskScoreError``
    (nie gerundet, nie gekappt, nie als «keine Schwelle» gelesen)."""
    if value is None:
        return None
    if type(value) is not int or not 0 <= value <= MIN_RISK_SCORE_MAX_BPS:
        raise InvalidMinRiskScoreError(
            f"{InvalidMinRiskScoreError.code}: Mindestscore muss eine Ganzzahl 0..10000 bp sein, "
            f"gespeichert {value!r}."
        )
    return None if value == 0 else value


MIN_RISK_SCORE_STATE_NONE = "none"
MIN_RISK_SCORE_STATE_SET = "set"
MIN_RISK_SCORE_STATE_INVALID = "invalid"


def read_min_risk_score_setting(value: Any) -> tuple[str, int | None, str | None]:
    """C-H385-02: Lesemodell der Firmeneinstellung (Antworten der Firmen-API,
    Admin-Maske) -- derselbe Leser wie das Rechengate, keine zweite Regel.

    -> (Zustand, Schwelle in bps oder None, typisierter Sperrgrund oder None):
    «none» (keine Schwelle), «set» (gueltige Schwelle) oder «invalid»
    (``RISK_SCORE_FIRM_MINIMUM_INVALID``: ungueltig gespeichert, Korrektur
    erforderlich -- nie als «keine Schwelle» gelesen, nie gerundet)."""
    try:
        bps = normalized_min_risk_score_bps(value)
    except InvalidMinRiskScoreError:
        return MIN_RISK_SCORE_STATE_INVALID, None, InvalidMinRiskScoreError.code
    if bps is None:
        return MIN_RISK_SCORE_STATE_NONE, None, None
    return MIN_RISK_SCORE_STATE_SET, bps, None


def firm_min_risk_score_bps(mandate: Any) -> int | None:
    """Schwelle der Firma des Mandats (None = keine). Ungueltig gespeichert ->
    ``InvalidMinRiskScoreError`` (fail-closed, die Aufrufer sperren typisiert)."""
    tenant = getattr(mandate, "tenant", None) if mandate is not None else None
    return normalized_min_risk_score_bps(getattr(tenant, "min_risk_score_for_mandate_bps", None))


def score_below_minimum(score_x10: int, threshold_bps: int | None) -> bool:
    """Exakt: 100 * score_x10 < schwelle (Score 25 bei 2600 -> True, 26 -> False).

    C-H376-03: entschieden wird am ungerundeten wirksamen Score. ``score_x10``
    ist die exakte Ganzzahl der Engine (Risikofaehigkeit aus der Matrix,
    Risikobereitschaft (Punkte - 3) * 10 + 10 ohne Rest, Uebersteuerung als
    Ganzzahl); ein nicht ganzzahliger oder boolescher Wert wird abgelehnt,
    nie per ``int()`` abgeschnitten."""
    if threshold_bps is None:
        return False
    if type(score_x10) is not int or type(threshold_bps) is not int:
        raise TypeError("score_below_minimum: Score und Schwelle muessen Ganzzahlen sein")
    return 100 * score_x10 < threshold_bps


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
    "InvalidMinRiskScoreError",
    "MIN_RISK_SCORE_MAX_BPS",
    "MIN_RISK_SCORE_STATE_INVALID",
    "MIN_RISK_SCORE_STATE_NONE",
    "MIN_RISK_SCORE_STATE_SET",
    "firm_min_risk_score_bps",
    "is_discretionary_mandate",
    "min_risk_score_state",
    "normalized_min_risk_score_bps",
    "read_min_risk_score_setting",
    "score_below_minimum",
]
