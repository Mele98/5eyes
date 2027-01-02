"""Sprint 11: Anlagestrategie-PDF — Replikat der Frontend-Vorlage
buildAnlagestrategieDocHtml. A4 Landscape, 8 Sektionen, FIDLEG-Footer.

Spec: docs/planning/2026-05-17-sprint-11-pdf-replikation.md
"""
from __future__ import annotations

from reportlab.lib.units import mm
from reportlab.platypus import CondPageBreak, KeepTogether, PageBreak, Paragraph, Spacer, Table, TableStyle

from services.pdf.base import AnlagestrategieData, PDFContext
from services.pdf.provisional_notice import make_provisional_notice_flowables
from services.pdf.styles import FONT_BOLD, FONT_DEFAULT, PAGE_SIZE, FitOrFlow, asset_class_label  # FitOrFlow: PK-09 (#1167)
from services.pdf.components.band_deviation import make_band_deviation_section
from services.pdf.components.cover import make_cover_page, make_section_cover
from services.pdf.components.effektives_portfolio import make_effektives_portfolio_section
from services.pdf.components.eignungspruefung import make_eignungspruefung_section
from services.pdf.components.goal_achievability import (
    make_goal_achievability_table,
    make_plan_solvency_line,
    make_limiting_factor_line,
)
from services.pdf.components.header import _esc, make_banner_header
from services.pdf.components.produkte import make_produkte_section
from services.pdf.components.risiko_metriken import make_forecast_fee_scope_note, make_risiko_metriken_section
from services.pdf.components.risikoprofil_box import make_risikoprofil_box
from services.pdf.components.sollist_vergleich import (
    make_sollist_goal_comparison_table,
    make_sollist_kennzahlen_table,
    make_sollist_section_title,
)
from services.pdf.components.saa_bar_table import make_saa_bar_table
from core.presentation_rounding import format_amount_minor, format_bps_as_pct
from core.customer_terms import CASHFLOW_OUTFLOWS_TITLE, LONGEVITY_TITLE, longevity_horizon_lines, mandate_role_texts
from services.pdf.components.saa_donut import (
    make_saa_donut_with_legend,
    make_two_donuts_comparison,
)
from services.pdf.components.cashflows_ziele import (
    make_cashflow_events_section,
    make_cashflows_section,
    make_ziele_overview_section,
)
from services.pdf.components.vermoegensuebersicht import make_vermoegensuebersicht_section
from services.pdf.components.text_sections import (
    make_anlageuniversum_section,
    make_disclaimer_section,
    make_investitionsansatz_section,
    make_kennzahlen_erlaeuterungen_section,
    make_zusammenfassung_section,
)
from services.pdf.components.unterschrift import append_signature_block, make_signature_block
from services.pdf.components.ziele_table import make_goal_shortfall_section, make_ziele_section

#: PK-09: Mindestplatz fuer den Beginn eines fliessenden Textabschnitts
#: (Titel + zwei Absaetze), sonst beginnt er auf der naechsten Seite.
TEXT_SECTION_MIN_START = 45 * mm


def _mandate_type(ctx, data):
    """pk69i (A1182f P2-A): Mandatstyp fuer die Rollenbegriffe."""
    return ctx.mandate_type or getattr(data, "mandate_type", None)


def _investitionsansatz_section(ctx, data) -> list:
    """Investitionsansatz des Laufs: Kostenbasis wie der Glossar (H-327 P1-2),
    Herleitung wie gespeichert (H-327 P1-1), Herkunft der Gebuehren,
    Risikomass und Mandatstyp (H-331)."""
    return make_investitionsansatz_section(
        ctx.base_currency,
        mandate_type=ctx.mandate_type or getattr(data, "mandate_type", None),
        cost_basis_status=getattr(data, "forecast_cost_status", None),
        fee_origin=getattr(data, "forecast_fee_origin", None),
        optimization_state=getattr(data, "optimization_state", None),
        objective_label=getattr(data, "optimization_objective_label", None),
        objective_mode=getattr(data, "optimization_objective_mode", None),
        contract_concluded=getattr(ctx, "contract_concluded", False),  # pk69d
        strategy_agreed=bool(getattr(ctx, "strategy_wording_agreed", False)),  # pk69e
    )


def _has_risk_metrics(data) -> bool:
    """N-873-04: gleiche Regel wie ``make_risiko_metriken_section`` -- die
    CMA-Felder sind int (0 = nicht berechnet), die MC-Kennzahlen None, wenn
    sie fehlen; eine gerechnete 0 ist ein Wert."""
    return bool(data.cma_expected_return_bps or data.cma_expected_vol_bps) or any(
        value is not None for value in (data.median_cagr_bps, data.max_drawdown_bps, data.var_95_bps)
    )


def build_anlagestrategie_flowables(
    ctx: PDFContext, data: AnlagestrategieData
) -> list:
    """Anlagestrategie-PDF mit logischer Beratungs-Reihenfolge.

    Sprint 14 Phase 3 Restrukturierung:
      1. Cover (Persoenliches)
      2. TEIL A — IHRE PERSOENLICHE AUSGANGSLAGE
         - Vermoegensuebersicht
         - Kapitalzufluesse + Ziele
         - Eignungspruefung
         - Risikoprofil
      3. TEIL B — IHRE PERSOENLICHE ANLAGESTRATEGIE
         - Soll-Allokation + 2-Donut-Vergleich
         - Produkte (ISIN-Tabelle gruppiert)
         - Risiko-Metriken
         - Zielerreichung
      4. TEIL C — METHODIK
         - Investitionsansatz
         - Anlageuniversum
      5. TEIL D — BESTAETIGUNG
         - Zusammenfassung + Unterschrift
      6. ANHANG
         - Erlaeuterungen zu den Kennzahlen
         - Disclaimer
    """
    flowables: list = []
    from services.pdf.styles import make_paragraph_styles
    styles = make_paragraph_styles()

    advisory_label = None
    if data.advisory_wealth_rappen:
        advisory_label = _format_amount(data.advisory_wealth_rappen, ctx.base_currency)

    return _build_anlagestrategie_flowables_template_order(
        ctx, data, styles, advisory_label
    )

    # ============================================================
    # 1. COVER
    # ============================================================
    flowables.extend(make_cover_page(
        ctx,
        client_address_lines=list(getattr(data, "client_address_lines", []) or []),
        client_phone=getattr(data, "client_phone", None),
    ))
    flowables.append(PageBreak())

    # ============================================================
    # TEIL A — IHRE PERSOENLICHE AUSGANGSLAGE
    # ============================================================
    flowables.extend(make_section_cover("Ihre persönliche Ausgangslage"))
    flowables.append(PageBreak())

    # A.1 Vermoegensuebersicht
    flowables.extend(make_banner_header(
        ctx, mandate_number=data.mandate_number,
        advisory_wealth_label=advisory_label,
    ))
    if data.advisory_positions or data.other_wealth_positions:
        flowables.extend(make_vermoegensuebersicht_section(
            data.advisory_positions, data.other_wealth_positions,
            base_currency=ctx.base_currency, mandate_type=_mandate_type(ctx, data),
        ))
    else:
        flowables.append(_section_title_with_fallback(
            "Vermögensübersicht",
            "Noch keine Vermögenspositionen erfasst.",  # pk69e (A1182b P2-6): ohne Anweisung
            styles,
        ))
    flowables.append(PageBreak())

    # A.2 Kapitalzufluesse + Ziele
    flowables.extend(make_banner_header(
        ctx, mandate_number=data.mandate_number,
        advisory_wealth_label=advisory_label,
    ))
    if data.cashflow_events:
        flowables.extend(make_cashflows_section(
            data.cashflow_events, base_currency=ctx.base_currency,
        ))
        flowables.append(Spacer(1, 4 * mm))
    outflows = list(getattr(data, "cashflow_outflows", None) or [])  # pk69e (A1182b P2-5)
    if outflows:
        flowables.extend(make_cashflow_events_section(
            outflows, base_currency=ctx.base_currency, title=CASHFLOW_OUTFLOWS_TITLE,
        ))
        flowables.append(Spacer(1, 4 * mm))
    if data.goals_list:
        flowables.extend(make_ziele_overview_section(
            data.goals_list, base_currency=ctx.base_currency,
        ))
    if not (data.cashflow_events or outflows or data.goals_list):
        flowables.append(_section_title_with_fallback(
            "Kapitalzuflüsse & Ziele",
            "Noch keine Cashflow-Ereignisse oder Anlageziele erfasst.",
            styles,
        ))
    flowables.append(PageBreak())

    # A.3 Eignungspruefung
    flowables.extend(make_banner_header(
        ctx, mandate_number=data.mandate_number,
        advisory_wealth_label=advisory_label,
    ))
    if data.risk_answers or data.knowledge_services or data.knowledge_instruments:
        flowables.extend(make_eignungspruefung_section(
            answers=data.risk_answers,
            services_knowledge=data.knowledge_services,
            instruments_knowledge=data.knowledge_instruments,
        ))
    else:
        flowables.append(_section_title_with_fallback(
            "Eignungsprüfung",
            "Noch keine Eignungsprüfung erfasst.",  # pk69e (A1182b P2-6): ohne Anweisung
            styles,
        ))
    flowables.append(PageBreak())

    # A.4 Risikoprofil-Box (eigene Seite wie Referenzvorlage)
    flowables.extend(make_banner_header(
        ctx, mandate_number=data.mandate_number,
        advisory_wealth_label=advisory_label,
    ))
    if data.risk_score_x10 is not None or data.risk_profile_label or data.risk_is_overridden:
        flowables.extend(make_risikoprofil_box(
            score_x10=data.risk_score_x10,
            profile_label=data.risk_profile_label,
            horizon_years=data.investment_horizon_years or data.horizon_years,
            mandate_type=data.mandate_type,
            is_overridden=data.risk_is_overridden,
            override_reason=data.risk_override_reason,
        ))
    else:
        flowables.append(_section_title_with_fallback(
            "Risikoprofil",
            "Noch kein Risikoprofil gespeichert.",
            styles,
        ))
    flowables.append(PageBreak())

    # A.5 Anlagepraeferenzen
    flowables.extend(make_banner_header(
        ctx, mandate_number=data.mandate_number,
        advisory_wealth_label=advisory_label,
    ))
    flowables.extend(_make_preferences_section(data.allocation_preferences, styles, products=data.products))
    flowables.append(PageBreak())

    # ============================================================
    # TEIL B — IHRE PERSOENLICHE ANLAGESTRATEGIE
    # ============================================================
    flowables.extend(make_section_cover("Ihre persönliche Anlagestrategie"))
    flowables.append(PageBreak())

    # B.1 Soll-Allokation Bar-Tabelle + 2-Donut-Vergleich
    flowables.extend(make_banner_header(
        ctx, mandate_number=data.mandate_number,
        advisory_wealth_label=advisory_label,
    ))
    if data.target_allocation_bps and sum(data.target_allocation_bps.values()) > 0:
        flowables.extend(make_saa_bar_table(
            data.target_allocation_bps,
            bucket_bands_bps=data.bucket_bands_bps,
            bucket_amounts_rappen=data.bucket_amounts_rappen,
            base_currency=ctx.base_currency,
            advisory_wealth_rappen=data.advisory_wealth_rappen,
            show_bands=_has_band_overrides(data.allocation_preferences),
            external_reserve_rappen=data.external_reserve_rappen,
            basis_note=getattr(data, "strategy_basis_note", None),
            mandate_type=_mandate_type(ctx, data),
        ))
        flowables.append(PageBreak())
        flowables.extend(make_banner_header(
            ctx, mandate_number=data.mandate_number,
            advisory_wealth_label=advisory_label,
        ))
        from reportlab.platypus import KeepTogether
        title_para = Paragraph(
            f'<font color="#475569" size="9"><b>'
            f'VISUALISIERUNG NACH ANLAGE- UND SUB-ANLAGEKLASSE</b></font>',
            styles["section_title"],
        )
        has_current = (
            data.current_allocation_bps
            and sum(int(v or 0) for v in data.current_allocation_bps.values()) > 0
        )
        if has_current:
            two_donuts = make_two_donuts_comparison(
                data.current_allocation_bps,
                data.target_allocation_bps,
                current_products=data.advisory_positions,
                target_products=_saa_sub_products(data),
                diameter_mm=42.0,
            )
            flowables.append(KeepTogether([title_para, *two_donuts]))
        else:
            donut_widget = make_saa_donut_with_legend(
                data.target_allocation_bps, products=_saa_sub_products(data),
                diameter_mm=48.0,
            )
            flowables.append(KeepTogether([title_para, donut_widget]))
    else:
        flowables.append(_section_title_with_fallback(
            "Soll-Allokation & Toleranzbänder",
            "Noch keine Soll-Allokation berechnet.",
            styles,
        ))
    flowables.append(PageBreak())

    # B.2 Produkte (ISIN-Tabelle gruppiert mit Subtotalen)
    flowables.extend(make_banner_header(
        ctx, mandate_number=data.mandate_number,
        advisory_wealth_label=advisory_label,
    ))
    flowables.extend(make_produkte_section(
        data.products, base_currency=ctx.base_currency,
    ))
    flowables.append(PageBreak())

    # B.3 Risiko-Metriken + Zielerreichung
    flowables.extend(make_banner_header(
        ctx, mandate_number=data.mandate_number,
        advisory_wealth_label=advisory_label,
    ))
    has_metrics = _has_risk_metrics(data)
    if has_metrics:
        flowables.extend(make_risiko_metriken_section(
            expected_return_bps=data.cma_expected_return_bps,
            median_cagr_bps=data.median_cagr_bps,
            volatility_bps=data.cma_expected_vol_bps,
            max_drawdown_bps=data.max_drawdown_bps,
            var_95_bps=data.var_95_bps,
        ))
    else:
        flowables.append(_section_title_with_fallback(
            "Risikoindikatoren",
            "Noch keine Monte-Carlo-Simulation. Wird mit 'Anlagestrategie "
            "berechnen' generiert.",
            styles,
        ))
    flowables.append(PageBreak())

    flowables.extend(make_banner_header(
        ctx, mandate_number=data.mandate_number,
        advisory_wealth_label=advisory_label,
    ))
    if data.goal_analysis:
        flowables.extend(make_ziele_section(
            data.goal_analysis, base_currency=ctx.base_currency,
        ))
    elif getattr(data, "goal_shortfall", None):
        # R-00d (H-307 Q4): gespeicherter Fehlbetrag je Ziel.
        flowables.extend(make_goal_shortfall_section(data.goal_shortfall))
    else:
        flowables.append(_section_title_with_fallback(
            "Zielerreichung",
            "Noch keine Zielerreichungsanalyse gespeichert. Wird mit "
            "'Anlagestrategie berechnen' generiert.",
            styles,
        ))
    flowables.append(PageBreak())

    # ============================================================
    # TEIL C — METHODIK
    # ============================================================
    flowables.extend(_investitionsansatz_section(ctx, data))
    flowables.append(PageBreak())

    flowables.extend(make_anlageuniversum_section(ctx.base_currency))
    flowables.append(PageBreak())

    # ============================================================
    # TEIL D — BESTAETIGUNG
    # ============================================================
    flowables.extend(make_zusammenfassung_section(
        ctx.mandate_type or data.mandate_type, contract_concluded=ctx.contract_concluded,
        strategy_agreed=bool(getattr(ctx, "strategy_wording_agreed", False))))
    flowables.append(PageBreak())
    append_signature_block(flowables, make_signature_block(ctx, document="strategie"))
    flowables.append(PageBreak())

    # ============================================================
    # ANHANG
    # ============================================================
    flowables.extend(make_kennzahlen_erlaeuterungen_section(
        getattr(data, "forecast_cost_status", None),  # H-310c
        tail_state=getattr(data, "tail_distribution_state", None),  # H-311 WM-01
        fee_origin=getattr(data, "forecast_fee_origin", None),  # H-335 F3
    ))
    flowables.append(PageBreak())

    flowables.extend(make_disclaimer_section(
        ctx.mandate_type or data.mandate_type, ctx.jurisdiction,
        contract_concluded=ctx.contract_concluded,  # pk69c
        strategy_agreed=bool(getattr(ctx, "strategy_wording_agreed", False)),  # pk69e
    ))

    return flowables


def _build_anlagestrategie_flowables_template_order(
    ctx: PDFContext,
    data: AnlagestrategieData,
    styles,
    advisory_label: str | None,
) -> list:
    """Builds the 19-page order of the provided reference scan."""
    flowables: list = []

    def header(document_title: str):
        flowables.extend(make_banner_header(
            ctx,
            mandate_number=data.mandate_number,
            advisory_wealth_label=advisory_label,
            document_title=document_title,
        ))

    def empty_section(title: str, text: str):
        flowables.append(_section_title_with_fallback(title, text, styles))

    # 1 Cover
    flowables.extend(make_cover_page(
        ctx,
        client_address_lines=list(getattr(data, "client_address_lines", []) or []),
        client_phone=getattr(data, "client_phone", None),
    ))
    # WP-B (2026-08-01): Provisorik-Banner direkt unter dem Cover-Block,
    # noch vor dem PageBreak. Fuer CH ist ctx.provisional_notice IMMER
    # None -> No-Op, byte-identisches Cover (Constraint 1).
    flowables.extend(make_provisional_notice_flowables(
        ctx.provisional_notice, table_width=PAGE_SIZE[0] - 24 * mm,
    ))
    flowables.append(PageBreak())

    # 2 Eignungspruefung
    header("Eignungsprüfung")
    flowables.extend(make_eignungspruefung_section(
        answers=data.risk_answers,
        services_knowledge=data.knowledge_services,
        instruments_knowledge=data.knowledge_instruments,
    ))
    flowables.append(PageBreak())

    # 3 Risikoprofil
    header("Risikoprofil")
    if data.risk_score_x10 is not None or data.risk_profile_label or data.risk_is_overridden:
        flowables.extend(make_risikoprofil_box(
            score_x10=data.risk_score_x10,
            profile_label=data.risk_profile_label,
            horizon_years=data.investment_horizon_years or data.horizon_years,
            mandate_type=data.mandate_type,
            is_overridden=data.risk_is_overridden,
            override_reason=data.risk_override_reason,
        ))
    else:
        empty_section("Risikoprofil", "Noch kein Risikoprofil gespeichert.")
    flowables.append(PageBreak())

    # 4 Anlagepraeferenzen
    header("Anlagepräferenzen")
    flowables.extend(_make_preferences_section(data.allocation_preferences, styles, products=data.products))
    flowables.append(PageBreak())

    # 5 Vermoegensstruktur: Asset-Allokation zuerst (gross nach klein)
    header("Vermögensstruktur")
    if data.target_allocation_bps and sum(data.target_allocation_bps.values()) > 0:
        flowables.extend(make_saa_bar_table(
            data.target_allocation_bps,
            bucket_bands_bps=data.bucket_bands_bps,
            bucket_amounts_rappen=data.bucket_amounts_rappen,
            base_currency=ctx.base_currency,
            advisory_wealth_rappen=data.advisory_wealth_rappen,
            show_bands=_has_band_overrides(data.allocation_preferences),
            external_reserve_rappen=data.external_reserve_rappen,
            basis_note=getattr(data, "strategy_basis_note", None),
            mandate_type=_mandate_type(ctx, data),
        ))
    else:
        empty_section("Vermögensstruktur", "Noch keine Soll-Allokation berechnet.")
    # BAND-DEVIATION-REASON-REQUIRED-001: Abweichung vom Eignungsrahmen des
    # Risikoprofils + dokumentierte Begruendung direkt bei den Bandbreiten.
    flowables.extend(make_band_deviation_section(
        data.band_house_deviations,
        profile_label=data.band_house_profile,
        reason=data.band_deviation_reason,
        agreed=bool(getattr(ctx, "strategy_wording_agreed", False)),  # pk69e (A1182b P2-4)
        target_allocation_bps=getattr(data, "target_allocation_bps", None),  # pk69i P2-B
    ))
    flowables.append(PageBreak())

    # 6 Vermoegensstruktur: Subanlageklassen und IST/SOLL-Visualisierung
    header("Vermögensstruktur")
    if data.target_allocation_bps and sum(data.target_allocation_bps.values()) > 0:
        from reportlab.platypus import KeepTogether
        title_para = Paragraph(
            '<font color="#475569" size="9"><b>SUBANLAGEKLASSEN - AUSGANGSLAGE UND EMPFEHLUNG</b></font>',
            styles["section_title"],
        )
        has_current = (
            data.current_allocation_bps
            and sum(int(v or 0) for v in data.current_allocation_bps.values()) > 0
        )
        if has_current:
            donuts = make_two_donuts_comparison(
                data.current_allocation_bps,
                data.target_allocation_bps,
                current_products=data.advisory_positions,
                target_products=_saa_sub_products(data),
                diameter_mm=42.0,
            )
            flowables.append(KeepTogether([title_para, *donuts]))
        else:
            flowables.append(KeepTogether([
                title_para,
                make_saa_donut_with_legend(
                    data.target_allocation_bps,
                    products=_saa_sub_products(data),
                    diameter_mm=48.0,
                ),
            ]))
    else:
        empty_section("Vermögensstruktur", "Noch keine Soll-Allokation berechnet.")
    flowables.append(PageBreak())

    # 7-9 Investitionsansatz, Anlageuniversum, Zusammenfassung + Unterschrift.
    # PK-09: reine Textabschnitte fliessen nacheinander (vorher je eine
    # Seite zu einem Viertel gefuellt); ein Abschnitt beginnt nur dann auf
    # einer neuen Seite, wenn Titel und erste Absaetze nicht mehr passen.
    flowables.extend(_investitionsansatz_section(ctx, data))
    flowables.append(Spacer(1, 6 * mm))
    flowables.append(CondPageBreak(TEXT_SECTION_MIN_START))
    flowables.extend(make_anlageuniversum_section(ctx.base_currency))
    flowables.append(Spacer(1, 6 * mm))
    flowables.append(KeepTogether([
        *make_zusammenfassung_section(
        ctx.mandate_type or data.mandate_type, contract_concluded=ctx.contract_concluded,
        strategy_agreed=bool(getattr(ctx, "strategy_wording_agreed", False))),
        Spacer(1, 6 * mm),
        *make_signature_block(ctx, document="strategie"),
    ]))
    flowables.append(PageBreak())

    # 10 (PK-09): das Trennblatt «Ihre persönliche Ausgangslage» ohne Inhalt entfaellt.

    # 11 Vermoegensuebersicht
    header("Vermögensübersicht")
    if data.advisory_positions or data.other_wealth_positions:
        # PK-09: «Anderes Vermögen» auf derselben Seite, wenn es (leicht
        # verkleinert) passt -- FitOrFlow wie im Depotcheck (#1167).
        flowables.append(FitOrFlow(make_vermoegensuebersicht_section(
            data.advisory_positions,
            data.other_wealth_positions,
            base_currency=ctx.base_currency, mandate_type=_mandate_type(ctx, data),
        )))
    else:
        empty_section(
            "Vermögensübersicht",
            "Noch keine Vermögenspositionen erfasst.",
        )
    # 12 Kapitalzufluesse + Ziele -- pk69e (A1182b P2-5): auf derselben Seite wie
    # die Vermoegensuebersicht, wenn Platz ist (vorher zwei halbleere Seiten);
    # sonst beginnt der Teil oben auf der naechsten Seite.
    flowables.append(Spacer(1, 6 * mm))
    flowables.append(CondPageBreak(45 * mm))
    if data.cashflow_events:
        flowables.extend(make_cashflows_section(
            data.cashflow_events,
            base_currency=ctx.base_currency,
        ))
        flowables.append(Spacer(1, 4 * mm))
    outflows = list(getattr(data, "cashflow_outflows", None) or [])  # pk69e (A1182b P2-5)
    if outflows:
        flowables.extend(make_cashflow_events_section(
            outflows, base_currency=ctx.base_currency, title=CASHFLOW_OUTFLOWS_TITLE,
        ))
        flowables.append(Spacer(1, 4 * mm))
    if data.goals_list:
        flowables.extend(make_ziele_overview_section(
            data.goals_list,
            base_currency=ctx.base_currency,
        ))
    if not (data.cashflow_events or outflows or data.goals_list):
        empty_section("Kapitalzuflüsse & Ziele", "Noch keine Cashflow-Ereignisse oder Anlageziele erfasst.")
    flowables.append(PageBreak())

    # 13 Gesamtvermoegen: Asset-Allokation zuerst (gross nach klein)
    header("Vermögensstruktur")
    if data.target_allocation_bps and sum(data.target_allocation_bps.values()) > 0:
        flowables.extend(make_saa_bar_table(
            data.target_allocation_bps,
            bucket_bands_bps=data.bucket_bands_bps,
            bucket_amounts_rappen=data.bucket_amounts_rappen,
            base_currency=ctx.base_currency,
            advisory_wealth_rappen=data.advisory_wealth_rappen,
            show_bands=_has_band_overrides(data.allocation_preferences),
            external_reserve_rappen=data.external_reserve_rappen,
            basis_note=getattr(data, "strategy_basis_note", None),
            mandate_type=_mandate_type(ctx, data),
        ))
    else:
        empty_section("Vermögensstruktur Gesamtvermögen", "Noch keine Soll-Allokation berechnet.")
    flowables.append(PageBreak())

    # 14 Gesamtvermoegen: Subanlageklassen und IST/SOLL-Visualisierung
    header("Vermögensstruktur")
    if data.target_allocation_bps and sum(data.target_allocation_bps.values()) > 0:
        from reportlab.platypus import KeepTogether
        title_para = Paragraph(
            '<font color="#475569" size="9"><b>SUBANLAGEKLASSEN - GESAMTVERMÖGEN</b></font>',
            styles["section_title"],
        )
        if data.current_allocation_bps and sum(int(v or 0) for v in data.current_allocation_bps.values()) > 0:
            total_donuts = make_two_donuts_comparison(
                data.current_allocation_bps,
                data.target_allocation_bps,
                current_products=data.advisory_positions + data.other_wealth_positions,
                target_products=_saa_sub_products(data),
                diameter_mm=42.0,
            )
            flowables.append(KeepTogether([title_para, *total_donuts]))
        else:
            flowables.append(KeepTogether([
                title_para,
                make_saa_donut_with_legend(
                    data.target_allocation_bps,
                    products=_saa_sub_products(data),
                    diameter_mm=48.0,
                ),
            ]))
    else:
        empty_section("Vermögensstruktur Gesamtvermögen", "Noch keine Soll-Allokation berechnet.")
    flowables.append(PageBreak())

    # 15 Empfehlung
    header("Unsere Empfehlung")
    has_metrics = _has_risk_metrics(data)
    if has_metrics:
        flowables.extend(make_risiko_metriken_section(
            expected_return_bps=data.cma_expected_return_bps,
            median_cagr_bps=data.median_cagr_bps,
            volatility_bps=data.cma_expected_vol_bps,
            max_drawdown_bps=data.max_drawdown_bps,
            var_95_bps=data.var_95_bps,
            depletion_note=getattr(data, "target_depletion_note", None),
        ))
    else:
        empty_section("Risikoindikatoren", "Noch keine Monte-Carlo-Simulation gespeichert.")

    # Roadmap #57/#58 (Standpunkt 2026-08-07): SOLL/IST-Vergleich direkt nach
    # den SOLL-Risiko-Metriken -- dieselbe Sektion, die der Berater im
    # Bildschirm-Popup als Kennzahlen-Tabelle sieht (Roadmap #35/#37). Werte
    # kommen aus demselben engine_payload["monte_carlo"], das oben schon fuer
    # die SOLL-Metriken geladen wird (siehe routers/pdf_reports.py).
    # pk69c (Pruefer A1189b N8): der Hinweis «Vergleich nicht gleichwertig …»
    # gehoert zum SOLL/IST-Vergleich und steht direkt unter dessen Tabelle (im
    # selben Hinweisabsatz), nie allein auf einer Folgeseite.
    comparison_label = getattr(data, "forecast_comparison_label", None)
    comparison_note_placed = False
    sollist_kennzahlen = make_sollist_kennzahlen_table(
        target_median_end_rappen=data.target_median_end_rappen,
        target_p90_end_rappen=data.target_p90_end_rappen,
        target_p10_end_rappen=data.target_p10_end_rappen,
        current_median_end_rappen=data.current_median_end_rappen,
        current_p90_end_rappen=data.current_p90_end_rappen,
        current_p10_end_rappen=data.current_p10_end_rappen,
        target_cagr_bps=data.median_cagr_bps,
        current_cagr_bps=data.current_annualized_return_p50_bps,
        target_volatility_1y_bps=data.target_volatility_1y_bps,
        current_volatility_1y_bps=data.current_volatility_1y_bps,
        risk_free_bps=data.risk_free_bps,
        risk_free_source=getattr(data, "risk_free_source", None),
        risk_free_missing_reason=getattr(data, "risk_free_missing_reason", None),
        currency=ctx.base_currency,
        end_year_label=getattr(data, "projection_end_year_label", None),
        target_depletion_note=getattr(data, "target_depletion_note", None),
        current_depletion_note=getattr(data, "current_depletion_note", None),
        comparison_note=comparison_label,
    )
    if sollist_kennzahlen:
        comparison_note_placed = bool(comparison_label)
        flowables.append(Spacer(1, 6 * mm))
        # pk69c: Titel, Tabelle und Hinweise als Seiteneinheit (leicht
        # verkleinert, wenn sie knapp nicht passt; sonst zusammen auf die Folgeseite).
        flowables.append(FitOrFlow([KeepTogether([make_sollist_section_title(), *sollist_kennzahlen])]))
    flowables.extend(_longevity_section(getattr(data, "longevity", None), styles,  # W4-4
                                        horizon_sentence=getattr(data, "horizon_sentence", None)))

    flowables.append(Spacer(1, 4 * mm))
    if data.goal_analysis:
        flowables.extend(make_ziele_section(
            data.goal_analysis,
            base_currency=ctx.base_currency,
        ))
        sollist_goals = make_sollist_goal_comparison_table(
            data.goal_analysis, data.current_goal_analysis,
        )
        if sollist_goals:
            flowables.append(Spacer(1, 6 * mm))
            unit = [make_sollist_section_title(), *sollist_goals]
            if comparison_label and not comparison_note_placed:
                # pk69c: ohne Kennzahlentabelle haengt der Hinweis untrennbar am Zielvergleich.
                unit[-1] = KeepTogether([unit[-1], Spacer(1, 2 * mm),
                                         make_forecast_fee_scope_note(comparison_label)])
                comparison_note_placed = True
            flowables.append(FitOrFlow(unit))
    elif getattr(data, "goal_shortfall", None):
        # R-00d (H-307 Q4): gespeicherter Fehlbetrag je Ziel (Snapshot der
        # Soll-Allokation, dieselbe Quelle wie App und Beratungsbericht).
        flowables.extend(make_goal_shortfall_section(data.goal_shortfall))
    else:
        flowables.append(_goal_analysis_unavailable_section(styles))
    flowables.extend(_make_strategy_reasoning_section(data, styles))
    if (
        has_metrics or sollist_kennzahlen or data.goal_analysis
        or getattr(data, "goal_achievability", None) or getattr(data, "goal_shortfall", None)
    ):
        # H-291 §4 (Codex): "Eine Prognose ohne Gebuehren darf nicht als
        # Nettoergebnis erscheinen." Kostenbasis von Simulation und
        # Erfolgswahrscheinlichkeit offen ausweisen; Zahlen unveraendert.
        notes = [Spacer(1, 3 * mm), make_forecast_fee_scope_note(getattr(data, "forecast_cost_note", None))]
        if comparison_label and not comparison_note_placed:  # H-316: Vergleich IST gegen SOLL
            notes.append(make_forecast_fee_scope_note(comparison_label))
        # pk69c: die Hinweise stehen als Einheit; das Glossar fliesst direkt an.
        flowables.append(KeepTogether(notes))
    # PK-09: das Glossar fliesst an die Empfehlung an (keine halbleere Seite).
    flowables.append(Spacer(1, 6 * mm))
    flowables.append(CondPageBreak(TEXT_SECTION_MIN_START))

    # 16-17 Kennzahlen
    flowables.extend(make_kennzahlen_erlaeuterungen_section(
        getattr(data, "forecast_cost_status", None),  # H-310c
        tail_state=getattr(data, "tail_distribution_state", None),  # H-311 WM-01
        fee_origin=getattr(data, "forecast_fee_origin", None),  # H-335 F3
    ))
    # PK-09: zweiter Erlaeuterungsteil fliesst direkt an (keine Fuellseite).
    flowables.append(Spacer(1, 4 * mm))
    flowables.extend(_make_kennzahlen_hinweise_section(styles, _mandate_type(ctx, data)))
    flowables.append(PageBreak())

    # 18 Fondsuebersicht -- PK-09: als Seiteneinheit (FitOrFlow), damit nicht
    # nur die letzte Gruppe (Kopf von der Zeile getrennt) auf eine Folgeseite faellt.
    flowables.append(FitOrFlow(make_produkte_section(
        data.products,
        base_currency=ctx.base_currency,
    )))
    flowables.append(PageBreak())

    # 19 Disclaimer
    flowables.extend(make_disclaimer_section(
        ctx.mandate_type or data.mandate_type, ctx.jurisdiction,
        contract_concluded=ctx.contract_concluded,  # pk69c
        strategy_agreed=bool(getattr(ctx, "strategy_wording_agreed", False)),  # pk69e
    ))

    return flowables


def _make_strategy_reasoning_section(data: AnlagestrategieData, styles) -> list:
    """Stage 7: stochastic limiting factor + goal achievability.

    The block is intentionally absent for the house_matrix default path, where
    neither field is persisted.
    """
    achievability = list(getattr(data, "goal_achievability", []) or [])
    limiting_factor = getattr(data, "limiting_factor", None)
    if not limiting_factor and not achievability:
        return []

    return [
        Spacer(1, 4 * mm),
        Paragraph("Strategie-Begründung", styles["heading"]),
        make_limiting_factor_line(limiting_factor),
        Spacer(1, 3 * mm),
        # GOAL-ACHIEVABILITY-ATTRIBUTION-001: Plan-Solvenz einmal, darunter
        # die Zielerreichung nach Prioritaet je Ziel.
        make_plan_solvency_line(achievability),
        Spacer(1, 2 * mm),
        make_goal_achievability_table(achievability),
    ]


def _make_preferences_section(preferences, styles, products=None) -> list:
    """Anlagepraeferenzen als ruhige, tabellarische Vorlagen-Seite."""
    from services.pdf.components.header import _esc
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

    prefs = preferences if isinstance(preferences, dict) else {}
    policy = prefs.get("policy") if isinstance(prefs.get("policy"), dict) else {}
    product = prefs.get("product") if isinstance(prefs.get("product"), dict) else {}
    geo = prefs.get("geo") if isinstance(prefs.get("geo"), dict) else {}
    asset_classes = prefs.get("assetClasses") if isinstance(prefs.get("assetClasses"), dict) else {}
    tilts = prefs.get("tilts") if isinstance(prefs.get("tilts"), dict) else {}
    bands = prefs.get("bands") if isinstance(prefs.get("bands"), dict) else {}

    # ESG-THEME-EXCLUSION-EFFECTIVE-001 / ESG-PREMIUM-CRITERIA-001: alle
    # ESG-Texte kommen aus denselben Konstanten/Funktionen, die die Engine
    # fuer den Produktfilter nutzt (portfolio_engine_payload.
    # _product_matches_constraints) -- Dokument == Engine.
    # CIO-Entscheid 2026-10-18: Kundendokument nennt nur das gepruefte
    # Kriterium (esg_policy_customer_label), keine Claim-Namen wie
    # "Impact Investing" oder "Net Zero"; Zeilentitel sachlich "ESG-Vorgabe".
    from services.portfolio_engine_payload import (
        ESG_POLICY_CRITERIA,
        ESG_POLICY_LIQUIDITY_EXEMPTION,
        THEME_DISPLAY_NAMES,
        THEME_TILT_ALLOW,
        effective_theme_screening,
        esg_policy_customer_label,
        theme_look_through_disclosure,
        theme_policy_deviations,
    )

    esg_labels = {
        "none": "Keine ESG-Präferenz",
        "negative_screening": (
            "Negativ-Screening (Themenprodukte der kontroversen Themen ausgeschlossen, "
            "sofern nicht abweichend festgelegt)"
        ),
    }
    esg_labels.update({
        key: f"{esg_policy_customer_label(key)}; {ESG_POLICY_LIQUIDITY_EXEMPTION}"
        for key in ESG_POLICY_CRITERIA
    })

    rows = [["Bereich", "Festgehaltene Präferenz"]]
    rows.extend([
        ["ESG-Vorgabe", _label(policy.get("esg"), esg_labels, "Standard / keine gesonderte Vorgabe")],
        ["Anlageuniversum", _label(policy.get("universe"), {
            "standard": "Standard",
            "extended": "Erweitert",
            "funds_only": "Nur Fonds/ETFs",
            "listed_only": "Nur kotierte Instrumente",
        }, "Standard")],
        ["Heimmarkt", _label(policy.get("homeBias"), {
            "none": "Kein Heimmarkt-Bias",
            "ch_focus": "Schweiz-Fokus bevorzugt",
            "europe_focus": "Europa-Fokus",
            "global": "Global neutral",
        }, "Schweiz-Fokus bevorzugt")],
        ["Währung", _label(policy.get("hedging"), {
            "none": "Keine FX-Vorgabe",
            "hedged": "FX-gehedgt bevorzugt",
            "chf_only": "Nur CHF-Instrumente",
            "risk_budget": "FX ausserhalb Risiko-Budget",
        }, "Keine FX-Vorgabe")],
        ["Aktien", str(asset_classes.get("equitiesGeo") or "Schweiz Fokus")],
        ["Obligationen", str(asset_classes.get("bondsDuration") or "Langfristig")],
        ["Immobilien", str(asset_classes.get("realestateMarket") or "Schweiz")],
        ["Alternative Anlagen", _alternatives_label(asset_classes)],
    ])

    restrictions = []
    restriction_labels = [
        ("noDerivatives", "Keine Derivate"),
        ("noLeverage", "Keine Hebelprodukte"),
        ("noStructured", "Keine strukturierten Produkte"),
        ("listedOnly", "Nur kotierte Titel"),
        ("fundsOnly", "Nur Fonds/ETFs"),
    ]
    for key, label in restriction_labels:
        if product.get(key):
            restrictions.append(label)
    geo_labels = [
        ("chFocus", "CH-Fokus"),
        ("noEm", "Kein Schwellenländer-Exposure"),
        ("hedgingRequired", "FX-Absicherung obligatorisch"),
        ("chfOnly", "Nur CHF-Instrumente"),
        ("noUsd", "Kein USD"),
    ]
    for key, label in geo_labels:
        if geo.get(key):
            restrictions.append(label)
    # ESG-THEME-EXCLUSION-EFFECTIVE-001 (Audit 2026-10-14): die Themen-Zeilen
    # kommen aus derselben Funktion, die die Engine fuer den harten
    # Produktfilter nutzt -- inkl. der via negative_screening wirksamen
    # Ausschluesse. "untergewichten" ist bewusst mit seiner tatsaechlichen
    # Umsetzung beschriftet (kein Themenbaustein, kein Ersatzeinsatz).
    theme_prefs = {"tilts": tilts, "policy": policy, "tiltReasons": prefs.get("tiltReasons")}
    screened_themes = effective_theme_screening(theme_prefs)
    deviations = theme_policy_deviations(theme_prefs)
    tilt_actions = {
        "exclude": "ausschliessen",
        "underweight": "untergewichten (kein Themenbaustein, nie als Ersatz)",
    }
    for key in THEME_DISPLAY_NAMES:
        mode = screened_themes.get(key) or tilts.get(key)
        if key in deviations:
            continue  # eigene Zeile "Abweichungen von der ESG-Vorgabe"
        if mode == "overweight":
            restrictions.append(f"{THEME_DISPLAY_NAMES[key]} übergewichten")
        elif mode == THEME_TILT_ALLOW:
            restrictions.append(f"{THEME_DISPLAY_NAMES[key]} bewusst zugelassen")
        elif mode in tilt_actions:
            restrictions.append(f"{THEME_DISPLAY_NAMES[key]} {tilt_actions[mode]}")
    rows.append(["Restriktionen", "; ".join(restrictions) if restrictions else "Keine aktiven Restriktionen"])
    # ESG-PREMIUM-CRITERIA-001 (Owner-Entscheid 2026-10-14): "bewusst
    # zulassen" (und Uebergewichten trotz Negativ-Screening) ist eine
    # dokumentierte Abweichung von der ESG-Policy -- mit Begruendung, damit
    # das Dokument nie einen Ausschluss behauptet, den die Engine bewusst
    # nicht umsetzt.
    if deviations:
        deviation_texts = []
        for key, item in deviations.items():
            action = "bewusst zugelassen" if item["mode"] == THEME_TILT_ALLOW else "übergewichtet"
            text_ = f"{THEME_DISPLAY_NAMES[key]} {action}"
            if item["reason"]:
                text_ += f" -- Begründung: {item['reason']}"
            else:
                text_ += " -- keine Begründung erfasst"
            deviation_texts.append(text_)
        # KN6 / N-917R5-02: Kundentext «ESG-Vorgabe» (wie die Zeile «ESG-Vorgabe») statt «ESG-Policy»; «Nachhaltig…» ist als ESG-Claim gesperrt (ESG_CUSTOMER_CLAIM_LABELS).
        rows.append(["Abweichungen von der ESG-Vorgabe", "; ".join(deviation_texts)])
    # ESG-SEED-PROVENANCE-001: keine positive ESG-Aussage auf unbelegten Seed-Werten.
    from services.esg_data_provenance import customer_esg_data_caveat

    esg_data_caveat = customer_esg_data_caveat(prefs, products)
    if esg_data_caveat:
        rows.append(["ESG-Datenstand", esg_data_caveat])

    band_labels = []
    for key, override in bands.items():
        if not isinstance(override, dict):
            continue
        parts = []
        # MANUAL-TARGET-PUBLICATION-001 (CERT-ALLOCATION-INTENT-001): dieser
        # Wert ist eine advisorseitige Praeferenz, die der konvergierte
        # Solver nur als weiche Zielgroesse (nicht als harte Vorgabe) sieht
        # -- er darf nie dasselbe Wort "Soll" tragen wie die Soll-Allokation-
        # Tabelle (saa_bar_table), die die tatsaechlich wirksame, freigegebene
        # TargetAllocation zeigt. "Praeferenz" ist bewusst ASCII-only, siehe
        # Konvention oben ("Festgehaltene Praeferenz").
        for field, label in (("min_bps", "Min"), ("target_bps", "Präferenz"), ("max_bps", "Max")):
            value = override.get(field)
            if value is not None:
                parts.append(f"{label} {format_bps_as_pct(int(value))}")
        if parts:
            # pk69e: Kundenbezeichnung statt Datenschluessel («equities»).
            band_labels.append(f"{asset_class_label(key)}: " + " / ".join(parts))
    if band_labels:
        rows.append(["Individuelle Bandbreiten", "; ".join(band_labels)])

    table_rows = []
    for idx, (area, preference) in enumerate(rows):
        is_header = idx == 0
        font = FONT_BOLD if is_header else FONT_DEFAULT
        color = "#475569" if is_header else "#0f172a"
        table_rows.append([
            Paragraph(
                f'<font name="{font}" color="{color}">{_esc(area)}</font>',
                _preference_cell_style(is_header),
            ),
            Paragraph(
                f'<font name="{font}" color="{color}">{_esc(preference)}</font>',
                _preference_cell_style(is_header),
            ),
        ])
    page_width, _ = PAGE_SIZE
    table_width = page_width - 24 * mm
    table = Table(table_rows, colWidths=[table_width * 0.30, table_width * 0.70], repeatRows=1)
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
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("TOPPADDING", (0, 0), (-1, -1), 5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
        ("LEFTPADDING", (0, 0), (-1, -1), 6),
        ("RIGHTPADDING", (0, 0), (-1, -1), 6),
    ]))

    screening_note = []
    if screened_themes:
        screening_note = [
            Spacer(1, 2 * mm),
            Paragraph(
                _esc(
                    "Hinweis Themen-Screening: Ausgeschlossene und untergewichtete Themen "
                    "werden weder als eigener Themenbaustein noch als Ersatz für einen "
                    "anderen Baustein umgesetzt. " + theme_look_through_disclosure(screened_themes)
                ),
                styles["body"],
            ),
        ]

    return [
        Paragraph("Anlagepräferenzen", styles["heading"]),
        Paragraph(
            "Die Präferenzen beeinflussen die Umsetzung innerhalb der Anlageklassen "
            "und werden bei der Produktauswahl sowie bei Bandbreiten berücksichtigt.",
            styles["body"],
        ),
        Spacer(1, 4 * mm),
        table,
        *screening_note,
    ]


def _make_kennzahlen_hinweise_section(styles, mandate_type=None) -> list:
    """Second explanation page, mirroring the reference's split metrics appendix."""
    from services.pdf.components.header import _esc
    from services.pdf.styles import FONT_BOLD, FONT_DEFAULT, FONT_SIZE_BODY

    # PK-09: der Fehlbetrag ist nur im Glossar (static_texts) erklaert; die
    # fruehere zweite Erklaerung hier ist entfallen.
    paragraphs = [
        (
            "Einordnung",
            "Die ausgewiesenen Kennzahlen sind Planungs- und Beratungsgrössen. Sie "
            "beruhen auf Modellannahmen, Kapitalmarkterwartungen und den erfassten "
            "Kundendaten. Änderungen bei Zielen, Vermögen, Anlagehorizont oder "
            "Risikoprofil können die Empfehlung wesentlich verändern."
        ),
        (
            "Dokumentation",
            f"Abweichungen, manuelle Anpassungen durch den {mandate_role_texts(mandate_type)['advisor_label']}, "
            "fehlende Informationen und besondere "
            "Kundenentscheide müssen im Beratungsprotokoll festgehalten werden. Eine "
            "Strategie darf nur umgesetzt werden, wenn die Eignungsprüfung vollständig "
            "und plausibel dokumentiert ist."
        ),
    ]

    # PK-09: Fortsetzung des Glossars, keine zweite Ueberschrift.
    flowables: list = []
    for title, text in paragraphs:
        flowables.append(Spacer(1, 3 * mm))
        flowables.append(Paragraph(
            f'<font name="{FONT_BOLD}" size="{FONT_SIZE_BODY}" color="#0f172a">'
            f'{_esc(title)}</font>',
            styles["subheading"],
        ))
        flowables.append(Paragraph(
            f'<font name="{FONT_DEFAULT}" size="{FONT_SIZE_BODY}" color="#334155">'
            f'{_esc(text)}</font>',
            styles["body"],
        ))
    return flowables


def _saa_sub_products(data):
    """Live-Test 2026-11 H3: Sub-Klassen-Legende der SOLL-Allokation aus der
    SAA-Sub-Allokation (Strategie), nicht aus dem Produktmix der Empfehlung.
    Rueckfall auf die Produkte nur, wenn keine Sub-Allokation vorliegt."""
    return list(getattr(data, "sub_allocations", None) or []) or list(data.products or [])


def _has_band_overrides(preferences) -> bool:
    prefs = preferences if isinstance(preferences, dict) else {}
    bands = prefs.get("bands") if isinstance(prefs.get("bands"), dict) else {}
    for override in bands.values():
        if not isinstance(override, dict):
            continue
        if any(override.get(field) is not None for field in ("min_bps", "target_bps", "max_bps")):
            return True
    return False


def _label(value, labels: dict, fallback: str) -> str:
    return labels.get(str(value or ""), str(value or fallback))


def _alternatives_label(asset_classes: dict) -> str:
    labels = [
        ("altsGold", "Gold / Rohstoffe"),
        ("altsLiquidAlts", "Liquid Alternatives"),
        ("altsHedge", "Hedge Funds"),
        ("altsPe", "Private Equity"),
        ("altsCrypto", "Krypto"),
    ]
    selected = [label for key, label in labels if asset_classes.get(key)]
    return " + ".join(selected) if selected else "Keine Schwerpunkte"


def _preference_cell_style(is_header: bool):
    from reportlab.lib.styles import ParagraphStyle
    from services.pdf.styles import FONT_DEFAULT, FONT_SIZE_TABLE, FONT_SIZE_TABLE_HEADER

    size = FONT_SIZE_TABLE_HEADER if is_header else FONT_SIZE_TABLE
    return ParagraphStyle(
        "PreferenceCellHeader" if is_header else "PreferenceCell",
        fontName=FONT_DEFAULT,
        fontSize=size,
        leading=max(size + 3, 10),
        spaceAfter=0,
    )


# H-291 §4 (Codex, pdf_reports.py:1209-1250): der Bericht hat fuer die
# Zielanalyse keine persistierte Quelle mit Fehlbetrag, Waehrung, Stand und
# Bezugsgroesse (GOAL-ANALYSIS-PDF-DEAD-SOURCE-001; goal_achievability_json
# traegt keinen Fehlbetrag). Eine leere Zielanalyse ist weder "Fehlbetrag 0"
# noch "gedeckt" -- sie wird offen als nicht verfuegbar ausgewiesen, statt
# auf eine Neuberechnung zu verweisen, die den Abschnitt nie fuellt.
GOAL_ANALYSIS_UNAVAILABLE_TITLE = "Zielanalyse in diesem Bericht nicht verfügbar"
GOAL_ANALYSIS_UNAVAILABLE_REASON = (
    "Für diesen Bericht ist keine Zielanalyse mit Fehlbetrag, Währung, Stand "
    "und Bezugsgrösse gespeichert. Der Bericht weist deshalb weder einen "
    "Fehlbetrag noch eine Deckung der Ziele aus; das Fehlen dieser Angabe "
    "bedeutet nicht, dass die Ziele erreicht werden."
)


def _longevity_section(longevity, styles, *, horizon_sentence=None) -> list:
    """W4-4 (H-314): Planungsjahr, Vergleichsjahr und Verzehr an beiden Jahren
    samt Grenzen der Annahme -- Saetze vom Server
    (``projection_horizon.longevity``), wortgleich zu App und Bericht. Keine
    Rechnung hier. H-330 H2: endet der Prognosehorizont am Planungsjahr, steht
    wie im Beratungsbericht EIN Satz (``longevity_horizon_lines``)."""
    if not isinstance(longevity, dict):
        return []
    lines = longevity_horizon_lines(horizon_sentence, longevity) or longevity.get("lines") or []
    lines = [str(line) for line in lines if str(line).strip()]
    limits = [str(line) for line in longevity.get("limit_lines") or [] if str(line).strip()]
    if not lines:
        return []
    out = [Spacer(1, 4 * mm), Paragraph(
        f'<font color="#475569" size="9"><b>{_esc(LONGEVITY_TITLE).upper()}</b></font>', styles["section_title"],
    )]
    out.extend(Paragraph(f'<font name="{FONT_DEFAULT}" size="9" color="#334155">{_esc(line)}</font>', styles["body"]) for line in lines)
    if limits:
        out.append(Paragraph(
            f'<font name="{FONT_DEFAULT}" size="8" color="#64748b"><b>Grenzen der Lebensdauer-Annahme:</b> '
            f'{_esc(" ".join(limits))}</font>', styles["body"],
        ))
    return [KeepTogether(out)]


def _goal_analysis_unavailable_section(styles):
    """Abschnitt "Zielerreichung" ohne Zielanalyse: offen, nicht als Nullwert."""
    return KeepTogether([
        Paragraph(
            f'<font color="#475569" size="9"><b>{_esc("Zielerreichung").upper()}</b></font>',
            styles["section_title"],
        ),
        Paragraph(
            f'<font name="{FONT_BOLD}" size="9" color="#0f172a">'
            f'{_esc(GOAL_ANALYSIS_UNAVAILABLE_TITLE)}.</font> '
            f'<font name="{FONT_DEFAULT}" size="9" color="#334155">'
            f'{_esc(GOAL_ANALYSIS_UNAVAILABLE_REASON)}</font>',
            styles["body"],
        ),
    ])


def _section_title_with_fallback(title: str, fallback_text: str, styles):
    """Helper: Section-Title + grauer Italic-Text wenn Sektion leer."""
    from services.pdf.components.header import _esc
    from services.pdf.styles import FONT_DEFAULT
    title_para = Paragraph(
        f'<font color="#475569" size="9"><b>{_esc(title).upper()}</b></font>',
        styles["section_title"],
    )
    fallback_para = Paragraph(
        f'<font name="{FONT_DEFAULT}" size="9" color="#94a3b8"><i>'
        f'{_esc(fallback_text)}</i></font>',
        styles["small_muted"],
    )
    # Beide in einer Mini-Liste zurueckgeben
    from reportlab.platypus import KeepTogether
    return KeepTogether([title_para, fallback_para])


def _format_amount(rappen: int, currency: str = "CHF") -> str:
    """Schweizer-Format mit Tausender-Trenner.

    Bugfix 2026-08-07 (CEO/CFO/CIO-Audit): `rappen` ist NIE intern CHF --
    die Engine (portfolio_engine._load_allocation_inputs) rechnet
    advisory_wealth_rappen/bucket_amounts_rappen/etc. bereits in
    mandate.base_currency. Ein zusaetzliches convert_rappen(rappen,"CHF",
    currency) konvertierte einen EUR-/USD-Betrag ein zweites Mal und zeigte
    im FIDLEG-Pflichtdokument einen falschen (verzerrten) Betrag.
    """
    return format_amount_minor(rappen, currency or "CHF")


# Backwards-Compat: Helper-Funktion fuer Sprint 5 Risikoprofil-PDF
def _fmt_amount(amount: float, currency: str = "CHF") -> str:
    """Legacy-Name fuer test_currency_integration.py."""
    return _format_amount(int(amount), currency)
