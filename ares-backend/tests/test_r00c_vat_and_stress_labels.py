"""R-00c Nachtrag (H-307 Q2): MWST in der Prognose-Kostenbasis, Stress «vor Gebühren».

MWST: die Saetze der Gebuehrenvereinbarung sind netto (Kostenausweis K-25c).
Ist die Firma mehrwertsteuerpflichtig, zahlt der Kunde Satz x (1 + MWST). Die
Prognose zog bisher nur den Nettosatz ab und unterschaetzte die Kosten. Der
MWST-Status kommt per Uebergabe aus derselben Quelle wie der Kostenausweis
(``tenants.vat_liable/vat_rate_bps``, Abfrage im Blatt ``core.fee_agreement``).

Orakel (unabhaengig): Gebuehr 120 bp, MWST 8.1 % -> 120 * 1.081 = 129.72 bp;
sigma = 0, mu = 3 %: Jahresfaktor 1.03 - 0.012972 = 1.017028.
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

import test_r00c_forecast_mandate_fees as base  # noqa: E402
from core.fee_agreement import (  # noqa: E402
    STRESS_FEE_SCOPE_NOTE,
    forecast_annual_cost_rate,
    forecast_cost_basis,
)
from services.cost_disclosure import calculate_cost_disclosure, tenant_vat_setting  # noqa: E402

VAT_810 = {"liable": True, "rate_bps": 810}
FEES = json.loads(base.COMPLETE_120)


def _oracle_rate(fee_bps: int, vat_bps: int) -> float:
    return fee_bps / 10_000.0 * (1.0 + vat_bps / 10_000.0)


def test_vat_liable_firm_pays_fee_plus_vat():
    basis = forecast_cost_basis(base.COMPLETE_120, VAT_810)
    assert basis["vat_included"] is True and basis["vat_rate_bps"] == 810
    assert forecast_annual_cost_rate(basis) == pytest.approx(_oracle_rate(120, 810), abs=1e-15)
    assert basis["label"] == "nach Mandatsgebühren gemäss Vereinbarung (Firmen-Policy, nicht mandatsspezifisch) 1.20 % p.a. zzgl. MWST 8.1 % = 1.30 % p.a."
    assert "Mehrwertsteuer ist wie im Kostenausweis enthalten" in basis["note"]


@pytest.mark.parametrize(("vat", "status", "suffix", "text"), [
    ({"liable": False}, "not_liable", "", "nicht mehrwertsteuerpflichtig"),
    ({"liable": True, "rate_bps": None}, "rate_missing", " ohne MWST", "ohne gültigen MWST-Satz"),
    ({"liable": True, "rate_bps": 8.1}, "rate_missing", " ohne MWST", "ohne gültigen MWST-Satz"),
    (None, "unknown", " ohne MWST", "nicht übergeben"),
])
def test_without_usable_vat_the_net_fee_is_deducted_and_labelled(vat, status, suffix, text):
    basis = forecast_cost_basis(base.COMPLETE_120, vat)
    assert basis["vat_status"] == status and basis["vat_included"] is False
    assert forecast_annual_cost_rate(basis) == pytest.approx(0.012, abs=0)
    assert basis["label"] == "nach Mandatsgebühren gemäss Vereinbarung (Firmen-Policy, nicht mandatsspezifisch) 1.20 % p.a." + suffix
    assert text in basis["note"]


def test_vat_never_turns_a_gross_basis_net():
    basis = forecast_cost_basis(None, VAT_810)
    assert basis["status"] == "gross_before_mandate_fees" and forecast_annual_cost_rate(basis) == 0.0


def test_forecast_fee_equals_cost_disclosure_annual_service_costs_incl_vat():
    """Kostenausweis und Prognose widersprechen sich nicht: Jahr-1-Abzug der
    Prognose = jaehrliche Dienstleistungskosten inkl. MWST des Kostenausweises."""
    for vat in (VAT_810, {"liable": False}):
        disclosure = calculate_cost_disclosure(
            advisory_wealth_rappen=base.START, positions=[], fee_model=FEES, vat=vat,
        )
        service = sum(
            item["amount_rappen"] for item in disclosure["cost_items"]
            if item.get("category") in ("Dienstleistungskosten", "Mehrwertsteuer") and item.get("frequency") == "jährlich"
        )
        out = base._run(cost_basis=forecast_cost_basis(base.COMPLETE_120, vat), cashflows=[0])
        forecast_fee = round(base.START * 1.03) - out["target_p50_series_rappen"][-1]
        assert abs(forecast_fee - service) <= 1, (vat, forecast_fee, service)
    assert service == 1_200_000  # nicht pflichtig: netto
    assert disclosure.get("vat") is None


def test_report_monte_carlo_sigma_zero_oracle_with_vat():
    out = base._run(cost_basis=forecast_cost_basis(base.COMPLETE_120, VAT_810))
    expected = base.START * (1.03 - _oracle_rate(120, 810)) ** base.YEARS
    assert abs(out["target_p50_series_rappen"][-1] - expected) <= base.YEARS
    cagr_bps = ((out["target_p50_series_rappen"][-1] / base.START) ** (1 / base.YEARS) - 1) * 10_000
    assert abs(cagr_bps - 170.28) < 0.1


def test_vat_source_is_the_cost_disclosure_source(tmp_path):
    """Prognose (portfolio_engine_payload.mandate_vat_setting) und Kostenausweis
    (cost_disclosure.tenant_vat_setting) lesen dieselbe Firmeneinstellung."""
    from database import Base
    from models.tenant import Tenant
    from services.portfolio_engine_payload import mandate_vat_setting

    engine = create_engine(f"sqlite:///{tmp_path / 'vat.db'}")
    Base.metadata.create_all(bind=engine)
    session = sessionmaker(bind=engine)()
    try:
        for tenant_id, liable, rate in (("main", 0, None), ("t-vat", 1, 810), ("t-norate", 1, None)):
            session.add(Tenant(id=tenant_id, display_name=tenant_id, slug=tenant_id, vat_liable=liable,
                               vat_rate_bps=rate, created_at="2026-01-01", updated_at="2026-01-01"))
        session.commit()
        for tenant_id in (None, "main", "t-vat", "t-norate", "unbekannt"):
            mandate = type("M", (), {"tenant_id": tenant_id})()
            disclosure_vat = tenant_vat_setting(session, tenant_id)
            forecast_vat = mandate_vat_setting(session, mandate)
            assert forecast_vat == (disclosure_vat or {"liable": False}), tenant_id
        assert mandate_vat_setting(session, type("M", (), {"tenant_id": "t-vat"})()) == VAT_810
    finally:
        session.close()
        engine.dispose()


# ── Stress-Szenarien: brutto, sichtbar «vor Gebühren» ────────────────────────

def test_stress_note_text():
    assert STRESS_FEE_SCOPE_NOTE.startswith("Stress-Szenarien vor Gebühren")


def test_stress_replay_payload_and_pdfs_say_before_fees():
    import inspect

    from services import backtest_stress
    from services.pdf.documents import advisory_report, depotcheck

    source = inspect.getsource(backtest_stress)
    assert source.count('"fee_scope_note": STRESS_FEE_SCOPE_NOTE') == 3  # jede Payload-Form
    styles = __import__("services.pdf.components.advisory_palette", fromlist=["x"]).make_advisory_styles()
    pdf_text = base._pdf_text_of(advisory_report._build_stress_replay_flowables(
        {"scenarios": [{"label": "Finanzkrise 2008", "period": "2008", "cumulative_return_bps": -2000,
                        "max_drawdown_bps": 2500, "recovery_months": 24}]}, styles,
    ))
    assert STRESS_FEE_SCOPE_NOTE in pdf_text
    assert "STRESS_FEE_SCOPE_NOTE" in inspect.getsource(depotcheck)


def test_app_labels_both_stress_tables_before_fees():
    js = (base.BACKEND_ROOT.parent / "ares-desktop" / "frontend" / "goal-analysis-integrity.js").read_text(encoding="utf-8")
    assert f"var STRESS_FEE_SCOPE_NOTE='{STRESS_FEE_SCOPE_NOTE}';" in js
    assert "['opt-stress-table',0,'opt-stress-fee-scope',STRESS_FEE_SCOPE_NOTE]" in js
    assert "['dc-stress-replays',0,'dc-stress-fee-scope',STRESS_FEE_SCOPE_NOTE]" in js
    from tests.monolith_source import read_monolith_bundle

    html = read_monolith_bundle()
    assert 'id="opt-stress-table"' in html and 'id="dc-stress-replays"' in html
