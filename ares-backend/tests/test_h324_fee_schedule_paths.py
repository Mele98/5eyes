"""H-324 P1-1 (b)/(c): die Gebührenstaffel wirkt im Backtest auf das
Pfadvermögen jedes Jahres (Jahresendwert vor Gebühr, wie der lineare Satz) und
in Prognose/MC/Optimierer als benannter Ersatzsatz (effektiver Satz der Staffel
inkl. Minimum und Pauschale auf dem heutigen Vermögen, H-314 §0 b).

Orakel unabhängig vom Code (Fraction), Pfad kreuzt die Schwelle CHF 100'000
in beide Richtungen (2018 darunter, ab 2019 darüber).
"""
from __future__ import annotations

import json
from fractions import Fraction

import pytest

from core import customer_terms as ct
from core import fee_agreement as fa
from models.allocation import OptimizerPolicy, TargetAllocation
from tests.test_backtest_ab import session_factory  # noqa: F401
from tests.test_h292_bt01_backtest_fx import _run, sf  # noqa: F401
from tests.test_h318a_backtest_fee_basis import R, W, _seed

SCHED = {"mode": "marginal", "tiers": [[10_000_000, 100], [None, 60]],
         "minimum_fee_rappen": 80_000, "flat_fee_rappen": 10_000, "applies_to": "default_advisory_fee_bps"}
REST = {"management_fee_bps": 0, "custody_fee_bps": 20, "platform_fee_bps": 0,
        "onboarding_fee_bps": 0, "entry_fee_bps": 0}
VAT = Fraction(810, 10_000)


def _raw(schedule=SCHED, **rest) -> str:
    return fa.fee_model_json_from_agreement(fa.normalize_fee_agreement({"schedule": schedule, **REST, **rest}))


def _fee_oracle(pre: Fraction) -> Fraction:
    """F_MWST(V) exakt: Staffel marginal, Minimum nach Staffel, Pauschale, Depot 0.20 %."""
    tier = Fraction(100, 10_000) * min(pre, Fraction(10_000_000)) + Fraction(60, 10_000) * max(Fraction(0), pre - 10_000_000)
    fee = max(Fraction(80_000), tier) + 10_000 + Fraction(20, 10_000) * pre
    return fee * (1 + VAT)


def _path_oracle() -> list[Fraction]:
    v, out = Fraction(10_000_000), []
    for vals in R.values():
        r = sum(Fraction(W[k] * x, 10_000 * 10_000) for k, x in zip(W, vals))
        pre = v * (1 + r)
        v = pre - _fee_oracle(pre)
        out.append(v)
    return out


def _seed_schedule(SF, **kw) -> str:
    mid = _seed(SF, ta_policy_fee=100, **kw)
    with SF() as s:
        ta = s.query(TargetAllocation).filter(TargetAllocation.mandate_id == mid).one()
        s.get(OptimizerPolicy, ta.policy_id).fee_model_json = _raw()
        s.commit()
    return mid


def test_oracle_path_crosses_the_threshold_both_ways():
    path = _path_oracle()
    assert path[0] < 10_000_000 < path[1]  # 2018 unter, 2019 über der Schwelle


def test_backtest_applies_the_schedule_to_each_year_end_value(sf):  # noqa: F811
    res = _run(sf, _seed_schedule(sf))
    assert res["fee_basis"] == "fee_agreement" and res["fee_source"] == "strategy_cost_basis"
    path = [v for _y, v in res["soll"]["rebalanced"]["wealth_path_rappen"]][1:]
    oracle = _path_oracle()
    assert len(path) == len(oracle)
    for got, want in zip(path, oracle):
        assert abs(got - want) <= 1, (got, float(want))
    # Startsatz auf V0 = CHF 100'000: (1'000 + 100 + 200) / 100'000 = 130 bp x 1.081 = 140.53 -> 141 bp.
    assert res["fee_schedule"]["start_effective_bps"] == 141
    assert res["fee_deduction"]["strategy"]["effective_annual_bps"] == 141
    # Kein linearer Ersatzsatz: 141 bp linear ergaebe einen anderen Endwert.
    linear = Fraction(10_000_000)
    for vals in R.values():
        linear *= (1 + sum(Fraction(W[k] * x, 10 ** 8) for k, x in zip(W, vals))) * (1 - Fraction(141, 10_000))
    assert abs(path[-1] - linear) > 100
    assert "1.41 % p.a. inkl. MWST" in res["fee_schedule"]["text"]
    costs = next(x["text"] for x in res["required_notices"] if x["key"] == "costs")
    assert ct.NOTICE_FEE_SCHEDULE_RATE_PREFIX + "1.30 % p.a. zzgl. MWST 8.1 % = 1.41 % p.a." in costs
    assert ct.NOTICE_FEE_SCHEDULE_DEDUCTION in costs
    assert ct.NOTICE_FEE_DEDUCTION_CONVENTION not in costs  # kein linearer Jahressatz behauptet
    assert not any("Staffel" in w for w in res["warnings"])  # Hinweis, keine Warnung


def test_backtest_with_stored_proxy_basis_reads_the_schedule_of_the_strategy_policy(sf):  # noqa: F811
    from services.portfolio_engine_payload import forecast_cost_basis_for_wealth

    basis = forecast_cost_basis_for_wealth(_raw(), {"liable": True, "rate_bps": 810}, "agreed_mandate",
                                           basis_rappen=10_000_000, basis_currency="CHF")
    assert basis["status"] == "net_of_mandate_fees" and "fee_schedule" in basis
    res = _run(sf, _seed_schedule(sf, stored_basis=basis))
    path = [v for _y, v in res["soll"]["rebalanced"]["wealth_path_rappen"]][1:]
    assert all(abs(g - w) <= 1 for g, w in zip(path, _path_oracle()))


def test_changed_agreement_since_the_strategy_is_gross_with_the_schedule_reason(sf):  # noqa: F811
    from services.portfolio_engine_payload import forecast_cost_basis_for_wealth

    other = dict(SCHED, flat_fee_rappen=20_000)
    basis = forecast_cost_basis_for_wealth(_raw(other), None, "agreed_mandate", basis_rappen=10_000_000, basis_currency="CHF")
    res = _run(sf, _seed_schedule(sf, stored_basis=basis))
    assert res["fee_basis"] == "gross"
    assert ct.BACKTEST_FEE_SCHEDULE_NOT_MODELLED_TEXT in res["warnings"]


def test_strategy_stored_before_schedule_support_names_the_schedule_reason(sf):  # noqa: F811
    """H-324 P2-3: gespeichert brutto mit FORECAST_FEE_SCHEDULE_NOT_MODELLED -> eigener Grund."""
    old = fa.forecast_cost_basis(_raw())  # ohne Vermögen: wie vor H-324 gespeichert
    assert old["reason_code"] == "FORECAST_FEE_SCHEDULE_NOT_MODELLED"
    res = _run(sf, _seed_schedule(sf, stored_basis=old))
    assert res["fee_basis"] == "gross"
    assert ct.BACKTEST_FEE_SCHEDULE_NOT_MODELLED_TEXT in res["warnings"]


# ── Prognose: benannter Ersatzsatz ──────────────────────────────────────────

def test_forecast_proxy_is_the_effective_rate_on_todays_wealth():
    from services.portfolio_engine_payload import forecast_cost_basis_for_wealth

    # CHF 300'000: Staffel 1'000 + 1'200 = 2'200 (> Minimum 800) + Pauschale 100 + Depot 600 = 2'900.
    basis = forecast_cost_basis_for_wealth(_raw(), None, "agreed_mandate", basis_rappen=30_000_000, basis_currency="CHF")
    assert basis["status"] == "net_of_mandate_fees" and basis["reason_code"] is None
    assert basis["annual_cost_bps"] == 97  # 2'900 / 300'000 = 96.67 bp -> 97
    assert sum(c["rate_bps"] for c in basis["components"]) == 97
    assert basis["fee_schedule"]["basis_rappen"] == 30_000_000
    assert basis["fee_schedule"]["reason_code"] == "FORECAST_FEE_SCHEDULE_EFFECTIVE_RATE"
    assert ct.FEE_SCHEDULE_FORECAST_TEXT.format(c_eff="0.97") in basis["note"]
    assert ct.FEE_SCHEDULE_FORECAST_MINIMUM_TEXT in basis["note"]
    assert "Gebühr nach Staffel" in basis["label"]
    assert fa.forecast_annual_cost_rate(basis) == pytest.approx(0.0097)


def test_forecast_proxy_with_minimum_binding_on_small_wealth():
    from services.portfolio_engine_payload import forecast_cost_basis_for_wealth

    # CHF 50'000: Staffel 500 < Minimum 800 -> 800 + 100 + Depot 100 = 1'000 = 2.00 %.
    basis = forecast_cost_basis_for_wealth(_raw(), None, "agreed_mandate", basis_rappen=5_000_000, basis_currency="CHF")
    assert basis["annual_cost_bps"] == 200


def test_forecast_texts_are_one_wording():
    assert fa.FORECAST_FEE_SCHEDULE_PROXY_TEXT == ct.FEE_SCHEDULE_FORECAST_TEXT
    assert fa.FORECAST_FEE_SCHEDULE_PROXY_MINIMUM_TEXT == ct.FEE_SCHEDULE_FORECAST_MINIMUM_TEXT


@pytest.mark.parametrize("raw", [
    None, "", json.dumps({"default_advisory_fee_bps": 100, **REST}),
    json.dumps({"default_advisory_fee_bps": 100}),  # unvollständig
    "{kaputt",
])
def test_without_schedule_the_basis_is_bit_identical(raw):
    from services.portfolio_engine_payload import forecast_cost_basis_for_wealth

    vat = {"liable": True, "rate_bps": 810}
    for wealth in (None, 0, 30_000_000):
        assert forecast_cost_basis_for_wealth(raw, vat, "agreed_mandate", basis_rappen=wealth) == \
            fa.forecast_cost_basis(raw, vat, "agreed_mandate")


def test_schedule_without_wealth_stays_gross_never_linear():
    from services.portfolio_engine_payload import forecast_cost_basis_for_wealth

    basis = forecast_cost_basis_for_wealth(_raw(), None, "agreed_mandate", basis_rappen=0)
    assert basis["status"] != "net_of_mandate_fees"
    assert basis["reason_code"] == "FORECAST_FEE_SCHEDULE_NOT_MODELLED"


# ── A/B: Staffel = Ersatzsatz auf dem Beratungsvermögen der Soll-Allokation ─

def test_ab_with_schedule_uses_the_effective_rate_on_the_advisory_wealth(session_factory):  # noqa: F811
    import uuid

    from models.mandates import Mandate
    from services.backtest_ab import run_ab_backtest
    from tests.stress_fx_helpers import seed_flat_stress_fx
    from tests.test_backtest_ab import _create_alt_policy, _default_policy_id, _seed_mandate_with_assessment

    _advisor, mid = _seed_mandate_with_assessment(session_factory)
    pa = _default_policy_id(session_factory)
    with session_factory() as s:
        base = s.query(OptimizerPolicy).filter(OptimizerPolicy.id == pa).first()
    pb = _create_alt_policy(session_factory, base, weight_shift_bps=1000)
    with session_factory() as s:
        s.get(OptimizerPolicy, pa).fee_model_json = _raw()
        s.get(OptimizerPolicy, pb).fee_model_json = json.dumps(dict(REST, default_advisory_fee_bps=97))
        t = "2026-12-26T00:00:00"
        s.add(TargetAllocation(
            id=str(uuid.uuid4()), mandate_id=mid, version=1, is_current=1,
            **{f"target_{b}_bps": v for b, v in W.items()},
            **{f"band_{b}_{k}_bps": v for b in W for k, v in (("min", 0), ("max", 10000))},
            advisory_wealth_at_generation_rappen=30_000_000,
            policy_id=pa, set_by=_advisor, set_at=t, created_at=t, updated_at=t))
        s.commit()
        seed_flat_stress_fx(s)
        result = run_ab_backtest(s, s.get(Mandate, mid), pa, pb)
    a, b = result["policy_a"], result["policy_b"]
    # CHF 300'000: 2'900 / 300'000 -> 97 bp, wie die lineare Seite B (97 + Depot 20 = 117).
    assert a["expected_return_bps"] - a["expected_return_net_bps"] == 97
    assert b["expected_return_bps"] - b["expected_return_net_bps"] == 117
    assert "Gebühr nach Staffel" in a["fee_text"]


# ── Admin-Editor (P1-1 a/d): Speichern bitgleich, Vorschau vom Server ────────

def _fixture() -> dict:
    from pathlib import Path

    return json.loads((Path(__file__).parent / "fixtures" / "h324_fee_schedule_policy.json").read_text("utf-8"))


def _editor_body(agreement: dict) -> dict:
    """Körper, den die Maske ohne Änderung sendet (vitest adminFeeSchedule.test.ts)."""
    return {**agreement["rates"], "not_applicable": agreement["not_applicable"], "schedule": agreement["schedule"]}


def test_unchanged_editor_save_is_bit_identical():
    from schemas.allocation import FeeAgreementInput

    fx = _fixture()
    body = FeeAgreementInput.model_validate(_editor_body(fx["fee_agreement"]))
    assert body.to_fee_model_json() == fx["fee_model_json"]
    assert fa.parse_fee_model_json(fx["fee_model_json"]) == fx["fee_agreement"]  # Fixture kanonisch


def test_put_without_schedule_field_is_refused_never_silently_dropped():
    """Vorher (912cdf3d) lehnte das Schema «schedule» ab bzw. die Maske liess sie weg."""
    from schemas.allocation import FeeAgreementInput

    fx = _fixture()
    without = {k: v for k, v in _editor_body(fx["fee_agreement"]).items() if k != "schedule"}
    assert FeeAgreementInput.model_validate(without).to_fee_model_json() != fx["fee_model_json"]


@pytest.mark.parametrize("bad", [
    {"tiers": [[100, 50], [50, 40], [None, 30]]},  # nicht aufsteigend
    {"tiers": [[None, 50], [None, 40]]},  # offen nicht zuletzt
    {"tiers": [[100, 10001], [None, 40]]},  # Satz > 10000
])
def test_editor_save_uses_the_fee_schedule_rule(bad):
    from pydantic import ValidationError

    from schemas.allocation import FeeAgreementInput

    fx = _fixture()
    body = _editor_body(fx["fee_agreement"])
    body["schedule"] = {**body["schedule"], **bad}
    with pytest.raises(ValidationError) as exc:
        FeeAgreementInput.model_validate(body)
    assert "Gebührenstaffel" in str(exc.value)


def test_preview_validates_with_the_same_rule_and_computes_the_rate():
    from routers.allocation import preview_fee_schedule
    from schemas.allocation import FeeSchedulePreviewRequest

    fx = _fixture()
    body = _editor_body(fx["fee_agreement"])
    ok = preview_fee_schedule(FeeSchedulePreviewRequest(fee_agreement=body, amount_rappen=100_000_000), None)
    # CHF 1'000'000: Staffel 10'000 (> Minimum 5'000.05) + Depot 0.20 % = 2'000 -> 12'000 = 1.20 %.
    assert ok.valid and ok.fee_rappen == 1_200_000 and ok.effective_bps == 120
    assert ok.text == "Bei CHF 1'000'000: Gebühr CHF 12'000 pro Jahr = effektiv 1.20 % p.a. (ohne MWST)."
    small = preview_fee_schedule(FeeSchedulePreviewRequest(fee_agreement=body, amount_rappen=10_000_000), None)
    assert small.fee_rappen == 500_005 + 20_000  # Minimum greift
    body["schedule"] = {**body["schedule"], "tiers": [[100, 50], [50, 40], [None, 30]]}
    bad = preview_fee_schedule(FeeSchedulePreviewRequest(fee_agreement=body, amount_rappen=100_000_000), None)
    assert not bad.valid and bad.reason_code == "FEE_SCHEDULE_INVALID"
    assert bad.message.startswith("Gebührenstaffel, Stufe 2:")  # H-329 N5: Stufe benannt


def test_whole_mode_with_falling_rates_is_disclosed():
    """H-324 P2-7: «ganzes Vermögen» ist an fallenden Stufen nicht stetig."""
    from core.fee_schedule import annual_fee_rappen, whole_mode_drop_limits
    from routers.allocation import preview_fee_schedule
    from schemas.allocation import FeeSchedulePreviewRequest

    whole = dict(SCHED, mode="whole", minimum_fee_rappen=None, flat_fee_rappen=None)
    agreement = fa.normalize_fee_agreement({"schedule": whole, **REST})
    assert whole_mode_drop_limits(whole) == [10_000_000]
    assert annual_fee_rappen(agreement, 10_000_100) < annual_fee_rappen(agreement, 10_000_000)
    assert whole_mode_drop_limits(SCHED) == []  # marginal: stetig
    res = preview_fee_schedule(FeeSchedulePreviewRequest(
        fee_agreement={**REST, "schedule": whole}, amount_rappen=10_000_000), None)
    # H-340: mit beiden effektiven Beträgen (Satz 1.00 % -> 0.60 % auf das ganze Vermögen)
    assert res.warnings == [ct.FEE_SCHEDULE_WHOLE_DROP_TEXT.format(
        limit="CHF 100'000", at="CHF 1'000", above="CHF 600")]


def test_cost_disclosure_names_the_whole_mode_drop():
    from services import cost_disclosure as cd

    whole = dict(SCHED, mode="whole", minimum_fee_rappen=None, flat_fee_rappen=None)
    summary = {"tiers_text": "x", "mode": "whole", "tiers": whole["tiers"], "minimum_fee_rappen": None,
               "flat_fee_rappen": None, "effective_bps": 100, "whole_drop_limits_rappen": [10_000_000]}
    texts = cd._fee_schedule_texts(summary, None, 10_000_000)
    assert texts[-1] == ct.FEE_SCHEDULE_WHOLE_DROP_TEXT.format(limit="CHF 100'000", at="CHF 1'000", above="CHF 600")
    assert len(cd._fee_schedule_texts({**summary, "whole_drop_limits_rappen": []}, None, 1)) == len(texts) - 1


def test_release_gate_counts_a_schedule_as_recorded_fee():
    """H-324 P2-8: Staffel ohne linearen Jahressatz ist keine fehlende Gebühr."""
    from types import SimpleNamespace

    from services.recommendation_release_gate import _client_information_fee_missing as missing
    from tests.test_h213_walkthrough_fixes import _Db

    raw = json.dumps({"schedule": SCHED, "onboarding_fee_bps": 50})
    assert missing(_Db((raw, None)), SimpleNamespace(id="m")) is False
    assert missing(_Db(('{"onboarding_fee_bps": 50}', None)), SimpleNamespace(id="m")) is True


def test_generate_stores_the_named_proxy_on_the_advisory_wealth(session_factory):  # noqa: F811
    """P1-1 (c) im echten Generate: Prognose/MC/Optimierer mit Staffel nie
    «vor Gebühren»; gespeichert der Ersatzsatz auf dem Beratungsvermögen."""
    from models.mandates import Mandate
    from services.portfolio_engine import generate_target_allocation
    from tests.test_optimizer_shadow_mode import _seed_realistic_mandate

    advisor_id, _cid, mandate_id, _aid, _gid = _seed_realistic_mandate(session_factory, suffix="h324")
    with session_factory() as s:
        for policy in s.query(OptimizerPolicy).filter(OptimizerPolicy.is_current == 1).all():
            policy.fee_model_json = _raw()
        s.commit()
        result = generate_target_allocation(s, s.get(Mandate, mandate_id), advisor_id, preferences=None)
        s.commit()
        ta = result["target_allocation"]
        basis = json.loads(ta.effective_constraints_json)["mandate_cost_basis"]
        wealth = int(ta.advisory_wealth_at_generation_rappen)
    assert wealth > 0
    assert basis["status"] == "net_of_mandate_fees"
    from services.portfolio_engine_payload import schedule_effective_bps

    assert basis["fee_schedule"]["basis_rappen"] == wealth
    assert basis["annual_cost_bps"] == schedule_effective_bps(_raw(), wealth)
    assert "Gebühr nach Staffel: effektiver Satz" in basis["note"]


def test_backtest_pdf_names_the_schedule_in_the_cost_notice(sf):  # noqa: F811
    from io import BytesIO

    from pypdf import PdfReader

    from tests.test_w4_2_backtest_relative import BENCH_W
    from routers.pdf_reports import _build_backtest_data
    from services.pdf.base import PDFContext
    from services.pdf.reportlab_renderer import ReportLabRenderer
    from models.mandates import Mandate
    from datetime import date

    mid = _seed_schedule(sf)
    with sf() as s:
        data = _build_backtest_data(s.get(Mandate, mid), s, start_year=None, end_year=None,
                                    benchmark_weights_bps=dict(BENCH_W))
    pdf = ReportLabRenderer().render_backtest(PDFContext(
        mandate_name="Muster", advisor_name="Ärni", report_date=date(2026, 12, 26), base_currency="CHF",
        mandate_type="Anlageberatung", jurisdiction="CH"), data)
    flat = " ".join(" ".join((p.extract_text() or "").split()) for p in PdfReader(BytesIO(pdf)).pages)
    assert "Gebühr nach Staffel, auf dem Startvermögen effektiv 1.30 % p.a." in flat  # Kostenhinweis
    assert flat.count("Gebühr nach Staffel, auf dem Startvermögen effektiv 1.30 % zzgl. MWST") >= 2  # Kopf + Kostentabelle
    assert "(1 − Gebühr(V) / V) − 1" in flat
    assert "Abzug: der Jahressatz auf den Jahresendwert" not in flat


def test_editor_module_is_loaded_before_the_house_policy_mask():
    """P1-1 (d): admin-fee-schedule.js liegt vor admin-house-policy.js (die Maske
    montiert den Editor beim Laden) und ist im Desktop-Paket enthalten."""
    from tests import monolith_source

    html = monolith_source.read_monolith_bundle()
    assert 0 <= html.index(monolith_source.include_tag("admin-fee-schedule.js", "js")) < html.index(
        monolith_source.include_tag("admin-house-policy.js", "js"))
    package = monolith_source.FRONTEND_DIR.parent / "package.json"
    assert "frontend/admin-fee-schedule.js" in package.read_text(encoding="utf-8")
