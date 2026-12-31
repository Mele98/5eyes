"""Sprint 14: Text-Sektionen — Investitionsansatz, Anlageuniversum,
Zusammenfassung, Kennzahlen-Erlaeuterungen, Disclaimer.

Erzeugt PageBreak-getrennte Sektionen mit den statischen Texten aus
static_texts.py (eigene Ares-Texte, PK-01).
"""
from __future__ import annotations

from reportlab.lib.units import mm
from reportlab.platypus import KeepTogether, PageBreak, Paragraph, Spacer

from services.pdf.components.header import _esc
from services.pdf.components.static_texts import (
    ANLAGEUNIVERSUM_BULLETS,
    ANLAGEUNIVERSUM_INTRO,
    ANLAGEUNIVERSUM_OUTRO,
    ANLAGEUNIVERSUM_TITLE,
    DISCLAIMER_TEXT,
    DISCLAIMER_TITLE,
    DOCUMENT_BACKTEST,
    DOCUMENT_STRATEGY,
    disclaimer_paragraphs,
    INVESTITIONSANSATZ_TITLE,
    investitionsansatz_paragraphs,
    KENNZAHLEN_TITLE,
    kennzahlen_definitions,
    ZUSAMMENFASSUNG_TITLE,
    with_reference_currency,
    zusammenfassung_paragraphs,
)
from services.pdf.styles import (
    FONT_BOLD,
    FONT_DEFAULT,
    FONT_SIZE_BODY,
    make_paragraph_styles,
)


def make_investitionsansatz_section(
    currency: str | None = None,
    *,
    mandate_type: str | None = None,
    cost_basis_status: str | None = None,
    fee_origin: str | None = None,
    optimization_state: str | None = None,
    objective_label: str | None = None,
    objective_mode: str | None = None,
    contract_concluded: bool = False,
    strategy_agreed: bool = False,
) -> list:
    # N-894-15: Referenzwaehrung aus dem Mandat (Dokument reicht ctx.base_currency).
    # H-327: Kostenbasis wie der Glossar, Herleitung wie gespeichert.
    # H-331: Gebuehrenherkunft, Risikomass und Mandatstyp.
    return _make_text_section(
        INVESTITIONSANSATZ_TITLE,
        investitionsansatz_paragraphs(
            currency, mandate_type=mandate_type, cost_basis_status=cost_basis_status,
            fee_origin=fee_origin, optimization_state=optimization_state,
            objective_label=objective_label, objective_mode=objective_mode,
            contract_concluded=contract_concluded,  # pk69d
            strategy_agreed=strategy_agreed,  # pk69e
        ),
    )


def make_anlageuniversum_section(currency: str | None = None) -> list:
    # N-894-10/15: Referenzwaehrung = Mandatswaehrung (Dokument reicht ctx.base_currency).
    styles = make_paragraph_styles()
    flowables = [_section_heading(ANLAGEUNIVERSUM_TITLE)]

    # Intro-Absatz
    flowables.append(Paragraph(
        _body_xml(ANLAGEUNIVERSUM_INTRO),
        styles["body"],
    ))
    flowables.append(Spacer(1, 2 * mm))

    # Bullets
    for bullet in ANLAGEUNIVERSUM_BULLETS:
        flowables.append(Paragraph(
            f'<font name="{FONT_DEFAULT}" size="{FONT_SIZE_BODY}" color="#334155">'
            f'• {_esc(bullet)}</font>',
            styles["body"],
        ))

    flowables.append(Spacer(1, 2 * mm))

    # Outro-Absaetze
    for para in ANLAGEUNIVERSUM_OUTRO:
        flowables.append(Paragraph(_body_xml(with_reference_currency(para, currency)), styles["body"]))

    return flowables


def make_zusammenfassung_section(mandate_type: str | None = None, *,
                                contract_concluded: bool = False,
                                strategy_agreed: bool = False) -> list:
    # PK-01: dritter Absatz (Sub-Anlageklassen) je Mandatstyp; ohne Angabe neutral.
    # pk69c: «im Rahmen des …auftrags» nur mit Vertragsnachweis des Mandats.
    return _make_text_section(ZUSAMMENFASSUNG_TITLE, zusammenfassung_paragraphs(
        mandate_type, contract_concluded=contract_concluded, strategy_agreed=strategy_agreed))


def make_kennzahlen_erlaeuterungen_section(
    cost_basis_status: str | None = None, tail_state: str | None = None,
    fee_origin: str | None = None,
) -> list:
    """7 Definitionen — kompakte Beschreibungs-Liste. H-310c: die CAGR-
    Definition folgt der Kostenbasis des Laufs (``cost_basis_status``).
    H-311 WM-01: ``tail_state`` (static_texts.tail_distribution_state) waehlt
    den Satz zur Verteilungsform; ohne Angabe der neutrale «nicht belegt»-Satz."""
    styles = make_paragraph_styles()
    flowables = [_section_heading(KENNZAHLEN_TITLE)]
    for label, definition in kennzahlen_definitions(
            cost_basis_status, tail_state=tail_state, fee_origin=fee_origin):
        flowables.append(KeepTogether([
            Paragraph(
                f'<font name="{FONT_BOLD}" size="{FONT_SIZE_BODY}" color="#0f172a">'
                f'{_esc(label)}:</font>',
                styles["body"],
            ),
            Paragraph(_body_xml(definition), styles["body"]),
            Spacer(1, 2 * mm),
        ]))
    return flowables


def make_disclaimer_section(
    mandate_type: str | None = None, jurisdiction: str | None = None,
    *, document: str = DOCUMENT_STRATEGY, contract_concluded: bool = False,
    strategy_agreed: bool = False,
) -> list:
    """H7 C-3: Disclaimer je Mandatstyp und Jurisdiktion (ohne Angaben:
    neutraler CH-Standard ``DISCLAIMER_TEXT``); H-327: je Dokument."""
    if (mandate_type is None and jurisdiction is None and document == DOCUMENT_STRATEGY
            and not contract_concluded):
        paragraphs = DISCLAIMER_TEXT
    else:
        paragraphs = disclaimer_paragraphs(mandate_type, jurisdiction, document=document,
                                           contract_concluded=contract_concluded,
                                           strategy_agreed=strategy_agreed)
    return _make_text_section(DISCLAIMER_TITLE, paragraphs, small=True)


def make_backtest_disclaimer_section(
    mandate_type: str | None = None, jurisdiction: str | None = None,
    *, contract_concluded: bool = False,
) -> list:
    """H-327 P2-9: Hinweise des Backtest-PDFs (keine Teile der Anlagestrategie,
    historische statt kuenftige Annahmen)."""
    return make_disclaimer_section(mandate_type, jurisdiction, document=DOCUMENT_BACKTEST,
                                   contract_concluded=contract_concluded)


# ---- Helpers ----

def _make_text_section(title: str, paragraphs: list[str], *, small: bool = False) -> list:
    styles = make_paragraph_styles()
    flowables = [_section_heading(title)]
    style_name = "small" if small else "body"
    for para in paragraphs:
        flowables.append(Paragraph(_body_xml(para, small=small), styles[style_name]))
    return flowables


def _section_heading(text: str):
    """N-877-01: Abschnittstitel nur als Text -- Emoji (U+2139+FE0F) sind in
    keinem eingebetteten Font enthalten und erschienen als leere Kaesten."""
    style = make_paragraph_styles()["section_title"]
    # Plus etwas mehr Space oben damit Sektion sichtbar getrennt
    return Paragraph(
        f'<font name="{FONT_BOLD}" size="13" color="#0f172a">'
        f'{_esc(text)}</font>',
        style,
    )


def _body_xml(text: str, *, small: bool = False) -> str:
    size = 9 if small else FONT_SIZE_BODY  # pk69e (A1182b P3-5): Hinweise mindestens 9 pt
    color = "#475569" if small else "#334155"
    return (
        f'<font name="{FONT_DEFAULT}" size="{size}" color="{color}">'
        f'{_esc(text)}</font>'
    )
