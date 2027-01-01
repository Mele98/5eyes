"""Cover and disclaimer blocks for narrow single-rubric PDFs."""
from __future__ import annotations

from reportlab.lib import colors
from reportlab.lib.units import mm
from reportlab.platypus import HRFlowable, Paragraph, Spacer, Table, TableStyle

from core.customer_terms import mandate_role_texts
from services.pdf.base import PDFContext
from services.pdf.components.header import _esc
from services.pdf.styles import (
    COLOR_BORDER,
    COLOR_HEADER_BG,
    COLOR_TEXT,
    FONT_BOLD,
    FONT_DEFAULT,
    PAGE_SIZE,
    make_paragraph_styles,
)


def make_single_report_cover(
    ctx: PDFContext,
    *,
    title: str,
    subtitle: str,
    mandate_number: str | None = None,
    advisory_wealth_label: str | None = None,
    focus_points: list[str] | None = None,
) -> list:
    """Simple title page for one focused report extract."""
    page_width, _ = PAGE_SIZE
    table_width = page_width - 24 * mm
    # KN-B Nachtrag 1 / KN3-B E2E3-04: nur der Firmenname, nie der Beratername
    # als Firma (der Berater steht in der eigenen Zeile "Berater").
    org = ctx.advisor_org or ""
    roles = mandate_role_texts(getattr(ctx, "mandate_type", None))  # pk69h P3-5
    rows = [
        [roles["advisor_label"], ctx.advisor_name or "-"],
        ["Mandat", ctx.mandate_name or "-"],
        ["Datum", ctx.report_date.strftime("%d.%m.%Y")],
    ]
    if mandate_number:
        rows.append(["Mandatsnummer", mandate_number])
    if advisory_wealth_label:
        rows.append([roles["wealth_label"], advisory_wealth_label])

    info_table = Table(
        [
            [
                Paragraph(
                    f'<font name="{FONT_BOLD}" color="#64748b" size="8">{_esc(label).upper()}</font>',
                    _cover_line(),
                ),
                Paragraph(
                    f'<font name="{FONT_DEFAULT}" color="#0f172a" size="10">{_esc(value)}</font>',
                    _cover_line(),
                ),
            ]
            for label, value in rows
        ],
        colWidths=[table_width * 0.28, table_width * 0.72],
    )
    info_table.setStyle(TableStyle([
        ("LINEBELOW", (0, 0), (-1, -2), 0.3, COLOR_BORDER),
        ("LEFTPADDING", (0, 0), (-1, -1), 0),
        ("RIGHTPADDING", (0, 0), (-1, -1), 4),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
    ]))

    flowables = [
        Spacer(1, 7 * mm),
        Paragraph(
            f'<font name="{FONT_BOLD}" size="10" color="#64748b">{_esc(org).upper()}</font>',
            _cover_title(10, after=4 * mm),
        ),
        Paragraph(
            f'<font name="{FONT_BOLD}" size="30" color="#0f172a">{_esc(title)}</font>',
            _cover_title(30, after=3 * mm),
        ),
        Paragraph(
            f'<font name="{FONT_DEFAULT}" size="12" color="#475569">{_esc(subtitle)}</font>',
            _cover_title(12, after=6 * mm),
        ),
        _horizontal_line(1.0),
        Spacer(1, 8 * mm),
        info_table,
    ]
    if focus_points:
        flowables.extend([
            Spacer(1, 6 * mm),
            _focus_block(focus_points),
        ])
    flowables.extend([
        Spacer(1, 8 * mm),
        _horizontal_line(0.5, colors.HexColor("#cbd5e1")),
        Spacer(1, 4 * mm),
        Paragraph(
            # Sprint U-15 (2026-06-06): Editorial-Italic via TTF
            # (CormorantGaramond-Italic) statt Helvetica-Oblique.
            f'<font name="{_editorial_italic_font()}" size="10" color="#64748b">'
            'Isolierter Auszug aus dem Beratungsprozess. Das vollständige '
            'Kundendossier wird im Abschlussbericht dokumentiert.</font>',
            _cover_title(10, after=0),
        ),
    ])
    return flowables


def make_single_report_disclaimer(
    *,
    title: str,
    scope: str,
) -> list:
    """Legal disclaimer for customer-requested single-section PDFs."""
    styles = make_paragraph_styles()
    paragraphs = [
        (
            f"Dieser Bericht ist ein isolierter Auszug zur Rubrik {scope}. "
            "Er wurde auf Kundenwunsch bzw. zur gezielten Besprechung "
            "erstellt und basiert auf den im System zum Erstellungszeitpunkt "
            "erfassten Kundendaten, Präferenzen, Werten und "
            "Berechnungsannahmen."
        ),
        (
            "Der Auszug ersetzt nicht das vollständige Beratungsdossier, "
            "keine vollständige Beratung, keine Vertragsdokumentation und "
            "keine abschliessende Anlageempfehlung. Für die Gesamtbeurteilung "
            "sind immer alle weiteren Beratungs- und Vertragsunterlagen, die "
            "finanzielle Situation, der Anlagehorizont, Präferenzen, Kosten, "
            "Produktunterlagen und das vollständige Abschlussdokument "
            "gemeinsam massgeblich."
        ),
        (
            "Die dargestellten Quoten, Produkte, Werte, Kurse, Risiken und "
            "Kosten können sich verändern. Abweichungen durch Marktbewegungen, "
            "Rundungen, fehlende Daten, Drittquellen, Produktverfügbarkeit, "
            "Steuern, Transaktionskosten oder Mindeststückelungen sind möglich."
        ),
        (
            "Es wird keine Garantie für Vollständigkeit, Richtigkeit, "
            "künftige Wertentwicklung, Zielerreichung oder Umsetzbarkeit "
            "übernommen. Eine Haftung für Entscheide, die allein auf diesem "
            "Einzelauszug beruhen, wird soweit gesetzlich zulässig "
            "ausgeschlossen."
        ),
        (
            "Dieses Dokument ist vertraulich und nur für den bezeichneten "
            "Kunden bzw. das bezeichnete Mandat bestimmt. Eine Weitergabe an "
            "Dritte oder eine Verwendung ausserhalb des dokumentierten "
            "Beratungskontexts bedarf einer separaten Prüfung."
        ),
    ]

    flowables = [
        Paragraph(
            f'<font name="{FONT_BOLD}" size="18" color="#0f172a">{_esc(title)}</font>',
            styles["section_title"],
        ),
        Spacer(1, 5 * mm),
        _horizontal_line(0.8, COLOR_HEADER_BG),
        Spacer(1, 6 * mm),
    ]
    for para in paragraphs:
        flowables.append(Paragraph(
            f'<font name="{FONT_DEFAULT}" size="9" color="#334155">{_esc(para)}</font>',
            styles["body"],
        ))
        flowables.append(Spacer(1, 2 * mm))
    return flowables


def _horizontal_line(thickness: float, color=None):
    return HRFlowable(
        width="100%",
        thickness=thickness,
        color=color or colors.HexColor("#0f172a"),
        spaceBefore=0,
        spaceAfter=0,
    )


def _focus_block(points: list[str]) -> Table:
    page_width, _ = PAGE_SIZE
    table_width = page_width - 24 * mm
    rows = [[Paragraph(
        '<font name="{}" size="8" color="#64748b">BESPRECHUNGSFOKUS</font>'.format(FONT_BOLD),
        _cover_line(),
    )]]
    for point in points[:4]:
        rows.append([Paragraph(
            f'<font name="{FONT_DEFAULT}" size="9.5" color="#334155">- {_esc(point)}</font>',
            _cover_line(),
        )])
    table = Table(rows, colWidths=[table_width])
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#f8fafc")),
        ("BOX", (0, 0), (-1, -1), 0.5, COLOR_BORDER),
        ("LEFTPADDING", (0, 0), (-1, -1), 10),
        ("RIGHTPADDING", (0, 0), (-1, -1), 10),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
    ]))
    return table


def _cover_line():
    from reportlab.lib.styles import ParagraphStyle

    return ParagraphStyle(
        "SingleReportCoverLine",
        fontName=FONT_DEFAULT,
        fontSize=10,
        leading=13,
        spaceAfter=0,
    )


def _cover_title(size: int, *, after: float):
    from reportlab.lib.styles import ParagraphStyle

    return ParagraphStyle(
        f"SingleReportCoverTitle{size}",
        fontName=FONT_DEFAULT,
        fontSize=size,
        leading=max(size * 1.25, 13),
        spaceAfter=after,
    )


def _editorial_italic_font() -> str:
    """Sprint U-15 (2026-06-06): Editorial-Italic-Font-Name (Cormorant-
    Italic via TTF oder Helvetica-Oblique-Fallback). Late-binding fuer
    Stabilitaet."""
    try:
        from services.pdf.fonts import editorial_font_names
        names = editorial_font_names()
        return names.serif_italic if names.serif_italic else "Helvetica-Oblique"
    except Exception:
        return "Helvetica-Oblique"
