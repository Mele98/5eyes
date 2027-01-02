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
    # A1200b F3: Sperrtext vom Server, aus der einen Quelle (core.customer_terms).
    from core.customer_terms import MIN_RISK_SCORE_INVALID_MESSAGE
    assert out["min_risk_score_for_mandate_block_text"] == MIN_RISK_SCORE_INVALID_MESSAGE
    # Eigene Ausgabe erneut validiert (FastAPI response_model, TenantSelfResponse(**payload)).
    again = st.TenantSelfResponse(**out).model_dump()
    assert again["min_risk_score_for_mandate_state"] == "invalid" and again["min_risk_score_for_mandate_block"] == CODE
    assert again["min_risk_score_for_mandate_block_text"] == MIN_RISK_SCORE_INVALID_MESSAGE


@pytest.mark.parametrize("raw, state, bps", VALID_RAW)
def test_valid_stored_value_reads_unchanged(raw, state, bps):
    from schemas.tenants import TenantResponse, TenantSelfResponse

    out = TenantResponse.model_validate(_row(raw)).model_dump()
    assert (out["min_risk_score_for_mandate_state"], out["min_risk_score_for_mandate_bps"],
            out["min_risk_score_for_mandate_block"], out["min_risk_score_for_mandate_block_text"]) == (state, bps, None, None)
    assert TenantSelfResponse(**out).model_dump()["min_risk_score_for_mandate_bps"] == bps


@pytest.mark.parametrize("bps, state, block", [
    (None, "set", None), (2600, "none", None), (2600, "invalid", CODE), (None, "invalid", None),
    (None, "invalid", "ANDERER_GRUND"), (None, "none", CODE), (-1, "set", None),
    (10001, "set", None), (0, "set", None), (2600.5, "set", None),  # A1200b F3: Bereich nur im Server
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


def _tenant(state, bps, block=None, block_text=None):
    return json.dumps({"min_risk_score_for_mandate_state": state, "min_risk_score_for_mandate_bps": bps,
                       "min_risk_score_for_mandate_block": block, "min_risk_score_for_mandate_block_text": block_text,
                       "longevity_planning_quantile_bps": 5000})


def _server_tenant(raw) -> str:
    """Antwort genau so, wie der Server sie liefert (TenantSelfResponse)."""
    from schemas.tenants import TenantSelfResponse

    return json.dumps(TenantSelfResponse.model_validate(_row(raw)).model_dump(), ensure_ascii=False)


def test_mask_shows_invalid_blocks_saving_it_and_corrects_with_a_valid_value(tmp_path):
    res = _node(
        "__getPayload = " + _server_tenant(-1) + ";"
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
    from core.customer_terms import MIN_RISK_SCORE_INVALID_MESSAGE
    assert first["status"] == MIN_RISK_SCORE_INVALID_MESSAGE  # A1200b F3: Text vom Server, eine Quelle
    assert first["value"] != "0"  # nie «keine Schwelle» vorbelegt
    assert refused["puts"] == [] and refused["status"] == "Bitte einen gültigen Mindestscore wählen."
    assert fixed["puts"] == [{"min_risk_score_for_mandate_bps": 2600}]
    assert fixed["value"] == "2600" and fixed["invalid"] is False and fixed["status"] == "Gespeichert."
    assert "Gespeicherter Wert ungültig – Korrektur erforderlich" not in fixed["options"]


@pytest.mark.parametrize("payload, value, invalid", [
    (_tenant("none", None), "0", False),
    (_tenant("set", 2600), "2600", False),
    (_tenant("set", 2500), "2500", False),            # gueltig, nicht in der Liste -> gespeicherter Wert
    (_tenant("set", -1), "", True),                   # Widerspruch -> nie als Auswahl uebernommen
    (_tenant("set", 0), "", True),                    # A1200b F4: «set» nie als «keine Schwelle» (0)
    (_tenant("set", 2600.5), "", True),               # A1200b F4: keine Ganzzahl
    (_tenant("set", "2600"), "", True),
    (_tenant("set", None), "", True),
    (_server_tenant(-1), "", True),
    (_server_tenant(2600), "2600", False),
    (_server_tenant(None), "0", False),
    (_tenant("none", 2600), "", True),
    (json.dumps({"min_risk_score_for_mandate_bps": 2600}), "", True),   # ohne Zustand: fail-closed
])
def test_mask_takes_only_a_read_state_as_selection(payload, value, invalid, tmp_path):
    res = _node("__getPayload = " + payload + "; window.adminShowSection('sec-policy');"
                " await __tick(); await __tick(); return __state();", tmp_path)
    assert (res["value"], res["invalid"]) == (value, invalid)
    assert res["puts"] == []


# ------------------------------------------------- Integrationstext (Codex H-385 §2, A1200b F1, A1216)
#
# Codex-Entscheid: «aufgebraucht = CHF 0, Finanzierungsluecke beim Szenario» hat
# genau EINE Textquelle: core.depletion_display (FUNDING_GAP_PHRASE,
# FUNDING_GAP_DEFINITION_TEXT, FUNDING_GAP_SCENARIO_NOTE; A1216: vorher
# Dublette FUNDING_GAP_LABEL in core.customer_terms). Die App bezieht die
# Definition aus genau einer wortgleichen Stelle (advisor-guidance.js, Muster
# risk-metrics-99.js: Pin auf Gleichheit) und setzt sie ueber diese Konstante.
#
# Waechter strukturell (A1200b F1): Zeichenketten werden statisch gefaltet --
# Python: Konstante, «+», f-String, modul- und funktionsweite Namen, Importe
# aus core.* (auch ``T.NAME``); JS/TS: Literale, Template-Strings, «+»,
# var/let/const-Namen; Kommentare zaehlen nicht. Normalisiert (NFKC, Entities,
# \uXXXX, weiches Trennzeichen, ae/oe/ue, Kleinschreibung). Gesucht ist jede
# Erklaerung «negative Werte / unter null -> Finanzierungsluecke/Fehlbetrag»
# in beiden Reihenfolgen, mit Synonymen; verneint («nie negativ», «nicht
# negativ») ist die Regel selbst und kein Treffer. Eine Kopie des
# Definitionstexts ausserhalb der zwei Stellen ist ebenfalls ein Treffer.

import ast  # noqa: E402
import html as _html  # noqa: E402
import re  # noqa: E402
import unicodedata  # noqa: E402

_NEG = r"(?<!nicht )(?<!nie )(?:unter (?:null|0)\b|negativ\w*|kleiner als (?:null|0)\b|minus(?:werte?|betr\w*))"
_GAP = r"(?:finanzierungsl|fehlbetr|fehlbestand)"
_ALTFORMEL = re.compile(_NEG + r".{0,80}?" + _GAP + "|" + _GAP + r".{0,80}?" + _NEG)
_CANON_NAMES = {"FUNDING_GAP_DEFINITION_TEXT", "aresFundingGapDefinitionText", "window.aresFundingGapDefinitionText"}
_SENT = " \u27e6def\u27e7 "
_UNKNOWN = " {\u2026} "
_FRONT_EXT = {".js", ".ts", ".tsx", ".html"}
_BACKEND_ROOTS = ("core", "services", "routers", "schemas", "models")


def _norm(text: str) -> str:
    t = unicodedata.normalize("NFKC", _html.unescape(text))
    t = re.sub(r"\\u([0-9a-fA-F]{4})", lambda m: chr(int(m.group(1), 16)), t)
    t = t.replace("\u00ad", "").replace("\u200b", "").replace("\u2011", "-").lower()
    t = t.replace("ä", "ae").replace("ö", "oe").replace("ü", "ue")
    return " ".join(t.split())


def _altformel(text: str) -> bool:
    return bool(_ALTFORMEL.search(_norm(text)))


# ---- Python: statische Faltung
def _py_fold(node, env):
    if isinstance(node, ast.Constant):
        return node.value if isinstance(node.value, str) else None
    if isinstance(node, (ast.Name, ast.Attribute)):
        name = node.id if isinstance(node, ast.Name) else node.attr
        return _SENT if name in _CANON_NAMES else env.get(name)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left, right = _py_fold(node.left, env), _py_fold(node.right, env)
        if left is None and right is None:
            return None
        return (_UNKNOWN if left is None else left) + (_UNKNOWN if right is None else right)
    if isinstance(node, ast.JoinedStr):
        out = []
        for part in node.values:
            if isinstance(part, ast.FormattedValue):
                v = _py_fold(part.value, env)
                out.append(_UNKNOWN if v is None else v)
            else:
                out.append(str(part.value))
        return "".join(out)
    return None


def _py_env(tree, seed):
    env = dict(seed)
    for _ in range(3):  # Faltung in Zuweisungsreihenfolge, mehrfach fuer Vorwaertsbezuege
        for n in ast.walk(tree):
            if isinstance(n, (ast.Assign, ast.AnnAssign)) and n.value is not None:
                targets = n.targets if isinstance(n, ast.Assign) else [n.target]
                v = _py_fold(n.value, env)
                if v is not None and _UNKNOWN not in v:
                    for t in targets:
                        if isinstance(t, ast.Name):
                            env[t.id] = v
    return env


def _core_seed():
    seed = {}
    for mod in ("customer_terms", "depletion_display"):
        tree = ast.parse((BACKEND / "core" / f"{mod}.py").read_text(encoding="utf-8"))
        seed.update(_py_env(tree, seed))
    return seed


def _py_hits(source: str, where: str, seed: dict) -> list[str]:
    tree = ast.parse(source)
    env = _py_env(tree, seed)
    parents = {id(c): n for n in ast.walk(tree) for c in ast.iter_child_nodes(n)}
    docs = {id(n.value) for n in ast.walk(tree) if isinstance(n, ast.Expr) and isinstance(n.value, ast.Constant)}
    hits = []
    for n in ast.walk(tree):
        if not isinstance(n, (ast.Constant, ast.BinOp, ast.JoinedStr)) or id(n) in docs:
            continue
        if isinstance(parents.get(id(n)), (ast.BinOp, ast.JoinedStr, ast.FormattedValue)):
            continue  # nur der ganze Ausdruck
        v = _py_fold(n, env)
        if v and _altformel(v):
            hits.append(f"{where}:{n.lineno}")
    return hits


# ---- JS/TS: Tokenisierung ohne Kommentare, Faltung von «+»-Ketten
_JS_ESC = {"n": "\n", "t": "\t", "r": "", "b": "", "f": "", "v": "", "0": ""}


def _js_string(src, i, quote):
    out, i = [], i + 1
    while i < len(src) and src[i] != quote:
        c = src[i]
        if c == "\\" and i + 1 < len(src):
            nxt = src[i + 1]
            if nxt == "u" and re.match(r"[0-9a-fA-F]{4}", src[i + 2:i + 6]):
                out.append(chr(int(src[i + 2:i + 6], 16))); i += 6; continue
            if nxt == "x" and re.match(r"[0-9a-fA-F]{2}", src[i + 2:i + 4]):
                out.append(chr(int(src[i + 2:i + 4], 16))); i += 4; continue
            out.append(_JS_ESC.get(nxt, nxt)); i += 2; continue
        if quote != "`" and c == "\n":
            break
        if quote == "`" and src.startswith("${", i):
            depth, j = 1, i + 2
            while j < len(src) and depth:
                depth += {"{": 1, "}": -1}.get(src[j], 0); j += 1
            expr = src[i + 2:j - 1].strip()
            out.append(("\x00" + expr + "\x00") if re.fullmatch(r"[\w$.]+", expr) else _UNKNOWN)
            i = j; continue
        out.append(c); i += 1
    return "".join(out), i + 1


def _js_tokens(src):
    toks, i, n = [], 0, len(src)
    while i < n:
        c = src[i]
        if c.isspace():
            i += 1
        elif src.startswith("//", i):
            j = src.find("\n", i); i = n if j < 0 else j
        elif src.startswith("/*", i):
            j = src.find("*/", i + 2); i = n if j < 0 else j + 2
        elif src.startswith("<!--", i):
            j = src.find("-->", i + 4); i = n if j < 0 else j + 3
        elif c in "'\"`":
            val, i = _js_string(src, i, c); toks.append(("s", val))
        elif c == "/" and (not toks or toks[-1][0] == "p" and toks[-1][1] in "(,=:[!&|?{};+-*%<>~^"
                           or toks[-1] == ("i", "return")):
            j, cls = i + 1, False  # Regex-Literal ueberspringen
            while j < n and src[j] != "\n":
                if src[j] == "\\":
                    j += 2; continue
                if src[j] == "[":
                    cls = True
                elif src[j] == "]":
                    cls = False
                elif src[j] == "/" and not cls:
                    break
                j += 1
            i = j + 1
            while i < n and (src[i].isalnum()):
                i += 1
        elif c.isalnum() or c in "_$":
            j = i
            while j < n and (src[j].isalnum() or src[j] in "_$."):
                j += 1
            toks.append(("i", src[i:j].rstrip("."))); i = j
        elif c == ">" and toks and toks[-1][0] in ("i", "s") and False:
            i += 1
        else:
            toks.append(("p", c)); i += 1
    return toks


def _js_chains(toks, env):
    """Faltet jede Kette Operand (+ Operand)*; liefert (Startindex, Text, Vorlaeufer)."""
    out, k = [], 0
    def operand(t, nxt):
        if t[0] == "s":
            return re.sub("\x00([^\x00]*)\x00", lambda m: _SENT if m.group(1) in _CANON_NAMES
                          else env.get(m.group(1).split(".")[-1], _UNKNOWN), t[1])
        if t[0] == "i" and nxt not in (("p", "("), ("p", "[")):
            return _SENT if t[1] in _CANON_NAMES else env.get(t[1].split(".")[-1])
        return None
    while k < len(toks):
        first = operand(toks[k], toks[k + 1] if k + 1 < len(toks) else None)
        if first is None or (toks[k][0] == "i" and first is None):
            k += 1; continue
        parts, j, strings = [first], k + 1, toks[k][0] == "s"
        while j + 1 < len(toks) and toks[j] == ("p", "+"):
            nv = operand(toks[j + 1], toks[j + 2] if j + 2 < len(toks) else None)
            if nv is None:
                break
            parts.append(nv); strings = strings or toks[j + 1][0] == "s"; j += 2
        if strings or len(parts) > 1:
            out.append((k, "".join(parts)))
        k = j
    return out


def _js_env(toks):
    env = {}
    for _ in range(3):
        for k in range(len(toks) - 2):
            if toks[k][0] == "i" and toks[k + 1] == ("p", "=") and toks[k + 2] != ("p", "="):
                name = toks[k][1].split(".")[-1]
                chain = [c for c in _js_chains(toks[k + 2:k + 40], env) if c[0] == 0]
                if chain and _UNKNOWN not in chain[0][1]:
                    env[name] = chain[0][1]
    return env


def _js_hits(source: str, where: str) -> list[str]:
    toks = _js_tokens(source)
    env = _js_env(toks)
    return [f"{where}:#{k}" for k, text in _js_chains(toks, env) if _altformel(text)]


def _frontend_files():
    root = BACKEND.parent / "ares-desktop" / "frontend"
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root).as_posix()
        if (path.suffix in _FRONT_EXT and path.is_file() and "node_modules" not in rel
                and not rel.startswith(("vendor/", "reporting/dist/")) and "/generated/" not in rel
                and not rel.endswith((".test.ts", ".test.tsx"))):
            yield rel, path


def _scan_all() -> list[str]:
    seed = _core_seed()
    hits = []
    for root in _BACKEND_ROOTS:
        for path in sorted((BACKEND / root).rglob("*.py")):
            hits += _py_hits(path.read_text(encoding="utf-8-sig"), path.relative_to(BACKEND).as_posix(), seed)
    for rel, path in _frontend_files():
        hits += _js_hits(path.read_text(encoding="utf-8-sig", errors="replace"), "frontend/" + rel)
    return hits


def test_one_text_source_for_the_depleted_display():
    from core import customer_terms as T
    from core import depletion_display as D

    assert "mit 0 ausgewiesen, nie negativ" in D.FUNDING_GAP_DEFINITION_TEXT
    assert "steht beim jeweiligen Szenario" in D.FUNDING_GAP_SCENARIO_NOTE
    assert D.FUNDING_GAP_PHRASE in D.FUNDING_GAP_DEFINITION_TEXT
    # A1216 / H-401: keine zweite Quelle in customer_terms.
    for name in ("FUNDING_GAP_LABEL", "FUNDING_GAP_DEFINITION_TEXT", "FUNDING_GAP_SCENARIO_NOTE",
                 "FUNDING_GAP_SIMULATIONS_LABEL", "wealth_with_funding_gap_text", "funding_gap_simulations_text"):
        assert not hasattr(T, name), name
    assert _scan_all() == []


def test_definition_text_has_exactly_two_places_backend_source_and_one_app_pin():
    """Der Definitionstext (normalisiert) steht genau in core/depletion_display
    und genau einmal in der App (advisor-guidance.js, wortgleich); jede weitere
    Kopie -- auch gefaltet oder als Teilsatz -- ist eine zweite Quelle."""
    from core import depletion_display as D

    canon = _norm(D.FUNDING_GAP_DEFINITION_TEXT)
    key = _norm("nie negativ. Die " + D.FUNDING_GAP_PHRASE + " ist die Summe der Ausgaben")
    seed = _core_seed()
    places = []
    for root in _BACKEND_ROOTS:
        for path in sorted((BACKEND / root).rglob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8-sig"))
            env = _py_env(tree, seed)
            for n in ast.walk(tree):
                if isinstance(n, (ast.Assign, ast.AnnAssign)) and n.value is not None:
                    v = _py_fold(n.value, env)
                    if v and key in _norm(v):
                        places.append(path.relative_to(BACKEND).as_posix())
    front = []
    for rel, path in _frontend_files():
        toks = _js_tokens(path.read_text(encoding="utf-8-sig", errors="replace"))
        for _k, text in _js_chains(toks, {}):
            if key in _norm(text):
                front.append((rel, _norm(text) == canon))
    assert places == ["core/depletion_display.py"], places
    assert front == [("advisor-guidance.js", True)], front
    js = (FRONTEND / "advisor-guidance.js").read_text(encoding="utf-8")
    assert js.count("var FUNDING_GAP_DEFINITION_TEXT = '" + D.FUNDING_GAP_DEFINITION_TEXT + "';") == 1
    assert "window.aresFundingGapDefinitionText = FUNDING_GAP_DEFINITION_TEXT;" in js
    assert "el.title = FUNDING_GAP_DEFINITION_TEXT;" in js
    mv = (FRONTEND / "mandate-view.js").read_text(encoding="utf-8")
    assert mv.count("(window.aresFundingGapDefinitionText || '')") == 1


_EVASIONS = [
    # (Name, Sprache, Quelltext) -- A1200b C1..C3 und weitere Formen
    ("C1 Verkettung", "py", 'L = "Finanzierungslücke"\nX = "Werte unter null zeigen die " + L + "."\n'),
    ("C1 Import aus core", "py", 'from core.depletion_display import FUNDING_GAP_PHRASE\nX = "Werte unter null zeigen die " + FUNDING_GAP_PHRASE\n'),
    ("C1 T.NAME", "py", 'from core import depletion_display as D\nX = "Werte unter null zeigen die " + D.FUNDING_GAP_PHRASE\n'),
    ("C2 f-String", "py", 'L = "Finanzierungslücke"\nX = f"Werte unter null zeigen die {L}."\n'),
    ("C3 Synonym", "py", 'X = "Negative Endwerte zeigen die Finanzierungslücke."\n'),
    ("umgekehrt", "py", 'X = "Finanzierungslücke am Ende der Prognose (Wert unter null)."\n'),
    ("Fehlbetrag", "py", 'X = "Werte kleiner als 0 sind ein Fehlbetrag."\n'),
    ("weiches Trennzeichen", "py", 'X = "Werte un\\u00adter null zeigen die Finanzierungs\\u00adlücke."\n'),
    ("ue-Schreibweise", "py", 'X = "Werte unter null zeigen die Finanzierungsluecke."\n'),
    ("in Funktion", "py", 'def f():\n    lab = "Finanzierungslücke"\n    return "Werte unter null: " + lab\n'),
    ("JS alt mandate-view", "js", "el.title = 'Werte unter null werden als Finanzierungslücke ausgewiesen, nicht als Vermögen.';"),
    ("JS alt advisor-guidance", "js", "el.title = 'Finanzierungslücke am Ende der Prognose (Wert unter null).';"),
    ("JS Verkettung", "js", "var L = 'Finanzierungsl\\u00fccke'; el.title = 'Werte unter null zeigen die ' + L;"),
    ("JS Template", "js", "var L = 'Finanzierungslücke'; el.title = `Negative Endwerte zeigen die ${L}`;"),
    ("TSX Entity", "js", "const t = 'Werte unter null zeigen die Finanzierungsl&uuml;cke';"),
]
_ALLOWED = [
    ("Regel verneint", "py", 'X = "Aufgebrauchtes Vermögen wird mit 0 ausgewiesen, nie negativ. Die Finanzierungslücke ist"\n'),
    ("Grafik", "py", 'X = "Die Grafik endet bei null: aufgebrauchtes Vermögen wird nicht negativ dargestellt; (Finanzierungslücke)."\n'),
    ("Doku-String", "py", 'def f():\n    """Werte unter null sind die Finanzierungslücke."""\n'),
    ("Quelle", "js", "el.title = FUNDING_GAP_DEFINITION_TEXT;"),
    ("JS Kommentar", "js", "// Werte unter null = Finanzierungsluecke\nvar a = 'x';"),
    ("JS Code, kein Text", "js", "if (v < 0) el.textContent = 'Finanzierungslücke';"),
    ("Regex-Literal", "js", "var r = /unter null/; var t = 'Finanzierungslücke';"),
]


@pytest.mark.parametrize("name, lang, src", _EVASIONS, ids=[e[0] for e in _EVASIONS])
def test_guard_catches_evasions(name, lang, src):
    hits = _py_hits(src, "probe", _core_seed()) if lang == "py" else _js_hits(src, "probe")
    assert hits, name


@pytest.mark.parametrize("name, lang, src", _ALLOWED, ids=[e[0] for e in _ALLOWED])
def test_guard_has_no_false_alarm_on_the_rule_itself(name, lang, src):
    hits = _py_hits(src, "probe", _core_seed()) if lang == "py" else _js_hits(src, "probe")
    assert hits == [], name


def test_app_tooltips_use_the_one_definition_at_runtime(tmp_path):
    """Laufzeit (Node, DOM der KN-U-Tests): Kennzahl der Asset-Allokation und
    Review-Kachel tragen den Definitionstext der einen Quelle als Tooltip."""
    from core import depletion_display as D
    from tests.test_kn_u_frontend_units import _run

    shim = tmp_path / "shim.js"  # advisor-guidance.js haengt Karten per querySelector ein
    shim.write_text("document.querySelector=function(){return null;};", encoding="utf-8")
    out = _run("""
      var v = new El('aa-proj-wealth'); v.previousElementSibling = new El('aa-proj-label'); EL['aa-proj-wealth'] = v;
      var res = {monte_carlo:{target_p50_series_rappen:[45000000,1000,-500,-80333600],year_labels:[2026,2044,2045,2055]}};
      markProjectionDepletion('aa-proj-wealth', -80333600, res);
      strategyState.allocation={buckets:[1],monte_carlo:res.monte_carlo,simulation:{year_labels:[2026,2044,2045,2055]}};
      renderStrategySummary();
      return {aa: v.title, sr: EL['sr-proj-wealth'].title};
    """, extra_sources=(shim, FRONTEND / "advisor-guidance.js"))
    assert out["aa"] == D.FUNDING_GAP_DEFINITION_TEXT, out
    assert out["sr"] == ("Mittlerer Verlauf: Das Vermögen reicht nicht bis zum Ende der Prognose. "
                         + D.FUNDING_GAP_DEFINITION_TEXT), out
    assert "unter null" not in out["aa"] + out["sr"]


# ------------------------------------------------- A1200b F2: Risikoprofil-PDF wie das Gate

class _M:
    def __init__(self, mandate_type, raw):
        self.mandate_type = mandate_type
        self.tenant = SimpleNamespace(min_risk_score_for_mandate_bps=raw)


@pytest.mark.parametrize("raw", [-1, "x", 10001, 2600.9, True])
def test_pdf_sentence_follows_the_gate_rule_for_advisory_and_discretionary(raw):
    from core import customer_terms as T
    from core.reason_codes import DomainError
    from routers.pdf_reports import _min_risk_score_lines
    from services.risk_assessment_semantics import assert_minimum_risk_score_for_assessment as gate

    # Anlageberatung: das Gate laesst durch -> auch das PDF (kein Satz, keine Sperre).
    assert gate(_M("Anlageberatung", raw), object()) is None
    assert _min_risk_score_lines(_M("Anlageberatung", raw), object(), 26) == ()
    # Vermoegensverwaltung: beide sperren mit demselben Code und Text.
    with pytest.raises(DomainError) as pdf:
        _min_risk_score_lines(_M("Vermögensverwaltung", raw), object(), 26)
    assert (pdf.value.http_status, pdf.value.reason_code, pdf.value.message) == (409, CODE, T.MIN_RISK_SCORE_INVALID_MESSAGE)
    # Anlageberatung mit gueltiger Schwelle: kein VV-Satz (dieselbe Regel wie das Gate).
    assert _min_risk_score_lines(_M("Anlageberatung", 2600), object(), 25) == ()
    assert _min_risk_score_lines(_M("Vermögensverwaltung", 2600), object(), 25) == (
        (T.MIN_RISK_SCORE_PDF_TITLE, T.MIN_RISK_SCORE_PDF_BELOW_TEXT),)


from tests.test_pdf_reports_override_reason_quality import (  # noqa: E402,F401  (Fixtures)
    _pdf_text,
    _seed_mandate_with_override,
    advisor_user,
    auth_client,
    session_factory,
)


@pytest.mark.parametrize("mandate_type, status", [("Anlageberatung", 200), ("Vermögensverwaltung", 409)])
def test_risk_profile_pdf_over_http_with_invalid_firm_minimum(auth_client, advisor_user, session_factory,
                                                             mandate_type, status):
    import sqlalchemy as sa

    from core import customer_terms as T
    from models.mandates import Mandate
    from models.tenant import Tenant

    mid = _seed_mandate_with_override(session_factory, advisor_user, override_reason=(
        "Der Kunde wünscht ausdrücklich eine höhere Aktienquote, weil er über weiteres, "
        "hier nicht erfasstes Vermögen verfügt und Verluste tragen kann."), mandate_id="mdt-a1200b-" + str(status))
    with session_factory() as db:
        db.add(Tenant(id="t-a1200b", display_name="Firma AG", slug="firma-a1200b", hosting_tier="tier_1",
                      license_status="trial", is_active=1, created_at="2027-01-02T00:00:00Z",
                      updated_at="2027-01-02T00:00:00Z"))
        db.flush()
        m = db.get(Mandate, mid)
        m.tenant_id, m.mandate_type = "t-a1200b", mandate_type
        db.commit()
        db.execute(sa.text("PRAGMA ignore_check_constraints = ON"))
        db.execute(sa.text("UPDATE tenants SET min_risk_score_for_mandate_bps = -1 WHERE id = 't-a1200b'"))
        db.commit()
        db.execute(sa.text("PRAGMA ignore_check_constraints = OFF"))
        assert db.execute(sa.text("SELECT min_risk_score_for_mandate_bps FROM tenants WHERE id='t-a1200b'")).scalar() == -1
    resp = auth_client.get(f"/mandates/{mid}/reports/risikoprofil.pdf")
    assert resp.status_code == status, resp.text[:400]
    if status == 200:
        text = " ".join(_pdf_text(resp.content).split())
        assert T.MIN_RISK_SCORE_PDF_TITLE not in text and "ungültig" not in text
    else:
        assert CODE in resp.text


# ------------------------------------------------- A1200b F3: ein Sperrtext, eine Bereichsregel

def test_mask_has_no_own_block_text_and_no_range_rule():
    src = (FRONTEND / "admin-house-policy.js").read_text(encoding="utf-8")
    fill = src[src.index("function fillMinRiskScore("):src.index("async function loadMinRiskScore(")]
    save = src[src.index("async function saveMinRiskScore("):src.index("// ---------------- Einbau") if "// ---------------- Einbau" in src else src.index("function mount(")]
    assert "RISK_SCORE_FIRM_MINIMUM_INVALID" not in src  # kein eigener Wortlaut im REASONS-Katalog
    assert "Mindestscore ist ungültig" not in src and "ungültig gespeichert" not in src
    assert "t.min_risk_score_for_mandate_block_text" in fill
    for rule in ("10000", ">= 1", "<= 10000", "Math.floor"):
        assert rule not in fill + save, rule
