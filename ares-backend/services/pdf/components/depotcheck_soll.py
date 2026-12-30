"""Visual building blocks for the depot check: today's depot (IST, H-306
AUD-DC-02) and the recommended target portfolio (SOLL)."""
from __future__ import annotations

from collections.abc import Mapping, Sequence

from reportlab.graphics.shapes import Drawing, Line, Rect, String
from reportlab.lib import colors
from reportlab.lib.units import mm
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.platypus import Paragraph, Table, TableStyle

from core.depletion_display import depleted, not_meaningful_text
from core.bucket_apportionment import exposure_rows
from core.customer_terms import (  # W4h Runde 2: bucket_band_statements
    HORIZON_RISK_PROFILE_LABEL,  # C-H355-01
    frequency_label,  # W4h3
    years_text,
    risk_horizon_text,  # W4h4
    bucket_band_statements,
    band_shown_bounds,  # W4h4
    band_range_text,  # W4h4
    EXPOSURE_ROW_TERMS,
    MAX_DRAWDOWN_SIMULATED_LABEL,
    VAR_LABEL,
    IST_DEPOT_LABEL,  # W4h4
    RISK_KPI_DECIMALS,
    VOLATILITY_MODEL_LABEL,
    NOT_DISCLOSABLE_TEXT,
    STRESS_BUCKET_LABELS,
    cost_display_amounts,
    cost_rate_rounding_note,
    cost_total_label,
    depot_check_view,
    not_disclosable_transaction_row,
)
from services.pdf.components.header import _esc
from core.presentation_rounding import (
    allocation_pct_texts,
    format_amount_minor,
    format_bps_as_pct,
    format_bps_loss_pct,
    format_decimal,
    format_pp_bps,
    sub_allocation_pct_texts,
)
from services.pdf.styles import (
    BUCKET_COLORS,
    COLOR_BORDER,
    COLOR_TABLE_HEADER_BG,
    COLOR_TEXT,
    COLOR_TEXT_LIGHT,
    FONT_BOLD,
    FONT_DEFAULT,
    FONT_SIZE_TABLE,
    FONT_SIZE_TABLE_HEADER,
    PAGE_SIZE,
    asset_class_color,
    asset_class_label,
)

BUCKET_ORDER = ("equities", "bonds", "real_estate", "alternatives", "liquidity")
_FRAME_PADDING = 12  # pt, links und rechts je 6 pt (reportlab Frame)


def make_target_allocation_bars(
    allocation_bps: Mapping[str, int],
    bands_bps: Mapping[str, Sequence[int]] | None = None,
    *,
    width_mm: float | None = None,
    row_height_mm: float = 13.0,
) -> Drawing:
    """Horizontal target bars with a quiet min/max range marker."""
    items = [
        (bucket, int(allocation_bps.get(bucket, 0) or 0))
        for bucket in BUCKET_ORDER
        if int(allocation_bps.get(bucket, 0) or 0) > 0
    ]
    page_width, _ = PAGE_SIZE
    # H-306 AUD-DC-14: Zeichnungen stehen im Rahmen mit 6 pt Innenabstand je
    # Seite; ohne Abzug ragte der Prozentwert rechts ueber den Satzspiegel.
    width = (width_mm * mm) if width_mm else page_width - 24 * mm - _FRAME_PADDING
    row_h = max(8.0, float(row_height_mm)) * mm
    height = max(28 * mm, 10 * mm + row_h * max(1, len(items)))
    drawing = Drawing(width, height)
    if not items:
        drawing.add(String(
            width / 2,
            height / 2,
            "Noch keine Zielallokation berechnet.",
            textAnchor="middle",
            fontName=FONT_DEFAULT,
            fontSize=9,
            fillColor=COLOR_TEXT_LIGHT,
        ))
        return drawing

    label_w = 39 * mm
    value_w = 20 * mm
    bar_x = label_w
    bar_w = width - label_w - value_w
    shown = allocation_pct_texts(dict(items))  # G7 N-894-02: Summe 100.0 %
    for index, (bucket, bps) in enumerate(items):
        y = height - 12 * mm - index * row_h
        drawing.add(String(
            0,
            y + 2.5,
            dc_bucket_label(bucket),
            fontName=FONT_BOLD,
            fontSize=8.5,
            fillColor=COLOR_TEXT,
        ))
        drawing.add(Rect(
            bar_x,
            y,
            bar_w,
            5.5 * mm,
            fillColor=colors.HexColor("#eef2f6"),
            strokeColor=None,
        ))
        band = (bands_bps or {}).get(bucket)
        if band and len(band) >= 2:
            low = max(0, min(10000, int(band[0] or 0)))
            high = max(low, min(10000, int(band[1] or 0)))
            low_x = bar_x + bar_w * low / 10000
            high_x = bar_x + bar_w * high / 10000
            drawing.add(Rect(
                low_x,
                y,
                max(1, high_x - low_x),
                5.5 * mm,
                fillColor=colors.HexColor("#dbe4ee"),
                strokeColor=None,
            ))
        drawing.add(Rect(
            bar_x,
            y,
            bar_w * min(10000, max(0, bps)) / 10000,
            5.5 * mm,
            fillColor=asset_class_color(bucket),
            strokeColor=None,
        ))
        drawing.add(String(
            width,
            y + 2.5,
            shown.get(bucket, format_bps_as_pct(bps, decimals=1)),
            textAnchor="end",
            fontName=FONT_BOLD,
            fontSize=9,
            fillColor=COLOR_TEXT,
        ))
    drawing.add(String(
        bar_x,
        1.5 * mm,
        "Farbiger Balken = Zielquote; heller Bereich = dokumentierte Bandbreite",
        fontName=FONT_DEFAULT,
        fontSize=7,
        fillColor=COLOR_TEXT_LIGHT,
    ))
    return drawing


def make_sub_allocation_table(rows: list[dict], base_currency: str = "CHF") -> Table:
    data = [["Hauptanlageklasse", "Subanlageklasse", "Produkte", "Zielquote", "Zielbetrag"]]
    # G7 N-894-02: Unterklassen je Klasse auf den apportionierten Klassenwert.
    by_class: dict[str, dict[str, int]] = {}
    for item in rows:
        cls = str(item.get("asset_class") or "")
        sub = str(item.get("sub_asset_class") or "-")
        by_class.setdefault(cls, {})[sub] = by_class.get(cls, {}).get(sub, 0) + int(item.get("weight_bps", 0) or 0)
    sub_text = _sub_pct_texts(by_class)
    for item in rows:
        data.append([
            Paragraph(
                f'<font name="{FONT_BOLD}">{_esc(dc_bucket_label(item.get("asset_class")))}</font>',
                _cell_style(),
            ),
            Paragraph(_esc(item.get("sub_asset_class") or "-"), _cell_style()),
            str(int(item.get("products", 0) or 0)),
            sub_text.get(str(item.get("asset_class") or ""), {}).get(str(item.get("sub_asset_class") or "-"),
                                                                    format_bps_as_pct(int(item.get("weight_bps", 0) or 0), decimals=1)),
            _format_amount(int(item.get("amount_rappen", 0) or 0), base_currency),
        ])
    if len(data) == 1:
        # PDF-RUN-RESOLVER-001: expliziter Marker statt stiller Leere.
        data.append(["-", "Keine aktuelle Produktempfehlung für die gültige Asset Allocation.", "-", "-", "-"])
    return _styled_table(data, [0.19, 0.36, 0.10, 0.14, 0.21], right_from=2)


def _sub_pct_texts(by_class: Mapping[str, Mapping[str, int]]) -> dict[str, dict[str, str]]:
    """Anzeige je Unterklasse, summiert auf den apportionierten Klassenwert."""
    class_text = allocation_pct_texts({c: sum(v.values()) for c, v in by_class.items() if sum(v.values()) > 0})
    return {c: sub_allocation_pct_texts(class_text[c], v, sum(v.values()))
            for c, v in by_class.items() if c in class_text}


def position_pct_texts(positions: list[dict]) -> list[str | None]:
    """H-318b P2-3: Anzeige je Zielposition, summiert auf den Wert ihrer
    Unterklasse in der Subanlageklassen-Tabelle (dieselbe Apportionierung:
    Klasse -> Unterklasse -> Position). Eine Position, die allein eine
    Unterklasse bildet, zeigt so exakt denselben Prozentwert wie dort."""
    by_class: dict[str, dict[str, int]] = {}
    for item in positions:
        cls = str(item.get("asset_class") or "").strip()
        sub = str(item.get("sub_asset_class") or "").strip() or "Nicht spezifiziert"
        if cls:
            by_class.setdefault(cls, {})[sub] = by_class.get(cls, {}).get(sub, 0) + int(item.get("weight_bps", 0) or 0)
    sub_text = _sub_pct_texts(by_class)
    members: dict[tuple[str, str], dict[int, int]] = {}
    for index, item in enumerate(positions):
        cls = str(item.get("asset_class") or "").strip()
        sub = str(item.get("sub_asset_class") or "").strip() or "Nicht spezifiziert"
        if cls in sub_text and sub in sub_text[cls]:
            members.setdefault((cls, sub), {})[index] = int(item.get("weight_bps", 0) or 0)
    out: list[str | None] = [None] * len(positions)
    for (cls, sub), weights in members.items():
        for index, text in sub_allocation_pct_texts(sub_text[cls][sub], weights, sum(weights.values())).items():
            out[int(index)] = text
    return out


def make_exposure_bars(
    exposure_bps: Mapping[str, int],
    *,
    width_mm: float | None = None,
    row_height_mm: float = 7.0,
) -> Drawing:
    # W4h (H-348 Punkt 6): Zeilen, Sammelzeile und Anteile aus EINER Regel
    # (core.bucket_apportionment.exposure_rows, auch App und Reporting); die
    # Summe der Anzeige ist 100.0 %. Vorher fielen Zeilen ab der 13. weg.
    rows = exposure_rows(exposure_bps, **EXPOSURE_ROW_TERMS)
    items = [(row["label"], row["bps"], row["text"]) for row in rows]
    page_width, _ = PAGE_SIZE
    # H-306 AUD-DC-14: Zeichnungen stehen im Rahmen mit 6 pt Innenabstand je
    # Seite; ohne Abzug ragte der Prozentwert rechts ueber den Satzspiegel.
    width = (width_mm * mm) if width_mm else page_width - 24 * mm - _FRAME_PADDING
    row_h = max(6.5, float(row_height_mm)) * mm
    height = max(25 * mm, 8 * mm + row_h * max(1, len(items)))
    drawing = Drawing(width, height)
    if not items:
        drawing.add(String(
            width / 2,
            height / 2,
            "Keine belastbaren Expositionsdaten vorhanden.",
            textAnchor="middle",
            fontName=FONT_DEFAULT,
            fontSize=9,
            fillColor=COLOR_TEXT_LIGHT,
        ))
        return drawing

    label_w = 48 * mm
    value_w = 18 * mm
    bar_w = width - label_w - value_w
    max_bps = max(value for _, value, _ in items)
    for index, (label, bps, text) in enumerate(items):
        y = height - 8 * mm - index * row_h
        # H-318b P2-1: Bezeichnung nie abgeschnitten; zu lange Namen in zwei
        # Zeilen innerhalb der Labelspalte (Breite gemessen, nicht gezaehlt).
        lines = _wrap_label(label, label_w - 2 * mm, FONT_DEFAULT, 7.5)
        offsets = [1.5] if len(lines) == 1 else [3.0 * mm, 0.1 * mm]
        for line, offset in zip(lines, offsets):
            drawing.add(String(0, y + offset, line, fontName=FONT_DEFAULT, fontSize=7.5, fillColor=COLOR_TEXT))
        drawing.add(Rect(
            label_w,
            y,
            bar_w,
            3.8 * mm,
            fillColor=colors.HexColor("#eef2f6"),
            strokeColor=None,
        ))
        drawing.add(Rect(
            label_w,
            y,
            bar_w * bps / max_bps,
            3.8 * mm,
            fillColor=colors.HexColor("#285d70"),
            strokeColor=None,
        ))
        drawing.add(String(
            width,
            y + 1.5,
            text,
            textAnchor="end",
            fontName=FONT_BOLD,
            fontSize=7.5,
            fillColor=COLOR_TEXT,
        ))
    return drawing


def _band_status_cell(statement: Mapping, *, with_basis: bool):
    """W4h Runde 2: Wort aus ``bucket_band_statements``; die Basis («Strategie» /
    «Heutiges Depot») steht im Spaltenkopf, wenn sie fuer alle Zeilen gilt,
    sonst in der Zelle; dazu ggf. der Randtext («knapp über der Grenze von 20.0 %»)."""
    word = str(statement.get("wort") or "-")
    extra = ([str(statement.get("basis_label") or "")] if with_basis else []) + (
        [str(statement["rand"])] if statement.get("rand") else [])
    if not extra:
        return word
    style = _cell_style()
    style.alignment = 2  # rechtsbuendig wie die Spalte
    return Paragraph("<br/>".join([_esc(word)] + [f'<font size="6.5">{_esc(x)}</font>' for x in extra]), style)


def make_ist_bucket_table(buckets: Mapping[str, Mapping[str, object]], base_currency: str,
                          *, soll_hidden: bool = False, display: Mapping | None = None) -> Table:
    """H-306 AUD-DC-02: Anlageklassen des heutigen Depots mit Ziel, Abweichung
    und Bandbreite (Zahlen aus dem gespeicherten Depot-Check). H-318b P2-2:
    Anteile und Werte nach groesstem Rest (``services.depot_check.
    ist_bucket_display``, dieselbe Anzeige wie die App) mit Summenzeile; der
    Status kommt aus dem ungerundeten Wert. Bei veralteter Zielallokation nur IST."""
    shown = dict(display or {})
    rows_shown = shown.get("zeilen") or {}
    statements = bucket_band_statements(buckets, rows_shown)  # W4h Runde 2: Wort samt Basis
    buckets = depot_check_view(buckets)  # H-318b (A318b2): Depotbasis, wo sie gilt
    if soll_hidden:
        rows = [["Anlageklasse", "Wert heute", IST_DEPOT_LABEL]]  # W4h4 A1188-01
    else:
        bases = {str(v.get("basis_label")) for v in statements.values() if v.get("wort")}
        status_head = f"Status ({next(iter(bases))})" if len(bases) == 1 else "Status"
        rows = [["Anlageklasse", "Wert heute", IST_DEPOT_LABEL, "Ziel", "Abweichung", "Bandbreite", status_head]]
    for bucket in BUCKET_ORDER:
        item = buckets.get(bucket)
        if not item:
            continue
        disp = rows_shown.get(bucket) or {}
        row = [
            # H-318b P2-8: Bezeichnung des Depot-Checks («Alternative Anlagen»), wie Befund und App.
            Paragraph(f'<font name="{FONT_BOLD}">{_esc(item.get("label") or dc_bucket_label(bucket))}</font>',
                      _cell_style()),
            (_format_amount(int(disp["wert_einheiten"]) * 100, base_currency) if "wert_einheiten" in disp
             else _format_amount(int(item.get("ist_rappen") or 0), base_currency)),
            disp.get("anteil_text") or format_bps_as_pct(int(item.get("ist_bps") or 0), decimals=1),
        ]
        if not soll_hidden:
            low, high = item.get("band_min_bps"), item.get("band_max_bps")
            in_band = item.get("in_band")
            bounds = band_shown_bounds(item)  # W4h4: Depotbasis-Grenze einmal gerundet
            # W4h4 (A1188-10): eine Schreibweise fuer Bandbreiten («9.9–24.8 %»).
            band_text = ("keine Grenze" if bounds is None else
                         band_range_text(low, high, shown_bounds=bounds))
            if item.get("band_fixed_label") and low is not None:
                # [INT] 3c (#1153 rest2 x #1148): Punktband benannt wie in der
                # Drift-Tabelle und der App («fixe Liquiditätsreserve 2.6 %»).
                band_text = f"{item['band_fixed_label']} {format_bps_as_pct(int(low), decimals=1)}"
            row += [
                disp.get("ziel_text") or format_bps_as_pct(int(item.get("soll_bps") or 0), decimals=1),
                disp.get("abweichung_text")
                or format_pp_bps(int(item.get("drift_bps") or 0)),
                band_text,
                (_band_status_cell(statements.get(bucket) or {}, with_basis=len(bases) != 1)
                 if in_band is not None else "-"),
            ]
        rows.append(row)
    if len(rows) == 1:
        rows.append(["-", "Kein bewerteter Bestand."] + ["-"] * (len(rows[0]) - 2))
    elif shown.get("total"):
        total_row = [Paragraph(f'<font name="{FONT_BOLD}">Total</font>', _cell_style()),
                     _format_amount(int(shown["total"]["wert_einheiten"]) * 100, base_currency),
                     shown["total"]["anteil_text"]]
        if not soll_hidden:
            total_row += ["100.0 %", "", "", ""]
        rows.append(total_row)
    fractions = [0.34, 0.33, 0.33] if soll_hidden else [0.19, 0.16, 0.12, 0.10, 0.13, 0.18, 0.12]
    table = _styled_table(rows, fractions, right_from=1)
    if shown.get("total") and len(rows) > 2:
        table.setStyle(TableStyle([("LINEABOVE", (0, -1), (-1, -1), 0.8, COLOR_BORDER),
                                   ("FONTNAME", (0, -1), (-1, -1), FONT_BOLD)]))
    return table


def make_ist_position_table(positions: list[dict], base_currency: str,
                            display: Mapping | None = None) -> Table:
    """H-306 AUD-DC-02: die grössten Positionen des heutigen Depots (Gewicht am
    Depotwert). Titel ausserhalb der Empfehlung ohne belegte TER: «nicht belegt».
    H-314 W4-6: ab Version 3 mit Spalte «Rating» (erfasstes Rating der
    Obligationen, dasselbe Feld wie die Bonitätsverteilung).
    H-318b P2-3: Wert und Anteil wie die Anlageklassen-Tabelle apportioniert
    (``ist_anzeige.positionen``), sonst einzeln gerundet."""
    shown = dict((display or {}).get("positionen") or {})
    with_rating = any("credit_rating" in item for item in positions)
    header = ["Position", "Anlageklasse", "Wert", "Anteil", "TER"]
    if with_rating:
        header.insert(2, "Rating")
    rows = [header]
    for item in positions[:10]:
        disp = shown.get(str(item.get("position_id"))) or {}
        ter = item.get("ter_bps")
        outside = bool(item.get("ausserhalb_empfehlung"))
        row = [
            Paragraph(
                f'<font name="{FONT_BOLD}">{_esc(item.get("product_name") or "-")}</font>'
                + (f'<br/><font color="#64748b" size="7.5">ISIN {_esc(item.get("isin"))}</font>'
                   if item.get("isin") else "")
                + ('<br/><font color="#64748b" size="7.5">ausserhalb der Empfehlung</font>' if outside else ""),
                _cell_style(),
            ),
            Paragraph(_esc(item.get("asset_class") or "-"), _cell_style()),
            (_format_amount(int(disp["wert_einheiten"]) * 100, base_currency) if "wert_einheiten" in disp
             else _format_amount(int(item.get("amount_rappen") or 0), base_currency)),
            disp.get("anteil_text") or format_bps_as_pct(int(item.get("weight_bps") or 0), decimals=1),
            format_bps_as_pct(int(ter), decimals=2) if ter and not outside else "nicht belegt",
        ]
        if with_rating:
            row.insert(2, Paragraph(_esc(credit_rating_text(item.get("credit_rating"))), _cell_style()))
        rows.append(row)
    if len(rows) == 1:
        rows.append(["-", "Keine bewerteten Positionen."] + ["-"] * (len(header) - 2))
    fractions = [0.34, 0.16, 0.12, 0.15, 0.10, 0.13] if with_rating else [0.40, 0.18, 0.16, 0.12, 0.14]
    table = _styled_table(rows, fractions, right_from=3 if with_rating else 2)
    table.setStyle(TableStyle([
        ("FONTSIZE", (0, 1), (-1, -1), max(7, FONT_SIZE_TABLE - 0.5)),
        ("TOPPADDING", (0, 0), (-1, -1), 3),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
    ]))
    return table


def credit_rating_text(value) -> str:
    """Rating-Zelle: Klasse wie erfasst; leer = «nicht erfasst»; ohne
    Obligation «-» (wie die App, dcRatingText)."""
    if value is None:
        return "-"
    return "nicht erfasst" if value == "nicht_erfasst" else str(value)


#: H-314 W4-6: Zeilen der Bonitätstabelle (Schlüssel der Verteilung).
CREDIT_GROUP_ROWS = (
    ("Investment Grade (AAA bis BBB)", "investment_grade_bps"),
    ("High Yield (BB bis CCC)", "high_yield_bps"),
    ("Ohne Rating (NR)", "nr_bps"),
    ("Kein Rating erfasst", "nicht_erfasst_bps"),
)


def make_credit_quality_table(block: Mapping) -> Table:
    """H-314 W4-6: Bonität der Obligationen heute und in der Strategie
    (Anteil am Obligationenbetrag, Summe 100 %)."""
    ist = block.get("ist") or {}
    soll = block.get("soll")
    rows = [["Bonität", "Heute", "Strategie"]]
    view = block.get("anzeige")
    if isinstance(view, list):
        # C-H333-07 / H-342: Anzeige des Servers (Zehntelprozent nach groesstem Rest
        # aus den Rohbetraegen, Summe 100.0 %, ohne Nullkategorien) -- dieselbe wie
        # die App, auch das Zeichen ohne Strategie.
        rows.extend([row["label"], row["heute"], row["strategie"]] for row in view)
        return _styled_table(rows, [0.56, 0.22, 0.22], right_from=1)
    # Aeltere gespeicherte Bloecke ohne ``anzeige``: unveraendert wie gespeichert.
    for label, key in CREDIT_GROUP_ROWS:
        rows.append([
            label,
            format_bps_as_pct(int(ist.get(key) or 0), decimals=1),
            format_bps_as_pct(int(soll.get(key) or 0), decimals=1) if soll else "-",
        ])
    return _styled_table(rows, [0.56, 0.22, 0.22], right_from=1)


def make_kpi_grid(values: Sequence[tuple[str, str]]) -> Table:
    """Kennzahlenraster (je Zeile 3 Kacheln), wie die Risikokennzahlen."""
    width = (PAGE_SIZE[0] - 24 * mm) / 3
    cells = [
        Table([[Paragraph(_esc(label), _micro_style())], [Paragraph(_esc(value), _metric_style())]],
              colWidths=[width])
        for label, value in values
    ]
    while len(cells) % 3:
        cells.append("")
    table = Table([cells[i:i + 3] for i in range(0, len(cells), 3)], colWidths=[width] * 3)
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#f8fafc")),
        ("BOX", (0, 0), (-1, -1), 0.4, COLOR_BORDER),
        ("INNERGRID", (0, 0), (-1, -1), 0.3, COLOR_BORDER),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 8),
        ("RIGHTPADDING", (0, 0), (-1, -1), 8),
        ("TOPPADDING", (0, 0), (-1, -1), 7),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
    ]))
    return table


def make_risk_kpis(profile: str | None, metrics: Mapping[str, object]) -> Table:
    # KN3-B / N-917R2-02 (E2E2-03-Regel): bei Vermoegensverzehr im mittleren
    # Verlauf ist der simulierte Max-Drawdown (-100 %) nicht aussagekraeftig.
    note = metrics.get("depletion_note") or None
    cagr = metrics.get("median_cagr_bps")
    is_depleted = depleted(note, int(cagr) if isinstance(cagr, (int, float)) else None)
    drawdown = (
        not_meaningful_text(note or "Vermögen aufgebraucht") if is_depleted
        else _fmt_negative_bps(metrics.get("max_drawdown_bps"))
    )
    values = [
        ("RISIKOPROFIL", profile or "Nicht dokumentiert"),
        ("ERWARTETE RENDITE P.A.", _fmt_bps(metrics.get("expected_return_bps"))),
        (VOLATILITY_MODEL_LABEL.upper(), _fmt_bps(metrics.get("expected_vol_bps"))),  # W4h: Modell, Name wie Strategie
        # C-H355-01: Anlagehorizont gemaess Risikoprofil (vorher Modellwert 10 / Fehlwert 0)
        (HORIZON_RISK_PROFILE_LABEL.upper(), risk_horizon_text(metrics.get("investment_horizon_years"),
                                                              metrics.get("investment_horizon_answer"))),
        (MAX_DRAWDOWN_SIMULATED_LABEL.upper(), drawdown),  # W4h: Median der Simulation, Name wie Bericht
        (VAR_LABEL.upper(), _fmt_negative_bps(metrics.get("var_95_bps"))),  # W4h Runde 2: ein Etikett
    ]
    width = (PAGE_SIZE[0] - 24 * mm) / 3
    cells = []
    for label, value in values:
        cells.append(Table(
            [[Paragraph(label, _micro_style())], [Paragraph(_esc(value), _metric_style())]],
            colWidths=[width],
        ))
    table = Table([cells[:3], cells[3:]], colWidths=[width] * 3)
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#f8fafc")),
        ("BOX", (0, 0), (-1, -1), 0.4, COLOR_BORDER),
        ("INNERGRID", (0, 0), (-1, -1), 0.3, COLOR_BORDER),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 8),
        ("RIGHTPADDING", (0, 0), (-1, -1), 8),
        ("TOPPADDING", (0, 0), (-1, -1), 7),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
    ]))
    return table


def make_diversification_heatmap(hhi: Mapping[str, int], *, assigned: Mapping[str, int] | None = None,
                                 coverage_bps: Mapping[str, int] | None = None) -> Table:
    """HHI je Dimension. H-310b A2: mit unvollstaendiger Zuordnung ist der Wert
    die konservative Rechnung («nicht zugeordnet» als ein Block, Stufe daraus);
    darunter der Wert nur ueber den zugeordneten Teil mit seiner Abdeckung."""
    labels = (
        ("country", "Länder"),
        ("sector", "Sektoren"),
        ("currency", "Währungen"),
        ("top_positions", "Top-Positionen"),
    )
    cells = []
    colors_by_column = []
    for column_index, (key, label) in enumerate(labels):
        value = int(hhi.get(key, 0) or 0)
        level, color = _hhi_level(value)
        covered = (coverage_bps or {}).get(key)
        coverage_line = ""
        if covered is not None and int(covered) < 10000:
            coverage_line = (
                f'<br/><font name="{FONT_DEFAULT}" size="7" color="#64748b">'
                + _esc(f"Abdeckung {format_bps_as_pct(int(covered), decimals=1)}; Wert konservativ "
                       f"(«nicht zugeordnet» als ein Block). Nur zugeordneter Teil: "
                       f"{int((assigned or {}).get(key) or 0)}")
                + '</font>'
            )
        cells.append(Paragraph(
            f'<font name="{FONT_BOLD}" size="7.5" color="#64748b">{_esc(label.upper())}</font>'
            f'<br/><font name="{FONT_BOLD}" size="12" color="#0f172a">'
            f'{_esc(str(value) if value else "-")}</font>'
            f'<br/><font name="{FONT_DEFAULT}" size="7.5" color="#334155">'
            f'{_esc(level)}</font>' + coverage_line,
            _cell_style(),
        ))
        colors_by_column.append(("LINEBELOW", (column_index, 0), (column_index, 0), 3, color))
    width = PAGE_SIZE[0] - 24 * mm
    table = Table([cells], colWidths=[width / len(labels)] * len(labels))
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#f8fafc")),
        ("BOX", (0, 0), (-1, -1), 0.4, COLOR_BORDER),
        ("INNERGRID", (0, 0), (-1, -1), 0.3, COLOR_BORDER),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 8),
        ("RIGHTPADDING", (0, 0), (-1, -1), 8),
        ("TOPPADDING", (0, 0), (-1, -1), 7),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
        *colors_by_column,
    ]))
    return table


def make_concentration_table(positions: list[dict], base_currency: str = "CHF") -> Table:
    rows = [["Position", "Subanlageklasse", "Zielquote", "Zielbetrag", "Beurteilung"]]
    shown = position_pct_texts(positions)
    order = sorted(range(len(positions)), key=lambda i: (-int(positions[i].get("weight_bps", 0) or 0),
                                                         str(positions[i].get("product_name") or "")))
    for index in order[:10]:
        item = positions[index]
        weight = int(item.get("weight_bps", 0) or 0)
        level = "Prüfen" if weight >= 1000 else "Im Rahmen"
        rows.append([
            Paragraph(
                f'<font name="{FONT_BOLD}">{_esc(item.get("product_name") or "-")}</font>'
                + (
                    f'<br/><font color="#64748b" size="7.5">ISIN {_esc(item.get("isin"))}</font>'
                    if item.get("isin")
                    else ""
                ),
                _cell_style(),
            ),
            Paragraph(_esc(item.get("sub_asset_class") or "-"), _cell_style()),
            shown[index] or format_bps_as_pct(weight, decimals=1),
            _format_amount(int(item.get("amount_rappen", 0) or 0), base_currency),
            level,
        ])
    if len(rows) == 1:
        rows.append(["-", "Keine Zielpositionen verfügbar.", "-", "-", "-"])
    table = _styled_table(rows, [0.31, 0.25, 0.12, 0.18, 0.14], right_from=2)
    table.setStyle(TableStyle([
        ("FONTSIZE", (0, 1), (-1, -1), max(7, FONT_SIZE_TABLE - 0.5)),
        ("TOPPADDING", (0, 0), (-1, -1), 3),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
    ]))
    return table


def make_external_holdings_table(items: list[dict], base_currency: str) -> Table:
    """K3 / N-915-06: Titel ausserhalb der Empfehlung mit Stichtag, Wert und
    Status; ein nicht bewertbarer Titel ohne Betrag (kein Ersatzwert).
    H-306 AUD-DC-13: Betrag in Originalwaehrung und der im Snapshot belegte
    Kurs, damit die Umrechnung nachrechenbar ist."""
    rows = [["Titel", "ISIN", "Anlageklasse", "Stichtag", "Betrag", "Kurs", f"Wert {base_currency}", "Status"]]
    # H-306 AUD-DC-14: nach Wert absteigend (nicht bewertbare zuletzt, bei
    # gleichem Wert in Erfassungsfolge), nie nach interner Kennung als Text.
    ordered = sorted(items, key=lambda i: (i.get("amount_rappen") is None, -int(i.get("amount_rappen") or 0)))
    for item in ordered:
        amount = item.get("amount_rappen")
        as_of = str(item.get("valuation_date") or "")[:10]
        ccy = str(item.get("currency") or "").upper()
        original = item.get("original_amount_minor")
        rate = item.get("fx_rate_x1e8")
        rows.append([
            # H-306 AUD-DC-14: einzeilige Zeilen (ISIN in eigener Spalte), damit
            # auch ein Bankdepot mit vielen Fremdtiteln lesbar auf eine Seite passt.
            Paragraph(f'<font name="{FONT_BOLD}">{_esc(item.get("label") or "-")}</font>', _cell_style()),
            item.get("isin") or "-",
            Paragraph(_esc(item.get("asset_class") or "-"), _cell_style()),
            f"{as_of[8:10]}.{as_of[5:7]}.{as_of[:4]}" if len(as_of) == 10 else "-",
            _format_amount(int(original), ccy) if original is not None and ccy else "-",
            _fx_rate_text(rate, ccy, base_currency),
            _format_amount(int(amount), base_currency) if amount is not None else "nicht bewertbar",
            Paragraph(_esc(item.get("status_text") or "-"), _cell_style()),
        ])
    table = _styled_table(rows, [0.25, 0.12, 0.12, 0.08, 0.12, 0.07, 0.11, 0.13], right_from=4, right_to=6)
    table.setStyle(TableStyle([
        ("FONTSIZE", (0, 1), (-1, -1), max(7, FONT_SIZE_TABLE - 0.5)),
        ("TOPPADDING", (0, 0), (-1, -1), 1.5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 1.5),
    ]))
    return table


def _fx_rate_text(rate_x1e8, ccy: str, base_currency: str) -> str:
    if not ccy or ccy == str(base_currency or "").upper():
        return "-"
    if not rate_x1e8:
        return "nicht belegt"
    rate = int(rate_x1e8)  # Ganzzahl x 1e8 -> Dezimaltext, gerundet vom gemeinsamen Formatter
    return format_decimal(f"{rate // 10**8}.{rate % 10**8:08d}", 4)


def make_cost_table(costs: Mapping[str, object], base_currency: str = "CHF") -> Table:
    rows = [["Kostenart", "Turnus", "Satz", "Betrag", "Datenbasis"]]
    if costs and costs.get("evidence_status") == "blocked":
        # COST-SNAPSHOT-BINDING-001: ausgewiesener Fehler statt "ausstehend".
        rows.append([
            "Kostennachweis ungültig", "-", "-", "-",
            Paragraph(_esc(str(costs.get("evidence_error") or "-")), _cell_style()),
        ])
    elif not costs or costs.get("data_pending"):
        rows.append(["Daten ausstehend", "-", "-", "-", str(costs.get("note") or "-")])
    else:
        # H-318b: Zeilen ergeben exakt die ausgewiesenen Totale (eine Quelle).
        display = cost_display_amounts(costs)

        def _cost_amount(value, raw) -> str:
            if display is None or not display["decimals"]:
                return _format_amount(int((raw if display is None else value) or 0), base_currency)
            return format_amount_minor(int(value or 0), base_currency, decimals=2)

        for index, item in enumerate(costs.get("cost_items") or []):
            rate = item.get("rate_bps")
            rows.append([
                Paragraph(_esc(item.get("label") or "Kosten"), _cell_style()),
                frequency_label(item.get("frequency")),  # W4h3: nie Rohwert
                # COST-RENDER-SEMANTICS-001: kein Satz (None) ist nie «0.00 %».
                format_bps_as_pct(int(rate), decimals=2) if rate is not None else "-",
                _cost_amount(display["items"][index] if display else None, item.get("amount_rappen")),
                Paragraph(_esc("; ".join(t for t in (item.get("basis_label"), cost_rate_rounding_note(item)) if t)
                               or "-"), _cell_style()),
            ])
        # H-318b P0: nicht ausweisbare Transaktionskosten als Zeile, nie CHF 0.
        missing = not_disclosable_transaction_row(costs)
        if missing:
            rows.append([Paragraph(_esc(missing["label"]), _cell_style()), frequency_label(missing["frequency"]),
                         NOT_DISCLOSABLE_TEXT, NOT_DISCLOSABLE_TEXT,
                         Paragraph(_esc(missing["basis_label"]), _cell_style())])
        totals = costs.get("totals") or {}
        # H-318b P2-7: die Prozente der Totale beziehen sich auf das ganze
        # Beratungsvermoegen (inkl. Reserve ausserhalb der Strategie) -- benannt.
        wealth = costs.get("advisory_wealth_rappen")
        basis_text = Paragraph(_esc(
            f"in % des Beratungsvermögens {_format_amount(int(wealth), base_currency)}" if wealth
            else "in % des Beratungsvermögens"), _cell_style())
        rows.extend([
            [
                Paragraph(_esc(cost_total_label("Total einmalig", costs)), _cell_style()),
                "einmalig",
                f'{format_bps_as_pct(int(totals.get("one_time_bps", 0) or 0), decimals=2)}',
                _cost_amount(display and display["one_time_rappen"], totals.get("one_time_rappen")),
                basis_text,
            ],
            [
                "Total laufend p.a.",
                "jährlich",
                f'{format_bps_as_pct(int(totals.get("annual_bps", 0) or 0), decimals=2)}',
                _cost_amount(display and display["annual_rappen"], totals.get("annual_rappen")),
                basis_text,
            ],
            [
                Paragraph(_esc(cost_total_label("Gesamtkosten erstes Jahr", costs)),
                          _cell_style()),
                "erstes Jahr",
                f'{format_bps_as_pct(int(totals.get("first_year_bps", 0) or 0), decimals=2)}',
                _cost_amount(display and display["first_year_rappen"], totals.get("first_year_rappen")),
                basis_text,
            ],
        ])
    return _styled_table(rows, [0.34, 0.13, 0.11, 0.18, 0.24], right_from=2, right_to=3)


def make_side_fee_cost_table(comparison: Mapping[str, object] | None, base_currency: str) -> list:
    """H-316 §5.1: «Laufende Vermögensverwaltungskosten heute und vorgeschlagen»
    -- dieselben Zahlen und Sätze wie API/App (core.fee_agreement.depot_cost_comparison)."""
    if not comparison:
        return [Paragraph(_esc("Kostenvergleich heute gegen vorgeschlagen: in diesem gespeicherten "
                               "Depot-Check nicht gebunden (für den Vergleich neu speichern)."), _cell_style())]
    rows = [["Seite", "Satz p.a.", "Betrag p.a.", "Grundlage"]]
    for key, label in (("ist", "Heutiges Depot"), ("soll", "Ares-Strategie")):
        side = comparison.get(key) or {}
        amount = side.get("annual_cost_rappen")
        basis = side.get("text") or (comparison.get("status_text") if key == "ist" else "nicht ausweisbar")
        rows.append([
            label,
            str(side.get("pct_text") or "nicht erfasst"),
            _rappen_exact(amount, base_currency) if amount is not None else "nicht erfasst",
            Paragraph(_esc(str(basis or "-")), _cell_style()),
        ])
    if comparison.get("difference_rappen") is not None:
        rows.append(["Differenz heute − vorgeschlagen", "",
                     _rappen_exact(comparison["difference_rappen"], base_currency),
                     Paragraph(_esc("nach Vermögensverwaltungsgebühr beider Seiten"), _cell_style())])
    note = " ".join(str(x) for x in (comparison.get("label"), comparison.get("ter_note")) if x)
    return [_styled_table(rows, [0.24, 0.14, 0.18, 0.44], right_from=1, right_to=2),
            Paragraph(_esc(note), _cell_style())]


def _rappen_exact(rappen, currency: str) -> str:
    """Auf den Rappen (2 Dezimalen): die Differenz geht in der Tabelle exakt auf."""
    return format_amount_minor(int(rappen), currency, decimals=2)


def make_summary_text(text: str) -> Table:
    content = Paragraph(_esc(text or "Keine qualitative Einschätzung dokumentiert."), _summary_style())
    table = Table([[content]], colWidths=[PAGE_SIZE[0] - 24 * mm])
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#f8fafc")),
        ("LINEBEFORE", (0, 0), (0, -1), 2.2, colors.HexColor("#285d70")),
        ("LEFTPADDING", (0, 0), (-1, -1), 12),
        ("RIGHTPADDING", (0, 0), (-1, -1), 12),
        ("TOPPADDING", (0, 0), (-1, -1), 10),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 10),
    ]))
    return table


def _styled_table(rows: list[list], fractions: list[float], *, right_from: int, right_to: int = -1) -> Table:
    width = PAGE_SIZE[0] - 24 * mm
    table = Table(rows, colWidths=[width * value for value in fractions], repeatRows=1)
    table.setStyle(TableStyle([
        ("FONTNAME", (0, 0), (-1, 0), FONT_BOLD),
        ("FONTNAME", (0, 1), (-1, -1), FONT_DEFAULT),
        ("FONTSIZE", (0, 0), (-1, 0), FONT_SIZE_TABLE_HEADER),
        ("FONTSIZE", (0, 1), (-1, -1), FONT_SIZE_TABLE),
        ("BACKGROUND", (0, 0), (-1, 0), COLOR_TABLE_HEADER_BG),
        ("TEXTCOLOR", (0, 0), (-1, 0), COLOR_TEXT_LIGHT),
        ("TEXTCOLOR", (0, 1), (-1, -1), COLOR_TEXT),
        ("LINEBELOW", (0, 0), (-1, 0), 0.8, COLOR_BORDER),
        ("LINEBELOW", (0, 1), (-1, -1), 0.3, COLOR_BORDER),
        # H-306 AUD-DC-14: Kopf wie die Zahlen ausgerichtet (rechtsbuendig).
        ("ALIGN", (right_from, 0), (right_to, -1), "RIGHT"),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("LEFTPADDING", (0, 0), (-1, -1), 6),
        ("RIGHTPADDING", (0, 0), (-1, -1), 6),
        ("TOPPADDING", (0, 0), (-1, -1), 5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
    ]))
    return table


# H-306 AUD-DC-12: eine Stufung fuer PDF, App (dcHhiLevel) und Depot-Check-
# Hinweise (services/depot_check, Hinweis ab > HHI_ELEVATED_ABOVE).
HHI_BROAD_BELOW = 1500
HHI_ELEVATED_ABOVE = 2500


def _hhi_level(value: int):
    if value <= 0:
        return "Daten ausstehend", colors.HexColor("#cbd5e1")
    if value < HHI_BROAD_BELOW:
        return "Breit diversifiziert", colors.HexColor("#75a685")
    if value <= HHI_ELEVATED_ABOVE:
        return "Mittlere Konzentration", colors.HexColor("#d8b454")
    return "Erhöhte Konzentration", colors.HexColor("#c87368")


def _fmt_bps(value) -> str:
    if value is None:
        return "-"
    return f"{format_bps_as_pct(int(value or 0), decimals=2)}"


def _fmt_negative_bps(value) -> str:
    if value is None:
        return "-"
    return format_bps_loss_pct(abs(int(value or 0)), decimals=RISK_KPI_DECIMALS)  # W4h: 2 Stellen wie Strategie


def _format_amount(rappen: int, currency: str) -> str:
    if 0 < abs(int(rappen or 0)) < 100:
        return format_amount_text(rappen, currency)
    return format_amount_minor(int(rappen or 0), currency or "CHF")


def format_amount_text(rappen, currency: str) -> str:
    """H-306 AUD-DC-14: Kleinstbetraege (unter einer Einheit) mit 2 Dezimalen,
    nie «CHF 0» fuer 1 Rappen. Die Aufrufer uebergeben die Mandatswaehrung."""
    value = int(rappen or 0)
    return format_amount_minor(value, currency, decimals=2 if 0 < abs(value) < 100 else 0)


def dc_bucket_label(bucket) -> str:
    """H-318b P2-8: Anlageklassen im Depot-Check mit denselben Namen wie Befund
    und App («Alternative Anlagen», nicht «Alternative»)."""
    return STRESS_BUCKET_LABELS.get(str(bucket or "")) or asset_class_label(bucket)


def _wrap_label(value: str, width: float, font: str, size: float) -> list[str]:
    """Bis zwei Zeilen an Wortgrenzen; die zweite Zeile wird bei Bedarf
    verkleinert gemessen, aber nie abgeschnitten (eine Zeile pro Wort)."""
    text = str(value or "-")
    if stringWidth(text, font, size) <= width:
        return [text]
    words = text.split(" ")
    first: list[str] = []
    for index, word in enumerate(words):
        candidate = " ".join([*first, word])
        if first and stringWidth(candidate, font, size) > width:
            return [" ".join(first), " ".join(words[index:])]
        first.append(word)
    return [text]


def _cell_style():
    from reportlab.lib.styles import ParagraphStyle

    return ParagraphStyle(
        "DepotcheckCell",
        fontName=FONT_DEFAULT,
        fontSize=FONT_SIZE_TABLE,
        leading=10.5,
        spaceAfter=0,
    )


def _micro_style():
    from reportlab.lib.styles import ParagraphStyle

    return ParagraphStyle(
        "DepotcheckMicro",
        fontName=FONT_BOLD,
        fontSize=7,
        leading=9,
        textColor=COLOR_TEXT_LIGHT,
        spaceAfter=0,
    )


def _metric_style():
    from reportlab.lib.styles import ParagraphStyle

    return ParagraphStyle(
        "DepotcheckMetric",
        fontName=FONT_BOLD,
        fontSize=12,
        leading=14,
        textColor=COLOR_TEXT,
        spaceAfter=0,
    )


def _summary_style():
    from reportlab.lib.styles import ParagraphStyle

    return ParagraphStyle(
        "DepotcheckSummary",
        fontName=FONT_DEFAULT,
        fontSize=10,
        leading=14,
        textColor=COLOR_TEXT,
        spaceAfter=0,
    )
