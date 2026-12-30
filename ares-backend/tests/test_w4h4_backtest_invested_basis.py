"""W4h4 / A1188-13 (P2, unabhaengiger Pruefer): der Backtest investierte die
Liquiditaetsreserve ausserhalb der Strategie mit.

Befund: Startkapital war das ganze Beratungsvermoegen (CHF 2'700'000) zu den
SOLL-Gewichten; die Strategie fuehrt aber CHF 646'861 als Reserve AUSSERHALB
der Strategie (Strategiebasis CHF 2'053'139, Anlagestrategie-/Bericht-PDF).
Die Reserve lief so faktisch zu 74.5 % in Aktien.

Vertrag jetzt: Soll und Benchmark starten auf dem investierten Vermoegen
(Beratungsvermoegen minus ``external_reserve_at_generation_rappen``), App/JSON
und PDF nennen die Basis mit denselben Betraegen wie die Anlagestrategie.
Ohne Reserve bleibt alles wie bisher.
"""
from __future__ import annotations

import datetime as _dt
import io
from fractions import Fraction
from pathlib import Path

import pytest

from models.allocation import TargetAllocation
from models.mandates import Mandate
from tests.test_h292_bt01_backtest_fx import DE, _annual, _mandate, _run, sf  # noqa: F401

FRONTEND = Path(__file__).resolve().parents[2] / "ares-desktop" / "frontend"
KEYS = ("equities", "bonds", "real_estate", "alternatives", "liquidity")
W = {"equities": 7450, "bonds": 1500, "real_estate": 500, "alternatives": 300, "liquidity": 250}
BM = {"equities": 6000, "bonds": 4000, "real_estate": 0, "alternatives": 0, "liquidity": 0}
R = {2018: (-800, 50, 300, -200, -50), 2019: (2500, 300, 900, 600, -60), 2020: (400, 100, 700, 300, -70),
     2021: (2100, -150, 600, 800, -75), 2022: (-1700, -1100, -1500, -300, -20), 2023: (1500, 700, 400, 200, 120)}
ADVISORY = 2_700_000_00
RESERVE = 646_861_00
INVESTED = ADVISORY - RESERVE  # 2'053'139
BASIS_TEXT = ("Backtest auf dem investierten Vermögen von CHF 2'053'139 (ohne Reserve von CHF 646'861 "
              "ausserhalb der Strategie).")


def _seed(SF, *, reserve):
    mid = _mandate(SF, weights=W)
    for y, vals in R.items():
        _annual(SF, y, dict(zip(DE, vals)), currency="CHF")
    with SF() as s:
        ta = s.query(TargetAllocation).filter(TargetAllocation.mandate_id == mid).one()
        ta.advisory_wealth_at_generation_rappen = ADVISORY
        ta.external_reserve_at_generation_rappen = reserve
        s.commit()
    return mid


def _oracle_end(start_rappen: int, weights: dict) -> Fraction:
    """Unabhaengig: jaehrlich auf die Gewichte zurueckgesetzt, ohne Kosten."""
    total = sum(weights.values())
    value = Fraction(start_rappen)
    for year in sorted(R):
        ret = dict(zip(KEYS, R[year]))
        value *= sum(Fraction(weights[k], total) * (1 + Fraction(ret[k], 10_000)) for k in KEYS)
    return value


def _pdf_text(data) -> str:
    from pypdf import PdfReader

    from services.pdf.base import PDFContext
    from services.pdf.reportlab_renderer import ReportLabRenderer

    ctx = PDFContext(mandate_name="Test", advisor_name="A", report_date=_dt.date(2026, 12, 30),
                     base_currency="CHF")
    pdf = ReportLabRenderer().render_backtest(ctx, data)
    return " ".join("\n".join(p.extract_text() or "" for p in PdfReader(io.BytesIO(pdf)).pages).split())


def _pdf_data(SF, mid):
    from routers.pdf_reports import _build_backtest_data

    with SF() as s:
        return _build_backtest_data(s.get(Mandate, mid), s, start_year=None, end_year=None,
                                    benchmark_weights_bps=BM, strategy_fee_bps=0, benchmark_fee_bps=0)


def test_backtest_starts_on_invested_basis_and_matches_fraction_oracle(sf):  # noqa: F811
    mid = _seed(sf, reserve=RESERVE)
    res = _run(sf, mid, benchmark_weights_bps=BM, strategy_fee_bps=0, benchmark_fee_bps=0)
    assert res["value_basis"] == "amount"
    assert res["initial_value_rappen"] == INVESTED
    assert res["advisory_wealth_rappen"] == ADVISORY
    assert res["external_reserve_rappen"] == RESERVE
    assert res["invested_basis_text"] == BASIS_TEXT
    for side, weights in (("soll", W), ("benchmark", BM)):
        path = res[side]["rebalanced"]["wealth_path_rappen"]
        assert path[0][1] == INVESTED, side  # Benchmark auf derselben Basis
        assert path[-1][0] == 2023
        assert abs(Fraction(path[-1][1]) - _oracle_end(INVESTED, weights)) <= 1, side
    # Gegenprobe: mit der Reserve investiert waere der Endwert ein anderer.
    full = _oracle_end(ADVISORY, W)
    assert abs(Fraction(res["soll"]["rebalanced"]["wealth_path_rappen"][-1][1]) - full) > 1_000_00


def test_app_payload_carries_same_basis(sf):  # noqa: F811
    from schemas.allocation import StrategyBacktestResponse

    mid = _seed(sf, reserve=RESERVE)
    res = _run(sf, mid, benchmark_weights_bps=BM, strategy_fee_bps=0, benchmark_fee_bps=0)
    out = StrategyBacktestResponse(**res).model_dump(exclude_unset=True)
    assert out["initial_value_rappen"] == INVESTED
    assert out["invested_basis_text"] == BASIS_TEXT
    assert out["external_reserve_rappen"] == RESERVE
    src = (FRONTEND / "backtest-view.js").read_text(encoding="utf-8")
    start = src[src.index("function btStartMeta"):src.index("function btWealthTitle")]
    assert "escapeHtml(data.invested_basis_text)" in start


def test_pdf_documents_invested_basis(sf):  # noqa: F811
    mid = _seed(sf, reserve=RESERVE)
    data = _pdf_data(sf, mid)
    assert data.initial_value_rappen == INVESTED
    assert data.soll_wealth_path_rappen[0][1] == INVESTED
    assert data.benchmark_wealth_path_rappen[0][1] == INVESTED
    flat = _pdf_text(data)
    assert BASIS_TEXT in flat
    assert "Startkapital: CHF 2'053'139" in flat
    assert "Beratungsvermögen CHF 2'700'000" in flat  # Kopf bleibt das Beratungsvermoegen
    assert "Startkapital: CHF 2'700'000" not in flat
    assert "Das Startkapital entspricht dem investierten Vermögen der Strategie" in flat
    assert "Das Startkapital entspricht dem Beratungsvermögen der Strategie" not in flat


@pytest.mark.parametrize("reserve", [RESERVE, 646_860_55, 646_861_49, 646_860_50])
def test_basis_amounts_equal_strategy_pdf_rounding(sf, reserve):  # noqa: F811
    """Dieselben ganzen Franken wie die Anlagestrategie (Basis Half-up, Reserve = Differenz)."""
    from core.presentation_rounding import format_amount_minor
    from routers.pdf_reports import _strategy_presentation_amounts

    mid = _seed(sf, reserve=reserve)
    res = _run(sf, mid, strategy_fee_bps=0)
    assert res["initial_value_rappen"] == ADVISORY - reserve
    strat = _strategy_presentation_amounts(ADVISORY, ADVISORY - reserve, W, None)
    expected = (f"Backtest auf dem investierten Vermögen von "
                f"{format_amount_minor(strat['strategy_base_rappen'], 'CHF')} (ohne Reserve von "
                f"{format_amount_minor(strat['external_reserve_rappen'], 'CHF')} ausserhalb der Strategie).")
    assert res["invested_basis_text"] == expected


def test_reserve_covering_all_advisory_wealth_is_index_with_reason(sf):  # noqa: F811
    mid = _seed(sf, reserve=ADVISORY + 5)
    res = _run(sf, mid, strategy_fee_bps=0)
    assert res["value_basis"] == "index"
    assert res["external_reserve_rappen"] == ADVISORY
    assert any("keine investierte Strategiebasis" in w for w in res["warnings"])


@pytest.mark.parametrize("reserve", [None, 0])
def test_without_reserve_unchanged(sf, reserve):  # noqa: F811
    mid = _seed(sf, reserve=reserve)
    res = _run(sf, mid, benchmark_weights_bps=BM, strategy_fee_bps=0, benchmark_fee_bps=0)
    assert res["initial_value_rappen"] == ADVISORY
    assert res["invested_basis_text"] is None
    assert res["external_reserve_rappen"] == 0
    for side, weights in (("soll", W), ("benchmark", BM)):
        path = res[side]["rebalanced"]["wealth_path_rappen"]
        assert path[0][1] == ADVISORY
        assert abs(Fraction(path[-1][1]) - _oracle_end(ADVISORY, weights)) <= 1
    flat = _pdf_text(_pdf_data(sf, mid))
    assert "Startkapital: CHF 2'700'000" in flat
    assert "investierten Vermögen" not in flat
    assert "Das Startkapital entspricht dem Beratungsvermögen der Strategie (in CHF)." in flat
