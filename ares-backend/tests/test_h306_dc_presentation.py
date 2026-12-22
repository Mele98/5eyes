"""H-306 Audit Depotcheck (Auditor dc), Darstellung: Depot-Check-PDF und App.

Rendert das Depot-Check-PDF direkt aus ``DepotCheckData`` (ohne DB) und prueft
den Kundentext; die Frontend-Proben lesen den echten App-Code. Die
DB-gestuetzten Proben des Auditors liegen in
``docs/audits/reproducers/h306_dc/``.
"""
from __future__ import annotations

from datetime import date
from io import BytesIO

import pytest


def _ctx():
    from services.pdf.base import PDFContext

    return PDFContext(mandate_name="Muster Mandat", advisor_name="Beratung", advisor_org="Beratungshaus",
                      report_date=date(2026, 12, 22), audit_hash="h306")


def _pages(data) -> list[str]:
    from pypdf import PdfReader

    from services.pdf.reportlab_renderer import ReportLabRenderer

    pdf = ReportLabRenderer().render_depotcheck(_ctx(), data)
    return [" ".join((p.extract_text() or "").split()) for p in PdfReader(BytesIO(pdf)).pages]


def _base(**kw):
    from services.pdf.base import DepotCheckData

    values = dict(
        mandate_number="M-H306",
        cost_disclosure={"data_pending": True, "note": "Daten ausstehend."},
        performance={"data_pending": True, "note": "Daten ausstehend."},
    )
    values.update(kw)
    return DepotCheckData(**values)


# AUD-DC-07 -----------------------------------------------------------------
def test_dc07_pdf_prints_holdings_date_and_valuation_date_separately():
    flat = " ".join(_pages(_base(
        snapshot_id="dps-1", snapshot_hash="abcdef0123456789", as_of="2026-12-22",
        holdings_as_of="2019-01-31",
        holdings_age_note="Der Bestand ist per 31.01.2019 erfasst und damit 2059 Bankarbeitstage alt.",
    )))
    assert "Bewertungsstichtag 22.12.2026, Bestandsstichtag 31.01.2019, Prüfsumme abcdef01." in flat
    assert "Bestandsstichtag 22.12.2026" not in flat
    assert "2059 Bankarbeitstage alt" in flat


def test_dc07_holdings_age_note_follows_the_portfolio_data_policy():
    from services.portfolio_data_release_gate import holdings_age_note, load_policy_state

    policy, error = load_policy_state()
    assert policy is not None, error
    note = holdings_age_note("2019-01-31", "2026-12-22")
    assert note and note.startswith("Der Bestand ist per 31.01.2019 erfasst")
    assert f"höchstens {policy.final_max_business_days} " in note
    assert holdings_age_note("2026-12-22", "2026-12-22") is None  # tagesaktuell: kein Hinweis
    assert holdings_age_note(None, "2026-12-22") is None


# AUD-DC-06 -----------------------------------------------------------------
def test_dc06_pdf_prints_every_warning():
    warnings = [f"Hinweis Nummer {i:02d} zum Depot mit eigenem Wortlaut" for i in range(1, 12)]
    flat = " ".join(_pages(_base(warnings=warnings)))
    missing = [w for w in warnings if w not in flat]
    assert not missing, missing
