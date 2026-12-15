"""UX-06 (Oberflaechencheck 13.12.2026): Portfolio aus EINEM Zustand -- ohne Browser.

Die Zustandsregel (``AresPortfolioState.derive`` aus ``portfolio-state.js``)
laeuft echt in Node; dazu die Quelltext-Vertraege: Seitenbesuch ohne Lauf,
keine Nullposition in der Leerzeile, Kopf und Mehr-Menue aus derselben Regel.
Der Browserlauf steht in ``test_livetest_ux06_portfolio_one_state.py``.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess

import pytest

from tests.monolith_source import FRONTEND_DIR, read_monolith_bundle

SRC = (FRONTEND_DIR / "portfolio-state.js").read_text(encoding="utf-8")


def _derive(cases: list[dict]) -> list[dict]:
    if shutil.which("node") is None:
        pytest.skip("node not available")
    script = (
        "var window=globalThis;var document={readyState:'complete',getElementById:function(){return null;},"
        "querySelector:function(){return null;},addEventListener:function(){}};"
        "globalThis.setInterval=function(){return 0;};\n" + SRC
        + "\nprocess.stdout.write(JSON.stringify(" + json.dumps(cases)
        + ".map(function(c){if(c.universe==='__undef__')c.universe=undefined;return AresPortfolioState.derive(c);})));"
    )
    proc = subprocess.run(["node", "-"], input=script, capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


READY_U = {"state": "READY", "message": "ok"}


def test_one_rule_for_all_portfolio_states():
    out = _derive([
        {"mid": "M1", "allocationId": "", "universe": None},                                   # keine Strategie
        {"mid": "M1", "allocationId": "", "staleCause": "Wechselkurs USD geändert"},           # veraltet ohne Strategie
        {"mid": "M1", "allocationId": "A1", "staleCause": "Vermögen geändert",
         "recommendation": {"status": "Draft", "allocationId": "A1"}},                         # veraltet sticht Entwurf
        {"mid": "M1", "allocationId": "A1", "universe": {"state": "PRODUCT_UNIVERSE_NOT_CONFIGURED", "message": "Admin"}},
        {"mid": "M1", "allocationId": "A1", "universe": READY_U},                              # bereit
        {"mid": "M1", "allocationId": "A1", "universe": None},                                 # keine Aussage -> Lauf sperrt selbst
        {"mid": "M1", "allocationId": "A1", "universe": "__undef__"},                          # Bereitschaft noch offen
        {"mid": "M1", "allocationId": "A1", "universe": READY_U, "recommendation": {"status": "Draft", "allocationId": "A1"}},
        {"mid": "M1", "allocationId": "A2", "universe": READY_U, "recommendation": {"status": "Draft", "allocationId": "A1"}},
        {"mid": "M1", "allocationId": "A1", "recommendation": {"status": "Final", "allocationId": "A1"}},
        {"mid": "M1", "allocationId": "A1", "loading": True},
        {"mid": "", "allocationId": "A1"},
    ])
    assert [o["key"] for o in out] == [
        "no_strategy", "outdated", "outdated", "no_products", "ready", "ready", "loading",
        "draft", "ready", "final", "loading", "no_strategy"], out
    assert out[1]["cause"] == "Wechselkurs USD geändert" and out[3]["message"] == "Admin", out


def test_page_visit_reads_only_and_never_generates():
    bundle = read_monolith_bundle()
    go = bundle[bundle.index("if(p==='po')setTimeout("):][:120]
    assert "refreshPortfolioFromStoredState" not in go and "aresPoVisit" in go, go
    visit = SRC[SRC.index("async function visitPortfolio()"):SRC.index("// ------------------------------------------------------------ Einhaengen")]
    assert "loadCurrentAllocationResult(mid)" in visit and "loadCurrentRecommendationResult(mid)" in visit
    assert "/generate" not in SRC and "refreshPortfolioFromStoredState(" not in SRC
    assert not re.search(r"API\.(post|put|delete|fetch)\(", SRC)
    assert "innerHTML" not in SRC and "insertAdjacentHTML" not in SRC


def test_empty_row_has_no_zero_position_and_head_menu_share_one_rule():
    bundle = read_monolith_bundle()
    render = bundle[bundle.index("function renderPortfolioSections(positions){"):][:1400]
    empty = render[render.index("if(!items.length){"):render.index("return;", render.index("if(!items.length){"))]
    assert "formatRappen(0)" not in empty and "0%" not in empty and 'id="po-empty-hint"' in empty, empty
    guidance = (FRONTEND_DIR / "advisor-guidance.js").read_text(encoding="utf-8")
    sync = guidance[guidance.index("function syncFinalizeButton(){"):][:400]
    assert "AresPortfolioState.render()" in sync, sync
    assert 'button[x-click^="openImplementationRecipe"]' in SRC  # Mehr-Menue-Eintrag
    for key in ("no_strategy", "outdated", "no_products", "ready", "draft", "final"):
        assert key + ":" in SRC


def test_module_is_loaded_and_packaged():
    desktop = (FRONTEND_DIR / "desktop-api.js").read_text(encoding="utf-8")
    assert desktop.count("script.src = './portfolio-state.js';") == 1
    package = json.loads((FRONTEND_DIR.parent / "package.json").read_text(encoding="utf-8"))
    assert "frontend/portfolio-state.js" in package["build"]["files"]
    readiness = (FRONTEND_DIR / "universe-readiness.js").read_text(encoding="utf-8")
    assert "mandate: mandateReadiness" in readiness
