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
        "scenario_notes": scenario_notes,
        "price_index": f"{_join_de(price)}: {STRESS_RECOVERY_PRICE_INDEX_NOTE}" if price else None,
    }


def stress_source_note(catalog, proxy_names) -> str:
    """Hinweis zur Datengrundlage der Stress-Szenarien (H-317)."""
    parts = _stress_source_parts(catalog, proxy_names)
    text = f"Datengrundlage: {parts['proxies']}."
    if parts["secondary"]:
        text += f" {parts['secondary']}."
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
NOTICE_NET_AGREEMENT = (
    "Wertentwicklung nach Gebühren gemäss Vereinbarung ({fee}); "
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
NOTICE_FEE_SOURCE_FIRM = (
    "Gebührenannahme: aktuelle Gebührenvereinbarung der Firma, nicht mandatsspezifisch "
    "(für dieses Mandat liegt kein Empfehlungslauf zur aktuellen Strategie vor)."
)
# H-318a F-1: Soll-Allokation ohne Lauf -- ihre gespeicherte Kostenbasis.
NOTICE_FEE_SOURCE_STRATEGY = (
    "Gebührenannahme: Gebührenvereinbarung bei der Berechnung dieser Strategie, nicht "
    "mandatsspezifisch (für dieses Mandat liegt kein Empfehlungslauf zur aktuellen Strategie vor)."
)
FEE_SOURCE_NOTICES = {
    "mandate_recommendation_run": NOTICE_FEE_SOURCE_MANDATE,
    "firm_current_policy": NOTICE_FEE_SOURCE_FIRM,
    "strategy_cost_basis": NOTICE_FEE_SOURCE_STRATEGY,
}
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
    """``data_source_series`` -> ``funds`` (alle gezeigten Reihen sind
    Indexfonds-Proxys), ``mixed``, ``index`` oder ``None`` (nicht belegt)."""
    if not series:
        return None
    proxies = [bool(item[1]) for item in series if len(item) > 1]
    if not proxies:
        return None
    if all(proxies):
        return FUND_BASIS_FUNDS
    return FUND_BASIS_MIXED if any(proxies) else FUND_BASIS_INDEX


def strategy_basis_short(fee_bps, fee_basis, fee_source=None) -> str:
    """Kostenbasis der SOLL-Reihe fuer Spaltenkopf und Legende (C305-01: nach
    Herkunft, nicht nach Satz) -- PDF, App und API gleich."""
    if is_agreed_origin(fee_origin(fee_basis, fee_source)):
        return "nach Gebühren gemäss Vereinbarung"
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
    "MODEL_ACCRUAL": "modellierter Zinsertrag aus einer Zinssatzreihe",
    "gemischt": "gemischte Renditebasis (Gesamt- und Kursrenditen)",
}
RETURN_BASIS_UNKNOWN_TEXT = "Renditebasis unbekannt (Dividenden und Erträge nicht belegt)"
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
COST_BASIS_NET = "net"
COST_BASIS_ASSUMED = "assumed"
COST_BASIS_GROSS = "gross"
_FEE_SOURCE_MANDATE_RUN = "mandate_recommendation_run"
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


def fee_origin(fee_basis: str | None, fee_source: str | None = None) -> str:
    """Herkunft der Strategie-Kosten. Ohne Quellangabe (aeltere Ergebnisse)
    gilt eine Vereinbarung ehrlich als «nicht mandatsspezifisch»."""
    if fee_basis == FEE_BASIS_AGREEMENT:
        return FEE_ORIGIN_AGREED_MANDATE if fee_source == _FEE_SOURCE_MANDATE_RUN else FEE_ORIGIN_FIRM_POLICY
    if fee_basis == FEE_BASIS_USER_INPUT:
        return FEE_ORIGIN_ASSUMED
    return FEE_ORIGIN_NONE


def benchmark_fee_origin(benchmark_fee_bps: object) -> str:
    """Vergleichsseite: freie Eingabe oder keine Kosten -- nie vereinbart."""
    return FEE_ORIGIN_ASSUMED if int(benchmark_fee_bps or 0) > 0 else FEE_ORIGIN_NONE


def cost_basis_for_origin(origin: str | None) -> str:
    """Alt-Feld ``cost_basis``: «net» nur mit Vereinbarung."""
    if origin in (FEE_ORIGIN_AGREED_MANDATE, FEE_ORIGIN_FIRM_POLICY):
        return COST_BASIS_NET
    if origin == FEE_ORIGIN_ASSUMED:
        return COST_BASIS_ASSUMED
    return COST_BASIS_GROSS


def is_agreed_origin(origin: str | None) -> bool:
    return origin in (FEE_ORIGIN_AGREED_MANDATE, FEE_ORIGIN_FIRM_POLICY)


# C305-01: vereinbarter Nullsatz -- netto, ohne Kostenvergleich (netto = brutto).
NOTICE_NET_AGREEMENT_ZERO = (
    "Wertentwicklung nach Gebühren gemäss Vereinbarung (0.00 % p.a.); vereinbart ist "
    "kein jährlicher Satz, die Wertentwicklung netto entspricht der vor Gebühren."
)

NOTICE_KEYS = ("simulated", "past_performance", "costs", "currency", "return_basis",
               "data_source", "resolution", "drawdown_basis", "method_limits")

# H-306 (CIO-Punkt): Herkunft je Renditereihe -- neutraler Proxy-Name,
# Ursprungswaehrung, Umrechnung; die Proxies bilden nicht die Anlageklassen
# des Mandats in der Referenzwaehrung ab.
NOTICE_DATA_SOURCE_NOT_RECORDED = "Datenquellen der Renditereihen nicht hinterlegt."
# H-318a F-2: Art der Ersatzreihe (services.market_data.return_provenance.
# proxy_series_kind). Die Standardreihen der Hauptanlageklassen sind Kurse
# boersengehandelter Indexfonds: deren Fondskosten sind im Kurs schon
# enthalten -- das sagt der Text, statt «Indizes» zu behaupten.
PROXY_KIND_INDEX_FUND = "index_fund"
PROXY_KIND_MARKET_SERIES = "market_series"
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
        origin = f"Ersatzreihe {proxy}" if proxy else "erfasste Renditereihe"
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
    "Teiljahre: {parts}. Für diese Jahre liegen nicht alle Kurstage vor; ihre Rendite gilt nur "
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


def partial_years_notice(partial_years: list | tuple | None) -> str | None:
    """``[{"year", "from_date", "to_date"}]`` -> Hinweis, sonst ``None``."""
    if not partial_years:
        return None
    parts = ", ".join(_partial_year_text(p) for p in partial_years)
    return NOTICE_PARTIAL_YEARS.format(parts=parts)


def _partial_year_text(part) -> str:
    """«2015 (ab 09.01.2015)», «2024 (bis 19.12.2024)» oder beides. Basis im
    Vorjahr = das Jahr beginnt vollstaendig; letzter Kurstag ab 28.12. = das
    Jahr endet vollstaendig (Regel services.backtest_strategy)."""
    year = int(part["year"])
    start, end = str(part.get("from_date") or ""), str(part.get("to_date") or "")
    starts_full = start[:4].isdigit() and int(start[:4]) < year or start[5:] == "01-01"
    ends_full = end[5:] >= "12-28"
    if starts_full:
        return f"{year} (bis {ch_date(end)})"
    if ends_full:
        return f"{year} (ab {ch_date(start)})"
    return f"{year} ({ch_date(start)}–{ch_date(end)})"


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
    fee_bps: int | None = None,
    fee_vat_status: str | None = None,
    fee_vat_rate_bps: int | None = None,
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
    if is_agreed_origin(fee_origin(fee_basis, fee_source)):
        fee_text = f"{fee_label} p.a." if fee_label else None
        if fee_label and fee_bps is not None:
            # MWST wie Prognose/Kostenausweis (Satz x (1 + MWST)), gleiche Form.
            fee_text = agreed_fee_label(int(fee_bps), fee_vat_status, fee_vat_rate_bps)
        if fee_text and fee_schedule:
            fee_text = NOTICE_FEE_SCHEDULE_RATE_PREFIX + fee_text
        costs = NOTICE_NET_AGREEMENT.format(fee=fee_text) if fee_text else NOTICE_NET_AGREEMENT_ZERO
        if fee_text and fee_vat_status in FEE_VAT_NOTES:
            costs += " " + FEE_VAT_NOTES[fee_vat_status]
        if fee_components:
            costs += " " + NOTICE_AGREEMENT_COMPONENTS.format(
                components=", ".join(f"{label} {fee}" for label, fee in fee_components)).replace(
                NOTICE_TER_NOT_DEDUCTED, product_cost_sentence(fund))
        elif fund in (FUND_BASIS_FUNDS, FUND_BASIS_MIXED):
            costs += " " + product_cost_sentence(fund)
        # H-306 Rest 6: Herkunft der Vereinbarung; ohne Angabe (aeltere
        # Ergebnisse) ehrlich «nicht mandatsspezifisch».
        costs += " " + FEE_SOURCE_NOTICES.get(str(fee_source or ""), NOTICE_FEE_SOURCE_FIRM)
    else:
        costs = NOTICE_ASSUMED_COSTS.format(fee=fee_label) if fee_label else NOTICE_GROSS
        if fund in (FUND_BASIS_FUNDS, FUND_BASIS_MIXED):
            costs += " " + product_cost_sentence(fund)
    if benchmark_present:
        costs += " " + (NOTICE_BENCHMARK_ASSUMED.format(fee=benchmark_fee_label) if benchmark_fee_label
                        else NOTICE_BENCHMARK_FUNDS if fund == FUND_BASIS_FUNDS else NOTICE_BENCHMARK_GROSS)
    if fee_schedule and fee_label and is_agreed_origin(fee_origin(fee_basis, fee_source)):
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
    return [
        {"key": "simulated", "text": NOTICE_SIMULATED},
        {"key": "past_performance", "text": NOTICE_PAST_PERFORMANCE},
        {"key": "costs", "text": costs},
        {"key": "currency", "text": currency_text},
        {"key": "return_basis", "text": return_basis_notice(return_basis_series)},
        {"key": "data_source", "text": data_source_notice(data_source_series, ccy)},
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
# {ig}/{hy}/{nr}/{ne}: Prozentwerte samt Zeichen («75.0 %»).
CREDIT_QUALITY_TEXT = (
    "Bonität der Obligationen (gemäss erfasstem Rating): {ig} Investment Grade, {hy} High "
    "Yield, {nr} ohne Rating, für {ne} ist kein Rating erfasst."
)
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
    "Gebührenstaffel vereinbart, aber die Kostenbasis der Strategie bildet sie nicht ab "
    "(Strategie vor der Staffel berechnet oder Vereinbarung seither geändert): Backtest vor "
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
    "Die Gebührenstaffel ist in {schedule} vereinbart, die Referenzwährung dieses Mandats ist "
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
    "Gebührenstaffel in {schedule} vereinbart, Referenzwährung des Mandats {mandate}; nicht umgerechnet"
)
COST_DISCLOSURE_FEE_SCHEDULE_CURRENCY_TEXT = (
    FEE_SCHEDULE_CURRENCY_MISMATCH_TEXT + " Der Kostenausweis wird nicht mit einer angenommenen "
    "Gebühr berechnet – Gebührenstaffel in der Referenzwährung des Mandats vereinbaren."
)
BACKTEST_FEE_SCHEDULE_INDEX_TEXT = (
    "Gebührenstaffel vereinbart, aber ohne Startbetrag (indexierte Darstellung) nicht anwendbar: "
    "Backtest vor Gebühren."
)
