"""H285-07: Das übersteuerte Risikoprofil-PDF nannte das berechnete Profil
nirgends (Kundin: berechnet «Defensiv», übersteuert auf «Aktien» -- «Defensiv»
kam 0-mal vor).

Fix: Der Abschnitt «Übersteuerung» zeigt berechnetes Profil (final_profile),
übersteuertes/wirksames Profil, Begründung, Kundenbestätigung, Warnhinweis und
Entscheid nebeneinander. Nur Profilnamen -- interne Punktewerte bleiben
bewusst draussen. Gespeicherte Werte und Fragebogen unverändert.
"""
from __future__ import annotations

from models.profiling import RiskAssessment
from services.pdf.base import RisikoprofilData
from services.pdf.documents import risikoprofil as doc
from services.pdf.styles import make_paragraph_styles
from tests.test_pdf_reports_override_reason_quality import (  # noqa: F401 (Fixtures)
    _pdf_text,
    _seed_mandate_with_override,
    advisor_user,
    auth_client,
    session_factory,
)

REASON = (
    "Der Kunde wünscht ausdrücklich eine höhere Aktienquote, weil er über weiteres, "
    "hier nicht erfasstes Vermögen verfügt und Verluste tragen kann."
)


def _flat(text: str) -> str:
    return " ".join(text.split())


def _override_section(text: str) -> str:
    flat = _flat(text)
    return flat[flat.index("Übersteuerung Dokumentierter Stand"):flat.index("Eignungsprüfung - Risikofragebogen")]


def _set(session_factory, mandate_id, **values):
    with session_factory() as db:
        ra = db.query(RiskAssessment).filter(RiskAssessment.mandate_id == mandate_id).one()
        for key, value in values.items():
            setattr(ra, key, value)
        db.commit()


def test_override_pdf_names_calculated_and_effective_profile(auth_client, advisor_user, session_factory):
    mandate_id = _seed_mandate_with_override(
        session_factory, advisor_user, override_reason=REASON, mandate_id="mdt-h28507-a",
    )
    _set(session_factory, mandate_id, final_score_x10=40, final_profile="Defensiv",
         override_score_x10=100, override_profile="Aktien",
         override_client_confirmed=1, override_warning_delivered=1)
    resp = auth_client.get(f"/mandates/{mandate_id}/reports/risikoprofil.pdf")
    assert resp.status_code == 200, resp.text
    text = _pdf_text(resp.content)
    section = _override_section(text)
    assert "Berechnetes Risikoprofil (gemäss Fragebogen) Defensiv" in section, section
    assert "Übersteuertes Risikoprofil (wirksam) Aktien" in section, section
    # Reihenfolge: berechnet, wirksam, Begründung, Bestätigungen, Entscheid.
    order = [section.index(label) for label in (
        "Berechnetes Risikoprofil", "Übersteuertes Risikoprofil", "Begründung",
        "Kundenbestätigung Ja", "Warnhinweis Zugestellt",
    )]
    assert order == sorted(order), section
    assert "Der Kunde wünscht ausdrücklich eine höhere Aktienquote" in section
    # Kopf bleibt das wirksame Profil, als übersteuert gekennzeichnet.
    flat = _flat(text)
    assert "RISIKOPROFIL Aktien" in flat and "ÜBERSTEUERT Ja" in flat, flat[:600]
    # Keine internen Punktewerte im Kundendokument.
    assert "4/10" not in flat and "10/10" not in flat


def test_override_pdf_shows_missing_confirmations_honestly(auth_client, advisor_user, session_factory):
    mandate_id = _seed_mandate_with_override(
        session_factory, advisor_user, override_reason=REASON, mandate_id="mdt-h28507-b",
    )  # Seed: berechnet «Ausgewogen», übersteuert «Dynamisch», ohne Bestätigungen
    resp = auth_client.get(f"/mandates/{mandate_id}/reports/risikoprofil.pdf")
    assert resp.status_code == 200, resp.text
    section = _override_section(_pdf_text(resp.content))
    assert "Berechnetes Risikoprofil (gemäss Fragebogen) Ausgewogen" in section, section
    assert "Übersteuertes Risikoprofil (wirksam) Dynamisch" in section, section
    assert "Kundenbestätigung Noch nicht dokumentiert" in section, section
    assert "Warnhinweis Noch nicht dokumentiert" in section, section


def test_not_overridden_pdf_has_no_override_section(auth_client, advisor_user, session_factory):
    mandate_id = _seed_mandate_with_override(
        session_factory, advisor_user, override_reason=None, mandate_id="mdt-h28507-c",
    )
    _set(session_factory, mandate_id, is_overridden=0, override_score_x10=None, override_profile=None)
    resp = auth_client.get(f"/mandates/{mandate_id}/reports/risikoprofil.pdf")
    assert resp.status_code == 200, resp.text
    flat = _flat(_pdf_text(resp.content))
    assert "Berechnetes Risikoprofil" not in flat and "Übersteuertes Risikoprofil" not in flat
    assert "RISIKOPROFIL Ausgewogen" in flat and "ÜBERSTEUERT Nein" in flat


def _table_rows(data, *, advisor_annex=False):
    table = doc._override_documentation(data, make_paragraph_styles(), advisor_annex=advisor_annex)
    return [(left.text, right.text) for left, right in table._cellvalues]


def test_override_table_without_stored_calculated_profile_invents_nothing():
    data = RisikoprofilData(
        risk_profile_label="Aktien", risk_capacity_score=40, risk_tolerance_score=100,
        is_overridden=True, override_reason=REASON,
    )
    rows = dict(_table_rows(data))
    assert rows["Berechnetes Risikoprofil (gemäss Fragebogen)"] == "Nicht dokumentiert"
    assert rows["Übersteuertes Risikoprofil (wirksam)"] == "Aktien"


def test_advisor_annex_table_names_both_profiles_too():
    data = RisikoprofilData(
        risk_profile_label="Aktien", risk_capacity_score=40, risk_tolerance_score=100,
        is_overridden=True, calculated_profile_label="Defensiv", override_reason=REASON,
        override_client_confirmed=True, override_warning_delivered=True,
    )
    rows = _table_rows(data, advisor_annex=True)
    assert rows[1] == ("Berechnetes Risikoprofil (gemäss Fragebogen)", "Defensiv")
    assert rows[2] == ("Übersteuertes Risikoprofil (wirksam)", "Aktien")
    assert [left for left, _ in rows[3:6]] == ["Begründung", "Kundenbestätigung", "Warnhinweis"]
