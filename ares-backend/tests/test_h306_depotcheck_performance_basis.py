"""H-306 (AUD-BT-08/-10/-03), Kanal Depotcheck-PDF «Performancevergleich».

Der Depotcheck zeigt denselben Strategie-Backtest (Hausmatrix-Benchmark,
Kosten gemaess Vereinbarung) mit eigener Darstellung. Ohne Durchreichung
stand dort eine Indexbasis als Betrag, die Kostenbasis von Strategie und
Benchmark fehlte, ebenso die Renditebasis. Jetzt: dieselbe Wertbasis,
dieselben Spaltenkoepfe und dieselben Pflichthinweise wie im Backtest-PDF.
"""
from __future__ import annotations

import re
from datetime import date
from io import BytesIO


def _text(performance) -> str:
    from pypdf import PdfReader

    from services.pdf.base import DepotCheckData, PDFContext
    from services.pdf.reportlab_renderer import ReportLabRenderer

    ctx = PDFContext(mandate_name="Muster", advisor_name="A", report_date=date(2026, 12, 22),
                     base_currency="CHF")
    data = DepotCheckData(mandate_number="M-1", total_advisory_wealth_rappen=1_000_000_00,
                          target_allocation_bps={"equities": 6000, "bonds": 4000},
                          performance=performance)
    pdf = ReportLabRenderer().render_depotcheck(ctx, data)
    return " ".join("\n".join(p.extract_text() or "" for p in PdfReader(BytesIO(pdf)).pages).split())


def _presentation(**kw):
    """Performance-Block wie routers.pdf_reports._depotcheck_performance (Felder
    aus BacktestData), ohne DB."""
    perf = {"data_pending": False,
            "wealth_path_rappen": [(2014, 100_00), (2024, 163_00)],
            "benchmark_wealth_path_rappen": [(2014, 100_00), (2024, 150_00)],
            "metrics": {"cagr_bps": 500, "years_count": 10, "start_value_rappen": 100_00,
                        "end_value_rappen": 163_00},
            "benchmark_metrics": {"cagr_bps": 400, "years_count": 10, "start_value_rappen": 100_00,
                                  "end_value_rappen": 150_00},
            "value_basis": "amount", "strategy_fee_bps": 0, "benchmark_fee_bps": 0, "fee_basis": "gross",
            "fee_components": [], "resolution_used": "annual", "return_currency": "CHF",
            "converted_currencies": [], "return_basis_series": [["Aktien", "PR"], ["Obligationen", "TR"]]}
    perf.update(kw)
    return perf


def test_router_hands_presentation_fields_to_depotcheck():
    import inspect

    from routers import pdf_reports

    src = inspect.getsource(pdf_reports._build_depotcheck_performance)
    for key in ("value_basis", "fee_components", "return_basis_series", "fee_basis", "benchmark_fee_bps"):
        assert f'"{key}"' in src, key


def test_index_basis_is_not_money_in_depotcheck():
    flat = _text(_presentation(value_basis="index"))
    assert "Index 163.0" in flat
    assert not re.search(r"CHF ?1[0-9]{2}\b", flat)


def test_cost_and_return_basis_are_stated():
    flat = _text(_presentation(
        strategy_fee_bps=120, fee_basis="fee_agreement",
        fee_components=[{"key": "default_advisory_fee_bps", "label": "Beratungsgebühr", "bps": 100},
                        {"key": "custody_fee_bps", "label": "Depot-/Verwahrgebühr", "bps": 20}],
    ))
    assert "SOLL-Strategie (nach Gebühren, Herkunft nicht dokumentiert)" in flat  # fee6: ohne fee_source
    assert "Benchmark (vor Gebühren)" in flat
    assert "Produktkosten (TER) der Anlageinstrumente sind nicht abgezogen." in flat
    assert "Benchmark vor Gebühren (brutto)." in flat
    assert "Aktien Kursrendite ohne Dividenden und Erträge" in flat
