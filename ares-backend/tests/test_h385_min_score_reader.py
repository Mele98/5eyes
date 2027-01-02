"""C-H385-02 (Codex H-385, P1): jeder Leser des Mindestscores ist fail-closed.

Befund: ``TenantResponse`` (GET /tenants/me, PUT-Antworten, Betreiberlisten)
uebernahm den gespeicherten Wert ohne fachliche Pruefung -- -1 und 10001
unveraendert, Text «2600» still zu 2600; die Admin-Maske ergaenzte die
unbekannte Zahl als gespeicherte Auswahl.

Fix: das Lesemodell geht vor der Serialisierung durch denselben Leser wie das
Rechengate (``core.minimum_risk_score.read_min_risk_score_setting`` ->
``normalized_min_risk_score_bps``). Ungueltig heisst Zustand «invalid» mit
Sperrgrund ``RISK_SCORE_FIRM_MINIMUM_INVALID`` und Schwelle None -- nie
«keine Schwelle». Korrektur ueber PUT /tenants/me (auditiert «ungültig» ->
neuer Wert); die Maske zeigt «Gespeicherter Wert ungültig – Korrektur
erforderlich» und speichert diese Auswahl nie.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))
FRONTEND = BACKEND.parent / "ares-desktop" / "frontend"

from models import tenant  # noqa: E402,F401  (Mapper-Registry)

CODE = "RISK_SCORE_FIRM_MINIMUM_INVALID"
INVALID_RAW = [-1, 10001, 2600.9, 2600.0, "x", "2600", True, False]
VALID_RAW = [(None, "none", None), (0, "none", None), (1, "set", 1), (2600, "set", 2600), (10000, "set", 10000)]


def _row(value):
    """Synthetische Firma mit allen Pflichtfeldern (Attribut-Lesen wie ORM)."""
    return SimpleNamespace(id="t1", display_name="Firma AG", slug="firma", hosting_tier="tier_1",
                           license_status="trial", is_active=1, created_at="2027-01-02T00:00:00Z",
                           updated_at="2027-01-02T00:00:00Z", min_risk_score_for_mandate_bps=value)


@pytest.mark.parametrize("model_name", ["TenantResponse", "TenantSelfResponse"])
@pytest.mark.parametrize("raw", INVALID_RAW)
def test_invalid_stored_value_reads_as_invalid_never_as_no_threshold(model_name, raw):
    import schemas.tenants as st

    model = getattr(st, model_name)
    out = model.model_validate(_row(raw)).model_dump()
    assert (out["min_risk_score_for_mandate_state"], out["min_risk_score_for_mandate_bps"],
            out["min_risk_score_for_mandate_block"]) == ("invalid", None, CODE), raw
    # Eigene Ausgabe erneut validiert (FastAPI response_model, TenantSelfResponse(**payload)).
    again = st.TenantSelfResponse(**out).model_dump()
    assert again["min_risk_score_for_mandate_state"] == "invalid" and again["min_risk_score_for_mandate_block"] == CODE


@pytest.mark.parametrize("raw, state, bps", VALID_RAW)
def test_valid_stored_value_reads_unchanged(raw, state, bps):
    from schemas.tenants import TenantResponse, TenantSelfResponse

    out = TenantResponse.model_validate(_row(raw)).model_dump()
    assert (out["min_risk_score_for_mandate_state"], out["min_risk_score_for_mandate_bps"],
            out["min_risk_score_for_mandate_block"]) == (state, bps, None)
    assert TenantSelfResponse(**out).model_dump()["min_risk_score_for_mandate_bps"] == bps


@pytest.mark.parametrize("bps, state, block", [
    (None, "set", None), (2600, "none", None), (2600, "invalid", CODE), (None, "invalid", None),
    (None, "invalid", "ANDERER_GRUND"), (None, "none", CODE), (-1, "set", None),
])
def test_contradicting_state_is_refused(bps, state, block):
    from pydantic import ValidationError

    from schemas.tenants import TenantResponse

    payload = TenantResponse.model_validate(_row(None)).model_dump()
    payload.update(min_risk_score_for_mandate_bps=bps, min_risk_score_for_mandate_state=state,
                   min_risk_score_for_mandate_block=block)
    with pytest.raises(ValidationError):
        TenantResponse(**payload)


@pytest.mark.parametrize("raw", INVALID_RAW + [v for v, _, _ in VALID_RAW] + [5000, 9999, -0, 10000.0, None])
def test_one_rule_reader_and_gate_agree(raw):
    """Lesemodell und Rechengate: dieselbe Entscheidung fuer jeden Rohwert."""
    from core.minimum_risk_score import InvalidMinRiskScoreError, firm_min_risk_score_bps
    from schemas.tenants import TenantResponse

    out = TenantResponse.model_validate(_row(raw)).model_dump()
    try:
        gate = firm_min_risk_score_bps(SimpleNamespace(tenant=SimpleNamespace(min_risk_score_for_mandate_bps=raw)))
    except InvalidMinRiskScoreError:
        assert out["min_risk_score_for_mandate_state"] == "invalid"
        return
    assert out["min_risk_score_for_mandate_state"] == ("none" if gate is None else "set")
    assert out["min_risk_score_for_mandate_bps"] == gate


# ------------------------------------------------- Altbestand ueber HTTP

from tests.test_w4_4_longevity_planning_quantile import api  # noqa: E402,F401  (Fixture: Admin-Client, Temp-DB)


def _force_legacy_value(factory, value):
    """Altbestand ohne Pruefung (vor CHECK/Trigger geschrieben): Roh-SQL mit
    abgeschalteter CHECK-Pruefung, nur in der Temp-DB der Fixture."""
    import sqlalchemy as sa

    with factory() as s:
        s.execute(sa.text("PRAGMA ignore_check_constraints = ON"))
        s.execute(sa.text("UPDATE tenants SET min_risk_score_for_mandate_bps = :v WHERE id = 'main'"), {"v": value})
        s.commit()
        raw = s.execute(sa.text("SELECT min_risk_score_for_mandate_bps, typeof(min_risk_score_for_mandate_bps) "
                                "FROM tenants WHERE id = 'main'")).one()
        s.execute(sa.text("PRAGMA ignore_check_constraints = OFF"))
    return tuple(raw)


@pytest.mark.parametrize("legacy, sql_type", [(-1, "integer"), (10001, "integer"), (2600.9, "real"), ("x", "text")])
def test_legacy_row_is_shown_invalid_blocks_and_is_corrected_with_audit(api, legacy, sql_type):
    from core.minimum_risk_score import InvalidMinRiskScoreError, firm_min_risk_score_bps
    from models.review import AuditLog
    from models.tenant import Tenant

    client, factory = api
    assert _force_legacy_value(factory, legacy) == (legacy, sql_type)
    got = client.get("/tenants/me")
    assert got.status_code == 200, got.text
    body = got.json()
    assert (body["min_risk_score_for_mandate_state"], body["min_risk_score_for_mandate_bps"],
            body["min_risk_score_for_mandate_block"]) == ("invalid", None, CODE)
    # Andere Einstellung speichern: der ungueltige Bestand bleibt sichtbar ungueltig.
    other = client.put("/tenants/me", json={"display_name": "Firma Neu AG"})
    assert other.status_code == 200 and other.json()["min_risk_score_for_mandate_state"] == "invalid"
    with factory() as s:
        with pytest.raises(InvalidMinRiskScoreError):
            firm_min_risk_score_bps(SimpleNamespace(tenant=s.get(Tenant, "main")))
    # Korrektur: gueltige erneute Speicherung, auditiert.
    fixed = client.put("/tenants/me", json={"min_risk_score_for_mandate_bps": 2600})
    assert fixed.status_code == 200, fixed.text
    assert (fixed.json()["min_risk_score_for_mandate_state"], fixed.json()["min_risk_score_for_mandate_bps"]) == ("set", 2600)
    again = client.get("/tenants/me").json()
    assert (again["min_risk_score_for_mandate_state"], again["min_risk_score_for_mandate_bps"],
            again["min_risk_score_for_mandate_block"]) == ("set", 2600, None)
    with factory() as s:
        entries = s.query(AuditLog).filter(AuditLog.field_name == "tenant.min_risk_score_for_mandate_bps").all()
        assert [(e.old_value, e.new_value) for e in entries] == [("ungültig", "2600")]
        assert firm_min_risk_score_bps(SimpleNamespace(tenant=s.get(Tenant, "main"))) == 2600


# ------------------------------------------------- Admin-Maske (Node)

_DOM = r"""
var __reg = [];
function mk(tag){
  var e = {tagName: String(tag).toUpperCase(), id: '', children: [], parentNode: null, style: {}, attrs: {},
    listeners: {}, textContent: '', _value: '',
    setAttribute: function(k, v){ this.attrs[k] = String(v); if (k === 'id') this.id = String(v); if (k === 'value') this._value = String(v); },
    appendChild: function(c){ this.children.push(c); c.parentNode = this; return c; },
    removeChild: function(c){ this.children = this.children.filter(function(x){ return x !== c; }); c.parentNode = null; return c; },
    addEventListener: function(t, fn){ this.listeners[t] = fn; }};
  if (e.tagName === 'SELECT') {
    e._sel = null;
    Object.defineProperty(e, 'value', {
      get: function(){ var s = this._sel; return (s && s.parentNode === this) ? s._value : ''; },
      set: function(v){ var hit = this.children.filter(function(o){ return o._value === String(v); }); this._sel = hit.length ? hit[0] : null; }});
  }
  __reg.push(e); return e;
}
var __root = mk('body'); __root.__connected = true;
function __connected(e){ while (e) { if (e.__connected) return true; e = e.parentNode; } return false; }
var sec = mk('section'); sec.setAttribute('id', 'sec-policy'); __root.appendChild(sec);
var document = {readyState: 'complete', addEventListener: function(){},
  getElementById: function(id){ for (var i = 0; i < __reg.length; i++) { if (__reg[i].id === id && __connected(__reg[i])) return __reg[i]; } return null; },
  createElement: mk};
var window = globalThis;
window.adminShowSection = function(){};
var __puts = [], __getPayload = null, __putPayload = null;
var API = {get: async function(){ return __getPayload; },
           put: async function(path, body){ __puts.push(body); return __putPayload; }};
function adminConfirmRisk(){ return Promise.resolve(true); }
function __tick(){ return new Promise(function(r){ setTimeout(r, 0); }); }
function __state(){
  var sel = document.getElementById('policy-min-risk-score-value');
  return {value: sel.value, options: sel.children.map(function(o){ return o.textContent; }),
    invalid: !!document.getElementById('policy-min-risk-score-invalid'),
    status: document.getElementById('policy-min-risk-score-status').textContent, puts: __puts.slice()};
}
"""


def _node(scenario: str, tmp_path: Path) -> dict:
    node = shutil.which("node")
    if not node:
        pytest.skip("node nicht verfuegbar")
    src = (FRONTEND / "admin-house-policy.js").read_text(encoding="utf-8")
    prog = _DOM + src + "\n(async function(){" + scenario + "})().then(function(r){ console.log(JSON.stringify(r)); });"
    script = tmp_path / "mask_h385.js"
    script.write_text(prog, encoding="utf-8")
    out = subprocess.run([node, str(script)], capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout.strip().splitlines()[-1])


def _tenant(state, bps, block=None):
    return json.dumps({"min_risk_score_for_mandate_state": state, "min_risk_score_for_mandate_bps": bps,
                       "min_risk_score_for_mandate_block": block, "longevity_planning_quantile_bps": 5000})


def test_mask_shows_invalid_blocks_saving_it_and_corrects_with_a_valid_value(tmp_path):
    res = _node(
        "__getPayload = " + _tenant("invalid", None, CODE) + ";"
        "window.adminShowSection('sec-policy'); await __tick(); await __tick();"
        "var first = __state();"
        "document.getElementById('btn-policy-min-risk-score-save').listeners.click(); await __tick();"
        "var refused = __state();"
        "__putPayload = " + _tenant("set", 2600) + ";"
        "document.getElementById('policy-min-risk-score-value').value = '2600';"
        "document.getElementById('btn-policy-min-risk-score-save').listeners.click(); await __tick(); await __tick();"
        "return {first: first, refused: refused, fixed: __state()};", tmp_path
    )
    first, refused, fixed = res["first"], res["refused"], res["fixed"]
    assert first["value"] == "" and first["invalid"] is True
    assert "Gespeicherter Wert ungültig – Korrektur erforderlich" in first["options"]
    assert first["status"].startswith("Der gespeicherte Mindestscore ist ungültig – Korrektur erforderlich.")
    assert first["value"] != "0"  # nie «keine Schwelle» vorbelegt
    assert refused["puts"] == [] and refused["status"] == "Bitte einen gültigen Mindestscore wählen."
    assert fixed["puts"] == [{"min_risk_score_for_mandate_bps": 2600}]
    assert fixed["value"] == "2600" and fixed["invalid"] is False and fixed["status"] == "Gespeichert."
    assert "Gespeicherter Wert ungültig – Korrektur erforderlich" not in fixed["options"]


@pytest.mark.parametrize("payload, value, invalid", [
    (_tenant("none", None), "0", False),
    (_tenant("set", 2600), "2600", False),
    (_tenant("set", 2500), "2500", False),            # gueltig, nicht in der Liste -> gespeicherter Wert
    (_tenant("set", 10001), "", True),                # Widerspruch -> nie als Auswahl uebernommen
    (_tenant("set", -1), "", True),
    (_tenant("none", 2600), "", True),
    (json.dumps({"min_risk_score_for_mandate_bps": 2600}), "", True),   # ohne Zustand: fail-closed
])
def test_mask_takes_only_a_read_state_as_selection(payload, value, invalid, tmp_path):
    res = _node("__getPayload = " + payload + "; window.adminShowSection('sec-policy');"
                " await __tick(); await __tick(); return __state();", tmp_path)
    assert (res["value"], res["invalid"]) == (value, invalid)
    assert res["puts"] == []


# ------------------------------------------------- Integrationstext (Codex H-385 §2)

def test_one_text_source_for_the_depleted_display():
    """Codex-Entscheid: «aufgebraucht = CHF 0, Finanzierungsluecke beim Szenario»
    hat genau eine Textquelle (core.customer_terms.FUNDING_GAP_DEFINITION_TEXT und
    FUNDING_GAP_SCENARIO_NOTE); die Altformel «Werte unter null zeigen die
    Finanzierungslücke» kommt bei der Integration nicht zurueck (kein String-
    Literal in core/ oder services/; freistehende Doku-Strings ausgenommen)."""
    import ast

    from core import customer_terms as T

    assert "mit 0 ausgewiesen, nie negativ" in T.FUNDING_GAP_DEFINITION_TEXT
    assert "steht beim jeweiligen Szenario" in T.FUNDING_GAP_SCENARIO_NOTE
    hits = []
    for root in ("core", "services"):
        for path in sorted((BACKEND / root).rglob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            docs = {id(n.value) for n in ast.walk(tree)  # freistehende Strings = Doku, kein Kundentext
                    if isinstance(n, ast.Expr) and isinstance(n.value, ast.Constant)}
            for n in ast.walk(tree):
                if isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in docs:
                    flat = " ".join(n.value.split()).lower()
                    if "unter null" in flat and ("finanzierungsl" in flat or "ausgaben" in flat):
                        hits.append(f"{path.relative_to(BACKEND)}:{n.lineno}")
    assert hits == []
