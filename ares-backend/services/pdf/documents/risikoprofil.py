"""Risikoprofil-PDF: vollständige FINMA-taugliche Kundendokumentation."""
from __future__ import annotations

from copy import copy

from reportlab.lib import colors
from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, Spacer, Table, TableStyle

from services.pdf.base import PDFContext, RisikoprofilData
from services.pdf.components.eignungspruefung import (
    make_eignungspruefung_section,
    suitability_documentation_note,
)
from services.pdf.components.header import _esc, make_banner_header
from services.pdf.components.unterschrift import append_signature_block, make_signature_block
from core.customer_terms import customer_reference_text, horizon_display_label
from core.presentation_rounding import format_amount_minor
from services.pdf.styles import (
    heading_style,
    COLOR_BORDER,
    COLOR_TABLE_HEADER_BG,
    FONT_BOLD,
    FONT_DEFAULT,
    PAGE_SIZE,
    make_paragraph_styles,
)


def build_risikoprofil_flowables(
    ctx: PDFContext, data: RisikoprofilData, *, advisor_annex: bool = False,
) -> list:
    """Rendert Risikoprofil, Fragebogen, Override-Nachweis und Signatur.

    KN7 (H-181, CTO-Nachtrag Punkt 3): Das Kunden-PDF (Default) zeigt beim
    Override nur «Entscheid-Nr. <8 Zeichen>»; die volle Decision-ID und der
    volle SHA-256 stehen nur in der Berater-/Audit-Fassung
    (``advisor_annex=True``). Daten, DB und Audit bleiben unverändert.
    """
    styles = make_paragraph_styles()
    flowables: list = []
    advisory_label = (
        _format_amount(data.advisory_wealth_rappen, ctx.base_currency)
        if data.advisory_wealth_rappen
        else None
    )

    flowables.extend(make_banner_header(
        ctx,
        mandate_number=data.mandate_number,
        advisory_wealth_label=advisory_label,
        document_title="Risikoprofil",
    ))
    flowables.append(_intro_block(styles))
    flowables.append(Spacer(1, 4 * mm))

    flowables.append(_profile_summary_table(data, styles))

    if data.is_overridden:
        flowables.append(Spacer(1, 4 * mm))
        flowables.append(_override_documentation(data, styles, advisor_annex=advisor_annex))

    flowables.append(Spacer(1, 5 * mm))
    flowables.extend(make_eignungspruefung_section(
        answers=data.risk_answers,
        services_knowledge=data.knowledge_services,
        instruments_knowledge=data.knowledge_instruments,
    ))

    # H285-05: nur behaupten, was erfasst ist -- gleiche Quelle wie die Tabelle.
    suitability_note = data.suitability_note
    if not suitability_note and getattr(data, "suitability_note_from_answers", False):
        suitability_note = suitability_documentation_note(
            answers=data.risk_answers,
            services_knowledge=data.knowledge_services,
            instruments_knowledge=data.knowledge_instruments,
        )
    if suitability_note or data.capacity_plausibility_note:
        flowables.append(Spacer(1, 5 * mm))
        flowables.append(_section_title("Beraterdokumentation"))
        if suitability_note:
            flowables.append(Paragraph(_esc(suitability_note), styles["body"]))
        if data.capacity_plausibility_note:
            flowables.append(Paragraph(_esc(data.capacity_plausibility_note), styles["body"]))

    # H-179 E-1 (W033): freigegebene Texte der Firma (Abraten bei kurzem
    # Horizont, Ausschuettung, Kundenerklaerung "Angaben wahr/Meldepflicht").
    for title, text in tuple(getattr(data, "w033_lines", ()) or ()):
        flowables.append(Spacer(1, 4 * mm))
        flowables.append(_section_title(title))
        flowables.append(Paragraph(_esc(text), styles["body"]))

    flowables.append(Spacer(1, 6 * mm))
    flowables.append(_section_title("Rechtlicher Hinweis"))
    flowables.append(Paragraph(
        "Dieses Dokument hält die Angaben zur Risikofähigkeit, "
        "Risikobereitschaft sowie zu Kenntnissen und Erfahrungen fest. "
        "Es dient als Gesprächs- und Nachweisdokumentation für die "
        "Eignungsprüfung; interne Punktewerte werden im Kundendokument "
        "bewusst nicht ausgewiesen.",
        _hint_style(styles),  # pk69e (A1182b P3-5): 9 pt statt Fusszeilengroesse
    ))

    if data.signoff_lines:
        flowables.append(Spacer(1, 5 * mm))
        flowables.append(_section_title("Signatur-Nachweis"))
        flowables.append(signoff_lines_table(data.signoff_lines, styles, advisor_annex=advisor_annex))

    flowables.append(Spacer(1, 8 * mm))
    append_signature_block(flowables, make_signature_block(
        ctx,
        client_confirm_text=(
            "Ich bestätige, dass die vorstehenden Angaben zu Risikoprofil, "
            "Kenntnissen und Erfahrungen im Beratungsgespräch besprochen "
            "und korrekt dokumentiert wurden."
        ),
        advisor_confirm_text=(
            "Der Anlageberater bestätigt, das Risikoprofil, allfällige "
            "Übersteuerungen und die Eignungsprüfung dokumentiert zu haben."
        ),
    ))

    return flowables


def _intro_block(styles) -> Table:
    page_width, _ = PAGE_SIZE
    table_width = page_width - 24 * mm
    body = Paragraph(
        "Zusammenfassung der dokumentierten Risikoprofilierung. "
        "Der Fragebogen wird vollständig mit Frage und Antwort ausgewiesen, "
        "damit der Kunde die Angaben vor Unterzeichnung prüfen kann.",
        styles["body"],
    )
    table = Table([[body]], colWidths=[table_width])
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#f8fafc")),
        ("BOX", (0, 0), (-1, -1), 0.5, COLOR_BORDER),
        ("LEFTPADDING", (0, 0), (-1, -1), 10),
        ("RIGHTPADDING", (0, 0), (-1, -1), 10),
        ("TOPPADDING", (0, 0), (-1, -1), 8),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 8),
    ]))
    return table


def _profile_summary_table(data: RisikoprofilData, styles) -> Table:
    page_width, _ = PAGE_SIZE
    table_width = page_width - 24 * mm
    # H285-04: derselbe Wortlaut wie bei Frage 8, nicht der Matrix-Stuetzwert.
    horizon = (
        horizon_display_label(getattr(data, "investment_horizon_label", None))
        or (f"{data.experience_years} Jahre" if data.experience_years else "Nicht dokumentiert")
    )
    mandate_type = data.mandate_type or "Nicht dokumentiert"
    override = "Ja" if data.is_overridden else "Nein"
    rows = [
        [
            _metric_cell("Risikoprofil", data.risk_profile_label or "Nicht definiert", styles),
            _metric_cell("Anlagehorizont", horizon, styles),
            _metric_cell("Mandat", mandate_type, styles),
            _metric_cell("Übersteuert", override, styles),
        ]
    ]
    table = Table(rows, colWidths=[table_width / 4] * 4)
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#f8fafc")),
        ("BOX", (0, 0), (-1, -1), 0.5, COLOR_BORDER),
        ("LINEAFTER", (0, 0), (-2, -1), 0.25, COLOR_BORDER),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 8),
        ("RIGHTPADDING", (0, 0), (-1, -1), 8),
        ("TOPPADDING", (0, 0), (-1, -1), 7),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
    ]))
    return table


def _metric_cell(label: str, value: str, styles) -> Paragraph:
    return Paragraph(
        f'<font name="{FONT_DEFAULT}" size="7" color="#64748b">{_esc(label).upper()}</font>'
        f'<br/><font name="{FONT_BOLD}" size="11" color="#0f172a">{_esc(value)}</font>',
        styles["body"],
    )


def _override_documentation(data: RisikoprofilData, styles, *, advisor_annex: bool = False) -> Table:
    page_width, _ = PAGE_SIZE
    table_width = page_width - 24 * mm
    rows = [
        ["Übersteuerung", "Dokumentierter Stand"],
        # H285-07: berechnet und wirksam nebeneinander (nur Profilnamen; interne
        # Punktewerte stehen bewusst nicht im Kundendokument).
        [
            "Berechnetes Risikoprofil (gemäss Fragebogen)",
            getattr(data, "calculated_profile_label", None) or "Nicht dokumentiert",
        ],
        [
            "Übersteuertes Risikoprofil (wirksam)",
            data.risk_profile_label or "Nicht definiert",
        ],
        ["Begründung", data.override_reason or "Nicht dokumentiert"],
        [
            "Kundenbestätigung",
            "Ja" if data.override_client_confirmed else "Noch nicht dokumentiert",
        ],
        [
            "Warnhinweis",
            "Zugestellt" if data.override_warning_delivered else "Noch nicht dokumentiert",
        ],
        (["Override-Entscheid", _decision_reference_text(data)] if advisor_annex
         else ["Entscheid zur Übersteuerung", customer_decision_reference_text(data)]),
    ]
    table = Table(
        [[Paragraph(_esc(str(left)), styles["body"]), Paragraph(_esc(str(right)), styles["body"])]
         for left, right in rows],
        colWidths=[table_width * 0.32, table_width * 0.68],
    )
    table.setStyle(TableStyle([
        ("FONTNAME", (0, 0), (-1, 0), FONT_BOLD),
        ("BACKGROUND", (0, 0), (-1, 0), COLOR_TABLE_HEADER_BG),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.HexColor("#475569")),
        ("BOX", (0, 0), (-1, -1), 0.5, COLOR_BORDER),
        ("LINEBELOW", (0, 0), (-1, -2), 0.25, COLOR_BORDER),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 6),
        ("RIGHTPADDING", (0, 0), (-1, -1), 6),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
    ]))
    return table


def signoff_lines_table(lines, styles, *, advisor_annex: bool = False) -> Table:
    """RISK-PROFILE-SIGNOFF-001: Signoff-/Decision-Referenz als Tabelle --
    von Risikoprofil- UND Beratungsprotokoll-PDF genutzt (eine Darstellung).

    KN7: im Kunden-PDF (Default) Kennungen gekürzt (UUID/Hash -> 8 Zeichen,
    «SHA-256 …» -> «Prüfsumme …»); volle Werte nur mit ``advisor_annex``."""
    page_width, _ = PAGE_SIZE
    table_width = page_width - 24 * mm
    shown = (lambda text: text) if advisor_annex else customer_reference_text
    table = Table(
        [[Paragraph(_esc(str(left)), styles["body"]), Paragraph(_esc(shown(str(right))), styles["body"])]
         for left, right in lines],
        colWidths=[table_width * 0.32, table_width * 0.68],
    )
    table.setStyle(TableStyle([
        ("BOX", (0, 0), (-1, -1), 0.5, COLOR_BORDER),
        ("LINEBELOW", (0, 0), (-1, -2), 0.25, COLOR_BORDER),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 6),
        ("RIGHTPADDING", (0, 0), (-1, -1), 6),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
    ]))
    return table


def customer_decision_reference_text(data: RisikoprofilData) -> str:
    """KN7: Kundenfassung des Override-Nachweises -- «Entscheid-Nr. <8 Zeichen>»
    und das Prüfergebnis in Worten, ohne volle ID/Hash und ohne Klassennamen."""
    if not data.override_decision_id:
        return "Kein Entscheid-Nachweis (Übersteuerung vor Einführung der Entscheid-Nummer erfasst)"
    status = (
        "Nachweis geprüft"
        if data.override_decision_verified
        else "Nachweis nicht bestätigt – Ihr Berater prüft den Entscheid"
    )
    # pk69c: keine Kennung beim Kunden (nur die Dokument-Nr. der Fusszeile).
    return f"Entscheid dokumentiert · {status}"


def _decision_reference_text(data: RisikoprofilData) -> str:
    """RISK-OVERRIDE-WRITE-BOUNDARY-001: Decision-ID + voller SHA-256 und das
    Ergebnis der Hash-Pruefung -- ein Abweichen wird sichtbar, nie still."""
    if not data.override_decision_id:
        return "Kein Decision-Nachweis (Altbestand vor RiskOverrideDecisionV1)"
    status = (
        "Hash verifiziert"
        if data.override_decision_verified
        else "Hash NICHT verifiziert -- Decision-Nachweis prüfen"
    )
    return (
        f"{data.override_decision_id} · SHA-256 {data.override_decision_hash or '-'} · {status}"
    )


def _section_title(text: str):
    style = heading_style()  # pk69e (A1182b P2-3)
    return Paragraph(
        f'<font name="{FONT_BOLD}" size="12" color="#0f172a">{_esc(text)}</font>',
        style,
    )


def _format_amount(value_rappen: int | None, currency: str = "CHF") -> str:
    if not value_rappen:
        return ""
    return format_amount_minor(value_rappen, currency or "CHF")


def _hint_style(styles):
    """Hinweistext im Kundendokument: mindestens 9 pt, lesbares Grau."""
    style = copy(styles["small"])
    style.fontSize, style.leading, style.textColor = 9, 12, colors.HexColor("#475569")
    return style
