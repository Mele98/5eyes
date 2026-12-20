"""H-210: Arbeitsbereich pro Rolle -- Tabelle der Oberflaeche gegen die Server-Routen.

``ares-desktop/frontend/role-workspaces.js`` legt fest, welche Rolle welche
Admin-Bereiche sieht und welche Endpunkte ein Bereich nutzt. Vertraege:

1. Jeder Admin-Bereich in ``ares.html`` (``asec-*``/``sec-*``) steht in der
   Tabelle und umgekehrt -- ein neuer Bereich ist rot, bis er einer Rolle
   zugeordnet ist.
2. Nie etwas anbieten, was der Server verbietet: jede Rolle eines Bereichs
   besteht die Rollenpruefung (``require_*``) jedes Endpunkts des Bereichs
   (echte Routen aus ``main.app``, echte Guard-Funktionen, Tier 1).
3. Erwartete Zuordnung: PM/CIO erreicht Kapitalmarktannahmen, Jurisdiktionen
   und IC-Freigabe; Berater/Lesend/Pruefperson/Kunde sehen keine
   Administration; der Admin sieht den nur dem Betreiber erlaubten
   Schattenvergleich nicht.
4. Admin-only-Aktionen in geteilten Bereichen sind wirklich admin-only.
"""
from __future__ import annotations

import inspect
import json
import re
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from main import app  # noqa: E402
from monolith_source import read_monolith_bundle  # noqa: E402

FRONTEND = BACKEND_ROOT.parent / "ares-desktop" / "frontend"
MODULE = FRONTEND / "role-workspaces.js"
ALL_ROLES = ("admin", "advisor", "readonly", "portfolio_management", "compliance_reviewer", "super_admin", "client")
_IDENTITY = {"get_current_user", "get_current_tenant_id"}


def _table() -> dict:
    text = MODULE.read_text(encoding="utf-8")
    block = text.split("/* ROLE-WORKSPACES-BEGIN */", 1)[1].split("/* ROLE-WORKSPACES-END */", 1)[0]
    literal = block[block.index("{"):block.rindex("}") + 1]
    return json.loads(literal)


def _routes() -> dict[str, object]:
    from fastapi.routing import APIRoute

    out = {}
    for route in app.routes:
        if isinstance(route, APIRoute):
            for method in route.methods:
                out[f"{method} {route.path}"] = route
    return out


def _guards(route) -> list:
    found = []

    def walk(dependant):
        for dep in dependant.dependencies:
            name = getattr(dep.call, "__name__", "")
            if name.startswith("require_"):
                found.append(dep.call)
            walk(dep)

    walk(route.dependant)
    return found


def _reviewed_weak_reads() -> set[str]:
    """Routen nur mit Anmeldung, im H-180-Inventar begruendet geprueft: GET
    (weak_reads) und schreibende Routen mit Rollenpruefung im Handler
    (identity_only_writes, deren Pruefung test_h180 als erreicht belegt)."""
    inventory = json.loads((BACKEND_ROOT / "tests" / "fixtures" / "h180_route_auth_inventory.json")
                           .read_text(encoding="utf-8"))
    return set(inventory["weak_reads"]) | {k for k, v in inventory["handler_checks"].items() if v}


def _user(role: str):
    return SimpleNamespace(id=f"h210-{role}", role=role, is_active=1, tenant_id="main", username=role,
                           email=None, full_name=role, compromised_since=None)


def _admits(guard, role: str) -> bool:
    params = [p for p in inspect.signature(guard).parameters.values()
              if p.default is inspect.Parameter.empty or p.name == "current_user"]
    names = {p.name for p in params}
    assert names <= {"current_user"}, (
        f"{guard.__name__}: weitere Pflichtparameter {sorted(names - {'current_user'})} -- im Test abbilden")
    try:
        guard(current_user=_user(role))
    except HTTPException as exc:
        assert exc.status_code in (401, 403), exc
        return False
    return True


def _module_sections() -> dict[str, str]:
    """Bereiche, die Module zur Laufzeit in die Administration einhaengen
    (``id = 'asec-...'`` im Modul), je Modul-Datei."""
    found: dict[str, str] = {}
    for path in sorted(FRONTEND.glob("*.js")):
        if path.name == MODULE.name:
            continue
        text = path.read_text(encoding="utf-8")
        if "admin-sec-btn" not in text:
            continue
        for key in re.findall(r"""['"]asec-([a-z0-9-]+)['"]""", text):
            found.setdefault("sec-" + key, path.name)
    return found


def test_every_admin_section_is_classified():
    html = read_monolith_bundle()
    nav = set(re.findall(r'id="asec-([a-z0-9-]+)"[^>]*class="admin-sec-btn', html))
    nav |= set(re.findall(r'class="admin-sec-btn[^"]*"[^>]*id="asec-([a-z0-9-]+)"', html))
    static = {"sec-" + key for key in nav}
    dynamic = _module_sections()
    sections = _table()["admin_sections"]
    assert nav, "keine Admin-Navigation gefunden"
    expected = static | set(dynamic)
    assert expected == set(sections), {"fehlt in role-workspaces.js": sorted(expected - set(sections)),
                                       "gibt es nicht mehr": sorted(set(sections) - expected)}
    for sec in static:
        assert f'id="{sec}"' in html, sec
    for sec, module in dynamic.items():
        if sec in static:
            continue  # Modul verweist nur auf einen festen Bereich (z. B. Anker)
        assert sections[sec].get("module") == module, (sec, module)


def test_table_shape_and_known_roles_only():
    table = _table()
    assert table["schema"] == "ares-role-workspaces/1"
    for sec, entry in table["admin_sections"].items():
        assert set(entry["roles"]) <= set(ALL_ROLES), sec
        assert entry["endpoints"] or entry.get("desktop_only") is True, sec
    for role, sec in table["start_sections"].items():
        assert role in table["admin_sections"][sec]["roles"], (role, sec)


def test_no_section_is_offered_to_a_role_the_server_refuses():
    routes = _routes()
    problems = []
    for sec, entry in _table()["admin_sections"].items():
        for endpoint in entry["endpoints"]:
            route = routes.get(endpoint)
            if route is None:
                problems.append(f"{sec}: Route fehlt {endpoint}")
                continue
            guards = _guards(route)
            if not guards and endpoint not in _reviewed_weak_reads():
                problems.append(f"{sec}: {endpoint} ohne Rollenpruefung und ohne geprueften weak_reads-Eintrag")
            for role in entry["roles"]:
                for guard in guards:
                    if not _admits(guard, role):
                        problems.append(f"{sec}: {role} scheitert an {guard.__name__} ({endpoint})")
    assert not problems, "\n".join(problems)


def _visible(role: str) -> set[str]:
    return {sec for sec, entry in _table()["admin_sections"].items() if role in entry["roles"]}


def test_portfolio_management_reaches_its_reference_data_work():
    # H285-11: dazu die Pflege der Produktdaten (Kurse & Mapping, Override, Fonds-Universum, Produktnachweise).
    assert _visible("portfolio_management") == {
        "sec-cma", "sec-cma-rv", "sec-cma-inf", "sec-cma-sub", "sec-jurisdictions", "sec-refpkg",
        "sec-markt", "sec-override", "sec-product-universe", "sec-product-evidence"}
    for sec in ("sec-users", "sec-newuser", "sec-firm", "sec-fees", "sec-policy", "sec-db", "sec-audit",
                "sec-market-data", "sec-dual-control"):
        assert sec not in _visible("portfolio_management"), sec


def test_h285_11_admin_only_endpoints_of_shared_product_sections_stay_refused_for_portfolio_management():
    """Freigaben und das Schliessen freigegebener Nachweise: der Server laesst das
    Portfolio Management nicht durch; die Tabelle weist sie als admin-only aus."""
    routes = _routes()
    sections = _table()["admin_sections"]
    listed = {sec: sections[sec]["admin_only_endpoints"] for sec in ("sec-product-universe", "sec-product-evidence")}
    assert "POST /products/{product_id}/evidence/approve" in listed["sec-product-evidence"]
    assert "POST /products/evidence/{evidence_id}/revoke" in listed["sec-product-evidence"]
    assert "POST /products/{product_id}/eligibility-rule/approve" in listed["sec-product-universe"]
    for sec, endpoints in listed.items():
        for endpoint in endpoints:
            guards = _guards(routes[endpoint])
            assert guards, endpoint
            assert not all(_admits(g, "portfolio_management") for g in guards), (sec, endpoint)
            assert all(_admits(g, "admin") for g in guards), (sec, endpoint)
            assert endpoint not in sections[sec]["endpoints"], (sec, endpoint)


def test_h285_11_product_evidence_module_offers_approval_only_to_approvers():
    source = (FRONTEND / "product-evidence.js").read_text(encoding="utf-8")
    assert "function canDraft(){ var u = user(); return isAdmin() || !!(u && u.role === 'portfolio_management'); }" in source
    assert "function canApprove(){ return isAdmin() || isReviewer(); }" in source
    assert "if (!canDraft()) return '';" in source
    assert "if (item.status === 'approved' && isAdmin())" in source  # Stilllegen/Widerrufen nur Admin
    assert source.count("id=\"pe-approve\"") == 1 and "(canApprove()" in source


@pytest.mark.parametrize("role", ["advisor", "readonly", "compliance_reviewer", "client"])
def test_roles_without_system_administration(role):
    assert _visible(role) == set()


def test_operator_sees_exactly_the_operator_only_shadow_view():
    assert _visible("super_admin") == {"sec-shadow-comparison-aggregate"}
    assert _table()["start_sections"]["super_admin"] == "sec-shadow-comparison-aggregate"


def test_admin_keeps_firm_sections_but_not_the_operator_only_shadow_view():
    visible = _visible("admin")
    assert "sec-shadow-comparison-aggregate" not in visible
    routes = _routes()
    guards = _guards(routes["GET /admin/system/shadow-comparison-aggregate"])
    assert not all(_admits(g, "admin") for g in guards), "Server erlaubt dem Admin jetzt -- Tabelle anpassen"
    assert visible == set(_table()["admin_sections"]) - {"sec-shadow-comparison-aggregate"}


def test_admin_only_actions_in_shared_sections_are_admin_only_on_the_server():
    routes = _routes()
    entry = _table()["admin_sections"]["sec-jurisdictions"]
    assert set(entry["admin_only_actions"]) >= {"adminEditJurisdiction", "adminSaveJurisdiction"}
    guards = _guards(routes["PUT /jurisdictions/{code}"])
    assert not all(_admits(g, "portfolio_management") for g in guards)
    assert all(_admits(g, "admin") for g in guards)
    html = read_monolith_bundle()
    for action in entry["admin_only_actions"]:
        assert action + "(" in html, action


def test_module_is_loaded_and_packaged():
    loader = (FRONTEND / "desktop-api.js").read_text(encoding="utf-8")
    assert "script.src = './role-workspaces.js';" in loader
    package = json.loads((BACKEND_ROOT.parent / "ares-desktop" / "package.json").read_text(encoding="utf-8"))
    assert "frontend/role-workspaces.js" in package["build"]["files"]
    source = MODULE.read_text(encoding="utf-8")
    # nur ausblenden, nie selbst entscheiden: keine eigenen API-Aufrufe im Modul --
    # einzige Ausnahme (K-30) ist das Lesen des oeffentlichen GET / (Betriebsart:
    # wem gehoeren die Funktionen der ganzen Installation).
    assert source.count("API.") == 1 and "API.get('/')" in source and "fetch(" not in source


def test_h287_b9_fx_write_is_admin_only_in_the_shared_reference_section():
    """Codex H-287 (B9): der Bereich Kapitalmarktannahmen/Wechselkurse ist fuer
    Admin und Portfolio Management sichtbar; Wechselkurse speichern bietet die
    Oberflaeche dem Portfolio Management nicht an, und der Server lehnt ab."""
    entry = _table()["admin_sections"]["sec-cma-rv"]
    assert "PUT /fx-rates" in entry["admin_only_endpoints"] and "PUT /fx-rates" not in entry["endpoints"]
    assert "GET /fx-rates/current" in entry["endpoints"]
    assert entry["admin_only_actions"] == ["saveAdminFxRates"]
    guards = _guards(_routes()["PUT /fx-rates"])
    assert not all(_admits(g, "portfolio_management") for g in guards)
    assert all(_admits(g, "admin") for g in guards)
    assert 'x-click="saveAdminFxRates()"' in read_monolith_bundle()
