"""Sprint U-P17c (2026-05-22): Kennzahlen-Tabelle für Backtest-PDF.

Spalten: 1 (nur SOLL) oder 2 (SOLL + Benchmark). Zeilen: Total-Return,
CAGR, Vol, Sharpe, Jahresend-Drawdown, Best/Worst Year (mit Year-Label),
Win-Rate, Start-/Endwert.
"""
from __future__ import annotations

from typing import Mapping

from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, Table, TableStyle

from core.fee_agreement import benchmark_fee_notice_label, with_side_fee_notices  # H-316
from core.customer_terms import (
    BACKTEST_METRIC_PCT_DECIMALS as _DEC,
    BACKTEST_NOT_SHOWN_CELL,
    DRAWDOWN_LABEL_ANNUAL,
    benchmark_basis_short as _benchmark_basis_short,
    fund_cost_basis,
    strategy_basis_short,
    required_notices,
    METRIC_NOT_MEASURABLE,
    not_measurable_foot,  # H-340
    METRIC_NOT_MEASURABLE_DEFAULT_REASON,
)
from services.pdf.components.header import _esc
from core.presentation_rounding import (
    format_amount_minor,
    format_bps_as_pct,
    format_bps_loss_pct,
    format_bps_signed_pct,
    format_minor_number,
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
)


def shows_negative(text) -> bool:
    """A1201b P3-4: Rot nur fuer einen angezeigten negativen Wert (Text beginnt
    mit «-» oder «−»); 0.0 % und auf 0.0 % gerundete Werte bleiben schwarz."""
    return str(text).lstrip().startswith(("-", "\u2212"))


def _fmt_pct_bps(bps: int, decimals: int = 1) -> str:
    return format_bps_as_pct(int(bps or 0), decimals=decimals)


def _fmt_signed_pct_bps(bps: int, decimals: int = 1) -> str:
    return format_bps_signed_pct(int(bps or 0), decimals=decimals)


def _fmt_chf(rappen: int, currency: str, value_basis: str = "amount") -> str:
    # N-894-10: Mandatswaehrung statt fest CHF.
    # H-306 AUD-BT-08: Indexbasis (Start = 100) ist kein Geldbetrag.
    if value_basis == "index":
        return format_index_value(rappen)
    return format_amount_minor(int(rappen or 0), currency)


def format_index_value(rappen: int) -> str:
    """Indexierter Wert (Start = 100, gespeichert x100) ohne Waehrung: «Index 163.4»."""
    return f"Index {format_minor_number(int(rappen or 0), decimals=1)}"


_METRIC_KEYS = ("total_return_bps", "cagr_bps", "vol_bps", "sharpe_x100", "max_drawdown_bps",
                "best_year_bps", "worst_year_bps", "win_rate_x100", "start_value_rappen",
                "end_value_rappen")


def unmeasurable_reasons(metric_sets, overall_reason: str | None = None) -> list[str]:
    """H-306: Gruende fuer «nicht messbar» -- zuerst der Gesamtgrund
    (metrics_status), dann je nicht messbarer Kennzahl ``metric_notes[key]``
    bzw. ``metric_notes["all"]``, ohne Doppelungen; sonst der Standardtext."""
    reasons: list[str] = [overall_reason] if overall_reason else []
    for metrics in metric_sets:
        if not metrics:
            continue
        notes = metrics.get("metric_notes") or {}
        for key in _METRIC_KEYS:
            if metrics.get(key) is None:
                text = notes.get(key) or notes.get("all")
                if text and text not in reasons:
                    reasons.append(str(text))
    return reasons or [METRIC_NOT_MEASURABLE_DEFAULT_REASON]


def cost_basis_short(fee_bps, fee_basis, fee_source=None, *, own_funds_net: bool = False) -> str:
    """H-306 AUD-BT-10 / C305-01: Kostenbasis im Spaltenkopf (eine Quelle:
    ``core.customer_terms.strategy_basis_short``; ohne ``fee_basis`` nie
    «gemäss Vereinbarung»). A1201 P2-3: ``own_funds_net`` -- eigene Fonds mit Fondskosten im NAV."""
    return strategy_basis_short(fee_bps, fee_basis, fee_source, own_funds_net=own_funds_net)


def benchmark_basis_short(fee_bps, data_source_series=None) -> str:
    """H-318a F-2/F-7 (``core.customer_terms.benchmark_basis_short``)."""
    return _benchmark_basis_short(fee_bps, data_source_series)


def fee_component_labels(components) -> list[tuple[str, str]]:
    """H-306 AUD-BT-10: ``[{"label", "bps"}]`` -> ``[(Bezeichnung, «1.00 %»)]``."""
    return [
        (str(c.get("label") or c.get("key")), format_bps_as_pct(int(c.get("bps") or 0), decimals=2))
        for c in (components or ()) if int(c.get("bps") or 0) > 0
    ]


def backtest_notices(*, currency, resolution_used, strategy_fee_bps, fee_basis, benchmark_fee_bps,
                     benchmark_present, fee_components, return_currency, converted_currencies,
                     return_basis_series, data_source_series=None, fee_source=None,
                     daily_price_provenance=None,
                     fee_deduction=None, benchmark_side_fee=None, comparison_equivalence=None,
                     blocked=False, fee_schedule=False) -> list[dict]:
    """Pflichthinweise der Backtest-Darstellung (Backtest-PDF und Depotcheck),
    Texte aus core/customer_terms.py (H-292 BT-07, H-306)."""
    fee = max(0, int(strategy_fee_bps or 0))
    bm_fee = max(0, int(benchmark_fee_bps or 0))
    notices = required_notices(
        currency=currency,
        resolution_used=resolution_used,
        fee_label=format_bps_as_pct(fee, decimals=2) if fee > 0 else None,
        fee_basis=fee_basis,
        return_currency=return_currency,
        converted_currencies=converted_currencies,
        fee_components=fee_component_labels(fee_components),
        fee_source=fee_source,
        benchmark_present=bool(benchmark_present),
        benchmark_fee_label=benchmark_fee_notice_label(
            format_bps_as_pct(bm_fee, decimals=2) if bm_fee > 0 else None, benchmark_side_fee),
        return_basis_series=return_basis_series,
        data_source_series=data_source_series,
        daily_price_provenance=daily_price_provenance,
        blocked=bool(blocked),
        **strategy_vat(fee, fee_deduction),
        fee_schedule=bool(fee_schedule),
    )
    # H-316: Gleichwertigkeit und Produktkosten wie API/App (core.fee_agreement).
    return with_side_fee_notices(notices, benchmark_side_fee, comparison_equivalence, bool(benchmark_present),
                                 fund_cost_basis(data_source_series))


def strategy_vat(fee_bps, fee_deduction) -> dict:
    """C305-01: MWST-Status der Strategie aus ``fee_deduction`` (wie API)."""
    side = ((fee_deduction or {}).get("strategy")) or {}
    return {"fee_bps": int(fee_bps or 0), "fee_vat_status": side.get("vat_status"),
            "fee_vat_rate_bps": side.get("vat_rate_bps")}


def make_backtest_metrics_table(
    soll_metrics: Mapping,
    benchmark_metrics: Mapping | None = None,
    *,
    primary_label: str = "SOLL-Strategie",
    currency: str = "CHF",
    drawdown_label: str = DRAWDOWN_LABEL_ANNUAL,
    unmeasurable_reason: str | None = None,
    value_basis: str = "amount",
    benchmark_label: str = "Benchmark",
    row_padding: float = 4,
    width_mm: float | None = None,
) -> Table:
    """Returns Table mit Backtest-Kennzahlen.

    Layout: Linke Spalte = Label, weitere = SOLL (+ Benchmark).
    """
    cols = [(primary_label, soll_metrics)]
    if benchmark_metrics:
        cols.append((benchmark_label, benchmark_metrics))

    # Header
    header = [Paragraph(f'<font name="{FONT_BOLD}">Kennzahl</font>', _cell_style())]
    for label, _m in cols:
        header.append(Paragraph(
            f'<para align="right"><font name="{FONT_BOLD}">{_esc(label)}</font></para>',
            _cell_style(),
        ))

    rows: list[list] = [header]

    def add_row(label: str, render_fn, *, bold: bool = False, neg_color: bool = False):
        cells = [Paragraph(
            f'<font name="{FONT_BOLD}">{_esc(label)}</font>' if bold
            else f'{_esc(label)}',
            _cell_style(),
        )]
        for _lbl, m in cols:
            val = render_fn(m)
            style = '<para align="right">'
            red = neg_color and shows_negative(val)
            if red:
                style += '<font color="#7f1d1d">'
            if bold:
                style += '<b>'
            style += _esc(str(val))
            if bold:
                style += '</b>'
            if red:
                style += '</font>'
            style += '</para>'
            cells.append(Paragraph(style, _cell_style()))
        rows.append(cells)

    # H-294 (C294-03): None = nicht messbar -- nie als 0 rendern.
    na_seen: list[bool] = []

    def measured(key: str, fmt):
        def render(m):
            value = m.get(key)
            if value is None:
                na_seen.append(True)
                return METRIC_NOT_MEASURABLE
            return fmt(int(value), m)
        return render

    def year_label(key: str):
        return lambda m: f' ({m[key]})' if m.get(key) else ""

    # H-341 P2-E: Hinweis an gemessenen Kennzahlen (z. B. fortgeschriebener
    # Devisenkurs am Schlusstag) -- Fussnote «¹» an Gesamtrendite und Endwert.
    measured_note = next((str((m.get("metric_notes") or {}).get("total_return_bps"))
                          for m in (soll_metrics, benchmark_metrics)
                          if m and m.get("total_return_bps") is not None
                          and (m.get("metric_notes") or {}).get("total_return_bps")), None)
    mark = " ¹" if measured_note else ""
    # H-318a F-8: Nachkommastellen aus einer Quelle (core.customer_terms, wie App).
    add_row("Gesamtrendite" + mark, measured(
        "total_return_bps", lambda v, m: _fmt_signed_pct_bps(v, decimals=_DEC["total_return_bps"])))
    add_row("CAGR (annualisiert)",
            measured("cagr_bps", lambda v, m: _fmt_signed_pct_bps(v, decimals=_DEC["cagr_bps"])))
    add_row("Volatilität (annualisiert)",
            measured("vol_bps", lambda v, m: _fmt_pct_bps(v, decimals=_DEC["vol_bps"])))
    # K-25a: verwendeter risikofreier Satz (Liquiditaetsrendite der wirksamen
    # Kapitalmarktannahmen) im Zeilentitel; ohne Satz keine Sharpe-Ratio.
    risk_free_bps = soll_metrics.get("risk_free_bps")
    # [INT] K-25a x H-292 BT-05: im Backtest ist der Satz das Mittel der
    # historischen Liquiditaetsrendite derselben Periode, nicht die CMA.
    historical = soll_metrics.get("risk_free_basis") == "historical_liquidity_same_period"
    add_row("Sharpe-Ratio" if risk_free_bps is None else (
                f"Sharpe-Ratio (risikofrei {'Ø ' if historical else ''}"
                f"{format_bps_as_pct(int(risk_free_bps), decimals=2)}, "
                + ("historische Liquiditätsrendite derselben Periode)" if historical
                   else "Liquiditätsrendite der Kapitalmarktannahmen)")),
            measured("sharpe_x100", lambda v, m: format_minor_number(v, decimals=2)))
    # H-294: Drawdown auf Jahresendwerten heisst «Jahresend-Drawdown».
    add_row(drawdown_label,
            measured("max_drawdown_bps",
                     lambda v, m: format_bps_loss_pct(int(v or 0), decimals=_DEC["max_drawdown_bps"])),
            neg_color=True)
    add_row("Bestes Jahr",
            measured("best_year_bps",
                     lambda v, m: _fmt_signed_pct_bps(v, decimals=_DEC["best_year_bps"])
                     + year_label("best_year_label")(m)))
    add_row("Schlechtestes Jahr",
            measured("worst_year_bps",
                     lambda v, m: _fmt_signed_pct_bps(v, decimals=_DEC["worst_year_bps"])
                     + year_label("worst_year_label")(m)))
    add_row("Anteil positiver Jahre",
            measured("win_rate_x100",
                     lambda v, m: _fmt_pct_bps(v, decimals=_DEC["win_rate_x100"])
                     + f' ({int(m.get("positive_years", 0) or 0)}/{int(m.get("years_count", 0) or 0)})'))
    add_row("Startwert",
            measured("start_value_rappen", lambda v, m: _fmt_chf(v, currency, value_basis)))
    add_row("Endwert" + mark,
            measured("end_value_rappen", lambda v, m: _fmt_chf(v, currency, value_basis)),
            bold=True)
    note_row = None
    if measured_note:
        note_row = len(rows)
        rows.append([Paragraph(f'<font color="#475569">¹ {_esc(measured_note)}</font>', _cell_style())]
                    + [""] * len(cols))
    if na_seen:
        # H-306: konkrete Gruende des Rechenkerns je Kennzahl (metric_notes,
        # z. B. kein risikofreier Satz in der Referenzwaehrung) statt Pauschaltext.
        foot = not_measurable_foot(unmeasurable_reasons(  # H-340: ganze Sätze
            [soll_metrics, benchmark_metrics], unmeasurable_reason))
        rows.append([Paragraph(
            f'<font color="#475569">{_esc(foot)}</font>',
            _cell_style(),
        )] + [""] * len(cols))

    page_width, _ = PAGE_SIZE
    table_width = page_width - 24 * mm if width_mm is None else float(width_mm) * mm
    if benchmark_metrics:
        col_widths = [table_width * 0.40, table_width * 0.30, table_width * 0.30]
    else:
        col_widths = [table_width * 0.55, table_width * 0.45]

    table = Table(rows, colWidths=col_widths, repeatRows=1)
    table.setStyle(TableStyle([
        ("FONTNAME", (0, 0), (-1, 0), FONT_BOLD),
        ("FONTSIZE", (0, 0), (-1, 0), FONT_SIZE_TABLE_HEADER),
        ("FONTSIZE", (0, 1), (-1, -1), FONT_SIZE_TABLE),
        ("BACKGROUND", (0, 0), (-1, 0), COLOR_TABLE_HEADER_BG),
        ("TEXTCOLOR", (0, 0), (-1, 0), COLOR_TEXT_LIGHT),
        ("LINEBELOW", (0, 0), (-1, 0), 0.8, COLOR_BORDER),
        ("LINEBELOW", (0, 1), (-1, -1), 0.3, COLOR_BORDER),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING", (0, 0), (-1, -1), row_padding),
        ("BOTTOMPADDING", (0, 0), (-1, -1), row_padding),
        ("LEFTPADDING", (0, 0), (-1, -1), 6),
        ("RIGHTPADDING", (0, 0), (-1, -1), 6),
        *([("SPAN", (0, len(rows) - 1), (-1, len(rows) - 1))] if na_seen else []),
        *([("SPAN", (0, note_row), (-1, note_row))] if note_row is not None else []),
    ]))
    return table


def _cell_style():
    from reportlab.lib.styles import ParagraphStyle
    return ParagraphStyle(
        "BTMetricCell",
        fontName=FONT_DEFAULT,
        fontSize=FONT_SIZE_TABLE,
        leading=11,
        spaceAfter=0,
    )


# ---------------------------------------------------------------------------
# H-314 W4-2: Kennzahlen vor und nach Gebuehren gleich prominent (eine Spalte
# je Seite und Basis), Tracking Error / Information Ratio / Differenz CAGR aus
# dem Rechenkern (core.backtest_relative); Jahresrenditen und Zeitfenster als
# echte Tabellen. Keine Rechnung hier: nur Anzeige der gelieferten Werte.
# ---------------------------------------------------------------------------
REFERENCE_CELL = "Bezugsgrösse"
WINDOWS_REASON_SEE_METRICS = "Zeitraum zu kurz, Grund siehe Kennzahlen."


def format_te(bps) -> str:
    return format_bps_as_pct(int(bps), decimals=2)


def format_ir(x100) -> str:
    return format_minor_number(int(x100), decimals=2)


def relative_cell(rel: Mapping | None, key: str, reasons: list, not_shown: list | None = None) -> str:
    """Zelle einer relativen Kennzahl; ``None`` = «nicht messbar» mit Grund,
    bei nicht gleichwertigem Vergleich «nicht ausgewiesen» (H-324 P1-2)."""
    if not rel:
        return METRIC_NOT_MEASURABLE
    value = rel.get(key)
    hidden = rel.get("not_shown") or {}
    if value is None and key in (hidden.get("keys") or ()):
        if not_shown is not None and hidden.get("text") and hidden["text"] not in not_shown:
            not_shown.append(str(hidden["text"]))
        return BACKTEST_NOT_SHOWN_CELL
    if value is None:
        note = rel.get("note")
        if note and note not in reasons:
            reasons.append(str(note))
        return METRIC_NOT_MEASURABLE
    if key == "te_bps":
        return format_te(value)
    if key == "ir_x100":
        return format_ir(value)
    return _fmt_signed_pct_bps(int(value), decimals=2)


def make_gross_net_metrics_table(
    columns: list[tuple[str, Mapping, Mapping | None, bool]],
    *,
    currency: str,
    drawdown_label: str = DRAWDOWN_LABEL_ANNUAL,
    unmeasurable_reason: str | None = None,
    value_basis: str = "amount",
    sharpe_label: str = "Sharpe-Ratio",
    row_padding: float = 1.2,
) -> Table:
    """``columns`` = ``[(Spaltenkopf, Kennzahlen, relative Kennzahlen | None,
    ist_Bezugsgroesse)]``. Relative Zeilen (TE, IR, Differenz CAGR) stehen in
    den Strategiespalten; Benchmarkspalten zeigen «Bezugsgrösse»."""
    header = [Paragraph(f'<font name="{FONT_BOLD}">Kennzahl</font>', _cell_style())]
    for label, _m, _r, _ref in columns:
        header.append(Paragraph(f'<para align="right"><font name="{FONT_BOLD}">{_esc(label)}</font></para>',
                                _cell_style()))
    rows: list[list] = [header]
    na_seen: list[bool] = []
    base_na: list[bool] = []  # eine Grund-Kennzahl fehlt (sonst nur der relative Grund)
    reasons: list[str] = []
    not_shown: list[str] = []

    def cell(text: str, *, bold=False, neg=False):
        inner = _esc(str(text))
        if bold:
            inner = f"<b>{inner}</b>"
        if neg and shows_negative(text):
            inner = f'<font color="#7f1d1d">{inner}</font>'
        return Paragraph(f'<para align="right">{inner}</para>', _cell_style())

    def metric_row(label, key, fmt, *, bold=False, neg=False, suffix=None):
        out = [Paragraph(f'<font name="{FONT_BOLD}">{_esc(label)}</font>' if bold else _esc(label), _cell_style())]
        for _l, m, _r, _ref in columns:
            value = (m or {}).get(key)
            if value is None:
                na_seen.append(True)
                base_na.append(True)
                out.append(cell(METRIC_NOT_MEASURABLE))
            else:
                out.append(cell(fmt(int(value)) + (suffix(m) if suffix else ""), bold=bold, neg=neg))
        rows.append(out)

    def relative_row(label, key):
        out = [Paragraph(_esc(label), _cell_style())]
        for _l, _m, rel, ref in columns:
            if ref:
                out.append(cell(REFERENCE_CELL))
                continue
            text = relative_cell(rel, key, reasons, not_shown)
            if text == METRIC_NOT_MEASURABLE:
                na_seen.append(True)
            out.append(cell(text))
        rows.append(out)

    year = (lambda k: (lambda m: f" ({m[k]})" if m.get(k) else ""))
    # int4c (#1175 x #1178, H-341 P2-E): Hinweis an gemessenen Kennzahlen
    # (fortgeschriebener Devisenkurs am Schlusstag) -- «¹» an Gesamtrendite und
    # Endwert wie in make_backtest_metrics_table, Fussnote unter der Tabelle.
    measured_note = next((str((m.get("metric_notes") or {}).get("total_return_bps"))
                          for _l, m, _r, _ref in columns
                          if m and m.get("total_return_bps") is not None
                          and (m.get("metric_notes") or {}).get("total_return_bps")), None)
    mark = " ¹" if measured_note else ""
    metric_row("Gesamtrendite" + mark, "total_return_bps", lambda v: _fmt_signed_pct_bps(v, decimals=_DEC["total_return_bps"]))
    metric_row("CAGR (annualisiert)", "cagr_bps", lambda v: _fmt_signed_pct_bps(v, decimals=_DEC["cagr_bps"]))
    metric_row("Volatilität (annualisiert)", "vol_bps", lambda v: _fmt_pct_bps(v, decimals=_DEC["vol_bps"]))
    metric_row(sharpe_label, "sharpe_x100", lambda v: format_minor_number(v, decimals=2))
    metric_row(drawdown_label, "max_drawdown_bps",
               lambda v: format_bps_loss_pct(int(v or 0), decimals=_DEC["max_drawdown_bps"]), neg=True)
    metric_row("Bestes Jahr", "best_year_bps", lambda v: _fmt_signed_pct_bps(v, decimals=_DEC["best_year_bps"]),
               suffix=year("best_year_label"))
    metric_row("Schlechtestes Jahr", "worst_year_bps",
               lambda v: _fmt_signed_pct_bps(v, decimals=_DEC["worst_year_bps"]), suffix=year("worst_year_label"))
    metric_row("Anteil positiver Jahre", "win_rate_x100", lambda v: _fmt_pct_bps(v, decimals=_DEC["win_rate_x100"]),
               suffix=lambda m: f' ({int(m.get("positive_years", 0) or 0)}/{int(m.get("years_count", 0) or 0)})')
    if any(not ref for *_x, ref in columns) and any(ref for *_x, ref in columns):
        relative_row("Tracking Error", "te_bps")
        relative_row("Information Ratio", "ir_x100")
        relative_row("Differenz CAGR zur Vergleichsgrösse", "cagr_diff_bps")
    metric_row("Startwert", "start_value_rappen", lambda v: _fmt_chf(v, currency, value_basis))
    metric_row("Endwert" + mark, "end_value_rappen", lambda v: _fmt_chf(v, currency, value_basis), bold=True)
    foot: list[str] = [f"¹ {measured_note}"] if measured_note else []
    if na_seen:
        base = (unmeasurable_reasons([m for _l, m, _r, _ref in columns], unmeasurable_reason)
                if base_na else [])
        foot.append(not_measurable_foot(base + reasons))  # H-340: ganze Sätze
    foot += [f"{t}." for t in not_shown]
    if foot:
        rows.append([Paragraph(f'<font color="#475569">{_esc(" ".join(foot))}</font>',
                               _cell_style())] + [""] * len(columns))
    page_width, _ = PAGE_SIZE
    table_width = page_width - 24 * mm
    first = 0.30 if len(columns) >= 3 else 0.40
    col_widths = [table_width * first] + [table_width * (1 - first) / len(columns)] * len(columns)
    table = Table(rows, colWidths=col_widths, repeatRows=1)
    table.setStyle(_grid_style(row_padding, span_last=bool(foot), n_rows=len(rows)))
    return table


def _grid_style(row_padding: float, *, span_last: bool = False, n_rows: int = 0, header_rows: int = 1):
    return TableStyle([
        ("FONTNAME", (0, 0), (-1, header_rows - 1), FONT_BOLD),
        ("FONTSIZE", (0, 0), (-1, header_rows - 1), FONT_SIZE_TABLE_HEADER),
        ("FONTSIZE", (0, header_rows), (-1, -1), FONT_SIZE_TABLE),
        ("BACKGROUND", (0, 0), (-1, header_rows - 1), COLOR_TABLE_HEADER_BG),
        ("TEXTCOLOR", (0, 0), (-1, header_rows - 1), COLOR_TEXT_LIGHT),
        ("LINEBELOW", (0, header_rows - 1), (-1, header_rows - 1), 0.8, COLOR_BORDER),
        ("LINEBELOW", (0, header_rows), (-1, -1), 0.3, COLOR_BORDER),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING", (0, 0), (-1, -1), row_padding),
        ("BOTTOMPADDING", (0, 0), (-1, -1), row_padding),
        ("LEFTPADDING", (0, 0), (-1, -1), 6),
        ("RIGHTPADDING", (0, 0), (-1, -1), 6),
        *([("SPAN", (0, n_rows - 1), (-1, n_rows - 1))] if span_last else []),
    ])


def _text_cell(text: str, *, right: bool = True, bold: bool = False):
    inner = _esc(str(text))
    if bold:
        inner = f'<font name="{FONT_BOLD}">{inner}</font>'
    return Paragraph(f'<para align="right">{inner}</para>' if right else inner, _cell_style())


def make_fee_comparison_table(rows: list[tuple[str, str, str, str, str, str]], *, row_padding: float = 1.6) -> Table:
    """H-314 W4-2 (Koordinator Punkt 2): Brutto/netto als echte Tabelle.
    ``rows`` = ``[(Pfad, Kosten p.a., Endwert vor, Endwert nach, Kostenwirkung, in %)]``."""
    head = ["Pfad", "Kosten p.a. (abgezogen)", "Endwert brutto", "Endwert netto",
            "Kostenwirkung gesamt", "in % des Endwerts brutto"]
    data = [[_text_cell(h, right=i > 1, bold=True) for i, h in enumerate(head)]]
    data += [[_text_cell(v, right=i > 1) for i, v in enumerate(r)] for r in rows]
    page_width, _ = PAGE_SIZE
    w = page_width - 24 * mm
    table = Table(data, colWidths=[w * 0.16, w * 0.24, w * 0.15, w * 0.15, w * 0.14, w * 0.16], repeatRows=1)
    table.setStyle(_grid_style(row_padding))
    return table


def make_fund_series_table(rows, headers, *, row_padding: float = 1.6,
                           widths: tuple[float, ...] = (0.24, 0.10, 0.40, 0.26)) -> Table:
    """PK-36: Herkunft der Renditen je Position mit eigenem Fonds
    (Texte vom Server, ``core.customer_terms.fund_series_rows``)."""
    right = 1 if len(headers) == 4 else -1  # Spalte «Anteil» rechtsbuendig
    data = [[_text_cell(h, right=i == right, bold=True) for i, h in enumerate(headers)]]
    data += [[_text_cell(v, right=i == right) for i, v in enumerate(r)] for r in rows]
    page_width, _ = PAGE_SIZE
    w = page_width - 24 * mm
    # A1201 P1-1: beliebig viele Fonds -- die Tabelle bricht mit wiederholtem
    # Kopf zwischen Zeilen um. A1201b P1-1: nie innerhalb einer Zeile
    # (``splitInRow`` setzte den Kopf ueber einen leeren ersten Zeilenteil:
    # Kopf allein am Seitenende); die Texte sind begrenzt (hoechstens drei
    # Fondsnamen je Zelle), jede Zeile passt auf eine Seite.
    table = Table(data, colWidths=[w * f for f in widths], repeatRows=1)
    table.setStyle(_grid_style(row_padding))
    return table


def _group_labels(comparison: Mapping | None) -> tuple[dict, dict]:
    """Spaltengruppen und Benchmark-Beschriftung je Basis vom Server (H-324 P1-2)."""
    comparison = comparison or {}
    groups = dict(comparison.get("group_labels") or {"gross": "vor Gebühren", "net": "nach Gebühren"})
    bench = dict(comparison.get("benchmark_labels") or {"gross": "", "net": ""})
    return groups, bench


def make_annual_returns_table(table: Mapping, *, with_benchmark: bool, gross_only: bool,
                              comparison: Mapping | None = None, foot: list[str] | None = None,
                              row_padding: float = 1.2) -> Table:
    """Jahresrenditen je vollem Kalenderjahr (aus ``annual_table`` des Rechenkerns):
    Strategie, Benchmark und Differenz, vor und (mit Vereinbarung) nach Gebühren.
    Nicht gleichwertig (Benchmark vor Gebühren): Benchmark «vor Gebühren»
    beschriftet, Differenz netto «nicht ausgewiesen»."""
    pct = lambda v: _fmt_signed_pct_bps(int(v), decimals=2)  # noqa: E731
    labels, bench_labels = _group_labels(comparison)
    groups = [("gross", labels["gross"])] + ([] if gross_only else [("net", labels["net"])])
    per = 3 if with_benchmark else 1
    top = [_text_cell("", right=False)]
    sub = [_text_cell("Jahr", right=False, bold=True)]
    for basis, label in groups:
        top += [_text_cell(label, right=False, bold=True)] + [""] * (per - 1)
        bench_head = "Benchmark" + (f" {bench_labels[basis]}" if bench_labels.get(basis) != label
                                    and bench_labels.get(basis) else "")
        sub += [_text_cell("Strategie", bold=True)] + (
            [_text_cell(bench_head, bold=True), _text_cell("Differenz", bold=True)] if with_benchmark else [])
    data = [top, sub]
    for row in table.get("rows") or ():
        cells = [_text_cell(str(row["year"]), right=False)]
        for basis, _label in groups:
            cells.append(_text_cell(pct(row[f"strategy_{basis}_bps"])))
            if with_benchmark:
                cells.append(_text_cell(pct(row[f"benchmark_{basis}_bps"])))
                active = row.get(f"active_{basis}_bps")
                cells.append(_text_cell(BACKTEST_NOT_SHOWN_CELL if active is None else pct(active)))
        data.append(cells)
    # H-324 P2-4: Fussnoten als letzte Zeile -- sie brechen nie allein um.
    if foot:
        data.append([_text_cell(" ".join(foot), right=False)] + [""] * (len(groups) * per))
    page_width, _ = PAGE_SIZE
    w = page_width - 24 * mm
    n = len(groups) * per
    widths = [w * 0.16] + [w * 0.84 / n] * n
    style = _grid_style(row_padding, header_rows=2, span_last=bool(foot), n_rows=len(data))
    for g in range(len(groups)):
        style.add("SPAN", (1 + g * per, 0), (g * per + per, 0))
        style.add("LINEBELOW", (1 + g * per, 0), (g * per + per, 0), 0.5, COLOR_BORDER)
    tbl = Table(data, colWidths=widths, repeatRows=2)
    tbl.setStyle(style)
    return tbl


def make_windows_table(windows: Mapping, relative: Mapping, *, gross_only: bool,
                       comparison: Mapping | None = None, shown_reason: str | None = None,
                       row_padding: float = 1.4) -> Table:
    """Feste Zeitfenster (Standard, letzte 5 und 10 volle Jahre) mit Differenz
    CAGR, Tracking Error und Information Ratio je Basis."""
    labels, _bench = _group_labels(comparison)
    groups = [("gross", labels["gross"])] + ([] if gross_only else [("net", labels["net"])])
    top = [_text_cell("", right=False), ""]
    sub = [_text_cell("Fenster", right=False, bold=True), _text_cell("Zeitraum", right=False, bold=True)]
    for _b, label in groups:
        top += [_text_cell(label, right=False, bold=True), "", ""]
        sub += [_text_cell("Differenz CAGR", bold=True), _text_cell("Tracking Error", bold=True),
                _text_cell("Information Ratio", bold=True)]
    data = [top, sub]
    spans = []
    reasons: list[str] = []
    not_shown: list[str] = []
    for key in ("standard", "rolling_5", "rolling_10"):
        win = windows.get(key) or {}
        cells = [_text_cell(str(win.get("label") or key), right=False)]
        if win.get("start_year") is None:
            cells.append(_text_cell(str(win.get("note") or METRIC_NOT_MEASURABLE), right=False))
            cells += [""] * (3 * len(groups))
            spans.append(len(data))
        else:
            cells.append(_text_cell(str(win.get("span_text") or f"{win['start_year']}–{win['end_year']} ({win['years']} J.)"),
                                    right=False))
            for basis, _label in groups:
                rel = (relative.get(key) or {}).get(basis)
                for metric in ("cagr_diff_bps", "te_bps", "ir_x100"):
                    cells.append(_text_cell(relative_cell(rel, metric, reasons, not_shown)))
        data.append(cells)
    # H-324 P1-2: der Warnsatz steht IN der Tabelle (letzte Zeile), nie allein
    # auf der Folgeseite; er erklaert «nicht ausgewiesen».
    warn = (comparison or {}).get("text") if not_shown else None
    if shown_reason:
        # H-324 P2-4: der Grund steht schon unter den Kennzahlen -- nur verweisen.
        reasons = [WINDOWS_REASON_SEE_METRICS if r == shown_reason else r for r in reasons]
        reasons = list(dict.fromkeys(reasons))
    foot = ([not_measurable_foot(reasons)] if reasons else []) + (
        [str(warn)] if warn else [f"{t}." for t in not_shown])
    standard = windows.get("standard") or {}
    if standard.get("start_year") is not None and standard.get("note"):
        foot.insert(0, str(standard["note"]))  # H-340: ganze Laufzeit mit Lücke benannt
    if foot:
        data.append([_text_cell(" ".join(foot), right=False)] + [""] * (1 + 3 * len(groups)))
    page_width, _ = PAGE_SIZE
    w = page_width - 24 * mm
    n = 3 * len(groups)
    # H-324: «nicht ausgewiesen» einzeilig; H-340: Zeitraum mit Lücke höchstens zweizeilig
    widths = [w * 0.11, w * 0.18] + [w * 0.71 / n] * n
    style = _grid_style(row_padding, header_rows=2, span_last=bool(foot), n_rows=len(data))
    for g in range(len(groups)):
        style.add("SPAN", (2 + g * 3, 0), (4 + g * 3, 0))
        style.add("LINEBELOW", (2 + g * 3, 0), (4 + g * 3, 0), 0.5, COLOR_BORDER)
    for r in spans:
        style.add("SPAN", (1, r), (-1, r))
    tbl = Table(data, colWidths=widths, repeatRows=2)
    tbl.setStyle(style)
    return tbl
