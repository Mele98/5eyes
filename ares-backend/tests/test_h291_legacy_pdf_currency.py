"""H-291 §4 (Codex): Legacy-PDF-Kostenausweis darf unbekannte Waehrung nicht zu CHF machen.

Befund: services/pdf/components/kostenausweis.py:53,102 setzten
``str(data.get("currency") or "CHF")`` -- ein Kostennachweis ohne (oder mit
ungueltiger) Waehrung erschien im FIDLEG-Kostenausweis als CHF-Betrag.

Vertrag: fehlende/ungueltige Waehrung -> offen ausgewiesenes «Währung
unbekannt», keine Betraege, kein «CHF», kein «Schweizer Franken». Gueltige
Waehrungen (CHF, EUR) bleiben unveraendert.
"""
from __future__ import annotations

from io import BytesIO

import pytest
from pypdf import PdfReader
from reportlab.platypus import SimpleDocTemplate

from services.pdf.components.advisory_palette import (
    MARGIN_BOTTOM,
    MARGIN_LEFT,
    MARGIN_RIGHT,
    MARGIN_TOP,
    PAGE_SIZE,
    make_advisory_styles,
)
from services.pdf.components.kostenausweis import (
    build_kostenausweis_flowables,
    build_retrocession_flowables,
)


def _data(currency):
    data = {
        "data_pending": False,
        "advisory_wealth_rappen": 100_000_000,
        "totals": {
            "one_time_rappen": 1_000_000,
            "annual_rappen": 500_000,
            "first_year_rappen": 1_500_000,
            "one_time_bps": 100,
            "annual_bps": 50,
            "first_year_bps": 150,
        },
        "cost_items": [
            {
                "label": "Beratungshonorar",
                "category": "service",
                "frequency": "jährlich",
                "amount_rappen": 500_000,
                "bps": 50,
            },
        ],
        "product_retrocessions": {
            "lines": [
                {
                    "product_name": "Fonds A",
                    "isin": "CH0000000001",
                    "status": "known",
                    "rate_bps": 40,
                    "estimated_annual_rappen": 40_000,
                },
            ],
        },
    }
    if currency is not _MISSING:
        data["currency"] = currency
    return data


_MISSING = object()


def _pdf_text(flowables) -> str:
    buffer = BytesIO()
    SimpleDocTemplate(
        buffer,
        pagesize=PAGE_SIZE,
        topMargin=MARGIN_TOP,
        bottomMargin=MARGIN_BOTTOM,
        leftMargin=MARGIN_LEFT,
        rightMargin=MARGIN_RIGHT,
    ).build(flowables)
    reader = PdfReader(BytesIO(buffer.getvalue()))
    # Zeilenumbrueche im schmalen Statusfeld normalisieren.
    return " ".join(" ".join(page.extract_text() or "" for page in reader.pages).split())


@pytest.mark.parametrize("currency", [_MISSING, None, "", "  ", "XX", "CH F", 123, True])
def test_unknown_currency_is_shown_openly_never_chf(currency):
    text = _pdf_text(build_kostenausweis_flowables(_data(currency), make_advisory_styles()))

    assert "Währung unbekannt" in text
    assert "CHF" not in text
    assert "Schweizer Franken" not in text
    # Keine Betraege in einer erfundenen Waehrung.
    assert "1'000'000" not in text
    assert "5'000" not in text


@pytest.mark.parametrize("currency", [_MISSING, None, ""])
def test_retrocession_block_without_currency_shows_no_chf_amounts(currency):
    text = _pdf_text(build_retrocession_flowables(_data(currency), make_advisory_styles()))

    assert "Währung unbekannt" in text
    assert "CHF" not in text
    assert "400" not in text


@pytest.mark.parametrize(
    ("currency", "unit", "name"),
    [("CHF", "CHF", "Schweizer Franken"), ("eur", "EUR", "Euro")],
)
def test_known_currency_still_renders_amounts(currency, unit, name):
    text = _pdf_text(build_kostenausweis_flowables(_data(currency), make_advisory_styles()))

    assert "Währung unbekannt" not in text
    assert f"{unit} 1'000'000" in text
    assert f"in {name}" in text


def test_pending_payload_without_currency_does_not_claim_swiss_francs():
    text = _pdf_text(build_kostenausweis_flowables(
        {"data_pending": True, "warnings": ["Kostenbasis fehlt."]},
        make_advisory_styles(),
    ))

    assert "Daten ausstehend" in text
    assert "Schweizer Franken" not in text
    assert "in der Mandatswährung" in text
