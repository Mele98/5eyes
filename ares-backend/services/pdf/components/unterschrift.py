"""Sprint 11: Bestaetigung & Unterschrift (2-Spalten-Block).

Links die Bestaetigung des Kunden, rechts die des Finanzdienstleisters, je mit
Unterschriftslinie und Etikett. pk69f (A1182c P2-6): Texte und Etikett je
Dokumenttyp und Mandatstyp aus ``core.customer_terms`` (``signature_texts``,
``signature_advisor_label``) -- bei der Vermoegensverwaltung unterschreibt der
«Vermögensverwalter», nicht der «Anlageberater».
"""
from __future__ import annotations

from reportlab.lib import colors
from reportlab.lib.units import mm
from reportlab.platypus import CondPageBreak, KeepTogether, PageBreak, Paragraph, Spacer, Table, TableStyle

from core.customer_terms import (
    READONLY_VIEW_MODE,
    SIGNATURE_CLIENT_LABEL,
    SIGNATURE_DOCUMENT_STRATEGY,
    draft_headline,
    is_final_document,
    normalize_mode,
    signature_advisor_label,
    signature_texts,
)
from services.pdf.components.header import _esc
from services.pdf.styles import (
    COLOR_BORDER_STRONG,
    COLOR_TEXT,
    COLOR_TEXT_LIGHT,
    FONT_DEFAULT,
    FONT_SERIF_BOLD,
    FONT_SIZE_BODY,
    FONT_SIZE_SMALL,
    make_paragraph_styles,
)


#: Vorgabe (Anlagestrategie, Anlageberatung) -- fuer Aufrufer ohne Dokumenttyp.
CLIENT_CONFIRM_TEXT, ADVISOR_CONFIRM_TEXT = signature_texts(SIGNATURE_DOCUMENT_STRATEGY, None)


NOT_FOR_SIGNATURE_TEXT = "Nicht zur Unterzeichnung"
# N-910-01: bisheriger Wortlaut fuer die nicht publizierte Soll-Allokation.
_UNPUBLISHED_NOTICE = (
    "Entwurf – die Soll-Allokation ist nicht publiziert. Dieses Dokument dient "
    "der Besprechung; unterzeichnet wird erst die Fassung nach der Publikation."
)
_DRAFT_NOTICE = (
    "Dieses Dokument dient der Besprechung; unterzeichnet wird erst die finale Fassung."
)
_VIEW_NOTICE = (
    "Diese Fassung ist eine Ansicht und wurde nicht abgegeben; unterzeichnet wird "
    "nur die finale Fassung, die eine berechtigte Person abgibt."
)


def make_signature_block(ctx, *, document: str | None = None, **kwargs) -> list:
    """H-193 Fixrunde 1 (N-939-01): einziger Weg zum Unterschriftsblock in
    einem Kunden-PDF. Nur die finale Fassung (``is_final_document``) traegt
    Unterschriftsfelder; jede Nicht-Final-Fassung -- nicht publiziert, Ansicht
    durch "Lesend", Entwurf ohne Gebuehrenvereinbarung, ohne freigegebene
    Vertragsvorlage, vor Vertragsabschluss usw. -- bekommt stattdessen den
    Hinweis "Nicht zur Unterzeichnung" mit dem Grund.

    pk69f (A1182c P2-6): ``document`` (``customer_terms.SIGNATURE_DOCUMENTS``)
    waehlt die Bestaetigungstexte je Dokument und Mandatstyp
    (``ctx.mandate_type``); eigene Texte eines Aufrufers gehen vor. Das
    Etikett des Finanzdienstleisters folgt immer dem Mandatstyp."""
    mode = getattr(ctx, "watermark_mode", None)
    if is_final_document(mode):
        mandate_type = getattr(ctx, "mandate_type", None)
        if document is not None:
            client_text, advisor_text = signature_texts(document, mandate_type)
            kwargs.setdefault("client_confirm_text", client_text)
            kwargs.setdefault("advisor_confirm_text", advisor_text)
        kwargs.setdefault("advisor_label", signature_advisor_label(mandate_type))
        return make_unterschrift_section(**kwargs)
    return [not_for_signature_box(mode, getattr(ctx, "view_reason", None))]


def not_for_signature_notice(mode: str | None, view_reason: str | None = None) -> str:
    """Begruendung unter "Nicht zur Unterzeichnung" (reiner Text)."""
    normalized = normalize_mode(mode)
    if normalized == "unpublished":
        return _UNPUBLISHED_NOTICE
    headline = draft_headline(normalized, view_reason)
    if normalized == READONLY_VIEW_MODE:
        return f"{headline}. {_VIEW_NOTICE}"
    return f"{headline}. {_DRAFT_NOTICE}" if headline else f"Entwurf. {_DRAFT_NOTICE}"


def not_for_signature_box(mode: str | None, view_reason: str | None = None) -> Table:
    """Ersatz des Unterschriftsblocks fuer jede Nicht-Final-Fassung (N-910-01)."""
    text = (
        f'<font name="{FONT_SERIF_BOLD}" size="13" color="#B91C1C">{NOT_FOR_SIGNATURE_TEXT}</font><br/>'
        f'<font name="{FONT_DEFAULT}" size="9" color="#334155">'
        f"{not_for_signature_notice(mode, view_reason)}</font>"  # feste Texte, kein Markup
    )
    # PK-06: Breite = Satzspiegel des Dokuments (ReportLab rechnet «100%» beim
    # Umbruch gegen die verfuegbare Breite); fest PAGE_SIZE - 24 mm ragte im
    # Beratungsbericht (breitere Raender) links und rechts aus dem Rahmen.
    box = Table([[Paragraph(text, make_paragraph_styles()["body"])]], colWidths=["100%"])
    box.setStyle(TableStyle([
        ("BOX", (0, 0), (-1, -1), 1.0, colors.HexColor("#B91C1C")),
        ("LEFTPADDING", (0, 0), (-1, -1), 8),
        ("RIGHTPADDING", (0, 0), (-1, -1), 8),
        ("TOPPADDING", (0, 0), (-1, -1), 8),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 8),
    ]))
    return box


def make_unterschrift_section(
    *,
    client_confirm_text: str = CLIENT_CONFIRM_TEXT,
    advisor_confirm_text: str = ADVISOR_CONFIRM_TEXT,
    advisor_label: str | None = None,
    signature_space_mm: float = 16,
) -> list:
    """Returns Flowables: Section-Title + 2-Spalten-Unterschriftsblock.

    pk69d: Bestaetigungstext, Unterschriftslinie und Etikett stehen in je einer
    eigenen Tabellenzeile -- die beiden Linien liegen so immer auf derselben
    Hoehe, auch wenn die Bestaetigungstexte verschieden lang sind (vorher
    standen sie in der Kundeninformation versetzt). Titel und Block sind eine
    Einheit."""
    def text(value: str, size, color: str, after: float = 2) -> Paragraph:
        return Paragraph(f'<font name="{FONT_DEFAULT}" size="{size}" color="{color}">{value}</font>',
                         _para_compact(after=after))

    rows = [
        [text(_esc(client_confirm_text), FONT_SIZE_BODY, "#334155"),
         text(_esc(advisor_confirm_text), FONT_SIZE_BODY, "#334155")],
        # Platz fuer die Unterschrift, darunter die Linie (gleiche Zeile = gleiche Hoehe).
        [[Spacer(1, signature_space_mm * mm), _signature_line()],
         [Spacer(1, signature_space_mm * mm), _signature_line()]],
        [text(SIGNATURE_CLIENT_LABEL, FONT_SIZE_SMALL, "#64748b", after=0),
         text(_esc(advisor_label or signature_advisor_label(None)), FONT_SIZE_SMALL, "#64748b", after=0)],
    ]
    # PK-06: zwei gleiche Spalten im Satzspiegel (relativ zur verfuegbaren Breite).
    composite = Table(rows, colWidths=["50%", "50%"])
    composite.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 0),
        ("RIGHTPADDING", (0, 0), (-1, -1), 20 * mm),
        ("TOPPADDING", (0, 0), (-1, -1), 0),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
        ("TOPPADDING", (0, 0), (-1, 0), 4),
        ("BOTTOMPADDING", (0, -1), (-1, -1), 4),
    ]))
    return [_section_title("Bestätigung & Unterschrift"), composite]


#: pk69e (A1182b P2-3): Absatzstile, die eine Ueberschrift sind (Abschnitts-
#: titel der Kunden-PDFs, services/pdf/styles.make_paragraph_styles).
HEADING_STYLE_NAMES = frozenset({"WATitle", "WASectionTitle", "WAHeading", "WASubheading"})


def is_heading(flowable) -> bool:
    """Ueberschrift = Absatz in einem Titelstil oder mit ``keepWithNext``."""
    if not isinstance(flowable, Paragraph):
        return False
    style = getattr(flowable, "style", None)
    return bool(getattr(style, "name", None) in HEADING_STYLE_NAMES or getattr(style, "keepWithNext", 0)
                or getattr(flowable, "keepWithNext", 0))


def append_signature_block(flowables: list, block: list) -> None:
    """pk69d (Koordinator): der Unterschriftsblock steht nie allein auf einer
    Seite -- er bildet mit dem letzten Absatz davor (und dem Abstand) eine
    Einheit. pk69e (A1182b P2-3): gehoert dieser Absatz zu einer Ueberschrift
    (Ueberschrift, Absatz, Block), kommt die Ueberschrift mit -- sie bleibt nie
    allein am Seitenende. Ein Seiten- oder Bedingungsumbruch davor bleibt."""
    tail: list = []
    while flowables and isinstance(flowables[-1], Spacer):
        tail.insert(0, flowables.pop())
    if flowables and not isinstance(flowables[-1], (PageBreak, CondPageBreak)):
        tail.insert(0, flowables.pop())
        # Ueberschrift(en) direkt davor (nur Abstaende dazwischen) gehoeren zur Einheit.
        j = len(flowables)
        while j > 0 and isinstance(flowables[j - 1], Spacer):
            j -= 1
        if j > 0 and is_heading(flowables[j - 1]):
            k = j - 1
            while k > 0 and is_heading(flowables[k - 1]):
                k -= 1
            tail[0:0] = flowables[k:]
            del flowables[k:]
    flowables.append(KeepTogether([*tail, *block]))


def _signature_line():
    """Horizontale Linie als Platzhalter fuer Unterschrift."""
    from reportlab.platypus import HRFlowable
    return HRFlowable(
        width="100%",
        thickness=0.5,
        color=COLOR_BORDER_STRONG,
        spaceBefore=0,
        spaceAfter=2,
    )


def _section_title(text: str):
    style = make_paragraph_styles()["section_title"]
    return Paragraph(
        f'<font color="#475569" size="9"><b>{_esc(text).upper()}</b></font>',
        style,
    )


def _para_compact(after: float = 2):
    from reportlab.lib.styles import ParagraphStyle
    return ParagraphStyle(
        "SignCell",
        fontName=FONT_DEFAULT,
        fontSize=FONT_SIZE_BODY,
        leading=12,
        spaceAfter=after,
    )
