"""Sprint U-P16: Bucket-Drift-Tabelle für Depot-Check-PDF.

IST vs SOLL mit Toleranzband + Status-Badge.
"""
from __future__ import annotations

from typing import Mapping

from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, Table, TableStyle

from services.pdf.components.header import _esc
from core.customer_terms import depot_check_view
from core.presentation_rounding import (
    allocation_pct_texts, band_ist_texts, format_bps_as_pct, format_pp_difference_bps, to_decimal,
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
    asset_class_color,
)

BUCKET_ORDER = ("equities", "bonds", "real_estate", "alternatives", "liquidity")


def make_drift_table(buckets: Mapping[str, Mapping]) -> Table:
    """Returns Table mit Bucket | IST | SOLL | Drift | Band | Status."""
    rows = [["Bucket", "IST", "SOLL", "Drift", "Toleranzband", "Status"]]
    buckets = depot_check_view(buckets)  # H-318b (H-326 H2): Depotbasis, wo sie gilt
    # G7 N-894-02: IST- und SOLL-Spalte je gemeinsam apportioniert (Summe 100.0 %).
    ist_text = allocation_pct_texts({k: int((buckets.get(k) or {}).get("ist_bps", 0) or 0) for k in BUCKET_ORDER})
    soll_text = allocation_pct_texts({k: int((buckets.get(k) or {}).get("soll_bps", 0) or 0) for k in BUCKET_ORDER})
    for bucket in BUCKET_ORDER:
        b = buckets.get(bucket) or {}
        ist_bps = int(b.get("ist_bps", 0) or 0)
        soll_bps = int(b.get("soll_bps", 0) or 0)
        drift_bps = int(b.get("drift_bps", 0) or 0)
        band_min = int(b.get("band_min_bps", 0) or 0)
        band_max = int(b.get("band_max_bps", 0) or 0)
        in_band = b.get("in_band")
        label = str(b.get("label", bucket))

        if in_band is True:
            status = '<font color="#166534"><b>im Band</b></font>'
        elif in_band is False:
            status = '<font color="#7f1d1d"><b>ausserhalb</b></font>'
        else:
            status = '<font color="#94a3b8">—</font>'

        # pk69h (A1182e P2-4): EINE Bandregel (band_pct_texts) im Vergleich mit IST;
        # sehen IST und Grenze gerundet gleich aus, der Status aber nicht, zeigen
        # beide 2 Nachkommastellen (band_ist_texts).
        shown_ist = ist_text.get(bucket, format_bps_as_pct(ist_bps, decimals=1))
        texts = band_ist_texts(shown_ist, ist_bps, soll_text.get(bucket), soll_bps, band_min, band_max, in_band)
        # KN3-B Nachtrag 2: ein bewertetes Band 0/0 ist eine Grenze ("0.0 % – 0.0 %"),
        # "—" nur ohne Bewertung.
        band_text = (
            f"{texts['min']} – {texts['max']}"
            if (band_min or band_max or in_band is not None) else "—"
        )
        if b.get("band_fixed_label"):  # H-306 rest2: Punktband benannt statt «2.6 % – 2.6 %»
            band_text = f"{b['band_fixed_label']} {texts['min']}"
        drift_color = "#7f1d1d" if abs(drift_bps) > 200 else "#475569"
        # H-318b A2/A4: Abweichung der angezeigten Quoten in Pp (Farbe ungerundet).
        drift_text = format_pp_difference_bps(
            _shown_bps(ist_text.get(bucket, format_bps_as_pct(ist_bps, decimals=1))),
            _shown_bps(soll_text.get(bucket, format_bps_as_pct(soll_bps, decimals=1))),
        )

        color_hex = asset_class_color(bucket).hexval()[2:]

        rows.append([
            Paragraph(
                f'<font color="#{color_hex}" size="11">●</font> '
                f'<font name="{FONT_BOLD}">{_esc(label)}</font>',
                _para_compact(),
            ),
            Paragraph(f'<para align="right"><b>{texts["ist"]}</b></para>', _para_compact()),
            Paragraph(f'<para align="right">{soll_text.get(bucket, format_bps_as_pct(soll_bps, decimals=1))}</para>', _para_compact()),
            Paragraph(
                f'<para align="right"><font color="{drift_color}">{drift_text}</font></para>',
                _para_compact(),
            ),
            Paragraph(
                f'<font size="9.5" color="#475569">{_esc(band_text)}</font>',
                _para_compact(),
            ),
            Paragraph(f'<para align="center">{status}</para>', _para_compact()),
        ])

    page_width, _ = PAGE_SIZE
    table_width = page_width - 24 * mm
    table = Table(
        rows,
        colWidths=[
            table_width * 0.25,
            table_width * 0.10,
            table_width * 0.10,
            table_width * 0.10,
            table_width * 0.25,
            table_width * 0.20,
        ],
        repeatRows=1,
    )
    table.setStyle(TableStyle([
        ("FONTNAME", (0, 0), (-1, 0), FONT_BOLD),
        ("FONTSIZE", (0, 0), (-1, 0), FONT_SIZE_TABLE_HEADER),
        ("FONTSIZE", (0, 1), (-1, -1), FONT_SIZE_TABLE),
        ("BACKGROUND", (0, 0), (-1, 0), COLOR_TABLE_HEADER_BG),
        ("TEXTCOLOR", (0, 0), (-1, 0), COLOR_TEXT_LIGHT),
        ("LINEBELOW", (0, 0), (-1, 0), 0.8, COLOR_BORDER),
        ("LINEBELOW", (0, 1), (-1, -1), 0.3, COLOR_BORDER),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ("LEFTPADDING", (0, 0), (-1, -1), 6),
        ("RIGHTPADDING", (0, 0), (-1, -1), 6),
    ]))
    return table


def _para_compact():
    from reportlab.lib.styles import ParagraphStyle
    return ParagraphStyle(
        "DriftCell",
        fontName=FONT_DEFAULT,
        fontSize=FONT_SIZE_TABLE,
        leading=11,
        spaceAfter=0,
    )


def _shown_bps(text: str):
    """Angezeigte Quote («13.3 %») -> exakte bps (Dezimal-Tupel)."""
    neg, coef, exp = to_decimal(text.replace("%", "").strip())
    return (neg, coef, exp + 2)
