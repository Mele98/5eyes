"""K-46 (H-282 §8): Fondsuniversum -- «Freigeben» öffnete verdeckt,
«Deaktivieren» wirkte ohne Rückfrage und ohne Weg zurück.

Ursachen:
1. Der Freigabe-Dialog ``#m-fund-approve`` steht im Dokument vor dem Overlay
   der Administration ``#m-admin``; beide ``.overlay`` mit z-index 500. Bei
   gleicher Ebene malt das spätere Element oben -> Freigabe hinter der
   Administration.
2. ``adminToggleFundActive`` schickte das PUT sofort.
3. ``GET /products`` liefert nur aktive Fonds (``_active_products_query``); ein
   deaktivierter Fonds verschwand aus der Suche, der vorhandene Knopf
   «Aktivieren» (PUT is_active=1) war nie erreichbar.

Die Frontend-Funktionen laufen in Node gegen ein Minimal-DOM; sie werden aus
den eingebundenen Frontend-Quellen gelesen (vor und nach der Auslagerung
gleich auffindbar). Backend über TestClient mit isolierter SQLite-DB.
Alle Namen sind TESTWERTE.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from tests.monolith_source import read_frontend_sources, read_monolith_bundle

ROOT = Path(__file__).resolve().parents[2]
PACKAGE_JSON = ROOT / "ares-desktop" / "package.json"
HTML = read_monolith_bundle()


def _function(source: str, name: str) -> str:
    match = re.search(r"(?:async )?function " + re.escape(name) + r"\(", source)
    assert match, name
    end = source.index("\n}\n", match.start()) + 3
    return source[match.start():end]


HARNESS = r"""
var calls={native:0,puts:[],gets:[],posts:[],confirms:[],om:[]};
function confirm(){calls.native++;return true;}
var window={confirm:confirm};
function mkEl(id){return {id:id,textContent:'',value:'',checked:false,disabled:false,style:{},parentNode:null};}
var DOM={};
['m-fund-approve-name','m-fund-approve-info','m-fund-approve-attest-wrap','m-fund-approve-attest',
 'm-fund-approve-reason','m-fund-approve-error','m-fund-approve-submit','pf-error','pf-search-input',
 'pf-search-tbody'].forEach(function(id){DOM[id]=mkEl(id);});
var body={children:[],appendChild:function(n){var i=this.children.indexOf(n);if(i>=0)this.children.splice(i,1);
  this.children.push(n);n.parentNode=this;return n;}};
var document={body:body,getElementById:function(id){return DOM[id]||null;}};
['m-fund-approve','m-admin'].forEach(function(id){DOM[id]=mkEl(id);body.appendChild(DOM[id]);});
function om(id){calls.om.push(id+'@'+body.children.map(function(n){return n.id;}).join(','));}
function cm(){}
function parseApiError(e,f){return f;}
var CONFIRM=true;
async function uiConfirm(o){calls.confirms.push(o);return CONFIRM;}
var API={put:async function(u,b){calls.puts.push({url:u,body:b});return {};},
  get:async function(u){calls.gets.push(u);return [];},post:async function(u,b){calls.posts.push(u);return {};}};
var adminFundSearchState={products:[{id:'p-1',product_name:'Fonds Alpha (Test)'}],drafts:{'p-1':{product_id:'p-1'}},soleApprover:false};
var adminFundApprovalProductId=null;
var adminFundSearches=0;
async function adminLoadFundDrafts(){}
function adminRenderFundSearchTable(){}
"""


def _run(script: str, *names: str) -> dict:
    if shutil.which("node") is None:
        pytest.skip("node binary not available")
    source = read_frontend_sources()
    code = HARNESS + "\n".join(_function(source, n) for n in names) + (
        "\n(async function(){\n" + script + "\nconsole.log(JSON.stringify(calls));})()"
        ".catch(function(e){console.error(e&&e.stack||e);process.exit(1);});"
    )
    with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as handle:
        handle.write(code)
        path = handle.name
    out = subprocess.run(["node", path], capture_output=True, text=True, encoding="utf-8", timeout=60)
    Path(path).unlink(missing_ok=True)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout.strip().splitlines()[-1])


STUB_SEARCH = "async function adminSearchFunds(){adminFundSearches++;calls.gets.push('search');}\n"


# ---------------------------------------------------------------- Frontend


def test_approval_dialog_opens_above_the_administration_overlay():
    calls = _run("adminOpenFundApproval('p-1');", "adminOpenFundApproval")
    # Beim Oeffnen liegt der Dialog im Dokument NACH #m-admin (gleiche Ebene -> oben)
    assert calls["om"] == ["m-fund-approve@m-admin,m-fund-approve"]


def test_deactivate_asks_first_and_cancel_sends_nothing():
    calls = _run(STUB_SEARCH + "CONFIRM=false;await adminToggleFundActive('p-1',true);", "adminToggleFundActive")
    assert calls["puts"] == [] and calls["native"] == 0
    assert calls["confirms"][0]["title"] == "Fonds deaktivieren"
    assert "Fonds Alpha (Test)" in calls["confirms"][0]["message"]
    assert "wieder" in calls["confirms"][0]["message"]  # Weg zurueck wird genannt


def test_confirmed_deactivate_sends_is_active_0():
    calls = _run(STUB_SEARCH + "await adminToggleFundActive('p-1',true);", "adminToggleFundActive")
    assert calls["puts"] == [{"url": "/products/p-1", "body": {"is_active": 0}}]
    assert calls["native"] == 0


def test_reactivate_needs_no_confirmation():
    calls = _run(STUB_SEARCH + "await adminToggleFundActive('p-1',false);", "adminToggleFundActive")
    assert calls["confirms"] == []
    assert calls["puts"] == [{"url": "/products/p-1", "body": {"is_active": 1}}]


def test_fund_search_lists_deactivated_funds_too():
    calls = _run("await adminSearchFunds();DOM['pf-search-input'].value=' Alpha ';await adminSearchFunds();",
                 "adminSearchFunds")
    assert calls["gets"] == ["/products?include_inactive=true", "/products?include_inactive=true&q=Alpha"]


def test_module_is_loaded_and_packaged():
    assert '<script src="./fund-universe-admin.js"></script>' in HTML
    files = json.loads(PACKAGE_JSON.read_text(encoding="utf-8"))["build"]["files"]
    assert "frontend/fund-universe-admin.js" in files


# ---------------------------------------------------------------- Backend


@pytest.fixture()
def api(tmp_path):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from database import Base, get_db
    from main import app
    from models.review import Product
    from services.auth import get_current_user, require_admin

    engine = create_engine(f"sqlite:///{tmp_path / 'k46.db'}", connect_args={"check_same_thread": False})
    factory = sessionmaker(autocommit=False, autoflush=False, expire_on_commit=False, bind=engine)
    Base.metadata.create_all(bind=engine)
    now = "2026-12-13T00:00:00.000Z"
    with factory() as s:
        for pid, active in (("k46-aktiv", 1), ("k46-inaktiv", 0)):
            s.add(Product(id=pid, product_name=f"Fonds {pid} (Test)", provider="Anbieter (Test)",
                          product_type="ETF", asset_class="Aktien", sub_asset_class="Aktien Schweiz",
                          currency="CHF", is_active=active, created_at=now, updated_at=now))
        s.commit()
    state = SimpleNamespace(user=SimpleNamespace(id="admin-k46", full_name="Admin (Test)", role="admin",
                                                 tenant_id=None, email="a@example.test"))

    def override_db():
        db = factory()
        try:
            yield db
        finally:
            db.close()

    def current():
        return state.user

    def admin_only():
        if state.user.role != "admin":
            raise HTTPException(status_code=403, detail="Nur Administration")
        return state.user

    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_current_user] = current
    app.dependency_overrides[require_admin] = admin_only
    try:
        yield SimpleNamespace(client=TestClient(app), state=state, factory=factory)
    finally:
        app.dependency_overrides.clear()
        Base.metadata.drop_all(bind=engine)
        engine.dispose()


def _ids(response) -> set[str]:
    assert response.status_code == 200, response.text
    return {p["id"] for p in response.json()}


def test_default_list_still_hides_deactivated_funds(api):
    assert _ids(api.client.get("/products")) == {"k46-aktiv"}


def test_admin_sees_deactivated_funds_and_can_reactivate(api):
    from models.review import AuditLog, Product

    listed = api.client.get("/products?include_inactive=true")
    assert _ids(listed) == {"k46-aktiv", "k46-inaktiv"}
    inactive = next(p for p in listed.json() if p["id"] == "k46-inaktiv")
    assert inactive["is_active"] == 0
    response = api.client.put("/products/k46-inaktiv", json={"is_active": 1})
    assert response.status_code == 200, response.text
    assert _ids(api.client.get("/products")) == {"k46-aktiv", "k46-inaktiv"}
    with api.factory() as s:
        assert s.get(Product, "k46-inaktiv").is_active == 1
        assert s.query(AuditLog).filter(AuditLog.table_name == "products", AuditLog.record_id == "k46-inaktiv",
                                         AuditLog.action == "UPDATE").count() == 1


def test_include_inactive_is_admin_only(api):
    api.state.user.role = "advisor"
    response = api.client.get("/products?include_inactive=true")
    assert response.status_code == 403, response.text
    assert _ids(api.client.get("/products")) == {"k46-aktiv"}
