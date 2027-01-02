"""BAND-DEVIATION-REASON-REQUIRED-001 (Produktentscheid 2026-10-14).

Kundendokument-Block "Abweichung vom Eignungsrahmen des Risikoprofils":
eine Mandatsbandbreite ausserhalb der Hausmatrix-Bandbreite des
Risikoprofils wird dem Kunden mit der Bandbreite der Strategie, Rahmen des
Risikoprofils und der dokumentierten Begruendung offengelegt. Geteilt von
Anlagestrategie-PDF und Beratungsentscheid (Contract-Sign-off), damit beide
Dokumente denselben Wortlaut tragen.
"""
from __future__ import annotations

from reportlab.lib import colors
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import KeepTogether, Paragraph, Spacer, Table, TableStyle

from services.pdf.components.header import _esc
from core.customer_terms import band_deviation_texts
from core.presentation_rounding import allocation_pct_texts, band_pct_texts
from services.pdf.styles import (
    COLOR_BORDER,
    COLOR_TEXT,
    COLOR_TEXT_LIGHT,
    FONT_BOLD,
    FONT_DEFAULT,
    PAGE_SIZE,
)

BAND_DEVIATION_HEADING = "Abweichung vom Eignungsrahmen des Risikoprofils"
MISSING_REASON_TEXT = (
    "Keine Begründung dokumentiert. Ohne dokumentierte Begründung kann die "
    "Empfehlung nicht freigegeben werden."
)


def _band(deviation: dict, lo_key: str, hi_key: str, shown: dict, targets: dict) -> str:
    """pk69i (A1182f P2-B): dieselbe Bandregel wie die Bandtabelle desselben
    Dokuments (band_pct_texts: Aussenrundung, Punktband = angezeigte Zielquote)."""
    bucket = str(deviation.get("bucket") or "")
    return " – ".join(band_pct_texts(shown.get(bucket), targets.get(bucket),
                                     int(deviation.get(lo_key) or 0), int(deviation.get(hi_key) or 0)))


def _style(name: str, *, bold: bool = False, size: float = 8.5, color=COLOR_TEXT) -> ParagraphStyle:
    return ParagraphStyle(
        name,
        fontName=FONT_BOLD if bold else FONT_DEFAULT,
        fontSize=size,
        leading=size * 1.35,
        textColor=color,
        spaceAfter=0,
    )


def make_band_deviation_section(
    deviations: list | None,
    *,
    profile_label: str | None,
    reason: str | None,
    width: float | None = None,
    agreed: bool = False,
    target_allocation_bps: dict | None = None,
) -> list:
    """Flowables fuer den Offenlegungsblock; leere Liste ohne Abweichung.
    pk69e (A1182b P2-4): «mit Ihnen vereinbart» nur mit ``agreed`` (der Kunde
    hat diese Fassung unterschrieben, ctx.strategy_wording_agreed); sonst
    neutral (customer_terms.band_deviation_texts)."""
    rows_in = [d for d in (deviations or []) if isinstance(d, dict)]
    if not rows_in:
        return []
    total_width = width or (PAGE_SIZE[0] - 24 * mm)
    profile = profile_label or "dokumentiertes Risikoprofil"

    title = Paragraph(_esc(BAND_DEVIATION_HEADING), _style("BandDevTitle", bold=True, size=10))
    intro_text, band_column = band_deviation_texts(agreed, profile)
    intro = Paragraph(_esc(intro_text), _style("BandDevIntro", size=9, color=COLOR_TEXT_LIGHT))  # pk69e P3-5: 9 pt

    table_rows = [["Anlageklasse", band_column, "Rahmen des Risikoprofils"]]
    targets = {str(k): int(v or 0) for k, v in (target_allocation_bps or {}).items()}
    shown = allocation_pct_texts(targets) if targets else {}
    for deviation in rows_in:
        table_rows.append([
            str(deviation.get("bucket_label") or deviation.get("bucket") or "-"),
            # pk69e (A1182b P3-4): ein Bandbreitenformat («76.0 % – 85.0 %»).
            _band(deviation, "mandate_min_bps", "mandate_max_bps", shown, targets),
            _band(deviation, "house_min_bps", "house_max_bps", shown, targets),
        ])
    table = Table(
        table_rows,
        colWidths=[(total_width - 20) * f for f in (0.34, 0.33, 0.33)],
        repeatRows=1,
    )
    table.setStyle(TableStyle([
        ("FONTNAME", (0, 0), (-1, 0), FONT_BOLD),
        ("FONTNAME", (0, 1), (-1, -1), FONT_DEFAULT),
        ("FONTSIZE", (0, 0), (-1, 0), 7.5),
        ("FONTSIZE", (0, 1), (-1, -1), 8.5),
        ("TEXTCOLOR", (0, 0), (-1, 0), COLOR_TEXT_LIGHT),
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#f1f5f9")),
        ("LINEBELOW", (0, 0), (-1, 0), 0.8, COLOR_BORDER),
        ("LINEBELOW", (0, 1), (-1, -1), 0.3, COLOR_BORDER),
        ("LEFTPADDING", (0, 0), (-1, -1), 6),
        ("RIGHTPADDING", (0, 0), (-1, -1), 6),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
    ]))

    reason_text = (reason or "").strip()
    reason_para = Paragraph(
        f'<font name="{FONT_BOLD}">Begründung: </font>'
        + _esc(reason_text or MISSING_REASON_TEXT),
        _style("BandDevReason", size=8.5),
    )

    panel = Table(
        [[title], [intro], [Spacer(1, 2 * mm)], [table], [Spacer(1, 2 * mm)], [reason_para]],
        colWidths=[total_width],
    )
    panel.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#fbf4df")),
        ("LINEBEFORE", (0, 0), (0, -1), 2.2, colors.HexColor("#8a6718")),
        ("LEFTPADDING", (0, 0), (-1, -1), 10),
        ("RIGHTPADDING", (0, 0), (-1, -1), 10),
        ("TOPPADDING", (0, 0), (-1, -1), 3),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
    ]))
    return [Spacer(1, 4 * mm), KeepTogether([panel])]
