"""H-327 (Pruefer PK-01) End-to-End: der Investitionsansatz des
Anlagestrategie-PDFs folgt dem gespeicherten Lauf.

Echter Generate-Lauf (isolierte SQLite-DB, Golden-Mandat CH, Default-Optimierer):
* die Herleitung (``optimization_state``) stammt aus dem gespeicherten
  ``effective_constraints_json`` der Soll-Allokation, ist belegt (nicht
  ``unknown``) und ihr Satz steht im PDF;
* die Kostenaussage des Investitionsansatzes und die CAGR-Definition des
  Glossars folgen derselben Kostenbasis des Laufs (P1-2).
H-331: die Herkunft der Gebuehren (N11) und das Risikomass einer Risikovariante
(N5) kommen aus demselben gespeicherten Lauf.
"""
from __future__ import annotations

import io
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
from models.allocation import TargetAllocation  # noqa: E402
from models.mandates import Mandate  # noqa: E402
from services.valuation_clock import bound_valuation_date  # noqa: E402


@pytest.fixture()
def session_factory(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'h327.db'}", connect_args={"check_same_thread": False})
    factory = sessionmaker(autocommit=False, autoflush=False, expire_on_commit=False, bind=engine)
    Base.metadata.create_all(bind=engine)
    try:
        yield factory
    finally:
        Base.metadata.drop_all(bind=engine)
        engine.dispose()


def _generate_and_build(session_factory, suffix, *, fee_model_json=None):
    from models.allocation import OptimizerPolicy
    from routers.pdf_reports import _build_anlagestrategie_data
    from services.portfolio_engine import generate_target_allocation

    with bound_valuation_date(golden.AS_OF):
        advisor_id, _cid, mid, _aid = golden._seed_ch_mandate(session_factory, suffix=suffix, score_x10=50)
        if fee_model_json is not None:
            with session_factory() as s:
                for policy in s.query(OptimizerPolicy).all():
                    policy.fee_model_json = fee_model_json
                s.commit()
        with session_factory() as s:
            mandate = s.query(Mandate).filter(Mandate.id == mid).first()
            generate_target_allocation(s, mandate, advisor_id, preferences=None)
            s.commit()
        with session_factory() as s:
            mandate = s.query(Mandate).filter(Mandate.id == mid).first()
            stored = s.query(TargetAllocation).filter(
                TargetAllocation.mandate_id == mid, TargetAllocation.is_current == 1).one()
            return _build_anlagestrategie_data(mandate, s), stored.effective_constraints_json


def _pdf_text(data) -> str:
    pypdf = pytest.importorskip("pypdf")
    from services.pdf.base import PDFContext
    from services.pdf.reportlab_renderer import ReportLabRenderer

    ctx = PDFContext(mandate_name="Test", advisor_name="A", report_date=golden.AS_OF, base_currency="CHF")
    raw = ReportLabRenderer().render_anlagestrategie(ctx, data)
    return " ".join(" ".join(p.extract_text() or "" for p in pypdf.PdfReader(io.BytesIO(raw)).pages).split())


def test_risk_variant_run_names_its_risk_measure(session_factory, monkeypatch):
    """H-331 N5: echter Lauf mit Risikovariante -- das Etikett der gespeicherten
    Zielfunktion erreicht das PDF-Datenbuendel (und im Risikomass-Zustand den Satz)."""
    from config import OBJECTIVE_CUSTOMER_LABELS
    from services.pdf.base import optimization_disclosure_state, optimization_objective_mode
    from services.pdf.components import static_texts as st

    monkeypatch.setenv("OPTIMIZER_OBJECTIVE", "min_volatility")
    data, stored = _generate_and_build(session_factory, "h331")
    assert optimization_objective_mode(stored) == "min_volatility"
    assert data.optimization_objective_label == OBJECTIVE_CUSTOMER_LABELS["min_volatility"]
    state = optimization_disclosure_state(stored)
    assert data.optimization_state == state
    text = _pdf_text(data)
    # H-335 P3: der Zustand wird im Golden-Lauf belegt erreicht -> harte Erwartung.
    assert state == st.OPTIMIZATION_RISK_VARIANT, stored[:400]
    assert data.optimization_objective_mode == "min_volatility"
    assert st.optimization_text(state, objective_label=data.optimization_objective_label,
                                objective_mode=data.optimization_objective_mode) in text
    assert "das gewählte Risikomass (möglichst geringe Schwankung) statistisch gesichert" in text


def test_net_run_with_firm_policy_names_one_fee_origin_throughout(session_factory, monkeypatch):
    """H-335 F3: echter Netto-Lauf mit Herkunft Firmen-Policy (Altlauf-Fall) --
    Investitionsansatz, Kostenbasis beim Ergebnis und Glossar nennen die
    Herkunft im selben Begriff; nirgends «vereinbarten» oder eine Herkunft ohne
    Firmen-Policy."""
    import json as _json

    import services.portfolio_engine as engine
    from core.fee_agreement import FEE_ORIGIN_FIRM_POLICY, FORECAST_ORIGIN_TEXTS

    monkeypatch.setattr(engine, "FEE_ORIGIN_AGREED_MANDATE", FEE_ORIGIN_FIRM_POLICY)
    fees = _json.dumps({"default_advisory_fee_bps": 80, "management_fee_bps": 0, "custody_fee_bps": 40,
                        "platform_fee_bps": 0, "onboarding_fee_bps": 0, "entry_fee_bps": 0})
    data, _stored = _generate_and_build(session_factory, "h335", fee_model_json=fees)
    assert data.forecast_cost_status == "net_of_mandate_fees"
    assert data.forecast_fee_origin == FEE_ORIGIN_FIRM_POLICY
    text = _pdf_text(data)
    term = f"gemäss Vereinbarung ({FORECAST_ORIGIN_TEXTS[FEE_ORIGIN_FIRM_POLICY]}"
    assert f"Die Mandatsgebühren {term}) sind dabei abgezogen" in text          # Investitionsansatz
    assert f"nach Mandatsgebühren {term}; Kostenbasis beim Ergebnis)" in text  # Glossar
    assert f"nach Mandatsgebühren {term})" in text                             # Kostenbasis beim Ergebnis
    assert "vereinbarten Mandatsgebühren" not in text
    assert "gemäss Vereinbarung (Kostenbasis beim Ergebnis)" not in text
    assert "(Mandat)" not in text


def test_strategy_pdf_approach_follows_the_stored_run(session_factory):
    pypdf = pytest.importorskip("pypdf")
    from routers.pdf_reports import _build_anlagestrategie_data
    from services.pdf.base import PDFContext, optimization_disclosure_state
    from services.pdf.components import static_texts as st
    from services.pdf.reportlab_renderer import ReportLabRenderer
    from services.portfolio_engine import generate_target_allocation

    with bound_valuation_date(golden.AS_OF):
        advisor_id, _cid, mid, _aid = golden._seed_ch_mandate(session_factory, suffix="h327", score_x10=50)
        with session_factory() as s:
            mandate = s.query(Mandate).filter(Mandate.id == mid).first()
            generate_target_allocation(s, mandate, advisor_id, preferences=None)
            s.commit()
        with session_factory() as s:
            mandate = s.query(Mandate).filter(Mandate.id == mid).first()
            stored = s.query(TargetAllocation).filter(
                TargetAllocation.mandate_id == mid, TargetAllocation.is_current == 1).one()
            data = _build_anlagestrategie_data(mandate, s)
            expected_state = optimization_disclosure_state(stored.effective_constraints_json)
    assert data.optimization_state == expected_state
    assert expected_state != st.OPTIMIZATION_UNKNOWN, stored.effective_constraints_json[:400]

    ctx = PDFContext(mandate_name="Test", advisor_name="A", report_date=golden.AS_OF, base_currency="CHF")
    raw = ReportLabRenderer().render_anlagestrategie(ctx, data)
    text = " ".join(" ".join(p.extract_text() or "" for p in pypdf.PdfReader(io.BytesIO(raw)).pages).split())
    assert st.optimization_text(expected_state) in text
    net = data.forecast_cost_status == "net_of_mandate_fees"
    approach = "sind dabei abgezogen, die Produktkosten (TER) nicht" if net else (
        "Mandatsgebühren und Produktkosten (TER) sind dabei nicht abgezogen")
    glossary = "nach Mandatsgebühren gemäss Vereinbarung" if net else "vor Mandatsgebühren (Kostenbasis beim Ergebnis)"
    assert approach in text and glossary in text
    # H-331 N11: die Herkunft der Gebuehren kommt aus der Kostenbasis des Laufs.
    from core.fee_agreement import FEE_ORIGIN_AGREED_MANDATE, FEE_ORIGIN_FIRM_POLICY, FEE_ORIGIN_NONE
    assert data.forecast_fee_origin in {FEE_ORIGIN_AGREED_MANDATE, FEE_ORIGIN_FIRM_POLICY, FEE_ORIGIN_NONE}
    if not net:
        assert data.forecast_fee_origin == FEE_ORIGIN_NONE
