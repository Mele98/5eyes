"""H-306 Restbefunde Backtest (Agent btrest), CIO-Massstab.

Je Abschnitt ein Befund aus der Merkliste btpres (H-284): rote Probe ohne Fix,
Mutationsnachweis im PR-Text.
"""
from __future__ import annotations

import datetime as _dt
import json as _json
import re
import uuid as _uuid
from pathlib import Path

import pytest

from models.mandates import Mandate
from tests.test_h292_bt01_backtest_fx import _annual, _fx, _mandate, _run, sf  # noqa: F401

BACKEND = Path(__file__).resolve().parents[1]
BAL = {"equities": 4500, "bonds": 3500, "real_estate": 1000, "alternatives": 500, "liquidity": 500}

# ---------------------------------------------------------------------------
# Punkt 7: keine Drittindex-/Anbieternamen im Stress-Katalog (Markenregel).
# ---------------------------------------------------------------------------
_THIRD_PARTY_INDEX_NAMES = re.compile(
    r"MSCI|Bloomberg|HFRX|EPRA|NAREIT|\bSXI\b|S&P|FTSE|\bSPI\b|Euribor|SARON|Global[- ]Agg",
)


def test_stress_catalog_source_names_no_third_party_index():
    text = (BACKEND / "services" / "backtest_stress.py").read_text(encoding="utf-8")
    hits = sorted({m.group(0) for m in _THIRD_PARTY_INDEX_NAMES.finditer(text)})
    assert hits == [], f"Drittindex-Namen in backtest_stress.py: {hits}"


# ---------------------------------------------------------------------------
# Punkt 2: Zeitraum vor Datenbeginn bzw. nach Datenende -> typisiert abgelehnt
# (nie still gekuerzt); Schnellwahl nur bei vorhandenen Daten.
# ---------------------------------------------------------------------------
_DE = ("Aktien", "Obligationen", "Immobilien", "Alternative", "Liquiditaet")


def _years(SF, first, last, bps=500):
    for y in range(first, last + 1):
        _annual(SF, y, {de: bps for de in _DE}, currency="CHF")


@pytest.mark.parametrize("start,end", [(2000, None), (2000, 2024), (2015, 2026)])
def test_period_before_data_start_is_refused_not_shortened(sf, start, end):  # noqa: F811
    _years(sf, 2003, 2024)
    mid = _mandate(sf, weights=BAL)
    res = _run(sf, mid, start_year=start, end_year=end, production_mode=False)
    assert res["soll"] is None
    blocked = res["blocked"]
    assert blocked["reason_code"] == "BACKTEST_PERIOD_OUTSIDE_DATA"
    assert blocked["available_start_year"] == 2003 and blocked["available_end_year"] == 2024
    assert "2003–2024" in blocked["message"]
    assert res["available_years"][0] == 2003


def test_period_inside_data_still_runs(sf):  # noqa: F811
    _years(sf, 2003, 2024)
    mid = _mandate(sf, weights=BAL)
    res = _run(sf, mid, start_year=2008, production_mode=False)
    assert res["soll"] is not None and res["start_year"] == 2008 and res.get("blocked") is None


def test_daily_period_before_data_start_is_refused(sf):  # noqa: F811
    from models.snapshots import AssetClassPriceHistory

    t = _dt.datetime.now(_dt.UTC).isoformat()
    with sf() as s:
        d = _dt.date(2014, 12, 31)
        price = 10000
        while d <= _dt.date(2020, 12, 31):
            if d.weekday() < 5:
                for de in _DE:
                    s.add(AssetClassPriceHistory(id=str(_uuid.uuid4()), asset_class=de, price_date=d.isoformat(),
                                                 close_rappen=price, currency="CHF", source="t",
                                                 created_at=t, updated_at=t))
                price += 1
            d += _dt.timedelta(days=1)
        s.commit()
    _years(sf, 2003, 2024)
    mid = _mandate(sf, weights=BAL)
    res = _run(sf, mid, start_year=2010, resolution="daily", production_mode=False)
    assert res.get("blocked", {}).get("reason_code") == "BACKTEST_PERIOD_OUTSIDE_DATA", res.get("warnings")
    ok = _run(sf, mid, start_year=2016, resolution="daily", production_mode=False)
    assert ok.get("blocked") is None and ok["start_year"] == 2016


def test_app_presets_are_gated_by_available_years():
    root = BACKEND.parent / "ares-desktop" / "frontend"
    html = (root / "ares.html").read_text(encoding="utf-8")
    for year in ("2000", "2008"):
        tag = html[html.index(f"btSetHorizonPreset('{year}')"):]
        tag = tag[:tag.index(">")]
        assert f'data-bt-preset="{year}"' in tag and " disabled" in tag
    view = (root / "backtest-view.js").read_text(encoding="utf-8")
    assert "function btUpdatePresets(years)" in view and "Nicht verfügbar: Daten erst ab" in view
    from tests.monolith_source import read_monolith_bundle

    bundle = read_monolith_bundle()
    body = bundle[bundle.index("function btRender(data){"):]
    body = body[:body.index("\n}\n")]
    assert "btAvailableRange(avail, data)" in body


# ---------------------------------------------------------------------------
# Punkt 3: Flachdaten zeigen «0.0 %», nie «-0.0 %» bzw. «+0.0 %» (zentrale
# Formatierung core.presentation_rounding.format_bps_loss_pct).
# ---------------------------------------------------------------------------
def _cell_texts(table) -> str:
    out = []
    for row in table._cellvalues:
        for cell in row:
            out.append(str(getattr(cell, "text", cell)))
    return " | ".join(out)


@pytest.mark.parametrize("bps,expected", [(0, "0.0 %"), (3, "0.0 %"), (4, "0.0 %"), (5, "-0.1 %"),
                                          (1287, "-12.9 %"), (None, "—")])
def test_loss_formatter_never_negative_zero(bps, expected):
    from core.presentation_rounding import format_bps_loss_pct

    assert format_bps_loss_pct(bps) == expected


def test_backtest_metrics_flat_drawdown_is_zero_without_sign():
    from services.pdf.components.backtest_metrics import make_backtest_metrics_table

    flat = {"cagr_bps": 0, "vol_bps": 0, "sharpe_x100": None, "max_drawdown_bps": 0,
            "best_year_bps": 0, "best_year_label": 2019, "worst_year_bps": 0, "worst_year_label": 2020,
            "win_rate_x100": 0, "positive_years": 0, "negative_years": 0, "total_return_bps": 0,
            "start_value_rappen": 100_00, "end_value_rappen": 100_00, "years_count": 5}
    text = _cell_texts(make_backtest_metrics_table(flat, value_basis="index"))
    assert "-0.0" not in text and "+0.0" not in text, text


def test_stress_table_flat_scenario_is_zero_without_sign():
    from services.pdf.components.stress_table import make_stress_table

    rows = [{"id": "x", "label": "Flach", "period": "2020", "cumulative_return_bps": 3,
             "max_drawdown_bps": 0, "recovery_months": None}]
    text = _cell_texts(make_stress_table(rows))
    assert "-0.0" not in text and "+0.0" not in text, text
    assert "0.0 %" in text


def test_depotcheck_negative_formatter_flat_zero():
    from services.pdf.components.depotcheck_soll import _fmt_negative_bps

    assert _fmt_negative_bps(0) == "0.0 %"


# ---------------------------------------------------------------------------
# Punkt 6: Gebuehrenannahme je Mandat (eingefrorene Vereinbarung des
# Empfehlungslaufs der aktuellen Soll-Allokation, wie im Kostenausweis); sonst
# die der Firma, ausdruecklich «nicht mandatsspezifisch».
# ---------------------------------------------------------------------------
_NA = ["management_fee_bps", "platform_fee_bps", "onboarding_fee_bps", "entry_fee_bps"]


def _firm_fee(SF, advisory, custody):
    from models.allocation import OptimizerPolicy

    with SF() as s:
        for pol in s.query(OptimizerPolicy).filter(OptimizerPolicy.is_current == 1).all():
            pol.fee_model_json = _json.dumps({"default_advisory_fee_bps": advisory,
                                              "custody_fee_bps": custody, "not_applicable": _NA})
        s.commit()


def _mandate_run(SF, mid, advisory, custody, status="Final"):
    from models.allocation import TargetAllocation
    from models.clients import Client
    from models.review import RecommendationRun

    t = _dt.datetime.now(_dt.UTC).isoformat()
    with SF() as s:
        m = s.get(Mandate, mid)
        ta = s.query(TargetAllocation).filter(TargetAllocation.mandate_id == mid).one()
        s.add(RecommendationRun(
            id=str(_uuid.uuid4()), mandate_id=mid, client_id=m.client_id, target_allocation_id=ta.id,
            policy_id=ta.policy_id, run_type="Initial", result_status=status, created_at=t, updated_at=t,
            created_by=s.get(Client, m.client_id).advisor_id,
            fee_assumptions_json=_json.dumps({"default_advisory_fee_bps": advisory, "custody_fee_bps": custody,
                                              "not_applicable": _NA}),
        ))
        s.commit()


def _notice(res, key="costs"):
    return next(n["text"] for n in res["required_notices"] if n["key"] == key)


def test_fee_agreement_of_the_mandate_run_is_used(sf):  # noqa: F811
    _years(sf, 2015, 2024)
    a = _mandate(sf, weights=BAL)
    _firm_fee(sf, 100, 20)
    _mandate_run(sf, a, 50, 0)
    res = _run(sf, a, start_year=2015, end_year=2024, production_mode=False)
    assert res["strategy_fee_bps"] == 50 and res["fee_source"] == "mandate_recommendation_run"
    assert "Gebührenvereinbarung dieses Mandats" in _notice(res)
    assert "Beratungsgebühr 0.50 %" in _notice(res)


def test_fee_agreement_without_mandate_run_is_labelled_firm_wide(sf):  # noqa: F811
    _years(sf, 2015, 2024)
    b = _mandate(sf, weights=BAL)
    _firm_fee(sf, 100, 20)
    res = _run(sf, b, start_year=2015, end_year=2024, production_mode=False)
    assert res["strategy_fee_bps"] == 120 and res["fee_source"] == "firm_current_policy"
    assert "nicht mandatsspezifisch" in _notice(res)


def test_fee_source_reaches_backtest_and_depotcheck_pdf_notices():
    from services.pdf.components.backtest_metrics import backtest_notices

    kw = dict(currency="CHF", resolution_used="annual", strategy_fee_bps=120, fee_basis="fee_agreement",
              benchmark_fee_bps=0, benchmark_present=False,
              fee_components=[{"key": "default_advisory_fee_bps", "label": "Beratungsgebühr", "bps": 120}],
              return_currency="CHF", converted_currencies=(), return_basis_series=None)
    mandate = " ".join(n["text"] for n in backtest_notices(**kw, fee_source="mandate_recommendation_run"))
    firm = " ".join(n["text"] for n in backtest_notices(**kw, fee_source="firm_current_policy"))
    assert "dieses Mandats" in mandate and "nicht mandatsspezifisch" in firm
    import inspect

    from services.pdf.documents import backtest as bt_pdf, depotcheck

    assert "fee_source=data.fee_source" in inspect.getsource(bt_pdf._notices)
    assert 'fee_source=performance.get("fee_source")' in inspect.getsource(depotcheck._performance_notices)
