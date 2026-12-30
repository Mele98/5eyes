"""PK-06: zentrale Liste verbotener Muster in Kunden-PDFs.

Eine Quelle fuer alle Text-Guards (Fixture-Test ``test_pk69_customer_pdf_layout``
und Live-Guard ``test_livetest_kn3_b_customer_pdf_guard``). Die Liste wird nur
erweitert, nie gelockert: jeder Eintrag steht fuer einen Befund, der im
Kundendokument nicht mehr vorkommen darf (interne Kennung, Arbeitsanweisung an
den Berater, Rohformat, Fachjargon).
"""
from __future__ import annotations

import re

#: pk69d (Koordinator): begruendete Ausnahmen der Hash-Sperre «hex-hash» -- die
#: einzigen Kennungen, die ein Kunde sieht. Jede Erweiterung braucht eine
#: Begruendung hier und im Pruefer-Handoff (Codex erhaelt sie zur Kenntnis).
HEX_REFERENCE_ALLOWLIST: tuple[tuple[str, str], ...] = (
    ("Dokument-Nr. ", "die eine Dokumentnummer der Fusszeile (PK-06)"),
    ("Beratungsentscheid: ", "Nummer des Beratungsentscheids in der Fusszeile: der Vertrag "
     "(§8) verweist auf den dokumentierten Entscheid; nur so ist nachvollziehbar, welcher "
     "Entscheid und welche Fassung dem Dokument zugrunde liegt (CCX P5)"),
)

#: (Name, Muster, Begruendung). Muster gelten auf dem extrahierten Seitentext.
CUSTOMER_PDF_FORBIDDEN_PATTERNS: tuple[tuple[str, str, str], ...] = (
    ("audit-label", r"\bAudit:", "interner Prüfwert im Fuss («Audit: n/a» / Rohhash)"),
    ("unsealed-decision", r"keiner versiegelt", "interner Zustand des Beratungsentscheids"),
    ("audit-placeholder", r"\bn/a\b", "Platzhalter «n/a» (z. B. «Audit: n/a»)"),
    ("agreement-claim", r"dient der Dokumentation (?:der mit Ihnen vereinbarten|im Rahmen des)",
     "Fusszeile behauptet Vereinbarung/Auftrag ohne Nachweis (Codex H-355)"),
    ("conversation-claim", r"mit Ihnen besprochen", "Behauptung eines Gesprächs ohne Nachweis (C-H355-05)"),
    ("not-deliverable", r"nicht auslieferbar", "interner Auslieferungsstatus"),
    ("admin-path", r"Admin\s*>", "Arbeitsanweisung an den Berater (Menüpfad)"),
    ("annual-returns", r"Annual-Returns", "interner Datenbegriff"),
    ("administration", r"\bAdministration\b", "Arbeitsanweisung an den Berater"),
    ("maintain-instruction", r"\bpflegen\b", "Arbeitsanweisung an den Berater («… pflegen»)"),
    ("create-entry", r"Eintrag anlegen", "Arbeitsanweisung an den Berater"),
    ("advisor-placeholder", r"zu ergänzen", "Platzhalter «vom Berater zu ergänzen»"),
    ("exposure", r"Exposure", "Fachjargon statt Kundensprache"),
    ("wealth-index", r"Wealth-", "interner Begriff «Wealth-Index/-Pfad/-Daten»"),
    ("dca-ref", r"dca-w\d", "interne Kennung"),
    ("fx-basis-hash", r"FX-Basis\s+[0-9a-f]{6,}", "interner Hash der Wechselkursbasis"),
    # pk69c (Koordinator): kein Hex-Hash ab 8 Zeichen beim Kunden, ausser den
    # Eintraegen von HEX_REFERENCE_ALLOWLIST (Ziffer und Buchstabe a-f verlangt,
    # damit Betraege, Jahreszahlen und Woerter nicht treffen).
    ("hex-hash", "".join(f"(?<!{re.escape(prefix)})" for prefix, _why in HEX_REFERENCE_ALLOWLIST)
                 + r"(?<![0-9A-Za-z])(?=[0-9a-fA-F]*\d)(?=[0-9a-fA-F]*[a-fA-F])"
                 r"[0-9a-fA-F]{8,}(?![0-9A-Za-z])", "interner Hash/Pruefwert statt der einen Dokument-Nr."),
    ("percent-without-space", r"\d%", "Rohformat «40.0%» statt «40.0 %»"),
    ("band-raw-format", r"\(Band:", "Rohformat «(Band: 60.0%-75.0%)»"),
    ("zero-start-capital", r"Startkapital:?\s*CHF 0\b", "gesperrter Backtest zeigt kein Startkapital CHF 0"),
    # Produkt-/Klassennamen wie «Obligationen Global Hedged» und die Anlageform
    # «Hedge-Fonds» / «Hedge Funds» sind Eigennamen, kein Beratungstext.
    ("hedging", r"Hedging|\bHedge\b(?!-Fonds| Funds)", "Fachjargon statt «Absicherung»"),
    # H-350 A3 (P2-1): englische Titel und Begriffe, Abkuerzung ohne Leerzeichen.
    ("building-blocks", r"Building\s+Blocks", "englischer Titel statt «Bausteine der Anlagestrategie»"),
    ("statement-pm", r"Statement\s+aus\s+dem", "englischer Titel statt «Grundsätze des Portfoliomanagements»"),
    ("max-drawdown-no-dot", r"\bMax\s+Drawdown", "Begriff wie im Glossar: «Max. Drawdown»"),
    ("bias", r"\b(?:Home|Recency)\s+Bias", "Fachjargon statt Kundensprache"),
    ("isaa", r"\biSAA\b", "interne Abkuerzung"),
    ("abbrev-no-space", r"\b(?:z\.B|d\.h|u\.a|z\.T)\.", "Schreibweise «z. B.», «d. h.» mit Leerzeichen"),
    # H-350 P3-4/P3-5: Reason-Codes in Klammern (Kundenfassung ueber customer_notice_text).
    ("reason-code-paren", r"\((?:[\w./\[\]-]+:\s*)?[A-Z][A-Z0-9]+(?:_[A-Z0-9]+)+\)", "interner Reason-Code"),
    # C-H351-06: Arbeitsanweisungen an den Berater im ganzen Dokument (Verben wie
    # in core.customer_terms._INSTRUCTION_VERBS; «anlegen» steht woertlich im
    # Risikofragebogen und fehlt darum hier).
    ("fill-in-instruction", r"\bausfüllen\b", "Arbeitsanweisung an den Berater («… ausfüllen»)"),
    ("add-later-instruction", r"\bnachtragen\b", "Arbeitsanweisung an den Berater"),
    ("recompute-instruction", r"\bneu berechnen\b", "Arbeitsanweisung an den Berater"),
    ("finalize-instruction", r"\bfinalisieren\b", "Arbeitsanweisung an den Berater"),
    ("release-instruction", r"\bfreigeben\b", "Arbeitsanweisung an den Berater"),
    ("correct-instruction", r"\bkorrigieren\b", "Arbeitsanweisung an den Berater"),
    ("complete-instruction", r"\bergänzen\b", "Arbeitsanweisung an den Berater"),
    ("please-instruction", r"\bbitte\b", "Arbeitsanweisung an den Berater («— bitte …»)"),
    # pk69c (Koordinator 29.12.): Kundensprache in allen Kundenkanaelen.
    ("drawdown", r"Drawdown", "Fachwort statt «Maximaler Verlust»"),
    ("checksum", r"Prüfsumme", "interner Nachweis; das Dokument trägt die Dokument-Nr."),
    ("compliance-audit", r"Compliance-Audit", "Berater-Titel statt «Nachweis der Prüfungen»"),
    ("scenario-english", r"Bond-Crash|Equity-Bear", "englischer Szenarioname statt «Zins- und Aktienrückgang 2022»"),
    ("iso-date", r"(?<![\w-])\d{4}-\d{2}-\d{2}(?![\w-])", "Datum im Format TT.MM.JJJJ"),
)

#: pk69c: Vertragswortlaut nur mit Vertragsnachweis des Mandats -- gilt fuer
#: Dokumente eines Mandats OHNE Vertragsabschluss (``contract_claim_hits``).
CONTRACT_CLAIM_PATTERNS: tuple[tuple[str, str, str], ...] = (
    ("agreed-mandate", r"mit Ihnen vereinbarten \w*auftrags", "vereinbarter Auftrag ohne Vertragsnachweis"),
    ("part-of-mandate", r"Bestandteil des \w*auftrags", "Vertragsbestandteil ohne Vertragsnachweis"),
    ("concluded-contract", r"mit Ihnen abgeschlossenen Vertrag", "abgeschlossener Vertrag ohne Nachweis"),
    ("within-mandate", r"im Rahmen des \w*auftrags", "bestehender Auftrag ohne Vertragsnachweis"),
    # pk69d (H-363 W-1): «vereinbart*» nur ueber die Weiche static_texts.contract_wording.
    # Ausgenommen: die Bedingung «nur, wenn sie gesondert vereinbart ist», «noch nicht
    # vereinbart» und die dokumentierte Bandbreiten-Abweichung (eigener Nachweis je
    # Abweichung, components/band_deviation.py: «eine Bandbreite vereinbart»/«Vereinbarte Bandbreite»).
    ("your-contract", r"massgebend ist Ihr Vertrag", "bestehender Vertrag ohne Nachweis"),
    ("agreed", r"(?<!gesondert )(?<!nicht )(?<!eine Bandbreite )\b[Vv]ereinbart\w*(?! Bandbreite\b)",
     "«vereinbart» ohne Vertragsnachweis"),
)

_COMPILED = tuple((name, re.compile(pattern), why) for name, pattern, why in CUSTOMER_PDF_FORBIDDEN_PATTERNS)


#: H-350 A3: Muster, die im woertlich zitierten Risikofragebogen nicht gelten.
#: Der Fragekatalog ist versioniert und gehasht (``definition_sha256`` in
#: ``risk_questionnaire_ch.json``, CH-Referenz-Fingerprint); seine Schreibweise
#: aendert nur eine neue Fragebogen-Version, nicht eine Layout-Korrektur.
VERBATIM_QUESTIONNAIRE_PATTERNS = frozenset({"abbrev-no-space"})


def _questionnaire_texts() -> tuple[str, ...]:
    from services.pdf.components.eignungspruefung import QUESTION_CATALOG

    return tuple(" ".join(f"{label} {question}".split()) for label, question in QUESTION_CATALOG.values())


def _in_questionnaire(flat: str, start: int, end: int) -> bool:
    window = flat[max(0, start - 30):end + 20]
    return any(window in question for question in _questionnaire_texts())


def forbidden_hits(text: str) -> list[str]:
    """Treffer als «name: …Ausschnitt… (Begruendung)», leer ohne Befund."""
    hits: list[str] = []
    flat = " ".join((text or "").split())
    for name, pattern, why in _COMPILED:
        for match in pattern.finditer(flat):
            if name in VERBATIM_QUESTIONNAIRE_PATTERNS and _in_questionnaire(flat, match.start(), match.end()):
                continue
            start = max(0, match.start() - 40)
            hits.append(f"{name}: …{flat[start:match.end() + 40]}… ({why})")
    return hits


_CONTRACT_COMPILED = tuple((name, re.compile(pattern), why) for name, pattern, why in CONTRACT_CLAIM_PATTERNS)


def contract_claim_hits(text: str) -> list[str]:
    """pk69c: Vertragswortlaut in einem Dokument ohne Vertragsnachweis."""
    flat = " ".join((text or "").split())
    return [f"{name}: …{flat[max(0, m.start() - 40):m.end() + 40]}… ({why})"
            for name, pattern, why in _CONTRACT_COMPILED for m in pattern.finditer(flat)]


# H-350 A3 (P2-2): eine Genauigkeit je Kennzahl im selben Dokument -- Quoten
# (Anteile je Anlageklasse, Liquiditaetsquote) stehen nicht einmal als «2.64 %»
# und anderswo als «2.6 %». Erkannt wird ein Wert mit zwei Nachkommastellen,
# dessen Rundung auf eine Stelle beim selben Etikett ebenfalls vorkommt.
QUOTA_LABELS: tuple[tuple[str, str], ...] = (
    ("Liquiditätsquote der Strategie", "Liquidität"),
    ("Total Liquidität", "Liquidität"),
    ("Liquidität", "Liquidität"),
    ("Total Obligationen", "Obligationen"),
    ("Obligationen", "Obligationen"),
    ("Total Aktien", "Aktien"),
    ("Aktien", "Aktien"),
    ("Total Immobilien", "Immobilien"),
    ("Immobilien", "Immobilien"),
    ("Total Alternative Anlagen", "Alternative"),
    ("Alternative Anlagen", "Alternative"),
    ("Alternative", "Alternative"),
    ("Total Beratungsvermögen", "Total"),
)
_QUOTA = re.compile(
    "(?<![\\w-])(" + "|".join(re.escape(label) for label, _canon in QUOTA_LABELS)
    + r")(?![\w-])[^%]{0,40}?(?<![\d.'])(\d{1,3}\.\d{1,2}) %")
_CANON = dict(QUOTA_LABELS)


def dual_precision_hits(texts) -> list[str]:
    """Quoten desselben Etiketts in zwei Genauigkeiten (ueber alle Seiten eines
    Dokuments): «Liquidität 23.33 %» neben «Liquidität 23.3 %»."""
    from decimal import ROUND_HALF_UP, Decimal

    seen: dict[str, dict[str, set[str]]] = {}
    for text in texts:
        flat = " ".join((text or "").split())
        for match in _QUOTA.finditer(flat):
            canon = _CANON[match.group(1)]
            value = match.group(2)
            places = str(len(value.split(".")[1]))
            seen.setdefault(canon, {}).setdefault(places, set()).add(value)
    hits = []
    for canon, by_places in sorted(seen.items()):
        for value in sorted(by_places.get("2", ())):
            short = str(Decimal(value).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP))
            if short in by_places.get("1", ()):
                hits.append(f"{canon}: {value} % und {short} %")
    return hits
