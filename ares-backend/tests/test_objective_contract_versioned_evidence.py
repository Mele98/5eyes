"""OPTIMIZER-OBJECTIVE-CONTRACT-FREEZE-001: versionierter, persistierter Vertrag.

Uebernommene unabhaengige Reproducer (ohne xfail, Backend per Struktur):

- Re-Audit 2026-10-14: der Hash bindet die wirksamen Haertegrad-Multiplikatoren;
  Modellbasis und OptimizerRun persistieren Version und Hash.
- Review PR #659 (Restbefund B): ein geaendertes Hashschema traegt eine neue
  Kennung; dazu der dort gruen gefuehrte statische Zeuge.

Danach die Pflichtregressionen: historische V2-Evidence beider Schemas wird
unveraendert als V2 verifiziert, neue Laeufe tragen V3, unbekannt/fehlend/
manipuliert ist fail-closed, Modellbasis und OptimizerRun sind aneinander
gebunden.
"""
from __future__ import annotations

import copy
import inspect
import json
import sys
from pathlib import Path

import pytest

BACKEND_ROOT = next(
    p for p in Path(__file__).resolve().parents
    if (p / "services" / "optimizer" / "objective_contract.py").is_file()
)
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from services.optimizer import objective  # noqa: E402
from services.optimizer.objective_contract import (  # noqa: E402
    ObjectiveContractV1,
    ObjectiveContractV2,
    ObjectiveContractV3,
    ObjectiveContractV4,
    resolve_objective_contract,
    verify_objective_contract_evidence,
)
from services.portfolio_engine_model_basis import (  # noqa: E402
    _build_allocation_model_basis,
)
from services.portfolio_engine_optimizer_integration import (  # noqa: E402
    _persist_optimizer_run,
)

HISTORY = json.loads(
    (BACKEND_ROOT / "tests" / "fixtures" / "objective_contract_v2_history.json")
    .read_text(encoding="utf-8")
)["entries"]


# --------------------------------------------------------------------------
# Reproducer (Re-Audit 2026-10-14)
# --------------------------------------------------------------------------


def test_contract_hash_binds_effective_hardness_multiplier_math(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A hash claiming exact mathematics must change when 10x becomes 11x."""
    before = ObjectiveContractV1(
        objective_mode="goal_shortfall",
        goal_weighting_mode="hardness",
    )

    monkeypatch.setitem(objective.HARDNESS_WEIGHT, "hart", 11.0)
    after = ObjectiveContractV1(
        objective_mode="goal_shortfall",
        goal_weighting_mode="hardness",
    )

    assert before.contract_hash != after.contract_hash
    assert before.as_evidence() != after.as_evidence()


def test_productive_persistence_emits_versioned_objective_contract_evidence() -> None:
    """The run/TA evidence graph must persist version, fields and contract hash."""
    model_basis_source = inspect.getsource(_build_allocation_model_basis)
    optimizer_run_source = inspect.getsource(_persist_optimizer_run)

    required_tokens = {
        "objective_contract_version",
        "objective_contract_hash",
    }
    # Uebernahme-Korrektur: der Reproducer schrieb
    # ``required_tokens.difference(source)``. ``set.difference`` iteriert einen
    # String zeichenweise; ein mehrbuchstabiges Token wird so nie entfernt und
    # der Test waere fuer JEDEN Quelltext rot (unerfuellbar). Gemeint ist
    # "Token kommt im Quelltext vor" -- genau das prueft die Mengenbildung.
    missing_from_model_basis = {t for t in required_tokens if t not in model_basis_source}
    missing_from_optimizer_run = {t for t in required_tokens if t not in optimizer_run_source}

    assert not missing_from_model_basis, (
        "allocation model basis omits ObjectiveContract evidence: "
        f"{sorted(missing_from_model_basis)}"
    )
    assert not missing_from_optimizer_run, (
        "OptimizerRun persistence omits ObjectiveContract evidence: "
        f"{sorted(missing_from_optimizer_run)}"
    )


# --------------------------------------------------------------------------
# Reproducer (Review PR #659, Restbefund B + statischer Zeuge)
# --------------------------------------------------------------------------


def test_changed_objective_contract_schema_must_use_a_new_version():
    """A version identifier may not describe two incompatible hash schemas."""
    current = ObjectiveContractV2(
        objective_mode="goal_shortfall",
        goal_weighting_mode="hardness",
    )
    assert current.contract_hash != (
        "78419c3e53c3d9959e69ea1d756738f7ce6d7f1cb0703389ae67c8bea0bcb8eb"
    )
    assert len(current.as_evidence()) == 28

    active = resolve_objective_contract()
    assert active.version != "objective-contract-v2"
    assert type(active) is not ObjectiveContractV2


def test_failure_distribution_is_bound_by_versioned_result_hash():
    """Frueher Zeuge der offenen Luecke (kein Ergebnis-Parameter); seit
    GOAL-ANALYSIS-INTEGRITY-001 bindet ein versionierter Ergebnis-Hash die
    Zielanalyse (nicht das veraenderliche JSON selbst). Verhalten:
    tests/test_goal_analysis_integrity_binding.py."""
    from services.portfolio_engine_allocation_integrity import (
        allocation_context_hash_for,
    )

    parameters = inspect.signature(allocation_context_hash_for).parameters
    assert "goal_achievability" not in parameters
    assert "analysis_result_hash" in parameters


# --------------------------------------------------------------------------
# Pflichtregressionen
# --------------------------------------------------------------------------


@pytest.mark.parametrize("entry", HISTORY, ids=lambda e: e["evidence"]["objective_contract_hash"][:8])
def test_historical_v2_evidence_replays_as_v2_with_its_own_hash(entry):
    result = verify_objective_contract_evidence(copy.deepcopy(entry["evidence"]))
    assert result["status"] == "verified", result
    assert result["objective_contract_version"] == "objective-contract-v2"
    assert result["objective_contract_hash"] == entry["evidence"]["objective_contract_hash"]


def test_both_v2_schemas_are_distinguished():
    schemas = {
        verify_objective_contract_evidence(e["evidence"])["schema"]: e["evidence"]
        for e in HISTORY
    }
    assert set(schemas) == {"v2_policy_22", "v2_policy_24"}
    base = next(e["evidence"] for e in HISTORY if e["source_commit"] == "61077c041edf"
                and e["evidence"]["goal_weighting_mode"] == "hardness")
    assert base["objective_contract_hash"] == (
        "78419c3e53c3d9959e69ea1d756738f7ce6d7f1cb0703389ae67c8bea0bcb8eb"
    )
    assert len(base) == 26


def test_v2_class_is_unchanged_for_its_current_schema():
    """Die V2-Klasse traegt weiter ihr 24-Felder-Schema und Hashrezept."""
    v2 = ObjectiveContractV2(objective_mode="goal_shortfall", goal_weighting_mode="hardness")
    develop = next(e["evidence"] for e in HISTORY if e["source_commit"] == "5461aa705ec7")
    assert set(v2.as_evidence()) == set(develop)
    result = verify_objective_contract_evidence(v2.as_evidence())
    assert (result["status"], result["schema"]) == ("verified", "v2_policy_24")


def test_new_runs_resolve_v4_and_never_v2_or_v3():
    # Engine v15 (WISH-GOAL-SOFT-TRADEOFF-001): V4; V3 bleibt verifizierbar.
    contract = resolve_objective_contract()
    assert type(contract) is ObjectiveContractV4
    assert type(contract) is not ObjectiveContractV3
    evidence = contract.as_evidence()
    assert evidence["objective_contract_version"] == "objective-contract-v4"
    assert verify_objective_contract_evidence(evidence)["status"] == "verified"
    v2 = ObjectiveContractV2(
        objective_mode=contract.objective_mode,
        goal_weighting_mode=contract.goal_weighting_mode,
    )
    assert contract.contract_hash != v2.contract_hash
    with pytest.raises(Exception):
        ObjectiveContractV3(
            objective_mode="goal_shortfall", goal_weighting_mode="hardness",
            version="objective-contract-v2",
        )


def _v3_evidence() -> dict:
    return ObjectiveContractV3(
        objective_mode="goal_shortfall", goal_weighting_mode="hardness",
    ).as_evidence()


def test_unknown_version_is_blocked():
    evidence = _v3_evidence()
    evidence["objective_contract_version"] = "objective-contract-v9"
    assert verify_objective_contract_evidence(evidence)["status"] == "unknown_version"


@pytest.mark.parametrize("mutation", [
    "drop_field", "extra_field", "tamper_value", "tamper_weight", "tamper_hash",
    "v3_relabelled_as_v2", "bad_mode", "nan_value",
])
def test_tampered_or_incomplete_evidence_is_corrupt(mutation):
    evidence = _v3_evidence()
    if mutation == "drop_field":
        evidence.pop("goal_evaluation_scope")
    elif mutation == "extra_field":
        evidence["new_policy"] = "x"
    elif mutation == "tamper_value":
        evidence["chance_penalty_weight"] = 2.0
    elif mutation == "tamper_weight":
        evidence["hardness_weights"]["hart"] = 11.0
    elif mutation == "tamper_hash":
        evidence["objective_contract_hash"] = "0" * 64
    elif mutation == "v3_relabelled_as_v2":
        evidence["objective_contract_version"] = "objective-contract-v2"
    elif mutation == "bad_mode":
        evidence["objective_mode"] = "no_such_mode"
    elif mutation == "nan_value":
        evidence["goal_erosion_z"] = float("nan")
    assert verify_objective_contract_evidence(evidence)["status"] == "corrupt"


def test_missing_evidence_is_unverifiable_not_current():
    result = verify_objective_contract_evidence(None)
    assert result["status"] == "unverifiable"
    assert result["objective_contract_hash"] is None


def test_v1_evidence_binds_multipliers_and_verifies(monkeypatch):
    v1 = ObjectiveContractV1(objective_mode="goal_shortfall", goal_weighting_mode="hardness")
    evidence = v1.as_evidence()
    assert evidence["hardness_weights"] == {"hart": 10.0, "opportunistisch": 0.2, "primaer": 1.0}
    assert verify_objective_contract_evidence(evidence)["status"] == "verified"
    # Der Vertrag ist eingefroren: eine spaetere Aenderung des Mappings
    # aendert weder den gebauten Vertrag noch seinen Nachweis.
    monkeypatch.setitem(objective.HARDNESS_WEIGHT, "hart", 11.0)
    assert v1.as_evidence() == evidence


def test_json_roundtrip_keeps_hash_verifiable():
    evidence = json.loads(json.dumps(_v3_evidence(), sort_keys=True))
    assert verify_objective_contract_evidence(evidence)["status"] == "verified"


# --------------------------------------------------------------------------
# Bindung Modellbasis <-> OptimizerRun
# --------------------------------------------------------------------------


class _Run:
    def __init__(self, evidence: dict | None):
        self.objective_contract_version = (evidence or {}).get("objective_contract_version")
        self.objective_contract_hash = (evidence or {}).get("objective_contract_hash")
        self.objective_contract_json = json.dumps(evidence) if evidence else None


def _basis(evidence: dict | None) -> dict:
    return {"optimization": {
        "basis_id": "stochastic_decision_v2",
        "objective_contract": evidence,
        "objective_contract_version": (evidence or {}).get("objective_contract_version"),
        "objective_contract_hash": (evidence or {}).get("objective_contract_hash"),
    }}


def test_model_basis_and_run_with_same_contract_are_bound():
    from services.allocation_evidence_replay import objective_contract_replay

    evidence = _v3_evidence()
    result = objective_contract_replay(_basis(evidence), _Run(evidence))
    assert result["status"] == "verified"
    assert result["optimizer_run_bound"] is True


def test_run_with_another_contract_blocks():
    from services.allocation_evidence_replay import objective_contract_replay

    evidence = _v3_evidence()
    other = ObjectiveContractV3(
        objective_mode="goal_shortfall", goal_weighting_mode="equal",
    ).as_evidence()
    assert objective_contract_replay(_basis(evidence), _Run(other))["status"] == "corrupt"


def test_flat_basis_anchor_must_match_block():
    from services.allocation_evidence_replay import objective_contract_replay

    basis = _basis(_v3_evidence())
    basis["optimization"]["objective_contract_hash"] = "f" * 64
    assert objective_contract_replay(basis, None)["status"] == "corrupt"


def test_legacy_basis_states():
    from services.allocation_evidence_replay import objective_contract_replay

    # Bestand ohne jeden Vertragsnachweis.
    assert objective_contract_replay({"optimization": {"basis_id": "x"}}, None)["status"] == (
        "unverifiable"
    )
    # Moderne Basis ohne Solver-Lauf.
    assert objective_contract_replay(_basis(None), None)["status"] == "not_applicable"
    # Aeltere stochastische Basis: V2 nur im Resampling-Audit -> als V2 verifiziert.
    legacy = {"optimization": {"resampling": {"objective_contract": HISTORY[2]["evidence"]}}}
    result = objective_contract_replay(legacy, None)
    assert result["status"] == "verified"
    assert result["source"] == "model_basis_resampling"
    assert result["objective_contract_version"] == "objective-contract-v2"


# --------------------------------------------------------------------------
# A-11 / Codex-Entscheid H-287: Bewertungsvertrag und Engine-ID angehoben --
# Altentscheid unveraendert replayen, Neuberechnung neue Version, neuer Hash
# --------------------------------------------------------------------------

V4_HISTORY = json.loads(
    (BACKEND_ROOT / "tests" / "fixtures" / "objective_contract_v4_history.json")
    .read_text(encoding="utf-8")
)["entries"]
PRE_A11_HASH = "6d4c98f9e730c48abcae43118ef4c77c28cd841811981b70a8cb72d07cbd03f7"


def test_decision_stored_before_a11_replays_unchanged():
    """Der Nachweis eines vor A-11 gespeicherten Entscheids (Engine v18,
    Scope-Vertrag v1, Screen v6; aus dem Produktcode von 2ee3501f) wird aus
    seinen gespeicherten Feldern verifiziert -- mit seinem eigenen Hash,
    gebunden an Modellbasis und Lauf, ohne Neuversiegelung."""
    from services.allocation_evidence_replay import objective_contract_replay

    entry = V4_HISTORY[0]
    stored = entry["evidence"]
    assert entry["engine_version"] == "saa_resampled_v18"
    assert stored["goal_scope_replay_policy"] == "direct_crn_replay_per_rank_v1"
    assert stored["goal_reachability_policy"] == "goal_reachability_screen_v6_local_search_no_auto_demotion"
    assert stored["objective_contract_hash"] == PRE_A11_HASH
    before = copy.deepcopy(stored)
    result = verify_objective_contract_evidence(stored)
    assert result["status"] == "verified", result
    assert result["objective_contract_hash"] == PRE_A11_HASH
    assert stored == before  # nichts umgeschrieben
    replay = objective_contract_replay(_basis(stored), _Run(stored))
    assert replay["status"] == "verified" and replay["optimizer_run_bound"] is True
    assert replay["objective_contract_hash"] == PRE_A11_HASH


def test_new_calculation_carries_the_new_contract_engine_and_hash():
    """Eine Neuberechnung traegt Scope-Vertrag v2, Screen v7, Engine v19 und
    einen anderen fachlichen Hash; genau diese Felder unterscheiden sie vom
    Altentscheid (gleiches Schema objective-contract-v4)."""
    from services.optimizer.solver import OPTIMIZER_ENGINE_VERSION

    stored = V4_HISTORY[0]["evidence"]
    current = resolve_objective_contract().as_evidence()
    assert OPTIMIZER_ENGINE_VERSION == "saa_resampled_v19"
    assert current["goal_scope_replay_policy"] == "direct_crn_replay_per_rank_v2"
    assert current["objective_contract_version"] == stored["objective_contract_version"]
    assert set(current) == set(stored)
    assert {key for key in stored if stored[key] != current[key]} == {
        "goal_scope_replay_policy", "goal_reachability_policy", "objective_contract_hash",
    }
    assert current["objective_contract_hash"] != PRE_A11_HASH
    assert verify_objective_contract_evidence(current)["status"] == "verified"


def test_old_decision_cannot_be_resealed_or_bound_to_a_new_run():
    """Keine kosmetische Neuversiegelung: ein Altnachweis mit umgeschriebener
    Kennung ist ``corrupt``, und ein Lauf unter dem neuen Vertrag bindet nicht
    an eine Modellbasis unter dem alten."""
    from services.allocation_evidence_replay import objective_contract_replay

    stored = V4_HISTORY[0]["evidence"]
    current = resolve_objective_contract().as_evidence()
    relabelled = {**stored, "goal_scope_replay_policy": current["goal_scope_replay_policy"]}
    assert verify_objective_contract_evidence(relabelled)["status"] == "corrupt"
    assert objective_contract_replay(_basis(stored), _Run(current))["status"] == "corrupt"


def test_content_seed_of_a_new_calculation_differs_from_the_stored_engine(monkeypatch):
    """Die Engine-ID steht im Inhalts-Seed: derselbe Fall zieht unter v19
    einen anderen Wuerfel als unter v18 (reproduzierbare Modelle bleiben je
    Engine-ID unterscheidbar)."""
    tests_dir = str(BACKEND_ROOT / "tests")
    if tests_dir not in sys.path:
        sys.path.insert(0, tests_dir)
    from mortality.test_optimizer_context import _MockCMA
    from services.optimizer import solver
    from services.optimizer.scenario_engine import scenario_inputs_from_cma

    def seed():
        return solver.optimizer_content_seed(
            scenario_inputs=scenario_inputs_from_cma(_MockCMA()), goals=[], score_x10=50,
            horizon_years=10, scenario_horizon_years=10, n_paths=200,
        )

    new = seed()
    monkeypatch.setattr(solver, "OPTIMIZER_ENGINE_VERSION", "saa_resampled_v18")
    assert seed() != new
