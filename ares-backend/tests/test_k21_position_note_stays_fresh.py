"""K-21 (H-282 P2): eine reine Notiz an einer Vermoegensposition macht die
publizierte Strategie nicht ungueltig («Vermoegen geaendert»).

Querschnitt (Freshness-Regel): Notiz aendern -> FRESH; derselbe Weg mit einer
fachlichen Aenderung (Wert) -> STALE mit Ursache «positions».
"""
from __future__ import annotations

from models.mandates import Mandate
from models.wealth import WealthPosition
from tests.test_ccx_p1_snapshot_hash import session_factory  # noqa: F401
from tests.test_ccx_p4_allocation_publish import _published


def _freshness(session_factory, mid):
    from services.advisory_decision_envelope import current_envelope_freshness

    with session_factory() as db:
        return current_envelope_freshness(db, mandate=db.get(Mandate, mid))


def _edit_position(session_factory, mid, **changes):
    with session_factory() as db:
        mandate = db.get(Mandate, mid)
        position = (
            db.query(WealthPosition)
            .filter(WealthPosition.client_id == mandate.client_id, WealthPosition.deleted_at.is_(None))
            .order_by(WealthPosition.id)
            .first()
        )
        assert position is not None
        for key, value in changes.items():
            setattr(position, key, value(getattr(position, key)) if callable(value) else value)
        db.commit()


def test_note_on_position_keeps_strategy_fresh(session_factory):  # noqa: F811
    _advisor, _approver, mid, *_rest = _published(session_factory, "k21-note")
    assert _freshness(session_factory, mid)["freshness_status"] == "FRESH"
    _edit_position(session_factory, mid, notes="Telefonat 12.12.: Kunde prüft Umzug")
    assert _freshness(session_factory, mid)["freshness_status"] == "FRESH"


def test_value_change_on_position_still_makes_it_stale(session_factory):  # noqa: F811
    _advisor, _approver, mid, *_rest = _published(session_factory, "k21-value")
    _edit_position(session_factory, mid, current_value_rappen=lambda v: int(v or 0) + 1_000_00)
    fresh = _freshness(session_factory, mid)
    assert fresh["freshness_status"] != "FRESH", fresh
