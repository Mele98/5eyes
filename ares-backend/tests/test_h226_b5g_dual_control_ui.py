"""H-226 B5g: Bedienoberflaeche der Vier-Augen-Entscheide (C-H260-01).

Statische Vertraege des Moduls ``dual-control.js``:

* eingebunden und paketiert; nur DOM-APIs (kein innerHTML, keine Inline-Handler);
* die Maske nennt nie einen Akteur -- weder Antrag noch Entscheid senden
  ``requested_by``/``approved_by``/``user_id``; es zaehlt das angemeldete Konto;
* jede Aktion der Maske ist eine registrierte Server-Aktion und umgekehrt;
* jeder Sperrcode der Vier-Augen-Regeln hat einen verstaendlichen Text;
* die Feldhoheits-Auswahl ist genau die Obergrenze des Servers.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from services import dual_control, integration_kernel
from tests.monolith_source import read_monolith_bundle

ROOT = Path(__file__).resolve().parents[2] / "ares-desktop"
MODULE = (ROOT / "frontend" / "dual-control.js").read_text(encoding="utf-8")
HTML = read_monolith_bundle()
CODE = MODULE.split("*/", 1)[1]  # ohne Kopfkommentar


def _actions_in_module() -> set[str]:
    block = MODULE.split("var ACTIONS = {", 1)[1].split("\n  };", 1)[0]
    return set(re.findall(r"^    ([a-z_]+): \{", block, re.M))


def test_module_is_included_and_packaged():
    assert '<script src="./dual-control.js"></script>' in HTML
    files = json.loads((ROOT / "package.json").read_text("utf-8"))["build"]["files"]
    assert "frontend/dual-control.js" in files


def test_module_uses_dom_apis_only():
    assert "innerHTML" not in CODE and "insertAdjacentHTML" not in CODE and "outerHTML" not in CODE
    assert not re.search(r"\bon[a-z]+\s*=", CODE)
    assert "eval(" not in CODE and "new Function" not in CODE
    assert "confirm(" not in CODE and "alert(" not in CODE  # Bestaetigung in der Maske, kein Browser-Dialog


def test_no_actor_is_ever_sent():
    for word in ("requested_by:", "approved_by:", "decided_by:", "user_id:", "'requested_by'", '"approved_by"'):
        assert word not in MODULE, word
    assert "API.post('/admin/dual-control/requests', {action: select.value," in MODULE
    assert "'/' + verb, {})" in MODULE


def test_actions_match_the_server_registry():
    import services.currency.fx_rate_change  # noqa: F401  (registriert fx_rate_change)
    import services.event_delivery  # noqa: F401  (registriert die Webhook-Aktionen)
    import services.market_data.daily_series_discard  # noqa: F401  (H-337 P2-5)
    import services.nav_history_import  # noqa: F401  (D1-6, Antrag beim Einreichen)

    assert _actions_in_module() == set(dual_control.ACTIONS)


def test_every_dual_control_block_has_a_text():
    from core.reason_codes import ReasonCode

    codes = {c.value for c in ReasonCode if c.value.startswith("DUAL_CONTROL_")} | {"KEY_DUAL_CONTROL_UNDEFINED"}
    missing = sorted(code for code in codes if f"{code}:" not in MODULE)
    assert not missing, missing


def test_field_authority_choices_are_the_server_ceiling():
    block = MODULE.split("['field', 'Feld', 'select', [", 1)[1].split("]]", 1)[0]
    fields = re.findall(r"'([a-z_]+)'", block)
    assert tuple(fields) == integration_kernel.CLIENT_WRITABLE_FIELDS
