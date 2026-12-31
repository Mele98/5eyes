"""Sprint 11: 5 farbcodierte Metric-Boxes fuer Risiko-Indikatoren.

Frontend-Vorlage: "Risikoindikatoren & Prognose (Monte Carlo)"
- Erwartete Rendite (p.a. langfristig)
- Median CAGR (geometrisch)
- Volatilitaet (p.a. annualisiert)
- Max. Drawdown (historisch) — orange Akzent
- VaR 95% (1-Jahres-Risiko) — rot Akzent
"""
from __future__ import annotations

from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, Table, TableStyle

from core.customer_terms import MAX_DRAWDOWN_LABEL  # H-350 A3: ein Begriff mit Glossar und Bericht
from core.fee_agreement import FORECAST_FEE_SCOPE_NOTE
from services.pdf.components.header import _esc
from services.pdf.components.sollist_vergleich import NOT_MEANINGFUL, depleted
from core.presentation_rounding import format_bps_as_pct
from services.pdf.styles import (
    COLOR_BORDER,
    COLOR_BORDER_DANGER,
    COLOR_BORDER_WARN,
    PAGE_SIZE,
    make_paragraph_styles,
)


def make_risiko_metriken_section(
    *,
    expected_return_bps: int | None,
    median_cagr_bps: int | None,
    volatility_bps: int | None,
    max_drawdown_bps: int | None,
    var_95_bps: int | None,
    depletion_note: str | None = None,
) -> list:
    """5 Metric-Boxes in einer Tabellen-Zeile."""
    # N-858-12: Die Monte-Carlo-Kennzahlen sind None, wenn sie fehlen; 0 ist
    # ein gerechneter Wert. Die CMA-Felder sind int ohne None (0 = fehlt).
    if not any([expected_return_bps, volatility_bps]) and all(
        value is None for value in (median_cagr_bps, max_drawdown_bps, var_95_bps)
    ):
        return []

    # E2E2-03: Titel war "Risikoindiktatoren" (Tippfehler, in Versalien gedruckt).
    flowables = [_section_title("Risikoindikatoren & Prognose (Monte Carlo)")]
    # E2E2-03: bei Vermoegensverzehr im mittleren Verlauf sind Median-CAGR und
    # Drawdown -100 % -- nicht aussagekraeftig, Hinweis wie in der App.
    depleted_mc = depleted(depletion_note, median_cagr_bps)
    na_text = NOT_MEANINGFUL
    na_sub = depletion_note or "Vermögen aufgebraucht"

    boxes = [
        # H-291 §4 / R-00c: vor TER (keine Produktauswahl gebunden) und vor
        # Gebuehren -- kein Nettoergebnis.
        ("Erwartete Rendite", _fmt_pct(expected_return_bps), "p.a., vor TER und Gebühren", COLOR_BORDER),
        ("Median CAGR", na_text, na_sub, COLOR_BORDER) if depleted_mc
        else ("Median CAGR", _fmt_mc_pct(median_cagr_bps), "geometrisch", COLOR_BORDER),
        # Live-Test 2026-11 M8: Modell-Volatilitaet sqrt(w'Sigma w) der SAA --
        # nicht identisch mit der in der Simulation realisierten 1-Jahres-
        # Volatilitaet im SOLL/IST-Vergleich; daher eindeutig beschriftet.
        ("Volatilität (Modell)", _fmt_pct(volatility_bps), "p.a., aus Kapitalmarktannahmen", COLOR_BORDER),
        # DRAWDOWN-TIME-GRID-001: die Quellenangabe lautete "historisch". Der
        # Wert ist aber `target_max_drawdown_p50_bps` -- der Median der
        # simulierten Max-Drawdown-Verteilung, in einem Abschnitt, der selbst
        # "(Monte Carlo)" heisst. Kundensichtbar falsch etikettiert; keine
        # historische Beobachtung fliesst hier ein.
        (MAX_DRAWDOWN_LABEL, na_text, na_sub, COLOR_BORDER_WARN) if depleted_mc
        else (MAX_DRAWDOWN_LABEL, _fmt_mc_pct(max_drawdown_bps, neg=True), "Median, simuliert", COLOR_BORDER_WARN),
        ("VaR 95 %", _fmt_mc_pct(var_95_bps, neg=True), "1-Jahres-Risiko", COLOR_BORDER_DANGER),
    ]

    metric_widgets = []
    for label, value, subtitle, border_color in boxes:
        metric_widgets.append(_make_single_metric_with_sub(label, value, subtitle, border_color))

    page_width, _ = PAGE_SIZE
    table_width = page_width - 24 * mm
    gap = 2 * mm
    n = len(metric_widgets)
    box_width = (table_width - (n - 1) * gap) / n

    metric_table = Table(
        [metric_widgets],
        colWidths=[box_width] * n,
    )
    metric_table.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 0),
        ("RIGHTPADDING", (0, 0), (-1, -1), gap),
        ("TOPPADDING", (0, 0), (-1, -1), 0),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
    ]))
    flowables.append(metric_table)
    return flowables


def make_forecast_fee_scope_note(text: str | None = None) -> Paragraph:
    """H-291 §4 (Codex): "Eine Prognose ohne Gebuehren darf nicht als
    Nettoergebnis erscheinen." Kostenbasis von Simulation und
    Erfolgswahrscheinlichkeit (Wortlaut core.fee_agreement). R-00c: ``text`` ist
    die Kostenbasis der Simulation selbst (netto bzw. sichtbar brutto)."""
    return Paragraph(
        f'<font size="8" color="#334155">{_esc(text or FORECAST_FEE_SCOPE_NOTE)}</font>',
        make_paragraph_styles()["body"],
    )


def _make_single_metric_with_sub(label: str, value: str, subtitle: str, border_color):
    """Wie produkte._make_single_metric aber mit zusaetzlichem Subtitle."""
    from services.pdf.styles import (
        COLOR_METRIC_BG,
        FONT_BOLD,
        FONT_DEFAULT,
        FONT_SIZE_METRIC_LABEL,
        FONT_SIZE_METRIC_VALUE,
    )
    from reportlab.lib.styles import ParagraphStyle

    def _ps(after=0):
        return ParagraphStyle(
            "RiskMet",
            fontName=FONT_DEFAULT,
            fontSize=8,
            leading=10,
            spaceAfter=after,
        )

    content = [
        Paragraph(
            f'<font color="#64748b" size="{FONT_SIZE_METRIC_LABEL}"><b>'
            f'{_esc(label).upper()}</b></font>',
            _ps(),
        ),
        Paragraph(
            f'<font name="{FONT_BOLD}" size="{FONT_SIZE_METRIC_VALUE}" color="#0f172a">'
            f'{_esc(value)}</font>',
            _ps(after=2),
        ),
        Paragraph(
            f'<font color="#94a3b8" size="7"><i>{_esc(subtitle)}</i></font>',
            _ps(),
        ),
    ]
    inner = Table([[c] for c in content], colWidths=[None])
    inner.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), COLOR_METRIC_BG),
        ("BOX", (0, 0), (-1, -1), 0.8, border_color),
        ("LEFTPADDING", (0, 0), (-1, -1), 6),
        ("RIGHTPADDING", (0, 0), (-1, -1), 6),
        ("TOPPADDING", (0, 0), (-1, -1), 5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
    ]))
    return inner


def _fmt_pct(bps: int | None, *, neg: bool = False) -> str:
    if bps is None or bps == 0:
        return "—"
    if neg and bps > 0:
        return "−" + format_bps_as_pct(bps, decimals=2)
    return format_bps_as_pct(bps, decimals=2)


def _fmt_mc_pct(bps: int | None, *, neg: bool = False) -> str:
    """Wie ``_fmt_pct``, aber 0 bps wird als 0.00 % gezeigt (N-858-12)."""
    if bps is None:
        return "—"
    if bps == 0:
        return "0.00 %"  # PK-06: Prozent mit Abstand
    return _fmt_pct(bps, neg=neg)


def loss_pct_text(bps: int | None) -> str:
    """pk69e (A1182b P3-4): Verlust (positive bps) als «−22.32 %» -- eine Rundung
    und ein Minuszeichen (U+2212) fuer «Maximaler Verlust» und VaR in allen
    Kunden-PDFs (Anlagestrategie, Depot-Check)."""
    return _fmt_mc_pct(bps, neg=True)


def _section_title(text: str):
    style = make_paragraph_styles()["section_title"]
    return Paragraph(
        f'<font color="#475569" size="9"><b>{_esc(text).upper()}</b></font>',
        style,
    )
