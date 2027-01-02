"""CCX-P2 Invalidation und Staleness -- Teil: Gate und Pull-Pruefung, Wettlauf/verspaetetes Ergebnis, Consumer.

Aus ``test_ccx_p2_invalidation.py`` nach Themen abgeteilt (CI-1, H-344/H-346): die
Stammdatei lief wegen ``--dist loadfile`` ganz auf einem Worker und bestimmte
die Shard-Wandzeit. Tests unveraendert; gemeinsame Helfer kommen aus der
Stammdatei.
"""
from __future__ import annotations

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError
from core.reason_codes import DomainError
from tests.test_ccx_p1_snapshot_hash import _audit, _finalizable_run, _finalize
from tests.test_optimizer_shadow_mode import session_factory  # noqa: F401
from tests.test_ccx_p2_invalidation import (  # noqa: F401  gemeinsame Helfer
    NOW,
    _envelope,
    _events,
    _gate,
    _ids,
    _mutate_cashflow,
    _mutate_cma,
    _mutate_goal,
)


# ── Gate und Pull-Pruefung ───────────────────────────────────────────────────


def test_gate_rejects_stale_with_code_audit_and_no_fallback(session_factory):
    from fastapi import HTTPException  # noqa: F401  (Router wirft DomainError)

    ids = _ids(session_factory, "gate")
    # Zweiter, frischer Entscheid A2 waere ein Fallback-Kandidat -- es gibt keinen.
    with session_factory() as db:
        _mutate_goal(db, ids)
        db.commit()
    with session_factory() as db:
        with pytest.raises(DomainError) as caught:
            _gate(db, ids["mid"], ids["advisor"])
        assert caught.value.reason_code == "CCX_INPUT_STALE"
        assert caught.value.http_status == 409
        rejected = _audit(db, "ccx.envelope.rejected")
        assert rejected and "reason_code=CCX_INPUT_STALE" in rejected[-1].new_value
        assert rejected[-1].mandate_id == ids["mid"] and rejected[-1].tenant_id


def test_gate_unknown_freshness_is_never_fresh(session_factory):
    ids = _ids(session_factory, "unknown")
    with session_factory() as db:
        db.execute(text("DROP TRIGGER trg_advisory_decision_envelopes_update_guard"))
        db.execute(text("UPDATE advisory_decision_envelopes SET freshness_status = 'UNKNOWN' WHERE id = :e"),
                   {"e": ids["envelope"]})
        db.commit()
        with pytest.raises(DomainError) as caught:
            _gate(db, ids["mid"], ids["advisor"])
    assert caught.value.reason_code == "CCX_FRESHNESS_UNKNOWN"


def test_pull_check_catches_mutation_around_the_hook(session_factory):
    ids = _ids(session_factory, "pull")
    with session_factory() as db:  # rohes SQL umgeht den ORM-Hook
        db.execute(text("UPDATE goals SET target_amount_rappen = target_amount_rappen + 1 "
                        "WHERE mandate_id = :m AND rank = 1"), {"m": ids["mid"]})
        db.commit()
        assert _envelope(db, ids["envelope"]).freshness_status == "FRESH"
        with pytest.raises(DomainError) as caught:
            _gate(db, ids["mid"], ids["advisor"])
        assert caught.value.reason_code == "CCX_INPUT_STALE"
    with session_factory() as db:
        assert _envelope(db, ids["envelope"]).freshness_status == "STALE"
        events = _events(db, ids["envelope"])
        assert [(e.invalidation_sequence, e.source_kind) for e in events] == [(1, "goals")]
        assert events[0].old_hash and events[0].new_hash and events[0].old_hash != events[0].new_hash
        assert "operation=gate_drift" in _audit(db, "ccx.envelope.invalidated")[0].new_value


# ── Wettlauf und verspaetetes Ergebnis ───────────────────────────────────────


def test_mutation_during_sealing_is_invalidation_race(session_factory, monkeypatch):
    import services.advisory_decision_envelope as svc
    from models.wealth import Goal

    advisor_id, mid, _aid, run_id = _finalizable_run(session_factory, "race-seal")
    real = svc.collect_effective_input_components
    calls = {"n": 0}

    def mutate_between(db, **kw):
        calls["n"] += 1
        if calls["n"] == 2:  # nach dem DRAFT, vor dem Siegel
            goal = db.query(Goal).filter(Goal.mandate_id == mid, Goal.rank == 1).one()
            goal.target_amount_rappen += 1
            db.flush()
        return real(db, **kw)

    monkeypatch.setattr(svc, "collect_effective_input_components", mutate_between)
    with pytest.raises(DomainError) as caught:
        _finalize(session_factory, advisor_id, mid, run_id)
    assert caught.value.reason_code == "CCX_INVALIDATION_RACE"
    with session_factory() as db:
        assert db.execute(text("SELECT count(*) FROM advisory_decision_envelopes")).scalar() == 0
        assert db.execute(text("SELECT count(*) FROM advisory_invalidation_events")).scalar() == 0
        assert db.execute(text("SELECT result_status FROM recommendation_runs WHERE id = :r"),
                          {"r": run_id}).scalar() == "Draft"
        race = _audit(db, "ccx.envelope.race_rejected")
        assert len(race) == 1 and "reason_code=CCX_INVALIDATION_RACE" in race[0].new_value
        assert race[0].mandate_id == mid and race[0].tenant_id


def test_late_result_a_after_switch_to_b_is_superseded(session_factory):
    from models.mandates import Mandate
    from models.review import RecommendationRun
    from routers.review import finalize_recommendation
    from models.users import User
    from services.advisory_decision_envelope import current_input_manifest_hash
    from tests.test_finalize_mandate_lock import _FakeRequest
    from tests.sustainability_test_support import answer_question_one_for_all_mandates

    advisor_id, mid, _aid, run_id = _finalizable_run(session_factory, "late")
    with session_factory() as db:  # Start der Berechnung auf Stand A (ESG-Erfassung vorhanden)
        answer_question_one_for_all_mandates(db)
        db.commit()
        started_a = current_input_manifest_hash(
            db, mandate=db.get(Mandate, mid), run=db.get(RecommendationRun, run_id))
        # Mandatsdaten (nicht Teil des input_snapshot_hash der Allokation,
        # sonst blockte bereits die P0-Pruefung): A -> B
        mandate = db.get(Mandate, mid)
        original = mandate.mandate_number
        mandate.mandate_number = original + "-B"
        db.commit()
    with session_factory() as db:
        answer_question_one_for_all_mandates(db)
        with pytest.raises(DomainError) as caught:
            finalize_recommendation(mandate_id=mid, run_id=run_id, request=_FakeRequest(), db=db,
                                    current_user=db.get(User, advisor_id), expected_input_manifest_hash=started_a,
                                    # Integration P3 N1 (N-909-07): Bestaetigung "Bewertung aktuell".
                                    confirm_valuations_current=True)
    assert caught.value.reason_code == "CCX_RESULT_SUPERSEDED"
    with session_factory() as db:
        assert db.execute(text("SELECT count(*) FROM advisory_decision_envelopes")).scalar() == 0
        assert "reason_code=CCX_RESULT_SUPERSEDED" in _audit(db, "ccx.envelope.race_rejected")[0].new_value
        db.get(Mandate, mid).mandate_number = original  # zurueck zu A
        db.commit()
    with session_factory() as db:  # identische Inputs A -> das Ergebnis A ist wieder zulaessig
        answer_question_one_for_all_mandates(db)
        result = finalize_recommendation(mandate_id=mid, run_id=run_id, request=_FakeRequest(), db=db,
                                         current_user=db.get(User, advisor_id),
                                         expected_input_manifest_hash=started_a,
                                         confirm_valuations_current=True)
    with session_factory() as db:
        assert _envelope(db, result.advisory_envelope_id).freshness_status == "FRESH"


def test_parallel_mutations_get_unique_gapless_sequences(session_factory):
    from models.wealth import Cashflow, Goal

    ids = _ids(session_factory, "seq")
    for step in range(3):
        with session_factory() as db:
            goal = db.query(Goal).filter(Goal.mandate_id == ids["mid"], Goal.rank == 1).one()
            goal.target_amount_rappen += 1
            cashflow = db.query(Cashflow).filter(Cashflow.client_id == ids["cid"]).first()
            cashflow.amount_rappen += 1
            db.commit()
    with session_factory() as db:
        assert [e.invalidation_sequence for e in _events(db, ids["envelope"])] == [1, 2, 3, 4, 5, 6]
        tenant = db.execute(text("SELECT tenant_id FROM mandates WHERE id = :m"), {"m": ids["mid"]}).scalar()
        insert = (
            "INSERT INTO advisory_invalidation_events (id, tenant_id, mandate_id, envelope_id, source_kind, "
            "source_object_id, reason_code, invalidation_sequence, created_at, created_by) VALUES "
            "(:id, :t, :m, :e, 'goals', 'g', 'CCX_INPUT_STALE', :seq, :now, 'system')"
        )
        for seq in (6, 8, 0):  # doppelt, Luecke, ungueltig
            with pytest.raises((IntegrityError, DBAPIError)):
                db.execute(text(insert), {"id": f"ev-{seq}", "t": tenant, "m": ids["mid"], "e": ids["envelope"],
                                          "seq": seq, "now": NOW})
            db.rollback()


# ── Consumer ─────────────────────────────────────────────────────────────────


def test_allocation_inputs_stale_reports_server_status(session_factory):
    from models.allocation import TargetAllocation
    from models.mandates import Mandate
    from services.allocation_input_staleness import advisory_envelope_stale_reason, allocation_inputs_stale

    ids = _ids(session_factory, "consumer")
    with session_factory() as db:
        mandate, ta = db.get(Mandate, ids["mid"]), db.get(TargetAllocation, ids["ta"])
        assert advisory_envelope_stale_reason(db, mandate, ta) is None
        assert allocation_inputs_stale(db, mandate, ta) is False
        _mutate_cma(db, ids)  # nicht Teil des input_snapshot_hash -> nur die Envelope-Frische
        db.commit()
    with session_factory() as db:
        mandate, ta = db.get(Mandate, ids["mid"]), db.get(TargetAllocation, ids["ta"])
        assert advisory_envelope_stale_reason(db, mandate, ta) == "CCX_INPUT_STALE"
        assert allocation_inputs_stale(db, mandate, ta) is True


def test_document_archive_refuses_stale_decision_with_audit(session_factory):
    from models.users import User
    from routers.pdf_reports import _archive_final

    ids = _ids(session_factory, "archive")
    ctx = type("Ctx", (), {"watermark_mode": "none"})()
    kwargs = {"mandate_id": ids["mid"], "document_type": "Beratungsprotokoll", "title": "Beratungsprotokoll",
              "pdf_bytes": b"%PDF-1.4 test", "content_hash": "c" * 64, "ip_address": None,
              "binding": {"target_allocation_id": ids["ta"], "preferences_sha256": None}}
    count = text("SELECT count(*) FROM contract_documents WHERE mandate_id = :m")
    with session_factory() as db:
        _mutate_goal(db, ids)
        db.commit()
    with session_factory() as db:
        before = db.execute(count, {"m": ids["mid"]}).scalar()
        with pytest.raises(DomainError) as caught:
            _archive_final(ctx, db, current_user=db.get(User, ids["advisor"]), **kwargs)
        assert caught.value.reason_code == "CCX_INPUT_STALE"
        assert db.execute(count, {"m": ids["mid"]}).scalar() == before
        blocked = db.execute(text("SELECT new_value, mandate_id FROM audit_log WHERE field_name = "
                                  "'ccx.envelope.rejected'")).all()
        assert blocked and '"channel": "archive"' in blocked[-1].new_value and blocked[-1].mandate_id == ids["mid"]
        # eine andere (neue) Strategie ist nicht der Entscheid -> keine P2-Sperre
        assert _archive_final(ctx, db, current_user=db.get(User, ids["advisor"]),
                              **{**kwargs, "binding": {"target_allocation_id": "other-ta"}}) is not None


def test_cache_scope_changes_with_every_invalidation(session_factory):
    from models.mandates import Mandate
    from services.advisory_decision_envelope import advisory_report_cache_scope

    ids = _ids(session_factory, "cache-scope")
    with session_factory() as db:
        fresh = advisory_report_cache_scope(db, db.get(Mandate, ids["mid"]))
        _mutate_goal(db, ids)
        db.commit()
    with session_factory() as db:
        stale1 = advisory_report_cache_scope(db, db.get(Mandate, ids["mid"]))
        _mutate_cashflow(db, ids)
        db.commit()
    with session_factory() as db:
        stale2 = advisory_report_cache_scope(db, db.get(Mandate, ids["mid"]))
    assert len({fresh, stale1, stale2}) == 3


def test_freshness_status_route_shows_server_status(session_factory):
    from models.users import User
    from routers.review import get_current_advisory_envelope_freshness

    ids = _ids(session_factory, "status")
    with session_factory() as db:
        user = db.get(User, ids["advisor"])
        status = get_current_advisory_envelope_freshness(mandate_id=ids["mid"], db=db, current_user=user)
        assert (status["freshness_status"], status["invalidation_count"]) == ("FRESH", 0)
        _mutate_goal(db, ids)
        db.commit()
        status = get_current_advisory_envelope_freshness(mandate_id=ids["mid"], db=db, current_user=user)
        assert (status["freshness_status"], status["stale_reason_code"], status["invalidation_count"],
                status["last_invalidation_sequence"]) == ("STALE", "CCX_INPUT_STALE", 1, 1)


