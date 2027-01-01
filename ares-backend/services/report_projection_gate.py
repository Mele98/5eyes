"""MC-CONTEXT-001 (Codex-Review PR #645): Staleness-Preflight fuer Report-
Projektionen einer gespeicherten Soll-Allokation.

Befund: Der kanonische Allocation-Payload
(``services.portfolio_engine.build_target_payload_from_allocation``) verweigert
eine Soll-Allokation, deren Risikoprofil-Anker nicht mehr dem aktuellen
Risikoprofil entspricht oder deren Inputs sich geaendert haben. Die
Advisory-Report-Monte-Carlo-Sektion lud dagegen die alte Allokation direkt
und rechnete deren Gewichte unter dem NEUEN Risikoprofil-Horizont -- ein
Diagramm mit zwei Entscheidungsstaenden, ausgewiesen als aktuell.

Dieser Helper erfindet KEINE eigene Staleness-Regel. Er buendelt exakt die
Pruefungen, die Depot-Check (Sektionen 7/8/13) und Payload bereits nutzen:

* ``target_allocation_predates_current_assessment`` (Risikoprofil-ID-Drift
  bzw. Override nach der Allokation, identisch zum Payload-Gate);
* ``allocation_inputs_stale`` (ruft den Payload-Pfad mit
  ``input_snapshot_check_only=True`` auf, d.h. denselben Input-Hash);
* fuer moderne Allokationen eine aktuelle Optimizer-Policy (wie
  ``GET .../target-allocation/current/payload``).

Ergebnis ist ein Status statt einer Exception, damit der Report fail-closed,
aber erzeugbar bleibt: ``current`` (projizieren erlaubt), ``stale`` (Anker
veraltet), ``blocked`` (Anker nicht pruefbar) oder ``no_allocation``.

Die CMA-Aufloesung (Snapshot-CMA der Allokation statt global aktueller CMA)
liegt bewusst in ``services.monte_carlo_paths.resolve_allocation_cma`` --
dort, wo die CMA tatsaechlich verbraucht wird.
"""
from __future__ import annotations

import re

from dataclasses import dataclass
from typing import Any, Mapping

from sqlalchemy import text
from sqlalchemy.orm import Session

import services.allocation_input_staleness as input_staleness
from core.fx_freshness import freshness_cause

STATUS_CURRENT = "current"
STATUS_STALE = "stale"
STATUS_BLOCKED = "blocked"
STATUS_NO_ALLOCATION = "no_allocation"

RECOMPUTE_HINT = "Bitte Strategie neu berechnen."

_NOTE_ASSESSMENT_STALE = (
    "Die Soll-Allokation basiert auf einem frueheren, nicht mehr aktuellen "
    "Risikoprofil. Prognosen dieser Strategie werden deshalb nicht angezeigt. "
    + RECOMPUTE_HINT
)
_NOTE_INPUTS_STALE = (
    "Vermoegen, Cashflows oder Ziele haben sich seit der Berechnung der "
    "Soll-Allokation geaendert. Prognosen dieser Strategie werden deshalb "
    "nicht angezeigt. " + RECOMPUTE_HINT
)


def _inputs_stale_note(cause) -> str:
    """H-310 «bfs»: beim Tafelgrund dieser Grund statt des pauschalen Satzes."""
    text = cause.get("text") if isinstance(cause, dict) else None
    if not text:
        return _NOTE_INPUTS_STALE
    return text + ". Prognosen dieser Strategie werden deshalb nicht angezeigt. " + RECOMPUTE_HINT


# MC-CONTEXT-001 (Codex-Closure-Review PR #652): Berater-Kurzhinweis je
# Gate-Grund. Wird in jeder ausgeblendeten Projektionssektion (Key-Metrics,
# Zielerreichung, MC, Stress, Soll-Sektionen 7-10/13, PDF) gleich angezeigt.
HINT_NO_ASSESSMENT = "Kein aktuelles Risikoprofil – Projektionen ausgeblendet."
HINT_POLICY_NOT_CURRENT = (
    "Keine aktuelle Optimizer-Policy – Projektionen ausgeblendet."
)
HINT_GATE_ERROR = (
    "Projektionskontext nicht pruefbar – Projektionen ausgeblendet."
)
HINT_STALE = "Soll-Allokation veraltet – Projektionen ausgeblendet."
HINT_GENERIC = "Projektionen ausgeblendet."

_NOTE_NO_ASSESSMENT = (
    HINT_NO_ASSESSMENT + " Die Soll-Allokation kann nicht gegen ein "
    "eindeutiges aktuelles Risikoprofil geprueft werden. Bitte Risikoprofil "
    "erfassen und Strategie neu berechnen."
)
_NOTE_POLICY_NOT_CURRENT = (
    "Die Soll-Allokation referenziert keine aktuelle Optimizer-Policy. "
    + RECOMPUTE_HINT
)
_NOTE_GATE_ERROR = (
    "Der Projektionskontext der Soll-Allokation konnte nicht geprueft "
    "werden. Prognosen dieser Strategie werden deshalb nicht angezeigt. "
    + RECOMPUTE_HINT
)

# Status, unter denen Projektionen der Soll-Allokation publiziert werden
# duerfen. ``no_allocation``: es gibt nichts zu projizieren (Sektionen
# liefern ohnehin ihre Leerform). Jeder andere -- auch ein kuenftig neuer,
# hier unbekannter -- Status blendet aus (fail-closed).
_PUBLISHABLE_STATUSES = frozenset({STATUS_CURRENT, STATUS_NO_ALLOCATION})


@dataclass(frozen=True)
class ProjectionGate:
    status: str
    reason: str
    note: str

    @property
    def is_current(self) -> bool:
        return self.status == STATUS_CURRENT

    @property
    def is_hidden(self) -> bool:
        """Kanonischer Ausblende-Entscheid fuer ALLE Projektionskanaele des
        Reports (MC-CONTEXT-001, Codex-Closure-Review PR #652): ``stale``
        UND ``blocked`` -- fehlende Verifizierbarkeit ist der strengere
        Zustand, nicht der schwaechere. Unbekannte Status: fail-closed."""
        return self.status not in _PUBLISHABLE_STATUSES

    @property
    def is_stale_or_blocked(self) -> bool:
        # Rueckwaertskompatibler Alias -- gleiche (fail-closed) Semantik.
        return self.is_hidden

    @property
    def hint(self) -> str | None:
        """Kurzer Berater-Hinweis fuer ausgeblendete Projektionen."""
        if not self.is_hidden:
            return None
        if self.status == STATUS_STALE:
            return HINT_STALE
        return {
            "no_assessment": HINT_NO_ASSESSMENT,
            "policy_not_current": HINT_POLICY_NOT_CURRENT,
            "gate_error": HINT_GATE_ERROR,
        }.get(self.reason, HINT_GENERIC)

    @property
    def advisor_message(self) -> str | None:
        """Kurzhinweis + Begruendung als ein Satzblock (ohne Doppelung, falls
        die Note bereits mit dem Hinweis beginnt). ``None`` wenn sichtbar."""
        hint = self.hint
        if hint is None:
            return None
        note = (self.note or "").strip()
        if not note:
            return hint
        if note.startswith(hint):
            return note
        return f"{hint} {note}"

    @property
    def customer_message(self) -> str | None:
        """PK-33d (A1197c P2-1, Lehre H-355): ``advisor_message`` fuer ein
        Kundendokument -- ohne Anweisung an den Berater («Bitte Strategie neu
        berechnen», «– … neu berechnen»); die Anweisung steht nur in App und
        Maske. ``None`` wenn sichtbar."""
        return customer_gate_text(self.advisor_message)

    def to_payload(self) -> dict[str, Any]:
        """Maschinenlesbarer Gate-Kontext fuer API/Web/PDF."""
        return {
            "status": self.status,
            "reason_code": self.reason or None,
            "projections_hidden": self.is_hidden,
            "hinweis": self.hint,
            "note": self.note or None,
        }


# Anweisungen an den Berater in Gate-Texten (RECOMPUTE_HINT und die Satzenden
# der Ursachen «– Strategie/Planungshorizont neu berechnen», «Bitte … erfassen
# und Strategie neu berechnen.»).
_ADVISOR_INSTRUCTION = re.compile(
    r"\s*(?:Bitte [^.]*neu berechnen\.|\s–\s[^.;]*neu berechnen(?=[.;]|$))")


def customer_gate_text(text: str | None) -> str | None:
    """Gate-Text ohne Anweisung an den Berater (Kundendokumente)."""
    if text is None:
        return None
    out = _ADVISOR_INSTRUCTION.sub("", str(text)).strip()
    return re.sub(r"\s{2,}", " ", out) or None


def gate_error() -> ProjectionGate:
    """Fail-closed-Urteil, wenn die Gate-Pruefung selbst scheitert."""
    return ProjectionGate(STATUS_BLOCKED, "gate_error", _NOTE_GATE_ERROR)


def resolve_report_projection_gate(
    db: Session,
    mandate: Any,
    allocation: Any,
    *,
    depot_check: Mapping[str, Any] | None = None,
    assessment: Any = None,
    assessment_preloaded: bool = False,
) -> ProjectionGate:
    """Urteilt einmal, ob Werte der aktuellen Soll-Allokation projiziert
    werden duerfen.

    ``depot_check``: optional das bereits berechnete Ergebnis von
    ``services.depot_check.compute_depot_check`` (dieselben zwei Pruefungen);
    erspart im Report die zweite Input-Hash-Rekonstruktion und garantiert,
    dass Sektion 7/8/13 und die Projektionssektionen identisch urteilen.
    """
    if allocation is None:
        return ProjectionGate(STATUS_NO_ALLOCATION, "no_allocation", "")

    from services.portfolio_engine import _current_risk_assessment_or_none
    from services.risk_assessment_semantics import (
        target_allocation_predates_current_assessment,
    )

    # ``assessment_preloaded``: der Report hat das aktuelle Risikoprofil bereits
    # einmal (gecacht, is_current=1 + nicht geloescht) geladen -- keine zweite
    # Query (Aggregator-N+1-Budget, test_aggregator_n1_baseline).
    if not assessment_preloaded:
        try:
            assessment = _current_risk_assessment_or_none(db, mandate.id)
        except ValueError:
            assessment = None
    if assessment is None:
        return ProjectionGate(STATUS_BLOCKED, "no_assessment", _NOTE_NO_ASSESSMENT)

    cause = None
    if depot_check is not None and "target_allocation_stale" in depot_check:
        stale = bool(depot_check.get("target_allocation_stale"))
        inputs_stale = bool(depot_check.get("target_allocation_inputs_stale"))
        cause = depot_check.get("target_allocation_inputs_stale_cause")
    else:
        stale = target_allocation_predates_current_assessment(
            allocation, assessment.id, assessment,
        )
        inputs_stale = False
        if not stale:
            cause = input_staleness.allocation_inputs_stale_cause(
                db, mandate, allocation, assessment=assessment,
            )
            inputs_stale = cause is not None
            stale = inputs_stale
    if stale:
        if inputs_stale and isinstance(cause, Mapping) \
                and cause.get("kind") == input_staleness.POLICY_NOT_CURRENT_KIND:
            # H-318b P1-2: dieselbe Ursache wie der Depot-Check, Gate-Urteil wie bisher.
            return ProjectionGate(STATUS_BLOCKED, "policy_not_current", _NOTE_POLICY_NOT_CURRENT)
        if inputs_stale:
            return ProjectionGate(STATUS_STALE, "inputs", _inputs_stale_note(cause))
        return ProjectionGate(STATUS_STALE, "assessment", _NOTE_ASSESSMENT_STALE)

    modern_context = int(
        getattr(allocation, "context_artifacts_required", 0) or 0
    ) == 1
    if modern_context:
        from models.allocation import OptimizerPolicy

        policy_id = str(getattr(allocation, "policy_id", "") or "").strip()
        policy = (
            db.query(OptimizerPolicy).filter(OptimizerPolicy.id == policy_id).first()
            if policy_id
            else None
        )
        if input_staleness.policy_not_current(allocation, policy):
            return ProjectionGate(
                STATUS_BLOCKED, "policy_not_current", _NOTE_POLICY_NOT_CURRENT,
            )
    return ProjectionGate(STATUS_CURRENT, "", "")


def resolve_current_allocation_projection_gate(
    db: Session,
    mandate: Any,
    *,
    depot_check: Mapping[str, Any] | None = None,
) -> ProjectionGate:
    """Gate-Entscheid fuer Exporte ausserhalb des Advisory-Reports, die die
    aktuelle Soll-Allokation projizieren (Strategie-Backtest API/PDF,
    Stress-Replays, Depotcheck-PDF).

    Laedt die aktuelle Soll-Allokation genauso wie die Backtest-/Stress-
    Services (``is_current=1``, nicht geloescht) und delegiert an
    ``resolve_report_projection_gate`` -- KEINE eigene Staleness-Regel.
    Jede Ausnahme (auch mehrdeutige Allokationen) ergibt fail-closed
    ``blocked``/``gate_error``.
    """
    try:
        from models.allocation import TargetAllocation

        rows = (
            db.query(TargetAllocation)
            .filter(
                TargetAllocation.mandate_id == mandate.id,
                TargetAllocation.is_current == 1,
                TargetAllocation.deleted_at.is_(None),
            )
            .limit(2)
            .all()
        )
        if len(rows) > 1:
            return gate_error()
        return resolve_report_projection_gate(
            db, mandate, rows[0] if rows else None, depot_check=depot_check,
        )
    except Exception:  # noqa: BLE001 - Gate-Fehler = fail-closed
        return gate_error()


# ── KN-B / E2E2-05: abgeleiteter Frische-Status der Publikation ──────────────
#
# Der Publikationsdatensatz bleibt append-only. Die Status-API leitet ab, ob
# die publizierte Soll-Allokation noch FRESH ist: (1) Invalidierungen des
# versiegelten Entscheids (Ereignisse bzw. Pull-Abweichungen) und (2) dieselbe
# Input-Pruefung wie der Payload-Pfad (``StaleAllocationInputError``) -- dort
# entstehen z. B. "Wechselkurs USD geaendert", die keine Envelope-Kante sind.

FRESHNESS_FRESH = "FRESH"
FRESHNESS_STALE = "STALE"
FRESHNESS_UNKNOWN = "UNKNOWN"
_STALE_CODE = "CCX_INPUT_STALE"
_UNKNOWN_CODE = "CCX_FRESHNESS_UNKNOWN"
_PUBLISHED = "PUBLISHED"
_INVALID = "PUBLICATION_INVALID"


def _event_kinds(db: Session, envelope_id: str | None) -> list[str]:
    if not envelope_id:
        return []
    rows = db.execute(text(
        "SELECT source_kind FROM advisory_invalidation_events WHERE envelope_id = :e "
        "ORDER BY invalidation_sequence"
    ), {"e": str(envelope_id)}).all()
    return [str(row[0]) for row in rows if row[0]]


def _add(causes: list[dict], cause: dict) -> None:
    if all((item["kind"], item["text"]) != (cause["kind"], cause["text"]) for item in causes):
        causes.append(cause)


def publication_freshness(db: Session, mandate: Any, state: Any) -> dict[str, Any]:
    """Frische der aktiven Publikation mit konkreter Ursache.

    ``status``: ``FRESH`` | ``STALE`` | ``UNKNOWN`` | ``None`` (keine
    Publikation bzw. ungueltig aus anderem Grund). ``causes``: Liste von
    ``{kind, text, currencies}`` (z. B. ``fx_rate`` / "Wechselkurs USD
    geändert"). Reine Lesung."""
    status = getattr(state, "status", None)
    code = getattr(state, "reason_code", None)
    ta_id = getattr(state, "target_allocation_id", None)
    if not ta_id or (status != _PUBLISHED and code not in (_STALE_CODE, _UNKNOWN_CODE)):
        return {"status": None, "reason_code": None, "message": None, "causes": []}
    causes: list[dict] = []
    for kind in _event_kinds(db, getattr(state, "envelope_id", None)):
        _add(causes, freshness_cause(kind))
    for edge, _part in getattr(state, "drift", ()) or ():
        _add(causes, freshness_cause(str(getattr(edge, "dependency_kind", "") or "")))
    from models.allocation import TargetAllocation

    ta = db.query(TargetAllocation).filter(TargetAllocation.id == str(ta_id)).first()
    reason = input_staleness.allocation_inputs_stale_reason(db, mandate, ta) if ta is not None else None
    if reason is not None:
        _add(causes, freshness_cause(getattr(reason, "kind", "inputs"), getattr(reason, "currencies", ()),
                                     getattr(reason, "cause_text", None)))  # H-310: Tafelgrund mit Periode
    if code == _UNKNOWN_CODE and not causes:
        return {"status": FRESHNESS_UNKNOWN, "reason_code": _UNKNOWN_CODE, "causes": [],
                "message": "Die Aktualität der publizierten Soll-Allokation ist nicht belegt. "
                           "Bitte neu berechnen, finalisieren und publizieren."}
    if not causes and status == _PUBLISHED:
        return {"status": FRESHNESS_FRESH, "reason_code": None, "message": None, "causes": []}
    return {
        "status": FRESHNESS_STALE, "reason_code": _STALE_CODE, "causes": causes,
        "message": "Die publizierte Soll-Allokation ist veraltet: "
                   + ("; ".join(cause["text"] for cause in causes) or "Beratungsdaten geändert")
                   + ". Bitte neu berechnen, finalisieren und publizieren.",
    }


def apply_publication_freshness(overview: dict[str, Any], freshness: dict[str, Any]) -> dict[str, Any]:
    """Status-API: eine publizierte, aber nicht mehr FRESHe Allokation gilt als
    ``PUBLICATION_INVALID`` (abgeleitet; der Datensatz bleibt unveraendert)."""
    out = {**overview, "freshness": freshness}
    if freshness.get("status") == FRESHNESS_STALE and out.get("publication_status") == _PUBLISHED:
        out["publication_status"] = _INVALID
        active = dict(out.get("active_publication") or {})
        active.update(status=_INVALID, reason_code=_STALE_CODE)
        out["active_publication"] = active
    return out
