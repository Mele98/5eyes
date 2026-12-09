"""H-211: ruhige Oberflaeche -- statische Vertraege des Darstellungsmoduls.

``ares-desktop/frontend/hud-calm.js`` ordnet die Oberflaeche (Kontomenue,
Schrittnamen, Ein-Zeilen-Hinweis, doppelte Knoepfe, eingeklappte Ablage,
kleine Register). Diese Tests halten fest, dass das Modul geladen und
verpackt wird, nur Darstellung ist (keine API-Aufrufe, keine Fachlogik) und
genau die Knoepfe umhaengt, die es dokumentiert. Das Verhalten im echten
Browser prueft ``test_livetest_h211_hud_calm_ui.py``.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from monolith_source import read_monolith_bundle

BACKEND_ROOT = Path(__file__).resolve().parents[1]
FRONTEND = BACKEND_ROOT.parent / "ares-desktop" / "frontend"
MODULE = FRONTEND / "hud-calm.js"


def _source() -> str:
    return MODULE.read_text(encoding="utf-8")


def test_module_is_loaded_and_packaged():
    loader = (FRONTEND / "desktop-api.js").read_text(encoding="utf-8")
    assert loader.count("script.src = './hud-calm.js';") == 1
    package = json.loads((BACKEND_ROOT.parent / "ares-desktop" / "package.json").read_text(encoding="utf-8"))
    assert "frontend/hud-calm.js" in package["build"]["files"]


def test_module_is_presentation_only():
    source = _source()
    assert "API." not in source and "fetch(" not in source and "XMLHttpRequest" not in source
    assert "localStorage" not in source and "sessionStorage" not in source
    # entfernt nie Knoepfe, haengt sie nur um bzw. blendet Duplikate aus
    assert ".remove()" not in source and "removeChild" not in source
    assert "innerHTML" not in source


def test_account_menu_moves_exactly_the_documented_buttons():
    source = _source()
    match = re.search(r"var MENU_ITEMS = \[([^\]]*)\]", source)
    assert match, "MENU_ITEMS fehlt"
    items = re.findall(r"'([^']+)'", match.group(1))
    assert items == ["btn-theme-toggle", "btn-2fa", "btn-cal-feed", "btn-logout"]
    html = read_monolith_bundle()
    for item in items:
        assert f'id="{item}"' in html, item
    # Aktualisieren, Ansicht, + Mandat und rollenabhaengige Knoepfe bleiben sichtbar
    for keep in ("btn-mask-refresh", "btn-presentation-mode-toggle", "btn-admin-open", "btn-prov", "btn-team"):
        assert keep not in items
    # die Freigabe-Inbox der Pruefperson bleibt in der Kopfzeile
    assert "btn-publication-inbox" in source


def test_duplicate_rule_only_hides_buttons_that_exist_twice():
    source = _source()
    assert "footerClicks[oc]" in source  # "Weiter" nur, wenn die Fusszeile denselben Klick hat
    html = read_monolith_bundle()
    # die Cashflow-Erfassung bleibt in den Karten erreichbar
    for oc, card_label in (("openNewCashflow('Income')", "+ Zufluss"), ("openNewCashflow('Expense')", "+ Abfluss"),
                           ("om('m-nz')", "+ Ziel")):
        assert f'x-click="{oc}">{card_label}' in html, oc


def test_small_register_threshold_and_empty_search_keep_list_visible():
    source = _source()
    assert "var SMALL_REGISTER = 15;" in source
    assert "window.registerShowAll = true;" in source and "window.applyRegisterView();" in source
    html = read_monolith_bundle()
    assert re.search(r"^var registerShowAll = false;", html, re.M), "registerShowAll muss global (var) bleiben"
    assert "function applyRegisterView()" in html


def test_review_hides_only_empty_kpis_without_strategy():
    source = _source()
    assert '#rv-hero[data-rv-mask="none"]' in source
    html = read_monolith_bundle()
    assert "hero.dataset.rvMask='none';" in html


def test_client_conversation_mode_hides_other_clients_and_is_never_persisted():
    source = _source()
    assert "var TALK_ROLES = ['advisor', 'admin'];" in source
    css_rule = source[source.index("// 8. Kundengespraech"):source.index("// 4. doppelte Knoepfe")]
    for hidden in (".layout>.sidebar", "#pg-egress-banner", "#btn-user-menu", "#btn-admin-open", ".ph-more"):
        assert hidden in css_rule, hidden
    # nie gespeichert (kein Storage im Modul, siehe test_module_is_presentation_only) und
    # beim Verlust der Rolle/Abmelden zurueck in den Arbeitsmodus
    assert "if (!allowed && document.body.classList.contains('hc-talk')) setTalk(false);" in source
