"""H-306 AUD-BT-08: Indexbasis (BT-17) erscheint nie als Geldbetrag.

Befund: Ohne ermittelbares Beratungsvermoegen rechnet die Engine korrekt auf
Index = 100 (``value_basis = "index"``). Das PDF zeigte trotzdem
«Beratungsvermögen CHF 100», «Startkapital: CHF 100», eine Achse in CHF und
den Endwert «CHF 163»; die App formatierte die Indexwerte ebenfalls als
Betrag. Jetzt: ``value_basis`` laeuft bis ins PDF und in die App; bei Indexbasis
steht «Index = 100» bzw. «Index 163.0», ohne Waehrung. Bei echtem Startkapital
steht der Betrag in der Referenzwaehrung des Mandats.
"""
from __future__ import annotations

import datetime as _dt
import io
import re
from pathlib import Path

from models.allocation import TargetAllocation
from tests.test_h292_bt01_backtest_fx import DE, _annual, _mandate, sf  # noqa: F401

FRONTEND = Path(__file__).resolve().parents[2] / "ares-desktop" / "frontend"


def _ctx(currency="CHF"):
    from services.pdf.base import PDFContext

    return PDFContext(mandate_name="Test", advisor_name="A",
                      report_date=_dt.date(2026, 12, 22), base_currency=currency)


def _pdf_text(data, currency="CHF") -> str:
    from pypdf import PdfReader

    from services.pdf.reportlab_renderer import ReportLabRenderer

    pdf = ReportLabRenderer().render_backtest(_ctx(currency), data)
    return "\n".join(p.extract_text() or "" for p in PdfReader(io.BytesIO(pdf)).pages)


def _index_data(**kw):
    from services.pdf.base import BacktestData

    base = dict(
        mandate_number="M-1", initial_value_rappen=100_00, value_basis="index",
        soll_weights_bps={"equities": 6000, "bonds": 4000}, start_year=2015, end_year=2024,
        soll_wealth_path_rappen=[(2014, 100_00), (2019, 131_00), (2024, 163_00)],
        soll_drawdown_path_bps=[{"year": 2014, "drawdown_bps": 0}, {"year": 2024, "drawdown_bps": 0}],
        soll_metrics={"cagr_bps": 500, "vol_bps": 0, "max_drawdown_bps": 0, "years_count": 10,
                      "start_value_rappen": 100_00, "end_value_rappen": 163_00,
                      "total_return_bps": 6300},
    )
    base.update(kw)
    return BacktestData(**base)


def test_index_basis_pdf_shows_no_currency_amount():
    text = _pdf_text(_index_data())
    flat = " ".join(text.split())
    # Waehrungsbetraege (z. B. «CHF 100»); der Waehrungshinweis zur Rendite bleibt.
    assert not re.search(r"(CHF|EUR|USD) ?\d", flat), [l for l in text.splitlines() if "CHF" in l]
    assert not re.search(r"Beratungsvermögen (CHF|EUR|Index)? ?\d", flat)
    assert "Index = 100" in flat
    assert "Index 163.0" in flat and "Index 100.0" in flat
    assert "Wertentwicklung (indexiert, Start = 100)" in flat
    assert "Startkapital" not in flat


def test_index_basis_pdf_in_eur_mandate_also_without_amount():
    flat = " ".join(_pdf_text(_index_data(), currency="EUR").split())
    assert not re.search(r"(CHF|EUR) ?\d", flat)


def test_amount_basis_shows_reference_currency_not_fixed_chf():
    from services.pdf.base import BacktestData

    data = BacktestData(
        mandate_number="M-2", initial_value_rappen=1_000_000_00,
        soll_weights_bps={"equities": 10000}, start_year=2015, end_year=2024,
        soll_wealth_path_rappen=[(2014, 1_000_000_00), (2024, 1_630_000_00)],
        soll_metrics={"cagr_bps": 500, "years_count": 10, "start_value_rappen": 1_000_000_00,
                      "end_value_rappen": 1_630_000_00},
    )
    flat = " ".join(_pdf_text(data, currency="EUR").split())
    assert "Startkapital: EUR 1'000'000" in flat
    assert "Wertentwicklung in EUR" in flat
    assert "EUR 1'630'000" in flat
    assert not re.search(r"CHF ?\d", flat)


def test_engine_value_basis_reaches_pdf_data(sf):  # noqa: F811
    from routers.pdf_reports import _build_backtest_data
    from models.mandates import Mandate

    mid = _mandate(sf)
    with sf() as s:
        ta = s.query(TargetAllocation).filter(TargetAllocation.mandate_id == mid).one()
        ta.advisory_wealth_at_generation_rappen = 0
        s.commit()
    for y in range(2015, 2025):
        _annual(sf, y, {de: 500 for de in DE}, currency="CHF")
    with sf() as s:
        data = _build_backtest_data(s.get(Mandate, mid), s, start_year=2015, end_year=2024,
                                    benchmark_weights_bps=None)
    assert data.value_basis == "index"
    flat = " ".join(_pdf_text(data).split())
    assert "CHF 100" not in flat and "CHF 163" not in flat


def test_app_formats_index_basis_without_currency():
    src = (FRONTEND / "backtest-view.js").read_text(encoding="utf-8")
    assert "data.value_basis === 'index'" in src
    assert "Index = 100" in src
    assert "data.return_currency" in src
    main = (FRONTEND / "ares-main-12.js").read_text(encoding="utf-8")
    assert "btFormatCHF" not in main  # Betragsformat ohne Basis-/Waehrungsbezug entfernt
    assert "btStartMeta(data)" in main and "btWealthTitle(data)" in main
    assert "btFormatValue(m.end_value_rappen, data)" in main
    from tests.monolith_source import read_monolith_bundle

    html = read_monolith_bundle()
    assert '<script src="./backtest-view.js"></script>' in html
    assert 'id="bt-wealth-title"' in html
