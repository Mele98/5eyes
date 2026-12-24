"""H-283 UX-05: statische Vertraege von ``risk-page-layout.js``.

Das Modul bricht auf der Risikoseite Fragebogen und Auswertung um, sobald die
Inhaltsbreite nicht fuer zwei Karten reicht, und laesst Kacheln, Ergebnisfelder,
Knopfzeile und Tabellenzellen umbrechen. Diese Tests halten fest, dass es
geladen und verpackt wird, nur die Risikoseite betrifft, reine Darstellung ist
und keine Schrift verkleinert. Das Verhalten im echten Browser (1024/1280/1366/
1920 px, Zoom, lange Bezeichnungen, Gegenprobe ohne horizontales Scrollen)
prueft ``test_livetest_h283_ux05_risk_page_width_ui.py``.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]
FRONTEND = BACKEND_ROOT.parent / "ares-desktop" / "frontend"
MODULE = FRONTEND / "risk-page-layout.js"


def _code() -> str:
    return "\n".join(line for line in MODULE.read_text(encoding="utf-8").splitlines()
                     if not line.lstrip().startswith("//"))


def _css() -> str:
    code = _code()
    block = code[code.index("var CSS = ''"):code.index("function byId")]
    return "".join(re.findall(r"'([^']*)'", block))


def test_module_is_loaded_and_packaged():
    loader = (FRONTEND / "desktop-api.js").read_text(encoding="utf-8")
    assert loader.count("script.src = './risk-page-layout.js';") == 1
    package = json.loads((BACKEND_ROOT.parent / "ares-desktop" / "package.json").read_text(encoding="utf-8"))
    assert "frontend/risk-page-layout.js" in package["build"]["files"]


def test_module_is_presentation_only():
    code = _code()
    assert "API." not in code and "fetch(" not in code and "XMLHttpRequest" not in code
    assert "localStorage" not in code and "sessionStorage" not in code
    assert "innerHTML" not in code and "insertAdjacentHTML" not in code


def test_rules_only_touch_the_risk_page_and_never_shrink_fonts():
    css = _css()
    rules = [rule for rule in css.split("}") if rule.strip()]
    assert rules
    for rule in rules:
        selectors = rule.split("{", 1)[0]
        for selector in selectors.split(","):
            assert selector.strip().startswith(("#page-rp", "#rp-evaluation-card", "#rp-eval-jump")), selector
    assert "font-size" not in css.replace("font-size:12px", ""), "keine Schriftverkleinerung"
    assert "zoom" not in css and "scale(" not in css


def test_wrap_and_jump_link_contract():
    code = _code()
    assert "var MIN_COLUMN_PX = 500;" in code
    assert "flex-wrap:wrap" in _css() and "overflow-wrap:anywhere" in _css()
    assert "'Zur Auswertung ↓'" in code and "link.href = '#rp-evaluation-card'" in code
    assert "rp-stacked" in code and "ResizeObserver" in code
