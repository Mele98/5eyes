"""H-310c End-to-End (echte Generate-Laeufe, isolierte SQLite-DB).

* 6.5: Altlauf ohne gespeicherte Kostenbasis + heute erfasste Gebuehren ->
  beim Lesen dieselben Zahlen wie beim Generieren (brutto), sichtbar
  «Lauf vor Einführung der Kostenbasis berechnet», Replay ``verified``.
* 6.3: mit externem Reservekonto zahlt der SOLL-Pfad im Jahr 1 dieselben
  Mandatskosten wie der Kostenausweis (ganzes Beratungsvermoegen).
* 7.5: Faelle e1 / e3 des Pruefers (Vermoegensziel 470'000 / 490'000, Ziel
  nahe 75 %): in App, Reporting und beiden PDF stammen Erfolgs-Wkt., Status
  und Fehlbetrag aus derselben Auswertung; «knapp» nie mit «CHF 0».
"""
from __future__ import annotations

import io
import json
import sys
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

TESTS_ROOT = Path(__file__).resolve().parent
if str(TESTS_ROOT) not in sys.path:
    sys.path.insert(0, str(TESTS_ROOT))

import test_golden_snapshot_ch_regression as golden  # noqa: E402
from database import Base  # noqa: E402
from models.allocation import OptimizerPolicy, TargetAllocation  # noqa: E402
from models.mandates import Mandate  # noqa: E402
from services.valuation_clock import bound_valuation_date  # noqa: E402

COMPLETE_120 = json.dumps({
    "default_advisory_fee_bps": 80, "management_fee_bps": 0, "custody_fee_bps": 40,
    "platform_fee_bps": 0, "onboarding_fee_bps": 0, "entry_fee_bps": 0,
})


@pytest.fixture()
def session_factory(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'h310c.db'}", connect_args={"check_same_thread": False})
    factory = sessionmaker(autocommit=False, autoflush=False, expire_on_commit=False, bind=engine)
    Base.metadata.create_all(bind=engine)
    try:
        yield factory
    finally:
        Base.metadata.drop_all(bind=engine)
        engine.dispose()


def _set_vat(s, mandate, rate_bps):
    from models.tenant import Tenant

    tenant_id = getattr(mandate, "tenant_id", None) or "main"
    tenant = s.query(Tenant).filter(Tenant.id == tenant_id).first()
    if tenant is None:
        tenant = Tenant(id=tenant_id, display_name=tenant_id, slug=tenant_id,
                        created_at="2026-01-01", updated_at="2026-01-01")
        s.add(tenant)
    tenant.vat_liable, tenant.vat_rate_bps = 1, rate_bps
    s.commit()


def _seed(session_factory, suffix, *, fee=None, vat=None, pension=None, wealth=None, reserve=None):
    from models.wealth import Goal

    advisor_id, _cid, mid, _aid = golden._seed_ch_mandate(session_factory, suffix=suffix, score_x10=50)
    with session_factory() as s:
        for goal in s.query(Goal).filter(Goal.mandate_id == mid).all():
            if goal.goal_type == "Pensionsausgabe" and pension is not None:
                goal.target_amount_rappen = pension * 100
            elif goal.goal_type != "Pensionsausgabe" and reserve is not None:
                amount, years = reserve
                goal.goal_type, goal.goal_family = "Einmalige_Ausgabe", "Cashflow"
                goal.target_amount_rappen, goal.target_wealth_rappen = amount * 100, None
                goal.target_date = f"{golden.AS_OF.year + years}-06-30"
            elif goal.goal_type != "Pensionsausgabe" and wealth is not None:
                goal.target_wealth_rappen = wealth * 100
        for policy in s.query(OptimizerPolicy).all():
            policy.fee_model_json = fee
        s.commit()
        if vat is not None:
            _set_vat(s, s.query(Mandate).filter(Mandate.id == mid).first(), vat)
    return advisor_id, mid


def _generate(session_factory, advisor_id, mid):
    from services.portfolio_engine import generate_target_allocation

    with session_factory() as s:
        mandate = s.query(Mandate).filter(Mandate.id == mid).first()
        generate_target_allocation(s, mandate, advisor_id, preferences=None)
        s.commit()


def _payload(s, mid):
    from routers.pdf_reports import _require_strategy_decision_anchors
    from services.portfolio_engine import build_target_payload_from_allocation

    mandate = s.query(Mandate).filter(Mandate.id == mid).first()
    ta, policy, assessment, cma = _require_strategy_decision_anchors(mandate, s)
    return build_target_payload_from_allocation(db=s, mandate=mandate, allocation=ta, policy=policy, cma=cma,
                                                assessment=assessment, preferences=None)


def _mc_numbers(payload):
    mc = payload["monte_carlo"]
    return {
        "seed": mc.get("seed"),
        "twr": mc.get("target_annualized_return_p50_bps"),
        "p50": mc.get("target_p50_series_rappen"),
        "p10": mc.get("target_p10_series_rappen"),
        "goals": [(g.get("goal_id"), g.get("success_rate_pct")) for g in mc.get("goal_summaries") or []],
    }


def _strip_cost_basis_like_a_legacy_run(s, mid):
    """Gespeicherte Zeile wie vor R-00c: ohne ``mandate_cost_basis``; der
    Context-Hash wird mit derselben Formel wie beim Verifizieren neu gebildet."""
    from services.goal_analysis_snapshot import bound_analysis_result_hash
    from services.portfolio_engine_allocation_integrity import allocation_context_hash_for

    ta = s.query(TargetAllocation).filter(TargetAllocation.mandate_id == mid, TargetAllocation.is_current == 1).one()
    constraints = json.loads(ta.effective_constraints_json)
    assert constraints.pop("mandate_cost_basis")["status"] == "gross_before_mandate_fees"
    from core.evidence import canonical_json

    ta.effective_constraints_json = canonical_json(constraints)
    targets = {b: int(getattr(ta, f"target_{b}_bps")) for b in ("equities", "bonds", "real_estate", "alternatives", "liquidity")}
    ta.allocation_context_hash = allocation_context_hash_for(
        engine_version=str(constraints["engine_version"]), policy_id=ta.policy_id,
        cma_id=ta.capital_market_assumptions_id, assessment_id=ta.based_on_assessment_id,
        input_snapshot_hash=ta.input_snapshot_hash, preferences_json=ta.preferences_json, targets=targets,
        sub_allocations=json.loads(ta.sub_allocations_json), effective_constraints=constraints,
        optimization_seed=getattr(ta, "optimization_seed", None),
        analysis_result_hash=bound_analysis_result_hash(constraints),
    )
    s.commit()


def test_legacy_run_reads_back_its_own_gross_numbers_not_todays_policy(session_factory):
    with bound_valuation_date(golden.AS_OF):
        advisor_id, mid = _seed(session_factory, "h310l", pension=60_000, wealth=450_000)
        _generate(session_factory, advisor_id, mid)
        with session_factory() as s:
            before = _mc_numbers(_payload(s, mid))
            _strip_cost_basis_like_a_legacy_run(s, mid)
            # Heute ist eine Gebuehrenvereinbarung mit MWST erfasst (Fall bn).
            for policy in s.query(OptimizerPolicy).all():
                policy.fee_model_json = COMPLETE_120
            s.commit()
            _set_vat(s, s.query(Mandate).filter(Mandate.id == mid).first(), 810)
            payload = _payload(s, mid)
    cost = payload["monte_carlo"]["cost_basis"]
    assert cost["status"] == "gross_before_mandate_fees"
    assert cost["reason_code"] == "FORECAST_COST_BASIS_NOT_RECORDED"
    assert cost["label"] == "vor Mandatsgebühren (Lauf vor Einführung der Kostenbasis berechnet)"
    assert _mc_numbers(payload) == before  # bitgleich wie beim Generieren
    assert (payload.get("reporting_model_basis_replay") or {}).get("status") == "verified"


def test_reserve_account_pays_the_same_year_one_fee_as_the_cost_disclosure(session_factory, monkeypatch):
    """Fall rv3: Einmalausgabe CHF 300'000 in 0.7 Jahren -> externe Reserve;
    Jahr 1 SOLL = IST = 1.2972 % x CHF 500'000 = CHF 6'486 (vorher CHF 2'628.75)."""
    import services.portfolio_engine_mc_simulation as mc

    calls = []
    original = mc._deduct_annual_fee

    def _first_year(paid_out) -> bool:
        # Hauptpfade sammeln die Jahresbetraege in EINER Liste (Laenge 1 =
        # erstes Jahr); Scope-Pfade (``_scope_year_step``) erhalten je Jahr eine
        # neue Liste -- dort bestimmt das Jahr der Simulationsschleife. Ein
        # spaeteres Jahr eines Scope-Pfads (Vermoegen nach dem Abfluss) kann
        # zufaellig denselben Betrag wie die alte Jahr-1-Basis ergeben.
        import sys

        caller = sys._getframe(2)
        if caller.f_code.co_name != "_scope_year_step":
            return len(paid_out) == 1
        loop = caller.f_back
        return loop is not None and loop.f_locals.get("year_index") == 1

    def spy(values, start, rate, carried=None, year_index=0, paid_out=None):
        result = original(values, start, rate, carried, year_index, paid_out)
        if rate and paid_out is not None and len(paid_out) == 1 and _first_year(paid_out):  # erstes Jahr eines Pfads
            calls.append(paid_out[0])
        return result

    monkeypatch.setattr(mc, "_deduct_annual_fee", spy)
    with bound_valuation_date(golden.AS_OF):
        advisor_id, mid = _seed(session_factory, "h310r", fee=COMPLETE_120, vat=810, reserve=(300_000, 1))
        _generate(session_factory, advisor_id, mid)
        with session_factory() as s:
            payload = _payload(s, mid)
    assert int(payload.get("external_reserve_rappen") or 0) > 0
    # Generieren + Lesen (Bericht-MC, Scope-Pfade, Projektion): Jahr 1 zahlt
    # jeder Pfad CHF 6'486 -- IST und SOLL je 2'500 Bericht-Pfade; die alte
    # SOLL-Basis ohne Reservekonto (CHF 2'628.75) kommt nirgends vor.
    assert 262_875 not in calls
    assert calls.count(648_600) >= 2 * 2_500, calls.count(648_600)


def _pdf_text(raw: bytes) -> str:
    pypdf = pytest.importorskip("pypdf")
    return "\n".join(page.extract_text() or "" for page in pypdf.PdfReader(io.BytesIO(raw)).pages)


@pytest.mark.parametrize("suffix,wealth", [("h310e1", 470_000), ("h310e3", 490_000)])
def test_cases_e1_e3_success_status_and_shortfall_from_one_evaluation(session_factory, suffix, wealth):
    from models.users import User
    from routers.pdf_reports import _build_anlagestrategie_data
    from services.advisory_report import _build_goal_based_investing
    from services.pdf.documents.advisory_report import render_advisory_report_pdf

    with bound_valuation_date(golden.AS_OF):
        advisor_id, mid = _seed(session_factory, suffix, pension=60_000, wealth=wealth)
        _generate(session_factory, advisor_id, mid)
        with session_factory() as s:
            payload = _payload(s, mid)
            mandate = s.query(Mandate).filter(Mandate.id == mid).first()
            report = _build_goal_based_investing(s, mandate)
            strategy = _build_anlagestrategie_data(mandate, s)
            advisory_pdf = _pdf_text(render_advisory_report_pdf(s, mandate, s.query(User).first()))
    app_rows = {g["goal_id"]: g for g in payload["goal_analysis"]}
    report_rows = {g["goal_id"]: g for g in report["goals"]}
    strategy_rows = {g["goal_id"]: g for g in strategy.goal_shortfall}
    assert app_rows and set(app_rows) == set(report_rows) == set(strategy_rows)
    for goal_id, row in app_rows.items():
        assert row["success_probability_source"] == "optimizer"
        entry = row["goal_shortfall"]
        assert entry and entry["evaluation_status"] == "evaluated" and entry["source"] == "optimizer"
        probability, shortfall = float(row["success_probability"]), int(entry["shortfall_p25_rappen"])
        assert (probability >= 0.75) == (shortfall == 0), (row["label"], probability, shortfall)
        # alle Kanaele: derselbe Wert, dieselbe Erfolgs-Wkt.
        for channel in (report_rows[goal_id], strategy_rows[goal_id]):
            assert channel["goal_shortfall"]["shortfall_p25_rappen"] == shortfall
        assert report_rows[goal_id]["probability_bps"] == int(round(probability * 10000))
        assert report_rows[goal_id]["status"] == row["status"]
    flat = " ".join(advisory_pdf.split())
    assert "(P25): CHF 0." not in flat and "(P25): CHF 0 " not in flat
