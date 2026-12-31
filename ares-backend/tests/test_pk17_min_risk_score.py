"""PK-17 (H-323 B3 / H-361): Mindestscore fuer Vermoegensverwaltungsmandate als
Firmeneinstellung.

LB-A sperrt unter 26 % jede Optimierung und jedes VV-Mandat (TG S. 8). Ares
konnte keine Schwelle setzen (nur Kapitalschutz-Loesung). Jetzt waehlt die
Firma: ``tenants.min_risk_score_for_mandate_bps`` NULL (Standard, wie bisher)
oder eine Schwelle; ein VV-Mandat darunter wird typisiert abgelehnt (409,
RISK_SCORE_BELOW_FIRM_MINIMUM) bei Optimierung, manueller Soll-Allokation und
Produktempfehlung. Eine Anlageberatung bleibt moeglich. Risikoprofil-PDF nennt
die Anforderung ohne Punktewerte.

Orakel (H-323): Schwelle 2600 -> Score 25 (2500 bp) abgelehnt, Score 26
(2600 bp) zugelassen; None -> bitgleich. Grenze beidseitig +-1 bp.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

import pytest

from core import customer_terms as T

FRONTEND = BACKEND.parent / "ares-desktop" / "frontend"


@pytest.fixture(autouse=True)
def _frozen_valuation_date():
    """Paket-Tests mit eingefrorenem Stichtag 2027-01-02 (H-361)."""
    import datetime

    from services.valuation_clock import bound_valuation_date

    with bound_valuation_date(datetime.date(2027, 1, 2)):
        yield


# ------------------------------------------------------------ Regel exakt

@pytest.mark.parametrize("score_x10, threshold, below", [
    (25, 2600, True), (26, 2600, False), (26, 2601, True), (26, 2599, False),
    (0, 2600, True), (100, 10000, False), (99, 10000, True), (0, None, False), (0, 1, True),
])
def test_threshold_is_an_exact_integer_comparison(score_x10, threshold, below):
    from core.minimum_risk_score import score_below_minimum

    assert score_below_minimum(score_x10, threshold) is below
    # Unabhaengig: Score/100 < Schwelle/10000 als Bruch.
    if threshold is not None:
        from fractions import Fraction
        assert (Fraction(score_x10, 100) < Fraction(threshold, 10000)) is below


@pytest.mark.parametrize("raw, expected", [(None, None), (0, None), (1, 1), (2600, 2600), (10000, 10000)])
def test_stored_value_normalisation(raw, expected):
    from core.minimum_risk_score import normalized_min_risk_score_bps

    assert normalized_min_risk_score_bps(raw) == expected


@pytest.mark.parametrize("raw", [-5, -1, True, False, "x", "2600", 2600.9, 2600.0, 10001])
def test_invalid_stored_value_is_refused_not_lifted(raw):
    """C-H376-03: ungueltig gespeichert -> typisierte Sperre (vorher -1/True/"x" -> keine Schwelle, 2600.9 -> 2600)."""
    from core.minimum_risk_score import InvalidMinRiskScoreError, normalized_min_risk_score_bps

    with pytest.raises(InvalidMinRiskScoreError):
        normalized_min_risk_score_bps(raw)


def test_value_above_scale_is_an_error():
    from core.minimum_risk_score import normalized_min_risk_score_bps

    with pytest.raises(ValueError):
        normalized_min_risk_score_bps(10001)


class _Tenant:
    def __init__(self, bps):
        self.min_risk_score_for_mandate_bps = bps


class _Mandate:
    def __init__(self, mandate_type, tenant=None):
        self.mandate_type = mandate_type
        self.tenant = tenant


class _Assessment:
    """Minimal: der wirksame Score kommt aus validate_risk_assessment_model_input
    (hier ersetzt, damit das Orakel nur die Schwellenregel prueft)."""

    def __init__(self, score_x10):
        self.score_x10 = score_x10


def test_spec_oracle_2600_blocks_25_allows_26_and_only_for_vv(monkeypatch):
    from core.reason_codes import DomainError
    from services import risk_assessment_semantics as ras

    monkeypatch.setattr(ras, "validate_risk_assessment_model_input", lambda a, mandate_type=None: a.score_x10)
    firm = _Tenant(2600)
    with pytest.raises(DomainError) as info:
        ras.assert_minimum_risk_score_for_assessment(_Mandate("Vermögensverwaltung", firm), _Assessment(25))
    exc = info.value
    assert exc.http_status == 409 and exc.reason_code == "RISK_SCORE_BELOW_FIRM_MINIMUM"
    assert exc.message == T.MIN_RISK_SCORE_BLOCK_MESSAGE
    assert exc.as_detail()["min_risk_score_for_mandate_bps"] == 2600
    assert exc.as_detail()["risk_score_bps"] == 2500
    ras.assert_minimum_risk_score_for_assessment(_Mandate("Vermögensverwaltung", firm), _Assessment(26))
    # Anlageberatung bleibt moeglich (Owner-Entscheid), auch weit darunter.
    ras.assert_minimum_risk_score_for_assessment(_Mandate("Anlageberatung", firm), _Assessment(0))
    # Keine Schwelle -> nie blockiert (heutiges Verhalten).
    ras.assert_minimum_risk_score_for_assessment(_Mandate("Vermögensverwaltung", _Tenant(None)), _Assessment(0))
    ras.assert_minimum_risk_score_for_assessment(_Mandate("Vermögensverwaltung", None), _Assessment(0))


def test_reason_code_registered():
    from core.reason_codes import ReasonCode

    assert ReasonCode.RISK_SCORE_BELOW_FIRM_MINIMUM.value == "RISK_SCORE_BELOW_FIRM_MINIMUM"


# ------------------------------------------------------------ Engine / Kanaele

def _foundation(tmp_path):
    from tests.test_w4_4_longevity_planning_quantile import _foundation as base

    return base(tmp_path)


def _effective_score(mandate, s):
    from services.portfolio_engine import require_strategy_ready_assessment
    from services.risk_assessment_semantics import validate_risk_assessment_model_input

    return validate_risk_assessment_model_input(require_strategy_ready_assessment(s, mandate.id))


def _targets(s, mandate):
    from models.allocation import TargetAllocation

    ta = s.query(TargetAllocation).filter(
        TargetAllocation.mandate_id == mandate.id, TargetAllocation.is_current == 1).one()
    return (ta.target_equities_bps, ta.target_bonds_bps, ta.target_real_estate_bps,
            ta.target_alternatives_bps, ta.target_liquidity_bps, ta.risky_fraction_bps)


def test_generate_blocks_vv_below_and_is_bit_identical_at_or_without_threshold(tmp_path):
    from core.reason_codes import DomainError
    from services.portfolio_engine import generate_target_allocation

    engine, s, adv, mandate = _foundation(tmp_path)
    try:
        assert mandate.tenant.min_risk_score_for_mandate_bps is None  # Standard: keine Schwelle
        score = _effective_score(mandate, s)
        assert 0 < score < 100
        generate_target_allocation(db=s, mandate=mandate, user_id=adv.id, preferences=None)
        s.commit()
        baseline = _targets(s, mandate)

        mandate.mandate_type = "Vermögensverwaltung"
        mandate.tenant.min_risk_score_for_mandate_bps = 100 * score + 1  # 1 bp ueber dem Score
        s.commit()
        with pytest.raises(DomainError) as info:
            generate_target_allocation(db=s, mandate=mandate, user_id=adv.id, preferences=None)
        assert info.value.reason_code == "RISK_SCORE_BELOW_FIRM_MINIMUM"
        s.rollback()

        mandate.tenant.min_risk_score_for_mandate_bps = 100 * score  # genau der Score: zugelassen
        s.commit()
        generate_target_allocation(db=s, mandate=mandate, user_id=adv.id, preferences=None)
        s.commit()
        at_threshold = _targets(s, mandate)

        mandate.tenant.min_risk_score_for_mandate_bps = None
        s.commit()
        generate_target_allocation(db=s, mandate=mandate, user_id=adv.id, preferences=None)
        s.commit()
        assert _targets(s, mandate) == at_threshold

        # Anlageberatung unter der Schwelle: Generierung moeglich, gleiche Allokation.
        mandate.mandate_type = "Anlageberatung"
        mandate.tenant.min_risk_score_for_mandate_bps = 100 * score + 1
        s.commit()
        generate_target_allocation(db=s, mandate=mandate, user_id=adv.id, preferences=None)
        s.commit()
        assert _targets(s, mandate) == baseline
    finally:
        s.close()
        engine.dispose()


def test_manual_and_recommendation_channels_call_the_gate():
    alloc = (BACKEND / "routers" / "allocation.py").read_text(encoding="utf-8")
    review = (BACKEND / "routers" / "review.py").read_text(encoding="utf-8")
    engine = (BACKEND / "services" / "portfolio_engine.py").read_text(encoding="utf-8")
    call = "assert_minimum_risk_score_for_assessment(mandate, assessment)"
    manual = alloc[alloc.index("def create_target_allocation("):]
    manual = manual[:manual.index("\ndef ")]
    assert call in manual
    run = review[review.index("def create_recommendation_run("):]
    run = run[:run.index("\ndef ")]
    assert call in run
    gen = engine[engine.index("def generate_target_allocation("):]
    gen = gen[:gen.index("\ndef ")]
    assert call in gen


# ------------------------------------------------------------ Risikoprofil-PDF

def test_pdf_text_without_points_and_only_with_threshold():
    from core.minimum_risk_score import min_risk_score_state

    assert min_risk_score_state(_Mandate("Vermögensverwaltung", _Tenant(None)), 10) is None
    assert min_risk_score_state(_Mandate("Vermögensverwaltung", None), 10) is None
    assert min_risk_score_state(_Mandate("Vermögensverwaltung", _Tenant(2600)), None) is None
    assert min_risk_score_state(_Mandate("Vermögensverwaltung", _Tenant(2600)), 25) == "below"
    assert min_risk_score_state(_Mandate("Vermögensverwaltung", _Tenant(2600)), 26) == "met"
    assert T.MIN_RISK_SCORE_PDF_TEXT == {"below": T.MIN_RISK_SCORE_PDF_BELOW_TEXT, "met": T.MIN_RISK_SCORE_PDF_MET_TEXT}
    for text in (T.MIN_RISK_SCORE_PDF_BELOW_TEXT, T.MIN_RISK_SCORE_PDF_MET_TEXT, T.MIN_RISK_SCORE_BLOCK_MESSAGE):
        assert not any(ch.isdigit() for ch in text), text  # keine Punktewerte im Kundendokument
        assert "ß" not in text and "vereinbart" not in text


def _render_risk_pdf_text(lines):
    from services.pdf.base import PDFContext, RisikoprofilData
    from services.pdf.reportlab_renderer import ReportLabRenderer
    from pypdf import PdfReader
    import io

    import datetime

    ctx = PDFContext(mandate_name="Muster Person", advisor_name="Berater", advisor_org="Muster AG",
                     report_date=datetime.date(2027, 1, 2), locale="de-CH")
    data = RisikoprofilData(risk_profile_label="Ausgewogen", risk_capacity_score=50, risk_tolerance_score=50,
                            risk_score_x10=25, mandate_type="Vermögensverwaltung", min_risk_score_lines=lines)
    pdf = ReportLabRenderer().render_risikoprofil(ctx, data)
    return " ".join(" ".join(page.extract_text() or "" for page in PdfReader(io.BytesIO(pdf)).pages).split())


def test_rendered_risk_profile_pdf_shows_the_requirement():
    text = _render_risk_pdf_text(((T.MIN_RISK_SCORE_PDF_TITLE, T.MIN_RISK_SCORE_PDF_BELOW_TEXT),))
    assert T.MIN_RISK_SCORE_PDF_TITLE.upper() in text.upper()
    assert "Ihr Risikoprofil erreicht diesen Mindestscore nicht" in text
    plain = _render_risk_pdf_text(())
    assert "Mindestscore" not in plain


def test_router_binds_the_firm_setting_into_the_pdf():
    src = (BACKEND / "routers" / "pdf_reports.py").read_text(encoding="utf-8")
    assert "min_risk_score_lines=_min_risk_score_lines(mandate, ra, risk_score_x10)," in src
    from routers.pdf_reports import _min_risk_score_lines

    firm = _Mandate("Vermögensverwaltung", _Tenant(2600))
    assert _min_risk_score_lines(firm, object(), 25) == ((T.MIN_RISK_SCORE_PDF_TITLE, T.MIN_RISK_SCORE_PDF_BELOW_TEXT),)
    assert _min_risk_score_lines(firm, object(), 26) == ((T.MIN_RISK_SCORE_PDF_TITLE, T.MIN_RISK_SCORE_PDF_MET_TEXT),)
    assert _min_risk_score_lines(firm, None, 25) == ()
    assert _min_risk_score_lines(_Mandate("Vermögensverwaltung", _Tenant(None)), object(), 25) == ()


# ------------------------------------------------------------ Firmen-API

from tests.test_w4_4_longevity_planning_quantile import api  # noqa: E402,F401  (Fixture: Admin-Client, Temp-DB)


def test_firm_setting_api_default_validation_clear_and_audit(api):
    from models.review import AuditLog

    client, factory = api
    assert client.get("/tenants/me").json()["min_risk_score_for_mandate_bps"] is None
    for bad in (-1, 10001, "26x", False, True, "2600", 2600.9, 2600.0):
        assert client.put("/tenants/me", json={"min_risk_score_for_mandate_bps": bad}).status_code == 422, bad
    resp = client.put("/tenants/me", json={"min_risk_score_for_mandate_bps": 2600})
    assert resp.status_code == 200, resp.text
    assert resp.json()["min_risk_score_for_mandate_bps"] == 2600
    # Andere Aenderung laesst die Schwelle stehen.
    assert client.put("/tenants/me", json={"display_name": "Firma AG"}).json()["min_risk_score_for_mandate_bps"] == 2600
    # 0 entfernt die Schwelle (gespeichert NULL).
    assert client.put("/tenants/me", json={"min_risk_score_for_mandate_bps": 0}).json()["min_risk_score_for_mandate_bps"] is None
    with factory() as s:
        entries = s.query(AuditLog).filter(AuditLog.field_name == "tenant.min_risk_score_for_mandate_bps").all()
        assert [(e.old_value, e.new_value) for e in entries] == [("keine", "2600"), ("2600", "keine")]


def test_migration_matches_model_and_runtime_patch():
    import database
    from models.tenant import Tenant

    assert "('min_risk_score_for_mandate_bps', 'INTEGER')," in Path(database.__file__).read_text(encoding="utf-8")
    column = Tenant.__table__.columns["min_risk_score_for_mandate_bps"]
    assert column.nullable is True and column.server_default is None
    migration = (BACKEND / "alembic" / "versions" / "f2c6a9d4b871_tenant_min_risk_score_for_mandate.py").read_text(encoding="utf-8")
    assert 'down_revision: Union[str, Sequence[str], None] = "d3b9f6a1c8e7"' in migration
    assert 'nullable=True' in migration


def test_admin_ui_offers_the_setting():
    admin = (FRONTEND / "admin-house-policy.js").read_text(encoding="utf-8")
    assert "API.put('/tenants/me', {min_risk_score_for_mandate_bps: value})" in admin
    assert "if (secId === 'sec-policy') loadMinRiskScore();" in admin
