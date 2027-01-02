"""PK-33: Desktop-Modul ``mandate-fee-agreement.js`` (Gebuehrenvereinbarung des Mandats).

Statisch: einmal geladen (nach dem Hauptteil mit ``go``), verpackt, eigenes
Budget, keine HTML-Einfuegestellen, keine Kundentexte im JavaScript (alle Texte
kommen von ``GET /mandate-fee-agreements/terms`` bzw. aus den Antworten des
Servers). Verhalten: G5 (Chromium gegen isolierten Server, Bilder im PR).
"""
from __future__ import annotations

import re
from pathlib import Path

from tests.monolith_source import read_monolith_bundle

REPO_ROOT = Path(__file__).resolve().parents[2]
FRONTEND = REPO_ROOT / "ares-desktop" / "frontend"
MODULE = FRONTEND / "mandate-fee-agreement.js"
PACKAGE_JSON = REPO_ROOT / "ares-desktop" / "package.json"
# Eigenes Budget des Moduls (gemessen, LF): nicht anheben, Logik aufteilen.
MODULE_MAX_LINES = 182
MODULE_MAX_BYTES = 11121
# Literale mit Leerzeichen, die kein Text sind (Direktive, CSS-Klassen).
CODE_LITERALS = {"use strict", "btn btn-sm"}
TAG = '<script src="./mandate-fee-agreement.js"></script>'


def _source() -> str:
    return MODULE.read_text(encoding="utf-8")


def test_module_is_loaded_once_after_go_and_packaged():
    html = read_monolith_bundle()
    assert html.count(TAG) == 1
    assert html.index(TAG) > html.index("async function go(p,b){")
    assert '"frontend/mandate-fee-agreement.js"' in PACKAGE_JSON.read_text(encoding="utf-8")


def test_module_stays_within_its_budget():
    data = MODULE.read_bytes().replace(b"\r\n", b"\n")
    assert len(data.splitlines()) <= MODULE_MAX_LINES
    assert len(data) <= MODULE_MAX_BYTES


def test_no_html_injection_sinks_or_inline_handlers():
    src = _source()
    for sink in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(", "new Function"):
        assert sink not in src, sink
    assert "onclick=" not in src and "setAttribute('on" not in src


def _code_without_comments(src: str) -> str:
    return "\n".join(line for line in src.splitlines() if not line.lstrip().startswith("//"))


def test_no_customer_text_literals_in_javascript():
    """Kein Wort Kundentext im Code: String-Literale sind nur Bezeichner, Pfade,
    CSS und Satzzeichen. Jede Beschriftung kommt vom Server (core.customer_terms)."""
    code = _code_without_comments(_source())
    literals = re.findall(r"'((?:[^'\\\n]|\\.)*)'", code)
    assert literals, "Parser fand keine Literale"
    for lit in literals:
        if lit in CODE_LITERALS:
            continue
        assert not re.search(r"[äöüÄÖÜß«»]", lit), lit
        assert not re.search(r"[A-Za-z]{2,}\s+[A-Za-z]{2,}", lit), lit  # keine Wortfolge (Satz)
        assert not re.fullmatch(r"[A-Z][a-z]{3,}", lit), lit  # kein deutsches Einzelwort
    assert '"' not in re.sub(r"'(?:[^'\\\n]|\\.)*'", "", code)  # keine zweite Literal-Art


def test_texts_and_actions_go_through_the_server():
    src = _source()
    assert "/mandate-fee-agreements/terms" in src
    for action in ("approve", "reject", "withdraw"):
        assert f"'{action}'" in src
    # Kein Vertrags- oder Vorlagenweg (Owner: Ares erstellt keine Vorlage).
    lowered = src.lower()
    for word in ("template", "vorlage", "vertrag", "contract", "pdf"):
        assert word not in _code_without_comments(lowered), word
    # Anzeige der Gebuehren: fertige Zeilen vom Server, keine Rechnung im Modul.
    assert "fees.base_lines" in src and "fees.tier_lines" in src  # PK-33c: Staffel als eigener Abschnitt
    # PK-33c (A1197b P3-3): Pruefwerte nur gekuerzt in <details>, Nachweis einmal,
    # Ablage-Referenz getrennt, «unterzeichnete Vereinbarung» nur mit gewaehltem Dokument.
    assert "content_sha256" not in src and "document_sha256" not in src and "integrity_text" not in src
    assert "h('details',{},[h('summary',{text:L('checksums')}),it.checksums_text])" in src
    assert "client_evidence_text" not in src and "kv(L('evidence_reference'),it.reference_text)" in src
    assert "select('evidence_kind',pairs('evidence_kinds'),'meeting_minutes')" in src
    assert "value=ev.target.value?'signed_agreement':'meeting_minutes'" in src
    assert not re.search(r"\*\s*100|/\s*100\b|toFixed\(", src)
