"""Reines Asset-Allocation-PDF fuer die Asset-Allocation-Maske."""
from __future__ import annotations

from reportlab.lib import colors
from reportlab.lib.units import mm
from reportlab.platypus import KeepTogether, PageBreak, Paragraph, Spacer, Table, TableStyle

from services.pdf.base import AnlagestrategieData, PDFContext
from services.pdf.components.header import _esc
from services.pdf.components.header import make_banner_header
from services.pdf.components.saa_donut import make_saa_donut_with_legend
from services.pdf.components.single_report_disclaimer import (
    make_single_report_cover,
    make_single_report_disclaimer,
)
from services.pdf.provisional_notice import make_provisional_notice_flowables
from core.customer_terms import mandate_role_texts
from core.presentation_rounding import (
    allocation_pct_texts,
    band_pct_texts,
    format_amount_minor,
    format_bps_as_pct,
    sub_allocation_pct_texts,
)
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
    FitOrFlow,
    asset_class_label,
    make_paragraph_styles,
)

BUCKET_ORDER = ("equities", "bonds", "real_estate", "alternatives", "liquidity")


def build_asset_allocation_flowables(
    ctx: PDFContext,
    data: AnlagestrategieData,
) -> list:
    """Asset Allocation with target weights, bands and subasset details."""
    styles = make_paragraph_styles()
    advisory_label = None
    if data.advisory_wealth_rappen:
        advisory_label = _format_amount(data.advisory_wealth_rappen, ctx.base_currency)

    flowables: list = []
    flowables.extend(make_single_report_cover(
        ctx,
        title="Asset Allocation",
        subtitle="Soll-Allokation und Subanlageklassen",
        mandate_number=data.mandate_number,
        advisory_wealth_label=advisory_label,
        focus_points=[
            "SOLL-Quoten je Anlageklasse als Grundlage der Beratung",
            "Subanlageklassen und Zielbeträge für die Umsetzung",
            "Dokumentierter Auszug für die Besprechung der Strategie",
        ],
    ))
    # WP-B (2026-08-01): Provisorik-Banner direkt unter dem Cover-Block,
    # noch vor dem PageBreak. Fuer CH ist ctx.provisional_notice IMMER
    # None -> No-Op (Constraint 1).
    page_width, _ = PAGE_SIZE
    flowables.extend(make_provisional_notice_flowables(
        ctx.provisional_notice, table_width=page_width - 24 * mm,
    ))
    flowables.append(PageBreak())
    flowables.extend(make_single_report_disclaimer(
        title="Wichtiger Hinweis",
        scope="Asset Allocation",
    ))
    flowables.append(PageBreak())

    def banner() -> list:
        return make_banner_header(
            ctx,
            mandate_number=data.mandate_number,
            advisory_wealth_label=advisory_label,
            document_title="Asset Allocation",
        )

    flowables.extend(banner())

    if data.target_allocation_bps and sum(data.target_allocation_bps.values()) > 0:
        # H-350 A5 (P2-7): jede Seite als Einheit (FitOrFlow, PK-09): passt der
        # Inhalt leicht verkleinert, steht er ganz auf der Seite -- keine
        # Folgeseite mit nur der Zeile «Liquidität» und den Totalen; sonst
        # Umbruch mit Seitenkopf auf der Folgeseite.
        main_page: list = []
        main_page.append(KeepTogether([
            _section_title("Soll-Allokation"),
            make_saa_donut_with_legend(
                data.target_allocation_bps,
                products=None,
                diameter_mm=45.0,
            ),
        ]))
        main_page.append(Spacer(1, 2 * mm))
        main_page.append(_make_structure_description(data))
        main_page.append(Spacer(1, 2 * mm))
        main_page.append(_section_title("Zielquoten und strategische Bandbreiten"))
        main_page.append(_make_main_allocation_table(
            data.target_allocation_bps,
            data.bucket_bands_bps,
            base_currency=ctx.base_currency,
            advisory_wealth_rappen=data.advisory_wealth_rappen,
            bucket_amounts_rappen=data.bucket_amounts_rappen,
            external_reserve_rappen=data.external_reserve_rappen,
            mandate_type=ctx.mandate_type or getattr(data, "mandate_type", None),
        ))
        if getattr(data, "strategy_basis_note", None):
            main_page.append(Paragraph(
                f'<font name="{FONT_DEFAULT}" size="8" color="#7a5200">{_esc(data.strategy_basis_note)}</font>',
                styles["body"],
            ))
        flowables.append(FitOrFlow(main_page, head=banner))
        flowables.append(PageBreak())
        flowables.extend(banner())
        sub_page: list = [_section_title("Subanlageklassen")]
        sub_page.append(Paragraph(
            f'<font name="{FONT_DEFAULT}" size="9" color="#475569">'
            'Die Subanlageklassen übersetzen die strategischen Zielquoten in '
            'konkrete Segmente. Die Summe der Detailquoten entspricht der '
            'jeweiligen Hauptanlageklasse.</font>',
            styles["body"],
        ))
        sub_page.append(Spacer(1, 3 * mm))
        # Live-Test 2026-11 H3: Subklassen der STRATEGIE (SAA-Sub-Allokation),
        # nicht der Produktmix der Empfehlung -- dort ist z.B. eine nicht
        # umsetzbare EM-Quote im CH-Produkt enthalten.
        sub_page.append(_make_sub_asset_class_table(
            data.sub_allocations or data.products,
            data.target_allocation_bps,
            base_currency=ctx.base_currency,
            advisory_wealth_rappen=data.advisory_wealth_rappen,
            bucket_amounts_rappen=data.bucket_amounts_rappen,
            external_reserve_rappen=data.external_reserve_rappen,
            mandate_type=ctx.mandate_type or getattr(data, "mandate_type", None),
        ))
        flowables.append(FitOrFlow(sub_page, head=banner))
    else:
        flowables.append(Paragraph(
            f'<font name="{FONT_DEFAULT}" size="9" color="#94a3b8"><i>'
            f'Noch keine Asset Allocation berechnet.</i></font>',
            styles["small_muted"],
        ))

    return flowables


def _make_structure_description(data: AnlagestrategieData):
    active = [
        (bucket, int(value or 0))
        for bucket, value in data.target_allocation_bps.items()
        if int(value or 0) > 0
    ]
    active.sort(key=lambda item: -item[1])
    if not active:
        text = "Noch keine Zielstruktur dokumentiert."
    else:
        lead_bucket, lead_bps = active[0]
        # G7: derselbe apportionierte Wert wie in Tabelle/Legende.
        lead_text = allocation_pct_texts(dict(active))[lead_bucket]
        text = (
            f"Die empfohlene Struktur kombiniert {len(active)} "
            f"Hauptanlageklassen. Den grössten Anteil bildet "
            f"{asset_class_label(lead_bucket)} mit {lead_text}. "
            "Die Zielquote markiert den strategischen Mittelpunkt; Min/Max "
            # pk69d (H-363 W-1): ohne behauptete Vereinbarung -- der Korridor gehoert zur Strategie.
            "definieren den Handlungskorridor der Strategie. Bewegungen innerhalb "
            "dieses Korridors sind kein automatisches Handelssignal."
        )
    table_width = PAGE_SIZE[0] - 24 * mm
    block = Table(
        [[Paragraph(
            f'<font name="{FONT_DEFAULT}" size="8.5" color="#334155">{_esc(text)}</font>',
            make_paragraph_styles()["body"],
        )]],
        colWidths=[table_width],
    )
    block.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#f8fafc")),
        ("LINEBEFORE", (0, 0), (0, -1), 2.0, colors.HexColor("#285d70")),
        ("LEFTPADDING", (0, 0), (-1, -1), 10),
        ("RIGHTPADDING", (0, 0), (-1, -1), 10),
        ("TOPPADDING", (0, 0), (-1, -1), 5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
    ]))
    return block


RESERVE_ROW_LABEL = "Liquiditätsreserve (ausserhalb der Anlagestrategie)"
STRATEGY_TOTAL_LABEL = "Total Anlagestrategie (Strategiebasis)"


def _bucket_amount(bucket, bps, advisory_wealth_rappen, bucket_amounts_rappen) -> int:
    """Zielbetrag einer Hauptklasse auf der Strategiebasis (Live-Test H2/H3).

    Bevorzugt die vom Router auf der Strategiebasis berechneten Betraege;
    Rueckfall (aeltere Aufrufer ohne Betraege) auf Gewicht x Beratungsvermoegen.
    """
    amounts = bucket_amounts_rappen or {}
    if bucket in amounts:
        return int(amounts.get(bucket) or 0)
    return int((advisory_wealth_rappen or 0) * bps / 10000)


def _make_main_allocation_table(
    allocation_bps,
    bands_bps,
    *,
    base_currency: str,
    advisory_wealth_rappen: int | None,
    bucket_amounts_rappen=None,
    external_reserve_rappen: int = 0,
    mandate_type: str | None = None,
) -> Table:
    rows = [["Hauptanlageklasse", "Zielquote", "Band Min", "Band Max", f"Zielbetrag ({base_currency})"]]
    strategy_total = 0
    shown = allocation_pct_texts({b: int((allocation_bps or {}).get(b, 0) or 0) for b in _ordered_buckets(allocation_bps)})
    for bucket in _ordered_buckets(allocation_bps):
        bps = int((allocation_bps or {}).get(bucket, 0) or 0)
        band = (bands_bps or {}).get(bucket) or (bps, bps)
        amount = _bucket_amount(bucket, bps, advisory_wealth_rappen, bucket_amounts_rappen)
        strategy_total += amount
        rows.append([
            asset_class_label(bucket),
            shown[bucket],
            # pk69g (A1182d P2-3): die angezeigte Zielquote liegt im angezeigten Band.
            *band_pct_texts(shown[bucket], bps, int(band[0] or 0), int(band[1] or 0)),
            _format_amount(amount, base_currency) if advisory_wealth_rappen else "-",
        ])
    summary_rows = _reserve_summary_rows(
        strategy_total, external_reserve_rappen, base_currency, width=5, mandate_type=mandate_type,
    ) if advisory_wealth_rappen else []
    rows.extend(summary_rows)
    page_width, _ = PAGE_SIZE
    table_width = page_width - 24 * mm
    table = Table(
        rows,
        colWidths=[
            table_width * 0.34,
            table_width * 0.14,
            table_width * 0.14,
            table_width * 0.14,
            table_width * 0.24,
        ],
        repeatRows=1,
    )
    table.setStyle(TableStyle([
        ("FONTNAME", (0, 0), (-1, 0), FONT_BOLD),
        ("FONTNAME", (0, 1), (-1, -1), FONT_DEFAULT),
        ("FONTSIZE", (0, 0), (-1, 0), FONT_SIZE_TABLE_HEADER),
        ("FONTSIZE", (0, 1), (-1, -1), FONT_SIZE_TABLE),
        ("BACKGROUND", (0, 0), (-1, 0), COLOR_TABLE_HEADER_BG),
        ("TEXTCOLOR", (0, 0), (-1, 0), COLOR_TEXT_LIGHT),
        ("TEXTCOLOR", (0, 1), (-1, -1), COLOR_TEXT),
        ("LINEBELOW", (0, 0), (-1, 0), 0.8, COLOR_BORDER),
        ("LINEBELOW", (0, 1), (-1, -1), 0.3, COLOR_BORDER),
        ("ALIGN", (1, 1), (-1, -1), "RIGHT"),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("LEFTPADDING", (0, 0), (-1, -1), 6),
        ("RIGHTPADDING", (0, 0), (-1, -1), 6),
        ("TOPPADDING", (0, 0), (-1, -1), 3),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
    ] + _summary_row_styles(len(rows), len(summary_rows))))
    return table


def _reserve_summary_rows(strategy_total: int, reserve: int, base_currency: str, *, width: int,
                          mandate_type: str | None = None) -> list:
    """Live-Test 2026-11 H2: Reserve sichtbar, Betraege summieren auf das
    ausgewiesene Total. Ohne Reserve unveraendert (keine Zusatzzeilen)."""
    reserve = max(0, int(reserve or 0))
    if reserve <= 0:
        return []
    pad = [""] * (width - 3)

    def _row(label, pct, amount):
        return [label, pct, *pad, _format_amount(amount, base_currency)]

    return [
        _row(STRATEGY_TOTAL_LABEL, "100.0 %", strategy_total),  # H-350 A3: wie die Zeilen (0.1 %)
        _row(RESERVE_ROW_LABEL, "\u2013", reserve),
        _row(mandate_role_texts(mandate_type)["wealth_total_label"], "", strategy_total + reserve),  # pk69i P2-A
    ]


def _summary_row_styles(n_rows: int, n_summary: int) -> list:
    if not n_summary:
        return []
    first = n_rows - n_summary
    # N-858-5: Summenzeilen nie allein auf die Folgeseite -- mit der letzten
    # Klassen-/Subklassenzeile zusammenhalten.
    return [
        ("NOSPLIT", (0, max(1, first - 1)), (-1, n_rows - 1)),
        ("FONTNAME", (0, first), (-1, first), FONT_BOLD),
        ("LINEABOVE", (0, first), (-1, first), 0.8, COLOR_BORDER),
        ("FONTNAME", (0, n_rows - 1), (-1, n_rows - 1), FONT_BOLD),
        ("LINEABOVE", (0, n_rows - 1), (-1, n_rows - 1), 0.8, COLOR_BORDER),
        ("BACKGROUND", (0, n_rows - 1), (-1, n_rows - 1), COLOR_TABLE_HEADER_BG),
    ]


def _make_sub_asset_class_table(
    products: list,
    allocation_bps,
    *,
    base_currency: str,
    advisory_wealth_rappen: int | None,
    bucket_amounts_rappen=None,
    external_reserve_rappen: int = 0,
    mandate_type: str | None = None,
) -> Table:
    rows = [["Anlageklasse / Subanlageklasse", "Gewicht", f"Betrag ({base_currency})"]]
    group_row_indexes: list[int] = []
    sub_rows: dict[tuple[str, str], dict[str, int]] = {}
    for product in products or []:
        bucket = str(product.get("asset_class", "") or "").lower()
        sub = str(product.get("sub_asset_class", "") or "")
        bps = int(product.get("target_weight_bps", 0) or 0)
        amount = int(product.get("target_amount_rappen", 0) or 0)
        if not bucket or not sub or bps == 0:
            continue
        key = (bucket, sub)
        existing = sub_rows.setdefault(key, {"bps": 0, "amount": 0})
        existing["bps"] += bps
        existing["amount"] += amount

    sub_by_bucket: dict[str, list[tuple[str, dict[str, int]]]] = {}
    for (bucket, sub), values in sub_rows.items():
        sub_by_bucket.setdefault(bucket, []).append((sub, values))

    strategy_total = 0
    shown = allocation_pct_texts({b: int((allocation_bps or {}).get(b, 0) or 0) for b in _ordered_buckets(allocation_bps)})
    for bucket in _ordered_buckets(allocation_bps):
        bucket_bps = int((allocation_bps or {}).get(bucket, 0) or 0)
        bucket_amount = (
            _bucket_amount(bucket, bucket_bps, advisory_wealth_rappen, bucket_amounts_rappen)
            if advisory_wealth_rappen else 0
        )
        strategy_total += bucket_amount
        group_row_indexes.append(len(rows))
        rows.append([
            f"{asset_class_label(bucket)} Total",
            shown[bucket],
            _format_amount(bucket_amount, base_currency) if (bucket_amount > 0 or bucket in (bucket_amounts_rappen or {})) else "-",
        ])

        children = sorted(
            sub_by_bucket.get(bucket, []),
            key=lambda item: (-int(item[1]["bps"] or 0), item[0]),
        )
        if not children and bucket_bps > 0:
            children = [(asset_class_label(bucket), {"bps": bucket_bps, "amount": bucket_amount})]
        child_shown = sub_allocation_pct_texts(
            shown[bucket], {sub: int(values["bps"] or 0) for sub, values in children}, bucket_bps,
        )
        for sub, values in children:
            amount = int(values["amount"] or 0)
            # N-858-10: Rueckfall nur ohne Betragsangabe, nicht bei Basis 0.
            if amount <= 0 and advisory_wealth_rappen and not bucket_amounts_rappen:
                amount = int(advisory_wealth_rappen * int(values["bps"] or 0) / 10000)
            rows.append([
                Paragraph(
                    f'<font color="#64748b">- {_esc(sub)}</font>',
                    _table_cell_style(),
                ),
                child_shown.get(sub, format_bps_as_pct(int(values["bps"] or 0))),
                _format_amount(amount, base_currency) if (amount > 0 or bucket_amounts_rappen) else "-",
            ])

    summary_rows = _reserve_summary_rows(
        strategy_total, external_reserve_rappen, base_currency, width=3, mandate_type=mandate_type,
    ) if advisory_wealth_rappen else []
    rows.extend(summary_rows)

    page_width, _ = PAGE_SIZE
    table_width = page_width - 24 * mm
    table = Table(
        rows,
        colWidths=[
            table_width * 0.55,
            table_width * 0.18,
            table_width * 0.27,
        ],
    )
    style_commands = [
        ("FONTNAME", (0, 0), (-1, 0), FONT_BOLD),
        ("FONTSIZE", (0, 0), (-1, 0), FONT_SIZE_TABLE_HEADER),
        ("FONTSIZE", (0, 1), (-1, -1), FONT_SIZE_TABLE),
        ("FONTNAME", (0, 1), (-1, -1), FONT_DEFAULT),
        ("BACKGROUND", (0, 0), (-1, 0), COLOR_TABLE_HEADER_BG),
        ("TEXTCOLOR", (0, 0), (-1, 0), COLOR_TEXT_LIGHT),
        ("TEXTCOLOR", (0, 1), (-1, -1), COLOR_TEXT),
        ("LINEBELOW", (0, 0), (-1, 0), 0.8, COLOR_BORDER),
        ("LINEBELOW", (0, 1), (-1, -2), 0.3, COLOR_BORDER),
        ("ALIGN", (1, 0), (2, -1), "RIGHT"),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING", (0, 0), (-1, -1), 5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
        ("LEFTPADDING", (0, 0), (-1, -1), 6),
        ("RIGHTPADDING", (0, 0), (-1, -1), 6),
    ]
    for row_index in group_row_indexes:
        style_commands.extend([
            ("FONTNAME", (0, row_index), (-1, row_index), FONT_BOLD),
            ("BACKGROUND", (0, row_index), (-1, row_index), colors.HexColor("#f8fafc")),
            ("LINEABOVE", (0, row_index), (-1, row_index), 0.45, COLOR_BORDER),
            ("TEXTCOLOR", (0, row_index), (-1, row_index), colors.HexColor("#0f172a")),
        ])
    style_commands.extend(_summary_row_styles(len(rows), len(summary_rows)))
    table.setStyle(TableStyle(style_commands))
    return table


def _section_title(text: str):
    style = make_paragraph_styles()["section_title"]
    return Paragraph(
        f'<font color="#475569" size="9"><b>{_esc(text).upper()}</b></font>',
        style,
    )


def _ordered_buckets(allocation_bps) -> list[str]:
    buckets = [
        bucket for bucket, value in (allocation_bps or {}).items()
        if int(value or 0) > 0
    ]
    return sorted(
        buckets,
        key=lambda bucket: (
            -int((allocation_bps or {}).get(bucket, 0) or 0),
            BUCKET_ORDER.index(bucket) if bucket in BUCKET_ORDER else len(BUCKET_ORDER),
            bucket,
        ),
    )


def _format_percent(bps: int) -> str:
    # G7: eine Darstellung fuer alle Kanaele (1 Nachkommastelle, Half-up).
    return format_bps_as_pct(bps)


def _table_cell_style():
    from reportlab.lib.styles import ParagraphStyle
    return ParagraphStyle(
        "SubAssetClassCell",
        fontName=FONT_DEFAULT,
        fontSize=FONT_SIZE_TABLE,
        leading=11,
        spaceAfter=0,
    )


def _format_amount(rappen: int, currency: str = "CHF") -> str:
    # Bugfix 2026-08-07 (CEO/CFO/CIO-Audit): rappen ist bereits in
    # mandate.base_currency (siehe portfolio_engine._load_allocation_inputs).
    # Kein zweites convert_rappen("CHF"->currency) -- sonst doppelte FX-Konvertierung.
    return format_amount_minor(rappen, currency or "CHF")
