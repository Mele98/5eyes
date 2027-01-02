"""int4b [INT] #1167 x #1174: der Rest der Stress-Hinweise (DeferredNotes,
H-332) steht im Befund direkt unter dem Kapitelkopf.

#1167 (H-318b P2-5) setzt jeden Seiteninhalt als ``_FitOrFlow``; dessen
Ausmessen rief ``DeferredNotes.wrap`` auf, das den Rest als generierten
Inhalt in den Rahmen einfuegt -- er landete hinter dem ganzen Befund
(«Weitere Hinweise zu den Stress-Szenarien» allein am Seitenende, die
Hinweise auf einer zu 15 % gefuellten Folgeseite). Seitentest:
tests/test_w4_1_stress_channels.py::test_depotcheck_data_gaps_keep_notes_below_the_next_chapter_head.
"""
from reportlab.platypus import PageBreak, Paragraph
from reportlab.lib.styles import getSampleStyleSheet


def _walk(items):
    from services.pdf.documents.depotcheck import _FitOrFlow

    for item in items:
        yield item
        if isinstance(item, _FitOrFlow):
            yield from _walk(item._content)  # noqa: SLF001


def test_deferred_notes_never_inside_a_fitted_page_body():
    from services.pdf.components.stress_table import DeferredNotes
    from services.pdf.documents.depotcheck import _BodyStart, _FitOrFlow, _fit_page_bodies

    style = getSampleStyleSheet()["Normal"]
    deferred = DeferredNotes([], lambda: [])
    story = _fit_page_bodies([Paragraph("Kopf", style), _BodyStart(), deferred,
                              Paragraph("Im heutigen Depot", style), Paragraph("Zeile", style), PageBreak()])
    assert deferred in story, "DeferredNotes steht auf oberster Ebene"
    fitted = [item for item in story if isinstance(item, _FitOrFlow)]
    assert fitted and all(deferred not in list(_walk(f._content)) for f in fitted)  # noqa: SLF001
    assert story.index(deferred) < story.index(fitted[0]), "zuerst der Rest, dann der Seiteninhalt"


def test_rest_of_notes_is_drawn_under_the_chapter_head(tmp_path):
    """Rendern: «Weitere Hinweise …» und der Rest stehen vor «Im heutigen Depot»."""
    from reportlab.lib.pagesizes import A4
    from reportlab.platypus import SimpleDocTemplate

    from services.pdf.components.stress_table import DeferredNotes, NoteColumns
    from services.pdf.documents.depotcheck import _BodyStart, _fit_page_bodies

    style = getSampleStyleSheet()["Normal"]
    overflow = [[("Franken-Ereignisse (Fortsetzung)", ["Rest eins", "Rest zwei"])]]
    head = lambda: [Paragraph("WEITERE HINWEISE", style)]  # noqa: E731
    story = _fit_page_bodies([Paragraph("Befund", style), _BodyStart(), DeferredNotes(overflow, head),
                              Paragraph("IM HEUTIGEN DEPOT", style)]
                             + [Paragraph(f"Zeile {i}", style) for i in range(20)])
    path = tmp_path / "d.pdf"
    SimpleDocTemplate(str(path), pagesize=A4).build(story)
    from pypdf import PdfReader

    text = " ".join((PdfReader(str(path)).pages[0].extract_text() or "").split())
    assert NoteColumns  # Import belegt die Komponente
    assert text.index("WEITERE HINWEISE") < text.index("Rest eins") < text.index("IM HEUTIGEN DEPOT"), text
