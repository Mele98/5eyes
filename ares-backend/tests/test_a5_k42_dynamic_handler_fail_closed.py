"""H-284 A-5 (Praevention zu K-42, H-283 §2): vollstaendig dynamische
Handler-Formen schlagen fail-closed fehl.

Der K-42-Waechter (``test_h226_b3c_csp.py``) und der Generator der
Positivliste (``scripts/gen_ares_actions_allowlist.py``) lesen nur Handler, die
im Quelltext stehen: ``x-click="fn(…)"``, ``xCall('fn', …)`` und ganze
Aufruf-Texte als String-Literal. Eine Form, deren Ereignisname oder Handler
erst zur Laufzeit entsteht, ist statisch nicht herleitbar -- genau so entstand
K-42 (tote Knoepfe, der Verteiler verwarf den Namen still).

Dieser Test liest das eigene Frontend (``ares.html`` hat keine Skripte, also
``frontend/*.js`` ohne vendor/) und meldet jede Stelle, die er NICHT als sicher
beweisen kann:

* ``setAttribute``/``setAttributeNS``/``toggleAttribute`` mit nicht-literalem
  Attributnamen; mit ``on*``-Namen; mit ``x-*``-Namen und einem Wert, der kein
  vollstaendiger, vom Generator lesbarer Aufruf-Text mit erlaubten Namen ist;
* ``setAttributeNode``/``createAttribute`` (Attribut-Objekte);
* berechnete Zuweisungen ``el[ausdruck] = …``, wenn der Schluessel ``on*``/``x-*``
  ist oder enthaelt, oder der Wert eine Funktion (Funktionsausdruck, Pfeil,
  Name einer Funktion der Positivliste, Name nach Handler-Art) ist,
  oder das Ziel nach DOM-Element benannt ist (``el``, ``btn``, ``…El`` …);
* ``.on<ereignis> = 'text'`` (Text-Handler, von der CSP blockiert);
* ``Reflect.set``/``Reflect.defineProperty``/``Object.defineProperty``/
  ``__defineSetter__`` mit nicht-literalem oder ``on*``/``x-*``-Schluessel,
  ``Object.defineProperties`` immer;
* ``Object.assign`` auf ein Ziel, das kein frisches Objektliteral ist, oder mit
  ``on*``/``x-*``-Schluessel;
* String-Bausteine, die einen Attributnamen ``x-…``/``on…`` erst zusammensetzen
  (``'x-' + typ``, ```x-${typ}```).

Was davon bewusst so ist, steht in ``ALLOWLIST`` mit Begruendung; ein Eintrag,
der keine Stelle mehr trifft, laesst den Test ebenfalls scheitern.
Positivkontrollen beweisen fuer jede Form, dass der Scanner sie meldet.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
FRONT = REPO / "ares-desktop" / "frontend"
sys.path.insert(0, str(REPO / "scripts"))
from gen_ares_actions_allowlist import CODE, _calls  # noqa: E402

DISPATCHER = (FRONT / "ares-actions.js").read_text(encoding="utf-8")
ALLOWED = set(re.findall(r'^    "([^"]+)"', DISPATCHER, re.M))

HANDLER_NAME = re.compile(r"^(?:on[a-z]|x-)", re.I)
# Ausnahmen: (Datei, Regel, Textausschnitt der Fundzeile) -> Begruendung.
ALLOWLIST: dict[tuple[str, str, str], str] = {
    ("advisor-closing.js", "DYNAMIC_ATTR_NAME", "else node.setAttribute(k, attrs[k]);"):
        "Hilfsfunktion el(tag, attrs): Schluessel kommen aus Objektliteralen der Aufrufer; "
        "ein x-*/on*-Schluessel in einem Objektliteral wird von OBJECT_LITERAL_HANDLER_KEY gemeldet.",
    ("dual-control.js", "DYNAMIC_ATTR_NAME", "node.setAttribute(k, attrs[k]);"):
        "Hilfsfunktion el(tag, text, attrs): wie advisor-closing.js.",
    ("universe-readiness.js", "DYNAMIC_ATTR_NAME", "else node.setAttribute(k, attrs[k]);"):
        "Hilfsfunktion el(tag, attrs, text): wie advisor-closing.js.",
    ("ares-actions.js", "DYNAMIC_ATTR_NAME_IN_STRING", "el['on' + type]"):
        "Verteiler liest (typeof-Pruefung), schreibt keinen Handler.",
    ("ares-actions.js", "DYNAMIC_ATTR_NAME_IN_STRING", "el.getAttribute('x-' + type)"):
        "Verteiler liest das x-<ereignis>-Attribut, schreibt keins.",
    ("ares-actions.js", "DYNAMIC_ATTR_NAME_IN_STRING", "el.hasAttribute('x-' + ev.type)"):
        "Verteiler prueft das x-<ereignis>-Attribut, schreibt keins.",
    ("hud-calm.js", "COMPUTED_HANDLER_KEY", "footerClicks[b.getAttribute('x-click')] = true;"):
        "Liest den x-click-Text nur als Schluessel einer lokalen Zaehltabelle (Doppelknopf-Erkennung), schreibt keinen Handler.",
    # Probe-Stand 2026-12-15 (A-5 x K-05 / A-5 x UX-08): Stellen aus PRs, die den Waechter noch nicht kannten.
    ("backup-recovery.js", "DYNAMIC_ATTR_NAME", "n.setAttribute(k, opts.attrs[k]);"):
        "Hilfsfunktion node(tag, opts, children): alle elf Aufrufer geben attrs als Objektliteral mit den "
        "Schluesseln type/autocomplete/role/value/placeholder/accept (am Code geprueft), kein Handler.",
    ("admin-house-policy.js", "DYNAMIC_ATTR_NAME", "else n.setAttribute(key, props[key]); }"):
        "K-25c (A-5 x K-25c): Hilfsfunktion node(tag, props, children) der MWST-Karte; die Aufrufer geben props als "
        "Objektliteral (ein x-*/on*-Schluessel darin wird von OBJECT_LITERAL_HANDLER_KEY gemeldet).",
    ("hud-calm.js", "COMPUTED_HANDLER_KEY", "headClicks[b.getAttribute('x-click')] = true;"):
        "UX-08: liest den x-click-Text nur als Schluessel einer lokalen Tabelle (doppelter Kartenknopf), schreibt keinen Handler.",
    ("ares-main-12.js", "COMPUTED_ELEMENT_PROPERTY", "if(res[key]!=null)target[key]=res[key];"):
        "target ist ein Risikoprofil-Datensatz (strategyState.currentRisk/.risk), key aus fester Liste von Signatur-Feldern.",
}


def strip_comments(src: str) -> str:
    """Kommentare durch Leerzeichen ersetzen (Zeilen bleiben erhalten);
    Strings, Template-Strings und Regex-Literale bleiben unveraendert."""
    out, i, n = [], 0, len(src)
    prev = ""  # letztes signifikantes Zeichen (Regex-Erkennung)
    while i < n:
        c = src[i]
        if c == "/" and i + 1 < n and src[i + 1] == "/":
            j = src.find("\n", i)
            j = n if j < 0 else j
            out.append(" " * (j - i))
            i = j
            continue
        if c == "/" and i + 1 < n and src[i + 1] == "*":
            j = src.find("*/", i + 2)
            j = n if j < 0 else j + 2
            out.append(re.sub(r"[^\n]", " ", src[i:j]))
            i = j
            continue
        if c in "'\"`":
            j = i + 1
            while j < n and src[j] != c:
                j += 2 if src[j] == "\\" else 1
            out.append(src[i:j + 1])
            i = j + 1
            prev = c
            continue
        if c == "/" and (prev == "" or prev in "(,=:[!&|?{};+-*%<>~^"):
            j, in_class = i + 1, False
            while j < n and src[j] != "\n":
                if src[j] == "\\":
                    j += 2
                    continue
                if src[j] == "[":
                    in_class = True
                elif src[j] == "]":
                    in_class = False
                elif src[j] == "/" and not in_class:
                    break
                j += 1
            out.append(src[i:j + 1])
            i = j + 1
            prev = "/"
            continue
        out.append(c)
        if not c.isspace():
            prev = c
        i += 1
    return "".join(out)


def _balanced(text: str, start: int, open_ch: str = "(", close_ch: str = ")") -> int:
    """Index der zu ``text[start] == open_ch`` passenden Klammer (Strings beachtet)."""
    depth, i = 0, start
    while i < len(text):
        c = text[i]
        if c in "'\"`":
            j = i + 1
            while j < len(text) and text[j] != c:
                j += 2 if text[j] == "\\" else 1
            i = j + 1
            continue
        if c in "([{":
            depth += 1
        elif c in ")]}":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return len(text) - 1


def _split_args(inner: str) -> list[str]:
    args, depth, cur, i = [], 0, [], 0
    while i < len(inner):
        c = inner[i]
        if c in "'\"`":
            j = i + 1
            while j < len(inner) and inner[j] != c:
                j += 2 if inner[j] == "\\" else 1
            cur.append(inner[i:j + 1])
            i = j + 1
            continue
        if c in "([{":
            depth += 1
        elif c in ")]}":
            depth -= 1
        if c == "," and depth == 0:
            args.append("".join(cur).strip())
            cur = []
        else:
            cur.append(c)
        i += 1
    if "".join(cur).strip():
        args.append("".join(cur).strip())
    return args


def literal(expr: str) -> str | None:
    """Wert eines einzelnen String-Literals (ohne Verkettung/Interpolation)."""
    m = re.fullmatch(r"\s*(?:'((?:[^'\\]|\\.)*)'|\"((?:[^\"\\]|\\.)*)\"|`((?:[^`\\$]|\\.)*)`)\s*", expr, re.S)
    if not m:
        return None
    value = next(g for g in m.groups() if g is not None)
    return value.replace("\\'", "'").replace('\\"', '"')


def _handler_value_is_proven(expr: str) -> bool:
    value = literal(expr)
    if value is None or not CODE.match(value.strip()):
        return False
    return set(_calls(value.strip())) <= ALLOWED


CALL_RE = re.compile(r"(?:\.\s*\b(setAttribute|setAttributeNS|toggleAttribute|setAttributeNode|__defineSetter__|"
                     r"createAttribute)|(?<![\w$.])(Reflect\.set|Reflect\.defineProperty|Object\.defineProperty|"
                     r"Object\.defineProperties|Object\.assign))\s*\(")
# Ziel einer berechneten Zuweisung, das nach DOM-Element aussieht (Name).
ELEMENT_TARGET_RE = re.compile(r"(?:^|[^\w$.])(?:el|elem|element|node|btn|button|input|target|wrap|row|card|div|span|"
                               r"link|form|field|select|li|td|tr|container|host|\w+(?:El|Elem|Element|Btn|Button|"
                               r"Node|Input))\s*$")
HANDLERISH_VALUE_RE = re.compile(r"\s*(?:\w*(?:fn|Fn|handler|Handler|callback|Callback|cb|listener|Listener|func|Func))"
                                 r"\s*(?:[;,)\n}]|$)")
ASSIGN_RE = re.compile(r"\]\s*=(?![=>])")
HANDLER_PROP_STRING_RE = re.compile(r"\.on[a-z]+\s*=\s*['\"`]")
NAME_IN_STRING_RE = re.compile(r"""['"](?:[^'"\n]*[\s<])?(?:x-|on)['"]\s*\+|`[^`]*(?:^|[\s<`])(?:x-|on)\$\{""")
LITERAL_KEY_RE = re.compile(r"""(?:^|[{,]\s*)(['"])((?:on[a-z]+|x-[a-z]+))\1\s*:""", re.I)
FUNC_VALUE_RE = re.compile(r"\s*(?:async\s+)?(?:function\b|\(?\s*[\w$,\s]*\)?\s*=>)")


def scan(src: str) -> list[tuple[int, str, str]]:
    """Fundstellen ``(zeile, regel, zeilentext)`` in einem JS-Quelltext."""
    text = strip_comments(src)
    lines = src.splitlines()
    found: list[tuple[int, str, str]] = []

    def add(pos: int, rule: str) -> None:
        line_no = text.count("\n", 0, pos) + 1
        found.append((line_no, rule, lines[line_no - 1].strip() if line_no <= len(lines) else ""))

    for m in CALL_RE.finditer(text):
        name = m.group(1) or m.group(2)
        open_at = m.end() - 1
        args = _split_args(text[open_at + 1:_balanced(text, open_at)])
        if name in ("setAttribute", "setAttributeNS", "toggleAttribute"):
            shift = 1 if name == "setAttributeNS" else 0
            attr = literal(args[shift]) if len(args) > shift else None
            if attr is None:
                add(m.start(), "DYNAMIC_ATTR_NAME")
            elif attr.lower().startswith("on"):
                add(m.start(), "INLINE_HANDLER_ATTR")
            elif attr.lower().startswith("x-"):
                value = args[shift + 1] if len(args) > shift + 1 else ""
                if name == "toggleAttribute" or not _handler_value_is_proven(value):
                    add(m.start(), "UNPROVEN_HANDLER_VALUE")
        elif name in ("setAttributeNode", "Object.defineProperties"):
            add(m.start(), "ATTRIBUTE_OBJECT" if name == "setAttributeNode" else "DEFINE_PROPERTIES")
        elif name == "createAttribute":
            attr = literal(args[0]) if args else None
            if attr is None or HANDLER_NAME.match(attr):
                add(m.start(), "ATTRIBUTE_OBJECT")
        elif name in ("Reflect.set", "Reflect.defineProperty", "Object.defineProperty", "__defineSetter__"):
            key_idx = 0 if name == "__defineSetter__" else 1
            key = literal(args[key_idx]) if len(args) > key_idx else None
            if key is None or HANDLER_NAME.match(key):
                add(m.start(), "REFLECTIVE_SET")
        elif name == "Object.assign":
            if not args or not args[0].startswith("{"):
                add(m.start(), "OBJECT_ASSIGN_TARGET")
            elif any(LITERAL_KEY_RE.search(a) or re.search(r"(?:^|[{,]\s*)on[a-z]+\s*:", a) for a in args):
                add(m.start(), "OBJECT_LITERAL_HANDLER_KEY")

    for m in ASSIGN_RE.finditer(text):
        close = m.start()
        depth, j = 0, close
        while j >= 0:  # passende "[" rueckwaerts (Strings im Schluessel sind selten und kurz)
            if text[j] == "]":
                depth += 1
            elif text[j] == "[":
                depth -= 1
                if depth == 0:
                    break
            j -= 1
        if j <= 0 or not re.match(r"[\w$\])]", text[j - 1] if not text[j - 1].isspace() else " "):
            continue  # Array-Literal/Destrukturierung, keine Element-Eigenschaft
        key = text[j + 1:close]
        rhs = text[m.end():m.end() + 200]
        key_value = literal(key)
        if key_value is not None:
            if HANDLER_NAME.match(key_value):
                add(m.start(), "COMPUTED_HANDLER_KEY")
            continue
        if re.fullmatch(r"\s*-?\d+\s*", key):
            continue
        if re.search(r"""['"`](?:on|x-)""", key):
            add(m.start(), "COMPUTED_HANDLER_KEY")
        elif FUNC_VALUE_RE.match(rhs) or HANDLERISH_VALUE_RE.match(rhs):
            add(m.start(), "COMPUTED_FUNCTION_ASSIGN")
        elif ELEMENT_TARGET_RE.search(text[max(0, j - 60):j]):
            add(m.start(), "COMPUTED_ELEMENT_PROPERTY")
        else:
            ident = re.match(r"\s*([A-Za-z_$][\w$]*)\s*(?:[;,)\n}]|$)", rhs)
            if ident and ident.group(1) in ALLOWED:
                add(m.start(), "COMPUTED_FUNCTION_ASSIGN")

    for m in HANDLER_PROP_STRING_RE.finditer(text):
        add(m.start(), "STRING_HANDLER_PROPERTY")
    for m in NAME_IN_STRING_RE.finditer(text):
        add(m.start(), "DYNAMIC_ATTR_NAME_IN_STRING")
    for m in LITERAL_KEY_RE.finditer(text):
        # Objektliteral mit 'x-click':…/'onclick':… -> der Wert muss ein beweisbarer Aufruf-Text sein.
        value_start = m.end()
        end = value_start
        while end < len(text) and text[end] not in ",}\n":
            end = _balanced(text, end) + 1 if text[end] in "([{" else end + 1
        value = text[value_start:end]
        if m.group(2).lower().startswith("on") or not _handler_value_is_proven(value):
            add(m.start(), "OBJECT_LITERAL_HANDLER_KEY")
    return found


def _findings() -> list[tuple[str, int, str, str]]:
    out = []
    for p in sorted(FRONT.glob("*.js")):
        for line_no, rule, line in scan(p.read_text(encoding="utf-8")):
            out.append((p.name, line_no, rule, line))
    return out


def _allowed(finding: tuple[str, int, str, str]) -> bool:
    name, _line, rule, text = finding
    return any(f == name and r == rule and snippet in text for (f, r, snippet) in ALLOWLIST)


def test_no_unproven_dynamic_handler_form_in_frontend():
    unproven = [f"{n}:{ln}: {r}: {t[:140]}" for (n, ln, r, t) in _findings() if not _allowed((n, ln, r, t))]
    assert not unproven, ("Dynamische Handler-Form, die der K-42-Waechter nicht beweisen kann. Statisch "
                          "schreiben (x-click=\"fn(...)\"/xCall) oder in ALLOWLIST mit Begruendung:\n"
                          + "\n".join(unproven))


def test_every_allowlist_entry_still_matches_and_has_a_reason():
    findings = _findings()
    stale = [key for key in ALLOWLIST
             if not any(f == key[0] and r == key[1] and key[2] in t for (f, _l, r, t) in findings)]
    assert not stale, stale
    assert all(len(reason) > 20 for reason in ALLOWLIST.values())


POSITIVE = {
    "el.setAttribute(nameVar, valueVar);": "DYNAMIC_ATTR_NAME",
    "el.setAttribute(cfg.attr, 'go(1)');": "DYNAMIC_ATTR_NAME",
    "el.setAttributeNS(null, nameVar, 'x');": "DYNAMIC_ATTR_NAME",
    "el.toggleAttribute(nameVar);": "DYNAMIC_ATTR_NAME",
    "el.setAttribute('onclick', 'go(1)');": "INLINE_HANDLER_ATTR",
    "el.setAttribute('x-click', handlerVar);": "UNPROVEN_HANDLER_VALUE",
    "el.setAttribute('x-click', 'savePrivacyOwnerField(' + i + ')');": "UNPROVEN_HANDLER_VALUE",
    "el.setAttribute('x-click', 'notAllowedFn()');": "UNPROVEN_HANDLER_VALUE",
    "el.setAttribute('x-change', `go(${i})`);": "UNPROVEN_HANDLER_VALUE",
    "el.setAttributeNode(attr);": "ATTRIBUTE_OBJECT",
    "var a = document.createAttribute(nameVar);": "ATTRIBUTE_OBJECT",
    "var a = document.createAttribute('x-click');": "ATTRIBUTE_OBJECT",
    "el[propVar] = fn;": "COMPUTED_FUNCTION_ASSIGN",
    "el[propVar] = function(){ go(1); };": "COMPUTED_FUNCTION_ASSIGN",
    "el[propVar] = (ev) => go(1);": "COMPUTED_FUNCTION_ASSIGN",
    "el[propVar] = ev => go(1);": "COMPUTED_FUNCTION_ASSIGN",
    "el['on' + type] = handler;": "COMPUTED_HANDLER_KEY",
    "el['onclick'] = handler;": "COMPUTED_HANDLER_KEY",
    "el.onclick = 'go(1)';": "STRING_HANDLER_PROPERTY",
    "Reflect.set(el, propVar, handler);": "REFLECTIVE_SET",
    "Reflect.set(el, 'onclick', handler);": "REFLECTIVE_SET",
    "Reflect.defineProperty(el, propVar, {value: handler});": "REFLECTIVE_SET",
    "Object.defineProperty(el, 'onclick', {value: handler});": "REFLECTIVE_SET",
    "Object.defineProperties(el, props);": "DEFINE_PROPERTIES",
    "el.__defineSetter__(propVar, handler);": "REFLECTIVE_SET",
    "Object.assign(el, {onclick: handler});": "OBJECT_ASSIGN_TARGET",
    "Object.assign(el, props);": "OBJECT_ASSIGN_TARGET",
    "Object.assign({}, {onclick: handler});": "OBJECT_LITERAL_HANDLER_KEY",
    "var html = '<button ' + 'x-' + type + '=\"go(1)\">';": "DYNAMIC_ATTR_NAME_IN_STRING",
    "var html = `<button x-${type}=\"go(1)\">`;": "DYNAMIC_ATTR_NAME_IN_STRING",
    "var html = '<button on' + type + '=\"go(1)\">';": "DYNAMIC_ATTR_NAME_IN_STRING",
    "node(tag, {'x-click': 'fn(' + i + ')'});": "OBJECT_LITERAL_HANDLER_KEY",
    "node(tag, {'onclick': 'go(1)'});": "OBJECT_LITERAL_HANDLER_KEY",
}


@pytest.mark.parametrize("snippet,rule", sorted(POSITIVE.items()))
def test_positive_control_each_dynamic_form_is_caught(snippet, rule):
    assert rule in {r for (_l, r, _t) in scan(snippet)}, scan(snippet)


def test_positive_control_function_name_assignment_is_caught():
    # Name einer Handler-Funktion (Positivliste) als Wert einer berechneten Zuweisung.
    assert "savePrivacyOwnerField" in ALLOWED
    assert "COMPUTED_FUNCTION_ASSIGN" in {r for (_l, r, _t) in scan("cfg[k] = savePrivacyOwnerField;")}


def test_negative_control_provable_forms_are_not_flagged():
    safe = "\n".join([
        "el.setAttribute('x-click', \"go('rp')\");",
        "el.setAttribute('aria-label', label);",
        "el.setAttribute('data-id', String(id));",
        "map[key] = value;",
        "rows[i] = row;",
        "var [a, b] = pair;",
        "el.onclick = function(){ go(1); };",
        "Object.assign({}, base, {level: 'info'});",
        "// el.setAttribute(nameVar, valueVar) in einem Kommentar",
        "var re = /x-' + y/; var s = 'text';",
    ])
    assert "go" in ALLOWED
    assert scan(safe) == []


def test_comment_stripper_keeps_strings_and_lines():
    src = "a('//x'); // weg\nb(\"/*y*/\"); /* weg\nweg */ c(1);"
    stripped = strip_comments(src)
    assert stripped.count("\n") == src.count("\n")
    assert "'//x'" in stripped and '"/*y*/"' in stripped and "weg" not in stripped and "c(1)" in stripped
