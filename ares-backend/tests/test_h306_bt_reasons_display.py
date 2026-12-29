"""H-306 (Darstellung der Rechenkern-Gruende aus PR #1146).

Der Rechenkern liefert fuer nicht messbare Kennzahlen typisierte Gruende
(metric_notes, risk_free_status, data_gap, ...). App, Backtest-PDF und
Beratungsbericht zeigten nur einen Pauschaltext bzw. im A/B-Vergleich eine
Sharpe-Ratio von 0. Jetzt: «nicht messbar» mit dem konkreten Grund, nie 0.
"""
from __future__ import annotations

import datetime as _dt
import io
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.test_h292_bt01_backtest_fx import _mandate, sf  # noqa: F401
from tests.test_h306_bt_rechnung import BALANCED, _fx_eur_ye, _ten_years, _years_with_gap

FRONTEND = Path(__file__).resolve().parents[2] / "ares-desktop" / "frontend"


def _pdf_flat(SF, mid, currency, **kw) -> str:
    from pypdf import PdfReader

    from models.mandates import Mandate
    from routers.pdf_reports import _build_backtest_data
    from services.pdf.base import PDFContext
    from services.pdf.reportlab_renderer import ReportLabRenderer

    with SF() as s:
        kw = {"start_year": None, "end_year": None, "benchmark_weights_bps": None, **kw}
        data = _build_backtest_data(s.get(Mandate, mid), s, **kw)
        ctx = PDFContext(mandate_name="T", advisor_name="A", report_date=_dt.date(2026, 12, 22),
                         base_currency=currency)
        pdf = ReportLabRenderer().render_backtest(ctx, data)
    return " ".join("\n".join(p.extract_text() or "" for p in PdfReader(io.BytesIO(pdf)).pages).split())


def test_pdf_names_risk_free_currency_reason_instead_of_number(sf):  # noqa: F811
    _ten_years(sf, liq_currency="CHF", other_currency="EUR")
    _fx_eur_ye(sf)
    mid = _mandate(sf, base_currency="EUR", weights=BALANCED)
    flat = _pdf_flat(sf, mid, "EUR", start_year=2015, end_year=2024)
    assert "Sharpe-Ratio nicht messbar" in flat
    assert "«nicht messbar» – Kein risikofreier Satz in EUR" in flat  # H-340


def test_pdf_names_data_gap(sf):  # noqa: F811
    _years_with_gap(sf)
    mid = _mandate(sf, weights=BALANCED)
    flat = _pdf_flat(sf, mid, "CHF")
    assert "Lücke in den Jahresrenditen" in flat


def test_metrics_table_lists_metric_notes():
    from services.pdf.components.backtest_metrics import unmeasurable_reasons

    m = {"cagr_bps": 400, "sharpe_x100": None, "metric_notes": {"sharpe_x100": "Grund X."}}
    assert unmeasurable_reasons([m, None]) == ["Grund X."]
    assert unmeasurable_reasons([m], "Gesamt.") == ["Gesamt.", "Grund X."]
    assert unmeasurable_reasons([{"vol_bps": None}]) == [
        "Für diese Kennzahl liegen nicht genügend Beobachtungen vor."]


def test_advisory_ab_sharpe_none_is_not_zero():
    from services.advisory_report import _ab_policy_summary
    from services.pdf.documents import advisory_report as ar_pdf

    a = _ab_policy_summary({"sharpe_ratio_x100": None, "sharpe_missing_reason": "Kein Satz."})
    b = _ab_policy_summary({"sharpe_ratio_x100": 45})
    assert a["sharpe_ratio_x100"] is None and b["sharpe_ratio_x100"] == 45
    table = ar_pdf._ab_metrics_table(a, b, ar_pdf.make_advisory_styles())
    cells = [[str(getattr(c, "text", c)) for c in row] for row in table._cellvalues]
    sharpe = next(r for r in cells if "Sharpe" in r[0])
    assert sharpe[1] == "nicht messbar" and sharpe[3] == "nicht messbar" and "0.45" in sharpe[2]
    assert any("Kein Satz." in r[0] for r in cells)


def test_ab_engine_carries_sharpe_reason():
    src = (Path(__file__).resolve().parents[1] / "services" / "backtest_ab.py").read_text(encoding="utf-8")
    assert '"sharpe_missing_reason"' in src and "AB_SHARPE_NOT_MEASURABLE" in src


def _node(expr: str):
    if shutil.which("node") is None:
        pytest.skip("node nicht verfuegbar")
    src = (FRONTEND / "backtest-view.js").read_text(encoding="utf-8")
    stub = ("function fmtSharpe(x){return x.toFixed(2);} function escapeHtml(s){return String(s);}"
            "function fmtNumber(x,d){return Number(x).toFixed(d);} function formatRappen(r){return String(r);}")
    script = stub + src + "\nprocess.stdout.write(JSON.stringify(" + expr + "));"
    proc = subprocess.run(["node", "-e", script], capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


def test_app_reasons_and_ab_never_zero():
    got = _node("[btNaReasons([{metrics:{cagr_bps:1,sharpe_x100:null,metric_notes:{sharpe_x100:'Grund X.'}}}], null),"
                "abSharpeText(null), abSharpeText(45), abSharpeText(12, true),"
                "abSharpeReason({sharpe_ratio_x100:null, sharpe_missing_reason:'Kein Satz.'}, {sharpe_ratio_x100:3})]")
    assert got[0] == "Grund X."
    assert got[1:4] == ["nicht messbar", "0.45", "+0.12"]
    assert "Kein Satz." in got[4]
    main = (FRONTEND / "ares-main-12.js").read_text(encoding="utf-8")
    assert "sharpe_ratio_x100||0" not in main and "delta_sharpe_ratio_x100||0" not in main
    assert "btNaReasons(cols, data.metrics_status && data.metrics_status.message)" in main
    assert "abSharpeReason(a, b)" in main
