"""ALLOCATION-INPUT-STALENESS-001: geteilte "Inputs veraltet"-Pruefung.

Payload (409), Finalisierung und Strategie-PDF lehnen eine Soll-Allokation
bereits ab, sobald ihr gespeicherter ``input_snapshot_hash`` nicht mehr zu
den Live-Inputs (Vermoegen, Cashflows, Ziele, Zufluesse, Projektions-
kontext) passt -- ``StaleAllocationInputError`` aus
``services.portfolio_engine.build_target_payload_from_allocation``.
Depot-Check und Beratungsreport prueften dagegen nur die Risikoprofil-
Identitaet (``target_allocation_predates_current_assessment``) und zeigten
die veraltete Allokation kommentarlos weiter.

Dieser Helper erfindet KEINE eigene Hash-Herleitung: er ruft exakt den
Payload-Pfad auf (``input_snapshot_check_only=True`` steigt direkt nach der
Hash-Pruefung aus, ohne Analyse/Simulation). Damit koennen die Oberflaechen
nie unterschiedlich urteilen.
"""

from __future__ import annotations

import logging
from typing import Any

from sqlalchemy import inspect as sa_inspect
from sqlalchemy import text
from sqlalchemy.orm import Session

from core.reason_codes import ReasonCode

logger = logging.getLogger(__name__)

_UNSET: Any = object()
# Gleicher Verbindungs-Merker wie models/snapshots.py::freshness_tables_present.
_FRESHNESS_TABLES_KEY = "ares_ccx_p2_tables_present"


def advisory_envelope_stale_reason(db: Session, mandate: Any, ta: Any) -> ReasonCode | None:
    """CCX-P2 (Vertrag 2026-11-13 §5): Frische des versiegelten
    Beratungsentscheids, der genau diese Soll-Allokation bindet.

    ``CCX_INPUT_STALE`` -- der Entscheid ist durch eine Mutation einer
    Abhaengigkeit (Ziele, Cashflows, Vermoegen, Risikoprofil, ESG-Praeferenz,
    CMA/Policy, Benchmark, Restriktionen, Mandatsdaten) invalidiert
    (``AdvisoryInvalidationEvent`` mit ``invalidation_sequence``,
    ``optimistic_version`` des Envelopes erhoeht; Kanten
    ``AdvisoryDependencyEdge`` mit ``dependency_hash``).
    ``CCX_FRESHNESS_UNKNOWN`` -- Bestand ohne Kanten (unknown != fresh).
    ``None`` -- kein versiegelter Entscheid bindet diese Allokation oder er ist
    FRESH (inkl. Pull-Pruefung der Kanten, N-908-01). Reine Lesung (keine
    Fachwirkung); die Oberflaechen zeigen den
    Serverstatus ueber den bestehenden Veraltet-Hinweis an."""
    if ta is None or mandate is None or not getattr(ta, "id", None):
        return None
    connection = db.connection()
    if not connection.info.get(_FRESHNESS_TABLES_KEY):
        if not sa_inspect(connection).has_table("advisory_invalidation_events"):
            return None  # ohne Envelope-Schema gibt es keinen Entscheid
        connection.info[_FRESHNESS_TABLES_KEY] = True
    row = db.execute(text(
        "SELECT e.freshness_status FROM advisory_decision_envelopes e "
        "JOIN advisory_envelope_bindings b ON b.envelope_id = e.id AND b.tenant_id = e.tenant_id "
        "WHERE e.mandate_id = :mandate_id AND e.status = 'SEALED' "
        "AND b.binding_kind = 'target_allocation' AND b.object_id = :ta_id"
    ), {"mandate_id": str(mandate.id), "ta_id": str(ta.id)}).first()
    if row is None:
        return None
    if row[0] == "STALE":
        return ReasonCode.CCX_INPUT_STALE
    if row[0] != "FRESH":
        return ReasonCode.CCX_FRESHNESS_UNKNOWN
    # N-908-01: FRESH allein genuegt nicht -- die Kanten gegen die aktuellen
    # Objekte pruefen (lesend, gezielt nur fuer den Entscheid dieser Allokation;
    # ohne Entscheid bleibt es bei der einen Statusabfrage oben).
    from services.advisory_decision_envelope import decision_freshness_for_allocation

    code, _envelope, _drift = decision_freshness_for_allocation(
        db, mandate=mandate, target_allocation_id=str(ta.id),
    )
    return code


def allocation_inputs_stale(
    db: Session,
    mandate: Any,
    ta: Any,
    *,
    assessment: Any = _UNSET,
) -> bool:
    """True genau dann, wenn der Payload-Pfad fuer ``ta`` mit
    ``StaleAllocationInputError`` ablehnen wuerde.

    - Alt-Allokationen ohne ``input_snapshot_hash`` bleiben unmarkiert
      (identisch zur Rueckwaertskompat-Regel des Payload-Pfads und von
      ``target_allocation_predates_current_assessment``) -- ohne jede Query.
    - Andere Integritaetsfehler (fehlende Policy/CMA, ungueltiges
      Risikoprofil, korrupte Inputs) sind NICHT "Inputs geaendert"; sie
      werden von den blockierenden Pfaden (Payload/Finalisierung/PDF)
      gemeldet und hier nur geloggt (return False).
    - ``assessment`` kann vom Aufrufer vorab aufgeloest uebergeben werden,
      um eine doppelte Query zu sparen.
    """
    return allocation_inputs_stale_cause(db, mandate, ta, assessment=assessment) is not None


def allocation_inputs_stale_cause(
    db: Session,
    mandate: Any,
    ta: Any,
    *,
    assessment: Any = _UNSET,
) -> dict | None:
    """Wie ``allocation_inputs_stale``, aber mit typisierter Ursache:
    ``{"kind": ..., "text": ...}`` oder None (nicht veraltet). ``text`` ist
    beim Tafelgrund gesetzt (H-310 «bfs»: ``kind="mortality_table"``,
    "Sterbetafel aktualisiert (BFS 2025) – Planungshorizont neu berechnen"),
    beim Personengrund (H-318c: ``kind="household"``) und bei einer nicht
    gebundenen Altberechnung (``calculation_basis``);
    fuer alle uebrigen Gruende bleibt es beim bisherigen Hinweis der
    Oberflaeche (``text`` None)."""
    if ta is None or mandate is None:
        return None
    if not str(getattr(ta, "input_snapshot_hash", None) or "").strip():
        return None
    # CCX-P2: ein invalidierter versiegelter Entscheid, der genau diese
    # Allokation bindet, ist "Inputs veraltet" (Serverstatus, keine neue
    # Herleitung). Alt-Allokationen ohne input_snapshot_hash bleiben wie
    # bisher ohne Query unmarkiert; fuer sie sperren das Envelope-Gate und das
    # Dokumentarchiv einen nicht FRESHen Entscheid weiterhin.
    if advisory_envelope_stale_reason(db, mandate, ta) == ReasonCode.CCX_INPUT_STALE:
        return {"kind": "inputs", "text": None}
    reason = allocation_inputs_stale_reason(db, mandate, ta, assessment=assessment)
    if reason is None:
        return None
    kind = str(getattr(reason, "kind", "") or "inputs")
    # H-310/H-318c: konkreter Text bei typisierten Gruenden (Tafel, Personen,
    # nicht gebundene Altberechnung); sonst der bisherige Hinweis (None).
    return {"kind": kind, "text": getattr(reason, "cause_text", None) or None}


def allocation_inputs_stale_reason(
    db: Session,
    mandate: Any,
    ta: Any,
    *,
    assessment: Any = _UNSET,
) -> str | None:
    """KN-B / E2E2-05: Meldung, mit der der Payload-Pfad ``ta`` als veraltet
    ablehnen wuerde (``StaleAllocationInputError``), sonst ``None``. Die
    Meldung ist eine ``core.fx_freshness.StaleAllocationReason`` mit Ursache
    (``kind``, ``currencies``), z. B. "Wechselkurs USD". Gleiche Regeln wie
    ``allocation_inputs_stale`` (ohne die Envelope-Frische)."""
    if ta is None or mandate is None:
        return None
    if not str(getattr(ta, "input_snapshot_hash", None) or "").strip():
        return None

    # OptimizerPolicy ueber portfolio_engine (dort ohnehin importiert): haelt
    # Fan-out/Lazy-Imports dieses Moduls trotz der CCX-P2-Pull-Pruefung stabil.
    from services.portfolio_engine import (
        OptimizerPolicy,
        StaleAllocationInputError,
        _current_risk_assessment_or_none,
        build_target_payload_from_allocation,
    )

    try:
        if assessment is _UNSET:
            assessment = _current_risk_assessment_or_none(db, mandate.id)
        if assessment is None:
            return None
        policy_id = str(getattr(ta, "policy_id", "") or "").strip()
        policy = (
            db.query(OptimizerPolicy).filter(OptimizerPolicy.id == policy_id).first()
            if policy_id
            else None
        )
        if policy is None:
            return None
        # Wie im Payload-Pfad: ein CMA-Snapshot-Anker der Allokation hat
        # Vorrang (build_target_payload_from_allocation laedt ihn selbst);
        # nur Alt-Allokationen ohne Anker rechnen mit der aktuellen CMA.
        cma = None
        if not str(getattr(ta, "capital_market_assumptions_id", "") or "").strip():
            # CMA-EFFECTIVE-DATE-001: dieselbe CMA wie die Engine.
            from services.jurisdiction.resolve import (
                resolve_effective_cma_or_none,
                resolve_mandate_jurisdiction,
            )
            cma = resolve_effective_cma_or_none(
                db, resolve_mandate_jurisdiction(mandate), getattr(mandate, "tenant_id", None),
            )
            if cma is None:
                return None
        build_target_payload_from_allocation(
            db=db,
            mandate=mandate,
            allocation=ta,
            policy=policy,
            cma=cma,
            assessment=assessment,
            preferences=None,
            input_snapshot_check_only=True,
        )
    except StaleAllocationInputError as exc:
        return exc.args[0] if exc.args and isinstance(exc.args[0], str) else str(exc)
    except ValueError as exc:
        logger.warning(
            "allocation_inputs_stale: Anker-Pruefung fuer Allokation %s nicht "
            "moeglich (%s); keine Input-Staleness-Aussage.",
            getattr(ta, "id", None),
            exc,
        )
        return None
    return None
