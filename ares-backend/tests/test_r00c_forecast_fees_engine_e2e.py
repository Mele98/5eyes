"""R-00c (H-307 Q2) End-to-End: Engine -> gespeicherte Allokation -> Payload -> PDF-Daten.

Ein Kostenvektor je Mandat aus der Gebuehrenvereinbarung der Policy: der
Generierungslauf bindet die Kostenbasis in ``effective_constraints_json``
(``allocation_context_hash``) und in der Reporting-Basis, die Strategie-
Payload (App), der Berichtsfaecher und die PDF-Daten tragen denselben Text.
Ohne Vereinbarung: brutto, sichtbar «vor Mandatsgebühren (keine
Gebührenvereinbarung erfasst)» mit Reason-Code.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

TESTS_ROOT = Path(__file__).resolve().parent
if str(TESTS_ROOT) not in sys.path:
    sys.path.insert(0, str(TESTS_ROOT))

import test_golden_snapshot_ch_regression as golden  # noqa: E402
from database import Base  # noqa: E402
from models.allocation import OptimizerPolicy  # noqa: E402
from models.mandates import Mandate  # noqa: E402
from services.portfolio_engine import generate_target_allocation  # noqa: E402
from services.valuation_clock import bound_valuation_date  # noqa: E402

COMPLETE_120 = json.dumps({
    "default_advisory_fee_bps": 80, "management_fee_bps": 0, "custody_fee_bps": 40,
    "platform_fee_bps": 0, "onboarding_fee_bps": 0, "entry_fee_bps": 0,
})


@pytest.fixture()
def session_factory(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'r00c.db'}", connect_args={"check_same_thread": False})
    factory = sessionmaker(autocommit=False, autoflush=False, expire_on_commit=False, bind=engine)
    Base.metadata.create_all(bind=engine)
    try:
        yield factory
    finally:
        Base.metadata.drop_all(bind=engine)
        engine.dispose()


def _set_firm_vat(s, mandate, rate_bps):
    from models.tenant import Tenant

    tenant_id = getattr(mandate, "tenant_id", None) or "main"
    tenant = s.query(Tenant).filter(Tenant.id == tenant_id).first()
    if tenant is None:
        tenant = Tenant(id=tenant_id, display_name=tenant_id, slug=tenant_id,
                        created_at="2026-01-01", updated_at="2026-01-01")
        s.add(tenant)
    tenant.vat_liable, tenant.vat_rate_bps = 1, rate_bps
    s.commit()


def _generate(session_factory, suffix: str, fee_model_json: str | None, vat_rate_bps: int | None = None):
    with bound_valuation_date(golden.AS_OF):
        advisor_id, _cid, mid, _aid = golden._seed_ch_mandate(session_factory, suffix=suffix, score_x10=50)
        with session_factory() as s:
            for policy in s.query(OptimizerPolicy).all():
                policy.fee_model_json = fee_model_json
            s.commit()
            mandate = s.query(Mandate).filter(Mandate.id == mid).first()
            if vat_rate_bps is not None:
                _set_firm_vat(s, mandate, vat_rate_bps)
            result = generate_target_allocation(s, mandate, advisor_id, preferences=None)
            s.commit()
            from routers.pdf_reports import _build_anlagestrategie_data
            from services.monte_carlo_paths import report_fan_from_artifact
            from services.portfolio_engine import build_target_payload_from_allocation

            allocation = result["target_allocation"]
            constraints = json.loads(allocation.effective_constraints_json or "{}")
            pdf_data = _build_anlagestrategie_data(mandate, s)
            from routers.pdf_reports import _require_strategy_decision_anchors

            ta, policy, assessment, cma = _require_strategy_decision_anchors(mandate, s)
            payload = build_target_payload_from_allocation(
                db=s, mandate=mandate, allocation=ta, policy=policy, cma=cma, assessment=assessment, preferences=None,
            )
            fan = report_fan_from_artifact(payload)
            return result, constraints, payload, fan, pdf_data


def test_engine_binds_net_cost_basis_in_all_channels(session_factory):
    result, constraints, payload, fan, pdf_data = _generate(session_factory, "r00c_net", COMPLETE_120)
    basis = constraints["mandate_cost_basis"]
    assert basis["status"] == "net_of_mandate_fees"
    assert basis["annual_cost_bps"] == 120
    assert result["monte_carlo"]["cost_basis"] == basis
    reporting = constraints["reporting_model_basis"]
    assert reporting["annual_cost_bps"] == 120
    assert reporting["cost_basis_version"] == "mandate_cost_basis_v1"
    # Payload-Neuaufbau (App), Berichtsfaecher und PDF-Daten: derselbe Text.
    assert payload["monte_carlo"]["cost_basis"]["note"] == basis["note"]
    assert fan["cost_disclosure"] == basis["note"]
    assert pdf_data.forecast_cost_note == basis["note"]
    assert payload.get("reporting_model_basis_replay", {}).get("status") in {"verified", None}
    assert "nach Mandatsgebühren gemäss Firmenvorgabe 1.20 % p.a." in basis["note"]  # fee6b: Policy = Firmenvorgabe, wie Backtest


def test_engine_without_fee_agreement_is_gross_and_labelled(session_factory):
    result, constraints, payload, fan, pdf_data = _generate(session_factory, "r00c_gross", None)
    basis = constraints["mandate_cost_basis"]
    assert basis["status"] == "gross_before_mandate_fees"
    assert basis["reason_code"] == "FORECAST_FEES_NOT_RECORDED"
    assert "cost_basis_version" not in constraints["reporting_model_basis"]  # Brutto-Basis unveraendert
    label = "vor Mandatsgebühren (keine Gebührenvereinbarung erfasst)"
    assert label in payload["monte_carlo"]["cost_basis"]["note"]
    assert label in fan["cost_disclosure"]
    assert fan["cost_basis_reason_code"] == "FORECAST_FEES_NOT_RECORDED"
    assert label in pdf_data.forecast_cost_note


def test_engine_adds_vat_of_a_liable_firm_like_the_cost_disclosure(session_factory):
    """R-00c Nachtrag: MWST-Status per Uebergabe aus derselben Firmeneinstellung
    wie der Kostenausweis; Abzug = Gebuehr x (1 + MWST)."""
    from core.fee_agreement import forecast_annual_cost_rate

    result, constraints, payload, fan, pdf_data = _generate(session_factory, "r00c_vat", COMPLETE_120, 810)
    basis = constraints["mandate_cost_basis"]
    assert basis["vat_included"] is True and basis["vat_rate_bps"] == 810
    assert forecast_annual_cost_rate(basis) == pytest.approx(0.012 * 1.081, abs=1e-15)
    assert "zzgl. MWST 8.1 % = 1.30 % p.a." in fan["cost_disclosure"]
    assert pdf_data.forecast_cost_note == basis["note"]
