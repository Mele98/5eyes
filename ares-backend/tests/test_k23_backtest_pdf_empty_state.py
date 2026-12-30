"""K-23 (Kaeuferpruefung H-282): Backtest-PDF ohne Daten.

Befund: ohne historische Daten stand in der Meta-Zeile «Zeitraum: None–None»,
darunter drei leere Abschnitte. Jetzt: deutscher Leerzustand mit Grund, nie
das Wort ``None``.
"""
from __future__ import annotations

import sys
from datetime import date
from io import BytesIO
from pathlib import Path

import pytest
from pypdf import PdfReader

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from sqlalchemy.orm import configure_mappers
from database import Base  # noqa: F401
from models import (  # noqa: F401
    allocation, clients, mandates, profiling, review, snapshots, users, wealth,
)
configure_mappers()

from services.pdf.base import BacktestData, PDFContext  # noqa: E402
from services.pdf.documents import backtest as backtest_doc  # noqa: E402
from services.pdf.reportlab_renderer import ReportLabRenderer  # noqa: E402

REASON = "Keine aktive Target-Allocation gefunden — bitte erst Anlagestrategie berechnen."


def _ctx() -> PDFContext:
    return PDFContext(
        mandate_name="Test M-001", advisor_name="Adv", advisor_org="Muster & Partner AG",
        report_date=date(2026, 12, 12), base_currency="CHF",
    )


def _text(data: BacktestData) -> str:
    pdf = ReportLabRenderer().render_backtest(_ctx(), data)
    assert pdf.startswith(b"%PDF")
    return "\n".join((page.extract_text() or "") for page in PdfReader(BytesIO(pdf)).pages)


def _flat(text: str) -> str:
    return " ".join(text.split())


def _empty() -> BacktestData:
    return BacktestData(
        mandate_number="M-EMPTY", initial_value_rappen=0, soll_weights_bps={},
        start_year=None, end_year=None, warnings=(REASON,),
    )


def test_empty_backtest_never_prints_none():
    text = _text(_empty())
    assert "None" not in text
    assert "Zeitraum: keine Daten verfügbar" in _flat(text)


def test_empty_backtest_shows_german_empty_state_with_reason():
    flat = _flat(_text(_empty()))
    assert "Keine historischen Daten verfügbar" in flat
    assert "stehen keine historischen Daten zur Verfügung" in flat
    assert "Grund: Keine aktive Target-Allocation gefunden" in flat
    # Statt dreier leerer Abschnitte ein Leerzustand.
    for heading in ("Keine Wertentwicklung verfügbar", "Kein Drawdown-Pfad verfügbar", "Kein Verlauf der Rückgänge",
                    "Keine Kennzahlen verfügbar"):
        assert heading not in flat
    # Methodik und rechtlicher Hinweis bleiben (H-314 W4-2: Anhang «Methodik und Grenzen»).
    assert "Methodik und Grenzen" in flat


def test_empty_state_texts_use_real_umlauts():
    for value in (backtest_doc.NO_PERIOD_LABEL, backtest_doc.NO_DATA_TEXT):
        assert "ü" in value
        for ascii_form in ("ue", "ae", "oe"):
            assert ascii_form not in value


@pytest.mark.parametrize(
    ("start", "end", "expected"),
    [(None, None, "keine Daten verfügbar"), (2018, 2022, "2018–2022"), (2020, 2020, "2020"),
     (2018, None, "2018"), (None, 2022, "2022")],
)
def test_period_label(start, end, expected):
    assert backtest_doc._period_label(BacktestData(start_year=start, end_year=end)) == expected


def test_backtest_with_data_is_unchanged():
    data = BacktestData(
        mandate_number="M-T", initial_value_rappen=500_000_00,
        soll_weights_bps={"equities": 6000, "bonds": 4000}, start_year=2018, end_year=2020,
        available_years=(2018, 2019, 2020),
        soll_wealth_path_rappen=[(2017, 500_000_00), (2018, 460_000_00), (2019, 540_000_00), (2020, 580_000_00)],
        soll_drawdown_path_bps=[{"year": y, "drawdown_bps": d} for y, d in ((2017, 0), (2018, -800), (2019, 0), (2020, 0))],
        soll_metrics={
            "cagr_bps": 500, "vol_bps": 1200, "sharpe_x100": 50, "max_drawdown_bps": 800,
            "best_year_bps": 1700, "best_year_label": 2019, "worst_year_bps": -800, "worst_year_label": 2018,
            "win_rate_x100": 6667, "positive_years": 2, "negative_years": 1, "total_return_bps": 1600,
            "start_value_rappen": 500_000_00, "end_value_rappen": 580_000_00, "years_count": 3,
        },
    )
    flat = _flat(_text(data))
    assert "Zeitraum: 2018–2020" in flat
    assert "Wertentwicklung in CHF" in flat and "Kennzahlen" in flat  # H-306: Titel mit Einheit
    assert "Keine historischen Daten verfügbar" not in flat


def test_partial_data_without_period_still_never_prints_none():
    """Zeitraum fehlt, aber ein Pfad liegt vor: normale Darstellung, kein ``None``."""
    data = BacktestData(
        mandate_number="M-P", initial_value_rappen=100_000_00, soll_weights_bps={"equities": 10000},
        start_year=None, end_year=None,
        soll_wealth_path_rappen=[(2019, 100_000_00), (2020, 110_000_00)],
    )
    text = _text(data)
    assert "None" not in text
    assert "Wertentwicklung in CHF" in _flat(text)  # H-306: Titel mit Einheit
