"""H285-04: Antwort «3 bis 5 Jahre» (Frage 8) erschien in der Auswertung als
«4 bis 5 Jahre» und im Kopf des Risikoprofil-PDF als «4 Jahre», waehrend
Frage 8 im selben Dokument «3 bis 5 Jahre» druckte (analog «5 bis 7» ->
«6 bis 7» / «6 Jahre»).

Ursache: gespeichert wird die kanonische Matrix-Stufe («4 bis 5 Jahre») und
der Matrix-Stuetzwert (4); beide sind Rechengroessen, keine Kundenangabe.
Fix: eine Anzeige-Tabelle (core.customer_terms, Blatt ohne Abhaengigkeiten)
fuer PDF und -- per Paritaetstest gebunden -- fuer die Maske. Der Rechenkern bleibt
unveraendert (hier mitgeprueft).
"""
from __future__ import annotations

import json

import pytest

from core.customer_terms import HORIZON_DISPLAY_LABELS, horizon_display_label
from services.risk_questionnaire_integrity import HORIZON_OPTIONS
from services.risk_scoring import (
    CANONICAL_HORIZON_LABELS,
    HORIZON_YEARS,
    canonicalize_horizon_label,
)
from tests import monolith_risk_js as risk_js
from tests.test_pdf_reports_override_reason_quality import (  # noqa: F401 (Fixtures)
    _now,
    _pdf_text,
    advisor_user,
    auth_client,
    session_factory,
)

# Rechenkern: Matrix-Stuetzwert je Antwort des Fragebogens (unveraendert).
ENGINE_YEARS = {
    "Bis 2 Jahre": 1,
    "2 bis 3 Jahre": 2,
    "3 bis 5 Jahre": 4,
    "5 bis 7 Jahre": 6,
    "8 bis 11 Jahre": 9,
    "Mehr als 12 Jahre": 15,
}


def test_stored_label_is_shown_in_questionnaire_wording():
    assert horizon_display_label("4 bis 5 Jahre") == "3 bis 5 Jahre"
    assert horizon_display_label("6 bis 7 Jahre") == "5 bis 7 Jahre"
    assert horizon_display_label("3 bis 5 Jahre") == "3 bis 5 Jahre"
    assert horizon_display_label(" 5 bis 7 Jahre ") == "5 bis 7 Jahre"


def test_every_known_label_displays_as_a_questionnaire_option():
    assert set(HORIZON_DISPLAY_LABELS) == set(CANONICAL_HORIZON_LABELS) == set(HORIZON_YEARS)
    assert set(HORIZON_DISPLAY_LABELS.values()) == set(HORIZON_OPTIONS)
    for label in CANONICAL_HORIZON_LABELS:
        # Alt-Label und seine kanonische Stufe zeigen dieselbe Antwort.
        assert horizon_display_label(label) == horizon_display_label(canonicalize_horizon_label(label)), label


def test_display_never_changes_the_engine_horizon():
    """Anzeige-Label und gespeichertes Label fuehren auf denselben Stuetzwert."""
    assert {o: HORIZON_YEARS[canonicalize_horizon_label(o)] for o in HORIZON_OPTIONS} == ENGINE_YEARS
    for label in CANONICAL_HORIZON_LABELS:
        shown = horizon_display_label(label)
        assert HORIZON_YEARS[canonicalize_horizon_label(shown)] == HORIZON_YEARS[label], label


def test_unknown_or_missing_label_is_not_invented():
    assert horizon_display_label("9 bis 99 Jahre") == "9 bis 99 Jahre"
    assert horizon_display_label("") == ""
    assert horizon_display_label(None) == ""


@pytest.mark.skipif(risk_js.NODE is None, reason="node nicht installiert")
def test_frontend_mapping_matches_backend_for_every_label():
    labels = sorted(CANONICAL_HORIZON_LABELS)
    out = risk_js.run_node(
        risk_js.monolith_js()
        + "\nvar labels=" + json.dumps(labels) + ";"
        + "\nconsole.log(JSON.stringify({shown:labels.map(displayRiskHorizonLabel),"
        + "options:RISK_HORIZON_OPTIONS,keys:Object.keys(RISK_HORIZON_DISPLAY_LABELS).sort()}));"
    )
    data = json.loads(out)
    assert dict(zip(labels, data["shown"])) == HORIZON_DISPLAY_LABELS
    assert data["keys"] == labels
    assert {o["label"]: o["years"] for o in data["options"]} == ENGINE_YEARS


def test_frontend_evaluation_renders_the_display_label():
    from tests.monolith_source import read_monolith_bundle

    src = read_monolith_bundle()
    assert "' · Horizont ' + displayRiskHorizonLabel(normalized.horizonLabel)" in src
    assert "' · Horizont ' + normalized.horizonLabel" not in src


def _seed(session_factory, advisor_user, mandate_id, *, label, years):
    from models.clients import Client
    from models.mandates import Mandate
    from models.profiling import RiskAssessment, RiskAssessmentAnswer

    with session_factory() as db:
        db.add(advisor_user)
        db.add(Client(
            id="cli-" + mandate_id, client_number="C-" + mandate_id, first_name="A", last_name="B",
            country_of_residence="CH", language="DE", household_type="Einzelperson",
            client_classification="Privatkunde", is_professional_opt_out=0,
            is_qualified_investor=0, advisor_id=advisor_user.id,
            created_at=_now(), updated_at=_now(),
        ))
        db.add(Mandate(
            id=mandate_id, client_id="cli-" + mandate_id, mandate_number="M-" + mandate_id,
            mandate_type="Anlageberatung", status="Aktiv", base_currency="CHF",
            advisory_language="DE", opened_at="2026-06-08",
            created_at=_now(), updated_at=_now(),
        ))
        db.add(RiskAssessment(
            id="ra-" + mandate_id, mandate_id=mandate_id, version=1, is_current=1,
            valid_from="2026-01-01",
            q_income_points=2, q_obligations_points=0, q_savings_points=3, q_wealth_points=0,
            risk_capacity_total=5, risk_capacity_profile="Sicherheitsorientiert",
            investment_horizon_years=years, investment_horizon_label=label,
            risk_capacity_score_x10=40,
            q_investment_goal_points=4, q_risk_preference_points=4, q_risk_behavior_points=4,
            risk_willingness_total=12, risk_willingness_profile="Aktien",
            risk_willingness_score_x10=100,
            final_score_x10=40, final_profile="Defensiv",
            is_overridden=0,
            assessed_at=_now(), assessed_by=advisor_user.id,
            created_at=_now(), updated_at=_now(),
        ))
        db.add(RiskAssessmentAnswer(
            id="raa-" + mandate_id, assessment_id="ra-" + mandate_id, question_number=8,
            question_section="Risikofähigkeit",
            answer_label=horizon_display_label(label) + " · Matrix-Faktor", answer_points=0,
            created_at=_now(),
        ))
        db.commit()
    return mandate_id


@pytest.mark.parametrize(
    "stored, years, shown, wrong",
    [
        ("4 bis 5 Jahre", 4, "3 bis 5 Jahre", ("4 bis 5 Jahre", "\n4 Jahre")),
        ("6 bis 7 Jahre", 6, "5 bis 7 Jahre", ("6 bis 7 Jahre", "\n6 Jahre")),
    ],
)
def test_risikoprofil_pdf_header_uses_the_answer_wording(
    auth_client, advisor_user, session_factory, stored, years, shown, wrong,
):
    mandate_id = _seed(
        session_factory, advisor_user, "mdt-h28504-%d" % years, label=stored, years=years,
    )
    resp = auth_client.get(f"/mandates/{mandate_id}/reports/risikoprofil.pdf")
    assert resp.status_code == 200, resp.text
    text = _pdf_text(resp.content)
    header = text[text.index("ANLAGEHORIZONT"):text.index("MANDAT\n")]
    assert shown in header, header
    # Kopf und Frage 8: dieselbe Angabe, zweimal im Dokument.
    assert text.count(shown) == 2, text
    for bad in wrong:
        assert bad not in text, bad


def test_risikoprofil_pdf_header_falls_back_to_years_without_label():
    """Altaufrufer ohne Label behalten die bisherige Anzeige."""
    from services.pdf.base import RisikoprofilData
    from services.pdf.documents import risikoprofil as doc
    from services.pdf.styles import make_paragraph_styles

    data = RisikoprofilData(
        risk_profile_label="Defensiv", risk_capacity_score=40, risk_tolerance_score=40,
        experience_years=9,
    )
    table = doc._profile_summary_table(data, make_paragraph_styles())
    assert "9 Jahre" in table._cellvalues[0][1].text
