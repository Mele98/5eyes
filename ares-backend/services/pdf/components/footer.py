"""Sprint 11: FIDLEG-Footer fuer alle Beratungs-PDFs.

ReportLab onPage-Callback: 8px grauer Disclaimer + Seitenzahl + Audit-Hash.
Sprint 11 ersetzt Sprint-5-Default-Disclaimer durch FIDLEG-konformen Text.
"""
from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo
from typing import TYPE_CHECKING

from reportlab.pdfgen.canvas import Canvas

from core.customer_terms import (  # noqa: F401 -- CCX P5; Entwurfstexte: eine Quelle, Re-Export
    CONTRACT_DRAFT_TEXT,
    DECISION_NONE_TEXT,
    DEPOT_BANK_DRAFT_TEXT,
    FEE_AGREEMENT_DRAFT_TEXT,
    READONLY_VIEW_TEXT,
    UNPUBLISHED_TEXT,
    VORVERTRAG_TEXT,
    customer_decision_footer_label,
    decision_footer_label,  # noqa: F401 -- Re-Export (bestehende Importe)
    document_number_text,
    draft_headline,
)
from jurisdictions.documents import default_documents
from services.pdf.styles import (
    COLOR_BORDER,
    COLOR_TEXT_MUTED,
    FONT_DEFAULT,
    FONT_SIZE_FOOTER,
    PAGE_SIZE,
)
from reportlab.lib.units import mm

if TYPE_CHECKING:  # nur Typannotation; zur Laufzeit nicht benoetigt
    from services.pdf.base import PDFContext

# Laenderpaket X3: Der Fusszeilen-Disclaimer kommt aus dem DocumentSet
# (jurisdictions/ch/documents/de-CH/legal.yaml, Schluessel
# ``legal.footer.disclaimer``), byte-gleich zur frueheren Konstante.
# ``FIDLEG_DISCLAIMER`` bleibt als Name fuer bestehende Importe stehen.
FOOTER_DISCLAIMER_KEY = "legal.footer.disclaimer"
FIDLEG_DISCLAIMER = default_documents().text(FOOTER_DISCLAIMER_KEY)

# H7 N-884-03: Fusszeile passend zum Mandatstyp (konsistent mit dem
# Disclaimer je Mandatstyp in static_texts); unbekannt -> neutraler Text.
# Jurisdiktionsneutral formuliert (kein FIDLEG-Hinweis, gilt fuer CH und DE).
_FOOTER_KEYS_BY_MANDATE_TYPE = {
    "vermögensverwaltung": "legal.footer.disclaimer.vermoegensverwaltung",
    "vermoegensverwaltung": "legal.footer.disclaimer.vermoegensverwaltung",
    "anlageberatung": "legal.footer.disclaimer.anlageberatung",
    "finanzplanung": "legal.footer.disclaimer.finanzplanung",
    "reporting only": "legal.footer.disclaimer.reporting",
    # H8 N-890-07: die Kundeninformation (Art. 8/9 FIDLEG) ist ein eigenes,
    # vorvertragliches Dokument (ctx.mandate_type = Dokumenttyp).
    "kundeninformation": "legal.footer.disclaimer.kundeninformation",
}


def footer_disclaimer_key(mandate_type: str | None) -> str:
    key = str(mandate_type or "").strip().casefold()
    return _FOOTER_KEYS_BY_MANDATE_TYPE.get(key, FOOTER_DISCLAIMER_KEY)


# Platz rechts fuer "Seite N" und Obergrenze der Footer-Hoehe: der Rumpf
# endet bei MARGIN_BOTTOM + 12 mm = 24 mm (reportlab_renderer), die oberste
# Disclaimer-Zeile bleibt mit max. 3 Zeilen deutlich darunter.
_PAGE_NUMBER_RESERVE = 22 * mm
_MAX_FOOTER_LINES = 3


def _fit_disclaimer_lines(full_text: str, page_width: float) -> tuple[float, list[str]]:
    """Bricht den vollen Text um; verkleinert die Schrift nur, falls er sonst
    mehr als ``_MAX_FOOTER_LINES`` Zeilen braeuchte. Nie gekuerzt."""
    from reportlab.lib.utils import simpleSplit

    width = page_width - 24 * mm - _PAGE_NUMBER_RESERVE
    size = float(FONT_SIZE_FOOTER)
    lines = simpleSplit(full_text, FONT_DEFAULT, size, width)
    while len(lines) > _MAX_FOOTER_LINES and size > 5.0:
        size -= 0.5
        lines = simpleSplit(full_text, FONT_DEFAULT, size, width)
    return size, lines


def _draw_vorvertrag_mark(canvas: Canvas, page_width: float, page_height: float,
                          headline: str = VORVERTRAG_TEXT) -> None:
    """Kundenwirksamer Bericht ohne jede KYC-Bestaetigung: Zeile oben auf jeder
    Seite und diagonales ENTWURF (gedaempftes Rot, transparent)."""
    canvas.saveState()
    canvas.setFillColorRGB(0.725, 0.11, 0.11)
    canvas.setFont(FONT_DEFAULT, 10)
    canvas.drawCentredString(page_width / 2, page_height - 8 * mm, headline)
    try:
        canvas.setFillAlpha(0.15)
    except Exception:  # pragma: no cover - aeltere ReportLab-Versionen
        pass
    canvas.setFont(FONT_DEFAULT, 100)
    canvas.translate(page_width / 2, page_height / 2)
    canvas.rotate(45)
    canvas.drawCentredString(0, 0, "ENTWURF")
    canvas.restoreState()


def footer_disclaimer_text(ctx) -> str:
    """Fuss-Disclaimer eines Dokuments (eine Quelle fuer Fuss und Archiv-Hash)."""
    return default_documents().text(footer_disclaimer_key(getattr(ctx, "mandate_type", None)))


def make_footer_callback(ctx: PDFContext, disclaimer: str | None = None):
    """Returns onPage-Callback fuer ReportLab-Build.

    Footer-Layout:
        <FIDLEG-Disclaimer>                                 Seite N
    Dokument-Nr. <hash kurz> (nur wenn vorhanden)   Erzeugt: TT.MM.JJJJ HH:MM
    """
    text = disclaimer if disclaimer is not None else footer_disclaimer_text(ctx)
    # PK-06: keine Rohwerte («Audit: n/a», «keiner versiegelt») im Kunden-PDF;
    # die Dokument-Nr. erscheint nur, wenn sie vorhanden ist (Codex H-355: statt
    # «Audit:»/«Prüfnummer», dieselbe Kurzkennung).
    check_label = document_number_text(ctx.audit_hash)
    decision_label = customer_decision_footer_label(getattr(ctx, "decision_ref", None))
    # P2-7 (H-284): Erzeugungszeit in Europe/Zurich, nicht in der Zone des Servers.
    # pk69c: Datum im Schweizer Format wie im Dokument (TT.MM.JJJJ).
    generated_at = datetime.now(ZoneInfo("Europe/Zurich")).strftime("%d.%m.%Y %H:%M")
    date_str = ctx.report_date.strftime("%d.%m.%Y")

    def _draw_footer(canvas: Canvas, doc):
        page_num = canvas.getPageNumber()
        page_width, _ = PAGE_SIZE
        # H-193 Fixrunde 1 (N-939-05): eine Quelle fuer die Kennzeichnung;
        # eine Ansicht nennt zusaetzlich den eigentlichen Entwurfsgrund.
        headline = draft_headline(
            getattr(ctx, "watermark_mode", None), getattr(ctx, "view_reason", None),
        )
        if headline:
            _draw_vorvertrag_mark(canvas, page_width, PAGE_SIZE[1], headline)

        canvas.saveState()
        canvas.setFont(FONT_DEFAULT, FONT_SIZE_FOOTER)
        canvas.setFillColor(COLOR_TEXT_MUTED)

        # Zeile(n) 1..n: FIDLEG-Disclaimer VOLLSTAENDIG (Pflichttext, nie
        # gekuerzt) + Erstelldatum, umgebrochen auf die Breite links neben der
        # Seitenzahl. Live-Test 2026-11: die fruehere 220-Zeichen-Kuerzung
        # schnitt den Satz "Vergangenheitswerte sind kein verlaesslicher
        # Indikator ..." und "Erstellt am" in jedem Kunden-PDF ab.
        font_size, lines = _fit_disclaimer_lines(
            text + f" Erstellt am {date_str}.", page_width,
        )
        leading = font_size + 1.2
        canvas.setFont(FONT_DEFAULT, font_size)
        base_y = 7 * mm
        for index, line in enumerate(lines):
            y = base_y + (len(lines) - 1 - index) * leading
            canvas.drawString(12 * mm, y, line)
        canvas.setFont(FONT_DEFAULT, FONT_SIZE_FOOTER)
        canvas.drawRightString(page_width - 12 * mm, base_y, f"Seite {page_num}")

        # Trennlinie ueber dem Footer (oberhalb der obersten Disclaimer-Zeile)
        top_y = base_y + (len(lines) - 1) * leading + font_size + 2
        canvas.setStrokeColor(COLOR_BORDER)
        canvas.setLineWidth(0.4)
        canvas.line(12 * mm, max(11 * mm, top_y), page_width - 12 * mm, max(11 * mm, top_y))

        # Zeile 2: Pruefnummer + Beratungsentscheid (CCX P5) + Erzeugt-Zeit
        if check_label:
            canvas.drawString(12 * mm, 3.5 * mm, check_label)
        if decision_label:
            canvas.drawCentredString(page_width / 2, 3.5 * mm, decision_label)
        canvas.drawRightString(
            page_width - 12 * mm, 3.5 * mm, f"Erzeugt: {generated_at}"
        )

        canvas.restoreState()

    return _draw_footer
