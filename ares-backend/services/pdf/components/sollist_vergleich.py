"""Roadmap #57/#58 (Standpunkt 2026-08-07): SOLL/IST-Vergleich + Risiko-
Kennzahlen ins gedruckte Beratungsprotokoll.

Im Frontend laengst da (Roadmap #35-38: Sharpe/P90/P10/Zielerreichung SOLL
vs IST in der Kennzahlen-Tabelle des Asset-Allocation-Popups) -- im PDF
fehlte die entsprechende Sektion, obwohl dieselben Zahlen bereits in
engine_payload["monte_carlo"] berechnet werden (siehe routers/pdf_reports.py
::_build_anlagestrategie_data). Dieses Modul repliziert exakt die Frontend-
Berechnung (aaShowProjection() in ares.html), damit Bildschirm und
Papier-Dokument dieselben Zahlen zeigen.
"""
from __future__ import annotations

from typing import Mapping, Sequence

from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, Table, TableStyle

from core.customer_terms import SIMULATED_VOLATILITY_LABEL
from core.depletion_display import (
    FUNDING_GAP_DEFINITION_TEXT,
    FUNDING_GAP_SCENARIO_NOTE,
    FUNDING_GAP_SIMULATIONS_LABEL,
    funding_gap_simulations_text,
    wealth_with_funding_gap_text,
)
from services.pdf.components.header import _esc
from services.pdf.components.swiss_numbers import (
    format_bps_as_pct,
    format_chf_rappen,
    format_end_of_year,
    format_number,
)
from services.pdf.styles import (
    HeadKeepingTable,  # H-325 N2
    COLOR_BORDER,
    COLOR_TABLE_HEADER_BG,
    COLOR_TEXT,
    COLOR_TEXT_LIGHT,
    FONT_BOLD,
    FONT_DEFAULT,
    FONT_SIZE_TABLE,
    FONT_SIZE_TABLE_HEADER,
    PAGE_SIZE,
    make_paragraph_styles,
)


# E2E2-03: Bei Vermoegensverzehr (mittlerer Verlauf unter null) ergibt die
# zeitgewichtete Median-Rendite -100 %, der Drawdown -100 % und die Sharpe-Ratio
# eine sinnlose Zahl. Statt dieser Werte steht ein Hinweis wie in der App.
# Eine Quelle fuer alle Kunden-PDFs (KN3-B): core/depletion_display.py.
from core.depletion_display import (  # noqa: E402,F401  (Re-Export fuer bestehende Aufrufer)
    NOT_MEANINGFUL,
    TOTAL_LOSS_BPS as _TOTAL_LOSS_BPS,
    depleted,
    not_meaningful_text,
    wealth_and_funding_gap,
)


def _sharpe_ratio(cagr_bps: int | None, vol_bps: int | None, risk_free_bps: int | None) -> float | None:
    """(Median-Rendite - risikofrei) / Volatilitaet.

    K-25a: der risikofreie Satz ist die Liquiditaetsrendite der CMA des Laufs
    (kein Festwert); fehlt er, gibt es keine Sharpe-Ratio. Gleiche Formel wie
    in der App (aa-chart.js ``aaSharpeRatio``) und in
    ``services.return_moments.sharpe_ratio`` (hier ohne Import, Fan-out-Ratsche).
    """
    if cagr_bps is None or vol_bps is None or risk_free_bps is None or vol_bps <= 0:
        return None
    return (cagr_bps - risk_free_bps) / vol_bps


# Wortgleich zu services.return_moments.REASON_NOT_IN_RUN (Test haelt beide gleich).
_REASON_NOT_IN_RUN = (
    "Der Berechnungslauf enthält keinen risikofreien Satz; bitte die Strategie "
    "neu berechnen. Ohne ihn wird keine Sharpe-Ratio ausgewiesen."
)


def _sharpe_label(risk_free_bps: int | None) -> str:
    if risk_free_bps is None:
        return "Rendite/Risiko (Sharpe)"
    return f"Rendite/Risiko (Sharpe, risikofrei {format_bps_as_pct(risk_free_bps, decimals=2)})"


# H-318c P2-7: Rechenweise des IST-Verlaufs im Kundentext (vorher nur Code).
IST_PATH_METHOD_NOTE = (
    "IST-Verlauf: heutige Aufteilung ohne Umschichtung; Zuflüsse werden der "
    "Liquidität gutgeschrieben und mit deren erwarteter Rendite verzinst, "
    "Entnahmen zuerst aus der Liquidität, dann aus Obligationen, Aktien, "
    "Alternativen und Immobilien."
)


def _sharpe_note(risk_free_bps: int | None, source: str | None, missing_reason: str | None) -> str:
    if risk_free_bps is None:
        return f"Sharpe-Ratio nicht ausgewiesen: {missing_reason or _REASON_NOT_IN_RUN}"
    return (
        f"Sharpe-Ratio = (Median-Rendite − risikofreier Satz) / Volatilität. Risikofreier Satz "
        f"{format_bps_as_pct(risk_free_bps, decimals=2)}: {source or 'Liquiditätsrendite der Kapitalmarktannahmen'}."
    )


def _fmt_sharpe(value: float | None) -> str:
    return "—" if value is None else format_number(value, decimals=2)


def make_sollist_kennzahlen_table(
    *,
    target_median_end_rappen: int | None,
    target_p90_end_rappen: int | None,
    target_p10_end_rappen: int | None,
    current_median_end_rappen: int | None,
    current_p90_end_rappen: int | None,
    current_p10_end_rappen: int | None,
    target_cagr_bps: int | None,
    current_cagr_bps: int | None,
    target_volatility_1y_bps: int | None,
    current_volatility_1y_bps: int | None,
    risk_free_bps: int | None = None,
    risk_free_source: str | None = None,
    risk_free_missing_reason: str | None = None,
    currency: str = "CHF",
    end_year_label: object = None,
    target_depletion_note: str | None = None,
    current_depletion_note: str | None = None,
    target_negative_end_paths: int | None = None,
    current_negative_end_paths: int | None = None,
    simulations: int | None = None,
) -> list:
    """SOLL/IST-Kennzahlentabelle: Endwerte, Volatilitaet, Rendite, Sharpe.

    Leere Liste (kein Render) wenn weder SOLL- noch IST-Monte-Carlo-Werte
    vorliegen -- z.B. bevor 'Anlagestrategie berechnen' je gelaufen ist.
    """
    # N-858-12: Eine gerechnete Rendite von 0 bps ist ein Wert, keine Luecke.
    has_any = any([target_median_end_rappen, current_median_end_rappen]) or any(
        value is not None for value in (target_cagr_bps, current_cagr_bps)
    )
    if not has_any:
        return []

    target_depleted = depleted(target_depletion_note, target_cagr_bps)
    current_depleted = depleted(current_depletion_note, current_cagr_bps)
    sharpe_target = _sharpe_ratio(target_cagr_bps, target_volatility_1y_bps, risk_free_bps)
    sharpe_current = _sharpe_ratio(current_cagr_bps, current_volatility_1y_bps, risk_free_bps)
    target_na = not_meaningful_text(target_depletion_note)
    current_na = not_meaningful_text(current_depletion_note)

    header_style = make_paragraph_styles().get("small_muted") or make_paragraph_styles().get("body")
    rows = [[
        Paragraph("<b>Kennzahl</b>", header_style),
        Paragraph("<b>SOLL-Strategie</b>", header_style),
        Paragraph("<b>IST-Portfolio (heute)</b>", header_style),
    ]]
    # H9 Nachtrag 3: Endjahr wie in der App ("Endwert Ende 2040 – ...").
    end_text = format_end_of_year(end_year_label)
    end_suffix = f" {end_text}" if end_text else ""
    # pkq2 (P1-1): Vermoegen nie negativ. Ein Pfadwert unter null ist der
    # Fehlbestand des Rechenkerns: Endvermoegen 0. C-H376-03: der Betrag steht
    # in der Zelle SEINES Szenarios (die Luecke im Verlauf des 10-%-Werts ist
    # nicht der 10-%-Wert der Luecken); die Zahl der Simulationen mit Luecke am
    # Ende kommt separat aus Zaehlern der Engine.
    end_rows = (
        (f"Erwartetes Endvermögen{end_suffix} (Median)", target_median_end_rappen, current_median_end_rappen),
        (f"Endvermögen{end_suffix} optimistisch (P90)", target_p90_end_rappen, current_p90_end_rappen),
        (f"Endvermögen{end_suffix} pessimistisch (P10)", target_p10_end_rappen, current_p10_end_rappen),
    )
    end_cell_style = make_paragraph_styles().get("small_muted") or make_paragraph_styles().get("body")

    def _end_cell(value) -> str:
        wealth, gap = wealth_and_funding_gap(value)
        return wealth_with_funding_gap_text(
            format_chf_rappen(wealth, currency=currency), format_chf_rappen(gap, currency=currency) if gap else None,
        )

    has_gap = False
    for label, target_value, current_value in end_rows:
        has_gap = has_gap or any(wealth_and_funding_gap(v)[1] for v in (target_value, current_value))
        rows.append([Paragraph(_esc(label), end_cell_style), Paragraph(_esc(_end_cell(target_value)), end_cell_style),
                     Paragraph(_esc(_end_cell(current_value)), end_cell_style)])
    if has_gap or any(type(n) is int and n > 0 for n in (target_negative_end_paths, current_negative_end_paths)):
        has_gap = True
        rows.append([
            Paragraph(_esc(f"{FUNDING_GAP_SIMULATIONS_LABEL}{end_suffix}"), end_cell_style),
            Paragraph(_esc(funding_gap_simulations_text(target_negative_end_paths, simulations)), end_cell_style),
            Paragraph(_esc(funding_gap_simulations_text(current_negative_end_paths, simulations)), end_cell_style),
        ])
    cell_style = make_paragraph_styles().get("small_muted") or make_paragraph_styles().get("body")
    rows.append([
        Paragraph(_esc("Rendite p.a. (Median)"), cell_style),
        Paragraph(_esc(target_na if target_depleted else format_bps_as_pct(target_cagr_bps, decimals=2)),
                  cell_style),
        Paragraph(_esc(current_na if current_depleted else format_bps_as_pct(current_cagr_bps, decimals=2)),
                  cell_style),
    ])
    rows.append([
        # Live-Test 2026-11 M8: in der Monte-Carlo-Simulation realisiert (nicht
        # die Modell-Volatilitaet der Kennzahlen-Kachel).
        Paragraph(_esc(SIMULATED_VOLATILITY_LABEL), cell_style),
        Paragraph(_esc(format_bps_as_pct(target_volatility_1y_bps, decimals=2)), cell_style),
        Paragraph(_esc(format_bps_as_pct(current_volatility_1y_bps, decimals=2)), cell_style),
    ])
    rows.append([
        Paragraph(
            f'<font color="#475569">{_esc(_sharpe_label(risk_free_bps))}</font>', cell_style,
        ),
        Paragraph(_esc(target_na if target_depleted else _fmt_sharpe(sharpe_target)), cell_style),
        Paragraph(_esc(current_na if current_depleted else _fmt_sharpe(sharpe_current)), cell_style),
    ])

    page_width, _ = PAGE_SIZE
    table_width = page_width - 24 * mm
    # C-H376-03 G5: die Tabelle darf umbrechen, wiederholt dann den Kopf und
    # laesst die drei Kennzahlzeilen beisammen (keine verwaiste Einzelzeile).
    table = Table(
        rows,
        colWidths=[table_width * 0.46, table_width * 0.27, table_width * 0.27],
        repeatRows=1,
    )
    table.setStyle(TableStyle([
        ("NOSPLIT", (0, len(rows) - 3), (-1, len(rows) - 1)),
        ("FONTNAME", (0, 0), (-1, 0), FONT_BOLD),
        ("FONTSIZE", (0, 0), (-1, 0), FONT_SIZE_TABLE_HEADER),
        ("FONTSIZE", (0, 1), (-1, -1), FONT_SIZE_TABLE),
        ("FONTNAME", (0, 1), (-1, -1), FONT_DEFAULT),
        ("BACKGROUND", (0, 0), (-1, 0), COLOR_TABLE_HEADER_BG),
        ("TEXTCOLOR", (0, 0), (-1, 0), COLOR_TEXT_LIGHT),
        ("TEXTCOLOR", (0, 1), (-1, -1), COLOR_TEXT),
        ("LINEBELOW", (0, 0), (-1, 0), 0.8, COLOR_BORDER),
        ("LINEBELOW", (0, 1), (-1, -2), 0.3, COLOR_BORDER),
        ("ALIGN", (1, 0), (2, -1), "RIGHT"),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING", (0, 0), (-1, -1), 5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
        ("LEFTPADDING", (0, 0), (-1, -1), 6),
        ("RIGHTPADDING", (0, 0), (-1, -1), 6),
    ]))
    # K-25a: verwendeter Satz und seine Quelle bzw. der Grund, warum keine
    # Sharpe-Ratio ausgewiesen wird.
    rate_note = Paragraph(
        f'<font color="#475569">{_esc(_sharpe_note(risk_free_bps, risk_free_source, risk_free_missing_reason))} '
        f'{_esc(IST_PATH_METHOD_NOTE)}</font>',
        cell_style,
    )
    if not (target_depleted or current_depleted or has_gap):
        return [table, rate_note]
    # E2E2-03 / pkq2 (P1-1): Zeitpunkt des Verzehrs im mittleren Verlauf und die
    # Definition der Finanzierungsluecke (statt «Werte unter null ...»).
    notes = [f"{side}: {note}" for side, note in (("SOLL-Strategie", target_depletion_note),
                                                  ("IST-Portfolio", current_depletion_note)) if note]
    # C-H376-03 G5: Hinweise gegliedert (je Absatz ein Gedanke) statt Textwand.
    hints = [
        ("; ".join(notes) + " (mittlerer Verlauf)." if notes else "")
        + (" Rendite, maximaler Verlust und Sharpe-Ratio sind bei aufgebrauchtem Vermögen "
           "nicht aussagekräftig." if (target_depleted or current_depleted) else ""),
        FUNDING_GAP_DEFINITION_TEXT if has_gap else "",
        FUNDING_GAP_SCENARIO_NOTE if has_gap else "",
    ]
    hint_style = ParagraphStyle("SollIstHint", parent=cell_style, fontSize=9, leading=11.5, spaceBefore=3)  # >= 9 pt
    return [table, rate_note] + [
        Paragraph(f'<font color="#7c2d12">{_esc(hint.strip())}</font>', hint_style) for hint in hints if hint.strip()
    ]


def make_sollist_goal_comparison_table(
    goal_analysis: Sequence[Mapping],
    current_goal_analysis: Sequence[Mapping],
) -> list:
    """Pro Ziel: Median-Zielerreichung SOLL vs. IST (Roadmap #36-Pendant im PDF).

    Matched ueber goal_id. Ziele, die nur auf einer Seite vorkommen
    (z.B. IST-Simulation lieferte kein Ergebnis), werden mit '—' fuer die
    fehlende Seite angezeigt statt uebersprungen -- Vollstaendigkeit vor
    Kompaktheit fuer ein FIDLEG-Dokument.
    """
    if not goal_analysis and not current_goal_analysis:
        return []

    current_by_id = {
        str(item.get("goal_id")): item
        for item in current_goal_analysis
        if item.get("goal_id")
    }
    seen_ids: set[str] = set()
    cell_style = make_paragraph_styles().get("small_muted") or make_paragraph_styles().get("body")
    header_style = cell_style
    rows = [[
        Paragraph("<b>Ziel</b>", header_style),
        Paragraph("<b>Erreichungsgrad (Median) SOLL</b>", header_style),
        Paragraph("<b>Erreichungsgrad (Median) IST</b>", header_style),
    ]]

    def _pct_cell(item: Mapping | None) -> str:
        if not item:
            return "—"
        # H301-02: nicht bewertet (Faelligkeit nach Pfadende) -- nie 0 % als Ersatz.
        if item.get("evaluation_status") == "not_evaluated" or item.get("median_achievement_pct") is None:
            return "nicht bewertet"
        try:
            return f"{int(item.get('median_achievement_pct'))}%"
        except (TypeError, ValueError):
            return "—"

    for goal in goal_analysis:
        goal_id = str(goal.get("goal_id") or "")
        seen_ids.add(goal_id)
        label = str(goal.get("label") or goal_id or "—")
        current_item = current_by_id.get(goal_id)
        rows.append([
            Paragraph(_esc(label), cell_style),
            Paragraph(_esc(_pct_cell(goal)), cell_style),
            Paragraph(_esc(_pct_cell(current_item)), cell_style),
        ])

    # IST-nur-Ziele (sollte selten sein, aber Vollstaendigkeit vor Kompaktheit).
    for goal_id, current_item in current_by_id.items():
        if goal_id in seen_ids:
            continue
        label = str(current_item.get("label") or goal_id or "—")
        rows.append([
            Paragraph(_esc(label), cell_style),
            Paragraph("—", cell_style),
            Paragraph(_esc(_pct_cell(current_item)), cell_style),
        ])

    if len(rows) == 1:
        return []

    page_width, _ = PAGE_SIZE
    table_width = page_width - 24 * mm
    table = HeadKeepingTable(  # H-325 N2: Kopf + mindestens 2 Zeilen vor einem Umbruch
        rows,
        colWidths=[table_width * 0.5, table_width * 0.25, table_width * 0.25],
        repeatRows=1,
    )
    table.setStyle(TableStyle([
        ("FONTNAME", (0, 0), (-1, 0), FONT_BOLD),
        ("FONTSIZE", (0, 0), (-1, 0), FONT_SIZE_TABLE_HEADER),
        ("FONTSIZE", (0, 1), (-1, -1), FONT_SIZE_TABLE),
        ("FONTNAME", (0, 1), (-1, -1), FONT_DEFAULT),
        ("BACKGROUND", (0, 0), (-1, 0), COLOR_TABLE_HEADER_BG),
        ("TEXTCOLOR", (0, 0), (-1, 0), COLOR_TEXT_LIGHT),
        ("TEXTCOLOR", (0, 1), (-1, -1), COLOR_TEXT),
        ("LINEBELOW", (0, 0), (-1, 0), 0.8, COLOR_BORDER),
        ("LINEBELOW", (0, 1), (-1, -2), 0.3, COLOR_BORDER),
        ("ALIGN", (1, 0), (2, -1), "RIGHT"),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING", (0, 0), (-1, -1), 5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
        ("LEFTPADDING", (0, 0), (-1, -1), 6),
        ("RIGHTPADDING", (0, 0), (-1, -1), 6),
    ]))
    return [table]


def make_sollist_section_title() -> Paragraph:
    style = make_paragraph_styles()["section_title"]
    return Paragraph(
        '<font color="#475569" size="9"><b>SOLL/IST-VERGLEICH</b></font>',
        style,
    )
