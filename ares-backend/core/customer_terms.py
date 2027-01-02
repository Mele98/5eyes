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
STRESS_RECOVERY_PRICE_INDEX_NOTE = "Kursindex, ohne Dividenden – Dauer eher länger"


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


def stress_note(currency, catalog_currency, catalog, proxy_names, unavailable_labels=(),
                fx_sources=None) -> str:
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


def stress_recovery_status(scenario) -> str:
    """Status der Erholungsdauer eines Stress-Szenarios (auch fuer aeltere
    Ergebnisse ohne ``recovery_status``)."""
    status = scenario.get("recovery_status")
    if status in (STRESS_RECOVERY_STATUS_NOT_APPLICABLE, STRESS_RECOVERY_STATUS_NOT_RECOVERED,
                  STRESS_RECOVERY_STATUS_RECOVERED):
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
# PK-33b (A1197 F1): Mandatstarif intern freigegeben, Kundennachweis ausstehend.
NOTICE_FEE_SOURCE_MANDATE_RECORDED = (
    "Gebührenannahme: erfasstes Gebührenmodell dieses Mandats (Kundenbestätigung ausstehend), "
    "festgehalten im aktuellen Empfehlungslauf (wie im Kostenausweis)."
)
NOTICE_FEE_SOURCE_STRATEGY_MANDATE_RECORDED = (
    "Gebührenannahme: erfasstes Gebührenmodell dieses Mandats (Kundenbestätigung ausstehend), auf dem "
    "die gespeicherte Kostenbasis dieser Strategie beruht (wie in der Prognose)."
)
FEE_SOURCE_NOTICES = {
    "mandate_recommendation_run": NOTICE_FEE_SOURCE_MANDATE,
    "strategy_cost_basis_mandate_agreement": NOTICE_FEE_SOURCE_STRATEGY_MANDATE,
    "mandate_recommendation_run_recorded": NOTICE_FEE_SOURCE_MANDATE_RECORDED,
    "strategy_cost_basis_mandate_recorded": NOTICE_FEE_SOURCE_STRATEGY_MANDATE_RECORDED,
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
# PK-33b (A1197 F1): Mandatstarif ohne Kundennachweis (= core.fee_agreement).
FEE_ORIGIN_MANDATE_RECORDED = "mandate_recorded"
# Herkunft je ``fee_source`` (services.backtest_data.FEE_SOURCE_*): nur der Lauf
# des Mandats belegt eine Mandatsvereinbarung.
_FEE_SOURCES_FIRM = ("firm_current_policy", "strategy_cost_basis", "recommendation_run_firm_policy")  # fee6d: Lauf mit Policy-Kopie
# Spiegel von core.fee_agreement.FEE_ORIGIN_LEADS / FORECAST_ORIGIN_UNDOCUMENTED /
# with_fee_origin (beide reine Blaetter; Gleichheit per Test
# tests/test_fee6_fee_origin_channels.py).
FEE_ORIGIN_LEADS = {
    FEE_ORIGIN_AGREED_MANDATE: "gemäss Vereinbarung",
    FEE_ORIGIN_FIRM_POLICY: "gemäss Firmenvorgabe",
    FEE_ORIGIN_MANDATE_RECORDED: "gemäss erfasstem Gebührenmodell des Mandats, Kundenbestätigung ausstehend",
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
# PK-33b: dieselben Quellen ohne Kundennachweis (services.backtest_data).
_FEE_SOURCES_MANDATE_RECORDED = ("mandate_recommendation_run_recorded", "strategy_cost_basis_mandate_recorded")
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
        if fee_source in _FEE_SOURCES_MANDATE_RECORDED:
            return FEE_ORIGIN_MANDATE_RECORDED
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
    return origin in (FEE_ORIGIN_AGREED_MANDATE, FEE_ORIGIN_MANDATE_RECORDED, FEE_ORIGIN_FIRM_POLICY,
                      FEE_ORIGIN_UNDOCUMENTED)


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
PROXY_KIND_FUTURE = "future"
PROXY_KIND_SPOT = "spot"
PROXY_KIND_RATE = "rate"
# Aeltere gespeicherte Ergebnisse: Sub-Asset-Reihe ohne belegte Art.
PROXY_KIND_MARKET_SERIES = "market_series"
PROXY_KINDS_NOT_FUND = frozenset({PROXY_KIND_INDEX_TOTAL_RETURN, PROXY_KIND_INDEX_PRICE_RETURN,
                                  PROXY_KIND_FUTURE, PROXY_KIND_SPOT, PROXY_KIND_RATE})
# Bezeichnung der Art hinter dem neutralen Namen, in allen Kanaelen gleich
# (Hauptreihe und Sub-Asset-Benchmark; App, PDF und Reporting lesen diesen Text).
PROXY_KIND_SUFFIX = {
    PROXY_KIND_INDEX_FUND: "(ETF, nach Fondskosten)",
    PROXY_KIND_INDEX_TOTAL_RETURN: "(Index, Gesamtrendite)",
    PROXY_KIND_INDEX_PRICE_RETURN: "(Index, Kursrendite)",
    PROXY_KIND_FUTURE: "(Terminkontrakt)",
    PROXY_KIND_SPOT: "(Kassakurs)",
    PROXY_KIND_RATE: "(Zinssatz, Ertrag modelliert)",
}


def proxy_series_name(proxy: str, kind: str | None) -> str:
    """«Gold (ETF, nach Fondskosten)», «Aktien USA (grosse Unternehmen) (Index,
    Gesamtrendite)»; ohne belegte Art nur der neutrale Name."""
    suffix = PROXY_KIND_SUFFIX.get(kind)
    return f"{proxy} {suffix}" if suffix else str(proxy)
NOTICE_PROXY_METHOD = (
    "Die Ersatzreihen bilden nicht die Anlageklassen des Mandats in {ccy} ab."
)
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
    return lead + " " + NOTICE_PROXY_METHOD.format(ccy=ccy)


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
        why.append("ist eine Börsenschliessung vor dem Jahresende nicht belegt")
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
    """H-334 P2-4: Hinweis in der Administration (Tageskurse), wenn der
    Handelskalender fuer das Folgejahr zu bestaetigen ist; sonst ``None``."""
    if not status or not status.get("confirmation_due"):
        return None
    year = int(status["next_year"])
    if status.get("overdue"):
        return (
            f"Handelskalender {year} nicht bestätigt: Backtests werten {year} als Teiljahr, bis "
            "der Kalender gemäss Jahrespflege-Checkliste bestätigt und ausgeliefert ist."
        )
    return (
        f"Handelskalender {year} bestätigen: vor dem 31.12.{year} gemäss Jahrespflege-"
        f"Checkliste prüfen und ausliefern, sonst gilt {year} in Backtests als Teiljahr."
    )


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
    fee_version_notice: str | None = None,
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
        if fee_version_notice:  # PK-33b (A1197 F4): Fassung rueckwirkend angewendet
            costs += " " + str(fee_version_notice)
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
# Ein Text fuer Totalzeilen und Kennzahl-Kacheln (dort als eigene Zeile unter
# dem Betrag, PK-33f / A1197e P3-3).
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
    # ``ground_text``: nur der Grund -- fuer Tabellen, in deren Zeile «nicht
    # ausweisbar» schon steht (Kostenausweis, A1197e P3-2).
    return {"label": TRANSACTION_NOT_DISCLOSABLE_LABEL, "frequency": "einmalig",
            "basis_label": f"{TURNOVER_NOT_VALUED_TEXT} {ground}".strip(), "ground_text": ground}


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


# PK-33c (A1197b P3-4): die Spalte «Satz» des Kostenausweises ist ein Anteil am
# Vermoegen. Die MWST-Zeile zeigt dort ihren Anteil (Betrag / Anlagebasis); ihr
# Satz auf die Gebuehren steht als eigener Hinweis. Ein MWST-Format: «8.1 %».
COST_VAT_CATEGORY = "Mehrwertsteuer"
VAT_ON_FEES_NOTE = "{rate} auf die Gebühren"


def vat_rate_text(rate_bps: int) -> str:
    """810 -> '8.1 %', 2600 -> '26 %', 775 -> '7.75 %'."""
    whole, rest = divmod(int(rate_bps), 100)
    return (f"{whole}.{rest:02d}".rstrip("0").rstrip(".") if rest else str(whole)) + " %"


def cost_row_rate_bps(item, asset_basis_rappen):
    """Spalte «Satz»: Satz des Postens in bps des Vermoegens; MWST-Zeile:
    Betrag / Anlagebasis, kaufmaennisch auf ganze bps; ohne Basis None («—»)."""
    if not isinstance(item, dict) or item.get("category") != COST_VAT_CATEGORY:
        return item.get("rate_bps") if isinstance(item, dict) else None
    amount, basis = item.get("amount_rappen"), asset_basis_rappen
    if amount is None or isinstance(basis, bool) or not isinstance(basis, int) or basis <= 0:
        return None
    whole, rest = divmod(int(amount) * 10000, basis)
    return whole + (1 if 2 * rest >= basis else 0)


def cost_row_basis_text(item) -> str:
    """Spalte «Berechnungsbasis»; die MWST-Zeile nennt ihren Satz auf die Gebuehren
    -- PK-33d (A1197c P3-8) nur, wenn die Bezeichnung ihn nicht schon nennt
    («Mehrwertsteuer 8.1 % auf Dienstleistungskosten»: nicht doppelt)."""
    base = str(item.get("basis_label") or "—")
    if item.get("category") == COST_VAT_CATEGORY and item.get("rate_bps") is not None:
        rate = vat_rate_text(item["rate_bps"])
        if rate not in str(item.get("label") or ""):
            return f"{base}; {VAT_ON_FEES_NOTE.format(rate=rate)}"
    return base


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
# PK-33 (H-361, 30.12.): Gebührenvereinbarung je Mandat -- Maske, Meldungen,
# Stichtag. Ares erfasst vereinbarte Konditionen als Rechengrundlage; es
# erstellt keinen Vertrag und keine Vorlage. Eine Quelle für Server und Maske
# (``GET /mandate-fee-agreements/terms``); die Maske führt keine eigenen Texte.
# ---------------------------------------------------------------------------
MANDATE_FEE_AGREEMENT_LABELS = {
    "title": "Gebührenvereinbarung des Mandats",
    "intro": ("Hier werden die mit dem Kunden vereinbarten Gebühren als Rechengrundlage erfasst, mit Nachweis. "
              "Ares erstellt keinen Vertrag. Ares stellt keine Rechnung; die erfassten Sätze dienen als Rechengrundlage. Nach der Freigabe durch eine zweite Person rechnen Strategie, "
              "Prognose, Backtest und Kostenausweis mit diesen Konditionen."),
    "versions": "Fassungen",
    "none": "Keine Gebührenvereinbarung erfasst. Ares rechnet mit der Firmenvorgabe.",
    "new": "Neue Fassung erfassen",
    "version": "Fassung",
    "status": "Stand",
    "valid_from": "Gültig ab",
    "valid_until": "Gültig bis (leer = unbefristet)",
    "fees": "Gebühren",
    "fee_kind": "Gebührenart",
    "fee_choice": "Erfassung",
    "rate_percent": "Satz in % p.a.",
    "schedule": "Staffel nach Vermögen",
    "schedule_applies_to": "Staffel gilt für",
    "schedule_mode": "Berechnung der Staffel",
    "tier_up_to": "bis Vermögen (CHF, leer = darüber)",
    "tier_rate": "Satz in % p.a.",
    "add_tier": "Stufe hinzufügen",
    "remove_tier": "Stufe entfernen",
    "minimum_fee": "Mindestgebühr in CHF p.a. (optional)",
    "flat_fee": "Pauschale in CHF p.a. (optional)",
    "vat": "MWST",
    "billing": "Erhebung",
    "evidence": "Nachweis",
    "evidence_kind": "Art des Nachweises",
    "evidence_date": "Datum des Nachweises",
    "evidence_reference": "Ablage-Referenz (Berater)",
    "evidence_document_sha256": "Prüfwert des Dokuments",
    # PK-33c (A1197b P3-3): Pruefwerte nur gekuerzt in einer aufklappbaren Zeile.
    "checksums": "Prüfwerte (SHA-256, gekürzt)",
    # PK-33b (A1197 F1): Kundennachweis = vom Kunden unterzeichnetes Archivdokument.
    "evidence_document": "Vom Kunden unterzeichnetes Dokument im Archiv",
    "evidence_document_none": "keines",
    "evidence_document_option": "{document_type} «{title}», vom Kunden unterzeichnet am {date}",
    "client_evidence": "Kundennachweis",
    "client_evidence_ok": "vom Kunden unterzeichnet am {date}: {document_type} «{title}»",
    # PK-33c (A1197b P3-3): eine Zeile Nachweis; ohne Kundennachweis die Art der
    # Erfassung, «Kundenbestätigung ausstehend» genau einmal je Fassung.
    "client_evidence_missing": "{kind} vom {date} – Kundenbestätigung ausstehend, noch keine Vereinbarung",
    "integrity": "Integritätsprüfung",
    "integrity_failed": "Integritätsprüfung fehlgeschlagen",
    "status_damaged": "gesperrt – beschädigt",
    "status_ended": "freigegeben, gültig bis {date}",
    "tiers": "Staffel",
    "withdraw_reason": "Begründung (Ablehnen oder Zurückziehen)",
    "schedule_notes": "Hinweise zur Staffel",
    "supersedes": "Ersetzt Fassung (bei einer Änderung)",
    "supersedes_none": "keine",
    "content_sha256": "Prüfwert der Fassung",
    "created": "Erfasst",
    "decided": "Entschieden",
    "reason": "Begründung",
    "submit": "Zur Freigabe erfassen",
    "approve": "Freigeben",
    "reject": "Ablehnen",
    "withdraw": "Zurückziehen",
    "cancel": "Abbrechen",
    "saved": "Erfasst. Die Fassung wartet auf die Freigabe durch eine zweite Person.",
    "approved_done": "Freigegeben.",
    "rejected_done": "Abgelehnt.",
    "withdrawn_done": "Zurückgezogen.",
    "active_on": "Am Stichtag {date} gilt Fassung {version}.",
    "active_on_recorded": "Am Stichtag {date} gilt Fassung {version}, intern freigegeben, ohne Kundennachweis.",
    "inactive_integrity": ("Am Stichtag {date}: Integritätsprüfung fehlgeschlagen – eine Fassung dieses Mandats ist "
                           "beschädigt. Strategie, Prognose, Backtest und Kostenausweis sind für dieses Mandat "
                           "gesperrt (kein Rückfall auf die Firmenvorgabe), bis der Datenbestand "
                           "wiederhergestellt ist."),
    "inactive_on": "Am Stichtag {date} gilt keine Gebührenvereinbarung: {reason}. Ares rechnet mit der Firmenvorgabe.",
    # PK-33e (A1197d P3-6): ohne Firmenvorgabe (auch ohne Strategie) keine Behauptung «Firmenvorgabe».
    "inactive_on_no_default": "Am Stichtag {date} gilt keine Gebührenvereinbarung: {reason}.",
    "error": "Fehler",
}
# Anzeigezeilen einer Fassung (services.mandate_fee_agreements.fees_out).
MANDATE_FEE_AGREEMENT_LINES = {
    "rate": "{label}: {rate} % p.a.",
    "not_applicable": "{label}: nicht anwendbar",
    "schedule": "{label}: Staffel nach Vermögen, {mode}",
    "tier": "bis {currency} {up_to}: {rate} % p.a.",
    "tier_rest": "darüber: {rate} % p.a.",
    "minimum": "Mindestgebühr {currency} {amount} p.a.",
    "flat": "Pauschale {currency} {amount} p.a.",
}
MANDATE_FEE_AGREEMENT_CHOICES = {"rate": "Satz p.a.", "schedule": "Staffel nach Vermögen",
                                 "not_applicable": "nicht anwendbar"}
MANDATE_FEE_AGREEMENT_STATUS_LABELS = {
    "pending_approval": "zur Freigabe", "approved": "freigegeben", "rejected": "abgelehnt",
    "withdrawn": "zurückgezogen",
}
MANDATE_FEE_VAT_LABELS = {"plus_vat": "zuzüglich MWST", "no_vat": "ohne MWST (nicht steuerpflichtig)"}
MANDATE_FEE_BILLING_LABELS = {"monthly": "monatlich", "quarterly": "vierteljährlich",
                              "semiannual": "halbjährlich", "annual": "jährlich"}
MANDATE_FEE_EVIDENCE_LABELS = {"signed_agreement": "unterzeichnete Vereinbarung",
                               "meeting_minutes": "Gesprächsprotokoll"}
MANDATE_FEE_SCHEDULE_MODE_LABELS = {
    "marginal": "je Stufe (jeder Teil des Vermögens zum Satz seiner Stufe)",
    "whole": "ganzes Vermögen zum Satz der erreichten Stufe",
}
# Grund, warum am Stichtag keine Vereinbarung gilt (core.fee_agreement.MANDATE_AGREEMENT_*).
MANDATE_FEE_AGREEMENT_REASONS = {
    "none_recorded": "keine freigegebene Gebührenvereinbarung erfasst",
    "not_yet_valid": "die erfasste Gebührenvereinbarung gilt erst ab einem späteren Datum",
    "expired": "die erfasste Gebührenvereinbarung ist abgelaufen",
    "ambiguous": "mehrere Fassungen gelten zugleich",
    "vat_treatment_conflict": "die MWST-Behandlung der Vereinbarung passt nicht zur MWST-Einstellung der Firma",
    "integrity_failed": "Integritätsprüfung fehlgeschlagen (eine Fassung ist beschädigt)",
}
# Notiz der Kostenbasis, wenn eine erfasste Vereinbarung am Stichtag nicht gilt
# (ohne erfasste Vereinbarung: keine Notiz, alles wie vorher).
MANDATE_FEE_AGREEMENT_FALLBACK_NOTE = (
    "Die Gebührenvereinbarung des Mandats gilt am Stichtag {date} nicht ({reason}); "
    "gerechnet ist mit der Firmenvorgabe."
)
MANDATE_FEE_AGREEMENT_MESSAGES = {
    "MFA_BODY_TOO_LARGE": "Die Angaben sind zu umfangreich (höchstens {max_bytes} Bytes).",
    "MFA_BODY_INVALID": "Die Angaben sind kein gültiges JSON-Objekt.",
    "MFA_UNKNOWN_FIELD": "Unbekanntes Feld «{field}».",
    "MFA_REQUIRED": "«{field}» fehlt.",
    "MFA_CHOICE": "«{field}»: ungültige Auswahl.",
    "MFA_DATE": "«{field}»: Datum im Format JJJJ-MM-TT angeben.",
    "MFA_VALIDITY": "«Gültig bis» liegt vor «Gültig ab».",
    "MFA_RATE": ("«{field}»: Satz in Prozent mit höchstens zwei Nachkommastellen angeben "
                 "(0 bis 100, nicht negativ), z. B. 0.80."),
    "MFA_AMOUNT": ("«{field}»: Betrag in CHF mit höchstens zwei Nachkommastellen angeben "
                   "(nicht negativ), z. B. 5000."),
    "MFA_TEXT_CONTROL": "«{field}»: Steuer- oder Richtungszeichen sind nicht zulässig.",
    "MFA_TEXT_LENGTH": "«{field}»: höchstens {max_chars} Zeichen.",
    "MFA_EVIDENCE_FUTURE": "Das Datum des Nachweises liegt in der Zukunft.",
    "MFA_EVIDENCE_DOCUMENT": ("«{field}»: kein vom Kunden unterzeichnetes, nicht gelöschtes Dokument dieses Mandats "
                              "im Archiv (zulässig: Beratungsvertrag)."),
    "MFA_EVIDENCE_SIGNED_DOCUMENT": ("«Unterzeichnete Vereinbarung» nur mit dem vom Kunden unterzeichneten "
                                     "Dokument: unter «{field}» wählen, sonst «Gesprächsprotokoll» erfassen."),
    "MFA_EVIDENCE_MINUTES_DOCUMENT": ("Ein Gesprächsprotokoll belegt keine Zustimmung des Kunden. Ein vom Kunden "
                                      "unterzeichnetes Dokument als «unterzeichnete Vereinbarung» erfassen."),
    # A1197c P3-7: bei mehreren Unterschriften zaehlt die frueheste (core.client_signature_proof).
    "MFA_EVIDENCE_DATE_MISMATCH": ("Das Datum des Nachweises muss dem Datum der ersten Kundenunterschrift "
                                   "entsprechen ({date})."),
    "MFA_BACKDATED": ("«Gültig ab» liegt vor dem Datum des Nachweises ({date}). Eine Fassung gilt frühestens ab dem "
                      "Nachweis."),
    "MFA_DATE_RANGE": "«{field}» muss zwischen dem {earliest} und dem {latest} liegen.",
    "MFA_WITHDRAW_REASON_REQUIRED": "Für das Zurückziehen eine Begründung angeben.",
    "MFA_INTEGRITY_FAILED": ("Integritätsprüfung der Gebührenvereinbarung fehlgeschlagen: eine Fassung dieses Mandats "
                             "ist beschädigt. Die Berechnung ist für dieses Mandat gesperrt, ohne Rückfall auf die "
                             "Firmenvorgabe. Den Datenbestand durch den Firmen-Admin wiederherstellen lassen."),
    "MFA_VAT_TREATMENT": ("Die MWST-Behandlung passt nicht zur MWST-Einstellung der Firma: «{expected}» "
                          "wählen oder die Firmeneinstellung anpassen."),
    "MFA_FEE_MODEL": "Gebühren: {detail}",
    "MFA_INCOMPLETE": "Die Gebühren sind unvollständig: {gaps}",
    "MFA_OVERLAP": ("Die Gültigkeit überschneidet sich mit Fassung {version} ({status}). Eine Änderung als "
                    "neue Fassung erfassen, die diese ersetzt."),
    "MFA_SUPERSEDES": ("Die ersetzte Fassung muss freigegeben, noch nicht ersetzt und vor «Gültig ab» "
                       "dieser Fassung gültig geworden sein."),
    "MFA_PENDING_EXISTS": "Fassung {version} wartet noch auf die Freigabe.",
    "MFA_NOT_PENDING": "Diese Fassung ist nicht mehr zur Freigabe offen (Stand: {status}).",
    "MFA_SAME_PERSON": "Die Freigabe muss eine zweite Person geben (Vier-Augen-Prinzip).",
    "MFA_APPROVER_ROLE": "Freigeben oder ablehnen darf nur der Firmen-Admin.",
    "MFA_WITHDRAW_ROLE": "Zurückziehen kann nur die erfassende Person oder der Firmen-Admin.",
    "MFA_WRITE_ROLE": "Erfassen dürfen nur Beraterinnen, Berater und der Firmen-Admin.",
    "MFA_PLATFORM_ROLE": "Die Plattformrolle hat keinen Zugriff auf Gebührenvereinbarungen von Mandaten.",
    "MFA_REASON_REQUIRED": "Für die Ablehnung eine Begründung angeben.",
    "MFA_NOT_FOUND": "Gebührenvereinbarung nicht gefunden.",
}


def mandate_fee_agreement_message(code: str, **values) -> str:
    """Meldung der Gebührenvereinbarung (eine Quelle für API und Maske)."""
    return MANDATE_FEE_AGREEMENT_MESSAGES[code].format(**values)


def swiss_date(iso_day: str) -> str:
    """ISO-Datum JJJJ-MM-TT als TT.MM.JJJJ (Kundentext, nie ISO)."""
    text = str(iso_day or "")[:10]
    if len(text) == 10 and text[4] == "-" and text[7] == "-":
        return f"{text[8:10]}.{text[5:7]}.{text[0:4]}"
    return text


# PK-33b/d (A1197 F7, A1197c P2-1/P3-2): EIN Verweis auf die Fassung fuer
# Kostenausweis, Backtest und Anlagestrategie (nur wenn der Lauf sie belegt;
# Herkunft wie ``cost_scope_included``). Die Gueltigkeit immer «vom … bis …»,
# sobald ihr Ende feststeht (Ablauf oder freigegebene Nachfolgerin), sonst «ab».
FEE_AGREEMENT_VALIDITY_RANGE = "gültig vom {valid_from} bis {valid_until}"
FEE_AGREEMENT_VALIDITY_OPEN = "gültig ab {valid_from}"
FEE_AGREEMENT_VERSION_REFERENCE = {
    FEE_ORIGIN_AGREED_MANDATE: "Gebühren gemäss Gebührenvereinbarung Fassung {version}, {validity}.",
    FEE_ORIGIN_MANDATE_RECORDED: ("Gebühren gemäss erfasstem Gebührenmodell des Mandats, Fassung {version}, "
                                  "{validity}, Kundenbestätigung ausstehend."),
}
# PK-33d (A1197c P2-1/P2-2): gilt heute nicht mehr die Fassung des Laufs, nennt
# das Kundendokument die Tatsache -- VOR den Zahlen, einmal je Dokument, ohne
# Anweisung an den Berater (Lehre H-355: die steht nur in App und Maske,
# ``FEE_AGREEMENT_ADVISOR_HINT``).
FEE_AGREEMENT_VERSION_USED = {
    FEE_ORIGIN_AGREED_MANDATE: "Berechnet mit Fassung {version} ({validity}).",
    FEE_ORIGIN_MANDATE_RECORDED: "Berechnet mit Fassung {version} ({validity}, Kundenbestätigung ausstehend).",
}
FEE_AGREEMENT_FIRM_DEFAULT_USED = "Berechnet mit der Firmenvorgabe."
FEE_AGREEMENT_NOW_VALID = "Seit {valid_from} gilt Fassung {version}."
# Lauf mit Firmenvorgabe, heute gilt eine Fassung (kein «seit»: die Fassung
# kann nach dem Lauf rueckwirkend freigegeben worden sein).
FEE_AGREEMENT_NOW_VALID_AFTER_DEFAULT = {
    True: "Heute gilt Fassung {version} der Gebührenvereinbarung ({validity}).",
    False: "Heute gilt Fassung {version} des erfassten Gebührenmodells ({validity}, Kundenbestätigung ausstehend).",
}
FEE_AGREEMENT_ENDED = {
    FEE_ORIGIN_AGREED_MANDATE: "Die Gebührenvereinbarung ist am {date} abgelaufen; seither gilt die Firmenvorgabe.",
    FEE_ORIGIN_MANDATE_RECORDED: ("Das erfasste Gebührenmodell ist am {date} abgelaufen; seither gilt die "
                                  "Firmenvorgabe."),
}
# Keine Fassung gilt aus einem anderen Grund (MWST-Behandlung, mehrdeutig).
# PK-33e (A1197d P2-1): im Kundentext nur die Tatsache, nie ein interner
# Konfigurationsgrund (``fee_agreement_customer_reason``).
FEE_AGREEMENT_NOT_APPLICABLE = "Heute gilt keine Fassung ({reason}); es gilt die Firmenvorgabe."
# Fail-closed (A1197c P2-2, A1197d P1-1): keine Fassung gilt bzw. die Berechnung
# beruht auf der Firmenvorgabe, und die Firmenvorgabe fehlt -- kein neuer Lauf,
# kein Ausweis, kein Backtest (409 mit diesem Grund). Die einzige Anweisung:
# die Firmenvorgabe erfassen (eine Neuberechnung hilft ohne sie nicht).
FEE_AGREEMENT_NO_DEFAULT_TAIL = " Ohne geltende Gebühren weist Ares keine Kosten aus: Firmenvorgabe erfassen."
FEE_AGREEMENT_NO_DEFAULT = {
    "expired": ("Die Gebührenvereinbarung des Mandats ist am {date} abgelaufen, und für die Gebühren ist keine "
                "Firmenvorgabe erfasst."),
    "none": ("Am Stichtag gilt keine Fassung der Gebührenvereinbarung des Mandats, und für die Gebühren ist keine "
             "Firmenvorgabe erfasst."),
    "run": "Die Berechnung beruht auf der Firmenvorgabe, für die Gebühren ist aber keine Firmenvorgabe erfasst.",
}
FEE_AGREEMENT_NO_DEFAULT_REASON_CODE = "MFA_ENDED_NO_DEFAULT"
# Bezeichnung vor einem Verweis, der sie nicht schon nennt («Berechnet mit
# Fassung 2 …»: Fassung wovon?) -- je Herkunft (ein erfasstes Modell ist keine
# Vereinbarung).
FEE_AGREEMENT_REFERENCE_LABEL = {FEE_ORIGIN_AGREED_MANDATE: "Gebührenvereinbarung:",
                                 FEE_ORIGIN_MANDATE_RECORDED: "Gebührenmodell des Mandats:"}
# Nur App und Maske (Berateransicht), nie im Kundendokument.
FEE_AGREEMENT_ADVISOR_HINT = "Für die heute geltenden Gebühren die Strategie neu berechnen."
# PK-33b (A1197 F4): der Backtest wendet EINE Fassung rueckwirkend auf alle
# Jahre an (wie die Strategiegewichte, NOTICE_METHOD_LIMITS) -- gesagt wird es.
# PK-33d: die Fassung selbst steht im Verweis bei der Kostenannahme.
NOTICE_FEE_VERSION_APPLIED = {
    FEE_ORIGIN_AGREED_MANDATE: ("Gebühren: Die Gebührenvereinbarung (Fassung {version}) ist für den ganzen "
                                "Zeitraum angewendet, auch für Jahre vor ihrer Gültigkeit."),
    FEE_ORIGIN_MANDATE_RECORDED: ("Gebühren: Das erfasste Gebührenmodell des Mandats (Fassung {version}, "
                                  "Kundenbestätigung ausstehend) ist für den ganzen Zeitraum angewendet, auch für "
                                  "Jahre vor seiner Gültigkeit."),
}


# PK-33b (A1197 F7): die freien Eingabefelder der App («Depot 0 %», «Beratung
# 0 %») sind eine ANNAHME; leer bzw. 0 heisst «keine Annahme» -- abgezogen ist
# dann die Gebuehr der Kostenbasis. Der Satz steht neben den Feldern.
BACKTEST_FEE_INPUT_HINT = "Eingabe 0 %: keine freie Annahme – abgezogen ist die {fee} (siehe Kostenhinweis)."


def backtest_fee_input_hint(origin: str | None) -> str:
    """Satz neben den freien Kostenfeldern, wenn die Kostenbasis abgezogen ist."""
    return BACKTEST_FEE_INPUT_HINT.format(fee=with_fee_origin("Gebühr", origin))


def iso_day_before(iso_day: str) -> str:
    """Vortag eines ISO-Datums (Kalender exakt, ohne Bibliothek)."""
    year, month, day = int(iso_day[:4]), int(iso_day[5:7]), int(iso_day[8:10])
    if day > 1:
        return f"{year:04d}-{month:02d}-{day - 1:02d}"
    month, year = (12, year - 1) if month == 1 else (month - 1, year)
    leap = year % 4 == 0 and (year % 100 != 0 or year % 400 == 0)
    last = (31, 29 if leap else 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31)[month - 1]
    return f"{year:04d}-{month:02d}-{last:02d}"


def fee_agreement_record_end(record, records) -> str | None:
    """Letzter gueltiger Tag einer Fassung: Tag vor der freigegebenen
    Nachfolgerin bzw. «gültig bis» (der fruehere), sonst None (offen)."""
    successor = next((r for r in records or () if str(r.get("supersedes_id") or "") == str(record["id"])
                      and r.get("status") == "approved"), None)
    ends = [str(e) for e in (iso_day_before(str(successor["valid_from"])) if successor else None,
                             record.get("valid_until")) if e]
    return min(ends) if ends else None


def fee_agreement_validity(record, records) -> str:
    """«gültig vom TT.MM.JJJJ bis TT.MM.JJJJ» bzw. «gültig ab TT.MM.JJJJ»."""
    end = fee_agreement_record_end(record, records)
    if end:
        return FEE_AGREEMENT_VALIDITY_RANGE.format(valid_from=swiss_date(record["valid_from"]),
                                                   valid_until=swiss_date(end))
    return FEE_AGREEMENT_VALIDITY_OPEN.format(valid_from=swiss_date(record["valid_from"]))


def fee_agreement_version_reference(origin: str | None, record, *, records=None, drift=None) -> str:
    """EIN Verweis auf die Fassung (Kostenausweis, Backtest, Anlagestrategie).

    Ohne Abweichung (``drift`` None): «Gebühren gemäss Gebührenvereinbarung
    Fassung n, gültig vom … bis ….» nur fuer eine belegte Mandatsherkunft mit
    Datensatz, sonst leer. Mit Abweichung (``core.fee_agreement.
    fee_agreement_drift_state``, Code ``changed``/``ended``): die verwendete
    Fassung bzw. Firmenvorgabe und was heute gilt -- als Tatsache, ohne
    Anweisung."""
    if not drift:
        template = FEE_AGREEMENT_VERSION_REFERENCE.get(str(origin or ""))
        if not template or not record:
            return ""
        return template.format(version=int(record["version"]), validity=fee_agreement_validity(record, records))
    used = FEE_AGREEMENT_VERSION_USED.get(str(origin or "")) if record else None
    parts = [used.format(version=int(record["version"]), validity=fee_agreement_validity(record, records))
             if used else FEE_AGREEMENT_FIRM_DEFAULT_USED]
    current = drift.get("current")
    if current is not None:
        if used:
            parts.append(FEE_AGREEMENT_NOW_VALID.format(valid_from=swiss_date(current["valid_from"]),
                                                        version=int(current["version"])))
        else:
            parts.append(FEE_AGREEMENT_NOW_VALID_AFTER_DEFAULT[bool(current.get("client_evidence_ok"))].format(
                version=int(current["version"]), validity=fee_agreement_validity(current, records)))
    elif drift.get("reason") == "expired" and drift.get("ended_on"):
        key = str(origin) if str(origin or "") in FEE_AGREEMENT_ENDED else FEE_ORIGIN_AGREED_MANDATE
        parts.append(FEE_AGREEMENT_ENDED[key].format(date=swiss_date(drift["ended_on"])))
    else:
        reason = fee_agreement_customer_reason(drift.get("reason"))
        parts.append(FEE_AGREEMENT_NOT_APPLICABLE.format(reason=reason).replace(" ()", ""))
    text = " ".join(parts)
    label = FEE_AGREEMENT_REFERENCE_LABEL.get(str(origin or "")) if used else None
    return f"{label} {text}" if label else text


def fee_agreement_no_default_fact(block) -> str:
    """Tatsache ohne Anweisung (A1197c P2-2, A1197d P1-1): keine Firmenvorgabe --
    abgelaufen am ``ended_on``, sonst keine Fassung am Stichtag bzw.
    (``version_today``) die Berechnung beruht auf der fehlenden Firmenvorgabe
    (``block`` aus ``core.fee_agreement.fee_agreement_default_block``)."""
    block = block or {}
    if block.get("ended_on"):
        return FEE_AGREEMENT_NO_DEFAULT["expired"].format(date=swiss_date(block["ended_on"]))
    return FEE_AGREEMENT_NO_DEFAULT["run" if block.get("version_today") else "none"]


def fee_agreement_no_default_message(block) -> str:
    """409-Grund fuer App und Maske: die Tatsache und die einzige Anweisung."""
    return fee_agreement_no_default_fact(block) + FEE_AGREEMENT_NO_DEFAULT_TAIL


def fee_agreement_no_default_detail(block) -> dict:
    """``detail`` der 409-Antwort (eine Quelle fuer alle Kanaele)."""
    return {"reason_code": FEE_AGREEMENT_NO_DEFAULT_REASON_CODE, "message": fee_agreement_no_default_message(block)}


# PK-33e (A1197d P2-2, Lehre H-355): Kundendokumente drucken nie eine Anweisung
# an den Berater. EIN Filter fuer alle Kunden-PDFs (Kostenausweis, Backtest,
# Beratungsbericht): er entfernt ganze Anweisungssaetze («Bitte …», «… neu
# berechnen», «… erfassen/prüfen/anlegen») und Anweisungsteile nach «;», «:»,
# «–» bzw. «--». Ein Datum (TT.MM.JJJJ) beendet nie einen Satz oder Teilsatz.
# Reine Zeichenkettenregel (Blatt ohne ``re``).
_INSTRUCTION_WORDS = (("neu", "berechnen"), ("erfassen",), ("prüfen",), ("anlegen",))
# Imperativ-Infinitiv am Satzende («… informieren.», «… nachholen.»): Anweisung.
# PK-33f (A1197e P2-5): auch «aufklären», «einholen», «ergänzen», «erheben».
_INSTRUCTION_ENDINGS = frozenset({"informieren", "dokumentieren", "prüfen", "erfassen", "nachholen",
                                  "aufklären", "einholen", "ergänzen", "erheben", "aktualisieren"})
# Steht ein finites Verb (Hilfs-/Modalverb, Kopula) oder ein Subjektpronomen im
# Satz, ist der Infinitiv Teil einer Aussage («Wir werden Sie laufend
# informieren.», «…, das wir für Sie anlegen.»), keine Anweisung -- ausser in
# der Form «ist zu prüfen».
_FINITE_AUXILIARIES = frozenset({
    "wird", "werden", "wurde", "wurden", "werde", "kann", "können", "konnte", "muss", "müssen",
    "musste", "soll", "sollen", "sollte", "sollten", "darf", "dürfen", "will", "wollen", "möchten",
    "ist", "sind", "war", "waren", "hat", "haben", "bleibt", "bleiben", "gilt", "gelten", "liegt", "liegen",
    "wir", "ich", "es", "er",
})
# Interner Freigabezustand (z. B. «… ist die Freigabe der Empfehlung blockiert.»).
_INTERNAL_STATE_WORDS = (("freigabe", "blockiert"),)
_CLAUSE_STOPS = ".;:"
_WORD_EDGE = "«»()[]\"',;:.!?–-"


def _is_date_dot(text, i):
    """Punkt in einem Datum (Ziffer davor und danach): beendet nichts."""
    return text[i] == "." and 0 < i < len(text) - 1 and text[i - 1].isdigit() and text[i + 1].isdigit()


def _has_instruction(text):
    words = [w.strip(_WORD_EDGE).lower() for w in text.split()]
    return any(tuple(words[i:i + len(p)]) == p for p in _INSTRUCTION_WORDS for i in range(len(words)))


def _sentences(flat):
    """Saetze: Satzzeichen, Leerzeichen, dann Grossbuchstabe, «, ( -- ein Datum trennt nie."""
    out, start = [], 0
    for i, ch in enumerate(flat):
        if ch in ".!?" and i + 2 < len(flat) and flat[i + 1] == " " \
                and (flat[i + 2].isupper() or flat[i + 2] in "«("):
            out.append(flat[start:i + 1])
            start = i + 2
    out.append(flat[start:])
    return out


def _without_instruction_clause(sentence):
    """Teilsatz nach «;», «:», « –», « -», « --» mit Anweisungswort bis zum naechsten
    Satz- bzw. Teilsatzzeichen (ausser dem Punkt eines Datums) entfernen."""
    i = 0
    while i < len(sentence):
        ch = sentence[i]
        sep = None
        if ch in ";:" and sentence[i + 1:i + 2] == " ":
            sep = i
            body = i + 2
        elif ch == " " and sentence[i + 1:i + 2] in ("–", "-"):
            j = i + 1
            while j < len(sentence) and sentence[j] in "–-" and j - i <= 2:
                j += 1
            if sentence[j:j + 1] == " ":
                sep, body = i, j + 1
        if sep is None:
            i += 1
            continue
        end = body
        while end < len(sentence) and not (sentence[end] in _CLAUSE_STOPS and not _is_date_dot(sentence, end)):
            end += 1
        if _has_instruction(sentence[body:end]):
            sentence = sentence[:sep].rstrip() + sentence[end:]
            i = sep
        else:
            i = body
    return sentence


def _is_instruction_sentence(sentence):
    """Anweisung: «Bitte …», «… neu berechnen», ein interner Freigabezustand oder
    ein Infinitiv am Satz- bzw. Gliedende («Aufklärung einholen und …») bzw. ein
    Anweisungsverb -- ausser ein finites Hilfs-/Modalverb macht daraus eine
    Aussage («Ihr Berater wird die Angaben prüfen.»)."""
    words = [w.strip(_WORD_EDGE).lower() for w in sentence.split()]
    if not words:
        return False
    if words[0] == "bitte" or any(tuple(words[i:i + 2]) == ("neu", "berechnen") for i in range(len(words))):
        return True
    if any(all(part in words for part in group) for group in _INTERNAL_STATE_WORDS):
        return True
    instruction_verbs = _INSTRUCTION_ENDINGS | {p[0] for p in _INSTRUCTION_WORDS if len(p) == 1}
    if any(words[i] == "zu" and words[i + 1] in instruction_verbs for i in range(len(words) - 1)):
        return True
    if any(w in _FINITE_AUXILIARIES for w in words):
        return False
    part_ends = [words[i - 1] for i, w in enumerate(words) if w == "und" and i > 0] + [words[-1]]
    return _has_instruction(sentence) or any(w in _INSTRUCTION_ENDINGS for w in part_ends)


def customer_gate_text(text):
    """Text ohne Anweisung an den Berater (Kundendokumente); leer -> None."""
    if text is None:
        return None
    flat = " ".join(str(text).split())
    kept = []
    for sentence in _sentences(flat):
        sentence = _without_instruction_clause(sentence).strip()
        if sentence and not _is_instruction_sentence(sentence):
            kept.append(sentence if sentence[-1] in ".!?" else sentence + ".")
    return " ".join(kept) or None


def conflict_customer_line(title, body_client) -> str:
    """PK-33f (A1197e P2-5): dokumentierter Zielkonflikt im Kundendokument
    (Beratungsprotokoll) -- «Titel. Kundentext.» aus ``body_client``; der
    Beratertext (``body_advisor``) erscheint nie. Der Filter bleibt Sicherung."""
    head = " ".join(str(title or "").split()).rstrip(".") or "Zielkonflikt"
    body = customer_gate_text(body_client)
    return f"{head}. {body}" if body else f"{head}."


# PK-33e (A1197d Nachtrag): Kenntnisluecke im Kundendokument (Protokoll) als
# Tatsache; die Handlung «Kunde über … informieren und dokumentieren» bleibt in
# App und Maske. PK-33f (A1197e P2-4): kasusneutral (keine Praeposition vor dem
# Label), Anlageklasse mit Kundenbezeichnung (``STRESS_BUCKET_LABELS``), die
# Fragebogenzeile bzw. Unterklasse als Zusatz; das Gewicht kommt fertig
# apportioniert (core/presentation_rounding, Regel 8).
KNOWLEDGE_GAP_CUSTOMER_LINE = ("Anlageklasse {label} ({weight} der Strategie): keine Kenntnisse erfasst. "
                               "Vor einer Anlage ist eine Aufklärung erforderlich.")


KNOWLEDGE_GAP_OTHER_CLASS_LABEL = "Weitere Anlagen"


def _is_raw_key(text) -> bool:
    """«alternatives», «real_estate»: ASCII-Kleinbuchstaben ohne Leerzeichen."""
    return bool(text) and text.isascii() and text == text.lower() and " " not in text


def knowledge_gap_label(asset_class_key, detail=None) -> str:
    """Kundenbezeichnung «Alternative Anlagen – Edelmetalle»: Anlageklasse aus
    ``STRESS_BUCKET_LABELS``, Zusatz (Fragebogenzeile/Unterklasse) nur, wenn er
    sich unterscheidet und kein Schluessel ist. Nie ein Rohschluessel."""
    key = " ".join(str(asset_class_key or "").split())
    klass = STRESS_BUCKET_LABELS.get(key) or (
        KNOWLEDGE_GAP_OTHER_CLASS_LABEL if not key or _is_raw_key(key) else customer_term(key))
    extra = customer_term(" ".join(str(detail or "").split()))
    if _is_raw_key(extra):
        extra = ""
    if not extra or extra.lower() in STRESS_BUCKET_LABELS or extra in STRESS_BUCKET_LABELS.values() \
            or extra == klass:
        return klass
    return f"{klass} – {extra}"


def knowledge_gap_customer_line(label, weight_text) -> str:
    """Kundensatz einer Kenntnisluecke; ``weight_text`` ist die fertige Anzeige (z. B. «10.7 %»)."""
    return KNOWLEDGE_GAP_CUSTOMER_LINE.format(label=label, weight=weight_text)


# PK-33e (A1197d P2-2): Handlungsempfehlung im Kunden-PDF, wenn die Beurteilung
# auf eine Neuberechnung wartet (die Anweisung steht nur in der App).
ADVISORY_PENDING_RECOMPUTE_TEXT = "Die Beurteilung folgt nach der Neuberechnung der Strategie."


def fee_agreement_customer_reason(reason) -> str:
    """Grund «keine Fassung gilt» fuer Kundentexte: die Tatsache ohne internen
    Konfigurationsgrund (MWST-Einstellung der Firma steht nur in der Maske)."""
    if str(reason or "") == "vat_treatment_conflict":
        return ""
    return MANDATE_FEE_AGREEMENT_REASONS.get(str(reason or ""), "")


def fee_version_applied_notice(origin: str | None, version) -> str:
    """Satz zum rueckwirkenden Gebuehrenansatz im Backtest (A1197 F4); die
    Gueltigkeit steht im Verweis (``fee_agreement_version_reference``)."""
    template = NOTICE_FEE_VERSION_APPLIED.get(str(origin or ""))
    if not template or version is None:
        return ""
    return template.format(version=int(version))


def mandate_fee_agreement_fallback_note(reason: str, iso_day: str) -> str:
    """Notiz, wenn eine erfasste Vereinbarung am Stichtag nicht gilt; sonst leer
    (keine erfasste Vereinbarung oder eine geltende)."""
    if reason in (None, "", "active", "none_recorded", "integrity_failed") \
            or reason not in MANDATE_FEE_AGREEMENT_REASONS:
        return ""
    return MANDATE_FEE_AGREEMENT_FALLBACK_NOTE.format(date=swiss_date(iso_day),
                                                      reason=fee_agreement_customer_reason(reason)).replace(" ()", "")
