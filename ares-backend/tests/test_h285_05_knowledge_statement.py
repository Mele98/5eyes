"""H285-05: Das Risikoprofil-PDF behauptete «Risikofähigkeit, Risikobereitschaft,
Anlagehorizont sowie Kenntnisse und Erfahrungen wurden dokumentiert», obwohl die
Fragen 1 und 2 im selben Dokument überall «keine Angabe» auswiesen (und Frage 4
«Herkunft: Keine Angabe»).

Fix: Der Satz der Beraterdokumentation wird aus genau den Antworten abgeleitet,
die die Fragebogen-Tabelle druckt -- vollständig / teilweise (mit Anzahl) /
keine Angabe. Fragebogen, Punkte und Ablauf bleiben unverändert.
"""
from __future__ import annotations

import json

import pytest

from services.pdf.components.eignungspruefung import (
    knowledge_answer_coverage,
    suitability_documentation_note,
)
from tests.test_pdf_reports_override_reason_quality import (  # noqa: F401 (Fixtures)
    _now,
    _pdf_text,
    advisor_user,
    auth_client,
    session_factory,
)

OLD_CLAIM = "sowie Kenntnisse und Erfahrungen wurden dokumentiert"
CORE = "Risikofähigkeit, Risikobereitschaft und Anlagehorizont wurden dokumentiert."
NONE = "Zu Kenntnissen und Erfahrungen (Fragen 1 und 2) liegt keine Angabe vor."
NO_SOURCE = "Zur Herkunft des Einkommens (Frage 4) liegt keine Angabe vor."

SERVICES = ("Vermögensverwaltung", "Anlageberatung", "Stiftungsprodukte")
INSTRUMENTS = ("Anlagefonds", "Aktien", "Obligationen", "Geldmarktprodukte",
               "Immobilien", "Infrastruktur", "Edelmetalle")


def _maps(stated_services=(), stated_instruments=()):
    services = {k: {"known": int(k in stated_services), "informed": 0} for k in SERVICES}
    instruments = {k: {"known": 0, "informed": int(k in stated_instruments)} for k in INSTRUMENTS}
    return services, instruments


def _answers(services, instruments, source="Berufliche Tätigkeit (selbstständig oder unselbstständig)"):
    return [
        {"question_number": 1, "question_section": "Kenntnisse & Erfahrungen",
         "answer_label": "Finanzdienstleistungen: " + json.dumps(services, ensure_ascii=False), "answer_points": 0},
        {"question_number": 2, "question_section": "Kenntnisse & Erfahrungen",
         "answer_label": "Finanzinstrumente: " + json.dumps(instruments, ensure_ascii=False), "answer_points": 0},
        {"question_number": 4, "question_section": "Risikofähigkeit",
         "answer_label": "Herkunft: " + (source or "Keine Angabe"), "answer_points": 0},
    ]


# ── Ableitung (ohne PDF) ─────────────────────────────────────────────────────

def test_nothing_stated_is_not_called_documented():
    services, instruments = _maps()
    answers = _answers(services, instruments, source=None)
    assert knowledge_answer_coverage(answers=answers) == (0, 10)
    note = suitability_documentation_note(answers=answers)
    assert OLD_CLAIM not in note
    assert note == f"{CORE} {NONE} {NO_SOURCE}"


def test_partial_answers_are_counted():
    services, instruments = _maps(("Anlageberatung",), ("Anlagefonds", "Aktien"))
    answers = _answers(services, instruments)
    assert knowledge_answer_coverage(answers=answers) == (3, 10)
    note = suitability_documentation_note(answers=answers)
    assert OLD_CLAIM not in note
    assert note == (
        f"{CORE} Zu Kenntnissen und Erfahrungen (Fragen 1 und 2) liegen Angaben zu "
        "3 von 10 Positionen vor; zu den übrigen Positionen liegt keine Angabe vor."
    )


def test_complete_answers_keep_the_full_statement():
    services, instruments = _maps(SERVICES, INSTRUMENTS)
    answers = _answers(services, instruments)
    assert knowledge_answer_coverage(answers=answers) == (10, 10)
    assert suitability_documentation_note(answers=answers) == (
        "Risikofähigkeit, Risikobereitschaft, Anlagehorizont "
        "sowie Kenntnisse und Erfahrungen wurden dokumentiert."
    )


def test_missing_answers_count_as_not_stated():
    """Kein Antwortsatz (Altbestand): die Tabelle druckt «Nicht beantwortet»."""
    assert knowledge_answer_coverage(answers=[]) == (0, 2)
    note = suitability_documentation_note(answers=[])
    assert NONE in note and NO_SOURCE in note and OLD_CLAIM not in note


def test_fallback_maps_and_free_text_follow_the_printed_answer():
    # Ohne Antwortzeile gilt die gespeicherte Kenntnis-Tabelle (wie in der Tabelle).
    assert knowledge_answer_coverage(
        answers=[], services_knowledge={"Anlageberatung": True, "Vermögensverwaltung": False},
        instruments_knowledge={"Aktien": False},
    ) == (1, 3)
    # Freitext wird als eine Angabe gezählt (er wird unverändert gedruckt).
    free = [{"question_number": 1, "answer_label": "Langjährige Erfahrung mit Anlageberatung"},
            {"question_number": 2, "answer_label": "Finanzinstrumente: {\"Aktien\":{\"known\":1,\"informed\":0}}"}]
    assert knowledge_answer_coverage(answers=free) == (2, 2)


def test_statement_matches_the_printed_table_rule():
    """«keine Angabe» in der Tabelle <=> Position zählt nicht als Angabe."""
    from services.pdf.components.eignungspruefung import _knowledge_summary

    services, instruments = _maps(("Anlageberatung",), ("Aktien",))
    printed = _knowledge_summary(services) + "; " + _knowledge_summary(instruments)
    stated, total = knowledge_answer_coverage(answers=_answers(services, instruments))
    assert printed.count("keine Angabe") == total - stated == 8


# ── Risikoprofil-PDF über die echte Route ───────────────────────────────────

def _seed(session_factory, advisor_user, mandate_id, answers):
    from models.clients import Client
    from models.mandates import Mandate
    from models.profiling import RiskAssessment, RiskAssessmentAnswer

    by_number = {a["question_number"]: a for a in answers}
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
            investment_horizon_years=4, investment_horizon_label="4 bis 5 Jahre",
            risk_capacity_score_x10=40,
            q_investment_goal_points=1, q_risk_preference_points=1, q_risk_behavior_points=1,
            risk_willingness_total=3, risk_willingness_profile="Kapitalschutz",
            risk_willingness_score_x10=10,
            final_score_x10=10, final_profile="Kapitalschutz",
            is_overridden=0,
            knowledge_services_json=by_number[1]["answer_label"].split(": ", 1)[1],
            knowledge_instruments_json=by_number[2]["answer_label"].split(": ", 1)[1],
            assessed_at=_now(), assessed_by=advisor_user.id,
            created_at=_now(), updated_at=_now(),
        ))
        for answer in answers:
            db.add(RiskAssessmentAnswer(
                id=f"raa-{mandate_id}-{answer['question_number']}", assessment_id="ra-" + mandate_id,
                question_number=answer["question_number"], question_section=answer["question_section"],
                answer_label=answer["answer_label"], answer_points=0, created_at=_now(),
            ))
        db.commit()
    return mandate_id


def _flat(text: str) -> str:
    return " ".join(text.split())


def _note(text: str) -> str:
    flat = _flat(text)
    return flat[flat.index("Beraterdokumentation"):flat.index("Rechtlicher Hinweis")]


def test_pdf_without_knowledge_answers_does_not_claim_documentation(auth_client, advisor_user, session_factory):
    services, instruments = _maps()
    mandate_id = _seed(session_factory, advisor_user, "mdt-h28505-none", _answers(services, instruments, source=None))
    resp = auth_client.get(f"/mandates/{mandate_id}/reports/risikoprofil.pdf")
    assert resp.status_code == 200, resp.text
    text = _pdf_text(resp.content)
    assert _flat(text).count("keine Angabe") >= 10  # Tabelle: alle Positionen ohne Angabe
    note = _note(text)
    assert OLD_CLAIM not in _flat(text)
    assert CORE in note and NONE in note and NO_SOURCE in note, note


def test_pdf_with_partial_knowledge_answers_states_the_count(auth_client, advisor_user, session_factory):
    services, instruments = _maps(("Anlageberatung",), ("Anlagefonds", "Aktien"))
    mandate_id = _seed(session_factory, advisor_user, "mdt-h28505-part", _answers(services, instruments))
    resp = auth_client.get(f"/mandates/{mandate_id}/reports/risikoprofil.pdf")
    assert resp.status_code == 200, resp.text
    note = _note(_pdf_text(resp.content))
    assert OLD_CLAIM not in note
    assert "liegen Angaben zu 3 von 10 Positionen vor" in note, note
    assert "zu den übrigen Positionen liegt keine Angabe vor" in note, note
    assert NO_SOURCE not in note


def test_pdf_with_complete_knowledge_answers_keeps_the_statement(auth_client, advisor_user, session_factory):
    services, instruments = _maps(SERVICES, INSTRUMENTS)
    mandate_id = _seed(session_factory, advisor_user, "mdt-h28505-full", _answers(services, instruments))
    resp = auth_client.get(f"/mandates/{mandate_id}/reports/risikoprofil.pdf")
    assert resp.status_code == 200, resp.text
    text = _pdf_text(resp.content)
    note = _note(text)
    assert "Anlagehorizont sowie Kenntnisse und Erfahrungen wurden dokumentiert." in note, note
    assert "keine Angabe" not in _flat(text)


def test_override_note_is_unchanged(auth_client, advisor_user, session_factory):
    """Übersteuerte Profile behalten ihren Dokumentationssatz (eigener Befund H285-07)."""
    from tests.test_pdf_reports_override_reason_quality import _seed_mandate_with_override

    mandate_id = _seed_mandate_with_override(
        session_factory, advisor_user, mandate_id="mdt-h28505-ovr",
        override_reason="Kunde hat umfangreiche Erfahrung und wünscht bewusst ein aggressiveres Profil.",
    )
    resp = auth_client.get(f"/mandates/{mandate_id}/reports/risikoprofil.pdf")
    assert resp.status_code == 200, resp.text
    note = _note(_pdf_text(resp.content))
    assert "Berater-Override wurde dokumentiert." in note
    assert OLD_CLAIM not in note
