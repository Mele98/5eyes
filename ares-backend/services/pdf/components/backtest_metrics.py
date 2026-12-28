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
    DRAWDOWN_LABEL_ANNUAL,
    benchmark_basis_short as _benchmark_basis_short,
    fund_cost_basis,
    strategy_basis_short,
    required_notices,
    METRIC_NOT_MEASURABLE,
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


def cost_basis_short(fee_bps, fee_basis, fee_source=None) -> str:
    """H-306 AUD-BT-10 / C305-01: Kostenbasis im Spaltenkopf (eine Quelle:
    ``core.customer_terms.strategy_basis_short``; ohne ``fee_basis`` nie
    «gemäss Vereinbarung»)."""
    return strategy_basis_short(fee_bps, fee_basis, fee_source)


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
                     blocked=False) -> list[dict]:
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
            if neg_color:
                style += '<font color="#7f1d1d">'
            if bold:
                style += '<b>'
            style += _esc(str(val))
            if bold:
                style += '</b>'
            if neg_color:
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
        reason = " ".join(unmeasurable_reasons(
            [soll_metrics, benchmark_metrics], unmeasurable_reason))
        rows.append([Paragraph(
            f'<font color="#475569">{_esc(METRIC_NOT_MEASURABLE)}: {_esc(reason)}</font>',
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
