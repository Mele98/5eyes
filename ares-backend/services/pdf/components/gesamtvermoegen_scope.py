"""PK-02 / PK-08 (H-323 M3-M5, H-361): Seiten «Gesamtvermögen» und «Verlauf
und Kennzahlen je Vermögensbasis» des Strategiedokuments.

Nur Darstellung. Die Daten kommen fertig aus ``services.strategy_scope_view``
(Bericht-Quelle der Überleitung, ``total_allocation`` und ``monte_carlo`` der
Strategie-Payload). Hier wird nichts gerechnet ausser der Anzeige-Rundung
(Anteile per Largest Remainder auf sichtbar 100.0 %).
"""
from __future__ import annotations

from typing import Any, Mapping

from reportlab.graphics.shapes import Drawing, Line, Polygon, PolyLine, String
from reportlab.lib import colors
from reportlab.lib.units import mm
from reportlab.platypus import KeepTogether, Paragraph, Spacer, Table, TableStyle

from core.customer_terms import (
    ASSET_CLASS_COLUMN_LABEL,
    FOUNDATION_NOTE,
    IST_TOTAL_LABEL,
    IST_TOTAL_NOTE,
    MAX_DRAWDOWN_LABEL,
    PENSION_FIXED_NOTE,
    PROPERTY_LISTED_LABEL,
    PROPERTY_WITH_FOUNDATION_LABEL,
    SCOPE_CHART_TITLE,
    SCOPE_END_MEDIAN_LABEL,
    SCOPE_END_P10_LABEL,
    SCOPE_END_P90_LABEL,
    SCOPE_IST_COLUMN,
    SCOPE_LEGEND_IST_BAND,
    SCOPE_LEGEND_IST_MEDIAN,
    SCOPE_LEGEND_SOLL_BAND,
    SCOPE_LEGEND_SOLL_MEDIAN,
    SCOPE_NEGATIVE_END_NOTE,
    SCOPE_METRIC_COLUMN_LABEL,
    SCOPE_METRICS_NOTE,
    SCOPE_NOT_COMPUTED_TEXT,
    SCOPE_PROJECTION_TITLE,
    SCOPE_RETURN_LABEL,
    SCOPE_SOLL_COLUMN,
    SCOPE_METRICS_ADVISORY_ONLY_NOTE,
    SCOPE_TOTAL_EQUALS_ADVISORY_TEXT,
    SCOPE_TOTAL_UNAVAILABLE_TEXT,
    SCOPE_VAR_LABEL,
    SCOPE_VOLATILITY_LABEL,
    SHARE_COLUMN_LABEL,
    SOLL_TOTAL_LABEL,
    SOLL_TOTAL_NOTE,
    SOLL_TOTAL_OTHER_NOTE,
    TOTAL_EQUALS_ADVISORY_TEXT,
    TOTAL_ROW_LABEL,
    TOTAL_WEALTH_ALLOCATION_TITLE,
    TOTAL_WEALTH_BLOCKED_TEXT,
    TOTAL_WEALTH_BRIDGE_TITLE,
    TOTAL_WEALTH_MISMATCH_TEXT,
    TOTAL_WEALTH_NON_POSITIVE_TEXT,
    ADVISORY_WEALTH_LABEL,
    TOTAL_WEALTH_LABEL,
)
from core.depletion_display import (
    depleted,
    fan_axis_tick_indices,
    fan_axis_tick_text,
    fan_axis_year_labels,
    not_meaningful_text,
)
from core.presentation_rounding import allocation_pct_texts, format_bps_as_pct
from services.pdf.components.header import _esc
from services.pdf.components.mc_paths_chart import (
    COLOR_BAND_FILL,
    COLOR_P50,
    compute_y_scale,
    make_y_tick_formatter,
)
from services.pdf.components.risiko_metriken import _fmt_mc_pct
from services.pdf.components.swiss_numbers import format_chf_rappen, format_end_of_year
from services.portfolio_engine_pension_positions import PENSION_BOUND_LABEL
from services.strategy_scope_view import scope_projection, total_wealth_allocation_rows, total_wealth_bridge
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

COLOR_IST = colors.HexColor("#B45309")
_OPERATOR = {"item": "+", "subtotal": "=", "minus": "−", "total": "="}
#: Satzspiegel der Strategieseiten (wie die übrigen Tabellen: Seite - 24 mm).
TABLE_WIDTH = PAGE_SIZE[0] - 24 * mm


def _section_title(text: str) -> Paragraph:
    return Paragraph(
        f'<font color="#475569" size="9"><b>{_esc(text).upper()}</b></font>',
        make_paragraph_styles()["section_title"],
    )


def _cell_style(*, indent: float = 0, muted: bool = False, right: bool = False, center: bool = False):
    from reportlab.lib.enums import TA_CENTER, TA_LEFT, TA_RIGHT
    from reportlab.lib.styles import ParagraphStyle

    base = make_paragraph_styles()["body"]
    return ParagraphStyle(
        f"pk0208_cell_{indent}_{muted}_{right}_{center}", parent=base,
        alignment=TA_CENTER if center else TA_RIGHT if right else TA_LEFT, fontSize=FONT_SIZE_TABLE, leading=FONT_SIZE_TABLE + 2.5,
        textColor=COLOR_TEXT_LIGHT if muted else COLOR_TEXT, leftIndent=indent, spaceBefore=0, spaceAfter=0,
    )


def _cell(text: str, *, bold: bool = False, indent: float = 0, muted: bool = False,
          right: bool = False, center: bool = False) -> Paragraph:
    body = _esc(text)
    return Paragraph(f"<b>{body}</b>" if bold else body,
                     _cell_style(indent=indent, muted=muted, right=right, center=center))


def _num(text: str, *, bold: bool = False) -> Paragraph:
    return _cell(text, bold=bold, right=True)


def _note(text: str) -> Paragraph:
    """Hinweise in 9 pt (Lehre W4: Hinweise >= 9 pt, gegliedert)."""
    from reportlab.lib.styles import ParagraphStyle

    style = ParagraphStyle("pk0208_note", parent=make_paragraph_styles()["body"], fontSize=9, leading=12,
                           textColor=colors.HexColor("#334155"))
    return Paragraph(_esc(text), style)


def _table_style(*, total_rows: tuple[int, ...] = (), header_rows: int = 1) -> TableStyle:
    cmds = [
        ("FONTSIZE", (0, header_rows), (-1, -1), FONT_SIZE_TABLE),
        ("FONTNAME", (0, header_rows), (-1, -1), FONT_DEFAULT),
        ("TEXTCOLOR", (0, header_rows), (-1, -1), COLOR_TEXT),
        ("LINEBELOW", (0, header_rows), (-1, -2), 0.3, COLOR_BORDER),
        ("ALIGN", (1, 0), (-1, -1), "RIGHT"),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING", (0, 0), (-1, -1), 2.5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 2.5),
        ("LEFTPADDING", (0, 0), (-1, -1), 6),
        ("RIGHTPADDING", (0, 0), (-1, -1), 6),
    ]
    if header_rows:
        last = header_rows - 1
        cmds += [
            ("FONTNAME", (0, 0), (-1, last), FONT_BOLD),
            ("FONTSIZE", (0, 0), (-1, last), FONT_SIZE_TABLE_HEADER),
            ("BACKGROUND", (0, 0), (-1, last), COLOR_TABLE_HEADER_BG),
            ("TEXTCOLOR", (0, 0), (-1, last), COLOR_TEXT_LIGHT),
            ("LINEBELOW", (0, last), (-1, last), 0.8, COLOR_BORDER),
        ]
    for row in total_rows:
        cmds.append(("LINEABOVE", (0, row), (-1, row), 0.8, COLOR_TEXT_LIGHT))
    return TableStyle(cmds)


# --------------------------------------------------------------- PK-02
def make_total_wealth_section(bridge: Mapping[str, Any] | None, allocation: Mapping[str, Any] | None, *,
                              currency: str) -> list:
    """Überleitung zum Gesamtvermögen und Aufteilung IST/SOLL (Gesamtvermögen)."""
    bridge = bridge or {"status": "blocked", "rows": []}
    currency = bridge.get("currency") or currency
    if bridge.get("status") == "blocked":
        return [_section_title(TOTAL_WEALTH_BRIDGE_TITLE), _note(TOTAL_WEALTH_BLOCKED_TEXT)]
    if bridge.get("status") == "advisory_only":
        return [_section_title(TOTAL_WEALTH_BRIDGE_TITLE), _note(TOTAL_EQUALS_ADVISORY_TEXT.format(
            amount=format_chf_rappen(bridge.get("total_rappen"), currency=currency)))]
    # Eine Seite: links die Überleitung, rechts die Aufteilung IST/SOLL,
    # darunter die Hinweise (gegliedert, 9 pt).
    gap = 6 * mm
    left_w = (TABLE_WIDTH - gap) * 0.40
    right_w = TABLE_WIDTH - gap - left_w
    right, notes = _allocation_block(bridge, allocation, currency, width=right_w)
    layout = Table([[[_section_title(TOTAL_WEALTH_BRIDGE_TITLE), _bridge_table(bridge, currency, width=left_w)],
                     "", right]], colWidths=[left_w, gap, right_w])
    layout.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 0),
        ("RIGHTPADDING", (0, 0), (-1, -1), 0),
        ("TOPPADDING", (0, 0), (-1, -1), 0),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
    ]))
    return [layout, Spacer(1, 3 * mm), *notes]


def _bridge_table(bridge: Mapping[str, Any], currency: str, *, width: float = TABLE_WIDTH) -> Table:
    rows = []
    totals = []
    for idx, (label, amount, kind) in enumerate(bridge.get("rows") or []):
        sub = kind == "sub"
        op = "" if (sub or idx == 0) else _OPERATOR.get(kind, "")
        strong = kind in ("total", "subtotal") or idx == 0
        rows.append([
            _cell(label, bold=strong, indent=4 * mm if sub else 0, muted=sub),
            _cell(op),
            _num(format_chf_rappen(amount, currency=currency), bold=strong),
        ])
        if kind in ("total", "subtotal"):
            totals.append(idx)
    table = Table(rows, colWidths=[width * 0.62, width * 0.06, width * 0.32])
    style = _table_style(total_rows=tuple(totals), header_rows=0)
    style.add("ALIGN", (1, 0), (1, -1), "CENTER")
    table.setStyle(style)
    return table


def _allocation_label(row: Mapping[str, Any]) -> str:
    if row["key"] == "pension_bound":
        return PENSION_BOUND_LABEL
    if row["key"] == "real_estate":
        return PROPERTY_WITH_FOUNDATION_LABEL if row.get("is_foundation") else PROPERTY_LISTED_LABEL
    return asset_class_label(row["key"])


def _allocation_block(bridge: Mapping[str, Any], allocation: Mapping[str, Any] | None, currency: str, *,
                      width: float = TABLE_WIDTH) -> tuple[list, list]:
    """(rechte Spalte, Hinweise unter der Seite)."""
    title = _section_title(TOTAL_WEALTH_ALLOCATION_TITLE)
    if not allocation or not allocation.get("rows"):
        return [title, _note(SCOPE_TOTAL_UNAVAILABLE_TEXT)], []
    if allocation.get("net_wealth_non_positive"):
        return [title, _note(TOTAL_WEALTH_NON_POSITIVE_TEXT)], []
    if int(allocation.get("total_base_rappen") or 0) != int(bridge.get("total_rappen") or 0):
        # Gleiches Etikett, gleicher Wert: nie zwei Gesamtvermögen auf einer Seite.
        return [title, _note(TOTAL_WEALTH_MISMATCH_TEXT.format(
            basis=format_chf_rappen(allocation.get("total_base_rappen"), currency=currency),
            total=format_chf_rappen(bridge.get("total_rappen"), currency=currency)))], []
    rows_in = [r for r in allocation["rows"] if r["current_amount_rappen"] or r["target_amount_rappen"]]
    ist_pct = allocation_pct_texts({r["key"]: r["current_weight_bps"] for r in rows_in})
    soll_pct = allocation_pct_texts({r["key"]: r["target_weight_bps"] for r in rows_in})
    rows = [[_cell(ASSET_CLASS_COLUMN_LABEL, bold=True), _num(IST_TOTAL_LABEL, bold=True),
             _num(SHARE_COLUMN_LABEL, bold=True), _num(SOLL_TOTAL_LABEL, bold=True),
             _num(SHARE_COLUMN_LABEL, bold=True)]]
    for r in rows_in:
        rows.append([
            _cell(_allocation_label(r)),
            _num(format_chf_rappen(r["current_amount_rappen"], currency=currency)),
            _num(ist_pct[r["key"]]),
            _num(format_chf_rappen(r["target_amount_rappen"], currency=currency)),
            _num(soll_pct[r["key"]]),
        ])
    total = allocation["total_base_rappen"]
    if (sum(r["current_amount_rappen"] for r in rows_in) != total
            or sum(r["target_amount_rappen"] for r in rows_in) != total):
        # Nie eine Tabelle, deren Zeilen nicht auf das Gesamtvermögen aufgehen.
        return [title, _note(TOTAL_WEALTH_MISMATCH_TEXT.format(
            basis=format_chf_rappen(total, currency=currency),
            total=format_chf_rappen(bridge.get("total_rappen"), currency=currency)))], []
    rows.append([
        _cell(TOTAL_ROW_LABEL, bold=True),
        _num(format_chf_rappen(sum(r["current_amount_rappen"] for r in rows_in), currency=currency), bold=True),
        _num(format_bps_as_pct(10_000), bold=True),
        _num(format_chf_rappen(sum(r["target_amount_rappen"] for r in rows_in), currency=currency), bold=True),
        _num(format_bps_as_pct(10_000), bold=True),
    ])
    table = Table(rows, colWidths=[width * w for w in (0.30, 0.21, 0.12, 0.21, 0.16)], repeatRows=1)
    table.setStyle(_table_style(total_rows=(len(rows) - 1,)))
    notes = [IST_TOTAL_NOTE, SOLL_TOTAL_NOTE]
    if int(bridge.get("other_rappen") or 0) > 0:
        notes.append(SOLL_TOTAL_OTHER_NOTE)
    if any(r.get("is_foundation") for r in rows_in):
        notes.append(FOUNDATION_NOTE.format(
            amount=format_chf_rappen(allocation.get("foundation_rappen"), currency=currency)))
    if any(r["key"] == "pension_bound" for r in rows_in):
        notes.append(PENSION_FIXED_NOTE)
    return [title, table], [_note(text) for text in notes]


# --------------------------------------------------------------- PK-08
def total_wealth_flowables(data: Any, *, currency: str) -> list:
    """Seite «Gesamtvermögen» aus den Rohdaten des Dokuments: Überleitung aus
    der Vermögensübersicht des Berichts, IST/SOLL aus ``total_allocation``."""
    if getattr(data, "wealth_summary", None) is None:
        return []  # keine Vermögensübersicht übergeben: nichts zu zeigen (kein Kurs-Hinweis)
    bridge = _bridge(data)
    if bridge.get("status") == "advisory_only":
        # Gesamtvermögen = Beratungsvermögen: keine eigene Seite (sie trüge nur
        # einen Satz); der Satz steht bei Verlauf und Kennzahlen.
        return []
    return make_total_wealth_section(bridge, total_wealth_allocation_rows(getattr(data, "total_allocation", None)),
                                     currency=currency)


def _bridge(data: Any) -> dict[str, Any]:
    return total_wealth_bridge(
        getattr(data, "wealth_summary", None),
        strategy_base_rappen=getattr(data, "strategy_base_rappen", None),
        reserve_rappen=getattr(data, "external_reserve_rappen", 0),
    )


def scope_projection_flowables(data: Any, *, currency: str) -> list:
    """Verlauf und Kennzahlen je Vermögensbasis aus der Strategie-Payload."""
    projection = scope_projection(getattr(data, "scope_payload", None))
    bridge = _bridge(data)
    if projection and bridge.get("status") == "advisory_only":
        # Eine Basis: kein zweiter, abweichend gerechneter Gesamtpfad derselben Werte.
        projection = {**projection, "total": None, "total_equals_advisory_rappen": bridge.get("total_rappen")}
    return make_scope_projection_section(
        projection, currency=currency,
        target_depletion_note=getattr(data, "target_depletion_note", None),
        current_depletion_note=getattr(data, "current_depletion_note", None),
    )


def make_scope_projection_section(projection: Mapping[str, Any] | None, *, currency: str,
                                  target_depletion_note: str | None = None,
                                  current_depletion_note: str | None = None) -> list:
    """Verlauf IST gegen SOLL je Vermögensbasis (nebeneinander, je eine
    y-Achse für IST und SOLL) und Kennzahlen in vier Spalten -- eine Seite."""
    if not projection or not projection.get("advisory"):
        return []
    axis = {k: projection.get(k) for k in ("time_axis", "axis_year_labels", "axis_tick_indices")}
    adv = projection["advisory"]
    total = projection.get("total")
    panels = [(ADVISORY_WEALTH_LABEL, adv)] + ([(TOTAL_WEALTH_LABEL, total)] if total else [])
    half = (TABLE_WIDTH - 6 * mm) / 2 if len(panels) == 2 else TABLE_WIDTH - 6 * mm
    cells = []
    for scope, fan in panels:
        chart = scope_chart(fan["soll"], fan["ist"], axis, currency=currency, width_mm=half / mm)
        if chart is None:
            return []
        cells.append([_cell(SCOPE_CHART_TITLE.format(scope=scope), bold=True), chart])
    charts = Table([cells], colWidths=[half + 6 * mm, half][:len(cells)])
    charts.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 0),
        ("RIGHTPADDING", (0, 0), (-1, -1), 0),
        ("TOPPADDING", (0, 0), (-1, -1), 0),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
    ]))
    # Eine Seite: beide Verläufe nebeneinander mit einer Legende, darunter die
    # Kennzahlentabelle (je als Einheit, falls der Inhalt doch umbrechen muss).
    title = _section_title(SCOPE_PROJECTION_TITLE)
    title.keepWithNext = 1
    return [
        title,
        KeepTogether([charts, legend_drawing()]),
        Spacer(1, 4 * mm),
        KeepTogether(_metrics_table(projection, currency=currency, target_note=target_depletion_note,
                                    current_note=current_depletion_note)),
    ]


def legend_drawing() -> Drawing:
    """Eine Legende für beide Diagramme (Zeichnung, keine Sonderzeichen)."""
    d = Drawing(TABLE_WIDTH, 6 * mm)
    _draw_legend(d, 24 * mm, 3 * mm)
    return d


def _draw_legend(d: Drawing, x0: float, y: float) -> None:
    """Legende als Zeichnung unter der Achse (keine Sonderzeichen-Glyphen,
    nie über den Linien)."""
    from reportlab.graphics.shapes import Rect
    from reportlab.pdfbase.pdfmetrics import stringWidth

    items = (
        ("line", COLOR_P50, None, 1.8, SCOPE_LEGEND_SOLL_MEDIAN),
        ("band", COLOR_BAND_FILL, None, 0, SCOPE_LEGEND_SOLL_BAND),
        ("line", COLOR_IST, [4, 2], 1.4, SCOPE_LEGEND_IST_MEDIAN),
        ("line", COLOR_IST, [1, 2], 0.9, SCOPE_LEGEND_IST_BAND),
    )
    x = x0
    for kind, color, dash, width, text in items:
        if kind == "band":
            d.add(Rect(x, y - 1.5, 6 * mm, 3.5, fillColor=color, strokeColor=None))
        else:
            d.add(Line(x, y, x + 6 * mm, y, strokeColor=color, strokeWidth=width, strokeDashArray=dash))
        x += 7.5 * mm
        d.add(String(x, y - 2.3, text, fontName=FONT_DEFAULT, fontSize=7, fillColor=COLOR_TEXT_LIGHT))
        x += stringWidth(text, FONT_DEFAULT, 7) + 5 * mm


def scope_chart(soll: Mapping[str, list], ist: Mapping[str, list], axis: Mapping[str, Any], *,
                currency: str, width_mm: float | None = None, height_mm: float = 60) -> Drawing | None:
    """Ein Diagramm je Basis: SOLL-Band P10-P90 und Median, IST-Median und
    IST-P10/P90 als Linien -- eine y-Achse für IST und SOLL (ab 0, wie der
    Fächer des Berichts; Werte unter 0 liegen auf der Nulllinie)."""
    n = len(axis.get("time_axis") or [])
    series = [list(soll.get(q) or []) for q in ("p10", "p50", "p90")] + \
             [list(ist.get(q) or []) for q in ("p10", "p50", "p90")]
    if n < 2 or any(len(s) != n for s in series):
        return None
    width = (width_mm * mm) if width_mm else TABLE_WIDTH
    height = height_mm * mm
    top_value = max(max(s) for s in series)
    max_value, step = compute_y_scale(float(top_value), [])
    fmt = make_y_tick_formatter(max_value, step, currency)
    pad_left, pad_right, pad_top, pad_bottom = 22 * mm, 4 * mm, 3 * mm, 8 * mm
    plot_w, plot_h = width - pad_left - pad_right, height - pad_top - pad_bottom

    def x_for(i: int) -> float:
        return pad_left + i / (n - 1) * plot_w

    def y_for(v: float) -> float:
        return pad_bottom + min(max(float(v), 0.0), max_value) / max_value * plot_h

    d = Drawing(width, height)
    # max_value ist ein Vielfaches von step (compute_y_scale): Raster bis dorthin.
    tick_values = []
    while len(tick_values) * step <= max_value * (1 + 1e-9):
        tick_values.append(len(tick_values) * step)
    for k, value in enumerate(tick_values):
        y = y_for(value)
        d.add(Line(pad_left, y, width - pad_right, y, strokeColor=COLOR_BORDER, strokeWidth=1 if k == 0 else 0.5))
        d.add(String(pad_left - 2 * mm, y - 2, fmt(value), textAnchor="end", fontName=FONT_DEFAULT,
                     fontSize=7, fillColor=COLOR_TEXT_LIGHT))
    lo, mid, hi = series[0], series[1], series[2]
    pts = [c for i in range(n) for c in (x_for(i), y_for(hi[i]))] + \
          [c for i in reversed(range(n)) for c in (x_for(i), y_for(lo[i]))]
    d.add(Polygon(pts, fillColor=COLOR_BAND_FILL, strokeColor=None))
    d.add(PolyLine([c for i in range(n) for c in (x_for(i), y_for(mid[i]))], strokeColor=COLOR_P50, strokeWidth=1.8))
    for values, dash, w in ((series[3], [1, 2], 0.9), (series[5], [1, 2], 0.9), (series[4], [4, 2], 1.4)):
        d.add(PolyLine([c for i in range(n) for c in (x_for(i), y_for(values[i]))], strokeColor=COLOR_IST,
                       strokeWidth=w, strokeDashArray=dash))
    labels = list(axis.get("axis_year_labels") or [])
    if len(labels) != n:
        labels = fan_axis_year_labels(axis.get("time_axis") or [])
    idx = [i for i in (axis.get("axis_tick_indices") or []) if isinstance(i, int) and 0 <= i < n] \
        or fan_axis_tick_indices(labels)
    for i in idx:
        d.add(String(x_for(i), pad_bottom - 5 * mm, fan_axis_tick_text(labels, i), textAnchor="middle",
                     fontName=FONT_DEFAULT, fontSize=7, fillColor=COLOR_TEXT_LIGHT))
    return d


def _metrics_table(projection: Mapping[str, Any], *, currency: str, target_note: str | None,
                   current_note: str | None) -> list:
    adv = projection["advisory"]
    total = projection.get("total")
    soll_m, ist_m = adv["soll_metrics"], adv["ist_metrics"]
    soll_dep = depleted(target_note, soll_m.get("return_bps"))
    ist_dep = depleted(current_note, ist_m.get("return_bps"))
    soll_na, ist_na = not_meaningful_text(target_note), not_meaningful_text(current_note)
    end_text = format_end_of_year(projection.get("end_year_label"))
    end = f" {end_text}" if end_text else ""
    nc = SCOPE_NOT_COMPUTED_TEXT

    def pick(dep: bool, na: str, text: str) -> str:
        return na if dep else text

    def last(fan: Mapping[str, list] | None, q: str) -> str:
        if not fan:
            return "—"
        return format_chf_rappen((fan.get(q) or [None])[-1], currency=currency)

    rows = [
        [_cell(""), _cell(ADVISORY_WEALTH_LABEL, bold=True, center=True), "",
         _cell(TOTAL_WEALTH_LABEL, bold=True, center=True), ""],
        [_cell(SCOPE_METRIC_COLUMN_LABEL, bold=True), _num(SCOPE_IST_COLUMN, bold=True),
         _num(SCOPE_SOLL_COLUMN, bold=True), _num(SCOPE_IST_COLUMN, bold=True), _num(SCOPE_SOLL_COLUMN, bold=True)],
        [_cell(SCOPE_RETURN_LABEL), _num(pick(ist_dep, ist_na, _fmt_mc_pct(ist_m.get("return_bps")))),
         _num(pick(soll_dep, soll_na, _fmt_mc_pct(soll_m.get("return_bps")))), _num(nc), _num(nc)],
        [_cell(SCOPE_VAR_LABEL), _num(_fmt_mc_pct(ist_m.get("var_95_bps"), neg=True)),
         _num(_fmt_mc_pct(soll_m.get("var_95_bps"), neg=True)), _num(nc), _num(nc)],
        [_cell(SCOPE_VOLATILITY_LABEL), _num(format_bps_as_pct(ist_m.get("volatility_bps"), decimals=2)),
         _num(format_bps_as_pct(soll_m.get("volatility_bps"), decimals=2)), _num(nc), _num(nc)],
        [_cell(MAX_DRAWDOWN_LABEL), _num(pick(ist_dep, ist_na, _fmt_mc_pct(ist_m.get("max_drawdown_bps"), neg=True))),
         _num(pick(soll_dep, soll_na, _fmt_mc_pct(soll_m.get("max_drawdown_bps"), neg=True))), _num(nc), _num(nc)],
    ]
    for label, q in ((SCOPE_END_MEDIAN_LABEL, "p50"), (SCOPE_END_P90_LABEL, "p90"), (SCOPE_END_P10_LABEL, "p10")):
        rows.append([_cell(label.format(end=end)), _num(last(adv["ist"], q)), _num(last(adv["soll"], q)),
                     _num(last(total and total["ist"], q)), _num(last(total and total["soll"], q))])
    equals = projection.get("total_equals_advisory_rappen")
    if equals is not None:
        # Gesamtvermögen = Beratungsvermögen: eine Basis, drei Spalten.
        rows = [row[:3] for row in rows]
        rows[0][1] = _cell(f"{ADVISORY_WEALTH_LABEL} = {TOTAL_WEALTH_LABEL}", bold=True, center=True)
        widths = (0.40, 0.30, 0.30)
    else:
        widths = (0.28, 0.18, 0.18, 0.18, 0.18)
    table = Table(rows, colWidths=[TABLE_WIDTH * w for w in widths], repeatRows=2)
    style = _table_style(header_rows=2)
    style.add("SPAN", (1, 0), (2, 0))
    style.add("ALIGN", (1, 0), (-1, 0), "CENTER")
    if equals is None:
        style.add("SPAN", (3, 0), (4, 0))
        style.add("LINEBEFORE", (3, 0), (3, -1), 0.8, COLOR_BORDER)
    table.setStyle(style)
    if equals is not None:
        notes = [SCOPE_METRICS_ADVISORY_ONLY_NOTE,
                 SCOPE_TOTAL_EQUALS_ADVISORY_TEXT.format(amount=format_chf_rappen(equals, currency=currency))]
    else:
        notes = [SCOPE_METRICS_NOTE] + ([] if total else [SCOPE_TOTAL_UNAVAILABLE_TEXT])
    ends = [(fan.get(q) or [0])[-1] for fan in (adv["ist"], adv["soll"], *((total["ist"], total["soll"]) if total else ()))
            for q in ("p10", "p50", "p90")]
    if any(int(v) < 0 for v in ends):
        notes.append(SCOPE_NEGATIVE_END_NOTE)
    return [table, Spacer(1, 2 * mm), *[_note(text) for text in notes]]
