"""Customer sign-off document for the final advisory decision."""
from __future__ import annotations

from core.customer_terms import (
    mandate_role_texts,
    BRIDGE_RESERVE_LABEL,
    BRIDGE_STRATEGY_BASE_LABEL,
    TARGET_AMOUNT_STRATEGY_BASE_COLUMN,
    band_deviation_acknowledgement,
    customer_suitability_text,
    decision_signoff_texts,
    swiss_date_text,
)
from core.preference_labels import method_label
from reportlab.lib import colors
from reportlab.lib.units import mm
from reportlab.platypus import Flowable, KeepTogether, PageBreak, Paragraph, Spacer, Table, TableStyle

from services.pdf.base import ContractSignoffData, PDFContext
from services.pdf.components.band_deviation import make_band_deviation_section
from services.pdf.components.depotcheck_soll import (
    make_sub_allocation_table,
    make_summary_text,
    make_target_allocation_bars,
)
from services.pdf.components.header import _esc, make_banner_header
from services.pdf.components.single_report_disclaimer import make_single_report_cover
# H-193 Fixrunde 1: Text und Box stehen zentral in components/unterschrift.py
# (NOT_FOR_SIGNATURE_TEXT hier nur noch Re-Export fuer Bestandsaufrufer).
from services.pdf.components.unterschrift import (  # noqa: F401
    NOT_FOR_SIGNATURE_TEXT,
    append_signature_block,
    make_signature_block,
)
from core.presentation_rounding import (
    allocation_pct_texts, band_pct_texts, format_amount_minor, format_bps_as_pct, presentation_amounts,
)
from services.pdf.styles import (
    heading_style,
    COLOR_BORDER,
    COLOR_TEXT,
    COLOR_TEXT_LIGHT,
    FONT_BOLD,
    FONT_DEFAULT,
    PAGE_SIZE,
    make_paragraph_styles,
)


def build_contract_signoff_flowables(
    ctx: PDFContext,
    data: ContractSignoffData,
) -> list:
    """Compose the final document that customer and advisor can sign."""
    flowables: list = []
    advisory_label = (
        _format_amount(data.advisory_wealth_rappen, ctx.base_currency)
        if data.advisory_wealth_rappen
        else None
    )
    flowables.extend(make_single_report_cover(
        ctx,
        title="Beratungsentscheid",
        subtitle="Anlagestrategie und Kundenbestätigung",
        mandate_number=data.mandate_number,
        advisory_wealth_label=advisory_label,
        focus_points=[
            "Dokumentiertes Risikoprofil und allfällige manuelle Anpassung",
            "Gewählte Anlagestrategie mit Zielallokation und Bandbreiten",
            decision_signoff_texts(ctx.mandate_type)["cover_summary"],
            decision_signoff_texts(ctx.mandate_type)["cover_confirmation"],
        ],
    ))
    flowables.append(PageBreak())

    _start_page(flowables, ctx, data, advisory_label, "Risikoprofil und Strategiewahl")
    flowables.append(_risk_strategy_table(data))
    flowables.append(Spacer(1, 7 * mm))
    if data.risk_is_overridden:
        flowables.append(_override_panel(data.risk_override_reason))
    else:
        flowables.append(_status_panel(
            "Keine manuelle Anpassung des Risikoprofils",
            "Die Strategiewahl basiert auf dem dokumentierten Risikoprofil.",
            colors.HexColor("#e8f2ec"),
            colors.HexColor("#2f6d4f"),
        ))
    flowables.append(Spacer(1, 7 * mm))
    flowables.append(make_summary_text(
        "Die Zielallokation darf das dokumentierte Risikobudget nicht "
        "überschreiten. Eine höhere Zielrendite führt deshalb nicht "
        "automatisch zu einer riskanteren Strategie."
    ))
    flowables.append(PageBreak())

    _start_page(flowables, ctx, data, advisory_label, "Zielallokation und Bandbreiten")
    flowables.append(make_target_allocation_bars(
        data.target_allocation_bps,
        data.bucket_bands_bps,
        row_height_mm=7.5,  # pk69f: Platz fuer die Ueberleitung (Tabelle bleibt auf der Seite)
    ))
    flowables.append(Spacer(1, 6 * mm))
    flowables.append(_allocation_table(data, ctx.base_currency, ctx.mandate_type))
    # BAND-DEVIATION-REASON-REQUIRED-001: der Kunde bestaetigt die Abweichung
    # vom Eignungsrahmen des Risikoprofils samt Begruendung mit.
    # pk69f (G5): eigene Seite mit Kopf (vorher rutschte der Kasten allein und
    # ohne Kopf auf eine Folgeseite, weil Balken und Tabelle die Seite fuellen).
    # pk69g (A1182d P3-5): der Kasten steht unter der Tabelle, wenn er dort
    # Platz hat; nur sonst auf einer eigenen Seite mit Kopf (vorher immer eine
    # eigene, zu drei Vierteln leere Seite).
    deviation = make_band_deviation_section(
        data.band_house_deviations,
        profile_label=data.band_house_profile,
        reason=data.band_deviation_reason,
        agreed=bool(getattr(ctx, "strategy_wording_agreed", False)),  # pk69e (A1182b P2-4)
        target_allocation_bps=getattr(data, "target_allocation_bps", None),  # pk69i P2-B
    )
    deviation_state: dict = {}
    # pk69i (A1182f P3, Persona C): der Kasten bringt seinen Abstand selbst mit
    # (``make_band_deviation_section`` beginnt mit 4 mm); der zusaetzliche
    # Abstand der Aufrufer verdoppelte ihn und liess ihn auf der Inhaltsseite
    # um wenige Punkte nicht passen (eigene Seite, S. 7 statt S. 5).
    if deviation:
        own_page: list = []
        _start_page(own_page, ctx, data, advisory_label, "Bandbreiten ausserhalb des Risikoprofils")
        flowables.append(FitOrNewPage(list(deviation), [], state=deviation_state, defer=True))
    flowables.append(PageBreak())

    _start_page(flowables, ctx, data, advisory_label, "Subanlageklassen und Ausrichtung")
    sub_table = make_sub_allocation_table(data.sub_allocations, ctx.base_currency)
    # pk69f (G5): enger gesetzt, damit die Portfolioausrichtung bei ueblich
    # vielen Subklassen auf derselben Seite bleibt (vorher Folgeseite ohne Kopf).
    sub_table.setStyle(TableStyle([("TOPPADDING", (0, 1), (-1, -1), 2.5),
                                   ("BOTTOMPADDING", (0, 1), (-1, -1), 2.5)]))
    flowables.append(sub_table)
    flowables.append(Spacer(1, 4 * mm))
    flowables.append(KeepTogether([_section_title("Portfolioausrichtung"), make_summary_text(
        data.portfolio_orientation
        or "Keine separate Portfolioausrichtung dokumentiert."
    )]))
    if deviation:  # zweite Stelle (gleiches Thema: Allokation), nur wenn er passt
        flowables.append(FitOrNewPage(list(deviation), [], state=deviation_state, defer=True))
    flowables.append(PageBreak())

    _start_page(flowables, ctx, data, advisory_label, decision_signoff_texts(ctx.mandate_type)["content_page_title"])
    flowables.append(_section_title("Besprochene Inhalte"))
    flowables.append(_consultation_table(data.consultation_summary, ctx.mandate_type))
    flowables.append(Spacer(1, 7 * mm))
    flowables.append(_section_title(decision_signoff_texts(ctx.mandate_type)["final_section_title"]))
    flowables.append(make_summary_text(
        data.final_recommendation
        # SIGN-CLAIM-001: ohne belegte finale Empfehlung keine Behauptung.
        or decision_signoff_texts(ctx.mandate_type)["final_missing"]
    ))
    if deviation:  # pk69h (A1182e P3-8): naechste Inhaltsseite, wenn er dort passt
        flowables.append(FitOrNewPage(list(deviation), [], state=deviation_state, defer=True))
    flowables.append(PageBreak())

    _start_page(flowables, ctx, data, advisory_label, "Aufklärung und Bestätigung")
    flowables.append(Paragraph(
        '<font name="{}" size="9.5" color="#334155">'
        'Mit der Unterzeichnung bestätigen die Parteien die Besprechung und '
        'Dokumentation der nachstehenden Punkte. Die Unterschrift ersetzt '
        'keine Produktunterlagen oder Vertragsbedingungen.</font>'.format(FONT_DEFAULT),
        make_paragraph_styles()["body"],
    ))
    flowables.append(Spacer(1, 4 * mm))
    acknowledgements = list(data.client_acknowledgements or _default_acknowledgements(data, ctx.mandate_type))
    if data.band_house_deviations and not data.client_acknowledgements:
        acknowledgements.insert(2, band_deviation_acknowledgement(
            bool(getattr(ctx, "strategy_wording_agreed", False))))  # pk69f (A1182c P3-6)
    for item in acknowledgements:
        flowables.append(_acknowledgement_row(item))
        flowables.append(Spacer(1, 2 * mm))
    if deviation:
        # Kein Platz unter der Tabelle bzw. den Subklassen: bei der Bestaetigung
        # der Abweichung, sonst eigene Seite mit Kopf.
        # pk69h (A1182e P3-8): 2 mm Abstand (vorher 4 mm; der Kasten passte knapp nicht).
        flowables.append(FitOrNewPage(list(deviation), [*own_page, *deviation],
                                      state=deviation_state))
    flowables.append(PageBreak())
    _start_page(flowables, ctx, data, advisory_label, "Unterschriften")
    flowables.append(Paragraph(
        '<font name="{}" size="9.5" color="#334155">{}</font>'.format(
            FONT_DEFAULT, _esc(mandate_role_texts(ctx.mandate_type)["documents_handed_over"])),
        make_paragraph_styles()["body"],
    ))
    flowables.append(Spacer(1, 6 * mm))
    # N-910-01 / H-193 Fixrunde 1 (N-939-01): nur die finale Fassung traegt
    # Unterschriftsfelder; nicht publiziert, Ansicht durch "Lesend" und jeder
    # andere Entwurf zeigen "Nicht zur Unterzeichnung" (zentrale Regel).
    append_signature_block(flowables, make_signature_block(
        ctx,
        client_confirm_text=decision_signoff_texts(ctx.mandate_type)["client_confirm"],
        advisor_confirm_text=advisor_confirm_text(data, ctx.mandate_type),
        signature_space_mm=18,
    ))
    return flowables


class FitOrNewPage(Flowable):
    """Inhalt an der aktuellen Stelle, wenn er ganz Platz hat; sonst Seitenumbruch
    und die Ersatzfolge (eigene Seite mit Kopf). Nie ein halber Kasten.

    pk69g (A1182d P3-5): mit ``state`` (gemeinsam) und ``defer=True`` steht an
    dieser Stelle nichts, wenn der Inhalt nicht passt -- eine spaetere Stelle mit
    demselben ``state`` setzt ihn dann (und bleibt leer, wenn er schon steht)."""

    def __init__(self, content: list, new_page: list, *, state: dict | None = None, defer: bool = False) -> None:
        super().__init__()
        self._content = list(content)
        self._new_page = list(new_page)
        self._state = state if state is not None else {}
        self._defer = defer
        self._fits = False

    def _placed_elsewhere(self) -> bool:
        return bool(self._state.get("placed")) and self._state.get("by") is not self

    def wrap(self, avail_width, avail_height):
        from reportlab.platypus.flowables import _listWrapOn

        if self._placed_elsewhere():
            return avail_width, 0
        # KeepTogether meldet beim Umbrechen absichtlich eine Riesenhoehe
        # (erzwingt das Teilen) -- gemessen wird sein Inhalt.
        flat = []
        for flowable in self._content:
            flat.extend(flowable._content if isinstance(flowable, KeepTogether) else [flowable])
        height = _listWrapOn(flat, avail_width, getattr(self, "canv", None))[1]
        self._fits = height <= avail_height
        # Immer teilen lassen (split entscheidet): Hoehe knapp ueber dem Platz.
        return avail_width, avail_height + 1

    def split(self, avail_width, avail_height):
        if self._placed_elsewhere():
            return [Spacer(1, 0)]
        self.wrap(avail_width, avail_height)
        if self._fits:
            self._state.update(placed=True, by=self)
            return list(self._content)
        if self._defer:
            return [Spacer(1, 0)]
        self._state.update(placed=True, by=self)
        return [PageBreak(), *self._new_page]

    def draw(self):  # nichts zu zeichnen (leer oder geteilt)
        pass


def _start_page(
    flowables: list,
    ctx: PDFContext,
    data: ContractSignoffData,
    advisory_label: str | None,
    title: str,
) -> None:
    flowables.extend(make_banner_header(
        ctx,
        mandate_number=data.mandate_number,
        advisory_wealth_label=advisory_label,
        document_title="Beratungsentscheid",
    ))
    flowables.append(Paragraph(
        f'<font name="{FONT_BOLD}" size="18" color="#0f172a">{_esc(title)}</font>',
        make_paragraph_styles()["heading"],
    ))
    flowables.append(Spacer(1, 4 * mm))


def _risk_strategy_table(data: ContractSignoffData) -> Table:
    rows = [
        ["Dokumentierter Punkt", "Festgehaltene Ausprägung"],
        ["Risikoprofil", data.risk_profile_label or "Nicht dokumentiert"],
        ["Risikoprofil manuell überschrieben", "Ja" if data.risk_is_overridden else "Nein"],
        ["Gewählte Anlagestrategie", data.strategy_name or "Strategische Zielallokation"],
        ["Limitierender Faktor", _limiting_factor_label(data.limiting_factor)],
    ]
    # KN4-B / DEMO-B3: Methode nur als Kundentext; unbekannt -> Zeile weglassen.
    method = method_label(data.strategy_method)
    if method:
        rows.insert(5, ["Berechnungsmethode", method])
    return _table(rows, [0.38, 0.62])


def _override_panel(reason: str | None) -> Table:
    return _status_panel(
        "Manuelle Anpassung des Risikoprofils dokumentiert",
        "Begründung: " + (reason or "Keine Begründung hinterlegt."),
        colors.HexColor("#fbf4df"),
        colors.HexColor("#8a6718"),
    )


def _status_panel(title: str, body: str, bg, accent) -> Table:
    content = [
        Paragraph(
            f'<font name="{FONT_BOLD}" size="10" color="#0f172a">{_esc(title)}</font>',
            _cell_style(),
        ),
        Paragraph(
            f'<font name="{FONT_DEFAULT}" size="9" color="#475569">{_esc(body)}</font>',
            _cell_style(),
        ),
    ]
    table = Table([[content]], colWidths=[PAGE_SIZE[0] - 24 * mm])
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), bg),
        ("LINEBEFORE", (0, 0), (0, -1), 2.2, accent),
        ("LEFTPADDING", (0, 0), (-1, -1), 12),
        ("RIGHTPADDING", (0, 0), (-1, -1), 12),
        ("TOPPADDING", (0, 0), (-1, -1), 9),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 9),
    ]))
    return table


def signoff_allocation_amounts(data: ContractSignoffData) -> tuple[dict[str, int], int, int, int]:
    """pk69f (A1182c P2-5): (Zielbetrag je Klasse, Strategiebasis, Reserve,
    Beratungsvermoegen) in Rappen auf ganze Franken -- dieselbe Basis wie die
    Anlagestrategie und S. 4. Mit den Betraegen der Strategie
    (``bucket_amounts_rappen``) genau diese; sonst dieselbe Regel
    (``presentation_amounts``) auf Strategiebasis und Beratungsvermoegen."""
    allocation = {b: int(v or 0) for b, v in (data.target_allocation_bps or {}).items() if int(v or 0) > 0}
    buckets = list(allocation)
    units = presentation_amounts(int(data.advisory_wealth_rappen or 0), data.strategy_base_rappen,
                                 [allocation[b] for b in buckets], buckets)
    given = {b: int(v or 0) for b, v in (data.bucket_amounts_rappen or {}).items()}
    if given and set(given) >= set(buckets):
        amounts = {b: given[b] for b in buckets}
        base = units["base_units"] * 100
        if sum(amounts.values()) != base:
            raise ValueError("Zielbetraege summieren nicht auf die Strategiebasis")
    else:
        amounts = {b: chf * 100 for b, chf in zip(buckets, units["bucket_units"])}
        base = units["base_units"] * 100
    return amounts, base, units["reserve_units"] * 100, units["advisory_units"] * 100


def _allocation_table(data: ContractSignoffData, currency, mandate_type=None):
    # pk69g (A1182d P3-6): dieselben Klassennamen wie Balken und Subklassen-
    # Seite (dc_bucket_label: «Alternative Anlagen», nicht «Alternative»).
    from services.pdf.components.depotcheck_soll import dc_bucket_label as asset_class_label

    allocation = data.target_allocation_bps or {}
    bands = data.bucket_bands_bps or {}
    rows = [["Hauptanlageklasse", "Zielquote", "Band Min", "Band Max", TARGET_AMOUNT_STRATEGY_BASE_COLUMN]]
    # G7: Zielquoten apportioniert (Summe 100.0 %), wie App und Anlagestrategie-PDF.
    shown = allocation_pct_texts({b: int(v or 0) for b, v in allocation.items() if int(v or 0) > 0})
    amounts, base, reserve, advisory = signoff_allocation_amounts(data)
    for bucket, value in sorted(
        allocation.items(),
        key=lambda item: -int(item[1] or 0),
    ):
        bps = int(value or 0)
        if bps <= 0:
            continue
        band = bands.get(bucket) or (bps, bps)
        # pk69g (A1182d P2-3): die angezeigte Zielquote liegt im angezeigten Band.
        band_min, band_max = band_pct_texts(shown[bucket], bps, int(band[0] or 0), int(band[1] or 0))
        rows.append([
            asset_class_label(bucket),
            shown[bucket],
            band_min,
            band_max,
            _format_amount(amounts[bucket], currency),
        ])
    if len(rows) == 1:
        rows.append(["Keine Zielallokation", "-", "-", "-", "-"])
        return _table(rows, [0.36, 0.14, 0.14, 0.14, 0.22], numeric_start=1)
    # Ueberleitung (H-367 §3.2): Strategiebasis + Liquiditaetsreserve = Beratungsvermoegen.
    rows.append([Paragraph(_esc(BRIDGE_STRATEGY_BASE_LABEL), _cell_style()), format_bps_as_pct(10000, decimals=1), "", "",
                 _format_amount(base, currency)])
    rows.append([Paragraph(_esc(BRIDGE_RESERVE_LABEL), _cell_style()), "", "", "",
                 _format_amount(reserve, currency)])
    rows.append([mandate_role_texts(mandate_type)["wealth_label"], "", "", "", _format_amount(advisory, currency)])
    table = _table(rows, [0.36, 0.14, 0.14, 0.14, 0.22], numeric_start=1)
    n = len(rows)
    table.setStyle(TableStyle([
        ("LINEABOVE", (0, n - 3), (-1, n - 3), 0.8, COLOR_TEXT),
        ("FONTNAME", (0, n - 1), (-1, n - 1), FONT_BOLD),
        # kompakter als die uebrigen Tabellen: Klassen und Ueberleitung auf einer Seite
        ("TOPPADDING", (0, 1), (-1, -1), 3),
        ("BOTTOMPADDING", (0, 1), (-1, -1), 3),
    ]))
    return KeepTogether([table])


def _consultation_table(items: list, mandate_type=None) -> Table:
    rows = [["Datum / Status", "Thema", "Dokumentation"]]
    for item in items[:12]:
        if isinstance(item, str):
            rows.append(["-", "Beratungsinhalt", item])
            continue
        rows.append([
            # pk69c: Datum im Kunden-PDF als TT.MM.JJJJ.
            swiss_date_text(item.get("entry_date")) or str(item.get("status") or "-"),
            Paragraph(_esc(item.get("title") or item.get("entry_type") or "-"), _cell_style()),
            Paragraph(
                _esc(item.get("decision") or item.get("description") or "-"),
                _cell_style(),
            ),
        ])
    if len(rows) == 1:
        rows.append(["-", "Keine strukturierten Einträge", mandate_role_texts(mandate_type)["no_log_entries"]])
    return _table(rows, [0.18, 0.28, 0.54])


def _acknowledgement_row(text: str) -> Table:
    table = Table(
        [["[  ]", Paragraph(_esc(text), _cell_style())]],
        colWidths=[12 * mm, PAGE_SIZE[0] - 36 * mm],
    )
    table.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("TEXTCOLOR", (0, 0), (0, 0), COLOR_TEXT_LIGHT),
        ("FONTNAME", (0, 0), (0, 0), FONT_BOLD),
        ("LEFTPADDING", (0, 0), (-1, -1), 2),
        ("RIGHTPADDING", (0, 0), (-1, -1), 4),
        ("TOPPADDING", (0, 0), (-1, -1), 2),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 2),
    ]))
    return table


# KN7 (H-181, CTO-Nachtrag Punkt 1): Bestaetigungstexte je Pruefgrundlage.
# Status aus derselben Funktion wie Sektion 19 des Advisory-Reports
# (customer_suitability_text). «Geeignetheit geprueft» nur bei einer
# Geeignetheitspruefung (risk_assessment, konform); Execution-only und
# institutionelle Kunden bestaetigen nie eine Pruefung, die nicht stattfand.
# pk69g (A1182d P2-1): die Texte stehen je Mandatstyp in core/customer_terms.py
# (decision_signoff_texts) -- bei Vermoegensverwaltung bestaetigt der
# Vermoegensverwalter den Verwaltungsentscheid, nicht «die Empfehlung».
_CHECKED_BASES = ("risk_assessment", "appropriateness")


def _suitability_status(data: ContractSignoffData) -> tuple[str, str, str]:
    """(Status, Kundentext, Grundlage) -- dieselbe Regel wie Sektion 19."""
    basis = str(getattr(data, "suitability_basis", None) or "").strip()
    status, text = customer_suitability_text({
        "suitability_basis": basis,
        "is_compliant": getattr(data, "suitability_is_compliant", None),
        "audit_degraded": bool(getattr(data, "suitability_audit_degraded", False)),
    })
    return status, text, basis


def advisor_confirm_text(data: ContractSignoffData, mandate_type=None) -> str:
    texts = decision_signoff_texts(mandate_type)
    status, text, basis = _suitability_status(data)
    if status == "ok" and basis in _CHECKED_BASES:
        return texts[f"advisor_checked_{basis}"]
    # Keine (gueltige) Pruefung: nichts bestaetigen, den Grund nennen.
    return f"{texts['advisor_without_check']} {text}"


def suitability_acknowledgement(data: ContractSignoffData, mandate_type=None) -> str:
    texts = decision_signoff_texts(mandate_type)
    status, _text, basis = _suitability_status(data)
    if status == "ok" and basis in _CHECKED_BASES:
        return texts[f"ack_checked_{basis}"]
    return texts["ack_without_check"]


def _default_acknowledgements(data: ContractSignoffData, mandate_type=None) -> list[str]:
    return [
        "Die Angaben zur persönlichen und finanziellen Situation sowie zum Risikoprofil sind vollständig und korrekt besprochen worden.",
        suitability_acknowledgement(data, mandate_type),
        "Eine allfällige manuelle Anpassung des Risikoprofils wurde mit Begründung dokumentiert und vom Kunden bewusst bestätigt.",
        "Der Kunde hat die relevanten Produkt-, Kosten- und Vertragsunterlagen erhalten oder weiss, wo diese verfügbar sind.",
        mandate_role_texts(mandate_type)["privacy_ack"],
        "Es bestehen keine Zusicherungen zu künftiger Rendite, Zielerreichung oder Verlustfreiheit.",
    ]


def _table(rows: list[list], widths: list[float], numeric_start: int | None = None) -> Table:
    total_width = PAGE_SIZE[0] - 24 * mm
    table = Table(rows, colWidths=[total_width * value for value in widths], repeatRows=1)
    commands = [
        ("FONTNAME", (0, 0), (-1, 0), FONT_BOLD),
        ("FONTNAME", (0, 1), (-1, -1), FONT_DEFAULT),
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#f1f5f9")),
        ("TEXTCOLOR", (0, 0), (-1, 0), COLOR_TEXT_LIGHT),
        ("LINEBELOW", (0, 0), (-1, 0), 0.8, COLOR_BORDER),
        ("LINEBELOW", (0, 1), (-1, -1), 0.3, COLOR_BORDER),
        ("FONTSIZE", (0, 0), (-1, 0), 7.5),
        ("FONTSIZE", (0, 1), (-1, -1), 8.5),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("LEFTPADDING", (0, 0), (-1, -1), 6),
        ("RIGHTPADDING", (0, 0), (-1, -1), 6),
        ("TOPPADDING", (0, 0), (-1, -1), 5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
    ]
    if numeric_start is not None:
        commands.append(("ALIGN", (numeric_start, 1), (-1, -1), "RIGHT"))
    table.setStyle(TableStyle(commands))
    return table


def _section_title(text: str):
    return Paragraph(
        f'<font name="{FONT_BOLD}" color="#475569" size="9">{_esc(text).upper()}</font>',
        heading_style(),  # pk69e (A1182b P2-3)
    )


def _cell_style():
    from reportlab.lib.styles import ParagraphStyle

    return ParagraphStyle(
        "ContractSignoffCell",
        fontName=FONT_DEFAULT,
        fontSize=8.5,
        leading=11,
        textColor=COLOR_TEXT,
        spaceAfter=0,
    )


def _limiting_factor_label(value: str | None) -> str:
    labels = {
        "risikoprofil": "Risikoprofil",
        "liquiditaetsreserve": "Liquiditätsreserve",
        "bandbreite": "Strategische Bandbreiten",
        "zielkonflikt": "Zielkonflikt",
        "gemeinsamer_engpass": "Gemeinsamer Engpass (ein Konflikt)",
        "solver_konvergenz": "Berechnung / Konvergenz",
    }
    return labels.get(str(value or "").lower(), str(value or "Nicht klassifiziert"))


def _format_amount(rappen: int | None, currency: str) -> str:
    return format_amount_minor(int(rappen or 0), currency or "CHF")
