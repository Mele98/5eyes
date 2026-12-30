from __future__ import annotations

import io
import sys
from copy import deepcopy
from pathlib import Path

import pytest

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from services.pdf.documents.advisory_report import (  # noqa: E402
    render_advisory_report_pdf_from_payload,
)
from tests.test_advisory_report_pdf import _make_minimal_payload  # noqa: E402


def _extract_text(pdf_bytes: bytes) -> str:
    pypdf = pytest.importorskip("pypdf")
    reader = pypdf.PdfReader(io.BytesIO(pdf_bytes))
    return "\n".join((page.extract_text() or "") for page in reader.pages)


def _render_text(payload: dict) -> str:
    return _extract_text(render_advisory_report_pdf_from_payload(payload))


def _advisor_text(payload: dict) -> str:
    """KN5 / N-917R4-01: Berater-/Audit-Fassung des Abschnitts (advisor_annex)."""
    from reportlab.platypus import Paragraph

    from services.pdf.components.advisory_palette import make_advisory_styles
    from services.pdf.components.compliance_audit import render_compliance_audit_section

    story: list = []
    render_compliance_audit_section(payload, story, make_advisory_styles(), advisor_annex=True)
    out: list[str] = []

    def walk(obj):
        if isinstance(obj, Paragraph):
            out.append(obj.getPlainText())
        for attr in ("_cellvalues", "_content"):
            for item in getattr(obj, attr, None) or []:
                for sub in (item if isinstance(item, (list, tuple)) else [item]):
                    walk(sub)
        if isinstance(obj, (list, tuple)):
            for item in obj:
                walk(item)

    walk(story)
    return "\n".join(out)


def test_compliance_audit_minimal_payload_renders_degraded_defaults():
    payload = _make_minimal_payload()
    for key in (
        "suitability_compliance",
        "methodology_models",
        "recommendation_methodology",
        "mandate_lock_status",
        "liquidity_cascade",
    ):
        payload.pop(key, None)

    text = _render_text(payload)

    assert "Nachweis der Prüfungen" in text and "Compliance-Audit" not in text  # pk69c: Kundentitel
    assert "Geeignetheitsprüfung" in text
    assert "Methodik der Produktempfehlung" in text
    assert "Daten ausstehend" in text
    # KN5: Modell-Statuszeilen nur in der Berater-/Audit-Fassung.
    assert "Methodology-Modelle" not in text
    assert "Methodology-Modelle" in _advisor_text(payload)


def test_compliance_audit_suitability_violation_is_visible():
    payload = _make_minimal_payload()
    payload["suitability_compliance"] = {
        "total_advisory_logs": 3,
        "logs_requiring_suitability": 2,
        "logs_with_suitability": 1,
        "logs_without_suitability": [{
            "id": "log-missing-1",
            "duty_type": "advisory_individual",
            "reason": "no_suitability_check_linked",
        }],
        "freshness_issues": [],
        "result_issues": [],
        "is_compliant": False,
        "fidleg_basis": "Art. 11/13/16 FIDLEG",
    }

    text = _render_text(payload)

    assert "Geeignetheitsprüfung" in text
    assert "rot" in text
    assert "fehlt eine gültige Geeignetheitsprüfung" in text
    # KN5: Log-Referenzen/Reason-Codes und Zaehler nur fuer Berater/Audit.
    assert "log-missing-1" not in text and "no_suitability_check_linked" not in text
    assert "TOTAL-LOGS" not in text
    advisor = _advisor_text(payload)
    assert "log-missing-1" in advisor
    assert "no_suitability_check_linked" in advisor


def test_compliance_audit_methodology_models_show_model_names():
    payload = _make_minimal_payload()
    payload["methodology_models"] = {
        "cma_id": "cma-1",
        "cma_version": 4,
        "active_count": 2,
        "models": [
            {
                "model_key": "nelson_siegel",
                "label": "Nelson-Siegel Yield-Curve (Bonds)",
                "active": True,
                "basis": "Bonds-Returns aus der Yield-Curve.",
            },
            {
                "model_key": "kgv_mean_reversion",
                "label": "KGV-Mean-Reversion (Equity)",
                "active": True,
                "basis": "Aktien-Returns mit zyklischem Adjustment.",
            },
        ],
        "methodology_notes": ["Bond-Renditen aus Yield-Curve."],
    }

    text = _render_text(payload)
    assert "Methodology-Modelle" not in text and "Nelson-Siegel" not in text

    advisor = _advisor_text(payload)
    assert "Methodology-Modelle" in advisor
    assert "Nelson-Siegel" in advisor
    assert "KGV-Mean-Reversion" in advisor


def test_compliance_audit_mandate_lock_reasons_are_visible():
    payload = _make_minimal_payload()
    payload["mandate_lock_status"] = {
        "is_editable": False,
        "lock_reasons": ["risk_budget_violated"],
        "lock_reason_labels": {
            "risk_budget_violated": "Risky-Allokation verletzt das konfigurierte Risk-Budget.",
        },
        "mandate_status": "Aktiv",
        "latest_optimizer_status": "diverged_infeasible",
        "fidleg_basis": "Art. 16 / Art. 11 FIDLEG",
    }

    text = _render_text(payload)

    assert "Bearbeitungsstand des Mandats" in text
    assert "für Änderungen gesperrt" in text
    for raw in ("Mandate-Lock-Status", "Read-only", "Risky-Allokation", "diverged_infeasible"):
        assert raw not in text, raw

    advisor = _advisor_text(payload)
    assert "Mandate-Lock-Status" in advisor
    assert "Read-only" in advisor
    assert "Risky-Allokation verletzt" in advisor


def test_compliance_audit_liquidity_emergency_warning_is_highlighted():
    payload = _make_minimal_payload()
    payload["liquidity_cascade"] = {
        "stage": "emergency",
        "stage_label": "Liquidität über dem Soll-Hard-Cap im Emergency-Bereich.",
        "liquidity_bps": 900,
        "hard_cap_bps": 300,
        "emergency_cap_bps": 1000,
        "over_hard_cap_by_bps": 600,
        "warning_required": True,
        "beratungsgespraech_prüfen": True,
        "fidleg_basis": "Art. 11 / Art. 13 FIDLEG",
    }

    text = " ".join(_render_text(payload).split())

    assert "Liquiditätsquote der Strategie: 9.0 % (über der üblichen Obergrenze von 3.0 %)" in text  # H-350 A3
    assert "über dem üblichen Rahmen" in text
    for raw in ("Liquidity-Cascade", "emergency", "Hard-Cap", "Emergency-Stage"):
        assert raw not in text, raw

    advisor = _advisor_text(payload)
    assert "Liquidity-Cascade" in advisor
    assert "emergency" in advisor
    assert "Liquidity-Cascade-Warnung" in advisor
    assert "Emergency-Stage" in advisor


def test_customer_compliance_audit_never_prints_seed_or_optimizer_status():
    """KN5 / N-917R4-01 (Befund d1dc, A_advisory-report.txt:1017-1024)."""
    payload = _make_minimal_payload()
    payload["recommendation_methodology"] = {
        "is_compliant": True,
        "latest_run": {"method": "stochastic", "is_acceptable": True,
                       "seed": 5948716738976139969, "n_paths": 2000},
    }
    payload["mandate_lock_status"] = {
        "is_editable": True, "lock_reasons": [], "lock_reason_labels": {},
        "mandate_status": "Aktiv", "latest_optimizer_status": "converged",
    }
    text = " ".join(_render_text(payload).split())
    for raw in ("Seed", "5948716738976139969", "2000 Pfade", "converged", "Optimizer", "Payload", "Reasons"):
        assert raw not in text, raw
    assert "Berechnungsmethode: stochastische Optimierung (Monte-Carlo)" in text
    assert "Die Berechnung ist abgeschlossen" in text
    assert "Das Mandat kann bei Bedarf angepasst werden." in text
    advisor = _advisor_text(payload)
    assert "Seed 5948716738976139969" in advisor and "converged" in advisor


def test_compliance_audit_changes_pdf_bytes_against_without_section(monkeypatch):
    import services.pdf.documents.advisory_report as advisory_pdf

    payload = _make_minimal_payload()
    with_section = render_advisory_report_pdf_from_payload(payload)

    original = advisory_pdf.render_compliance_audit_section

    def no_op(_payload, _story, _styles, **_kwargs):  # PK-09: kicker=
        return None

    monkeypatch.setattr(advisory_pdf, "render_compliance_audit_section", no_op)
    without_section = advisory_pdf.render_advisory_report_pdf_from_payload(deepcopy(payload))

    assert original is not no_op
    assert len(with_section) > len(without_section)
    assert "Nachweis der Prüfungen" in _extract_text(with_section)  # pk69c
    # PK-09: das Inhaltsverzeichnis listet den geplanten Abschnitt; ohne
    # Renderer fehlt der Abschnitt selbst (Titelzeile «Sektion n»).
    import re

    assert not re.search(r"Sektion \d+\s*\n\s*Nachweis der Prüfungen", _extract_text(without_section))
    assert re.search(r"Sektion \d+\s*\n\s*Nachweis der Prüfungen", _extract_text(with_section))


# ---------------------------------------------------------------------------
# Fail-closed (2026-07-18): ein fehlgeschlagenes Compliance-Audit darf NIE
# 'compliant' behaupten. Builder liefern is_compliant=None + audit_degraded,
# der Renderer zeigt 'Pruefung nicht moeglich' (amber) statt gruen.
# ---------------------------------------------------------------------------

def test_suitability_builder_fails_closed_on_audit_exception(monkeypatch):
    """Wenn audit_mandate_suitability wirft, darf der Builder NICHT
    is_compliant=True zurueckgeben (frueherer Fail-open-Bug)."""
    import services.suitability_audit as sa
    from services.advisory_report import _build_suitability_compliance

    def _boom(_db, _mandate):
        raise RuntimeError("audit kaputt")

    monkeypatch.setattr(sa, "audit_mandate_suitability", _boom)
    result = _build_suitability_compliance(db=None, mandate=None)

    assert result["is_compliant"] is None, "Fail-open: behauptet faelschlich Konformität"
    assert result["audit_degraded"] is True


def test_recommendation_builder_fails_closed_on_audit_exception(monkeypatch):
    import services.recommendation_audit as ra
    from services.advisory_report import _build_recommendation_methodology

    def _boom(_db, _mandate):
        raise RuntimeError("audit kaputt")

    monkeypatch.setattr(ra, "audit_recommendation_methodology", _boom)
    result = _build_recommendation_methodology(db=None, mandate=None)

    assert result["is_compliant"] is None
    assert result["audit_degraded"] is True


def test_degraded_suitability_renders_pruefung_nicht_moeglich():
    """Renderer: degraded Suitability-Payload -> sichtbarer Fail-closed-Hinweis,
    nicht stilles Gruen."""
    payload = _make_minimal_payload()
    payload["suitability_compliance"] = {
        "total_advisory_logs": 0,
        "logs_requiring_suitability": 0,
        "logs_with_suitability": 0,
        "logs_without_suitability": [],
        "freshness_issues": [],
        "result_issues": [],
        "is_compliant": None,
        "audit_degraded": True,
        "fidleg_basis": "Art. 11/13/16 FIDLEG",
    }
    text = _render_text(payload)
    assert "Prüfung nicht möglich" in text


def test_mandate_lock_builder_fails_closed_on_audit_exception(monkeypatch):
    """Mega-Audit (2026-08-04): analog Commit 23585cf, jetzt auch für
    Mandate-Lock-Status. Vorher: is_editable=True bei jedem Audit-Fehler."""
    import services.mandate_lock_audit as mla
    from services.advisory_report import _build_mandate_lock_status

    def _boom(_db, _mandate):
        raise RuntimeError("audit kaputt")

    monkeypatch.setattr(mla, "audit_mandate_editability", _boom)
    result = _build_mandate_lock_status(db=None, mandate=None)

    assert result["is_editable"] is None, "Fail-open: behauptet faelschlich editierbar"
    assert result["audit_degraded"] is True


def test_liquidity_cascade_builder_fails_closed_on_audit_exception(monkeypatch):
    import services.liquidity_cascade_audit as lca
    from services.advisory_report import _build_liquidity_cascade

    def _boom(_db, _mandate):
        raise RuntimeError("audit kaputt")

    monkeypatch.setattr(lca, "audit_mandate_liquidity_cascade", _boom)
    result = _build_liquidity_cascade(db=None, mandate=None)

    assert result["stage"] == "unknown"
    assert result["audit_degraded"] is True


def test_degraded_mandate_lock_renders_pruefung_nicht_moeglich():
    payload = _make_minimal_payload()
    payload["mandate_lock_status"] = {
        "is_editable": None,
        "lock_reasons": [],
        "lock_reason_labels": {},
        "mandate_status": None,
        "latest_optimizer_status": None,
        "audit_degraded": True,
        "fidleg_basis": "Art. 16 / Art. 11 FIDLEG",
    }
    text = _render_text(payload)
    assert "Prüfung nicht möglich" in text


def test_editable_mandate_lock_does_not_show_degraded_hint():
    """Gegenprobe: ein sauberes, editierbares Payload zeigt den Fail-closed-
    Hinweis NICHT."""
    payload = _make_minimal_payload()
    payload["mandate_lock_status"] = {
        "is_editable": True,
        "lock_reasons": [],
        "lock_reason_labels": {},
        "mandate_status": "Aktiv",
        "latest_optimizer_status": "converged",
        "fidleg_basis": "Art. 16 / Art. 11 FIDLEG",
    }
    text = _render_text(payload)
    assert "Prüfung nicht möglich" not in text


def test_degraded_liquidity_cascade_renders_pruefung_nicht_moeglich():
    payload = _make_minimal_payload()
    payload["liquidity_cascade"] = {
        "stage": "unknown",
        "stage_label": "Liquidity-Cascade-Stage kann nicht bestimmt werden.",
        "liquidity_bps": None,
        "hard_cap_bps": 300,
        "emergency_cap_bps": 1000,
        "over_hard_cap_by_bps": None,
        "warning_required": False,
        "beratungsgespraech_prüfen": False,
        "audit_degraded": True,
        "fidleg_basis": "Art. 11 / Art. 13 FIDLEG",
    }
    text = _render_text(payload)
    assert "Prüfung nicht möglich" in text


def test_normal_liquidity_cascade_does_not_show_degraded_hint():
    """Gegenprobe: eine echte 'noch keine Allokation'-Situation (kein
    audit_degraded) zeigt den Fail-closed-Hinweis NICHT."""
    payload = _make_minimal_payload()
    payload["liquidity_cascade"] = {
        "stage": "unknown",
        "stage_label": "Liquidity-Cascade-Stage kann nicht bestimmt werden.",
        "liquidity_bps": None,
        "hard_cap_bps": 300,
        "emergency_cap_bps": 1000,
        "over_hard_cap_by_bps": None,
        "warning_required": False,
        "beratungsgespraech_prüfen": False,
        "fidleg_basis": "Art. 11 / Art. 13 FIDLEG",
    }
    text = _render_text(payload)
    assert "Prüfung nicht möglich" not in text


def test_compliant_suitability_does_not_show_degraded_hint():
    """Gegenprobe: ein sauberes, konformes Payload zeigt den Fail-closed-
    Hinweis NICHT (sonst würde der Test oben nichts beweisen)."""
    payload = _make_minimal_payload()
    payload["suitability_compliance"] = {
        "total_advisory_logs": 2,
        "logs_requiring_suitability": 2,
        "logs_with_suitability": 2,
        "logs_without_suitability": [],
        "freshness_issues": [],
        "result_issues": [],
        "is_compliant": True,
        "fidleg_basis": "Art. 11/13/16 FIDLEG",
    }
    text = _render_text(payload)
    assert "Prüfung nicht möglich" not in text
