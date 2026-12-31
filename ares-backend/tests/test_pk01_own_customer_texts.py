"""PK-01 (H-323 M2): Waechter gegen uebernommene Kundentexte.

Mehrere Bloecke des Anlagestrategie-PDFs (Deckblattzeile, Investitionsansatz,
Anlageuniversum, Zusammenfassung, Glossar, rechtliche Hinweise, Produktseite)
stimmten fast woertlich mit dem Kundenbericht der Referenzvorlage LB-A
ueberein. Sie sind jetzt eigenstaendig geschrieben
(services/pdf/components/static_texts.py, produkte.py).

Verfahren
---------
``tests/fixtures/pk01_reference_ngram_sha256.json`` enthaelt nur SHA-256-Hashes
aller 7-Wort-Folgen der Prosa-Passagen von LB-A (19 Seiten, Scan), kein
Klartext und keinen Firmennamen. Normalisierung: Quelltext-Escapes
(``\\uXXXX``, ``\\xXX``, ``\\u{...}``, ``\\n``/``\\t``) und HTML-Entities
dekodieren, Tags, weiche Trennzeichen und Zero-Width-Zeichen entfernen, dann
NFKC, casefold, ä/ö/ü/ß -> ae/oe/ue/ss, Woerter = ``[a-z0-9]+``, mit einem
Leerzeichen verbunden. Damit treffen auch ASCII-Umschrift, Escapes in JS/HTML,
andere Gross-/Kleinschreibung, Zeilenumbrueche, Satzzeichen und
Stringverkettung (H-327 P2-11).

Schwelle: Fenster 7 Woerter, null Treffer erlaubt. Gemessen am Basiskopf
e741309f (vorher): bei 7 Woertern 488 Treffer in static_texts.py und 5 in
produkte.py, kein Treffer in einem unabhaengig geschriebenen Text. Bei 6
Woertern trifft bereits eine Standardwendung eines eigenen Ares-Textes
(«Es wird keine Garantie für die ...», Beratungsbericht) -- ein Fehlalarm.
Bei 8 Woertern faellt die Empfindlichkeit fuer kurze Fragmente (Produktseite
5 -> 4 Treffer). 7 ist damit die kuerzeste Laenge ohne Fehlalarm, also die
empfindlichste brauchbare.

Nicht in der Liste: der Risikoprofil-Fragebogen (Fragen und Antworten,
LB-A S. 2-3). Er ist FINMA-konform nach Vorlagen aufgebaut, die Fragetexte
sind zugleich Schluessel der gespeicherten Antworten und des Scorings;
eine Umformulierung waere ein Eingriff ins Risikoprofil und braucht einen
Owner-Entscheid (offener Punkt im PR).
"""
from __future__ import annotations

import hashlib
import html
import inspect
import json
import re
import unicodedata
from dataclasses import replace
from datetime import date
from io import BytesIO
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
REPO = BACKEND.parent
FIXTURE = BACKEND / "tests" / "fixtures" / "pk01_reference_ngram_sha256.json"
N = 7

_UMLAUTS = str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue", "ß": "ss"})
_WORD = re.compile(r"[a-z0-9]+")

# Kundentexte koennen in jedem dieser Baeume stehen (PDF, App, Reporting,
# API-Meldungen, Daten, Migrationen, Skripte, Doku) -- auch Test-Pins duerfen
# keinen fremden Wortlaut tragen (H-327 P2-12: ganzes Backend, ganzer Desktop).
# H-331 N9: dazu api/ (OpenAPI-Beschreibungen), tools/ und die Dateien im
# Repo-Wurzelverzeichnis (README, SECURITY), Installer- und Uebersetzungstexte.
SCAN_ROOTS = (
    BACKEND,
    REPO / "ares-desktop",
    REPO / "docs",
    REPO / "scripts",
    REPO / "api",
    REPO / "tools",
)
SCAN_SUFFIXES = {".py", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx", ".vue", ".html", ".htm",
                 ".xml", ".json", ".jsonl", ".yaml", ".yml", ".txt", ".md", ".css", ".sql", ".csv",
                 ".ini", ".toml", ".cfg", ".po", ".nsh"}
SKIP_PARTS = {"node_modules", "vendor", "dist", "build", "__pycache__", ".pytest_cache",
              ".venv", "venv", "ci-out", "htmlcov", ".mypy_cache", ".ruff_cache"}

_ESCAPE = re.compile(r"\\(?:u\{([0-9a-fA-F]{1,6})\}|u([0-9a-fA-F]{4})|x([0-9a-fA-F]{2})|([ntr]))")
# Inline-Tags (Hervorhebung) koennen mitten im Wort stehen -> ohne Ersatz;
# alle anderen Tags trennen Woerter -> Leerzeichen.
_INLINE_TAG = re.compile(r"</?(?:b|i|u|em|strong|span|small|sup|sub|mark|font|a|wbr)\b[^<>]{0,200}>", re.I)
_TAG = re.compile(r"</?[A-Za-z][^<>]{0,200}>")
# H-331 N9: auch die unsichtbaren Operatoren U+2061..2064 und HTML-Kommentare
# mitten im Wort.
_INVISIBLE = dict.fromkeys(map(ord, "\u00ad\u200b\u200c\u200d\u2060\u2061\u2062\u2063\u2064\ufeff"))
_COMMENT = re.compile(r"<!--.{0,2000}?-->", re.S)
# H-331 N9: kyrillische und griechische Zeichen, die wie lateinische aussehen
# (Unicode confusables, Klein- und Grossbuchstaben; nach casefold reicht klein).
_CONFUSABLES = str.maketrans({
    "а": "a", "в": "b", "е": "e", "ё": "e", "к": "k", "м": "m", "н": "h", "о": "o", "р": "p",
    "с": "c", "т": "t", "у": "y", "х": "x", "і": "i", "ї": "i", "ј": "j", "ѕ": "s", "һ": "h",
    "ԁ": "d", "ԛ": "q", "ԝ": "w", "ӏ": "l",
    "α": "a", "β": "b", "ε": "e", "η": "n", "ι": "i", "κ": "k", "μ": "u", "ν": "v", "ο": "o",
    "ρ": "p", "τ": "t", "υ": "u", "χ": "x", "ϲ": "c", "ϳ": "j",
    # H-335 P3: weitere Unicode-confusables (IPA, Kapitaelchen, Armenisch,
    # punktlose Buchstaben, Cherokee/Latin-Varianten).
    "ɑ": "a", "ɡ": "g", "ɩ": "i", "ı": "i", "ȷ": "j", "ɪ": "i", "ʀ": "r", "ʏ": "y",
    "ᴀ": "a", "ʙ": "b", "ᴄ": "c", "ᴅ": "d", "ᴇ": "e", "ɢ": "g", "ʜ": "h", "ᴊ": "j", "ᴋ": "k",
    "ʟ": "l", "ᴍ": "m", "ɴ": "n", "ᴏ": "o", "ᴘ": "p", "ᴛ": "t", "ᴜ": "u", "ᴠ": "v", "ᴡ": "w",
    "ᴢ": "z", "օ": "o", "ս": "u", "ց": "g", "հ": "h", "ո": "n", "ռ": "n", "ա": "w", "զ": "q",
    "ⅼ": "l", "ǀ": "l", "ꮃ": "w", "ꭰ": "d", "ꮪ": "s", "ꮯ": "c",
})


def _drop_format_and_marks(text: str) -> str:
    """H-335 P3: alle Formatzeichen (Kategorie Cf: U+200E/F, Bidi-Steuerung,
    Tag-Zeichen ...) und nicht-spacende Marken (Mn: Variation Selectors, CGJ)
    entfernen; Umlaute sind nach NFKC bereits zusammengesetzt."""
    return "".join(ch for ch in text if unicodedata.category(ch) not in ("Cf", "Mn"))


def _unescape(match: re.Match) -> str:
    code = match.group(1) or match.group(2) or match.group(3)
    return chr(int(code, 16)) if code else " "


def _tokens(text: str) -> list[str]:
    text = _ESCAPE.sub(_unescape, text)
    text = html.unescape(_TAG.sub(" ", _INLINE_TAG.sub("", _COMMENT.sub("", text))))
    text = text.translate(_INVISIBLE)
    text = _drop_format_and_marks(unicodedata.normalize("NFKC", text)).casefold()
    return _WORD.findall(text.translate(_CONFUSABLES).translate(_UMLAUTS))


def _digest(words: list[str]) -> str:
    return hashlib.sha256(" ".join(words).encode("utf-8")).hexdigest()


def _reference() -> frozenset[str]:
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    return frozenset(data["sha256"])


REFERENCE = _reference()


def _hits(text: str, reference: frozenset[str] = REFERENCE) -> list[str]:
    words = _tokens(text)
    return [
        " ".join(words[i:i + N])
        for i in range(len(words) - N + 1)
        if _digest(words[i:i + N]) in reference
    ]


def _scan_files():
    yield from (p for p in sorted(REPO.glob("*")) if p.is_file() and p.suffix in SCAN_SUFFIXES)
    for root in SCAN_ROOTS:
        for path in sorted(root.rglob("*")):
            if (
                path.is_file()
                and path.suffix in SCAN_SUFFIXES
                and not path.name.endswith(".min.js")
                and not SKIP_PARTS.intersection(path.parts)
                and path != FIXTURE
            ):
                yield path


# ---------------------------------------------------------------- Liste/Verfahren

def test_reference_list_is_hash_only_and_well_formed():
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    assert data["n"] == N
    hashes = data["sha256"]
    assert len(hashes) >= 1500
    assert hashes == sorted(set(hashes))
    assert all(re.fullmatch(r"[0-9a-f]{64}", h) for h in hashes)
    # Nur Hashes und Blockzaehler, kein Klartext der Vorlage.
    assert set(data) == {"pk01", "n", "normalization", "blocks", "sha256"}
    assert sum(data["blocks"].values()) >= len(hashes)


def test_normalization_matches_umlaut_case_punctuation_and_source_concatenation():
    phrase = "Die Größe für Prüfung ändert sich über Jahre"
    reference = frozenset({_digest(_tokens(phrase)[:N])})
    assert _hits(phrase, reference)
    assert _hits("DIE GROESSE FUER PRUEFUNG AENDERT SICH UEBER", reference)
    # Python-Stringverkettung ueber Zeilen und Satzzeichen trennt nicht.
    assert _hits('x = (\n    "Die Grösse, für "\n    "Prüfung — ändert sich: über"\n)', reference)
    assert not _hits("Die Grösse für Prüfung ändert sich nie über", reference)


def test_normalization_decodes_escapes_entities_tags_and_invisible_characters():
    """H-327 P2-11: JS/HTML-Schreibweisen und unsichtbare Zeichen verdecken
    keinen Treffer."""
    phrase = "Die Größe für Prüfung ändert sich über Jahre"
    reference = frozenset({_digest(_tokens(phrase)[:N])})
    variants = [
        "Die Gr\\u00f6\\u00dfe f\\u00fcr Pr\\u00fcfung \\u00e4ndert sich \\u00fcber",
        "Die Gr\\xf6\\xdfe f\\xfcr Pr\\xfcfung \\xe4ndert sich \\xfcber",
        "Die Gr\\u{f6}\\u{df}e f\\u{fc}r Pr\\u{fc}fung \\u{e4}ndert sich \\u{fc}ber",
        "Die Gr&ouml;&szlig;e f&uuml;r Pr&#252;fung &#xe4;ndert sich &uuml;ber",
        "Die <b>Grö</b>ße für Prüfung<br/>ändert sich über",
        "Die Grö\u00adße für Prü\u200bfung än\u2060dert sich ü\ufeffber",
        'x = "Die Größe für\\nPrüfung ändert sich\\tüber"',
    ]
    for variant in variants:
        assert _hits(variant, reference), variant
    # H-331 N9: Kommentare mitten im Wort, unsichtbare Operatoren, Homoglyphen.
    for variant in (
        "Die Grö<!---->ße für Prü<!-- x -->fung ändert sich über",
        "Die Grö\u2061ße für Prü\u2062fung än\u2063dert sich ü\u2064ber",
        "Diе Grössе für Prüfung ändеrt sich übеr",          # kyrillisches е
        "Dιe Größe für Prüfung ändert sιch über",            # griechisches ι
        "DIЕ GRÖSSE FÜR PRÜFUNG ÄNDЕRT SІCH ÜBЕR",          # kyrillische Grossbuchstaben
        # H-335 P3: Bidi-/Formatzeichen, Tag-Zeichen, Variation Selectors, CGJ,
        # <wbr>, lange Kommentare, IPA/Kapitaelchen/Armenisch.
        "Die Grö\u200eße für Prü\u200ffung än\u202adert sich ü\u2066ber",
        "Die Grö\U000e0041ße für Prü\ufe0ffung än\u034fdert sich über",
        "Die Grö<wbr>ße für Prü<wbr/>fung ändert sich über",
        "Die Grö<!--" + "x" * 500 + "-->ße für Prüfung ändert sich über",
        "Dıe Größe für Prüfᴜng ändert sich übеr",
        "Die Größe für Prüfսng ändert sich über",            # armenisches ս
    ):
        assert _hits(variant, reference), variant
    # Block-Tags trennen Woerter (Leerzeichen), sie verbinden keine.
    assert not _hits("Die Größe für Prüfung<br>ändert sich nie über", reference)
    assert _tokens("Prüfung<br>ändert") == ["pruefung", "aendert"]


# ---------------------------------------------------------------- Quellen

def test_scan_covers_every_tree_and_file_type_with_customer_text():
    """H-331 N9: Selbsttest des Scanumfangs -- eine Datei je Baum und Endung,
    die H-331 nannte, wird gelesen."""
    scanned = {p.resolve() for p in _scan_files()}
    expected = [REPO / "README.md", REPO / "SECURITY.md", REPO / "api" / "openapi.json"]
    expected += [p for p in (REPO / "tools").rglob("*.py")][:1]
    for path in expected:
        assert path.resolve() in scanned, path
    assert {".jsx", ".vue", ".htm", ".xml", ".po", ".jsonl", ".nsh"} <= SCAN_SUFFIXES
    nsh = list((REPO / "ares-desktop").rglob("*.nsh"))
    assert all(p.resolve() in scanned for p in nsh if not SKIP_PARTS.intersection(p.parts))


def test_no_source_file_carries_reference_wording():
    offenders = []
    for path in _scan_files():
        found = _hits(path.read_text(encoding="utf-8", errors="ignore"))
        if found:
            offenders.append(f"{path.relative_to(REPO).as_posix()}: {found[:3]}")
    assert offenders == [], "\n".join(offenders)


# ---------------------------------------------------------------- Varianten

_MANDATE_TYPES = ("Vermögensverwaltung", "Anlageberatung", "Finanzplanung", "Reporting only", None)
_JURISDICTIONS = ("CH", "DE", "AT", None)


def test_static_customer_texts_are_own_wording():
    from services.pdf.components import static_texts as st
    from services.pdf.components.produkte import FALLBACK_TEXT

    texts = [st.COVER_TAGLINE, FALLBACK_TEXT, *st.DISCLAIMER_TEXT, *st.ZUSAMMENFASSUNG_TEXT,
             st.ANLAGEUNIVERSUM_INTRO, *st.ANLAGEUNIVERSUM_BULLETS]
    for currency in ("CHF", "EUR", None):
        texts += st.investitionsansatz_paragraphs(currency)
        texts += [st.with_reference_currency(p, currency) for p in st.ANLAGEUNIVERSUM_OUTRO]
    texts += [f"{label}: {text}" for label, text in st.KENNZAHLEN_DEFINITIONS]
    offenders = [(t[:60], _hits(t)[:2]) for t in texts if _hits(t)]
    assert offenders == []


def test_every_mandate_jurisdiction_and_glossary_variant_is_own_wording():
    from services.pdf.components import static_texts as st

    offenders = [(t[:60], _hits(t)[:2]) for t in _all_variants() if _hits(t)]
    assert offenders == []


_COSTS = (None, "gross_before_mandate_fees", "net_of_mandate_fees")
_FEE_ORIGINS = (None, "agreed_mandate", "firm_policy_not_mandate_specific")


def _optimization_states() -> tuple:
    from services.pdf.components import static_texts as st

    return tuple(v for k, v in vars(st).items() if k.startswith("OPTIMIZATION_")) + (None,)


def _all_variants(*, glossary: bool = True) -> list[str]:
    from services.pdf.components import static_texts as st

    texts = []
    for mandate_type in _MANDATE_TYPES:
        texts += st.zusammenfassung_paragraphs(mandate_type)
        for jurisdiction in _JURISDICTIONS:
            for document in (st.DOCUMENT_STRATEGY, st.DOCUMENT_BACKTEST):
                texts += st.disclaimer_paragraphs(mandate_type, jurisdiction, document=document)
    for cost in _COSTS:
        for tail in (None, "tail", "partial", "lognormal", "unknown") if glossary else ():
            texts += [f"{label}: {text}" for label, text in st.kennzahlen_definitions(cost, tail_state=tail)]
        for state in _optimization_states():
            for currency in ("CHF", "EUR", None):
                texts += st.investitionsansatz_paragraphs(
                    currency, cost_basis_status=cost, optimization_state=state)
            for mandate_type in _MANDATE_TYPES:
                for origin in _FEE_ORIGINS:
                    texts += st.investitionsansatz_paragraphs(
                        "CHF", mandate_type=mandate_type, cost_basis_status=cost, fee_origin=origin,
                        optimization_state=state, objective_label="möglichst geringe Schwankung")
    return texts


def test_summary_third_paragraph_follows_the_mandate_type():
    """PK-01: im Beratungsmandat aendert der Berater nichts ohne Auftrag;
    nur der Verwaltungsauftrag erlaubt eigenes Ermessen bei Sub-Anlageklassen."""
    from services.pdf.components import static_texts as st

    vv = st.zusammenfassung_paragraphs("Vermoegensverwaltung", contract_concluded=True)[2]  # pk69c
    ab = st.zusammenfassung_paragraphs("Anlageberatung")[2]
    neutral = st.zusammenfassung_paragraphs(None, contract_concluded=True)[2]
    assert "im Rahmen des Vermögensverwaltungsauftrags" in vv
    assert "nur mit Ihrem Auftrag" in ab and "dürfen wir" not in ab
    assert "nach dem mit Ihnen abgeschlossenen Vertrag" in neutral and "dürfen wir" not in neutral
    assert st.zusammenfassung_paragraphs("Finanzplanung") == st.ZUSAMMENFASSUNG_TEXT


# ---------------------------------------------------------------- gerenderte PDFs

def _pdf_text(pdf_bytes: bytes) -> str:
    from pypdf import PdfReader

    return "\n".join(page.extract_text() or "" for page in PdfReader(BytesIO(pdf_bytes)).pages)


def _ctx(**overrides):
    from services.pdf.base import PDFContext

    return replace(PDFContext(
        mandate_name="Hans Muster", advisor_name="Anna Berater", advisor_org="Muster Partner AG",
        report_date=date(2026, 12, 26), audit_hash="abc123def456789012345678", locale="de-CH",
    ), **overrides)


def _anlagestrategie_data():
    from services.pdf.base import AnlagestrategieData

    return AnlagestrategieData(
        target_allocation_bps={"equities": 6000, "bonds": 3000, "real_estate": 500,
                               "alternatives": 0, "liquidity": 500},
        cma_expected_return_bps=485, cma_expected_vol_bps=1120, horizon_years=10,
        risk_profile_label="Wachstumsorientiert", risk_score_x10=75, mandate_number="M-100001",
        advisory_wealth_rappen=1_000_000_00,
    )


@pytest.mark.parametrize(("mandate_type", "jurisdiction"), [
    ("Vermögensverwaltung", "CH"), ("Anlageberatung", "DE"), (None, None),
])
def test_rendered_anlagestrategie_is_own_wording(mandate_type, jurisdiction):
    from services.pdf.reportlab_renderer import ReportLabRenderer

    ctx = _ctx(mandate_type=mandate_type, jurisdiction=jurisdiction)
    text = _pdf_text(ReportLabRenderer().render_anlagestrategie(ctx, _anlagestrategie_data()))
    assert "Investitionsansatz" in text and "Rechtliche Hinweise" in text
    assert _hits(text) == []


def test_rendered_backtest_disclaimer_is_own_wording():
    from services.pdf.base import BacktestData
    from services.pdf.reportlab_renderer import ReportLabRenderer

    ctx = _ctx(mandate_type="Vermögensverwaltung", jurisdiction="CH")
    text = _pdf_text(ReportLabRenderer().render_backtest(
        ctx, BacktestData(mandate_number="M-100001", initial_value_rappen=500_000_00)))
    assert "Rechtliche Hinweise" in text
    assert _hits(text) == []


# ---------------------------------------------------------------- Archiv

def test_anlagestrategie_template_version_is_part_of_the_archive_hash():
    """Ohne Vorlagenversion galt ein neu gerendertes Dokument mit neuen Texten
    als inhaltsgleich zur archivierten Fassung (gleiche Fachdaten), und das
    Archiv lieferte die alte Fassung zurueck."""
    from services.document_archive import content_hash_for
    from services.pdf.base import ANLAGESTRATEGIE_TEMPLATE_VERSION

    data = _anlagestrategie_data()
    assert data.template_version == ANLAGESTRATEGIE_TEMPLATE_VERSION
    assert content_hash_for(data) != content_hash_for(replace(data, template_version="vorher"))


# ---------------------------------------------------------------- eine Quelle

def _own_texts() -> list[str]:
    """Die mit PK-01 / H-327 neu geschriebenen Texte, alle Varianten."""
    from services.pdf.components import static_texts as st

    texts = [st.COVER_TAGLINE, st.ANLAGEUNIVERSUM_INTRO, *st.ANLAGEUNIVERSUM_BULLETS,
             *st.ANLAGEUNIVERSUM_OUTRO, *_all_variants(glossary=False)]
    # Fehlbetrag (P25) und die Kostenbasis-Wendungen der Renditen sind bewusst
    # geteilte Vertragstexte (core.goal_metric_contract, core.fee_agreement).
    neu = {"Maximaler Verlust", "VaR", "Standardabweichung", "Zielerreichung"}
    texts += [text for label, text in st.kennzahlen_definitions(None) if label in neu]
    return texts


def test_customer_texts_have_exactly_one_source():
    """G4: Anlagestrategie-PDF, Backtest-PDF und CH-Paket lesen dieselben
    Konstanten; kein zweiter Wortlaut in App, Reporting oder anderen Diensten
    (Tests duerfen einzelne Aussagen pinnen)."""
    own = frozenset(
        _digest(words[i:i + N])
        for text in _own_texts()
        for words in [_tokens(text)]
        for i in range(len(words) - N + 1)
    )
    sources = {BACKEND / "services" / "pdf" / "components" / "static_texts.py"}
    offenders = []
    for path in _scan_files():
        if path in sources or (BACKEND / "tests") in path.parents:
            continue
        found = _hits(path.read_text(encoding="utf-8", errors="ignore"), own)
        if found:
            offenders.append(f"{path.relative_to(REPO).as_posix()}: {found[:3]}")
    assert offenders == [], "\n".join(offenders)


# ---------------------------------------------------------------- H-327: wahr je Fall

def _flat(text: str) -> str:
    return " ".join(text.split())


def _stored(method: str, resampling: dict | None = None) -> str:
    """effective_constraints_json wie gespeichert: Resampling-Audit durch die
    echte Verdichtung der Modellbasis (Schluessel, die nicht persistiert
    werden, fallen hier weg wie im Produkt)."""
    from services.optimizer.resampling import resampling_model_basis

    basis = {"active_method": method}
    if resampling is not None:
        basis["resampling"] = resampling_model_basis({"enabled": True, **resampling})
    return json.dumps({"active_method": method, "optimization_model_basis": basis})


def test_optimization_state_follows_the_stored_decision():
    from services.optimizer import house_prior as hp
    from services.pdf.base import optimization_disclosure_state
    from services.pdf.components import static_texts as st

    prior = lambda decision, reason: {  # noqa: E731
        "decision": decision, "house_prior": {"decision": decision, "reason": reason}}
    significance = lambda decision, reason, level="goal_level": {  # noqa: E731
        "decision": decision, "significance": {"decision": decision, "reason": reason, "decision_level": level}}
    cases = {
        _stored("house_matrix"): st.OPTIMIZATION_HOUSE_ONLY,
        _stored("fallback_house_matrix"): st.OPTIMIZATION_HOUSE_FALLBACK,
        _stored("manual_override"): st.OPTIMIZATION_MANUAL,
        _stored("stochastic", prior(hp.DECISION_HOUSE_PRIOR, hp.REASON_NOT_WORSE)): st.OPTIMIZATION_HOUSE_PRIOR,
        _stored("stochastic", prior(hp.DECISION_HOUSE_PRIOR, hp.REASON_TEST_DISABLED)):
            st.OPTIMIZATION_HOUSE_PRIOR_UNTESTED,
        _stored("stochastic", prior(hp.DECISION_HOUSE_PRIOR, hp.REASON_IDENTICAL)): st.OPTIMIZATION_NO_DEVIATION,
        _stored("stochastic", prior(hp.DECISION_HOUSE_PRIOR, hp.REASON_WITHIN_TOLERANCE)):
            st.OPTIMIZATION_NO_DEVIATION,
        _stored("stochastic", prior(hp.DECISION_HOUSE_PRIOR_GUARD, hp.REASON_GUARD)): st.OPTIMIZATION_HOUSE_KEPT,
        _stored("stochastic", prior(hp.DECISION_HOUSE_PRIOR_FAIL_CLOSED, hp.REASON_NO_VALIDATION)):
            st.OPTIMIZATION_HOUSE_KEPT_UNVERIFIED,
        _stored("stochastic", significance("house_matrix", "no_validation_cube")):
            st.OPTIMIZATION_HOUSE_KEPT_UNVERIFIED,
        _stored("stochastic", significance("house_matrix", "not_significant")): st.OPTIMIZATION_HOUSE_KEPT,
        _stored("stochastic", significance("house_matrix", "identical_to_house_anchor")):
            st.OPTIMIZATION_NO_DEVIATION,
        _stored("stochastic", significance("optimizer", "significant")): st.OPTIMIZATION_SIGNIFICANT,
        _stored("stochastic", significance("optimizer", "significant_material_risk_improvement",
                                           "risk_measure_only")): st.OPTIMIZATION_RISK_VARIANT,
        _stored("stochastic", significance("optimizer_untested", "house_anchor_not_projectable")):
            st.OPTIMIZATION_UNTESTED_NO_ANCHOR,
        _stored("stochastic", significance("optimizer_untested", "no_house_anchor")):
            st.OPTIMIZATION_UNTESTED_NO_ANCHOR,
        _stored("stochastic", significance("optimizer_untested", "invalid_house_anchor")):
            st.OPTIMIZATION_UNTESTED_NO_ANCHOR,
        _stored("stochastic", significance("optimizer_untested", "test_disabled")):
            st.OPTIMIZATION_UNTESTED_DISABLED,
        _stored("stochastic", significance("optimizer_untested", "neu_und_unbekannt")): st.OPTIMIZATION_UNTESTED,
        _stored("stochastic"): st.OPTIMIZATION_UNKNOWN,
        _stored("stochastic", prior(hp.DECISION_HOUSE_PRIOR, "neu_und_unbekannt")): st.OPTIMIZATION_UNKNOWN,
        "kein json": st.OPTIMIZATION_UNKNOWN,
        None: st.OPTIMIZATION_UNKNOWN,
    }
    for stored, expected in cases.items():
        assert optimization_disclosure_state(stored) == expected, stored
    # Jeder Zustand, den das Mapping liefert, ist ein Zustand von static_texts.
    states = {v for k, v in vars(st).items() if k.startswith("OPTIMIZATION_")}
    assert set(cases.values()) == states
    # Die Gruende stammen aus dem Solver (keine erfundenen Schluessel).
    import inspect
    from services.optimizer import solver
    solver_source = inspect.getsource(solver)
    for reason in ("test_disabled", "no_house_anchor", "invalid_house_anchor",
                   "house_anchor_not_projectable", "no_validation_cube"):
        assert f'"{reason}"' in solver_source, reason


def test_every_optimization_state_prints_a_sentence():
    """H-331 N2: der Status-Satz fehlt nie -- auch nicht bei unbekanntem
    Zustand, kaputtem JSON oder None."""
    from services.pdf.base import optimization_disclosure_state
    from services.pdf.components import static_texts as st

    states = [v for k, v in vars(st).items() if k.startswith("OPTIMIZATION_")]
    for state in [*states, None, "", "neu_und_unbekannt", optimization_disclosure_state("kein json")]:
        sentence = st.optimization_text(state)
        assert isinstance(sentence, str) and len(sentence) > 40, state
        assert sentence in st.investitionsansatz_paragraphs("CHF", optimization_state=state)[1], state
    unknown = st.optimization_text(None)
    assert unknown == st.optimization_text(st.OPTIMIZATION_UNKNOWN)
    assert "nicht dokumentiert, ob die Aufteilung zusätzlich optimiert wurde" in unknown
    assert "massgebend ist die im Teil «Ihre persönliche Anlagestrategie» festgehaltene Aufteilung" in unknown
    # Satztexte sind verschieden: kein Zustand erbt still den Satz eines anderen.
    texts = [st.optimization_text(v) for v in states]
    assert len(set(texts)) == len(texts)


def test_house_kept_without_validation_names_no_test_sample():
    """H-331 N1: ohne Validierungswuerfel gab es keine Pruefstichprobe."""
    from services.pdf.components import static_texts as st

    unverified = st.optimization_text(st.OPTIMIZATION_HOUSE_KEPT_UNVERIFIED)
    assert "nicht auf einer separaten Prüfstichprobe von Marktverläufen geprüft werden konnte" in unverified
    assert "bestätigen liess" not in unverified
    assert "massgebend ist die Hausstrategie" in unverified
    assert "bestätigen liess" in st.optimization_text(st.OPTIMIZATION_HOUSE_KEPT)


def test_fallback_house_matrix_says_optimization_was_not_applied():
    """H-331 N6: beim Solver-Rueckfall lief eine Optimierung, sie wurde verworfen."""
    from services.pdf.components import static_texts as st

    text = st.optimization_text(st.OPTIMIZATION_HOUSE_FALLBACK)
    assert "eine zusätzliche Optimierung wurde nicht angewendet" in text
    assert "nicht zusätzlich optimiert" not in text


def test_untested_optimizer_says_openly_that_no_advantage_was_tested():
    from services.pdf.components import static_texts as st

    for state in (st.OPTIMIZATION_UNTESTED, st.OPTIMIZATION_UNTESTED_NO_ANCHOR,
                  st.OPTIMIZATION_UNTESTED_DISABLED):
        text = st.investitionsansatz_paragraphs("CHF", optimization_state=state)[1]
        assert "nicht geprüft" in text or "nicht prüfen" in text, state
        assert "massgebend ist die optimierte Aufteilung" in text, state
        assert "Hausstrategie massgebend" not in text and "statistisch gesichert besser" not in text
        # H-331 N4: der Grund wird nie mit «oder» geraten.
        assert " oder keine " not in text, state
    for state in (st.OPTIMIZATION_HOUSE_KEPT, st.OPTIMIZATION_NO_DEVIATION):
        assert "massgebend ist die Hausstrategie" in st.optimization_text(state)
    assert "statistisch gesichert besser" in st.optimization_text(st.OPTIMIZATION_SIGNIFICANT)
    assert "Risikomass" in st.optimization_text(st.OPTIMIZATION_RISK_VARIANT, objective_mode="min_volatility")
    assert "nicht statt" in st.optimization_text(st.OPTIMIZATION_HOUSE_PRIOR_UNTESTED)


def test_untested_reason_follows_the_stored_reason():
    """H-331 N4: kein Anker -> die Hausstrategie war nicht der Ausgangspunkt;
    Pruefung aus -> genau das."""
    from services.pdf.components import static_texts as st

    no_anchor = st.investitionsansatz_paragraphs("CHF", optimization_state=st.OPTIMIZATION_UNTESTED_NO_ANCHOR)[1]
    assert "keine Fassung der Hausstrategie vorlag, die Ihre Vorgaben einhält" in no_anchor
    assert "Ausgangspunkt ist die Hausstrategie" not in no_anchor
    disabled = st.investitionsansatz_paragraphs("CHF", optimization_state=st.OPTIMIZATION_UNTESTED_DISABLED)[1]
    assert "weil die Prüfung für diesen Lauf ausgeschaltet war" in disabled
    assert "Ausgangspunkt ist die Hausstrategie" in disabled
    generic = st.optimization_text(st.OPTIMIZATION_UNTESTED)
    assert "weil" not in generic


@pytest.mark.parametrize("state, with_start", [
    ("house_only", True), ("house_prior", True), ("optimizer_untested_disabled", True),
    ("optimizer_untested_no_anchor", False), ("optimizer_untested", False), ("unknown", False),
    (None, False), ("neu_und_unbekannt", False),
])
def test_house_start_sentence_only_where_documented(state, with_start):
    """H-335 F2: «Ausgangspunkt ist die Hausstrategie» nur, wo der Entscheid es
    belegt -- nicht bei unknown und nicht bei untested ohne Grund."""
    from services.pdf.components import static_texts as st

    text = st.investitionsansatz_paragraphs("CHF", optimization_state=state)[1]
    assert ("Ausgangspunkt ist die Hausstrategie" in text) is with_start, state
    assert text.startswith("So entsteht die Empfehlung: ")


def test_risk_variant_names_the_risk_measure():
    """H-331 N5: das Risikomass steht im Satz, mit dem Etikett aus
    config.OBJECTIVE_CUSTOMER_LABELS zur gespeicherten Zielfunktion."""
    from config import OBJECTIVE_CUSTOMER_LABELS
    from services.advisory_report import objective_customer_label
    from services.pdf.base import optimization_objective_mode
    from services.pdf.components import static_texts as st

    stored = json.dumps({"active_method": "stochastic", "optimization_model_basis": {
        "objective": {"mode": "min_volatility"}}})
    mode = optimization_objective_mode(stored)
    assert mode == "min_volatility"
    label = objective_customer_label(mode)
    assert label == OBJECTIVE_CUSTOMER_LABELS["min_volatility"]
    text = st.optimization_text(st.OPTIMIZATION_RISK_VARIANT, objective_label=label, objective_mode=mode)
    assert "das gewählte Risikomass (möglichst geringe Schwankung) statistisch gesichert" in text
    assert "{" not in st.optimization_text(st.OPTIMIZATION_RISK_VARIANT)
    goal = json.dumps({"optimization_model_basis": {"objective": {"mode": "goal_shortfall"}}})
    assert optimization_objective_mode(goal) is None
    assert optimization_objective_mode("kein json") is None and optimization_objective_mode(None) is None


def _objective_modes() -> list:
    from config import OBJECTIVE_CUSTOMER_LABELS

    return sorted(OBJECTIVE_CUSTOMER_LABELS)


@pytest.mark.parametrize("mode", _objective_modes())
def test_variant_sentence_names_risk_measure_or_target_per_mode(mode):
    """H-335 F1: je Zielfunktion aus config.OBJECTIVE_CUSTOMER_LABELS ein
    wahrer Satz -- Risikomasse heissen Risikomass, max_return ist eine
    Zielgroesse (erwartete Rendite), kein Risikomass."""
    from config import OBJECTIVE_CUSTOMER_LABELS
    from services.advisory_report import objective_customer_label
    from services.pdf.base import optimization_objective_mode
    from services.pdf.components import static_texts as st

    stored = json.dumps({"optimization_model_basis": {"objective": {"mode": mode}}})
    stored_mode = optimization_objective_mode(stored)
    if mode == "goal_shortfall":  # Standard: keine Variante, kein Etikett
        assert stored_mode is None
        return
    assert mode in st.OBJECTIVE_RISK_MEASURE_MODES | st.OBJECTIVE_TARGET_MODES, mode
    assert not st.OBJECTIVE_RISK_MEASURE_MODES & st.OBJECTIVE_TARGET_MODES
    label = objective_customer_label(stored_mode)
    text = st.optimization_text(st.OPTIMIZATION_RISK_VARIANT, objective_label=label, objective_mode=stored_mode)
    if mode in st.OBJECTIVE_RISK_MEASURE_MODES:
        assert f"das gewählte Risikomass ({OBJECTIVE_CUSTOMER_LABELS[mode]}) statistisch gesichert" in text
    else:
        assert f"die gewählte Zielgrösse ({OBJECTIVE_CUSTOMER_LABELS[mode]}) statistisch gesichert" in text
        assert "Risikomass" not in text
    if mode == "max_return":
        assert "die gewählte Zielgrösse (höchste erwartete Rendite im Risikobudget)" in text
    # Ohne Zielfunktion: neutral «Zielgrösse», nie ein behauptetes Risikomass.
    assert "die gewählte Zielgrösse statistisch" in st.optimization_text(st.OPTIMIZATION_RISK_VARIANT)


@pytest.mark.parametrize("origin, expected", [
    ("agreed_mandate", "Die Mandatsgebühren gemäss Vereinbarung (Mandat) sind dabei abgezogen"),
    ("firm_policy_not_mandate_specific", "Die Mandatsgebühren gemäss Firmenvorgabe sind dabei abgezogen"),
    (None, "Die Mandatsgebühren (Herkunft nicht dokumentiert) sind dabei abgezogen"),
])
def test_net_cost_sentence_follows_the_fee_origin(origin, expected):
    """H-331 N11 / H-340 C-H340-05: «gemäss Vereinbarung» nur bei
    dokumentierter Mandatsvereinbarung."""
    from core import fee_agreement as fa
    from services.pdf.components import static_texts as st

    assert {fa.FEE_ORIGIN_AGREED_MANDATE, fa.FEE_ORIGIN_FIRM_POLICY} <= {
        "agreed_mandate", "firm_policy_not_mandate_specific"}
    text = st.investitionsansatz_paragraphs(
        "CHF", cost_basis_status="net_of_mandate_fees", fee_origin=origin)[1]
    assert expected in text
    assert "vereinbarten" not in text
    gross = st.investitionsansatz_paragraphs("CHF", cost_basis_status=None, fee_origin=origin)[1]
    assert "Mandatsgebühren und Produktkosten (TER) sind dabei nicht abgezogen" in gross
    # H-335 F3: Glossar und Kostenbasis-Etikett im selben Begriff.
    cagr = dict(st.kennzahlen_definitions("net_of_mandate_fees", fee_origin=origin))["Median Rendite CAGR"]
    assert f"Mandatsgebühren {fa.forecast_fee_origin_phrase(origin)}" in text
    expected_cagr = {
        "agreed_mandate": "nach Mandatsgebühren gemäss Vereinbarung (Mandat; Kostenbasis beim Ergebnis)",
        "firm_policy_not_mandate_specific": "nach Mandatsgebühren gemäss Firmenvorgabe (Kostenbasis beim Ergebnis)",
        None: "nach Mandatsgebühren (Herkunft nicht dokumentiert; Kostenbasis beim Ergebnis)",
    }[origin]
    assert expected_cagr in cagr
    assert ("gemäss Vereinbarung" in text + cagr) is (origin == "agreed_mandate")


_NET_FEE_JSON = ('{"default_advisory_fee_bps": 100, "custody_fee_bps": 20, "not_applicable": '
                 '["management_fee_bps", "platform_fee_bps", "onboarding_fee_bps", "entry_fee_bps"]}')


@pytest.mark.parametrize("origin, term", [
    ("agreed_mandate", "gemäss Vereinbarung (Mandat)"),
    ("firm_policy_not_mandate_specific", "gemäss Firmenvorgabe"),
    (None, "(Herkunft nicht dokumentiert)"),
])
def test_rendered_net_pdf_names_the_fee_origin_without_unproven_agreement(origin, term):
    """H-340 C-H340-05 (Codex fee340): netto x Mandat/Firma/fehlend auf dem
    Renderer-Eingang -- S. 7, Glossar und Etikett beim Ergebnis nennen
    denselben Begriff; «gemäss Vereinbarung» nur mit Mandatsvereinbarung.
    Das Etikett kommt aus einem eingefrorenen Altlauf-Label (Firmen-Policy-
    Kopf) und wird mit der gespeicherten Herkunft neu benannt."""
    from core import fee_agreement as fa
    from services.pdf.reportlab_renderer import ReportLabRenderer

    basis = fa.forecast_cost_basis(_NET_FEE_JSON, {"liable": False}, fee_origin=fa.FEE_ORIGIN_FIRM_POLICY)
    frozen = dict(basis, label=basis["label"].replace(
        "gemäss Firmenvorgabe", "gemäss Vereinbarung (Firmen-Policy, nicht mandatsspezifisch)"))
    frozen["note"] = basis["note"].replace(basis["label"], frozen["label"])
    frozen.pop("fee_origin")
    if origin:
        frozen["fee_origin"] = origin
    note = fa.forecast_cost_fields(frozen)["cost_disclosure"]
    assert f"nach Mandatsgebühren {term} 1.20 % p.a." in note
    for mandate_type in ("Vermögensverwaltung", "Anlageberatung"):
        data = replace(_anlagestrategie_data(), forecast_cost_status="net_of_mandate_fees",
                       forecast_fee_origin=origin, forecast_cost_note=note)
        text = _flat(_pdf_text(ReportLabRenderer().render_anlagestrategie(
            _ctx(mandate_type=mandate_type, jurisdiction="CH"), data)))
        assert f"Die Mandatsgebühren {term} sind dabei abgezogen" in text, mandate_type       # S. 7
        assert f"nach Mandatsgebühren {term[:-1] if term.endswith(')') else term}" in text      # Glossar
        assert f"nach Mandatsgebühren {term} 1.20 % p.a." in text, mandate_type              # Ergebnis
        assert ("gemäss Vereinbarung" in text) is (origin == "agreed_mandate"), mandate_type
        assert "Firmen-Policy" not in text


def test_frozen_labels_get_the_current_origin_term_in_every_channel():
    """H-340 C-H340-05: eingefrorene Etiketten (Prognose und Fehlbetrags-
    Snapshot) tragen den heutigen Begriff; die Spiegel-Tabelle in
    core.goal_metric_contract entspricht core.fee_agreement."""
    from core import fee_agreement as fa
    from core import goal_metric_contract as gm

    assert gm.GOAL_SHORTFALL_LEGACY_HEADS == tuple(
        (head, fa.forecast_cost_head(origin)) for head, origin in fa.FORECAST_LEGACY_HEADS)
    assert gm.GOAL_SHORTFALL_COST_TEXT_NET == fa.forecast_cost_head(None)
    for head, origin in fa.FORECAST_LEGACY_HEADS:
        frozen = f"{head} 1.20 % p.a."
        current = f"{fa.forecast_cost_head(origin)} 1.20 % p.a."
        assert fa.current_forecast_cost_text(frozen, infer=True) == current
        assert gm.goal_shortfall_cost_text({"cost_basis_label": frozen}) == current
        # Idempotent: der heutige Begriff bleibt unveraendert.
        assert fa.current_forecast_cost_text(current, origin) == current
    assert fa.current_forecast_cost_text("vor Mandatsgebühren", None) == "vor Mandatsgebühren"
    # Seitentext (Depotcheck/Backtest-Seite SOLL) ohne Vertragsbehauptung.
    firm_side = fa.side_fee_text(fa.side_fee("soll", origin=fa.FEE_ORIGIN_FIRM_POLICY, annual_bps=100,
                                             vat_status="no_vat"))
    assert firm_side.endswith("gemäss Firmenvorgabe") and "Vereinbarung" not in firm_side


@pytest.mark.parametrize("cost", _COSTS)
def test_strategy_pdf_states_one_cost_basis_in_approach_and_glossary(cost):
    """H-327 P1-2: Investitionsansatz und Glossar folgen derselben Kostenbasis
    -- im Brutto-Fall darf kein Satz «abgezogen» behaupten."""
    from services.pdf.reportlab_renderer import ReportLabRenderer

    data = replace(_anlagestrategie_data(), forecast_cost_status=cost)
    text = _flat(_pdf_text(ReportLabRenderer().render_anlagestrategie(_ctx(), data)))
    net_claims = ("sind dabei abgezogen, die Produktkosten (TER) nicht", "Kostenbasis beim Ergebnis), vor Produktkosten")
    gross_claims = ("Mandatsgebühren und Produktkosten (TER) sind dabei nicht abgezogen",
                    "vor Mandatsgebühren (Kostenbasis beim Ergebnis)")
    expected, forbidden = (net_claims, gross_claims) if cost == "net_of_mandate_fees" else (gross_claims, net_claims)
    for claim in expected:
        assert claim in text, claim
    for claim in forbidden:
        assert claim not in text, claim


def test_review_paragraph_follows_the_mandate_type():
    """H-331 N3/N12, H-335 F4/F5: VV verneint die Steuerung nach der Marktlage
    (bei und zwischen den Ueberpruefungen); AB, Finanzplanung und Reporting:
    wir ueberwachen nicht laufend, massgebend der Vertrag (kein behaupteter
    Vertragsinhalt); unbekannter Mandatstyp: keine Aussage zur Ueberwachung."""
    from services.pdf.components import static_texts as st

    para = lambda m, i: st.investitionsansatz_paragraphs("CHF", mandate_type=m)[i]  # noqa: E731
    vv = para("Vermögensverwaltung", 3)
    # pk69d (H-363 W-1): ohne Vertragsnachweis «Bandbreiten dieser Strategie»,
    # mit Nachweis «vereinbarten Bandbreiten» (static_texts.contract_wording).
    assert "Wir richten Ihr Depot nicht nach der Marktlage aus; bei diesen Überprüfungen " \
           "vergleichen wir es mit den Bandbreiten dieser Strategie." in vv
    # pk69e (A1182b P1-1): «vereinbart» erst mit Vertrag UND unterschriebener Fassung.
    assert "vergleichen wir es mit den vereinbarten Bandbreiten." in st.investitionsansatz_paragraphs(
        "CHF", mandate_type="Vermögensverwaltung", contract_concluded=True, strategy_agreed=True)[3]
    assert "vereinbarten" not in st.investitionsansatz_paragraphs(
        "CHF", mandate_type="Vermögensverwaltung", contract_concluded=True)[3]
    assert "Zwischen den Überprüfungen" not in vv and "Überwachung" not in vv
    ab = para("Anlageberatung", 3)
    # pk69d: «Ihr Vertrag» nur mit Vertragsnachweis (static_texts.contract_wording).
    assert "Wir überwachen Ihr Depot nicht laufend; massgebend ist der Vertrag, sobald er abgeschlossen ist." in ab
    assert "Wir überwachen Ihr Depot nicht laufend; massgebend ist Ihr Vertrag." in st.investitionsansatz_paragraphs(
        "CHF", mandate_type="Anlageberatung", contract_concluded=True)[3]
    assert "nur mit Ihrem Auftrag" in ab
    for other in ("Finanzplanung", "Reporting only"):
        text = para(other, 3)
        assert "Wir überwachen Ihr Depot nicht laufend; massgebend ist der Vertrag, sobald er abgeschlossen ist." \
            in text, other
        assert "Eignungsprüfung" not in text and "Bandbreiten" not in text, other
        assert "Wir bleiben" not in para(other, 2) and "reagieren wir" not in para(other, 2), other
    unknown = para(None, 3)
    assert "Überwachung" not in unknown and "Eignungsprüfung" not in unknown
    assert "richtet sich nach dem Vertrag, sobald er abgeschlossen ist." in unknown
    assert "Wir empfehlen Ihnen, bei dieser Strategie zu bleiben." in para("Anlageberatung", 2)
    assert "Wir bleiben bei dieser Strategie." in para("Vermögensverwaltung", 2)
    # pk69e (A1182b P1-1): «vereinbart» mit Vertrag UND unterschriebener Fassung.
    agreed = lambda m, i: st.investitionsansatz_paragraphs(  # noqa: E731
        "CHF", mandate_type=m, contract_concluded=True, strategy_agreed=True)[i]
    assert "richtet sich nach dem mit Ihnen abgeschlossenen Vertrag." in agreed(None, 3)
    assert "Wir empfehlen Ihnen, bei der vereinbarten Strategie zu bleiben." in agreed("Anlageberatung", 2)
    assert "Wir bleiben bei der vereinbarten Strategie." in agreed("Vermögensverwaltung", 2)
    for m in _MANDATE_TYPES:
        joined = " ".join(st.investitionsansatz_paragraphs("CHF", mandate_type=m))
        assert "findet nicht statt" not in joined and "ist nicht vereinbart" not in joined, m


def test_summary_implementation_sentence_follows_the_mandate_type():
    from services.pdf.components import static_texts as st

    vv = st.zusammenfassung_paragraphs("Vermögensverwaltung")[1]
    ab = st.zusammenfassung_paragraphs("Anlageberatung")[1]
    assert "Wir setzen die Strategie" in vv
    assert "Über die Umsetzung entscheiden Sie" in ab and "Wir setzen" not in ab
    for other in ("Finanzplanung", "Reporting only", None):
        text = st.zusammenfassung_paragraphs(other)[1]
        assert "Wir setzen" not in text and "Umsetzung entscheiden" not in text, other
        assert text.endswith("Mindestbeträge gelten."), other


def test_glossary_names_what_is_measured():
    from services.pdf.components import static_texts as st

    glossary = dict(st.kennzahlen_definitions(None))
    assert "gerechnet ohne Ein- und Auszahlungen" in glossary["Maximaler Verlust"]
    assert "des Vermögens" not in glossary["Maximaler Verlust"]
    assert "im ersten Jahr" in glossary["VaR"]
    # int4c (#1176 x #1173): Schwelle ohne Anteil der Verlaeufe (Waechter H-340 C-H340-06).
    assert "der 5-%-Wert (5-%-Quantil, eine Schwelle) der simulierten Renditen im ersten Jahr" in glossary["VaR"]
    assert "% der Verläufe" not in glossary["VaR"]
    assert "Ausgewiesen ist ein Verlust in Prozent des Vermögens, als positive Zahl, zum Konfidenzniveau 95 %." in glossary["VaR"]
    assert "simulierten Jahren" not in glossary["VaR"]
    assert "vor Mandatsgebühren und vor Produktkosten (TER" in glossary["Erwartete Rendite"]
    assert "gewichtet nach der Wichtigkeit" not in glossary["Zielerreichung"]


_FREQUENCY_CLAIM = re.compile(
    r"\d+ von 100|Hälfte der Verläufe|Hälfte weniger|Viertel|in \d+ % der (?:simulierten )?Verläufe"
    r"|mit \d+ % Wahrscheinlichkeit|liegen darunter")


def test_quantile_texts_explain_a_threshold_not_a_frequency():
    """H-340 C-H340-06: ein Quantil ist eine Schwelle. Mit Bindungen (100
    gleiche Werte, 0/1/2/3, 0/0/0/1) stimmt keine Haeufigkeit «x von 100
    liegen darunter/darueber» -- die Texte nennen deshalb den q-Wert als
    Schwelle (Anteil <= Schwelle mindestens q, unten nachgerechnet; int4c:
    ohne «x % der Verläufe», Waechter aus #1173)."""
    from services.pdf.components import static_texts as st
    from services.pdf.documents import anlagestrategie as doc
    from services.portfolio_engine_mc_simulation import _percentile

    texts = [t for cost in (None, "net_of_mandate_fees") for o in (None, "agreed_mandate")
             for _label, t in st.kennzahlen_definitions(cost, fee_origin=o)]
    texts.append(inspect.getsource(doc._make_kennzahlen_hinweise_section))
    for text in texts:
        assert not _FREQUENCY_CLAIM.search(text), _FREQUENCY_CLAIM.search(text)
    glossary = dict(st.kennzahlen_definitions(None))
    assert "der mittlere Wert, wenn man die simulierten Verläufe nach ihrer Rendite ordnet" in glossary[
        "Median Rendite CAGR"]
    assert "dem 25-%-Wert (25. Perzentil, eine Schwelle) der simulierten Werte" in glossary[
        "Fehlbetrag im ungünstigen Szenario (P25)"]
    samples = ([-100] * 100, [0, 1, 2, 3], [0, 0, 0, 1], list(range(-100, 0)), [7], [5, -3, 5, -3, 0])
    strict_matches = 0
    for values in samples:
        for q in (0.05, 0.25, 0.5):
            v = _percentile(values, q)
            # Schwelle: mindestens der Anteil q liegt auf oder unter ihr.
            assert sum(x <= v for x in values) >= q * len(values), (values, q, v)
            strict_matches += sum(x < v for x in values) == q * len(values)
    # Haeufigkeitslesart («q liegen darunter») trifft bei Bindungen nicht zu.
    assert sum(x < _percentile([-100] * 100, 0.05) for x in [-100] * 100) == 0
    assert sum(x > _percentile([0, 0, 0, 1], 0.5) for x in [0, 0, 0, 1]) == 1
    assert strict_matches < 3 * len(samples)


@pytest.mark.parametrize("returns, var_bps", [([-800] * 100, 800), ([300] * 100, 0), ([0] * 100, 0)])
def test_var_text_names_a_loss_not_a_negative_return(returns, var_bps):
    """H-340 C-H340-06: VaR = Verlust als positive Zahl aus dem 5-%-Quantil der
    Renditen (max(0, -Quantil)); der Text nennt Vorzeichen und Untergrenze 0."""
    from services.pdf.components import static_texts as st
    from services.portfolio_engine_mc_simulation import _percentile

    assert max(0, -_percentile(returns, 0.05)) == var_bps
    var = dict(st.kennzahlen_definitions(None))["VaR"]
    assert "Ist diese Rendite negativ, etwa −8 %, beträgt der VaR 8 %" in var
    assert "ist sie null oder positiv, wird 0 % ausgewiesen" in var


def test_rendered_backtest_names_no_strategy_parts_and_the_currency_risk():
    from services.pdf.base import BacktestData
    from services.pdf.reportlab_renderer import ReportLabRenderer

    for mandate_type in ("Vermögensverwaltung", "Anlageberatung", None):
        ctx = _ctx(mandate_type=mandate_type, jurisdiction="CH")
        text = _flat(_pdf_text(ReportLabRenderer().render_backtest(
            ctx, BacktestData(mandate_number="M-100001", initial_value_rappen=500_000_00))))
        assert "Ihre persönliche" not in text, mandate_type
        assert "Dieser Backtest zeigt, wie sich die Strategie mit historischen Kursen" in text
        assert "beeinflusst zusätzlich der Wechselkurs den Wert" in text
        assert "Modellrechnungen mit historischen Renditen" in text
        assert "Annahmen zum Erstellungsdatum" not in text
        assert "Annahmen über die künftige Entwicklung" not in text
        assert "keine Garantie" in text and "Haftung richtet sich nach den gesetzlichen Bestimmungen" in text  # pk69c
        # H-331 N8: Ersatzreihen und Rueckschau statt «aufgeführter» Produkte.
        assert "je Anlageklasse mit einer Ersatzreihe, nicht mit den Produkten einer Umsetzung" in text
        assert "(Index oder ETF)" not in text  # H-335 P3: Art je Reihe nicht belegt
        assert "werden rückwirkend angewendet; zu Beginn des Zeitraums war diese Strategie nicht bekannt" in text
        assert "aufgeführten" not in text and "eingesetzten kollektiven" not in text
        assert "auch gegenüber US-Personen" in text


def test_us_sentence_defers_to_the_product_documents():
    """H-331 N7: nicht absolut -- massgebend sind die Produktunterlagen."""
    from services.pdf.components import static_texts as st

    for jurisdiction in _JURISDICTIONS:
        text = st.disclaimer_paragraphs("Vermögensverwaltung", jurisdiction)[3]
        # H-335 F6: keine eigene Definition der US-Person.
        assert "sind in der Regel nicht für Personen bestimmt, die nach den Verkaufsbeschränkungen " \
               "des jeweiligen Produkts als US-Personen gelten; massgebend sind diese Beschränkungen " \
               "in den Unterlagen des jeweiligen Produkts." in text
        assert "Wer danach als US-Person gilt" in text
        assert "nach US-Recht" not in text and "steuerpflichtig" not in text
    # H-335 F9: Liquiditaets- und Emittentenrisiko in beiden Dokumenten.
    for document in (st.DOCUMENT_STRATEGY, st.DOCUMENT_BACKTEST):
        risks = st.disclaimer_paragraphs("Vermögensverwaltung", "CH", document=document)[1]
        assert "nicht jederzeit zum erwarteten Preis verkaufen" in risks, document
        assert "Ausfallrisiko des Emittenten" in risks, document
    assert "Fondsvertrag bzw. Statuten und Anlagereglement" in st.disclaimer_paragraphs(None, "CH")[2]
