"""Sprint 13: Asset-Allokation Donut-Chart + Sub-Klassen-Legende fuer PDF.

Repliziert das Frontend sl-donut + sl-pref-grid Layout. Donut wird via
ReportLab-graphics.Pie gezeichnet, Legende als kompakte Tabelle daneben.

Sub-Klassen werden aus den Recommendation-Positions gewonnen (jedes
Produkt hat asset_class + sub_asset_class). Beispiel-Output:

    Aktien · 40%
      • Equity CH         15%
      • Equity World      25%
    Obligationen · 30%
      • Bonds CHF IG      20%
      • Bonds Hedged      10%
"""
from __future__ import annotations

from typing import Iterable, Mapping

from reportlab.graphics.charts.piecharts import Pie
from reportlab.graphics.shapes import Drawing, String, Rect
from reportlab.lib import colors
from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, Table, TableStyle

from services.pdf.components.header import _esc
from core.presentation_rounding import (
    allocation_pct_texts,
    format_bps_as_pct,
    sub_allocation_pct_texts,
)
from services.pdf.styles import (
    COLOR_BORDER,
    COLOR_TEXT,
    COLOR_TEXT_LIGHT,
    FONT_BOLD,
    FONT_DEFAULT,
    FONT_SIZE_SMALL,
    FONT_SIZE_TABLE,
    PAGE_SIZE,
    asset_class_color,
    asset_class_label,
)

BUCKET_ORDER = ("equities", "bonds", "real_estate", "alternatives", "liquidity")


def make_two_donuts_comparison(
    current_bps: Mapping[str, int],
    target_bps: Mapping[str, int],
    *,
    current_products: Iterable[Mapping] | None = None,
    target_products: Iterable[Mapping] | None = None,
    diameter_mm: float = 45.0,
    title_left: str = "Ausgangslage (IST)",
    title_right: str = "Empfehlung (Soll-Allokation)",
) -> list:
    """Sprint 14 Phase 2: 2-Donut-Vergleich side-by-side.

    Vorlage Seite 5: Ausgangslage links, Empfehlung rechts.
    """
    page_width, _ = PAGE_SIZE
    table_width = page_width - 24 * mm

    left_block = _donut_with_label(current_bps, title_left, current_products, diameter_mm)
    right_block = _donut_with_label(target_bps, title_right, target_products, diameter_mm)

    composite = Table(
        [[left_block, right_block]],
        colWidths=[table_width * 0.5, table_width * 0.5],
    )
    composite.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 0),
        ("RIGHTPADDING", (0, 0), (-1, -1), 5 * mm),
        ("TOPPADDING", (0, 0), (-1, -1), 0),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
    ]))
    return [composite]


def _donut_with_label(allocation_bps: Mapping[str, int], title: str,
                      products: Iterable[Mapping] | None, diameter_mm: float):
    """Helper: gebrandete Sub-Tabelle mit Titel + Donut + Legende."""
    label_para = Paragraph(
        f'<font name="{FONT_BOLD}" size="9" color="#64748b">{title.upper()}</font>',
        _para_compact(),
    )
    donut = _make_donut_drawing(allocation_bps, diameter_mm)
    legend = _make_class_legend(allocation_bps, products or [])

    inner = Table(
        [
            [label_para, ""],
            [donut, legend],
        ],
        colWidths=[diameter_mm * mm + 3 * mm, None],
    )
    inner.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("LEFTPADDING", (0, 0), (-1, -1), 0),
        ("RIGHTPADDING", (0, 0), (-1, -1), 0),
        ("TOPPADDING", (0, 0), (-1, -1), 0),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
        ("SPAN", (0, 0), (1, 0)),  # Titel-Zeile span ueber beide Spalten
    ]))
    return inner


def make_saa_donut_with_legend(
    allocation_bps: Mapping[str, int],
    *,
    products: Iterable[Mapping] | None = None,
    diameter_mm: float = 50.0,
):
    """Returns ReportLab-Flowable: Table mit Donut-Chart links + Legende rechts.

    allocation_bps: {'equities': 4000, ...}
    products: optionale Position-Liste fuer Sub-Klassen-Aufschluesselung
              Jedes dict braucht: asset_class, sub_asset_class, target_weight_bps
    """
    donut = _make_donut_drawing(allocation_bps, diameter_mm)
    legend = _make_class_legend(allocation_bps, products or [])

    composite = Table(
        [[donut, legend]],
        colWidths=[diameter_mm * mm + 5 * mm, None],
    )
    composite.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("LEFTPADDING", (0, 0), (-1, -1), 0),
        ("RIGHTPADDING", (0, 0), (-1, -1), 0),
        ("TOPPADDING", (0, 0), (-1, -1), 0),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
    ]))
    return composite


def _make_donut_drawing(allocation_bps: Mapping[str, int], diameter_mm: float) -> Drawing:
    """Donut-Chart (Pie mit Loch in der Mitte)."""
    size = diameter_mm * mm
    drawing = Drawing(size, size)

    # Werte vorbereiten
    items = [(bucket, int(allocation_bps.get(bucket, 0) or 0)) for bucket in _ordered_buckets(allocation_bps)]
    if not items:
        # Leer-State: nur Rahmen + Hinweis
        drawing.add(Rect(
            5, 5, size - 10, size - 10,
            fillColor=None, strokeColor=colors.HexColor("#e2e8f0"),
            strokeWidth=0.8,
        ))
        drawing.add(String(
            size / 2, size / 2 - 4, "Keine Daten",
            fontSize=8, fontName=FONT_DEFAULT, textAnchor="middle",
            fillColor=colors.HexColor("#94a3b8"),
        ))
        return drawing

    values = [v for _, v in items]
    palette = [asset_class_color(b) for b, _ in items]

    pie = Pie()
    margin = 6
    pie.x = margin
    pie.y = margin
    pie.width = size - 2 * margin
    pie.height = size - 2 * margin
    pie.data = values
    pie.labels = None
    pie.slices.strokeColor = colors.white
    pie.slices.strokeWidth = 1.5
    for i, c in enumerate(palette):
        pie.slices[i].fillColor = c
    pie.innerRadiusFraction = 0.55  # Donut-Loch
    drawing.add(pie)

    # Total-Label in der Mitte
    drawing.add(String(
        size / 2, size / 2 + 1, format_bps_as_pct(sum(values), decimals=0),
        fontSize=11, fontName=FONT_BOLD, textAnchor="middle",
        fillColor=colors.HexColor("#0f172a"),
    ))
    # pk69f (A1182c P3-8): Etikett so gross wie das Loch erlaubt (hoechstens
    # 8 pt; vorher fest 5.5 pt).
    from reportlab.pdfbase.pdfmetrics import stringWidth

    center_label = "Soll-Allokation"
    hole = pie.width * pie.innerRadiusFraction
    label_size = 8.0
    while label_size > 6.0 and stringWidth(center_label, FONT_DEFAULT, label_size) > 0.85 * hole:
        label_size -= 0.5
    drawing.add(String(
        size / 2, size / 2 - 10, center_label,
        fontSize=label_size, fontName=FONT_DEFAULT, textAnchor="middle",
        fillColor=colors.HexColor("#64748b"),
    ))
    return drawing


def _make_class_legend(allocation_bps: Mapping[str, int], products: Iterable[Mapping]) -> Table:
    """Kompakte Hierarchie-Liste: Bucket-Farbpunkt + Name + Anteil
    + ggf. Sub-Klassen-Aufschluesselung."""
    products_list = list(products or [])

    # Sub-Klassen-Aggregation pro Bucket
    sub_by_bucket: dict[str, dict[str, int]] = {}
    for p in products_list:
        ac = str(p.get("asset_class", "") or "").lower()
        sub = str(p.get("sub_asset_class", "") or "")
        weight = int(p.get("target_weight_bps", 0) or 0)
        if not ac or not sub or weight == 0:
            continue
        sub_by_bucket.setdefault(ac, {})
        sub_by_bucket[ac][sub] = sub_by_bucket[ac].get(sub, 0) + weight

    rows = []
    # G7: Anteile gemeinsam apportioniert (Summe 100.0 %, Unterklassen = Klasse),
    # identisch zur App-Legende (aa-chart.js).
    shown = allocation_pct_texts({b: int(allocation_bps.get(b, 0) or 0) for b in _ordered_buckets(allocation_bps)})
    for bucket in _ordered_buckets(allocation_bps):
        bps = int(allocation_bps.get(bucket, 0) or 0)
        color_hex = asset_class_color(bucket).hexval()[2:]
        label = asset_class_label(bucket)
        # Bucket-Zeile mit Farb-Dot
        rows.append([
            Paragraph(
                f'<font color="#{color_hex}" size="11">●</font> '
                f'<font name="{FONT_BOLD}" size="{FONT_SIZE_TABLE}">{_esc(label)}</font>',
                _para_compact(),
            ),
            Paragraph(
                f'<para align="right"><font name="{FONT_BOLD}" size="{FONT_SIZE_TABLE}">'
                f'{shown[bucket]}</font></para>',
                _para_compact(),
            ),
        ])
        # Sub-Klassen-Zeilen (eingerueckt)
        subs = sub_by_bucket.get(bucket, {})
        sub_shown = sub_allocation_pct_texts(shown[bucket], subs, bps)
        for sub, sub_bps in sorted(subs.items(), key=lambda kv: -kv[1]):
            if sub not in sub_shown:
                continue
            rows.append([
                Paragraph(
                    f'<font color="#94a3b8" size="{FONT_SIZE_SMALL}">&nbsp;&nbsp;&nbsp;– {_esc(sub)}</font>',
                    _para_compact(),
                ),
                Paragraph(
                    f'<para align="right"><font color="#64748b" size="{FONT_SIZE_SMALL}">'
                    f'{sub_shown[sub]}</font></para>',
                    _para_compact(),
                ),
            ])

    if not rows:
        rows = [[
            Paragraph(
                f'<font color="#94a3b8" size="{FONT_SIZE_SMALL}"><i>Noch keine Allokation berechnet.</i></font>',
                _para_compact(),
            ),
            "",
        ]]

    legend = Table(rows, colWidths=[None, 22 * mm])
    legend.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("LEFTPADDING", (0, 0), (-1, -1), 2),
        ("RIGHTPADDING", (0, 0), (-1, -1), 2),
        ("TOPPADDING", (0, 0), (-1, -1), 1.5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 1.5),
    ]))
    return legend


def _ordered_buckets(allocation_bps: Mapping[str, int]) -> list[str]:
    """Asset classes from large to small, with stable ties."""
    return sorted(
        [
            bucket for bucket in BUCKET_ORDER
            if int(allocation_bps.get(bucket, 0) or 0) > 0
        ],
        key=lambda bucket: (
            -int(allocation_bps.get(bucket, 0) or 0),
            BUCKET_ORDER.index(bucket),
        ),
    )


def _para_compact():
    from reportlab.lib.styles import ParagraphStyle
    return ParagraphStyle(
        "DonutLegendCell",
        fontName=FONT_DEFAULT,
        fontSize=FONT_SIZE_TABLE,
        leading=11,
        spaceAfter=0,
    )
