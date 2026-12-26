"""Sprint U-P16: Stress-Replay-Tabelle für Depot-Check-PDF.

Pro Szenario: Label | Zeitraum | Cumul-Return | Max-Drawdown | Recovery.
"""
from __future__ import annotations

from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, Table, TableStyle

from services.pdf.components.header import _esc
from core.customer_terms import STRESS_RECOVERY_SHORT_LABEL, stress_recovery_text
from core.presentation_rounding import format_bps_loss_pct, format_bps_signed_pct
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
)


def make_stress_table(scenarios: list) -> Table:
    """Returns Table mit Szenario | Zeitraum | Cumul | MaxDD | Recovery."""

    # H-292 BT-15 / D6: die Erholungsdauer ist ein Marktwert des
    # Referenzereignisses, kein Portfoliowert. H-317 (G5): kurzer Kopf, die
    # Definition steht im Hinweis zur Datengrundlage unter der Tabelle.
    rows = [["Szenario", "Zeitraum", "Rendite kumuliert", "Max. Verlust",
             Paragraph(_esc(STRESS_RECOVERY_SHORT_LABEL), _para_header())]]
    for s in scenarios:
        label = str(s.get("label", "—") or "—")
        period = str(s.get("period", "") or "—")
        cumul_bps = int(s.get("cumulative_return_bps", 0) or 0)
        max_dd_bps = int(s.get("max_drawdown_bps", 0) or 0)

        cumul_color = "#166534" if cumul_bps >= 0 else "#7f1d1d"
        # H-294 (D6): nie «0 Mt.» -- «nicht anwendbar» / «bis Stichtag nicht erholt».
        recovery_text = stress_recovery_text(s)

        rows.append([
            Paragraph(f'<font name="{FONT_BOLD}">{_esc(label)}</font>', _para_compact()),
            Paragraph(f'<font color="#475569" size="9.5">{_esc(period)}</font>', _para_compact()),
            Paragraph(
                f'<para align="right"><font color="{cumul_color}"><b>{format_bps_signed_pct(cumul_bps, decimals=1)}</b></font></para>',
                _para_compact(),
            ),
            Paragraph(
                f'<para align="right"><font color="#7f1d1d"><b>{format_bps_loss_pct(max_dd_bps, decimals=1)}</b></font></para>',
                _para_compact(),
            ),
            Paragraph(
                f'<para align="right"><font color="#475569">{recovery_text}</font></para>',
                _para_compact(),
            ),
        ])

    page_width, _ = PAGE_SIZE
    table_width = page_width - 24 * mm
    table = Table(
        rows,
        colWidths=[
            table_width * 0.32,
            table_width * 0.30,
            table_width * 0.13,
            table_width * 0.13,
            table_width * 0.12,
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


def _para_header():
    from reportlab.lib.styles import ParagraphStyle
    return ParagraphStyle(
        "StressHeader",
        fontName=FONT_BOLD,
        fontSize=FONT_SIZE_TABLE_HEADER,
        leading=FONT_SIZE_TABLE_HEADER + 2,
        textColor=COLOR_TEXT_LIGHT,
        spaceAfter=0,
    )


def _para_compact():
    from reportlab.lib.styles import ParagraphStyle
    return ParagraphStyle(
        "StressCell",
        fontName=FONT_DEFAULT,
        fontSize=FONT_SIZE_TABLE,
        leading=11,
        spaceAfter=0,
    )


# --- H-314 W4-1: hypothetische Szenarien und Franken-Ereignisse ----------------
#
# Keine eigene Rechnung: Zellen (``betrag_text``/``prozent_text``,
# ``rendite_text``/``max_verlust_text``) und alle Saetze kommen fertig aus dem
# Depot-Check bzw. Stress-Replay. Ergebnis zuerst, Hinweise danach.

NO_VALUE = "—"
SIDE_LABELS = (("ist", "Heutiges Depot"), ("soll", "Vorschlag"))


def _style(name: str, *, bold: bool = False, size: float = FONT_SIZE_TABLE, color: str = "#111827",
           align: int = 0) -> ParagraphStyle:
    return ParagraphStyle(name, fontName=FONT_BOLD if bold else FONT_DEFAULT, fontSize=size,
                          leading=size + 2.5, textColor=color, alignment=align, spaceAfter=0)


def _cell(text: str, *, bold=False, color="#111827", align=0, size=FONT_SIZE_TABLE):
    return Paragraph(_esc(str(text)).replace(" %", "&nbsp;%"), _style("HypoCell", bold=bold, size=size,
                                                                       color=color, align=align))


def _head(text: str, align=0):
    return Paragraph(_esc(text), _style("HypoHead", bold=True, size=FONT_SIZE_TABLE_HEADER,
                                         color="#64748b", align=align))


def _table_style() -> TableStyle:
    return TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), COLOR_TABLE_HEADER_BG),
        ("TEXTCOLOR", (0, 0), (-1, 0), COLOR_TEXT_LIGHT),
        ("LINEBELOW", (0, 0), (-1, 0), 0.8, COLOR_BORDER),
        ("LINEBELOW", (0, 1), (-1, -1), 0.3, COLOR_BORDER),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING", (0, 0), (-1, -1), 2.5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 2.5),
        ("LEFTPADDING", (0, 0), (-1, -1), 5),
        ("RIGHTPADDING", (0, 0), (-1, -1), 5),
    ])


def visible_sides(block: dict) -> list[tuple[str, str]]:
    """Spalten der Tabelle: das heutige Depot nur, wenn es ein IST gibt bzw.
    sein Grund nicht «keine Strategie» ist; der Vorschlag immer."""
    return [(key, label) for key, label in SIDE_LABELS if key == "soll" or block.get("ist") is not None
            or block.get("ist_reason_code") not in (None, "STRESS_SOLL_NOT_AVAILABLE")]


def make_hypothetical_table(block: dict, width: float, sides=None) -> Table:
    """Szenario | je Seite: Wertänderung CHF, in % des Depots."""
    sides = sides or visible_sides(block)
    rows = [[_head("Szenario")] + [h for _key, label in sides
                                   for h in (_head(f"{label} ({block['referenzwaehrung']})", 2),
                                             _head("in %", 2))]]
    for row in block.get("zeilen") or []:
        line = [_cell(row["label"], bold=True)]
        for key, _label in sides:
            cell = row[key]
            shown = cell.get("status") == "berechnet"
            color = "#7f1d1d" if shown and int(cell.get("loss_rappen") or 0) < 0 else "#475569"
            line.append(_cell(cell["betrag_text"] if shown else NO_VALUE, color=color, align=2))
            line.append(_cell(cell["prozent_text"] if shown else NO_VALUE, color=color, align=2, bold=shown))
        rows.append(line)
    first = 0.34 if len(sides) == 2 else 0.5
    rest = (1 - first) / (2 * len(sides))
    widths = [width * first] + [width * rest * (1.25 if i % 2 == 0 else 0.75) for i in range(2 * len(sides))]
    table = Table(rows, colWidths=widths, repeatRows=1)
    table.setStyle(_table_style())
    return table


def make_chf_event_table(bundles: list[tuple[str, dict | None]], width: float) -> Table | None:
    """Ereignis | Zeitraum | je Seite: Rendite, max. Verlust (nur ausgewiesene)."""
    sides = [(label, b) for label, b in bundles if b is not None]
    if not sides:
        return None
    ids = []
    for _label, bundle in sides:
        for entry in list(bundle.get("scenarios") or []) + list(bundle.get("unavailable_scenarios") or []):
            if entry["id"] not in [i for i, _l, _p in ids]:
                ids.append((entry["id"], entry["label"], entry["period"]))
    if not ids:
        return None
    rows = [[_head("Ereignis"), _head("Zeitraum")] + [h for label, _b in sides
                                                     for h in (_head(f"{label}: Rendite", 2), _head("Max. Verlust", 2))]]
    for sid, label, period in sorted(ids):
        line = [_cell(label, bold=True), _cell(period, color="#475569", size=FONT_SIZE_TABLE - 0.5)]
        for _side, bundle in sides:
            found = next((s for s in bundle.get("scenarios") or [] if s["id"] == sid), None)
            if found is None:
                line += [_cell(NO_VALUE, color="#475569", align=2), _cell(NO_VALUE, color="#475569", align=2)]
                continue
            ret = int(found["cumulative_return_bps"])
            line.append(_cell(found["rendite_text"], bold=True, align=2, color="#166534" if ret >= 0 else "#7f1d1d"))
            line.append(_cell(found["max_verlust_text"], align=2, color="#7f1d1d"))
        rows.append(line)
    n = len(sides)
    first, second = (0.24, 0.20) if n == 2 else (0.30, 0.30)
    widths = [width * first, width * second] + [width * ((1 - first - second) / (2 * n))] * (2 * n)
    table = Table(rows, colWidths=widths, repeatRows=1)
    table.setStyle(_table_style())
    return table


def note_paragraphs(sections: list[tuple[str, list[str]]], *, size: float = 9, leading: float = 10.6,
                    font=FONT_DEFAULT, bold=FONT_BOLD) -> list:
    """Gegliederte Hinweise (H-322 P2): Ueberschrift je Abschnitt (haelt mit dem
    ersten Punkt zusammen), danach ein Stichpunkt je Satz, mindestens 9 pt."""
    heading_style = _style("HypoNoteHead", bold=True, size=size, color="#475569")
    heading_style.leading = leading
    heading_style.spaceBefore = 1.5 * mm
    heading_style.keepWithNext = 1
    bullet = _style("HypoNoteItem", size=size, color="#475569")
    bullet.leading = leading
    bullet.leftIndent = 3.5 * mm
    bullet.bulletIndent = 0.5 * mm
    bullet.bulletFontName = font
    bullet.fontName = font
    out = []
    for heading, items in sections:
        out.append(Paragraph(_esc(heading), heading_style))
        out.extend(Paragraph(_esc(item).replace(" %", "&nbsp;%"), bullet, bulletText="•") for item in items)
    return out
