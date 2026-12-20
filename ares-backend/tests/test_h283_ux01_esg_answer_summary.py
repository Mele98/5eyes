"""H-283 UX-01: statische Vertraege von ``esg-answer-summary.js``.

Das Modul zeigt in den Stammdaten die mandatsgebundene Nachhaltigkeits-
Kundenantwort getrennt von den Strategie-Voreinstellungen. Diese Tests halten
fest, dass es geladen und verpackt wird, nur liest (kein Schreibaufruf, keine
HTML-Einfuegestelle), alle Zustaende benennt und jede Antwort an Mandat und
Ladezaehler bindet. Das Verhalten im echten Browser (inkl. Rennen beim
Kundenwechsel) prueft ``test_livetest_h283_ux01_esg_answer_ui.py``.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from monolith_source import read_monolith_bundle

BACKEND_ROOT = Path(__file__).resolve().parents[1]
FRONTEND = BACKEND_ROOT.parent / "ares-desktop" / "frontend"
MODULE = FRONTEND / "esg-answer-summary.js"


def _source() -> str:
    return MODULE.read_text(encoding="utf-8")


def _code() -> str:
    return "\n".join(line for line in _source().splitlines() if not line.lstrip().startswith("//"))


def test_module_is_loaded_and_packaged():
    loader = (FRONTEND / "desktop-api.js").read_text(encoding="utf-8")
    assert loader.count("script.src = './esg-answer-summary.js';") == 1
    package = json.loads((BACKEND_ROOT.parent / "ares-desktop" / "package.json").read_text(encoding="utf-8"))
    assert "frontend/esg-answer-summary.js" in package["build"]["files"]


def test_module_only_reads_and_uses_no_html_sinks():
    code = _code()
    assert re.findall(r"API\.(\w+)\(", code) == ["get"]
    assert "/sustainability-preferences'" in code
    assert "fetch(" not in code and "XMLHttpRequest" not in code
    assert "localStorage" not in code and "sessionStorage" not in code
    assert "innerHTML" not in code and "insertAdjacentHTML" not in code


def test_all_states_are_named_and_no_answer_is_not_no():
    src = _source()
    for text in ("Wird geladen …", "Nicht verfügbar", "Erneut laden", "Noch nicht erhoben", "Zum Risikoprofil",
                 "'Keine Angabe'", "'Nicht relevant'", "'Relevant'", "Strategie-Voreinstellungen"):
        assert text in src, text
    assert "Keine ESG-Präferenz" not in _code()
    # Der Server-Antwortzustand (answer_state) bestimmt die Anzeige, "veraltet"/"nicht lesbar" kommen dazu.
    assert "st.answer_state" in src and "'stale'" in src and "'unreadable'" in src


def test_late_answers_are_bound_to_mandate_and_load_counter():
    code = _code()
    assert code.count("seq !== view.seq || String(activeMid() || '') !== String(mid)") == 2
    assert "view.seq++" in code  # Mandatswechsel (aresResetMandateView) entwertet laufende Antworten
    for hook in ("renderAllocationPreferenceSummary", "aresResetMandateView", "loadClientById", "go", "sustSave"):
        assert f"wrap('{hook}'" in code, hook


def test_strategy_preset_chip_no_longer_reads_as_customer_answer():
    bundle = read_monolith_bundle()
    start = bundle.index("function renderAllocationPreferenceSummary(prefs)")
    body = bundle[start:bundle.index("function collectAllocationPreferencesFromUI", start)]
    assert "none:'ESG-Filter: keiner'" in body and "Keine ESG-Präferenz" not in body
    start = bundle.index("function initPrefSummaryText()")
    text = bundle[start:bundle.index("function initDomLayout()", start)]
    assert "Schritt 4" in text and "Nächster Fachschritt in Asset Allokation" not in text
