"""H-292 BT-07 / Entscheid D5: Pflichthinweise im Backtest (PDF, JSON, App).

Simuliert/hypothetisch, frühere Wertentwicklung, vor/nach Gebühren (nur mit
Gebührenvereinbarung «nach Gebühren»), Währung (nur mit Beleg «umgerechnet»),
Auflösung und Basis des maximalen Verlusts. Eine Textquelle:
``core/customer_terms.py`` (Abschnitt H-292 BT-07).
"""
from __future__ import annotations

import datetime as _dt
from pathlib import Path


def _ctx(currency="CHF"):
    from services.pdf.base import PDFContext

    return PDFContext(mandate_name="Test", advisor_name="A",
                      report_date=_dt.date(2026, 12, 21), base_currency=currency)


def _blob(currency="CHF", **kw) -> str:
    from services.pdf.base import BacktestData
    from services.pdf.documents.backtest import build_backtest_flowables

    base = dict(
        mandate_number="M-1", initial_value_rappen=1_000_000_00,
        soll_weights_bps={"equities": 6000, "bonds": 4000},
        start_year=2010, end_year=2022,
        soll_wealth_path_rappen=[(2009, 1_000_000_00), (2022, 1_600_000_00)],
        soll_metrics={"cagr_bps": 370, "vol_bps": 900, "max_drawdown_bps": 1200, "years_count": 13},
    )
    base.update(kw)
    from tests.pdf_flowable_text import flowable_texts  # H-314 W4-2: echte Tabelle

    out = flowable_texts(build_backtest_flowables(_ctx(currency), BacktestData(**base)))
    return " ".join(" ".join(out).split())


def test_pdf_names_simulated_past_performance_and_gross_without_fees():
    blob = _blob()
    # H-318a F-2: Datenbasis «Marktdaten (Ersatzreihen)», nicht «Indexdaten».
    assert "Simulierte, hypothetische Wertentwicklung auf Basis historischer Marktdaten" in blob
    assert "Frühere Wertentwicklung ist kein verlässlicher Indikator" in blob
    assert "Wertentwicklung vor Gebühren (brutto)." in blob
    assert "nach Gebühren gemäss Vereinbarung" not in blob


def test_pdf_says_net_only_with_fee_agreement():
    assumed = _blob(strategy_fee_bps=100,
                    soll_gross_wealth_path_rappen=[(2009, 1_000_000_00), (2022, 1_800_000_00)])
    assert "Wertentwicklung vor Gebühren (brutto)." in assumed
    assert "gemäss Vereinbarung" not in assumed
    assert "angenommene Kosten" not in assumed
    agreed = _blob(strategy_fee_bps=100, fee_basis="fee_agreement",
                   soll_gross_wealth_path_rappen=[(2009, 1_000_000_00), (2022, 1_800_000_00)])
    assert "Wertentwicklung nach Gebühren, Herkunft nicht dokumentiert (1.00 % p.a.)" in agreed  # fee6: ohne fee_source


def test_pdf_currency_note_follows_conversion_evidence():
    assert "ohne Umrechnung in CHF" in _blob()
    assert "US-Dollar" not in _blob()  # Methodik nennt keine feste Datenwaehrung mehr
    converted = _blob(return_currency="CHF", converted_currencies=("USD",))
    assert "Renditen in CHF umgerechnet, Währungsrisiko ungesichert." in converted
    native = _blob(currency="EUR", return_currency="EUR", converted_currencies=())
    assert "Renditen in EUR, keine Währungsumrechnung erforderlich." in native


def test_pdf_resolution_and_drawdown_basis():
    annual = _blob()
    assert "Auflösung: Jahresrenditen je Kalenderjahr." in annual
    assert "Jahresend-Drawdown: auf Jahresendwerten berechnet" in annual
    daily = _blob(resolution_used="daily")
    assert "Auflösung: tägliche Schlusskurse." in daily
    assert "Max. Drawdown auf Tageswerten berechnet." in daily


def test_notices_also_when_soll_is_hidden():
    blob = _blob(projection_hidden_hint="Soll-Allokation veraltet.")
    assert "Simulierte, hypothetische Wertentwicklung" in blob


def test_json_result_carries_required_notices():
    from core.customer_terms import NOTICE_KEYS
    from services.backtest_strategy import required_notices_for_result

    notes = required_notices_for_result(
        {"resolution_used": "annual", "strategy_fee_bps": 0}, currency="CHF",
    )
    assert tuple(n["key"] for n in notes) == NOTICE_KEYS
    import inspect

    from services import backtest_strategy

    src = inspect.getsource(backtest_strategy.run_strategy_backtest)
    assert 'result["required_notices"] = required_notices_for_result(' in src


def test_app_renders_server_notices_and_no_unconditional_netto():
    from tests.monolith_source import read_frontend_sources

    src = read_frontend_sources()
    assert "data.required_notices" in src
    assert "<b>Netto p.a.</b>" not in src


def test_notice_texts_are_listed_in_compliance_doc():
    from core import customer_terms as bn

    doc = (Path(__file__).resolve().parents[2] / "docs/compliance/backtest-hinweise.md").read_text(
        encoding="utf-8")
    assert "Owner-/Rechtsfreigabe ausstehend" in doc
    for name in ("NOTICE_SIMULATED", "NOTICE_PAST_PERFORMANCE", "NOTICE_GROSS",
                 "NOTICE_DRAWDOWN_ANNUAL", "NOTICE_DRAWDOWN_DAILY"):
        assert getattr(bn, name) in doc, name


# --- Owner-Entscheid 21.12. zu D2 (strikt) ---------------------------------
_FEES = dict(
    strategy_fee_bps=100, benchmark_fee_bps=30,
    soll_wealth_path_rappen=[(2009, 1_000_000_00), (2022, 1_600_000_00)],
    soll_gross_wealth_path_rappen=[(2009, 1_000_000_00), (2022, 1_800_000_00)],
    soll_gross_metrics={"cagr_bps": 450, "vol_bps": 900, "max_drawdown_bps": 1000, "years_count": 13},
    benchmark_weights_bps={"equities": 6000, "bonds": 4000},
    benchmark_wealth_path_rappen=[(2009, 1_000_000_00), (2022, 1_500_000_00)],
    benchmark_gross_wealth_path_rappen=[(2009, 1_000_000_00), (2022, 1_550_000_00)],
)


def test_without_fee_agreement_pdf_has_no_net_block_and_shows_gross_values():
    from services.pdf.base import BacktestData
    from services.pdf.documents.backtest import _apply_fee_basis

    blob = _blob(**_FEES)
    assert "Brutto und netto nach Kosten" not in blob
    assert "Endwert netto" not in blob
    assert "Wertentwicklung vor Gebühren (brutto)." in blob
    base = dict(soll_weights_bps={"equities": 6000, "bonds": 4000}, soll_metrics={"cagr_bps": 370})
    shown = _apply_fee_basis(BacktestData(**base, **_FEES))
    assert tuple(shown.soll_wealth_path_rappen) == tuple(_FEES["soll_gross_wealth_path_rappen"])
    assert tuple(shown.benchmark_wealth_path_rappen) == tuple(_FEES["benchmark_gross_wealth_path_rappen"])
    assert shown.soll_metrics == _FEES["soll_gross_metrics"]
    assert (shown.strategy_fee_bps, shown.benchmark_fee_bps) == (0, 0)


def test_with_fee_agreement_pdf_keeps_net_block():
    blob = _blob(fee_basis="fee_agreement", **_FEES)
    assert "Brutto und netto nach Kosten" in blob
    assert "Endwert netto" in blob
    assert "Wertentwicklung nach Gebühren, Herkunft nicht dokumentiert (1.00 % p.a.)" in blob  # fee6: ohne fee_source
