"""UX-07 (Oberflaechencheck 13.12.2026): Quelltext-Vertraege der Stammdaten-Aufgaben.

Browserlauf: ``test_livetest_ux07_stammdaten_tasks.py``.
"""
from __future__ import annotations

import json
import re

from tests.monolith_source import FRONTEND_DIR

SRC = (FRONTEND_DIR / "stammdaten-tasks.js").read_text(encoding="utf-8")
HUD = (FRONTEND_DIR / "hud-calm.js").read_text(encoding="utf-8")


def test_module_is_loaded_packaged_and_read_only():
    desktop = (FRONTEND_DIR / "desktop-api.js").read_text(encoding="utf-8")
    assert desktop.count("script.src = './stammdaten-tasks.js';") == 1
    package = json.loads((FRONTEND_DIR.parent / "package.json").read_text(encoding="utf-8"))
    assert "frontend/stammdaten-tasks.js" in package["build"]["files"]
    assert set(re.findall(r"API\.(get|post|put|delete|fetch)\(", SRC)) == {"get"}
    assert "innerHTML" not in SRC and "insertAdjacentHTML" not in SRC


def test_tasks_use_the_footer_rule_and_scope_split():
    assert "computeStammdatenCompleteness" in SRC  # dieselbe Regel wie die Fusszeile
    for label, field in (("Kanton", "es-canton"), ("Zivilstand", "es-civil"), ("Geburtsdatum", "es-dob")):
        assert f"'{label}': '{field}'" in SRC
    assert "=== 'tenant'" in SRC and "Administration: Firmenangaben fehlen. Abschluss gesperrt." in SRC
    assert "role() === 'admin'" in SRC  # Adminaktion nur fuer die Rolle admin
    assert "body.hc-talk #sd-next-tasks{display:none!important}" in SRC  # nicht im Kundengespraech


def test_findings_details_are_marked_internal_for_talk_mode():
    # Codex H-287 (#1046 x #1051): das <details> mit "Alle Gruende anzeigen" hebelte die
    # lageabhaengigen Ausblend-Selektoren des Kundengespraechs aus. Die Liste traegt
    # deshalb das Attribut, nach dem hud-calm.js (P2-6) im Gespraech ausblendet.
    assert SRC.count("det.setAttribute('data-internal-block', 'findings');") == 1
    wrap = SRC[SRC.index("det.id = 'sd-findings-details';"):SRC.index("det.appendChild(list);")]
    assert "data-internal-block" in wrap  # vor dem Einhaengen der Liste gesetzt


def test_egress_banner_reserves_a_details_button():
    assert "#pg-egress-banner{padding-right:104px!important}" in HUD
    assert "t.id = 'hc-egress-toggle';" in HUD and "position:absolute;top:4px;right:10px" in HUD
