"""H-291 §4 (Codex): leere Zielanalyse im Anlagestrategie-PDF offen ausweisen.

Befund: routers/pdf_reports.py:1209-1250 liefert ``goal_analysis=[]`` (keine
persistierte Quelle mit Fehlbetrag, Waehrung, Stand und Bezugsgroesse; siehe
GOAL-ANALYSIS-PDF-DEAD-SOURCE-001). Das PDF schrieb dazu «Noch keine
Zielerreichungsanalyse gespeichert. Wird mit 'Anlagestrategie berechnen'
generiert.» -- falsch, denn Neuberechnen fuellt den Abschnitt nie, und es
liess offen, ob die Ziele gedeckt sind.

Vertrag: beide Dokumentpfade sagen ausdruecklich «Zielanalyse in diesem
Bericht nicht verfügbar» samt Grund; kein Fehlbetrag 0, keine Deckung, keine
Handlungsanweisung, die den Abschnitt nicht fuellt. Mit echter Zielanalyse
bleibt der Abschnitt unveraendert.
"""
from __future__ import annotations

from datetime import date
from io import BytesIO

import pytest
from pypdf import PdfReader
from reportlab.lib.pagesizes import A4
from reportlab.platypus import SimpleDocTemplate

from services.pdf.base import AnlagestrategieData, PDFContext
from services.pdf.documents import anlagestrategie as doc

# Erwarteter Kundentext als Literal (nicht aus dem Modul importiert), damit der
# Test ohne Fix an der Aussage rot wird und nicht am Import.
TITLE = "Zielanalyse in diesem Bericht nicht verfügbar"
REASON_PARTS = (
    "keine Zielanalyse mit Fehlbetrag, Währung, Stand und Bezugsgrösse gespeichert",
    "weder einen Fehlbetrag noch eine Deckung der Ziele",
)


@pytest.fixture
def ctx() -> PDFContext:
    return PDFContext(
        mandate_name="Hans Muster",
        advisor_name="Anna Berater",
        advisor_org="Muster Partner AG",
        report_date=date(2026, 12, 20),
        audit_hash="abc123def456789012345678",
        locale="de-CH",
    )


def _data(**overrides) -> AnlagestrategieData:
    values = dict(
        target_allocation_bps={
            "equities": 6000, "bonds": 3000, "real_estate": 500,
            "alternatives": 0, "liquidity": 500,
        },
        cma_expected_return_bps=485,
        cma_expected_vol_bps=1120,
        horizon_years=10,
        risk_profile_label="Wachstumsorientiert",
        risk_score_x10=75,
        mandate_number="M-100001",
        advisory_wealth_rappen=1_000_000_00,
    )
    values.update(overrides)
    return AnlagestrategieData(**values)


def _text(flowables) -> str:
    buffer = BytesIO()
    SimpleDocTemplate(buffer, pagesize=A4).build(flowables)
    reader = PdfReader(BytesIO(buffer.getvalue()))
    return " ".join(" ".join(page.extract_text() or "" for page in reader.pages).split())


# build_anlagestrategie_flowables liefert den Dokumentaufbau in Vorlagen-
# reihenfolge (_build_anlagestrategie_flowables_template_order); der
# ReportLab-Renderer ruft genau diese Funktion.
_BUILDERS = [pytest.param(doc.build_anlagestrategie_flowables, id="anlagestrategie")]



@pytest.mark.parametrize("builder", _BUILDERS)
def test_empty_goal_analysis_is_shown_as_unavailable(ctx, builder):
    text = _text(builder(ctx, _data(goal_analysis=[])))

    assert TITLE in text
    for part in REASON_PARTS:
        assert part in text, part
    # Keine falsche Handlungsanweisung: Neuberechnen fuellt den Abschnitt nicht.
    assert "Noch keine Zielerreichungsanalyse gespeichert" not in text
    assert "Wird mit 'Anlagestrategie berechnen' generiert" not in text


@pytest.mark.parametrize("builder", _BUILDERS)
def test_real_goal_analysis_still_renders_without_unavailable_notice(ctx, builder):
    data = _data(goal_analysis=[
        {"goal_id": "g-1", "rank": 1, "label": "Hauskauf 2030", "median_achievement_pct": 92,
         "target_amount_rappen": 500_000_00, "projected_value_rappen": 480_000_00,
         "target_kind": "wealth_at_t"},
    ])
    text = _text(builder(ctx, data))

    assert "Hauskauf 2030" in text
    assert TITLE not in text
