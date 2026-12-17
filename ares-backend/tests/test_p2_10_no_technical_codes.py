"""P2-10 (H-282/H-284): technische Codes und englische Meldungen an Nutzer.

Befund am Code (schlimmste Stellen, alle an einer Fehlerantwort des Servers):
* API-Schicht (ares-main-09.js): ``message + ' [' + reason_code + ']'`` --
  jeder strukturierte Fehler zeigte den Reason-Code; ``err.message`` begann mit
  «API 409: »; nicht-JSON-Antworten («Internal Server Error», HTML) und
  Objekte ohne ``message`` (``JSON.stringify``) gingen roh an die Oberflaeche;
  Pydantic-Fehler kamen englisch («Field required»).
* PDF-Download: «PDF-Generierung fehlgeschlagen (HTTP 409): {json}».
* Ziel-Einstufung: «… [REASON_CODE]»; Vier-Augen-Entscheide und
  Vertragsschicht: unbekannter Code als Text; KYC-Banner: «Grund:
  KYC_REVIEW_POLICY_MISSING.»; Audit-Protokoll: Aktionen CREATE/UPDATE/…

Soll: deutscher Satz ueber ``user-messages.js``; der Code bleibt
maschinenlesbar am Fehlerobjekt (``err.reasonCode``/``err.body``).
Der Waechter am Ende scheitert an neuen Code-/Rohtext-Formen in den
beruehrten Oberflaechen.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

FRONT = Path(__file__).resolve().parents[2] / "ares-desktop" / "frontend"

_NODE = r"""
const fs = require('fs');
const [msgFile, mainNine] = process.argv.slice(1);
global.window = global;
require(msgFile);
const src = fs.readFileSync(mainNine, 'utf8');
const start = src.indexOf('const API = {');
const end = src.indexOf('\n};', start);
global.localStorage = global.sessionStorage = {getItem(){ return null; }, setItem(){}, removeItem(){}};
window.AresAPI = {resolveBaseUrl: async () => 'http://ares.test'};
let next = null;
global.fetch = async () => next;
eval(src.slice(start, end + 3).replace('const API', 'global.API'));
const cases = JSON.parse(fs.readFileSync(0, 'utf8'));
(async () => {
  const out = [];
  for (const c of cases) {
    next = {ok: false, status: c.status, headers: {get(){ return null; }}, text: async () => c.body};
    try { await API.fetch('/x'); out.push(null); }
    catch (e) { out.push({message: e.message, detail: e.detail, status: e.status, reasonCode: e.reasonCode}); }
  }
  out.push({
    goal: (eval(src.slice(src.indexOf('function goalRevisionErrorText('),
            src.indexOf('\n}\n', src.indexOf('function goalRevisionErrorText(')) + 2) + ';goalRevisionErrorText'))
          ({detail: {message: 'Einstufung nicht möglich [GOAL_REVISION_STALE]', reason_code: 'GOAL_REVISION_STALE'}}),
    reason: [AresUserMessages.reasonText('KYC_REVIEW_POLICY_MISSING'), AresUserMessages.reasonText('X_UNKNOWN_CODE')],
    action: [AresUserMessages.auditActionLabel('CREATE'), AresUserMessages.auditActionLabel('PASSWORD_RESET')],
  });
  process.stdout.write(JSON.stringify(out));
})().catch((e) => { console.error(e); process.exit(1); });
"""

CASES = [
    # strukturierter Fehler: Text ohne Code, Code am Objekt
    ({"status": 409, "body": json.dumps({"detail": {"reason_code": "CCX_ALLOCATION_NOT_PUBLISHABLE",
                                                     "message": "Die Soll-Allokation kann noch nicht publiziert werden."}})},
     "Die Soll-Allokation kann noch nicht publiziert werden.", "CCX_ALLOCATION_NOT_PUBLISHABLE"),
    ({"status": 500, "body": "Internal Server Error"},
     "Interner Fehler auf dem Server. Die Einzelheiten stehen im Server-Protokoll.", None),
    ({"status": 502, "body": "<html><body>Bad Gateway</body></html>"}, "Der Server ist nicht erreichbar.", None),
    ({"status": 404, "body": json.dumps({"detail": "Not Found"})}, "Der Eintrag wurde nicht gefunden.", None),
    ({"status": 409, "body": json.dumps({"detail": {"reason_code": "SOMETHING_ELSE", "positions": [1]}})},
     "Die Aktion ist im aktuellen Zustand nicht möglich.", "SOMETHING_ELSE"),
    ({"status": 422, "body": json.dumps({"detail": [
        {"type": "missing", "loc": ["body", "birth_date"], "msg": "Field required"},
        {"type": "int_parsing", "loc": ["body", "amount"], "msg": "Input should be a valid integer"},
        {"type": "value_error", "loc": ["body"], "msg": "Value error, Depot Allokation muss 10000 BP ergeben"}]})},
     "Eingaben unvollständig oder ungültig: Pflichtangabe fehlt; keine gültige Zahl; "
     "Depot Allokation muss 10000 BP ergeben.", None),
    ({"status": 403, "body": json.dumps({"detail": "Kein Zugriff auf dieses Mandat."})},
     "Kein Zugriff auf dieses Mandat.", None),
]


def _run():
    if shutil.which("node") is None:
        pytest.skip("node nicht verfuegbar")
    proc = subprocess.run(["node", "-e", _NODE, str(FRONT / "user-messages.js"), str(FRONT / "ares-main-09.js")],
                          input=json.dumps([c for c, _m, _r in CASES]), capture_output=True, text=True,
                          encoding="utf-8", timeout=60)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


def test_api_errors_reach_the_user_as_german_sentences_without_codes():
    out = _run()
    for (case, message, reason_code), got in zip(CASES, out):
        assert got["detail"] == message, (case, got)
        assert got["message"] == message  # kein «API 409: »-Praefix
        assert got["status"] == case["status"]
        assert got["reasonCode"] == reason_code  # maschinenlesbar erhalten
        assert not re.search(r"\[[A-Z][A-Z0-9_]+\]|\bAPI \d{3}\b|[{}<>]", got["detail"]), got


def test_other_surfaces_map_codes_to_german():
    extra = _run()[-1]
    assert extra["goal"] == "Einstufung nicht möglich"
    assert extra["reason"] == ["keine Wiedervorlage-Frist erfasst", "Voraussetzung nicht erfüllt"]
    assert extra["action"] == ["Angelegt", "Passwort zurückgesetzt"]


# Waechter: neue Code-/Rohtext-Formen in den beruehrten Oberflaechen scheitern.
SURFACES = ("ares-main-09.js", "ares-main-12.js", "dual-control.js", "advice-contract.js", "kyc-review-policy.js",
            "client-compliance.js", "user-messages.js", "session-security.js", "advisor-closing.js")
FORBIDDEN = {
    "Reason-Code in Klammern an Text gehaengt": re.compile(r"""['"] ?\[['"]\s*\+\s*[\w.]*reason_code"""),
    "Reason-Code als Fallback-Text": re.compile(r"\|\|\s*[\w.]*\b(?:d|f|detail|data|item)\.reason_code\s*[;)]"),
    "Rohes JSON der Serverantwort als Text": re.compile(r"JSON\.stringify\(\s*[\w.]*detail\b"),
    "HTTP-Status im Nutzertext": re.compile(r"""['"]API ['"]\s*\+\s*res\.status|\(HTTP ['"]\s*\+\s*res\.status"""),
    "Roher Pydantic-Text als Meldung": re.compile(r"item\.msg\s*\|\|\s*item\.message\s*\|\|\s*JSON"),
    # Auflage unabhaengige Abnahme 15.12. (session-security.js: «API 403: … [READONLY_SCOPE]»)
    "Fester HTTP-Status im Fehlertext": re.compile(r"""['"]API \d{3}\b"""),
    "Reason-Code in Klammern im Meldungstext": re.compile(r"""['"][^'"\n]*\[[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+\][^'"\n]*['"]"""),
}


def test_guard_no_raw_codes_or_raw_server_text_in_touched_surfaces():
    hits = []
    for name in SURFACES:
        for line_no, line in enumerate((FRONT / name).read_text(encoding="utf-8").splitlines(), 1):
            if line.strip().startswith(("//", "*", "/*")):
                continue
            for label, rx in FORBIDDEN.items():
                if rx.search(line):
                    hits.append(f"{name}:{line_no}: {label}: {line.strip()[:120]}")
    assert not hits, "\n".join(hits)


@pytest.mark.parametrize("snippet", [
    "detail = parsed.detail.message + ' [' + parsed.detail.reason_code + ']';",
    "return REASONS[d.reason_code] || d.message || d.reason_code;",
    "detail = JSON.stringify(parsed.detail);",
    "const err = new Error('API '+res.status+': '+detail);",
    "var msg='PDF fehlgeschlagen (HTTP '+res.status+')';",
    "return String(item.msg || item.message || JSON.stringify(item));",
    "var err = new Error('API 403: ' + READONLY_MESSAGE);",
    "var READONLY_MESSAGE = 'Dieses Konto hat nur Lesezugriff. [READONLY_SCOPE]';",
])
def test_guard_positive_controls(snippet):
    assert any(rx.search(snippet) for rx in FORBIDDEN.values()), snippet


def test_german_texts_have_real_umlauts_and_no_english():
    body = (FRONT / "user-messages.js").read_text(encoding="utf-8").split("*/", 1)[1]
    texts = [m for m in re.findall(r"'([^'\\\n]{6,})'", body) if " " in m]
    assert len(texts) > 30
    ascii_forms = re.compile(r"ungueltig|unvollstaendig|fuer|moeglich|geaendert|geloescht|zurueck|Eintraege|"
                             r"unterstuetzt|verfuegbar|erfuellt|Zeitueberschreitung|unzulaessig")
    assert not [t for t in texts if ascii_forms.search(t)]
    assert not [t for t in texts if re.search(r"\b(?:the|is|not|invalid|required|error|failed|should)\b", t)]


def test_audit_action_filter_is_german():
    from tests.monolith_source import read_monolith_bundle

    html = read_monolith_bundle()
    for value, label in [("CREATE", "Angelegt"), ("UPDATE", "Geändert"), ("DELETE", "Gelöscht"),
                         ("LOGIN", "Anmeldung"), ("PASSWORD_RESET", "Passwort zurückgesetzt")]:
        assert f'<option value="{value}">{label}</option>' in html
    assert "Diese Seite: angelegt " in html and "Diese Seite: CREATE" not in html


def test_module_is_loaded_before_the_api_layer_and_packaged():
    from tests.monolith_source import read_monolith_bundle

    html = read_monolith_bundle()
    tag = '<script src="./user-messages.js"></script>'
    assert html.count(tag) == 1 and html.index(tag) < html.index("const API = {")
    files = json.loads((FRONT.parent / "package.json").read_text(encoding="utf-8"))["build"]["files"]
    assert "frontend/user-messages.js" in files


def test_code_based_branches_read_reason_code_not_message():
    """P2-10: err.detail ist jetzt ein deutscher Satz ohne «[CODE]»; Code-Weichen
    muessen err.reasonCode lesen (Vorsorgebezuege 409 PENSION_*)."""
    import re
    from pathlib import Path
    front = Path(__file__).resolve().parents[2] / "ares-desktop" / "frontend"
    offenders = []
    for js in sorted(front.glob("*.js")):
        text = js.read_text(encoding="utf-8")
        for m in re.finditer(r"/[A-Z][A-Z_]{4,}/\.test\(([^)]*)\)", text):
            if "detail" in m.group(1) or "message" in m.group(1):
                offenders.append(f"{js.name}: {m.group(0)}")
    assert offenders == [], offenders
    assert "/PENSION_/.test(_ppErr.reasonCode||'')" in (front / "ares-main-12.js").read_text(encoding="utf-8")


def test_guard_no_fixed_status_prefix_in_any_frontend_module():
    """Kein Modul der Oberflaeche baut einen Fehler mit festem «API NNN»-Praefix."""
    hits = []
    for js in sorted(FRONT.glob("*.js")):
        for line_no, line in enumerate(js.read_text(encoding="utf-8").splitlines(), 1):
            if line.strip().startswith(("//", "*", "/*")):
                continue
            if FORBIDDEN["Fester HTTP-Status im Fehlertext"].search(line):
                hits.append(f"{js.name}:{line_no}: {line.strip()[:120]}")
    assert not hits, "\n".join(hits)


def test_readonly_block_reaches_the_user_without_technical_code():
    """Auflage unabhaengige Abnahme 15.12.: der Schreibschutz der Rolle
    «Lesend» (session-security.js) erzeugte ``new Error('API 403: … [READONLY_SCOPE]')``.
    Drei Stellen zeigen ``e.message`` (Vertragsvorschau, Beratungsabschluss,
    CMA-Verwaltung) und gaben das unveraendert aus. Geprueft wird der echte
    Fehler aus dem Waechter und der Text, den genau diese Stellen daraus bilden."""
    from tests.test_h224_session_security_ui import _run as run_session_security

    closing = (FRONT / "advisor-closing.js").read_text(encoding="utf-8")
    start = closing.index("  function errText(")
    err_text = closing[start:closing.index("\n  }\n", start) + 4]
    contract = (FRONT / "advice-contract.js").read_text(encoding="utf-8")
    main12 = (FRONT / "ares-main-12.js").read_text(encoding="utf-8")
    # Die drei Anzeigeformen stehen so im Code (sonst prueft der Test ins Leere).
    assert "show('ac-error', 'Vorschau nicht erstellt: ' + ((e && e.message) || '?'));" in contract
    assert "setAdminCmaError(String((e && e.message) || e || 'Unbekannter Fehler'));" in main12
    assert "return (e && e.message) || fallback;" in err_text

    out = run_session_security(err_text + r"""
      S.installReadonlyGuard(API);
      currentUser = {id: 'u-ro', role: 'readonly'};
      var e = null;
      try { await API.fetch('/mandates/m/advice-contract/preview', {method: 'POST'}); } catch (err) { e = err; }
      return {sent: sent, message: e.message, detail: e.detail, status: e.status, reasonCode: e.reasonCode,
              readonlyScope: e.readonlyScope,
              shown: ['Vorschau nicht erstellt: ' + ((e && e.message) || '?'),
                      String((e && e.message) || e || 'Unbekannter Fehler'),
                      errText(e, 'x'), errText({message: e.message}, 'x')]};
    """)
    assert out.get("error") is None, out
    assert out["sent"] == []  # nichts gesendet
    text = "Dieses Konto hat nur Lesezugriff und darf keine Daten ändern."
    assert out["message"] == text and out["detail"] == text
    # maschinenlesbar erhalten
    assert out["status"] == 403 and out["reasonCode"] == "READONLY_SCOPE" and out["readonlyScope"] is True
    assert out["shown"] == ["Vorschau nicht erstellt: " + text, text, text, text]
    for shown in out["shown"]:
        assert not re.search(r"\[[A-Z][A-Z0-9_]+\]|\bAPI \d{3}\b|[{}<>]", shown), shown
