"""Sprint U-93 (2026-06-06): Tests fuer Unterschrift-Block am Advisory-Report Ende."""
from __future__ import annotations

import sys
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[2]
TESTS_ROOT = Path(__file__).resolve().parents[1]
for path in (BACKEND_ROOT, TESTS_ROOT):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

ADVISORY_REPORT_PY = BACKEND_ROOT / "services" / "pdf" / "documents" / "advisory_report.py"


def _read_source() -> str:
    return ADVISORY_REPORT_PY.read_text(encoding="utf-8")


def test_unterschrift_imports_present():
    """Sicherstellen dass Import + Aufruf in advisory_report.py konstant bleibt."""
    src = _read_source()
    assert "from services.pdf.components.unterschrift import make_signature_block" in src
    assert 'make_signature_block(document_state, document="bericht")' in src


def test_unterschrift_called_after_compliance_audit():
    """Source-Parse: make_signature_block(document_state, document="bericht") muss NACH
    render_compliance_audit_section auftauchen (= letzte Sektion)."""
    src = _read_source()
    compliance_idx = src.rfind("render_compliance_audit_section(payload")
    unterschrift_idx = src.rfind('make_signature_block(document_state, document="bericht")')
    assert compliance_idx > 0, "render_compliance_audit_section call nicht gefunden"
    assert unterschrift_idx > 0, "make_signature_block call nicht gefunden"
    assert unterschrift_idx > compliance_idx, (
        "make_signature_block(document_state, document=bericht) muss NACH render_compliance_audit_section "
        f"kommen (compliance@{compliance_idx}, unterschrift@{unterschrift_idx})"
    )


def test_unterschrift_is_one_unit_with_its_toc_anchor():
    """PK-09 (H-339): der Signatur-Block belegt keine eigene, fast leere Seite
    mehr, sondern steht als Einheit (KeepTogether mit dem Inhaltsverzeichnis-
    Anker) dort, wo er ganz Platz hat -- nie zerrissen, nie Anker ohne Block."""
    src = _read_source()
    unterschrift_idx = src.find('make_signature_block(document_state, document="bericht")')
    assert unterschrift_idx > 0
    before = src[:unterschrift_idx]
    keep = before.rfind("KeepTogether([")
    assert keep > 0 and before.rfind("_toc_anchor(toc_collector, sid") > keep
    assert src[keep:unterschrift_idx].count("\n") < 6


def test_unterschrift_referenced_in_sprint_u93_comment():
    """U-93-Marker im Source — verhindert silent-removal beim Refactor."""
    src = _read_source()
    assert "U-93" in src
    assert "Signatur-Block" in src or "Unterschrift" in src
