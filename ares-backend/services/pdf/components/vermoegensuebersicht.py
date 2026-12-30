"""Sprint 14 Phase 2: Vermoegensuebersicht (Beratungsvermoegen + Anderes).

Hierarchische Tabelle mit Asset-Class-Gruppen + Subtotale + Total.
Vorlage-Seite 11 der User-Referenz.
"""
from __future__ import annotations

from typing import Iterable, Mapping

from reportlab.lib.units import mm
from reportlab.platypus import KeepTogether, Paragraph, Spacer, Table, TableStyle

from services.pdf.components.header import _esc
from core.presentation_rounding import format_minor_number, format_pct_value, split_largest_remainder
from services.pdf.styles import (
    COLOR_BORDER,
    COLOR_TABLE_HEADER_BG,
    COLOR_TEXT,
    COLOR_TEXT_LIGHT,
    FONT_BOLD,
    FONT_DEFAULT,
    FONT_SIZE_TABLE,
    FONT_SIZE_TABLE_HEADER,
    PAGE_SIZE,
    asset_class_label,
    make_paragraph_styles,
)

BUCKET_ORDER = ("liquidity", "bonds", "equities", "real_estate", "alternatives")
BUCKET_TOTAL_LABELS = {
    "liquidity": "Total Liquidität",
    "bonds": "Total Obligationen",
    "equities": "Total Aktien",
    "real_estate": "Total Immobilien",
    "alternatives": "Total Alternative Anlagen",
}


def make_vermoegensuebersicht_section(
    advisory_positions: Iterable[Mapping],
    other_wealth_positions: Iterable[Mapping] | None = None,
    *,
    base_currency: str = "CHF",
) -> list:
    """Returns Flowables: Section-Title + Beratungsvermoegen-Tabelle +
    optional Anderes-Vermoegen-Tabelle.

    advisory_positions: List of {asset_class, sub_asset_class, current_amount_rappen}
    other_wealth_positions: List of {label, amount_rappen, kind}
    """
    flowables: list = []
    styles = make_paragraph_styles()

    flowables.append(_section_title("Vermögensübersicht"))

    pos_list = list(advisory_positions or [])
    other_list = list(other_wealth_positions or [])

    if not pos_list:
        flowables.append(Paragraph(
            f'<font name="{FONT_DEFAULT}" size="9" color="#94a3b8"><i>'
            f'Noch keine Vermögenspositionen erfasst.</i></font>',
            styles["small_muted"],
        ))
        return flowables

    flowables.append(_make_advisory_table(pos_list, base_currency))

    if other_list:
        # Sprint 14 Phase 3 Fix B8: KeepTogether sonst splittet sich Total-Zeile
        flowables.append(Spacer(1, 4 * mm))
        flowables.append(KeepTogether([
            Paragraph(
                f'<font name="{FONT_BOLD}" size="10" color="#0f172a">Anderes Vermögen</font>',
                styles["body"],
            ),
            _make_other_wealth_table(other_list, base_currency),
        ]))

    return flowables


def _make_advisory_table(positions: list, currency: str):
    """Hierarchische Tabelle: pro Bucket Sub-Klassen + Subtotal, am Ende Grand-Total."""
    # Aggregation
    by_bucket: dict[str, dict[str, int]] = {}
    grand_total = 0
    for p in positions:
        ac = str(p.get("asset_class", "") or "").lower()
        sub = str(p.get("sub_asset_class", "") or ac or "—")
        amt = int(p.get("current_amount_rappen", 0) or 0)
        if amt == 0:
            continue
        by_bucket.setdefault(ac, {})
        by_bucket[ac][sub] = by_bucket[ac].get(sub, 0) + amt
        grand_total += amt

    rows = [["Beratungsvermögen", f"Betrag ({currency})", "Anteil"]]
    hundredths = _shown_hundredths(by_bucket)

    for bucket in BUCKET_ORDER:
        subs = by_bucket.get(bucket, {})
        if not subs:
            continue
        bucket_total = sum(subs.values())
        # Sub-Zeilen
        for sub, amt in sorted(subs.items(), key=lambda kv: -kv[1]):
            pct = (hundredths[(bucket, sub)] / 100 if hundredths
                   else (amt / grand_total * 100) if grand_total > 0 else 0)
            rows.append([
                Paragraph(
                    f'<font color="#475569">  {_esc(sub)}</font>',
                    _para_cell(),
                ),
                _format_amount(amt, currency),
                format_pct_value(pct, decimals=2),
            ])
        # Subtotal-Zeile
        bucket_pct = (hundredths[bucket] / 100 if hundredths
                      else (bucket_total / grand_total * 100) if grand_total > 0 else 0)
        rows.append([
            Paragraph(
                f'<font name="{FONT_BOLD}">{_esc(BUCKET_TOTAL_LABELS.get(bucket, asset_class_label(bucket)))}</font>',
                _para_cell(),
            ),
            Paragraph(f'<b>{_format_amount(bucket_total, currency)}</b>', _para_cell_right()),
            Paragraph(f'<b>{format_pct_value(bucket_pct, decimals=2)}</b>', _para_cell_right()),
        ])

    # Grand Total
    rows.append([
        Paragraph(f'<font name="{FONT_BOLD}">Total Beratungsvermögen</font>', _para_cell()),
        Paragraph(f'<b>{_format_amount(grand_total, currency)}</b>', _para_cell_right()),
        Paragraph('<b>100.00 %</b>', _para_cell_right()),
    ])

    page_width, _ = PAGE_SIZE
    table_width = page_width - 24 * mm
    table = Table(rows, colWidths=[table_width * 0.55, table_width * 0.25, table_width * 0.20], repeatRows=1)
    table.setStyle(TableStyle([
        ("FONTNAME", (0, 0), (-1, 0), FONT_BOLD),
        ("FONTSIZE", (0, 0), (-1, 0), FONT_SIZE_TABLE_HEADER),
        ("FONTSIZE", (0, 1), (-1, -1), FONT_SIZE_TABLE),
        ("BACKGROUND", (0, 0), (-1, 0), COLOR_TABLE_HEADER_BG),
        ("TEXTCOLOR", (0, 0), (-1, 0), COLOR_TEXT_LIGHT),
        ("LINEBELOW", (0, 0), (-1, 0), 0.8, COLOR_BORDER),
        ("LINEABOVE", (0, -1), (-1, -1), 1.0, COLOR_BORDER),
        ("BACKGROUND", (0, -1), (-1, -1), COLOR_TABLE_HEADER_BG),
        ("ALIGN", (1, 0), (-1, -1), "RIGHT"),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING", (0, 0), (-1, -1), 3),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
        ("LEFTPADDING", (0, 0), (-1, -1), 6),
        ("RIGHTPADDING", (0, 0), (-1, -1), 6),
    ]))
    return table


def _shown_hundredths(by_bucket: dict[str, dict[str, int]]) -> dict:
    """W4h4 (A1188-08): Anteile in Hundertstel-Prozent, zweistufig nach groesstem
    Rest -- Klassen-Totale summieren auf 100.00 %, die Zeilen jeder Klasse auf
    ihr angezeigtes Total (vorher 16.67 % + 6.67 % neben «Total 23.33 %»).
    Leer (Rohrechnung) bei negativen Betraegen oder unbekannter Klasse."""
    buckets = [b for b in BUCKET_ORDER if by_bucket.get(b)]
    if (not buckets or set(by_bucket) - set(BUCKET_ORDER)
            or any(a < 0 for b in buckets for a in by_bucket[b].values())):
        return {}
    totals = [sum(by_bucket[b].values()) for b in buckets]
    out: dict = {}
    for bucket, share in zip(buckets, split_largest_remainder(10000, totals, buckets)):
        out[bucket] = share
        subs = list(by_bucket[bucket])
        for sub, part in zip(subs, split_largest_remainder(share, [by_bucket[bucket][s] for s in subs], subs)):
            out[(bucket, sub)] = part
    return out


def _make_other_wealth_table(positions: list, currency: str):
    """Anderes Vermoegen NETTO: Verbindlichkeiten (``is_liability``) werden
    mit Minuszeichen gelistet und vom Total abgezogen -- dieselbe Rechnung wie
    die App ("Total Anderes (netto)" = Aktiven - Verbindlichkeiten).

    Live-Test 2026-11 H1: vorher wurde jede Zeile positiv summiert und eine
    Hypothek erhoehte das ausgewiesene Vermoegen.
    """
    rows = [["Anderes Vermögen", f"Betrag ({currency})"]]
    total = 0
    for p in positions:
        label = str(p.get("label", "—") or "—")
        amt = abs(int(p.get("amount_rappen", 0) or 0))
        if amt == 0:
            continue
        signed = -amt if p.get("is_liability") else amt
        total += signed
        rows.append([_esc(label), _format_signed_amount(signed, currency)])
    rows.append([
        Paragraph(f'<font name="{FONT_BOLD}">Total Anderes Vermögen (netto)</font>', _para_cell()),
        Paragraph(f'<b>{_format_signed_amount(total, currency)}</b>', _para_cell_right()),
    ])

    page_width, _ = PAGE_SIZE
    table_width = page_width - 24 * mm
    table = Table(rows, colWidths=[table_width * 0.65, table_width * 0.35])
    table.setStyle(TableStyle([
        ("FONTNAME", (0, 0), (-1, 0), FONT_BOLD),
        ("FONTSIZE", (0, 0), (-1, -1), FONT_SIZE_TABLE),
        ("BACKGROUND", (0, 0), (-1, 0), COLOR_TABLE_HEADER_BG),
        ("TEXTCOLOR", (0, 0), (-1, 0), COLOR_TEXT_LIGHT),
        ("LINEBELOW", (0, 0), (-1, 0), 0.6, COLOR_BORDER),
        ("LINEABOVE", (0, -1), (-1, -1), 0.8, COLOR_BORDER),
        ("ALIGN", (1, 0), (-1, -1), "RIGHT"),
        ("TOPPADDING", (0, 0), (-1, -1), 3),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
        ("LEFTPADDING", (0, 0), (-1, -1), 6),
        ("RIGHTPADDING", (0, 0), (-1, -1), 6),
    ]))
    return table


def _format_amount(rappen: int, currency: str = "CHF") -> str:
    # Bugfix 2026-08-07 (CEO/CFO/CIO-Audit): rappen ist bereits in
    # mandate.base_currency (siehe portfolio_engine._load_allocation_inputs).
    # Kein zweites convert_rappen("CHF"->currency) -- sonst doppelte FX-Konvertierung.
    return format_minor_number(rappen)


def _format_signed_amount(rappen: int, currency: str = "CHF") -> str:
    """Wie ``_format_amount``, negative Betraege mit typografischem Minus."""
    if rappen < 0:
        return "−" + _format_amount(-rappen, currency)
    return _format_amount(rappen, currency)


def _section_title(text: str):
    style = make_paragraph_styles()["section_title"]
    return Paragraph(
        f'<font name="{FONT_BOLD}" size="12" color="#0f172a">{_esc(text)}</font>',
        style,
    )


def _para_cell_right():
    """N-858-5: Betragszellen der Total-Zeilen rechtsbuendig wie die Spalte
    (Paragraph-Zellen ignorieren das ALIGN der Tabelle)."""
    from reportlab.lib.enums import TA_RIGHT
    style = _para_cell()
    style.alignment = TA_RIGHT
    return style


def _para_cell():
    from reportlab.lib.styles import ParagraphStyle
    return ParagraphStyle(
        "VermCell",
        fontName=FONT_DEFAULT,
        fontSize=FONT_SIZE_TABLE,
        leading=11,
        spaceAfter=0,
    )
