"""Editorial ex-ante cost disclosure for the Advisory-Report PDF."""
from __future__ import annotations

import re

from core.customer_terms import (
    COST_IMPACT_TITLE,
    COST_SCOPE_NOT_CAPTURED,
    NOT_DISCLOSABLE_TEXT,
    TOTAL_WITHOUT_TRANSACTION_TEXT,
    cost_display_amounts,
    cost_rate_rounding_note,
    cost_row_basis_text,
    cost_row_rate_bps,
    vat_rate_text,
    cost_scope_included,
    customer_term,
    not_disclosable_transaction_row,
)
from typing import Any

from reportlab.lib.colors import HexColor
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import KeepTogether, Paragraph, Spacer, Table, TableStyle

from services.pdf.components.header import guard_headings
from services.pdf.components.advisory_palette import (
    COLOR_ACCENT,
    COLOR_CANVAS_SUBTLE,
    COLOR_GOLD,
    COLOR_INK,
    COLOR_INK_MUTED,
    COLOR_INK_SUBTLE,
    COLOR_RULE,
    COLOR_STATUS_GELB,
    COLOR_STATUS_GRUEN,
    COLOR_STATUS_ROT,
    FONT_SANS,
    FONT_SANS_BOLD,
    MARGIN_LEFT,
    MARGIN_RIGHT,
    PAGE_SIZE,
)
from core.presentation_rounding import (  # PK-33f: direkt aus dem Blattmodul
    format_bps_as_pct,
    format_amount_minor,
)


def format_chf_rappen(rappen: Any, *, currency: str) -> str:
    """PK-33f: gleiche Anzeige wie swiss_numbers.format_chf_rappen (Rappen-Feld,
    ganze Einheiten, Half-up, ``—`` ohne Wert), direkt aus dem Blattmodul,
    damit der Kostenausweis fuer den Ueberschriftenhelfer keine neue
    Modulkante braucht. Die Waehrung ist Pflicht (kein Vorgabewert)."""
    return format_amount_minor(rappen, currency)


def build_kostenausweis_flowables(
    data: dict[str, Any],
    styles,
    *,
    compact: bool = False,
) -> list[Any]:
    """Render a client-facing ex-ante cost disclosure.

    ``compact`` only tightens vertical spacing; the embedded Advisory-Report
    layout remains unchanged.
    """
    # CERT-COST-PUBLICATION-001 (COST-RENDER-SEMANTICS-001, 2026-10-09): der
    # Einleitungstext behauptete bisher UNABHAENGIG von data["currency"]
    # immer "Schweizer Franken" -- fuer ein EUR-/USD-Mandat widersprach der
    # Fliesstext damit den (bereits korrekt dynamischen) Zahlen weiter unten.
    # _currency_intro_phrase() ist dieselbe Quelle wie _summary_metrics/
    # _cost_table (data["currency"]), kein zweiter Berechnungsweg.
    # H-291 §4 (Codex): fehlt die Waehrung oder ist sie kein ISO-Code, wird
    # daraus NICHT mehr still "CHF" -- Einleitung neutral, Betraege gesperrt.
    currency_for_intro = payload_currency(data)
    out: list[Any] = [
        Paragraph("FIDLEG KOSTENTRANSPARENZ", styles["kicker"]),
        Paragraph("Kostenausweis ex-ante", styles["h1"]),
        Spacer(1, 3 * mm),
        _rule(),
        Spacer(1, 5 * mm),
        Paragraph(
            "Voraussichtliche Kosten der empfohlenen Finanzdienstleistung "
            "und des Zielportfolios. Einmalige und laufende Kosten werden "
            f"getrennt sowie {_currency_intro_phrase(currency_for_intro)} und "
            "als Quote der Berechnungsbasis ausgewiesen.",
            _style(styles["body"], color=COLOR_INK_MUTED),
        ),
        Spacer(1, (2 if compact else 4) * mm),
    ]

    if data and data.get("evidence_status") == "blocked":
        # COST-SNAPSHOT-BINDING-001: ungueltiger Kostennachweis ist ein
        # ausgewiesener Fehler (rot), nicht "Daten ausstehend" und nie Zahlen.
        out.extend([
            _status_panel(
                "Kostennachweis ungültig",
                _first_warning(data),
                styles,
                color=COLOR_STATUS_ROT,
            ),
            Spacer(1, 5 * mm),
            _legal_note(styles),
        ])
        return out

    if not data or data.get("data_pending"):
        out.extend([
            _status_panel(
                "Daten ausstehend",
                _first_warning(data),
                styles,
                color=COLOR_STATUS_GELB,
            ),
            Spacer(1, 5 * mm),
            _legal_note(styles),
        ])
        return out

    # Bugfix 2026-08-07 (CEO/CFO/CIO-Audit): data["currency"] wird bereits von
    # services.cost_disclosure aus mandate.base_currency berechnet -- vorher
    # ignoriert, format_chf_rappen() zeigte fuer EUR-/USD-Mandate faelschlich
    # immer "CHF" im FIDLEG-Pflichtdokument.
    # H-291 §4 (Codex, kostenausweis.py:102): unbekannte oder fehlende
    # Waehrung ist ein offen ausgewiesener Fehler, nie ein CHF-Vorgabewert.
    currency = payload_currency(data)
    if currency is None:
        out.extend([
            _status_panel(
                CURRENCY_UNKNOWN_TITLE,
                CURRENCY_UNKNOWN_BODY,
                styles,
                color=COLOR_STATUS_ROT,
            ),
            Spacer(1, 5 * mm),
            _legal_note(styles),
        ])
        return out
    totals = data.get("totals") or {}
    # PK-33d (A1197c P2-1): die Fassung der Gebuehrenvereinbarung VOR den Zahlen,
    # gut lesbar (>= 9 pt), einmal im Dokument (nicht mehr im Kasten «Umfang»).
    reference = fee_agreement_reference_text(data)
    if reference:
        out.append(Paragraph(_escape(reference),
                             _style(styles["body"], color=COLOR_INK, size=9.5)))
        out.append(Spacer(1, (2 if compact else 3) * mm))
    out.append(_summary_metrics(data, totals, styles, currency=currency, compact=compact))
    out.append(Spacer(1, (3 if compact else 5) * mm))
    out.append(_cost_table(
        list(data.get("cost_items") or []),
        totals,
        styles,
        currency=currency,
        compact=compact,
        missing=not_disclosable_transaction_row(data),
        display=cost_display_amounts(data),
        asset_basis=data.get("advisory_wealth_rappen"),
    ))
    shown = cost_display_amounts(data)
    if shown and shown.get("hinweis"):  # H-318b P2-7: Fussnote zur Verteilung
        out.append(Spacer(1, 1.5 * mm))
        out.append(Paragraph(_escape(shown["hinweis"]), _style(styles["caption"], color=COLOR_INK_MUTED)))

    # AUDIT-2026-11 P1 (L1): Retrozession je Produkt -- eigener Baustein
    # (Abschnitt am Dateiende), rendert nichts ohne
    # payload["product_retrocessions"].
    out.extend(build_vat_flowables(data, styles, currency=currency, compact=compact))
    out.extend(build_fee_schedule_flowables(data, styles, compact=compact))
    out.extend(build_retrocession_flowables(data, styles, compact=compact))
    out.extend(build_cost_impact_flowables(data, styles, currency=currency, compact=compact))

    warnings = [str(item) for item in data.get("warnings") or [] if str(item).strip()]
    if warnings:
        out.append(Spacer(1, (1.5 if compact else 4) * mm))
        out.append(_assumptions_panel(warnings, styles, compact=compact))

    # H-329 N3: im Einzeldokument knapp, damit der Rechtliche Hinweis nicht
    # allein auf eine Folgeseite rutscht.
    out.append(Spacer(1, (2 if compact else 5) * mm))
    out.append(_legal_note(styles, compact=compact, with_scope=True, data=data))  # H-311 WM-13; fee6d: belegte Herkunft
    return out


# H-311 WM-13: der Ausweis nennt, welche Kostenarten er enthaelt und welche
# nicht -- er ist nicht «vollstaendig» im Sinn aller Kostenarten. Dieselben
# Saetze stehen im Reporting (reporting/src/pages/Kostenausweis.tsx,
# COST_SCOPE_*; Gleichheit per Test).
# fee6d: die Gebuehren nennen die belegte Herkunft des Laufs (Serverfeld
# ``scope_included`` aus core.customer_terms.cost_scope_included); ohne Feld
# (blockierter/aelterer Ausweis) unbelegt -- nie «gemäss Gebührenvereinbarung».
COST_SCOPE_INCLUDED = cost_scope_included(None)


def scope_included_text(data: dict | None) -> str:
    text = (data or {}).get("scope_included") if isinstance(data, dict) else None
    return str(text) if isinstance(text, str) and text.strip() else COST_SCOPE_INCLUDED


def fee_agreement_reference_text(data: dict | None) -> str:
    """PK-33b (A1197 F7): Verweis auf die Fassung (Serverfeld, sonst leer)."""
    text = (data or {}).get("fee_agreement_reference") if isinstance(data, dict) else None
    return str(text) if isinstance(text, str) and text.strip() else ""


def _scope_note_xml(data: dict | None = None) -> str:
    # PK-33d (A1197c P2-1): der Verweis auf die Fassung steht vor den Zahlen.
    return (
        f"<b>Umfang des Ausweises.</b> {_escape(scope_included_text(data))} "
        + f"{_escape(COST_SCOPE_NOT_CAPTURED)}"
    )


def _shown_amount(display: dict | None, key: str, totals: dict, currency: str) -> str:
    """H-318b: Total aus der gemeinsamen Anzeigeverteilung (Zeilen = Total)."""
    if display is None:
        return format_chf_rappen(totals.get(key), currency=currency)
    return _display_money(display, display[key], currency)


def _display_money(display: dict, value: Any, currency: str) -> str:
    if value is None:
        return format_chf_rappen(None, currency=currency)
    if display.get("decimals"):
        return format_amount_minor(int(value), currency, decimals=2)
    return format_chf_rappen(value, currency=currency)


def _summary_metrics(data: dict, totals: dict, styles, *, currency: str = "CHF", compact: bool) -> Table:
    # H-318b P0: ohne ausweisbare Transaktionskosten sind die Kacheln mit
    # einmaligen Kosten gekennzeichnet (nie eine stille Untergrenze).
    # PK-33e (A1197d Nachtrag): der Vermerk steht als eigene Zeile unter dem Betrag
    # (keine verschachtelte Klammer, kein Umbruch im Betrag).
    note = TOTAL_WITHOUT_TRANSACTION_TEXT if not_disclosable_transaction_row(data) else ""
    display = cost_display_amounts(data)
    metrics = [
        ("ANLAGEBASIS", format_chf_rappen(data.get("advisory_wealth_rappen"), currency=currency), ""),
        ("EINMALIG", _shown_amount(display, "one_time_rappen", totals, currency), note),
        ("LAUFEND P.A.", _shown_amount(display, "annual_rappen", totals, currency), ""),
        ("ERSTES JAHR", _shown_amount(display, "first_year_rappen", totals, currency), note),
    ]
    cells = []
    for label, value, remark in metrics:
        rows = [[
            Paragraph(_escape(label), _style(
                styles["micro"], font=FONT_SANS_BOLD, color=COLOR_INK_SUBTLE,
            )),
        ], [
            Paragraph(_escape(value), _style(
                styles["body"], font=FONT_SANS_BOLD, color=COLOR_INK, size=12,
            )),
        ]]
        if remark:
            rows.append([Paragraph(_escape(remark), _style(styles["micro"], color=COLOR_INK_SUBTLE))])
        cells.append(Table(rows, colWidths=[_inner_width() * 0.225]))
    table = Table([cells], colWidths=[_inner_width() * 0.225] * 4)
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), COLOR_CANVAS_SUBTLE),
        ("BOX", (0, 0), (-1, -1), 0.4, COLOR_RULE),
        ("INNERGRID", (0, 0), (-1, -1), 0.3, COLOR_RULE),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 8),
        ("RIGHTPADDING", (0, 0), (-1, -1), 8),
        ("TOPPADDING", (0, 0), (-1, -1), 5 if compact else 7),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 5 if compact else 7),
    ]))
    return table


def _cost_table(
    items: list[dict[str, Any]],
    totals: dict,
    styles,
    *,
    currency: str = "CHF",
    compact: bool,
    missing: dict | None = None,
    display: dict | None = None,
    asset_basis: Any = None,
) -> Table:
    rows: list[list[Any]] = [[
        _th("Kostenart", styles),
        _th("Turnus", styles),
        _th("Satz", styles),
        _th("Betrag", styles),
        _th("Berechnungsbasis", styles),
    ]]
    for index, item in enumerate(items):
        label = str(item.get("label") or item.get("category") or "Kosten")
        if item.get("is_estimate"):
            label += " *"
        rows.append([
            Paragraph(_escape(label), _style(styles["caption"], color=COLOR_INK)),
            Paragraph(_escape(_frequency_label(item.get("frequency"))), _style(
                styles["caption"], color=COLOR_INK_MUTED,
            )),
            Paragraph(_escape(format_bps_as_pct(cost_row_rate_bps(item, asset_basis), decimals=2)), _style(
                styles["caption_tabular"], color=COLOR_INK,
            )),
            Paragraph(_escape(
                format_chf_rappen(item.get("amount_rappen"), currency=currency) if display is None
                else _display_money(display, display["items"][index], currency)), _style(
                styles["caption_tabular"], color=COLOR_INK,
            )),
            Paragraph(_escape("; ".join(t for t in (cost_row_basis_text(item),
                                                     cost_rate_rounding_note(item)) if t)), _style(
                styles["micro"], color=COLOR_INK_SUBTLE,
            )),
        ])

    missing_row = None
    if missing:
        # H-318b P0: nicht ausweisbare Transaktionskosten als Zeile, nie CHF 0.
        # PK-33f (A1197e P3-2): Satz und Betrag in EINER Zelle (SPAN) -- der
        # Vermerk steht einmal und bricht nicht mitten im Wort um.
        missing_row = len(rows)
        rows.append([
            Paragraph(_escape(missing["label"]), _style(styles["caption"], color=COLOR_INK)),
            Paragraph(_escape(_frequency_label(missing["frequency"])), _style(
                styles["caption"], color=COLOR_INK_MUTED,
            )),
            Paragraph(_escape(NOT_DISCLOSABLE_TEXT), _style(styles["caption_tabular"], color=COLOR_INK)),
            "",
            Paragraph(_escape(missing["ground_text"] or missing["basis_label"]),
                      _style(styles["micro"], color=COLOR_INK_SUBTLE)),
        ])
    suffix = f" {TOTAL_WITHOUT_TRANSACTION_TEXT}" if missing else ""
    rows.extend([
        _total_row(
            "Total einmalige Kosten" + suffix,
            totals.get("one_time_bps"),
            (totals.get("one_time_rappen") if display is None
             else _display_money(display, display["one_time_rappen"], currency)),
            styles,
            currency=currency,
            strong=False,
        ),
        _total_row(
            "Total laufende Kosten p.a.",
            totals.get("annual_bps"),
            (totals.get("annual_rappen") if display is None
             else _display_money(display, display["annual_rappen"], currency)),
            styles,
            currency=currency,
            strong=False,
        ),
        _total_row(
            "Gesamtkosten im ersten Jahr" + suffix,
            totals.get("first_year_bps"),
            (totals.get("first_year_rappen") if display is None
             else _display_money(display, display["first_year_rappen"], currency)),
            styles,
            currency=currency,
            strong=True,
        ),
    ])

    widths = [
        _inner_width() * 0.33,
        _inner_width() * 0.12,
        _inner_width() * 0.12,
        _inner_width() * 0.18,
        _inner_width() * 0.25,
    ]
    table = Table(rows, colWidths=widths, repeatRows=1)
    last = len(rows) - 1
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), COLOR_INK),
        ("TEXTCOLOR", (0, 0), (-1, 0), HexColor("#FFFFFF")),
        ("LINEBELOW", (0, 0), (-1, 0), 0.7, COLOR_INK),
        ("LINEBELOW", (0, 1), (-1, last - 3), 0.3, COLOR_RULE),
        ("LINEABOVE", (0, last - 2), (-1, last - 2), 0.8, COLOR_RULE),
        ("BACKGROUND", (0, last - 2), (-1, last - 1), COLOR_CANVAS_SUBTLE),
        ("BACKGROUND", (0, last), (-1, last), HexColor("#E8EFEA")),
        ("LINEABOVE", (0, last), (-1, last), 0.9, COLOR_STATUS_GRUEN),
        ("SPAN", (0, last - 2), (1, last - 2)),
        ("SPAN", (0, last - 1), (1, last - 1)),
        ("SPAN", (0, last), (1, last)),
        ("ALIGN", (2, 1), (3, -1), "RIGHT"),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("LEFTPADDING", (0, 0), (-1, -1), 6),
        ("RIGHTPADDING", (0, 0), (-1, -1), 6),
        ("TOPPADDING", (0, 0), (-1, -1), 4 if compact else 6),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4 if compact else 6),
        *([("SPAN", (2, missing_row), (3, missing_row))] if missing_row is not None else []),
    ]))
    return table


def _total_row(label: str, bps: Any, amount: Any, styles, *, currency: str = "CHF", strong: bool) -> list[Any]:
    font = FONT_SANS_BOLD if strong else FONT_SANS
    return [
        Paragraph(_escape(label), _style(styles["caption"], font=font, color=COLOR_INK)),
        "",
        Paragraph(_escape(format_bps_as_pct(bps, decimals=2)), _style(
            styles["caption_tabular"], font=font, color=COLOR_INK,
        )),
        # H-318b: ein bereits ausgewiesener Betrag (Anzeigeverteilung) kommt als Text.
        Paragraph(_escape(amount if isinstance(amount, str) else format_chf_rappen(amount, currency=currency)), _style(
            styles["caption_tabular"], font=font, color=COLOR_INK,
        )),
        Paragraph(
            "Quote bezogen auf das Beratungsvermögen",
            _style(styles["micro"], color=COLOR_INK_SUBTLE),
        ),
    ]


def _assumptions_panel(warnings: list[str], styles, *, compact: bool) -> Table:
    body = [
        Paragraph(
            "ANNAHMEN UND DATENQUALITÄT",
            _style(styles["micro"], font=FONT_SANS_BOLD, color=COLOR_INK_SUBTLE),
        )
    ]
    for warning in warnings[:5]:
        body.append(Paragraph(
            f"- {_escape(warning)}",
            _style(styles["caption"], color=COLOR_INK_MUTED),
        ))
    table = Table([[body]], colWidths=[_inner_width()])
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), HexColor("#F7F4EA")),
        ("BOX", (0, 0), (-1, -1), 0.5, COLOR_GOLD),
        ("LEFTPADDING", (0, 0), (-1, -1), 10),
        ("RIGHTPADDING", (0, 0), (-1, -1), 10),
        ("TOPPADDING", (0, 0), (-1, -1), 5 if compact else 8),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 5 if compact else 8),
    ]))
    return table


def _legal_note(styles, *, compact: bool = False, with_scope: bool = False, data: dict | None = None) -> Table:
    text = (
        "<b>Rechtlicher Hinweis.</b> Dieser Ex-ante-Kostenausweis ist eine "
        "vorausschauende Berechnung gemäss Art. 8 und 9 FIDLEG sowie Art. 8 "
        "und 14 FIDLEV. Nicht im Voraus exakt bestimmbare Kosten werden "
        "annäherungsweise ausgewiesen. Tatsächliche Kosten können aufgrund "
        "von Anlagevolumen, Haltedauer, Transaktionen, Kursen, Spreads, "
        "Courtagen, Börsenabgaben, Währungsumrechnungen, Steuern sowie "
        "Gebühren beteiligter Dritter abweichen. Massgeblich bleiben die "
        "Vertragsunterlagen, Preislisten, Basisinformationsblätter und "
        "Prospekte. Der Ausweis ersetzt keine Ex-post-Kostenabrechnung."
    )
    content = Paragraph(text, _style(styles["caption"], color=COLOR_INK_MUTED))
    cell: Any = content
    if with_scope:
        # H-311 WM-13: Umfang im selben Kasten und in derselben Zelle (kein
        # zusaetzlicher Block, die Seitenzahl des Ausweises bleibt).
        cell = [Paragraph(_scope_note_xml(data), _style(styles["micro"], color=COLOR_INK_MUTED)), content]
    table = Table([[cell]], colWidths=[_inner_width()])
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), COLOR_CANVAS_SUBTLE),
        ("LINEABOVE", (0, 0), (-1, 0), 0.7, COLOR_ACCENT),
        ("LEFTPADDING", (0, 0), (-1, -1), 9),
        ("RIGHTPADDING", (0, 0), (-1, -1), 9),
        ("TOPPADDING", (0, 0), (-1, -1), 5 if compact else 8),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 5 if compact else 8),
    ]))
    return KeepTogether([table])


def _status_panel(title: str, body: str, styles, *, color) -> Table:
    table = Table([[
        Paragraph(_escape(title), _style(
            styles["body"], font=FONT_SANS_BOLD, color=COLOR_INK,
        )),
        Paragraph(_escape(body), _style(styles["caption"], color=COLOR_INK_MUTED)),
    ]], colWidths=[_inner_width() * 0.23, _inner_width() * 0.77])
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), COLOR_CANVAS_SUBTLE),
        ("LINEBEFORE", (0, 0), (0, -1), 3, color),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 9),
        ("RIGHTPADDING", (0, 0), (-1, -1), 9),
        ("TOPPADDING", (0, 0), (-1, -1), 9),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 9),
    ]))
    return table


def _th(text: str, styles) -> Paragraph:
    return Paragraph(_escape(text), _style(
        styles["micro"], font=FONT_SANS_BOLD, color=HexColor("#FFFFFF"),
    ))


def _frequency_label(value: Any) -> str:
    return {
        "einmalig": "einmalig",
        "jährlich": "jährlich",
    }.get(str(value or ""), str(value or "—"))


# CERT-COST-PUBLICATION-001 (COST-RENDER-SEMANTICS-001): ISO-4217-Code ->
# deutsche Waehrungsbezeichnung fuer den Fliesstext. Nur Formatierung, keine
# neue Kostenberechnung -- unbekannte Codes fallen ehrlich auf den Code
# selbst zurueck statt eine falsche Waehrung zu behaupten.
_CURRENCY_NAMES_DE: dict[str, str] = {
    "CHF": "Schweizer Franken",
    "EUR": "Euro",
    "USD": "US-Dollar",
    "GBP": "britischen Pfund",
    "JPY": "japanischen Yen",
}


_ISO_CURRENCY = re.compile(r"[A-Z]{3}")

CURRENCY_UNKNOWN_TITLE = "Währung unbekannt"
CURRENCY_UNKNOWN_BODY = (
    "Für diesen Kostenausweis ist keine gültige Währung hinterlegt. "
    "Ohne bekannte Währung werden keine Beträge ausgewiesen."
)


def payload_currency(data: dict[str, Any] | None) -> str | None:
    """ISO-Waehrung des Kostennachweises oder ``None`` (unbekannt/fehlend).

    H-291 §4: kein stiller CHF-Vorgabewert. Der Nachweis traegt die
    Mandatswaehrung (services.cost_disclosure); fehlt sie, wird sie hier nicht
    erfunden.
    """
    raw = (data or {}).get("currency")
    if raw is None or isinstance(raw, bool):
        return None
    text = str(raw).upper().strip()
    return text if _ISO_CURRENCY.fullmatch(text) else None


def _currency_intro_phrase(currency: str | None) -> str:
    if currency is None:
        return "in der Mandatswährung"
    name = _CURRENCY_NAMES_DE.get(currency)
    if name:
        return f"in {name}"
    return f"in {currency}"


def _first_warning(data: dict) -> str:
    warnings = list(data.get("warnings") or [])
    return str(warnings[0]) if warnings else "Kostenbasis ist noch nicht vollständig."


def _rule() -> Table:
    table = Table([[""]], colWidths=[_inner_width()], rowHeights=[0.5])
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), COLOR_RULE),
        ("LEFTPADDING", (0, 0), (-1, -1), 0),
        ("RIGHTPADDING", (0, 0), (-1, -1), 0),
        ("TOPPADDING", (0, 0), (-1, -1), 0),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
    ]))
    return table


def _inner_width() -> float:
    page_width, _ = PAGE_SIZE
    return page_width - MARGIN_LEFT - MARGIN_RIGHT


def _style(
    base: ParagraphStyle,
    *,
    font: str | None = None,
    color=None,
    size: float | None = None,
) -> ParagraphStyle:
    return ParagraphStyle(
        f"{base.name}CostDisclosure{font or ''}{size or ''}",
        parent=base,
        fontName=font or base.fontName or FONT_SANS,
        textColor=color or base.textColor,
        fontSize=size or base.fontSize,
        leading=(size + 3) if size else base.leading,
        spaceBefore=0,
        spaceAfter=0,
    )


def _escape(value: Any) -> str:
    return (
        customer_term(str(value if value is not None else "—"))
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )


# ===========================================================================
# AUDIT-2026-11 P1 (L1): Retrozessionen je empfohlenem Produkt (Art. 26 FIDLEG).
# Abgegrenzter Baustein; Daten nur aus payload["product_retrocessions"]
# (services/cost_disclosure.py, Abschnitt P1). Fehlt der Schluessel (Nachweis
# vor P1 eingefroren oder Ausweis ohne Produktbezug), rendert er nichts.
# ===========================================================================

RETROCESSION_TITLE = "Vergütungen von Dritten (Retrozessionen) je Produkt"


def build_retrocession_flowables(
    data: dict[str, Any] | None,
    styles,
    *,
    compact: bool = False,
) -> list[Any]:
    disclosure = (data or {}).get("product_retrocessions")
    if not isinstance(disclosure, dict):
        return []
    lines = [line for line in disclosure.get("lines") or [] if isinstance(line, dict)]
    if not lines:
        return []
    currency = payload_currency(data)
    if currency is None:
        # H-291 §4: Retrozessionsbetraege nie in einer erfundenen Waehrung.
        return [
            Spacer(1, (2 if compact else 4) * mm),
            Paragraph(
                _escape(f"{RETROCESSION_TITLE}: {CURRENCY_UNKNOWN_TITLE}. {CURRENCY_UNKNOWN_BODY}"),
                _retro_style(styles["micro"], color=COLOR_INK_MUTED),
            ),
        ]

    rows: list[list[Any]] = [[
        _th("Produkt", styles),
        _th("ISIN", styles),
        _th("Satz p.a.", styles),
        _th("Betrag p.a.", styles),
        _th("Behandlung", styles),
    ]]
    flagged_rows: list[int] = []
    for index, line in enumerate(lines, start=1):
        status = str(line.get("status") or "unknown")
        if status == "unknown":
            rate_text, amount_text = "unbekannt", "unbekannt"
        elif status == "none":
            rate_text, amount_text = "keine", "—"
        else:
            rate_text = format_bps_as_pct(line.get("rate_bps"), decimals=2)
            amount_text = "geschätzt " + _retro_amount(line.get("estimated_annual_rappen"), currency=currency)
            # N-861-3: bei einer Mandatszeile beide Betraege klar beschriften
            # (Schaetzung aus dem Produktsatz vs. im Mandat aufgeklaert).
            if line.get("covered_by_mandate_entry") and line.get("mandate_disclosed_rappen"):
                amount_text += " / aufgeklärt " + _retro_amount(
                    line.get("mandate_disclosed_rappen"), currency=currency,
                )
            # N-861-8: einmalig/ohne Frequenz offengelegt ist keine Aufklaerung
            # einer laufenden Retrozession.
            if line.get("mandate_disclosed_other_rappen"):
                amount_text += (
                    " / offengelegt (einmalig bzw. ohne Frequenz) "
                    + _retro_amount(line.get("mandate_disclosed_other_rappen"), currency=currency)
                    + ", deckt die jährliche Retrozession nicht"
                )
        if status == "unknown" or line.get("requires_resolution"):
            flagged_rows.append(index)
        rows.append([
            Paragraph(_escape(line.get("product_name") or "Produkt"), _retro_style(styles["caption"], color=COLOR_INK)),
            Paragraph(_escape(line.get("isin") or "fehlt"), _retro_style(styles["micro"], color=COLOR_INK_SUBTLE)),
            Paragraph(_escape(rate_text), _retro_style(styles["caption_tabular"], color=COLOR_INK)),
            Paragraph(_escape(amount_text), _retro_style(styles["caption_tabular"], color=COLOR_INK)),
            Paragraph(_escape(line.get("treatment_label") or "—"), _retro_style(styles["micro"], color=COLOR_INK_MUTED)),
        ])
    width = _inner_width()
    table = Table(
        rows,
        colWidths=[width * 0.30, width * 0.15, width * 0.11, width * 0.16, width * 0.28],
        repeatRows=1,
    )
    style_cmds = [
        ("BACKGROUND", (0, 0), (-1, 0), COLOR_INK),
        ("LINEBELOW", (0, 1), (-1, -1), 0.3, COLOR_RULE),
        ("ALIGN", (2, 1), (3, -1), "RIGHT"),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("LEFTPADDING", (0, 0), (-1, -1), 6),
        ("RIGHTPADDING", (0, 0), (-1, -1), 6),
        ("TOPPADDING", (0, 0), (-1, -1), 3 if compact else 5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3 if compact else 5),
    ]
    for row_index in flagged_rows:
        line = lines[row_index - 1]
        color = COLOR_STATUS_ROT if line.get("requires_resolution") else COLOR_STATUS_GELB
        style_cmds.append(("LINEBEFORE", (0, row_index), (0, row_index), 2.5, color))
    table.setStyle(TableStyle(style_cmds))

    note = (
        "Vergütungen, die Ihr Finanzdienstleister von Dritten im Zusammenhang mit den "
        "empfohlenen Produkten erhält, stehen grundsätzlich Ihnen zu. Sie dürfen nur behalten "
        "werden, wenn Sie nach Aufklärung über Art und Umfang ausdrücklich verzichtet "
        "haben (Art. 26 FIDLEG; Art. 400 OR; BGE 132 III 460 und 137 III 393). Die Beträge "
        "sind Teil der Produktkosten (TER) und nicht zusätzlich im Total enthalten. "
        "Betrag p.a.: «geschätzt» = Satz × investiertes Volumen; «aufgeklärt» = der Ihnen "
        "im Mandat jährlich offengelegte Betrag; beide auf Rappen genau. «unbekannt» heisst: "
        "der Satz ist nicht erfasst; das Produkt gilt nicht als retrozessionsfrei."
    )
    # PK-33f (A1197e P2-1): die Ueberschrift nie allein am Seitenende; die
    # Tabelle fliesst mit wiederholtem Kopf weiter (kein keepWithNext).
    return guard_headings([
        Spacer(1, (2 if compact else 4) * mm),
        Paragraph(
            _escape(RETROCESSION_TITLE.upper()),
            _retro_style(styles["micro"], font=FONT_SANS_BOLD, color=COLOR_INK_SUBTLE, name="AresRetroHeading"),
        ),
        Spacer(1, 1.5 * mm),
        table,
        Spacer(1, 1.5 * mm),
        Paragraph(_escape(note), _retro_style(styles["micro"], color=COLOR_INK_MUTED)),
    ])


def _retro_amount(rappen: Any, *, currency: str = "CHF") -> str:
    """N-861-12: Retro-Betraege immer mit zwei Nachkommastellen. Sonst
    stuenden bei Teil-Deckung zwei gleich gerundete Betraege (z.B. CHF 500
    "geschaetzt" und CHF 500 "aufgeklaert" bei 499.99) neben "deckt nur einen
    Teil" -- ein Widerspruch im Kundendokument."""
    if rappen is None:
        return "—"
    try:
        value = int(rappen)
    except (TypeError, ValueError):
        return "—"
    unit = str(currency or "CHF").upper().strip() or "CHF"
    return format_amount_minor(value, unit, decimals=2)


def _retro_style(base: ParagraphStyle, *, font: str | None = None, color=None,
                 name: str | None = None) -> ParagraphStyle:
    return ParagraphStyle(
        name or f"{base.name}Retrocession{font or ''}",
        parent=base,
        fontName=font or base.fontName or FONT_SANS,
        textColor=color or base.textColor,
        spaceBefore=0,
        spaceAfter=0,
    )


# ── K-25c: Mehrwertsteuer auf Dienstleistungskosten (netto / MWST / brutto) ──
# Rendert nichts ohne payload["vat"] (Firma nicht steuerpflichtig). Rechnet
# nichts neu: die Betraege kommen aus services.cost_disclosure.

VAT_TITLE = "Mehrwertsteuer auf Dienstleistungskosten"


def build_vat_flowables(
    data: dict[str, Any] | None,
    styles,
    *,
    currency: str,
    compact: bool = False,
) -> list[Any]:
    # Waehrung kommt vom Aufrufer (data["currency"] aus mandate.base_currency,
    # wie Kennzahlen und Kostentabelle) -- kein eigener Vorgabewert.
    vat = (data or {}).get("vat")
    if not isinstance(vat, dict) or vat.get("rate_bps") is None:
        return []
    rows: list[list[Any]] = [[
        _th("Dienstleistungskosten", styles),
        _th("Netto (exkl. MWST)", styles),
        _th("MWST " + vat_rate_text(vat.get("rate_bps")), styles),  # PK-33c: ein Format «8.1 %»
        _th("Brutto (inkl. MWST)", styles),
    ]]
    for key, label in (("annual", "Laufend p.a."), ("one_time", "Einmalig")):
        part = vat.get(key)
        if not isinstance(part, dict) or not part.get("net_rappen"):
            continue
        rows.append([
            Paragraph(_escape(label), _retro_style(styles["caption"], color=COLOR_INK)),
            *[
                Paragraph(
                    _escape(_retro_amount(part.get(field), currency=currency)),
                    _retro_style(styles["caption_tabular"], color=COLOR_INK),
                )
                for field in ("net_rappen", "vat_rappen", "gross_rappen")
            ],
        ])
    if len(rows) == 1:
        return []
    width = _inner_width()
    table = Table(rows, colWidths=[width * 0.31, width * 0.23, width * 0.23, width * 0.23], repeatRows=1)
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), COLOR_INK),
        ("LINEBELOW", (0, 1), (-1, -1), 0.3, COLOR_RULE),
        ("ALIGN", (1, 1), (3, -1), "RIGHT"),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("LEFTPADDING", (0, 0), (-1, -1), 6),
        ("RIGHTPADDING", (0, 0), (-1, -1), 6),
        ("TOPPADDING", (0, 0), (-1, -1), 3 if compact else 5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3 if compact else 5),
    ]))
    note = (
        "Die Gebührensätze Ihres Finanzdienstleisters verstehen sich ohne Mehrwertsteuer. "
        "Die Mehrwertsteuer ist oben als eigene Zeile ausgewiesen und in den Totalen enthalten. "
        "Produktkosten (TER) und Transaktionskosten sind hier nicht Bemessungsgrundlage."
    )
    # H-324 P2-5: Ueberschrift nie allein am Seitenfuss (mit Tabelle zusammen).
    return [
        Spacer(1, (2 if compact else 4) * mm),
        KeepTogether([
            Paragraph(
                _escape(VAT_TITLE.upper()),
                _retro_style(styles["micro"], font=FONT_SANS_BOLD, color=COLOR_INK_SUBTLE),
            ),
            Spacer(1, 1.5 * mm),
            table,
            Spacer(1, 1.5 * mm),
            Paragraph(_escape(note), _retro_style(styles["micro"], color=COLOR_INK_MUTED)),
        ]),
    ]


# ---------------------------------------------------------------------------
# H-314 W4-3: Gebuehrenstaffel und Wirkung der Kosten ueber die Zeit. Die
# Zellen und Texte kommen fertig aus ``cost_impact_over_time`` bzw.
# ``fee_schedule`` (services.cost_disclosure); hier wird nichts gerechnet.
# ---------------------------------------------------------------------------
def build_fee_schedule_flowables(data: dict[str, Any] | None, styles, *, compact: bool = False) -> list[Any]:
    schedule = (data or {}).get("fee_schedule")
    if not isinstance(schedule, dict) or not schedule.get("texts"):
        return []
    return [
        Spacer(1, (2 if compact else 3) * mm),
        Paragraph(
            _escape(" ".join(str(t) for t in schedule["texts"])),
            _retro_style(styles["caption"], color=COLOR_INK),
        ),
    ]


def build_cost_impact_flowables(
    data: dict[str, Any] | None,
    styles,
    *,
    currency: str,
    compact: bool = False,
) -> list[Any]:
    data = data or {}
    block = data.get("cost_impact_over_time")
    title = Paragraph(
        _escape(COST_IMPACT_TITLE.upper()),
        _retro_style(styles["micro"], font=FONT_SANS_BOLD, color=COLOR_INK_SUBTLE),
    )
    if not isinstance(block, dict):
        note = data.get("cost_impact_note")
        if not note:
            return []
        return [
            Spacer(1, (2 if compact else 4) * mm),
            KeepTogether([title, Spacer(1, 1.5 * mm),
                          Paragraph(_escape(note), _retro_style(styles["caption"], color=COLOR_INK_MUTED))]),
        ]
    columns = list(block.get("columns") or [])
    if columns:
        columns[1] = f"{columns[1]} ({currency})"
        columns[2] = f"{columns[2]} ({currency})"
        columns[3] = f"{columns[3]} ({currency})"
        columns[4] = f"{columns[4]} ({currency})"
    rows: list[list[Any]] = [[_th(c, styles) for c in columns]]
    for row in block.get("rows") or []:
        rows.append([
            Paragraph(_escape(cell), _retro_style(styles["caption_tabular"], color=COLOR_INK))
            for cell in row.get("cells") or []
        ])
    parts: list[Any] = [title, Spacer(1, 1.5 * mm)]
    if block.get("intro"):
        parts += [Paragraph(_escape(block["intro"]), _retro_style(styles["caption"], color=COLOR_INK)),
                  Spacer(1, 1.5 * mm)]
    if len(rows) > 1:
        width = _inner_width()
        table = Table(rows, colWidths=[width * 0.08] + [width * 0.19] * 4 + [width * 0.16], repeatRows=1)
        table.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), COLOR_INK),
            ("LINEBELOW", (0, 1), (-1, -1), 0.3, COLOR_RULE),
            ("ALIGN", (0, 1), (-1, -1), "RIGHT"),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("LEFTPADDING", (0, 0), (-1, -1), 5),
            ("RIGHTPADDING", (0, 0), (-1, -1), 5),
            ("TOPPADDING", (0, 0), (-1, -1), 3 if compact else 4),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 3 if compact else 4),
        ]))
        parts += [table, Spacer(1, 1.5 * mm)]
    # H-324 P2-5: Hinweise gegliedert (je Hinweis eine Zeile), keine Textwand.
    # H-329 N3: zusammengehalten nur Titel, Einleitung und Tabelle; die Hinweise
    # fliessen, damit kein ganzer Block eine fast leere Folgeseite erzwingt.
    notes = [Paragraph("– " + _escape(note), _retro_style(styles["micro"], color=COLOR_INK_MUTED))
             for note in (str(n) for n in block.get("notes") or [] if str(n).strip())]
    return [Spacer(1, (2 if compact else 4) * mm), KeepTogether(parts), *notes]
