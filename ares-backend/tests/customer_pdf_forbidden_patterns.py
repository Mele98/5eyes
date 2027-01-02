"""PK-06: zentrale Liste verbotener Muster in Kunden-PDFs.

Eine Quelle fuer alle Text-Guards (Fixture-Test ``test_pk69_customer_pdf_layout``
und Live-Guard ``test_livetest_kn3_b_customer_pdf_guard``). Die Liste wird nur
erweitert, nie gelockert: jeder Eintrag steht fuer einen Befund, der im
Kundendokument nicht mehr vorkommen darf (interne Kennung, Arbeitsanweisung an
den Berater, Rohformat, Fachjargon).
"""
from __future__ import annotations

import hashlib
import html
import re
import unicodedata

# pk69e (A1182b P2-1): jeder Waechter liest den NORMALISIERTEN Text -- HTML-
# Entities und \uXXXX aufgeloest, NFKC, weiche/unsichtbare Trennzeichen und
# Silbentrennung am Zeilenende entfernt, Leerraum zusammengefasst, ae/oe/ue/ss
# gefaltet (Muster ebenso) und ohne Gross-/Kleinschreibung. So trifft «MAX.
# DRAWDOWN», «verein\u00adbarten», «verein-\nbarten» und «Massgebend» dasselbe Muster.
_ESCAPED_UNICODE = re.compile(r"\\u([0-9a-fA-F]{4})")
_INVISIBLE = dict.fromkeys(map(ord, "\u00ad\u200b\u200c\u200d\u2060\ufeff"), None)
# pk69f (A1182c P2-1): der weiche Trennstrich steht bei der Silbentrennung AM
# Zeilenende -- mit dem folgenden Umbruch/Leerraum entfernen (vorher wurde aus
# «verein\u00ad\nbarten» «verein barten»).
_SOFT_HYPHEN_BREAK = re.compile("\u00ad[ \t]*(?:\r?\n[ \t]*)?")
# pk69f (A1182c P2-1): U+2010/U+2011 (Bindestrich, geschuetzter Bindestrich) sind
# Bindestriche -- auch im ISO-Datum «2026\u201112\u201131».
_HYPHENS = str.maketrans({"\u2010": "-", "\u2011": "-", "\u2012": "-"})
# pk69g (A1182d P3-1): U+2012 (Ziffernstrich) ist immer ein Bindestrich; U+2013
# (Halbgeviertstrich) nur ohne Leerraum davor/danach («2027\u201301\u201302»,
# «verein\u2013barten») oder als Trennstrich am Zeilenende -- der Gedankenstrich
# mit Leerraum («76.0 % \u2013 85.0 %», «Vertrag \u2013 Anlageberatung») bleibt.
_EN_DASH_HYPHEN = re.compile("(?<=\\S)\u2013(?=\\S)|(?<=[A-Za-zÄÖÜäöüß])\u2013(?=[ \\t]*\\r?\\n)")
_FOLD = str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue", "Ä": "Ae", "Ö": "Oe", "Ü": "Ue", "ß": "ss"})
# «verein-»/«barten» ueber Zeilenende bzw. «verein- barten»; nie vor «und/oder/bzw.»
# («Ein- und Auszahlungen» bleibt).
_KEEP_AFTER_HYPHEN = r"(?!(?:und|oder|bzw|sowie|als|bis|wie)\b)"
# pk69f (A1182c P2-1): auch in GROSSSCHRIFT (Abschnittstitel per .upper():
# «VEREIN-\nBARTEN»), nur bei gleicher Schreibweise beidseits (ein Eigenname
# wie «Sub-\nAnlageklassen» bleibt getrennt).
_LINE_HYPHEN = re.compile(
    r"(?:(?<=[a-zäöüß])-[ \t]*\r?\n\s*" + _KEEP_AFTER_HYPHEN + r"(?=[a-zäöü])"
    r"|(?<=[A-ZÄÖÜ])-[ \t]*\r?\n\s*(?!(?:UND|ODER|BZW|SOWIE|ALS|BIS|WIE)\b)(?=[A-ZÄÖÜ]))")
_SPACE_HYPHEN = re.compile(
    r"(?:(?<=[a-zäöüß])- " + _KEEP_AFTER_HYPHEN + r"(?=[a-zäöü])"
    r"|(?<=[A-ZÄÖÜ]{2})- (?!(?:UND|ODER|BZW|SOWIE|ALS|BIS|WIE)\b)(?=[A-ZÄÖÜ]{2}))")


def normalize_customer_text(text) -> str:
    """Kanonische Form fuer die Text-Waechter (pk69e, A1182b P2-1)."""
    value = html.unescape(str(text or ""))
    value = _ESCAPED_UNICODE.sub(lambda m: chr(int(m.group(1), 16)), value)
    value = _SOFT_HYPHEN_BREAK.sub("", unicodedata.normalize("NFKC", value))
    value = _EN_DASH_HYPHEN.sub("-", value.translate(_INVISIBLE).translate(_HYPHENS))
    value = _LINE_HYPHEN.sub("", value)
    value = " ".join(value.split())
    value = _SPACE_HYPHEN.sub("", value)
    return value.translate(_FOLD)


def _fold_pattern(pattern: str) -> str:
    return pattern.translate(_FOLD)

#: pk69d (Koordinator): begruendete Ausnahmen der Hash-Sperre «hex-hash» -- die
#: einzigen Kennungen, die ein Kunde sieht. Jede Erweiterung braucht eine
#: Begruendung hier und im Pruefer-Handoff (Codex erhaelt sie zur Kenntnis).
#: pk69e (A1182b P2-1): nur an der festen Stelle und mit fester Laenge --
#: «Dokument-Nr. » + genau 12 Hex vor dem Fussteil «Beratungsentscheid:»/
#: «Erzeugt:»/«Seite n»/Textende; «Beratungsentscheid: » + genau 12 Hex + « · Fassung n».
HEX_REFERENCE_ALLOWLIST: tuple[tuple[str, str], ...] = (
    ("Dokument-Nr. ", "die eine Dokumentnummer der Fusszeile (PK-06)"),
    ("Beratungsentscheid: ", "Nummer des Beratungsentscheids in der Fusszeile: der Vertrag "
     "(§8) verweist auf den dokumentierten Entscheid; nur so ist nachvollziehbar, welcher "
     "Entscheid und welche Fassung dem Dokument zugrunde liegt (CCX P5)"),
)
#: Feste Form je Ausnahme (Gruppe 1 = die Kennung); ``references`` bindet zusaetzlich
#: an die Hashes DIESES Dokuments (audit_hash bzw. envelope_hash, erste 12 Zeichen).
HEX_REFERENCE_FORMS: tuple[str, ...] = (
    r"Dokument-Nr\. ([0-9a-f]{12})(?= (?:Beratungsentscheid: |Erzeugt: |Vorlagewerte, |Seite \d)|$)",
    r"Beratungsentscheid: ([0-9a-f]{12}) · Fassung \d+(?![\w.])",
)
_HEX_REFERENCE_RES = tuple(re.compile(form) for form in HEX_REFERENCE_FORMS)


def _allowed_hex_spans(flat: str, references) -> list[tuple[int, int]]:
    allowed = None if references is None else {str(ref)[:12].lower() for ref in references if ref}
    spans = []
    for pattern in _HEX_REFERENCE_RES:
        for match in pattern.finditer(flat):
            if allowed is None or match.group(1) in allowed:
                spans.append(match.span(1))
    return spans


#: (Name, Muster, Begruendung). Muster gelten auf dem extrahierten Seitentext.
CUSTOMER_PDF_FORBIDDEN_PATTERNS: tuple[tuple[str, str, str], ...] = (
    ("audit-label", r"\bAudit:", "interner Prüfwert im Fuss («Audit: n/a» / Rohhash)"),
    ("unsealed-decision", r"keiner versiegelt", "interner Zustand des Beratungsentscheids"),
    ("audit-placeholder", r"\bn/a\b", "Platzhalter «n/a» (z. B. «Audit: n/a»)"),
    ("agreement-claim", r"dient der Dokumentation (?:der mit Ihnen vereinbarten|im Rahmen des)",
     "Fusszeile behauptet Vereinbarung/Auftrag ohne Nachweis (Codex H-355)"),
    ("conversation-claim", r"mit Ihnen (?:besprochen|erörtert)|gemeinsam besprochen"
     r"|im Beratungsgespräch besprochen", "Behauptung eines Gesprächs ohne Nachweis (C-H355-05)"),
    # pk69e (A1182b P2-6/P3-6): Arbeitsanweisungen und interne Angaben.
    ("inform-instruction", r"informieren und dokumentieren", "Arbeitsanweisung an den Berater"),
    ("saa-abbrev", r"\bSAA\b", "interne Abkürzung statt «Strategie»"),
    ("ic-internal", r"\bIC-freigegeben|\bIC-Freigabe|Investment Committee", "interne Angabe statt «Anlagekomitee»"),
    ("house-view-internal", r"\bAres V\d", "interne Kennung der Kapitalmarktannahmen bzw. Szenarien"),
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
    # pk69e: Ausnahmen nur an fester Stelle/Laenge (HEX_REFERENCE_FORMS, Spannen).
    ("hex-hash", r"(?<![0-9A-Za-z])(?=[0-9a-fA-F]*\d)(?=[0-9a-fA-F]*[a-fA-F])"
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
    # pk69f (A1182c P3-9): Menuepfad auch am Satzanfang («Bitte im Review-Tab …»)
    # und Reason-Codes ohne Klammern.
    ("tab-instruction", r"\b(?:im|in den|unter dem|unter) [\w-]*Tab\b", "Arbeitsanweisung an den Berater (Menüpfad)"),
    ("reason-code", r"(?<![\w(])[A-Z][A-Z0-9]+(?:_[A-Z0-9]+)+(?![\w)])", "interner Reason-Code"),
)

#: pk69c/pk69e: Vertragswortlaut nur mit Vertragsnachweis des Mandats (Kunden-
#: unterschrift auf dem Vertrag) bzw. der unterschriebenen Fassung -- gilt fuer
#: Dokumente OHNE diesen Nachweis (``contract_claim_hits``). pk69e (A1182b P2-1):
#: mit Synonymen; Ausnahmen nur ueber GUARD_EXCEPTIONS (Wortlaut, Stelle, Hash).
CONTRACT_CLAIM_PATTERNS: tuple[tuple[str, str, str], ...] = (
    ("agreed-mandate", r"mit Ihnen vereinbarten \w*auftrags", "vereinbarter Auftrag ohne Vertragsnachweis"),
    ("part-of-mandate", r"Bestandteil des \w*auftrags", "Vertragsbestandteil ohne Vertragsnachweis"),
    ("concluded-contract", r"mit Ihnen (?:abgeschlossenen|geschlossenen) Vertrag",
     "abgeschlossener Vertrag ohne Nachweis"),
    ("within-mandate", r"im Rahmen des \w*auftrags", "bestehender Auftrag ohne Vertragsnachweis"),
    ("your-contract", r"massgebend ist Ihr Vertrag|Ihr Vertrag (?:regelt|ist massgebend|bestimmt)",
     "bestehender Vertrag ohne Nachweis"),
    ("agreed", r"\bvereinbart\w*", "«vereinbart» ohne Vertragsnachweis"),
    ("agreement-with-you", r"Vereinbarung mit Ihnen|mit Ihnen getroffenen Vereinbarung",
     "Vereinbarung ohne Vertragsnachweis"),
    # Partizip («die mit Ihnen festgelegte Strategie»), nicht das Praesens des
    # Ablaufs («Wir legen mit Ihnen fest, wie …»).
    ("agreed-synonym", r"\babgemacht\w*|\bAbmachung|mit Ihnen (?:festgelegt|fest vereinbart|bestimmt|definiert)\w*"
     r"|gemeinsam (?:bestimmt|festgelegt|definiert|vereinbart)\w*",
     "Synonym für «vereinbart» ohne Vertragsnachweis"),
    # pk69f (A1182c P2-1): weitere Synonyme. Neutrale Formen bleiben frei: «nach
    # dem Vertrag, sobald er abgeschlossen ist», «nach diesem Vertrag» (Vertrags-
    # text selbst), «ohne Ihre Zustimmung».
    ("consented", r"\bzugestimmt\b|\bstimm(?:en|t|e)\b(?: \w+){0,4} zu\b",
     "Zustimmung ohne Kundennachweis"),
    ("contractual", r"\bvertraglich\w*|\bvertragsgem\w*", "«vertraglich» ohne Vertragsnachweis"),
    ("per-agreement", r"\bgemäss (?:\w+ )?Vereinbarung\b|\bvereinbarungsgem\w*",
     "Herkunft «gemäss Vereinbarung» ohne Kundennachweis (#1197)"),
    ("per-contract", r"\b(?:nach|laut|gemäss) (?:Ihrem |unserem )?Vertrag\b|\b(?:laut|gemäss) dem Vertrag\b",
     "bestehender Vertrag ohne Nachweis"),
    ("contract-concluded", r"\bVertrag (?:ist|wurde) (?:mit Ihnen )?(?:abgeschlossen|geschlossen)\b",
     "abgeschlossener Vertrag ohne Nachweis"),
    # pk69g (A1182d P3-1): weitere Restluecken.
    ("signed-contract", r"\b(?:unterzeichnet|unterschrieben)\w* Vertrag\w*",
     "unterschriebener Vertrag ohne Nachweis"),
    ("coordinated", r"\babgestimmt\w* (?:Anlage)?strategie|mit Ihnen abgestimmt\w*|\beinvernehmlich\w*",
     "Einvernehmen ohne Kundennachweis"),
    ("approved-strategy", r"\b(?:genehmigt|akzeptiert|bestätigt|unterzeichnet|unterschrieben|beschlossen|fixiert|zugesagt)\w*"
     r" (?:Anlage)?strategie", "Zustimmung zur Strategie ohne Kundennachweis"),
)

#: pk69f (A1182c P2-1, Kollision mit #1197): der Wortlaut der Liste ist an den
#: Nachweiszustand gebunden, nicht pauschal verboten. Ohne Kundenunterschrift
#: («vor Vertrag», «nur Berater») sperrt jedes Muster; mit Kundenunterschrift auf
#: Vertrag und Fassung ist er zulaessig (z. B. «gemäss Vereinbarung»).
CONTRACT_STATE_BEFORE_CONTRACT = "vor_vertrag"
CONTRACT_STATE_ADVISOR_ONLY = "nur_berater"
CONTRACT_STATE_CLIENT_SIGNED = "kunde_unterschrieben"
#: pk69g (A1182d P3-1): Vertrag vom Kunden unterschrieben, die Strategiefassung
#: noch nicht -- der Vertragswortlaut ist belegt, «vereinbarte Strategie/
#: Bandbreiten» und jede Zustimmung zur Strategie nicht (vorher schaltete
#: ``CONTRACT_STATE_CLIENT_SIGNED`` jede Pruefung ab).
CONTRACT_STATE_CONTRACT_ONLY = "vertrag_strategie_offen"
CONTRACT_STATES = (CONTRACT_STATE_BEFORE_CONTRACT, CONTRACT_STATE_ADVISOR_ONLY, CONTRACT_STATE_CONTRACT_ONLY,
                   CONTRACT_STATE_CLIENT_SIGNED)
#: Muster, die eine Zustimmung zur STRATEGIE behaupten (gelten auch, wenn nur
#: der Vertrag unterschrieben ist).
STRATEGY_CLAIM_PATTERNS = frozenset({"agreed", "agreement-with-you", "agreed-synonym", "consented",
                                     "per-agreement", "coordinated", "approved-strategy"})

#: pk69e (A1182b P2-1): einzige Ausnahmen der Waechter, je an den genauen
#: (normalisierten) Wortlaut gebunden -- der Treffer zaehlt nur nicht, wenn er
#: INNERHALB einer Fundstelle genau dieses Wortlauts liegt (Stelle), und der
#: Wortlaut ist ueber seinen Hash gepinnt (jede Textaenderung faellt auf).
#: (Mustername, Wortlaut normalisiert, sha256[:16] des Wortlauts, Begruendung)
GUARD_EXCEPTIONS: tuple[tuple[str, str, str, str], ...] = (
    ("agreed", "erbringen wir nur, wenn sie gesondert vereinbart ist", "1381fcea791ff5e6",
     "Bedingung (Reporting only, Rechtliche Hinweise), keine Behauptung einer Vereinbarung"),
    ("agreed", "Noch nicht vereinbart.", "11f0ec6062570b3b",
     "Verneinung (Beratungsbericht, Folgetermin)"),
    ("agreed", "Dienstleistungsgebuehr: nicht vereinbart.", "b6229ce5e2553f4e",
     "Verneinung (Kostenausweis ohne Gebührenvereinbarung, N-935-03)"),
    ("agreed", "Dienstleistungsgebuehr nicht vereinbart", "1abc78facd2915e9",
     "Verneinung (Kostenzeile ohne Gebührenvereinbarung)"),
    ("complete-instruction",
     "Sub-Anlageklassen ersetzen oder ergaenzen, auch durch solche, die in diesem Dokument nicht aufgefuehrt sind.",
     "b763d4f076947405",
     "Beschreibung des Ermessens in der Vermögensverwaltung (Investitionsansatz), keine Anweisung"),
    ("conversation-claim",
     "Kenntnissen und Erfahrungen im Beratungsgespraech besprochen und korrekt dokumentiert wurden.",
     "83f217b831be8876",
     "Bestätigung, die der Kunde selbst unterschreibt (Risikoprofil), keine Behauptung des Dokuments"),
)


def _phrase_hash(phrase: str) -> str:
    return hashlib.sha256(phrase.encode("utf-8")).hexdigest()[:16]


def _excepted_spans(flat: str, name: str) -> list[tuple[int, int]]:
    spans = []
    for exc_name, phrase, _pin, _why in GUARD_EXCEPTIONS:
        if exc_name != name:
            continue
        start = flat.find(phrase)
        while start != -1:
            spans.append((start, start + len(phrase)))
            start = flat.find(phrase, start + 1)
    return spans


# Der Wortlaut jeder Ausnahme ist gepinnt: eine Aenderung ohne neuen Pin bricht
# den Import (und damit jeden Waechter) statt still eine andere Stelle freizugeben.
assert all(_phrase_hash(phrase) == pin for _n, phrase, pin, _w in GUARD_EXCEPTIONS), [
    (phrase, _phrase_hash(phrase)) for _n, phrase, pin, _w in GUARD_EXCEPTIONS if _phrase_hash(phrase) != pin]


def _inside(span: tuple[int, int], spans: list[tuple[int, int]]) -> bool:
    return any(lo <= span[0] and span[1] <= hi for lo, hi in spans)


#: pk69e: Muster, die bewusst Gross-/Kleinschreibung unterscheiden (alle
#: anderen gelten ohne): Reason-Codes sind GROSS_MIT_UNTERSTRICH; «bitte» am
#: Satzanfang («Bitte beachten Sie») ist Kundensprache, die Anweisung «— bitte …» nicht.
CASE_SENSITIVE_PATTERNS = frozenset({"reason-code-paren", "reason-code", "please-instruction"})


def _compile(name: str, pattern: str):
    flags = 0 if name in CASE_SENSITIVE_PATTERNS else re.IGNORECASE
    return re.compile(_fold_pattern(pattern), flags)


_COMPILED = tuple((name, _compile(name, pattern), why) for name, pattern, why in CUSTOMER_PDF_FORBIDDEN_PATTERNS)


#: H-350 A3: Muster, die im woertlich zitierten Risikofragebogen nicht gelten.
#: Der Fragekatalog ist versioniert und gehasht (``definition_sha256`` in
#: ``risk_questionnaire_ch.json``, CH-Referenz-Fingerprint); seine Schreibweise
#: aendert nur eine neue Fragebogen-Version, nicht eine Layout-Korrektur.
VERBATIM_QUESTIONNAIRE_PATTERNS = frozenset({"abbrev-no-space"})


def _questionnaire_texts() -> tuple[str, ...]:
    from services.pdf.components.eignungspruefung import QUESTION_CATALOG

    return tuple(normalize_customer_text(f"{label} {question}") for label, question in QUESTION_CATALOG.values())


def _in_questionnaire(flat: str, start: int, end: int) -> bool:
    window = flat[max(0, start - 30):end + 20]
    return any(window in question for question in _questionnaire_texts())


def forbidden_hits(text: str, *, references=None) -> list[str]:
    """Treffer als «name: …Ausschnitt… (Begruendung)», leer ohne Befund.
    ``references``: Hashes dieses Dokuments, an die die Hex-Ausnahme gebunden ist."""
    hits: list[str] = []
    flat = normalize_customer_text(text)
    hex_spans = _allowed_hex_spans(flat, references)
    for name, pattern, why in _COMPILED:
        excepted = _excepted_spans(flat, name)
        for match in pattern.finditer(flat):
            if name in VERBATIM_QUESTIONNAIRE_PATTERNS and _in_questionnaire(flat, match.start(), match.end()):
                continue
            if name == "hex-hash" and match.span() in hex_spans:
                continue
            if _inside(match.span(), excepted):
                continue
            start = max(0, match.start() - 40)
            hits.append(f"{name}: …{flat[start:match.end() + 40]}… ({why})")
    return hits


_CONTRACT_COMPILED = tuple((name, _compile(name, pattern), why) for name, pattern, why in CONTRACT_CLAIM_PATTERNS)


def contract_claim_hits(text: str, *, state: str = CONTRACT_STATE_ADVISOR_ONLY) -> list[str]:
    """pk69c/pk69e: Vertrags- oder Vereinbarungswortlaut in einem Dokument ohne
    Nachweis. pk69f: ``state`` ist der Nachweiszustand des Mandats; mit
    Kundenunterschrift (``CONTRACT_STATE_CLIENT_SIGNED``) ist der Wortlaut belegt."""
    if state not in CONTRACT_STATES:
        raise ValueError(f"unbekannter Vertragszustand: {state!r}")
    if state == CONTRACT_STATE_CLIENT_SIGNED:
        return []
    flat = normalize_customer_text(text)
    hits = []
    for name, pattern, why in _CONTRACT_COMPILED:
        if state == CONTRACT_STATE_CONTRACT_ONLY and name not in STRATEGY_CLAIM_PATTERNS:
            continue
        excepted = _excepted_spans(flat, name)
        hits.extend(f"{name}: …{flat[max(0, m.start() - 40):m.end() + 40]}… ({why})"
                    for m in pattern.finditer(flat) if not _inside(m.span(), excepted))
    return hits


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
