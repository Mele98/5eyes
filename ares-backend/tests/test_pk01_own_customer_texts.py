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
Klartext und keinen Firmennamen. Normalisierung: NFKC, casefold, ä/ö/ü/ß ->
ae/oe/ue/ss, Woerter = ``[a-z0-9]+``, mit einem Leerzeichen verbunden. Damit
treffen auch ASCII-Umschrift, andere Gross-/Kleinschreibung, Zeilenumbrueche,
Satzzeichen und Python-Stringverkettung.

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
# API-Meldungen) -- auch Test-Pins duerfen keinen fremden Wortlaut tragen.
SCAN_ROOTS = (
    BACKEND / "services",
    BACKEND / "core",
    BACKEND / "jurisdictions",
    BACKEND / "routers",
    BACKEND / "schemas",
    BACKEND / "tests",
    REPO / "ares-desktop" / "frontend",
)
SCAN_SUFFIXES = {".py", ".js", ".mjs", ".ts", ".tsx", ".html", ".json", ".yaml", ".yml", ".txt", ".md", ".css"}
SKIP_PARTS = {"node_modules", "vendor", "dist", "build", "__pycache__", ".pytest_cache"}


def _tokens(text: str) -> list[str]:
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
        texts += [st.with_reference_currency(p, currency) for p in st.INVESTITIONSANSATZ_TEXT]
        texts += [st.with_reference_currency(p, currency) for p in st.ANLAGEUNIVERSUM_OUTRO]
    texts += [f"{label}: {text}" for label, text in st.KENNZAHLEN_DEFINITIONS]
    offenders = [(t[:60], _hits(t)[:2]) for t in texts if _hits(t)]
    assert offenders == []


def test_every_mandate_jurisdiction_and_glossary_variant_is_own_wording():
    from services.pdf.components import static_texts as st

    texts = []
    for mandate_type in _MANDATE_TYPES:
        texts += st.zusammenfassung_paragraphs(mandate_type)
        for jurisdiction in _JURISDICTIONS:
            texts += st.disclaimer_paragraphs(mandate_type, jurisdiction)
    for cost in (None, "gross_before_mandate_fees", "net_of_mandate_fees"):
        for tail in (None, "tail", "partial", "lognormal", "unknown"):
            texts += [f"{label}: {text}" for label, text in st.kennzahlen_definitions(cost, tail_state=tail)]
    offenders = [(t[:60], _hits(t)[:2]) for t in texts if _hits(t)]
    assert offenders == []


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
    """Die mit PK-01 neu geschriebenen Texte."""
    from services.pdf.components import static_texts as st

    texts = [st.COVER_TAGLINE, st.ANLAGEUNIVERSUM_INTRO, *st.ANLAGEUNIVERSUM_BULLETS,
             *st.INVESTITIONSANSATZ_TEXT, *st.ANLAGEUNIVERSUM_OUTRO]
    for mandate_type in _MANDATE_TYPES:
        texts += st.zusammenfassung_paragraphs(mandate_type)
        for jurisdiction in _JURISDICTIONS:
            texts += st.disclaimer_paragraphs(mandate_type, jurisdiction)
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
