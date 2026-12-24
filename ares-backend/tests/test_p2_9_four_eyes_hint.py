"""P2-9 (H-282/H-284): Vier-Augen-Sperren ohne Hinweis, wo die Regel gesetzt wird.

Befund am Code: ``DUAL_CONTROL_POLICY_MISSING`` nannte nur den internen
Schluessel ``governance.dual_control_policy`` (Oberflaeche: «Die
Vier-Augen-Regel des Instituts fehlt (Rollen und Gültigkeit).»), die
Publikations-Sperre nur «die Freigabe muss eine zweite Person erteilen», die
Override-/Regel-Sperren nur «eine andere Person». Niemand erfuhr, wo das
eingestellt wird und welche Rolle es aendern darf.

Soll: Jede dieser Sperren nennt den Ort der Einstellung und wer sie aendert --
und dieser Ort existiert wirklich in der Oberflaeche bzw. im Code.
"""
from __future__ import annotations

from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
FRONT = REPO / "ares-desktop" / "frontend"


@pytest.mark.parametrize("key_admin,code", [(False, "DUAL_CONTROL_POLICY_MISSING"),
                                             (True, "KEY_DUAL_CONTROL_UNDEFINED")])
@pytest.mark.parametrize("policy", ["", '{"request_ttl_seconds": 600, "roles": {"andere": ["admin"]}}',
                                    '{"request_ttl_seconds": 600, "roles": {"probe_action": ["advisor"]}}'])
def test_dual_control_block_names_setting_and_who_changes_it(monkeypatch, key_admin, code, policy):
    from config import settings
    from core.reason_codes import DomainError
    from services.dual_control import ActionSpec, policy_for

    monkeypatch.setattr(settings, "dual_control_policy", policy, raising=False)
    spec = ActionSpec(name="probe_action", prepare=lambda *a: ("", {}), execute=None, key_administration=key_admin)
    with pytest.raises(DomainError) as exc:
        policy_for(spec)
    assert exc.value.reason_code == code
    message = exc.value.message
    assert "DUAL_CONTROL_POLICY" in message  # Ort: Serverkonfiguration (Umgebungsvariable)
    assert "Serverkonfiguration" in message and "Betrieb des Instituts" in message  # wer
    assert "Neustart" in message and "probe_action" in message


def test_dual_control_setting_really_is_the_named_server_variable():
    """Positivkontrolle: der Hinweis nennt den echten Konfigurationsweg."""
    from config import Settings

    assert "dual_control_policy" in Settings.model_fields
    src = (REPO / "ares-backend" / "services" / "dual_control.py").read_text(encoding="utf-8")
    assert "json.loads(settings.dual_control_policy" in src


def test_dual_control_ui_texts_name_the_setting():
    src = (FRONT / "dual-control.js").read_text(encoding="utf-8")
    where = src.split("var POLICY_WHERE = ", 1)[1].split("var REASONS", 1)[0]
    assert "DUAL_CONTROL_POLICY" in where and "Betrieb des Instituts" in where and "keine Rolle in Ares" in where
    assert "DUAL_CONTROL_POLICY_MISSING: 'Die Vier-Augen-Regel des Instituts fehlt für diese Aktion (Rollen und " \
           "Gültigkeit). ' + POLICY_WHERE" in src
    assert "KEY_DUAL_CONTROL_UNDEFINED: 'Die Vier-Augen-Regel der Schlüsseladministration fehlt. ' + POLICY_WHERE" in src


def test_publication_block_names_firm_setting_and_admin():
    from services import allocation_publication_gate as gate

    msg = gate.FOUR_EYES_PUBLICATION_MESSAGE
    assert "Administration › Benutzer & Zugriff › Firma" in msg and "Ein-Personen-Firma" in msg
    assert "ein Admin der Firma" in msg
    src = (REPO / "ares-backend" / "services" / "allocation_publication_gate.py").read_text(encoding="utf-8")
    assert "message=FOUR_EYES_PUBLICATION_MESSAGE" in src
    ui = (FRONT / "allocation-publication.js").read_text(encoding="utf-8")
    assert "FOUR_EYES_REQUIRED:'Zweite Person oder Ein-Personen-Firma nötig (Administration › Firma, nur Admin)'" in ui


def test_named_firm_setting_exists_under_user_access_and_needs_admin():
    """Positivkontrolle: «Firma» haengt in «Benutzer & Zugriff», der Schalter
    heisst «Ein-Personen-Firma», PUT /tenants/me verlangt require_admin."""
    guide = (FRONT / "advisor-guidance.js").read_text(encoding="utf-8")
    assert "btn.setAttribute('data-admin-category', 'zugriff');" in guide and "btn.textContent = 'Firma';" in guide
    assert "Ein-Personen-Firma (Einzelfreigabe mit Begründung)" in guide
    from tests.monolith_source import read_monolith_bundle

    html = read_monolith_bundle()
    assert 'data-admin-category="zugriff">Benutzer &amp; Zugriff<' in html
    assert 'data-admin-category="zugriff">Benutzerliste<' in html
    tenants = (REPO / "ares-backend" / "routers" / "tenants.py").read_text(encoding="utf-8")
    put_me = tenants.split('@router.put("/me"', 1)[1].split("@router.", 1)[0]
    assert "Depends(require_admin)" in put_me


def test_override_self_approval_names_roles_and_where_they_are_set():
    from services.product_eligibility_override import OverrideConflict, _approval_mode

    with pytest.raises(OverrideConflict) as exc:
        _approval_mode(None, None, approver_id="u1", requested_by="u1", single_approver_attestation=False,
                       attestation_reason=None)
    assert exc.value.code == "FOUR_EYES_REQUIRED"
    assert "Rolle «Admin» oder «Berater»" in exc.value.message
    assert "Administration › Benutzer & Zugriff › Benutzerliste" in exc.value.message
    ui = (FRONT / "eligibility-overrides.js").read_text(encoding="utf-8")
    assert "Rollen vergibt ein Admin unter Administration › Benutzer &amp; Zugriff › Benutzerliste." in ui


def test_rule_and_evidence_four_eyes_blocks_name_where_approvers_come_from():
    from services.product_eligibility_governance import APPROVER_LOCATION_HINT, RULE_APPROVER_HINT

    assert "Rolle «Admin»" in APPROVER_LOCATION_HINT and "Prüfperson" not in APPROVER_LOCATION_HINT
    assert "Administration › Benutzer & Zugriff › Benutzerliste" in APPROVER_LOCATION_HINT
    # Auflage der unabhaengigen Abnahme 15.12.: Eignungsregeln gibt auch die Pruefperson frei.
    assert "Rolle «Admin» oder «Prüfperson»" in RULE_APPROVER_HINT
    assert "Administration › Benutzer & Zugriff › Benutzerliste" in RULE_APPROVER_HINT
    assert "nur, wenn genau ein Admin-Konto aktiv ist" in RULE_APPROVER_HINT
    src = (REPO / "ares-backend" / "services" / "product_eligibility_governance.py").read_text(encoding="utf-8")
    # Regel, Regel-Einzelfreigabe | Nachhaltigkeitsnachweis (2x), Lockerung (2x)
    assert src.count("RULE_APPROVER_HINT") == 1 + 2
    assert src.count("APPROVER_LOCATION_HINT") == 1 + 4
    assert "zulaessig, wenn die Verwaltung" not in src


def test_hints_name_exactly_the_roles_the_routes_admit():
    """Positivkontrolle am Code: wer die jeweilige Freigabe wirklich erteilen darf."""
    import re

    from services.auth import COMPLIANCE_APPROVER_ROLES
    from services.product_eligibility_governance import APPROVER_ROLES

    assert set(COMPLIANCE_APPROVER_ROLES) == {"admin", "super_admin", "compliance_reviewer"}
    assert set(APPROVER_ROLES) == {"admin", "super_admin"}  # Einzelfreigabe zaehlt nur Admin-Konten
    review = (REPO / "ares-backend" / "routers" / "review.py").read_text(encoding="utf-8")

    def dependency(route: str) -> str:
        body = review.split(route, 1)[1].split('"""', 1)[0]
        return re.search(r"current_user: User = Depends\((\w+)\)", body).group(1)

    assert dependency('"/{product_id}/eligibility-rule/approve"') == "require_compliance_approver"
    assert dependency('"/sustainability/attributes/{attribute_id}/approve"') == "require_admin"
    assert dependency('"/sustainability/attributes/approve"') == "require_admin"
    assert dependency('"/sustainability/standards/{category}/approve"') == "require_admin"
    labels = (FRONT / "hud-calm.js").read_text(encoding="utf-8")
    assert "compliance_reviewer: 'Prüfperson'" in labels  # Rollenname der Oberflaeche


def test_rule_approval_uses_the_rule_hint_only():
    src = (REPO / "ares-backend" / "services" / "product_eligibility_governance.py").read_text(encoding="utf-8")
    rule_fn = src.split("def approve_rule(", 1)[1].split("\ndef ", 1)[0]
    assert rule_fn.count("RULE_APPROVER_HINT") == 2 and "APPROVER_LOCATION_HINT" not in rule_fn
    assert "Hier sind es" in rule_fn and "aktives Admin-Konto" in rule_fn
