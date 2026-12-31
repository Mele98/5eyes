"""CCX-P2 Invalidation und Staleness -- Teil: Trigger (Frische-Uebergaenge, append-only, kein REPLACE/UPSERT, Mandant).

Aus ``test_ccx_p2_invalidation.py`` nach Themen abgeteilt (CI-1, H-344/H-346): die
Stammdatei lief wegen ``--dist loadfile`` ganz auf einem Worker und bestimmte
die Shard-Wandzeit. Tests unveraendert; gemeinsame Helfer kommen aus der
Stammdatei.
"""
from __future__ import annotations

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError
from tests.test_ccx_p1_snapshot_hash import _finalizable_run
from tests.test_optimizer_shadow_mode import session_factory  # noqa: F401
from tests.test_ccx_p2_invalidation import (  # noqa: F401  gemeinsame Helfer
    NOW,
    _ids,
    _mutate_goal,
)


# ── Trigger ──────────────────────────────────────────────────────────────────


REJECTED_STATEMENTS = [
    # zurueck auf FRESH / Frische ohne Versionssprung / stale_at umschreiben
    "UPDATE advisory_decision_envelopes SET freshness_status = 'FRESH', stale_at = NULL, "
    "stale_reason_code = NULL, optimistic_version = optimistic_version + 1",
    "UPDATE advisory_decision_envelopes SET freshness_status = 'UNKNOWN', stale_at = NULL, "
    "stale_reason_code = NULL, optimistic_version = optimistic_version + 1",
    "UPDATE advisory_decision_envelopes SET stale_at = '2000-01-01T00:00:00.000000Z', "
    "optimistic_version = optimistic_version + 1",
    "UPDATE advisory_decision_envelopes SET stale_reason_code = 'X', optimistic_version = optimistic_version + 1",
    "UPDATE advisory_decision_envelopes SET stale_at = NULL, optimistic_version = optimistic_version + 1",
    # Ereignisse und Kanten append-only
    "UPDATE advisory_invalidation_events SET new_hash = NULL",
    "DELETE FROM advisory_invalidation_events",
    "UPDATE advisory_dependency_edges SET dependency_hash = '" + "0" * 64 + "'",
    "DELETE FROM advisory_dependency_edges",
    "INSERT INTO advisory_dependency_edges (id, tenant_id, envelope_id, dependency_kind, dependency_object_id, "
    "dependency_hash, observed_at, created_by) SELECT 'd-x', tenant_id, id, 'extra', 'x', '" + "0" * 64
    + "', created_at, created_by FROM advisory_decision_envelopes",
    # kein REPLACE/UPSERT am Append-only-Schutz vorbei (N-906-01-Muster)
    "INSERT OR REPLACE INTO advisory_invalidation_events SELECT * FROM advisory_invalidation_events",
    "REPLACE INTO advisory_dependency_edges SELECT * FROM advisory_dependency_edges",
    "INSERT INTO advisory_invalidation_events SELECT * FROM advisory_invalidation_events WHERE true "
    "ON CONFLICT(id) DO UPDATE SET new_hash = NULL",
    "INSERT INTO advisory_dependency_edges SELECT * FROM advisory_dependency_edges WHERE true "
    "ON CONFLICT(id) DO UPDATE SET dependency_hash = '" + "1" * 64 + "'",
]


@pytest.mark.parametrize("statement", REJECTED_STATEMENTS)
def test_freshness_and_evidence_rows_are_guarded(session_factory, statement):
    ids = _ids(session_factory, "trig")
    with session_factory() as db:
        _mutate_goal(db, ids)
        db.commit()
    with session_factory() as db:
        before = (db.execute(text("SELECT freshness_status, stale_at, optimistic_version FROM "
                                  "advisory_decision_envelopes")).all(),
                  db.execute(text("SELECT * FROM advisory_invalidation_events")).all(),
                  db.execute(text("SELECT * FROM advisory_dependency_edges ORDER BY id")).all())
        with pytest.raises((IntegrityError, DBAPIError)):
            db.execute(text(statement))
        db.rollback()
        after = (db.execute(text("SELECT freshness_status, stale_at, optimistic_version FROM "
                                 "advisory_decision_envelopes")).all(),
                 db.execute(text("SELECT * FROM advisory_invalidation_events")).all(),
                 db.execute(text("SELECT * FROM advisory_dependency_edges ORDER BY id")).all())
        assert after == before


def test_fresh_requires_edges_and_insert_only_unknown(session_factory):
    advisor_id, mid, _aid, _run = _finalizable_run(session_factory, "fresh-edges")
    with session_factory() as db:
        tenant = db.execute(text("SELECT tenant_id FROM mandates WHERE id = :m"), {"m": mid}).scalar()
        insert = (
            "INSERT INTO advisory_decision_envelopes (id, tenant_id, mandate_id, schema_version, status, locale, "
            "base_currency, created_at, created_by, optimistic_version, freshness_status) VALUES "
            "(:id, :t, :m, 'ares/advisory-envelope/1', 'DRAFT', 'DE', 'CHF', :now, :u, 1, :f)"
        )
        with pytest.raises((IntegrityError, DBAPIError)):
            db.execute(text(insert), {"id": "e-f", "t": tenant, "m": mid, "now": NOW, "u": advisor_id, "f": "FRESH"})
        db.rollback()
        db.execute(text(insert), {"id": "e-u", "t": tenant, "m": mid, "now": NOW, "u": advisor_id, "f": "UNKNOWN"})
        db.execute(text(
            "INSERT INTO advisory_envelope_bindings (id, tenant_id, envelope_id, binding_kind, object_type, "
            "object_id, child_hash, ordinal, created_at, created_by) VALUES ('b-u', :t, 'e-u', "
            "'effective_input_manifest', 'm', 'm', '" + "0" * 64 + "', 0, :now, :u)"),
            {"t": tenant, "now": NOW, "u": advisor_id})
        with pytest.raises((IntegrityError, DBAPIError), match="CCX_FRESHNESS_UNKNOWN"):
            db.execute(text(
                "UPDATE advisory_decision_envelopes SET status = 'SEALED', freshness_status = 'FRESH', "
                "canonical_payload_json = '{}', envelope_hash = '" + "1" * 64 + "', sealed_at = :now, "
                "sealed_by = :u, optimistic_version = 2 WHERE id = 'e-u'"), {"now": NOW, "u": advisor_id})
        db.rollback()


def test_event_tenant_and_mandate_are_bound_to_the_envelope(session_factory):
    from models.tenant import Tenant

    ids = _ids(session_factory, "ev-tenant")
    with session_factory() as db:
        _mutate_goal(db, ids)
        db.commit()
    with session_factory() as db:
        db.add(Tenant(id="t-p2-foreign", display_name="Fremd", slug="fremd-p2",
                      created_at="2026-11-14T00:00:00Z", updated_at="2026-11-14T00:00:00Z"))
        db.commit()
        tenant = db.execute(text("SELECT tenant_id FROM mandates WHERE id = :m"), {"m": ids["mid"]}).scalar()
        insert = (
            "INSERT INTO advisory_invalidation_events (id, tenant_id, mandate_id, envelope_id, source_kind, "
            "source_object_id, reason_code, invalidation_sequence, created_at, created_by) VALUES "
            "('ev-x', :t, :m, :e, 'goals', 'g', 'CCX_INPUT_STALE', 2, :now, 'system')"
        )
        for args in ({"t": "t-p2-foreign", "m": ids["mid"]}, {"t": tenant, "m": "other-mandate"}):
            with pytest.raises((IntegrityError, DBAPIError)):
                db.execute(text(insert), {**args, "e": ids["envelope"], "now": NOW})
            db.rollback()


