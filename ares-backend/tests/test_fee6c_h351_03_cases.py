"""fee6c (Codex C-H351-03, Koordinator 29.12.): «gemäss Vereinbarung» nur bei
einem gebundenen Mandatsbeleg; Firmenvorgabe und «Herkunft nicht
dokumentiert» getrennt -- je Fall ein eigener Test:

1. 0-%-Gebühr, 2. Staffel, 3. Altbericht ohne gespeicherte Herkunft,
4. API, 5. App, 6. Reporting (React, ``frontend/reporting``).

Jeder Test prueft alle drei Herkunftsarten (Mandat = Positivkontrolle). Die
Herkunft entscheidet ``core.fee_agreement`` (``with_fee_origin`` /
``strategy_cost_basis_origin``); die Kanaele lesen sie nur.
"""
from __future__ import annotations

import json
import re
import uuid
from pathlib import Path

import pytest

import core.customer_terms as ct
import core.fee_agreement as fa
import services.portfolio_engine as pe
from models.allocation import OptimizerPolicy, TargetAllocation
from models.mandates import Mandate
from models.review import RecommendationRun
from tests.pk33_support import add_agreement, mandate_evidence
from tests.test_backtest_projection_gate import _BENCHMARK_QS, _seed_annual_returns
from tests.test_h292_bt01_backtest_fx import _run, sf  # noqa: F401
from tests.test_h318a_backtest_fee_basis import _pdf_data
from tests.test_h324_fee_schedule_paths import _raw, _seed_schedule
from tests.test_sim_horizon_from_risk_profile_backend import (  # noqa: F401
    _generate,
    _seed_mandate,
    advisor_user,
    auth_client,
    session_factory,
)

AGREED, FIRM, UNDOC = fa.FEE_ORIGIN_AGREED_MANDATE, fa.FEE_ORIGIN_FIRM_POLICY, fa.FEE_ORIGIN_UNDOCUMENTED
CLAIM, FIRM_TEXT, UNDOC_TEXT = "gemäss Vereinbarung", "Firmenvorgabe", "Herkunft nicht dokumentiert"
LEAD = {AGREED: " gemäss Vereinbarung", FIRM: " gemäss Firmenvorgabe", UNDOC: ", Herkunft nicht dokumentiert"}
# fee_source je Herkunft (Backtest); unbekannte Quellen gelten nie als Mandat oder Firma.
SOURCES = {
    AGREED: ("mandate_recommendation_run", "strategy_cost_basis_mandate_agreement"),
    FIRM: ("firm_current_policy", "strategy_cost_basis"),
    UNDOC: (None, "", "unbekannte_quelle", "strategy_cost_basis_origin_undocumented"),
}
FORECAST_HEAD = {AGREED: "nach Mandatsgebühren gemäss Vereinbarung (Mandat)",
                 FIRM: "nach Mandatsgebühren gemäss Firmenvorgabe",
                 UNDOC: "nach Mandatsgebühren (Herkunft nicht dokumentiert)"}
FEES = json.dumps({"default_advisory_fee_bps": 80, "management_fee_bps": 0, "custody_fee_bps": 40,
                   "platform_fee_bps": 0, "onboarding_fee_bps": 0, "entry_fee_bps": 0})
ZERO = json.dumps({"default_advisory_fee_bps": 0, "management_fee_bps": 0, "custody_fee_bps": 0,
                   "platform_fee_bps": 0, "onboarding_fee_bps": 0, "entry_fee_bps": 0})
REPORTING = Path(__file__).resolve().parents[2] / "ares-desktop" / "frontend" / "reporting" / "src"


def _only(text: str, origin: str, where: str) -> None:
    """Genau eine Herkunft im Text; Firma und unbekannt nie vermischt."""
    assert (CLAIM in text) is (origin == AGREED), (where, origin, text)
    assert (FIRM_TEXT in text) is (origin == FIRM), (where, origin, text)
    assert (UNDOC_TEXT in text) is (origin == UNDOC), (where, origin, text)


def _costs(notices) -> str:
    return next(n["text"] for n in notices if n["key"] == "costs")


def _decided(basis, origin):
    """Gelesene Prognose-Basis mit der belegten Herkunft (wie der Neuaufbau)."""
    return fa.with_strategy_basis_origin(basis, origin)


# --- 1. 0-%-Gebuehr -----------------------------------------------------------
def test_zero_fee_keeps_mandate_firm_and_unknown_apart():
    from services.pdf.documents.backtest import _head_cost_text

    zero = {"fee_components": [], "fee_deduction": {"strategy": {"annual_bps": 0, "vat_status": "not_liable",
                                                                 "effective_annual_bps": 0}}}
    for origin, sources in SOURCES.items():
        for src in sources:
            short = ct.strategy_basis_short(0, "fee_agreement", src)
            assert short == "nach Gebühren" + LEAD[origin], (src, short)
            costs = _costs(ct.required_notices(currency="CHF", resolution_used="annual", fee_basis="fee_agreement",
                                               fee_source=src))
            assert costs.startswith(f"Wertentwicklung {short} (0.00 % p.a.)"), (src, costs)
            _only(costs.split(";")[0], origin, f"Hinweis 0 % {src}")
            head = _head_cost_text(_pdf_data(strategy_fee_bps=0, fee_source=src, **zero))
            assert ("Strategie 0.00 % p.a." + LEAD[origin]) in head, (src, head)
            _only(head, origin, f"PDF-Kopf 0 % {src}")
    # Prognose mit Nullsatz: dieselbe Entscheidung am Datensatz.
    basis = fa.forecast_cost_basis(ZERO, None)
    assert basis["status"] == fa.FORECAST_COST_NET and basis["annual_cost_bps"] == 0
    ref = {"kind": fa.STRATEGY_BASIS_RECORD_RUN, "id": "r1", "mandate_id": "m1"}
    run = {**ref, "fee_model_json": ZERO, "origin": AGREED}
    decided = {
        AGREED: fa.strategy_cost_basis_origin({**basis, "agreement_record": ref}, mandate_id="m1", mandate_record=run),
        FIRM: fa.strategy_cost_basis_origin(basis, mandate_id="m1", policy_fee_model_json=ZERO),
        UNDOC: fa.strategy_cost_basis_origin(basis, mandate_id="m1", policy_fee_model_json=FEES),
    }
    for origin, got in decided.items():
        assert got == origin
        label = fa.forecast_cost_fields(_decided(basis, got))["cost_basis_label"]
        assert label == f"{FORECAST_HEAD[origin]} 0.00 % p.a. ohne MWST", label
        _only(label, origin, "Prognose 0 %")


# --- 2. Staffel ---------------------------------------------------------------
def _superseded_run(SF, mid, fee_json) -> str:
    run_id = str(uuid.uuid4())
    with SF() as s:
        m = s.get(Mandate, mid)
        ta = s.query(TargetAllocation).filter(TargetAllocation.mandate_id == mid).one()
        s.add(RecommendationRun(id=run_id, mandate_id=mid, client_id=m.client_id, target_allocation_id="frueher",
                                policy_id=ta.policy_id, run_type="t", fee_assumptions_json=fee_json,
                                fee_origin_json=mandate_evidence(add_agreement(s, mid, fee_json)),  # PK-33
                                result_status="Superseded", created_by=ta.set_by, created_at="2026-01-01",
                                updated_at="2026-01-01"))
        s.commit()
    return run_id


def _set_stored_basis(SF, mid, basis) -> None:
    with SF() as s:
        ta = s.query(TargetAllocation).filter(TargetAllocation.mandate_id == mid).one()
        ctx = json.loads(ta.effective_constraints_json or "{}")
        ctx["mandate_cost_basis"] = basis
        ta.effective_constraints_json = json.dumps(ctx)
        s.commit()


def test_fee_schedule_keeps_mandate_firm_and_unknown_apart(sf):  # noqa: F811
    from services.pdf.documents.backtest import _head_cost_text
    from services.portfolio_engine_payload import forecast_cost_basis_for_wealth

    basis = forecast_cost_basis_for_wealth(_raw(), {"liable": True, "rate_bps": 810}, FIRM,
                                           basis_rappen=10_000_000, basis_currency="CHF")
    assert basis["status"] == fa.FORECAST_COST_NET and "fee_schedule" in basis
    # Backtest mit Staffel: Firma (Policy-Fassung traegt den Pruefwert) ...
    own_mid = _seed_schedule(sf, stored_basis=basis)
    firm = _run(sf, own_mid)
    # ... und Mandat (Beleg auf einen Lauf dieses Mandats mit derselben Staffel).
    run_id = _superseded_run(sf, own_mid, _raw())
    _set_stored_basis(sf, own_mid, {**basis, "agreement_record": {
        "kind": fa.STRATEGY_BASIS_RECORD_RUN, "id": run_id, "mandate_id": own_mid}})
    own = _run(sf, own_mid)
    for origin, res in ((FIRM, firm), (AGREED, own)):
        assert res["fee_schedule"] and res["fee_basis"] == "fee_agreement", origin
        assert ct.fee_origin(res["fee_basis"], res["fee_source"]) == origin
        costs = _costs(res["required_notices"])
        assert costs.startswith("Wertentwicklung nach Gebühren" + LEAD[origin]), costs
        _only(costs.split(";")[0], origin, "Backtest Staffel")
    # PDF-Kopf mit Staffel je Herkunft (auch Altergebnis ohne Quelle).
    for origin, sources in SOURCES.items():
        for src in sources:
            head = _head_cost_text(_pdf_data(fee_schedule=firm["fee_schedule"], fee_source=src))
            assert "Strategie – " in head and LEAD[origin].strip(", ") in head, (src, head)
            _only(head, origin, f"PDF-Kopf Staffel {src}")
    # Prognose mit Staffel: Kopf je belegter Herkunft.
    for origin in (AGREED, FIRM, UNDOC):
        label = fa.forecast_cost_fields(_decided(basis, origin))["cost_basis_label"]
        assert label.startswith(FORECAST_HEAD[origin] + ", "), label
        _only(label, origin, "Prognose Staffel")


# --- 3. Altbericht ohne gespeicherte Herkunft ----------------------------------
def test_legacy_report_without_stored_origin_is_never_mandate_or_firm():
    from core.goal_metric_contract import goal_shortfall_cost_text
    from services.backtest_strategy import required_notices_for_result
    from services.pdf.documents.backtest import _head_cost_text

    # Backtest-Ergebnis vor fee6 (kein fee_source): API, App-Legende und PDF.
    legacy = {"fee_basis": "fee_agreement", "fee_source": None, "strategy_fee_bps": 120, "benchmark_fee_bps": 0,
              "fee_components": [{"key": "default_advisory_fee_bps", "label": "Beratung", "bps": 120}]}
    assert ct.series_cost_basis(legacy)["soll"] == "nach Gebühren" + LEAD[UNDOC]
    costs = _costs(required_notices_for_result(legacy, currency="CHF"))
    _only(costs, UNDOC, "Alt-Ergebnis Hinweis")
    _only(_head_cost_text(_pdf_data(fee_source=None)), UNDOC, "Alt-Ergebnis PDF")
    # Prognose-Etikett vor H-340 (Kopf ohne Klammer, keine Herkunft) und Fehlbetrag.
    old = fa.forecast_cost_basis(FEES, None, FIRM)
    frozen = {k: v for k, v in old.items() if k != "fee_origin"}
    frozen["label"] = old["label"].replace(FORECAST_HEAD[FIRM], "nach Mandatsgebühren gemäss Vereinbarung")
    _only(fa.forecast_cost_fields(frozen)["cost_basis_label"], UNDOC, "Alt-Prognose")
    _only(goal_shortfall_cost_text({"cost_basis_label": frozen["label"]}), UNDOC, "Alt-Fehlbetrag")
    # Strategie vor fee6b: fest «Mandat» gespeichert, ohne Beleg. Beim Lesen
    # zaehlt nur der Datensatz -- Policy traegt den Pruefwert -> Firma, sonst unbekannt.
    pre = fa.forecast_cost_basis(FEES, None, AGREED)
    assert pre["fee_origin"] == AGREED and CLAIM in pre["label"]
    for policy_json, origin in ((FEES, FIRM), (ZERO, UNDOC), (None, UNDOC)):
        got = fa.strategy_cost_basis_origin(pre, mandate_id="m1", policy_fee_model_json=policy_json)
        assert got == origin
        _only(fa.forecast_cost_fields(_decided(pre, got))["cost_basis_label"], origin, "Altbestand Strategie")


# --- 4.-6. API, App, Reporting aus einem echten Lauf ---------------------------
def _http_case(SF, client, advisor, monkeypatch, origin) -> tuple[str, dict]:
    """HTTP-Generate (Policy mit Gebuehren), Beleg je Herkunft beim Speichern
    der Basis: Mandat = Lauf dieses Mandats, unbekannt = Pruefwert ohne Datensatz."""
    mid = _seed_mandate(SF, advisor.id)
    _seed_annual_returns(SF)
    run_id = str(uuid.uuid4())
    with SF() as s:
        for policy in s.query(OptimizerPolicy).all():
            policy.fee_model_json = FEES
        m = s.get(Mandate, mid)
        s.add(RecommendationRun(id=run_id, mandate_id=mid, client_id=m.client_id, target_allocation_id="frueher",
                                policy_id=s.query(OptimizerPolicy).first().id, run_type="t",
                                fee_assumptions_json=FEES, result_status="Superseded", created_by=advisor.id,
                                # PK-33: Beleg auf eine freigegebene Fassung nur im Mandatsfall
                                # (eine geltende Fassung rechnet sonst selbst als Mandat)
                                fee_origin_json=mandate_evidence(add_agreement(s, mid, FEES)) if origin == AGREED
                                else None,
                                created_at="2026-01-01", updated_at="2026-01-01"))
        s.commit()
    write = pe.mandate_forecast_cost_basis  # PK-33: die eine Schreibstelle der Kostenbasis

    def with_evidence(*args, **kwargs):
        basis = write(*args, **kwargs)
        if origin == AGREED:
            basis["agreement_record"] = {"kind": fa.STRATEGY_BASIS_RECORD_RUN, "id": run_id, "mandate_id": mid}
        if origin == UNDOC:
            basis["fee_agreement_sha256"] = "0" * 64
        return basis

    monkeypatch.setattr(pe, "mandate_forecast_cost_basis", with_evidence)
    _generate(client, mid, {"stressMultiplier": "1.0"})
    monkeypatch.setattr(pe, "mandate_forecast_cost_basis", write)
    resp = client.get(f"/mandates/{mid}/backtest/strategy?{_BENCHMARK_QS}")
    assert resp.status_code == 200, resp.text
    return mid, resp.json()


@pytest.mark.timeout(300)
def test_api_keeps_mandate_firm_and_unknown_apart(session_factory, advisor_user, auth_client, monkeypatch):  # noqa: F811
    for origin in (AGREED, FIRM, UNDOC):
        _mid, body = _http_case(session_factory, auth_client, advisor_user, monkeypatch, origin)
        assert ct.fee_origin(body["fee_basis"], body["fee_source"]) == origin, body["fee_source"]
        assert body["series_cost_basis"]["soll"] == "nach Gebühren" + LEAD[origin]
        _only(_costs(body["required_notices"]).split(";")[0], origin, "API Hinweis")
        _only(body["series_cost_basis"]["soll"], origin, "API Kurzlabel")


@pytest.mark.timeout(300)
def test_app_keeps_mandate_firm_and_unknown_apart(session_factory, advisor_user, auth_client, monkeypatch):  # noqa: F811
    from tests.test_fee6_fee_origin_channels import _app_legend

    for origin in (AGREED, FIRM, UNDOC):
        _mid, body = _http_case(session_factory, auth_client, advisor_user, monkeypatch, origin)
        legend = _app_legend(body["series_cost_basis"])  # App (Desktop) rendert die API-Antwort
        assert legend[0] == f"SOLL (Rebalancing, nach Gebühren{LEAD[origin]})", legend
        _only(" ".join(legend), origin, "App Legende")


@pytest.mark.timeout(300)
def test_reporting_keeps_mandate_firm_and_unknown_apart(session_factory, advisor_user, auth_client, monkeypatch):  # noqa: F811
    for origin in (AGREED, FIRM, UNDOC):
        mid, _body = _http_case(session_factory, auth_client, advisor_user, monkeypatch, origin)
        resp = auth_client.get(f"/mandates/{mid}/advisory-report")  # Quelle von frontend/reporting (Goals.tsx)
        assert resp.status_code == 200, resp.text
        mc = resp.json()["goal_based_investing"]["monte_carlo_paths"]
        assert mc["cost_basis_label"].startswith(f"{FORECAST_HEAD[origin]} 1.20 % p.a."), mc["cost_basis_label"]
        for key in ("cost_basis_label", "cost_disclosure"):
            _only(str(mc[key]), origin, f"Reporting {key}")
    # Der React-Kanal zeigt die Kostenbasis nur woertlich vom Server
    # (``mc.cost_disclosure``) und behauptet selbst keine Herkunft.
    goals = (REPORTING / "pages" / "Goals.tsx").read_text(encoding="utf-8")
    assert "{mc.cost_disclosure}" in goals
    for path in REPORTING.rglob("*.ts*"):
        if ".test." in path.name or "generated" in path.parts:
            continue
        text = path.read_text(encoding="utf-8")
        for literal in re.findall(r"'[^'\n]*'|\"[^\"\n]*\"|`[^`]*`", text):
            assert CLAIM not in literal and FIRM_TEXT not in literal and UNDOC_TEXT not in literal, (path, literal)
