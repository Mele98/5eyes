"""H-306 AUD-BT-10: Kostenbasis des Backtests exakt und ehrlich.

Befund: Mit Gebührenvereinbarung «Beratung 100 bp + Depot 20 bp» zieht der
Backtest 1.20 % p.a. ab (nur Dienstleistungsgebuehren). Das PDF behauptete
«spiegelt eine realistisch geführte Strategie inkl. TER, Depot- und
Beratungsgebühren»; der Benchmark stand brutto neben der Netto-Strategie,
ohne Kennzeichnung. Jetzt: der Text nennt genau die abgezogenen Saetze und
dass Produktkosten (TER) nicht abgezogen sind; die Kostenbasis des Benchmarks
steht immer daneben -- in JSON (required_notices), App (rendert dieselben
Hinweise) und PDF (Hinweise, Spaltenkoepfe, Kostenvergleich).
"""
from __future__ import annotations

import datetime as _dt
import io
import json

from models.allocation import OptimizerPolicy
from tests.test_h292_bt01_backtest_fx import DE, _annual, _mandate, _run, sf  # noqa: F401

BAL = {"equities": 4500, "bonds": 3500, "real_estate": 1000, "alternatives": 500, "liquidity": 500}
AGREEMENT = {"default_advisory_fee_bps": 100, "custody_fee_bps": 20,
             "not_applicable": ["management_fee_bps", "platform_fee_bps", "onboarding_fee_bps",
                                "entry_fee_bps"]}
COMPONENTS = "Abgezogen: Beratungsgebühr 1.00 %, Depot-/Verwahrgebühr 0.20 % p.a.; " \
             "Produktkosten (TER) der Anlageinstrumente sind nicht abgezogen."


def _setup(SF):
    mid = _mandate(SF, weights=BAL)
    with SF() as s:
        pol = s.query(OptimizerPolicy).filter(OptimizerPolicy.is_current == 1).one()
        pol.fee_model_json = json.dumps(AGREEMENT)
        s.commit()
    for y in range(2015, 2025):
        _annual(SF, y, {de: 500 for de in DE}, currency="CHF")
    return mid


def _costs(res) -> str:
    return next(n["text"] for n in res["required_notices"] if n["key"] == "costs")


def test_engine_names_deducted_components_and_no_ter(sf):  # noqa: F811
    res = _run(sf, _setup(sf), start_year=2015, end_year=2024, benchmark_weights_bps=dict(BAL))
    assert res["fee_basis"] == "fee_agreement" and res["strategy_fee_bps"] == 120
    assert [(c["key"], c["bps"]) for c in res["fee_components"]] == [
        ("default_advisory_fee_bps", 100), ("custody_fee_bps", 20)]
    costs = _costs(res)
    assert "Wertentwicklung nach Gebühren gemäss Firmenvorgabe (1.20 % p.a.)" in costs  # fee6: Firma
    assert COMPONENTS in costs
    assert "Benchmark vor Gebühren (brutto)." in costs
    assert "TER+" not in res["note"] and "inkl. TER" not in json.dumps(res, ensure_ascii=False)


def test_benchmark_cost_basis_only_when_benchmark_shown(sf):  # noqa: F811
    mid = _setup(sf)
    res = _run(sf, mid, start_year=2015, end_year=2024)
    assert "Benchmark" not in _costs(res)
    assumed = _run(sf, mid, start_year=2015, end_year=2024,
                   benchmark_weights_bps=dict(BAL), benchmark_fee_bps=30)
    assert "Benchmark nach angenommener Gebühr von 0.30 % p.a. (frei eingegeben)." in _costs(assumed)


def test_pdf_states_exact_cost_basis_for_strategy_and_benchmark(sf):  # noqa: F811
    from pypdf import PdfReader

    from models.mandates import Mandate
    from routers.pdf_reports import _build_backtest_data
    from services.pdf.base import PDFContext
    from services.pdf.reportlab_renderer import ReportLabRenderer

    mid = _setup(sf)
    with sf() as s:
        data = _build_backtest_data(s.get(Mandate, mid), s, start_year=2015, end_year=2024,
                                    benchmark_weights_bps=dict(BAL))
        ctx = PDFContext(mandate_name="T", advisor_name="A", report_date=_dt.date(2026, 12, 22),
                         base_currency="CHF")
        pdf = ReportLabRenderer().render_backtest(ctx, data)
    flat = " ".join("\n".join(p.extract_text() or "" for p in PdfReader(io.BytesIO(pdf)).pages).split())
    assert "inkl. TER" not in flat
    assert COMPONENTS in flat
    assert "Benchmark vor Gebühren (brutto)." in flat
    assert "SOLL-Strategie (nach Gebühren gemäss Firmenvorgabe)" in flat  # fee6: Firma, keine Vertragsbehauptung
    assert "Benchmark (vor Gebühren)" in flat
    # H-314 W4-2 (Koordinator Punkt 1): die Aussage steht einmal, im Kostenhinweis
    # des Anhangs (vorher zusaetzlich als «Die Reihe netto zieht ...» wiederholt).
    assert ("Abgezogen: Beratungsgebühr 1.00 %, "
            "Depot-/Verwahrgebühr 0.20 % p.a.; Produktkosten (TER) der Anlageinstrumente sind "
            "nicht abgezogen.") in flat
    assert flat.count("Produktkosten (TER) der Anlageinstrumente sind nicht abgezogen.") == 1


def test_gross_pdf_labels_both_columns_before_fees():
    from services.pdf.base import BacktestData
    from services.pdf.documents.backtest import build_backtest_flowables
    from services.pdf.base import PDFContext

    data = BacktestData(
        soll_weights_bps={"equities": 10000}, start_year=2015, end_year=2024,
        soll_wealth_path_rappen=[(2014, 100_000_00), (2024, 150_000_00)],
        soll_metrics={"cagr_bps": 400, "years_count": 10},
        benchmark_wealth_path_rappen=[(2014, 100_000_00), (2024, 140_000_00)],
        benchmark_metrics={"cagr_bps": 300, "years_count": 10},
        benchmark_weights_bps={"equities": 10000},
    )
    ctx = PDFContext(mandate_name="T", advisor_name="A", report_date=_dt.date(2026, 12, 22),
                     base_currency="CHF")
    flows = build_backtest_flowables(ctx, data)
    blob = " ".join(str(getattr(f, "text", "")) for f in flows)
    assert "Wertentwicklung vor Gebühren (brutto). Benchmark vor Gebühren (brutto)." in " ".join(blob.split())


def test_section_titles_stay_with_their_content(sf):  # noqa: F811
    """Der Titel «Brutto und netto nach Kosten» (bzw. «Drawdown-Verlauf») stand
    nach dem breiteren Spaltenkopf allein am Seitenende, Tabelle und
    Kostenbasis-Text auf der Folgeseite."""
    from pypdf import PdfReader

    from models.mandates import Mandate
    from routers.pdf_reports import _build_backtest_data
    from services.pdf.base import PDFContext
    from services.pdf.reportlab_renderer import ReportLabRenderer

    mid = _setup(sf)
    with sf() as s:
        data = _build_backtest_data(s.get(Mandate, mid), s, start_year=2015, end_year=2024,
                                    benchmark_weights_bps=dict(BAL))
        ctx = PDFContext(mandate_name="T", advisor_name="A", report_date=_dt.date(2026, 12, 22),
                         base_currency="CHF")
        pdf = ReportLabRenderer().render_backtest(ctx, data)
    pages = [" ".join((p.extract_text() or "").split()) for p in PdfReader(io.BytesIO(pdf)).pages]
    for title, body in (("Brutto und netto nach Kosten", "Endwert brutto"),
                        ("Drawdown-Verlauf", "SOLL-Strategie")):
        page = next(p for p in pages if title in p)
        assert body in page[page.index(title):], title
