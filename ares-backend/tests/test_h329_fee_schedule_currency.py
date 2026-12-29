"""H-329 (Prüfer A1175b, Runde 2) zu H-314 W4-2/W4-3.

N1: die Gebührenstaffel trägt ihre Währung (Standard CHF). Sie gilt nur für
    Mandate in derselben Referenzwährung, sonst fail-closed mit
    FEE_SCHEDULE_CURRENCY_MISMATCH in jedem Kanal (Kostenausweis, Backtest,
    Prognose/MC/Optimierer, A/B), ohne stille Umrechnung.
N2: nicht gleichwertiger Netto-Vergleich -- im Netto-Block ist keine Differenz
    ableitbar (weder ΔCAGR noch mittlere Überrendite noch Benchmark-CAGR netto).
N4: Staffel im Tagesmodus: zeitanteilig auf dem Tageswert nach der Tagesrendite
    (unabhängiges Orakel mit Fraction), Text nennt das.
N5: Fehlermeldung nennt die Stufe; Backtest-PDF-Kopf «Strategie: Gebühr nach Staffel …».
"""
from __future__ import annotations

import json
from fractions import Fraction
from types import SimpleNamespace

import pytest

from core import customer_terms as ct
from core import fee_agreement as fa
from core.fee_agreement import FeeScheduleInvalid
from core.fee_schedule import schedule_tiers_text
from core.reason_codes import ReasonCode
from models.allocation import OptimizerPolicy, TargetAllocation
from tests.test_audit_po17_transaction_costs_on_turnover import db_session  # noqa: F401
from tests.test_backtest_ab import session_factory  # noqa: F401
from tests.test_h292_bt01_backtest_fx import DE, _annual, _daily, _dense, _mandate, _run, sf  # noqa: F401
from tests.test_h318a_backtest_fee_basis import R, W
from tests.test_h324_fee_schedule_paths import REST, SCHED, VAT, _raw, _seed_schedule

MISMATCH = "FEE_SCHEDULE_CURRENCY_MISMATCH"


def _raw_ccy(currency: str | None, schedule=SCHED) -> str:
    sched = dict(schedule) if currency is None else {**schedule, "currency": currency}
    return fa.fee_model_json_from_agreement(fa.normalize_fee_agreement({"schedule": sched, **REST}))


def _with_tenant(SF):
    from datetime import datetime

    from models.tenant import Tenant

    with SF() as s:
        if s.get(Tenant, "main") is None:
            t = datetime.utcnow().isoformat()
            s.add(Tenant(id="main", display_name="T", slug="main", vat_liable=1, vat_rate_bps=810,
                         created_at=t, updated_at=t))
            s.commit()


def _mandate_with_schedule(SF, *, mandate_ccy: str, schedule_ccy: str | None) -> str:
    mid = _mandate(SF, base_currency=mandate_ccy, weights=W)
    for y, vals in R.items():
        _annual(SF, y, dict(zip(DE, vals)), currency=mandate_ccy)
    with SF() as s:
        ta = s.query(TargetAllocation).filter(TargetAllocation.mandate_id == mid).one()
        s.get(OptimizerPolicy, ta.policy_id).fee_model_json = _raw_ccy(schedule_ccy)
        s.commit()
    _with_tenant(SF)
    return mid


# ── Vertrag: Währung der Staffel ────────────────────────────────────────────

def test_schedule_currency_defaults_to_chf_and_is_stored():
    stored = fa.parse_fee_model_json(_raw_ccy(None))
    assert stored["schedule"]["currency"] == "CHF"
    assert '"currency":"CHF"' in _raw_ccy(None)
    assert fa.parse_fee_model_json(_raw_ccy("EUR"))["schedule"]["currency"] == "EUR"
    # Altbestand ohne Feld: CHF (wie bisher gemeint)
    assert fa.schedule_currency({"mode": "marginal", "tiers": [[None, 50]]}) == "CHF"


@pytest.mark.parametrize("bad", ["eur", "EURO", "E1R", 5, ""])
def test_invalid_currency_code_is_refused(bad):
    with pytest.raises(FeeScheduleInvalid) as exc:
        fa.normalize_fee_agreement({"schedule": {**SCHED, "currency": bad}, **REST})
    assert exc.value.reason_code == ReasonCode.FEE_SCHEDULE_INVALID.value


def test_reason_code_is_in_the_catalog():
    assert ReasonCode.FEE_SCHEDULE_CURRENCY_MISMATCH.value == MISMATCH == fa.FEE_SCHEDULE_CURRENCY_MISMATCH


def test_leaf_text_is_mirrored():
    assert fa.FEE_SCHEDULE_CURRENCY_MISMATCH_WHY == ct.FEE_SCHEDULE_CURRENCY_MISMATCH_WHY_TEXT


@pytest.mark.parametrize("ref, mismatch", [("CHF", False), ("EUR", True), (None, True), ("", True)])
def test_mismatch_rule(ref, mismatch):
    assert fa.schedule_currency_mismatch(fa.parse_fee_model_json(_raw_ccy(None))["schedule"], ref) is mismatch


def test_tier_error_names_the_tier():
    with pytest.raises(FeeScheduleInvalid) as exc:
        fa.normalize_fee_agreement({"schedule": {**SCHED, "tiers": [[100, 50], [50, 40], [None, 30]]}, **REST})
    assert str(exc.value).startswith("Gebührenstaffel, Stufe 2:")


def test_texts_name_the_schedule_currency():
    sched = fa.parse_fee_model_json(_raw_ccy("EUR"))["schedule"]
    text = schedule_tiers_text(sched)
    assert "bis EUR 100'000" in text and "CHF" not in text


# ── Prognose / MC / Optimierer ──────────────────────────────────────────────

def test_forecast_basis_is_gross_with_reason_for_another_currency():
    from services.portfolio_engine_payload import forecast_cost_basis_for_wealth

    eur = forecast_cost_basis_for_wealth(_raw(), None, "agreed_mandate", basis_rappen=30_000_000,
                                         basis_currency="EUR")
    assert eur["status"] != "net_of_mandate_fees" and eur["annual_cost_bps"] == 0
    assert eur["reason_code"] == MISMATCH
    assert ct.FEE_SCHEDULE_CURRENCY_MISMATCH_WHY_TEXT.format(schedule="CHF", mandate="EUR") in eur["label"]
    chf = forecast_cost_basis_for_wealth(_raw(), None, "agreed_mandate", basis_rappen=30_000_000,
                                         basis_currency="CHF")
    assert chf["status"] == "net_of_mandate_fees" and chf["annual_cost_bps"] == 97  # unverändert (H-324)
    same = forecast_cost_basis_for_wealth(_raw_ccy("EUR"), None, "agreed_mandate", basis_rappen=30_000_000,
                                          basis_currency="EUR")
    assert same["status"] == "net_of_mandate_fees" and same["annual_cost_bps"] == 97
    assert eur["fee_agreement_sha256"] == chf["fee_agreement_sha256"]  # Prüfwert unabhängig vom Mandat


def test_forecast_without_schedule_ignores_the_currency():
    from services.portfolio_engine_payload import forecast_cost_basis_for_wealth

    raw = json.dumps({"default_advisory_fee_bps": 100, **REST})
    assert forecast_cost_basis_for_wealth(raw, None, "agreed_mandate", basis_rappen=30_000_000,
                                          basis_currency="EUR") == fa.forecast_cost_basis(raw, None, "agreed_mandate")


def test_generate_with_an_eur_mandate_stores_the_gross_basis_with_reason(session_factory, monkeypatch):  # noqa: F811
    import services.portfolio_engine as pe
    from models.allocation import CapitalMarketAssumption
    from models.mandates import Mandate
    from models.profiling import RiskAssessment
    from services.manual_target_allocation import build_manual_target_allocation
    from services.portfolio_engine import generate_target_allocation
    from tests.fx_test_support import seed_attested_fx
    from tests.test_optimizer_shadow_mode import _seed_realistic_mandate

    advisor_id, _cid, mandate_id, _aid, _gid = _seed_realistic_mandate(session_factory, suffix="h329")
    with session_factory() as s:
        for policy in s.query(OptimizerPolicy).filter(OptimizerPolicy.is_current == 1).all():
            policy.fee_model_json = _raw()
        s.get(Mandate, mandate_id).base_currency = "EUR"
        seed_attested_fx(s, ["EUR"])
        s.commit()
        monkeypatch.setattr(pe.settings, "optimizer_mode", "house_matrix")
        mandate = s.get(Mandate, mandate_id)
        result = generate_target_allocation(s, mandate, advisor_id, preferences=None)
        s.commit()
        ta = result["target_allocation"]
        basis = json.loads(ta.effective_constraints_json)["mandate_cost_basis"]
        # manueller Speicherpfad: dieselbe Regel
        manual = build_manual_target_allocation(
            s, mandate=mandate, policy=s.get(OptimizerPolicy, ta.policy_id),
            cma=s.get(CapitalMarketAssumption, ta.capital_market_assumptions_id),
            assessment=s.get(RiskAssessment, ta.based_on_assessment_id), previous=ta,
            targets_bps={b: getattr(ta, f"target_{b}_bps") for b in pe.BUCKET_FIELDS},
            bounds_bps={b: (getattr(ta, f"band_{b}_min_bps"), getattr(ta, f"band_{b}_max_bps"))
                        for b in pe.BUCKET_FIELDS},
            reason="Test", user_id=advisor_id, now="2026-12-27T00:00:00").allocation
        manual_basis = json.loads(manual.effective_constraints_json)["mandate_cost_basis"]
    for b in (basis, manual_basis):
        assert b["status"] != "net_of_mandate_fees" and b["annual_cost_bps"] == 0
        assert b["reason_code"] == MISMATCH
        assert "Referenzwährung des Mandats EUR" in b["note"]


# ── A/B ─────────────────────────────────────────────────────────────────────

def test_ab_side_with_schedule_in_another_currency_has_no_net_value():
    out = fa.policy_net_return("policy_a", _raw(), None, 400, schedule_effective_bps=97,
                               schedule_basis_rappen=30_000_000, basis_currency="EUR")
    assert out["expected_return_net_bps"] is None and not out["fee_side"].get("recorded")
    assert out["fee_reason_code"] == MISMATCH
    assert "Referenzwährung des Mandats EUR; nicht umgerechnet" in out["fee_text"]
    chf = fa.policy_net_return("policy_a", _raw(), None, 400, schedule_effective_bps=97,
                               schedule_basis_rappen=30_000_000, basis_currency="CHF")
    assert chf["expected_return_net_bps"] == 303 and "fee_reason_code" not in chf


def test_ab_run_with_an_eur_mandate(session_factory):  # noqa: F811
    import uuid

    from models.mandates import Mandate
    from services.backtest_ab import run_ab_backtest
    from tests.stress_fx_helpers import seed_flat_stress_fx
    from tests.test_backtest_ab import _create_alt_policy, _default_policy_id, _seed_mandate_with_assessment

    advisor, mid = _seed_mandate_with_assessment(session_factory)
    pa = _default_policy_id(session_factory)
    with session_factory() as s:
        base = s.query(OptimizerPolicy).filter(OptimizerPolicy.id == pa).first()
    pb = _create_alt_policy(session_factory, base, weight_shift_bps=1000)
    with session_factory() as s:
        s.get(OptimizerPolicy, pa).fee_model_json = _raw()
        s.get(OptimizerPolicy, pb).fee_model_json = json.dumps(dict(REST, default_advisory_fee_bps=97))
        s.get(Mandate, mid).base_currency = "EUR"
        t = "2026-12-27T00:00:00"
        s.add(TargetAllocation(
            id=str(uuid.uuid4()), mandate_id=mid, version=1, is_current=1,
            **{f"target_{b}_bps": v for b, v in W.items()},
            **{f"band_{b}_{k}_bps": v for b in W for k, v in (("min", 0), ("max", 10000))},
            advisory_wealth_at_generation_rappen=30_000_000,
            policy_id=pa, set_by=advisor, set_at=t, created_at=t, updated_at=t))
        s.commit()
        seed_flat_stress_fx(s)
        result = run_ab_backtest(s, s.get(Mandate, mid), pa, pb)
    a = result["policy_a"]
    assert a["expected_return_net_bps"] is None and a["fee_reason_code"] == MISMATCH
    assert result["policy_b"]["expected_return_net_bps"] is not None  # linear: keine Beträge, gilt


# ── Backtest ────────────────────────────────────────────────────────────────

def test_backtest_eur_mandate_with_chf_schedule_is_gross_with_reason(sf):  # noqa: F811
    res = _run(sf, _mandate_with_schedule(sf, mandate_ccy="EUR", schedule_ccy=None))
    assert res["fee_basis"] == "gross" and res["strategy_fee_bps"] == 0
    assert res.get("fee_schedule") is None
    assert res["fee_schedule_not_applied"] == {"reason_code": MISMATCH, "schedule_currency": "CHF",
                                               "reference_currency": "EUR"}
    assert ct.BACKTEST_FEE_SCHEDULE_CURRENCY_TEXT.format(schedule="CHF", mandate="EUR") in res["warnings"]
    gross = res["soll"]["rebalanced"]["wealth_path_rappen"]
    v = Fraction(100_000_00)
    for (_y, got), vals in zip(gross[1:], R.values()):
        v *= 1 + sum(Fraction(W[k] * x, 10 ** 8) for k, x in zip(W, vals))
        assert abs(got - v) <= 1  # brutto, nichts umgerechnet abgezogen


def test_backtest_eur_schedule_on_eur_mandate_applies(sf):  # noqa: F811
    res = _run(sf, _mandate_with_schedule(sf, mandate_ccy="EUR", schedule_ccy="EUR"))
    assert res["fee_basis"] == "fee_agreement" and "fee_schedule_not_applied" not in res
    assert res["fee_schedule"]["start_effective_bps"] == 141  # wie CHF/CHF (H-324)


def test_backtest_chf_schedule_on_chf_mandate_is_unchanged(sf):  # noqa: F811
    res = _run(sf, _mandate_with_schedule(sf, mandate_ccy="CHF", schedule_ccy=None))
    assert res["fee_basis"] == "fee_agreement" and res["fee_schedule"]["start_effective_bps"] == 141
    assert not any("Referenzwährung" in w for w in res["warnings"])


def test_backtest_with_a_stored_mismatch_basis_names_the_currency(sf):  # noqa: F811
    from services.portfolio_engine_payload import forecast_cost_basis_for_wealth

    stored = forecast_cost_basis_for_wealth(_raw(), None, "agreed_mandate", basis_rappen=10_000_000,
                                            basis_currency="EUR")
    assert stored["reason_code"] == MISMATCH
    mid = _mandate_with_schedule(sf, mandate_ccy="EUR", schedule_ccy=None)
    with sf() as s:
        ta = s.query(TargetAllocation).filter(TargetAllocation.mandate_id == mid).one()
        ctx = json.loads(ta.effective_constraints_json or "{}")
        ctx["mandate_cost_basis"] = stored
        ta.effective_constraints_json = json.dumps(ctx)
        s.commit()
    res = _run(sf, mid)
    assert res["fee_basis"] == "gross"
    assert res["fee_schedule_not_applied"]["reason_code"] == MISMATCH
    assert not any(w == ct.BACKTEST_FEE_SCHEDULE_NOT_MODELLED_TEXT for w in res["warnings"])


# ── Kostenausweis ───────────────────────────────────────────────────────────

def _cd(currency: str, schedule_ccy: str | None):
    from services import cost_disclosure as cd

    sched = dict(SCHED) if schedule_ccy is None else {**SCHED, "currency": schedule_ccy}
    return cd.calculate_cost_disclosure(
        advisory_wealth_rappen=30_000_000,
        positions=[{"amount_rappen": 30_000_000, "weight_bps": 10_000, "ter_bps": 20}],
        fee_model={"schedule": sched}, currency=currency, vat={"liable": True, "rate_bps": 810},
        cost_impact={"mu_bps": 400, "horizon_years": 20})


def test_cost_disclosure_refuses_a_schedule_in_another_currency():
    from services.cost_disclosure import CostDisclosureDomainError

    with pytest.raises(CostDisclosureDomainError) as exc:
        _cd("EUR", None)
    assert exc.value.reason_code == MISMATCH
    assert "in CHF vereinbart, die Referenzwährung dieses Mandats ist EUR" in str(exc.value)


def test_cost_disclosure_with_eur_schedule_names_eur():
    payload = _cd("EUR", "EUR")
    assert payload["fee_schedule"]["currency"] == "EUR"
    texts = " ".join(payload["fee_schedule"]["texts"])
    assert "bis EUR 100'000" in texts and "Mindestgebühr von EUR 800" in texts and "CHF" not in texts
    assert _cd("CHF", None)["fee_schedule"]["currency"] == "CHF"


def test_cost_disclosure_run_path_is_pending_with_the_reason(db_session):  # noqa: F811
    from models.review import Product, RecommendationPosition, RecommendationRun
    from services.cost_disclosure import build_cost_disclosure_for_run

    s = db_session
    mandate = SimpleNamespace(id="h329-m", tenant_id=None, base_currency="EUR", jurisdiction="CH")
    now = "2026-12-27T00:00:00"
    run = RecommendationRun(id="h329-run", mandate_id=mandate.id, client_id="c", policy_id="p",
                            run_type="Optimizer", result_status="Draft",
                            fee_assumptions_json=json.dumps({"schedule": SCHED, **REST}),
                            created_by="u", created_at=now, updated_at=now)
    s.add(run)
    s.add(Product(id="h329-p", product_name="P", provider="x", product_type="ETF", asset_class="Aktien",
                  sub_asset_class="Aktien Schweiz", currency="EUR", ter_bps=10, is_active=1,
                  created_at=now, updated_at=now))
    s.flush()
    s.add(RecommendationPosition(id="h329-pos", run_id=run.id, product_id="h329-p", target_weight_bps=10000,
                                 target_amount_rappen=30_000_000, created_at=now, updated_at=now))
    s.flush()
    result = build_cost_disclosure_for_run(s, mandate, run)
    assert result["pending_reason_code"] == MISMATCH
    assert result["is_complete"] is False
    assert any("in CHF vereinbart, die Referenzwährung dieses Mandats ist EUR" in w for w in result["warnings"])


# ── N2: keine ableitbare Netto-Differenz gegen eine Brutto-Benchmark ────────

def test_not_equivalent_net_block_carries_no_derivable_difference(sf):  # noqa: F811
    from tests.test_w4_2_backtest_relative import _run_bench, _seed

    res = _run_bench(sf, _seed(sf, ta_policy_fee=100))
    assert res["comparison"]["net_equivalent"] is False
    for key in ("standard", "rolling_5"):
        net, gross = res["relative_metrics"][key]["net"], res["relative_metrics"][key]["gross"]
        for hidden in ("ir_x100", "cagr_diff_bps", "active_mean_bps", "cagr_benchmark_bps"):
            assert net.get(hidden) is None, (key, hidden)
            assert hidden in net["not_shown"]["keys"]
        assert net["not_shown"]["reason_code"] == ReasonCode.BACKTEST_COMPARISON_NOT_EQUIVALENT.value
        assert gross["cagr_benchmark_bps"] is not None  # Benchmark-CAGR «vor Gebühren» bleibt sichtbar
        assert gross["active_mean_bps"] is not None


# ── N4: Staffel im Tagesmodus ───────────────────────────────────────────────

def _fee_q(pre: Fraction) -> Fraction:
    """F_MWST(V) exakt: SCHED marginal, Minimum CHF 800, Pauschale CHF 100, Depot 0.20 %."""
    tier = Fraction(100, 10_000) * min(pre, Fraction(10_000_000)) + Fraction(60, 10_000) * max(Fraction(0), pre - 10_000_000)
    return (max(Fraction(80_000), tier) + 10_000 + Fraction(20, 10_000) * pre) * (1 + VAT)


def _label(d) -> Fraction:
    """Kalenderzeit in Jahren (Jahr + Tag/Tage des Jahres) -- Definition des Tagesmodus."""
    from datetime import date as _date

    days = (_date(d.year + 1, 1, 1) - _date(d.year, 1, 1)).days
    return d.year + Fraction(d.toordinal() - _date(d.year, 1, 1).toordinal(), days)


def test_daily_schedule_is_time_proportional_on_the_daily_value():
    """Orakel (Fraction, unabhängig): je Tag V ← V·(1+r), dann V ← V·(1 − F(V)/V)^Δt mit
    F auf dem Tageswert NACH der Tagesrendite (Staffel, Minimum, Pauschale, Depot, MWST)."""
    from datetime import date, timedelta

    from core.fee_schedule import WealthFee
    from services.backtest_strategy import BUCKETS, compound_daily_path

    agreement = fa.normalize_fee_agreement({"schedule": SCHED, **REST})
    fee = WealthFee(agreement, 810, 141)
    # 60k -> 45k (Minimum greift: 450 < 800) -> 130k (über der Schwelle CHF 100'000)
    anchor, prices, d = date(2022, 12, 30), [], date(2023, 1, 2)
    while d <= date(2023, 12, 29):
        if d.weekday() < 5:
            k = (d - date(2023, 1, 2)).days
            prices.append((d, 100 * (0.75 ** (k / 150)) if k <= 150 else 75 * ((130 / 45) ** ((k - 150) / 211))))
        d += timedelta(days=1)
    series, prev = [], 100.0
    for day, p in prices:
        r = (p / prev - 1) * 10_000
        series.append((day, {b: r for b in BUCKETS}))
        prev = p
    weights = {"equities": 10_000, "bonds": 0, "real_estate": 0, "alternatives": 0, "liquidity": 0}
    got = compound_daily_path(6_000_000, weights, anchor, series, rebalance=True, fee_bps_per_year=fee)
    path = got["wealth_path_exact"]
    v, last, worst, minimum_days = Fraction(6_000_000), _label(anchor), 0.0, 0
    for (day, ret), (_l, value) in zip(series, path[1:]):
        pre = v * (1 + Fraction(ret["equities"]) / 10_000)
        if Fraction(100, 10_000) * min(pre, Fraction(10_000_000)) < 80_000:
            minimum_days += 1
        keep = 1 - float(_fee_q(pre) / pre)
        v = pre * Fraction(keep ** float(_label(day) - last))
        last = _label(day)
        worst = max(worst, abs(value - float(v)))
    assert minimum_days > 50 and float(v) > 10_000_000  # Minimum greift, Schwelle wird gekreuzt
    assert worst <= 0.01, worst


def test_daily_backtest_names_the_time_proportional_rule(sf):  # noqa: F811
    mid = _seed_schedule(sf)
    _daily(sf, "CHF", _dense([("2023-01-02", 100_00), ("2023-05-31", 70_00), ("2023-12-29", 125_00)]))
    res = _run(sf, mid, resolution="daily")
    assert res["resolution_used"] == "daily" and res["fee_basis"] == "fee_agreement"
    net = res["soll"]["rebalanced"]["metrics"]["end_value_rappen"]
    assert net < res["soll"]["gross"]["rebalanced"]["metrics"]["end_value_rappen"]
    assert "zeitanteilig auf dem Tageswert" in res["fee_schedule"]["text"]
    costs = next(n["text"] for n in res["required_notices"] if n["key"] == "costs")
    assert ct.NOTICE_FEE_SCHEDULE_DEDUCTION_DAILY in costs
    assert ct.NOTICE_FEE_SCHEDULE_DEDUCTION not in costs  # nicht «am Jahresende»


def test_annual_schedule_text_stays_year_end(sf):  # noqa: F811
    res = _run(sf, _seed_schedule(sf))
    costs = next(n["text"] for n in res["required_notices"] if n["key"] == "costs")
    assert ct.NOTICE_FEE_SCHEDULE_DEDUCTION in costs and ct.NOTICE_FEE_SCHEDULE_DEDUCTION_DAILY not in costs
    assert "zeitanteilig" not in res["fee_schedule"]["text"]


# ── N5: Backtest-PDF-Kopf ───────────────────────────────────────────────────

def test_backtest_pdf_head_reads_strategy_fee_by_schedule(sf):  # noqa: F811
    from datetime import date
    from io import BytesIO

    from pypdf import PdfReader

    from models.mandates import Mandate
    from routers.pdf_reports import _build_backtest_data
    from services.pdf.base import PDFContext
    from services.pdf.reportlab_renderer import ReportLabRenderer
    from tests.test_w4_2_backtest_relative import BENCH_W

    mid = _seed_schedule(sf)
    with sf() as s:
        data = _build_backtest_data(s.get(Mandate, mid), s, start_year=None, end_year=None,
                                    benchmark_weights_bps=dict(BENCH_W))
    pdf = ReportLabRenderer().render_backtest(PDFContext(
        mandate_name="Muster", advisor_name="Ärni", report_date=date(2026, 12, 27), base_currency="CHF",
        mandate_type="Anlageberatung", jurisdiction="CH"), data)
    flat = " ".join(" ".join((p.extract_text() or "").split()) for p in PdfReader(BytesIO(pdf)).pages)
    assert "Strategie – Gebühr nach Staffel, auf dem Startvermögen effektiv 1.30 %" in flat  # Kopf (H-336 e)
    assert "Strategie, Gebühr nach Staffel" not in flat and "Strategie: Gebühr" not in flat


def test_amounts_in_texts_are_exact_never_truncated():
    """Schwelle CHF 5'000'000.50 und Minimum CHF 5'000.05 (Fixture) stehen exakt im Text."""
    from core.fee_schedule import schedule_amount_text
    from routers.allocation import preview_fee_schedule
    from schemas.allocation import FeeSchedulePreviewRequest
    from tests.test_h324_fee_schedule_paths import _editor_body, _fixture

    assert schedule_amount_text(500_000_050, "CHF") == "CHF 5'000'000.50"
    assert schedule_amount_text(100_000_000, "EUR") == "EUR 1'000'000"
    sched = _fixture()["fee_agreement"]["schedule"]
    assert "CHF 1'000'000 bis CHF 5'000'000.50 0.80 %" in schedule_tiers_text(sched)
    body = _editor_body(_fixture()["fee_agreement"])
    body["schedule"] = {**body["schedule"], "mode": "whole"}
    res = preview_fee_schedule(FeeSchedulePreviewRequest(fee_agreement=body, amount_rappen=100_000_000), None)
    assert "CHF 5'000'000.50" in res.tiers_text and any("CHF 5'000'000.50" in w for w in res.warnings)  # H-340: je Schwelle ein Satz


def test_daily_standard_window_without_full_year_has_metrics_or_a_reason(sf):  # noqa: F811
    """Tagesmodus, kein volles Kalenderjahr: Standardfenster = ganze Laufzeit; nie
    «nicht messbar» ohne Grund."""
    from tests.test_w4_2_backtest_relative import BENCH_W

    mid = _seed_schedule(sf)
    _daily(sf, "CHF", _dense([("2023-01-02", 100_00), ("2023-05-31", 70_00), ("2023-12-29", 125_00)]))
    res = _run(sf, mid, resolution="daily", benchmark_weights_bps=dict(BENCH_W))
    std = res["relative_metrics"]["standard"]
    for basis in ("gross", "net"):
        block = std[basis]
        assert block is not None, basis
        assert block["te_bps"] is not None or block["reason_code"] is not None, block
        if block["te_bps"] is None:
            assert block["note"], block
    for key in ("standard", "rolling_5", "rolling_10"):
        win = res["windows"][key]
        assert win["start_year"] is not None or (win["reason_code"] and win["note"]), (key, win)


# ── H-336 (Prüfer A1175c, Runde 3) ──────────────────────────────────────────

def _sensitivity_cost_rate(session_factory, monkeypatch, currency: str) -> float:
    """annual_cost_rate, mit dem die Zielsensitivität den Solver aufruft."""
    import services.optimizer.solver as optimizer_solver
    import services.portfolio_engine as pe
    from models.mandates import Mandate
    from tests.fx_test_support import seed_attested_fx
    from tests.test_goal_sensitivity_common_baseline_seed_leaks_delta import (
        _capture_baseline_cubes, _run_sensitivity)
    from tests.test_optimizer_phase6 import _seed_mandate

    monkeypatch.setattr(pe.settings, "optimizer_mode", "stochastic")
    advisor_id, _cid, mandate_id, _aid, goal_id = _seed_mandate(session_factory)
    with session_factory() as s:
        for policy in s.query(OptimizerPolicy).filter(OptimizerPolicy.is_current == 1).all():
            policy.fee_model_json = _raw()
        s.get(Mandate, mandate_id).base_currency = currency
        seed_attested_fx(s, [currency])
        s.commit()
    _capture_baseline_cubes(monkeypatch)
    stub, rates = optimizer_solver.run_solver, []

    def recording(**kwargs):
        rates.append(kwargs.get("annual_cost_rate"))
        return stub(**kwargs)

    monkeypatch.setattr(optimizer_solver, "run_solver", recording)
    _run_sensitivity(session_factory, advisor_id, mandate_id, goal_id, target_delta_pct=10, horizon_delta_years=0)
    assert rates
    return rates[0]


def test_goal_sensitivity_with_schedule_in_another_currency_is_gross(session_factory, monkeypatch):  # noqa: F811
    """H-336 b: dieselbe Währungsregel wie Generate (Mutant C7)."""
    assert _sensitivity_cost_rate(session_factory, monkeypatch, "EUR") == 0


def test_goal_sensitivity_with_schedule_in_the_same_currency_deducts(session_factory, monkeypatch):  # noqa: F811
    assert _sensitivity_cost_rate(session_factory, monkeypatch, "CHF") > 0


def test_transaction_gap_is_named_once():
    """H-336 a: «Transaktionskosten nicht ausweisbar» steht unter «Annahmen und
    Datenqualität»; die Kostenwirkung verweist nur darauf."""
    from services import cost_disclosure as cd

    payload = cd.calculate_cost_disclosure(
        advisory_wealth_rappen=100_000_000,
        positions=[{"amount_rappen": 60_000_000, "weight_bps": 6_000, "ter_bps": 20},
                   {"amount_rappen": 40_000_000, "weight_bps": 4_000, "ter_bps": None}],
        fee_model={"management_fee_bps": 100}, vat={"liable": True, "rate_bps": 810},
        cost_impact={"mu_bps": 400, "horizon_years": 20})
    assert any(w.startswith(cd.TURNOVER_NOT_VALUED_TEXT) for w in payload["warnings"])
    notes = payload["cost_impact_over_time"]["notes"]
    assert ("Die Kosten sind mindestens so hoch: fehlende Produktkosten und Transaktionskosten "
            "(siehe «Annahmen und Datenqualität») nicht erfasst.") in notes
    every = " ".join(notes + payload["warnings"])
    assert every.count("Transaktionskosten nicht") == 1 and "laufende Transaktionskosten" not in every


def test_transaction_gap_without_panel_entry_is_named_in_the_note():
    from services import cost_disclosure as cd

    payload = cd.calculate_cost_disclosure(
        advisory_wealth_rappen=100_000_000,
        positions=[{"amount_rappen": 100_000_000, "weight_bps": 10_000, "ter_bps": 20}],
        fee_model={"management_fee_bps": 100}, transaction_cost_bps=0,
        cost_impact={"mu_bps": 400, "horizon_years": 20})
    assert not any(w.startswith(cd.TURNOVER_NOT_VALUED_TEXT) for w in payload["warnings"])
    assert "Die Kosten sind mindestens so hoch: laufende Transaktionskosten nicht erfasst." in \
        payload["cost_impact_over_time"]["notes"]


def _riy_and_paid(payload, years=20):
    row = next(r for r in payload["cost_impact_over_time"]["rows"] if r["years"] == years)
    return row["riy_bps_x100"], row["paid_costs_rappen"]


@pytest.mark.parametrize("schedule", [False, True])
def test_return_sentence_is_true_and_names_the_mandate_currency(schedule):
    """H-336 c: tiefere Rendite -> Betrag tiefer; Prozent nur linear unverändert,
    mit Staffel/Minimum eher höher. Währung des Mandats statt «Franken»."""
    from services import cost_disclosure as cd

    fee = {"schedule": {**SCHED, "currency": "EUR"}} if schedule else {"management_fee_bps": 100}

    def run(mu):
        return cd.calculate_cost_disclosure(
            advisory_wealth_rappen=10_000_000,
            positions=[{"amount_rappen": 10_000_000, "weight_bps": 10_000, "ter_bps": 20}],
            fee_model=fee, currency="EUR", transaction_cost_bps=0,
            cost_impact={"mu_bps": mu, "horizon_years": 20})

    from core.fee_schedule import annual_fee_rappen

    high, low = run(400), run(100)
    (riy_h, paid_h), (riy_l, paid_l) = _riy_and_paid(high), _riy_and_paid(low)
    assert paid_l < paid_h  # in EUR tiefer
    notes = " ".join(high["cost_impact_over_time"]["notes"])
    assert "Franken" not in notes and "in EUR" in notes
    # Satz der Dienstleistung auf dem Vermögen nach 20 Jahren (kleiner bei tieferer Rendite)
    agreement = fa.normalize_fee_agreement({**REST, **fee}) if schedule else {"rates": {"default_advisory_fee_bps": 100}}
    v_h, v_l = (next(r for r in p["cost_impact_over_time"]["rows"] if r["years"] == 20)["net_rappen"]
                for p in (high, low))
    assert v_l < v_h
    rate_h, rate_l = (Fraction(annual_fee_rappen(agreement, v), v) for v in (v_h, v_l))
    if schedule:
        assert rate_l > rate_h and riy_l > riy_h  # in Prozent höher
        assert ct.COST_IMPACT_LIMIT_SCHEDULE_TEXT.format(currency="EUR") in notes
    else:
        assert abs(rate_l - rate_h) < Fraction(1, 10**6)  # in Prozent unverändert
        assert ct.COST_IMPACT_LIMIT_TEXT.format(currency="EUR") in notes


def test_backtest_pdf_head_names_the_currency_reason(sf):  # noqa: F811
    """H-336 d: Grund schon im Kopf, nicht erst auf der letzten Seite."""
    from datetime import date
    from io import BytesIO

    from pypdf import PdfReader

    from models.mandates import Mandate
    from routers.pdf_reports import _build_backtest_data
    from services.pdf.base import PDFContext
    from services.pdf.reportlab_renderer import ReportLabRenderer

    mid = _mandate_with_schedule(sf, mandate_ccy="EUR", schedule_ccy=None)
    with sf() as s:
        data = _build_backtest_data(s.get(Mandate, mid), s, start_year=None, end_year=None,
                                    benchmark_weights_bps=None)
    pdf = ReportLabRenderer().render_backtest(PDFContext(
        mandate_name="Muster", advisor_name="Ärni", report_date=date(2026, 12, 27), base_currency="EUR",
        mandate_type="Anlageberatung", jurisdiction="CH"), data)
    head = " ".join((PdfReader(BytesIO(pdf)).pages[1].extract_text() or "").split())
    assert ("Strategie vor Gebühren – Gebührenstaffel in CHF, Mandat in EUR (siehe Hinweise)") in head


def test_pdf_head_has_no_double_colon(sf):  # noqa: F811
    from datetime import date
    from io import BytesIO

    from pypdf import PdfReader

    from models.mandates import Mandate
    from routers.pdf_reports import _build_backtest_data
    from services.pdf.base import PDFContext
    from services.pdf.reportlab_renderer import ReportLabRenderer

    mid = _seed_schedule(sf)
    with sf() as s:
        data = _build_backtest_data(s.get(Mandate, mid), s, start_year=None, end_year=None,
                                    benchmark_weights_bps=None)
    pdf = ReportLabRenderer().render_backtest(PDFContext(
        mandate_name="Muster", advisor_name="Ärni", report_date=date(2026, 12, 27), base_currency="CHF",
        mandate_type="Anlageberatung", jurisdiction="CH"), data)
    head = " ".join((PdfReader(BytesIO(pdf)).pages[1].extract_text() or "").split())
    assert "Kosten: Strategie – Gebühr nach Staffel" in head and "Strategie: Gebühr" not in head


def test_scope_limit_is_documented_and_in_the_editor():
    """H-336 e: Grenze dokumentiert (docs/) und im Staffel-Editor sichtbar."""
    from pathlib import Path

    repo = Path(__file__).resolve().parents[2]
    doc = (repo / "docs" / "methodology" / "2026-12-27-gebuehrenstaffel-waehrung.md").read_text("utf-8")
    assert "FEE_SCHEDULE_CURRENCY_MISMATCH" in doc and "keinen Kostenausweis" in doc and "benchmark_net_bps" in doc
    js = (repo / "ares-desktop" / "frontend" / "admin-fee-schedule.js").read_text("utf-8")
    assert "Mandate in einer anderen Referenzwährung erhalten mit dieser Staffel keinen Kostenausweis" in js
    from schemas.allocation import BacktestAnnualRowOut

    assert "vor Gebuehren" in (BacktestAnnualRowOut.model_fields["benchmark_net_bps"].description or "")
