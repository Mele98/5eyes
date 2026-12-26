"""H-316 §5.4 (Mutation 8): der A/B-Vergleich rechnet jede Seite mit der
EIGENEN Gebuehrenvereinbarung ihrer Policy (nicht beide mit der aktuellen)."""
from __future__ import annotations

import json

from models.allocation import OptimizerPolicy
from models.mandates import Mandate
from services.backtest_ab import run_ab_backtest
from tests.stress_fx_helpers import seed_flat_stress_fx
from tests.test_backtest_ab import (  # noqa: F401
    _create_alt_policy,
    _default_policy_id,
    _seed_mandate_with_assessment,
    session_factory,
)

_MODEL = {"management_fee_bps": 0, "custody_fee_bps": 0, "platform_fee_bps": 0,
          "onboarding_fee_bps": 0, "entry_fee_bps": 0}


def test_ab_service_uses_each_policys_own_fee(session_factory):  # noqa: F811
    _advisor, mid = _seed_mandate_with_assessment(session_factory)
    pa = _default_policy_id(session_factory)
    with session_factory() as s:
        base = s.query(OptimizerPolicy).filter(OptimizerPolicy.id == pa).first()
    pb = _create_alt_policy(session_factory, base, weight_shift_bps=1000)
    with session_factory() as s:
        s.get(OptimizerPolicy, pa).fee_model_json = json.dumps(dict(_MODEL, default_advisory_fee_bps=120))
        s.get(OptimizerPolicy, pb).fee_model_json = json.dumps(dict(_MODEL, default_advisory_fee_bps=95))
        s.commit()
        seed_flat_stress_fx(s)
        result = run_ab_backtest(s, s.get(Mandate, mid), pa, pb)
    a, b = result["policy_a"], result["policy_b"]
    assert "1.20 %" in a["fee_text"] and "0.95 %" in b["fee_text"]
    # Firma ohne MWST-Pflicht: Abzug = Satz (Rundung halb auf gerade, ganzzahlig exakt).
    assert a["expected_return_bps"] - a["expected_return_net_bps"] == 120
    assert b["expected_return_bps"] - b["expected_return_net_bps"] == 95
    assert result["fee_equivalence"]["equivalent"] is True
    assert result["expected_return_net_delta_bps"] == b["expected_return_net_bps"] - a["expected_return_net_bps"]
