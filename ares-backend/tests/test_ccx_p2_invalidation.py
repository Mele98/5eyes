"""CCX-P2 Invalidation und Staleness -- Pflichtregressionen (Vertrag 2026-11-13 §5).

Abgedeckt (SQLite, echter Finalisierungspfad):

* Versiegelung schreibt je Abhaengigkeit eine Kante und setzt FRESH; leere
  Pflicht-Inputgruppe -> UNKNOWN (unknown != fresh).
* Jede Abhaengigkeit einzeln mutiert -> Ereignis (Sequenz 1) + STALE im selben
  Commit + Audit ``ccx.envelope.invalidated`` (zentraler Mutation Hook).
* Wiederholungsmutation idempotent; Rueckkehr zu A erzeugt keinen FRESH-Status.
* Gate: STALE -> CCX_INPUT_STALE, UNKNOWN -> CCX_FRESHNESS_UNKNOWN (Audit,
  kein Fallback); Pull-Pruefung findet Mutationen am Hook vorbei.
* Wettlauf Mutation <-> Versiegelung (CCX_INVALIDATION_RACE), verspaetetes
  Ergebnis A nach Wechsel zu B (CCX_RESULT_SUPERSEDED), parallele Mutationen
  mit eindeutiger, lueckenloser invalidation_sequence.
* Trigger: Frische-Uebergaenge, append-only, kein REPLACE/UPSERT, Mandant.
* Consumer: allocation_inputs_stale, Dokumentarchiv, Cache-Scope, Statusroute.
* CCX-01/CCX-06-Adapter, Migration (genau ein Head, up/down/up, Paritaet).

PostgreSQL (RLS, Trigger, echte parallele Transaktionen):
``tests/test_postgres_ccx_p2_invalidation_live.py``.

Aufteilung (CI-1, H-344/H-346; Tests unveraendert, nur verschoben): diese Datei
enthaelt die gemeinsamen Helfer, die Versiegelung und die Einzelmutationen.
Gate/Pull, Wettlauf und Consumer: ``test_ccx_p2_invalidation_gate_race_consumer.py``;
Trigger: ``test_ccx_p2_invalidation_trigger.py``; Adapter, Migration und
Nachtraege N-908: ``test_ccx_p2_invalidation_schema_signatures.py``. Grund: mit
``--dist loadfile`` lief die ganze Datei (66 Tests, bis 43 min) auf einem Worker.
"""
from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy import text

from core.reason_codes import DomainError
from tests.test_ccx_p1_snapshot_hash import _audit, _finalizable_run, _finalize
from tests.test_optimizer_shadow_mode import session_factory  # noqa: F401

CCX_P2_REV = "d868f4eaa028"
CCX_P1_REV = "2c62f9012c73"
BACKEND = Path(__file__).resolve().parents[1]
NOW = "2026-11-14T00:00:00.000000Z"


def _sealed(session_factory, suffix):
    advisor_id, mid, aid, run_id = _finalizable_run(session_factory, suffix)
    result = _finalize(session_factory, advisor_id, mid, run_id)
    return advisor_id, mid, aid, run_id, result.advisory_envelope_id


def _envelope(db, envelope_id):
    return db.execute(text(
        "SELECT status, freshness_status, stale_at, stale_reason_code, optimistic_version "
        "FROM advisory_decision_envelopes WHERE id = :e"), {"e": envelope_id}).one()


def _events(db, envelope_id):
    return db.execute(text(
        "SELECT invalidation_sequence, source_kind, source_object_id, old_hash, new_hash, reason_code, "
        "created_by, mandate_id, tenant_id FROM advisory_invalidation_events WHERE envelope_id = :e "
        "ORDER BY invalidation_sequence"), {"e": envelope_id}).all()


def _gate(db, mid, advisor_id):
    from models.mandates import Mandate
    from models.users import User
    from services.advisory_decision_envelope import current_verified_envelope

    return current_verified_envelope(db, mandate=db.get(Mandate, mid), user=db.get(User, advisor_id))


# ── Versiegelung: Kanten und FRESH ───────────────────────────────────────────


def test_seal_writes_one_edge_per_dependency_and_is_fresh(session_factory):
    from models.snapshots import DEPENDENCY_KINDS
    from services.effective_input_manifest import components_from_parts, DependencyPart

    advisor_id, mid, _aid, _run, envelope_id = _sealed(session_factory, "edges")
    with session_factory() as db:
        row = _envelope(db, envelope_id)
        assert (row.status, row.freshness_status, row.stale_at, row.stale_reason_code) == (
            "SEALED", "FRESH", None, None)
        edges = db.execute(text(
            "SELECT dependency_kind, dependency_object_id, dependency_version, dependency_hash, tenant_id "
            "FROM advisory_dependency_edges WHERE envelope_id = :e"), {"e": envelope_id}).all()
        # C-COMP-02: je gebundenem Produktnachweis eine eigene Kante.
        single = [e.dependency_kind for e in edges if e.dependency_kind != "product_evidence"]
        assert sorted(single) == sorted(set(DEPENDENCY_KINDS) - {"product_evidence"})
        assert {e.dependency_object_id for e in edges if e.dependency_kind == "product_evidence"} == {
            r[0] for r in db.execute(text("SELECT id FROM product_evidence_items WHERE status = 'approved'"))}
        assert all(len(e.dependency_hash) == 64 for e in edges)
        manifest = db.execute(text(
            "SELECT * FROM advisory_effective_input_manifests m JOIN advisory_envelope_bindings b "
            "ON b.object_id = m.id WHERE b.envelope_id = :e AND b.binding_kind = 'effective_input_manifest'"),
            {"e": envelope_id}).mappings().one()
        parts = [DependencyPart(e.dependency_kind, e.dependency_object_id, e.dependency_version,
                                e.dependency_hash) for e in edges]
        # Kanten sind exakt die Kind-Hashes des versiegelten Manifests.
        for name, value in components_from_parts(parts).items():
            assert manifest[name] == value, name
        view = _gate(db, mid, advisor_id)
        assert view["freshness_status"] == "FRESH"


def test_empty_required_input_group_seals_unknown_never_fresh(session_factory, monkeypatch):
    """Leere Pflicht-Inputgruppe -> UNKNOWN. Ohne Ziele/Risikoprofil/Policy
    blockt bereits die Finalisierungsvalidierung (P0) bzw. das P1-Manifest
    (ManifestIncomplete); hier wird deshalb eine leere Benchmark-Gruppe in der
    Kantenlesung simuliert (alle anderen Teile echt)."""
    from dataclasses import replace

    import services.effective_input_manifest as manifest
    from services.effective_input_manifest import REQUIRED_DEPENDENCY_KINDS, empty_required_kinds

    assert REQUIRED_DEPENDENCY_KINDS >= {"risk", "cma", "optimizer_policy", "constraints", "benchmark"}
    advisor_id, mid, _aid, run_id = _finalizable_run(session_factory, "emptyreq")
    real = manifest.collect_dependency_parts

    def without_benchmark(db, **kw):  # Policy ohne Hausmatrix-Zeilen
        return [replace(p, row_count=0) if p.kind == "benchmark" else p for p in real(db, **kw)]

    monkeypatch.setattr(manifest, "collect_dependency_parts", without_benchmark)
    result = _finalize(session_factory, advisor_id, mid, run_id)
    with session_factory() as db:
        assert _envelope(db, result.advisory_envelope_id).freshness_status == "UNKNOWN"
        with pytest.raises(DomainError) as caught:
            _gate(db, mid, advisor_id)
    assert caught.value.reason_code == "CCX_FRESHNESS_UNKNOWN"


# ── Jede Abhaengigkeit einzeln mutieren ──────────────────────────────────────


def _mutate_goal(db, ids):
    from models.wealth import Goal
    goal = db.query(Goal).filter(Goal.mandate_id == ids["mid"], Goal.rank == 1).one()
    goal.target_amount_rappen += 100
    return "goals", goal.id


def _mutate_cashflow(db, ids):
    from models.wealth import Cashflow
    row = db.query(Cashflow).filter(Cashflow.client_id == ids["cid"]).first()
    row.amount_rappen += 100
    return "cashflows", row.id


def _insert_inflow(db, ids):
    from database import new_uuid
    from models.wealth import WealthInflow
    row = WealthInflow(id=new_uuid(), client_id=ids["cid"], label="Erbe", source_type="Erbschaft",
                       amount_rappen=10_000_00, expected_year=2030, created_at=NOW, updated_at=NOW)
    db.add(row)
    return "wealth_inflows", row.id


def _mutate_position(db, ids):
    from models.wealth import WealthPosition
    row = db.query(WealthPosition).filter(WealthPosition.client_id == ids["cid"]).first()
    row.current_value_rappen += 100
    return "positions", row.id


def _mutate_risk(db, ids):
    from models.profiling import RiskAssessment
    row = db.get(RiskAssessment, ids["aid"])
    row.investment_horizon_years = 14
    return "risk", row.id


def _mutate_risk_answer(db, ids):
    from models.profiling import RiskAssessmentAnswer
    row = db.query(RiskAssessmentAnswer).filter(RiskAssessmentAnswer.assessment_id == ids["aid"]).first()
    row.answer_points = (row.answer_points or 0) + 1
    return "risk", row.id


def _mutate_mandate(db, ids):
    from models.mandates import Mandate
    row = db.get(Mandate, ids["mid"])
    row.mandate_number = row.mandate_number + "x"
    return "mandate", row.id


def _mutate_client(db, ids):
    from models.clients import Client
    row = db.get(Client, ids["cid"])
    # KN-B / E2E2-04: Notizen sind nicht mehr Teil des Siegels; der Zivilstand schon.
    row.civil_status = "verheiratet" if row.civil_status != "verheiratet" else "ledig"
    return "client", row.id


def _mutate_allocation(db, ids):
    from models.allocation import TargetAllocation
    row = db.get(TargetAllocation, ids["ta"])
    row.band_equities_max_bps = row.band_equities_max_bps - 1
    return "constraints", row.id


def _mutate_cma(db, ids):
    from models.allocation import CapitalMarketAssumption
    row = db.get(CapitalMarketAssumption, ids["cma"])
    row.notes = (row.notes or "") + " geaendert"
    return "cma", row.id


def _mutate_policy(db, ids):
    from models.allocation import OptimizerPolicy
    row = db.get(OptimizerPolicy, ids["policy"])
    row.notes = (row.notes or "") + " geaendert"
    return "optimizer_policy", row.id


def _mutate_house_matrix(db, ids):
    from models.allocation import HouseMatrix
    row = db.query(HouseMatrix).filter(HouseMatrix.policy_id == ids["policy"]).first()
    row.profile_name = row.profile_name + " v2"
    return "benchmark", row.id


def _insert_run_holding(db, ids):
    from database import new_uuid
    from models.review import RecommendationHolding, RecommendationPosition
    position = db.query(RecommendationPosition).filter(RecommendationPosition.run_id == ids["run"]).first()
    row = RecommendationHolding(id=new_uuid(), run_id=ids["run"], recommendation_position_id=position.id,
                                product_id=position.product_id, created_at=NOW, updated_at=NOW)
    db.add(row)
    return "run_holdings", row.id


MUTATIONS = [
    _mutate_goal, _mutate_cashflow, _insert_inflow, _mutate_position, _mutate_risk, _mutate_risk_answer,
    _mutate_mandate, _mutate_client, _mutate_allocation, _mutate_cma, _mutate_policy, _mutate_house_matrix,
    _insert_run_holding,
]


def _ids(session_factory, suffix):
    advisor_id, mid, aid, run_id, envelope_id = _sealed(session_factory, suffix)
    with session_factory() as db:
        row = db.execute(text(
            "SELECT m.client_id, r.target_allocation_id, r.capital_market_assumptions_id, t.policy_id "
            "FROM mandates m JOIN recommendation_runs r ON r.mandate_id = m.id "
            "JOIN target_allocations t ON t.id = r.target_allocation_id WHERE r.id = :r"), {"r": run_id}).one()
    return {"advisor": advisor_id, "mid": mid, "aid": aid, "run": run_id, "envelope": envelope_id,
            "cid": row[0], "ta": row[1], "cma": row[2], "policy": row[3]}


@pytest.mark.parametrize("mutate", MUTATIONS, ids=[m.__name__ for m in MUTATIONS])
def test_each_dependency_mutation_invalidates_in_same_commit(session_factory, mutate):
    ids = _ids(session_factory, "dep-" + mutate.__name__[-8:])
    with session_factory() as db:
        db.info["ares_actor_user_id"] = ids["advisor"]
        kind, object_id = mutate(db, ids)
        db.commit()
    with session_factory() as db:
        row = _envelope(db, ids["envelope"])
        assert (row.status, row.freshness_status, row.stale_reason_code) == ("SEALED", "STALE", "CCX_INPUT_STALE")
        assert row.stale_at and row.optimistic_version == 3
        events = _events(db, ids["envelope"])
        assert [(e.invalidation_sequence, e.source_kind, e.source_object_id) for e in events] == [
            (1, kind, object_id)]
        assert events[0].created_by == ids["advisor"] and events[0].mandate_id == ids["mid"]
        assert events[0].reason_code == "CCX_INPUT_STALE"
        audit = _audit(db, "ccx.envelope.invalidated")
        assert len(audit) == 1 and audit[0].record_id == ids["envelope"] and audit[0].mandate_id == ids["mid"]
        assert "invalidation_sequence=1" in audit[0].new_value and f"source_kind={kind}" in audit[0].new_value
        assert audit[0].tenant_id == events[0].tenant_id
        with pytest.raises(DomainError) as caught:
            _gate(db, ids["mid"], ids["advisor"])
        assert caught.value.reason_code == "CCX_INPUT_STALE"


def test_rolled_back_mutation_leaves_no_event_and_stays_fresh(session_factory):
    ids = _ids(session_factory, "rollback")
    with session_factory() as db:
        _mutate_goal(db, ids)
        db.flush()
        assert _envelope(db, ids["envelope"]).freshness_status == "STALE"  # gleiche Transaktion
        db.rollback()
    with session_factory() as db:
        assert _envelope(db, ids["envelope"]).freshness_status == "FRESH"
        assert _events(db, ids["envelope"]) == []
        assert _audit(db, "ccx.envelope.invalidated") == []


def test_unrelated_mandate_mutation_does_not_invalidate(session_factory):
    a = _ids(session_factory, "iso-a")
    b = _ids(session_factory, "iso-b")
    with session_factory() as db:
        _mutate_goal(db, b)
        db.commit()
    with session_factory() as db:
        assert _envelope(db, a["envelope"]).freshness_status == "FRESH"
        assert _envelope(db, b["envelope"]).freshness_status == "STALE"


def test_repeat_mutation_is_idempotent_and_return_to_a_stays_stale(session_factory):
    from models.wealth import Goal

    ids = _ids(session_factory, "repeat")
    with session_factory() as db:
        goal = db.query(Goal).filter(Goal.mandate_id == ids["mid"], Goal.rank == 1).one()
        original = goal.target_amount_rappen
        goal.target_amount_rappen = original + 500  # A -> B
        db.commit()
    with session_factory() as db:
        goal = db.query(Goal).filter(Goal.mandate_id == ids["mid"], Goal.rank == 1).one()
        goal.target_amount_rappen = original + 500  # B -> B: Leermutation
        goal.updated_at = "2099-01-01T00:00:00Z"  # updated_at ist fluechtig
        db.commit()
    with session_factory() as db:
        assert [e.invalidation_sequence for e in _events(db, ids["envelope"])] == [1]
        first = _envelope(db, ids["envelope"])
        goal = db.query(Goal).filter(Goal.mandate_id == ids["mid"], Goal.rank == 1).one()
        goal.target_amount_rappen = original  # B -> A
        db.commit()
    with session_factory() as db:
        row = _envelope(db, ids["envelope"])
        assert row.freshness_status == "STALE"  # keine Frische ohne neue Berechnung
        assert (row.stale_at, row.stale_reason_code) == (first.stale_at, first.stale_reason_code)
        assert [e.invalidation_sequence for e in _events(db, ids["envelope"])] == [1, 2]
        with pytest.raises(DomainError) as caught:
            _gate(db, ids["mid"], ids["advisor"])
        assert caught.value.reason_code == "CCX_INPUT_STALE"


def test_bulk_orm_update_invalidates_and_bulk_insert_is_refused(session_factory):
    from sqlalchemy import insert

    from models.wealth import Goal

    ids = _ids(session_factory, "bulk")
    with session_factory() as db:
        db.query(Goal).filter(Goal.mandate_id == ids["mid"]).update({"weight_bps": 4000})
        db.commit()
    with session_factory() as db:
        assert _envelope(db, ids["envelope"]).freshness_status == "STALE"
        assert {e.source_kind for e in _events(db, ids["envelope"])} == {"goals"}
        with pytest.raises(RuntimeError, match="CCX-P2"):
            db.execute(insert(Goal), [{"id": "g-bulk", "mandate_id": ids["mid"]}])
        db.rollback()
