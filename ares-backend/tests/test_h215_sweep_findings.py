"""H-215: Funde des Funktions-Sweeps (jede Seite, jede Admin-Sektion, je Rolle).

1. Das Banner "Datenuebermittlung" fragt bei jeder Anmeldung GET
   /privacy/egress-status ab. Portfolio Management (und Nur-Lesen/Compliance)
   erhielten 403 -- zwei Serverfehler je Anmeldung, Banner fehlte. Der Inhalt ist
   Firmen-Governance ohne Kundendaten; jetzt fuer alles Firmenpersonal lesbar.
Alle Namen sind TESTWERTE.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

BACKEND_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND_ROOT / "tests"))

import test_audit_2026_11_fondsuniversum_fixes as fu  # noqa: E402

session_factory = fu.session_factory  # fixture re-export
client = fu.client  # fixture re-export
TENANT = "tenant-sweep"


@pytest.mark.parametrize("role", ["admin", "advisor", "portfolio_management", "readonly", "compliance_reviewer"])
def test_egress_status_is_readable_for_all_firm_staff(session_factory, client, role):
    fu.h._seed_mandate(session_factory, suffix="sweep", tenant_id=TENANT)
    fu._as(f"{role}-sweep", role, TENANT)
    r = client.get("/privacy/egress-status")
    assert r.status_code == 200, r.text
    body = r.json()
    assert "approved" in body
    assert body["is_admin"] is (role == "admin")


def test_admin_open_does_not_dump_update_diagnostics():
    """2. Beim Oeffnen der Administration schrieb adminUpdateStatus() jedes Mal
    sechs Diagnosezeilen in das Ergebnisfeld unten. Jetzt nur noch Zustand
    und Uebersicht; die Zeilen erscheinen allein ueber den Details-Knopf."""
    import re

    from monolith_source import read_monolith_bundle

    html = read_monolith_bundle()
    opener = html[html.index("async function openAdminModal()"):]
    opener = opener[:opener.index("\n}\n")]
    assert "adminUpdateStatus(true)" in opener and "adminUpdateStatus()" not in opener
    body = html[html.index("async function adminUpdateStatus(quiet)"):]
    body = body[:body.index("\n}\n")]
    assert body.index("if (quiet) return;") < body.index("showAdminResult(lines.join")
    assert re.search(r'x-click="adminUpdateStatus\(\)"[^>]*>Details<', html)


def test_system_refresh_skips_drift_when_strategy_is_outdated(session_factory, client, monkeypatch):
    """3. Funktions-Sweep: POST /triggers/system-refresh antwortete 500, wenn das
    Risikoprofil neuer war als die Soll-Allokation (die Engine sperrt mit
    ValueError). Jetzt: 200, Drift-/Zielpruefung entfaellt bis zur Neuberechnung,
    die Engine wird gar nicht erst nach veralteten Zielen gefragt."""
    from types import SimpleNamespace

    import services.review_engine as engine
    from models.review import ReviewTrigger

    m = fu.h._seed_mandate(session_factory, suffix="stale", tenant_id=TENANT)
    with session_factory() as s:
        assessment_id = engine._current_risk_assessment_or_none(s, m["mandate_id"]).id
    outdated = SimpleNamespace(id="alloc-alt", context_artifacts_required=1, policy_id=None,
                               based_on_assessment_id="frueheres-profil-" + assessment_id)
    calls = []

    def engine_refuses(**kwargs):
        calls.append(kwargs)
        raise ValueError("Die Soll-Allokation basiert nicht auf dem aktuellen Risikoprofil; bitte Strategie neu berechnen.")

    monkeypatch.setattr(engine, "_current_target_allocation_or_none", lambda db, mandate_id: outdated)
    monkeypatch.setattr(engine, "build_target_payload_from_allocation", engine_refuses)
    monkeypatch.setattr(engine, "_strategy_inputs_outdated",
                        lambda allocation, assessment, policy, _real=engine._strategy_inputs_outdated:
                        _real(SimpleNamespace(**{**vars(allocation), "policy_id": getattr(policy, "id", None)}),
                              assessment, policy))
    fu._as(m["advisor_id"], "advisor", TENANT)
    r = client.post(f"/mandates/{m['mandate_id']}/triggers/system-refresh")
    assert r.status_code == 200, r.text
    assert calls == []
    with session_factory() as s:
        names = {t.trigger_name for t in s.query(ReviewTrigger).filter(ReviewTrigger.mandate_id == m["mandate_id"])}
    assert not any("Drift" in (n or "") or "Bandbreite" in (n or "") for n in names), names


def test_strategy_inputs_outdated_uses_the_engine_anchors():
    from types import SimpleNamespace

    from services.review_engine import _strategy_inputs_outdated

    policy, assessment = SimpleNamespace(id="p1"), SimpleNamespace(id="a1", override_at=None)
    current = SimpleNamespace(context_artifacts_required=1, policy_id="p1", based_on_assessment_id="a1", created_at="2026-01-01")
    assert _strategy_inputs_outdated(current, assessment, policy) is False
    assert _strategy_inputs_outdated(SimpleNamespace(**{**vars(current), "based_on_assessment_id": "a0"}), assessment, policy)
    assert _strategy_inputs_outdated(SimpleNamespace(**{**vars(current), "policy_id": "p0"}), assessment, policy)
    legacy = SimpleNamespace(**{**vars(current), "context_artifacts_required": 0, "based_on_assessment_id": "a0"})
    assert _strategy_inputs_outdated(legacy, assessment, policy) is False
