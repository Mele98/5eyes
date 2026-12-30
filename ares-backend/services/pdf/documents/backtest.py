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
from reportlab.platypus import CondPageBreak, Flowable, KeepTogether, PageBreak, Paragraph, Spacer, Table, TableStyle

from core.customer_terms import (
    BACKTEST_HEAD_FEE_SCHEDULE_CURRENCY_TEXT,  # H-336 d
    BACKTEST_FEE_NOT_CALCULATED_CELL,  # H-340
    BACKTEST_FEE_NOT_CALCULATED_TEXT,  # H-340
    BACKTEST_ANNUAL_TABLE_TEXT,
    BACKTEST_CAGR_DIFF_TEXT,
    BACKTEST_FEE_ROUNDING_NOTE_TEXT,
    BACKTEST_RATIO_CONVENTION_TEXT,
    BACKTEST_RELATIVE_DEFINITION_TEXT,
    BACKTEST_SHARPE_SHORT,
    BACKTEST_WINDOW_TEXT,
    DATA_BASIS_TABLE_HEADER,
    ch_date,
    FEE_BASIS_AGREEMENT,
    METHOD_REBALANCING_TEXT,
    FUND_BASIS_FUNDS,
    NOTICE_BENCHMARK_ASSUMED,
    NOTICE_BENCHMARK_FUNDS,
    NOTICE_BENCHMARK_GROSS,
    NOTICE_FEE_DEDUCTION_CONVENTION,
    NOTICE_FEE_SCHEDULE_RATE_PREFIX,
    backtest_period_label,
    data_basis_table,
    data_basis_table_note,
    drawdown_label,
    fee_origin,
    fee_vat_clause,
    fund_cost_basis,
    index_comparison_note,
    product_cost_sentence,
    short_reference,
)
from core.fee_agreement import with_fee_origin  # fee6: eine Herkunftsregel
from services.pdf.base import BacktestData, PDFContext
from services.pdf.components.backtest_metrics import (
    backtest_notices,
    benchmark_basis_short,
    cost_basis_short,
    fee_component_labels,
    format_index_value,
    make_annual_returns_table,
    make_backtest_metrics_table,
    make_fee_comparison_table,
    make_gross_net_metrics_table,
    make_windows_table,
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

    # Meta-Zeile (Koordinator 26.12., Punkt 1): kurz -- Zeitraum, Startkapital,
    # SOLL, Benchmark, Aufloesung und Kostenbasis je Seite. Die vollstaendigen,
    # gegliederten Hinweise stehen im Anhang «Methodik und Grenzen».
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
    meta_parts.append(f'<font name="{FONT_BOLD}">Kosten:</font> {_esc(_head_cost_text(data))}')
    flowables.append(Paragraph(
        f'<font name="{FONT_DEFAULT}" size="9" color="#475569">'
        + ' &nbsp;&middot;&nbsp; '.join(meta_parts)
        + '</font>',
        styles["small_muted"],
    ))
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

    # Kennzahlen (H-314 W4-2): vor und nach Gebuehren gleich prominent, mit
    # Tracking Error, Information Ratio und Differenz CAGR. H-318a F-6: Titel,
    # Tabelle und Vergleichssatz als Einheit.
    metrics_block: list = [_section_title("Kennzahlen")]
    if data.soll_metrics:
        metrics_block.append(make_gross_net_metrics_table(
            _metric_columns(data),
            currency=ctx.base_currency,
            drawdown_label=drawdown_label(data.resolution_used),
            unmeasurable_reason=data.metrics_reason,
            value_basis=data.value_basis,
            sharpe_label=_sharpe_label(data.soll_metrics),
        ))
        # Konvention der Sharpe-Ratio direkt unter der Tabelle; der Satz zur
        # Gleichwertigkeit bleibt das letzte Element (int3e-Befund).
        metrics_block.extend(_relative_footnotes(data, styles))
        metrics_block.extend(_comparison_basis_line(data, styles))
    else:
        metrics_block.append(_fallback_text("Keine Kennzahlen verfügbar."))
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
        # Koordinator 26.12. (Punkte 1 und 3): Ergebnis zuerst -- der Chart
        # steht direkt unter der kurzen Kopfzeile und fuellt die Hauptseite
        # (Kennzahlen und Brutto/netto passen als Einheit nicht mehr darauf).
        flowables.append(_TitledFitChart(
            _section_title(_wealth_title(ctx, data)), wealth_chart,
            height=WEALTH_CHART_HEIGHT_MM * mm, min_height=WEALTH_CHART_MIN_HEIGHT_MM * mm,
            max_height=WEALTH_CHART_MAX_HEIGHT_MM * mm,
        ))
    else:
        flowables.append(_title_kept_with_next(_wealth_title(ctx, data)))
        flowables.append(_fallback_text("Kein Wealth-Pfad verfügbar."))
    flowables.append(Spacer(1, 4 * mm))

    # Kennzahlen vor/nach Gebuehren und die Tabelle Brutto/netto (Punkt 2).
    # Abstand kommt aus dem spaceBefore des naechsten Titels (keine Luecke,
    # die den Drawdown-Verlauf auf die Folgeseite schiebt).
    flowables.append(KeepTogether(metrics_block))
    flowables.extend(_fee_comparison_flowables(data, styles, ctx.base_currency))

    # Drawdown-Chart
    if data.soll_drawdown_path_bps:
        # Koordinator 26.12. (Punkt 3): wie der Wertverlauf -- bei knappem Platz
        # niedriger neu gezeichnet statt mit halbleerer Seite umzubrechen.
        def drawdown(height_mm: float):
            return make_drawdown_chart(
                data.soll_drawdown_path_bps,
                data.benchmark_drawdown_path_bps if data.benchmark_drawdown_path_bps else None,
                height_mm=height_mm, resolution=data.resolution_used,
                primary_label=f"SOLL-Strategie ({cost_basis_short(data.strategy_fee_bps, data.fee_basis, data.fee_source)})",
                benchmark_label=f"Benchmark ({benchmark_basis_short(data.benchmark_fee_bps, data.data_source_series)})",
            )
        flowables.append(_TitledFitChart(
            _section_title("Drawdown-Verlauf"), drawdown,
            height=DRAWDOWN_CHART_HEIGHT_MM * mm, min_height=DRAWDOWN_CHART_MIN_HEIGHT_MM * mm,
        ))
    else:
        flowables.append(_title_kept_with_next("Drawdown-Verlauf"))
        flowables.append(_fallback_text("Kein Drawdown-Pfad verfügbar."))
    flowables.append(Spacer(1, 4 * mm))

    # H-324 P2-4: das kompakte Fenster-Raster zuerst (als Einheit), danach die
    # lange Jahrestabelle, die mit wiederholtem Kopf umbrechen darf -- so bleibt
    # keine Seite halb leer und keine Fusszeile einer Tabelle allein stehen.
    flowables.extend(_windows_flowables(data, styles))
    flowables.extend(_annual_table_flowables(data, styles))

    # Anhang direkt anschliessend (keine halbleere Seite vor dem Anhang).
    flowables.extend(_build_appendix_flowables(ctx, data, styles, advisory_label, banner=False))
    return flowables


def _fee_comparison_flowables(data: BacktestData, styles, currency: str) -> list:
    """Bug-#8b / H-314 W4-2: Brutto/netto als echte Tabelle (Titel, Tabelle und
    Satz zur Investierbarkeit als Einheit)."""
    rows = _fee_table_rows(data, currency)
    if not rows:
        return []
    block = [_section_title("Brutto und netto nach Kosten"), make_fee_comparison_table(rows)]
    note = _investability_text(data) + (BACKTEST_FEE_ROUNDING_NOTE_TEXT if _fee_rounding_differs(data) else "")
    if note:
        block += [Spacer(1, 1.5 * mm), Paragraph(
            f'<font name="{FONT_DEFAULT}" size="8" color="#64748b">{_esc(note.strip())}</font>',
            styles["small_muted"])]
    return [KeepTogether(block)]


def _fee_rounding_differs(data: BacktestData) -> bool:
    """H-324 P2-13: gerundete Kostenwirkung != Differenz der gerundeten Endwerte."""
    if getattr(data, "value_basis", "amount") == "index":
        return False
    whole = lambda r: (int(r) + 50) // 100  # noqa: E731 -- Half-up wie format_amount_minor (r >= 0)
    pairs = ((data.soll_gross_wealth_path_rappen, data.soll_wealth_path_rappen),
             (data.benchmark_gross_wealth_path_rappen, data.benchmark_wealth_path_rappen))
    for gross_path, net_path in pairs:
        if not gross_path or not net_path:
            continue
        gross, net = _path_end_rappen(gross_path), _path_end_rappen(net_path)
        drag = max(0, gross - net)
        if gross >= 0 and net >= 0 and whole(drag) != whole(gross) - whole(net):
            return True
    return False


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
#: Koordinator 26.12. (Punkt 3): der Chart fuellt freien Platz bis zu dieser Hoehe.
WEALTH_CHART_MAX_HEIGHT_MM = 112.0
DRAWDOWN_CHART_HEIGHT_MM = 42.0
DRAWDOWN_CHART_MIN_HEIGHT_MM = 26.0
#: H-324 P2-4: Mindestplatz fuer Titel, Text, Tabellenkopf und zwei Zeilen.
TABLE_MIN_START_MM = 32.0


class _TitledFitChart(Flowable):
    """Abschnittstitel + Zeichnung als eine Einheit (Titel nie allein am
    Seitenende). Fehlt fuer die volle Chart-Hoehe wenig Platz (Chart bleibt
    mindestens ``min_height`` hoch), wird der Chart mit der verfuegbaren Hoehe
    NEU gezeichnet -- volle Breite, keine Verzerrung (H-318a F-6 d: vorher
    gleichmaessig skaliert, rechts blieb Breite leer); fehlt mehr, volle
    Hoehe -- dann bricht platypus die Einheit regulaer auf die naechste
    Seite um. ``build(height_mm)`` liefert die Zeichnung."""

    def __init__(self, title, build, *, height: float, min_height: float, max_height: float | None = None):
        super().__init__()
        self.title = title
        self.build = build
        self.full_height = float(height)
        self.min_height = float(min_height)
        # H-314 W4-2: optional waechst der Chart in freien Platz (bis max_height).
        self.max_height = float(max_height) if max_height is not None else self.full_height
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
        if self.full_height < room:
            height = min(room, self.max_height)
        if abs(height - float(getattr(self.drawing, "height", 0.0))) > 0.01:
            self.drawing = self.build(height / mm)
        dw, dh = self.drawing.wrap(avail_width, avail_height)
        overshoot = dh - room
        if overshoot > 0.01 and height - overshoot >= self.min_height:
            # H-324 P2-4: die Zeichnung ist hoeher als bestellt (Legende) --
            # einmal um den Ueberstand niedriger zeichnen, statt umzubrechen.
            self.drawing = self.build((height - overshoot) / mm)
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


def _build_appendix_flowables(ctx, data: BacktestData, styles, advisory_label, lead=(), *,
                              banner: bool = True) -> list:
    # ============================================================
    # 3. ANHANG «METHODIK UND GRENZEN» + RECHTLICHE HINWEISE
    # ============================================================
    # Koordinator 26.12. (Punkt 1): alle Hinweise gegliedert, jede Aussage
    # einmal; vorher stand derselbe Block vor dem Ergebnis und wiederholte sich.
    flowables: list = []
    if banner:
        flowables.extend(make_banner_header(
            ctx,
            mandate_number=data.mandate_number,
            advisory_wealth_label=advisory_label,
            document_title="Strategie-Backtest",
        ))
    flowables.extend(lead)
    flowables.append(_title_kept_with_next("Anhang: Methodik und Grenzen"))
    # D1-8 (H-328 P1-1): Herkunft und Renditebasis je Reihe als Tabelle
    # «Datengrundlage» statt Textwand (dieselben Felder wie die Hinweise).
    # Nur mit Ersatzreihen (sonst ist der Satz kurz: «erfasste Renditereihe»).
    ccy = data.return_currency or ctx.base_currency
    basis_rows = (data_basis_table(data.data_source_series, data.return_basis_series, ccy)
                  if data_basis_table_note(data.data_source_series, ccy) else None)
    for heading, texts in _appendix_sections(ctx, data, table=bool(basis_rows)):
        flowables.append(Paragraph(
            f'<font name="{FONT_DEFAULT}" size="9" color="#334155">'
            f'<font name="{FONT_BOLD}">{_esc(heading)}:</font> '
            + ' '.join(_esc(t) for t in texts) + '</font>',
            styles["small_muted"],
        ))
        flowables.append(Spacer(1, 1.2 * mm))
        if heading == "Datengrundlage" and basis_rows:
            flowables.append(_data_basis_table(basis_rows))
    # H-292 BT-16 / D10: Pruefnummer der Eingangsdaten (Fingerabdruck ueber
    # Parameter, Gewichte, Datenzeilen mit Version und FX-Kurse) am Ende des
    # Anhangs. Kunden-PDF: Kennung gekuerzt (KN3-B, keine langen Hex-Folgen);
    # der volle Wert steht im JSON und im Archiv (Inhalts-Hash).
    if data.input_evidence_hash:
        flowables.append(Paragraph(
            f'<font name="{FONT_DEFAULT}" size="8" color="#64748b">'
            f'Prüfnummer der Eingangsdaten: {_esc(short_reference(data.input_evidence_hash))}</font>',
            styles["small_muted"],
        ))
    # H-294 (D10): Neuberechnung nach Datenkorrektur gesondert gekennzeichnet.
    if data.recalculation_note:
        flowables.append(Paragraph(
            f'<font name="{FONT_DEFAULT}" size="8" color="#92400e">{_esc(data.recalculation_note)}</font>',
            styles["small_muted"],
        ))

    # H-324 P2-4: ein Grund, der schon unter den Kennzahlen steht (Mindestdauer
    # BT-08), wird hier nicht ein drittes Mal wiederholt.
    warnings = [w for w in data.warnings if str(w) != str(data.metrics_reason or "")]
    if warnings:
        warn_block = [_section_title("Hinweise zu diesem Backtest")]
        for warn in warnings:
            warn_block.append(Paragraph(
                f'<font name="{FONT_DEFAULT}" size="9" color="#7f1d1d">'
                f'⚠ {_esc(str(warn))}</font>',
                styles["body"],
            ))
        flowables.extend(warn_block)
        flowables.append(Spacer(1, 4 * mm))

    # Koordinator 26.12. (Punkt 3, int3e-Befund 4): Rechtliche Hinweise fliessen
    # absatzweise (vorher ein Block mit der Pruefnummer, der eine halbe Seite
    # frei liess); der Titel bleibt bei seinem ersten Absatz.
    legal = list(make_backtest_disclaimer_section(ctx.mandate_type, ctx.jurisdiction))  # H-327 P2-9
    if legal:
        legal[0].keepWithNext = True
    flowables.extend(legal)
    return flowables


# D1-8: Spaltenbreiten der Tabelle «Datengrundlage» (Anteile der Satzbreite).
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


def _method_text(ctx, data: BacktestData) -> str:
    return (
        # Herkunft, Waehrung und Kostenbasis der Reihen stehen einmal unter
        # «Datengrundlage» und «Kosten» (Koordinator 26.12., Punkt 1).
        "Der Backtest wendet die Gewichte der empfohlenen SOLL-Strategie je Anlageklasse auf die "
        "historischen Renditen der Datengrundlage an. "
        f"{_start_value_method_text(ctx, data)} {METHOD_REBALANCING_TEXT} Cashflows, Spar- und "
        "Bezugspläne werden nicht berücksichtigt — der Backtest zeigt die reine Wertentwicklung "
        "der Strategie."
    )


def _appendix_sections(ctx, data: BacktestData, *, table: bool = False) -> list[tuple[str, list[str]]]:
    """Gliederung des Anhangs: jede Aussage genau einmal. Der Satz zur
    Gleichwertigkeit steht unter den Kennzahlen und wird hier nicht wiederholt;
    der Satz zur Investierbarkeit steht bei der Tabelle Brutto/netto."""
    notices = {n["key"]: n["text"] for n in _notices(ctx, data)}
    equivalence = (getattr(data, "comparison_equivalence", None) or {})
    label = equivalence.get("label") if isinstance(equivalence, Mapping) else None
    costs = notices.get("costs", "")
    if label and _comparison_label(data):
        costs = " ".join(costs.replace(str(label), "").split())
    if not _fee_table_rows(data, ctx.base_currency):
        costs = " ".join(filter(None, [costs, _investability_text(data).strip()]))
    known = {"simulated", "data_source", "return_basis", "currency", "costs", "resolution",
             "drawdown_basis", "method_limits", "past_performance"}
    sections = [
        # D1-8: mit Tabelle stehen Herkunft und Basis je Reihe dort; hier nur der Satz zur Abbildung.
        ("Datengrundlage", [notices.get(k) for k in ("simulated", "currency")]
         + [data_basis_table_note(data.data_source_series, data.return_currency or ctx.base_currency)]
         if table else [notices.get(k) for k in ("simulated", "data_source", "return_basis", "currency")]),
        ("Kosten", [costs]),
        ("Berechnung", [_method_text(ctx, data), notices.get("resolution"), notices.get("drawdown_basis")]),
        ("Kennzahlen", [BACKTEST_RATIO_CONVENTION_TEXT, BACKTEST_RELATIVE_DEFINITION_TEXT,
                        BACKTEST_CAGR_DIFF_TEXT, (data.relative_metrics or {}).get("daily_note")]
         if _has_relative(data) else [BACKTEST_RATIO_CONVENTION_TEXT]),
        ("Grenzen", [notices.get("method_limits"), notices.get("past_performance")]
         + [t for k, t in notices.items() if k not in known]),
    ]
    return [(h, [t for t in texts if t]) for h, texts in sections if any(texts)]


def _has_relative(data: BacktestData) -> bool:
    rel = data.relative_metrics or {}
    return bool(rel.get("available")) and bool(data.benchmark_metrics or data.benchmark_wealth_path_rappen)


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
        fee_schedule=bool(getattr(data, "fee_schedule", None)),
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


def _comparison_label(data) -> str | None:
    """Satz zur Gleichwertigkeit, wenn er unter den Kennzahlen steht (sonst None)."""
    equivalence = getattr(data, "comparison_equivalence", None) or {}
    label = equivalence.get("label") if isinstance(equivalence, Mapping) else None
    if data.fee_basis != FEE_BASIS_AGREEMENT:  # D2: PDF zeigt dann beide Seiten brutto
        return None
    if not (label and (data.benchmark_metrics or data.benchmark_wealth_path_rappen)):
        return None
    return str(label)


def _comparison_basis_line(data, styles) -> list:
    """H-318a (Abnahmefall Koordinator): direkt unter den Kennzahlen, ob der
    Vergleich gleichwertig ist -- bei SOLL netto gegen Benchmark brutto nie
    eine Darstellung, die wie Minderleistung der Strategie wirkt."""
    label = _comparison_label(data)
    if label is None:
        return []
    equivalence = data.comparison_equivalence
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


def _deducted_text(data, side: str) -> str:
    """Abgezogener Satz mit Herkunft fuer Kopfzeile und Tabelle; mit Staffel
    (H-324 P1-1 b) als Startsatz benannt, der Abzug folgt F(V) je Jahr."""
    text = _deducted_label(data, side) + " p.a."
    if side == "strategy" and getattr(data, "fee_schedule", None):
        text = NOTICE_FEE_SCHEDULE_RATE_PREFIX + text
    return text


def _head_cost_text(data: BacktestData) -> str:
    """Kostenbasis je Seite in einer Zeile (Kopf der Hauptseite)."""
    if data.fee_basis == FEE_BASIS_AGREEMENT and int(data.strategy_fee_bps or 0) > 0:
        # H-329 N5 / H-336 e: mit Staffel «Strategie – Gebühr nach Staffel …»
        # (nach «Kosten:» kein zweiter Doppelpunkt).
        # fee6: «gemäss Vereinbarung» nur beim Mandat (H-353 Befund 1).
        sep = " – " if getattr(data, "fee_schedule", None) else " "
        strategy = with_fee_origin(f"Strategie{sep}{_deducted_text(data, 'strategy')}",
                                   fee_origin(data.fee_basis, data.fee_source))
    elif data.fee_basis == FEE_BASIS_AGREEMENT:
        strategy = with_fee_origin("Strategie 0.00 % p.a.", fee_origin(data.fee_basis, data.fee_source))
    elif isinstance(getattr(data, "fee_schedule_not_applied", None), Mapping):
        blocked = data.fee_schedule_not_applied
        strategy = BACKTEST_HEAD_FEE_SCHEDULE_CURRENCY_TEXT.format(
            schedule=blocked.get("schedule_currency"), mandate=blocked.get("reference_currency"))
    else:
        strategy = "Strategie vor Gebühren"
    parts = [strategy]
    if data.benchmark_wealth_path_rappen or data.benchmark_metrics:
        if int(data.benchmark_fee_bps or 0) > 0:
            parts.append(f"Benchmark {_deducted_text(data, 'benchmark')} angenommen")
        else:
            parts.append(f"Benchmark {benchmark_basis_short(0, data.data_source_series)}")
    return " | ".join(parts)


def _sharpe_label(metrics: Mapping) -> str:
    """Zeilentitel kurz; die Konvention steht direkt unter der Tabelle."""
    risk_free_bps = metrics.get("risk_free_bps")
    if risk_free_bps is None:
        return "Sharpe-Ratio"
    historical = metrics.get("risk_free_basis") == "historical_liquidity_same_period"
    return f"Sharpe-Ratio (risikofrei {'Ø ' if historical else ''}{format_bps_as_pct(int(risk_free_bps), decimals=2)})"


def _sharpe_note(metrics: Mapping) -> str:
    """Koordinator 26.12. (Punkt 6): Konvention der Sharpe-Ratio eindeutig --
    arithmetisches Mittel der Ueberrenditen je Periode, nicht die CAGR."""
    risk_free_bps = metrics.get("risk_free_bps")
    if risk_free_bps is None:
        return f"Sharpe-Ratio: {BACKTEST_SHARPE_SHORT} (arithmetisch, je Periode, nicht aus der CAGR)."
    historical = metrics.get("risk_free_basis") == "historical_liquidity_same_period"
    source = ("historische Liquiditätsrendite derselben Periode" if historical
              else "Liquiditätsrendite der Kapitalmarktannahmen")
    return (f"Sharpe-Ratio: {BACKTEST_SHARPE_SHORT} (arithmetisches Mittel der Überrenditen je Periode, "
            f"nicht aus der CAGR); risikofreier Satz: {source}.")


def _relative_block(data: BacktestData, basis: str) -> Mapping | None:
    rel = data.relative_metrics or {}
    if not rel.get("available"):
        return None
    return (rel.get("standard") or {}).get(basis)


def _metric_columns(data: BacktestData) -> list[tuple[str, Mapping, Mapping | None, bool]]:
    """Spalten der Kennzahlentabelle: Strategie vor und nach Gebuehren gleich
    breit (H-314 W4-2), Benchmark als Bezugsgroesse."""
    agreement = data.fee_basis == FEE_BASIS_AGREEMENT
    cols: list = []
    if agreement and data.soll_gross_metrics:
        cols.append(("Strategie vor Gebühren", data.soll_gross_metrics, _relative_block(data, "gross"), False))
        cols.append(("Strategie nach Gebühren", data.soll_metrics, _relative_block(data, "net"), False))
    elif agreement:
        cols.append((f"Strategie ({cost_basis_short(data.strategy_fee_bps, data.fee_basis, data.fee_source)})",
                     data.soll_metrics, _relative_block(data, "net"), False))
    else:
        cols.append(("Strategie vor Gebühren", data.soll_metrics, _relative_block(data, "gross"), False))
    if data.benchmark_metrics:
        if agreement and data.benchmark_gross_metrics:
            cols.append(("Benchmark vor Gebühren", data.benchmark_gross_metrics, None, True))
            cols.append(("Benchmark nach Gebühren", data.benchmark_metrics, None, True))
        else:
            cols.append((f"Benchmark ({benchmark_basis_short(0, data.data_source_series)})",
                         data.benchmark_metrics, None, True))
    return cols


def _relative_footnotes(data: BacktestData, styles) -> list:
    """Unter der Tabelle: Konvention der Sharpe-Ratio und -- bei weniger als
    10 Jahreswerten -- «aus n Jahreswerten, statistisch unsicher» (W4-2 §11)."""
    lines = [_sharpe_note(data.soll_metrics or {})]
    few = []
    for basis in ("gross", "net"):
        block = _relative_block(data, basis) or {}
        note = block.get("note")
        if note and block.get("te_bps") is not None and block.get("reason_code") is None \
                and block.get("ir_status") is None and note not in few:
            few.append(str(note))
    if few:
        lines.append(f"Tracking Error und Information Ratio {'; '.join(few)}.")
    return [Paragraph(f'<font name="{FONT_DEFAULT}" size="8" color="#64748b">{_esc(" ".join(lines))}</font>',
                      styles["small_muted"])]


def _fee_table_rows(data: BacktestData, currency: str) -> list[tuple[str, ...]]:
    """Zeilen der Tabelle Brutto/netto (Strategie; Benchmark, wenn vorhanden)."""
    has_strat_fee = int(getattr(data, "strategy_fee_bps", 0) or 0) > 0
    has_bm_fee = int(getattr(data, "benchmark_fee_bps", 0) or 0) > 0
    if not (has_strat_fee or has_bm_fee):
        return []
    rows = []
    if has_strat_fee and data.soll_gross_wealth_path_rappen:
        rows.append(_fee_values("Strategie (SOLL)", _deducted_text(data, "strategy"),
                                data.soll_gross_wealth_path_rappen, data.soll_wealth_path_rappen,
                                currency, data.value_basis))
    if data.benchmark_wealth_path_rappen:
        if has_bm_fee and data.benchmark_gross_wealth_path_rappen:
            rows.append(_fee_values("Benchmark", _deducted_text(data, "benchmark"),
                                    data.benchmark_gross_wealth_path_rappen, data.benchmark_wealth_path_rappen,
                                    currency, data.value_basis))
        else:
            # H-340 C-H340-07: nur vor Gebühren gerechnet -> Netto und Kostenwirkung
            # nicht berechnet (nie die Bruttoreihe als «netto», nie CHF 0).
            gross_end = _path_end_rappen(data.benchmark_wealth_path_rappen)
            gross_text = (format_index_value(gross_end) if data.value_basis == "index"
                          else _format_chf(gross_end, currency))
            dash = BACKTEST_FEE_NOT_CALCULATED_CELL
            rows.append(("Benchmark", BACKTEST_FEE_NOT_CALCULATED_TEXT.format(
                basis=benchmark_basis_short(0, data.data_source_series)), gross_text, dash, dash, dash))
    return rows


def _fee_values(label: str, fee_text: str, gross_path, net_path, currency: str,
                value_basis: str = "amount") -> tuple[str, ...]:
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
    return (label, fee_text, *values, format_pct_value(drag_pct, decimals=1))


def _annual_table_flowables(data: BacktestData, styles) -> list:
    """Jahresrenditen (H-314 W4-2): jedes volle Kalenderjahr, Teiljahre getrennt."""
    table = data.annual_table or {}
    if not table.get("rows"):
        return []
    gross_only = data.fee_basis != FEE_BASIS_AGREEMENT or not data.soll_gross_metrics
    with_bm = bool(data.benchmark_metrics) and "benchmark_net_bps" in table["rows"][0]
    # H-324 P2-4: Tabelle darf mit wiederholtem Kopf umbrechen; CondPageBreak
    # haelt Titel, Text, Kopf und erste Zeilen zusammen (kein Block-Sprung,
    # der eine halbleere Seite hinterlaesst).
    notes = []
    basis = "gross" if gross_only else "net"
    for part in table.get("partial_periods") or ():
        value = part.get(f"strategy_{basis}_bps")
        if value is None:
            continue
        notes.append(f"Teilperiode von {ch_date(part['from_date'])} bis {ch_date(part['to_date'])}: Strategie "
                     f"{'vor' if gross_only else 'nach'} Gebühren {format_bps_as_pct(int(value), decimals=2)} "
                     "(nicht annualisiert, nicht in der Tabelle).")
    if table.get("rounding_note_text"):
        notes.append(str(table["rounding_note_text"]))
    notes += _not_equivalent_notes(data, gross_only=gross_only, with_benchmark=with_bm)
    return [CondPageBreak(TABLE_MIN_START_MM * mm), _title_kept_with_next("Jahresrenditen"), Paragraph(
        f'<font name="{FONT_DEFAULT}" size="8.5" color="#475569">{_esc(table.get("intro_text") or BACKTEST_ANNUAL_TABLE_TEXT)}</font>',
        styles["small_muted"]),
        make_annual_returns_table(table, with_benchmark=with_bm, gross_only=gross_only,
                                  comparison=data.relative_comparison, foot=notes),
        Spacer(1, 4 * mm)]


def _windows_flowables(data: BacktestData, styles) -> list:
    """Feste Zeitfenster mit TE/IR (nur mit Benchmark; sonst keine relative Kennzahl)."""
    if not _has_relative(data) or not data.windows:
        return []
    gross_only = data.fee_basis != FEE_BASIS_AGREEMENT or not data.soll_gross_metrics
    # H-324 P2-4: Titel und Text bleiben bei der Tabelle (keepWithNext); die
    # Tabelle selbst darf mit wiederholtem Kopf umbrechen -- kein Sprung des
    # ganzen Blocks auf die Folgeseite (halbleere Seite).
    block = [_section_title("Feste Zeitfenster: Abweichung zur Vergleichsgrösse"), Paragraph(
        f'<font name="{FONT_DEFAULT}" size="8.5" color="#475569">{_esc(BACKTEST_WINDOW_TEXT)}</font>',
        styles["small_muted"]), Spacer(1, 1.5 * mm),
        make_windows_table(data.windows, data.relative_metrics, gross_only=gross_only,
                           comparison=data.relative_comparison, shown_reason=data.metrics_reason)]
    return [KeepTogether(block), Spacer(1, 4 * mm)]


def _not_equivalent_notes(data: BacktestData, *, gross_only: bool, with_benchmark: bool) -> list[str]:
    """H-324 P1-2: Warnsatz bei jeder betroffenen Tabelle (Benchmark vor Gebühren)."""
    comparison = getattr(data, "relative_comparison", None) or {}
    if gross_only or not with_benchmark or comparison.get("net_equivalent", True) or not comparison.get("text"):
        return []
    return [str(comparison["text"])]


def _keep(flowable):
    flowable.keepWithNext = True
    return flowable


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
