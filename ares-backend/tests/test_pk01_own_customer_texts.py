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
SCAN_ROOTS = (
    BACKEND,
    REPO / "ares-desktop",
    REPO / "docs",
    REPO / "scripts",
)
SCAN_SUFFIXES = {".py", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".html", ".json", ".yaml", ".yml",
                 ".txt", ".md", ".css", ".sql", ".csv", ".ini", ".toml", ".cfg"}
SKIP_PARTS = {"node_modules", "vendor", "dist", "build", "__pycache__", ".pytest_cache",
              ".venv", "venv", "ci-out", "htmlcov", ".mypy_cache", ".ruff_cache"}

_ESCAPE = re.compile(r"\\(?:u\{([0-9a-fA-F]{1,6})\}|u([0-9a-fA-F]{4})|x([0-9a-fA-F]{2})|([ntr]))")
# Inline-Tags (Hervorhebung) koennen mitten im Wort stehen -> ohne Ersatz;
# alle anderen Tags trennen Woerter -> Leerzeichen.
_INLINE_TAG = re.compile(r"</?(?:b|i|u|em|strong|span|small|sup|sub|mark|font|a)\b[^<>]{0,200}>", re.I)
_TAG = re.compile(r"</?[A-Za-z][^<>]{0,200}>")
_INVISIBLE = dict.fromkeys(map(ord, "\u00ad\u200b\u200c\u200d\u2060\ufeff"))


def _unescape(match: re.Match) -> str:
    code = match.group(1) or match.group(2) or match.group(3)
    return chr(int(code, 16)) if code else " "


def _tokens(text: str) -> list[str]:
    text = _ESCAPE.sub(_unescape, text)
    text = html.unescape(_TAG.sub(" ", _INLINE_TAG.sub("", text)))
    text = text.translate(_INVISIBLE)
    return _WORD.findall(unicodedata.normalize("NFKC", text).casefold().translate(_UMLAUTS))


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
    # Block-Tags trennen Woerter (Leerzeichen), sie verbinden keine.
    assert not _hits("Die Größe für Prüfung<br>ändert sich nie über", reference)
    assert _tokens("Prüfung<br>ändert") == ["pruefung", "aendert"]


# ---------------------------------------------------------------- Quellen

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
    return texts


def test_summary_third_paragraph_follows_the_mandate_type():
    """PK-01: im Beratungsmandat aendert der Berater nichts ohne Auftrag;
    nur der Verwaltungsauftrag erlaubt eigenes Ermessen bei Sub-Anlageklassen."""
    from services.pdf.components import static_texts as st

    vv = st.zusammenfassung_paragraphs("Vermoegensverwaltung")[2]
    ab = st.zusammenfassung_paragraphs("Anlageberatung")[2]
    neutral = st.zusammenfassung_paragraphs(None)[2]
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
    neu = {"Max. Drawdown", "VaR", "Standardabweichung", "Zielerreichung"}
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
        _stored("fallback_house_matrix"): st.OPTIMIZATION_HOUSE_ONLY,
        _stored("manual_override"): st.OPTIMIZATION_MANUAL,
        _stored("stochastic", prior(hp.DECISION_HOUSE_PRIOR, hp.REASON_NOT_WORSE)): st.OPTIMIZATION_HOUSE_PRIOR,
        _stored("stochastic", prior(hp.DECISION_HOUSE_PRIOR, hp.REASON_TEST_DISABLED)):
            st.OPTIMIZATION_HOUSE_PRIOR_UNTESTED,
        _stored("stochastic", prior(hp.DECISION_HOUSE_PRIOR, hp.REASON_IDENTICAL)): st.OPTIMIZATION_NO_DEVIATION,
        _stored("stochastic", prior(hp.DECISION_HOUSE_PRIOR, hp.REASON_WITHIN_TOLERANCE)):
            st.OPTIMIZATION_NO_DEVIATION,
        _stored("stochastic", prior(hp.DECISION_HOUSE_PRIOR_GUARD, hp.REASON_GUARD)): st.OPTIMIZATION_HOUSE_KEPT,
        _stored("stochastic", prior(hp.DECISION_HOUSE_PRIOR_FAIL_CLOSED, hp.REASON_NO_VALIDATION)):
            st.OPTIMIZATION_HOUSE_KEPT,
        _stored("stochastic", significance("house_matrix", "no_validation_cube")): st.OPTIMIZATION_HOUSE_KEPT,
        _stored("stochastic", significance("house_matrix", "identical_to_house_anchor")):
            st.OPTIMIZATION_NO_DEVIATION,
        _stored("stochastic", significance("optimizer", "significant")): st.OPTIMIZATION_SIGNIFICANT,
        _stored("stochastic", significance("optimizer", "significant_material_risk_improvement",
                                           "risk_measure_only")): st.OPTIMIZATION_RISK_VARIANT,
        _stored("stochastic", significance("optimizer_untested", "house_anchor_not_projectable")):
            st.OPTIMIZATION_UNTESTED,
        _stored("stochastic", significance("optimizer_untested", "test_disabled")): st.OPTIMIZATION_UNTESTED,
        _stored("stochastic"): st.OPTIMIZATION_UNKNOWN,
        _stored("stochastic", prior(hp.DECISION_HOUSE_PRIOR, "neu_und_unbekannt")): st.OPTIMIZATION_UNKNOWN,
        "kein json": st.OPTIMIZATION_UNKNOWN,
        None: st.OPTIMIZATION_UNKNOWN,
    }
    for stored, expected in cases.items():
        assert optimization_disclosure_state(stored) == expected, stored
    # Fehlt der Beleg, steht kein Satz zur Optimierung im Text.
    assert st.optimization_text(st.OPTIMIZATION_UNKNOWN) is None
    assert st.optimization_text(None) is None


def test_untested_optimizer_says_openly_that_no_advantage_was_tested():
    from services.pdf.components import static_texts as st

    text = st.investitionsansatz_paragraphs("CHF", optimization_state=st.OPTIMIZATION_UNTESTED)[1]
    assert "konnte nicht geprüft werden" in text
    assert "massgebend ist die optimierte Aufteilung" in text
    assert "Hausstrategie massgebend" not in text and "statistisch gesichert besser" not in text
    for state in (st.OPTIMIZATION_HOUSE_KEPT, st.OPTIMIZATION_NO_DEVIATION):
        assert "massgebend ist die Hausstrategie" in st.optimization_text(state)
    assert "statistisch gesichert besser" in st.optimization_text(st.OPTIMIZATION_SIGNIFICANT)
    assert "Risikomass" in st.optimization_text(st.OPTIMIZATION_RISK_VARIANT)
    assert "nicht statt" in st.optimization_text(st.OPTIMIZATION_HOUSE_PRIOR_UNTESTED)


@pytest.mark.parametrize("cost", _COSTS)
def test_strategy_pdf_states_one_cost_basis_in_approach_and_glossary(cost):
    """H-327 P1-2: Investitionsansatz und Glossar folgen derselben Kostenbasis
    -- im Brutto-Fall darf kein Satz «abgezogen» behaupten."""
    from services.pdf.reportlab_renderer import ReportLabRenderer

    data = replace(_anlagestrategie_data(), forecast_cost_status=cost)
    text = _flat(_pdf_text(ReportLabRenderer().render_anlagestrategie(_ctx(), data)))
    net_claims = ("Die vereinbarten Mandatsgebühren sind dabei abgezogen", "nach Mandatsgebühren gemäss Vereinbarung")
    gross_claims = ("Mandatsgebühren und Produktkosten (TER) sind dabei nicht abgezogen",
                    "vor Mandatsgebühren (Kostenbasis beim Ergebnis)")
    expected, forbidden = (net_claims, gross_claims) if cost == "net_of_mandate_fees" else (gross_claims, net_claims)
    for claim in expected:
        assert claim in text, claim
    for claim in forbidden:
        assert claim not in text, claim


def test_review_paragraph_rules_out_ongoing_monitoring():
    from services.pdf.components import static_texts as st

    text = st.investitionsansatz_paragraphs("CHF")[3]
    assert "eine laufende Überwachung Ihres Depots findet nicht statt" in text
    assert "Bei diesen Überprüfungsgesprächen vergleichen wir Ihr Depot mit den vereinbarten Bandbreiten" in text
    assert "verlässt" not in text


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
    assert "gerechnet ohne Ein- und Auszahlungen" in glossary["Max. Drawdown"]
    assert "des Vermögens" not in glossary["Max. Drawdown"]
    assert "im ersten Jahr" in glossary["VaR"]
    assert "In 5 von 100 simulierten Verläufen ist das erste Jahr schlechter" in glossary["VaR"]
    assert "simulierten Jahren" not in glossary["VaR"]
    assert "über null, wird 0 % ausgewiesen" in glossary["VaR"]
    assert "vor Mandatsgebühren und vor Produktkosten (TER" in glossary["Erwartete Rendite"]
    assert "gewichtet nach der Wichtigkeit" not in glossary["Zielerreichung"]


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
        assert "keine Garantie" in text and "Haftung richtet sich nach dem" in text
