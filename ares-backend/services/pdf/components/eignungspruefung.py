"""Eignungspruefung als vollstaendige Frage-Antwort-Dokumentation.

Der PDF-Bericht bildet den aktuellen FINMA-Risikofragebogen vollstaendig ab:
alle Fragen 1-11 erscheinen immer, inklusive Antwortfeld. Punkte bleiben intern.
Fehlende Antworten werden sichtbar als "Nicht beantwortet" ausgewiesen.
"""
from __future__ import annotations

import json
from typing import Iterable, Mapping

from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, Spacer, Table, TableStyle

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
    make_paragraph_styles,
)


SECTION_ORDER = (
    "Kenntnisse & Erfahrungen",
    "Risikofähigkeit",
    "Risikobereitschaft",
)

QUESTION_CATALOG: dict[int, tuple[str, str]] = {
    1: (
        "Kenntnisse & Erfahrungen",
        "Mit welchen Finanzdienstleistungen haben Sie Kenntnisse und Erfahrungen?",
    ),
    2: (
        "Kenntnisse & Erfahrungen",
        "Mit welchen Finanzinstrumenten haben Sie Kenntnisse und Erfahrungen?",
    ),
    3: (
        "Risikofähigkeit",
        "Regelmässiges Einkommen – Wie hoch ist Ihr regelmässiges Bruttoeinkommen pro Monat aus selbstständiger und unselbstständiger Erwerbstätigkeit, Miete, Anlagen und Rente?",
    ),
    4: (
        "Risikofähigkeit",
        "Herkunft des Einkommens – Woher stammt Ihr regelmässiges Einkommen?",
    ),
    5: (
        "Risikofähigkeit",
        "Finanzielle Verpflichtungen – Wie hoch sind Ihre aktuellen und künftig absehbaren finanziellen Verpflichtungen pro Monat?",
    ),
    6: (
        "Risikofähigkeit",
        "Vermögen – Wie hoch ist Ihr frei verfügbares Vermögen (z.B. Kontoguthaben, Wertschriften), welches Sie nicht zur Deckung von aktuellen oder zukünftigen finanziellen Verpflichtungen benötigen?",
    ),
    7: (
        "Risikofähigkeit",
        "Sparen – Wie viel Prozent Ihres Einkommens können Sie unter Berücksichtigung des regelmässigen Einkommens, der finanziellen Verpflichtungen und der sonstigen Ausgaben zur Seite legen?",
    ),
    8: (
        "Risikofähigkeit",
        "Anlagehorizont – Wie lange können Sie das investierte Kapital mindestens anlegen?",
    ),
    9: (
        "Risikobereitschaft",
        "Anlageziel – Welcher Zweck wird mit der Vermögensanlage verfolgt?",
    ),
    10: (
        "Risikobereitschaft",
        "Risikoverhalten – Anlagen mit höherer erwarteter Rendite haben auch ein höheres erwartetes Risiko.",
    ),
    11: (
        "Risikobereitschaft",
        "Risikoverhalten – Sie stellen fest, dass Ihre Anlagen einen Verlust von 20 % erlitten haben. Wie reagieren Sie?",
    ),
}


def make_eignungspruefung_section(
    *,
    answers: Iterable[Mapping] | None = None,
    services_knowledge: Mapping[str, bool] | None = None,
    instruments_knowledge: Mapping[str, bool] | None = None,
) -> list:
    """FINMA-Fragebogen: jede Frage immer mit Frage und Antwort."""
    flowables: list = []
    answers_list = [a for a in (answers or []) if isinstance(a, Mapping)]

    answers_by_question: dict[int, Mapping] = {}
    extra_entries: list[tuple[int, str, str, str]] = []
    for answer in answers_list:
        try:
            qn = int(answer.get("question_number", 0))
        except (TypeError, ValueError):
            continue
        if qn <= 0:
            continue
        if qn in QUESTION_CATALOG:
            answers_by_question[qn] = answer
            continue
        extra_entries.append((
            qn,
            str(answer.get("question_section", "") or "Weitere Angaben"),
            str(answer.get("question_text", "") or f"Frage {qn}"),
            str(answer.get("answer_label", "") or "Nicht beantwortet"),
        ))

    grouped: dict[str, list[tuple[int, str, str]]] = {section: [] for section in SECTION_ORDER}
    for qn in sorted(QUESTION_CATALOG):
        section, question_text = QUESTION_CATALOG[qn]
        answer = answers_by_question.get(qn)
        grouped[section].append((
            qn,
            question_text,
            _answer_text(qn, answer, services_knowledge or {}, instruments_knowledge or {}),
        ))

    for qn, section, question_text, answer_text in extra_entries:
        grouped.setdefault(section, []).append((qn, question_text, answer_text))

    flowables.append(_section_title("Eignungsprüfung - Risikofragebogen"))

    rows = [["Frage", "Antwort"]]
    section_rows: list[int] = []
    for section in list(SECTION_ORDER) + [s for s in grouped if s not in SECTION_ORDER]:
        entries = grouped.get(section, [])
        if not entries:
            continue

        section_rows.append(len(rows))
        rows.append([
            Paragraph(
                f'<font name="{FONT_BOLD}" size="9" color="#0f172a">{_esc(section)}</font>',
                _para_q(),
            ),
            "",
        ])
        for qn, question_text, answer_text in sorted(entries, key=lambda x: x[0]):
            rows.append([
                Paragraph(
                    # pk69f (A1182c P3-8): Fragenummer auf der Zeile der Frage
                    # (9 pt, Fragebogen bleibt auf einer Seite)
                    f'<font name="{FONT_BOLD}">Frage {qn}:</font> {_esc(question_text)}',
                    _para_q(),
                ),
                Paragraph(
                    f'<font name="{FONT_BOLD}">{_esc(answer_text)}</font>',
                    _para_a(),
                ),
            ])

    page_width, _ = PAGE_SIZE
    table_width = page_width - 24 * mm
    table = Table(
        rows,
        colWidths=[table_width * 0.6, table_width * 0.4],
        repeatRows=1,
    )
    style_cmds = [
        ("FONTNAME", (0, 0), (-1, 0), FONT_BOLD),
        ("FONTSIZE", (0, 0), (-1, 0), FONT_SIZE_TABLE_HEADER),
        ("FONTSIZE", (0, 1), (-1, -1), 9),  # pk69f (A1182c P3-8): vorher 6.6 pt
        ("BACKGROUND", (0, 0), (-1, 0), COLOR_TABLE_HEADER_BG),
        ("TEXTCOLOR", (0, 0), (-1, 0), COLOR_TEXT_LIGHT),
        ("TEXTCOLOR", (0, 1), (-1, -1), COLOR_TEXT),
        ("LINEBELOW", (0, 0), (-1, 0), 0.8, COLOR_BORDER),
        ("LINEBELOW", (0, 1), (-1, -2), 0.25, COLOR_BORDER),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("TOPPADDING", (0, 0), (-1, -1), 2.2),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 2.2),
        ("LEFTPADDING", (0, 0), (-1, -1), 4),
        ("RIGHTPADDING", (0, 0), (-1, -1), 4),
    ]
    for row_idx in section_rows:
        style_cmds.extend([
            ("SPAN", (0, row_idx), (-1, row_idx)),
            ("BACKGROUND", (0, row_idx), (-1, row_idx), COLOR_TABLE_HEADER_BG),
            ("LINEABOVE", (0, row_idx), (-1, row_idx), 0.4, COLOR_BORDER),
            ("TOPPADDING", (0, row_idx), (-1, row_idx), 2),
            ("BOTTOMPADDING", (0, row_idx), (-1, row_idx), 2),
        ])
    table.setStyle(TableStyle(style_cmds))
    flowables.append(table)

    return flowables


def _answer_text(
    question_number: int,
    answer: Mapping | None,
    services_knowledge: Mapping,
    instruments_knowledge: Mapping,
) -> str:
    if answer:
        label = str(answer.get("answer_label", "") or "").strip()
        if label:
            return _clean_answer_label(question_number, label)
    if question_number == 1:
        return _knowledge_summary(services_knowledge)
    if question_number == 2:
        return _knowledge_summary(instruments_knowledge)
    return "Nicht beantwortet"


# KN6 / N-917R5-03: Die Erfassungsmaske speichert die Anlagehorizont-Antwort
# (Frage 8) mit dem internen Zusatz «· Matrix-Faktor» (gespeicherte Daten,
# bleiben unverändert). Im Kunden-PDF steht nur die Antwort.
_INTERNAL_ANSWER_SUFFIXES = (" · Matrix-Faktor", " - Matrix-Faktor")


def _clean_answer_label(question_number: int, label: str) -> str:
    for suffix in _INTERNAL_ANSWER_SUFFIXES:
        if label.endswith(suffix):
            label = label[: -len(suffix)].rstrip()
    if question_number not in (1, 2):
        return label
    if ":" not in label:
        return label
    _, payload = label.split(":", 1)
    payload = payload.strip()
    if not payload.startswith("{"):
        return label
    try:
        parsed = json.loads(payload)
    except (TypeError, ValueError, json.JSONDecodeError):
        return label
    return _knowledge_summary(parsed)


def _knowledge_item_stated(value) -> bool:
    """Dieselbe Regel wie die gedruckte Antwort: ohne Kenntnis und ohne
    Aufklärung steht im Dokument «keine Angabe»."""
    if isinstance(value, Mapping):
        return bool(
            value.get("known") or value.get("kenntnis") or value.get("kenntnisse")
            or value.get("informed") or value.get("aufklaerung") or value.get("aufklärung")
        )
    return bool(value)


def _knowledge_items(question_number: int, answer: Mapping | None, fallback: Mapping) -> Mapping | None:
    """Positionen der Fragen 1/2 aus derselben Quelle wie ``_answer_text``.

    ``None`` = die gespeicherte Antwort ist Freitext (keine Positionsliste).
    """
    label = str((answer or {}).get("answer_label", "") or "").strip()
    if not label:
        return fallback or {}
    if ":" not in label:
        return None
    payload = label.split(":", 1)[1].strip()
    if not payload.startswith("{"):
        return None
    try:
        parsed = json.loads(payload)
    except (TypeError, ValueError):
        return None
    return parsed if isinstance(parsed, Mapping) else None


def knowledge_answer_coverage(
    *,
    answers: Iterable[Mapping] | None = None,
    services_knowledge: Mapping | None = None,
    instruments_knowledge: Mapping | None = None,
) -> tuple[int, int]:
    """H285-05: (Positionen mit Angabe, Positionen gesamt) der Fragen 1 und 2.

    Gezählt wird genau, was die Fragebogen-Tabelle druckt: eine Position ohne
    Kenntnis und ohne Aufklärung erscheint dort als «keine Angabe». Eine
    Freitext-Antwort zählt als eine Position mit Angabe; eine fehlende Antwort
    («Nicht beantwortet») als eine Position ohne Angabe.
    """
    by_number: dict[int, Mapping] = {}
    for answer in answers or []:
        if not isinstance(answer, Mapping):
            continue
        try:
            by_number[int(answer.get("question_number", 0))] = answer
        except (TypeError, ValueError):
            continue
    stated = total = 0
    for number, fallback in ((1, services_knowledge or {}), (2, instruments_knowledge or {})):
        items = _knowledge_items(number, by_number.get(number), fallback)
        if items is None:
            stated += 1
            total += 1
        elif not items:
            total += 1
        else:
            total += len(items)
            stated += sum(1 for value in items.values() if _knowledge_item_stated(value))
    return stated, total


def _income_source_stated(answers: Iterable[Mapping] | None) -> bool:
    """Frage 4 (ohne Punkte): leer oder «Herkunft: Keine Angabe» = keine Angabe."""
    for answer in answers or []:
        if not isinstance(answer, Mapping):
            continue
        try:
            if int(answer.get("question_number", 0)) != 4:
                continue
        except (TypeError, ValueError):
            continue
        label = str(answer.get("answer_label", "") or "").strip()
        if ":" in label:
            label = label.split(":", 1)[1].strip()
        return bool(label) and label.casefold() != "keine angabe"
    return False


_DOCUMENTED_CORE = "Risikofähigkeit, Risikobereitschaft und Anlagehorizont wurden dokumentiert."


def suitability_documentation_note(
    *,
    answers: Iterable[Mapping] | None = None,
    services_knowledge: Mapping | None = None,
    instruments_knowledge: Mapping | None = None,
) -> str:
    """H285-05: Satz der Beraterdokumentation -- sagt nur, was erfasst ist.

    Drei Fälle für Kenntnisse und Erfahrungen (Fragen 1 und 2): vollständig
    erfasst, teilweise erfasst (mit Anzahl), keine Angabe. Keine Wertung und
    keine Aussage über den Kunden -- nur der Stand der Erfassung.
    """
    stated, total = knowledge_answer_coverage(
        answers=answers,
        services_knowledge=services_knowledge,
        instruments_knowledge=instruments_knowledge,
    )
    if total and stated == total:
        note = (
            "Risikofähigkeit, Risikobereitschaft, Anlagehorizont "
            "sowie Kenntnisse und Erfahrungen wurden dokumentiert."
        )
    elif stated == 0:
        note = (
            f"{_DOCUMENTED_CORE} Zu Kenntnissen und Erfahrungen "
            "(Fragen 1 und 2) liegt keine Angabe vor."
        )
    else:
        note = (
            f"{_DOCUMENTED_CORE} Zu Kenntnissen und Erfahrungen (Fragen 1 und 2) "
            f"liegen Angaben zu {stated} von {total} Positionen vor; "
            "zu den übrigen Positionen liegt keine Angabe vor."
        )
    if not _income_source_stated(answers):
        note += " Zur Herkunft des Einkommens (Frage 4) liegt keine Angabe vor."
    return note


def _knowledge_summary(items: Mapping) -> str:
    if not items:
        return "Nicht beantwortet"
    parts: list[str] = []
    for key, value in items.items():
        label = str(key)
        if isinstance(value, Mapping):
            known = bool(value.get("known") or value.get("kenntnis") or value.get("kenntnisse"))
            informed = bool(value.get("informed") or value.get("aufklaerung") or value.get("aufklärung"))
            states = []
            if known:
                states.append("Kenntnisse vorhanden")
            if informed:
                states.append("Aufklärung erhalten")
            parts.append(f"{label}: {', '.join(states) if states else 'keine Angabe'}")
        else:
            parts.append(f"{label}: {'Kenntnisse vorhanden' if value else 'keine Angabe'}")
    return "; ".join(parts) if parts else "Nicht beantwortet"


def _legacy_bool_section(services_knowledge: Mapping, instruments_knowledge: Mapping) -> list:
    """Kompatibilitaetshelfer fuer alte Direktaufrufe."""
    if not services_knowledge and not instruments_knowledge:
        return []
    styles = make_paragraph_styles()
    flowables = [_section_title("Eignungsprüfung - Kenntnisse")]
    flowables.append(Paragraph(
        f'<font name="{FONT_DEFAULT}" size="9" color="#94a3b8"><i>'
        f'Keine detaillierten Antworten aus dem Risikoprofil-Fragebogen verfügbar. '
        f'Nachfolgend nur die Bool-Übersicht aus dem Mandate-Stammprofil.</i></font>',
        styles["small_muted"],
    ))
    flowables.append(Spacer(1, 2 * mm))

    page_width, _ = PAGE_SIZE
    table_width = page_width - 24 * mm
    services_table = _make_knowledge_subtable(services_knowledge, "Finanzdienstleistungen")
    instruments_table = _make_knowledge_subtable(instruments_knowledge, "Finanzinstrumente")
    composite = Table(
        [[services_table, instruments_table]],
        colWidths=[table_width / 2, table_width / 2],
    )
    composite.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 0),
        ("RIGHTPADDING", (0, 0), (-1, -1), 5),
    ]))
    flowables.append(composite)
    return flowables


def _make_knowledge_subtable(items: Mapping, header_label: str) -> Table:
    rows = [[header_label, "Kenntnis"]]
    if not items:
        rows.append(["Keine Angaben", "—"])
    else:
        for key, value in items.items():
            rows.append([_esc(str(key)), "Ja" if value else "—"])
    table = Table(rows, colWidths=[None, 22 * mm])
    table.setStyle(TableStyle([
        ("FONTNAME", (0, 0), (-1, 0), FONT_BOLD),
        ("FONTSIZE", (0, 0), (-1, 0), FONT_SIZE_TABLE_HEADER),
        ("FONTSIZE", (0, 1), (-1, -1), FONT_SIZE_TABLE),
        ("BACKGROUND", (0, 0), (-1, 0), COLOR_TABLE_HEADER_BG),
        ("TEXTCOLOR", (0, 0), (-1, 0), COLOR_TEXT_LIGHT),
        ("LINEBELOW", (0, 0), (-1, 0), 0.8, COLOR_BORDER),
        ("LINEBELOW", (0, 1), (-1, -2), 0.3, COLOR_BORDER),
        ("ALIGN", (1, 0), (1, -1), "CENTER"),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ("LEFTPADDING", (0, 0), (-1, -1), 6),
        ("RIGHTPADDING", (0, 0), (-1, -1), 6),
    ]))
    return table


def _section_title(text: str):
    style = make_paragraph_styles()["section_title"]
    return Paragraph(
        f'<font name="{FONT_BOLD}" size="12" color="#0f172a">{_esc(text)}</font>',
        style,
    )


def _para_q():
    from reportlab.lib.styles import ParagraphStyle
    return ParagraphStyle(
        "EignFrage",
        fontName=FONT_DEFAULT,
        fontSize=9,  # pk69f (A1182c P3-8): vorher 6.6 pt
        textColor=COLOR_TEXT,
        leading=11,
        spaceAfter=0,
    )


def _para_a():
    from reportlab.lib.styles import ParagraphStyle
    return ParagraphStyle(
        "EignAntwort",
        fontName=FONT_DEFAULT,
        fontSize=9,  # pk69f (A1182c P3-8): vorher 6.6 pt
        textColor=COLOR_TEXT,
        leading=11,
        spaceAfter=0,
    )
