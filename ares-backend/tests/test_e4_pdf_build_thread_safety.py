"""E-4 (Audit H-284, Lastprobe): PDF-Bau unter Parallelitaet.

Live-Befund auf PostgreSQL bei 8 gleichzeitigen Beratungsberichten: ``500``
mit ``IndexError: list index out of range`` in
``reportlab.pdfbase.ttfonts.TTFontFile.makeSubset``. Ursache: die registrierte
TrueType-Schrift ist prozessweit ein Objekt; beim Einbetten liest jedes
Dokument die Glyphen ueber denselben Lesezeiger. Zwei Threads verstellen ihn
sich gegenseitig -- das endet als 500 oder, ohne Fehler, als PDF mit
Schriftdaten von der falschen Stelle.

Der Test faehrt den echten Renderer (eingebettete Schriften) parallel:

* kein Bau ueberlappt einen anderen (deterministisch, mit Gegenprobe);
* jedes parallel erzeugte PDF ist bytegleich zum Einzellauf, auch bei
  erzwungen haeufigen Threadwechseln (ohne Sperre: ``IndexError``);
* jeder ``doc.build``-Aufruf unter ``services/pdf`` steht unter der Sperre.
"""
from __future__ import annotations

import ast
import re
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from pathlib import Path

import pytest
from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfbase.ttfonts import TTFontFile
from reportlab.platypus import Paragraph, SimpleDocTemplate

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from services.pdf.base import PDFContext  # noqa: E402
from services.pdf.fonts import editorial_font_names, register_editorial_fonts  # noqa: E402
from services.pdf.reportlab_renderer import ReportLabRenderer  # noqa: E402

THREADS = 6


def _render(index: int) -> bytes:
    """Ein Dokument ueber den Produktweg; je Index andere Zeichen (anderer
    Glyphensatz je Dokument -- so unterscheiden sich die Schrift-Teilmengen)."""
    names = editorial_font_names()
    ctx = PDFContext(mandate_name=f"Probe-Mandat {index}", advisor_name="Beraterin Probe",
                     report_date=date(2026, 12, 15), advisor_org="Probe AG")
    alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyzäöüÄÖÜéèàç0123456789%&()+-.,;:!?«»"
    text = " ".join(alphabet[(index * 7 + k) % len(alphabet):][:9] + alphabet[:(index * 3 + k) % 11] for k in range(60))

    def flowables():
        return [
            Paragraph(f"Vermögensübersicht {index}: {text}", ParagraphStyle("s", fontName=names.sans, fontSize=9)),
            Paragraph(f"Überschrift {index} {text[:200]}", ParagraphStyle("h", fontName=names.serif_bold, fontSize=14)),
            Paragraph(f"{text[::-1]}", ParagraphStyle("m", fontName=names.mono, fontSize=8)),
        ]

    return ReportLabRenderer()._render_to_bytes(ctx=ctx, title=f"Probe {index}", build_flowables=flowables)


@pytest.fixture(scope="module", autouse=True)
def _embedded_fonts():
    assert register_editorial_fonts() is True, "eingebettete Schriften fehlen -- der Test waere wirkungslos"


class _FrozenClock(datetime):
    @classmethod
    def now(cls, tz=None):  # noqa: ARG003 -- Signatur von datetime.now
        return cls(2026, 12, 15, 9, 30)


@pytest.fixture(autouse=True)
def _frozen_footer_clock(monkeypatch):
    """Der Fuss druckt "Erzeugt: JJJJ-MM-TT HH:MM"; ohne feste Uhr waere der
    Bytevergleich ueber einen Minutenwechsel hinweg unzuverlaessig."""
    import services.pdf.components.footer as footer

    monkeypatch.setattr(footer, "datetime", _FrozenClock)


def _overlap_probe(monkeypatch, target_cls, method: str, delay: float):
    """Zaehlt gleichzeitige Eintritte in ``target_cls.method`` (mit kurzer
    Pause, damit ein zweiter Thread sicher eintreten koennte)."""
    lock = threading.Lock()
    state = {"inside": 0, "max": 0, "calls": 0}
    original = getattr(target_cls, method)

    def probe(self, *args, **kwargs):
        with lock:
            state["inside"] += 1
            state["calls"] += 1
            state["max"] = max(state["max"], state["inside"])
        try:
            time.sleep(delay)
            return original(self, *args, **kwargs)
        finally:
            with lock:
                state["inside"] -= 1

    monkeypatch.setattr(target_cls, method, probe)
    return state


def test_no_two_document_builds_overlap(monkeypatch):
    """Vor dem Fix: bis zu THREADS Bauten gleichzeitig (max > 1)."""
    state = _overlap_probe(monkeypatch, SimpleDocTemplate, "build", 0.05)
    with ThreadPoolExecutor(THREADS) as pool:
        list(pool.map(_render, range(THREADS)))
    assert state["calls"] == THREADS
    assert state["max"] == 1, f"{state['max']} ReportLab-Bauten liefen gleichzeitig"


def test_font_subsetting_never_runs_in_two_threads(monkeypatch):
    """Die Stelle des Live-Befunds: ``makeSubset`` teilt sich den Lesezeiger der Schrift."""
    state = _overlap_probe(monkeypatch, TTFontFile, "makeSubset", 0.02)
    with ThreadPoolExecutor(THREADS) as pool:
        list(pool.map(_render, range(THREADS)))
    assert state["calls"] >= THREADS  # Gegenprobe: Schriften wurden wirklich eingebettet
    assert state["max"] == 1, f"makeSubset lief in {state['max']} Threads gleichzeitig"


def test_negative_control_probe_detects_overlap_without_the_lock(monkeypatch):
    """Gegenprobe: ohne Sperre meldet die Messung die Ueberlappung (sonst waeren
    die beiden Tests oben aus dem falschen Grund gruen)."""
    import services.pdf.fonts as fonts
    import services.pdf.reportlab_renderer as renderer
    from contextlib import nullcontext

    monkeypatch.setattr(renderer, "exclusive_pdf_build", nullcontext)
    assert fonts.exclusive_pdf_build is not renderer.exclusive_pdf_build
    state = _overlap_probe(monkeypatch, SimpleDocTemplate, "build", 0.05)
    with ThreadPoolExecutor(THREADS) as pool:
        list(pool.map(lambda i: _safe(_render, i), range(THREADS)))
    assert state["max"] > 1


def _safe(func, arg):
    try:
        return func(arg)
    except Exception:  # noqa: BLE001 -- ohne Sperre darf der Bau scheitern (das ist der Befund)
        return None


_VOLATILE = (
    re.compile(rb"/ID\s*\[<[0-9a-f]+><[0-9a-f]+>\]"),  # Dokument-ID im Trailer
    re.compile(rb"/(?:CreationDate|ModDate) \(D:[^)]*\)"),  # sekundengenaue Metadaten
)


def _body(pdf: bytes) -> bytes:
    """PDF ohne Dokument-ID und Erstellungszeit (die einzigen Teile, die sich
    auch zwischen zwei Einzellaeufen unterscheiden); Seiteninhalt und
    eingebettete Schriftdaten bleiben vollstaendig im Vergleich."""
    assert pdf[:4] == b"%PDF"
    for pattern in _VOLATILE:
        pdf, count = pattern.subn(b"", pdf)
        assert count >= 1
    return pdf


@pytest.fixture()
def aggressive_thread_switching():
    """Threadwechsel alle 10 Mikrosekunden statt alle 5 ms: ohne Sperre scheitern
    so rund zwei Drittel der parallelen Bauten (gemessen 82 von 120 mit
    ``IndexError``/``KeyError`` in ``makeSubset``), mit Sperre keiner."""
    previous = sys.getswitchinterval()
    sys.setswitchinterval(1e-5)
    try:
        yield
    finally:
        sys.setswitchinterval(previous)


def test_parallel_pdfs_are_byte_identical_to_the_single_run(aggressive_thread_switching):
    expected = [_body(_render(i)) for i in range(THREADS)]
    assert expected == [_body(_render(i)) for i in range(THREADS)]  # Gegenprobe: Einzellauf ist reproduzierbar
    assert len(set(expected)) == THREADS  # Gegenprobe: die Dokumente unterscheiden sich
    for _round in range(8):
        with ThreadPoolExecutor(THREADS) as pool:
            got = [_body(pdf) for pdf in pool.map(_render, range(THREADS))]  # vor dem Fix: IndexError
        assert got == expected


def test_every_reportlab_build_call_is_inside_the_build_lock():
    """Waechter fuer neue Aufrufstellen: jedes ``<doc>.build(...)`` unter
    ``services/pdf`` steht in einem ``with exclusive_pdf_build():``."""
    offenders: list[str] = []
    seen = 0
    for path in sorted((BACKEND / "services" / "pdf").rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8-sig"))
        guarded: set[int] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.With) and any(
                isinstance(item.context_expr, ast.Call)
                and getattr(item.context_expr.func, "id", "") == "exclusive_pdf_build"
                for item in node.items
            ):
                guarded.update(id(child) for child in ast.walk(node))
        for node in ast.walk(tree):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in ("build", "multiBuild")
                    and isinstance(node.func.value, ast.Name) and node.func.value.id.endswith("doc")):
                seen += 1
                if id(node) not in guarded:
                    offenders.append(f"{path.relative_to(BACKEND).as_posix()}:{node.lineno}")
    assert seen >= 3, "Aufrufstellen nicht gefunden -- Waechter wirkungslos"
    assert offenders == []
