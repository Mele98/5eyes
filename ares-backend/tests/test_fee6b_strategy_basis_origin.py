"""fee6b (Koordinator 29.12., Folge H-353 Befund 1 / C-H340-05): die
gespeicherte Strategie-Kostenbasis (``mandate_cost_basis`` der Soll-Allokation)
traegt in Prognose und Backtest DIESELBE Herkunft.

* Mandat nur, wenn die Basis belegbar auf einem Gebuehrenvereinbarungs-
  Datensatz DIESES Mandats beruht (Kennung, Mandats-ID, Pruefwert der
  kanonischen Vereinbarung am Datensatz selbst geprueft);
* beruht sie nur auf der Policy-Fassung der Strategie: «Firmenvorgabe»;
* fehlt der Beleg: «Herkunft nicht dokumentiert».

Die Entscheidung trifft ``core.fee_agreement.strategy_cost_basis_origin``;
Prognose (``build_target_payload_from_allocation``) und Backtest
(``run_strategy_backtest`` ueber ``resolve_fee_terms``) lesen beide dort
(``services.portfolio_engine_payload.strategy_basis_origin_for``).

Echter Generate-Lauf (isolierte SQLite-DB, Golden-Mandat CH); der Beleg wird
beim Speichern der Basis gesetzt (Schreibstelle umhuellt), damit Kontext-Hash
und Siegel echt bleiben.
"""
from __future__ import annotations

import json
import sys
import uuid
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
from models.review import RecommendationRun  # noqa: E402
from services.valuation_clock import bound_valuation_date  # noqa: E402
from test_h292_bt01_backtest_fx import DE, _annual  # noqa: E402
from tests.pk33_support import add_agreement, mandate_evidence  # noqa: E402

from core.customer_terms import fee_origin as backtest_fee_origin  # noqa: E402
from core.fee_agreement import (  # noqa: E402
    FEE_ORIGIN_AGREED_MANDATE,
    FEE_ORIGIN_FIRM_POLICY,
    FEE_ORIGIN_NONE,
    FEE_ORIGIN_UNDOCUMENTED,
    RUN_FEE_SOURCE_MANDATE,
    STRATEGY_BASIS_RECORD_RUN,
    forecast_cost_basis,
    forecast_cost_fields,
    run_fee_origin_evidence,
    strategy_cost_basis_origin,
)

FEES = json.dumps({"default_advisory_fee_bps": 80, "management_fee_bps": 0, "custody_fee_bps": 40,
                   "platform_fee_bps": 0, "onboarding_fee_bps": 0, "entry_fee_bps": 0})
# Kundentext je Herkunft: Kopf der Prognose (beim Ergebnis) und Kopf des Backtests.
PROGNOSE_HEAD = {
    FEE_ORIGIN_AGREED_MANDATE: "nach Mandatsgebühren gemäss Vereinbarung (Mandat) 1.20 % p.a.",
    FEE_ORIGIN_FIRM_POLICY: "nach Mandatsgebühren gemäss Firmenvorgabe 1.20 % p.a.",
    FEE_ORIGIN_UNDOCUMENTED: "nach Mandatsgebühren (Herkunft nicht dokumentiert) 1.20 % p.a.",
}
BACKTEST_PHRASE = {
    FEE_ORIGIN_AGREED_MANDATE: "nach Gebühren gemäss Vereinbarung",
    FEE_ORIGIN_FIRM_POLICY: "nach Gebühren gemäss Firmenvorgabe",
    FEE_ORIGIN_UNDOCUMENTED: "nach Gebühren, Herkunft nicht dokumentiert",
}


@pytest.fixture()
def session_factory(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'fee6b.db'}", connect_args={"check_same_thread": False})
    factory = sessionmaker(autocommit=False, autoflush=False, expire_on_commit=False, bind=engine)
    Base.metadata.create_all(bind=engine)
    try:
        yield factory
    finally:
        Base.metadata.drop_all(bind=engine)
        engine.dispose()


def _channels(session_factory, monkeypatch, suffix, *, evidence=None, sha=None, own_run=True):
    """Generate mit Beleg ``evidence`` (Beleg auf einen Empfehlungslauf: 'own'
    = Lauf dieses Mandats, 'foreign' = Lauf eines anderen Mandats) bzw.
    abweichendem Pruefwert ``sha``; danach Prognose (Neuaufbau aus der
    gespeicherten Basis) und Backtest desselben Mandats."""
    import services.portfolio_engine as engine
    from routers.pdf_reports import _require_strategy_decision_anchors
    from services.backtest_strategy import run_strategy_backtest
    from services.portfolio_engine import build_target_payload_from_allocation, generate_target_allocation

    with bound_valuation_date(golden.AS_OF):
        advisor_id, _cid, mid, _aid = golden._seed_ch_mandate(session_factory, suffix=suffix, score_x10=50)
        other = golden._seed_ch_mandate(session_factory, suffix=suffix + "x", score_x10=50)[2]
        for y in range(2016, 2024):
            _annual(session_factory, y, {de: 300 + 50 * i for i, de in enumerate(DE)}, currency="CHF")
        run_id = str(uuid.uuid4())
        with session_factory() as s:
            for policy in s.query(OptimizerPolicy).all():
                policy.fee_model_json = FEES
            owner = mid if evidence == "own" else other
            m = s.get(Mandate, owner)
            policy_id = s.query(OptimizerPolicy).first().id
            # Abgeloester Lauf (nicht aufloesbar: der Backtest rechnet ueber die
            # gespeicherte Basis der Strategie, nicht ueber einen Lauf).
            s.add(RecommendationRun(id=run_id, mandate_id=owner, client_id=m.client_id,
                                    target_allocation_id="frueher", policy_id=policy_id, run_type="t",
                                    fee_assumptions_json=FEES, result_status="Superseded",
                                    # fee6d / PK-33: der Lauf ist ein Vereinbarungsdatensatz seines
                                    # Mandats (Beleg auf die freigegebene Fassung dieses Mandats)
                                    fee_origin_json=mandate_evidence(add_agreement(s, owner, FEES)),
                                    created_by=advisor_id, created_at="2026-01-01", updated_at="2026-01-01"))
            s.commit()
        write = engine.mandate_forecast_cost_basis  # PK-33: die eine Schreibstelle der Kostenbasis

        def with_evidence(*args, **kwargs):
            basis = write(*args, **kwargs)
            if evidence is not None:
                basis["agreement_record"] = {"kind": STRATEGY_BASIS_RECORD_RUN, "id": run_id, "mandate_id": mid}
            if sha is not None:
                basis["fee_agreement_sha256"] = sha
            return basis

        monkeypatch.setattr(engine, "mandate_forecast_cost_basis", with_evidence)
        with session_factory() as s:
            mandate = s.get(Mandate, mid)
            generate_target_allocation(s, mandate, advisor_id, preferences=None)
            s.commit()
        monkeypatch.setattr(engine, "mandate_forecast_cost_basis", write)
        with session_factory() as s:
            mandate = s.get(Mandate, mid)
            ta, policy, assessment, cma = _require_strategy_decision_anchors(mandate, s)
            assert s.query(RecommendationRun).filter(
                RecommendationRun.target_allocation_id == ta.id).count() == 0  # kein Lauf zur Strategie
            payload = build_target_payload_from_allocation(
                db=s, mandate=mandate, allocation=ta, policy=policy, cma=cma, assessment=assessment, preferences=None,
            )
            backtest = run_strategy_backtest(s, mandate)
    prognose_basis = dict(payload["monte_carlo"]["cost_basis"])
    from core.goal_metric_contract import goal_shortfall_note

    # Fehlbetrags-Notiz (eingefrorener Snapshot) folgt derselben Herkunft.
    prognose_basis["_shortfall_note"] = goal_shortfall_note(g.get("goal_shortfall") for g in payload["goal_analysis"])
    return prognose_basis, backtest


def _assert_same_origin(prognose_basis, backtest, origin):
    assert prognose_basis["status"] == "net_of_mandate_fees"
    assert prognose_basis["fee_origin"] == origin
    assert backtest["fee_basis"] == "fee_agreement"
    assert backtest_fee_origin(backtest["fee_basis"], backtest["fee_source"]) == origin
    label = forecast_cost_fields(prognose_basis)["cost_basis_label"]
    assert label.startswith(PROGNOSE_HEAD[origin]), label
    note = prognose_basis["_shortfall_note"]
    assert note and f"Kostenbasis: {PROGNOSE_HEAD[origin]}" in note, note
    costs = next(n["text"] for n in backtest["required_notices"] if n["key"] == "costs")
    assert BACKTEST_PHRASE[origin] in costs, costs
    for other_origin in set(PROGNOSE_HEAD) - {origin}:  # kein zweites Etikett in einem Kanal
        assert PROGNOSE_HEAD[other_origin] not in label and PROGNOSE_HEAD[other_origin] not in note
        assert BACKTEST_PHRASE[other_origin] not in costs


def test_mandate_evidence_on_this_mandates_record_is_mandate_in_both(session_factory, monkeypatch):
    prognose, backtest = _channels(session_factory, monkeypatch, "fee6b_m", evidence="own")
    _assert_same_origin(prognose, backtest, FEE_ORIGIN_AGREED_MANDATE)
    assert backtest["fee_source"] == "strategy_cost_basis_mandate_agreement"


def test_basis_resting_only_on_the_policy_is_firm_in_both(session_factory, monkeypatch):
    prognose, backtest = _channels(session_factory, monkeypatch, "fee6b_f")
    _assert_same_origin(prognose, backtest, FEE_ORIGIN_FIRM_POLICY)
    assert backtest["fee_source"] == "strategy_cost_basis"


def test_evidence_on_another_mandates_record_is_not_mandate(session_factory, monkeypatch):
    # Beleg zeigt auf einen Lauf eines ANDEREN Mandats: nie «Mandat»; die
    # Policy-Fassung traegt den Pruefwert -> Firmenvorgabe, in beiden Kanaelen.
    prognose, backtest = _channels(session_factory, monkeypatch, "fee6b_o", evidence="foreign")
    _assert_same_origin(prognose, backtest, FEE_ORIGIN_FIRM_POLICY)


def test_basis_without_matching_evidence_is_undocumented_in_both(session_factory, monkeypatch):
    prognose, backtest = _channels(session_factory, monkeypatch, "fee6b_u", evidence="own", sha="0" * 64)
    _assert_same_origin(prognose, backtest, FEE_ORIGIN_UNDOCUMENTED)
    assert backtest["fee_source"] == "strategy_cost_basis_origin_undocumented"


def test_decision_checks_the_record_itself():
    """Reine Entscheidung: Beleg ist Vorbedingung (Mandats-ID, Kennung,
    Pruefwert am Datensatz), keine Rangfolge."""
    basis = forecast_cost_basis(FEES)
    sha = basis["fee_agreement_sha256"]
    ref = {"kind": STRATEGY_BASIS_RECORD_RUN, "id": "r1", "mandate_id": "m1"}
    rec = {"kind": STRATEGY_BASIS_RECORD_RUN, "id": "r1", "mandate_id": "m1", "fee_model_json": FEES,
           "origin": FEE_ORIGIN_AGREED_MANDATE}
    other_fees = FEES.replace('"custody_fee_bps": 40', '"custody_fee_bps": 41')
    decide = strategy_cost_basis_origin
    cases = [
        (dict(basis, agreement_record=ref), dict(mandate_id="m1", mandate_record=rec), FEE_ORIGIN_AGREED_MANDATE),
        (dict(basis, agreement_record=ref), dict(mandate_id="m2", mandate_record=rec), FEE_ORIGIN_UNDOCUMENTED),
        (dict(basis, agreement_record=ref), dict(mandate_id="m1", mandate_record=dict(rec, mandate_id="m2")),
         FEE_ORIGIN_UNDOCUMENTED),
        (dict(basis, agreement_record=ref), dict(mandate_id="m1", mandate_record=dict(rec, id="r2")),
         FEE_ORIGIN_UNDOCUMENTED),
        (dict(basis, agreement_record=ref), dict(mandate_id="m1", mandate_record=dict(rec, fee_model_json=other_fees)),
         FEE_ORIGIN_UNDOCUMENTED),
        (dict(basis, agreement_record=ref), dict(mandate_id="m1"), FEE_ORIGIN_UNDOCUMENTED),  # Datensatz fehlt
        # fee6d: ein Lauf ist nur mit eigener Mandatsherkunft ein Vereinbarungsdatensatz.
        (dict(basis, agreement_record=ref), dict(mandate_id="m1", mandate_record=dict(rec, origin=FEE_ORIGIN_FIRM_POLICY)),
         FEE_ORIGIN_UNDOCUMENTED),
        (dict(basis, agreement_record=ref), dict(mandate_id="m1", mandate_record=dict(rec, fee_model_json=other_fees),
                                                policy_fee_model_json=FEES), FEE_ORIGIN_FIRM_POLICY),
        (basis, dict(mandate_id="m1", policy_fee_model_json=FEES), FEE_ORIGIN_FIRM_POLICY),
        (basis, dict(mandate_id="m1", policy_fee_model_json=other_fees), FEE_ORIGIN_UNDOCUMENTED),
        (basis, dict(mandate_id="m1", policy_fee_model_json=None), FEE_ORIGIN_UNDOCUMENTED),
        ({k: v for k, v in basis.items() if k != "fee_agreement_sha256"},
         dict(mandate_id="m1", mandate_record=rec, policy_fee_model_json=FEES), FEE_ORIGIN_UNDOCUMENTED),
        (dict(basis, fee_origin=FEE_ORIGIN_AGREED_MANDATE), dict(mandate_id="m1"), FEE_ORIGIN_UNDOCUMENTED),
        (forecast_cost_basis(None), dict(mandate_id="m1", policy_fee_model_json=FEES), FEE_ORIGIN_NONE),
    ]
    for i, (b, kw, expected) in enumerate(cases):
        assert decide(b, **kw) == expected, (i, expected)
    assert sha  # Pruefwert vorhanden
