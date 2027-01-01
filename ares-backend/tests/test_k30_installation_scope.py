"""K-30 (Kaeuferpruefung H-282): Mehrfirmenbetrieb -- Funktionen der ganzen
Installation nur fuer den Plattformbetreiber, nie fuer einen Firmen-Admin.

Befund: im Mehrfirmenbetrieb sah ein Firmen-Admin Anwendungs-Logs, Speicherorte
und Sicherungen der ganzen Installation und durfte den Demo-Systemfall loeschen
(``require_admin`` allein). Vertraege dieses Tests:

1. Jede ``/admin``-Route ist in ``tests/fixtures/k30_installation_scope.json``
   eingeordnet (installation / platform / tenant / shared_read / ic_reference);
   eine neue Route ist rot, bis sie eingeordnet ist.
2. ``installation`` haengt an der einen zentralen Sperre
   ``require_installation_operator``; ``platform`` an einer der bestehenden
   Plattform-Sperren.
3. Echte Aufrufe ueber alle Routen: im Mehrfirmenbetrieb bekommt ein Firmen-
   Admin (mit und ohne Firma) auf jeder ``installation``-/``platform``-Route 403.
4. Einzelfirmenbetrieb (Desktop): der Admin bleibt auf jeder ``installation``-
   Route zugelassen; im Mehrfirmenbetrieb der Plattformbetreiber.
5. Audit-Log: der Firmen-Admin sieht nur Eintraege der eigenen Firma.
6. GET /admin/system/compliance gibt dem Firmen-Admin im Mehrfirmenbetrieb keine
   Betriebsangaben der Installation.
7. Oberflaeche (role-workspaces.js): Installations-Bereiche sind markiert und im
   Mehrfirmenbetrieb fuer den Firmen-Admin verborgen.
"""
from __future__ import annotations

import inspect
import json
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

import config  # noqa: E402
from database import Base, get_db  # noqa: E402
from main import app  # noqa: E402
from models.review import AuditLog  # noqa: E402
from services.audit import log as audit_log  # noqa: E402
from services.auth import get_current_user  # noqa: E402

FIXTURE = BACKEND_ROOT / "tests" / "fixtures" / "k30_installation_scope.json"
FRONTEND = BACKEND_ROOT.parent / "ares-desktop" / "frontend"
MODULE = FRONTEND / "role-workspaces.js"
CENTRAL_GUARD = "require_installation_operator"
# Integration K-30 x H285-11: die Preis-Pipeline hat eine eigene Installations-
# Sperre (im Einzelfirmenbetrieb auch Portfolio Management, im Mehrfirmenbetrieb
# wie CENTRAL_GUARD nur der Plattformbetreiber).
PRICE_PIPELINE_GUARD = "require_price_pipeline_operator"
INSTALLATION_GUARDS = {CENTRAL_GUARD, PRICE_PIPELINE_GUARD}
PLATFORM_GUARDS = {
    "require_super_admin",
    "require_audit_chain_verifier",
    "require_admin_or_platform_scope_for_global_reference_data",
    "require_admin_global_reference_writer",
}
REFUSING_SCOPES = ("installation", "platform")
# Was eine Installations-Route ausfuehrt, wird im Test ersetzt: scheitert die
# Sperre, laeuft keine echte Sicherung/Loeschung/Preisabfrage, sondern dieser
# Fehler (Antwort 500 statt 403 -> Test rot).
_EFFECTS = {
    "routers.system": (
        "database_paths", "list_backups", "tail_app_log", "run_integrity_check", "create_backup",
        "create_support_bundle", "run_optimize", "upsert_foundation_example_case",
        "purge_foundation_example_data", "purge_demo_client_data",
    ),
    "routers.prices": ("get_price_runtime_status", "list_price_mapping_gaps", "refresh_all_prices"),
    "routers.market_data": ("build_market_data_status",),
}


def _scope_table() -> dict:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def _routes() -> dict[str, APIRoute]:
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
            if getattr(dep.call, "__name__", "").startswith("require_"):
                found.append(dep.call)
            walk(dep)

    walk(route.dependant)
    return found


def _guard_names(route) -> set[str]:
    return {g.__name__ for g in _guards(route)}


def _user(role: str, tenant_id: str | None = "tenant-a"):
    return SimpleNamespace(id=f"k30-{role}-{tenant_id}", role=role, is_active=1, tenant_id=tenant_id,
                           username=role, email="k30@example.invalid", full_name=f"K30 {role}",
                           compromised_since=None)


def _admits(guard, user) -> bool:
    kwargs = {"current_user": user}
    if "db" in inspect.signature(guard).parameters:
        kwargs["db"] = object()  # keine Session -> keine Schreibfreigabe, nur die Rollenpruefung
    try:
        guard(**kwargs)
    except HTTPException as exc:
        assert exc.status_code == 403, exc
        return False
    return True


def _multi_company(monkeypatch, enabled: bool) -> None:
    monkeypatch.setattr(config.settings, "strict_tenant_isolation", enabled, raising=False)
    monkeypatch.setattr(config.settings, "deployment_tier", "tier2" if enabled else "tier1", raising=False)
    monkeypatch.setattr(config.settings, "tenancy_mode", "multi" if enabled else "single", raising=False)


@pytest.fixture()
def session_local(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'k30.db'}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    factory = sessionmaker(autocommit=False, autoflush=False, expire_on_commit=False, bind=engine)
    yield factory
    engine.dispose()


@pytest.fixture()
def client_as(session_local):
    def make(user) -> TestClient:
        def _db():
            db = session_local()
            try:
                yield db
            finally:
                db.close()

        app.dependency_overrides[get_db] = _db
        app.dependency_overrides[get_current_user] = lambda: user
        return TestClient(app, raise_server_exceptions=False)

    yield make
    app.dependency_overrides.clear()


@pytest.fixture()
def no_side_effects(monkeypatch):
    import importlib

    def _boom(*_args, **_kwargs):
        raise AssertionError("K-30: Installations-Funktion wurde ausgefuehrt")

    for module_name, names in _EFFECTS.items():
        module = importlib.import_module(module_name)
        for name in names:
            assert hasattr(module, name), (module_name, name)
            monkeypatch.setattr(module, name, _boom)


def _call(client: TestClient, key: str):
    method, path = key.split(" ", 1)
    url = path.replace("{client_id}", "k30-x").replace("{mandate_id}", "k30-x").replace("{policy_id}", "k30-x") \
              .replace("{package_id}", "k30-x").replace("{request_id}", "k30-x").replace("{release_id}", "k30-x") \
              .replace("{year}", "2024").replace("{asset_class}", "Aktien")
    assert "{" not in url, f"Pfadparameter im Test abbilden: {path}"
    return client.request(method, url, json=None if method == "GET" else {})


# ---------------------------------------------------------------------------
# 1 + 2: Einordnung jeder /admin-Route, eine zentrale Sperre
# ---------------------------------------------------------------------------

def test_every_admin_route_is_classified():
    table = _scope_table()
    assert table["schema"] == "ares-k30-installation-scope/1"
    routes = _routes()
    expected = {key for key, route in routes.items()
                if route.path.startswith("/admin/") or _guard_names(route) & INSTALLATION_GUARDS}
    classified = set(table["routes"])
    assert expected == classified, {"nicht eingeordnet": sorted(expected - classified),
                                    "gibt es nicht mehr": sorted(classified - expected)}
    assert list(table["routes"]) == sorted(table["routes"]), "Einordnung sortiert halten"
    for key, entry in table["routes"].items():
        assert entry["scope"] in table["scopes"], key
        assert entry["why"].strip(), key


def test_installation_routes_use_the_one_central_guard():
    routes = _routes()
    table = _scope_table()["routes"]
    with_guard = {key for key, route in routes.items() if _guard_names(route) & INSTALLATION_GUARDS}
    price_pipeline = {key for key, route in routes.items() if PRICE_PIPELINE_GUARD in _guard_names(route)}
    assert price_pipeline == {"GET /admin/prices/status", "GET /admin/prices/mapping-gaps", "POST /admin/prices/refresh"}
    installation = {key for key, entry in table.items() if entry["scope"] == "installation"}
    assert with_guard == installation
    # Der Befund selbst: Logs, Sicherungen (Liste/Erstellen), Speicherorte, Demo-Loeschung, Wartung.
    assert installation >= {
        "GET /admin/system/logs/recent", "GET /admin/system/backups", "POST /admin/system/db/backup",
        "GET /admin/system/paths", "POST /admin/system/foundation-example/purge",
        "POST /admin/system/clients/{client_id}/purge-demo", "POST /admin/system/foundation-example",
        "GET /admin/system/db/integrity", "POST /admin/system/db/optimize", "POST /admin/system/support-bundle",
    }
    for key, entry in table.items():
        if entry["scope"] == "platform":
            assert _guard_names(routes[key]) & PLATFORM_GUARDS, key
        if entry["scope"] in ("tenant", "shared_read"):
            assert not (_guard_names(routes[key]) & (PLATFORM_GUARDS | INSTALLATION_GUARDS)), key


def test_no_backup_download_or_restore_route_exists():
    """Sicherungen herunterladen/wiederherstellen gibt es nicht als Route (nur
    Betreiber-Skript). Kommt eine dazu, muss sie eingeordnet werden."""
    for key in _routes():
        path = key.split(" ", 1)[1].lower()
        if "restore" in path or ("backup" in path and "download" in path):
            assert _scope_table()["routes"].get(key, {}).get("scope") == "installation", key


# ---------------------------------------------------------------------------
# 3: echte Aufrufe -- Firmen-Admin im Mehrfirmenbetrieb bekommt 403
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("tenant_id", ["tenant-a", None], ids=["firmen-admin", "admin-ohne-firma"])
def test_tenant_admin_is_refused_on_every_installation_wide_route(tenant_id, client_as, no_side_effects, monkeypatch):
    _multi_company(monkeypatch, True)
    client = client_as(_user("admin", tenant_id))
    refusing = [key for key, entry in _scope_table()["routes"].items() if entry["scope"] in REFUSING_SCOPES]
    assert len(refusing) >= 30
    leaks = {}
    for key in refusing:
        response = _call(client, key)
        if response.status_code != 403:
            leaks[key] = response.status_code
    assert not leaks, f"Firmen-Admin im Mehrfirmenbetrieb nicht abgewiesen: {leaks}"


def test_refusal_names_the_platform_operator(client_as, no_side_effects, monkeypatch):
    _multi_company(monkeypatch, True)
    response = client_as(_user("admin")).get("/admin/system/logs/recent")
    assert response.status_code == 403
    assert "Plattformbetreiber" in response.json()["detail"]


# ---------------------------------------------------------------------------
# 4: Einzelfirmenbetrieb unveraendert; Mehrfirmenbetrieb -> Plattformbetreiber
# ---------------------------------------------------------------------------

def test_single_company_admin_keeps_every_installation_function(monkeypatch):
    _multi_company(monkeypatch, False)
    routes = _routes()
    refused = []
    for key, entry in _scope_table()["routes"].items():
        if entry["scope"] not in REFUSING_SCOPES:
            continue
        for guard in _guards(routes[key]):
            if guard.__name__ == "require_super_admin":
                continue  # Schattenvergleich-Aggregat: schon immer nur die Plattformrolle
            if not _admits(guard, _user("admin", None)):
                refused.append(f"{key}: {guard.__name__}")
    assert not refused, refused
    # und die Plattformrolle erbt die Installation dort weiterhin nicht (H-212)
    assert not all(_admits(g, _user("super_admin", None)) for g in _guards(routes["GET /admin/system/backups"]))


def test_single_company_admin_reaches_logs_backups_and_paths(client_as, monkeypatch):
    import routers.system as system_router

    _multi_company(monkeypatch, False)
    monkeypatch.setattr(system_router, "database_paths", lambda: {"k30": "paths"})
    monkeypatch.setattr(system_router, "list_backups", lambda: {"k30": "backups"})
    monkeypatch.setattr(system_router, "tail_app_log", lambda lines=120: {"k30": "logs", "lines": []})
    client = client_as(_user("admin", None))
    assert client.get("/admin/system/paths").json() == {"k30": "paths"}
    assert client.get("/admin/system/backups").json() == {"k30": "backups"}
    assert client.get("/admin/system/logs/recent").json() == {"k30": "logs", "lines": []}
    assert client_as(_user("advisor", None)).get("/admin/system/backups").status_code == 403


def test_platform_operator_keeps_every_installation_function_in_multi_company_mode(monkeypatch):
    _multi_company(monkeypatch, True)
    routes = _routes()
    refused = []
    for key, entry in _scope_table()["routes"].items():
        if entry["scope"] not in REFUSING_SCOPES:
            continue
        for guard in _guards(routes[key]):
            if not _admits(guard, _user("super_admin", None)):
                refused.append(f"{key}: {guard.__name__}")
    assert not refused, refused


def test_root_reports_who_owns_installation_functions(client_as, monkeypatch):
    client = client_as(_user("admin"))
    _multi_company(monkeypatch, False)
    single = client.get("/").json()
    assert single["installation_functions"] == "admin"
    assert single["foundation_example_available"] is config.settings.foundation_example_available
    _multi_company(monkeypatch, True)
    multi = client.get("/").json()
    assert multi["installation_functions"] == "operator"
    assert multi["foundation_example_available"] is False


# ---------------------------------------------------------------------------
# 5 + 6: firmengebundene Sicht bleibt -- und bleibt getrennt
# ---------------------------------------------------------------------------

def _seed_audit(session_local) -> None:
    rows = [
        ("k30-admin-tenant-a", "tenant-a", "eigene Aktion Firma A"),
        ("kollege-a", "tenant-a", "Kollege Firma A"),
        ("admin-b", "tenant-b", "GEHEIM Firma B"),
        ("betreiber", None, "GEHEIM Betreiber"),
    ]
    for user_id, tenant_id, marker in rows:
        with session_local() as s:
            audit_log(s, user_id=user_id, user_name=marker, table_name="k30_probe", record_id=marker,
                      action="UPDATE", new_value=marker, tenant_id=tenant_id)
            s.commit()
    with session_local() as s:
        assert {row.tenant_id for row in s.query(AuditLog).all()} == {"tenant-a", "tenant-b", None}


def test_tenant_admin_audit_log_shows_only_the_own_company(session_local, client_as, monkeypatch):
    _multi_company(monkeypatch, True)
    _seed_audit(session_local)
    page = client_as(_user("admin", "tenant-a")).get("/admin/system/audit-log")
    assert page.status_code == 200, page.text
    names = {entry["user_name"] for entry in page.json()["entries"]}
    assert names == {"eigene Aktion Firma A", "Kollege Firma A"}
    assert page.json()["total"] == 2 and "GEHEIM" not in page.text

    other = client_as(_user("admin", "tenant-b")).get("/admin/system/audit-log").json()
    assert {entry["user_name"] for entry in other["entries"]} == {"GEHEIM Firma B"}

    without_company = client_as(_user("admin", None)).get("/admin/system/audit-log").json()
    assert without_company["total"] == 0, "Admin ohne Firma: nur eigene Aktionen, hier keine"

    operator = client_as(_user("super_admin", None)).get("/admin/system/audit-log").json()
    assert operator["total"] == 4


def test_compliance_gives_tenant_admin_no_installation_details(session_local, client_as, monkeypatch):
    _multi_company(monkeypatch, True)
    body = client_as(_user("admin", "tenant-a")).get("/admin/system/compliance").json()
    assert "environment" not in body
    assert set(body["controls"]) == {
        "client_scope_enforced", "audit_chain_verification_state", "audit_chain_integrity_confirmed",
        "audit_chain_verification_scope",
    }
    assert body["controls"]["audit_chain_verification_scope"] == "installation_summary"
    joined = " ".join(body["warnings"])
    for word in ("secret_key", "SQLCipher", "Backups", "Rate-Limit"):
        assert word not in joined, joined

    operator = client_as(_user("super_admin", None)).get("/admin/system/compliance").json()
    assert "db_encryption_enabled" in operator["controls"] and "environment" in operator

    _multi_company(monkeypatch, False)
    single = client_as(_user("admin", None)).get("/admin/system/compliance").json()
    assert "db_encryption_enabled" in single["controls"] and "environment" in single
    assert single["controls"]["audit_chain_verification_scope"] == "installation"


def test_optimizer_policy_create_is_a_global_write(client_as, monkeypatch):
    """Anlegen (mit activate=true: Aktivieren) einer Optimizer-Policy wirkt fuer
    alle Firmen -- im Mehrfirmenbetrieb nicht fuer den Firmen-Admin."""
    _multi_company(monkeypatch, True)
    response = client_as(_user("admin", "tenant-a")).post("/admin/optimizer-policies?activate=true", json={})
    assert response.status_code == 403, response.text
    assert "Plattformbetreiber" in response.json()["detail"]


# ---------------------------------------------------------------------------
# 7: Oberflaeche
# ---------------------------------------------------------------------------

def _workspace_table() -> dict:
    text = MODULE.read_text(encoding="utf-8")
    block = text.split("/* ROLE-WORKSPACES-BEGIN */", 1)[1].split("/* ROLE-WORKSPACES-END */", 1)[0]
    return json.loads(block[block.index("{"):block.rindex("}") + 1])


def test_admin_sections_for_installation_functions_are_marked():
    scopes = _scope_table()["routes"]
    sections = _workspace_table()["admin_sections"]
    marked = {sec for sec, entry in sections.items() if entry.get("installation") is True}
    assert marked == {"sec-health", "sec-db", "sec-markt", "sec-market-data"}
    for sec, entry in sections.items():
        installation = [e for e in entry["endpoints"] if scopes.get(e, {}).get("scope") == "installation"]
        if sec in marked:
            assert installation, sec
        else:
            assert not installation, f"{sec} nutzt Installations-Funktionen und ist nicht markiert: {installation}"
        assert entry.get("installation") in (None, True), sec


_NODE_HARNESS = r"""
const fs = require('fs');
const vm = require('vm');
const source = fs.readFileSync(process.argv[2], 'utf8');
const mode = process.argv[3];
function el() {
  return { id: '', style: {}, textContent: '', classList: { toggle() {}, add() {}, remove() {} },
           getAttribute() { return ''; }, appendChild() {} };
}
const shown = [];
const sandbox = {
  console, Promise, Date, Array, Object, String, JSON,
  setInterval() { return 0; },
  MutationObserver: function () { this.observe = function () {}; },
  document: { readyState: 'complete', body: el(), head: el(), documentElement: el(),
              getElementById() { return null; }, querySelector() { return null; },
              querySelectorAll() { return []; }, createElement() { return el(); },
              addEventListener() {} },
  currentUser: { role: process.argv[4] },
  om() {}, ensureAdminCapitalMarketBindings() {}, getInputValue() { return 'x'; },
  loadAdminCapitalMarketAssumptionDefaults() {}, loadAdminCapitalMarketAssumptions() { return Promise.resolve(); },
  normalizeVisibleMojibake() {},
  API: { get(path) {
    if (path !== '/') return Promise.reject(new Error('unerwarteter Aufruf ' + path));
    if (mode === 'offline') return Promise.reject(new Error('offline'));
    return Promise.resolve({ installation_functions: mode });
  } },
};
sandbox.window = sandbox;
sandbox.adminShowSection = function (secId) { shown.push(secId); };
sandbox.openAdminModal = async function () { sandbox.adminShowSection('sec-health'); };
vm.createContext(sandbox);
vm.runInContext(source, sandbox);
const ws = sandbox.AresRoleWorkspaces;
const before = ws.allowed('sec-health', sandbox.currentUser.role);
setTimeout(async function () {
  await sandbox.openAdminModal();
  console.log(JSON.stringify({
    before: before,
    sections: ws.sectionsFor(sandbox.currentUser.role),
    start: ws.startSection(sandbox.currentUser.role) || null,
    opened: shown[shown.length - 1] || null,
    known: ws.installationScope.known,
  }));
}, 20);
"""


def _run_module(mode: str, role: str, tmp_path) -> dict:
    if shutil.which("node") is None:
        pytest.skip("node nicht verfuegbar")
    harness = tmp_path / "k30_harness.js"
    harness.write_text(_NODE_HARNESS, encoding="utf-8")
    result = subprocess.run(["node", str(harness), str(MODULE), mode, role], capture_output=True, text=True,
                            encoding="utf-8", timeout=60)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout.strip().splitlines()[-1])


def test_ui_hides_installation_sections_for_tenant_admin_in_multi_company_mode(tmp_path):
    installation = {"sec-health", "sec-db", "sec-markt", "sec-market-data"}
    multi = _run_module("operator", "admin", tmp_path)
    assert multi["known"] is True
    assert not (installation & set(multi["sections"]))
    assert {"sec-audit", "sec-users", "sec-firm", "sec-legal-profile"} <= set(multi["sections"])
    assert multi["start"] == "sec-audit" and multi["opened"] == "sec-audit", "Start nicht mehr im Systemzustand"


def test_ui_keeps_every_section_for_the_single_company_admin(tmp_path):
    everything = {sec for sec, entry in _workspace_table()["admin_sections"].items() if "admin" in entry["roles"]}
    single = _run_module("admin", "admin", tmp_path)
    assert single["before"] is True and set(single["sections"]) == everything
    assert single["start"] == "sec-health" and single["opened"] == "sec-health"
    # Desktop ohne Antwort auf GET /: wie bisher alles sichtbar (gesperrt wird am Server)
    offline = _run_module("offline", "admin", tmp_path)
    assert offline["known"] is False and set(offline["sections"]) == everything


def test_ui_does_not_change_other_roles(tmp_path):
    # H285-11: das Portfolio Management pflegt zusaetzlich Produktdaten; der
    # Preis-Betrieb (sec-markt, Installation) bleibt ihm im Mehrfirmenbetrieb
    # verborgen wie dem Firmen-Admin, im Einzelfirmenbetrieb sieht es ihn.
    sections = _workspace_table()["admin_sections"]
    pm_all = {sec for sec, entry in sections.items() if "portfolio_management" in entry["roles"]}
    pm_installation = {sec for sec in pm_all if sections[sec].get("installation") is True}
    assert pm_installation == {"sec-markt"}
    assert {"sec-cma", "sec-cma-rv", "sec-cma-inf", "sec-cma-sub", "sec-jurisdictions", "sec-refpkg"} <= pm_all
    pm = _run_module("operator", "portfolio_management", tmp_path)
    assert set(pm["sections"]) == pm_all - pm_installation
    pm_single = _run_module("admin", "portfolio_management", tmp_path)
    assert set(pm_single["sections"]) == pm_all
    operator = _run_module("operator", "super_admin", tmp_path)
    assert operator["sections"] == ["sec-shadow-comparison-aggregate"]
