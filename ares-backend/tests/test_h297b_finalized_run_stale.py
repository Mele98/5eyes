"""Codex H-297b F3 (zu H-291 3.1): ein Lauf, der VOR einer wesentlichen
Produktdatenaenderung berechnet wurde, geht nach der Zweitfreigabe der neuen
Daten nicht ohne Neuberechnung an den Kunden.

Vorher: nach der Freigabe der neuen Fassung (EUR) gaben Advisory-PDF,
Signatur und Handoff den mit CHF berechneten, finalisierten Lauf frei. Jetzt:
typisiert ``PRODUCT_DATA_CHANGED_AFTER_CALCULATION`` in jedem Kanal (zentrales
Gate und Kunden-Vorgate), bis neu berechnet ist. Eine gewoehnliche Abloesung
der Eignungsregel (ohne Datenaenderung) macht den Lauf nicht veraltet. Alle
Werte sind fiktive Testwerte.
"""
from __future__ import annotations

import pytest

from core.reason_codes import DomainError, ReasonCode
from models.product_eligibility import ProductEligibilityRule
from tests.test_ccx_p1_snapshot_hash import session_factory  # noqa: F401
from tests.test_ccx_p4_allocation_publish import _finalized, _mandate, _published, _second_approver
from tests.test_finalize_mandate_lock import _FakeRequest
from tests.test_h12_ccx_hygiene import _user
from tests.test_h291_product_data_reapproval import CHANNELS, _change_product_of_run, _gate

STALE = ReasonCode.PRODUCT_DATA_CHANGED_AFTER_CALCULATION.value


def _approve_draft(session_factory, pid, approver, now=None):
    from services.product_eligibility_governance import approve_rule

    with session_factory() as db:
        (draft,) = db.query(ProductEligibilityRule).filter_by(product_id=pid, status="draft").all()
        rule = approve_rule(db, rule_id=draft.id, approver_id=approver, tenant_id="main", now=now)
        db.commit()
        return rule.approved_at


def _assert_stale(session_factory, mid, run_id, pid):
    for channel, with_run in CHANNELS:
        with pytest.raises(DomainError) as exc:
            _gate(session_factory, mid, channel, run_id if with_run else None)
        assert exc.value.reason_code == STALE, (channel, exc.value.as_detail())
        assert exc.value.extra["product_ids"] == [pid]


def test_approval_in_the_same_tick_as_the_change_still_marks_the_run_stale(session_factory):
    """Ohne strikte Luecke faellt die Freigabe im selben Uhr-Tick auf das
    Aenderungsende und saehe aus wie eine gewoehnliche Abloesung."""
    advisor_id, mid, _aid, run_id = _finalized(session_factory, "h297b-tick")
    pid, changes = _change_product_of_run(session_factory, run_id, advisor_id, currency="EUR")
    assert changes == ["currency"]
    with session_factory() as db:
        (suspended,) = db.query(ProductEligibilityRule).filter_by(product_id=pid, status="approved").all()
        change_at = suspended.valid_to
    approved_at = _approve_draft(session_factory, pid, _second_approver(session_factory, advisor_id), now=change_at)
    assert approved_at != change_at
    _assert_stale(session_factory, mid, run_id, pid)


def test_ordinary_rule_supersession_without_data_change_keeps_the_run_releasable(session_factory):
    """Kontrolle: nur eine Datenaenderung macht den Lauf veraltet, nicht jede
    neue Fassung der Eignungsregel."""
    from services.product_eligibility import author_tenant_product_rule
    from models.review import Product

    advisor_id, mid, _aid, run_id = _finalized(session_factory, "h297b-plain")
    pid, changes = _change_product_of_run(session_factory, run_id, advisor_id, product_name="Test ETF neu")
    assert changes == []
    with session_factory() as db:
        (current,) = db.query(ProductEligibilityRule).filter_by(product_id=pid, status="approved").all()
        author_tenant_product_rule(
            db, product=db.get(Product, pid), created_by_user_id=advisor_id, jurisdiction=current.jurisdiction,
            profile_from=current.profile_from, profile_to=current.profile_to,
            service_modes=__import__("json").loads(current.service_modes_json or "[]"),
            supersedes_id=current.id,
        )
        db.commit()
    _approve_draft(session_factory, pid, _second_approver(session_factory, advisor_id))
    with session_factory() as db:
        assert {r.status for r in db.query(ProductEligibilityRule).filter_by(product_id=pid)} == {
            "approved", "retired"}
    for channel, with_run in CHANNELS:
        _gate(session_factory, mid, channel, run_id if with_run else None)


def test_client_pdf_refuses_a_run_calculated_before_the_change(session_factory):
    """Dasselbe gilt im Kunden-Vorgate (Anlagerezept)."""
    import routers.pdf_reports as pdf

    advisor_id, _approver, mid, _aid, run_id, _decision = _published(session_factory, "h297b-pdf")
    pid, _changes = _change_product_of_run(session_factory, run_id, advisor_id, currency="EUR")
    _approve_draft(session_factory, pid, _second_approver(session_factory, advisor_id))
    with session_factory() as db:
        with pytest.raises(DomainError) as exc:
            pdf.get_portfolio_pdf(mandate_id=mid, request=_FakeRequest(), db=db, current_user=_user(db, advisor_id))
        assert _mandate(db, mid) is not None
    assert exc.value.reason_code == STALE and exc.value.extra["run_ids"] == [run_id], exc.value.as_detail()
