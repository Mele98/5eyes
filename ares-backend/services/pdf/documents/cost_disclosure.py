"""FIDLEG Art. 8/9 Ex-ante Kostenausweis — Standalone-PDF.

Eigenstaendiges Kundendokument (anders als der Ausweis im DepotCheck-PDF,
der dort als Subsection erscheint). Wird vor Auftragsausfuehrung dem
Kunden ausgehaendigt; ein cost_disclosure_given-Flag im AdvisoryLog
kann beim Druck automatisch gesetzt werden (Audit-Trail, PR 3).

Aufbau:
1. Cover (single-report Stil) mit Fokuspunkten
2. Editorial-Kostenausweis-Block (services.pdf.components.kostenausweis)
3. Optionaler 'pending'-Hinweis wenn noch keine Empfehlung
"""
from __future__ import annotations

from typing import TYPE_CHECKING, Any, Mapping

from reportlab.lib.units import mm
from xml.sax.saxutils import escape as _esc

from reportlab.platypus import KeepTogether, PageBreak, Paragraph, Spacer

from jurisdictions.documents import default_documents
from services.pdf.components.kostenausweis import build_kostenausweis_flowables
from services.pdf.components.single_report_disclaimer import make_single_report_cover
from services.pdf.components.advisory_palette import make_advisory_styles
from services.pdf.provisional_notice import make_provisional_notice_flowables
from services.pdf.styles import PAGE_SIZE
from core.presentation_rounding import format_amount_minor

if TYPE_CHECKING:  # nur Typannotationen; zur Laufzeit nicht benoetigt
    from services.pdf.base import CostDisclosurePDFData, PDFContext


def build_cost_disclosure_flowables(
    ctx: PDFContext,
    data: CostDisclosurePDFData,
) -> list[Any]:
    """Vollstaendige Flowable-Liste fuer das standalone Kostenausweis-PDF."""
    flowables: list[Any] = []
    advisory_label = (
        _format_amount(data.advisory_wealth_rappen, ctx.base_currency)
        if data.advisory_wealth_rappen
        else None
    )

    # Laenderpaket X3: Deckblatt-Titel, -Untertitel und Rechtsartikel kommen
    # aus dem DocumentSet (jurisdictions/ch/documents/de-CH/cost_disclosure.yaml),
    # byte-gleich zu den frueheren Literalen.
    documents = default_documents()
    flowables.extend(make_single_report_cover(
        ctx,
        title=documents.text("cost_disclosure.cover.title"),
        subtitle=documents.text("cost_disclosure.cover.subtitle"),
        mandate_number=data.mandate_number,
        advisory_wealth_label=advisory_label,
        focus_points=list(documents.paragraphs("cost_disclosure.cover.focus_points")),
    ))
    # WP-B (2026-08-01): Provisorik-Banner direkt unter dem Cover-Block,
    # noch vor dem PageBreak. Fuer CH ist ctx.provisional_notice IMMER
    # None -> No-Op (Constraint 1).
    page_width, _ = PAGE_SIZE
    flowables.extend(make_provisional_notice_flowables(
        ctx.provisional_notice, table_width=page_width - 24 * mm,
    ))
    flowables.append(PageBreak())

    styles = make_advisory_styles()
    flowables.extend(build_kostenausweis_flowables(
        data.payload,
        styles,
        compact=True,
        mandate_type=getattr(ctx, "mandate_type", None),
    ))
    # H-179 R-1: Zuwendungen der Depotbank an den Finanzdienstleister
    # (strukturierte, freigegebene Angabe der Firma; sachliche Wiedergabe).
    inducement_lines = tuple(getattr(data, "depot_bank_inducement_lines", ()) or ())
    if inducement_lines:
        # PK-06: Titel nie allein am Seitenende.
        flowables.append(KeepTogether([
            Spacer(1, 3 * mm),
            Paragraph("Zuwendungen der Depotbank", styles["kicker"]),
            *(Paragraph(_esc(line), styles["body"]) for line in inducement_lines),
        ]))

    return flowables


def _format_amount(rappen: int, currency: str) -> str:
    # Bugfix 2026-08-07 (CEO/CFO/CIO-Audit): rappen (advisory_wealth_rappen)
    # ist bereits in mandate.base_currency. Kein zweites
    # convert_rappen("CHF"->currency) -- sonst doppelte FX-Konvertierung.
    if not rappen:
        return ""
    return format_amount_minor(rappen, currency or "CHF")
