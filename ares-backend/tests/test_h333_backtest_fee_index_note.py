"""Codex H-333 (27.12.) C-H333-04: Gebuehrenblock des Backtest-PDF.

Vorher stand «Der Indexvergleich brutto ist nicht direkt investierbar.» immer im
Block -- auch neben «Benchmark nach angenommener Gebühr» (Nettoreihe) und sogar
ohne Benchmark. Jetzt gebunden an die gezeigte Vergleichsseite und ihre
Kostenbasis: ohne Benchmark keine Vergleichsaussage, Benchmark brutto -> der
Indexvergleich brutto ist nicht investierbar, Benchmark netto -> die Reihe
beruht auf einer nicht investierbaren Indexgrundlage (getrennt benannt);
Indexfonds-Reihen (investierbar nach Fondskosten) ohne den Satz.
"""
from __future__ import annotations

import datetime as _dt
import sys
from pathlib import Path

import pytest

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

GROSS = "Der Indexvergleich brutto ist nicht direkt investierbar."
NET = ("Die Benchmark netto beruht auf einer nicht direkt investierbaren Indexreihe; "
       "abgezogen ist nur die angenommene Gebühr.")
W = {"equities": 6000, "bonds": 4000, "real_estate": 0, "alternatives": 0, "liquidity": 0}


def _path(end):
    return [(2020, 100_000_000), (2021, (100_000_000 + end) // 2), (2022, end)]


_INDEX = (("Aktien", None, ["CHF"]), ("Obligationen", None, ["CHF"]))
_FUNDS = (("Aktien", "Indexfonds Aktien", ["CHF"]), ("Obligationen", "Indexfonds Obligationen", ["CHF"]))


def _data(variant: str, series=_INDEX):
    from services.pdf.base import BacktestData

    kw = dict(mandate_number="M-1", initial_value_rappen=100_000_000, soll_weights_bps=W,
              start_year=2020, end_year=2022, soll_wealth_path_rappen=_path(107_800_000),
              soll_gross_wealth_path_rappen=_path(110_000_000), strategy_fee_bps=100,
              fee_basis="fee_agreement", data_source_series=list(series))
    if variant in ("net", "gross"):
        kw.update(benchmark_weights_bps=W, benchmark_gross_wealth_path_rappen=_path(109_000_000),
                  benchmark_wealth_path_rappen=_path(108_350_000 if variant == "net" else 109_000_000),
                  benchmark_fee_bps=30 if variant == "net" else 0)
    return BacktestData(**kw)


def _note(data) -> str:
    from reportlab.lib.styles import getSampleStyleSheet

    from services.pdf.documents.backtest import _make_fee_comparison_block

    styles = {"body": getSampleStyleSheet()["Normal"], "small_muted": getSampleStyleSheet()["Normal"]}
    return _make_fee_comparison_block(data, styles, "CHF")[-1].getPlainText()


@pytest.mark.parametrize("variant,expected,absent", [
    ("net", NET, GROSS),
    ("gross", GROSS, NET),
    ("none", None, None),
])
def test_index_sentence_follows_the_shown_comparison(variant, expected, absent):
    note = _note(_data(variant))
    if expected is None:
        assert "Indexvergleich" not in note and "Indexreihe" not in note and "Benchmark" not in note, note
    else:
        assert expected in note and absent not in note, note
    if variant == "net":
        assert "Benchmark nach angenommener Gebühr von 0.30 % p.a. (frei eingegeben)." in note
        assert "brutto ist nicht direkt investierbar" not in note
    if variant == "gross":
        assert "Benchmark vor Gebühren (brutto)." in note


@pytest.mark.parametrize("variant", ["net", "gross", "none"])
def test_index_funds_never_get_the_not_investable_sentence(variant):
    note = _note(_data(variant, series=_FUNDS))
    assert "nicht direkt investierbar" not in note, note


@pytest.mark.parametrize("variant", ["net", "gross", "none"])
def test_rendered_pdf_has_the_same_sentence(variant):
    from pypdf import PdfReader
    from io import BytesIO

    from services.pdf.base import PDFContext
    from services.pdf.reportlab_renderer import ReportLabRenderer

    ctx = PDFContext(mandate_name="Test", advisor_name="A", report_date=_dt.date(2026, 12, 27), base_currency="CHF")
    pdf = ReportLabRenderer().render_backtest(ctx, _data(variant))
    text = " ".join(" ".join(p.extract_text() or "" for p in PdfReader(BytesIO(pdf)).pages).split())
    assert "Brutto und netto nach Kosten" in text
    assert (GROSS in text) is (variant == "gross"), variant
    assert (" ".join(NET.split()) in text) is (variant == "net"), variant
