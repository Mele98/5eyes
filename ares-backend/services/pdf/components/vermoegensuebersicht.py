"""Sprint 14 Phase 2: Vermoegensuebersicht (Beratungsvermoegen + Anderes).

Hierarchische Tabelle mit Asset-Class-Gruppen + Subtotale + Total.
Vorlage-Seite 11 der User-Referenz.
"""
from __future__ import annotations

from typing import Iterable, Mapping

from reportlab.lib.units import mm
from reportlab.platypus import KeepTogether, Paragraph, Spacer, Table, TableStyle

from core.customer_terms import mandate_role_texts
from services.pdf.components.header import _esc
from core.bucket_apportionment import apportion_weights_bps
from core.presentation_rounding import allocation_pct_texts, format_minor_number, sub_allocation_pct_texts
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
#: H-350 A3: eine Genauigkeit fuer Anteile im Dokument (wie Grafik und Tabellen).
PCT_DECIMALS = 1
TOTAL_PCT_TEXT = "100.0 %"
ZERO_PCT_TEXT = "0.0 %"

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
    mandate_type: str | None = None,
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

    flowables.append(_make_advisory_table(pos_list, base_currency, mandate_role_texts(mandate_type)))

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


def _make_advisory_table(positions: list, currency: str, roles: Mapping | None = None):
    """Hierarchische Tabelle: pro Bucket Sub-Klassen + Subtotal, am Ende Grand-Total."""
    roles = roles or mandate_role_texts(None)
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

    rows = [[roles["wealth_label"], f"Betrag ({currency})", "Anteil"]]  # pk69i P2-A
    # H-350 A3 (P2-2): Anteile mit derselben Genauigkeit wie die Grafiken der
    # Vermögensstruktur (0.1 %), gemeinsam apportioniert (grösster Rest):
    # Klassen summieren sichtbar auf 100.0 %, Unterklassen auf ihre Klasse.
    order = [b for b in BUCKET_ORDER if by_bucket.get(b)] + sorted(set(by_bucket) - set(BUCKET_ORDER))
    totals = {b: sum(by_bucket[b].values()) for b in order}
    keys = [(b, sub) for b in order for sub in by_bucket[b]]
    flat_bps = apportion_weights_bps({k: by_bucket[k[0]][k[1]] for k in keys}, keys) if grand_total > 0 \
        else {k: 0 for k in keys}
    sub_bps = {b: {sub: flat_bps[(b, sub)] for sub in by_bucket[b]} for b in order}
    bucket_bps = {b: sum(sub_bps[b].values()) for b in order}
    bucket_texts = allocation_pct_texts(bucket_bps, decimals=PCT_DECIMALS)

    for bucket in order:
        subs = by_bucket.get(bucket, {})
        if not subs:
            continue
        bucket_total = totals[bucket]
        sub_texts = sub_allocation_pct_texts(bucket_texts[bucket], sub_bps[bucket], bucket_bps[bucket],
                                             decimals=PCT_DECIMALS) if bucket_bps[bucket] > 0 else {}
        # Sub-Zeilen
        for sub, amt in sorted(subs.items(), key=lambda kv: -kv[1]):
            rows.append([
                Paragraph(
                    f'<font color="#475569">  {_esc(sub)}</font>',
                    _para_cell(),
                ),
                _format_amount(amt, currency),
                sub_texts.get(sub, ZERO_PCT_TEXT),
            ])
        # Subtotal-Zeile
        rows.append([
            Paragraph(
                f'<font name="{FONT_BOLD}">{_esc(BUCKET_TOTAL_LABELS.get(bucket, asset_class_label(bucket)))}</font>',
                _para_cell(),
            ),
            Paragraph(f'<b>{_format_amount(bucket_total, currency)}</b>', _para_cell_right()),
            Paragraph(f'<b>{bucket_texts[bucket]}</b>', _para_cell_right()),
        ])

    # Grand Total
    rows.append([
        Paragraph(f'<font name="{FONT_BOLD}">{_esc(roles["wealth_total_label"])}</font>', _para_cell()),
        Paragraph(f'<b>{_format_amount(grand_total, currency)}</b>', _para_cell_right()),
        Paragraph(f'<b>{TOTAL_PCT_TEXT}</b>', _para_cell_right()),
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
