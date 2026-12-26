"""R-00c Nachtrag (H-307 Q2): TER im A/B-Vergleich nie 0 als Ersatz.

Der Policy-A/B-Vergleich (services/backtest_ab) rechnet ohne Produktauswahl
(``_expected_metrics(..., products=None)``) -- es gibt keine TER. Bisher stand
dort 0 (API), «0.00 %» (Beratungsbericht-PDF) und «0.00 %» (App). Regel jetzt in
allen Kanaelen: ohne Bindung «nicht gebunden» mit Grund, sonst der echte Wert.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

TESTS_ROOT = Path(__file__).resolve().parent
if str(TESTS_ROOT) not in sys.path:
    sys.path.insert(0, str(TESTS_ROOT))

import test_r00c_forecast_mandate_fees as base  # noqa: E402
from core.fee_agreement import TER_NOT_BOUND_LABEL, TER_NOT_BOUND_REASON  # noqa: E402
from services.advisory_report import _ab_policy_summary  # noqa: E402
from services.backtest_ab import _risk_metrics_diff  # noqa: E402

FRONTEND = base.BACKEND_ROOT.parent / "ares-desktop" / "frontend"


def _view(ter):
    view = {"policy_id": "p", "policy_name": "P", "version": 1, "expected_return_bps": 300,
            "expected_volatility_bps": 800, "expected_ter_bps": ter, "sharpe_ratio_x100": 30}
    if ter is None:
        view["ter_reason"] = TER_NOT_BOUND_REASON
    return view


def test_api_delta_is_none_without_binding_and_real_with_binding():
    assert _risk_metrics_diff(_view(None), _view(None))["delta_expected_ter_bps"] is None
    assert _risk_metrics_diff(_view(42), _view(None))["delta_expected_ter_bps"] is None
    assert _risk_metrics_diff(_view(42), _view(38))["delta_expected_ter_bps"] == -4


def test_report_summary_keeps_none_and_reason():
    summary = _ab_policy_summary(_view(None))
    assert summary["expected_ter_bps"] is None and summary["ter_reason"] == TER_NOT_BOUND_REASON
    assert _ab_policy_summary(_view(42))["expected_ter_bps"] == 42


def _ter_row_text(a, b) -> str:
    from services.pdf.components.advisory_palette import make_advisory_styles
    from services.pdf.documents.advisory_report import _ab_metrics_table

    table = _ab_metrics_table(_ab_policy_summary(a), _ab_policy_summary(b), make_advisory_styles())
    row = next(r for r in table._cellvalues if getattr(r[0], "text", "") == "TER")
    return " | ".join(getattr(cell, "text", str(cell)) for cell in row[1:])


def test_pdf_shows_not_bound_with_reason_never_zero():
    text = _ter_row_text(_view(None), _view(None))
    assert text == f"{TER_NOT_BOUND_LABEL} | {TER_NOT_BOUND_LABEL} | {TER_NOT_BOUND_REASON}"
    assert "0.00" not in text
    bound = _ter_row_text(_view(42), _view(38))
    assert TER_NOT_BOUND_LABEL not in bound and bound.startswith("0.4 %")  # echter Wert (format_bps_as_pct)


@pytest.mark.skipif(shutil.which("node") is None, reason="node nicht verfuegbar")
def test_app_shows_not_bound_never_zero():
    source = (FRONTEND / "goal-analysis-integrity.js").read_text(encoding="utf-8")
    stubs = ("var fmtPct=function(v,d){return (v/100).toFixed(d)+' %';};"
             "var document=undefined;")
    from tests.monolith_source import rounding_module_source  # H-326: echtes fmtPp (AresRounding)

    script = rounding_module_source() + stubs + source + (
        "console.log(JSON.stringify({na:abTerCells(%s,%s,{delta_expected_ter_bps:null}),"
        "bound:abTerCells(%s,%s,{delta_expected_ter_bps:-4})}));"
    ) % tuple(json.dumps(v) for v in (_view(None), _view(None), _view(42), _view(38)))
    out = json.loads(subprocess.run(["node", "-"], input=script, capture_output=True, text=True,
                                    encoding="utf-8", check=True).stdout)
    assert out["na"] == [TER_NOT_BOUND_LABEL, TER_NOT_BOUND_LABEL, TER_NOT_BOUND_LABEL, 0]
    assert out["bound"] == ["0.42 %", "0.38 %", "\u22120.04\u00a0Pp", -4]  # H-318b A2: Differenz in Pp
    from tests.monolith_source import read_monolith_bundle

    bundle = read_monolith_bundle()
    assert "var T=abTerCells(a,b,diff), ter_a=T[0], ter_b=T[1], dTerText=T[2], dTer=T[3];" in bundle
    assert "fmtPct((a.expected_ter_bps||0),2)" not in bundle
