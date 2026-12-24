"""[INT] 3d (#1156 x #1152): Kostentexte Backtest und Prognose in einer Form.

(a) Wortstellung: Die Prognose (core.fee_agreement.forecast_cost_basis) sagt
«1.20 % p.a. ohne MWST» bzw. «1.20 % p.a. zzgl. MWST 8.1 % = 1.30 % p.a.»;
der Backtest sagte «(1.20 % ohne MWST p.a.)» bzw. «(1.20 % zzgl. MWST 8.1 %
= 1.30 % p.a.)». Jetzt steht der Satz in beiden Kanaelen gleich.

(b) Abzugskonvention: Der Backtest zieht den Jahressatz auf den Jahresendwert
vor Gebuehren ab (Faktor (1 + r) x (1 - c)), die Prognose vom Vermoegen zu
Jahresbeginn (Faktor 1 + r - c). Der Methodentext des Backtests (Hinweis
«costs» in App/API/PDF und Notiz zum Kostenvergleich im PDF) nennt beides.
Orakel ohne Produktfunktion: W0 = 100'000 CHF, r = 10 %, c = 1.20 %:
Backtest 100'000 x 1.10 x 0.988 = 108'680.00 CHF, Prognose
100'000 x (1.10 - 0.012) = 108'800.00 CHF.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from tests.test_c305_fee_origin import _costs, _tenant_vat
from tests.test_h292_bt01_backtest_fx import _mandate, _run, sf  # noqa: F401
from tests.test_h306_bt_rest import BAL, _firm_fee, _years

_FEE_JSON = (
    '{"default_advisory_fee_bps": 100, "custody_fee_bps": 20, "not_applicable": '
    '["management_fee_bps", "platform_fee_bps", "onboarding_fee_bps", "entry_fee_bps"]}'
)
_HEAD = "nach Mandatsgebühren gemäss Vereinbarung (Firmen-Policy, nicht mandatsspezifisch) "
_CASES = [
    ((1, 810), {"liable": True, "rate_bps": 810}, "1.20 % p.a. zzgl. MWST 8.1 % = 1.30 % p.a."),
    ((1, None), {"liable": True, "rate_bps": None}, "1.20 % p.a. ohne MWST"),
    ((0, None), {"liable": False}, "1.20 % p.a."),
]


@pytest.mark.parametrize("tenant,vat,expected", _CASES)
def test_backtest_and_forecast_state_the_rate_in_the_same_form(sf, tenant, vat, expected):  # noqa: F811
    from core.fee_agreement import forecast_cost_basis

    basis = forecast_cost_basis(_FEE_JSON, vat)
    assert basis["label"] == _HEAD + expected
    _years(sf, 2015, 2024)
    mid = _mandate(sf, weights=BAL)
    _firm_fee(sf, 100, 20)
    _tenant_vat(sf, *tenant)
    costs = _costs(_run(sf, mid, start_year=2015, end_year=2024, production_mode=False)["required_notices"])
    assert f"Wertentwicklung nach Gebühren gemäss Vereinbarung ({expected});" in costs, costs
    assert "ohne MWST p.a." not in costs and "% zzgl." not in costs.replace("% p.a. zzgl.", "")
    # Satz zum MWST-Status wortgleich wie die Prognose (auch «nicht pflichtig»).
    vat_sentence = basis["note"].split(", jährlich vom Vermögen zu Jahresbeginn abgezogen (SOLL und IST gleich). ")[1]
    vat_sentence = vat_sentence.split(" Produktkosten")[0].split(" Nicht abgezogen")[0]
    assert vat_sentence.endswith("."), basis["note"]
    assert vat_sentence in costs, (vat_sentence, costs)


def test_vat_notes_are_the_forecast_texts():
    from core.customer_terms import FEE_VAT_NOTES
    from core.fee_agreement import FORECAST_VAT_NOTES

    for key, text in FORECAST_VAT_NOTES.items():
        assert FEE_VAT_NOTES[key] == text
    assert FEE_VAT_NOTES["included"] == "Die Mehrwertsteuer ist wie im Kostenausweis enthalten."


def test_pdf_fee_note_uses_the_same_word_order():
    from core.customer_terms import FEE_BASIS_AGREEMENT
    from services.pdf.documents.backtest import _fee_deduction_text

    comps = [{"label": "Beratungsgebühr", "bps": 100}, {"label": "Depot-/Verwahrgebühr", "bps": 20}]
    want = {
        ("rate_missing", None): "Depot-/Verwahrgebühr 0.20 % p.a. ohne MWST);",
        ("included", 810): "Depot-/Verwahrgebühr 0.20 % p.a. zzgl. MWST 8.1 %);",
        ("not_liable", None): "Depot-/Verwahrgebühr 0.20 % p.a.);",
    }
    for (status, rate), fragment in want.items():
        data = SimpleNamespace(
            fee_basis=FEE_BASIS_AGREEMENT, fee_components=comps, benchmark_fee_bps=0,
            benchmark_wealth_path_rappen=None, benchmark_metrics=None,
            fee_deduction={"strategy": {"vat_status": status, "vat_rate_bps": rate}},
        )
        text = _fee_deduction_text(data)
        assert fragment in text, text
        assert "ohne MWST p.a." not in text


def test_deduction_convention_text_matches_the_engines():
    """Orakel (eigene Rechnung) gegen beide Engines und den Methodentext."""
    from core.customer_terms import NOTICE_FEE_DEDUCTION_CONVENTION
    from services.backtest_strategy import compound_wealth_path

    w0, r, c = 100_000_00, 0.10, 0.012
    backtest_oracle = round(w0 * (1 + r) * (1 - c))          # 108'680.00 CHF
    forecast_oracle = round(w0 * (1 + r - c))                # 108'800.00 CHF
    assert (backtest_oracle, forecast_oracle) == (10_868_000, 10_880_000)
    path = compound_wealth_path(
        w0, {"equities": 10_000}, [(2024, {"equities": 1000})], rebalance=True, fee_bps_per_year=120,
    )["wealth_path_rappen"]
    assert path[-1][1] == backtest_oracle
    assert path[-1][1] != forecast_oracle
    text = NOTICE_FEE_DEDUCTION_CONVENTION
    assert "Jahresendwert vor Gebühren" in text
    assert "(1 + Rendite brutto) × (1 − Satz) − 1" in text
    assert "Prognose" in text and "Jahresbeginn" in text


def test_convention_in_costs_notice_and_pdf_note_only_with_costs(sf):  # noqa: F811
    from core.customer_terms import NOTICE_FEE_DEDUCTION_CONVENTION, required_notices

    def costs(**kw):
        return _costs(required_notices(currency="CHF", resolution_used="annual", **kw))

    assert NOTICE_FEE_DEDUCTION_CONVENTION in costs(fee_label="1.20 %", fee_basis="agreement", fee_bps=120)
    assert NOTICE_FEE_DEDUCTION_CONVENTION in costs(fee_label="0.30 %", fee_basis="user_input")
    assert NOTICE_FEE_DEDUCTION_CONVENTION in costs(benchmark_present=True, benchmark_fee_label="0.20 %")
    assert NOTICE_FEE_DEDUCTION_CONVENTION not in costs()
    assert NOTICE_FEE_DEDUCTION_CONVENTION not in costs(benchmark_present=True)
    # Ende zu Ende: der Lauf mit Vereinbarung traegt den Text (App/API lesen required_notices).
    _years(sf, 2015, 2024)
    mid = _mandate(sf, weights=BAL)
    _firm_fee(sf, 100, 20)
    res = _run(sf, mid, start_year=2015, end_year=2024, production_mode=False)
    assert NOTICE_FEE_DEDUCTION_CONVENTION in _costs(res["required_notices"])


def test_pdf_shows_convention_and_word_order(sf):  # noqa: F811
    """Gerendertes Backtest-PDF (Firma MWST-pflichtig ohne Satz): Satz in der
    Prognose-Form und die Abzugskonvention stehen im Text."""
    import datetime as _dt
    import io

    from pypdf import PdfReader

    from core.customer_terms import NOTICE_FEE_DEDUCTION_CONVENTION
    from models.mandates import Mandate
    from routers.pdf_reports import _build_backtest_data
    from services.pdf.base import PDFContext
    from services.pdf.reportlab_renderer import ReportLabRenderer

    _years(sf, 2015, 2024)
    mid = _mandate(sf, weights=BAL)
    _firm_fee(sf, 100, 20)
    _tenant_vat(sf, 1, None)
    with sf() as s:
        data = _build_backtest_data(s.get(Mandate, mid), s, start_year=2015, end_year=2024,
                                    benchmark_weights_bps=None)
        ctx = PDFContext(mandate_name="T", advisor_name="A", report_date=_dt.date(2026, 12, 24),
                         base_currency="CHF")
        pdf = ReportLabRenderer().render_backtest(ctx, data)
    flat = " ".join("\n".join(p.extract_text() or "" for p in PdfReader(io.BytesIO(pdf)).pages).split())
    assert "Wertentwicklung nach Gebühren gemäss Vereinbarung (1.20 % p.a. ohne MWST);" in flat
    assert "0.20 % p.a. ohne MWST);" in flat
    assert "ohne MWST p.a." not in flat
    assert " ".join(NOTICE_FEE_DEDUCTION_CONVENTION.split()) in flat
    assert "Geometrischer Kostenabzug pro Jahr nach der Jahresrendite" not in flat
