"""Target-only depot analysis for the client consultation."""
from __future__ import annotations

from datetime import date

from reportlab.lib.units import mm
from reportlab.platypus import PageBreak, Paragraph, Spacer, Table, TableStyle

from core.customer_terms import sector_display_map, stress_legacy_local_note
from core.fee_agreement import FEE_SCOPE_NOTE
from services.backtest_stress import STRESS_REPLAY_SCOPE_LABEL
from services.pdf.base import DepotCheckData, PDFContext
from services.pdf.components.backtest_metrics import (
    backtest_notices,
    cost_basis_short,
    make_backtest_metrics_table,
)
from services.pdf.components.depotcheck_soll import (
    make_concentration_table,
    make_external_holdings_table,
    make_cost_table,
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
from services.pdf.components.wealth_chart import make_wealth_chart
from services.pdf.styles import FONT_BOLD, FONT_DEFAULT, make_paragraph_styles
from core.presentation_rounding import format_amount_minor, format_bps_as_pct
from core.external_holdings_rule import recommendation_zero_message

# H-306 Nachaudit: Performancediagramm (Querformat, Innenbreite 273 mm).
PERFORMANCE_CHART_WIDTH_MM = 150.0
PERFORMANCE_CHART_HEIGHT_MM = 72.0
PERFORMANCE_TABLE_WIDTH_MM = 119.0


def build_depotcheck_flowables(ctx: PDFContext, data: DepotCheckData) -> list:
    """Compose a professional SOLL analysis without current-vs-target drift."""
    flowables: list = []
    advisory_label = (
        _format_amount(data.total_advisory_wealth_rappen, ctx.base_currency)
        if data.total_advisory_wealth_rappen
        else None
    )

    flowables.extend(make_single_report_cover(
        ctx,
        title="Depot-Check",
        subtitle="Analyse des empfohlenen Zielportfolios"
        + (f" - {_without_holdings_label(data)}" if data.without_holdings else ""),
        mandate_number=data.mandate_number,
        advisory_wealth_label=advisory_label,
        focus_points=[
            "Zielstruktur nach Haupt- und Subanlageklassen",
            "Diversifikation nach Ländern, Sektoren und Währungen",
            "Risiko, Kosten, historische Einordnung und Klumpenrisiken",
            "Beratungsgrundlage für den Abgleich mit externen Depotunterlagen",
        ],
    ))
    flowables.append(PageBreak())

    _start_page(
        flowables,
        ctx,
        data,
        advisory_label,
        "Hauptanlageklassen",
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
        "Subanlageklassen",
        "Die Detailstruktur zeigt, wie die Hauptanlageklassen in konkrete "
        "Anlagesegmente und Zielbeträge übersetzt werden.",
    )
    flowables.append(make_sub_allocation_table(
        data.sub_allocations,
        ctx.base_currency,
    ))
    flowables.append(PageBreak())

    _start_page(
        flowables,
        ctx,
        data,
        advisory_label,
        "Länderallokation",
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
        "Sektorallokation",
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
        "Währungsallokation",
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
        "Risikoanalyse",
        "Modellwerte beschreiben die erwartete Schwankungs- und Verlustdimension "
        "der Zielstruktur; sie sind keine Garantie für künftige Ergebnisse.",
    )
    flowables.append(make_risk_kpis(data.risk_profile_label, data.risk_metrics))
    # H-291 §4 (Codex): erwartete Rendite/Modellwerte ohne Gebuehrenabzug --
    # kein Nettoergebnis. Werte unveraendert, Kostenbasis offen.
    flowables.append(Spacer(1, 2 * mm))
    flowables.append(_fallback(FEE_SCOPE_NOTE))
    flowables.append(Spacer(1, 6 * mm))
    flowables.append(_section_title("Historische Stress-Szenarien"))
    if data.stress_scenarios:
        flowables.append(_fallback(
            f"{STRESS_REPLAY_SCOPE_LABEL}: historische Jahresrenditen je "
            "Anlageklasse, gewichtet mit der empfohlenen Zielquote. "
            "Bestehende Positionen fliessen nicht ein."
        ))
        flowables.append(make_stress_table(data.stress_scenarios))
        # H-306 AUD-BT-11 / Rest 1: Waehrungsbasis aus dem gebundenen Stress-Input.
        flowables.append(_fallback(
            data.stress_currency_note or stress_legacy_local_note(ctx.base_currency)))
    else:
        flowables.append(_fallback(
            data.stress_note or "Noch keine belastbaren Stress-Szenarien verfügbar."
        ))
    flowables.append(PageBreak())

    _start_page(
        flowables,
        ctx,
        data,
        advisory_label,
        "Diversifikation und Klumpenrisiken",
        "Der Herfindahl-Hirschman-Index (HHI) verdichtet die Konzentration je "
        "Dimension. Je tiefer der Wert, desto breiter ist die Verteilung.",
    )
    flowables.append(make_diversification_heatmap(data.soll_concentration_hhi))
    flowables.append(Spacer(1, 6 * mm))
    flowables.append(_section_title("Grösste Zielpositionen"))
    flowables.append(make_concentration_table(data.top_positions, ctx.base_currency))
    if data.external_holdings:
        # K3 / N-915-06: nie still weggelassen; Wert aus demselben Bestand wie das IST.
        flowables.append(Spacer(1, 6 * mm))
        flowables.append(_section_title("Titel ausserhalb der Empfehlung"))
        flowables.append(_fallback(
            "Gehaltene Titel, die nicht in der Empfehlung stehen. Ihr Wert zählt zum "
            "IST-Bestand, ihr Ziel ist 0. Verkaufen oder halten ist ein Vorschlag; "
            "der Entscheid liegt beim Kunden."
        ))
        flowables.append(make_external_holdings_table(data.external_holdings, ctx.base_currency))
        if data.recommendation_zero_titles:
            # N-937-02: die Annahme "nicht erfasst = 0" bleibt sichtbar.
            flowables.append(Spacer(1, 3 * mm))
            flowables.append(_fallback(recommendation_zero_message(list(data.recommendation_zero_titles))))
    flowables.append(PageBreak())

    _start_page(
        flowables,
        ctx,
        data,
        advisory_label,
        "Kosten und Gebühren",
        "Einmalige und laufende Kosten werden getrennt ausgewiesen. Schätzwerte "
        "und unvollständige Daten bleiben als solche erkennbar.",
    )
    flowables.append(make_cost_table(data.cost_disclosure, ctx.base_currency))
    if data.warnings:
        flowables.append(Spacer(1, 5 * mm))
        flowables.append(_section_title("Annahmen und Datenqualität"))
        for warning in data.warnings[:6]:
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
        "Performancevergleich",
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
                performance.get("strategy_fee_bps"), performance.get("fee_basis")) + ")",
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
    flowables.append(_section_title("Methodik und rechtlicher Hinweis"))
    flowables.append(Paragraph(
        '<font name="{}" size="8.5" color="#475569">'
        'Der Depot-Check analysiert ausschliesslich das empfohlene Zielportfolio. '
        'Der Abgleich mit Bank- oder Drittdepotunterlagen erfolgt ausserhalb '
        'dieses Dokuments durch den Berater. Expositionswerte können auf '
        'Produkt- und Referenzdaten beruhen; fehlende Daten werden nicht als '
        'Nullwerte interpretiert.</font>'.format(FONT_DEFAULT),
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
    return flowables


WITHOUT_HOLDINGS_LABEL = "ohne IST-Bestand (kein Depot erfasst)"
# KN4-B / E2E4-04: Depot als Vermoegensposition erfasst, aber kein Bestand je Titel.
HOLDINGS_NOT_PER_TITLE_LABEL = "ohne IST-Bestand (Bestände je Titel der Empfehlung nicht erfasst)"


def _without_holdings_label(data) -> str:
    """Nie "kein Depot erfasst", wenn ein Depot als Vermoegensposition existiert."""
    return HOLDINGS_NOT_PER_TITLE_LABEL if getattr(data, "depot_position_recorded", False) else WITHOUT_HOLDINGS_LABEL


def _snapshot_identity_line(data: DepotCheckData) -> str:
    """DEPOT-E2E-SNAPSHOT-001: Identitätsnachweis des gespeicherten Bestands.

    KN6 / N-917R5-02: im Kunden-PDF als Bestandsstichtag und Prüfsumme (die
    ersten 8 Zeichen des Snapshot-Hashes), ohne interne Kennungen (UUIDs).
    Die vollständigen Kennungen (Snapshot, Depot-Check, Hash) bleiben im
    gespeicherten Depot-Check, im JSON und im Audit-Log; die Prüfsumme bindet
    das PDF eindeutig an den gespeicherten Bestand."""
    try:
        stichtag = date.fromisoformat(str(data.as_of)).strftime("%d.%m.%Y")
    except ValueError:
        stichtag = str(data.as_of or "-")
    checksum = str(data.snapshot_hash or "")[:8] or "-"
    return f"Datenstand: Bestandsstichtag {stichtag}, Prüfsumme {checksum}."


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
    flowables.append(Paragraph(
        f'<font name="{FONT_BOLD}" size="18" color="#0f172a">{_esc(title)}</font>',
        make_paragraph_styles()["heading"],
    ))
    flowables.append(Paragraph(
        f'<font name="{FONT_DEFAULT}" size="9.5" color="#475569">{_esc(intro)}</font>',
        make_paragraph_styles()["body"],
    ))
    flowables.append(Spacer(1, 4 * mm))


def _section_title(text: str):
    return Paragraph(
        f'<font name="{FONT_BOLD}" color="#475569" size="9">{_esc(text).upper()}</font>',
        make_paragraph_styles()["section_title"],
    )


def _performance_notices(ctx, performance: dict) -> list[dict]:
    """H-306: Pflichthinweise des Performancevergleichs (wie Backtest-PDF)."""
    return backtest_notices(
        currency=ctx.base_currency,
        resolution_used=performance.get("resolution_used") or "annual",
        strategy_fee_bps=performance.get("strategy_fee_bps"),
        fee_basis=performance.get("fee_basis"),
        benchmark_fee_bps=performance.get("benchmark_fee_bps"),
        benchmark_present=bool(performance.get("benchmark_wealth_path_rappen")
                               or performance.get("benchmark_metrics")),
        fee_components=performance.get("fee_components") or (),
        fee_source=performance.get("fee_source"),
        return_currency=performance.get("return_currency"),
        converted_currencies=performance.get("converted_currencies") or (),
        return_basis_series=performance.get("return_basis_series"),
        data_source_series=performance.get("data_source_series"),
    )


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
    from services.pdf.styles import asset_class_label

    return (
        f"Die Zielstruktur ist auf das Risikoprofil {profile or 'nicht dokumentiert'} "
        f"ausgerichtet. Den grössten Anteil bildet {asset_class_label(lead[0])} "
        f"mit {format_bps_as_pct(lead[1], decimals=1)}. Insgesamt werden {len(active)} "
        "Hauptanlageklassen kombiniert. Die Bandbreiten definieren den "
        "strategischen Handlungsrahmen und sind keine kurzfristigen Handelssignale."
    )


def _format_amount(rappen: int, currency: str) -> str:
    return format_amount_minor(int(rappen or 0), currency or "CHF")
