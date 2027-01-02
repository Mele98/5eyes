"""KN3-B / N-917R2-04 (E2E2-11): Anzeigeform datengebundener Fachbegriffe in
Kunden-PDFs (reines Blatt, nur Standardbibliothek).

Einige Sub-Anlageklassen und Musterprodukte tragen in den Daten historisch
eine ASCII-Umschrift (z. B. ``"Aktien Schwellenlaender"``). Diese Namen sind
Schluessel: CMA-Zeilen, Bausteine, Produkte, Eignungsregeln und gespeicherte
Allokationen verweisen darauf. Eine Umbenennung in den Daten waere eine
Migration ueber alle diese Tabellen (und ueber versiegelte Entscheide). Die
Kunden-PDFs zeigen deshalb -- wie die Oberflaeche (``aresTerm`` in
ares-desktop/frontend/mandate-view.js) -- die Anzeigeform mit echten Umlauten.

Bewusst eine abschliessende Liste bekannter Datenbegriffe statt einer
generischen ae->ä-Ersetzung: Eigennamen, Firmen- und Personennamen (z. B. in
den rechtlichen Angaben) bleiben, wie sie erfasst wurden.

KN7 (H-181-Pruefung, CTO-Nachtrag): zusaetzlich die Kundentexte der
Geeignetheitspruefung je Pruefgrundlage (``customer_suitability_text``, seit
KN6; genutzt von Advisory-Report Sektion 19/27 und Beratungsentscheid) und die
Anzeigeform interner Kennungen in Kunden-PDFs (``short_reference``,
``customer_reference_text``: UUID/Hash -> 8 Zeichen, «SHA-256» -> «Prüfsumme»).
"""
from __future__ import annotations


# (Umschrift in den Daten, Anzeigeform) -- nur eindeutige Namensbestandteile
# von Sub-Anlageklassen/Musterprodukten (wie ``aresTerm``). Bewusst kein
# allgemeines Wort wie "Liquiditaet": das kaeme auch in Prosa vor und wuerde
# einen Satz nur halb umstellen.
DATA_TERM_DISPLAY = (
    ("Schwellenlaender", "Schwellenländer"),
    ("schwellenlaender", "schwellenländer"),
    ("Gluecksspiel", "Glücksspiel"),
)


def customer_term(text) -> str:
    """Anzeigeform fuer Kunden-PDFs (unveraendert, wenn kein Datenbegriff)."""
    value = "" if text is None else str(text)
    for old, new in DATA_TERM_DISPLAY:
        if old in value:
            value = value.replace(old, new)
    return value


# KN6 / N-917R5-01: Der Kundentext richtet sich nach der Prüfgrundlage
# (``suitability_basis`` aus services/suitability_audit). Eine Prüfung wird nur
# behauptet, wenn sie stattgefunden hat: Execution-only und institutionelle
# Kunden sind von der Prüfpflicht ausgenommen -- dort steht, dass KEINE Prüfung
# durchgeführt wurde. Eine unbekannte/fehlende Grundlage ergibt einen neutralen
# Text mit Hinweis an den Berater, nie «liegt vor».
# Heute erzeugt der Audit: risk_assessment, execution_only_exempt,
# institutional_client_exempt, degraded (audit_degraded). «appropriateness»
# (Angemessenheitsprüfung, Art. 11 FIDLEG) erzeugt noch kein Audit-Pfad; der
# Text steht bereit, damit eine solche Grundlage nie als Geeignetheit erscheint.
SUITABILITY_BASIS_GEEIGNETHEIT = "risk_assessment"
SUITABILITY_BASIS_ANGEMESSENHEIT = "appropriateness"
SUITABILITY_BASIS_EXECUTION_ONLY = "execution_only_exempt"
SUITABILITY_BASIS_INSTITUTIONAL = "institutional_client_exempt"

CUSTOMER_SUITABILITY_TEXTS = {
    (SUITABILITY_BASIS_GEEIGNETHEIT, True):
        "Für die dokumentierten Beratungen liegt die erforderliche Geeignetheitsprüfung vor.",
    (SUITABILITY_BASIS_GEEIGNETHEIT, False):
        "Für mindestens eine Beratung fehlt eine gültige Geeignetheitsprüfung. "
        "Ihr Berater ergänzt sie vor einer Umsetzung.",
    (SUITABILITY_BASIS_ANGEMESSENHEIT, True):
        "Für die dokumentierten Dienstleistungen liegt die erforderliche Angemessenheitsprüfung "
        "(Art. 11 FIDLEG) vor. Eine Geeignetheitsprüfung war dafür nicht vorgesehen.",
    (SUITABILITY_BASIS_ANGEMESSENHEIT, False):
        "Für mindestens eine Dienstleistung fehlt eine gültige Angemessenheitsprüfung. "
        "Ihr Berater ergänzt sie vor einer Umsetzung.",
    (SUITABILITY_BASIS_EXECUTION_ONLY, True):
        "Keine Geeignetheits- oder Angemessenheitsprüfung durchgeführt: Das Mandat ist als reine "
        "Auftragsausführung (Execution-only, Art. 13 FIDLEG) erfasst. Dafür ist keine solche "
        "Prüfung vorgesehen.",
    (SUITABILITY_BASIS_INSTITUTIONAL, True):
        "Keine Geeignetheitsprüfung durchgeführt: Sie sind als institutioneller Kunde eingestuft. "
        "Für institutionelle Kunden ist nach FIDLEG keine Geeignetheitsprüfung vorgesehen.",
}
CUSTOMER_SUITABILITY_UNDOCUMENTED = (
    "Prüfgrundlage nicht dokumentiert: Für diesen Bericht ist nicht erfasst, ob eine "
    "Geeignetheits- oder Angemessenheitsprüfung durchgeführt wurde oder eine Ausnahme gilt. "
    "Hinweis für den Berater: Prüfgrundlage im Mandat dokumentieren, bevor die Empfehlung "
    "umgesetzt wird."
)


def customer_suitability_text(data: dict) -> tuple[str, str]:
    """(Status, Kundentext) der Geeignetheitsprüfung je Prüfgrundlage.

    Status: ``ok`` | ``missing`` | ``not_required`` | ``undocumented`` | ``degraded``.
    """
    if data.get("audit_degraded"):
        return "degraded", (
            "Prüfung nicht möglich: Die Geeignetheit konnte für diesen Bericht nicht bestätigt "
            "werden. Ihr Berater klärt dies vor einer Umsetzung.")
    basis = str(data.get("suitability_basis") or "").strip()
    compliant = data.get("is_compliant", True)
    if compliant is False and basis in ("", SUITABILITY_BASIS_GEEIGNETHEIT):
        # Fehlende/ungültige Prüfung: ohne Grundlage verlangt der Audit die
        # Geeignetheitsprüfung (Regelfall Art. 12 FIDLEG).
        return "missing", CUSTOMER_SUITABILITY_TEXTS[(SUITABILITY_BASIS_GEEIGNETHEIT, False)]
    if basis in (SUITABILITY_BASIS_EXECUTION_ONLY, SUITABILITY_BASIS_INSTITUTIONAL):
        return "not_required", CUSTOMER_SUITABILITY_TEXTS[(basis, True)]
    if basis in (SUITABILITY_BASIS_GEEIGNETHEIT, SUITABILITY_BASIS_ANGEMESSENHEIT) and compliant in (True, False):
        return ("ok" if compliant else "missing"), CUSTOMER_SUITABILITY_TEXTS[(basis, bool(compliant))]
    return "undocumented", CUSTOMER_SUITABILITY_UNDOCUMENTED


# -- KN7: Anzeigeform interner Kennungen in Kunden-PDFs ------------------------
# Kunden-PDFs zeigen keine UUID und keinen vollen Hash, sondern eine kurze
# Nummer bzw. Prüfsumme (die ersten 8 Zeichen), wie der Depotcheck seit KN6.
# Die vollständigen Werte bleiben in DB, Audit-Log, Archiv-Hash und in der
# Berater-/Audit-Fassung.
REFERENCE_CHARS = 8
_HEX_DIGITS = "0123456789abcdefABCDEF"
UUID_PART_LENGTHS = (8, 4, 4, 4, 12)


def short_reference(value) -> str:
    """Erste 8 Zeichen einer Kennung/eines Hashes; leer -> «-»."""
    text = str(value or "").strip()
    return text[:REFERENCE_CHARS] if text else "-"


def _is_hex(text: str) -> bool:
    return bool(text) and all(ch in _HEX_DIGITS for ch in text)


def _is_word_char(ch: str) -> bool:
    return ch.isalnum() or ch == "_"


def _is_uuid(text: str) -> bool:
    parts = text.split("-")
    return tuple(len(part) for part in parts) == UUID_PART_LENGTHS and all(_is_hex(p) for p in parts)


def customer_reference_text(text) -> str:
    """Kürzt Kennungen in einem Kundentext: UUID und Hex-Folgen ab 16 Zeichen
    -> erste 8 Zeichen, «SHA-256 » -> «Prüfsumme ». (Nur Standardbibliothek;
    reines Blatt, daher ohne ``re``.)"""
    value = str(text)
    out: list[str] = []
    i, n = 0, len(value)
    while i < n:
        if _is_word_char(value[i]) and (i == 0 or not _is_word_char(value[i - 1])):
            candidate = value[i:i + 36]
            if _is_uuid(candidate) and (i + 36 == n or not _is_word_char(value[i + 36])):
                out.append(candidate[:REFERENCE_CHARS])
                i += 36
                continue
            j = i
            while j < n and _is_word_char(value[j]):
                j += 1
            word = value[i:j]
            out.append(word[:REFERENCE_CHARS] if len(word) >= 16 and _is_hex(word) else word)
            i = j
            continue
        out.append(value[i])
        i += 1
    return "".join(out).replace("SHA-256 ", "Prüfsumme ")


# CCX P5 (Vertrag §8): jedes Kunden-PDF nennt den versiegelten Beratungsentscheid,
# aus dem seine Zahlen stammen (Pruefnummer = erste 12 Zeichen des Envelope-
# Hashes, Fassung = Schema-Version), oder ausdruecklich, dass keiner gebunden ist.
DECISION_NONE_TEXT = "Beratungsentscheid: keiner versiegelt"
# N-925R-02: versiegelt, aber derzeit nicht auslieferbar (veraltet, Kurs geaendert ...).
DECISION_NOT_DELIVERABLE_TEXT = "Beratungsentscheid: versiegelt, derzeit nicht auslieferbar"


# N-925-05: solange der Risikoparametersatz nicht IC-freigegeben ist, traegt
# jedes Kunden-PDF diesen Vermerk (Text = core.risk_parameter_set.IC_UNRELEASED_LABEL).
IC_UNRELEASED_FOOTER = "Vorlagewerte – nicht IC-freigegeben"


def decision_footer_label(decision_ref) -> str:
    ref = decision_ref or {}
    if ref.get("allocation_free"):
        return ""  # N-925R-02: Dokument ohne Allokation traegt keinen Entscheid-Fuss
    if not ref.get("envelope_hash"):
        label = DECISION_NOT_DELIVERABLE_TEXT if ref.get("decision_state") == "sealed_not_deliverable" \
            else DECISION_NONE_TEXT
    else:
        label = (f"Beratungsentscheid: {str(ref['envelope_hash'])[:12]} "
                 f"· Fassung {ref.get('fassung') or '1'}")
    status = ref.get("ic_release_status")
    if status is not None and status != "RELEASED":
        label += " · " + IC_UNRELEASED_FOOTER
    return label


# --- H285-04: Anlagehorizont im Wortlaut der Fragebogen-Antwort -----------------
#
# Frage 8 bietet «3 bis 5 Jahre» und «5 bis 7 Jahre» an; gespeichert wird die
# kanonische Matrix-Stufe («4 bis 5 Jahre» bzw. «6 bis 7 Jahre»,
# services.risk_scoring.CANONICAL_HORIZON_LABELS) und der Matrix-Stuetzwert
# (HORIZON_YEARS, z. B. 4). Beides sind Rechengroessen. Anzeige und Dokumente
# nennen den Wortlaut der gewaehlten Antwort. Jedes bekannte (auch Alt-)Label
# fuehrt auf die Antwortoption mit demselben Stuetzwert; Rechenkern und
# gespeicherte Werte bleiben unveraendert.
# SYNC: ares-desktop/frontend/ares-main-12.js RISK_HORIZON_CANONICAL_LABELS
# (Paritaet: tests/test_h285_04_horizon_label.py).
HORIZON_DISPLAY_LABELS = {
    "Bis 2 Jahre": "Bis 2 Jahre",
    "2 bis 3 Jahre": "2 bis 3 Jahre",
    "3 bis 5 Jahre": "3 bis 5 Jahre",
    "4 bis 5 Jahre": "3 bis 5 Jahre",
    "5 bis 7 Jahre": "5 bis 7 Jahre",
    "6 bis 7 Jahre": "5 bis 7 Jahre",
    "8 bis 11 Jahre": "8 bis 11 Jahre",
    "Mehr als 12 Jahre": "Mehr als 12 Jahre",
    "12 Jahre und mehr": "Mehr als 12 Jahre",
    "0 bis 4 Jahre": "2 bis 3 Jahre",
    "1 bis 3 Jahre": "2 bis 3 Jahre",
    "5 bis 10 Jahre": "5 bis 7 Jahre",
    "10 Jahre und mehr": "8 bis 11 Jahre",
}


def horizon_display_label(label) -> str:
    """Wortlaut der Fragebogen-Antwort zu einem gespeicherten Horizont-Label.

    Unbekannte Labels bleiben unveraendert (nichts erfinden); leer bleibt leer.
    """
    if not isinstance(label, str):
        return ""
    value = label.strip()
    return HORIZON_DISPLAY_LABELS.get(value, value)


# --- Markierungszustand der Kunden-PDFs (Entwurf / Ansicht / final) ---
WATERMARK_MODES = (
    "none", "entwurf", "vertraulich", "vorvertrag", "unpublished", "vertragsvorlage", "depotbank", "gebuehren",
    "ansicht",
)
# C-890-01 Nachtrag 4 (N-897-12): kundenwirksamer Bericht ohne jede
# KYC-Bestaetigung -> sichtbar als Entwurf vor Vertragsabschluss.
VORVERTRAG_TEXT = "Entwurf – vor Vertragsabschluss (ohne KYC-Bestätigung)"
# CCX-P4: Kundendokument einer nicht (gueltig) publizierten Soll-Allokation.
UNPUBLISHED_TEXT = "Entwurf – Soll-Allokation nicht publiziert"
# H-179 V-1: Vertrag ohne freigegebene Vertragsvorlage bzw. ohne Ort.
CONTRACT_DRAFT_TEXT = "Entwurf – Vertragsvorlage nicht freigegeben"
# N-927-06: Kostenausweis ohne gueltige Angabe zu Zuwendungen der Depotbank.
DEPOT_BANK_DRAFT_TEXT = "Entwurf – Angabe zu Zuwendungen der Depotbank fehlt"
# EXE-P (H-187): Kostenausweis ohne Gebuehrenvereinbarung -- nie ein erfundener Satz.
FEE_AGREEMENT_DRAFT_TEXT = "Entwurf – keine Gebührenvereinbarung erfasst"
# ROL-b (CTO-Entscheid H-187): Abruf durch die Rolle "Lesend" -- eine Ansicht,
# kein abgegebenes Dokument (nie archiviert, nicht signierbar).
READONLY_VIEW_TEXT = "Ansicht – nicht abgegeben"


# H-193 Fixrunde 1 (N-939-01/-05): eine Quelle fuer "final oder nicht".
# Final -- und damit archivierbar und unterschreibbar -- ist nur eine Fassung
# ohne jeden Markierungsmodus ("none"). Jeder andere, auch ein unbekannter,
# Modus ist eine Nicht-Final-Fassung (fail-closed): Entwurf, nicht publiziert,
# Ansicht durch "Lesend" usw. Gleiche Regel wie _archive_final (nur "none") und
# services.signature_artifact (Vermerk != "none" -> nicht signierbar).
FINAL_MODE = "none"
READONLY_VIEW_MODE = "ansicht"
# Fehlender, leerer oder unbekannter Modus: nie final, aber sichtbar.
UNKNOWN_MODE = "unbekannt"
UNKNOWN_DRAFT_TEXT = "Entwurf – nicht final"
# Zeile oben auf jeder Seite (Wasserzeichen und Fuss) je Nicht-Final-Modus;
# jeder hier nicht genannte Nicht-Final-Modus traegt UNKNOWN_DRAFT_TEXT.
DRAFT_HEADLINES = {
    "vorvertrag": VORVERTRAG_TEXT,
    "unpublished": UNPUBLISHED_TEXT,
    "vertragsvorlage": CONTRACT_DRAFT_TEXT,
    "depotbank": DEPOT_BANK_DRAFT_TEXT,
    "gebuehren": FEE_AGREEMENT_DRAFT_TEXT,
    READONLY_VIEW_MODE: READONLY_VIEW_TEXT,
}


def is_final_document(mode: str | None) -> bool:
    """True nur fuer den ausdruecklichen Modus "none". Fehlend, None, leer oder
    unbekannt ist keine belegte Finalitaet (fail-closed)."""
    return isinstance(mode, str) and mode == FINAL_MODE


def normalize_mode(mode: str | None) -> str:
    """"none" nur, wenn ausdruecklich so gesetzt; sonst ein bekannter
    Entwurfsmodus oder ``UNKNOWN_MODE``."""
    if is_final_document(mode):
        return FINAL_MODE
    candidate = str(mode or "").strip().lower()
    return candidate if candidate in WATERMARK_MODES and candidate != FINAL_MODE else UNKNOWN_MODE


def draft_headline(mode: str | None, view_reason: str | None = None) -> str | None:
    """Kennzeichnung einer Nicht-Final-Fassung (None nur fuer final).
    N-939-05: eine Ansicht durch "Lesend" verdeckt den eigentlichen Grund nicht
    -- z. B. "Ansicht – nicht abgegeben · Entwurf – Soll-Allokation nicht publiziert"."""
    normalized = normalize_mode(mode)
    if normalized == FINAL_MODE:
        return None
    text = DRAFT_HEADLINES.get(normalized, UNKNOWN_DRAFT_TEXT)
    if normalized == READONLY_VIEW_MODE and view_reason:
        reason = draft_headline(view_reason)
        if reason and reason != text:
            return f"{text} · {reason}"
    return text


# H-292 BT-15 / Entscheid D6: Die «Erholung» der Stress-Szenarien ist die
# Erholungsdauer des historischen Marktereignisses aus dem Katalog, nicht die
# des Kundenportfolios. Eine Bezeichnung fuer Depotcheck-PDF, Beratungsreport
# und Engine (services/backtest_stress.py).
STRESS_RECOVERY_LABEL = "Erholungsdauer des Referenzereignisses (Markt)"
# H-317 (G5): kurzer Spaltenkopf der PDF-Stresstabellen (der lange Kopf brach
# mitten im Wort um); die Definition steht im Hinweis zur Datengrundlage
# (STRESS_RECOVERY_DEFINITION, ``stress_source_note``).
STRESS_RECOVERY_SHORT_LABEL = "Erholung (Mt.)"
# H-294 (Codex-Audit, D6): nie «0 Monate». Ohne Verlust im Szenario gibt es
# nichts zu erholen; ohne beobachtete Erholung des Referenzereignisses gilt
# «bis Stichtag nicht erholt». Aufloesung und Quelle werden genannt.
STRESS_RECOVERY_NOT_APPLICABLE = "nicht anwendbar"
STRESS_RECOVERY_NOT_RECOVERED = "bis Stichtag nicht erholt"
# D1-8 (H-328 P1-1 / H-340): Erholungsdauer nur aus einer Gesamtrendite-Reihe;
# ist fuer das Referenzereignis nur ein Kursindex belegt, wird sie nicht
# berechnet (nie die laengere Kursindex-Dauer als Erholung gezeigt).
STRESS_RECOVERY_NOT_COMPUTED = "nicht berechnet"
STRESS_RECOVERY_DETAIL = "in Monaten, Leitindex des Ereignisses, Quelle: Ares-Szenariokatalog"
# H-306 AUD-BT-11 / Rest 1: Waehrungsbasis der Szenariozahlen. Der Katalog
# fuehrt Marktrenditen je Anlageklasse in der Notierungswaehrung ihrer
# Referenzreihe; der Rechenkern rechnet sie mit den Wechselkursen des
# Stresszeitraums in die Referenzwaehrung des Mandats um (ungesichert). Ohne
# Kurse wird das Szenario typisiert nicht ausgewiesen -- nie ein stiller
# Lokalwert (Owner-/Rechtsfreigabe ausstehend wie die Backtest-Hinweise).
STRESS_RETURN_CURRENCY_BASIS = "reference_currency_unhedged"
STRESS_BUCKET_LABELS = {
    "equities": "Aktien",
    "bonds": "Obligationen",
    "real_estate": "Immobilien",
    "alternatives": "Alternative Anlagen",
    "liquidity": "Liquidität",
}


def _join_de(items) -> str:
    items = list(items)
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " und " + items[-1]


# H-317: Datengrundlage der Stress-Szenarien fuer jeden Kanal (App, PDF, A/B,
# Depotcheck, Beratungsbericht, Optimierer-Panel). Proxy je Anlageklasse neutral
# benannt, Sekundaerquellen offengelegt, Ableitungen und Ersatzwerte benannt,
# Definition der Erholungsdauer. Aus dem Katalog erzeugt (eine Quelle).
STRESS_ALTERNATIVE_GOLD_TEXT = "Alternative: Gold als Ersatzreihe"
STRESS_SECONDARY_SOURCE_TEXT = "Sekundärquelle"
# Codex C-H333-03: Zellen ohne Beleg mit gesetztem Ersatzwert (Quellenguete
# ``assumption``) werden als Annahme benannt, nie als Beleg.
STRESS_ASSUMPTION_SOURCE_TEXT = "Annahme ohne Beleg"
STRESS_RECOVERY_DEFINITION = (
    "Erholung (Mt.) = Erholungsdauer des Referenzereignisses (Markt, Quelle: Ares-Szenariokatalog) "
    "in Monaten vom Tiefpunkt bis zum Wiedererreichen des Vorkrisenhochs "
    "der Aktienreihe (Gesamtrendite, Erträge wieder angelegt)"
)
STRESS_RECOVERY_PRICE_INDEX_NOTE = "nur Kursindex ohne Dividenden belegt – Erholungsdauer nicht berechnet"


def _stress_source_parts(catalog, proxy_names) -> dict:
    """Bausteine der Datengrundlage (H-317), eine Quelle fuer ``stress_source_note``
    (Optimierer-Panel) und ``stress_note`` (gegliederter Hinweis, H-317b)."""
    names = dict(proxy_names or {})
    proxies = []
    for bucket, label in STRESS_BUCKET_LABELS.items():
        if bucket == "alternatives":
            proxies.append(STRESS_ALTERNATIVE_GOLD_TEXT)
        elif names.get(bucket):
            proxies.append(f"{label}: {names[bucket]}")
    scenarios = list(catalog or [])
    secondary = []
    for bucket, label in STRESS_BUCKET_LABELS.items():
        hits = [sc["label"] for sc in scenarios if any(
            ((e.get("sources") or {}).get(bucket) or {}).get("source_quality") == "secondary"
            for e in sc.get("annual_returns_bps", []))]
        if hits:
            where = "alle Szenarien" if len(hits) == len(scenarios) else _join_de(hits)
            secondary.append(f"{label} ({where})")
    # Codex C-H333-03 (#1164): Zellen mit Quellenguete ``assumption`` als Annahme benennen.
    assumed = []
    for bucket, label in STRESS_BUCKET_LABELS.items():
        hits = [f"{label} {e['year']} ({sc['label']})" if e.get("year") else f"{label} ({sc['label']})"
                for sc in scenarios for e in sc.get("annual_returns_bps", [])
                if ((e.get("sources") or {}).get(bucket) or {}).get("source_quality") == "assumption"]
        assumed.extend(hits)
    scenario_notes = []
    for sc in scenarios:
        notes = []
        for e in sc.get("annual_returns_bps", []):
            for bucket, label in STRESS_BUCKET_LABELS.items():
                note = ((e.get("sources") or {}).get(bucket) or {}).get("note")
                if note and note not in notes:
                    notes.append(note)
        if notes:
            scenario_notes.append(f"{sc['label']}: {'; '.join(notes)}")
    price = [sc["label"] for sc in scenarios if sc.get("recovery_basis") == "price"]
    return {
        "proxies": "Ersatzreihen je Anlageklasse (" + "; ".join(proxies) + ")",
        "secondary": f"{STRESS_SECONDARY_SOURCE_TEXT}: {'; '.join(secondary)}" if secondary else None,
        "assumed": f"{STRESS_ASSUMPTION_SOURCE_TEXT}: {'; '.join(assumed)}" if assumed else None,
        "scenario_notes": scenario_notes,
        "price_index": f"{_join_de(price)}: {STRESS_RECOVERY_PRICE_INDEX_NOTE}" if price else None,
    }


def stress_source_note(catalog, proxy_names) -> str:
    """Hinweis zur Datengrundlage der Stress-Szenarien (H-317)."""
    parts = _stress_source_parts(catalog, proxy_names)
    text = f"Datengrundlage: {parts['proxies']}."
    if parts["secondary"]:
        text += f" {parts['secondary']}."
    if parts["assumed"]:
        text += f" {parts['assumed']}."
    for note in parts["scenario_notes"]:
        text += f" {note}."
    text += f" {STRESS_RECOVERY_DEFINITION}"
    if parts["price_index"]:
        text += f"; {parts['price_index']}"
    return text + "."


# H-317b: Kursquelle je Szenario (ein Szenario immer aus EINER Quelle). Die
# amtliche Monatsendreihe der Schweizerischen Nationalbank fuellt nur die Zeit
# vor der Tagesreihe des Kursspeichers.
STRESS_FX_SNB_MONTHLY_LABEL = "Schweizerische Nationalbank, Monatsende"
STRESS_FX_DAILY_LABEL = "Tageskurse des Ares-Kursspeichers"
STRESS_FX_LABELS = {"snb_monthly": STRESS_FX_SNB_MONTHLY_LABEL, "daily": STRESS_FX_DAILY_LABEL}
STRESS_FX_SINGLE_SOURCE_TEXT = (
    "Je Szenario eine Kursquelle; reicht keine über den ganzen Stresszeitraum, wird das "
    "Szenario nicht ausgewiesen"
)
STRESS_FX_SNB_LIMIT_TEXT = "Kurse der Nationalbank sind Monatsendwerte, keine Tagesschlusskurse"
# Gliederung des Hinweises ueber der Stresstabelle (H-317b): Ueberschrift je
# Zeile, Stichpunkte mit fuehrendem «• ». Dieselbe Zeichenkette zeigen App, API
# und PDF; das PDF setzt Ueberschriften und Stichpunkte als eigene Absaetze.
STRESS_NOTE_BULLET = "• "
STRESS_NOTE_HEADINGS = ("Was gezeigt wird", "Datengrundlage", "Wechselkurse", "Grenzen")


# d1chf2 (H-354 P2-D): Stress eines CHF-Mandats mit Obligationen rechnet mit
# derselben Reihe wie der Backtest (Anleihen Schweiz, veroeffentlichte
# Jahreswerte in CHF). Traegt sie ein Szenario nicht (Phasen innerhalb eines
# Jahres, Jahre ohne Wert), wird es nicht berechnet.
# d1chf2 (H-354 P2-F): Quelle der veroeffentlichten Jahreswerte genannt (Owner-Liste: Lizenz).
STRESS_REFERENCE_PROXY_SUFFIX = "Quelle: SIX, veröffentlichte Jahreswerte, in {ccy}"
# d1chf3 (H-354 B-1): Stressphasen ohne veroeffentlichten Jahreswert rechnen
# mit einer kalibrierten Modellreihe aus SNB-Renditen (services.market_data.
# stress_bond_model); jede so gerechnete Phase traegt diesen Hinweis.
STRESS_REFERENCE_MODEL_SUFFIX = "ohne veröffentlichten Jahreswert modelliert (Quelle: SNB)"
STRESS_BOND_MODEL_NOTE = (
    "Obligationen Schweiz modelliert aus Renditen von CHF-Anleihen nach Schuldnerkategorie "
    "(Quelle: SNB; Duration 7 Jahre, Kategorien gleich gewichtet), nicht der Index selbst; "
    "Kreditaufschläge nur, soweit die Schuldnerkategorien sie abbilden"
)
STRESS_BOND_MODEL_REST_NOTE = (
    "Obligationen Schweiz: Rest bis zur veröffentlichten Jahresrendite des Index (Quelle: SIX), "
    "Phase davor modelliert (Quelle: SNB)"
)


def stress_reference_series_missing_text(series_names, currency) -> str:
    """Grund je nicht berechnetem Szenario (API/App ``message``)."""
    ccy = str(currency or "CHF").upper()
    return (
        f"Nicht berechnet: Für {_join_de([str(n) for n in series_names])} liegt für diesen "
        f"Stresszeitraum keine belegte Reihe in {ccy} vor; eine Reihe in anderer Währung wird "
        "nicht ersatzweise verwendet."
    )


def stress_note(currency, catalog_currency, catalog, proxy_names, unavailable_labels=(),
                fx_sources=None, reference_unavailable=None) -> str:
    """Gegliederter Hinweis zu den Stress-Szenarien (H-317b): «Was gezeigt
    wird», «Datengrundlage», «Wechselkurse», «Grenzen». ``fx_sources``:
    ``[(Szenario-Label, "daily"|"snb_monthly"), ...]`` der ausgewiesenen
    Szenarien (ohne Angabe entfaellt die Quelle je Szenario)."""
    ccy = str(currency or "CHF").upper()
    catalog_ccy = {k: str(v).upper() for k, v in (catalog_currency or {}).items()}
    parts = _stress_source_parts(catalog, proxy_names)
    converted = not (catalog_ccy and set(catalog_ccy.values()) == {ccy})
    shown = [stress_currency_note(ccy, catalog_currency)]
    shown.append(STRESS_RECOVERY_DEFINITION)
    basis = [parts["proxies"]]
    if parts["secondary"]:
        basis.append(parts["secondary"])
    if parts["assumed"]:  # int4b: Codex C-H333-03 auch im Kundenhinweis
        basis.append(parts["assumed"])
    rates: list[str] = []
    if converted:
        by_kind: dict[str, list[str]] = {}
        for label, kind in fx_sources or ():
            by_kind.setdefault(kind, []).append(str(label))
        for kind in ("snb_monthly", "daily"):
            if by_kind.get(kind):
                rates.append(f"{STRESS_FX_LABELS[kind]}: {_join_de(by_kind[kind])}")
        rates.append(STRESS_FX_SINGLE_SOURCE_TEXT)
    limits = list(parts["scenario_notes"])
    if parts["price_index"]:
        limits.append(f"Erholung (Mt.) bei {parts['price_index']}")
    if converted and any(kind == "snb_monthly" for _label, kind in fx_sources or ()):
        limits.append(STRESS_FX_SNB_LIMIT_TEXT)
    labels = [str(x) for x in unavailable_labels if x]
    if labels:
        limits.append(
            f"Nicht ausgewiesen: {_join_de(labels)}. Für diese Stresszeiträume fehlen die "
            f"Wechselkurse nach {ccy}; ohne Umrechnung zeigt Ares keine Zahlen"
        )
    # d1chf2 (H-354 P2-D): ``reference_unavailable``: (Szenario-Labels, Reihennamen).
    ref_labels, ref_series = reference_unavailable or ((), ())
    if ref_labels:
        limits.append(
            f"Nicht berechnet: {_join_de([str(x) for x in ref_labels])}. Für diese Stresszeiträume liegt "
            f"für {_join_de([str(n) for n in ref_series])} keine belegte Reihe in {ccy} vor; eine Reihe "
            "in anderer Währung wird nicht ersatzweise verwendet"
        )
    lines: list[str] = []
    for heading, items in zip(STRESS_NOTE_HEADINGS, (shown, basis, rates, limits)):
        if items:
            lines.append(heading)
            lines.extend(STRESS_NOTE_BULLET + _sentence(item) for item in items)
    return "\n".join(lines)


def _sentence(text: str) -> str:
    text = str(text).strip()
    return text if text.endswith((".", "!", "?")) else text + "."


def stress_note_blocks(text) -> list[tuple[str, str]]:
    """Zerlegt einen Stresshinweis in ``[("heading"|"bullet"|"text", Zeile)]``.
    Aeltere, ungegliederte Hinweise (eine Zeile) bleiben ein Absatz."""
    blocks: list[tuple[str, str]] = []
    for line in str(text or "").split("\n"):
        line = line.strip()
        if not line:
            continue
        if line.startswith(STRESS_NOTE_BULLET):
            blocks.append(("bullet", line[len(STRESS_NOTE_BULLET):]))
        elif line in STRESS_NOTE_HEADINGS:
            blocks.append(("heading", line))
        else:
            blocks.append(("text", line))
    return blocks


# Aeltere gebundene Stress-Inputs (vor der Umrechnung) tragen keinen Hinweis;
# ihre Zahlen sind Lokalwerte und werden so benannt.
STRESS_LEGACY_LOCAL_NOTE = (
    "Szenariorenditen in Lokalwährung der Referenzindizes des Ares-Szenariokatalogs, "
    "nicht in {ccy} umgerechnet; Währungseffekte gegenüber {ccy} sind nicht enthalten."
)


def stress_legacy_local_note(currency) -> str:
    return STRESS_LEGACY_LOCAL_NOTE.format(ccy=str(currency or "CHF").upper())


def stress_catalog_currency_text(catalog_currency) -> str:
    """«Aktien, Obligationen, Immobilien und Alternative Anlagen in USD, Liquidität in CHF»."""
    groups: dict[str, list[str]] = {}
    for bucket, label in STRESS_BUCKET_LABELS.items():
        ccy = str((catalog_currency or {}).get(bucket) or "").upper()
        if ccy:
            groups.setdefault(ccy, []).append(label)
    return ", ".join(f"{_join_de(labels)} in {ccy}" for ccy, labels in groups.items())


# H-306: Grund, wenn der A/B-Vergleich keine Sharpe-Ratio hat (K-25a: kein
# risikofreier Satz in den Kapitalmarktannahmen) -- «nicht messbar», nie 0.
AB_SHARPE_NOT_MEASURABLE = (
    "Sharpe-Ratio nicht messbar: Für diese Strategie liegt kein risikofreier Satz in den "
    "Kapitalmarktannahmen vor."
)


def stress_currency_note(currency, catalog_currency, unavailable_labels=()) -> str:
    """Waehrungshinweis der Stress-Szenarien in der Referenzwaehrung ``currency``:
    Notierungswaehrung je Anlageklasse, Umrechnung mit den Kursen des
    Stresszeitraums und die mangels Kursen nicht ausgewiesenen Szenarien."""
    ccy = str(currency or "CHF").upper()
    catalog = {k: str(v).upper() for k, v in (catalog_currency or {}).items()}
    if catalog and set(catalog.values()) == {ccy}:
        text = f"Szenariorenditen in {ccy} (Katalogwerte bereits in {ccy} notiert)."
    else:
        text = (
            f"Szenariorenditen in {ccy}: Katalogwerte ({stress_catalog_currency_text(catalog)}) "
            f"mit den Wechselkursen des Stresszeitraums (Kurs zu Beginn und Ende jeder Phase) in "
            f"{ccy} umgerechnet, Währungsrisiko ungesichert."
        )
    labels = [str(x) for x in unavailable_labels if x]
    if labels:
        text += (
            f" Nicht ausgewiesen: {_join_de(labels)}. Für diese Stresszeiträume fehlen die "
            f"Wechselkurse nach {ccy}; ohne Umrechnung zeigt Ares keine Zahlen."
        )
    return text


STRESS_RECOVERY_STATUS_NOT_APPLICABLE = "not_applicable"
STRESS_RECOVERY_STATUS_NOT_RECOVERED = "not_recovered"
STRESS_RECOVERY_STATUS_RECOVERED = "recovered"
STRESS_RECOVERY_STATUS_NOT_COMPUTED = "not_computed"


def stress_recovery_status(scenario) -> str:
    """Status der Erholungsdauer eines Stress-Szenarios (auch fuer aeltere
    Ergebnisse ohne ``recovery_status``)."""
    status = scenario.get("recovery_status")
    if status in (STRESS_RECOVERY_STATUS_NOT_APPLICABLE, STRESS_RECOVERY_STATUS_NOT_RECOVERED,
                  STRESS_RECOVERY_STATUS_RECOVERED, STRESS_RECOVERY_STATUS_NOT_COMPUTED):
        return status
    try:
        drawdown = int(scenario.get("max_drawdown_bps") or 0)
    except (TypeError, ValueError):
        drawdown = 0
    if drawdown <= 0:
        return STRESS_RECOVERY_STATUS_NOT_APPLICABLE
    months = scenario.get("recovery_months")
    if isinstance(months, bool) or not isinstance(months, int) or months <= 0:
        return STRESS_RECOVERY_STATUS_NOT_RECOVERED
    return STRESS_RECOVERY_STATUS_RECOVERED


def stress_recovery_text(scenario) -> str:
    """Anzeige: «N Mt.», «nicht anwendbar» oder «bis Stichtag nicht erholt»."""
    status = stress_recovery_status(scenario)
    if status == STRESS_RECOVERY_STATUS_NOT_APPLICABLE:
        return STRESS_RECOVERY_NOT_APPLICABLE
    if status == STRESS_RECOVERY_STATUS_NOT_RECOVERED:
        return STRESS_RECOVERY_NOT_RECOVERED
    if status == STRESS_RECOVERY_STATUS_NOT_COMPUTED:
        return STRESS_RECOVERY_NOT_COMPUTED
    return f"{int(scenario['recovery_months'])} Mt."

# ---------------------------------------------------------------------------
# H-292 BT-07 / Entscheid D5: Pflichthinweise des Strategie-Backtests.
#
# Owner-/Rechtsfreigabe ausstehend: der Wortlaut ALLER Texte dieses Abschnitts
# ist ein Vorschlag (H-292, 21.12.2026) und muss von Owner und Recht/Compliance
# freigegeben werden. Liste und Status: docs/compliance/backtest-hinweise.md.
# Eine Quelle fuer Kunden-PDF, JSON und App (Engine und PDF nutzen dieses
# Blatt ohne neue Modulkante); die Kosten kommen bereits formatiert herein.
#
# * simuliert / hypothetisch und «frühere Wertentwicklung» -- immer;
# * vor/nach Gebühren (D2): «nach Gebühren gemäss Vereinbarung» nur mit
#   fee_basis == "fee_agreement"; ohne Vereinbarung kein «Netto»;
# * Waehrung (D1): «umgerechnet, Währungsrisiko ungesichert» nur mit Beleg der
#   Umrechnung; sonst wird die fehlende Umrechnung offen genannt;
# * Aufloesung und Basis des maximalen Verlusts.
# ---------------------------------------------------------------------------
# --- Owner-/Rechtsfreigabe ausstehend (D5) ----------------------------------
# H-318a F-2: die Datenbasis heisst nicht pauschal «Indexdaten» -- die
# Standardreihen sind Kurse boersengehandelter Indexfonds; welche Reihe je
# Anlageklasse gilt, nennt ``data_source_notice``.
NOTICE_SIMULATED = (
    "Simulierte, hypothetische Wertentwicklung auf Basis historischer "
    "Marktdaten (eine Ersatzreihe je Anlageklasse) – keine tatsächlich erzielte Rendite."
)
NOTICE_PAST_PERFORMANCE = (
    "Frühere Wertentwicklung ist kein verlässlicher Indikator für künftige Ergebnisse."
)
NOTICE_GROSS = "Wertentwicklung vor Gebühren (brutto)."
# fee6: ``{basis}`` = ``with_fee_origin("nach Gebühren", Herkunft)`` -- «gemäss
# Vereinbarung» nur beim Mandat (H-353 Befund 1).
NOTICE_NET_AGREEMENT = (
    "Wertentwicklung {basis} ({fee}); "
    "die Wertentwicklung vor Gebühren steht im Kostenvergleich."
)
# Nur App/JSON (Beraterwerkzeug): das Kunden-PDF zeigt ohne Vereinbarung
# ausschliesslich Brutto-Werte (Owner-Entscheid 21.12. zu D2, strikt).
NOTICE_ASSUMED_COSTS = (
    "Wertentwicklung nach angenommener Gebühr von {fee} p.a. (frei eingegeben, "
    "keine Gebührenvereinbarung; Kunden-PDF: vor Gebühren)."
)
# [INT] 3d: Abzugskonvention des Backtests (compound_wealth_path: Faktor
# (1 + r) x (1 - Satz) je Jahr, bei Tageswerten zeitanteilig, ueber das Jahr
# gleich) -- anders als die Prognose (core.fee_agreement: Satz auf das
# Vermoegen zu Jahresbeginn, W x (1 + r - Satz)). Eine Textquelle fuer App,
# API und PDF.
NOTICE_FEE_DEDUCTION_CONVENTION = (
    "Abzug: der Jahressatz auf den Jahresendwert vor Gebühren, d. h. Rendite netto = "
    "(1 + Rendite brutto) × (1 − Satz) − 1 (bei Tageswerten zeitanteilig); "
    "die Prognose zieht den Satz vom Vermögen zu Jahresbeginn ab."
)
# H-324 P1-1 (b): Staffel im Backtest -- Gebuehr F(V) auf dem Jahresendwert.
NOTICE_FEE_SCHEDULE_RATE_PREFIX = "Gebühr nach Staffel, auf dem Startvermögen effektiv "
NOTICE_FEE_SCHEDULE_DEDUCTION = (
    "Abzug: die Gebühr nach Staffel (Mindest- und Pauschalgebühr eingeschlossen) jedes Jahr auf "
    "dem Jahresendwert vor Gebühren V, d. h. Rendite netto = (1 + Rendite brutto) × "
    "(1 − Gebühr(V) / V) − 1; die Prognose rechnet mit dem effektiven Satz auf dem heutigen Vermögen."
)
NOTICE_FEE_SCHEDULE_DEDUCTION_DAILY = (
    "Abzug: die Gebühr nach Staffel (Mindest- und Pauschalgebühr eingeschlossen) zeitanteilig auf "
    "dem Tageswert vor Gebühren V, d. h. je Tag Rendite netto = (1 + Rendite brutto) × "
    "(1 − Gebühr(V) / V)^(Tage/Jahr) − 1; die Prognose rechnet mit dem effektiven Satz auf dem "
    "heutigen Vermögen."
)
# H-306 AUD-BT-10: genau die abgezogenen Saetze nennen, keine Produktkosten
# behaupten; die Kostenbasis des Benchmarks steht immer daneben.
NOTICE_AGREEMENT_COMPONENTS = (
    "Abgezogen: {components} p.a.; Produktkosten (TER) der Anlageinstrumente sind nicht abgezogen."
)
# H-306 Rest 6: welche Gebuehrenannahme gilt (Mandat oder Firma).
NOTICE_FEE_SOURCE_MANDATE = (
    "Gebührenannahme: Gebührenvereinbarung dieses Mandats (festgehalten im aktuellen "
    "Empfehlungslauf, wie im Kostenausweis)."
)
# fee6d: Lauf, dessen Gebuehren belegt die Policy des Laufs sind.
NOTICE_FEE_SOURCE_RUN_FIRM = (
    "Gebührenannahme: Gebührenvorgabe der Firma, festgehalten im aktuellen Empfehlungslauf "
    "(wie im Kostenausweis), nicht mandatsspezifisch vereinbart."
)
NOTICE_FEE_SOURCE_FIRM = (
    "Gebührenannahme: aktuelle Gebührenvorgabe der Firma, nicht mandatsspezifisch vereinbart "
    "(für dieses Mandat liegt kein Empfehlungslauf zur aktuellen Strategie vor)."
)
# H-318a F-1: Soll-Allokation ohne Lauf -- ihre gespeicherte Kostenbasis.
NOTICE_FEE_SOURCE_STRATEGY = (
    "Gebührenannahme: Gebührenvorgabe der Firma bei der Berechnung dieser Strategie, nicht "
    "mandatsspezifisch vereinbart (für dieses Mandat liegt kein Empfehlungslauf zur aktuellen "
    "Strategie vor)."
)
# fee6: ohne gespeicherte Herkunft (aeltere Ergebnisse) weder Mandat noch Firma.
NOTICE_FEE_SOURCE_UNDOCUMENTED = (
    "Gebührenannahme: Herkunft nicht dokumentiert; ob die Sätze mit diesem Mandat "
    "vereinbart sind, ist nicht belegt."
)
# fee6b: gespeicherte Strategie-Kostenbasis, belegt auf der Vereinbarung dieses Mandats.
NOTICE_FEE_SOURCE_STRATEGY_MANDATE = (
    "Gebührenannahme: Gebührenvereinbarung dieses Mandats, auf der die gespeicherte "
    "Kostenbasis dieser Strategie beruht (wie in der Prognose)."
)
FEE_SOURCE_NOTICES = {
    "mandate_recommendation_run": NOTICE_FEE_SOURCE_MANDATE,
    "strategy_cost_basis_mandate_agreement": NOTICE_FEE_SOURCE_STRATEGY_MANDATE,
    "recommendation_run_firm_policy": NOTICE_FEE_SOURCE_RUN_FIRM,
    "firm_current_policy": NOTICE_FEE_SOURCE_FIRM,
    "strategy_cost_basis": NOTICE_FEE_SOURCE_STRATEGY,
}
# fee6d (H-311 WM-13): Umfang des Kostenausweises -- die Gebuehren nennen die
# belegte Herkunft des Laufs (core.fee_agreement.recommendation_run_fee_origin),
# nie fest «gemäss Gebührenvereinbarung». Dieselben Saetze rendern PDF
# (services/pdf/components/kostenausweis.py) und Reporting (Kostenausweis.tsx,
# Text vom Server; Rueckfall ohne Serverfeld = unbelegt, Gleichheit per Test).
COST_SCOPE_FEES_UNDOCUMENTED = "Gebühren (Herkunft nicht dokumentiert)"
COST_SCOPE_INCLUDED_TEMPLATE = (
    "Enthalten: {fees}, Produktkosten (TER), geschätzte Transaktionskosten der Umsetzung "
    "und MWST, soweit ausgewiesen."
)
# Rueckfall des Reporting ohne Serverfeld: nennt keine Herkunft (der React-
# Kanal behauptet selbst keine, fee6c); PDF ohne Feld: unbelegt.
COST_SCOPE_INCLUDED_NO_ORIGIN = (  # = COST_SCOPE_INCLUDED_TEMPLATE mit «Gebühren» (Test)
    "Enthalten: Gebühren, Produktkosten (TER), geschätzte Transaktionskosten der Umsetzung "
    "und MWST, soweit ausgewiesen."
)
COST_SCOPE_NOT_CAPTURED = (
    "Nicht erfasst: Ausgabe- und Rücknahmekommissionen, Ausstiegs- und "
    "Saldierungskosten, Performance Fees, produktinterne Transaktionskosten "
    "ausserhalb der TER und Kosten späteren Rebalancings."
)


def cost_scope_included(origin: str | None) -> str:
    """«Enthalten: Gebühren gemäss Vereinbarung|Firmenvorgabe, …» bzw.
    «Gebühren (Herkunft nicht dokumentiert)» fuer jede andere Herkunft."""
    lead = FEE_ORIGIN_LEADS.get(str(origin or ""))
    fees = f"Gebühren {lead}" if lead else COST_SCOPE_FEES_UNDOCUMENTED
    return COST_SCOPE_INCLUDED_TEMPLATE.format(fees=fees)


NOTICE_BENCHMARK_GROSS = "Benchmark vor Gebühren (brutto)."
# H-318a F-2 (TER-Teil): die Standardreihen sind Kurse boersengehandelter
# Indexfonds (services/market_data/annual_returns_backfill.py); deren Fondskosten
# sind in beiden Reihen bereits enthalten -- kein zusaetzlicher TER-Abzug, der
# Vergleichsindex ist ueber diese Fonds investierbar (nach Fondskosten).
FUND_BASIS_FUNDS = "funds"
FUND_BASIS_MIXED = "mixed"
FUND_BASIS_INDEX = "index"
NOTICE_TER_NOT_DEDUCTED = "Produktkosten (TER) der Anlageinstrumente sind nicht abgezogen."
NOTICE_FUND_COSTS_INCLUDED = (
    "Die Renditereihen sind Kurse börsengehandelter Indexfonds; deren Fondskosten sind "
    "bereits enthalten und werden nicht zusätzlich abgezogen."
)
NOTICE_FUND_COSTS_PARTIAL = (
    "Ein Teil der Renditereihen sind Kurse börsengehandelter Indexfonds (deren Fondskosten "
    "bereits enthalten); bei den übrigen Reihen sind Produktkosten (TER) nicht abgezogen."
)
NOTICE_BENCHMARK_FUNDS = (
    "Vergleichsindex investierbar über Indexfonds, nach deren Fondskosten, "
    "ohne Vermögensverwaltungsgebühr."
)


def fund_cost_basis(series: list | tuple | None) -> str | None:
    """``data_source_series`` -> ``funds`` (alle gezeigten Reihen sind ETF,
    Kurse nach Fondskosten), ``mixed``, ``index`` oder ``None`` (nicht belegt).

    H-349 P2-1: entscheidend ist die Art je Reihe (viertes Element), nicht ob
    die Reihe einen Proxy-Namen hat. Eine benannte Ersatzreihe ohne belegte
    Art (aeltere Ergebnisse, «market_series») -> ``None``: keine Aussage
    «nach Fondskosten»."""
    if not series:
        return None
    funds = []
    for item in series:
        if len(item) < 2:
            continue
        if not item[1]:
            funds.append(False)  # erfasste Renditereihe: keine Fondsreihe belegt
            continue
        kind = item[3] if len(item) > 3 else None
        if kind == PROXY_KIND_INDEX_FUND:
            funds.append(True)
        elif kind in PROXY_KINDS_NOT_FUND:
            funds.append(False)
        else:
            return None
    if not funds:
        return None
    if all(funds):
        return FUND_BASIS_FUNDS
    return FUND_BASIS_MIXED if any(funds) else FUND_BASIS_INDEX


def strategy_basis_short(fee_bps, fee_basis, fee_source=None) -> str:
    """Kostenbasis der SOLL-Reihe fuer Spaltenkopf und Legende (C305-01: nach
    Herkunft, nicht nach Satz) -- PDF, App und API gleich (fee6: «gemäss
    Vereinbarung» nur beim Mandat)."""
    origin = fee_origin(fee_basis, fee_source)
    if deducts_agreement_fee(origin):
        return with_fee_origin("nach Gebühren", origin)
    return "nach angenommener Gebühr" if int(fee_bps or 0) > 0 else "vor Gebühren"


def gap_years_text(years) -> str:
    """«2022» bzw. «2021 und 2022» bzw. «2019, 2021 und 2022»."""
    items = [str(int(y)) for y in years]
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " und " + items[-1]


def not_measurable_foot(reasons) -> str:
    """H-340: «nicht messbar» – Gründe als ganze Sätze (Satzanfang gross)."""
    sentences = []
    for reason in dict.fromkeys(str(r).strip() for r in reasons if r):
        sentences.append(reason[:1].upper() + reason[1:])
    return METRIC_NOT_MEASURABLE_FOOT_TEXT.format(reasons=" ".join(sentences))


def benchmark_basis_short(fee_bps, data_source_series=None) -> str:
    """H-318a F-2/F-7: Kostenbasis des Vergleichsindex -- bei Indexfonds-Reihen
    «nach Fondskosten», nie «brutto»."""
    if int(fee_bps or 0) > 0:
        return "nach angenommener Gebühr"
    if fund_cost_basis(data_source_series) == FUND_BASIS_FUNDS:
        return "nach Fondskosten, ohne Vermögensverwaltungsgebühr"
    return "vor Gebühren"


def series_cost_basis(result) -> dict[str, str]:
    """H-318a F-7: ``{"soll", "benchmark"}`` Kurzlabels eines Backtest-Ergebnisses."""
    context = result.get("benchmark_context") or {}
    return {
        "soll": strategy_basis_short(result.get("strategy_fee_bps"), result.get("fee_basis"), result.get("fee_source")),
        "benchmark": benchmark_basis_short(context.get("benchmark_fee_bps", result.get("benchmark_fee_bps")),
                                           result.get("data_source_series")),
    }


def product_cost_sentence(fund_basis: str | None) -> str:
    """Satz zu den Produktkosten passend zur Datenbasis (nie doppelt abziehen)."""
    if fund_basis == FUND_BASIS_FUNDS:
        return NOTICE_FUND_COSTS_INCLUDED
    if fund_basis == FUND_BASIS_MIXED:
        return NOTICE_FUND_COSTS_PARTIAL
    return NOTICE_TER_NOT_DEDUCTED
# C305-01 (Codex H-305): frei eingegebene Saetze heissen «angenommene Gebühr».
NOTICE_BENCHMARK_ASSUMED = "Benchmark nach angenommener Gebühr von {fee} p.a. (frei eingegeben)."
# Codex C-H333-04: Aussage zur Investierbarkeit der Indexgrundlage nur, wenn eine
# Vergleichsreihe gezeigt wird, und passend zu ihrer Kostenbasis: brutto ist der
# Indexvergleich selbst nicht investierbar; netto beruht die Reihe auf dieser
# Indexgrundlage, abgezogen ist allein die angenommene Gebuehr.
NOTICE_INDEX_COMPARISON_GROSS = "Der Indexvergleich brutto ist nicht direkt investierbar."
NOTICE_INDEX_COMPARISON_NET = (
    "Die Benchmark netto beruht auf einer nicht direkt investierbaren Indexreihe; "
    "abgezogen ist nur die angenommene Gebühr."
)


def index_comparison_note(*, benchmark_shown: bool, benchmark_fee_bps, funds: bool) -> str:
    """Satz zur Indexgrundlage der Vergleichsreihe (leer ohne Vergleich oder bei
    Indexfonds, die nach Fondskosten investierbar sind)."""
    if not benchmark_shown or funds:
        return ""
    return NOTICE_INDEX_COMPARISON_NET if int(benchmark_fee_bps or 0) > 0 else NOTICE_INDEX_COMPARISON_GROSS


NOTICE_CURRENCY_CONVERTED = "Renditen in {ccy} umgerechnet, Währungsrisiko ungesichert."
# d1chf3 (H-354 B-7): ein Teil der Reihen notiert schon in der Referenzwaehrung
# (CHF: Obligationen, Immobilien, Liquiditaet) -- nur die uebrigen sind umgerechnet.
NOTICE_CURRENCY_CONVERTED_SOME = (
    "Renditen der Reihen in {foreign} in {ccy} umgerechnet, Währungsrisiko ungesichert; "
    "Reihen in {ccy} ohne Umrechnung."
)
NOTICE_CURRENCY_NATIVE = "Renditen in {ccy}, keine Währungsumrechnung erforderlich."
NOTICE_CURRENCY_UNCONVERTED = (
    "Renditen der Ersatzreihen ohne Umrechnung in {ccy}; Währungseffekte sind nicht berücksichtigt."
)
# H-306 AUD-BT-03 (D9/BT-12): Renditebasis je Reihe, nie eine stille
# Total-Return-Anmutung. Schluessel wie services.market_data.return_provenance.
RETURN_BASIS_TEXTS = {
    "TR": "Gesamtrendite (Erträge wieder angelegt)",
    "TR_EST": "geschätzte Gesamtrendite (Kursrendite zuzüglich geschätzter Dividenden)",
    "PR": "Kursrendite ohne Dividenden und Erträge",
    # H-328: Instrument ohne Ausschuettung -- Kursrendite = Gesamtrendite.
    "PR_NO_DISTRIBUTION": "Kursrendite eines Instruments ohne Ausschüttungen (entspricht der Gesamtrendite)",
    "MODEL_ACCRUAL": "modellierter Zinsertrag aus einer Zinssatzreihe",
    "gemischt": "gemischte Renditebasis (Gesamt- und Kursrenditen)",
}
RETURN_BASIS_UNKNOWN_TEXT = "Renditebasis unbekannt (Dividenden und Erträge nicht belegt)"
# H-328 (Koordinator-Entscheid 27.12.2026): Backtest und Benchmark rechnen nur
# mit Gesamtrenditen. Sperrtext je Ursache
# (services.market_data.return_provenance.NON_TR_*).
TOTAL_RETURN_GAP_TEXTS = {
    "price_return": "nur Kursrenditen ohne Dividenden und Erträge",
    "estimated": "nur geschätzte Gesamtrenditen (Kursrendite zuzüglich geschätzter Dividenden)",
    "unknown": "Renditebasis nicht erfasst: ob Dividenden und Erträge enthalten sind, ist nicht belegt",
}
BACKTEST_PRICE_RETURN_ONLY_TEXT = (
    "Für {parts} fehlt eine belegte Gesamtrendite ({what}). Backtest und Benchmark rechnen "
    "nur mit Gesamtrenditen (Erträge wieder angelegt), weil eine Kursrendite die "
    "Wertentwicklung ausschüttender Anlagen unterschätzt; der {scope} wird deshalb nicht "
    "gerechnet."
)
# H-328 P2-6 (Pruefer A1177): Handlungsanweisungen richten sich an Beratung und
# Administration -- nur in API und App (``advisor_action``/``advisor_notes``),
# nie im Kunden-PDF.
ADVISOR_ACTION_LOAD_TOTAL_RETURN = "Für diese Reihen in der Administration eine Gesamtrendite laden."
ADVISOR_ACTION_RELOAD_SERIES = "Die Reihe in der Administration vollständig neu laden (überschreiben)."
ADVISOR_ACTION_REVIEW_SERIES = "Die Reihe in der Administration prüfen und neu laden."
ADVISOR_ACTION_MAINTAIN_DAILY = "Tageskurse in der Administration pflegen."
BACKTEST_DAILY_FALLBACK_TEXT = (
    "Keine ausreichenden täglichen Kursdaten vorhanden — der Backtest wird auf jährlicher "
    "Auflösung gerechnet."
)
# H-328 A1 (Pruefer A1177): Kundenhinweis zu mehreren Abrufen derselben Reihe,
# ohne Quellcodes und Ticker (Einzelheiten nur fuer die Beratung und in der API).
NOTICE_PRICE_SOURCE_CONFLICT = (
    "Für die Tageskurse {series} lagen mehrere Abrufe vor; verwendet wurde je Reihe durchgehend "
    "{which}, ohne tageweisen Wechsel zwischen den Abrufen."
)
NOTICE_PRICE_SOURCE_WHICH = {True: "der vollständigere Abruf", False: "der Abruf mit Vorrang nach fester Regel"}
NOTICE_FX_SOURCE_CONFLICT = (
    "Für {days} lagen Wechselkurse aus mehreren Abrufen mit abweichenden Werten "
    "vor; verwendet wurde je Stichtag der Kurs mit Vorrang nach fester Regel."
)


# H-343 (Codex C-H343-02/03/04): Befundtexte der Tagesreihe
# (services.backtest_data). Die Wechselkursschranke ist der Faktor 1.3 in
# beide Richtungen: Anstieg ueber +30 %, Rueckgang ueber 1 - 1/1.3 = 23.0769... %.
DAILY_SERIES_SPLICE_SYMBOL_TEXT = "Kurse verschiedener Instrumente oder Kurse ohne Instrumentangabe"
DAILY_JUMP_SPLIT_SUSPECT_TEXT = (
    "im Verhältnis eines Aktiensplits bis auf die Rappenrundung (Splitverdacht: ein Split-Ereignis ist "
    "nicht belegt, die Reihe wäre an diesem Tag nicht bereinigt)"
)
DAILY_JUMP_FX_TEXT = (
    "über der Schranke für Wechselkurse gegen CHF (Änderung an einem Tag um mehr als den Faktor 1.3: "
    "Anstieg über +30 % oder Rückgang über −23.0769… %; als Datenfehler behandelt, nicht als Marktbewegung)"
)


def price_source_conflict_notice(labels: list | tuple, *, most_complete: bool) -> str:
    return NOTICE_PRICE_SOURCE_CONFLICT.format(
        series=", ".join(str(x) for x in labels), which=NOTICE_PRICE_SOURCE_WHICH[bool(most_complete)])


def fx_source_conflict_notice(count: int) -> str:
    days = "einen verwendeten Stichtag" if int(count) == 1 else f"{int(count)} verwendete Stichtage"
    return NOTICE_FX_SOURCE_CONFLICT.format(days=days)
BACKTEST_PRICE_RETURN_ONLY_SCOPE = {"backtest": "Backtest", "sub_benchmark": "Sub-Asset-Benchmark"}


def total_return_gap_text(items: list | tuple, scope: str = "backtest") -> str:
    """``items`` = ``[(Bezeichnung, Ursache, Zeitraum | None)]`` der gesperrten
    Reihen; ein Satz, Ursachen in fester Reihenfolge."""
    causes = list(dict.fromkeys(c for _l, c, _p in items))
    parts = ", ".join(f"{label} ({period})" if period else label for label, _c, period in items)
    what = "; ".join(TOTAL_RETURN_GAP_TEXTS[c] for c in causes)
    return BACKTEST_PRICE_RETURN_ONLY_TEXT.format(
        parts=parts, what=what, scope=BACKTEST_PRICE_RETURN_ONLY_SCOPE[scope],
    )
NOTICE_RETURN_BASIS_ALL = "Renditebasis: {basis} für alle Reihen."
NOTICE_RETURN_BASIS_BY_SERIES = "Renditebasis je Reihe: {parts}."
NOTICE_RETURN_BASIS_NOT_RECORDED = (
    "Renditebasis der Kursdaten nicht hinterlegt: ob Dividenden und Erträge enthalten sind, "
    "ist nicht belegt."
)
NOTICE_RESOLUTION_ANNUAL = "Auflösung: Jahresrenditen je Kalenderjahr."
NOTICE_RESOLUTION_DAILY = "Auflösung: tägliche Schlusskurse."
NOTICE_DRAWDOWN_ANNUAL = (
    "Jahresend-Drawdown: auf Jahresendwerten berechnet; Verluste innerhalb eines "
    "Jahres sind nicht erfasst und können grösser sein."
)
NOTICE_DRAWDOWN_DAILY = "Max. Drawdown auf Tageswerten berechnet."
# H-311 WM-09: Grenzen der Methode (services/backtest_strategy.py: heutige
# SOLL-Gewichte auf die Vergangenheit, kein Transaktions-/Rebalancingabzug,
# keine Steuern des Anlegers).
# H-314 W4-2 §10: Pflichtsatz «damals hätte die Strategie anders ausgesehen»
# ergaenzt (ein Satz, keine zweite Fassung derselben Grenze).
NOTICE_METHOD_LIMITS = (
    "Rückschau: Die heute festgelegten Strategiegewichte werden rückwirkend auf "
    "die Vergangenheit angewendet; damals hätte die Strategie anders ausgesehen. "
    "Transaktions- und Rebalancingkosten sind nicht abgezogen; Steuern des Anlegers "
    "sind nicht berücksichtigt."
)
# --- Ende Owner-/Rechtsfreigabe ausstehend ----------------------------------

FEE_BASIS_AGREEMENT = "fee_agreement"
FEE_BASIS_USER_INPUT = "user_input"

# ---------------------------------------------------------------------------
# C305-01 (Codex H-305): Herkunft und Abzug der Kosten GETRENNT.
#
# Befund: eine frei eingegebene Strategie-/Vergleichsgebuehr ergab
# ``fee_basis=user_input`` und zugleich ``cost_basis={strategy: net,
# benchmark: net}`` -- das oeffentliche Feld behauptete vertragliches Netto.
# Jetzt: ``fee_origin`` (Herkunft je Seite) und ``fee_deduction`` (abgezogener
# Satz je Seite, MWST-Status) sind eigene Felder; ``cost_basis`` (Alt-Feld)
# wird aus der HERKUNFT abgeleitet, nie aus dem Satz allein:
#
# * ``agreed_mandate``  -- Vereinbarung dieses Mandats (Empfehlungslauf):
#   «net», auch beim vereinbarten Nullsatz (vereinbart 0 = netto);
# * ``firm_policy_not_mandate_specific`` -- aktuelle Vereinbarung der Firma
#   (kein Lauf zum Mandat): «net», sichtbar «nicht mandatsspezifisch»;
# * ``assumed_user_input`` -- frei eingegeben: «assumed», Text «nach
#   angenommener Gebühr», nie «net»;
# * ``none`` -- keine Kosten: «gross» (vor Gebühren).
#
# Die Vergleichsseite (Benchmark) hat keine Kundenvereinbarung: nur
# ``assumed_user_input`` oder ``none``, nie «net».
FEE_ORIGIN_AGREED_MANDATE = "agreed_mandate"
FEE_ORIGIN_FIRM_POLICY = "firm_policy_not_mandate_specific"
FEE_ORIGIN_ASSUMED = "assumed_user_input"
FEE_ORIGIN_NONE = "none"
# fee6 (H-353 Befund 1): Vereinbarung abgezogen, Herkunft aber nicht belegt
# (Ergebnis ohne ``fee_source``) -- netto, Text «Herkunft nicht dokumentiert».
FEE_ORIGIN_UNDOCUMENTED = "agreement_origin_undocumented"
# Herkunft je ``fee_source`` (services.backtest_data.FEE_SOURCE_*): nur der Lauf
# des Mandats belegt eine Mandatsvereinbarung.
_FEE_SOURCES_FIRM = ("firm_current_policy", "strategy_cost_basis", "recommendation_run_firm_policy")  # fee6d: Lauf mit Policy-Kopie
# Spiegel von core.fee_agreement.FEE_ORIGIN_LEADS / FORECAST_ORIGIN_UNDOCUMENTED /
# with_fee_origin (beide reine Blaetter; Gleichheit per Test
# tests/test_fee6_fee_origin_channels.py).
FEE_ORIGIN_LEADS = {
    FEE_ORIGIN_AGREED_MANDATE: "gemäss Vereinbarung",
    FEE_ORIGIN_FIRM_POLICY: "gemäss Firmenvorgabe",
}
FEE_ORIGIN_UNDOCUMENTED_TEXT = "Herkunft nicht dokumentiert"
COST_BASIS_NET = "net"
COST_BASIS_ASSUMED = "assumed"
COST_BASIS_GROSS = "gross"
_FEE_SOURCE_MANDATE_RUN = "mandate_recommendation_run"
# fee6b: gespeicherte Strategie-Kostenbasis, am Datensatz dieses Mandats belegt
# (services.backtest_data.FEE_SOURCE_STRATEGY_BASIS_MANDATE; Entscheidung in
# core.fee_agreement.strategy_cost_basis_origin, wie die Prognose).
_FEE_SOURCES_MANDATE = (_FEE_SOURCE_MANDATE_RUN, "strategy_cost_basis_mandate_agreement")
# MWST (Koordinator 24.12.): die Saetze der Vereinbarung sind netto exkl.
# MWST. Ist die Firma steuerpflichtig mit bekanntem Satz, zieht der Backtest
# wie Prognose und Kostenausweis Satz x (1 + MWST) ab (Status ``included``);
# sonst sichtbar «ohne MWST» (``rate_missing``/``unknown``) bzw. ohne Zusatz
# (``not_liable``). Freie Eingaben und die Vergleichsseite: ``not_applicable``
# (angenommene Gebuehr, kein MWST-Zuschlag). Werte wie core.fee_agreement.
FEE_VAT_INCLUDED = "included"
FEE_VAT_NOT_LIABLE = "not_liable"
FEE_VAT_RATE_MISSING = "rate_missing"
FEE_VAT_UNKNOWN = "unknown"
FEE_VAT_NOT_APPLICABLE = "not_applicable"
# [INT] 3d: Satz zum MWST-Status wortgleich wie die Prognose-Kostenbasis
# (core.fee_agreement.FORECAST_VAT_NOTES, Test test_int3d_fee_wording); so
# sagt auch der Backtest bei nicht steuerpflichtiger Firma, dass keine MWST
# abgezogen ist.
FEE_VAT_NOTES = {
    FEE_VAT_INCLUDED: "Die Mehrwertsteuer ist wie im Kostenausweis enthalten.",
    FEE_VAT_NOT_LIABLE: "Keine Mehrwertsteuer: die Firma ist nicht mehrwertsteuerpflichtig.",
    FEE_VAT_RATE_MISSING: (
        "Mandatsgebühren ohne MWST: die Firma ist mehrwertsteuerpflichtig, aber ohne "
        "gültigen MWST-Satz erfasst (wie im Kostenausweis nicht enthalten)."
    ),
    FEE_VAT_UNKNOWN: "Mandatsgebühren ohne MWST: MWST-Status der Firma nicht übergeben.",
}


def fee_vat_clause(vat_status: str | None, vat_rate_bps: int | None) -> str:
    """Zusatz zum Satz: « zzgl. MWST 8.1 %» / « ohne MWST» / «»."""
    if vat_status == FEE_VAT_INCLUDED and vat_rate_bps:
        return f" zzgl. MWST {vat_rate_bps / 100:g} %"
    if vat_status in (FEE_VAT_RATE_MISSING, FEE_VAT_UNKNOWN):
        return " ohne MWST"
    return ""


def agreed_fee_label(annual_bps: int, vat_status: str | None, vat_rate_bps: int | None) -> str:
    """Satz der Vereinbarung in derselben Form wie die Prognose-Kostenbasis
    (core.fee_agreement.forecast_cost_basis, [INT] 3d): «1.20 % p.a.»,
    «1.20 % p.a. zzgl. MWST 8.1 % = 1.30 % p.a.» oder «1.20 % p.a. ohne MWST»."""
    text = f"{annual_bps / 100:.2f} % p.a." + fee_vat_clause(vat_status, vat_rate_bps)
    if vat_status == FEE_VAT_INCLUDED and vat_rate_bps:
        text += f" = {annual_bps * (10_000 + vat_rate_bps) / 10_000 / 100:.2f} % p.a."
    return text


def with_fee_origin(text, origin) -> str:
    """= core.fee_agreement.with_fee_origin (Spiegel, siehe oben)."""
    lead = FEE_ORIGIN_LEADS.get(str(origin or ""))
    return f"{text} {lead}" if lead else f"{text}, {FEE_ORIGIN_UNDOCUMENTED_TEXT}"


def fee_origin(fee_basis: str | None, fee_source: str | None = None) -> str:
    """Herkunft der Strategie-Kosten. fee6: Mandat nur mit dem Lauf des
    Mandats, Firma nur mit belegter Firmenquelle; ohne Quellangabe (aeltere
    Ergebnisse) «Herkunft nicht dokumentiert», nie «gemäss Vereinbarung»."""
    if fee_basis == FEE_BASIS_AGREEMENT:
        if fee_source in _FEE_SOURCES_MANDATE:
            return FEE_ORIGIN_AGREED_MANDATE
        return FEE_ORIGIN_FIRM_POLICY if fee_source in _FEE_SOURCES_FIRM else FEE_ORIGIN_UNDOCUMENTED
    if fee_basis == FEE_BASIS_USER_INPUT:
        return FEE_ORIGIN_ASSUMED
    return FEE_ORIGIN_NONE


def benchmark_fee_origin(benchmark_fee_bps: object) -> str:
    """Vergleichsseite: freie Eingabe oder keine Kosten -- nie vereinbart."""
    return FEE_ORIGIN_ASSUMED if int(benchmark_fee_bps or 0) > 0 else FEE_ORIGIN_NONE


def cost_basis_for_origin(origin: str | None) -> str:
    """Alt-Feld ``cost_basis``: «net» nur mit Vereinbarung."""
    if deducts_agreement_fee(origin):
        return COST_BASIS_NET
    if origin == FEE_ORIGIN_ASSUMED:
        return COST_BASIS_ASSUMED
    return COST_BASIS_GROSS


def is_agreed_origin(origin: str | None) -> bool:
    """fee6: wahr NUR fuer die dokumentierte Mandatsvereinbarung -- die einzige
    Herkunft, die «gemäss Vereinbarung» tragen darf."""
    return origin == FEE_ORIGIN_AGREED_MANDATE


def deducts_agreement_fee(origin: str | None) -> bool:
    """Netto aus einer Gebuehrenvereinbarung bzw. -vorgabe abgezogen (Mandat,
    Firma oder Herkunft nicht dokumentiert) -- Rechenbasis, keine Textaussage."""
    return origin in (FEE_ORIGIN_AGREED_MANDATE, FEE_ORIGIN_FIRM_POLICY, FEE_ORIGIN_UNDOCUMENTED)


# C305-01: Nullsatz aus der Vereinbarung -- netto, ohne Kostenvergleich (netto = brutto).
NOTICE_NET_AGREEMENT_ZERO = (
    "Wertentwicklung {basis} (0.00 % p.a.); ohne jährlichen Satz entspricht die "
    "Wertentwicklung netto der vor Gebühren."
)

NOTICE_KEYS = ("simulated", "past_performance", "costs", "currency", "return_basis",
               "data_source", "resolution", "drawdown_basis", "method_limits")

# H-306 (CIO-Punkt): Herkunft je Renditereihe -- neutraler Proxy-Name,
# Ursprungswaehrung, Umrechnung; die Proxies bilden nicht die Anlageklassen
# des Mandats in der Referenzwaehrung ab.
NOTICE_DATA_SOURCE_NOT_RECORDED = "Datenquellen der Renditereihen nicht hinterlegt."
NOTICE_BLOCKED_CURRENCY = (
    "Referenzwährung {ccy}; eine Umrechnung der Reihen entfällt, weil der Backtest nicht gerechnet ist."
)
NOTICE_BLOCKED_RETURN_BASIS = "Renditebasis: entfällt, weil der Backtest nicht gerechnet ist."
NOTICE_BLOCKED_DATA_SOURCE = "Datenquellen: entfällt, weil der Backtest nicht gerechnet ist."
# H-318a F-2: Art der Ersatzreihe (services.market_data.return_provenance.
# proxy_series_kind). Die Standardreihen der Hauptanlageklassen sind Kurse
# boersengehandelter Indexfonds: deren Fondskosten sind im Kurs schon
# enthalten -- das sagt der Text, statt «Indizes» zu behaupten.
PROXY_KIND_INDEX_FUND = "index_fund"
# H-349 P2-1: Art je Reihe aus der Instrumentart der Katalogzeile.
PROXY_KIND_INDEX_TOTAL_RETURN = "index_total_return"
PROXY_KIND_INDEX_PRICE_RETURN = "index_price_return"
# d1chf2 (H-354 P3-4): Index, nur als veroeffentlichte Jahreswerte (0.1 %) belegt.
PROXY_KIND_INDEX_PUBLISHED_ANNUAL = "index_published_annual"
PROXY_KIND_FUTURE = "future"
PROXY_KIND_SPOT = "spot"
PROXY_KIND_RATE = "rate"
# Aeltere gespeicherte Ergebnisse: Sub-Asset-Reihe ohne belegte Art.
PROXY_KIND_MARKET_SERIES = "market_series"
PROXY_KINDS_NOT_FUND = frozenset({PROXY_KIND_INDEX_TOTAL_RETURN, PROXY_KIND_INDEX_PRICE_RETURN,
                                  PROXY_KIND_INDEX_PUBLISHED_ANNUAL,
                                  PROXY_KIND_FUTURE, PROXY_KIND_SPOT, PROXY_KIND_RATE})
# Bezeichnung der Art hinter dem neutralen Namen, in allen Kanaelen gleich
# (Hauptreihe und Sub-Asset-Benchmark; App, PDF und Reporting lesen diesen Text).
PROXY_KIND_SUFFIX = {
    PROXY_KIND_INDEX_FUND: "(ETF, nach Fondskosten)",
    PROXY_KIND_INDEX_TOTAL_RETURN: "(Index, Gesamtrendite)",
    PROXY_KIND_INDEX_PRICE_RETURN: "(Index, Kursrendite)",
    PROXY_KIND_INDEX_PUBLISHED_ANNUAL: "(Index, Gesamtrendite; Quelle: SIX, veröffentlichte Jahreswerte)",
    PROXY_KIND_FUTURE: "(Terminkontrakt)",
    PROXY_KIND_SPOT: "(Kassakurs)",
    PROXY_KIND_RATE: "(Zinssatz, modellierter Zinsertrag)",  # d1chf3 (H-354 B-6): ein Begriff
}


def proxy_series_name(proxy: str, kind: str | None) -> str:
    """«Gold (ETF, nach Fondskosten)», «Aktien USA (grosse Unternehmen) (Index,
    Gesamtrendite)»; ohne belegte Art nur der neutrale Name."""
    suffix = PROXY_KIND_SUFFIX.get(kind)
    return f"{proxy} {suffix}" if suffix else str(proxy)
NOTICE_PROXY_METHOD = (
    "Die Ersatzreihen bilden nicht die Anlageklassen des Mandats in {ccy} ab."
)
# d1chf3 (H-354 B-7): gemischte Waehrungen -- der Satz behauptet keine Fremdwaehrung.
NOTICE_PROXY_METHOD_MIXED = "Die Ersatzreihen bilden nicht die Anlageklassen des Mandats ab."


def _series_currency_mix(items, ccy: str) -> tuple[list[str], bool]:
    """(Fremdwaehrungen der Reihen, mindestens eine Reihe in ``ccy``?)."""
    foreign: list[str] = []
    native = False
    for _label, _proxy, ccys, _kind in (_data_source_item(i) for i in (items or ())):
        codes = [str(c).upper() for c in (ccys or ())]
        if codes and all(c == ccy for c in codes):
            native = True
        foreign.extend(c for c in codes if c != ccy and c not in foreign)
    return foreign, native


def _proxy_method_sentence(items, ccy: str) -> str:
    foreign, native = _series_currency_mix(items, ccy)
    return NOTICE_PROXY_METHOD_MIXED if (native and foreign) else NOTICE_PROXY_METHOD.format(ccy=ccy)
NOTICE_PROXY_INDEX_FUNDS_ALL = (
    "Die Ersatzreihen sind Renditen börsengehandelter Indexfonds (nach deren laufenden "
    "Fondskosten), keine Indexwerte."
)
NOTICE_PROXY_INDEX_FUNDS_SOME = (
    "Renditen börsengehandelter Indexfonds (nach deren laufenden Fondskosten), keine "
    "Indexwerte: {labels}."
)
NOTICE_PROXY_MARKET_SERIES = "Die Ersatzreihen sind repräsentative Marktreihen je Anlageklasse."


def _data_source_item(item) -> tuple:
    """``[Bezeichnung, Proxy-Name, [Waehrungen]]`` (aeltere Ergebnisse) oder
    mit Art der Ersatzreihe als viertem Element (H-318a F-2)."""
    label, proxy, ccys = item[0], item[1], item[2]
    kind = item[3] if len(item) > 3 else None
    return label, proxy, ccys, kind


def _proxy_method_text(items: list, ccy: str) -> str:
    proxies = [(label, kind) for label, proxy, _c, kind in items if proxy]
    funds = [label for label, kind in proxies if kind == PROXY_KIND_INDEX_FUND]
    if funds and len(funds) == len(proxies):
        lead = NOTICE_PROXY_INDEX_FUNDS_ALL
    elif funds:
        lead = NOTICE_PROXY_INDEX_FUNDS_SOME.format(labels=", ".join(funds))
    else:
        lead = NOTICE_PROXY_MARKET_SERIES
    return lead + " " + _proxy_method_sentence(items, ccy)


# D1-8 (H-328 P1-1): «Datengrundlage» als Tabelle statt Textwand (Backtest-
# PDF). Eine Zeile je gezeigter Reihe: Anlageklasse | Ersatzreihe | Art |
# Waehrung | Absicherung | Basis -- aus denselben Feldern wie die Hinweise
# ``data_source_notice`` und ``return_basis_notice`` (eine Quelle je Wert).
DATA_BASIS_TABLE_HEADER = ("Anlageklasse", "Ersatzreihe", "Art", "Währung", "Absicherung", "Basis")
DATA_BASIS_KIND_SHORT = {
    PROXY_KIND_INDEX_FUND: "ETF (nach Fondskosten)",
    PROXY_KIND_INDEX_TOTAL_RETURN: "Index",
    PROXY_KIND_INDEX_PRICE_RETURN: "Index",
    PROXY_KIND_INDEX_PUBLISHED_ANNUAL: "Index (veröffentlichte Jahreswerte; Quelle: SIX)",  # d1chf2 P2-F
    PROXY_KIND_FUTURE: "Terminkontrakt",
    PROXY_KIND_SPOT: "Kassakurs",
    PROXY_KIND_RATE: "Zinssatz",
}
DATA_BASIS_KIND_UNKNOWN = "nicht belegt"
DATA_BASIS_RECORDED_SERIES = "erfasste Renditereihe"
DATA_BASIS_BASIS_SHORT = {
    "TR": "Gesamtrendite",
    "TR_EST": "geschätzte Gesamtrendite",
    "PR": "Kursrendite",
    "PR_NO_DISTRIBUTION": "Kursrendite ohne Ausschüttung (= Gesamtrendite)",
    "MODEL_ACCRUAL": "modellierter Zinsertrag",
    "gemischt": "gemischt",
}
# d1chf2 (H-354 P3-2): Geldmarkt Schweiz = modellierter Zinsertrag (SARON),
# gleich wie Sperr- und Kuerzungstext (REFERENCE_SERIES_MEASURE).
DATA_BASIS_MODEL_ACCRUAL_BY_SERIES = {"Liquiditaet_CHF": "modellierter Zinsertrag (SARON)"}
DATA_BASIS_BASIS_UNKNOWN = "nicht belegt"
DATA_BASIS_HEDGE_NONE_NEEDED = "keine (in {ccy})"
DATA_BASIS_HEDGE_UNHEDGED = "ungesichert in {ccy} umgerechnet"
DATA_BASIS_HEDGE_UNKNOWN = "Umrechnung nicht belegt"


def data_basis_table(data_source_series, return_basis_series, currency: str) -> list[tuple[str, ...]] | None:
    """Zeilen (ohne Kopf) der Tabelle «Datengrundlage»; ``None`` ohne
    Herkunftsangabe (blockiert, aeltere Ergebnisse) -- dann bleibt der Text."""
    if not data_source_series:
        return None
    ccy = str(currency or "CHF").upper()
    basis_by_label = {str(item[0]): item[1] for item in (return_basis_series or ()) if len(item) > 1}
    rows = []
    for item in data_source_series:
        label, proxy, ccys, kind = _data_source_item(item)
        ccys = [str(c) for c in (ccys or [])]
        if not ccys:
            hedge = DATA_BASIS_HEDGE_UNKNOWN
        elif any(c != ccy for c in ccys):
            hedge = DATA_BASIS_HEDGE_UNHEDGED.format(ccy=ccy)
        else:
            hedge = DATA_BASIS_HEDGE_NONE_NEEDED.format(ccy=ccy)
        basis = basis_by_label.get(str(label))
        basis_text = DATA_BASIS_BASIS_SHORT.get(basis, DATA_BASIS_BASIS_UNKNOWN)
        if basis == "MODEL_ACCRUAL":
            basis_text = next((text for key, text in DATA_BASIS_MODEL_ACCRUAL_BY_SERIES.items()
                               if proxy and str(proxy) == SUB_ASSET_CLASS_LABELS.get(key)), basis_text)
        rows.append((
            str(label),
            str(proxy) if proxy else DATA_BASIS_RECORDED_SERIES,
            DATA_BASIS_KIND_SHORT.get(kind, DATA_BASIS_KIND_UNKNOWN) if proxy else "—",
            ", ".join(ccys) if ccys else "nicht hinterlegt",
            hedge,
            basis_text,
        ))
    return rows


def data_basis_table_note(data_source_series, currency: str) -> str | None:
    """Satz unter der Tabelle: Ersatzreihen bilden das Mandat nicht ab."""
    if not any(_data_source_item(item)[1] for item in (data_source_series or ())):
        return None
    return _proxy_method_sentence(data_source_series, str(currency or "CHF").upper())


# H-328 P0-1a: Herkunft der Tageskurse (Tagesmodus) -- Anbieterart, Basis und
# Stand der Ausschuettungsbereinigung je Reihe. Keine Anbieter- oder
# Produktnamen im Kundentext; der technische Anbieter steht in der API
# (``series_provenance``). Eine Quelle fuer App und PDF.
PRICE_PROVIDER_PUBLIC = "öffentlich zugängliche Marktdaten"
PRICE_PROVIDER_LICENSED = "lizenzierte Marktdaten"
PRICE_PROVIDER_OTHER = "Marktdaten eines nicht eingestuften Anbieters"
PRICE_PROVIDER_LABELS = {
    "yfinance": PRICE_PROVIDER_PUBLIC,
    "stooq": PRICE_PROVIDER_PUBLIC,
    "twelvedata": PRICE_PROVIDER_PUBLIC,
    "alphavantage": PRICE_PROVIDER_PUBLIC,
    "eodhd": PRICE_PROVIDER_PUBLIC,
    "bloomberg": PRICE_PROVIDER_LICENSED,
}
DAILY_PRICE_ORIGIN_TR = "{provider}, Kurse ausschüttungsbereinigt (Stand {date})"
DAILY_PRICE_ORIGIN_PR = "{provider}, Schlusskurse ohne Ausschüttungen"
DAILY_PRICE_ORIGIN_UNKNOWN = "Herkunft nicht belegt (vor der Herkunftserfassung gespeichert)"
NOTICE_DAILY_PRICES_ALL = "Tageskurse aller Reihen: {origin}."
NOTICE_DAILY_PRICES_BY_SERIES = "Tageskurse je Reihe: {parts}."


def daily_price_origin(provider, basis, adjustment_as_of) -> str:
    """Kundentext der Herkunft einer Tagesreihe (ohne interne Codes)."""
    if not provider or basis not in ("TR", "PR"):
        return DAILY_PRICE_ORIGIN_UNKNOWN
    label = PRICE_PROVIDER_LABELS.get(str(provider).lower(), PRICE_PROVIDER_OTHER)
    if basis == "TR":
        return DAILY_PRICE_ORIGIN_TR.format(provider=label, date=ch_date(str(adjustment_as_of or "")[:10]))
    return DAILY_PRICE_ORIGIN_PR.format(provider=label)


def daily_price_notice(series: list | tuple | None) -> str | None:
    """``series`` = ``[[Bezeichnung, Anbieter, Basis, Bereinigungsstand]]`` der
    gezeigten Reihen im Tagesmodus; ``None`` = kein Tagesmodus (kein Text)."""
    if not series:
        return None
    texts = [(item[0], daily_price_origin(item[1], item[2], item[3])) for item in series]
    distinct = list(dict.fromkeys(t for _label, t in texts))
    if len(distinct) == 1:
        return NOTICE_DAILY_PRICES_ALL.format(origin=distinct[0])
    parts = "; ".join(", ".join(label for label, t in texts if t == text) + f": {text}" for text in distinct)
    return NOTICE_DAILY_PRICES_BY_SERIES.format(parts=parts)


def data_source_notice(series: list | tuple | None, currency: str) -> str:
    """``series`` = ``[[Bezeichnung, Proxy-Name | None, [Waehrungen], Art | None]]``
    (das vierte Element fehlt in aelteren Ergebnissen)."""
    ccy = str(currency or "").upper()
    if not series:
        return NOTICE_DATA_SOURCE_NOT_RECORDED
    items = [_data_source_item(item) for item in series]
    parts = []
    for label, proxy, ccys, _kind in items:
        ccys = [str(c) for c in (ccys or [])]
        origin = f"Ersatzreihe {proxy_series_name(proxy, _kind)}" if proxy else "erfasste Renditereihe"
        shown = ", ".join(ccys) if ccys else "Währung nicht hinterlegt"
        if not ccys:
            moved = "Umrechnung nicht belegt"
        elif any(c != ccy for c in ccys):
            moved = f"ungesichert in {ccy} umgerechnet"
        else:
            moved = "ohne Umrechnung"
        parts.append((label, f"{origin} ({shown}), {moved}"))
    # Koordinator 26.12. (Textwand): gleiche Grundlage fuer alle Reihen -> ein Satz.
    if len(parts) > 1 and len({text for _label, text in parts}) == 1:
        text = (f"Datenquelle für alle Reihen ({', '.join(label for label, _t in parts)}): "
                f"{parts[0][1]}.")
    else:
        text = "Datenquelle je Reihe: " + "; ".join(f"{label}: {t}" for label, t in parts) + "."
    if any(proxy for _label, proxy, _c, _k in items):
        text += " " + _proxy_method_text(items, ccy)
    return text


# ---------------------------------------------------------------------------
# H-318a F-3: Zeitraum im Tagesmodus mit tatsaechlichem Basis- und letztem
# Kurstag; Teiljahre am Rand sichtbar (App, API und PDF lesen diese Texte).
# ---------------------------------------------------------------------------
NOTICE_PARTIAL_YEARS = (
    "Teiljahre: {parts}. Diese Jahre sind nicht vollständig belegt; ihre Rendite gilt nur "
    "für den genannten Abschnitt (nicht annualisiert) und zählt weder als bestes oder "
    "schlechtestes Jahr noch zum Anteil positiver Jahre. Die CAGR rechnet über die exakte "
    "Laufzeit vom ersten bis zum letzten Kurstag."
)


def ch_date(iso: str | None) -> str:
    """«2015-01-09» -> «09.01.2015» (unbekannt: leer)."""
    text = str(iso or "")
    if len(text) < 10:
        return text
    return f"{text[8:10]}.{text[5:7]}.{text[0:4]}"


def backtest_period_label(start_year, end_year, period_dates: dict | None = None) -> str | None:
    """Zeitraum wie in App und PDF: «2015–2024», im Tagesmodus mit dem
    tatsaechlichen ersten (Basis) und letzten Kurstag: «2015–2024 (Kurse
    09.01.2015–19.12.2024)». ``None`` = kein Jahr bekannt."""
    if start_year is None and end_year is None:
        return None
    if start_year is None or end_year is None or start_year == end_year:
        years = str(end_year if start_year is None else start_year)
    else:
        years = f"{start_year}–{end_year}"
    dates = period_dates or {}
    first, last = dates.get("anchor_date"), dates.get("last_date")
    if first and last:
        return f"{years} (Kurse {ch_date(first)}–{ch_date(last)})"
    return years


def _year_ranges(years) -> str:
    """[2020, 2021, 2022, 2024] -> «2020–2022, 2024»."""
    ys = sorted(int(y) for y in years)
    out: list[str] = []
    i = 0
    while i < len(ys):
        j = i
        while j + 1 < len(ys) and ys[j + 1] == ys[j] + 1:
            j += 1
        out.append(str(ys[i]) if i == j else f"{ys[i]}–{ys[j]}")
        i = j + 1
    return ", ".join(out)


_COUNT_WORDS = {1: "einer", 2: "zwei", 3: "drei", 4: "vier", 5: "fünf", 6: "sechs",
                7: "sieben", 8: "acht", 9: "neun", 10: "zehn", 11: "elf", 12: "zwölf"}


def _series_labels(keys) -> list[str]:
    keys = set(keys or ())
    labels = [label for key, label in STRESS_BUCKET_LABELS.items() if key in keys]
    return labels + sorted(keys - set(STRESS_BUCKET_LABELS))


def trading_calendar_missing_text(blocked_parts, full_years: int, min_full_years: int) -> str:
    """H-334 P2-5 / H-341 P2-C: Sperrgrund, wenn volle Jahre am Handelskalender
    scheitern -- nicht «Zeitraum zu kurz». ``blocked_parts``: die Teiljahre mit
    Kalendergrund (services.backtest_year_coverage.partial_years); Anzahl der
    Reihen und Grund stehen in deren gespeicherter Entscheidung."""
    parts = list(blocked_parts or ())
    years = [int(p["year"]) for p in parts]
    reasons = {code for p in parts for code in (p.get("reasons") or ())}
    series = _series_labels({k for p in parts for k in (p.get("series_without_calendar") or ())})
    why: list[str] = []
    if "calendar_unknown" in reasons:
        if series:
            count = _COUNT_WORDS.get(len(series), str(len(series)))
            word = "Kursreihe" if len(series) == 1 else "Kursreihen"
            why.append(f"ist der Handelskalender von {count} {word} ({_join_de(series)}) nicht hinterlegt")
        else:
            why.append("ist der Handelskalender einer Kursreihe nicht hinterlegt")
    if "calendar_not_confirmed" in reasons:
        why.append("ist der Handelskalender noch nicht bestätigt")
    if "calendar_not_valid" in reasons:
        why.append("gilt der Bewertungskalender eines Fonds noch nicht")
    if "calendar_closure_unproven" in reasons:
        days = sorted({d for p in parts for d in (p.get("unproven_closures") or ())})
        why.append(f"ist die Börsenschliessung am {_join_de([ch_date(d) for d in days])} nicht belegt"
                   if days else "ist eine Börsenschliessung vor dem Jahresende nicht belegt")
    if "venues_disagree" in reasons:
        why.append("schliessen die Handelsplätze der Kursreihen das Jahr an verschiedenen Tagen")
    if not why:
        why.append("ist der Handelskalender nicht belegt")
    return (
        f"Kennzahlen gesperrt: Für {_year_ranges(years)} {_join_de(why)}, volle Kalenderjahre "
        f"sind dort nicht belegbar. Belegt sind {full_years} volle Kalenderjahre, mindestens "
        f"{min_full_years} sind nötig. Es wird nur der Verlauf gezeigt, ohne Rendite p.a., "
        "Volatilität, Sharpe-Ratio und Drawdown."
    )


def _unproven_cells_text(cells) -> str:
    """``cells``: Paare (Jahr, Reihe); die Reihe kommt als Kundenbezeichnung
    (H-345 N7: Aufrufer loesen Sub-Asset-Schluessel ueber die neutralen Namen
    auf, nie roh «Aktien EU Large»)."""
    by_series: dict[str, list[int]] = {}
    for year, key in cells:
        by_series.setdefault(str(key), []).append(int(year))
    return _join_de([
        f"{STRESS_BUCKET_LABELS.get(key, key)} {_year_ranges(sorted(years))}"
        for key, years in by_series.items()
    ])


# H-345 N1: was «überschreiben» bewirkt (Administration, Sperrgrund, Runbook).
OVERWRITE_EFFECT_TEXT = (
    "«Aus Marktdaten füllen» mit «überschreiben» lädt sie neu. Ist ein Jahr nach der Regel "
    "«Kurs am letzten Handelstag» nicht mehr belegbar, wird die alte Zeile mit Grund in die "
    "Prüfspur verschoben und zählt nicht mehr; das Jahr fehlt dann."
)


def annual_year_end_unproven_notice(cells) -> str | None:
    """H-341 P2-D / H-345 N1: Hinweis in der Administration (``cells``: Paare
    (Jahr, Reihe)); ``None`` ohne solche Zeilen."""
    if not cells:
        return None
    return (
        f"Jahresrenditen ohne Nachweis des Jahresendkurses am letzten Handelstag: "
        f"{_unproven_cells_text(cells)}. Sie wurden vor dieser Prüfung automatisch abgerufen und "
        f"sperren den Jahres-Backtest. {OVERWRITE_EFFECT_TEXT}"
    )


def year_end_unproven_text(cells) -> str:
    """H-341 P2-D: Sperrgrund, wenn automatisch abgerufene Jahresrenditen aus
    der Zeit vor dem Handelskalender-Nachweis stammen (``cells``: Paare
    (Jahr, Reihe))."""
    shown = _unproven_cells_text(cells)
    return (
        f"Backtest gesperrt: Die Jahresrenditen {shown} wurden automatisch abgerufen, bevor der "
        "Jahresendkurs am letzten Handelstag nachgewiesen wurde; sie sind nicht belegt. Bitte "
        "in der Administration die Jahresrenditen mit «überschreiben» neu laden; nicht mehr "
        "belegbare Jahre werden dabei mit Grund in die Prüfspur verschoben und fehlen danach."
    )


# ---------------------------------------------------------------------------
# D1-8 (H-328 P1-1): Ersatzreihen nach Referenzwaehrung. Ein Mandat in CHF
# rechnet Obligationen und Liquiditaet nur mit Schweizer Reihen in CHF (nie
# mit einer ungesichert umgerechneten Fremdwaehrungsreihe).
# ---------------------------------------------------------------------------
# d1chf2 (H-354 P3-2): Die Liquiditaet CHF ist ein modellierter Zinsertrag,
# keine Gesamtrendite -- jede Reihe nennt ihre Groesse (eine Quelle fuer API,
# App und PDF; der Schluessel ist der Sub-Asset-Schluessel).
REFERENCE_SERIES_MEASURE_DEFAULT = "keine belegte Gesamtrendite"
REFERENCE_SERIES_MEASURE = {
    "Liquiditaet_CHF": "kein belegter modellierter Zinsertrag (SARON)",
}
# d1chf2 (H-354 P2-C): Handlungsweg fuer die Beratung, wenn eine Schweizer
# Reihe ganz fehlt (typisch nach dem Update, bevor der Backfill lief). Nur in
# ``advisor_notes``, nie im Kunden-PDF.
ADVISOR_ACTION_FILL_SWISS_SERIES = (
    "Jahresrenditen in der Administration aus Marktdaten füllen (Schweizer Reihen: {series})."
)


def reference_series_measure(series_key: str) -> str:
    return REFERENCE_SERIES_MEASURE.get(str(series_key), REFERENCE_SERIES_MEASURE_DEFAULT)


def _reference_series_clauses(items, currency: str) -> str:
    """«für A liegt für 2015–2017 keine belegte Gesamtrendite in CHF vor; für B …»
    -- ``items``: ``[(Bezeichnung, Jahre, Sub-Asset-Schluessel)]``, ALLE Reihen."""
    return "; ".join(
        f"für {name} liegt für {_year_ranges(years)} {reference_series_measure(key)} in {currency} vor"
        for name, years, key in items
    )


def reference_series_missing_text(items, currency: str, covered_years=()) -> str:
    """Sperrgrund: fuer gewichtete Anlageklassen fehlt in einzelnen Jahren die
    belegte Reihe in der Referenzwaehrung. Nennt alle fehlenden Reihen. Der Rat
    «Zeitraum waehlen» steht nur, wenn es belegte Jahre gibt (mit Angabe);
    sonst der Hinweis, dass die Reihen noch nicht geladen sind."""
    clauses = _reference_series_clauses(items, currency)
    advice = (
        f"Belegt sind {_year_ranges(covered_years)}; bitte einen Zeitraum in diesen Jahren wählen."
        if covered_years else
        "Für keinen Zeitraum sind alle Reihen vorhanden."
    )
    return (
        f"Backtest gesperrt: {clauses[:1].upper()}{clauses[1:]}. Eine Reihe in anderer Währung wird "
        f"dafür nicht ersatzweise verwendet. {advice}"
    )


def reference_series_shortened_text(items, currency: str) -> str:
    """Warnung ohne gewaehlten Zeitraum: Jahre ohne belegte Reihe entfallen."""
    clauses = _reference_series_clauses(items, currency)
    return (
        f"{clauses[:1].upper()}{clauses[1:]}; diese Jahre sind nicht im Backtest. Eine Reihe in "
        "anderer Währung wird dafür nicht ersatzweise verwendet."
    )


# D1-8 (H-328 P1-1 / D1-9): Kundenbezeichnung der Sub-Anlageklassen -- EINE
# Quelle fuer App (Benchmark-Auswahl), API, Backtest-PDF und Datenherkunft
# (services.market_data.return_provenance.SUB_ASSET_PROXY_NEUTRAL_NAMES und
# services.backtest_strategy.SUB_ASSET_LABELS_DE lesen diese Tabelle; die App
# spiegelt sie, Test tests/test_h328_d1_8_chf_proxys.py). Ohne Produkt-,
# Index- oder Referenzsatzmarken (BT-19/D7).
SUB_ASSET_CLASS_LABELS = {
    "Aktien_CH": "Aktien Schweiz (Gesamtmarkt)",
    "Aktien_CH_Large": "Aktien Schweiz (grosse Unternehmen)",
    "Aktien_CH_SmallMid": "Aktien Schweiz (kleine und mittlere Unternehmen)",
    "Aktien_EU_Large": "Aktien Europa (grosse Unternehmen)",
    "Aktien_US_Large": "Aktien USA (grosse Unternehmen)",
    "Aktien_US_Small": "Aktien USA (kleine Unternehmen)",
    "Aktien_EM": "Aktien Schwellenländer",
    "Aktien_Welt": "Aktien Welt (Industrieländer)",
    "Obligationen_CH_IG": "Anleihen Schweiz (Investment Grade)",
    "Obligationen_Welt_IG_HedgedCHF": "Anleihen Welt (Investment Grade, in CHF abgesichert)",
    "Obligationen_Welt_HY": "Anleihen Welt (Hochzins)",
    "Obligationen_EM": "Anleihen Schwellenländer",
    "Immobilien_CH": "Immobilien Schweiz (Fonds und Gesellschaften)",
    "Immobilien_Welt": "Immobilienaktien Welt (REIT)",
    "Alternative_Gold": "Gold",
    "Alternative_Krypto": "Kryptowährung (Bitcoin)",
    "Alternative_PrivateEquity": "Private Equity (börsenkotiert)",
    "Liquiditaet_CHF": "Geldmarkt Schweiz",
    "Liquiditaet_USD": "Geldmarkt USA (Staatspapiere 1–3 Monate)",
}


# D1-8 (H-328 P1-1): Drift-Ampel nur aus Hauptreihen in der Mandatswaehrung
# mit belegter Gesamtrendite (wie der Backtest, ohne Umrechnung) -- sonst
# keine Drift (fail-closed), mit Grund.
DRIFT_UNAVAILABLE_TEXTS = {
    "currency": "Drift nicht berechnet: Jahresrenditen liegen nicht in der Mandatswährung vor "
                "(eine Umrechnung erfolgt hier nicht).",
    "basis": "Drift nicht berechnet: für mindestens eine Anlageklasse ist keine belegte "
             "Gesamtrendite hinterlegt.",
    "incomplete": "Drift nicht berechnet: Jahresrenditen sind nicht für alle Anlageklassen und "
                  "Jahre lückenlos vorhanden.",
    "year_end_unproven": "Drift nicht berechnet: automatisch abgerufene Jahresrenditen ohne "
                         "Nachweis des Jahresendkurses.",
}


def backtest_daily_reference_series_text(buckets) -> str:
    """d1chf2 (H-354 P3-3): Rueckfall auf den Jahresmodus, weil gewichtete
    Klassen der Referenzwaehrung keine Tageskurse in CHF haben -- nennt genau
    diese Klassen (``buckets``: Bucket-Schluessel)."""
    keys = set(buckets)
    labels = [label for key, label in STRESS_BUCKET_LABELS.items() if key in keys]
    names = labels[0] if len(labels) == 1 else ", ".join(labels[:-1]) + " und " + labels[-1]
    return (
        f"Für {names} gibt es keine belegten täglichen Kurse in CHF — der Backtest wird auf "
        "jährlicher Auflösung mit Schweizer Reihen gerechnet."
    )


def annual_backfill_note(sub_asset_rows_written: int, sub_asset_errors: int, retired_cells) -> str:
    """H-345 N1: Zusatz zur Backfill-Meldung -- Sub-Anlageklassen im selben
    Lauf und ausser Gebrauch genommene Altzeilen (``retired_cells``: Paare
    (Jahr, Reihe))."""
    text = f"Sub-Anlageklassen: {sub_asset_rows_written} Werte geschrieben"
    if sub_asset_errors:
        text += f", {sub_asset_errors} nicht berechenbar"
    if retired_cells:
        text += (f". Nicht mehr belegbar und in die Prüfspur verschoben: "
                 f"{_unproven_cells_text(retired_cells)}")
    return text


_INCOMPLETE_REASON_SHORT = {
    "fx_not_observed": "Devisenkurs nicht erfasst",
    "start_not_previous_year_end": "Basistag fehlt",
    "end_not_last_trading_day": "letzter Handelstag fehlt",
    "calendar_unknown": "Handelskalender nicht hinterlegt",
    "calendar_not_confirmed": "Handelskalender nicht bestätigt",
    "calendar_not_valid": "Bewertungskalender noch nicht gültig",
    "calendar_closure_unproven": "Börsenschliessung vor dem Jahresende nicht belegt",
    "year_end_price_conflict": "abweichender Kurs nach dem letzten Handelstag",
    "venues_disagree": "Handelsplätze schliessen das Jahr an verschiedenen Tagen",
}


def incomplete_years_text(parts, full_years: int, min_full_years: int) -> str:
    """H-341 P2-C: genug Jahre im Zeitraum, aber zu wenige vollstaendig belegt
    (z. B. fehlender Devisenkurs) -- nicht «Zeitraum zu kurz»."""
    parts = list(parts or ())
    total = full_years + len(parts)
    reasons: list[str] = []
    for p in parts:
        for code in p.get("reasons") or ():
            short = _INCOMPLETE_REASON_SHORT.get(code, "Jahr nicht vollständig belegt")
            if short not in reasons:
                reasons.append(short)
    years = _year_ranges([int(p["year"]) for p in parts])
    return (
        f"Kennzahlen gesperrt: nur {full_years} der {total} Kalenderjahre sind vollständig "
        f"belegt, mindestens {min_full_years} sind nötig. Nicht vollständig: {years} "
        f"({'; '.join(reasons)}, siehe Teiljahre). Es wird nur der Verlauf gezeigt, ohne "
        "Rendite p.a., Volatilität, Sharpe-Ratio und Drawdown."
    )


def fx_carried_end_note(carried) -> str | None:
    """H-341 P2-E: Hinweis an Gesamtrendite und Endwert, wenn der Devisenkurs
    am Schlusstag nicht erfasst ist und der letzte Kurs davor verwendet wird."""
    items = [c for c in carried or () if c.get("currency") and c.get("date")]
    if not items:
        return None
    shown = _join_de([
        f"{c['currency']} am {ch_date(c['date'])} nicht erfasst, verwendet ist der Kurs vom "
        f"{ch_date(c['rate_date'])}" if c.get("rate_date")
        else f"{c['currency']} am {ch_date(c['date'])} nicht erfasst"
        for c in items
    ])
    return f"Gesamtrendite und Endwert: Devisenkurs {shown}."


def trading_calendar_maintenance_notice(status) -> str | None:
    """H-334 P2-4, H-359: Hinweis in der Administration (Tageskurse), wenn der
    Handelskalender eines Platzes fuer das Folgejahr zu bestaetigen ist (ab
    1.10. des letzten bestaetigten Jahres); sonst ``None``. Je Platz mit
    Klartextname, Jahr und Frist."""
    if not status or not status.get("confirmation_due"):
        return None
    per_venue = status.get("venues") or {}
    due = [v for v in status.get("due_venues") or () if v in per_venue]
    if not due:  # aeltere Statusform ohne Plaetze
        year = int(status["next_year"])
        due_items = [(year, None, bool(status.get("overdue")))]
    else:
        due_items = [(int(per_venue[v]["next_year"]), per_venue[v].get("label"), bool(per_venue[v]["overdue"]))
                     for v in due]
    parts = []
    for year, label, overdue in due_items:
        name = f"Handelskalender {year}" + (f" ({label})" if label else "")
        if overdue:
            parts.append(
                f"{name} nicht bestätigt: Backtests werten {year} als Teiljahr, bis der Kalender "
                "gemäss Jahrespflege-Checkliste bestätigt und ausgeliefert ist."
            )
        else:
            parts.append(
                f"{name} bestätigen: bis 31.12.{year - 1} gemäss Jahrespflege-Checkliste prüfen und "
                f"ausliefern, sonst gilt {year} in Backtests als Teiljahr."
            )
    return " ".join(parts)


def partial_years_notice(partial_years: list | tuple | None) -> str | None:
    """``[{"year", "from_date", "to_date", "expected_from_date",
    "expected_to_date", "reasons"}]`` -> Hinweis, sonst ``None``."""
    if not partial_years:
        return None
    parts = ", ".join(_partial_year_text(p) for p in _merge_calendar_runs(partial_years))
    return NOTICE_PARTIAL_YEARS.format(parts=parts)


_CALENDAR_ONLY_REASONS = ("calendar_unknown", "calendar_not_confirmed", "calendar_not_valid",
                          "venues_disagree", "calendar_closure_unproven")


def _merge_calendar_runs(partial_years) -> list:
    """Aufeinanderfolgende Jahre mit demselben einzigen Kalendergrund (z. B.
    Handelskalender nicht hinterlegt) als ein Abschnitt «2020–2024», statt den
    Grund je Jahr zu wiederholen."""
    out: list = []
    for part in partial_years:
        reasons = list(part.get("reasons") or ())
        prev = out[-1] if out else None
        if (prev is not None and len(reasons) == 1 and reasons[0] in _CALENDAR_ONLY_REASONS
                and list(prev.get("reasons") or ()) == reasons
                and list(prev.get("series_without_calendar") or ())
                == list(part.get("series_without_calendar") or ())
                and list(prev.get("unproven_closures") or ()) == list(part.get("unproven_closures") or ())
                and int(prev.get("last_year", prev["year"])) + 1 == int(part["year"])):
            out[-1] = {**prev, "last_year": int(part["year"]), "to_date": part.get("to_date")}
            continue
        out.append(dict(part))
    return out


def _partial_year_text(part) -> str:
    """«2015 (ab 09.01.2015; …)», «2024 (bis 30.12.2024; …)» oder beides, mit
    Grund. Codex H-333 C-H333-02: ob Beginn oder Ende fehlt, steht in der
    gespeicherten Entscheidung (``reasons``, services.backtest_year_coverage),
    nie aus dem Datum geraten."""
    year = int(part["year"])
    last_year = int(part.get("last_year") or year)
    label = f"{year}–{last_year}" if last_year != year else str(year)
    start, end = str(part.get("from_date") or ""), str(part.get("to_date") or "")
    reasons = list(part.get("reasons") or ())
    start_short = "start_not_previous_year_end" in reasons
    end_short = "end_not_last_trading_day" in reasons
    if end_short and not start_short:
        span = f"bis {ch_date(end)}"
    elif start_short and not end_short:
        span = f"ab {ch_date(start)}"
    else:
        span = f"{ch_date(start)}–{ch_date(end)}"
    why = [_partial_year_reason(code, part) for code in reasons]
    return f"{label} ({'; '.join([span] + [w for w in why if w])})"


def _partial_year_reason(code: str, part) -> str | None:
    """Kundentext je Grund (Codes aus services.backtest_year_coverage)."""
    start, end = str(part.get("from_date") or ""), str(part.get("to_date") or "")
    exp_start = str(part.get("expected_from_date") or "")
    exp_end = str(part.get("expected_to_date") or "")
    if code == "start_not_previous_year_end":
        return f"Basistag {ch_date(exp_start)} fehlt"
    if code == "end_not_last_trading_day":
        if end > exp_end:
            return f"Kurs vom {ch_date(end)} nach dem letzten Handelstag {ch_date(exp_end)}"
        return f"letzter Handelstag {ch_date(exp_end)} fehlt"
    if code == "calendar_unknown":
        series = _series_labels(part.get("series_without_calendar"))
        if not series:
            return "Handelskalender einer Kursreihe nicht hinterlegt"
        word = "Kursreihe" if len(series) == 1 else "Kursreihen"
        return f"Handelskalender der {word} {_join_de(series)} nicht hinterlegt"
    if code == "calendar_not_confirmed":
        return "Handelskalender für dieses Jahr noch nicht bestätigt"
    if code == "calendar_not_valid":
        return "Bewertungskalender eines Fonds gilt für dieses Jahr noch nicht"
    if code == "calendar_closure_unproven":
        days = [ch_date(d) for d in part.get("unproven_closures") or ()]
        if days:  # H-352: der konkrete Tag, nicht nur das Jahr
            return f"Börsenschliessung am {_join_de(days)} nicht belegt, letzter Handelstag nicht belegt"
        return "Börsenschliessung vor dem Jahresende nicht belegt, letzter Handelstag nicht belegt"
    if code == "year_end_price_conflict":
        series = _series_labels(part.get("year_end_conflicts"))
        shown = f" ({_join_de(series)})" if series else ""
        return (f"Kurs einer Kursreihe{shown} nach ihrem letzten Handelstag weicht ab, "
                "Jahresendkurs nicht belegt")
    if code == "venues_disagree":
        return "Handelsplätze der Kursreihen schliessen das Jahr an verschiedenen Tagen"
    if code == "fx_not_observed":
        missing = [m for m in part.get("fx_missing") or () if m.get("currency") and m.get("date")]
        if not missing:
            return f"Devisenkurs am {ch_date(start)} oder {ch_date(end)} nicht erfasst"
        shown = _join_de([f"{m['currency']} am {ch_date(m['date'])}" for m in missing])
        return f"Devisenkurs {shown} nicht erfasst"
    return "Jahr nicht vollständig belegt"


# H-318a F-5: dieselben Begriffe in App und PDF fuer die zwei gerechneten Pfade
# (services.backtest_strategy: ``rebalanced`` = jaehrliche Rueckfuehrung auf die
# Strategiegewichte zum Jahresende, ``no_rebalance`` = ohne Rueckfuehrung).
VARIANT_LABEL_REBALANCED = "Jährliche Rückführung auf die Strategie"
VARIANT_LABEL_BUY_AND_HOLD = "Kaufen und Halten (ohne Rückführung)"
VARIANT_SHORT_REBALANCED = "jährliche Rückführung"
VARIANT_SHORT_BUY_AND_HOLD = "Kaufen und Halten, ohne Rückführung"
VARIANT_LABELS = {
    "rebalanced": {"label": VARIANT_LABEL_REBALANCED, "short": VARIANT_SHORT_REBALANCED},
    "no_rebalance": {"label": VARIANT_LABEL_BUY_AND_HOLD, "short": VARIANT_SHORT_BUY_AND_HOLD},
}
METHOD_REBALANCING_TEXT = (
    "Berechnung: jährliche Rückführung auf die Strategie, d. h. die Gewichte werden zum "
    "Jahresende auf die SOLL-Quote zurückgesetzt (im Dokument gezeigt). Die Variante "
    "«Kaufen und Halten (ohne Rückführung)» lässt die Gewichte frei laufen und ist hier "
    "nicht dargestellt."
)

# H-318a F-8: eine Quelle fuer die Nachkommastellen der Prozent-Kennzahlen
# (Backtest-PDF und App; die API liefert die Tabelle als
# ``metric_display_decimals`` mit).
BACKTEST_METRIC_PCT_DECIMALS = {
    "total_return_bps": 1,
    "cagr_bps": 2,
    "vol_bps": 2,
    "max_drawdown_bps": 1,
    "best_year_bps": 1,
    "worst_year_bps": 1,
    "win_rate_x100": 0,
}


def return_basis_notice(series: list | tuple | None) -> str:
    """H-306 AUD-BT-03: ``series`` = ``[(Bezeichnung, Basis)]`` der gezeigten
    Reihen (Basis ``TR``/``TR_EST``/``PR``/``MODEL_ACCRUAL``/``gemischt``/``None``);
    ``None`` = die Daten tragen keine Basis (z. B. Tageskurse)."""
    if series is None:
        return NOTICE_RETURN_BASIS_NOT_RECORDED
    texts = [(label, RETURN_BASIS_TEXTS.get(basis, RETURN_BASIS_UNKNOWN_TEXT)) for label, basis in series]
    distinct = list(dict.fromkeys(text for _label, text in texts))
    if len(distinct) == 1:
        return NOTICE_RETURN_BASIS_ALL.format(basis=distinct[0])
    if not distinct:
        return NOTICE_RETURN_BASIS_NOT_RECORDED
    parts = "; ".join(
        ", ".join(label for label, t in texts if t == text) + f" {text}" for text in distinct
    )
    return NOTICE_RETURN_BASIS_BY_SERIES.format(parts=parts)


def required_notices(
    *,
    currency: str,
    resolution_used: str | None,
    fee_label: str | None = None,
    fee_basis: str | None = None,
    return_currency: str | None = None,
    converted_currencies: list | tuple | None = None,
    fee_components: list | tuple | None = None,
    fee_source: str | None = None,
    benchmark_present: bool = False,
    benchmark_fee_label: str | None = None,
    return_basis_series: list | tuple | None = None,
    data_source_series: list | tuple | None = None,
    daily_price_provenance: list | tuple | None = None,
    fee_bps: int | None = None,
    fee_vat_status: str | None = None,
    fee_vat_rate_bps: int | None = None,
    blocked: bool = False,
    fee_schedule: bool = False,
) -> list[dict[str, str]]:
    """Pflichthinweise in fester Reihenfolge (``NOTICE_KEYS``) als
    ``[{"key", "text"}]``. ``fee_label``: Kosten p.a. bereits formatiert
    (z. B. «1.00 %»), ``None`` = keine Kosten. ``fee_components``: die
    abgezogenen Saetze der Vereinbarung als ``(Bezeichnung, «1.00 %»)``.
    ``benchmark_present``/``benchmark_fee_label``: Kostenbasis des Benchmarks."""
    ccy = str(currency or "CHF").upper()
    fund = fund_cost_basis(data_source_series)  # H-318a F-2
    # C305-01: der Text folgt der Herkunft (``fee_origin``), nicht dem Satz --
    # ein vereinbarter Nullsatz ist «nach Gebühren gemäss Vereinbarung (0.00 %)».
    origin = fee_origin(fee_basis, fee_source)
    if deducts_agreement_fee(origin):
        basis = with_fee_origin("nach Gebühren", origin)  # fee6
        fee_text = f"{fee_label} p.a." if fee_label else None
        if fee_label and fee_bps is not None:
            # MWST wie Prognose/Kostenausweis (Satz x (1 + MWST)), gleiche Form.
            fee_text = agreed_fee_label(int(fee_bps), fee_vat_status, fee_vat_rate_bps)
        if fee_text and fee_schedule:
            fee_text = NOTICE_FEE_SCHEDULE_RATE_PREFIX + fee_text
        costs = (NOTICE_NET_AGREEMENT.format(basis=basis, fee=fee_text) if fee_text
                 else NOTICE_NET_AGREEMENT_ZERO.format(basis=basis))
        if fee_text and fee_vat_status in FEE_VAT_NOTES:
            costs += " " + FEE_VAT_NOTES[fee_vat_status]
        if fee_components:
            costs += " " + NOTICE_AGREEMENT_COMPONENTS.format(
                components=", ".join(f"{label} {fee}" for label, fee in fee_components)).replace(
                NOTICE_TER_NOT_DEDUCTED, product_cost_sentence(fund))
        elif fund in (FUND_BASIS_FUNDS, FUND_BASIS_MIXED):
            costs += " " + product_cost_sentence(fund)
        # H-306 Rest 6: Herkunft der Vereinbarung; ohne Angabe (aeltere
        # Ergebnisse) fee6: «Herkunft nicht dokumentiert».
        costs += " " + FEE_SOURCE_NOTICES.get(str(fee_source or ""), NOTICE_FEE_SOURCE_UNDOCUMENTED)
    else:
        costs = NOTICE_ASSUMED_COSTS.format(fee=fee_label) if fee_label else NOTICE_GROSS
        if fund in (FUND_BASIS_FUNDS, FUND_BASIS_MIXED):
            costs += " " + product_cost_sentence(fund)
    if benchmark_present:
        costs += " " + (NOTICE_BENCHMARK_ASSUMED.format(fee=benchmark_fee_label) if benchmark_fee_label
                        else NOTICE_BENCHMARK_FUNDS if fund == FUND_BASIS_FUNDS else NOTICE_BENCHMARK_GROSS)
    if fee_schedule and fee_label and deducts_agreement_fee(origin):
        costs += " " + (NOTICE_FEE_SCHEDULE_DEDUCTION_DAILY if str(resolution_used or "annual") == "daily"
                        else NOTICE_FEE_SCHEDULE_DEDUCTION)
        if benchmark_present and benchmark_fee_label:
            costs += " " + NOTICE_FEE_DEDUCTION_CONVENTION
    elif fee_label or (benchmark_present and benchmark_fee_label):
        costs += " " + NOTICE_FEE_DEDUCTION_CONVENTION
    if return_currency and str(return_currency).upper() == ccy:
        foreign, native = _series_currency_mix(data_source_series, ccy)
        if converted_currencies and native and foreign:
            currency_text = NOTICE_CURRENCY_CONVERTED_SOME.format(foreign=_join_de(foreign), ccy=ccy)
        else:
            currency_text = (
                NOTICE_CURRENCY_CONVERTED if converted_currencies else NOTICE_CURRENCY_NATIVE
            ).format(ccy=ccy)
    else:
        currency_text = NOTICE_CURRENCY_UNCONVERTED.format(ccy=ccy)
    daily = str(resolution_used or "annual") == "daily"
    return_basis_text = return_basis_notice(return_basis_series)
    data_source_text = " ".join(
        t for t in (data_source_notice(data_source_series, ccy), daily_price_notice(daily_price_provenance)) if t)
    if blocked:
        # H-328 (Pruefer A1177, vorbestehend): ein gesperrter Backtest rechnet
        # keine Renditen -- nie «keine Währungsumrechnung erforderlich» oder
        # «Datenquellen nicht hinterlegt», wenn die Reihen z. B. in USD notieren.
        currency_text, return_basis_text, data_source_text = (
            NOTICE_BLOCKED_CURRENCY.format(ccy=ccy), NOTICE_BLOCKED_RETURN_BASIS, NOTICE_BLOCKED_DATA_SOURCE)
    return [
        {"key": "simulated", "text": NOTICE_SIMULATED},
        {"key": "past_performance", "text": NOTICE_PAST_PERFORMANCE},
        {"key": "costs", "text": costs},
        {"key": "currency", "text": currency_text},
        {"key": "return_basis", "text": return_basis_text},
        {"key": "data_source", "text": data_source_text},
        {"key": "resolution", "text": NOTICE_RESOLUTION_DAILY if daily else NOTICE_RESOLUTION_ANNUAL},
        {"key": "drawdown_basis", "text": NOTICE_DRAWDOWN_DAILY if daily else NOTICE_DRAWDOWN_ANNUAL},
        {"key": "method_limits", "text": NOTICE_METHOD_LIMITS},  # H-311 WM-09
    ]


# ---------------------------------------------------------------------------
# H-314 W4-2: Jahresrenditen, festes Standardfenster, Tracking Error und
# Information Ratio (App, API und PDF lesen diese Texte; Rechnung in
# core.backtest_relative).
# ---------------------------------------------------------------------------
BACKTEST_ANNUAL_TABLE_TEXT = (
    "Jahresrenditen der simulierten Strategie und der Vergleichsgrösse. Jedes Kalenderjahr "
    "ist einzeln aufgeführt, auch die Verlustjahre."
)
# H-340 (Koordinator): mit Lücke stimmt «jedes Kalenderjahr» nicht -- die Lücke wird genannt.
BACKTEST_ANNUAL_TABLE_GAP_TEXT = (
    "Jahresrenditen der simulierten Strategie und der Vergleichsgrösse. Jedes volle gemeinsame "
    "Kalenderjahr ist einzeln aufgeführt, auch die Verlustjahre. Nicht aufgeführt ist {gap} "
    "(kein volles Jahr, Daten unvollständig)."
)
BACKTEST_RELATIVE_DEFINITION_TEXT = (
    "Tracking Error: Wie stark die jährlichen Renditen der Strategie von der Vergleichsgrösse "
    "abweichen (Standardabweichung der Differenz). Information Ratio: durchschnittliche Mehr- "
    "oder Minderrendite je Einheit Tracking Error."
)
# Konvention der Kennzahlen (Koordinator 26.12., Punkt 6): eindeutig, welche
# Mittelwerte gelten (Sharpe und IR arithmetisch, CAGR geometrisch).
BACKTEST_RATIO_CONVENTION_TEXT = (
    "Sharpe-Ratio und Information Ratio: arithmetisches Mittel der Periodenrenditen "
    "(Überrendite gegenüber dem risikofreien Satz bzw. gegenüber der Vergleichsgrösse) "
    "geteilt durch deren Standardabweichung (Stichprobe, n − 1), annualisiert mit der Wurzel "
    "der Perioden pro Jahr. Die CAGR ist die geometrische Durchschnittsrendite p.a.; sie ist "
    "deshalb nicht der Zähler der Sharpe-Ratio."
)
BACKTEST_SHARPE_SHORT = "Mittel der Überrenditen / Standardabweichung"
# H-340 C-H340-04: Standard = ganze Laufzeit, Rollfenster nur lückenlos (wahr auch mit Lücke).
BACKTEST_WINDOW_TEXT = (
    "Die Zeitfenster sind fest vorgegeben: die ganze Laufzeit und zusätzlich die letzten 5 und 10 "
    "vollen Kalenderjahre ohne Lücke. Sie wurden nicht ausgewählt."
)
# H-324 P2-13 (H-314 §0): Fussnote, wenn die Kostenwirkung (aus ungerundeten
# Endwerten) von der Differenz der gerundeten Endwerte abweicht.
BACKTEST_FEE_ROUNDING_NOTE_TEXT = (
    "Beträge auf ganze Franken gerundet; die Kostenwirkung ist aus den ungerundeten Endwerten "
    "gerechnet und kann um 1 Franken von der Differenz der gerundeten Werte abweichen."
)
BACKTEST_CAGR_DIFF_TEXT = "Differenz CAGR: einfache Differenz der CAGR von Strategie und Vergleichsgrösse."
BACKTEST_NO_BENCHMARK_TEXT = "kein Benchmark"
BACKTEST_RELATIVE_NOT_MEASURABLE_TEXT = (
    "Weniger als zwei gemeinsame Perioden von Strategie und Benchmark: Tracking Error und "
    "Information Ratio nicht messbar."
)
# H-340 (Koordinator): ganzer Satz, kein Rohformat «Tracking Error 0:».
BACKTEST_TE_ZERO_TEXT = (
    "Ohne Abweichung zwischen Strategie und Benchmark (Tracking Error 0 %) ist die Information "
    "Ratio nicht definiert."
)
# Fussnote «nicht messbar» -- ohne zusätzlichen Doppelpunkt vor den Gründen.
METRIC_NOT_MEASURABLE_FOOT_TEXT = "«nicht messbar» – {reasons}"
# H-324 P1-2 (H-315): Benchmark vor Gebühren, Strategie nach Gebühren.
BACKTEST_NOT_SHOWN_CELL = "nicht ausgewiesen"
BACKTEST_NOT_EQUIVALENT_NOT_SHOWN_TEXT = (
    "nicht ausgewiesen – Vergleich nicht gleichwertig (Benchmark vor Gebühren)"
)
BACKTEST_NOT_EQUIVALENT_TABLE_TEXT = (
    "Vergleich nicht gleichwertig (Strategie nach, Benchmark vor Gebühren): Information Ratio "
    "und Differenzen nach Gebühren nicht ausgewiesen; der Tracking Error bleibt als Risikomass."
)
BACKTEST_GROUP_GROSS_LABEL = "vor Gebühren"
BACKTEST_GROUP_NET_LABEL = "nach Gebühren"
BACKTEST_ROLLING_SHORT_TEXT = "nicht verfügbar (nur {n} volle Jahre)"
# H-340 C-H340-07: Seite nur vor Gebühren gerechnet -> Netto und Kostenwirkung
# nicht berechnet (keine Bruttokopie, keine 0); «—» in den Zellen.
BACKTEST_FEE_NOT_CALCULATED_TEXT = "nicht berechnet ({basis})"
BACKTEST_FEE_NOT_CALCULATED_CELL = "—"
# H-340 C-H340-04: Rollfenster nur aus dem letzten lückenlosen Block voller Jahre.
BACKTEST_ROLLING_GAP_TEXT = "nicht verfügbar (Lücke {gap}; lückenlos nur {start}–{end}, {n} volle Jahre)"
# Ganze Laufzeit mit Lücke: nicht als «Standardfenster» beschriften.
BACKTEST_WINDOW_WHOLE_PERIOD_LABEL = "Ganze Laufzeit"
BACKTEST_WINDOW_GAP_NOTE_TEXT = "{gap} ist kein volles gemeinsames Jahr."
BACKTEST_WINDOW_GAPS_NOTE_TEXT = "{gap} sind keine vollen gemeinsamen Jahre."
# Zeitraum-Zelle: Kalenderjahre und volle Jahre getrennt (keine 8 «volle» Jahre bei Lücke).
BACKTEST_WINDOW_SPAN_TEXT = "{start}–{end} ({years} J.)"
BACKTEST_WINDOW_SPAN_GAP_TEXT = "{start}–{end} ({years} Kalenderjahre, davon {full} volle)"
BACKTEST_FEW_YEARS_TEXT = "aus {n} Jahreswerten, statistisch unsicher"
BACKTEST_WINDOW_NOT_ALLOWED_TEXT = (
    "Im Kunden-PDF gilt das feste Zeitfenster des Backtests ({window}); ein frei gewählter "
    "Zeitraum ist nur in der App als explorativer Vergleich möglich."
)
BACKTEST_EXPLORATORY_WINDOW_TEXT = "explorativ, nicht für Kundendokumente"
BACKTEST_ROUNDING_NOTE_TEXT = (
    "Differenzen aus den ungerundeten Renditen; sie können um 0.01 Prozentpunkte von der "
    "Differenz der gerundeten Werte abweichen."
)
BACKTEST_DAILY_STANDARD_TEXT = (
    "Tagesauflösung: Tracking Error und Information Ratio des Standardfensters aus den "
    "Tagesrenditen der ganzen Laufzeit (inkl. Teiljahre), Rollfenster über volle Kalenderjahre."
)
BACKTEST_WINDOW_LABELS = {"standard": "Standardfenster", "rolling_5": "Letzte 5 Jahre",
                          "rolling_10": "Letzte 10 Jahre"}
BACKTEST_BASIS_LABELS = {"gross": "vor Gebühren", "net": "nach Gebühren"}


# H-294 (Codex-Audit C294-03): nicht messbare Kennzahl (Wert ``None``) ist
# «nicht messbar» mit Grund -- nie 0 %, 0.00 oder «0 Mt.».
METRIC_NOT_MEASURABLE = "nicht messbar"
METRIC_NOT_MEASURABLE_DEFAULT_REASON = (
    "Für diese Kennzahl liegen nicht genügend Beobachtungen vor."
)
# H-294 (BT-05/08/20): Drawdown auf Jahresendwerten heisst «Jahresend-Drawdown»,
# nicht grösster (zwischenzeitlicher) Verlust.
DRAWDOWN_LABEL_ANNUAL = "Jahresend-Drawdown"
DRAWDOWN_LABEL_DAILY = "Max. Drawdown (Tageswerte)"


def drawdown_label(resolution_used) -> str:
    """Bezeichnung des maximalen Drawdowns je Aufloesung des Pfads."""
    return DRAWDOWN_LABEL_DAILY if resolution_used == "daily" else DRAWDOWN_LABEL_ANNUAL


# H-306 rest2 Punkt 5: Sektorschluessel der Produktdaten (englisch, Daten
# bleiben unveraendert) -> deutsche Anzeigenamen fuer App, PDF und Reporting.
# Eine Zuordnung fuer alle Kanaele; ein unbekannter Schluessel wird sichtbar
# als «nicht zugeordnet: <Schluessel>» ausgewiesen, nie still uebersetzt oder
# verschluckt.
SECTOR_DISPLAY_LABELS: dict[str, str] = {
    "Information Technology": "Informationstechnologie",
    "Financials": "Finanzwesen",
    "Industrials": "Industrie",
    "Health Care": "Gesundheitswesen",
    "Consumer Discretionary": "Zyklische Konsumgüter",
    "Consumer Staples": "Basiskonsumgüter",
    "Energy": "Energie",
    "Utilities": "Versorger",
    "Materials": "Grundstoffe",
    "Real Estate": "Immobilien",
    "Communication Services": "Kommunikationsdienste",
    "Bonds Govt+Corp IG": "Obligationen Staaten und Unternehmen (Investment Grade)",
    "Bonds High Yield": "Hochzinsobligationen",
    "Bonds Emerging Markets": "Obligationen Schwellenländer",
    "Commodities": "Rohstoffe",
    "Alternatives": "Alternative Anlagen",
    "Private Equity": "Private Equity",
    "Digital Assets": "Digitale Vermögenswerte",
    "Cash & Equivalents": "Liquidität und Geldmarkt",
}
SECTOR_UNMAPPED_PREFIX = "nicht zugeordnet: "
# [INT] 3c: Sammelschluessel ohne Sektordaten aus #1148 (H-306 AUD-DC-01,
# services.product_exposures.UNASSIGNED_EXPOSURE_KEY); ist schon ein
# Anzeigename und bekommt kein Praefix («nicht zugeordnet: nicht zugeordnet»).
SECTOR_UNASSIGNED_KEY = "nicht zugeordnet"


def sector_label(key) -> str:
    """Deutscher Anzeigename eines Sektorschluessels der Produktdaten."""
    text = str(key)
    if text == SECTOR_UNASSIGNED_KEY:
        return text
    return SECTOR_DISPLAY_LABELS.get(text) or f"{SECTOR_UNMAPPED_PREFIX}{text}"


def sector_labels(*exposures) -> dict[str, str]:
    """``{Schluessel: Anzeigename}`` fuer alle Schluessel der Expositionen."""
    keys = {str(k) for exposure in exposures for k in (exposure or {})}
    return {key: sector_label(key) for key in sorted(keys)}


def sector_display_map(exposure) -> dict[str, int]:
    """Exposition mit Anzeigenamen als Schluessel (Werte summiert)."""
    out: dict[str, int] = {}
    for key, value in (exposure or {}).items():
        label = sector_label(key)
        out[label] = out.get(label, 0) + int(value or 0)
    return out


# --- H-314 W4-5 / W4-6: Kennzahlen des heutigen Depots im Depot-Check --------
#
# Eine Quelle fuer API, App und PDF: der Depot-Check legt die fertigen Saetze
# (Zahlen aus den bp formatiert) in sein Ergebnis; App und PDF zeigen sie.
NOT_COMPUTED_FOR_THIS_CHECK = "für diesen Depotcheck nicht berechnet"

TE_EXANTE_TITLE = "Abweichung von der Strategie"
# {x}: Prozentwert samt Zeichen («1.27 %»).
TE_EXANTE_TEXT = (
    "Abweichung von der Strategie (Tracking Error, Modellwert): {x} p.a. Das ist die "
    "erwartete jährliche Schwankung der Renditedifferenz zwischen Ihrem heutigen Depot "
    "und der empfohlenen Strategie. Grundlage sind die Kapitalmarktannahmen auf Ebene "
    "der Anlageklassen."
)
TE_LARGEST_TEXT = "Grösster Beitrag: {asset_class} ({y} Prozentpunkte {direction} der Strategie)."
# {source}: Herkunft der Korrelation; {ic}: Freigabevermerk.
TE_PROVENANCE_TEXT = "Modellwert; {source}; {ic}."
TE_CORRELATION_SOURCE_CMA = "Korrelation aus den Kapitalmarktannahmen"
TE_CORRELATION_SOURCE_DEFAULT = "Standard-Korrelation für den Schweizer Markt"
TE_DIRECTION_ABOVE = "über"
TE_DIRECTION_BELOW = "unter"
TE_LIMIT_TEXT = (
    "Abweichungen innerhalb einer Anlageklasse (andere Titel, Regionen, Währungen) sind "
    "nicht enthalten. Der tatsächliche Unterschied kann deshalb grösser sein."
)
TE_EXANTE_REASON_TEXTS = {
    "STRESS_EXPOSURE_NOT_VALUED": "das heutige Depot ist nicht vollständig bewertet",
    "TE_EXANTE_SOLL_HIDDEN": "die Strategie ist veraltet oder nicht vorhanden",
    "TE_EXANTE_CMA_MISSING": "die Kapitalmarktannahmen der Strategie sind nicht verfügbar",
}

CREDIT_QUALITY_TITLE = "Bonität der Obligationen"
# Anzeige der Verteilung in Zehntelprozent nach groesstem Rest aus den
# Rohbetraegen (Summe 100.0 %, C-H333-07 / H-342 N-P1-3); Gruppen ohne Betrag
# (heute und Strategie) entfallen in Tabelle und Satz (H-332). Grenzfall: ein
# Betrag > 0 heisst nie «0.0 %» («< 0.1 %»), ein Teil nie «100.0 %» («> 99.9 %»).
CREDIT_GROUP_LABELS = {
    "investment_grade": "Investment Grade (AAA bis BBB)",
    "high_yield": "High Yield (BB bis CCC)",
    "nr": "Ohne Rating (NR)",
    "nicht_erfasst": "Kein Rating erfasst",
}
CREDIT_QUALITY_LEAD = "Bonität der Obligationen (gemäss erfasstem Rating): "
# {v}: Prozentwert samt Zeichen («75.0 %», Grenzfall «< 0.1 %»).
CREDIT_QUALITY_PARTS = {
    "investment_grade": "{v} Investment Grade",
    "high_yield": "{v} High Yield",
    "nr": "{v} ohne Rating",
    "nicht_erfasst": "für {v} ist kein Rating erfasst",
}
# Zelle «Strategie» ohne Strategie (PDF und App zeigen dasselbe Zeichen, H-342 P2-2).
CREDIT_NO_STRATEGY_VALUE = "—"
# Gleicht die gedruckte Quote der Schwelle (Ueberschreitung unter 0.05 Pp), nennt
# der Hinweis die Vergleichsgrundlage in Rappen: {z} wird zu «10.0 % (CHF … von CHF …)».
CREDIT_THRESHOLD_BASIS_TEXT = "{z} ({part} von {total})"
CREDIT_HY_TEXT = "High Yield bedeutet tiefere Bonität: höhere Zinsen, aber ein höheres Ausfallrisiko."
CREDIT_FUND_LIMIT_TEXT = (
    "Bei Fonds ist ein einziges, durchschnittliches Rating erfasst. Einzelne Anlagen im "
    "Fonds können schlechter bewertet sein."
)
CREDIT_NOT_APPLICABLE_TEXT = "Bonität der Obligationen: nicht anwendbar, das Depot enthält keine Obligationen."
CREDIT_REASON_TEXTS = {
    "STRESS_EXPOSURE_NOT_VALUED": "das heutige Depot ist nicht vollständig bewertet",
}
# {z}/{x}: Prozentwerte samt Zeichen; {ic}: Freigabevermerk der Schwelle.
CREDIT_THRESHOLD_TEXT = (
    "High Yield und Obligationen ohne Rating machen {z} der Obligationen aus "
    "(Hinweisschwelle {x}; {ic})."
)
# C-H351-01: die Quote {z} ist aus den ungerundeten Betraegen gerechnet; die
# gerundeten Tabellenzeilen ergeben zusammen {s} (nur wenn beides abweicht).
CREDIT_ROUNDING_TEXT = (
    "Die Quote {z} ist aus den ungerundeten Beträgen gerechnet; die gerundeten Zeilen "
    "High Yield und ohne Rating der Tabelle ergeben zusammen {s}."
)
CREDIT_SUBCLASS_HY_TEXT = (
    "Bei {n} Obligationenposition(en) ohne erfasstes Rating deutet die Sub-Klasse auf "
    "High Yield hin (nur Hinweis, nicht in der Verteilung)."
)
CREDIT_CLASS_LABELS = {
    "AAA": "AAA", "AA": "AA", "A": "A", "BBB": "BBB", "BB": "BB", "B": "B", "CCC": "CCC",
    "NR": "ohne Rating (NR)", "nicht_erfasst": "kein Rating erfasst",
}


def not_computed_line(title: str, reason_text: str | None = None) -> str:
    """«<Titel>: für diesen Depotcheck nicht berechnet[ (<Grund>)].»"""
    reason = f" ({reason_text})" if reason_text else ""
    return f"{title}: {NOT_COMPUTED_FOR_THIS_CHECK}{reason}."


# H-318b P0 (Koordinator): ist eine Kostenart nicht ausweisbar, steht in der
# Kostentabelle «nicht ausweisbar» (nie CHF 0 / 0.00 %), und die Totale, die
# sie enthalten muessten, sind gekennzeichnet. Eine Textquelle fuer Kosten-
# ausweis, Depotcheck-PDF, App und Reporting (services.cost_disclosure liest
# Grundtexte und Satz von hier).
NOT_DISCLOSABLE_TEXT = "nicht ausweisbar"
TRANSACTION_NOT_DISCLOSABLE_LABEL = "Transaktionskosten Umsetzung"
TOTAL_WITHOUT_TRANSACTION_TEXT = "ohne Transaktionskosten (nicht ausweisbar)"
TURNOVER_NOT_VALUED_TEXT = "Transaktionskosten nicht ausweisbar – Depot zuerst bewerten (Depotcheck)."
TURNOVER_GROUND_TEXTS = {
    "keine_bewertung": "Für diese Empfehlung liegt keine Bewertung des Depots vor.",
    "bestand_nicht_erfasst": "Der Bestand des Depots ist nicht erfasst.",
    "teilbewertet": (
        "Nicht jeder Titel des Depots ist bewertet; der Verkauf nicht bewerteter Titel wäre "
        "in keiner Zahl enthalten."),
    "anderer_lauf": "Die Bewertung des Depots gehört zu einem anderen Empfehlungslauf.",
}


def not_disclosable_transaction_row(payload) -> dict | None:
    """Zeile «Transaktionskosten Umsetzung: nicht ausweisbar» mit Grund, wenn ein
    berechneter Kostenausweis die Transaktionskosten nicht beziffern kann
    (``transaction_cost_basis.status == "nicht_ausweisbar"``); sonst None."""
    if not isinstance(payload, dict) or payload.get("data_pending"):
        return None
    basis = payload.get("transaction_cost_basis")
    if not isinstance(basis, dict) or basis.get("status") != "nicht_ausweisbar":
        return None
    ground = TURNOVER_GROUND_TEXTS.get(str(basis.get("grund") or ""), "")
    return {"label": TRANSACTION_NOT_DISCLOSABLE_LABEL, "frequency": "einmalig",
            "basis_label": f"{TURNOVER_NOT_VALUED_TEXT} {ground}".strip()}


def cost_total_label(label: str, payload) -> str:
    """Totalzeile mit einmaligen Kosten; sind die Transaktionskosten nicht
    ausweisbar, traegt sie den Vermerk «ohne Transaktionskosten»."""
    if not_disclosable_transaction_row(payload) is not None:
        return f"{label} {TOTAL_WITHOUT_TRANSACTION_TEXT}"
    return label


def cost_rate_rounding_note(item) -> str | None:
    """H-318b P2-6: der Satz eines Kostenpostens ist auf ganze Basispunkte
    gerundet; ergibt Satz x Basis nicht den ausgewiesenen Betrag, nennt die
    Zeile den exakten Satz (4 Nachkommastellen), damit Satz und Betrag
    nachrechenbar zusammenpassen. Sonst None."""
    if not isinstance(item, dict):
        return None
    rate, amount, basis = item.get("rate_bps"), item.get("amount_rappen"), item.get("basis_rappen")
    if rate is None or amount is None or not basis or int(basis) <= 0:
        return None
    if abs(int(rate) * int(basis) - int(amount) * 10000) <= 5000:  # auf den halben Rappen genau
        return None
    exact = int(amount) * 1_000_000 // int(basis)  # in 1/10000 %, kaufmaennisch gerundet
    rest = (int(amount) * 1_000_000) % int(basis) * 2 >= int(basis)
    exact += 1 if rest else 0
    return f"Satz gerundet, exakt {exact // 10000}.{exact % 10000:04d} %"


# H-318b (Koordinator-Selbstpruefung): die ausgewiesenen Zeilenbetraege einer
# Kostentabelle ergeben in jedem Kanal exakt das ausgewiesene Total. Jede Zeile
# einzeln kaufmaennisch zu runden, liess die Summe der Zeilen vom gerundeten
# Total abweichen (Erstanlage: 21'600 + 1'750 + 4'872 = 28'222 bei «Total
# laufend p.a.» CHF 28'221). Regel: «Gesamtkosten erstes Jahr» ist das
# kaufmaennisch gerundete exakte Total; es wird per groesstem Rest auf
# einmalig und laufend verteilt, diese je auf ihre Zeilen (ganze Einheiten).
# Stimmen die Teilsummen mit der Einzelrundung ueberein, ergibt der groesste
# Rest genau die kaufmaennische Rundung. Prozentsaetze bleiben exakt.
COST_DISPLAY_RULE = "groesster_rest_ganze_einheiten"
_COST_DISPLAY_UNIT = 100  # Rappen/Cents je ganze Einheit
_COST_GROUPS = (("one_time_rappen", "einmalig"), ("annual_rappen", "jährlich"))


def _half_up_units(minor: int) -> int:
    return (2 * minor + _COST_DISPLAY_UNIT) // (2 * _COST_DISPLAY_UNIT)


def _largest_remainder_units(target_units: int, amounts: list[int]) -> list[int]:
    """Ganze Einheiten je Betrag, Summe exakt ``target_units``: abgerundete
    Einheiten, die fehlenden an die groessten Reste (bei Gleichstand der
    groessere Betrag, dann die fruehere Zeile)."""
    floors = [amount // _COST_DISPLAY_UNIT for amount in amounts]
    rests = [amount % _COST_DISPLAY_UNIT for amount in amounts]
    order = sorted(range(len(amounts)), key=lambda i: (-rests[i], -amounts[i], i))
    missing = target_units - sum(floors)
    if not 0 <= missing <= len(amounts):
        raise ValueError("Ziel ausserhalb der Rundungsspanne")
    for index in order[:missing]:
        floors[index] += 1
    return floors


def cost_display_amounts(payload) -> dict | None:
    """Anzeigebetraege (Rappen, Vielfache einer ganzen Einheit) einer
    Kostentabelle: ``items`` parallel zu ``cost_items`` (None ohne Betrag),
    dazu die drei Totale. Zeilen ausserhalb des Totals behalten ihren Betrag
    (der Formatter rundet sie einzeln wie bisher).
    Enthaelt eine Total-Gruppe einen Betrag unter einer Einheit, zeigt die
    Tabelle Rappen (``decimals`` 2, exakt), damit nie «CHF 0» fuer einen
    Betrag steht. None ohne berechneten Ausweis oder bei Totalen, die nicht
    die Summe ihrer Zeilen sind (dann gilt der Rohbetrag)."""
    if not isinstance(payload, dict) or payload.get("data_pending") or payload.get("evidence_status") == "blocked":
        return None
    items = [item if isinstance(item, dict) else {} for item in (payload.get("cost_items") or [])]
    totals = payload.get("totals") if isinstance(payload.get("totals"), dict) else {}
    members: dict[str, list[int]] = {key: [] for key, _freq in _COST_GROUPS}
    for index, item in enumerate(items):
        if item.get("amount_rappen") is None or not item.get("included_in_total", True):
            continue
        for key, frequency in _COST_GROUPS:
            if item.get("frequency") == frequency:
                members[key].append(index)
    exact = {key: sum(int(items[i]["amount_rappen"]) for i in idx) for key, idx in members.items()}
    if any(int(totals.get(key) or 0) != exact[key] for key in exact) or \
            int(totals.get("first_year_rappen") or 0) != sum(exact.values()):
        return None
    shown: list[int | None] = [
        None if item.get("amount_rappen") is None else int(item["amount_rappen"]) for item in items]
    if any(0 < abs(shown[i]) < _COST_DISPLAY_UNIT for idx in members.values() for i in idx):
        return {"rule": COST_DISPLAY_RULE, "decimals": 2, "items": shown, **exact,
                "first_year_rappen": sum(exact.values()), "hinweis": None}
    keys = [key for key, _freq in _COST_GROUPS]
    first_year_units = _half_up_units(sum(exact.values()))
    try:
        group_units = dict(zip(keys, _largest_remainder_units(first_year_units, [exact[k] for k in keys])))
        for key in keys:
            idx = members[key]
            for index, units in zip(idx, _largest_remainder_units(group_units[key], [shown[i] for i in idx])):
                shown[index] = units * _COST_DISPLAY_UNIT
    except ValueError:
        return None
    return {"rule": COST_DISPLAY_RULE, "decimals": 0, "items": shown,
            **{key: group_units[key] * _COST_DISPLAY_UNIT for key in keys},
            "first_year_rappen": first_year_units * _COST_DISPLAY_UNIT,
            "hinweis": cost_display_note(payload.get("currency"))}


# H-318b P2-7 (Pruefer A318b2): die Verteilung wird unter jeder Kostentabelle
# erklaert -- wer Satz x Basis nachrechnet, kann eine Zeile um weniger als eine
# Einheit anders runden.
_WHOLE_UNIT_NAMES = {"CHF": "Franken", "EUR": "Euro", "USD": "Dollar", "GBP": "Pfund"}


def cost_display_note(currency) -> str:
    """Fussnote unter der Kostentabelle (alle Kanaele, eine Quelle)."""
    ccy = str(currency or "CHF").upper().strip() or "CHF"
    unit = _WHOLE_UNIT_NAMES.get(ccy, f"ganze Einheiten {ccy}")
    unit = unit if unit.startswith("ganze") else f"ganze {unit}"
    return (f"Beträge auf {unit} so verteilt, dass sie das Total ergeben; "
            f"Abweichung je Zeile unter {ccy} 1.")


# H-318b (Pruefer A318b2 P1-1/P1-2/P2-1/P2-3): Texte zur Depotbasis des
# Depotchecks. Die Strategiequoten (Beratungsbericht, Strategie) bleiben
# unveraendert; nur der Depotcheck rechnet Ziel und Band auf den Depotwert um.
# Platzhalter: {depot}, {reserve}, {rest}, {strategy} (formatierte Betraege).
DEPOT_BASIS_APPLIED = "angewendet"
DEPOT_BASIS_NOT_ASSESSABLE = "nicht_bewertbar"
DEPOT_BASIS_REASON_INCOMPLETE = "ist_unvollstaendig"
DEPOT_BASIS_REASON_DERIVED = "ist_abgeleitet"
DEPOT_BASIS_REASON_BELOW_RESERVE = "depot_unter_reserve"
DEPOT_BASIS_ASSUMPTION_TEXT = (
    "Annahme: Die fixe Liquiditätsreserve der Strategie ({reserve}) wird ganz in diesem Depot gehalten."
)
# Kurzer Hinweis direkt unter der Tabelle (eine Zeile, haengt an der Tabelle);
# die Erlaeuterung steht bei den Hinweisen darunter.
DEPOT_BASIS_TEXTS = {
    DEPOT_BASIS_APPLIED: "Ziel, Abweichung und Bandbreite in % des Depotwerts {depot}. " + DEPOT_BASIS_ASSUMPTION_TEXT,
    # H-326 H1: auch das Band 0 % / 100 % steht auf der Depotbasis -> derselbe Wortlaut.
    DEPOT_BASIS_REASON_BELOW_RESERVE: (
        "Ziel, Abweichung und Bandbreite in % des Depotwerts {depot}. " + DEPOT_BASIS_ASSUMPTION_TEXT
    ),
    DEPOT_BASIS_REASON_INCOMPLETE: (
        "Ziel und Bandbreite sind Quoten der Strategie, nicht auf das Depot umgerechnet: Der Bestand"
        " ist nicht vollständig bewertet, der Depotwert ist daher nicht bekannt."
    ),
    DEPOT_BASIS_REASON_DERIVED: (
        "Ziel und Bandbreite sind Quoten der Strategie, nicht auf das Depot umgerechnet: Der Bestand"
        " ist ganz oder teilweise aus Zielbeträgen abgeleitet."
    ),
}
DEPOT_BASIS_DETAIL_TEXTS = {
    DEPOT_BASIS_APPLIED: (
        "Die übrigen Anlageklassen teilen den Rest des Depots ({rest}) im Verhältnis der Strategie;"
        " die Strategie selbst umfasst {strategy}."
    ),
    DEPOT_BASIS_REASON_BELOW_RESERVE: (
        "Der Depotwert reicht nicht für die Reserve: Ziel ist 100 % Reserve, die übrigen Anlageklassen"
        " haben Ziel 0 %."
    ),
}


def depot_check_view(buckets) -> dict:
    """H-318b (A318b2 P1-1): Anlageklassen, wie der DEPOTCHECK sie zeigt (API-
    Anzeige, App, PDF): ``depot_basis`` ueberschreibt Ziel, Band, Status und
    Abweichung, wo sie gilt; sonst die Strategiequoten. Beratungsbericht und
    Reporting lesen ``buckets`` direkt (Strategiequoten)."""
    return {key: ({**info, **info["depot_basis"]} if isinstance(info, dict) and info.get("depot_basis") else info)
            for key, info in (buckets or {}).items()}


# ---------------------------------------------------------------------------
# W4-4 (H-314 §10): Langlebigkeit -- Planungsjahr, Vergleichsjahr und
# Verzehrwahrscheinlichkeit an beiden Jahren. Eine Quelle fuer API, App, PDF
# und Reporting: ``longevity_lines`` baut die Saetze aus dem Datensatz
# ``services.mortality.horizon.longevity_planning_summary`` (samt Verzehr aus
# derselben Monte-Carlo-Reihe); kein Kanal rechnet nach.
LONGEVITY_TITLE = "Planungshorizont (Lebensdauer)"
LONGEVITY_TABLE_LIMIT_TEXT = (
    "Grundlage ist die Sterbetafel {period} des Bundesamts für Statistik, eine Periodentafel: "
    "Sie unterstellt, dass die Sterblichkeit auf dem heutigen Stand bleibt. Steigt die "
    "Lebenserwartung weiter, wie es in der Vergangenheit der Fall war, wird die Lebensdauer "
    "damit unterschätzt. Eine Generationentafel ist nicht hinterlegt."
)
LONGEVITY_COUPLE_LIMIT_TEXT = (
    "Bei Paaren zählt die Person, die länger lebt; die Sterblichkeit der beiden Personen "
    "wird als unabhängig angenommen."
)
LONGEVITY_HEALTH_LIMIT_TEXT = "Gesundheitszustand und Einkommen sind nicht berücksichtigt."
LONGEVITY_TABLE_UNVERIFIED_TEXT = (
    "Hinweis: Die verwendete Sterbetafel ist nicht gegen die amtliche Quelle geprüft. "
    "Die Werte sind deshalb mit Vorsicht zu lesen."
)
LONGEVITY_QUANTILE_CONFLICT_TEXT = (
    "Die Mortalitäts-Simulation dieses Mandats rechnet mit dem 80-%-Wert der Lebensdauer; "
    "der Planungsstandard der Firma ({firm}) ist länger. Bitte die Mortalitäts-Simulation "
    "ausschalten oder den Planungsstandard der Firma anpassen."
)
LONGEVITY_QUANTILE_STALE_CAUSE_TEXT = (
    "Planungsstandard der Lebensdauer geändert ({old} → {new}) – Planungshorizont neu berechnen"
)


def longevity_quantile_label(bps) -> str:
    """«Median» bzw. «80-%-Wert» (aus bp, ohne zweite Rechnung)."""
    bps = int(bps)
    return "Median" if bps == 5000 else f"{bps // 100}-%-Wert"


# H-330 R4: Altlauf ohne Reservekonto im SOLL-Pfad -- die Anlagestrategie rechnet
# den Verzehr wie ihre Endwerte mit der externen Reserve; nennt sie dadurch ein
# anderes Jahr als Faecher und App, steht das dabei.
DEPLETION_WITH_RESERVE_SUFFIX = " (einschliesslich externer Reserve)"
# H-338 N1 / C-H340-01: Faecher mit vielen Zielen (Nummern statt Namen). Der
# Schluessel unter der Achse uebernimmt bei einem Ziel ueber der Skala den
# Betrag samt Kennzeichnung; die Legende verspricht nur, was gezeigt wird.
FAN_ABOVE_SCALE_LABEL_TEXT = "{name} · Ziel {amount} (über Skala)"
FAN_KEY_ABOVE_SCALE_TEXT = "{name} – Ziel {amount}, über der Skala"
FAN_KEY_UNNAMED_GOAL_TEXT = "Ziel ohne Bezeichnung"
FAN_LEGEND_ABOVE_SCALE_LABELLED_TEXT = "Ziel über der Skala (Wert beschriftet)"
FAN_LEGEND_ABOVE_SCALE_KEYED_TEXT = "Ziel über der Skala (Wert im Schlüssel)"
# H-340 / C-H340-06: Die Baender des Faechers sind Quantile, keine Haeufigkeit.
# Bei Bindungen (nach dem Verzehr liegen viele Pfade genau bei 0) umfasst das
# Band mehr als 8 bzw. 5 von 10 Verlaeufen; die Legende nennt daher die
# Schwellen. Wortgleich in PDF-Faecher, App (Chart.js), Report und
# Anlagestrategie (test_h340_fan_quantile_wording).
FAN_BAND_OUTER_LEGEND_TEXT = "Bandbreite zwischen 10-%- und 90-%-Wert"
FAN_BAND_INNER_LEGEND_TEXT = "Kernbereich zwischen 25-%- und 75-%-Wert"
FAN_BAND_LEGACY_LEGEND_TEXT = "Bandbreite zwischen 5-%- und 75-%-Wert (asymmetrisch)"
# Satz unter dem Faecher (App und Report): {year} wie die Achse, {range} etwa
# «CHF 1.60 und 3.40 Mio.»; ein Schlusspunkt folgt, wenn {range} keinen hat.
# App (ares.html): Fussnote unter dem Faecher und Titel der Szenario-Zeilen.
FAN_APP_FOOTNOTE_TEXT = "Ungünstiger und günstiger Verlauf sind der 10-%- und der 90-%-Wert der simulierten Verläufe; keine Garantie."
FAN_APP_P90_TITLE_TEXT = "Günstiges Szenario: 90-%-Wert der simulierten Endwerte"
FAN_APP_P10_TITLE_TEXT = "Ungünstiges Szenario: 10-%-Wert der simulierten Endwerte – keine Untergrenze"
FAN_RANGE_SENTENCE_TEXT = "{year} liegen der 10-%- und der 90-%-Wert Ihres Vermögens bei {range}"
# mcq4 (N2/B10, Lehre pkq): EINE Darstellung eines Endwerts unter null -- nie ein
# negativer CHF-Betrag. Kurzform (Endlabel am Faecher, Platz am rechten Rand) und
# Langform (Satz unter dem Faecher, aa-proj-Tabelle der App, Endwert-Tabelle der
# Anlagestrategie) mit dem nicht gedeckten Betrag, positiv. App (ares-main-12.js
# fanEndValueText) und Report (fanAnnotations.ts) fuehren dieselben Literale
# (test_mcq4_one_probability_display.py bindet sie).
FAN_DEPLETED_SHORT_TEXT = "aufgebraucht"
FAN_DEPLETED_GAP_TEXT = "aufgebraucht, Finanzierungslücke {amount}"
# Satz unter dem Faecher, wenn ein Endwert unter null liegt ({lo}/{hi} je Endwert
# in der Langform; kein «liegen ... bei aufgebraucht»).
FAN_RANGE_SENTENCE_GAP_TEXT = "{year}: 10-%-Wert Ihres Vermögens {lo}; 90-%-Wert {hi}"


def end_value_text(value_rappen, format_amount) -> str:
    """mcq3/mcq4 (N2, Lehre pkq): ein Endvermoegen unter null ist kein Vermoegen.
    Statt eines negativen Betrags ``FAN_DEPLETED_GAP_TEXT`` mit dem nicht
    gedeckten Betrag (positiv): «aufgebraucht, Finanzierungslücke CHF 7'650'000».
    Sonst der formatierte Betrag."""
    try:
        negative = value_rappen is not None and not isinstance(value_rappen, bool) and int(value_rappen) < 0
    except (TypeError, ValueError):
        negative = False
    if negative:
        return FAN_DEPLETED_GAP_TEXT.format(amount=format_amount(-int(value_rappen)))
    return format_amount(value_rappen)


LONGEVITY_DEFAULT_SOURCE_TEXT = "Herkunft des Planungsstandards: Standard (keine Firmeneinstellung)."
# H-325 N5 / C-H333-01: nach dem Ende der Simulation nur, was gezaehlt ist --
# Gegenstand, gezaehlte Verlaeufe am Ende der Simulation (die Reihe ist kumuliert:
# was bis dahin aufgebraucht ist, bleibt es) und der Weg zum Wert. Nie ein
# gerundeter Anteil als «mindestens» (996 von 1'000 ist nicht «mindestens 100 %»).
LONGEVITY_BEYOND_SIMULATION_TEXT = (
    "Bis Ende {end} ist das Vermögen der Anlagestrategie {paths}; die Jahre danach "
    "bis Ende {year} sind nicht simuliert{hint}."
)
# Altdaten ohne Zaehler: keine Schranke, nur der Grund.
LONGEVITY_NOT_COMPUTED_TEXT = (
    "Wahrscheinlichkeit, dass das Vermögen der Anlagestrategie bis Ende {year} aufgebraucht ist: "
    "nicht berechnet (die Simulation reicht bis Ende {end}{hint})."
)
# H-330 R3: nur beim Planungsstandard (nie bei einer Vorgabe im Mandat -- dort
# aendert ein anderer Standard nichts).
LONGEVITY_NOT_COMPUTED_HINT_TEXT = "; mit dem Planungsstandard {basis} reicht die Simulation bis Ende {year}"


def _swiss_int(value: int) -> str:
    return f"{int(value):,}".replace(",", "'")


# Faecher: Pfadzahl, Rundung und Rechennachweis (Bericht unter dem Faecher).
MC_FAN_PRECISION_TEXT = (
    "Fächer und Verzehr: gerechnet mit {paths} simulierten Verläufen. Beträge sind auf die Genauigkeit "
    "der Simulation gerundet (etwa zwei Standardfehler), Wahrscheinlichkeiten auf etwa {band} "
    "Prozentpunkte genau (95-%-Band)."
)
# mcq2 (A1, CIO-Entscheid 01.01.2027): eine Quelle je Kundengroesse. Die
# Zielkennzahlen der gewaehlten Strategie sind die Nachbewertung mit dem
# praezisen Simulationskern (dieselben Verlaeufe wie der Faecher); der Satz
# nennt Quelle und Pfadzahl. Ohne Nachbewertung (Altbestand) die Optimierung.
MC_GOAL_PRECISION_REEVALUATED_TEXT = (
    "Zielwahrscheinlichkeiten, Zielstatus und Fehlbetrag: Nachbewertung der gewählten Strategie mit "
    "denselben {paths} simulierten Verläufen, Wahrscheinlichkeiten auf etwa {band} Prozentpunkte genau "
    "(95-%-Band)."
)
MC_GOAL_PRECISION_OPTIMIZER_TEXT = (
    "Zielwahrscheinlichkeiten, Zielstatus und Fehlbetrag: {paths} Szenarien der Optimierung, "
    "Wahrscheinlichkeiten auf etwa {band} Prozentpunkte genau (95-%-Band)."
)
MC_GOAL_PRECISION_SIMULATION_TEXT = (
    "Zielwahrscheinlichkeiten und Fehlbetrag: {paths} simulierte Verläufe, Wahrscheinlichkeiten auf "
    "etwa {band} Prozentpunkte genau (95-%-Band)."
)
# mcq2 (A1 Pkt. 3): knapper Entscheid -- die Optimierung (eigene, kleinere
# Stichprobe) kam zu einer anderen Einstufung als die Nachbewertung.
# mcq4 (N9 / O1): Sperre wegen fehlender FX-Basis -- EIN Kundentext fuer App
# (409 ``channel=fx_basis``, Feld ``customer_text``), Bericht und Anlagestrategie
# (Faecher-Hinweis, Zielkompatibilitaet). Der Reason-Code steht nur im Feld
# ``reason_code``, nie im Text.
FX_BASIS_BLOCKED_TEXT = (
    "Die Prognose wird nicht ausgewiesen: Für {currencies} fehlt ein belegter, aktueller "
    "Wechselkurs. Bitte den Kurs erfassen."
)
FX_BASIS_BLOCKED_ANY_CURRENCY = "mindestens eine Währung"


def fx_basis_blocked_text(currencies=None) -> str:
    codes = sorted({str(c).upper().strip() for c in currencies or () if str(c or "").strip()})
    return FX_BASIS_BLOCKED_TEXT.format(currencies=", ".join(codes) if codes else FX_BASIS_BLOCKED_ANY_CURRENCY)


# mcq4 (N3): Simulation vorhanden, aber fuer dieses Ziel keine gezaehlte Messung --
# die Zeile ist «nicht bewertbar» (nie still die Optimierer-Zahl) und zaehlt nicht
# im Score; der Grund steht in der Zeile (App, Bericht, Anlagestrategie).
GOAL_NOT_MEASURED_NOTE = (
    "Nicht bewertbar: Für dieses Ziel liegt in der Simulation der Anlagestrategie keine "
    "gezählte Messung vor. Die Strategie bitte neu berechnen."
)
GOAL_REEVALUATION_STATUS_NOTE = (
    "Knapper Entscheid: Die Optimierung stufte dieses Ziel als «{optimizer}» ein, die Nachbewertung "
    "mit {paths} simulierten Verläufen als «{shown}». Ausgewiesen ist die Nachbewertung."
)
# mcq2 (A2/A8): Nachdruck nach einem Versionswechsel des Rechenkerns, ohne
# interne Kennung; die Version steht als Rechenstand aus dieser Tabelle.
MC_RECALCULATED_TEXT = (
    "Neu berechnet (Rechenstand {version}): die gespeicherte Berechnung dieser Strategie lief mit "
    "einem früheren Rechenstand, die Zahlen können von früheren Ausdrucken abweichen."
)
MC_KERNEL_VERSION_LABELS = {"allocation-mc-vector-kernel-v1": "v1"}
MC_KERNEL_VERSION_UNKNOWN_LABEL = "aktuell"
# mcq2 (A10): Sperre statt stiller Abweichung ausserhalb des belegten Bereichs.
MC_RANGE_BLOCKED_TEXT = (
    "Die Prognose wird nicht ausgewiesen: die Beträge liegen ausserhalb des Bereichs, in dem die "
    "Simulation exakt rechnet (ab CHF 1 Bio.)."
)


def mc_fan_precision_text(paths: int, band: str) -> str:
    return MC_FAN_PRECISION_TEXT.format(paths=_swiss_int(paths), band=band)


def mc_goal_precision_text(source: str, paths: int, band: str) -> str:
    template = {"reevaluation": MC_GOAL_PRECISION_REEVALUATED_TEXT,
                "simulation": MC_GOAL_PRECISION_SIMULATION_TEXT}.get(source, MC_GOAL_PRECISION_OPTIMIZER_TEXT)
    return template.format(paths=_swiss_int(paths), band=band)


def goal_reevaluation_status_note(optimizer_label: str, shown_label: str, paths: int) -> str:
    return GOAL_REEVALUATION_STATUS_NOTE.format(optimizer=optimizer_label, shown=shown_label, paths=_swiss_int(paths))


def mc_kernel_version_label(version: str) -> str:
    return MC_KERNEL_VERSION_LABELS.get(str(version or ""), MC_KERNEL_VERSION_UNKNOWN_LABEL)


def mc_recalculated_text(version: str) -> str:
    return MC_RECALCULATED_TEXT.format(version=mc_kernel_version_label(version))


# Schluessel der Reporting-Basis, deren Abweichung eine Neuberechnung bedeutet.
MC_RECALC_REPLAY_KEYS = frozenset({"seed", "seed_scheme", "draw_scheme", "mc_model_version",
                                   "mc_calculation_digest", "n_paths"})


def mc_report_notes(payload) -> dict:
    """H-375 F4 / mcq2 (A1, A2, A8): Genauigkeit je Quelle und, nach einem
    Versionswechsel (gespeicherte Basis ``stale`` in einem MC-Schluessel), der
    Hinweis «Neu berechnet (Rechenstand vX)». Eine Funktion fuer Bericht,
    Anlagestrategie und Reporting (services.monte_carlo_paths.report_precision_notes).
    Der Rechennachweis (Digest) und die Kernkennung stehen nur in der
    Reporting-Basis, nie im Kundentext."""
    payload = payload if isinstance(payload, dict) else {}
    monte_carlo = payload.get("monte_carlo") or {}
    precision = monte_carlo.get("display_precision") or {}
    note = (
        mc_fan_precision_text(int(monte_carlo.get("simulations") or 0), str(precision.get("probability_band_pp")))
        if precision else None
    )
    goal_notes: list[str] = []
    for row in payload.get("goal_analysis") or []:
        text = row.get("success_precision_note") if isinstance(row, dict) else None
        if text and text not in goal_notes and text != note:
            goal_notes.append(str(text))
    replay = payload.get("reporting_model_basis_replay") or {}
    stale = replay.get("status") == "stale" and bool(MC_RECALC_REPLAY_KEYS & set(replay.get("divergent_keys") or ()))
    version = str(monte_carlo.get("mc_model_version") or "")
    return {"precision_note": note, "goal_precision_note": " ".join(goal_notes) or None,
            "version_note": mc_recalculated_text(version) if stale and version else None}


def longevity_paths_text(depleted: int, paths: int) -> str:
    """C-H333-01: «in 996 von 1'000 simulierten Verläufen aufgebraucht» -- an
    den Raendern «in keinem der …» (k = 0) und «in allen …» (k = N)."""
    depleted, paths = int(depleted), int(paths)
    if depleted <= 0:
        return f"in keinem der {_swiss_int(paths)} simulierten Verläufe aufgebraucht"
    if depleted >= paths:
        return f"in allen {_swiss_int(paths)} simulierten Verläufen aufgebraucht"
    return f"in {_swiss_int(depleted)} von {_swiss_int(paths)} simulierten Verläufen aufgebraucht"


def longevity_probability_text(pct, depleted=None, paths=None) -> str:
    """Anteil in ganzen % fuer die Simulationsjahre. Mit Zaehlern nie 0 % bzw.
    100 %, ausser exakt (wie ``format_probability_pct``, H-318c P2-5):
    ab 99.5 % «> 99 %», ueber 0 bis 0.5 % «< 1 %»."""
    if isinstance(depleted, int) and isinstance(paths, int) and paths > 0 and 0 <= depleted <= paths:
        if depleted == 0:
            return "0 %"
        if depleted == paths:
            return "100 %"
        if 1000 * depleted >= 995 * paths:
            return "> 99 %"
        if 1000 * depleted <= 5 * paths:
            return "< 1 %"
    return f"{int(pct)} %"


def _longevity_ages_text(ages) -> str:
    ages = [int(a) for a in ages]
    if len(ages) >= 2 and len(set(ages)) == 1:
        return f"beide {ages[0]} Jahre"
    return " bzw. ".join(str(a) for a in ages) + " Jahre"


def _longevity_share_text(share, couple: bool, year, ages=None) -> str:
    """H-321 P2-4 / H-325 N6: der ganzzahlig gerundete Anteil S(t) aus derselben
    Ueberlebenskurve wie das Jahr (``*_share_longer_pct``), nie «etwa». S(t) ist
    der Anteil, der das Alter des Jahres ``year`` erreicht (Alter = Kalenderjahr
    minus Geburtsjahr), also den Geburtstag im Jahr ``year`` erlebt -- weder
    «laenger» noch «Ende des Jahres» (das waere S(t+1) bzw. dazwischen)."""
    if share is None:
        return ""
    share = int(share)
    # Raender: 0 = unter 0.5 von 100 (nie exakt null), 100 = ab 99.5 (nie alle).
    count = "weniger als 1" if share < 1 else "mehr als 99" if share >= 100 else str(share)
    if ages:  # H-330 H1: das Alter im Jahr nennen
        if couple:
            return (
                f" Bei {count} von 100 Paaren Ihres Alters und Geschlechts erlebt nach der "
                f"verwendeten Sterbetafel mindestens eine Person im Jahr {year} noch ihren "
                f"Geburtstag ({_longevity_ages_text(ages)})."
            )
        verb = "wird" if share == 1 else "werden"
        return (
            f" {count[0].upper() + count[1:]} von 100 Personen Ihres Alters und Geschlechts {verb} "
            f"nach der verwendeten Sterbetafel im Jahr {year} noch {int(ages[0])} Jahre alt."
        )
    if couple:
        return (
            f" Bei {count} von 100 Paaren Ihres Alters und Geschlechts erlebt nach der "
            f"verwendeten Sterbetafel mindestens eine Person ihren Geburtstag im Jahr {year}."
        )
    verb = "erlebt" if share == 1 else "erleben"
    return (
        f" {count[0].upper() + count[1:]} von 100 Personen Ihres Alters und Geschlechts {verb} "
        f"nach der verwendeten Sterbetafel ihren Geburtstag im Jahr {year}."
    )


def _longevity_depletion_part(item) -> str:
    return f"bis Ende {item['year']}: " + longevity_probability_text(
        item["pct"], item.get("depleted_paths"), item.get("paths"))


def _ages_in_year(summary, year):
    """H-330 H1: Alter jeder Person im Jahr ``year`` (Alter = Kalenderjahr minus
    Geburtsjahr, wie S(t)); ``None`` ohne Angabe (Altdaten)."""
    ages, ref = summary.get("ages_at_reference"), summary.get("reference_year")
    if not isinstance(ages, list) or not ages or ref is None or year is None:
        return None
    return [int(a) + int(year) - int(ref) for a in ages]


def _longevity_basis_label(summary) -> str:
    basis = summary.get("planning_basis")
    if basis == "override":
        return "Vorgabe im Mandat"
    source = " der Mortalitäts-Simulation" if basis == "mortality_simulation" else ""
    return longevity_quantile_label(int(summary["planning_quantile_bps"])) + source


def longevity_lines(summary) -> list[str]:
    """Kundensaetze zum Planungshorizont (Reihenfolge: Planung, Vergleich,
    Verzehr, Hinweis unverifizierte Tafel). Grenzen stehen getrennt
    (``longevity_limit_lines``), damit sie im Anhang stehen koennen. Die
    Herkunft des Planungsstandards steht nicht hier (Kundendokument), sondern
    in ``longevity_advisor_lines`` (App, Beratersicht; H-325 N7)."""
    if not isinstance(summary, dict) or summary.get("planning_year") is None:
        return []
    couple = bool(summary.get("couple"))
    year = int(summary["planning_year"])
    basis = summary.get("planning_basis")
    basis_label = _longevity_basis_label(summary)
    lines: list[str] = []
    if basis == "override":
        lines.append(f"Planungshorizont: bis Ende {year} (Vorgabe im Mandat).")
    else:
        lines.append(f"Planungshorizont: bis Ende {year} ({basis_label})." + _longevity_share_text(
            summary.get("planning_share_longer_pct"), couple, year, _ages_in_year(summary, year),
        ))
    comparison_year = summary.get("comparison_year")
    comparison_label = None
    if comparison_year is not None:
        comparison_label = longevity_quantile_label(int(summary["comparison_quantile_bps"]))
        lines.append(
            f"Zum Vergleich ({comparison_label} nach Sterbetafel): bis Ende "
            f"{int(comparison_year)}." + _longevity_share_text(
                summary.get("comparison_share_longer_pct"), couple, int(comparison_year),
                _ages_in_year(summary, comparison_year),
            )
        )
    depletion = summary.get("depletion")
    if isinstance(depletion, dict):
        items = list(depletion.get("items") or [])
        parts = [_longevity_depletion_part(item) for item in items if item.get("pct") is not None]
        if parts:
            lines.append(
                "Wahrscheinlichkeit, dass das Vermögen der Anlagestrategie aufgebraucht ist, "
                + "; ".join(parts) + "."
            )
        # H-321 P1-2 / H-325 N5 / C-H333-01: nach dem Ende der Simulation nur
        # die gezaehlten Verlaeufe (bzw. ohne Zaehler «nicht berechnet»).
        end = depletion.get("horizon_end_year")
        for item in items:
            if item.get("pct") is not None or end is None or int(item["year"]) <= int(end):
                continue
            hint = (
                LONGEVITY_NOT_COMPUTED_HINT_TEXT.format(basis=comparison_label, year=item["year"])
                if basis != "override" and comparison_label and comparison_year is not None
                and int(item["year"]) == int(comparison_year)
                else ""
            )
            if isinstance(item.get("depleted_paths"), int) and isinstance(item.get("paths"), int) and item["paths"] > 0:
                lines.append(LONGEVITY_BEYOND_SIMULATION_TEXT.format(
                    end=end, year=item["year"], hint=hint,
                    paths=longevity_paths_text(item["depleted_paths"], item["paths"]),
                ))
            else:
                lines.append(LONGEVITY_NOT_COMPUTED_TEXT.format(year=item["year"], end=end, hint=hint))
    if summary.get("table_verified") is False:
        lines.append(LONGEVITY_TABLE_UNVERIFIED_TEXT)
    return lines


def longevity_advisor_lines(summary) -> list[str]:
    """H-325 N7: Saetze nur fuer die Beratersicht (App) und die Daten des Laufs,
    nie im Kundendokument: die Herkunft des Planungsstandards ohne Firma."""
    if not isinstance(summary, dict) or summary.get("planning_year") is None:
        return []
    if summary.get("planning_basis") == "firm" and summary.get("firm_quantile_source") == "default":
        return [LONGEVITY_DEFAULT_SOURCE_TEXT]  # H-321 P2-8
    return []


def longevity_horizon_lines(horizon_sentence, summary) -> list[str] | None:
    """H-325 (Nebenbefund): unter dem Faecher EIN Satz statt «Prognosehorizont
    bis Ende JJJJ (…)» und «Planungshorizont: bis Ende JJJJ (…)» fuer dieselbe
    Groesse. Nur wenn der Prognosehorizont am Planungsjahr endet: «Planungshorizont
    bis Ende JJJJ (N Kalenderjahre JJJJ–JJJJ; <Grundlage> der Lebensdauer),
    hergeleitet aus …» samt Anteil, danach die uebrigen Saetze. Sonst None (beide
    Saetze bleiben, sie meinen dann verschiedene Jahre)."""
    lines = list((summary or {}).get("lines") or []) if isinstance(summary, dict) else []
    if not lines or not isinstance(horizon_sentence, str) or summary.get("planning_year") is None:
        return None
    year = int(summary["planning_year"])
    head = f"Prognosehorizont bis Ende {year} ("
    close = horizon_sentence.find(")", len(head))
    span = horizon_sentence[len(head):close]
    if not horizon_sentence.startswith(head) or close < 0 or " Kalenderjahre " not in span:
        return None
    basis = summary.get("planning_basis")
    if basis == "override":
        detail = "Vorgabe im Mandat"
    else:
        detail = longevity_quantile_label(int(summary["planning_quantile_bps"])) + " der Lebensdauer"
        if basis == "mortality_simulation":
            detail += ", Mortalitäts-Simulation"
    merged = f"Planungshorizont bis Ende {year} ({span}; {detail})" + horizon_sentence[close + 1:]
    if basis != "override":
        merged += _longevity_share_text(summary.get("planning_share_longer_pct"), bool(summary.get("couple")), year,
                                        _ages_in_year(summary, year))
    return [merged, *lines[1:]]


def longevity_limit_lines(summary) -> list[str]:
    """Grenzen der Lebensdauer-Annahme (Periodentafel, Paarannahme)."""
    if not isinstance(summary, dict) or summary.get("planning_year") is None:
        return []
    if summary.get("planning_basis") == "override" and summary.get("comparison_year") is None:
        return []
    lines = [LONGEVITY_TABLE_LIMIT_TEXT.format(period=summary.get("table_period") or "")]
    if summary.get("couple"):
        lines.append(LONGEVITY_COUPLE_LIMIT_TEXT)
    lines.append(LONGEVITY_HEALTH_LIMIT_TEXT)
    return lines


# C-H333-08/-09 (Codex 27.12.): Grenzaussagen des Depotchecks nur aus
# ungerundeten Betraegen. Die Mindestabdeckung fuer eine Ueber-/Unter-
# gewichtsaussage wird mit Zaehler und Nenner geprueft; die gedruckte Quote
# ist abgerundet, damit sie nie die Schwelle erreicht, wenn diese verfehlt ist.
EXPOSURE_STATEMENT_MIN_COVERAGE_PCT = 80
EXPOSURE_COVERAGE_TOO_LOW_TEXT = (
    "{dimension}: keine Aussage zu Über- oder Untergewichten – zugeordnet sind unter "
    "{minimum} % ({shown} %, abgerundet)."
)
# C-H343-01 (Codex 28.12.): nur gerundete Altdaten (bps ohne Betraege). Die
# gerundete Quote c belegt nur das Intervall [c - 0.5, c + 0.5] bp; eine
# tatsaechliche Quote wird nie daraus behauptet. Liegt die Schwelle im
# Intervall (z. B. genau 8000 bp), ist die Lage nicht sicher bestimmbar.
EXPOSURE_COVERAGE_TOO_LOW_LEGACY_TEXT = (
    "{dimension}: keine Aussage zu Über- oder Untergewichten – zugeordnet sind unter "
    "{minimum} % (aus gerundeten Altdaten, ohne genaue Quote)."
)
EXPOSURE_COVERAGE_UNDETERMINED_LEGACY_TEXT = (
    "{dimension}: keine Aussage zu Über- oder Untergewichten – Abdeckung aus gerundeten "
    "Altdaten nicht sicher bestimmbar (Schwelle {minimum} %)."
)
EXPOSURE_OPEN_SHARE_BELOW_TEXT = "unter 0.1 %"
INCOMPLETE_VALUATION_TEXT = (
    "Depot nicht vollständig bewertet: {count} Titel ohne belegten Wert. Quoten, "
    "Abweichungen und Konzentration sind erst mit vollständiger Bewertung beurteilbar."
)


def share_tenths_floor(part: int, total: int) -> str:
    """Anteil ``part/total`` in Zehntelprozent, abgerundet (nie hoeher als belegt)."""
    tenths = (max(0, int(part)) * 1000) // int(total) if int(total) > 0 else 0
    return f"{tenths // 10}.{tenths % 10}"


def exposure_coverage_too_low_text(dimension: str, assigned: int, total: int) -> str:
    return EXPOSURE_COVERAGE_TOO_LOW_TEXT.format(
        dimension=dimension, minimum=EXPOSURE_STATEMENT_MIN_COVERAGE_PCT,
        shown=share_tenths_floor(assigned, total))


def exposure_coverage_legacy_text(dimension: str, coverage_bps: int) -> str:
    """C-H343-01: Text, wenn nur die gerundete Abdeckung ``coverage_bps``
    vorliegt und deren Untergrenze die Schwelle verfehlt. Sicher darunter
    nur, wenn auch die Obergrenze ``coverage_bps + 0.5`` unter der Schwelle
    liegt (Ganzzahlvergleich in halben bp); sonst nicht sicher bestimmbar."""
    minimum_half_bps = 2 * EXPOSURE_STATEMENT_MIN_COVERAGE_PCT * 100
    below = 2 * int(coverage_bps) + 1 < minimum_half_bps
    template = EXPOSURE_COVERAGE_TOO_LOW_LEGACY_TEXT if below else EXPOSURE_COVERAGE_UNDETERMINED_LEGACY_TEXT
    return template.format(dimension=dimension, minimum=EXPOSURE_STATEMENT_MIN_COVERAGE_PCT)


def incomplete_valuation_text(count: int) -> str:
    """Kundentext bei nicht bewertbaren Titeln: nur Anzahl und Grund, kein Teilbetrag."""
    return INCOMPLETE_VALUATION_TEXT.format(count=int(count or 0))
# --- H-314 W4-1: hypothetische Szenarien und CHF-Ereignisse -------------------
#
# Eine Quelle fuer API, App und PDF: der Depot-Check bzw. der Stress-Replay legt
# die fertigen Saetze in sein Ergebnis; App und PDF zeigen sie unveraendert.
HYPO_STRESS_TITLE = "Hypothetische Szenarien (sofortiger Schock, Annahmen)"
HYPO_STRESS_NOT_COMPUTED_REASON = "Stand vor 2026-12"
HYPO_STRESS_INTRO = (
    "Die Tabelle zeigt, wie stark sich der Wert Ihres Depots sofort ändern würde, wenn nur "
    "der genannte Markt sich wie beschrieben bewegt. Das sind gesetzte Annahmen und keine "
    "Prognosen. Alle anderen Märkte bleiben unverändert. Erholungen, Kosten und "
    "Umschichtungen sind nicht berücksichtigt."
)
HYPO_STRESS_LABELS = {
    "H1": "Franken +15 % gegenüber allen Währungen",
    "H2": "Euro −15 % gegenüber dem Franken",
    "H3": "US-Dollar −15 % gegenüber dem Franken",
    "H4": "Zinsen +2 Prozentpunkte",
    "H5": "Aktienmärkte −30 %",
    "H6": "Kreditaufschläge steigen",
}
HYPO_STRESS_DESCRIPTIONS = {
    "H1": ("Franken wertet gegenüber allen anderen Währungen um 15 % auf. Betroffen ist der "
           "nicht abgesicherte Fremdwährungsanteil."),
    "H2": "Euro verliert gegenüber dem Franken 15 %. Betroffen ist der nicht abgesicherte Euro-Anteil.",
    "H3": ("US-Dollar verliert gegenüber dem Franken 15 %. Betroffen ist der nicht abgesicherte "
           "Dollar-Anteil."),
    "H4": ("Zinsen steigen über alle Laufzeiten um 2 Prozentpunkte. Gerechnet ist der Kursverlust "
           "der Obligationen über die Duration, ohne Zinsertrag danach."),
    "H5": ("Aktienmärkte fallen um 30 %. Einzeltitel und Branchenprodukte sind mit einem höheren "
           "Faktor gerechnet (Beta), weil sie stärker schwanken können als der Gesamtmarkt."),
    "H6": ("Die Zinsaufschläge für Schuldner steigen je nach Bonität (AAA +0.25, AA +0.5, A +1, "
           "BBB +2, BB +4.5, B und ohne Rating +6.5, CCC +10 Prozentpunkte)."),
}
# H-332: ohne zweiten Doppelpunkt -- die Saetze stehen hinter «<Szenario>: ».
HYPO_STRESS_REASON_TEXTS = {
    "STRESS_HYPO_REFERENCE_CURRENCY_UNSUPPORTED": (
        "nicht anwendbar, weil die Franken-Szenarien nur für Mandate mit Referenzwährung CHF gelten"),
    "STRESS_RATE_DURATION_MISSING": (
        "nicht ausgewiesen, weil für mindestens eine Obligation keine Duration erfasst ist; eine "
        "Teilzahl würde den Verlust unterschätzen"),
    "STRESS_EXPOSURE_NOT_VALUED": "das heutige Depot ist nicht vollständig bewertet",
    "STRESS_SOLL_NOT_AVAILABLE": "kein aktueller Vorschlag mit Produkten vorhanden",
    "STRESS_HISTORY_DATA_MISSING": (
        "nicht ausgewiesen, weil ein Tages- oder Wechselkurs an einem Stichtag des Ereignisses fehlt, "
        "nicht aus einer einzigen Quelle stammt oder unplausibel konstant ist"),
}
# w41b2 (PK «spezifischer Stressgrund»): je nicht ausgewiesenem Franken-Ereignis
# genau der zutreffende Grund (Schluessel = ``cause`` im Ereignisergebnis).
# Kundentext neutral; der Behebungsweg steht nur in CHF_EVENT_ADVISOR_HINTS.
CHF_EVENT_CAUSE_TEXTS = {
    "kurs_fehlt": "nicht ausgewiesen, weil an einem Stichtag des Ereignisses ein Tages- oder Wechselkurs fehlt",
    "fortgeschrieben": ("nicht ausgewiesen, weil an einem Stichtag des Ereignisses nur ein fortgeschriebener, "
                        "kein beobachteter Kurs vorliegt"),
    "herkunft_unbekannt": "nicht ausgewiesen, weil die Herkunft der Kurse an den Stichtagen nicht belegt ist",
    "ohne_gesamtrendite": ("nicht ausgewiesen, weil die Kurse an den Stichtagen keine Gesamtrendite "
                           "(mit Ausschüttungen) belegen"),
    "quellen_widersprechen": "nicht ausgewiesen, weil sich zwei Kursquellen an einem Stichtag widersprechen",
    "keine_einzelne_quelle": ("nicht ausgewiesen, weil keine einzelne Kursquelle alle Stichtage des "
                              "Ereignisses abdeckt"),
    "konstant": "nicht ausgewiesen, weil der Wechselkurs über die Stichtage unplausibel konstant ist",
}
# Nur fuer die Beratung (App), nie im Kundendokument: Behebungsweg je Grund.
CHF_EVENT_ADVISOR_TITLE = "Für die Beratung"
_CHF_EVENT_RELOAD = ("Systemverwaltung, «Historische Tageskurse»: «Nur Lücken» ausschalten und "
                     "«Aus Marktdaten füllen» (Netz nötig)")
CHF_EVENT_ADVISOR_HINTS = {
    "kurs_fehlt": f"Die Quelle liefert für einen Stichtag keinen Kurs. Behebung: {_CHF_EVENT_RELOAD}.",
    "fortgeschrieben": (f"Am Stichtag liegt nur ein fortgeschriebener Kurs vor. Behebung: {_CHF_EVENT_RELOAD}; "
                        "liefert die Quelle keinen beobachteten Kurs, bleibt das Ereignis ohne Zahl."),
    "herkunft_unbekannt": ("Kurse ohne belegte Herkunft (aus der Zeit vor dem Beobachtungsstatus oder "
                           "ohne Handelskalender) oder ein solcher Kurs widerspricht einer anderen Quelle. "
                           "Nach dem täglichen Marktdaten-Update prüft Ares die Stichtage gegen die Quelle und "
                           "trägt den Status nur dort nach, wo sie den gespeicherten Kurs bestätigt; nach drei "
                           "erfolglosen Versuchen nur noch wöchentlich. Weicht die Quelle ab, bleibt das "
                           f"Ereignis ohne Zahl. Behebung: {_CHF_EVENT_RELOAD}."),
    "ohne_gesamtrendite": ("Die Reihe ist ein Kursindex ohne Ausschüttungen. Behebung: eine Reihe mit "
                           f"Gesamtrendite zuordnen, dann {_CHF_EVENT_RELOAD}."),
    "quellen_widersprechen": ("Zwei vollständige Kursquellen weichen um mehr als 1 % voneinander ab. "
                              f"Behebung: die abweichende Quelle prüfen, dann {_CHF_EVENT_RELOAD}."),
    "keine_einzelne_quelle": f"Die Stichtage verteilen sich auf mehrere Quellen. Behebung: {_CHF_EVENT_RELOAD}.",
    "konstant": (f"Die Kursquelle zeigt an allen Stichtagen denselben Kurs (gefüllt). Behebung: {_CHF_EVENT_RELOAD}."),
}
# {side}: Seite; {titel}: HYPO_STRESS_TITLE; {grund}: Grundtext (H-332: ohne «Depotcheck»,
# derselbe Satz steht auch im Beratungsbericht).
HYPO_SIDE_NOT_COMPUTED_TEXT = "{side}: {titel} nicht berechnet ({grund})."
# {x}/{y}/{z}: Prozentwerte samt Zeichen.
# Duration der Obligationen, nur Anteile > 0 (in % der Obligationen), mit Komma verbunden.
HYPO_DURATION_COVERAGE_TEXT = "Duration der Obligationen {teile}."
HYPO_DURATION_COVERAGE_PARTS = {"erfasst": "für {x} erfasst", "annahme": "für {x} mit Annahme je Anlagekategorie",
                                "fehlt": "für {x} nicht erfasst"}
HYPO_DURATION_MISSING_POSITIONS_TEXT = "Keine Duration erfasst für {names}."
#: H-332: Meldungen des Beta-Parsers (core.product_beta) fuer Formular und CSV.
EQUITY_BETA_ERROR_TEXTS = {
    "format": ("Aktien-Beta «{value}» ist nicht lesbar: erwartet wird eine Dezimalzahl von 0 bis 5.00 "
               "mit höchstens zwei Nachkommastellen (z. B. 1.30 oder 1,30); eine ganze Zahl gilt als "
               "Beta (1 = 1.00)."),
    "range": ("Aktien-Beta «{value}» liegt ausserhalb von 0 bis 5.00: erwartet wird eine Dezimalzahl "
              "(z. B. 1.30 oder 1,30); das Hundertstel-Format (130 = 1.30) gilt nicht."),
}


def equity_beta_error_text(kind: str, value: str) -> str:
    """Meldung zu ``core.product_beta.EquityBetaFormatError`` (``kind``, ``value``)."""
    return EQUITY_BETA_ERROR_TEXTS[kind].format(value=value)


#: H-322 P2-11: Kennzahl «Duration» im Depot-Check der App bei Teilabdeckung
#: ({x}: Anteil der Obligationen mit erfasster Duration).
DC_DURATION_COVERAGE_TEXT = "für {x} der Obligationen erfasst"
HYPO_RATING_MISSING_TEXT = (
    "Für {x} der Obligationen ist kein Rating erfasst; dafür gilt die strenge Annahme wie "
    "für tiefe Bonität."
)
HYPO_CURRENCY_UNASSIGNED_TEXT = (
    "Für {x} des Depots ist die Währung nicht zugeordnet; dieser Anteil ist in allen "
    "Währungsszenarien als betroffen gerechnet."
)
# Mittleres Beta und Herkunft (Grenzen), nur Anteile > 0, in % der Aktien.
# {side}: Seite(n); {beta}: mittleres Beta mit zwei Nachkommastellen;
# {teile}: die Teile aus HYPO_BETA_ORIGIN_PARTS, mit Komma verbunden.
HYPO_BETA_ORIGIN_TEXT = "{side}: Aktienfaktor (Beta) im Durchschnitt {teile}."
# {stand}: HYPO_BETA_STAND_OLDEST, _PARTLY oder _MISSING.
HYPO_BETA_ORIGIN_PARTS = {
    "produktdaten": "{x} aus Produktdaten ({quelle}, {stand}), nicht nachgemessen",
    "sektor_proxy": "{x} aus Branchenwerten, keine Messung je Titel",
    "ohne_branchendaten": "{x} ohne Branchendaten mit strenger Annahme",
    "fonds": "{x} breite Fonds mit 1.00",
    "ohne_produktdaten": "{x} ohne Produktdaten mit der strengen Annahme 1.40",
}
HYPO_BETA_STAND_OLDEST = "ältester Stand {stand}"
HYPO_BETA_STAND_MISSING = "ohne Stichtag"
HYPO_BETA_SOURCE_MISSING = "Quelle nicht erfasst"
HYPO_BETA_STAND_PARTLY = "ältester Stand {stand}, teils ohne Stichtag"
HYPO_LIMIT_TEXTS = (
    "Die Schocks sind isoliert, linear und sofort; Konvexität, Optionen bei strukturierten "
    "Produkten und Kündigungsrechte fehlen.",
    "Das Emittentenrisiko einzelner Titel ist nicht enthalten.",
    "Bei Fonds stammt das Rating aus einem einzigen erfassten Wert; tiefere Bonitäten im "
    "Fonds sind nicht sichtbar.",
)
# H-332: «Grenzen der hypothetischen Szenarien» -- der historische Stress hat eigene «Grenzen».
HYPO_NOTE_HEADINGS = ("Abdeckung", "Grenzen der hypothetischen Szenarien")
HYPO_SIDE_LABELS = {"ist": "Heutiges Depot", "soll": "Vorschlag"}
HYPO_BOTH_SIDES_LABEL = "Heutiges Depot und Vorschlag"
# {side}: Seite(n); {labels}: betroffene Szenarien; {grund}: Grundtext.
HYPO_CELLS_NOT_SHOWN_TEXT = "{side}, {labels}: {grund}."
HYPO_SHOWN_HEADING = "Was gezeigt wird"
HYPO_RELEASE_HEADING = "Freigabe"
# {fusstext}: Freigabevermerk der Parameter (IC_UNRELEASED_FOOTER).
HYPO_RELEASE_TEXT = "Parameter der hypothetischen Szenarien: {fusstext}."

CHF_EVENTS_TITLE = "Historische Franken-Ereignisse"
CHF_EVENTS_NOTE_HEADING = "Franken-Ereignisse"
CHF_EVENTS_INTRO = "Wertänderung der gezeigten Anlageklassen-Gewichte über das Zeitfenster, in Franken."
CHF_EVENT_LABELS = {
    "E1": "Franken-Höchststand und Mindestkurs 2011",
    "E2": "Aufhebung des Mindestkurses 2015",
}
CHF_EVENT_PERIODS = {
    "E1": "30.6.2011 – 6.9.2011 (Tiefpunkt 10.8.2011)",
    "E2": "14.1.2015 – 16.1.2015 (Schlusskurse)",
}
CHF_EVENT_PHASE_LABELS = {
    ("E1", "a"): "Aufwertung bis 10.8.2011",
    ("E1", "b"): "Mindestkurs 6.9.2011",
    ("E2", "a"): "Aufhebung 15.1.2015",
}
CHF_EVENT_LIMIT_TEXT = (
    "Ebene Anlageklassen mit den Gewichten von heute, nicht das Depot von damals."
)
CHF_EVENT_HEDGE_TEXT = "Ohne Währungsabsicherung der Produkte: Kurse ungesichert in Franken umgerechnet."
# {beta}: Aktienfaktor mit zwei Nachkommastellen; {wovon}: CHF_EVENT_BETA_OF[Seite].
CHF_EVENT_BETA_TEXT = "Aktien mit dem Aktienfaktor (Beta) {beta} {wovon} gerechnet."
CHF_EVENT_BETA_OF = {"ist": "des heutigen Depots",
                     "soll": "der Zielbeträge des Vorschlags (wie die hypothetischen Szenarien)"}
CHF_EVENT_BETA_CLASS_TEXT = "Aktien mit dem Faktor 1.00 der Anlageklasse gerechnet (ohne Titelstress)."
# Bezugsgrösse des Vorschlags (H1-H6 rechnen immer auf die Zielbeträge des Laufs);
# «zielbetraege» nur ohne Aktien-Beta-Satz (sonst nennt ihn CHF_EVENT_BETA_OF).
CHF_EVENT_BASIS_TEXTS = {
    "zielbetraege": ("Vorschlag: gerechnet auf die Zielbeträge des Produktlaufs, dieselbe "
                     "Grundlage wie die hypothetischen Szenarien."),
    "strategie": ("Vorschlag: ohne aktuellen Produktlauf auf die Gewichte der Strategie gerechnet; "
                  "die hypothetischen Szenarien zeigen dafür keine Zahl."),
}
# H-332: exakt fuer beide Reihen -- Anlageklassen wie im Backtest (eine Quelle
# ueber die ganze Reihe), Wechselkurse je Ereignis (fx-event-source-priority.v2).
CHF_EVENT_SOURCE_TEXT = (
    "Tageskurse des Ares-Kursspeichers genau an den Stichtagen: je Anlageklasse dieselbe Reihe wie "
    "im Backtest, je Ereignis und Währung ein Wechselkurs aus einer einzigen Quelle, nie aus einer "
    "Quelle mit konstantem Kurs; fehlt einer dieser Kurse, entfällt das Ereignis."
)
#: H-322 (Koordinator 27.12.): Ueberschrift eines Hinweisabschnitts, der auf der
#: naechsten Seite weiterlaeuft.
HYPO_NOTE_CONTINUED = "{heading} (Fortsetzung)"
#: H-332: Titel des Rests der Stress-Hinweise, der nach dem Kopf des naechsten
#: Kapitels folgt (nie darueber).
STRESS_NOTES_CONTINUED_TITLE = "Weitere Hinweise zu den Stress-Szenarien"


def hypothetical_note_sections(block: dict | None, events: list[tuple[str, dict | None]] = (), *,
                               with_intro: bool = True, sides=("ist", "soll"),
                               with_release: bool = True) -> list[tuple[str, list[str]]]:
    """Gegliederte Hinweise unter den Tabellen: Einleitung (ohne ``with_intro``
    steht sie ueber der Tabelle), Abdeckung, Grenzen, Franken-Ereignisse,
    Freigabevermerk -- jede Zeile genau einmal. ``sides``: gezeigte Spalten;
    Saetze nur einer nicht gezeigten Seite entfallen (sie gehoeren zu keiner
    Zahl des Kanals). ``with_release=False``: der Kanal zeigt den Freigabevermerk
    selbst direkt unter der Tabelle."""
    sections: list[tuple[str, list[str]]] = []
    if block and block.get("status") == "berechnet":
        if with_intro:
            sections.append((HYPO_SHOWN_HEADING, [block["einleitung"]]))
        for note in block.get("hinweise") or []:
            seiten = note.get("seiten") or ["beide"] * len(note["punkte"])
            einzeln = note.get("einzeln") or [None] * len(note["punkte"])
            kept = []
            for line, side, single in zip(note["punkte"], seiten, einzeln):
                if side == "beide" and single and not {"ist", "soll"} <= set(sides):
                    kept.extend(single[s] for s in sides if s in single)  # nur die gezeigte Seite
                elif side == "beide" or side in sides:
                    kept.append(line)
            if kept:
                sections.append((note["titel"], kept))
    shown = [(label, bundle) for label, bundle in events if bundle is not None]
    # H-332: Einleitung, dann die Saetze je Seite (Bezugsgroesse, Beta), dann die
    # gemeinsamen Methodensaetze, zuletzt die Gruende nicht ausgewiesener Ereignisse.
    method = {CHF_EVENT_SOURCE_TEXT, CHF_EVENT_HEDGE_TEXT, CHF_EVENT_LIMIT_TEXT}
    per_side: list[str] = []
    common: list[str] = []
    reasons: list[str] = []
    for label, bundle in shown:
        texts = list(bundle.get("texte") or [])
        n_reasons = len({u.get("grund") for u in bundle.get("unavailable_scenarios") or []})
        own, tail = (texts[:len(texts) - n_reasons], texts[len(texts) - n_reasons:]) if n_reasons else (texts, [])
        # Der Beta-Satz nennt seine Seite selbst; nur der Satz ohne Depot-Beta
        # (Faktor der Anlageklasse) traegt bei zwei Seiten die Seite davor.
        per_side.extend(f"{label}: {line}" if len(shown) > 1 and line == CHF_EVENT_BETA_CLASS_TEXT else line
                        for line in own if line not in method)
        common.extend(line for line in own if line in method)
        reasons.extend(tail)
    # H-342 P2-3: die Einleitung nur, wenn mindestens ein Ereignis ausgewiesen ist
    # (EUR-Mandat: nur der Grund, keine Einleitung zu einer leeren Tabelle).
    intro = [shown[0][1]["einleitung"]] if any(b.get("scenarios") for _l, b in shown) else []
    event_lines = intro + per_side + common + reasons
    seen: set[str] = set()
    event_lines = [line for line in event_lines if not (line in seen or seen.add(line))]
    if event_lines:
        sections.append((CHF_EVENTS_NOTE_HEADING, event_lines))
    if with_release and block and block.get("freigabe_text"):
        sections.append((HYPO_RELEASE_HEADING, [block["freigabe_text"]]))
    return sections
# ---------------------------------------------------------------------------
# H-314 W4-3: Kostenwirkung über die Zeit, Gebührenstaffel (H-314 §10).
# Die Texte stehen fertig im Payload ``cost_impact_over_time``; App, PDF und
# Reporting zeigen sie nur.
# ---------------------------------------------------------------------------
COST_IMPACT_TITLE = "Wirkung der Kosten über die Zeit"
# {mu}: erwartete Rendite vor Kosten, z. B. «4.00».
COST_IMPACT_INTRO_TEXT = (
    "Wirkung der Kosten über die Zeit (Annahme: erwartete Rendite {mu} % p.a. vor Kosten, "
    "arithmetischer Erwartungswert der Kapitalmarktannahmen, jedes Jahr gleich; keine Ein- und "
    "Auszahlungen). Die Kosten werden jedes Jahr zu Jahresbeginn vom "
    "Vermögen abgezogen. Deshalb fehlen Ihnen nicht nur die bezahlten Beträge, sondern "
    "auch die Rendite darauf."
)
COST_IMPACT_RIY_TEXT = (
    "Renditeminderung: um so viel ist die jährliche Rendite nach Kosten tiefer als vor Kosten."
)
COST_IMPACT_RIY_ABOVE_RATE_TEXT = (
    "Die Renditeminderung ist grösser als der Kostensatz, weil die Kosten auf dem Vermögen "
    "zu Jahresbeginn anfallen und die Rendite darauf entgeht."
)
# H-324 P2-2: mit Staffel bzw. Mindestgebühr ist der Satz nicht konstant.
COST_IMPACT_RIY_SCHEDULE_TEXT = (
    "Mit der Gebührenstaffel sinkt der Gebührensatz bei steigendem Vermögen; die "
    "Renditeminderung kann deshalb tiefer sein als der heutige Kostensatz."
)
# H-329 N3: mit Mindestgebuehr in derselben Zeile (Pfad steigt; faellt er, wirkt sie staerker).
COST_IMPACT_RIY_SCHEDULE_MINIMUM_TEXT = (
    "Mit der Gebührenstaffel sinkt der Satz bei steigendem Vermögen, die Renditeminderung kann "
    "deshalb tiefer sein als der heutige Kostensatz; fällt das Vermögen, wirkt die Mindestgebühr stärker."
)
# H-324 P1-3: Jahr 1 = «Gesamtkosten im ersten Jahr» (einmalige und laufende Kosten).
COST_IMPACT_FIRST_YEAR_TEXT = (
    "Bezahlte Kosten im ersten Jahr: einmalige und laufende Kosten, gleich wie «Erstes Jahr» oben."
)
# H-324 P2-5: Lücken in einem Satz; {gaps} z. B. «Produktkosten für 12.5 % des
# Volumens und laufende Transaktionskosten».
COST_IMPACT_GAPS_TEXT = "Die Kosten sind mindestens so hoch: {gaps} nicht erfasst."
# H-329 N3 / H-336 a: Luecken, die schon unter «Annahmen und Datenqualität»
# stehen (TER, Transaktionskosten), hier nur als Verweis -- jede einmal genannt.
COST_IMPACT_GAP_SEE_ASSUMPTIONS_TEXT = "fehlende {items} (siehe «Annahmen und Datenqualität»)"
COST_IMPACT_GAP_TER_ITEM = "Produktkosten"
COST_IMPACT_GAP_TRANSACTION_ITEM = "Transaktionskosten"
COST_IMPACT_GAP_TER_TEXT = "Produktkosten für {x} % des Volumens"
COST_IMPACT_GAP_TRANSACTION_TEXT = "laufende Transaktionskosten"
# H-336 c: Waehrung des Mandats statt «Franken»; mit Staffel/Mindest-/Pauschalgebuehr
# ist der Satz nicht unveraendert (kleineres Vermoegen -> eher hoeherer Satz).
COST_IMPACT_LIMIT_TEXT = (
    "Die Rendite ist eine Annahme und nicht garantiert. Mit einer tieferen Rendite sind die "
    "Kosten in Prozent unverändert, in {currency} etwas tiefer."
)
COST_IMPACT_LIMIT_SCHEDULE_TEXT = (
    "Die Rendite ist eine Annahme und nicht garantiert. Mit einer tieferen Rendite ist das "
    "Vermögen kleiner: die Kosten in {currency} sind meist etwas tiefer, in Prozent wegen Staffel, "
    "Mindest- oder Pauschalgebühr eher höher."
)
COST_IMPACT_SUPPLEMENT_TEXT = (
    "Zusatzinformation, keine gesetzliche Pflichtangabe; deterministisch, ohne Schwankung "
    "und ohne Steuern."
)
COST_IMPACT_RETURN_MISSING_TEXT = (
    "Keine Renditeannahme des Laufs vorhanden: ausgewiesen sind nur die bezahlten Kosten "
    "im ersten Jahr."
)
# {x}: Anteil des Volumens ohne erfasste Produktkosten, z. B. «12.5».
COST_IMPACT_TER_INCOMPLETE_TEXT = (
    "Kosten mindestens so hoch; Produktkosten für {x} % des Volumens nicht erfasst."
)
COST_IMPACT_MINIMUM_FEE_LIMIT_TEXT = (
    "Im gerechneten Pfad steigt das Vermögen; fällt es, wirkt die Mindestgebühr stärker."
)
COST_IMPACT_NOT_COMPUTED_TEXT = "Kostenwirkung über die Zeit für diesen Ausweis nicht berechnet."
COST_IMPACT_COLUMNS = (
    "Jahre", "Vermögen vor Kosten", "Vermögen nach Kosten",
    "Kostenwirkung inkl. entgangener Rendite", "Bezahlte Kosten", "Renditeminderung p.a.",
)
# {tiers}: Stufen; {minimum}: «CHF 5'000»; {c_eff}: «1.83».
FEE_SCHEDULE_TEXT = "Ihre Verwaltungsgebühr ist gestaffelt: {tiers}."
FEE_SCHEDULE_MINIMUM_TEXT = "Es gilt eine Mindestgebühr von {minimum} pro Jahr."
FEE_SCHEDULE_FLAT_TEXT = "Dazu kommt eine Pauschale von {flat} pro Jahr."
FEE_SCHEDULE_EFFECTIVE_TEXT = "Bei Ihrem Vermögen entspricht das {c_eff} % p.a."
# H-324 P1-1 (d): Vorschau im Admin-Editor (ohne MWST; die MWST steht separat).
FEE_SCHEDULE_PREVIEW_TEXT = "Bei {amount}: Gebühr {fee} pro Jahr = effektiv {c_eff} % p.a. (ohne MWST)."
# H-324 P2-7 / H-340 C-H340-02: Modus «ganzes Vermögen» mit fallenden Sätzen ist
# nicht stetig. Nur wenn die effektiven Beträge (Minimum, Pauschale, Rundung) wirklich
# sinken -- und dann mit beiden Beträgen belegt.
FEE_SCHEDULE_WHOLE_DROP_TEXT = (
    "Der Satz der Stufe gilt auf das ganze Vermögen: knapp über {limit} ist die Gebühr tiefer als "
    "bei {limit} ({above} statt {at} pro Jahr, ohne MWST)."
)
# H-324 P1-1 (c), H-314 §0 (b): benannter Ersatzsatz der Prognose (Wortlaut
# gleich ``core.fee_agreement.FORECAST_FEE_SCHEDULE_PROXY_TEXT``, per Test).
FEE_SCHEDULE_FORECAST_TEXT = (
    "Gebühr nach Staffel: effektiver Satz {c_eff} % p.a. auf dem heutigen Vermögen; die Staffel "
    "wirkt bei steigendem Vermögen tiefer."
)
FEE_SCHEDULE_FORECAST_MINIMUM_TEXT = "Bei sinkendem Vermögen wirkt die Mindestgebühr stärker."
# H-324 P2-3: Strategie mit Staffel vor deren Abbildung gespeichert bzw.
# Vereinbarung seither geaendert -> brutto mit Grund.
BACKTEST_FEE_SCHEDULE_NOT_MODELLED_TEXT = (
    "Gebührenstaffel erfasst, aber die Kostenbasis der Strategie bildet sie nicht ab "
    "(Strategie vor der Staffel berechnet oder Gebührenbasis seither geändert): Backtest vor "
    "Gebühren, kein linearer Ersatzsatz. Strategie neu berechnen."
)
# H-324 P1-1 (b): die Staffel wirkt im Backtest auf das Pfadvermoegen.
BACKTEST_FEE_SCHEDULE_APPLIED_TEXT = (
    "Gebühr nach Staffel: jedes Jahr auf dem Vermögen am Jahresende vor Gebühr berechnet "
    "(Mindest- und Pauschalgebühr eingeschlossen); auf dem Startvermögen effektiv {c_eff} % p.a.{vat}."
)
# H-329 N4: Tageswerte -- die Staffel wirkt zeitanteilig auf jeden Tageswert.
BACKTEST_FEE_SCHEDULE_APPLIED_DAILY_TEXT = (
    "Gebühr nach Staffel: zeitanteilig auf dem Tageswert vor Gebühr berechnet, d. h. je Tag der "
    "Jahressatz Gebühr(V) / V zum Tageswert V (Mindest- und Pauschalgebühr eingeschlossen); auf "
    "dem Startvermögen effektiv {c_eff} % p.a.{vat}."
)
# H-329 N1: Staffel in anderer Waehrung als die Referenzwaehrung des Mandats --
# keine stille Umrechnung, fail-closed in jedem Kanal.
FEE_SCHEDULE_CURRENCY_MISMATCH_TEXT = (
    "Die Gebührenstaffel ist in {schedule} erfasst, die Referenzwährung dieses Mandats ist "
    "{mandate}. Schwellen, Mindest- und Pauschalgebühr werden nicht umgerechnet; die Staffel ist "
    "hier nicht abgebildet."
)
BACKTEST_FEE_SCHEDULE_CURRENCY_TEXT = FEE_SCHEDULE_CURRENCY_MISMATCH_TEXT + " Backtest vor Gebühren."
# H-336 d: Grund schon im Kopf des Backtest-PDF.
BACKTEST_HEAD_FEE_SCHEDULE_CURRENCY_TEXT = (
    "Strategie vor Gebühren – Gebührenstaffel in {schedule}, Mandat in {mandate} (siehe Hinweise)"
)
# Spiegel des Leaf-Texts core.fee_agreement.FEE_SCHEDULE_CURRENCY_MISMATCH_WHY
# (Prognose-/A/B-Kostenbasis «vor Mandatsgebühren (…)»; Gleichheit per Test).
FEE_SCHEDULE_CURRENCY_MISMATCH_WHY_TEXT = (
    "Gebührenstaffel in {schedule} erfasst, Referenzwährung des Mandats {mandate}; nicht umgerechnet"
)
COST_DISCLOSURE_FEE_SCHEDULE_CURRENCY_TEXT = (
    FEE_SCHEDULE_CURRENCY_MISMATCH_TEXT + " Der Kostenausweis wird nicht mit einer angenommenen "
    "Gebühr berechnet – Gebührenstaffel in der Referenzwährung des Mandats erfassen."
)
BACKTEST_FEE_SCHEDULE_INDEX_TEXT = (
    "Gebührenstaffel erfasst, aber ohne Startbetrag (indexierte Darstellung) nicht anwendbar: "
    "Backtest vor Gebühren."
)
# ---------------------------------------------------------------------------
# D1-6 (H-328 P0-2a): NAV-Import eigener Fonds -- Klartext je Befund.
# Die Endnutzer sehen nur den Text (Admin-Maske, Pruefbericht); der stabile
# Code (Schluessel) steht fuer Schnittstellen in der API-Antwort und in
# docs/api/nav-import.md. Platzhalter werden im Dienst gefuellt
# (services.nav_history_import.message).
# ---------------------------------------------------------------------------
# H-352 A1184b P2-B: eine Bezeichnung je Basis. Dropdown (Maske holt sie per
# GET /nav-history/v1/terms), Pruefbericht und alle Meldungen verwenden genau diese.
_NAV_TR = "Gesamtrendite, thesaurierend/reinvestiert (TR)"
# Codex H-356: «Anteilswert ohne Ausschüttungen» war mehrdeutig; durchgehend diese Fassung.
_NAV_PR = "Anteilswert (PR), Ausschüttungen separat"
_NAV_COMPLETE = "Ausschüttungen vollständig"
NAV_BASIS_LABELS = {"TR": _NAV_TR, "PR": _NAV_PR}
NAV_COMPLETE_FIELD_LABEL = _NAV_COMPLETE
# Codex H-356: Wortlaut bei fehlendem Beleg (Pruefbericht, Hinweis, Reihenliste der Maske).
NAV_TOTAL_RETURN_UNAVAILABLE = "Gesamtrendite nicht verfügbar: Vollständigkeit der Ausschüttungen nicht bestätigt."
NAV_TOTAL_RETURN_ADMISSIBLE = "Gesamtrendite verfügbar"
# Auswahl der Maske: (Wert, Bezeichnung); "" = keine Angabe.
NAV_COMPLETE_OPTIONS = (("", "keine Angabe"), ("true", "ja, alle Ausschüttungen erfasst"), ("false", "nein"))

NAV_IMPORT_MESSAGES = {
    # Zeile: Datum
    "NAV_DATE_INVALID": "Datum ungültig: erwartet wird JJJJ-MM-TT, z. B. 2024-12-30.",
    "NAV_DATE_FUTURE": "Datum liegt in der Zukunft ({date}).",
    "NAV_DATE_DUPLICATE": "Datum kommt mehrfach vor ({date}).",
    "NAV_DATE_NOT_ASCENDING": "Datum nicht aufsteigend: {date} liegt nicht nach {previous}.",
    "NAV_DATE_BEFORE_CALENDAR": "Für den {date} ist kein Bewertungskalender erfasst (erster ab {valid_from}).",
    "NAV_DATE_NOT_VALUATION_DAY": "Der {date} ist laut Bewertungskalender ({calendar}) kein Bewertungstag.",
    "NAV_CALENDAR_UNPROVEN": ("Kalender ({calendar}) für den {date} nicht belegt (Jahr {year} ausserhalb des "
                              "belegten Kalenders); der Wert ist nicht prüfbar."),
    # H-352: Schliesstag ohne Beleg («Beleg offen») -- belegt nur der eigene Wert.
    "NAV_DAY_SELF_EVIDENCED": ("Die Schliessung ({calendar}) am {date} ist nicht belegt; der NAV dieses Tages "
                               "belegt ihn als Bewertungstag der Reihe."),
    "NAV_DAY_UNDETERMINED": ("Die Schliessung ({calendar}) am {date} ist nicht belegt und für diesen Tag ist kein NAV "
                             "erfasst; der Tag zählt weder als Lücke noch als Schliesstag."),
    "NAV_PERIOD_DUPLICATE": "Zwei Werte in {period} ({previous} und {date}) bei NAV-Rhythmus {frequency}.",
    # Zeile: Werte
    "NAV_VALUE_MISSING": "NAV fehlt.",
    "NAV_VALUE_FORMAT": ("NAV im Dezimalformat mit Punkt angeben, z. B. 104.25: ohne Tausendertrennzeichen "
                         "(kein ' und kein Komma), höchstens sechs Nachkommastellen."),
    "NAV_VALUE_NOT_POSITIVE": "NAV muss grösser als 0 sein.",
    "NAV_DISTRIBUTION_FORMAT": ("Ausschüttung im Dezimalformat mit Punkt angeben, z. B. 0.68: ohne "
                                "Tausendertrennzeichen, höchstens sechs Nachkommastellen."),
    "NAV_DISTRIBUTION_NOT_POSITIVE": "Ausschüttung muss grösser als 0 sein (leer lassen, wenn keine).",
    "NAV_DISTRIBUTION_ON_TR": ("Basis «" + _NAV_TR + "»: Ausschüttungen sind im NAV enthalten und "
                               "werden nicht getrennt erfasst."),
    "NAV_DISTRIBUTION_WITHOUT_PREVIOUS": ("Ausschüttung am ersten Wert der Reihe ist nicht verwendbar (kein "
                                          "Vortageswert für die Wiederanlage)."),
    "NAV_DISTRIBUTION_NOT_BELOW_NAV": "Ausschüttung ({distribution}) ist nicht kleiner als der vorherige NAV ({previous_nav}).",
    "NAV_TEXT_FORMULA": "Text beginnt mit =, +, -, @ oder einem Steuerzeichen; solche Texte werden nicht angenommen.",
    "NAV_TEXT_TOO_LONG": "Text ist länger als {max_length} Zeichen.",
    "NAV_TEXT_CONTROL": ("{field}: enthält ein Steuer- oder unsichtbares Formatzeichen ({character}, z. B. "
                         "Zeilenumbruch, Escape, Richtungs- oder Nullbreitenzeichen); solche Texte werden nicht "
                         "angenommen."),
    "NAV_DISTRIBUTIONS_COMPLETE_MISSING": ("Basis «" + _NAV_PR + "» mit Ausschüttungen: Angabe «"
                                           + _NAV_COMPLETE + "» (ja oder nein) fehlt."),
    "NAV_DISTRIBUTIONS_COMPLETE_ON_TR": ("Angabe «" + _NAV_COMPLETE + "» nur bei Basis «" + _NAV_PR + "»."),
    "NAV_DISTRIBUTIONS_COMPLETE_NO_ROWS": ("«" + _NAV_COMPLETE + "» = ja, aber keine Ausschüttung erfasst: Basis «"
                                           + _NAV_TR + "» wählen oder Ausschüttungen erfassen."),
    # Zeile: Reihe
    "NAV_GAP": "Lücke vor dem {date}: {missing} ohne NAV ({frequency}), erster fehlender Termin {first_missing}.",
    "NAV_JUMP_UNEXPLAINED": ("Bewegung von {move} gegenüber dem {previous} liegt über der Plausibilitätsschranke "
                             "für {asset_class} ({limit}) und ist durch keine Ausschüttung erklärt. Wert prüfen "
                             "oder die Bewegung mit Begründung bestätigen."),
    "NAV_JUMP_CONFIRMED": "Bewegung von {move} gegenüber dem {previous} bestätigt: {reason}",
    "NAV_JUMP_EXPLAINED": "Bewegung von {move} gegenüber dem {previous} ist durch die Ausschüttung erklärt.",
    "NAV_JUMP_REASON_UNUSED": ("Begründung für eine grosse Bewegung angegeben, die Bewegung ({move}) liegt aber "
                               "innerhalb der Schranke ({limit}). Begründung entfernen."),
    "NAV_OVERLAP_DIFFERS": ("Für den {date} ist bereits {stored} gespeichert (Abweichung {deviation}). "
                            "Abweichende Werte nur mit Modus «ersetzen» und Vier-Augen-Freigabe."),
    "NAV_OVERLAP_OTHER_SOURCE": ("Der Wert für den {date} stammt aus einer anderen Herkunft ({stored_source}). "
                                 "Werte anderer Herkunft nur mit Modus «ersetzen» und Vier-Augen-Freigabe."),
    "NAV_OVERLAP_SAME": "Für den {date} ist derselbe Wert bereits gespeichert (bleibt unverändert).",
    # Auftrag
    "NAV_IMPORT_INVALID": "Der Auftrag enthält {errors} Fehler; nichts wurde gespeichert.",
    "NAV_BODY_INVALID": "Auftrag unvollständig oder ungültig: {detail}",
    "NAV_SHARE_CLASS_UNKNOWN": "Für diese Kennung ist in Ihrer Verwaltung keine Anteilsklasse erfasst.",
    "NAV_SHARE_CLASS_CATALOG_DUPLICATE": ("Die ISIN ist in Ihrer Verwaltung und im gemeinsamen Katalog erfasst; bitte "
                                          "die interne Produkt-ID Ihrer Anteilsklasse angeben."),
    "NAV_SHARE_CLASS_AMBIGUOUS": ("Die Kennung passt auf mehrere Anteilsklassen in Ihrer Verwaltung; bitte die "
                                  "interne Produkt-ID angeben."),
    "NAV_CURRENCY_MISMATCH": "Währung {currency} entspricht nicht der Währung der Anteilsklasse ({expected}).",
    "NAV_FREQUENCY_MISMATCH": "NAV-Rhythmus {frequency} entspricht nicht dem Rhythmus der Anteilsklasse ({expected}).",
    "NAV_ASSET_CLASS_UNSUPPORTED": "Für die Anlageklasse der Anteilsklasse ({asset_class}) ist keine Plausibilitätsschranke hinterlegt.",
    "NAV_CALENDAR_INVALID": "Bewertungskalender ungültig: {detail}",
    "NAV_SERIES_METADATA_DIFFERS": ("Die gespeicherte Reihe hat andere Angaben ({fields}); Änderungen nur mit Modus "
                                    "«ersetzen» und Vier-Augen-Freigabe."),
    "NAV_ROWS_EMPTY": "Der Auftrag enthält keine Werte.",
    "NAV_TOO_MANY_ROWS": "Der Auftrag enthält mehr als {max_rows} Werte.",
    "NAV_PAYLOAD_TOO_LARGE": "Der Auftrag ist grösser als {max_bytes} Bytes.",
    "NAV_CSV_HEADER": "Kopfzeile der CSV-Datei entspricht nicht der Vorlage ({expected}).",
    "NAV_CSV_ENCODING": "CSV-Datei ist nicht als UTF-8 lesbar.",
    "NAV_CSV_NUL": ("CSV-Datei enthält Nullbytes (z. B. als UTF-16 gespeichert); bitte als UTF-8 speichern."),
    "NAV_CSV_LINE_ENDING": ("CSV-Datei hat Zeilenenden nur mit Wagenrücklauf (CR); bitte mit LF oder CR+LF "
                            "speichern."),
    "NAV_CSV_CELL_TOO_LONG": "CSV-Datei: eine Zelle in Zeile {line} ist länger als {max_length} Zeichen.",
    "NAV_CSV_QUOTING": ("CSV-Datei ab Zeile {line} nicht lesbar: Anführungszeichen oder Trennzeichen fehlerhaft."),
    "NAV_CSV_COLUMNS": "Zeile hat {found} statt {expected} Spalten.",
    "NAV_IDEMPOTENCY_KEY_MISSING": "Kopfzeile Idempotency-Key fehlt (8 bis 128 Zeichen: Buchstaben, Ziffern, - und _).",
    "NAV_IDEMPOTENCY_CONFLICT": "Dieser Idempotency-Key wurde bereits für einen anderen Inhalt verwendet.",
    "NAV_BATCH_UNKNOWN": "Importauftrag unbekannt.",
    "NAV_BATCH_NOT_STAGED": "Über diesen Importauftrag wurde bereits entschieden.",
    "NAV_BATCH_STATE_CHANGED": "Die Reihe hat sich seit dem Einreichen geändert; bitte den Auftrag neu einreichen.",
    "NAV_RATE_LIMITED": "Zu viele Importanfragen in kurzer Zeit; bitte in einer Minute erneut versuchen.",
    "NAV_SERIES_UNKNOWN": "Reihe unbekannt.",
    "NAV_FIRM_ADMIN_ONLY": "NAV-Historien pflegt nur der Firmen-Admin der eigenen Firma.",
    # Hinweise im Pruefbericht
    # Ohne jede Ausschuettung nennt der Hinweis den Grund selbst (auch nach «ja»
    # in einem Probelauf mit Fehlern widerspricht er der Angabe nicht).
    "NAV_NO_TOTAL_RETURN": "Gesamtrendite nicht verfügbar: Basis «" + _NAV_PR + "» ohne erfasste Ausschüttung.",
    "NAV_NO_TOTAL_RETURN_INCOMPLETE": NAV_TOTAL_RETURN_UNAVAILABLE,
    "NAV_UNCHANGED": "Alle Werte sind bereits gespeichert; der Auftrag ändert nichts.",
}
NAV_FREQUENCY_LABELS = {"daily": "täglich", "weekly": "wöchentlich", "monthly": "monatlich",
                        "quarterly": "quartalsweise"}
NAV_GAP_UNITS = {"daily": ("Bewertungstag", "Bewertungstage"), "weekly": ("Woche", "Wochen"),
                 "monthly": ("Monat", "Monate"), "quarterly": ("Quartal", "Quartale")}
NAV_MODE_LABELS = {"create": "neue Reihe", "extend": "verlängern", "replace": "ersetzen",
                   "unchanged": "unverändert"}

# Offen-P2-1 (CIO 31.12.2026) / zielwk2 (CIO 01.01.2027, Punkte 3, 4, 8): EIN
# Zielwert-Text fuer alle Kanaele (App, Reporting-App, Beratungsbericht,
# Anlagestrategie), hoechstens zwei Zeilen: «CHF 180'000 heute · CHF 196'820
# fällig». Beim Zahlungsstrom ist der Zielwert der Jahresbetrag, fällig im Jahr
# der ersten Zahlung («Jahresbetrag CHF 180'000 heute · CHF 196'820 fällig»);
# ein Renditeziel zeigt seine Zielrendite («4.50 % p.a.»).
# Die Betraege formatiert ``core.presentation_rounding.goal_value_formatters``.
GOAL_VALUE_TODAY_LABEL = "heute"
GOAL_VALUE_DUE_LABEL = "fällig"
GOAL_VALUE_ANNUAL_LABEL = "Jahresbetrag"
GOAL_VALUE_SEPARATOR = "·"
GOAL_VALUE_COLUMN_NOTE = (
    "Zielwert: «heute» in heutiger Kaufkraft, «fällig» der Betrag bei Fälligkeit, mit der Teuerung "
    "der Kapitalmarktannahmen fortgeschrieben; beim Zahlungsstrom der Jahresbetrag, fällig im Jahr "
    "der ersten Zahlung."
)


def _span(payment_span: object) -> tuple[int, int] | None:
    if (isinstance(payment_span, (list, tuple)) and len(payment_span) == 2
            and all(isinstance(v, int) and not isinstance(v, bool) for v in payment_span)
            and payment_span[0] <= payment_span[1]):
        return int(payment_span[0]), int(payment_span[1])
    return None


def goal_value_parts(today_text: str | None, due_text: str | None, *, payment_span: object = None,
                     return_text: str | None = None, fallback_text: str | None = None) -> list[str]:
    """Zeilen des Zielwert-Texts (je Zeile ein unbrechbares Wort im PDF, damit
    die Zelle hoechstens zwei Zeilen hat; App und Reporting zeigen sie in einer
    Zeile). Beispiel «CHF 180'000 heute ·», «CHF 196'820 fällig». Zahlungsstrom
    (``payment_span`` = erstes, letztes Zahlungsjahr): «Jahresbetrag CHF
    180'000», «heute · CHF 196'820 fällig». Ohne Betraege die Zielrendite,
    sonst ``fallback_text``; ohne alles leer."""
    sep = GOAL_VALUE_SEPARATOR
    today = f"{today_text} {GOAL_VALUE_TODAY_LABEL}" if today_text else None
    due = f"{due_text} {GOAL_VALUE_DUE_LABEL}" if due_text else None
    if today_text and _span(payment_span):
        tail = f"{GOAL_VALUE_TODAY_LABEL} {sep} {due}" if due else GOAL_VALUE_TODAY_LABEL
        return [f"{GOAL_VALUE_ANNUAL_LABEL} {today_text}", tail]
    if today and due:
        return [f"{today} {sep}", due]
    if today or due:
        return [f"{GOAL_VALUE_ANNUAL_LABEL} {today or due}" if _span(payment_span) else (today or due)]
    if return_text:
        return [f"{return_text} p.a."]
    return [fallback_text] if fallback_text else []


def goal_value_text(parts: list[str] | tuple[str, ...]) -> str:
    """Die Zeilen in einer Zeile; ohne Zeilen «—»."""
    return " ".join(parts) if parts else "—"


def _minor(value: object) -> int | None:
    return int(value) if isinstance(value, int) and not isinstance(value, bool) else None


def entered_amount_parts(amount_rappen: object, value_mode: object, *, amount) -> list[str]:
    """Erfasster Betrag ohne Wertepaar: [«CHF 60'000»], bei realer Erfassung
    [«CHF 60'000», «real»] (PK-10 / H-311 WM-17; «real» darf im PDF umbrechen).
    ``amount``: Betragsformat (``presentation_rounding.goal_value_formatters``)."""
    value = _minor(amount_rappen)
    if not value:
        return []
    return [amount(value), "real"] if str(value_mode or "") == "real" else [amount(value)]


def entered_amount_text(amount_rappen: object, value_mode: object, *, amount) -> str | None:
    """«CHF 60'000» bzw. «CHF 60'000 real»; ohne Betrag None."""
    return " ".join(entered_amount_parts(amount_rappen, value_mode, amount=amount)) or None


def goal_value_display(row: object, *, amount, percent, return_bps: object = None,
                       fallback_text: str | None = None) -> dict:
    """zielwk2 (CIO 3/4/7/8): Zielwert eines Ziels fuer ALLE Kanaele --
    ``target_value_parts`` (Zeilen) und ``target_value_text``.

    ``row``: Zielzeile oder Fehlbetrags-Snapshot mit ``target_today_rappen``,
    ``target_due_rappen`` und ``payment_span_years``; ohne Wertepaar die
    Zielrendite (``return_bps``), sonst der erfasste Betrag.
    ``amount``/``percent``: Formate aus
    ``core.presentation_rounding.goal_value_formatters`` (eine Stelle)."""
    row = row if isinstance(row, dict) else {}

    def _text(value: object) -> str | None:
        value = _minor(value)
        return None if value is None else amount(value)

    bps = _minor(return_bps)
    parts = goal_value_parts(_text(row.get("target_today_rappen")), _text(row.get("target_due_rappen")),
                             payment_span=row.get("payment_span_years"),
                             return_text=percent(bps) if bps is not None else None, fallback_text=fallback_text)
    if not parts:
        parts = entered_amount_parts(row.get("target_amount_rappen"),
                                     row.get("target_value_mode") or row.get("value_mode"), amount=amount)
    return {"target_value_parts": parts, "target_value_text": goal_value_text(parts)}


def goal_date_text(date_text: str | None, payment_span: object = None) -> str:
    """Ziel-Datum: beim Zahlungsstrom erstes bis letztes Zahlungsjahr
    («2033–2042», ein Jahr: «2033»), sonst das Datum des Kanals; ohne «—»."""
    span = _span(payment_span)
    if span:
        return str(span[0]) if span[0] == span[1] else f"{span[0]}–{span[1]}"
    return date_text or "—"


# zielwk2 (CIO 01.01.2027, Punkt 5): EIN Schwellensatz fuer den Zielstatus. Die
# Schwelle je Ziel ist sein Zielniveau ``tau`` aus der Zielkennzahl
# (core.goal_metric_contract); die Legende nennt die Werte der gezeigten Ziele
# je Härtegrad. App, Bericht, Strategie und Reporting lesen sie aus der Payload
# (keine Ampel 70/45 mehr).
_HARDNESS_PLURAL = {"hart": "harte", "primär": "primäre", "primaer": "primäre",
                    "opportunistisch": "opportunistische"}
_HARDNESS_ORDER = ("harte", "primäre", "opportunistische")


def _ppm_percent(ppm: int) -> str:
    whole, rest = divmod(int(ppm), 10_000)
    return f"{whole} %" if rest == 0 else f"{int(ppm) / 10_000:.1f} %"


def goal_status_legend(levels: object, *, near_miss_ppm: int) -> str | None:
    """Legende des Zielstatus aus (Härtegrad, Zielniveau in ppm) der gezeigten
    Ziele; ohne Ziel mit Zielniveau None."""
    groups: dict[int, list[str]] = {}
    for hardness, tau_ppm in levels or []:
        if not isinstance(tau_ppm, int) or isinstance(tau_ppm, bool):
            continue
        word = _HARDNESS_PLURAL.get(str(hardness or "").strip().lower(), "primäre")
        names = groups.setdefault(int(tau_ppm), [])
        if word not in names:
            names.append(word)
    if not groups:
        return None
    levels_text = ", ".join(
        f"{_ppm_percent(tau)} für "
        + " und ".join(sorted(names, key=_HARDNESS_ORDER.index)) + " Ziele"
        for tau, names in sorted(groups.items(), reverse=True)
    )
    return (
        "Status: «erreichbar», wenn die statistische Untergrenze der Erfolgswahrscheinlichkeit das "
        f"Zielniveau erreicht ({levels_text}); «knapp», wenn sie es verfehlt, die "
        f"Erfolgswahrscheinlichkeit aber mindestens {_ppm_percent(near_miss_ppm)} beträgt; "
        "sonst «nicht erreichbar»."
    )


def _tau_ppm(row: dict) -> int | None:
    tau = row.get("tau_ppm")
    if isinstance(tau, int) and not isinstance(tau, bool):
        return tau
    tau = row.get("tau")
    if isinstance(tau, (int, float)) and not isinstance(tau, bool):
        return int(round(float(tau) * 1_000_000))
    return None


def status_legend_for_rows(rows: object, *, near_miss_ppm: int) -> str | None:
    """Statuslegende der gezeigten Ziele: Zielniveau je Härtegrad aus der
    Zielkennzahl jeder Zeile (``tau`` bzw. ``tau_ppm``); ``near_miss_ppm`` =
    ``core.goal_metric_contract.TAU_UNREACHABLE_PPM`` (Grenze «knapp»)."""
    levels = [(row.get("hardness"), _tau_ppm(row)) for row in rows or [] if isinstance(row, dict)]
    return goal_status_legend([lv for lv in levels if lv[1] is not None], near_miss_ppm=near_miss_ppm)

# mcq3 (P3, zielwk2): EINE Etikettenquelle fuer den Zieltyp in Bericht und
# Anlagestrategie (vorher Bericht «Einmalige Ausgabe», Strategie «Cashflow-Ziel»
# aus target_kind). Technischer goal_type -> Kundenwort; der Optimizer-Wert
# target_kind nur als Rueckfall (ohne goal_type), im selben Wortschatz.
GOAL_TYPE_LABELS = {
    "Renditeziel": "Renditeziel",
    "Vermoegensziel": "Vermögensziel",
    "Vermögensziel": "Vermögensziel",
    "Einmalige_Ausgabe": "Einmalige Ausgabe",
    "Wiederkehrende_Ausgabe": "Wiederkehrende Ausgabe",
    "Pensionsausgabe": "Pensionsausgabe",
    "Maximierung": "Maximierung",
    "wealth_at_t": "Vermögensziel",
    "cashflow_in_year": "Einmalige Ausgabe",
    "outflow_stream": "Wiederkehrende Ausgabe",
    "return_rate": "Renditeziel",
    "maximize": "Maximierung",
}


def goal_type_label(goal_type=None, target_kind=None) -> str:
    """Kundenwort des Zieltyps (GOAL_TYPE_LABELS); unbekannt: Schluessel ohne
    Unterstrich, leer: «—»."""
    raw = str(goal_type or target_kind or "").strip()
    if not raw:
        return "—"
    return GOAL_TYPE_LABELS.get(raw, raw.replace("_", " "))
