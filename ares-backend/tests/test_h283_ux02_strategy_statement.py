"""H-283 UX-02: statische Vertraege von ``strategy-statement.js``.

Das Review nennt eine Anlagestrategie nur mit passendem Strategieergebnis des
aktiven Mandats; ohne Ergebnis "Anlagestrategie noch nicht berechnet" und
getrennt "Risikoprofil: ...". Diese Tests halten fest, dass das Modul geladen
und verpackt wird, reine Darstellung ist und dass keine Stelle mehr den
Profilnamen des Risikoprofils als Strategie in ``sr-strategy-name`` schreibt.
Das Verhalten im echten Browser prueft
``test_livetest_h283_ux02_strategy_statement_ui.py``.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from monolith_source import read_monolith_bundle

BACKEND_ROOT = Path(__file__).resolve().parents[1]
FRONTEND = BACKEND_ROOT.parent / "ares-desktop" / "frontend"
MODULE = FRONTEND / "strategy-statement.js"


def _code() -> str:
    return "\n".join(line for line in MODULE.read_text(encoding="utf-8").splitlines()
                     if not line.lstrip().startswith("//"))


def test_module_is_loaded_and_packaged():
    loader = (FRONTEND / "desktop-api.js").read_text(encoding="utf-8")
    assert loader.count("script.src = './strategy-statement.js';") == 1
    package = json.loads((BACKEND_ROOT.parent / "ares-desktop" / "package.json").read_text(encoding="utf-8"))
    assert "frontend/strategy-statement.js" in package["build"]["files"]


def test_module_is_presentation_only():
    code = _code()
    assert "API." not in code and "fetch(" not in code and "XMLHttpRequest" not in code
    assert "localStorage" not in code and "sessionStorage" not in code
    assert "innerHTML" not in code and "insertAdjacentHTML" not in code


def test_strategy_only_from_matching_result_with_status():
    code = _code()
    assert "String(ta.mandate_id || '') !== String(mid)" in code
    assert "a.house_matrix_profile" in code
    for label in ("'Entwurf'", "'Veraltet – neu berechnen'", "'Freigegeben'", "'Anlagestrategie noch nicht berechnet'",
                  "'Zur Asset Allokation (Schritt 5)'", "'Neu berechnen'", "'Risikoprofil: '",
                  "'Planungshorizont (bis Endalter)'"):
        assert label in code, label
    assert "p.publication_status === 'PUBLISHED'" in code
    assert "ta.based_on_assessment_id" in code


def test_no_writer_names_the_risk_profile_as_strategy():
    bundle = read_monolith_bundle()  # enthaelt mandate-view.js (ausgelagerter Teil)
    writers = re.findall(r"(?:setText|txt)\('sr-strategy-name',[^;]*;", bundle)
    assert len(writers) == 3, writers
    for writer in writers:
        assert "final_profile" not in writer, writer
    assert "Planungshorizont</div>" in bundle and '"psk">Anlagehorizont</div>' not in bundle
