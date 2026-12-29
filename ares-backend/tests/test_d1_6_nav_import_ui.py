"""D1-6 (H-328 P0-2a): Bedienoberflaeche «NAV-Historie eigener Fonds».

Statische Vertraege des Moduls ``nav-import.js`` (eigenes Modul neben dem
Monolithen, Muster ``dual-control.js``):

* eingebunden und paketiert; nur DOM-APIs (kein innerHTML, keine Inline-Handler);
* die Maske sendet nie einen Mandanten oder Akteur -- es zaehlt die Anmeldung;
* Probelauf und Einreichen rufen genau die Endpunkte des Servers, Einreichen mit
  Idempotency-Key;
* der Pruefbericht zeigt den Klartext des Servers, nie den internen Code;
* Auswahllisten entsprechen den Werten des Servers.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from models.nav_history import NAV_FREQUENCIES, NAV_RETURN_BASES
from routers.nav_history import router
from tests.monolith_source import read_monolith_bundle

ROOT = Path(__file__).resolve().parents[2] / "ares-desktop"
MODULE = (ROOT / "frontend" / "nav-import.js").read_text(encoding="utf-8")
HTML = read_monolith_bundle()
CODE = MODULE.split("*/", 1)[1]


def test_module_is_included_and_packaged():
    assert '<script src="./nav-import.js"></script>' in HTML
    files = json.loads((ROOT / "package.json").read_text("utf-8"))["build"]["files"]
    assert "frontend/nav-import.js" in files


def test_module_uses_dom_apis_only():
    assert "innerHTML" not in CODE and "insertAdjacentHTML" not in CODE and "outerHTML" not in CODE
    assert not re.search(r"\bon[a-z]+\s*=", CODE)
    assert "eval(" not in CODE and "new Function" not in CODE
    assert "confirm(" not in CODE and "alert(" not in CODE


def test_no_tenant_or_actor_is_sent():
    for word in ("tenant_id", "submitted_by:", "approved_by:", "user_id"):
        assert word not in CODE.split("function renderImports", 1)[0], word


def test_calls_the_server_endpoints():
    paths = {route.path for route in router.routes}
    for suffix in ("/dry-run/csv", "/imports/csv", "/imports", "/series", "/template.csv",
                   "/series/{series_id}/export.csv"):
        assert f"/nav-history/v1{suffix}" in paths, suffix
    assert "postForm(BASE + '/dry-run/csv', payload())" in MODULE
    assert "postForm(BASE + '/imports/csv', payload(), pendingKey)" in MODULE
    assert "headers['Idempotency-Key'] = idempotencyKey" in MODULE
    assert "'/admin/dual-control/requests/' + encodeURIComponent(item.dual_control_request_id) + '/' + verb" in MODULE


def test_report_shows_plain_text_never_codes():
    block = MODULE.split("function renderReport", 1)[1].split("function renderForm", 1)[0]
    assert "i.message" in block and "i.code" not in block and "reason_code" not in MODULE


def test_choices_match_the_server():
    # A1184b P2-B: die Maske fuehrt keine eigenen Listen; sie holt Basis, Angabe und Rhythmus
    # von GET /nav-history/v1/terms (core/customer_terms.py). Die Werte dort sind die des Modells.
    from routers.nav_history import terms

    data = terms(user=None)
    assert tuple(k for k, _ in data["frequencies"]) == NAV_FREQUENCIES
    assert tuple(k for k, _ in data["return_bases"]) == tuple(reversed(NAV_RETURN_BASES))
    assert "/nav-history/v1/terms" in {route.path for route in router.routes}
    assert "API.get(BASE + '/terms')" in MODULE
    assert not re.search(r"\bvar\s+(BASES|COMPLETE|FREQUENCIES)\b", MODULE)
