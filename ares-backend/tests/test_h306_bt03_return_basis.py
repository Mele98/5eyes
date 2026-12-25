"""H-306 AUD-BT-03 (D9/BT-12): Renditebasis je Reihe sichtbar.

Befund: Zeilen mit Basis ``PR`` (Kursrendite ohne Dividenden) oder ohne Basis
gingen ohne Kennzeichnung in den Kunden-Backtest (``return_basis`` wurde
«gemischt» bzw. ``None``, die Hinweise schwiegen) -- Total-Return-Anmutung.
Jetzt: Pflichthinweis ``return_basis`` in JSON (required_notices +
return_basis_series), App (rendert dieselben Hinweise) und PDF.
"""
from __future__ import annotations

import datetime as _dt
import io

import pytest

from tests.test_h292_bt01_backtest_fx import DE, _annual, _mandate, _run, sf  # noqa: F401

BAL = {"equities": 4500, "bonds": 3500, "real_estate": 1000, "alternatives": 500, "liquidity": 500}


def _basis_text(res) -> str:
    return next(n["text"] for n in res["required_notices"] if n["key"] == "return_basis")


def _seed(SF, equity_basis):
    mid = _mandate(SF, weights=BAL)
    for y in range(2015, 2025):
        _annual(SF, y, {de: 600 for de in DE[1:]}, currency="CHF")
        _annual(SF, y, {DE[0]: 800}, currency="CHF", basis=equity_basis)
    return mid


@pytest.mark.parametrize("basis, expected", [
    ("PR", "Renditebasis je Reihe: Aktien Kursrendite ohne Dividenden und Erträge; Obligationen, "
           "Immobilien, Alternative, Liquidität Gesamtrendite (Erträge wieder angelegt)."),
    (None, "Renditebasis je Reihe: Aktien Renditebasis unbekannt (Dividenden und Erträge nicht belegt); "
           "Obligationen, Immobilien, Alternative, Liquidität Gesamtrendite (Erträge wieder angelegt)."),
    ("TR", "Renditebasis: Gesamtrendite (Erträge wieder angelegt) für alle Reihen."),
])
def test_engine_labels_return_basis_per_series(sf, basis, expected):  # noqa: F811
    res = _run(sf, _seed(sf, basis), start_year=2015, end_year=2024)
    assert _basis_text(res) == expected
    assert res["return_basis_series"][0] == ["Aktien", basis]


def test_unweighted_series_are_not_listed(sf):  # noqa: F811
    mid = _mandate(sf, weights={"equities": 0, "bonds": 10000, "real_estate": 0, "alternatives": 0,
                                "liquidity": 0})
    for y in range(2015, 2025):
        _annual(sf, y, {de: 600 for de in DE[1:]}, currency="CHF")
        _annual(sf, y, {DE[0]: 800}, currency="CHF", basis="PR")
    res = _run(sf, mid, start_year=2015, end_year=2024)
    assert _basis_text(res) == "Renditebasis: Gesamtrendite (Erträge wieder angelegt) für alle Reihen."


def test_pdf_shows_price_return_label(sf):  # noqa: F811
    from pypdf import PdfReader

    from models.mandates import Mandate
    from routers.pdf_reports import _build_backtest_data
    from services.pdf.base import PDFContext
    from services.pdf.reportlab_renderer import ReportLabRenderer

    mid = _seed(sf, "PR")
    with sf() as s:
        data = _build_backtest_data(s.get(Mandate, mid), s, start_year=2015, end_year=2024,
                                    benchmark_weights_bps=None)
        ctx = PDFContext(mandate_name="T", advisor_name="A", report_date=_dt.date(2026, 12, 22),
                         base_currency="CHF")
        pdf = ReportLabRenderer().render_backtest(ctx, data)
    flat = " ".join("\n".join(p.extract_text() or "" for p in PdfReader(io.BytesIO(pdf)).pages).split())
    assert "Aktien Kursrendite ohne Dividenden und Erträge" in flat


def test_data_without_basis_is_never_silent():
    from core.customer_terms import required_notices

    notes = {n["key"]: n["text"] for n in required_notices(currency="CHF", resolution_used="daily")}
    assert notes["return_basis"].startswith("Renditebasis der Kursdaten nicht hinterlegt")


def test_compliance_doc_lists_return_basis_texts():
    from pathlib import Path

    from core import customer_terms as ct

    doc = (Path(__file__).resolve().parents[2] / "docs/compliance/backtest-hinweise.md").read_text(
        encoding="utf-8")
    for text in (*ct.RETURN_BASIS_TEXTS.values(), ct.RETURN_BASIS_UNKNOWN_TEXT,
                 ct.NOTICE_RETURN_BASIS_NOT_RECORDED):
        assert text in doc, text
