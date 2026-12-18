"""H-215 C-H215-960-03: typisierte Enginefehler behalten auf jedem Kundenpfad ihren
Reason-Code (``detail.reason_code``), nie Freitext.

Gegenprobe je Route aus dem Urteil: der Payload-Builder (bzw. ``snapshot_handoff``)
wirft synthetisch ``ReferenceDataPackageMissing``; erwartet ist 409 mit
``detail.reason_code == REFERENCE_DATA_PACKAGE_MISSING``. Die AST-Wache
``test_h215_typed_refusal_cause_guard.py`` verhindert neue Stellen ohne ``from exc``.
Alle Namen sind TESTWERTE.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

BACKEND_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND_ROOT / "tests"))

import test_h214_universe_readiness as base  # noqa: E402
from core.risk_parameter_set import ReferenceDataPackageMissing  # noqa: E402

session_factory = base.session_factory  # fixture re-export
client = base.client  # fixture re-export
CODE = "REFERENCE_DATA_PACKAGE_MISSING"


def _refuse(*args, **kwargs):
    raise ReferenceDataPackageMissing("Es fehlen freigegebene Referenzdaten (Test).")


@pytest.fixture()
def mandate_with_run(session_factory, client):
    m, _ = base._ready_mandate_with_strategy(session_factory, client)
    base.fu._as(m["advisor_id"], "advisor", base.TENANT)
    run = client.post(f"/mandates/{m['mandate_id']}/recommendations/generate", json={"preferences": {}})
    assert run.status_code == 200, run.text[:300]
    return m, run.json()["run"]["id"]


def _typed(response):
    detail = response.json().get("detail")
    return detail.get("reason_code") if isinstance(detail, dict) else None


@pytest.mark.parametrize("path", ["current", "run"])
def test_recommendation_payload_routes_keep_the_engine_reason_code(client, mandate_with_run, monkeypatch, path):
    import routers.review as review

    m, run_id = mandate_with_run
    monkeypatch.setattr(review, "build_recommendation_payload_from_run", _refuse)
    url = (f"/mandates/{m['mandate_id']}/recommendations/current/payload" if path == "current"
           else f"/mandates/{m['mandate_id']}/recommendations/{run_id}/payload")
    r = client.get(url)
    assert r.status_code == 409 and _typed(r) == CODE, r.text[:300]


def _open_handoff_gates(monkeypatch):
    import routers.portfolio_handoff as handoff
    import services.portfolio_data_release_gate as data_gate

    for name in ("assert_risk_signoff_release_eligible", "assert_recommendation_release_eligible",
                 "assert_preference_release_ready", "assert_retrocession_release_eligible",
                 "assert_client_onboarding_release_eligible", "assert_contract_layer_release_eligible",
                 "_assert_run_is_published"):
        monkeypatch.setattr(handoff, name, lambda *a, **k: None)
    monkeypatch.setattr(data_gate, "assert_portfolio_data_release_eligible", lambda *a, **k: None)
    monkeypatch.setattr(handoff, "snapshot_handoff", _refuse)


def test_handoff_preview_keeps_the_engine_reason_code(client, mandate_with_run, monkeypatch):
    m, run_id = mandate_with_run
    _open_handoff_gates(monkeypatch)
    r = client.get(f"/mandates/{m['mandate_id']}/recommendations/{run_id}/portfolio-handoff-preview")
    assert r.status_code == 409 and _typed(r) == CODE, r.text[:300]


def test_handoff_creation_keeps_the_engine_reason_code(session_factory, client, mandate_with_run, monkeypatch):
    from models.mandates import Mandate
    from models.review import RecommendationRun

    m, run_id = mandate_with_run
    with session_factory() as s:  # Voraussetzungen der Route (Vermoegensverwaltung, finaler Lauf)
        s.get(Mandate, m["mandate_id"]).mandate_type = "Vermögensverwaltung"
        s.get(RecommendationRun, run_id).result_status = "Final"
        s.commit()
    _open_handoff_gates(monkeypatch)
    r = client.post(f"/mandates/{m['mandate_id']}/recommendations/{run_id}/portfolio-handoffs",
                    json={"recipient_name": "Depotbank (Test)"})
    assert r.status_code == 409 and _typed(r) == CODE, r.text[:300]


def test_ordinary_value_error_keeps_its_existing_code(client, mandate_with_run, monkeypatch):
    """Gewoehnliche fachliche ValueErrors behalten den bestehenden Code (kein Umdeuten)."""
    import routers.portfolio_handoff as handoff

    m, run_id = mandate_with_run
    _open_handoff_gates(monkeypatch)

    def ordinary(*a, **k):
        raise ValueError("Soll-Allokation fehlt (Test)")

    monkeypatch.setattr(handoff, "snapshot_handoff", ordinary)
    r = client.get(f"/mandates/{m['mandate_id']}/recommendations/{run_id}/portfolio-handoff-preview")
    assert r.status_code == 409 and _typed(r) == "RECOMMENDATION_UNAVAILABLE", r.text[:300]
