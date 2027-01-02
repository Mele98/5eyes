"""Allocation-Integritaetspruefung: persistierte Entscheidungsartefakte.

ADR-014-Cluster-Submodul. Herausgeloest aus ``services/portfolio_engine.py``
(2026-10-14, ENGINE-LINE-BUDGET), damit die Audit-Fix-PRs #602-#616 ins
Zeilenbudget passen, ohne ``MAX_LINES`` anzuheben -- und weil die Fix-PRs zum
manuellen Speicherpfad (MANUAL-SAVE-DEADEND-001) genau diesen Verifier
erweitern: neue Integritaetslogik gehoert hierher, nicht zurueck in die
Kern-Datei.

``_verified_persisted_allocation_context()`` ist das Integritaets-Gate fuer
jede persistierte ``TargetAllocation``: die drei Artefakt-Spalten
(``sub_allocations_json``, ``effective_constraints_json``,
``allocation_context_hash``) werden strukturell, semantisch und per Hash
gegen die typisierten Spalten geprueft, bevor Payload-Rekonstruktion oder
Sensitivitaetsanalyse sie konsumieren.

Die Verschiebung ist verhaltensidentisch (Funktionskoerper byte-gleich).
``BUCKET_FIELDS``, ``_bucket_key`` und ``_enrich_sub_allocations_with_risk``
werden -- wie in ``portfolio_engine_house_matrix.py`` -- per Lazy-Import aus
``services.portfolio_engine`` aufgeloest: kein Zirkular-Import beim Laden, und
ein Monkeypatch dieser Namen auf ``services.portfolio_engine`` wirkt weiterhin
auch hier. ``portfolio_engine.py`` re-exportiert die Funktion, damit
bestehende Aufrufstellen (``build_target_payload_from_allocation``,
``evaluate_goal_sensitivity``) und Tests unveraendert bleiben.
"""

from __future__ import annotations
from core.risk_parameter_set import BASIS_NOT_INVESTABLE, canonical_bucket_coefficients

import json
import math
import logging

from core.evidence import SCHEME_V1_ASCII_STR_DEFAULT, evidence_hash
from core.fee_agreement import FORECAST_COST_NET, current_forecast_cost_text  # fee6b
from models.allocation import TargetAllocation
from core.customer_terms import goal_value_display  # zielwk2 (CIO 3/7)
from core.presentation_rounding import goal_value_formatters  # zielwk2
from core.goal_metric_contract import (
    simulation_counts,  # mcq2 (A1)
    INDIVIDUAL_SCOPE,
    goal_shortfall_bound_to,
    goal_shortfall_entries,
    goal_shortfall_snapshot_matches_simulation,
)
from services.goal_analysis_snapshot import (
    CONSTRAINTS_KEY,
    GOAL_SHORTFALL_CONSTRAINTS_KEY,
    SHADOW_CONSTRAINTS_KEY,
    STATUS_INTEGRITY_MISMATCH,
    STATUS_LEGACY_UNBOUND,
    STATUS_NOT_APPLICABLE,
    bound_analysis_result_hash,
    goal_analysis_status,
    shadow_analysis_status,
    verify_goal_analysis,
    verify_goal_shortfall_snapshot,
    verify_shadow_analysis,
)
from services.reserve_funding_ledger_snapshot import verify_persisted_ledger_snapshot


# Lesende Kanaele der Zielanalyse loggen weiter unter dem bisherigen Namen.
_analysis_logger = logging.getLogger("services.goal_analysis_snapshot")


def _bucket_fields():
    """``BUCKET_FIELDS`` zur Aufrufzeit aus ``services.portfolio_engine`` (Lazy-
    Import wie bisher an jeder Stelle: kein Zirkular-Import beim Laden, ein
    Monkeypatch auf ``services.portfolio_engine`` wirkt weiterhin)."""
    from services.portfolio_engine import BUCKET_FIELDS

    return BUCKET_FIELDS


# MANUAL-SAVE-DEADEND-001 (2026-10-14): Vertrag des manuellen Speicherpfads
# (POST /mandates/{id}/target-allocation, React-AllocationEditor). Ein
# manueller Datensatz ist ein vollwertiger Allocation-Anker: dieselbe
# Hash-Form, dieselben Artefakte und derselbe Verifier wie Generate -- nur
# Methode/Status/Engine-Version sagen ehrlich, dass der Berater die Quoten
# gesetzt hat und kein Solver.
STOCHASTIC_ENGINE_VERSIONS = frozenset({"stochastic_core_v1", "stochastic_core_v2"})
MANUAL_OVERRIDE_ENGINE_VERSION = "manual_override_v1"
MANUAL_OVERRIDE_METHOD = "manual_override"
MANUAL_OVERRIDE_STATUS = "manual"
# GOAL-ANALYSIS-INTEGRITY-001: Hash-Form mit gebundenem Ergebnis-Hash.
ALLOCATION_CONTEXT_HASH_V2 = "allocation_context_v2"


def allocation_context_hash_for(
    *,
    engine_version: str,
    policy_id,
    cma_id,
    assessment_id,
    input_snapshot_hash,
    preferences_json: str | None,
    targets: dict[str, int],
    sub_allocations: list[dict],
    effective_constraints: dict,
    optimization_seed,
    analysis_result_hash: str | None = None,
) -> str:
    """Kanonischer allocation_context_hash -- EINE Form fuer Generate, den
    manuellen Speicherpfad und den Verifier.

    Vorher baute jeder Schreibpfad sein eigenes Hash-Dict; der manuelle Pfad
    liess preferences_json/optimization_seed weg und konnte deshalb vom
    Verifier nie bestaetigt werden.

    GOAL-ANALYSIS-INTEGRITY-001: ``analysis_result_hash`` ist der Hash der
    persistierten Zielanalyse (``services.goal_analysis_snapshot``). Ist er
    gesetzt, gilt die Hash-Form v2 (``context_hash_version`` +
    ``analysis_result_hash`` im Payload). Ohne ihn bleibt die v1-Form
    byte-gleich, damit Bestand unveraendert verifiziert und nie umgehasht wird.
    """
    BUCKET_FIELDS = _bucket_fields()

    payload = {
        "engine_version": str(engine_version),
        "policy_id": str(policy_id),
        "cma_id": str(cma_id),
        "assessment_id": str(assessment_id),
        "input_snapshot_hash": str(input_snapshot_hash),
        "preferences_json": preferences_json,
        "targets_bps": {
            bucket: int(targets[bucket]) for bucket in BUCKET_FIELDS
        },
        "sub_allocations": sub_allocations,
        "effective_constraints": effective_constraints,
        "optimization_seed": optimization_seed,
    }
    if analysis_result_hash is not None:
        payload["context_hash_version"] = ALLOCATION_CONTEXT_HASH_V2
        payload["analysis_result_hash"] = str(analysis_result_hash)
    return evidence_hash(payload, scheme=SCHEME_V1_ASCII_STR_DEFAULT)


def _verify_manual_override_contract(
    stored_constraints: dict,
    *,
    expected_method: str,
    expected_status: str,
    verified_total_risky_bps: int,
) -> None:
    """Zusatzpruefungen fuer ``engine_version == manual_override_v1``.

    Methode und Status muessen manuell sein (die Gleichheit von Spalte und
    Constraints prueft der Aufrufer bereits), die Begruendung muss vorliegen,
    und die verifizierte Risky Fraction darf das gehashte Risikobudget nicht
    ueberschreiten: der Schreibpfad lehnt genau das ab, ein solcher
    Datensatz kann also nur manipuliert sein.
    """
    if (
        expected_method != MANUAL_OVERRIDE_METHOD
        or expected_status != MANUAL_OVERRIDE_STATUS
    ):
        raise ValueError(
            "Manuelle Allocation-Engine-Version widerspricht der "
            "Optimierungsmethode/-status der TargetAllocation."
        )
    manual_block = stored_constraints.get("manual_override")
    if not isinstance(manual_block, dict) or not str(
        manual_block.get("reason") or ""
    ).strip():
        raise ValueError(
            "Manuelle Soll-Allokation ohne dokumentierte Begruendung."
        )
    budget = stored_constraints.get("risk_budget_bps")
    if isinstance(budget, bool) or not isinstance(budget, int):
        raise ValueError(
            "Manuelle Soll-Allokation ohne gueltiges Risikobudget."
        )
    if int(verified_total_risky_bps) > int(budget):
        raise ValueError(
            "Manuelle Soll-Allokation ueberschreitet das gehashte "
            "Risikobudget."
        )


def _verified_persisted_allocation_context(
    allocation: TargetAllocation,
    *,
    targets: dict[str, int],
    minimums: dict[str, int],
    maximums: dict[str, int],
) -> tuple[list[dict] | None, dict | None]:
    """Load decision artifacts only after structural, semantic, and hash checks.

    All three artifact columns are an atomic unit.  ``NULL`` in all three
    columns identifies a genuine legacy allocation; every other incomplete
    state is an integrity error.  Keeping this verification in one helper is
    important because both payload reconstruction and sensitivity analysis
    consume the stored optimizer context.
    """
    from services.portfolio_engine import (
        BUCKET_FIELDS,
        _bucket_key,
        _enrich_sub_allocations_with_risk,
    )

    raw_sub_allocations = getattr(allocation, "sub_allocations_json", None)
    raw_constraints = getattr(allocation, "effective_constraints_json", None)
    stored_context_hash = getattr(allocation, "allocation_context_hash", None)
    artifact_values = (
        raw_sub_allocations,
        raw_constraints,
        stored_context_hash,
    )
    if all(value is None for value in artifact_values):
        if int(getattr(allocation, "context_artifacts_required", 0) or 0) == 1:
            raise ValueError(
                "Persistierter Allocation-Context fehlt vollstaendig, obwohl "
                "diese Engine-Allokation unveraenderliche Artefakte verlangt."
            )
        # RESERVE-LEDGER-SNAPSHOT-001: ohne gehashten Context ist ein evtl.
        # vorhandener Ledger-Snapshot ungebunden; der Reload behandelt ihn
        # deshalb als Legacy "unverifiable" (nie als Historical Replay).
        return None, None
    if not all(
        isinstance(value, str) and bool(value.strip())
        for value in artifact_values
    ):
        raise ValueError(
            "Persistierter Allocation-Context ist partiell oder unvollstaendig; "
            "Sub-Allokationen, Constraints und Hash muessen gemeinsam vorliegen."
        )

    try:
        parsed_sub_allocations = json.loads(raw_sub_allocations)
        if not isinstance(parsed_sub_allocations, list) or not all(
            isinstance(row, dict) for row in parsed_sub_allocations
        ):
            raise ValueError("sub_allocations_json must contain a list of objects")
        bucket_totals = {bucket: 0 for bucket in BUCKET_FIELDS}
        for row in parsed_sub_allocations:
            bucket = _bucket_key(row.get("asset_class"))
            weight = int(row.get("target_weight_bps") or 0)
            if bucket not in bucket_totals or weight < 0:
                raise ValueError("unknown bucket or negative sub-allocation weight")
            bucket_totals[bucket] += weight
        if bucket_totals != targets or sum(bucket_totals.values()) != 10000:
            raise ValueError(
                "stored sub-allocation does not reconcile to stored bucket weights"
            )
        stored_sub_allocations = [dict(row) for row in parsed_sub_allocations]
    except (TypeError, ValueError, json.JSONDecodeError) as exc:
        raise ValueError(
            "Persistierte Sub-Allokationen sind ungueltig oder nicht "
            "mit den Bucket-Zielen abstimmbar."
        ) from exc

    try:
        stored_constraints = json.loads(raw_constraints)
    except (TypeError, ValueError, json.JSONDecodeError) as exc:
        raise ValueError(
            "Persistierte effektive Allocation-Constraints sind ungueltig."
        ) from exc
    if not isinstance(stored_constraints, dict):
        raise ValueError(
            "Persistierte effektive Allocation-Constraints muessen ein Objekt sein."
        )
    # PENSION-TRANSFER-LEDGER-001: gespeicherter Vorsorge-Transfer-Snapshot
    # und seine gehashte Referenz muessen gemeinsam vorliegen und passen.
    from services.pension_transfer_ledger_snapshot import (
        verify_bound_pension_transfer_ledger_snapshot,
    )

    verify_bound_pension_transfer_ledger_snapshot(allocation, stored_constraints)

    stored_bounds = stored_constraints.get("bounds_bps")
    expected_bounds = {
        bucket: [int(minimums[bucket]), int(maximums[bucket])]
        for bucket in BUCKET_FIELDS
    }
    if stored_bounds != expected_bounds:
        raise ValueError(
            "Persistierte Constraint-Bounds widersprechen den typisierten "
            "Bandspalten der TargetAllocation."
        )
    typed_risk_budget = getattr(
        allocation, "risk_budget_bps_at_generation", None
    )
    if (
        typed_risk_budget is None
        or stored_constraints.get("risk_budget_bps") != int(typed_risk_budget)
    ):
        raise ValueError(
            "Persistiertes Risikobudget widerspricht der typisierten "
            "TargetAllocation-Spalte."
        )
    expected_method = str(
        getattr(allocation, "optimization_method", None) or "house_matrix"
    )
    expected_status = str(
        getattr(allocation, "optimization_status", None) or "house_matrix"
    )
    if (
        str(stored_constraints.get("engine_version") or "")
        == MANUAL_OVERRIDE_ENGINE_VERSION
        and getattr(allocation, "optimization_method", None) is None
    ):
        # Manuelle Datensaetze aus der Zeit vor MANUAL-SAVE-DEADEND-001
        # (2026-10-09..14) hatten nie Methode/Status-Spalten und sind nicht
        # nachtraeglich verifizierbar -- klare Handlungsanweisung statt des
        # generischen Spalten-Widerspruchs.
        raise ValueError(
            "Diese manuell gespeicherte Soll-Allokation stammt aus einem "
            "aelteren, nicht verifizierbaren Format. Bitte die Strategie neu "
            "berechnen oder die Allokation im Editor erneut speichern."
        )
    if str(stored_constraints.get("active_method")) != expected_method:
        raise ValueError(
            "Persistierte aktive Optimierungsmethode widerspricht der "
            "TargetAllocation-Spalte."
        )
    if str(stored_constraints.get("active_status")) != expected_status:
        raise ValueError(
            "Persistierter aktiver Optimierungsstatus widerspricht der "
            "TargetAllocation-Spalte."
        )
    stored_optimization_basis = stored_constraints.get(
        "optimization_model_basis"
    )
    if stored_optimization_basis is not None:
        if not isinstance(stored_optimization_basis, dict):
            raise ValueError(
                "Persistierte Optimizer-Modellbasis muss ein Objekt sein."
            )
        is_shadow_candidate = str(
            stored_optimization_basis.get("basis_id")
        ) in {
            "stochastic_shadow_candidate_v1",
            "stochastic_shadow_candidate_v2",
        }
        if (
            not is_shadow_candidate
            and str(stored_optimization_basis.get("active_method"))
            != expected_method
        ):
            raise ValueError(
                "Persistierte Optimizer-Modellbasis widerspricht der aktiven "
                "TargetAllocation-Methode."
            )

    # Recompute the exact bucket coefficients exclusively from the stored
    # canonical rows. The helper prioritizes each row's persisted risk
    # coefficient, so current BuildingBlocks cannot alter history.
    (
        _verified_rows,
        verified_bucket_risk_bps,
        verified_total_risky_bps,
    ) = _enrich_sub_allocations_with_risk(stored_sub_allocations, {})
    stored_bucket_risk_bps = stored_constraints.get(
        "risky_fraction_per_bucket_bps"
    )
    # CCX P5 / M-2: ein Bucket ohne Suballokationszeile ist nicht investierbar
    # (Gewicht 0, Koeffizient inert). Vor P5 stand dort ein Wert aus dem
    # entfernten Code-Satz (z. B. 7900); er beeinflusst weder Budget noch
    # Summe und wird deshalb nicht verglichen -- nur seine Form.
    _coefficients, coefficient_basis = canonical_bucket_coefficients(_verified_rows)
    compared = [b for b in BUCKET_FIELDS if coefficient_basis.get(b) != BASIS_NOT_INVESTABLE]
    expected_bucket_risk_bps = {
        bucket: int(verified_bucket_risk_bps[bucket])
        for bucket in compared
    }
    if (
        not isinstance(stored_bucket_risk_bps, dict)
        or set(stored_bucket_risk_bps) != set(BUCKET_FIELDS)
        or any(
            isinstance(stored_bucket_risk_bps[b], bool)
            or not isinstance(stored_bucket_risk_bps[b], int)
            for b in BUCKET_FIELDS
        )
        or {b: stored_bucket_risk_bps[b] for b in compared} != expected_bucket_risk_bps
    ):
        raise ValueError(
            "Persistierte Bucket-Risikokoeffizienten widersprechen dem "
            "kanonischen Sub-Allokationsplan."
        )
    typed_total_risky_bps = getattr(
        allocation, "risky_fraction_bps_at_generation", None
    )
    if (
        typed_total_risky_bps is None
        or int(typed_total_risky_bps) != int(verified_total_risky_bps)
    ):
        raise ValueError(
            "Persistierte Portfolio-Risky-Fraction widerspricht dem "
            "gehashten Allocation-Context."
        )

    stored_engine_version = str(
        stored_constraints.get("engine_version") or ""
    )
    if stored_engine_version in STOCHASTIC_ENGINE_VERSIONS:
        # Eine Engine-Allokation darf sich nie als manuelle Uebersteuerung
        # ausgeben (die Gegenrichtung prueft der manuelle Vertrag).
        if expected_method == MANUAL_OVERRIDE_METHOD:
            raise ValueError(
                "Persistierte Engine-Version widerspricht der manuellen "
                "Optimierungsmethode."
            )
    elif stored_engine_version == MANUAL_OVERRIDE_ENGINE_VERSION:
        _verify_manual_override_contract(
            stored_constraints,
            expected_method=expected_method,
            expected_status=expected_status,
            verified_total_risky_bps=int(verified_total_risky_bps),
        )
    else:
        raise ValueError(
            "Persistierte Allocation-Engine-Version ist unbekannt oder fehlt."
        )

    recomputed_context_hash = allocation_context_hash_for(
        engine_version=stored_engine_version,
        policy_id=allocation.policy_id,
        cma_id=allocation.capital_market_assumptions_id,
        assessment_id=allocation.based_on_assessment_id,
        input_snapshot_hash=allocation.input_snapshot_hash,
        preferences_json=allocation.preferences_json,
        targets=targets,
        sub_allocations=stored_sub_allocations,
        effective_constraints=stored_constraints,
        optimization_seed=getattr(allocation, "optimization_seed", None),
        analysis_result_hash=bound_analysis_result_hash(stored_constraints),
    )
    if recomputed_context_hash != str(stored_context_hash):
        raise ValueError(
            "Allocation-Context-Hash stimmt nicht mit den persistierten "
            "Entscheidungsartefakten ueberein."
        )
    # RESERVE-LEDGER-SNAPSHOT-001: Ledger-Hash aus den gespeicherten Zeilen
    # rekalkulieren und gegen Hash-Spalte + gehashte Referenz pruefen.
    verify_persisted_ledger_snapshot(allocation, stored_constraints)
    # GOAL-ANALYSIS-INTEGRITY-001: gespeicherte Zielanalyse gegen den
    # gebundenen Ergebnis-Hash (Bestand ohne Referenz: legacy_unbound).
    verify_goal_analysis(allocation, stored_constraints)
    # SHADOW-ANALYSIS-INTEGRITY-001: derselbe Vertrag fuer den Shadow-Container.
    verify_shadow_analysis(allocation, stored_constraints)
    # R-00d (H-307 Q4): derselbe Vertrag fuer den Fehlbetrags-Snapshot.
    verify_goal_shortfall_snapshot(allocation, stored_constraints)
    return stored_sub_allocations, stored_constraints


def _identical_previous_allocation(
    previous,
    *,
    allocation_context_hash: str,
    input_snapshot_hash: str,
    policy_id,
    cma_id,
    assessment,
    targets: dict,
    minimums: dict,
    maximums: dict,
) -> bool:
    """REGENERATE-IDEMPOTENT-001: ist die neue Allokation exakt die bisherige?

    Die Generierung ist deterministisch -- unveraenderte Eingaben ergeben
    exakt dieselbe Allokation (gleicher ``allocation_context_hash``). Frueher
    entstand trotzdem eine neue Version, die aktuelle wurde demotiert und
    eine bereits zertifizierte Final-Empfehlung verwaiste (409 "basiert nicht
    auf der aktuellen Soll-Allokation", unsichtbar im Kundenportal). Jetzt
    bleibt die bestehende Allokation aktuell (gleiche id/Version, unveraendert
    mit ihrem urspruenglichen Solver-Lauf verknuepft; der neue, identische
    Lauf wird trotzdem im Audit-Trail persistiert), wenn Hash,
    Input-Snapshot, Anker und alle Quoten/Baender identisch sind und das
    Risikoprofil seither nicht per Override geaendert wurde.
    """
    BUCKET_FIELDS = _bucket_fields()

    if previous is None:
        return False
    if int(getattr(previous, "context_artifacts_required", 0) or 0) != 1:
        return False
    if str(getattr(previous, "allocation_context_hash", "") or "") != str(allocation_context_hash):
        return False
    if str(getattr(previous, "input_snapshot_hash", "") or "") != str(input_snapshot_hash):
        return False
    if (
        str(getattr(previous, "policy_id", "") or "") != str(policy_id)
        or str(getattr(previous, "capital_market_assumptions_id", "") or "") != str(cma_id)
        or str(getattr(previous, "based_on_assessment_id", "") or "") != str(getattr(assessment, "id", ""))
    ):
        return False
    for bucket in BUCKET_FIELDS:
        if (
            int(getattr(previous, f"target_{bucket}_bps") or 0) != int(targets[bucket])
            or int(getattr(previous, f"band_{bucket}_min_bps") or 0) != int(minimums[bucket])
            or int(getattr(previous, f"band_{bucket}_max_bps") or 0) != int(maximums[bucket])
        ):
            return False
    # Ein Override nach der Generierung (gleiche Assessment-id, in place)
    # darf nie eine alte Allokation wiederbeleben.
    if int(getattr(assessment, "is_overridden", 0) or 0):
        override_at = str(getattr(assessment, "override_at", "") or "")
        created_at = str(getattr(previous, "created_at", "") or "")
        if not override_at or not created_at or override_at > created_at:
            return False
    return True


# ---------------------------------------------------------------------------
# GOAL-/SHADOW-ANALYSIS-INTEGRITY-001: lesende Kanaele mit vollem Gate.
# Aus services/goal_analysis_snapshot.py hierher verschoben (Architektur-
# Ratsche: goal_analysis_snapshot bleibt ein Blatt ohne Rueckkante in den
# Engine-Zyklus); Funktionskoerper unveraendert, nur _gate loest BUCKET_FIELDS
# und das Gate jetzt modul-lokal auf (_bucket_fields, gleiche Lazy-Semantik).
# ---------------------------------------------------------------------------
def _stored_constraints(allocation) -> dict | None:
    try:
        constraints = json.loads(getattr(allocation, "effective_constraints_json", None) or "null")
    except (TypeError, ValueError):
        return None
    return constraints if isinstance(constraints, dict) else None


def _gate(allocation):
    """Volles Integritaets-Gate fuer eine gespeicherte Allokation (wirft).

    Bewusst das volle semantische Gate (Context-Hash, Bounds,
    Risikokoeffizienten, unabhaengige Methodenpruefung, Ergebnis-Bindungen):
    eine Analyse wird nur publiziert, wenn die ganze Allokation verifiziert.
    """
    BUCKET_FIELDS = _bucket_fields()

    return _verified_persisted_allocation_context(
        allocation,
        targets={b: int(getattr(allocation, f"target_{b}_bps")) for b in BUCKET_FIELDS},
        minimums={b: int(getattr(allocation, f"band_{b}_min_bps") or 0) for b in BUCKET_FIELDS},
        maximums={b: int(getattr(allocation, f"band_{b}_max_bps") or 0) for b in BUCKET_FIELDS},
    )


def _bound_raw(allocation, column: str, key: str, what: str) -> str | None:
    if allocation is None:
        return None
    raw = getattr(allocation, column, None)
    if not raw:
        return None
    constraints = _stored_constraints(allocation)
    if constraints is None or constraints.get(key) is None:
        return raw
    try:
        _gate(allocation)
    except (AttributeError, TypeError, ValueError) as exc:
        _analysis_logger.warning(
            "%s der Allokation %s nicht publiziert (Integritaet): %s",
            what, getattr(allocation, "id", "?"), exc,
        )
        return None
    return raw


def bound_shadow_optimization_json(allocation) -> str | None:
    """Shadow-Container fuer lesende Kanaele, nur wenn gebunden (sonst None)."""
    return _bound_raw(allocation, "shadow_optimization_json", SHADOW_CONSTRAINTS_KEY, "Shadow-Container")


def bound_goal_shortfall_snapshot(allocation, monte_carlo: dict | None = None) -> dict[str, dict]:
    """R-00d (H-307 Q4): goal_id -> Fehlbetrag aus dem gespeicherten Snapshot.

    Nur ein gebundener Snapshot (Context-Hash + Ergebnis-Hash) zaehlt; ein
    Snapshot ohne Referenz ist keine Quelle (anders als Altbestand der
    Zielanalyse). Leer -> kein Kanal weist einen Fehlbetrag aus.

    H-310c (7.3): mit ``monte_carlo`` (Simulation des Lesezeitpunkts) muessen
    Seed, Pfadzahl und Kostenbasis passen; ein Eintrag aus der Optimierer-
    Auswertung muss zur gespeicherten Erfolgswahrscheinlichkeit gehoeren.
    Abweichung -> «nicht verfügbar» (Eintrag fehlt) und eine Warnung im Log."""
    constraints = _stored_constraints(allocation) if allocation is not None else None
    if constraints is None or constraints.get(GOAL_SHORTFALL_CONSTRAINTS_KEY) is None:
        return {}
    raw = _bound_raw(allocation, "goal_shortfall_snapshot_json", GOAL_SHORTFALL_CONSTRAINTS_KEY, "Fehlbetrags-Snapshot")
    if raw is not None and not goal_shortfall_snapshot_matches_simulation(raw, monte_carlo):
        _analysis_logger.warning(
            "Fehlbetrags-Snapshot der Allokation %s passt nicht zur Simulation (Seed/Pfade/Kostenbasis): "
            "nicht verfuegbar", getattr(allocation, "id", "?"))
        return {}
    entries = _reevaluation_bound(_with_read_cost_origin(goal_shortfall_entries(raw), monte_carlo), monte_carlo)
    if not any(entry.get("source") == "optimizer" for entry in entries.values()):
        return entries
    try:
        stored_rows = json.loads(bound_goal_achievability_json(allocation) or "[]")
    except (TypeError, ValueError):
        stored_rows = []
    canonical = _stored_individual_probabilities(stored_rows if isinstance(stored_rows, list) else [])
    bound = {}
    for goal_id, entry in entries.items():
        if entry.get("source") == "optimizer" and not goal_shortfall_bound_to(
                entry, source="optimizer", probability=canonical.get(goal_id)):
            _analysis_logger.warning("Fehlbetrag %s passt nicht zur gespeicherten Zielanalyse: nicht verfuegbar", goal_id)
            continue
        bound[goal_id] = entry
    return bound


def _reevaluation_bound(entries: dict[str, dict], monte_carlo: dict | None) -> dict[str, dict]:
    """mcq2 (A1): ein Eintrag der Nachbewertung gehoert nur zur Simulation mit
    derselben Erfolgs-Wkt. (Zaehler/Nenner je Ziel); bei Abweichung «nicht
    verfügbar» (nie eine Zahl einer anderen Rechnung). Ohne Simulation keine
    Aussage (wie Seed/Pfade, ``goal_shortfall_snapshot_matches_simulation``);
    jeder Kanal, der die Zahl zeigt, uebergibt die Simulation. mcq3 (B1): ohne
    Simulation (gesperrter Faecher) bleibt kein Eintrag der Nachbewertung
    stehen -- fail-closed wie die Zielzeile (vorher unveraendert durchgereicht)."""
    if not isinstance(monte_carlo, dict) or not monte_carlo:
        return {goal_id: entry for goal_id, entry in entries.items() if entry.get("source") != "reevaluation"}
    summaries = {str(item.get("goal_id")): item for item in ((monte_carlo or {}).get("goal_summaries") or [])
                 if isinstance(item, dict)}
    out = {}
    for goal_id, entry in entries.items():
        if entry.get("source") == "reevaluation" and entry.get("evaluation_status") == "evaluated":
            counts = simulation_counts(summaries.get(goal_id))
            if counts is None or not goal_shortfall_bound_to(entry, source="reevaluation",
                                                             probability=counts[0] / counts[1]):
                _analysis_logger.warning("Fehlbetrag %s passt nicht zur Nachbewertung: nicht verfuegbar", goal_id)
                continue
        out[goal_id] = entry
    return out


def _with_read_cost_origin(entries: dict[str, dict], monte_carlo: dict | None) -> dict[str, dict]:
    """fee6b: das eingefrorene Kosten-Etikett des Fehlbetrags nennt die beim
    Lesen belegte Herkunft der Strategie-Kostenbasis (dieselbe wie Prognose
    und Backtest, ``core.fee_agreement.strategy_cost_basis_origin``); Zahlen
    und Hash-Grundlage bleiben unveraendert."""
    cost = monte_carlo.get("cost_basis") if isinstance(monte_carlo, dict) else None
    if not isinstance(cost, dict) or cost.get("status") != FORECAST_COST_NET:
        return entries
    out = {}
    for goal_id, entry in entries.items():
        basis = entry.get("cost_basis") if isinstance(entry.get("cost_basis"), dict) else {}
        label = basis.get("cost_basis_label")
        if isinstance(label, str) and label:
            entry = {**entry, "cost_basis": {**basis, "cost_basis_label": current_forecast_cost_text(
                label, cost.get("fee_origin"))}}
        out[goal_id] = entry
    return out


def _stored_individual_probabilities(rows: list) -> dict[str, float]:
    """goal_id -> gespeicherte zielindividuelle Erfolgswahrscheinlichkeit
    (dieselbe Auswahl wie ``goal_success_status.canonical_success_by_goal``:
    nur ``priority_funded``, ausserhalb des Horizonts keine Messung)."""
    out: dict[str, float] = {}
    for row in rows:
        if not isinstance(row, dict) or str(row.get("evaluation_scope") or "").strip() != INDIVIDUAL_SCOPE:
            continue
        if row.get("outside_simulation_horizon") or row.get("status") == "ausserhalb_horizont":
            continue
        try:
            probability = float(row.get("probability"))
        except (TypeError, ValueError):
            continue
        goal_id = str(row.get("goal_id") or "")
        if goal_id and math.isfinite(probability):
            out[goal_id] = max(0.0, min(1.0, probability))
    return out


def apply_goal_shortfall_snapshot(goal_analysis: list[dict], allocation, monte_carlo: dict | None = None) -> list[dict]:
    """App-Zeilen: Fehlbetrag aus dem gespeicherten Snapshot statt aus der
    Simulation des Lesezeitpunkts (``goal_shortfall``; fehlt der Snapshot fuer
    ein Ziel: None = in diesem Kanal nicht verfuegbar, nie 0). H-310c: nur,
    wenn der Eintrag zur gezeigten Erfolgswahrscheinlichkeit derselben Zeile
    gehoert (Quelle und Wert)."""
    entries = bound_goal_shortfall_snapshot(allocation, monte_carlo)
    amount, percent = _goal_value_formatters_of(allocation)
    out = []
    for row in goal_analysis:
        entry = entries.get(str(row.get("goal_id") or ""))
        if entry is not None and not goal_shortfall_bound_to(
                entry, source=row.get("success_probability_source"), probability=row.get("success_probability")):
            entry = None
        out.append({**row, "goal_shortfall": entry, **goal_value_display(
            row, amount=amount, percent=percent, return_bps=row.get("target_return_bps"))})
    return out


def _goal_value_formatters_of(allocation) -> tuple:
    # zielwk2 (CIO 3/7): Zielwert-Text wie Bericht und Anlagestrategie.
    return goal_value_formatters(str(getattr(getattr(allocation, "mandate", None), "base_currency", None) or "CHF"))


def current_goal_shortfall_rows(current_goal_analysis: list[dict], allocation=None) -> list[dict]:
    """IST-Zeilen (heutige Anlage) haben dieselben Schluessel wie die
    SOLL-Zeilen; der Fehlbetrags-Snapshot gilt nur fuer die gespeicherte
    Soll-Allokation, deshalb ``goal_shortfall`` = None (nicht verfuegbar, nie 0).
    zielwk3: der Zielwert ist eine Eigenschaft des Ziels (nicht der Anlage) --
    IST traegt denselben ``target_value_parts``/``_text`` wie SOLL."""
    amount, percent = _goal_value_formatters_of(allocation)
    return [{**row, "goal_shortfall": None, **goal_value_display(
        row, amount=amount, percent=percent, return_bps=row.get("target_return_bps"))}
        for row in current_goal_analysis or []]


INTEGRITY_HINT_LABEL = "Zielanalyse nicht verifizierbar"
INTEGRITY_HINT_TEXT = (
    "Die gespeicherte Zielanalyse dieser Strategie stimmt nicht mit ihrem "
    "Integritaetsnachweis ueberein und wird deshalb nicht angezeigt. "
    "Bitte die Strategie neu berechnen."
)


def analysis_integrity_report(allocation) -> dict:
    """Status von Zielanalyse und Shadow-Container fuer den UI-Hinweis.

    Wirft nie: eine Gate-Verletzung (auch eine manipulierte Referenz oder
    Methodik) erscheint als ``integrity_mismatch`` der jeweils gebundenen
    Analyse.
    """
    constraints = _stored_constraints(allocation)
    try:
        _gate(allocation)
        gate_error = None
    except (AttributeError, TypeError, ValueError) as exc:
        gate_error = str(exc)
    goal = goal_analysis_status(allocation, constraints)
    shadow = shadow_analysis_status(allocation, constraints)
    if gate_error is not None:
        if goal not in (STATUS_LEGACY_UNBOUND, STATUS_NOT_APPLICABLE):
            goal = STATUS_INTEGRITY_MISMATCH
        if shadow not in (STATUS_LEGACY_UNBOUND, STATUS_NOT_APPLICABLE):
            shadow = STATUS_INTEGRITY_MISMATCH
    needs_attention = STATUS_INTEGRITY_MISMATCH in (goal, shadow)
    return {
        "target_allocation_id": str(getattr(allocation, "id", "") or ""),
        "goal_analysis": goal,
        "shadow_analysis": shadow,
        "needs_attention": needs_attention,
        "label": INTEGRITY_HINT_LABEL if needs_attention else None,
        "text": INTEGRITY_HINT_TEXT if needs_attention else None,
    }


def bound_goal_achievability_json(allocation) -> str | None:
    """Gespeicherte Zielanalyse fuer lesende Kanaele, nur wenn gebunden.

    Bestand ohne Referenz: unveraendert wie bisher. Mit Referenz: volles
    Integritaets-Gate (Context-Hash + Ergebnis-Hash); jede Verletzung liefert
    ``None`` -- kein Kanal publiziert dann Zielzeilen.
    """
    return _bound_raw(allocation, "goal_achievability_json", CONSTRAINTS_KEY, "Zielanalyse")
