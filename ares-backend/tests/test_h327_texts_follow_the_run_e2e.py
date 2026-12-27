"""H-327 (Pruefer PK-01) End-to-End: der Investitionsansatz des
Anlagestrategie-PDFs folgt dem gespeicherten Lauf.

Echter Generate-Lauf (isolierte SQLite-DB, Golden-Mandat CH, Default-Optimierer):
* die Herleitung (``optimization_state``) stammt aus dem gespeicherten
  ``effective_constraints_json`` der Soll-Allokation, ist belegt (nicht
  ``unknown``) und ihr Satz steht im PDF;
* die Kostenaussage des Investitionsansatzes und die CAGR-Definition des
  Glossars folgen derselben Kostenbasis des Laufs (P1-2).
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
    approach = "Die vereinbarten Mandatsgebühren sind dabei abgezogen" if net else (
        "Mandatsgebühren und Produktkosten (TER) sind dabei nicht abgezogen")
    glossary = "nach Mandatsgebühren gemäss Vereinbarung" if net else "vor Mandatsgebühren (Kostenbasis beim Ergebnis)"
    assert approach in text and glossary in text
