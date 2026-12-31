"""Depot-Check for the client consultation.

H-306 AUD-DC-02: with a stored depot check (bound holdings snapshot) the PDF
first examines today's depot («Ihr heutiges Depot»), then lists the findings
(«Befund») and finally the proposal (target portfolio, «Vorschlag»). Without
recorded holdings it stays the marked target-only analysis."""
from __future__ import annotations

from copy import copy

from datetime import date

from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import CondPageBreak, KeepTogether, PageBreak, Paragraph, Spacer, Table, TableStyle
from reportlab.platypus.flowables import Flowable, KeepInFrame

from core.customer_terms import (
    STRESS_NOTES_CONTINUED_TITLE,
    CHF_EVENTS_TITLE,
    hypothetical_note_sections,
    HYPO_STRESS_NOT_COMPUTED_REASON,
    HYPO_STRESS_TITLE,
    CREDIT_QUALITY_TITLE,
    FUND_SERIES_DEPOT_INTRO,
    FUND_SERIES_HEADERS,
    FUND_SERIES_METRIC_HEADERS,
    FUND_SERIES_TITLE,
    PERFORMANCE_NOTES_TITLE,
    TE_EXANTE_TITLE,
    cost_display_amounts,
    not_computed_line,
    sector_display_map,
    stress_legacy_local_note,
    stress_note_blocks,
    with_fund_series_notices,
)
from core.fee_agreement import FEE_SCOPE_NOTE, STRESS_FEE_SCOPE_NOTE
from services.backtest_stress import STRESS_REPLAY_SCOPE_LABEL
from services.pdf.base import DepotCheckData, PDFContext
from services.pdf.components.backtest_metrics import (
    backtest_notices,
    cost_basis_short,
    make_backtest_metrics_table,
    make_fund_series_table,
)
from services.pdf.components.depotcheck_soll import (
    dc_bucket_label,
    format_amount_text,
    make_concentration_table,
    make_credit_quality_table,
    make_ist_bucket_table,
    make_ist_position_table,
    make_kpi_grid,
    make_external_holdings_table,
    make_cost_table,
    make_side_fee_cost_table,
    make_diversification_heatmap,
    make_exposure_bars,
    make_risk_kpis,
    make_sub_allocation_table,
    make_summary_text,
    make_target_allocation_bars,
)
from services.pdf.components.header import _esc, make_banner_header
from services.pdf.components.single_report_disclaimer import (
    make_single_report_cover,
)
from services.pdf.components.stress_table import make_stress_table
from services.pdf.components.stress_table import (  # H-314 W4-1
    make_chf_event_table,
    make_hypothetical_table,
    DeferredNotes,
    NoteColumns,
)
from services.pdf.components.wealth_chart import make_wealth_chart
from services.pdf.styles import FONT_BOLD, FONT_DEFAULT, PAGE_SIZE, make_paragraph_styles
from core.presentation_rounding import allocation_pct_texts, format_amount_minor, format_bps_as_pct
from core.external_holdings_rule import recommendation_zero_message

# H-306 Nachaudit: Performancediagramm (Querformat, Innenbreite 273 mm).
PERFORMANCE_CHART_WIDTH_MM = 150.0
PERFORMANCE_CHART_HEIGHT_MM = 72.0
PERFORMANCE_TABLE_WIDTH_MM = 119.0


def build_depotcheck_flowables(ctx: PDFContext, data: DepotCheckData) -> list:
    """Compose the depot check: today's depot, findings, proposal (H-306)."""
    flowables: list = []
    advisory_label = (
        _format_amount(data.total_advisory_wealth_rappen, ctx.base_currency)
        if data.total_advisory_wealth_rappen
        else None
    )
    with_ist = _with_ist(data)

    cover_start = len(flowables)
    flowables.extend(make_single_report_cover(
        ctx,
        title="Depot-Check",
        subtitle=(
            "Prüfung des heutigen Depots und Vorschlag" if with_ist
            else "Analyse des empfohlenen Zielportfolios"
            + (f" - {_without_holdings_label(data)}" if data.without_holdings else "")
        ),
        mandate_number=data.mandate_number,
        advisory_wealth_label=advisory_label,
        focus_points=[
            "Ihr heutiges Depot: Wert, Anlageklassen, Klumpen, Kosten und Stress",
            "Befund: Abweichungen von der Strategie und Hinweise",
            "Vorschlag: Zielstruktur, Diversifikation, Risiko und Kosten",
            "Beratungsgrundlage; der Entscheid liegt beim Kunden",
        ] if with_ist else [
            "Zielstruktur nach Haupt- und Subanlageklassen",
            "Diversifikation nach Ländern, Sektoren und Währungen",
            "Risiko, Kosten, historische Einordnung und Klumpenrisiken",
            "Beratungsgrundlage für den Abgleich mit externen Depotunterlagen",
        ],
    ))
    if data.holdings_changed_note:
        # H-318b P1-5: gespeicherter Stand, heutiger Bestand weicht ab -- sichtbar
        # auf dem Deckblatt, im Teil «Ihr heutiges Depot» und beim Datenstand.
        flowables.append(Spacer(1, 3 * mm))
        flowables.append(_age_note(data.holdings_changed_note))
    if data.wealth_basis_lines:
        # [INT] 3c (CIO 24.12., AUD-DC-03): Ueberleitung der drei Groessen gleich
        # unter dem Beratungsvermoegen des Deckblatts; dieselben Zeilen wie in
        # der App (services.depot_check._wealth_basis_reconciliation).
        flowables.append(Spacer(1, 4 * mm))
        flowables.append(Paragraph(
            f'<font name="{FONT_DEFAULT}" size="9" color="#64748b"><b>{_esc(WEALTH_BASIS_TITLE)}</b><br/>'
            + "<br/>".join(_esc(str(line)) for line in data.wealth_basis_lines) + "</font>",
            make_paragraph_styles()["small_muted"],
        ))
    # H-318b P2-5: das Deckblatt ist eine Einheit -- reicht es knapp ueber die
    # Seite, wird es leicht verkleinert, statt eine einzelne Zeile der
    # Ueberleitung allein auf eine Folgeseite zu stellen.
    flowables[cover_start:] = [_FitOrFlow(flowables[cover_start:])]
    flowables.append(PageBreak())

    if with_ist:
        _append_ist_part(flowables, ctx, data, advisory_label)

    _start_page(
        flowables,
        ctx,
        data,
        advisory_label,
        _proposal_title(data, "Hauptanlageklassen"),
        "Die farbigen Balken zeigen die empfohlene Zielquote. Helle Bereiche "
        "markieren die dokumentierten Bandbreiten.",
    )
    flowables.append(make_target_allocation_bars(
        data.target_allocation_bps,
        data.bucket_bands_bps,
    ))
    flowables.append(Spacer(1, 7 * mm))
    flowables.append(make_summary_text(
        _allocation_story(data.target_allocation_bps, data.risk_profile_label)
    ))
    flowables.append(PageBreak())

    _start_page(
        flowables,
        ctx,
        data,
        advisory_label,
        _proposal_title(data, "Subanlageklassen"),
        "Die Detailstruktur zeigt, wie die Hauptanlageklassen in konkrete "
        "Anlagesegmente und Zielbeträge übersetzt werden.",
    )
    flowables.append(make_sub_allocation_table(
        data.sub_allocations,
        ctx.base_currency,
    ))
    basis = data.target_basis_rappen or sum(int(row.get("amount_rappen") or 0) for row in data.sub_allocations)
    if basis > 0:
        # H-306 AUD-DC-03: die Zielbeträge beziehen sich auf das investierbare
        # Vermögen, nicht auf das Beratungsvermögen der Kopfzeile und nicht auf
        # den Depotwert; jede Grösse trägt ihre eigene Bezeichnung.
        head = (f"Basis der Zielbeträge: investierbares Vermögen {_format_amount(basis, ctx.base_currency)} "
                "(Zielquote × Basis = Zielbetrag).")
        flowables.append(Spacer(1, 3 * mm))
        flowables.append(_fallback((
            head + " Das Beratungsvermögen in der Kopfzeile und der "
            "Depotwert im Teil «Ihr heutiges Depot» sind eigene Grössen."
            if _with_ist(data) else
            head + " Das Beratungsvermögen in der Kopfzeile ist eine eigene Grösse."
        ) + (" Die Überleitung steht auf dem Deckblatt." if data.wealth_basis_lines else "")))
    flowables.append(PageBreak())

    _start_page(
        flowables,
        ctx,
        data,
        advisory_label,
        _proposal_title(data, "Länderallokation"),
        "Die Darstellung basiert ausschliesslich auf dem empfohlenen "
        "Zielportfolio. Kleinere Positionen können in Sammelkategorien liegen.",
    )
    flowables.append(make_exposure_bars(data.soll_country_exposure_bps))
    flowables.append(PageBreak())

    _start_page(
        flowables,
        ctx,
        data,
        advisory_label,
        _proposal_title(data, "Sektorallokation"),
        "Sektorquoten zeigen die wirtschaftliche Streuung der Zielstruktur "
        "und helfen, dominante Themen sichtbar zu machen.",
    )
    flowables.append(make_exposure_bars(sector_display_map(data.soll_sector_exposure_bps)))
    flowables.append(PageBreak())

    _start_page(
        flowables,
        ctx,
        data,
        advisory_label,
        _proposal_title(data, "Währungsallokation"),
        "Die Währungsdarstellung zeigt die wirtschaftliche Exposition vor "
        "allfälligen Absicherungen und dient der Beratung über Fremdwährungsrisiken.",
    )
    flowables.append(make_exposure_bars(data.soll_currency_exposure_bps))
    flowables.append(PageBreak())

    _start_page(
        flowables,
        ctx,
        data,
        advisory_label,
        _proposal_title(data, "Risikoanalyse"),
        "Modellwerte beschreiben die erwartete Schwankungs- und Verlustdimension "
        "der Zielstruktur; sie sind keine Garantie für künftige Ergebnisse.",
    )
    flowables.append(make_risk_kpis(data.risk_profile_label, data.risk_metrics))
    # H-291 §4 (Codex): erwartete Rendite/Modellwerte ohne Gebuehrenabzug --
    # kein Nettoergebnis. Werte unveraendert, Kostenbasis offen.
    flowables.append(Spacer(1, 2 * mm))
    flowables.append(_fallback(FEE_SCOPE_NOTE))
    # [INT] 3c (#1148 x #1150): 5 statt 6 mm -- der Abstand vor dem Stresstabellenkopf
    # (AUD-DC-14) und die Waehrungsbasis (Rest 1) passen so auf dieselbe Seite.
    flowables.append(Spacer(1, 5 * mm))
    flowables.extend(_section_block("Historische Stress-Szenarien"))
    if data.stress_scenarios:
        flowables.append(_fallback(
            f"{STRESS_REPLAY_SCOPE_LABEL}: historische Jahresrenditen je "
            "Anlageklasse, gewichtet mit der empfohlenen Zielquote. "
            f"Bestehende Positionen fliessen nicht ein. {STRESS_FEE_SCOPE_NOTE}"
        ))
        flowables.append(Spacer(1, 2 * mm))  # H-306 AUD-DC-14
        # H-317 (G5): Tabelle zusammenhalten (keine verwaiste Zeile auf neuer Seite)
        flowables.append(KeepTogether([make_stress_table(data.stress_scenarios)]))
        # H-306 AUD-BT-11 / Rest 1: Waehrungsbasis aus dem gebundenen Stress-Input.
        flowables.extend(_stress_note(
            data.stress_currency_note or stress_legacy_local_note(ctx.base_currency)))
    else:
        flowables.append(_fallback(
            data.stress_note or "Noch keine belastbaren Stress-Szenarien verfügbar."
        ))
    # H-332: passen die Stress-Hinweise nicht mehr auf die Seite, folgt ihr Rest
    # nach dem Kopf des naechsten Kapitels (nie darueber, keine duenne Seite).
    overflow: list = []
    if not with_ist:
        _append_hypothetical(flowables, data, with_ist=False, overflow=overflow)
    flowables.append(PageBreak())

    _start_page(
        flowables,
        ctx,
        data,
        advisory_label,
        _proposal_title(data, "Diversifikation und Klumpenrisiken"),
        "Der Herfindahl-Hirschman-Index (HHI) verdichtet die Konzentration je "
        "Dimension. Je tiefer der Wert, desto breiter ist die Verteilung.",
    )
    if not with_ist:  # H-332: Rest der Stress-Hinweise direkt unter dem Kapitelkopf
        flowables.append(DeferredNotes(overflow, _deferred_notes_head, after=6 * mm))
    flowables.append(make_diversification_heatmap(data.soll_concentration_hhi))
    flowables.append(Spacer(1, 6 * mm))
    flowables.extend(_section_block("Grösste Zielpositionen"))
    flowables.append(make_concentration_table(data.top_positions, ctx.base_currency))
    if data.external_holdings and not with_ist:
        _append_external_holdings(flowables, ctx, data)
    flowables.append(PageBreak())

    _start_page(
        flowables,
        ctx,
        data,
        advisory_label,
        _proposal_title(data, "Kosten und Gebühren"),
        "Einmalige und laufende Kosten werden getrennt ausgewiesen. Schätzwerte "
        "und unvollständige Daten bleiben als solche erkennbar.",
    )
    flowables.append(make_cost_table(data.cost_disclosure, ctx.base_currency))
    shown = cost_display_amounts(data.cost_disclosure)  # H-318b P2-7: Fussnote zur Verteilung
    if shown and shown.get("hinweis"):
        flowables.extend([Spacer(1, 1.5 * mm), _fallback(shown["hinweis"])])
    # H-316 §5.1: Vermoegensverwaltungskosten heute (Anbieter) gegen vorgeschlagen.
    flowables.append(Spacer(1, 4 * mm))
    flowables.extend(_section_block("Laufende Vermögensverwaltungskosten heute und vorgeschlagen"))
    flowables.extend(make_side_fee_cost_table(data.cost_comparison, ctx.base_currency))
    if data.warnings and not with_ist:
        flowables.append(Spacer(1, 5 * mm))
        flowables.extend(_section_block("Annahmen und Datenqualität"))
        for warning in data.warnings:  # H-306 AUD-DC-06: alle Hinweise, nie gekuerzt
            flowables.append(Paragraph(
                f'<font name="{FONT_DEFAULT}" size="8.5" color="#475569">'
                f'- {_esc(warning)}</font>',
                make_paragraph_styles()["small"],
            ))
    flowables.append(PageBreak())

    _start_page(
        flowables,
        ctx,
        data,
        advisory_label,
        _proposal_title(data, "Performancevergleich"),
        "Historische Simulation der Zielstrategie im Vergleich mit der zum "
        "Risikoprofil passenden strategischen Referenz. Vergangenheitswerte "
        "sind keine Prognose.",
    )
    performance = data.performance or {}
    if not performance.get("data_pending") and performance.get("wealth_path_rappen"):
        # H-306 Nachaudit: Diagramm in lesbarer Hoehe (vorher 30 mm), neben
        # der Kennzahlentabelle, damit die Pflichthinweise auf der Seite bleiben.
        chart = make_wealth_chart(
            performance.get("wealth_path_rappen") or [],
            performance.get("benchmark_wealth_path_rappen") or None,
            width_mm=PERFORMANCE_CHART_WIDTH_MM,
            height_mm=PERFORMANCE_CHART_HEIGHT_MM,
            title="Historischer Vermögensverlauf",
            currency=ctx.base_currency,
            value_basis=str(performance.get("value_basis") or "amount"),
        )
        metrics_table = make_backtest_metrics_table(
            performance.get("metrics") or {},
            performance.get("benchmark_metrics") or None,
            currency=ctx.base_currency,
            # H-306 (AUD-BT-08/-10/-03): Wertbasis, Kostenbasis, Pflichthinweise
            # wie im Backtest-PDF (gleiche Textquelle).
            value_basis=str(performance.get("value_basis") or "amount"),
            primary_label="SOLL-Strategie (" + cost_basis_short(
                performance.get("strategy_fee_bps"), performance.get("fee_basis"),
                performance.get("fee_source"),
                own_funds_net=bool(performance.get("fund_series_used"))) + ")",  # A1201 P2-3
            benchmark_label="Benchmark (" + cost_basis_short(performance.get("benchmark_fee_bps"), None) + ")",
            # Kompakter, damit Pflichthinweise auf derselben Seite bleiben.
            row_padding=2,
            width_mm=PERFORMANCE_TABLE_WIDTH_MM,
        )
        side = Table([[chart, metrics_table]],
                     colWidths=[(PERFORMANCE_CHART_WIDTH_MM + 4) * mm, PERFORMANCE_TABLE_WIDTH_MM * mm])
        side.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"),
                                  ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                                  ("TOPPADDING", (0, 0), (-1, -1), 0), ("BOTTOMPADDING", (0, 0), (-1, -1), 0)]))
        flowables.append(side)
        flowables.append(Spacer(1, 1.5 * mm))
        if _fund_section(performance):
            # A1201 P3-7: mit eigenen Fonds stehen die Hinweise gegliedert
            # (>= 9 pt, je Satzgruppe ein Punkt) und fliessen nach dem Vergleich;
            # die Saetze zu eigenen Fonds stehen im Abschnitt «Datengrundlage
            # eigener Fonds». Vergleich, Diagramm und Kennzahlen bleiben ungeschrumpft
            # (Ende der eingepassten Einheit); der Rest fliesst normal.
            flowables.append(_BodyEnd())
            flowables.extend(_section_block(PERFORMANCE_NOTES_TITLE))
            flowables.extend(_note_list([n["text"] for n in _performance_notices(ctx, performance)
                                         if n.get("key") not in _FUND_NOTICE_KEYS]))
        else:
            flowables.append(Paragraph(
                f'<font name="{FONT_DEFAULT}" size="7" color="#475569">'
                + _esc(" ".join(n["text"] for n in _performance_notices(ctx, performance))) + '</font>',
                make_paragraph_styles()["small"],
            ))
    else:
        flowables.append(_fallback(
            str(performance.get("note") or "Performancevergleich noch nicht verfügbar.")
        ))
    # SUITABILITY-DETECTOR-AVAILABILITY-001: fehlende HouseMatrix-Referenz
    # wird auf der Vergleichsseite ausgewiesen, nicht still weggelassen.
    hm_benchmark = performance.get("house_matrix_benchmark") or {}
    if hm_benchmark.get("status") not in (None, "available"):
        flowables.append(Spacer(1, 3 * mm))
        flowables.append(_fallback(
            str(hm_benchmark.get("note") or "Vergleich mit der Hausmatrix nicht möglich.")
        ))
    if _fund_section(performance):
        # PK-36: Herkunft je Position mit eigenem Fonds und je Kennzahl.
        # A1201 P1-1/P3-7: fliesst direkt nach dem Vergleich (keine halbleere
        # eigene Seite); die Tabelle bricht mit wiederholtem Kopf um, der Titel
        # beginnt nie allein am Seitenende.
        flowables.append(Spacer(1, 4 * mm))
        flowables.extend(_section_block(FUND_SERIES_TITLE))
        notes = [FUND_SERIES_DEPOT_INTRO] + [n["text"] for n in _performance_notices(ctx, performance)
                                             if n.get("key") in _FUND_NOTICE_KEYS]
        flowables.extend(_note_list(notes))
        flowables.append(Spacer(1, 2 * mm))
        flowables.append(make_fund_series_table(performance["fund_series_rows"], FUND_SERIES_HEADERS))
        flowables.append(Spacer(1, 3 * mm))
        flowables.append(make_fund_series_table(performance.get("fund_metric_origin_rows") or [],
                                                FUND_SERIES_METRIC_HEADERS, widths=(0.3, 0.7)))
    flowables.append(PageBreak())

    _start_page(
        flowables,
        ctx,
        data,
        advisory_label,
        "Qualitative Einschätzung",
        "Die Schlussbeurteilung fasst die Zielstruktur für das "
        "Beratungsgespräch zusammen.",
    )
    flowables.append(make_summary_text(data.qualitative_assessment or ""))
    flowables.append(Spacer(1, 8 * mm))
    flowables.extend(_section_block("Methodik und rechtlicher Hinweis"))
    flowables.append(Paragraph(
        '<font name="{}" size="8.5" color="#475569">{}</font>'.format(FONT_DEFAULT, _esc(
            "Der Depot-Check prüft den erfassten Bestand zum Bewertungsstichtag "
            "(Teil «Ihr heutiges Depot»), fasst die Abweichungen von der Strategie "
            "im Befund zusammen und stellt den Vorschlag dar. Fremdwährungen sind "
            "mit den belegten Wechselkursen des Bewertungsstichtags umgerechnet. "
            if with_ist else
            "Der Depot-Check analysiert ausschliesslich das empfohlene Zielportfolio. "
            "Der Abgleich mit Bank- oder Drittdepotunterlagen erfolgt ausserhalb "
            "dieses Dokuments durch den Berater. "
        ) + "Expositionswerte können auf Produkt- und Referenzdaten beruhen; "
            "fehlende Daten werden nicht als Nullwerte interpretiert."),
        make_paragraph_styles()["small"],
    ))
    flowables.append(Paragraph(
        '<font name="{}" size="8.5" color="#475569">'
        'Modellrechnungen, Stress-Szenarien und historische Vergleiche sind '
        'keine Prognosen und keine Zusicherung künftiger Ergebnisse. '
        'Massgeblich bleiben die dokumentierte Beratung, Produktunterlagen, '
        'Kosteninformationen und Vertragsunterlagen.</font>'.format(FONT_DEFAULT),
        make_paragraph_styles()["small"],
    ))
    if data.without_holdings:
        flowables.append(Paragraph(
            f'<font name="{FONT_BOLD}" size="8.5" color="#475569">'
            f'Datenstand: {_without_holdings_label(data)}. Reine SOLL-Zielportfolioanalyse '
            'ohne erfassten Depotbestand.</font>',
            make_paragraph_styles()["small"],
        ))
    if data.inputs_note:
        flowables.append(Paragraph(
            f'<font name="{FONT_BOLD}" size="8.5" color="#475569">'
            f'{_esc(data.inputs_note)}</font>',
            make_paragraph_styles()["small"],
        ))
    if data.snapshot_id:
        # DEPOT-E2E-SNAPSHOT-001: derselbe gespeicherte Depot-Check wie im JSON.
        flowables.append(Paragraph(
            f'<font name="{FONT_DEFAULT}" size="8.5" color="#475569">'
            f'{_esc(_snapshot_identity_line(data))}</font>',
            make_paragraph_styles()["small"],
        ))
    for note in (data.holdings_age_note, data.holdings_changed_note):
        if note:
            flowables.append(Paragraph(
                f'<font name="{FONT_BOLD}" size="8.5" color="#475569">{_esc(note)}</font>',
                make_paragraph_styles()["small"],
            ))
    return flowables


def build_depotcheck_story(ctx: PDFContext, data: DepotCheckData) -> list:
    """Flowables wie ``build_depotcheck_flowables``, je Seite als Einheit
    gesetzt (H-318b P2-5, keine fast leeren Folgeseiten)."""
    return _fit_page_bodies(build_depotcheck_flowables(ctx, data))


#: H-318b P2-5: um hoechstens so viel darf ein Seiteninhalt verkleinert
#: werden, damit ein knapper Ueberhang (eine Zeile, ein Absatz) nicht allein
#: eine fast leere Folgeseite fuellt. Groessere Inhalte brechen normal um.
_FIT_MIN_SCALE = 0.85


class _BodyStart(Flowable):
    """Unsichtbare Marke: hier beginnt der Inhalt einer Seite (nach Kopf und Einleitung)."""

    def wrap(self, aW, aH):
        return 0, 0

    def draw(self):
        return None


class _BodyEnd(_BodyStart):
    """Unsichtbare Marke: hier endet der eingepasste Seiteninhalt; was folgt,
    fliesst normal bis zum naechsten Seitenumbruch (A1201 P3-7)."""


class _FitOrFlow(Flowable):
    """Seiteninhalt als Einheit: passt er (allenfalls leicht verkleinert, ab
    ``_FIT_MIN_SCALE``) auf den Rest der Seite, steht er dort ganz; sonst
    fliesst er normal (Tabellen brechen mit wiederholtem Kopf um)."""

    def __init__(self, content: list):
        super().__init__()
        self._content = list(content)
        # Fuer das Einpassen zaehlt der Inhalt: Einheiten (KeepTogether melden
        # beim Umbruch absichtlich eine Riesenhoehe) und Bedingungsumbrueche
        # werden aufgeloest -- auf einer Seite sind sie ohnehin erfuellt.
        self._fit = _flat_content(content)
        self._fit_box: KeepInFrame | None = None

    def _natural(self, aW) -> float:
        canv = getattr(self, "canv", None)
        return sum(f.wrapOn(canv, aW, 100_000)[1] + f.getSpaceBefore() + f.getSpaceAfter() for f in self._fit)

    def wrap(self, aW, aH):
        natural = self._natural(aW)
        if natural <= aH or (natural > 0 and aH / natural >= _FIT_MIN_SCALE):
            self._fit_box = KeepInFrame(aW, aH, self._fit, mode="shrink")
            self._fit_box.canv = getattr(self, "canv", None)
            return self._fit_box.wrap(aW, aH)
        self._fit_box = None
        return aW, natural

    def split(self, aW, aH):
        if self._fit_box is not None:
            return []
        canv = getattr(self, "canv", None)
        if len(self._content) == 1:  # eine Einheit (KeepTogether): deren eigener Umbruch
            return self._content[0].splitOn(canv, aW, aH)
        # A1201 P1-1: der Rahmen setzt das erste Teilstueck ohne weiteren
        # Umbruch -- passt das erste Element (z. B. eine lange Tabelle) nicht
        # in den Rest der Seite, wird es hier selbst geteilt (Tabellen mit
        # wiederholtem Kopf), sonst LayoutError «Splitting error».
        first = self._content[0]
        room = aH - first.getSpaceBefore()
        if first.wrapOn(canv, aW, room)[1] <= room:
            return list(self._content)
        parts = first.splitOn(canv, aW, room)
        return [*parts, *self._content[1:]] if parts else []

    def draw(self):
        self._fit_box.drawOn(self.canv, 0, 0)


def _flat_content(content) -> list:
    out: list = []
    for item in content:
        if isinstance(item, KeepTogether):
            out.extend(_flat_content(item._content))  # noqa: SLF001 - Inhalt der Einheit
        elif isinstance(item, _FitOrFlow):
            out.extend(item._fit)  # noqa: SLF001
        elif not isinstance(item, CondPageBreak):
            out.append(item)
    return out


def _fit_page_bodies(flowables: list) -> list:
    """Fasst den Inhalt jeder Seite (von ``_BodyStart`` bis zum naechsten
    Seitenumbruch) zu einem ``_FitOrFlow`` zusammen."""
    out: list = []
    body: list | None = None
    for item in flowables:
        if isinstance(item, _BodyEnd):
            if body:
                out.append(_FitOrFlow(body))
            body = None
        elif isinstance(item, _BodyStart):
            if body:
                out.append(_FitOrFlow(body))
            body = []
        elif isinstance(item, PageBreak) and body is not None:
            if body:
                out.append(_FitOrFlow(body))
            body = None
            out.append(item)
        elif isinstance(item, DeferredNotes) and body is not None:
            # [INT] int4b (#1167 x #1174): DeferredNotes fuegt seinen Inhalt beim
            # ersten wrap in den Rahmen ein; im _FitOrFlow geschieht das schon
            # beim Ausmessen und der Rest landete hinter dem ganzen Seiteninhalt
            # (Titel allein am Seitenende, Hinweise auf duenner Folgeseite).
            # Darum steht er ausserhalb: zuerst der Rest, dann der Seiteninhalt.
            if body:
                out.append(_FitOrFlow(body))
            out.append(item)
            body = []
        elif body is not None:
            body.append(item)
        else:
            out.append(item)
    if body:
        out.append(_FitOrFlow(body))
    return out


def _with_ist(data: DepotCheckData) -> bool:
    """Teil «Ihr heutiges Depot» nur mit erfasstem Bestand (gespeicherter
    Depot-Check oder Titel ausserhalb der Empfehlung)."""
    return not data.without_holdings and bool(data.snapshot_id or data.external_holdings)


WEALTH_BASIS_TITLE = "Überleitung der Vermögensgrössen"
WEALTH_BREAKDOWN_TITLE = "Überleitung je Vermögensposition"
#: Titel + Tabellenkopf + rund drei Zeilen.
SECTION_MIN_SPACE = 35 * mm
PROPOSAL_KICKER = "Vorschlag"


def _proposal_title(data: DepotCheckData, title: str) -> str:
    """H-306 AUD-DC-02: Mit Bestand gehoeren die Zielseiten zum Teil «Vorschlag»;
    die Seite traegt das als Oberzeile ueber dem unveraenderten Titel."""
    return f"{PROPOSAL_KICKER}\n{title}" if _with_ist(data) else title


def _append_ist_part(flowables: list, ctx: PDFContext, data: DepotCheckData, advisory_label) -> None:
    """H-306 AUD-DC-02: «Ihr heutiges Depot» und «Befund» aus dem gespeicherten
    Depot-Check (dieselben Zahlen wie JSON und App)."""
    ccy = ctx.base_currency
    _start_page(flowables, ctx, data, advisory_label, "Ihr heutiges Depot",
                "Bewertung des erfassten Bestands. Diese Zahlen sind die Grundlage "
                "für den Befund und den Vorschlag auf den folgenden Seiten.")
    if data.ist_unavailable:
        flowables.append(_fallback(IST_UNAVAILABLE_NOTE))
    else:
        largest = max((int(p.get("weight_bps") or 0) for p in data.ist_top_positions), default=None)
        flowables.append(make_kpi_grid([
            ("DEPOTWERT", _format_amount(data.depot_value_rappen, ccy)
             if data.depot_value_rappen is not None else "nicht verfügbar"),
            ("BEWERTUNGSSTICHTAG", _date_text(data.as_of)),
            ("BESTANDSSTICHTAG", _date_text(data.holdings_as_of)),
            ("GRÖSSTE POSITION", format_bps_as_pct(largest, decimals=1) if largest is not None else "-"),
            ("TITEL NICHT IN DER EMPFEHLUNG", str(len(data.external_holdings))),
            ("LAUFENDE PRODUKTKOSTEN (TER)", _ist_ter_text(data)),
        ]))
        for note in (data.holdings_changed_note, data.holdings_age_note):  # H-318b P1-5 / H-310b
            if note:
                flowables.append(Spacer(1, 2 * mm))
                flowables.append(_age_note(note))
        flowables.append(Spacer(1, 4 * mm))
        # H-318b P2-5: Kerntabelle (hoechstens sechs Zeilen) mit Titel als
        # Einheit -- sie bricht nie nach der ersten Zeile um. Die Ueberleitung
        # je Vermoegensposition (bei mehreren Depots lang) steht danach und
        # darf umbrechen.
        core = [_section_title("Anlageklassen heute, Ziel und Abweichung"), Spacer(1, 1 * mm),
                make_ist_bucket_table(data.buckets, ccy, soll_hidden=data.soll_hidden, display=data.ist_display)]
        if data.depot_basis_note and not data.soll_hidden:
            # H-318b (A318b2 P2-2): die Basis der Spalten haengt an der Tabelle.
            core += [Spacer(1, 0.8 * mm), _table_note(data.depot_basis_note)]
        # Passt der Block knapp nicht mehr auf die Seite, wird er leicht
        # verkleinert statt die halbe Seite leer zu lassen (_FitOrFlow); die
        # Hinweise darunter fliessen normal.
        flowables.append(_FitOrFlow([KeepTogether(core)]))
        if not data.soll_hidden:
            flowables.extend(_fallback(note) for note in data.band_notes)  # Punktband in CHF, wie die App
        else:
            flowables.append(_fallback("Die Zielallokation ist veraltet; Ziel, Abweichung und "
                                       "Bandbreite werden erst nach der Neuberechnung gezeigt."))
        if data.wealth_basis_breakdown_lines:
            # H-310b A2: Depotwert und Beratungsvermoegen je Position abgestimmt,
            # keine Pauschalerklaerung (dieselben Zeilen wie in der App).
            flowables.append(Spacer(1, 4 * mm))
            flowables.append(Paragraph(
                f'<font name="{FONT_DEFAULT}" size="9" color="#64748b"><b>{_esc(WEALTH_BREAKDOWN_TITLE)}</b><br/>'
                + "<br/>".join(_esc(str(line)) for line in data.wealth_basis_breakdown_lines) + "</font>",
                make_paragraph_styles()["small_muted"],
            ))
        # H-318b P2-5: die Waehrungen gehoeren zur Zusammensetzung des Depots
        # und stehen hier (vorher als Rest hinter der Positionstabelle auf
        # einer fast leeren Folgeseite); Titel, Balken und Hinweis als Einheit.
        currencies = [_section_title("Währungen im heutigen Depot"), Spacer(1, 1 * mm),
                      make_exposure_bars(data.currency_exposure_bps)]
        coverage = sum(int(v or 0) for v in (data.ist_currency_source_bps or {}).values())
        if data.ist_currency_source_bps and coverage < 10000:
            currencies.append(_fallback(
                f"Die Währungszuordnung stützt sich auf Produktdaten für "
                f"{format_bps_as_pct(coverage, decimals=1)} des Depots; der Rest ist "
                "ohne belegte Zuordnung."
            ))
        flowables.append(Spacer(1, 6 * mm))
        flowables.append(KeepTogether(currencies))
        # H-314 W4-5 / W4-6 (#1166): Kennzahlen des heutigen Depots nach der
        # Zusammensetzung (Integration 4a: #1167 zieht die Waehrungen auf diese
        # Seite). Jeder Block als Einheit -- Titel, Saetze und Tabelle trennen
        # sich nie (sonst Tabelle ohne Titel auf der Folgeseite).
        for append, block in ((_append_tracking_error, data.tracking_error_exante),
                              (_append_credit_quality, data.bond_credit_quality)):
            unit: list = []
            append(unit, block)
            flowables.append(Spacer(1, 6 * mm))
            flowables.append(KeepTogether(unit))
    flowables.append(PageBreak())

    _start_page(flowables, ctx, data, advisory_label, "Klumpenrisiken im heutigen Depot",
                "Der Herfindahl-Hirschman-Index (HHI) verdichtet die Konzentration des "
                "heutigen Depots je Dimension. Je tiefer der Wert, desto breiter die Verteilung.")
    if data.ist_unavailable:
        flowables.append(_fallback(IST_UNAVAILABLE_NOTE))
    else:
        flowables.append(make_diversification_heatmap(
            data.concentration_hhi, assigned=data.concentration_hhi_assigned,
            coverage_bps=data.concentration_hhi_coverage_bps))
        flowables.append(Spacer(1, 6 * mm))
        flowables.extend(_section_block("Grösste Positionen im Depot"))
        flowables.append(make_ist_position_table(data.ist_top_positions, ccy, display=data.ist_display))
    flowables.append(PageBreak())

    if data.external_holdings:
        _start_page(flowables, ctx, data, advisory_label, "Fremdtitel und Stress im heutigen Depot",
                    EXTERNAL_INTRO)
        _append_external_holdings(flowables, ctx, data, page_top=True)
        flowables.append(Spacer(1, 6 * mm))
    else:
        _start_page(flowables, ctx, data, advisory_label, "Stress-Szenarien für das heutige Depot",
                    "Wie sich das heutige Depot in historischen Krisen verhalten hätte.")
    flowables.extend(_section_block("Historische Stress-Szenarien für das heutige Depot"))
    if data.ist_stress_scenarios and not data.ist_unavailable:
        flowables.append(_fallback(
            "Historische Jahresrenditen je Anlageklasse, gewichtet mit den Anteilen "
            "des heutigen Depots."
        ))
        flowables.append(Spacer(1, 2 * mm))
        flowables.append(KeepTogether([make_stress_table(data.ist_stress_scenarios)]))  # H-317 (G5)
        # [INT] 3c (#1148 x #1150 Rest 1): Waehrungsbasis wie bei der SOLL-Tabelle.
        flowables.extend(_stress_note(
            data.ist_stress_currency_note or stress_legacy_local_note(ctx.base_currency)))
    else:
        flowables.append(_fallback(data.ist_stress_note or "Historische Simulation: nicht verfügbar."))
    overflow: list = []  # H-332: Rest der Stress-Hinweise folgt im Befund
    _append_hypothetical(flowables, data, with_ist=True, overflow=overflow)
    flowables.append(PageBreak())

    depot = [w for w in data.depot_warnings if str(w).strip()]
    other = [w for w in data.warnings if w not in depot]
    if data.holdings_age_note:  # H-310b: Alterungshinweis auch im Befund
        depot = [data.holdings_age_note, *depot]
    if data.holdings_changed_note:  # H-318b P1-5
        depot = [data.holdings_changed_note, *depot]
    _start_page(flowables, ctx, data, advisory_label, "Befund", _findings_intro(depot + other))
    # H-332: Rest der Stress-Hinweise direkt unter dem Kapitelkopf (frische Seite:
    # passt immer, keine duenne Folgeseite, nie ueber dem Kapitelkopf).
    flowables.append(DeferredNotes(overflow, _deferred_notes_head, after=5 * mm))
    flowables.extend(_section_block("Im heutigen Depot"))
    if depot:
        flowables.extend(_warning_lines(depot))
    else:
        flowables.append(_fallback("Keine Abweichungen ausserhalb der Bandbreiten festgestellt."))
    if other:
        flowables.append(Spacer(1, 5 * mm))
        flowables.extend(_section_block("Annahmen und Datenqualität"))
        flowables.extend(_warning_lines(other))
    flowables.append(PageBreak())


def _block_lines(block, title: str) -> list[str]:
    """Gespeicherte Kundensaetze eines Kennzahlblocks (H-314); Depot-Checks vor
    Version 3 haben keinen Block: «für diesen Depotcheck nicht berechnet»."""
    lines = [str(line) for line in (block or {}).get("texte") or [] if str(line).strip()]
    return lines or [not_computed_line(title)]


def _body_line(text: str):
    return Paragraph(f'<font name="{FONT_DEFAULT}" size="9">{_esc(text)}</font>',
                     make_paragraph_styles()["body"])


def _append_tracking_error(flowables: list, block) -> None:
    """H-314 W4-5: Tracking Error ex ante (Modellwert) aus dem gespeicherten Block."""
    flowables.extend(_section_block(TE_EXANTE_TITLE))
    lines = _block_lines(block, TE_EXANTE_TITLE)
    if (block or {}).get("status") != "berechnet":
        flowables.append(_fallback(lines[0]))
        return
    *main, limit = lines
    for line in main:
        flowables.append(_body_line(line))
    flowables.append(_fallback(limit))
    if block.get("herkunft"):
        flowables.append(_fallback(str(block["herkunft"])))


def _append_credit_quality(flowables: list, block) -> None:
    """H-314 W4-6: Bonität der Obligationen aus dem gespeicherten Block."""
    flowables.extend(_section_block(CREDIT_QUALITY_TITLE))
    lines = _block_lines(block, CREDIT_QUALITY_TITLE)
    if (block or {}).get("status") != "berechnet":
        flowables.append(_fallback(lines[0]))
        return
    sentence, hy_note, fund_limit = lines[0], lines[1:2], lines[2:]
    flowables.append(_body_line(sentence))
    flowables.append(Spacer(1, 2 * mm))
    flowables.append(make_credit_quality_table(block))
    flowables.append(Spacer(1, 2 * mm))
    for line in [*hy_note, *(block.get("hinweise") or []), *fund_limit]:
        flowables.append(_fallback(str(line)))


IST_UNAVAILABLE_NOTE = (
    "Kein bzw. unvollständiger Bestand erfasst - IST nicht verfügbar. Ohne "
    "vollständig erfassten Bestand zeigt der Depot-Check keine Zahlen zum heutigen Depot."
)


def _ist_ter_text(data: DepotCheckData) -> str:
    ter = data.ist_weighted_ter_bps
    covered = int(data.covered_share_bps or 0)
    if not ter or covered <= 0:
        return "nicht belegt"
    text = format_bps_as_pct(int(ter), decimals=2)
    if covered >= 10000:
        return text
    return f"{text} (belegt für {format_bps_as_pct(covered, decimals=1)} des Depots)"


def _warning_lines(warnings) -> list:
    return [
        Paragraph(
            f'<font name="{FONT_DEFAULT}" size="8.5" color="#475569">- {_esc(warning)}</font>',
            make_paragraph_styles()["small"],
        )
        for warning in warnings
    ]


EXTERNAL_INTRO = (
    "Gehaltene Titel, die nicht in der Empfehlung stehen. Ihr Wert zählt zum "
    "IST-Bestand, ihr Ziel ist 0. Verkaufen oder halten ist ein Vorschlag; "
    "der Entscheid liegt beim Kunden."
)


def _append_external_holdings(flowables: list, ctx: PDFContext, data: DepotCheckData,
                              *, page_top: bool = False) -> None:
    """K3 / N-915-06: nie still weggelassen; Wert aus demselben Bestand wie das IST.
    ``page_top``: die Seiteneinleitung traegt bereits ``EXTERNAL_INTRO``."""
    if not page_top:
        flowables.append(Spacer(1, 6 * mm))
    flowables.extend(_section_block("Titel ausserhalb der Empfehlung"))
    if not page_top:
        flowables.append(_fallback(EXTERNAL_INTRO))
    flowables.append(Spacer(1, 2 * mm))  # H-306 AUD-DC-14: Einleitung nie ueber dem Tabellenkopf
    flowables.append(make_external_holdings_table(data.external_holdings, ctx.base_currency))
    base = str(ctx.base_currency).upper()
    if any(str(i.get("currency") or "").upper() not in ("", base) for i in data.external_holdings):
        # H-306 AUD-DC-13: Herkunft und Stichtag der Kurse.
        flowables.append(Spacer(1, 2 * mm))
        flowables.append(_fallback(
            f"Fremdwährungen sind mit dem belegten Kurs per Bewertungsstichtag "
            f"{_date_text(data.as_of)} umgerechnet (Kurs = {ctx.base_currency} je Einheit)."
        ))
    if data.recommendation_zero_titles:
        # N-937-02: die Annahme "nicht erfasst = 0" bleibt sichtbar.
        flowables.append(Spacer(1, 3 * mm))
        flowables.append(_fallback(recommendation_zero_message(list(data.recommendation_zero_titles))))


WITHOUT_HOLDINGS_LABEL = "ohne IST-Bestand (kein Depot erfasst)"
# KN4-B / E2E4-04: Depot als Vermoegensposition erfasst, aber kein Bestand je Titel.
HOLDINGS_NOT_PER_TITLE_LABEL = "ohne IST-Bestand (Bestände je Titel der Empfehlung nicht erfasst)"


def _without_holdings_label(data) -> str:
    """Nie "kein Depot erfasst", wenn ein Depot als Vermoegensposition existiert."""
    return HOLDINGS_NOT_PER_TITLE_LABEL if getattr(data, "depot_position_recorded", False) else WITHOUT_HOLDINGS_LABEL


def _snapshot_identity_line(data: DepotCheckData) -> str:
    """DEPOT-E2E-SNAPSHOT-001: Identitätsnachweis des gespeicherten Bestands.

    KN6 / N-917R5-02: im Kunden-PDF als Stichtage und Prüfsumme (die ersten
    8 Zeichen des Snapshot-Hashes), ohne interne Kennungen (UUIDs). Die
    vollständigen Kennungen bleiben im gespeicherten Depot-Check, im JSON und
    im Audit-Log. H-306 AUD-DC-07: Bewertungsstichtag (Kurse) und
    Bestandsstichtag (ältester Stichtag des Bestands) getrennt; das
    Erstellungsdatum steht auf dem Deckblatt."""
    checksum = str(data.snapshot_hash or "")[:8] or "-"
    # Ohne belegten Bestandsstichtag (aeltere Snapshots) wird keiner behauptet.
    holdings = (f"Bestandsstichtag {_date_text(data.holdings_as_of)}, "
                if _date_text(data.holdings_as_of) != "-" else "")
    return (
        f"Datenstand: Bewertungsstichtag {_date_text(data.as_of)}, "
        f"{holdings}Prüfsumme {checksum}."
    )


def _date_text(value) -> str:
    try:
        return date.fromisoformat(str(value)[:10]).strftime("%d.%m.%Y")
    except ValueError:
        return "-"


def _start_page(
    flowables: list,
    ctx: PDFContext,
    data: DepotCheckData,
    advisory_label: str | None,
    title: str,
    intro: str,
) -> None:
    flowables.extend(make_banner_header(
        ctx,
        mandate_number=data.mandate_number,
        advisory_wealth_label=advisory_label,
        document_title="Depot-Check",
    ))
    kicker, _sep, title = title.rpartition("\n")
    if kicker:
        flowables.append(Paragraph(
            f'<font name="{FONT_BOLD}" size="9" color="#64748b">{_esc(kicker.upper())}</font>',
            make_paragraph_styles()["body"],
        ))
    flowables.append(Paragraph(
        f'<font name="{FONT_BOLD}" size="18" color="#0f172a">{_esc(title)}</font>',
        make_paragraph_styles()["heading"],
    ))
    flowables.append(Paragraph(
        f'<font name="{FONT_DEFAULT}" size="9.5" color="#475569">{_esc(intro)}</font>',
        make_paragraph_styles()["body"],
    ))
    flowables.append(Spacer(1, 4 * mm))
    flowables.append(_BodyStart())


def _section_block(text: str) -> list:
    """H-310b (Layout, Koordinator 24.12.): eine Zwischenueberschrift steht nie
    allein am Seitenende -- ist unten weniger Platz als Titel plus erste
    Zeilen, beginnt sie auf der naechsten Seite. Kein keepWithNext: lange
    Tabellen brechen um (Kopfzeile wiederholt, repeatRows) statt als Ganzes
    zu wandern und grossen Leerraum zu hinterlassen."""
    return [CondPageBreak(SECTION_MIN_SPACE), _section_title(text)]


def _section_title(text: str):
    style = copy(make_paragraph_styles()["section_title"])
    style.keepWithNext = 0
    return Paragraph(
        f'<font name="{FONT_BOLD}" color="#475569" size="9">{_esc(text).upper()}</font>',
        style,
    )


def _performance_notices(ctx, performance: dict) -> list[dict]:
    """H-306: Pflichthinweise des Performancevergleichs (wie Backtest-PDF);
    PK-36: mit eigenen Fondsreihen wie im Backtest ergaenzt."""
    return with_fund_series_notices(backtest_notices(
        currency=ctx.base_currency,
        resolution_used=performance.get("resolution_used") or "annual",
        strategy_fee_bps=performance.get("strategy_fee_bps"),
        fee_basis=performance.get("fee_basis"),
        benchmark_fee_bps=performance.get("benchmark_fee_bps"),
        benchmark_present=bool(performance.get("benchmark_wealth_path_rappen")
                               or performance.get("benchmark_metrics")),
        fee_components=performance.get("fee_components") or (),
        fee_source=performance.get("fee_source"),
        fee_deduction=performance.get("fee_deduction"),
        return_currency=performance.get("return_currency"),
        converted_currencies=performance.get("converted_currencies") or (),
        return_basis_series=performance.get("return_basis_series"),
        data_source_series=performance.get("data_source_series"),
        daily_price_provenance=performance.get("daily_price_provenance"),
        benchmark_side_fee=performance.get("benchmark_side_fee"),
        comparison_equivalence=performance.get("comparison_equivalence"),
        blocked=bool(performance.get("blocked")),
    ), bool(performance.get("fund_series_used")) and not performance.get("blocked"),  # A1201 P2-2
        performance.get("fund_costs_text"))


def _hypothetical_computed(data: DepotCheckData) -> bool:
    return bool(data.hypothetical_stress) and data.hypothetical_stress.get("status") == "berechnet"


def _hypothetical_not_computed(data: DepotCheckData) -> str:
    """H-314 W4-1: aeltere Depot-Checks (vor Version 3) bzw. ohne Ergebnis."""
    block = data.hypothetical_stress or {}
    texts = block.get("texte") or [n for note in block.get("hinweise") or [] for n in note["punkte"]][:2]
    return " ".join(texts) or not_computed_line(HYPO_STRESS_TITLE, HYPO_STRESS_NOT_COMPUTED_REASON)


#: H-314 W4-1: Platz, ab dem der Abschnitt noch auf der Stressseite beginnt
#: (Titel, Einleitung und die Faktortabelle zusammen).
HYPO_MIN_SPACE = 70 * mm


def _append_hypothetical(flowables, data: DepotCheckData, *, with_ist: bool, overflow: list) -> None:
    """H-314 W4-1: im Fluss nach dem historischen Stress (keine eigene, halb
    leere Seite) -- Tabellen zuerst (Faktorschocks, Franken-Ereignisse),
    danach die gegliederten Hinweise als umbrechbare Absaetze. Aeltere
    Analysen (vor Version 3): ein Satz «nicht berechnet». Ohne Kundenfreigabe
    (H-294) entfällt der Abschnitt; der Freigabehinweis steht bereits dort.
    Passen die Hinweise nicht mehr auf die Seite, landet ihr Rest in
    ``overflow`` (H-332) und folgt an der Stelle von ``DeferredNotes``."""
    if data.hypothetical_stress is None and data.chf_events_note:
        return
    if not _hypothetical_computed(data):
        flowables.append(Spacer(1, 3 * mm))
        flowables.append(_fallback(_hypothetical_not_computed(data)))
        return
    width = PAGE_SIZE[0] - 24 * mm
    block = data.hypothetical_stress
    flowables.append(Spacer(1, 5 * mm))
    flowables.append(CondPageBreak(HYPO_MIN_SPACE))
    flowables.append(_section_title(block["titel"]))
    flowables.append(_fallback(block["einleitung"]))
    flowables.append(Spacer(1, 2 * mm))
    sides = None if with_ist else [("soll", "Vorschlag")]
    flowables.append(KeepTogether([make_hypothetical_table(block, width, sides)]))
    if block.get("freigabe_text"):  # Freigabevermerk direkt bei den Zahlen
        flowables.append(Spacer(1, 1.5 * mm))
        flowables.append(_fallback(block["freigabe_text"]))
    events = ([("Heutiges Depot", data.chf_events_ist)] if with_ist else []) + [("Vorschlag", data.chf_events_soll)]
    event_table = make_chf_event_table(events, width)
    flowables.append(Spacer(1, 3 * mm))
    flowables.extend(_section_block(CHF_EVENTS_TITLE))
    if event_table is not None:
        flowables.append(KeepTogether([event_table]))
    else:
        flowables.append(_fallback(data.chf_events_note or "Historische Franken-Ereignisse: nicht verfügbar."))
    flowables.append(Spacer(1, 2.5 * mm))
    # H-322 P2-6: gegliederte Hinweise (9 pt, ein Punkt je Satz) in zwei
    # ausgeglichenen Spalten; Umbruch nur mit Ueberschrift plus mindestens zwei
    # Punkten, der Rest folgt nach dem naechsten Kapitelkopf (NoteColumns/DeferredNotes).
    flowables.append(NoteColumns(hypothetical_note_sections(
        block, events, with_intro=False, sides=("ist", "soll") if with_ist else ("soll",), with_release=False),
        gap=6 * mm, overflow=overflow))


def _deferred_notes_head() -> list:
    """Kopf des weitergefuehrten Hinweisblocks (H-332)."""
    return _section_block(STRESS_NOTES_CONTINUED_TITLE)


FINDINGS_INTRO = ("Abweichungen des heutigen Depots von der Strategie und Hinweise zur "
                  "Datengrundlage.")
FINDINGS_ALL_IN_TABLES = " Alle Zahlen stehen in den Tabellen dieses Dokuments."


def _findings_intro(lines) -> str:
    """H-310b (#1148-Auflage): «Alle Zahlen stehen in den Tabellen» nur, wenn
    kein Hinweis eine eigene Zahl traegt -- eine Zahl im Hinweistext (Anteil,
    Betrag, Alter) steht in keiner Tabelle."""
    has_own_figures = any(ch.isdigit() for line in lines for ch in str(line))
    return FINDINGS_INTRO + ("" if has_own_figures else FINDINGS_ALL_IN_TABLES)


def _age_note(text: str):
    return Paragraph(
        f'<font name="{FONT_BOLD}" size="8.5" color="#7f1d1d">{_esc(text)}</font>',
        make_paragraph_styles()["small"],
    )


def _stress_note(text: str) -> list:
    """H-317b: Stresshinweis gegliedert («Was gezeigt wird», «Datengrundlage»,
    «Wechselkurse», «Grenzen»): je Abschnitt ein kurzer Absatz mit fetter
    Ueberschrift und Stichpunkten «•» (A4 quer: so kompakt, dass der Hinweis
    bei der Tabelle bleibt). Ein aelterer ungegliederter Hinweis bleibt ein
    Absatz im Stil von ``_fallback``."""
    blocks = stress_note_blocks(text)
    if not any(kind == "heading" for kind, _line in blocks):
        return [_fallback(text)]
    style = copy(make_paragraph_styles()["small_muted"])
    style.spaceBefore = 0.6 * mm
    style.leading = 9.2
    sections: list[tuple[str, list[str]]] = []
    for kind, line in blocks:
        if kind == "heading" or not sections:
            sections.append((line if kind == "heading" else "", []))
            if kind == "heading":
                continue
        sections[-1][1].append(line)
    out = []
    for heading, items in sections:
        body = " ".join(f"&bull; {_esc(item).replace(' %', '&nbsp;%')}" for item in items)
        lead = f'<font name="{FONT_BOLD}" color="#475569">{_esc(heading)}</font> ' if heading else ""
        out.append(Paragraph(
            f'<font name="{FONT_DEFAULT}" size="8" color="#64748b">{lead}{body}</font>', style))
    return out


def _table_note(text: str):
    """H-318b (A318b2 P2-2): einzeilige Fussnote, die an ihrer Tabelle haengt."""
    return Paragraph(
        f'<font name="{FONT_DEFAULT}" size="8" color="#64748b"><i>{_esc(text)}</i></font>',
        ParagraphStyle("DCTableNote", parent=make_paragraph_styles()["small_muted"], spaceBefore=0, spaceAfter=0,
                       leading=9.5),
    )


#: A1201 P3-7: Hinweise zu eigenen Fonds (Methodensatz, Kostenbasis) stehen im Fondsabschnitt.
_FUND_NOTICE_KEYS = ("fund_series", "fund_costs")


def _fund_section(performance: dict) -> bool:
    """PK-36: Abschnitt «Datengrundlage eigener Fonds» (nur mit Vergleich)."""
    return bool(performance.get("fund_series_rows")) and not performance.get("data_pending")


def _note_list(texts) -> list:
    """A1201 P3-7: Hinweise gegliedert, je Satz ein Punkt, 9 pt."""
    style = ParagraphStyle("DCNoteItem", parent=make_paragraph_styles()["small"], fontSize=9, leading=11.5,
                           leftIndent=9, bulletIndent=0, spaceBefore=0, spaceAfter=1.5)
    return [Paragraph(f'<font name="{FONT_DEFAULT}" size="9" color="#334155">{_esc(str(t))}</font>', style,
                      bulletText="•") for t in texts if t]


def _fallback(text: str):
    return Paragraph(
        f'<font name="{FONT_DEFAULT}" size="9" color="#64748b"><i>{_esc(text)}</i></font>',
        make_paragraph_styles()["small_muted"],
    )


def _allocation_story(allocation_bps, profile: str | None) -> str:
    active = [
        (bucket, int(value or 0))
        for bucket, value in allocation_bps.items()
        if int(value or 0) > 0
    ]
    active.sort(key=lambda item: -item[1])
    if not active:
        return "Noch keine Zielallokation dokumentiert."
    lead = active[0]
    shown = allocation_pct_texts(dict(active))  # H-318b P2-3: derselbe Wert wie die Balken
    return (
        f"Die Zielstruktur ist auf das Risikoprofil {profile or 'nicht dokumentiert'} "
        f"ausgerichtet. Den grössten Anteil bildet {dc_bucket_label(lead[0])} "
        f"mit {shown[lead[0]]}. Insgesamt werden {len(active)} "
        "Hauptanlageklassen kombiniert. Die Bandbreiten definieren den "
        "strategischen Handlungsrahmen und sind keine kurzfristigen Handelssignale."
    )


def _format_amount(rappen: int, currency: str) -> str:
    if 0 < abs(int(rappen or 0)) < 100:
        return format_amount_text(rappen, currency)
    return format_amount_minor(int(rappen or 0), currency or "CHF")
