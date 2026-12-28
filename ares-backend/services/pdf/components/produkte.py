"""Sprint 11: Umsetzung in Produkte (ISIN-Tabelle + Metric-Boxes).

Frontend-Vorlage:
- 4 Metric-Boxes oben: Produkte (Count), Zielvolumen, Gewichtete TER, Waehrungen
- 6-Spalten-Tabelle: Produkt+ISIN, Subklasse, Soll%, Zielwert, CCY, TER
- Fallback-Text wenn keine Produkte
"""
from __future__ import annotations

from typing import Iterable, Mapping

from reportlab.lib import colors
from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, Spacer, Table, TableStyle

from services.pdf.components.header import _esc
from core.presentation_rounding import allocation_pct_texts, apportion_percent_bps, format_amount_minor, format_bps_as_pct
from services.pdf.styles import (
    COLOR_BORDER,
    COLOR_METRIC_BG,
    COLOR_TABLE_HEADER_BG,
    COLOR_TEXT,
    COLOR_TEXT_LIGHT,
    FONT_BOLD,
    FONT_DEFAULT,
    FONT_SIZE_METRIC_LABEL,
    FONT_SIZE_METRIC_VALUE,
    FONT_SIZE_SMALL,
    FONT_SIZE_TABLE,
    FONT_SIZE_TABLE_HEADER,
    PAGE_SIZE,
    asset_class_color,
    asset_class_label,
    make_paragraph_styles,
)

BUCKET_ORDER = ("liquidity", "bonds", "equities", "real_estate", "alternatives")

FALLBACK_TEXT = (
    "Keine aktuelle Produktempfehlung für die gültige Asset Allocation. "
    "Sobald das Portfolio für diese Allokation generiert wurde, erscheint hier die Produktliste mit ISIN, "
    "Zielgewicht, Zielwert, Währung und TER."
)


def make_produkte_section(
    products: Iterable[Mapping],
    *,
    base_currency: str = "CHF",
) -> list:
    """Returns Flowables: Section-Title + 4 Metric-Boxes + Tabelle ODER Fallback."""
    products_list = list(products or [])
    # PK-01: eigener Titel und Satz (die Liste kann neben Fonds auch
    # Einzeltitel, Anleihen und Liquiditaet enthalten).
    flowables = [_section_title("Produkte zur Umsetzung")]

    # Beschreibungs-Paragraph
    flowables.append(Paragraph(
        '<font name="' + FONT_DEFAULT + '" size="8.5" color="#475569">'
        'Mit diesen Produkten soll die Strategie zu Beginn umgesetzt werden, '
        'je mit Zielgewicht und Zielbetrag. Gewichte, Werte und die Auswahl '
        'der Produkte können sich im Lauf der Zeit ändern.'
        '</font>',
        make_paragraph_styles()["body"],
    ))

    if not products_list:
        flowables.append(Spacer(1, 3 * mm))
        flowables.append(Paragraph(
            f'<font name="{FONT_DEFAULT}" size="9" color="#94a3b8"><i>{_esc(FALLBACK_TEXT)}</i></font>',
            make_paragraph_styles()["small_muted"],
        ))
        return flowables

    # ---- Metric-Boxes ----
    flowables.append(_make_metric_boxes(products_list, base_currency))
    flowables.append(Spacer(1, 3 * mm))

    # ---- ISIN-Tabelle ----
    flowables.append(_make_isin_table(products_list, base_currency))
    return flowables


def _make_metric_boxes(products: list, base_currency: str):
    count = len(products)
    total_amount = sum(int(p.get("target_amount_rappen", 0) or 0) for p in products)
    # Weighted TER
    ter_sum_weighted = 0
    weight_sum = 0
    for p in products:
        w = int(p.get("target_weight_bps", 0) or 0)
        t = p.get("ter_bps")
        if w > 0 and t is not None:  # C-COMP-02: unbelegte TER ist nie 0
            ter_sum_weighted += w * int(t)
            weight_sum += w
    avg_ter = format_bps_as_pct(ter_sum_weighted / weight_sum, decimals=2) if weight_sum > 0 else "—"
    currencies = sorted({str(p.get("currency", "CHF") or "CHF") for p in products if p.get("currency")})

    boxes_data = [
        ("Produkte", str(count)),
        ("Zielvolumen", _format_amount(total_amount, base_currency)),
        ("Gewichtete TER", avg_ter),
        ("Währungen", ", ".join(currencies) if currencies else "—"),
    ]

    # 4 Boxen in einer Tabellen-Zeile
    box_paragraphs = []
    for label, value in boxes_data:
        box_paragraphs.append(_make_single_metric(label, value))

    page_width, _ = PAGE_SIZE
    table_width = page_width - 24 * mm
    box_width = (table_width - 3 * 3 * mm) / 4  # 3 Gaps von 3mm
    metric_table = Table(
        [box_paragraphs],
        colWidths=[box_width] * 4,
    )
    metric_table.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 0),
        ("RIGHTPADDING", (0, 0), (-1, -1), 3 * mm),
        ("TOPPADDING", (0, 0), (-1, -1), 0),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
    ]))
    return metric_table


def _make_single_metric(label: str, value: str, border_color=None):
    """Eine Metric-Box mit Border, Label oben, Value gross unten."""
    content = [
        Paragraph(
            f'<font color="#64748b" size="{FONT_SIZE_METRIC_LABEL}">'
            f'<b>{_esc(label).upper()}</b></font>',
            _para_compact(),
        ),
        Paragraph(
            f'<font name="{FONT_BOLD}" size="{FONT_SIZE_METRIC_VALUE}" color="#0f172a">'
            f'{_esc(value)}</font>',
            _para_compact(line_after=0),
        ),
    ]
    inner = Table([[c] for c in content], colWidths=[None])
    inner.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), COLOR_METRIC_BG),
        ("BOX", (0, 0), (-1, -1), 0.5, border_color or COLOR_BORDER),
        ("LEFTPADDING", (0, 0), (-1, -1), 6),
        ("RIGHTPADDING", (0, 0), (-1, -1), 6),
        ("TOPPADDING", (0, 0), (-1, -1), 5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
    ]))
    return inner


def _make_isin_table(products: list, base_currency: str):
    """Sprint 14 Phase 2: Asset-Class-Gruppierung mit Subtotal-Zeilen."""
    rows = [["Produkt", "Subklasse", "Soll", "Zielwert", "CCY", "TER"]]
    style_cmds = [
        ("FONTNAME", (0, 0), (-1, 0), FONT_BOLD),
        ("FONTSIZE", (0, 0), (-1, 0), FONT_SIZE_TABLE_HEADER),
        ("FONTSIZE", (0, 1), (-1, -1), FONT_SIZE_TABLE),
        ("FONTNAME", (0, 1), (-1, -1), FONT_DEFAULT),
        ("BACKGROUND", (0, 0), (-1, 0), COLOR_TABLE_HEADER_BG),
        ("TEXTCOLOR", (0, 0), (-1, 0), COLOR_TEXT_LIGHT),
        ("TEXTCOLOR", (0, 1), (-1, -1), COLOR_TEXT),
        ("LINEBELOW", (0, 0), (-1, 0), 0.8, COLOR_BORDER),
        ("ALIGN", (2, 0), (2, -1), "RIGHT"),
        ("ALIGN", (3, 0), (3, -1), "RIGHT"),
        ("ALIGN", (5, 0), (5, -1), "RIGHT"),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ("LEFTPADDING", (0, 0), (-1, -1), 5),
        ("RIGHTPADDING", (0, 0), (-1, -1), 5),
    ]

    by_bucket: dict[str, list] = {}
    for p in products:
        ac = str(p.get("asset_class", "") or "").lower() or "alternatives"
        by_bucket.setdefault(ac, []).append(p)

    grand_weight_bps = 0
    grand_amount = 0
    # G7 N-894-02: Subtotale gemeinsam apportioniert (= Soll-Tabelle), Produktzeilen
    # auf den angezeigten Subtotal (Gleichstand: Unterklasse, Produktname, Position).
    class_bps = {
        b: sum(int(p.get("target_weight_bps", 0) or 0) for p in by_bucket.get(b, []))
        for b in BUCKET_ORDER if by_bucket.get(b)
    }
    class_text = allocation_pct_texts({b: v for b, v in class_bps.items() if v > 0})
    for bucket in BUCKET_ORDER:
        bucket_products = by_bucket.get(bucket, [])
        if not bucket_products:
            continue
        product_text: dict[int, str] = {}
        weighted = [(i, int(p.get("target_weight_bps", 0) or 0)) for i, p in enumerate(bucket_products)]
        weighted = [(i, w) for i, w in weighted if w > 0]
        if weighted and bucket in class_text:
            order = sorted(weighted, key=lambda iw: (str(bucket_products[iw[0]].get("sub_asset_class", "") or ""),
                                                     str(bucket_products[iw[0]].get("name", "") or ""), iw[0]))
            shown = apportion_percent_bps([w for _, w in order], 1,
                                          target_display=class_text[bucket].replace("%", "").strip())
            product_text = {i: f"{v} %" for (i, _), v in zip(order, shown)}

        # Gruppen-Header-Zeile (Bucket-Name in Farbe)
        color_hex = asset_class_color(bucket).hexval()[2:]
        header_idx = len(rows)
        rows.append([
            Paragraph(
                f'<font color="#{color_hex}" size="11">●</font>  '
                f'<font name="{FONT_BOLD}" size="{FONT_SIZE_TABLE_HEADER}" color="#0f172a">'
                f'{_esc(asset_class_label(bucket))}</font>',
                _para_compact(),
            ),
            "", "", "", "", "",
        ])
        style_cmds.append(("SPAN", (0, header_idx), (-1, header_idx)))
        style_cmds.append(("BACKGROUND", (0, header_idx), (-1, header_idx),
                           colors.HexColor("#f1f5f9")))
        style_cmds.append(("TOPPADDING", (0, header_idx), (-1, header_idx), 6))
        style_cmds.append(("BOTTOMPADDING", (0, header_idx), (-1, header_idx), 4))

        bucket_weight_bps = 0
        bucket_amount = 0
        for p_idx, p in enumerate(bucket_products):
            name = str(p.get("name", "—") or "—")
            isin = str(p.get("isin", "") or "")
            sub = str(p.get("sub_asset_class", "") or "")
            weight_bps = int(p.get("target_weight_bps", 0) or 0)
            amount = int(p.get("target_amount_rappen", 0) or 0)
            ccy = str(p.get("currency", "CHF") or "CHF")
            ter = p.get("ter_bps")  # C-COMP-02: None = nicht belegt
            provider = str(p.get("provider", "") or "")

            bucket_weight_bps += weight_bps
            bucket_amount += amount

            product_cell_parts = [f'<font name="{FONT_BOLD}">{_esc(name)}</font>']
            if isin:
                product_cell_parts.append(
                    f'<font color="#64748b" size="{FONT_SIZE_SMALL}">'
                    f'ISIN {_esc(isin)}{(" · "+_esc(provider)) if provider else ""}</font>'
                )
            rows.append([
                Paragraph("<br/>".join(product_cell_parts), _para_compact()),
                _esc(sub) if sub else "—",
                product_text.get(p_idx, format_bps_as_pct(weight_bps, decimals=1)) if weight_bps > 0 else "—",
                # target_amount_rappen ist CHF (base_currency) — NICHT in die Produkt-
                # Waehrung umrechnen, sonst summieren die Zeilen nicht auf Subtotal/
                # Total (die base_currency nutzen). Die Produkt-CCY steht separat.
                _format_amount(amount, base_currency) if amount > 0 else "—",
                ccy,
                format_bps_as_pct(ter, decimals=2) if ter is not None else "—",
            ])

        # Subtotal-Zeile
        sub_idx = len(rows)
        rows.append([
            Paragraph(
                f'<font name="{FONT_BOLD}">Subtotal {_esc(asset_class_label(bucket))}</font>',
                _para_compact(),
            ),
            "",
            class_text.get(bucket, format_bps_as_pct(bucket_weight_bps, decimals=1)) if bucket_weight_bps > 0 else "—",
            _format_amount(bucket_amount, base_currency) if bucket_amount > 0 else "—",
            "", "",
        ])
        style_cmds.append(("LINEABOVE", (0, sub_idx), (-1, sub_idx), 0.5, COLOR_BORDER))
        style_cmds.append(("BACKGROUND", (0, sub_idx), (-1, sub_idx),
                           colors.HexColor("#f8fafc")))
        style_cmds.append(("FONTNAME", (0, sub_idx), (-1, sub_idx), FONT_BOLD))

        grand_weight_bps += bucket_weight_bps
        grand_amount += bucket_amount

    # Grand-Total
    grand_idx = len(rows)
    rows.append([
        Paragraph(f'<font name="{FONT_BOLD}">Total Portfolio</font>', _para_compact()),
        "",
        f"{format_bps_as_pct(grand_weight_bps, decimals=1)}" if grand_weight_bps > 0 else "—",
        _format_amount(grand_amount, base_currency) if grand_amount > 0 else "—",
        "", "",
    ])
    style_cmds.append(("LINEABOVE", (0, grand_idx), (-1, grand_idx), 1.2, COLOR_BORDER))
    style_cmds.append(("BACKGROUND", (0, grand_idx), (-1, grand_idx), COLOR_TABLE_HEADER_BG))
    style_cmds.append(("TEXTCOLOR", (0, grand_idx), (-1, grand_idx), COLOR_TEXT_LIGHT))
    style_cmds.append(("FONTNAME", (0, grand_idx), (-1, grand_idx), FONT_BOLD))

    page_width, _ = PAGE_SIZE
    table_width = page_width - 24 * mm
    col_widths = [
        table_width * 0.35,
        table_width * 0.20,
        table_width * 0.10,
        table_width * 0.15,
        table_width * 0.08,
        table_width * 0.12,
    ]

    table = Table(rows, colWidths=col_widths, repeatRows=1)
    table.setStyle(TableStyle(style_cmds))
    return table


def _format_amount(rappen: int, currency: str = "CHF") -> str:
    # Bugfix 2026-08-07 (CEO/CFO/CIO-Audit): rappen ist bereits in
    # mandate.base_currency (siehe portfolio_engine._load_allocation_inputs).
    # Kein zweites convert_rappen("CHF"->currency) -- sonst doppelte FX-Konvertierung.
    return format_amount_minor(rappen, currency or "CHF")


def _section_title(text: str):
    style = make_paragraph_styles()["section_title"]
    return Paragraph(
        f'<font color="#475569" size="9"><b>{_esc(text).upper()}</b></font>',
        style,
    )


def _para_compact(line_after: float = 0):
    from reportlab.lib.styles import ParagraphStyle
    return ParagraphStyle(
        "ProdCell",
        fontName=FONT_DEFAULT,
        fontSize=FONT_SIZE_TABLE,
        leading=10,
        spaceAfter=line_after,
    )
