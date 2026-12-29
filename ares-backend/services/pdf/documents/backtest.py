"""Sprint U-P17c (2026-05-22): Strategie-Backtest-PDF.

3-Seiten-Composer im A4-Landscape Ares-Layout:
1. Cover (Brand)
2. Hauptseite: Header + Meta-Zeile + Wealth-Chart + Drawdown-Chart +
   Kennzahlen-Tabelle (1 oder 2 Spalten)
3. Disclaimer + Warnings
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace

from reportlab.lib.units import mm
from reportlab.platypus import Flowable, KeepTogether, PageBreak, Paragraph, Spacer, Table, TableStyle

from core.customer_terms import (
    FEE_BASIS_AGREEMENT,
    METHOD_REBALANCING_TEXT,
    FUND_BASIS_FUNDS,
    NOTICE_BENCHMARK_ASSUMED,
    NOTICE_BENCHMARK_FUNDS,
    NOTICE_BENCHMARK_GROSS,
    NOTICE_FEE_DEDUCTION_CONVENTION,
    DATA_BASIS_TABLE_HEADER,
    backtest_period_label,
    data_basis_table,
    data_basis_table_note,
    drawdown_label,
    fee_vat_clause,
    fund_cost_basis,
    index_comparison_note,
    product_cost_sentence,
    short_reference,
)
from services.pdf.base import BacktestData, PDFContext
from services.pdf.components.backtest_metrics import (
    backtest_notices,
    benchmark_basis_short,
    cost_basis_short,
    fee_component_labels,
    format_index_value,
    make_backtest_metrics_table,
)
from services.pdf.components.cover import make_cover_page
from services.pdf.components.drawdown_chart import make_drawdown_chart
from services.pdf.components.header import _esc, make_banner_header
from services.pdf.components.text_sections import make_backtest_disclaimer_section
from services.pdf.components.wealth_chart import make_wealth_chart
from services.pdf.provisional_notice import make_provisional_notice_flowables
from core.presentation_rounding import (
    format_amount_minor,
    format_bps_as_pct,
    format_minor_number,
    format_pct_value,
)
from services.pdf.styles import (
    BUCKET_LABELS_DE,
    COLOR_BORDER,
    COLOR_TABLE_HEADER_BG,
    FONT_BOLD,
    FONT_DEFAULT,
    PAGE_SIZE,
    make_paragraph_styles,
)

BUCKET_ORDER = ("equities", "bonds", "real_estate", "alternatives", "liquidity")
# H-292 BT-04: Aufloesung und Benchmark-Art kommen als Daten im BacktestData
# (resolution_used, benchmark_context); "none" = services.backtest_strategy.
# BENCHMARK_KIND_NONE (Test haelt beide gleich, ohne neue Modulkante).
RESOLUTION_LABELS_DE = {"annual": "jährlich", "daily": "täglich"}
BENCHMARK_KIND_NONE = "none"


def build_backtest_flowables(ctx: PDFContext, data: BacktestData) -> list:
    """Strategie-Backtest-PDF mit 3 logischen Seiten."""
    data = _apply_fee_basis(data)
    flowables: list = []
    styles = make_paragraph_styles()

    advisory_label = None
    # H-306 AUD-BT-08: Indexbasis (Start = 100) ist kein Beratungsvermoegen.
    if data.initial_value_rappen and not _is_index(data):
        advisory_label = _format_chf(data.initial_value_rappen, ctx.base_currency)

    # ============================================================
    # 1. COVER
    # ============================================================
    flowables.extend(make_cover_page(
        ctx,
        document_title="Strategie-Backtest",
        document_subtitle="Historische Rendite- und Drawdown-Analyse",
    ))
    # WP-B (2026-08-01): Provisorik-Banner direkt unter dem Cover-Block,
    # noch vor dem PageBreak. Fuer CH ist ctx.provisional_notice IMMER
    # None -> No-Op (Constraint 1).
    page_width, _ = PAGE_SIZE
    flowables.extend(make_provisional_notice_flowables(
        ctx.provisional_notice, table_width=page_width - 24 * mm,
    ))
    flowables.append(PageBreak())

    # ============================================================
    # 2. HAUPTSEITE — META + CHARTS + KENNZAHLEN
    # ============================================================
    flowables.extend(make_banner_header(
        ctx,
        mandate_number=data.mandate_number,
        advisory_wealth_label=advisory_label,
        document_title="Strategie-Backtest",
    ))

    soll_hidden = bool(data.projection_hidden_hint)

    # Meta-Zeile: Zeitraum + SOLL-Allokation
    weights_summary = (
        "ausgeblendet" if soll_hidden else _weights_summary(data.soll_weights_bps)
    )
    bm_summary = _benchmark_summary(data)
    meta_parts = [
        f'<font name="{FONT_BOLD}">Zeitraum:</font> {_esc(_period_label(data))}',
        _start_value_meta(ctx, data),
        f'<font name="{FONT_BOLD}">SOLL:</font> {_esc(weights_summary)}',
    ]
    if bm_summary:
        meta_parts.append(f'<font name="{FONT_BOLD}">Benchmark:</font> {_esc(bm_summary)}')
    # H-292 BT-04: tatsaechlich verwendete Aufloesung (wie in der App).
    meta_parts.append(
        f'<font name="{FONT_BOLD}">Auflösung:</font> '
        f'{_esc(RESOLUTION_LABELS_DE.get(data.resolution_used, data.resolution_used))}'
    )
    flowables.append(Paragraph(
        f'<font name="{FONT_DEFAULT}" size="9" color="#475569">'
        + ' &nbsp;&middot;&nbsp; '.join(meta_parts)
        + '</font>',
        styles["small_muted"],
    ))
    flowables.append(Spacer(1, 1.5 * mm))
    # H-292 BT-07 (D5): Pflichthinweise direkt unter der Meta-Zeile.
    # H-318a (Koordinator): gegliedert statt Textwand -- dieselben Texte,
    # nach Thema in kurzen Absaetzen (keine Information weggelassen).
    # D1-8 (H-328 P1-1): Herkunft und Renditebasis je Reihe als Tabelle
    # «Datengrundlage» statt Textwand (dieselben Felder wie die Hinweise).
    basis_rows = data_basis_table(data.data_source_series, data.return_basis_series,
                                  data.return_currency or ctx.base_currency)
    notices = _notices(ctx, data)
    if basis_rows:
        notices = [n for n in notices if n.get("key") not in DATA_BASIS_TABLE_KEYS]
    basis_note = data_basis_table_note(data.data_source_series, data.return_currency or ctx.base_currency)
    for heading, texts in _grouped_notices(notices):
        if heading == "Datengrundlage" and basis_rows and basis_note:
            texts = [*texts, basis_note]  # Satz zur Abbildung des Mandats vor der Tabelle
        flowables.append(Paragraph(
            f'<font name="{FONT_DEFAULT}" size="9" color="#475569">'
            f'<font name="{FONT_BOLD}">{_esc(heading)}:</font> '
            + ' '.join(_esc(t) for t in texts)
            + '</font>',
            styles["small_muted"],
        ))
        if heading == "Datengrundlage" and basis_rows:
            # Abstand: Unterlaengen der letzten Zeile nicht unter dem Tabellenkopf
            flowables.append(Spacer(1, 1.2 * mm))
            flowables.append(_data_basis_table(basis_rows))
    flowables.append(Spacer(1, 3 * mm))

    if soll_hidden:
        # MC-CONTEXT-001: Soll-Allokation nicht projizierbar -> Hinweis statt
        # Soll-Pfad. Ein gewaehlter Benchmark-Mix ist von der Soll-Allokation
        # unabhaengig und wird als eigenstaendige Historie gezeigt.
        flowables.extend(_build_hidden_soll_flowables(data, styles, ctx.base_currency))
        flowables.append(PageBreak())
        flowables.extend(_build_appendix_flowables(ctx, data, styles, advisory_label))
        return flowables

    if _has_no_backtest_data(data):
        # K-23 (Kaeuferpruefung H-282): ohne historische Daten ein klarer
        # Leerzustand statt "None–None" und dreier leerer Abschnitte.
        flowables.append(_section_title("Keine historischen Daten verfügbar"))
        flowables.append(Paragraph(
            f'<font name="{FONT_DEFAULT}" size="10" color="#334155">{_esc(NO_DATA_TEXT)}</font>',
            styles["body"],
        ))
        for warn in data.warnings:
            flowables.append(Paragraph(
                f'<font name="{FONT_DEFAULT}" size="10" color="#334155">'
                f'<font name="{FONT_BOLD}">Grund:</font> {_esc(str(warn))}</font>',
                styles["body"],
            ))
        flowables.append(PageBreak())
        flowables.extend(_build_appendix_flowables(ctx, data, styles, advisory_label))
        return flowables

    # Wealth-Index-Chart
    # Integration 3d: Titel nie allein am Seitenende; der Chart passt sich
    # knapp fehlendem Platz an (Hinweisblock + Entwurfszeile), statt mit
    # halbleerer Seite umzubrechen.
    if data.soll_wealth_path_rappen:
        # H-318a F-6 (d): bei knappem Platz nur die Hoehe neu zeichnen (volle
        # Breite, keine Verzerrung) statt gleichmaessig zu verkleinern.
        def wealth_chart(height_mm: float):
            return make_wealth_chart(
                data.soll_wealth_path_rappen,
                data.benchmark_wealth_path_rappen if data.benchmark_wealth_path_rappen else None,
                height_mm=height_mm, currency=ctx.base_currency, value_basis=data.value_basis,
                resolution=data.resolution_used,
                # H-318a F-7: Legende nennt die Kostenbasis je Reihe (wie die Kennzahlen).
                primary_label=f"SOLL-Strategie ({cost_basis_short(data.strategy_fee_bps, data.fee_basis, data.fee_source)})",
                benchmark_label=f"Benchmark ({benchmark_basis_short(data.benchmark_fee_bps, data.data_source_series)})",
            )
        flowables.append(_TitledFitChart(
            _section_title(_wealth_title(ctx, data)), wealth_chart,
            height=WEALTH_CHART_HEIGHT_MM * mm, min_height=WEALTH_CHART_MIN_HEIGHT_MM * mm,
        ))
    else:
        flowables.append(_title_kept_with_next(_wealth_title(ctx, data)))
        flowables.append(_fallback_text("Kein Wealth-Pfad verfügbar."))
    flowables.append(Spacer(1, 3 * mm))

    # Drawdown-Chart
    flowables.append(_title_kept_with_next("Drawdown-Verlauf"))
    if data.soll_drawdown_path_bps:
        flowables.append(make_drawdown_chart(
            data.soll_drawdown_path_bps,
            data.benchmark_drawdown_path_bps if data.benchmark_drawdown_path_bps else None,
            height_mm=42.0, resolution=data.resolution_used,
            primary_label=f"SOLL-Strategie ({cost_basis_short(data.strategy_fee_bps, data.fee_basis, data.fee_source)})",
            benchmark_label=f"Benchmark ({benchmark_basis_short(data.benchmark_fee_bps, data.data_source_series)})",
        ))
    else:
        flowables.append(_fallback_text("Kein Drawdown-Pfad verfügbar."))
    flowables.append(Spacer(1, 4 * mm))

    # Kennzahlen-Tabelle
    # H-318a F-6: Titel und Tabelle als Einheit (keine Tabellenzeile allein
    # auf der Folgeseite).
    metrics_block: list = [_section_title("Kennzahlen")]
    if data.soll_metrics:
        metrics_block.append(make_backtest_metrics_table(
            data.soll_metrics,
            data.benchmark_metrics if data.benchmark_metrics else None,
            currency=ctx.base_currency,
            drawdown_label=drawdown_label(data.resolution_used),
            unmeasurable_reason=data.metrics_reason,
            value_basis=data.value_basis,
            primary_label=f"SOLL-Strategie ({cost_basis_short(data.strategy_fee_bps, data.fee_basis, data.fee_source)})",
            benchmark_label=f"Benchmark ({benchmark_basis_short(data.benchmark_fee_bps, data.data_source_series)})",
        ))
        metrics_block.extend(_comparison_basis_line(data, styles))
    else:
        metrics_block.append(_fallback_text("Keine Kennzahlen verfügbar."))
    flowables.append(KeepTogether(metrics_block))

    flowables.append(PageBreak())
    flowables.extend(_build_appendix_flowables(
        ctx, data, styles, advisory_label, lead=_fee_comparison_flowables(data, styles, ctx.base_currency),
    ))
    return flowables


def _fee_comparison_flowables(data: BacktestData, styles, currency: str) -> list:
    """Bug-#8b (2026-06-08): Brutto-vs-Netto-Vergleich wenn Fees gepflegt.
    H-318a F-6 (a): am Anfang der Hinweisseite statt allein auf einer sonst
    leeren Seite nach den Kennzahlen."""
    fee_block = _make_fee_comparison_block(data, styles, currency)
    if not fee_block:
        return []
    return [_title_kept_with_next("Brutto und netto nach Kosten"), *fee_block, Spacer(1, 4 * mm)]


#: Integration 3d: kleinste Chart-Hoehe, auf die der Wealth-Chart schrumpfen
#: darf, bevor er (mit Titel) auf die naechste Seite umbricht.
#: H-318a: 50 mm (vorher 60) -- mit dem gegliederten Hinweisblock bleibt der
#: Chart sonst nicht auf der Hauptseite (Seite halb leer).
#: Integration 3e: 40 mm (vorher 50) -- mit Gebuehr je Vergleichsseite (#1165)
#: ist der Kostenhinweis eine Zeile laenger; bei 50 mm brach der Chart im
#: Abnahmefall um (Hauptseite halb leer, Kennzahlen allein auf Seite 4).
#: 40 mm liegt knapp unter dem Drawdown-Chart (42 mm) und bleibt lesbar.
WEALTH_CHART_MIN_HEIGHT_MM = 40.0
WEALTH_CHART_HEIGHT_MM = 72.0


class _TitledFitChart(Flowable):
    """Abschnittstitel + Zeichnung als eine Einheit (Titel nie allein am
    Seitenende). Fehlt fuer die volle Chart-Hoehe wenig Platz (Chart bleibt
    mindestens ``min_height`` hoch), wird der Chart mit der verfuegbaren Hoehe
    NEU gezeichnet -- volle Breite, keine Verzerrung (H-318a F-6 d: vorher
    gleichmaessig skaliert, rechts blieb Breite leer); fehlt mehr, volle
    Hoehe -- dann bricht platypus die Einheit regulaer auf die naechste
    Seite um. ``build(height_mm)`` liefert die Zeichnung."""

    def __init__(self, title, build, *, height: float, min_height: float):
        super().__init__()
        self.title = title
        self.build = build
        self.full_height = float(height)
        self.min_height = float(min_height)
        self.drawing = build(self.full_height / mm)
        self._title_h = 0.0

    def getSpaceBefore(self):
        return self.title.getSpaceBefore()

    def wrap(self, avail_width, avail_height):
        _tw, th = self.title.wrap(avail_width, avail_height)
        gap = self.title.getSpaceAfter()
        self._title_h = th + gap
        room = avail_height - self._title_h
        height = self.full_height if (self.full_height <= room or room < self.min_height) else room
        if abs(height - float(getattr(self.drawing, "height", 0.0))) > 0.01:
            self.drawing = self.build(height / mm)
        dw, dh = self.drawing.wrap(avail_width, avail_height)
        self.width = max(avail_width, dw)
        self.height = self._title_h + dh
        return self.width, self.height

    def draw(self):
        # Titel oben, darunter (Abstand = spaceAfter des Titels) der Chart.
        self.title.drawOn(self.canv, 0, self.height - self._title_h + self.title.getSpaceAfter())
        self.drawing.drawOn(self.canv, 0, 0)


def _title_kept_with_next(text: str):
    """H-306: Abschnittstitel nie allein am Seitenende (keepWithNext)."""
    title = _section_title(text)
    title.keepWithNext = True
    return title


def _build_hidden_soll_flowables(data: BacktestData, styles, currency: str) -> list:
    flowables: list = [Paragraph(
        f'<font name="{FONT_BOLD}" size="10.5" color="#7f1d1d">'
        f'{_esc(str(data.projection_hidden_hint))}</font>',
        styles["body"],
    ), Spacer(1, 4 * mm)]
    if not data.benchmark_wealth_path_rappen:
        return flowables
    flowables.append(_section_title("Benchmark-Historie"))
    flowables.append(make_wealth_chart(
        data.benchmark_wealth_path_rappen, None,
        height_mm=72.0, primary_label="Benchmark", currency=currency,
        value_basis=data.value_basis, resolution=data.resolution_used,
    ))
    flowables.append(Spacer(1, 3 * mm))
    if data.benchmark_drawdown_path_bps:
        flowables.append(_section_title("Drawdown-Verlauf Benchmark"))
        flowables.append(make_drawdown_chart(
            data.benchmark_drawdown_path_bps, None,
            height_mm=38.0, primary_label="Benchmark", resolution=data.resolution_used,
        ))
        flowables.append(Spacer(1, 4 * mm))
    if data.benchmark_metrics:
        flowables.append(_section_title("Kennzahlen Benchmark"))
        flowables.append(make_backtest_metrics_table(
            data.benchmark_metrics, None, primary_label="Benchmark", currency=currency,
            drawdown_label=drawdown_label(data.resolution_used),
            unmeasurable_reason=data.metrics_reason,
            value_basis=data.value_basis,
        ))
    return flowables


def _build_appendix_flowables(ctx, data: BacktestData, styles, advisory_label, lead=()) -> list:
    # ============================================================
    # 3. WARNINGS + DISCLAIMER
    # ============================================================
    flowables: list = []
    flowables.extend(make_banner_header(
        ctx,
        mandate_number=data.mandate_number,
        advisory_wealth_label=advisory_label,
        document_title="Strategie-Backtest",
    ))
    flowables.extend(lead)

    flowables.append(_section_title("Methodik & Hinweise"))
    method_para = (
        f'<font name="{FONT_DEFAULT}" size="9.5" color="#334155">'
        f'Der Backtest wendet die Gewichte der empfohlenen SOLL-Strategie je '
        f'Anlageklasse auf historische Renditen an. Die Renditen stammen '
        f'aus öffentlich verfügbaren Marktdaten, je Anlageklasse aus einer '
        f'Ersatzreihe (Art und Herkunft je Reihe, Währung, Auflösung '
        f'und Kostenbasis nennen die Hinweise auf der Hauptseite). '
        f'{_esc(_start_value_method_text(ctx, data))} '
        f'{_esc(METHOD_REBALANCING_TEXT)} Cashflows, Spar- und Bezugspläne werden nicht '
        f'berücksichtigt — der Backtest zeigt die reine Wertentwicklung der '
        f'Strategie.</font>'
    )
    flowables.append(Paragraph(method_para, styles["body"]))
    flowables.append(Spacer(1, 4 * mm))

    if data.warnings:
        flowables.append(_section_title("Hinweise"))
        for warn in data.warnings:
            flowables.append(Paragraph(
                f'<font name="{FONT_DEFAULT}" size="10" color="#7f1d1d">'
                f'⚠ {_esc(str(warn))}</font>',
                styles["body"],
            ))
        flowables.append(Spacer(1, 4 * mm))

    # H-318a F-6 (b): Rechtliche Hinweise und Pruefnummer als ein Block -- passt
    # er nicht mehr auf die Seite, geht er ganz auf die naechste, statt eine
    # einzelne Zeile Rechtstext allein auf eine Schlussseite zu stellen.
    tail: list = list(make_backtest_disclaimer_section(ctx.mandate_type, ctx.jurisdiction))  # H-327 P2-9
    # H-292 BT-16 / D10: Pruefnummer der Eingangsdaten (Fingerabdruck ueber
    # Parameter, Gewichte, Datenzeilen mit Version und FX-Kurse).
    if data.input_evidence_hash:
        tail.append(Spacer(1, 3 * mm))
        tail.append(Paragraph(
            f'<font name="{FONT_DEFAULT}" size="8" color="#64748b">'
            # Kunden-PDF: Kennung gekuerzt (KN3-B, keine langen Hex-Folgen);
            # der volle Wert steht im JSON und im Archiv (Inhalts-Hash).
            f'Prüfnummer der Eingangsdaten: {_esc(short_reference(data.input_evidence_hash))}</font>',
            styles["small_muted"],
        ))
    # H-294 (D10): Neuberechnung nach Datenkorrektur gesondert gekennzeichnet.
    if data.recalculation_note:
        tail.append(Paragraph(
            f'<font name="{FONT_DEFAULT}" size="8" color="#92400e">{_esc(data.recalculation_note)}</font>',
            styles["small_muted"],
        ))
    flowables.append(KeepTogether(tail))
    return flowables


# ===== Helpers =====

NO_PERIOD_LABEL = "keine Daten verfügbar"
NO_DATA_TEXT = (
    "Für diesen Backtest stehen keine historischen Daten zur Verfügung. Wealth-Index, "
    "Drawdown-Verlauf und Kennzahlen entfallen deshalb. Sobald die Voraussetzungen "
    "erfüllt sind, lässt sich der Backtest erneut erstellen."
)


INDEX_START_TEXT = "Index = 100 (kein Beratungsvermögen ermittelbar, Wertentwicklung ohne Betrag)"
INDEX_METHOD_TEXT = (
    "Ohne ermittelbares Beratungsvermögen ist die Wertentwicklung auf einen Startwert "
    "von 100 indexiert; Start- und Endwerte sind Indexpunkte, keine Geldbeträge."
)


def _is_index(data: BacktestData) -> bool:
    """H-306 AUD-BT-08: indexierter Pfad (BT-17, Start = 100) statt Betrag."""
    return str(getattr(data, "value_basis", "amount") or "amount") == "index"


def _start_value_meta(ctx: PDFContext, data: BacktestData) -> str:
    if _is_index(data):
        return f'<font name="{FONT_BOLD}">Startwert:</font> {_esc(INDEX_START_TEXT)}'
    return (f'<font name="{FONT_BOLD}">Startkapital:</font> '
            f'{_esc(_format_chf(data.initial_value_rappen, ctx.base_currency))}')


def _start_value_method_text(ctx: PDFContext, data: BacktestData) -> str:
    if _is_index(data):
        return INDEX_METHOD_TEXT
    ccy = str(ctx.base_currency).upper()  # PDFContext fuehrt die Referenzwaehrung immer
    return f"Das Startkapital entspricht dem Beratungsvermögen der Strategie (in {ccy})."


def _wealth_title(ctx: PDFContext, data: BacktestData) -> str:
    if _is_index(data):
        return "Wertentwicklung (indexiert, Start = 100)"
    return f"Wertentwicklung in {str(ctx.base_currency).upper()}"


def _period_label(data: BacktestData) -> str:
    """Zeitraum der Meta-Zeile. K-23: nie ``None–None`` -- fehlt ein Jahr,
    steht nur das bekannte, fehlen beide, der Leerzustand. H-318a F-3: im
    Tagesmodus mit erstem und letztem Kurstag (gleiche Quelle wie API/App)."""
    label = backtest_period_label(data.start_year, data.end_year, data.period_dates)
    return NO_PERIOD_LABEL if label is None else label


def _has_no_backtest_data(data: BacktestData) -> bool:
    """Weder Zeitraum noch Pfad noch Kennzahlen: es gibt nichts zu zeigen."""
    return (
        data.start_year is None and data.end_year is None
        and not data.soll_wealth_path_rappen
        and not data.soll_drawdown_path_bps
        and not data.soll_metrics
    )


def _apply_fee_basis(data: BacktestData) -> BacktestData:
    """H-292 BT-07 / Entscheid D2 (strikt): Netto-Werte und der Block «Brutto
    und netto nach Kosten» nur mit Kosten aus der Gebührenvereinbarung
    (``fee_basis == "fee_agreement"``). Sonst zeigt das PDF ausschliesslich
    die Brutto-Werte (vor Gebühren), ohne Netto-Spalte."""
    if data.fee_basis == FEE_BASIS_AGREEMENT:
        return data
    changes: dict = {
        "strategy_fee_bps": 0, "benchmark_fee_bps": 0,
        "soll_gross_wealth_path_rappen": (), "soll_gross_metrics": None,
        "benchmark_gross_wealth_path_rappen": (), "benchmark_gross_metrics": None,
    }
    if data.soll_gross_wealth_path_rappen:
        changes["soll_wealth_path_rappen"] = tuple(data.soll_gross_wealth_path_rappen)
        changes["soll_drawdown_path_bps"] = _drawdown_path(data.soll_gross_wealth_path_rappen)
        if data.soll_gross_metrics:
            changes["soll_metrics"] = data.soll_gross_metrics
    if data.benchmark_gross_wealth_path_rappen:
        changes["benchmark_wealth_path_rappen"] = tuple(data.benchmark_gross_wealth_path_rappen)
        changes["benchmark_drawdown_path_bps"] = _drawdown_path(data.benchmark_gross_wealth_path_rappen)
        if data.benchmark_gross_metrics:
            changes["benchmark_metrics"] = data.benchmark_gross_metrics
    return replace(data, **changes)


def _drawdown_path(wealth_path) -> tuple[dict, ...]:
    out, peak = [], 0
    for key, value in wealth_path:
        peak = max(peak, int(value))
        out.append({"year": key,
                    "drawdown_bps": int(round((int(value) - peak) / peak * 10000)) if peak > 0 else 0})
    return tuple(out)


#: H-318a: Gliederung der Pflichthinweise im PDF (Schluessel wie
#: core.customer_terms.NOTICE_KEYS); unbekannte Schluessel unter «Grenzen».
NOTICE_GROUPS = (
    ("Datengrundlage", ("simulated", "data_source", "return_basis", "currency")),
    ("Kosten", ("costs",)),
    ("Berechnung", ("resolution", "drawdown_basis")),
    ("Grenzen", ("method_limits", "past_performance")),
)


# D1-8: diese Hinweise zeigt die Tabelle «Datengrundlage» (je Reihe).
DATA_BASIS_TABLE_KEYS = ("data_source", "return_basis")
DATA_BASIS_COL_FRACTIONS = (0.12, 0.30, 0.16, 0.07, 0.21, 0.14)


def _data_basis_table(rows) -> Table:
    """Tabelle «Datengrundlage» (9 pt), eine Zeile je gezeigter Reihe."""
    from reportlab.lib import colors
    from reportlab.lib.styles import ParagraphStyle
    cell = ParagraphStyle("BTBasisCell", fontName=FONT_DEFAULT, fontSize=9, leading=10.5,
                          textColor=colors.HexColor("#334155"))
    head = ParagraphStyle("BTBasisHead", parent=cell, fontName=FONT_BOLD)
    width = PAGE_SIZE[0] - 24 * mm
    body = [[Paragraph(_esc(h), head) for h in DATA_BASIS_TABLE_HEADER]]
    body += [[Paragraph(_esc(v), cell) for v in row] for row in rows]
    table = Table(body, colWidths=[width * f for f in DATA_BASIS_COL_FRACTIONS], repeatRows=1,
                  spaceAfter=1.5 * mm)
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), COLOR_TABLE_HEADER_BG),
        ("LINEBELOW", (0, 0), (-1, 0), 0.8, COLOR_BORDER),
        ("LINEBELOW", (0, 1), (-1, -1), 0.3, COLOR_BORDER),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("TOPPADDING", (0, 0), (-1, -1), 1),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 1.5),
        ("LEFTPADDING", (0, 0), (-1, -1), 4),
        ("RIGHTPADDING", (0, 0), (-1, -1), 4),
    ]))
    return table


def _grouped_notices(notices: list[dict]) -> list[tuple[str, list[str]]]:
    """[(Ueberschrift, [Texte])] in der Reihenfolge von NOTICE_GROUPS; jeder
    Hinweis genau einmal, keiner faellt weg."""
    known = {k for _h, keys in NOTICE_GROUPS for k in keys}
    out = []
    for heading, keys in NOTICE_GROUPS:
        texts = [n["text"] for k in keys for n in notices if n.get("key") == k]
        if heading == "Grenzen":
            texts += [n["text"] for n in notices if n.get("key") not in known]
        if texts:
            out.append((heading, texts))
    return out


def _notices(ctx, data: BacktestData) -> list[dict]:
    # H-306 AUD-BT-10/-03: genau die abgezogenen Saetze, Benchmark-Kostenbasis
    # und Renditebasis je Reihe (gleicher Text wie JSON/App und Depotcheck).
    return backtest_notices(
        currency=ctx.base_currency,
        resolution_used=data.resolution_used,
        strategy_fee_bps=data.strategy_fee_bps,
        fee_basis=data.fee_basis,
        benchmark_fee_bps=data.benchmark_fee_bps,
        benchmark_present=bool(data.benchmark_wealth_path_rappen or data.benchmark_metrics),
        fee_components=data.fee_components,
        fee_source=data.fee_source,
        fee_deduction=data.fee_deduction,
        return_currency=data.return_currency,
        converted_currencies=data.converted_currencies,
        return_basis_series=data.return_basis_series,
        data_source_series=data.data_source_series,
        daily_price_provenance=data.daily_price_provenance,
        benchmark_side_fee=data.benchmark_side_fee,
        comparison_equivalence=data.comparison_equivalence,
        blocked=bool(data.blocked),
    )


def _fee_component_labels(data: BacktestData) -> list[tuple[str, str]]:
    return fee_component_labels(data.fee_components)


def _benchmark_summary(data: BacktestData) -> str | None:
    """H-292 BT-04: Benchmark-Bezeichnung aus dem gemeinsamen Kontext (JSON/App/PDF);
    ohne Kontext (Altaufrufer) wie bisher aus den Anlageklassen-Gewichten."""
    context = data.benchmark_context or {}
    if context:
        if context.get("kind") == BENCHMARK_KIND_NONE or not context.get("result_key"):
            return None
        label = str(context.get("label") or "").strip()
        start, end = context.get("start_year"), context.get("end_year")
        if label and start and end and (start, end) != (data.start_year, data.end_year):
            label = f"{label} ({start}–{end})"
        return label or None
    return _weights_summary(data.benchmark_weights_bps) if data.benchmark_weights_bps else None


def _weights_summary(weights_bps) -> str:
    if not weights_bps:
        return "—"
    parts = []
    for bucket in BUCKET_ORDER:
        bps = int((weights_bps or {}).get(bucket, 0) or 0)
        if bps <= 0:
            continue
        parts.append(f"{BUCKET_LABELS_DE.get(bucket, bucket)} {format_bps_as_pct(bps, decimals=0)}")
    return " · ".join(parts) if parts else "—"


def _section_title(text: str):
    style = make_paragraph_styles()["section_title"]
    return Paragraph(
        f'<font name="{FONT_BOLD}" size="12" color="#0f172a">{_esc(text)}</font>',
        style,
    )


def _fallback_text(text: str):
    styles = make_paragraph_styles()
    return Paragraph(
        f'<font name="{FONT_DEFAULT}" size="9" color="#94a3b8"><i>{_esc(text)}</i></font>',
        styles["small_muted"],
    )


def _make_fee_comparison_block(data, styles, currency: str) -> list:
    """Bug-#8b (2026-06-08): Brutto-vs-Netto-Vergleich.

    Rendert NICHTS, wenn weder strategy_fee_bps noch benchmark_fee_bps > 0
    und die gross-Pfade leer sind. Sonst eine kompakte ASCII-Tabelle als
    Paragraph mit Endwerten und Performance-Drag (Mandatswaehrung und Gesamt-bps).
    """
    has_strat_fee = int(getattr(data, "strategy_fee_bps", 0) or 0) > 0
    has_bm_fee = int(getattr(data, "benchmark_fee_bps", 0) or 0) > 0
    if not (has_strat_fee or has_bm_fee):
        return []

    rows = []
    if has_strat_fee and getattr(data, "soll_gross_wealth_path_rappen", None):
        rows.append(_fee_row(
            label="Strategie (SOLL)",
            fee_bps=_deducted_label(data, "strategy"),
            gross_path=getattr(data, "soll_gross_wealth_path_rappen", []),
            net_path=getattr(data, "soll_wealth_path_rappen", []),
            currency=currency,
            value_basis=data.value_basis,
        ))
    if has_bm_fee and getattr(data, "benchmark_gross_wealth_path_rappen", None):
        rows.append(_fee_row(
            label="Benchmark",
            fee_bps=_deducted_label(data, "benchmark"),
            gross_path=getattr(data, "benchmark_gross_wealth_path_rappen", []),
            net_path=getattr(data, "benchmark_wealth_path_rappen", []),
            currency=currency,
            value_basis=data.value_basis,
        ))
    if not rows:
        return []

    header = (
        f'<font name="{FONT_BOLD}" size="9" color="#0f172a">'
        f'Pfad &nbsp;&middot;&nbsp; Kosten p.a. &nbsp;&middot;&nbsp; Endwert brutto &nbsp;&middot;&nbsp; '
        f'Endwert netto &nbsp;&middot;&nbsp; Kostenwirkung gesamt</font>'
    )
    body_lines = [header] + rows
    paragraph = Paragraph(
        f'<font name="{FONT_DEFAULT}" size="9" color="#334155">'
        + "<br/>".join(body_lines)
        + '</font>',
        styles["body"],
    )
    note = Paragraph(
        f'<font name="{FONT_DEFAULT}" size="8" color="#64748b"><i>'
        f'{_esc(NOTICE_FEE_DEDUCTION_CONVENTION)} '
        f'{_investability_text(data)}'
        f'{_esc(_fee_deduction_text(data))}</i></font>',
        styles["small_muted"],
    )
    return [paragraph, Spacer(1, 2 * mm), note]


def _comparison_basis_line(data, styles) -> list:
    """H-318a (Abnahmefall Koordinator): direkt unter den Kennzahlen, ob der
    Vergleich gleichwertig ist -- bei SOLL netto gegen Benchmark brutto nie
    eine Darstellung, die wie Minderleistung der Strategie wirkt."""
    equivalence = getattr(data, "comparison_equivalence", None) or {}
    label = equivalence.get("label") if isinstance(equivalence, Mapping) else None
    if data.fee_basis != FEE_BASIS_AGREEMENT:  # D2: PDF zeigt dann beide Seiten brutto
        return []
    if not (label and (data.benchmark_metrics or data.benchmark_wealth_path_rappen)):
        return []
    color = "#334155" if equivalence.get("equivalent") else "#7f1d1d"
    return [Spacer(1, 1.5 * mm), Paragraph(
        f'<font name="{FONT_BOLD}" size="8.5" color="{color}">{_esc(str(label))}</font>', styles["body"])]


def _investability_text(data) -> str:
    """H-318a F-2: Indexfonds-Reihen sind investierbar (nach Fondskosten); nur
    reine Indexreihen heissen «brutto, nicht direkt investierbar».
    Codex C-H333-04: gebunden an die gezeigte Vergleichsseite und ihre
    Kostenbasis -- ohne Benchmark keine Vergleichsaussage; eine Benchmark netto
    wird von ihrer nicht investierbaren Indexgrundlage getrennt benannt."""
    text = index_comparison_note(
        benchmark_shown=bool(getattr(data, "benchmark_wealth_path_rappen", None)
                             or getattr(data, "benchmark_metrics", None)),
        benchmark_fee_bps=getattr(data, "benchmark_fee_bps", 0),
        funds=fund_cost_basis(getattr(data, "data_source_series", None)) == FUND_BASIS_FUNDS)
    return f"{_esc(text)} " if text else ""


def _deducted_label(data, side: str) -> str:
    """H-316 N1: Spalte «Kosten p.a.» nennt den abgezogenen Satz (inkl. MWST),
    denselben wie die Netto-Reihe: «1.20 % zzgl. MWST 8.1 % = 1.30 %»."""
    deduction = ((getattr(data, "fee_deduction", None) or {}).get(side)) or {}
    annual = int(deduction.get("annual_bps", getattr(data, f"{side}_fee_bps", 0)) or 0)
    label = format_bps_as_pct(annual, decimals=2)
    effective, rate = deduction.get("effective_annual_bps"), deduction.get("vat_rate_bps")
    if rate and effective is not None:
        label += f" zzgl. MWST {int(rate) / 100:g} % = {format_bps_as_pct(effective, decimals=2)}"
    return label


def _fee_deduction_text(data: BacktestData) -> str:
    """H-306 AUD-BT-10: was die Netto-Reihe tatsaechlich abzieht (statt
    pauschal «inkl. TER, Depot- und Beratungsgebühren»)."""
    parts = ", ".join(f"{label} {fee}" for label, fee in _fee_component_labels(data))
    if data.fee_basis == FEE_BASIS_AGREEMENT and parts:
        vat = (data.fee_deduction or {}).get("strategy") or {}
        # [INT] 3d: Wortstellung wie Prognose («… p.a. ohne MWST»).
        parts += " p.a." + fee_vat_clause(vat.get("vat_status"), vat.get("vat_rate_bps"))
        text = (f"Die Reihe netto zieht die Gebühren gemäss Vereinbarung ab ({parts}); "
                + product_cost_sentence(fund_cost_basis(getattr(data, "data_source_series", None))))
    else:
        text = "Die Reihe netto zieht die angegebenen Kosten p.a. ab."
    bm_fee = int(data.benchmark_fee_bps or 0)
    if data.benchmark_wealth_path_rappen or data.benchmark_metrics:
        # C305-01: derselbe Wortlaut wie API/App (core.customer_terms).
        funds = fund_cost_basis(getattr(data, "data_source_series", None)) == FUND_BASIS_FUNDS  # H-318a F-2
        text += (" " + NOTICE_BENCHMARK_ASSUMED.format(fee=format_bps_as_pct(bm_fee, decimals=2))
                 if bm_fee > 0 else " " + (NOTICE_BENCHMARK_FUNDS if funds else NOTICE_BENCHMARK_GROSS))
    return text


def _fee_row(*, label: str, fee_bps, gross_path, net_path, currency: str,
             value_basis: str = "amount") -> str:
    gross_end = _path_end_rappen(gross_path)
    net_end = _path_end_rappen(net_path)
    drag_rappen = max(0, gross_end - net_end)
    drag_pct = (drag_rappen / gross_end * 100.0) if gross_end > 0 else 0.0
    if value_basis == "index":
        # H-306 AUD-BT-08: Indexpunkte, kein Geldbetrag.
        values = (format_index_value(gross_end), format_index_value(net_end),
                  f"{format_minor_number(drag_rappen, decimals=1)} Indexpunkte")
    else:
        values = (_format_chf(gross_end, currency), _format_chf(net_end, currency),
                  _format_chf(drag_rappen, currency))
    return (
        f"{_esc(label)} &nbsp;&middot;&nbsp; "
        f"{_esc(fee_bps if isinstance(fee_bps, str) else format_bps_as_pct(fee_bps, decimals=2))} &nbsp;&middot;&nbsp; "
        f"{values[0]} &nbsp;&middot;&nbsp; "
        f"{values[1]} &nbsp;&middot;&nbsp; "
        f"{values[2]} ({format_pct_value(drag_pct, decimals=1)})"
    )


def _path_end_rappen(path) -> int:
    if not path:
        return 0
    try:
        last = path[-1]
        # Tuples: (year, total_rappen)
        return int(last[1])
    except (IndexError, TypeError, ValueError):
        return 0


def _format_thousands(rappen: int) -> str:
    return format_minor_number(rappen)


def _format_chf(rappen: int, currency: str = "CHF") -> str:
    # Bugfix 2026-08-07 (CEO/CFO/CIO-Audit): rappen ist bereits in
    # mandate.base_currency (initial_value_rappen kommt aus
    # advisory_wealth_at_generation_rappen, siehe
    # backtest_strategy._resolve_initial_value_rappen). Kein zweites
    # convert_rappen("CHF"->currency) -- sonst doppelte FX-Konvertierung.
    return format_amount_minor(rappen, currency or "CHF")
