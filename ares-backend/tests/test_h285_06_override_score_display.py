"""H285-06: Nach einer Übersteuerung (berechnet 4/10 «Defensiv» -> 10/10 «Aktien»)
zeigte die Auswertung den übersteuerten Wert als «Berechneter Score: 10/10
(Aktien)» und als «MIN aus Fähigkeit und Bereitschaft»; gespeichert blieb
``final_score_x10 = 40``.

Fix: ``risk-score-display.js`` leitet berechnet (final_*) und wirksam
(override_*) getrennt ab und beschriftet beide. Hier: Verträge des Moduls und
seine echten Funktionen in Node. Das Verhalten im Browser prüft
``test_livetest_h285_06_override_score_ui.py``.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests import monolith_risk_js as risk_js
from tests.monolith_source import read_monolith_bundle

BACKEND_ROOT = Path(__file__).resolve().parents[1]
FRONTEND = BACKEND_ROOT.parent / "ares-desktop" / "frontend"
MODULE = FRONTEND / "risk-score-display.js"

# Fall des Befunds (Kundin «Rita Risiko»).
SAVED = {
    "id": "ra-1", "mandate_id": "m-1",
    "risk_capacity_score_x10": 40, "risk_willingness_score_x10": 100,
    "final_score_x10": 40, "final_profile": "Defensiv",
    "is_overridden": 1, "override_score_x10": 100, "override_profile": "Aktien",
}
PLAIN = {**SAVED, "is_overridden": 0, "override_score_x10": None, "override_profile": None}
PREVIEW = {"capScore": 40, "willScore": 100, "finalScore": 40, "finalProfile": "Defensiv"}


def _code() -> str:
    return "\n".join(line for line in MODULE.read_text(encoding="utf-8").splitlines()
                     if not line.lstrip().startswith(("//", "*", "/*")))


def _run(cases: dict) -> dict:
    bundle = read_monolith_bundle()
    script = (
        "var window = {};\n"
        + risk_js._function(bundle, "function formatRiskScoreTen(") + "\n"
        + MODULE.read_text(encoding="utf-8")
        + "\nvar D = window.AresRiskScoreDisplay; var cases = " + json.dumps(cases) + "; var out = {};\n"
        + "Object.keys(cases).forEach(function (k) { var c = cases[k]; var v = D.view(c.result, c.ctx || null);\n"
        + "  out[k] = {view: v, texts: D.texts(v, c.ctx || {}), label: c.result.capScore == null ? D.currentLabel(c.result) : null}; });\n"
        + "out.__none = {view: D.view(null, null), label: D.currentLabel(null)};\n"
        + "process.stdout.write(JSON.stringify(out));\n"
    )
    return json.loads(risk_js.run_node(script))


@pytest.fixture(scope="module")
def shown() -> dict:
    if risk_js.NODE is None:
        pytest.skip("node nicht installiert")
    return _run({
        "overridden": {"result": SAVED},
        "plain": {"result": PLAIN},
        "plain_fzk": {"result": PLAIN, "ctx": {"fzk": True}},
        "preview_plain": {"result": PREVIEW, "ctx": {"saved": PLAIN, "dirty": False}},
        "preview_in_sync": {"result": PREVIEW, "ctx": {"saved": SAVED, "dirty": False}},
        "preview_dirty": {"result": {**PREVIEW, "finalScore": 60, "finalProfile": "Ausgewogen", "capScore": 60},
                          "ctx": {"saved": SAVED, "dirty": True}},
        "preview_changed_inputs": {"result": {**PREVIEW, "finalScore": 45, "finalProfile": "Ausgewogen"},
                                   "ctx": {"saved": SAVED, "dirty": False}},
        "legacy_flag_without_score": {"result": {**SAVED, "override_score_x10": None, "override_profile": None}},
    })


def test_module_is_loaded_and_packaged():
    loader = (FRONTEND / "desktop-api.js").read_text(encoding="utf-8")
    assert loader.count("script.src = './risk-score-display.js';") == 1
    package = json.loads((BACKEND_ROOT.parent / "ares-desktop" / "package.json").read_text(encoding="utf-8"))
    assert "frontend/risk-score-display.js" in package["build"]["files"]


def test_module_is_presentation_only():
    code = _code()
    assert "API." not in code and "fetch(" not in code and "XMLHttpRequest" not in code
    assert "localStorage" not in code and "sessionStorage" not in code
    assert "innerHTML" not in code and "insertAdjacentHTML" not in code
    # keine eigene Profil-/Score-Berechnung: nur gespeicherte bzw. Vorschau-Werte
    assert "Math." not in code and "toFixed" not in code


def test_module_meets_the_global_frontend_rules():
    """Das Modul wird ueber desktop-api.js geladen (nicht ueber ares.html) und liegt
    damit ausserhalb der Bundle-Waechter -- deren Regeln gelten hier direkt."""
    import re

    code = _code()
    assert not re.search(r"\b(alert|confirm|prompt)\s*\(", code)  # keine nativen Dialoge
    assert "CHF" not in code and "EUR" not in code  # keine Waehrungsliterale
    # echte Umlaute in sichtbaren Texten (keine Umschrift)
    assert not re.search(r"(ueber|fuer|Faehig|faehig|zaehl|gewaehl|Aenderung|bestaetig)", code), code
    # keine Schrift unter 12px
    assert all(int(size) >= 12 for size in re.findall(r"font-size:(\d+)px", code))


def test_monolith_no_longer_labels_the_override_as_calculated():
    bundle = read_monolith_bundle()
    assert "AresRiskScoreDisplay.render(result" in bundle
    assert "AresRiskScoreDisplay.currentLabel(risk)" in bundle
    # Ursache des Befunds: übersteuerter Wert als «final»/«berechnet» ausgegeben.
    assert "result.override_score_x10!=null?result.override_score_x10:result.final_score_x10" not in bundle
    assert "normalized.finalScore" not in bundle and "normalized.finalProfile" not in bundle
    assert "'Berechneter Score: <strong style=\"color:var(--n8)\">' + formatRiskScoreTen(" not in bundle
    assert "' (Override aktiv)'" not in bundle


def test_overridden_profile_shows_calculated_and_effective_separately(shown):
    v, t = shown["overridden"]["view"], shown["overridden"]["texts"]
    assert (v["calculatedScore"], v["calculatedProfile"]) == (40, "Defensiv")
    assert (v["effectiveScore"], v["effectiveProfile"]) == (100, "Aktien")
    assert v["overridden"] is True and v["pending"] is False
    assert t["scoreLine"] == [["Berechneter Score", "4/10", "Defensiv"], ["Übersteuert auf", "10/10", "Aktien"]]
    assert t["frameLabel"] == "Finaler Rahmen (übersteuert)"
    assert t["frameValue"] == "Aktien (10/10)"
    assert t["frameNote"] == ("Manuell übersteuert. Berechnet (MIN aus Fähigkeit und Bereitschaft): "
                              "Defensiv (4/10).")
    assert t["scores"] == [["Risikofähigkeit", "4/10"], ["Risikobereitschaft", "10/10"],
                           ["Berechneter Score", "4/10"], ["Übersteuert auf", "10/10"]]
    assert "Defensiv (4/10)" in t["rule"] and "Aktien (10/10)" in t["rule"] and "protokolliert" in t["rule"]
    # Der übersteuerte Wert steht nie unter einer «berechnet»/«MIN»-Beschriftung.
    assert not any(label.startswith("Berechneter") and value == "10/10" for label, value, _ in t["scoreLine"])
    assert "MIN aus Fähigkeit und Bereitschaft bestimmt die Leitplanke" not in t["frameNote"]
    assert shown["overridden"]["label"] == "4/10 – Defensiv · übersteuert auf 10/10 – Aktien"


def test_not_overridden_profile_keeps_the_previous_wording(shown):
    v, t = shown["plain"]["view"], shown["plain"]["texts"]
    assert v["overridden"] is False and (v["effectiveScore"], v["effectiveProfile"]) == (40, "Defensiv")
    assert t["frameLabel"] == "Finaler Rahmen" and t["frameValue"] == "Defensiv (4/10)"
    assert t["frameNote"] == "MIN aus Fähigkeit und Bereitschaft bestimmt die Leitplanke."
    assert t["scores"][-1] == ["Finaler Score", "4/10"]
    assert t["rule"].startswith("Wichtig: Final zählt immer der tiefere Wert")
    assert t["scoreLine"] == [["Berechneter Score", "4/10", "Defensiv"]]
    assert shown["plain_fzk"]["texts"]["frameNote"].endswith(" FZK-Cap aktiv: max. 7.5/10.")
    assert shown["plain"]["label"] == "4/10 – Defensiv"
    assert shown["preview_plain"]["texts"] == t


def test_preview_does_not_hide_a_saved_override(shown):
    """Die Live-Vorschau kennt keine Übersteuerung -- die gespeicherte bleibt sichtbar."""
    v, t = shown["preview_in_sync"]["view"], shown["preview_in_sync"]["texts"]
    assert v["overridden"] is True and v["pending"] is False
    assert t == shown["overridden"]["texts"]


@pytest.mark.parametrize("case, calculated", [("preview_dirty", ("6/10", "Ausgewogen")),
                                              ("preview_changed_inputs", ("4.5/10", "Ausgewogen"))])
def test_unsaved_preview_next_to_a_saved_override_is_labelled(shown, case, calculated):
    v, t = shown[case]["view"], shown[case]["texts"]
    assert v["overridden"] is True and v["pending"] is True
    assert t["frameLabel"] == "Berechneter Rahmen (Vorschau)"
    assert t["frameValue"] == f"{calculated[1]} ({calculated[0]})"
    assert t["scoreLine"] == [["Berechneter Score (Vorschau)", calculated[0], calculated[1]],
                              ["Gespeicherte Übersteuerung", "10/10", "Aktien"]]
    assert "Gespeichert und wirksam ist die Übersteuerung auf Aktien (10/10)." in t["frameNote"]
    assert "noch nicht gespeichert" in t["rule"]


def test_override_flag_without_stored_override_score_is_not_invented(shown):
    v = shown["legacy_flag_without_score"]["view"]
    assert v["overridden"] is False and (v["effectiveScore"], v["effectiveProfile"]) == (40, "Defensiv")
    assert shown["__none"] == {"view": None, "label": "7/10 – Nicht definiert"}
