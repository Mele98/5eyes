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
            "client-compliance.js", "user-messages.js", "session-security.js", "advisor-closing.js",
            "eligibility-overrides.js")
FORBIDDEN = {
    # H-291: auch hinter einer Escape-Funktion (ares-main-09.js: «' ['+escapeHtml(guard.reason_code…»)
    "Reason-Code in Klammern an Text gehaengt": re.compile(
        r"""['"] ?\[['"]\s*\+\s*(?:[\w.]+\(\s*)?[\w.]*reason_code"""),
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
    "+'Strategie nicht freigegeben')+' ['+escapeHtml(guard.reason_code||'')+']</div>'",
    "html += ' [' + esc(item.reason_code) + ']';",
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


# ---------------------------------------------------------------------------
# R2-03 (Codex H-284 Runde 2 / H-287): Fehlerdaten und Anzeigetext getrennt.
# Fachliche Weichen lesen Code, Status oder Fehlerklasse -- nie den Wortlaut.
# ---------------------------------------------------------------------------

_R2_03_NODE = r"""
const fs = require('fs');
const [msgFile, mainNine, mainTwelve, eligFile] = process.argv.slice(1);
global.window = global;
require(msgFile);
const src = fs.readFileSync(mainNine, 'utf8');
const start = src.indexOf('const API = {');
const end = src.indexOf('\n};', start);
global.localStorage = global.sessionStorage = {getItem(){ return null; }, setItem(){}, removeItem(){}};
window.AresAPI = {resolveBaseUrl: async () => 'http://ares.test'};
let next = null;
global.fetch = async () => { if (next instanceof Error) throw next; return next; };
eval(src.slice(start, end + 3).replace('const API', 'global.API'));

// Der 401-Zweig der Anmeldung, wie er im Produkt steht.
const a = src.indexOf('} else if (e.status === 401) {');
const b = src.indexOf('} else if (e.status === 403) {', a);
const branch = src.slice(a + '} else if (e.status === 401) {'.length, b);
function login401(e) {
  const els = {'login-2fa-row': {style: {display: 'none'}}, 'login-totp': {value: '123456', focused: false, focus(){ this.focused = true; }}};
  const document = {getElementById: (id) => els[id]};
  const errEl = {textContent: ''};
  eval(branch);
  return {row: els['login-2fa-row'].style.display, code: els['login-totp'].value, text: errEl.textContent};
}
async function apiError(status, body) {
  next = {ok: false, status, headers: {get(){ return null; }}, text: async () => body};
  try { await API.fetch('/auth/login'); } catch (e) { return e; }
  return null;
}
const elig = fs.readFileSync(eligFile, 'utf8');
const ea = elig.indexOf('function eligOverrideIsBlocked(e){');
const eb = elig.indexOf('\n}\n', ea) + 2;
eval("var ELIG_OVERRIDE_MISSING_CODE='OVERRIDE_EVIDENCE_MISSING';" + elig.slice(ea, eb) + ';global.blocked=eligOverrideIsBlocked;');

(async () => {
  const out = {};
  const j = JSON.stringify;
  const cases = {
    required_a: [401, j({detail: {reason_code: 'TOTP_CODE_REQUIRED', message: '2FA-Code erforderlich'}})],
    required_b: [401, j({detail: {reason_code: 'TOTP_CODE_REQUIRED', message: 'Zweiter Faktor erforderlich'}})],
    invalid_a: [401, j({detail: {reason_code: 'TOTP_CODE_INVALID', message: '2FA-Code falsch'}})],
    invalid_b: [401, j({detail: {reason_code: 'TOTP_CODE_INVALID', message: 'Der Code des zweiten Faktors stimmt nicht'}})],
    replayed: [401, j({detail: {reason_code: 'TOTP_CODE_REPLAYED', message: '2FA-Code bereits verwendet'}})],
    text_only_required: [401, j({detail: '2FA-Code erforderlich'})],
    text_other_code: [401, j({detail: {reason_code: 'SOMETHING_ELSE', message: '2FA-Code erforderlich'}})],
    password: [401, j({detail: 'Benutzername oder Passwort falsch'})],
  };
  out.login = {};
  for (const k of Object.keys(cases)) out.login[k] = login401(await apiError(cases[k][0], cases[k][1]));

  // Transport: Klasse am Fehlerobjekt, unabhaengig vom Browsertext.
  out.net = [];
  for (const text of ['Failed to fetch', 'NetworkError when attempting to fetch resource.', 'Load failed', 'Verbindung getrennt (Testwert)']) {
    next = new TypeError(text);
    try { await API.fetch('/x'); } catch (e) { out.net.push(AresUserMessages.isNetworkError(e)); }
  }
  const abort = new Error('aborted'); abort.name = 'AbortError'; next = abort;
  try { await API.fetch('/x'); } catch (e) { out.abort = {net: AresUserMessages.isNetworkError(e), status: e.status}; }
  const http = await apiError(500, j({detail: 'Failed to fetch'}));
  out.httpWithNetworkWording = AresUserMessages.isNetworkError(http);
  out.plainWithNetworkWording = AresUserMessages.isNetworkError(new Error('Failed to fetch'));

  // Laufzeit-Ueberlauf: Klasse, nicht Wortlaut.
  out.overflow = [AresUserMessages.isRuntimeOverflow(new RangeError('zu tiefe Verschachtelung')),
    AresUserMessages.isRuntimeOverflow(new Error('Maximum call stack size exceeded')),
    AresUserMessages.isRuntimeOverflow(Object.assign(new Error('too much recursion'), {status: 500}))];

  // Anzeige: fremdsprachige Meldung nie an die Oberflaeche, Original bleibt am Objekt.
  const syn = await apiError(409, j({detail: {reason_code: 'SYNTHETIC', message: 'Synthetic fixture unavailable'}}));
  out.synthetic = {detail: syn.detail, message: syn.message, code: syn.reasonCode, bodyKeepsOriginal: syn.body.indexOf('Synthetic fixture unavailable') >= 0};
  const known = await apiError(409, j({detail: {reason_code: 'KYC_REVIEW_POLICY_EXPIRED', message: 'Policy window has expired'}}));
  out.knownCode = known.detail;
  const german = await apiError(409, j({detail: {reason_code: 'SYNTHETIC', message: 'Die Vorgabe ist für dieses Mandat nicht zulässig.'}}));
  out.german = german.detail;
  out.short = (await apiError(403, j({detail: 'Konto deaktiviert.'}))).detail;

  // Produkt-Override: Code-Feld bzw. Code-Marke, nie Wortlaut.
  out.elig = [
    blocked({status: 422, body: j({detail: 'Produkteignung Fonds Alpha: Override fehlt [OVERRIDE_EVIDENCE_MISSING].'})}),
    blocked({status: 422, body: j({detail: 'Anderer Wortlaut, gleicher Befund [OVERRIDE_EVIDENCE_MISSING]; weiterer Satz.'})}),
    blocked({status: 422, body: j({detail: {reason_code: 'X', positions: [{reason_codes: ['OVERRIDE_EVIDENCE_MISSING']}]}})}),
    blocked({status: 422, body: j({detail: 'Produkteignung Fonds Beta: ausserhalb des Risikobands; Override fehlt [RISK_BAND_MISMATCH, OVERRIDE_EVIDENCE_MISSING].'})}),
    blocked({status: 422, body: j({detail: 'Der Nachweis OVERRIDE_EVIDENCE_MISSING wird im Text nur erwähnt.'}), detail: 'OVERRIDE_EVIDENCE_MISSING'}),
    blocked({status: 422, body: j({detail: 'Produkteignung: Override fehlt [OVERRIDE_EVIDENCE_MISSING_ELSEWHERE].'})}),
    blocked({status: 422, body: j({detail: 'Produkteignung: zwei Befunde [RISK_BAND_MISMATCH, OVERRIDE_EVIDENCE_MISSING_ELSEWHERE].'})}),
    blocked({status: 422, reasonCode: 'OVERRIDE_EVIDENCE_MISSING', body: j({detail: 'Override fehlt'})}),
  ];
  process.stdout.write(JSON.stringify(out));
})().catch((e) => { console.error(e); process.exit(1); });
"""


def _r2_03():
    if shutil.which("node") is None:
        pytest.skip("node nicht verfuegbar")
    proc = subprocess.run(
        ["node", "-e", _R2_03_NODE, str(FRONT / "user-messages.js"), str(FRONT / "ares-main-09.js"),
         str(FRONT / "ares-main-12.js"), str(FRONT / "eligibility-overrides.js")],
        capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


def test_r2_03_login_factor_follows_the_code_not_the_wording():
    login = _r2_03()["login"]
    required = {"row": "", "code": "123456", "text": "Bitte 2FA-Code aus Ihrem Authenticator eingeben."}
    retry = {"row": "", "code": "", "text": "2FA-Code falsch. Bitte erneut versuchen."}
    hidden = {"row": "none", "code": "", "text": "Benutzername oder Passwort falsch."}
    # gleicher Code, zwei Wortlaute -> identischer Ablauf
    assert login["required_a"] == login["required_b"] == required, login
    assert login["invalid_a"] == login["invalid_b"] == login["replayed"] == retry, login
    # gleicher Wortlaut, kein bzw. anderer Code -> keine Aktion wegen des Textes
    assert login["text_only_required"] == login["text_other_code"] == login["password"] == hidden, login


def test_r2_03_transport_and_runtime_errors_are_classified_by_type():
    out = _r2_03()
    assert out["net"] == [True, True, True, True], out  # jeder Wortlaut eines gescheiterten fetch()
    assert out["abort"] == {"net": False, "status": 408}, out
    assert out["httpWithNetworkWording"] is False and out["plainWithNetworkWording"] is False, out
    assert out["overflow"] == [True, False, False], out


def test_r2_03_foreign_server_text_never_reaches_the_user():
    out = _r2_03()
    neutral = "Die Aktion ist im aktuellen Zustand nicht möglich."
    assert out["synthetic"] == {"detail": neutral, "message": neutral, "code": "SYNTHETIC", "bodyKeepsOriginal": True}, out
    assert out["knownCode"] == "Frist abgelaufen", out          # bekannter Code -> eigener Satz
    assert out["german"] == "Die Vorgabe ist für dieses Mandat nicht zulässig.", out
    assert out["short"] == "Konto deaktiviert.", out             # kurzer deutscher Satz bleibt


def test_r2_03_product_override_block_reads_code_fields_only():
    assert _r2_03()["elig"] == [True, True, True, True, False, False, False, False]


def test_r2_03_guard_no_error_branch_on_message_wording():
    """Kein Modul verzweigt mehr auf den Wortlaut einer Fehlermeldung."""
    pattern = re.compile(
        r"(?:\b(?:e|err|error|ex|ce|me|fe)\b\s*(?:&&\s*\w+\s*)?\.(?:detail|message)\b[^;\n]{0,24}"
        r"|\b(?:detail|__det|__m|errDetail|reason)\b\)?(?:\.toLowerCase\(\))?)\.(?:indexOf|includes|match|search|startsWith)\(")
    offenders = []
    for js in sorted(FRONT.glob("*.js")):
        for no, line in enumerate(js.read_text(encoding="utf-8").splitlines(), 1):
            if pattern.search(line) or re.search(r"/[^/\n]*(?:Failed to fetch|NetworkError|call stack)[^/\n]*/i?\.test\(", line):
                offenders.append(f"{js.name}:{no}: {line.strip()[:120]}")
    assert offenders == [], offenders
    twelve = (FRONT / "ares-main-12.js").read_text(encoding="utf-8")
    nine = (FRONT / "ares-main-09.js").read_text(encoding="utf-8")
    for needle in ("Failed to fetch", "'NetworkError'", "NetworkError|", "Load failed", "'Maximum call'", "'call stack'", "indexOf('Bandbreiten')"):
        assert needle not in twelve and needle not in nine, needle
    # kein persistenter Reset der Bandvorgaben im Fehlerzweig der Strategieberechnung
    assert "retriedAfterBandReset&&" not in twelve and "prefs.bands={};\n      persistAllocationPreferences(prefs);" not in twelve
    assert "Diagnose Stack-Overflow" not in twelve and "Stack-Overflow — Zyklus" not in twelve  # keine Frames im Kundenmodus
    assert twelve.count("AresUserMessages.isRuntimeOverflow(e)") == 2


@pytest.mark.parametrize("snippet", [
    "if (e.detail.indexOf('2FA') >= 0) {",
    "if((e.message||'').includes('Failed to fetch')){",
    "if(detail.indexOf('Bandbreiten')>=0){",
    "var x = String(err.message).match(/NetworkError/);",
    "if(__m.indexOf('call stack')>=0||__m.toLowerCase().indexOf('recursion')>=0){",
])
def test_r2_03_guard_positive_controls(snippet):
    pattern = re.compile(
        r"(?:\b(?:e|err|error|ex|ce|me|fe)\b\s*(?:&&\s*\w+\s*)?\.(?:detail|message)\b[^;\n]{0,24}"
        r"|\b(?:detail|__det|__m|errDetail|reason)\b\)?(?:\.toLowerCase\(\))?)\.(?:indexOf|includes|match|search|startsWith)\(")
    assert pattern.search(snippet), snippet


def test_r2_03_server_sends_typed_second_factor_status():
    from core.reason_codes import ReasonCode

    source = (Path(__file__).resolve().parents[1] / "routers" / "auth.py").read_text(encoding="utf-8")
    for code in ("TOTP_CODE_REQUIRED", "TOTP_CODE_INVALID", "TOTP_CODE_REPLAYED"):
        assert ReasonCode(code).value == code
        assert f'"reason_code": ReasonCode.{code},' in source


# ---------------------------------------------------------------------------
# H-291 (Codex 20.12., #1053 x #1074): Code-Marke mit mehreren Codes.
# Am Release-Kopf blieb «Bitte warten. [SYNTH_ONE, SYNTH_TWO]» sichtbar, weil die
# Anzeige nur Marken mit genau einem Code entfernte. Soll: jede Code-Marke
# verschwindet aus dem Text; die Codes bleiben strukturiert am Fehlerobjekt
# (err.body/err.reasonCode) und steuern weiter die Programmweichen.
# ---------------------------------------------------------------------------

_H291_NODE = r"""
const fs = require('fs');
const [msgFile, mainNine, eligFile] = process.argv.slice(1);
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
const elig = fs.readFileSync(eligFile, 'utf8');
const ea = elig.indexOf('function eligOverrideIsBlocked(e){');
const eb = elig.indexOf('\n}\n', ea) + 2;
eval("var ELIG_OVERRIDE_MISSING_CODE='OVERRIDE_EVIDENCE_MISSING';" + elig.slice(ea, eb) + ';global.blocked=eligOverrideIsBlocked;');
// Waehrungsbasis-Banner, wie er im Produkt steht.
const ga = src.indexOf('function buildCmaCurrencyGuardHtml(guard){');
const gb = src.indexOf('\n}\n', ga) + 2;
global.escapeHtml = (v) => String(v).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
global.loadAllocationPreferences = () => ({});
eval(src.slice(ga, gb) + ';global.guardHtml=buildCmaCurrencyGuardHtml;');

const texts = JSON.parse(fs.readFileSync(0, 'utf8'));
(async () => {
  const out = {display: texts.map((t) => AresUserMessages.apiErrorText(409, JSON.stringify({detail: t})))};
  out.objects = texts.map((t) => AresUserMessages.apiErrorText(409, JSON.stringify({detail: {reason_code: 'SYNTH_ONE', message: t}})));
  const body = JSON.stringify({detail: {reason_code: 'OVERRIDE_EVIDENCE_MISSING',
    message: 'Produkteignung Fonds Beta: Override fehlt [RISK_BAND_MISMATCH, OVERRIDE_EVIDENCE_MISSING].'}});
  next = {ok: false, status: 422, headers: {get(){ return null; }}, text: async () => body};
  let e = null;
  try { await API.fetch('/x'); } catch (err) { e = err; }
  out.err = {detail: e.detail, message: e.message, reasonCode: e.reasonCode, bodyKeepsCodes: e.body === body};
  const multi = JSON.stringify({detail: 'Produkteignung Fonds Beta: Override fehlt [RISK_BAND_MISMATCH,OVERRIDE_EVIDENCE_MISSING].'});
  next = {ok: false, status: 422, headers: {get(){ return null; }}, text: async () => multi};
  let e2 = null;
  try { await API.fetch('/x'); } catch (err) { e2 = err; }
  out.multi = {detail: e2.detail, blocked: blocked(e2)};
  const html = guardHtml({reason_code: 'CMA_CURRENCY_MISMATCH', status: 'blocked', message: 'Die Basiswährung weicht ab.'});
  out.guard = {visible: html.replace(/<[^>]*>/g, ' '), attr: html.indexOf('data-reason-code="CMA_CURRENCY_MISMATCH"') >= 0};
  process.stdout.write(JSON.stringify(out));
})().catch((e) => { console.error(e); process.exit(1); });
"""

H291_DISPLAY = [
    ("Bitte warten. [SYNTH_ONE]", "Bitte warten."),                       # Einzelcode-Kontrolle
    ("Bitte warten. [SYNTH_ONE, SYNTH_TWO]", "Bitte warten."),            # Codex-Fall
    ("Bitte warten. [SYNTH_ONE,SYNTH_TWO]", "Bitte warten."),             # ohne Leerzeichen
    ("Bitte warten [SYNTH_ONE , SYNTH_TWO , SYNTH_THREE].", "Bitte warten."),  # Punkt nach der Marke
    ("Bitte warten.[SYNTH_ONE, SYNTH_TWO]", "Bitte warten."),             # Punkt vor der Marke
    ("Bitte warten. [SYNTH_ONE, SYNTH_TWO].", "Bitte warten."),           # Punkt vor und nach der Marke
    ("[SYNTH_ONE, SYNTH_TWO] Bitte warten.", "Bitte warten."),            # Marke am Satzanfang
    ("Produkteignung Fonds Beta: Override fehlt [RISK_BAND_MISMATCH, OVERRIDE_EVIDENCE_MISSING]; weiterer Satz.",
     "Produkteignung Fonds Beta: Override fehlt; weiterer Satz."),
    ("Bitte neu laden [allocation_version_conflict, allocation_version_missing].", "Bitte neu laden."),
    # Codex H-297b F7: Semikolon als Trenner
    ("Bitte warten. [SYNTH_ONE; SYNTH_TWO]", "Bitte warten."),
    ("Bitte warten [SYNTH_ONE;SYNTH_TWO, SYNTH_THREE].", "Bitte warten."),
    # keine Code-Marke: bleibt unveraendert
    ("Korrelation ausserhalb des Bereichs [-1, 1] – bitte prüfen.",
     "Korrelation ausserhalb des Bereichs [-1, 1] – bitte prüfen."),
    ("Wert [1, 2] bleibt.", "Wert [1, 2] bleibt."),
    ("Zulässige Währungen [CHF, EUR].", "Zulässige Währungen [CHF, EUR]."),  # Abkürzungen ohne Code-Wort
    ("Bereich [1; 2] bleibt.", "Bereich [1; 2] bleibt."),                    # Semikolon ohne Code-Wort
]


def _h291():
    if shutil.which("node") is None:
        pytest.skip("node nicht verfuegbar")
    proc = subprocess.run(
        ["node", "-e", _H291_NODE, str(FRONT / "user-messages.js"), str(FRONT / "ares-main-09.js"),
         str(FRONT / "eligibility-overrides.js")],
        input=json.dumps([t for t, _e in H291_DISPLAY]), capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


def test_h291_code_marks_with_several_codes_leave_the_readable_text():
    out = _h291()
    expected = [e for _t, e in H291_DISPLAY]
    assert out["display"] == expected, out["display"]
    assert out["objects"] == expected, out["objects"]  # Meldung im Objekt detail.message gleich behandelt
    for shown in out["display"] + out["objects"]:
        assert not re.search(r"\[\s*[A-Za-z][A-Za-z0-9]*_[A-Za-z0-9_]*\s*(?:[,;]|\])", shown), shown


def test_h291_structured_codes_stay_available_for_program_branches():
    out = _h291()
    text = "Produkteignung Fonds Beta: Override fehlt."
    assert out["err"] == {"detail": text, "message": text, "reasonCode": "OVERRIDE_EVIDENCE_MISSING",
                          "bodyKeepsCodes": True}, out["err"]
    # Override-Weiche liest die Marke aus err.body, die Anzeige ist ohne Codes.
    assert out["multi"] == {"detail": text, "blocked": True}, out["multi"]


def test_h291_currency_guard_banner_shows_no_code_mark():
    guard = _h291()["guard"]
    assert "Strategie nicht freigegeben" in guard["visible"], guard
    assert "CMA_CURRENCY_MISMATCH" not in guard["visible"], guard
    assert guard["attr"] is True  # Code bleibt maschinenlesbar am Element


_H291_FINALIZE_NODE = r"""
const fs = require('fs');
const [msgFile, eligFile] = process.argv.slice(1);
global.window = global;
require(msgFile);
const elig = fs.readFileSync(eligFile, 'utf8');
const ea = elig.indexOf('function eligOverrideIsBlocked(e){');
const eb = elig.indexOf('\n}\n', ea) + 2;
eval("var ELIG_OVERRIDE_MISSING_CODE='OVERRIDE_EVIDENCE_MISSING';" + elig.slice(ea, eb) + ';global.blocked=eligOverrideIsBlocked;');
const msgs = JSON.parse(fs.readFileSync(0, 'utf8'));
process.stdout.write(JSON.stringify(msgs.map((m) => {
  const body = JSON.stringify({detail: m});
  return {shown: AresUserMessages.apiErrorText(422, body), blocked: blocked({status: 422, body})};
})));
"""


def test_h291_real_finalization_findings_show_text_and_keep_codes_apart():
    """#1053 x #1074: die Finalisierung meldet ihre Befunde als «Text; Text [A, B].»
    (services/product_eligibility_finalization.py). Mit den echten Texten und Codes:
    der Anzeigetext enthaelt die deutschen Saetze und keinen Code; die
    Override-Weiche erkennt den Code weiterhin aus der Antwort."""
    from services import product_eligibility_finalization as fin

    source = Path(fin.__file__).read_text(encoding="utf-8")
    fmt = """errors.append(f"Produkteignung {name}: {texts} [{', '.join(dict.fromkeys(blocking))}].")"""
    assert fmt in source  # Format der Serverantwort, wie unten nachgebildet

    override = "OVERRIDE_EVIDENCE_MISSING"
    codes = [c for c in fin._REASON_TEXT if c not in fin.WARNING_ONLY_REASON_CODES and c != override]
    assert len(codes) >= 3
    cases = []
    for first, second in zip(codes, codes[1:] + codes[:1]):
        blocking = [first, second, override] if first == codes[0] else [first, second]
        texts = "; ".join(fin._REASON_TEXT.get(c, c) for c in blocking)
        cases.append((f"Produkteignung Fonds Alpha: {texts} [{', '.join(blocking)}].",
                      f"Produkteignung Fonds Alpha: {texts}.", override in blocking))
    if shutil.which("node") is None:
        pytest.skip("node nicht verfuegbar")
    proc = subprocess.run(["node", "-e", _H291_FINALIZE_NODE, str(FRONT / "user-messages.js"),
                           str(FRONT / "eligibility-overrides.js")],
                          input=json.dumps([m for m, _s, _b in cases]), capture_output=True, text=True,
                          encoding="utf-8", timeout=60)
    assert proc.returncode == 0, proc.stderr
    out = json.loads(proc.stdout)
    assert [o["shown"] for o in out] == [s for _m, s, _b in cases]
    assert [o["blocked"] for o in out] == [b for _m, _s, b in cases]
    for o in out:
        assert not re.search(r"\b[A-Z][A-Z0-9]*_[A-Z0-9_]+\b", o["shown"]), o
