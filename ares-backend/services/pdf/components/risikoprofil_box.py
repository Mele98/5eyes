"""Sprint 11: Risikoprofil-Box mit grossem Score + Detail-Metrics.

Frontend-Vorlage:
    [Score X / 10]   [Risikoprofil: <Label>]
                     [Anlagehorizont: X Jahre]
                     [Mandat: <Typ>]
"""
from __future__ import annotations

from reportlab.lib import colors
from reportlab.lib.units import mm
from reportlab.platypus import KeepTogether, Paragraph, Spacer, Table, TableStyle

from core.customer_terms import (  # PK-27: Risikobudget unter der Box
    RISK_BUDGET_ALLOWED_LABEL,
    RISK_BUDGET_ALLOWED_SUB,
    RISK_BUDGET_HEADROOM_LABEL,
    RISK_BUDGET_HEADROOM_SUB,
    RISK_BUDGET_NO_DERIVATION_TEXT,
    RISK_BUDGET_NOTE_TEXT,
    RISK_BUDGET_STATE_TEXT,
    RISK_BUDGET_TABLE_HEADER,
    RISK_BUDGET_TITLE,
    RISK_BUDGET_TOTAL_LABEL,
    RISK_BUDGET_USED_LABEL,
    RISK_BUDGET_USED_SUB,
    STRESS_BUCKET_LABELS,
)
from core.presentation_rounding import format_bps_as_pct
from services.pdf.components.header import _esc
from services.pdf.styles import (
    COLOR_BORDER,
    COLOR_METRIC_BG,
    COLOR_PRIMARY,
    COLOR_TABLE_HEADER_BG,
    COLOR_TEXT,
    COLOR_TEXT_LIGHT,
    FONT_BOLD,
    FONT_DEFAULT,
    FONT_SIZE_HEADING,
    PAGE_SIZE,
    make_paragraph_styles,
)


def make_risikoprofil_box(
    *,
    score_x10: int | None,
    profile_label: str | None,
    horizon_years: int | None,
    mandate_type: str | None,
    is_overridden: bool = False,
    override_reason: str | None = None,
) -> list:
    """Returns Flowables: Section-Title + Risikoprofil-Box ohne interne Punkte."""
    if score_x10 is None and not profile_label and not is_overridden:
        return []

    styles = make_paragraph_styles()
    flowables = [_section_title("Risikoprofil")]

    page_width, _ = PAGE_SIZE
    box_width = page_width - 24 * mm

    left_content = []
    if profile_label:
        left_content.append(Paragraph(
            f'<para align="center"><font name="{FONT_DEFAULT}" size="7" color="#64748b">'
            f'RISIKOPROFIL</font></para>',
            _para_size(7, after=2),
        ))
        left_content.append(Paragraph(
            f'<para align="center"><font name="{FONT_BOLD}" size="16" color="#0f172a">'
            f'{_esc(profile_label)}</font></para>',
            _para_size(16, after=0),
        ))
    else:
        # Sprint U-15 (2026-06-06): Editorial-Bold via TTF (Inter-SemiBold)
        left_content.append(Paragraph(
            f'<para align="center"><font name="{FONT_BOLD}" size="12" color="#64748b">'
            f'Nicht definiert</font></para>',
            _para_size(12, after=0),
        ))

    right_content = []
    if horizon_years:
        right_content.append(Paragraph(
            f'<font name="{FONT_DEFAULT}" size="7" color="#64748b">ANLAGEHORIZONT (RISIKOPROFIL)</font>',
            _para_size(7, after=1),
        ))
        right_content.append(Paragraph(
            f'<font name="{FONT_BOLD}" size="11" color="#0f172a">{horizon_years} Jahre</font>',
            _para_size(11, after=4),
        ))
    if mandate_type:
        right_content.append(Paragraph(
            f'<font name="{FONT_DEFAULT}" size="7" color="#64748b">MANDAT</font>',
            _para_size(7, after=1),
        ))
        right_content.append(Paragraph(
            f'<font name="{FONT_BOLD}" size="11" color="#0f172a">{_esc(mandate_type)}</font>',
            _para_size(11, after=4 if is_overridden else 0),
        ))
    if is_overridden:
        reason = (override_reason or "").strip()
        note = "Das Risikoprofil wurde manuell übersteuert."
        if reason:
            note += f" Begründung: {reason}"
        right_content.append(Paragraph(
            f'<font name="{FONT_DEFAULT}" size="7" color="#64748b">MANUELLE ÜBERSTEUERUNG</font>',
            _para_size(7, after=1),
        ))
        right_content.append(Paragraph(
            f'<font name="{FONT_BOLD}" size="9" color="#92400e">{_esc(note)}</font>',
            _para_size(9, after=0),
        ))

    composite = Table(
        [[left_content, right_content]],
        # PK-27 G5: 58 mm brach «Wachstumsorientiert» (57.5 mm + 2 x 10 pt Rand) um;
        # 82 mm fassen das laengste Profil (60 mm) samt Rand.
        colWidths=[82 * mm, box_width - 82 * mm],
    )
    composite.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), COLOR_METRIC_BG),
        ("BOX", (0, 0), (-1, -1), 0.5, COLOR_BORDER),
        ("LINEAFTER", (0, 0), (0, -1), 0.5, COLOR_BORDER),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("LEFTPADDING", (0, 0), (-1, -1), 10),
        ("RIGHTPADDING", (0, 0), (-1, -1), 10),
        ("TOPPADDING", (0, 0), (-1, -1), 10),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 10),
    ]))
    flowables.append(composite)
    return flowables


def _section_title(text: str):
    style = make_paragraph_styles()["section_title"]
    return Paragraph(
        f'<font color="#475569" size="9"><b>{_esc(text).upper()}</b></font>',
        style,
    )


def _para_style_compact(line_after: float = 0):
    from reportlab.lib.styles import ParagraphStyle
    return ParagraphStyle(
        "RpBoxLine",
        fontName=FONT_DEFAULT,
        fontSize=9,
        leading=11,
        spaceAfter=line_after,
    )


def _para_size(size: int, *, after: float = 0):
    """Sprint 14 Phase 3: leading=~1.25x fontSize sonst Overlap."""
    from reportlab.lib.styles import ParagraphStyle
    return ParagraphStyle(
        f"RpBoxSize{size}",
        fontName=FONT_DEFAULT,
        fontSize=size,
        leading=max(size * 1.25, 9),
        spaceAfter=after,
    )


# ---------------------------------------------------------------- PK-27 (H-323 B4)
# Risikobudget «genutzt gegenueber zulaessig» direkt unter der Risikoprofil-Box.
# Nur Darstellung: alle Werte aus
# services.portfolio_engine_house_matrix.risk_budget_disclosure (gespeicherte
# Soll-Allokation); keine Formel hier.

def _rb_pct(bps: int) -> str:
    return format_bps_as_pct(int(bps), decimals=2)


def make_risk_budget_section(disclosure: dict | None) -> list:
    """Titel, Zustandssatz, links die drei Werte untereinander, rechts die
    Herleitung je Anlageklasse (Querformat: nebeneinander, damit die Sektion
    auf der Seite des Risikoprofils bleibt)."""
    if not disclosure:
        return []
    styles = make_paragraph_styles()
    page_width, _ = PAGE_SIZE
    width = page_width - 24 * mm
    out: list = [Spacer(1, 5 * mm), Paragraph(
        f'<font color="#475569" size="9"><b>{_esc(RISK_BUDGET_TITLE).upper()}</b></font>',
        styles["section_title"],
    ), Paragraph(_esc(RISK_BUDGET_STATE_TEXT[disclosure["state"]]), styles["body"]), Spacer(1, 2 * mm)]
    metrics = Table(
        [[_rb_metric(RISK_BUDGET_ALLOWED_LABEL, _rb_pct(disclosure["allowed_bps"]), RISK_BUDGET_ALLOWED_SUB)],
         [_rb_metric(RISK_BUDGET_USED_LABEL, _rb_pct(disclosure["used_bps"]), RISK_BUDGET_USED_SUB)],
         [_rb_metric(RISK_BUDGET_HEADROOM_LABEL, _rb_pct(max(0, disclosure["headroom_bps"])), RISK_BUDGET_HEADROOM_SUB)]],
        colWidths=[width * 0.30],
    )
    metrics.setStyle(TableStyle([
        ("BOX", (0, 0), (-1, -1), 0.5, COLOR_BORDER),
        ("LINEBELOW", (0, 0), (-1, -2), 0.25, COLOR_BORDER),
        ("LEFTPADDING", (0, 0), (-1, -1), 8),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
    ]))
    rows = disclosure.get("rows")
    right_width = width * 0.68
    if rows is None:
        right = [Paragraph(_esc(RISK_BUDGET_NO_DERIVATION_TEXT), styles["body"])]
    else:
        body = [[_rb_cell(text, bold=True, right=index > 0) for index, text in enumerate(RISK_BUDGET_TABLE_HEADER)]]
        for row in rows:
            body.append([
                _rb_cell(STRESS_BUCKET_LABELS.get(row["bucket"], row["bucket"])),
                _rb_cell(_rb_pct(row["weight_bps"]), right=True),
                _rb_cell(_rb_pct(row["risky_fraction_bps"]), right=True),
                _rb_cell(_rb_pct(row["contribution_bps"]), right=True),
            ])
        body.append([_rb_cell(RISK_BUDGET_TOTAL_LABEL, bold=True), _rb_cell(""), _rb_cell(""),
                     _rb_cell(_rb_pct(sum(r["contribution_bps"] for r in rows)), right=True, bold=True)])
        table = Table(body, colWidths=[right_width * f for f in (0.30, 0.18, 0.32, 0.20)], repeatRows=1)
        table.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), COLOR_TABLE_HEADER_BG),
            ("LINEBELOW", (0, 0), (-1, -2), 0.25, COLOR_BORDER),
            ("LINEABOVE", (0, -1), (-1, -1), 0.8, COLOR_BORDER),
            ("TOPPADDING", (0, 0), (-1, -1), 2),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 2),
        ]))
        right = [table, Spacer(1, 1.5 * mm), Paragraph(
            f'<font size="9" color="#334155">{_esc(RISK_BUDGET_NOTE_TEXT)}</font>', styles["body"])]
    layout = Table([[metrics, right]], colWidths=[width * 0.32, right_width])
    layout.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 0),
        ("RIGHTPADDING", (0, 0), (-1, -1), 0),
        ("TOPPADDING", (0, 0), (-1, -1), 0),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
    ]))
    out.append(KeepTogether([layout]))
    return out


def _rb_metric(label: str, value: str, sub: str) -> list:
    from reportlab.lib.styles import ParagraphStyle

    def _ps(size, leading, after=0):
        return ParagraphStyle("RiskBudget", fontName=FONT_DEFAULT, fontSize=size, leading=leading, spaceAfter=after)

    return [
        Paragraph(f'<font size="7" color="#64748b"><b>{_esc(label).upper()}</b></font>', _ps(7, 9, 1)),
        Paragraph(f'<font name="{FONT_BOLD}" size="13" color="#0f172a">{_esc(value)}</font>', _ps(13, 16, 1)),
        Paragraph(f'<font size="7" color="#94a3b8"><i>{_esc(sub)}</i></font>', _ps(7, 9)),
    ]


def _rb_cell(text: str, *, right: bool = False, bold: bool = False) -> Paragraph:
    font = FONT_BOLD if bold else FONT_DEFAULT
    align = ' align="right"' if right else ""
    return Paragraph(f'<para{align}><font name="{font}" size="9">{_esc(text)}</font></para>',
                     make_paragraph_styles()["body"])
