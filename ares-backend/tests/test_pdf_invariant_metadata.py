"""PDF-Metadaten sind bei gleichem Inhalt deterministisch (invariant=1 an der Vorlage).

Befund: ``canvasmaker=partial(Canvas, invariant=1)`` wirkte nicht --
``BaseDocTemplate.build`` ueberschreibt ``invariant`` mit dem Wert der Vorlage
(Standard ``None`` -> ``rl_config.invariant`` = 0). Jedes PDF trug echte
``/CreationDate``, ``/ModDate`` und ``/ID``; zwei Renderings desselben Inhalts
waren byte-verschieden.

Der sichtbare Fuss ("Erzeugt: JJJJ-MM-TT HH:MM") bleibt die echte Erstellzeit;
die Tests frieren nur die Fuss-Uhr ein, nie die PDF-Metadaten.
"""
from __future__ import annotations

import ast
import re
import sys
import time
from datetime import date, datetime
from pathlib import Path

import pytest
from reportlab.lib.styles import ParagraphStyle
from reportlab.platypus import Paragraph

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from services.pdf.base import PDFContext  # noqa: E402
from services.pdf.doc_template import make_doc_template  # noqa: E402
from services.pdf.fonts import editorial_font_names, register_editorial_fonts  # noqa: E402
from services.pdf.reportlab_renderer import ReportLabRenderer  # noqa: E402

# ReportLab rechnet Metadaten sekundengenau; ueber diese Pause unterscheiden
# sich zwei Renderings ohne Fix sicher.
_SECOND_TICK = 1.1


class _Clock(datetime):
    fixed = (2026, 12, 15, 9, 30)

    @classmethod
    def now(cls, tz=None):  # noqa: ARG003 -- Signatur von datetime.now
        return cls(*cls.fixed)


@pytest.fixture(autouse=True)
def _frozen_footer_clock(monkeypatch):
    import services.pdf.components.footer as footer

    _Clock.fixed = (2026, 12, 15, 9, 30)
    monkeypatch.setattr(footer, "datetime", _Clock)
    register_editorial_fonts()


def _render() -> bytes:
    names = editorial_font_names()
    ctx = PDFContext(mandate_name="Probe-Mandat", advisor_name="Beraterin Probe",
                     report_date=date(2026, 12, 15), advisor_org="Probe AG")
    return ReportLabRenderer()._render_to_bytes(
        ctx=ctx, title="Probe",
        build_flowables=lambda: [Paragraph("Vermögensübersicht äöü", ParagraphStyle("s", fontName=names.sans, fontSize=9))],
    )


def test_two_renderings_of_same_content_are_byte_identical():
    """Rot ohne Fix: /CreationDate, /ModDate und /ID unterscheiden sich."""
    first = _render()
    time.sleep(_SECOND_TICK)
    second = _render()
    assert first == second


def test_metadata_dates_are_the_fixed_invariant_value_not_the_wall_clock():
    pdf = _render()
    dates = re.findall(rb"/(?:CreationDate|ModDate) \(D:(\d{4})", pdf)
    assert dates, "Metadaten-Daten fehlen -- Test waere wirkungslos"
    assert all(year == b"2000" for year in dates), dates


def test_advisory_report_two_renderings_are_byte_identical():
    from services.pdf.documents.advisory_report import render_advisory_report_pdf_from_payload
    from tests.test_advisory_report_pdf import _make_minimal_payload

    payload = _make_minimal_payload()
    first = render_advisory_report_pdf_from_payload(payload)
    time.sleep(_SECOND_TICK)
    second = render_advisory_report_pdf_from_payload(payload)
    assert first == second


def test_visible_footer_time_stays_the_real_creation_time():
    """Der Fuss ist Fachinhalt: eine andere Minute ergibt ein anderes Dokument
    (zu Recht), nicht dasselbe."""
    a = _render()
    _Clock.fixed = (2026, 12, 15, 9, 31)
    b = _render()
    assert a != b


def test_make_doc_template_sets_invariant_and_refuses_override():
    doc = make_doc_template(None, pagesize=(100, 100))
    assert doc.invariant == 1
    with pytest.raises(TypeError):
        make_doc_template(None, invariant=0)


def test_every_pdf_template_is_created_via_make_doc_template():
    """Waechter: keine Erzeugungsstelle unter ares-backend (ausser der Fabrik und
    den Tests) legt eine ReportLab-Vorlage oder ein Canvas selbst an -- sonst
    greift ``invariant=1`` dort nicht."""
    forbidden = {"SimpleDocTemplate", "BaseDocTemplate", "Canvas"}
    factory = BACKEND / "services" / "pdf" / "doc_template.py"
    offenders: list[str] = []
    for path in BACKEND.rglob("*.py"):
        rel = path.relative_to(BACKEND)
        if path == factory or rel.parts[0] in {"tests", "alembic"} or any(p.startswith(".") or p in {"venv", "node_modules"} for p in rel.parts):
            continue
        text = path.read_text(encoding="utf-8-sig")
        if "reportlab" not in text:
            continue
        for node in ast.walk(ast.parse(text)):
            if isinstance(node, ast.Call):
                func = node.func
                name = func.id if isinstance(func, ast.Name) else func.attr if isinstance(func, ast.Attribute) else ""
                if name in forbidden:
                    offenders.append(f"{rel}:{node.lineno} {name}(")
    assert not offenders, "PDF-Vorlage/Canvas ausserhalb von services/pdf/doc_template.py: " + ", ".join(offenders)
