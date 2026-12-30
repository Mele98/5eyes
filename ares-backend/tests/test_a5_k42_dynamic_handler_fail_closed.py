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
  oder das Ziel nach DOM-Element benannt ist (``el``, ``btn``, ``…El`` …),
  oder -- R2-01 -- das Ziel nicht nachweislich ein Datenobjekt ist: bewiesen ist
  nur ein einfacher Name, der im selben Geltungsbereich als Objekt-/Array-Literal
  angelegt, nie Parameter und nie anders belegt ist, oder ein Wert, der keine
  Funktion und kein Text sein kann (Literal ``{``/``[``, Zahl, ``true``/``false``/
  ``null``, ``!…``, ``Math.…``/``Number(…)``). Der Variablenname spielt keine Rolle;
* ``.on<ereignis> = 'text'`` (Text-Handler, von der CSP blockiert);
* ``Reflect.set``/``Reflect.defineProperty``/``Object.defineProperty``/
  ``__defineSetter__`` mit nicht-literalem oder ``on*``/``x-*``-Schluessel,
  ``Object.defineProperties`` immer;
* ``Object.assign`` auf ein Ziel, das kein frisches Objektliteral ist, oder mit
  ``on*``/``x-*``-Schluessel;
* String-Bausteine, die einen Attributnamen ``x-…``/``on…`` erst zusammensetzen
  (``'x-' + typ``, ```x-${typ}```).

Was davon bewusst so ist, steht in ``ALLOWLIST`` mit Begruendung. Jede Ausnahme
ist an Datei, umschliessende Funktion, Regel, den exakten Wortlaut der Zeile und
die erwartete Trefferzahl gebunden (R2-01): dieselbe Zeile an einer zweiten
Stelle -- in einer anderen Funktion oder ein zweites Mal in derselben -- ist nicht
gedeckt, und ein Eintrag, der seine Trefferzahl nicht mehr erreicht, laesst den
Test ebenfalls scheitern.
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
# Ausnahmen: (Datei, Funktion, Regel, exakte Fundzeile) -> (erwartete Trefferzahl, Begruendung).
# Funktion = innerste benannte Funktion um die Fundstelle ("<Datei>" auf oberster Ebene);
# Fundzeile = ganze Quellzeile, Leerraum zusammengezogen (Gleichheit, kein Teiltext).
ALLOWLIST: dict[tuple[str, str, str, str], tuple[int, str]] = {
    ('advisor-closing.js', 'el', 'DYNAMIC_ATTR_NAME',
     "else node.setAttribute(k, attrs[k]);"):
        (1, "Hilfsfunktion el(tag, attrs): Schluessel kommen aus Objektliteralen der Aufrufer; ein x-*/on*-Schluessel in einem Objektliteral wird von OBJECT_LITERAL_HANDLER_KEY gemeldet."),
    ('dual-control.js', 'el', 'DYNAMIC_ATTR_NAME',
     "Object.keys(attrs || {}).forEach(function(k){ node.setAttribute(k, attrs[k]); });"):
        (1, "Hilfsfunktion el(tag, text, attrs): wie advisor-closing.js."),
    ('nav-import.js', 'el', 'DYNAMIC_ATTR_NAME',
     "Object.keys(attrs || {}).forEach(function(k){ node.setAttribute(k, attrs[k]); });"):
        (1, "D1-6: Hilfsfunktion el(tag, text, attrs) wie dual-control.js; alle Aufrufer geben attrs als Objektliteral mit den Schluesseln type/class/id/name/href/download/style/accept/autocomplete/placeholder (am Code geprueft), kein Handler."),
    ('universe-readiness.js', 'el', 'DYNAMIC_ATTR_NAME',
     "if (k === 'style') node.style.cssText = attrs[k]; else node.setAttribute(k, attrs[k]);"):
        (1, "Hilfsfunktion el(tag, attrs, text): wie advisor-closing.js."),
    ('ares-actions.js', 'run', 'DYNAMIC_ATTR_NAME_IN_STRING',
     "if (typeof el['on' + type] === 'function') return false;"):
        (1, "Verteiler liest (typeof-Pruefung), schreibt keinen Handler."),
    ('ares-actions.js', 'run', 'DYNAMIC_ATTR_NAME_IN_STRING',
     "var code = el.getAttribute('x-' + type);"):
        (1, "Verteiler liest das x-<ereignis>-Attribut, schreibt keins."),
    ('ares-actions.js', 'onBubbling', 'DYNAMIC_ATTR_NAME_IN_STRING',
     "if (el.hasAttribute('x-' + ev.type) && run(el, ev.type, ev)) break;"):
        (1, "Verteiler prueft das x-<ereignis>-Attribut, schreibt keins."),
    ('ares-actions.js', 'onTargetOnly', 'DYNAMIC_ATTR_NAME_IN_STRING',
     "if (el && el.nodeType === 1 && el.hasAttribute('x-' + ev.type)) run(el, ev.type, ev);"):
        (1, "Verteiler prueft das x-<ereignis>-Attribut, schreibt keins."),
    ('hud-calm.js', 'markDuplicates', 'COMPUTED_HANDLER_KEY',
     "footerClicks[b.getAttribute('x-click')] = true;"):
        (1, "Liest den x-click-Text nur als Schluessel einer lokalen Zaehltabelle (Doppelknopf-Erkennung), schreibt keinen Handler."),
    ('ares-main-12.js', 'signRiskProfile', 'COMPUTED_ELEMENT_PROPERTY',
     "if(res[key]!=null)target[key]=res[key];"):
        (1, "target ist ein Risikoprofil-Datensatz (strategyState.currentRisk/.risk), key aus fester Liste von Signatur-Feldern."),
    ('ares-main-09.js', 'buildQT', 'COMPUTED_WRITE_UNPROVEN_TARGET',
     "allocationBandBaseline[bucket]=baseline;"):
        (1, "allocationBandBaseline ist eine Modulvariable, die nur mit {} belegt wird (Bandbreiten-Ausgangswerte je Anlageklasse); baseline ist ein Zahlen-Datensatz."),
    ('ares-main-09.js', 'buildQT', 'COMPUTED_WRITE_UNPROVEN_TARGET',
     "if(Object.keys(override).length)allocationBandStoredOverrides[bucket]=override;"):
        (1, "allocationBandStoredOverrides ist eine Modulvariable, die nur mit {} belegt wird; override ist ein Datensatz aus min/target/max."),
    ('ares-main-09.js', 'computeBandEditorValidation', 'COMPUTED_WRITE_UNPROVEN_TARGET',
     "rows[bucket].shown[field]=parsed;"):
        (1, "rows ist das lokale Objektliteral der Pruefung (var rows={}), .shown ein dort angelegtes Objektliteral; parsed ist eine Zahl."),
    ('ares-main-09.js', 'computeManualTargetSaveValidation', 'COMPUTED_WRITE_UNPROVEN_TARGET',
     "values[bucket][field]=parsed;"):
        (1, "values ist das lokale Objektliteral (var values={}), values[bucket] wird unmittelbar davor als {} angelegt; parsed ist eine Zahl."),
    ('ares-main-09.js', 'bandHouseDeviationsFromModal', 'COMPUTED_WRITE_UNPROVEN_TARGET',
     "values[bucket][field]=parseBandPercentInput(input.value);"):
        (1, "values ist ein lokales Objektliteral, values[bucket] wird unmittelbar davor als {} angelegt; der Wert ist eine geparste Zahl."),
    ('ares-main-12.js', 'adminIsPSD', 'COMPUTED_WRITE_UNPROVEN_TARGET',
     "L[i][j] = (L[j][j] > 1e-12) ? sum / L[j][j] : 0;"):
        (1, "L ist die lokale Zahlenmatrix der Cholesky-Zerlegung (Korrelationspruefung), i/j sind Schleifenzaehler."),
    ('ares-main-12.js', 'adminLoadFundDrafts', 'COMPUTED_WRITE_UNPROVEN_TARGET',
     "adminFundSearchState.drafts[String(d.product_id)] = d;"):
        (1, "adminFundSearchState.drafts ist ein Objektliteral des Modulzustands (Entwuerfe je Produkt-ID); d ist eine Zeile der API-Antwort."),
    ('ares-main-12.js', 'computeAdminPolicyValidation', 'COMPUTED_WRITE_UNPROVEN_TARGET',
     "if(parsed.ok) r.bps[f.field] = parsed.bps;"):
        (1, "r ist das lokale Ergebnisliteral je Zeile ({bps:{}, fieldErrors:{} ...}); der Wert ist eine Zahl."),
    ('ares-main-12.js', 'computeAdminPolicyValidation', 'COMPUTED_WRITE_UNPROVEN_TARGET',
     "r.fieldErrors[bk.key+'_max_bps'] = 'Maximum unter dem Minimum.';"):
        (1, "r.fieldErrors ist ein Objektliteral des lokalen Ergebnisses; der Wert ist ein Anzeigetext der Pruefung, kein Attribut."),
    ('ares-main-12.js', 'computeAdminPolicyValidation', 'COMPUTED_WRITE_UNPROVEN_TARGET',
     "if(!r.fieldErrors[bk.key+'_target_bps']) r.fieldErrors[bk.key+'_target_bps'] = 'Summe der Ziele ≠ 100 %.';"):
        (1, "r.fieldErrors ist ein Objektliteral des lokalen Ergebnisses; der Wert ist ein Anzeigetext der Pruefung, kein Attribut."),
    ('ares-main-12.js', 'err', 'COMPUTED_WRITE_UNPROVEN_TARGET',
     "r.fieldErrors[field] = r.fieldErrors[field] ? r.fieldErrors[field] + ' ' + msg : msg;"):
        (1, "Lokale Hilfsfunktion err(field, msg) in computeAdminPolicyValidation: schreibt Anzeigetexte in das Ergebnisliteral r.fieldErrors."),
    ('ares-main-12.js', 'collectKeTable', 'COMPUTED_WRITE_UNPROVEN_TARGET',
     "result[row][col]=cb.checked?1:0;"):
        (1, "result ist die lokale Zahlenmatrix der Kenntnis-/Erfahrungstabelle; der Wert ist 0 oder 1."),
    ('ares-main-12.js', 'mergeAllocationPreferences', 'COMPUTED_WRITE_UNPROVEN_TARGET',
     "merged[section]=Object.assign({},merged[section]||{},incoming[section]);"):
        (1, "merged ist eine JSON-Kopie der Praeferenzen (cloneJSON); der Wert ist ein frisches Objektliteral."),
    ('ares-main-12.js', 'collectBandOverridesFromModal', 'COMPUTED_WRITE_UNPROVEN_TARGET',
     "overrides[bucket][field]=parsed;"):
        (1, "overrides ist ein lokales Objektliteral (var overrides={}), overrides[bucket] wird davor als {} angelegt; parsed ist eine Zahl."),
    ('ares-main-12.js', 'fanSpreadLabelYs', 'COMPUTED_WRITE_UNPROVEN_TARGET',
     "for(k=0;k<out.length;k++){out[k]=(k===0)?Math.max(out[k],top):Math.max(out[k],out[k-1]+gap);}"):
        (1, "out ist ein lokales Zahlen-Array (Beschriftungshoehen des Faecherdiagramms), k ein Schleifenzaehler."),
    ('ares-main-12.js', 'fanSpreadLabelYs', 'COMPUTED_WRITE_UNPROVEN_TARGET',
     "for(k=out.length-1;k>=0;k--){out[k]=(k===out.length-1)?Math.min(out[k],bottom):Math.min(out[k],out[k+1]-gap);}"):
        (1, "out ist ein lokales Zahlen-Array (Beschriftungshoehen des Faecherdiagramms), k ein Schleifenzaehler."),
    ('kn3-ui.js', 'wrap', 'COMPUTED_WRITE_UNPROVEN_TARGET',
     "window[name] = w;"):
        (1, "Umhuellt eine vorhandene globale Funktion (typeof-Pruefung, Hook-Marke) unter demselben Namen; die Namen stehen als Literale in den Aufrufen von wrap() in kn3-ui.js, kein DOM-Ziel und kein neuer Handler-Name."),
    ('kn4-ui.js', 'wrap', 'COMPUTED_WRITE_UNPROVEN_TARGET',
     "window[name] = w;"):
        (1, "Umhuellt eine vorhandene globale Funktion (typeof-Pruefung, Hook-Marke) unter demselben Namen; die Namen stehen als Literale in den Aufrufen von wrap() in kn4-ui.js, kein DOM-Ziel und kein neuer Handler-Name."),
    ('kn5-ui.js', 'wrap', 'COMPUTED_WRITE_UNPROVEN_TARGET',
     "window[name] = w;"):
        (1, "Umhuellt eine vorhandene globale Funktion (typeof-Pruefung, Hook-Marke) unter demselben Namen; die Namen stehen als Literale in den Aufrufen von wrap() in kn5-ui.js, kein DOM-Ziel und kein neuer Handler-Name."),
    ('mandate-view.js', 'wrap', 'COMPUTED_WRITE_UNPROVEN_TARGET',
     "window[name] = w;"):
        (1, "Umhuellt eine vorhandene globale Funktion (typeof-Pruefung, Hook-Marke) unter demselben Namen; die Namen stehen als Literale in den Aufrufen von wrap() in mandate-view.js, kein DOM-Ziel und kein neuer Handler-Name."),
    ('twofa-reauth.js', 'wrapRender', 'COMPUTED_WRITE_UNPROVEN_TARGET',
     "window[name] = wrapped;"):
        (1, "Umhuellt eine vorhandene globale Funktion (typeof-Pruefung, Hook-Marke) unter demselben Namen; die Namen stehen als Literale in den Aufrufen von wrapRender() in twofa-reauth.js, kein DOM-Ziel und kein neuer Handler-Name."),
    ('product-master-data.js', 'put', 'COMPUTED_WRITE_UNPROVEN_TARGET',
     "function put(field, value){ if (value !== '' && value !== null) payload[field] = value; else if (editing) payload[field] = null; }"):
        (1, "payload ist der Anfragekoerper der Produkt-Stammdaten (Parameter, Objekt fuer API.post/put); field sind feste Feldnamen der Aufrufer."),
    ('product-master-data.js', 'adminCollectFundMasterData', 'COMPUTED_WRITE_UNPROVEN_TARGET',
     "payload[dayFields[i][1]] = days;"):
        (1, "payload ist der Anfragekoerper der Produkt-Stammdaten; der Schluessel stammt aus der festen Liste dayFields, days ist eine Zahl."),
    # Integration tester/2026-12-20 (A-5 zuletzt gemergt): Stellen aus PRs, die den Waechter noch nicht kannten;
    # Aufrufer am Code geprueft (wie cd09b0a8 im Stand 15.12.).
    ('backup-recovery.js', 'node', 'DYNAMIC_ATTR_NAME',
     "if (opts.attrs) Object.keys(opts.attrs).forEach(function(k){ n.setAttribute(k, opts.attrs[k]); });"):
        (1, "Integration A-5 x K-05: Hilfsfunktion node(tag, opts, children); alle Aufrufer geben attrs als Objektliteral mit den Schluesseln type/autocomplete/role/value/placeholder/accept (am Code geprueft), kein Handler."),
    ('admin-house-policy.js', 'node', 'DYNAMIC_ATTR_NAME',
     "for (key in (props || {})) { if (key === 'style') n.style.cssText = props[key]; else if (key === 'text') n.textContent = props[key]; else n.setAttribute(key, props[key]); }"):
        (1, "Integration A-5 x K-25c: Hilfsfunktion node(tag, props, children) der MWST-Karte; die Aufrufer geben props als Objektliteral (ein x-*/on*-Schluessel darin wird von OBJECT_LITERAL_HANDLER_KEY gemeldet)."),
    ('hud-calm.js', 'markDuplicates', 'COMPUTED_HANDLER_KEY',
     "headClicks[b.getAttribute('x-click')] = true;"):
        (1, "Integration A-5 x UX-08: liest den x-click-Text nur als Schluessel einer lokalen Tabelle (doppelter Kartenknopf), schreibt keinen Handler."),
    ('esg-answer-summary.js', 'wrap', 'COMPUTED_WRITE_UNPROVEN_TARGET',
     "window[name] = w;"):
        (1, "Integration A-5 x UX-01: umhuellt eine vorhandene globale Funktion (typeof-Pruefung, Hook-Marke) unter demselben Namen; die Namen stehen als Literale in den Aufrufen von wrap() in esg-answer-summary.js, kein DOM-Ziel und kein neuer Handler-Name."),
    ('portfolio-state.js', 'wrap', 'COMPUTED_WRITE_UNPROVEN_TARGET',
     "window[name] = w;"):
        (1, "Integration A-5 x UX-06: umhuellt eine vorhandene globale Funktion (typeof-Pruefung, Hook-Marke) unter demselben Namen; die Namen stehen als Literale in den Aufrufen von wrap() in portfolio-state.js, kein DOM-Ziel und kein neuer Handler-Name."),
    ('strategy-statement.js', 'wrap', 'COMPUTED_WRITE_UNPROVEN_TARGET',
     "window[name] = w;"):
        (1, "Integration A-5 x UX-02: umhuellt eine vorhandene globale Funktion (typeof-Pruefung, Hook-Marke) unter demselben Namen; die Namen stehen als Literale in den Aufrufen von wrap() in strategy-statement.js, kein DOM-Ziel und kein neuer Handler-Name."),
    # Integration tester/2026-12-22b (H-303): H-299-Owner-PRs, im 22a-Stand ohne diese Dateien.
    ('cashflow-start.js', 'wrap', 'COMPUTED_WRITE_UNPROVEN_TARGET',
     "window[name] = wrapped;"):
        (1, "Integration A-5 x H-299 P2 (#1133): umhuellt eine vorhandene globale Funktion (typeof-Pruefung, Hook-Marke __h299p2) unter demselben Namen; die Namen stehen als Literale in den Aufrufen von wrap() in cashflow-start.js (resetCashflowModal, syncCashflowModalState, cashflowTimingLabel), kein DOM-Ziel und kein neuer Handler-Name."),
    ('goal-form.js', 'wrap', 'COMPUTED_WRITE_UNPROVEN_TARGET',
     "window[name] = wrapped;"):
        (1, "Integration A-5 x H-299 P4 (#1137): umhuellt eine vorhandene globale Funktion (typeof-Pruefung, Hook-Marke __h299p4) unter demselben Namen; die Namen stehen als Literale in den Aufrufen von wrap() in goal-form.js (resetGoalModal, openGoalEditor), kein DOM-Ziel und kein neuer Handler-Name."),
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


def mask_strings(text: str) -> str:
    """Inhalt von Strings, Template-Strings und Regex-Literalen durch Leerzeichen
    ersetzen (Laenge und Zeilen bleiben), damit Klammern zaehlbar sind."""
    out, i, n, prev = [], 0, len(text), ""
    while i < n:
        c = text[i]
        if c in "'\"`":
            j = i + 1
            while j < n and text[j] != c:
                j += 2 if text[j] == "\\" else 1
            j = min(j, n - 1)
            out.append(c + re.sub(r"[^\n]", " ", text[i + 1:j]) + (text[j] if j > i else ""))
            i = j + 1
            prev = c
            continue
        if c == "/" and (prev == "" or prev in "(,=:[!&|?{};+-*%<>~^"):
            j, in_class = i + 1, False
            while j < n and text[j] != "\n":
                if text[j] == "\\":
                    j += 2
                    continue
                if text[j] == "[":
                    in_class = True
                elif text[j] == "]":
                    in_class = False
                elif text[j] == "/" and not in_class:
                    break
                j += 1
            j = min(j, n - 1)
            out.append("/" + " " * (j - i - 1) + ("/" if j > i else ""))
            i = j + 1
            prev = "/"
            continue
        out.append(c)
        if not c.isspace():
            prev = c
        i += 1
    return "".join(out)


_IDENT = r"[A-Za-z_$][\w$]*"
_FUNCTION_RE = re.compile(
    r"(?:(?P<fbind>%(i)s)\s*[=:]\s*)?(?:async\s+)?function\s*\*?\s*(?P<fname>%(i)s)?\s*\((?P<fparams>[^()]*)\)\s*\{" % {"i": _IDENT})
_ARROW_RE = re.compile(
    r"(?:(?P<abind>%(i)s)\s*[=:]\s*)?(?:async\s*)?(?:\((?P<aparams>[^()]*)\)|(?P<aparam>%(i)s))\s*=>\s*(?P<abrace>\{)?"
    % {"i": _IDENT})
_METHOD_RE = re.compile(
    r"(?<![\w$.])(?!(?:if|for|while|switch|catch|function|return|with|do|else)\b)(?P<mname>%(i)s)\s*\((?P<mparams>[^()]*)\)\s*\{"
    % {"i": _IDENT})


def _close_of(masked: str, open_at: int) -> int:
    depth = 0
    for i in range(open_at, len(masked)):
        c = masked[i]
        if c in "([{":
            depth += 1
        elif c in ")]}":
            depth -= 1
            if depth == 0:
                return i
    return len(masked) - 1


def _functions(masked: str) -> list[tuple[int, int, str | None, set[str]]]:
    """``(start, ende, name, parameter)`` jeder Funktion (auch verschachtelt)."""
    out: list[tuple[int, int, str | None, set[str]]] = []

    def params(text: str | None) -> set[str]:
        return set(re.findall(_IDENT, re.sub(r"=[^,]*", "", text or "")))

    for m in _FUNCTION_RE.finditer(masked):
        out.append((m.end() - 1, _close_of(masked, m.end() - 1), m.group("fname") or m.group("fbind"),
                    params(m.group("fparams"))))
    for m in _ARROW_RE.finditer(masked):
        if m.group("abrace"):
            start, end = m.end() - 1, _close_of(masked, m.end() - 1)
        else:  # Ausdrucks-Pfeil: bis zum Zeilenende
            start = m.end()
            end = masked.find("\n", start)
            end = len(masked) if end < 0 else end
        out.append((start, end, m.group("abind"),
                    params(m.group("aparams") if m.group("aparams") is not None else m.group("aparam"))))
    for m in _METHOD_RE.finditer(masked):
        out.append((m.end() - 1, _close_of(masked, m.end() - 1), m.group("mname"), params(m.group("mparams"))))
    return out


def _enclosing(funcs, pos: int):
    """Umschliessende Funktionen von innen nach aussen."""
    return sorted((f for f in funcs if f[0] < pos <= f[1]), key=lambda f: f[1] - f[0])


def _function_name(funcs, pos: int) -> str:
    return next((f[2] for f in _enclosing(funcs, pos) if f[2]), "<Datei>")


_DATA_INIT = (r"(?:\{|\[|Object\.create\(|new\s+(?:Map|Set|Object|Array)\b|JSON\.parse\(|Object\.assign\(\s*\{|"
              r"\(?\s*%s\s*\|\|\s*[{\[])")
# Wert, der weder Funktion noch Text sein kann.
_INERT_VALUE_RE = re.compile(r"\s*(?:\{|\[|(?:true|false|null)\b|-?\d|!|Math\.|Number\(|parseInt\(|parseFloat\()")


def _target_is_data(masked: str, funcs, pos: int, name: str) -> bool:
    """R2-01: True nur, wenn ``name`` im innersten Geltungsbereich, der ihn belegt,
    per ``var``/``let``/``const`` angelegt und AUSSCHLIESSLICH mit Objekt-/Array-
    Literalen (bzw. ``Object.create``/``JSON.parse``/``name || {}``) belegt wird und
    auf dem Weg dorthin nie Parameter ist. ``document.createElement(...)``, ein
    Funktionsergebnis, ein Parameter oder ein nirgends angelegter Name beweisen nichts."""
    chain = _enclosing(funcs, pos) + [(0, len(masked), None, set())]
    assign = re.compile(r"(?<![\w$.])%s\s*=(?![=>])\s*" % re.escape(name))
    declared = re.compile(r"(?<![\w$.])(?:var|let|const)\b[^;]*?(?<![\w$.])%s\s*=(?![=>])" % re.escape(name))
    data = re.compile(_DATA_INIT % re.escape(name))
    for start, end, _name, parameters in chain:
        if name in parameters:
            return False
        span = masked[start:end]
        assigns = list(assign.finditer(span))
        if not assigns:
            continue
        return bool(declared.search(span)) and all(data.match(span, a.end()) for a in assigns)
    return False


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


def scan(src: str) -> list[tuple[int, str, str, str]]:
    """Fundstellen ``(zeile, regel, zeilentext, funktion)`` in einem JS-Quelltext."""
    text = strip_comments(src)
    masked = mask_strings(text)
    funcs = _functions(masked)
    lines = src.splitlines()
    found: list[tuple[int, str, str, str]] = []

    def add(pos: int, rule: str) -> None:
        line_no = text.count("\n", 0, pos) + 1
        line = " ".join(lines[line_no - 1].split()) if line_no <= len(lines) else ""
        found.append((line_no, rule, line, _function_name(funcs, pos)))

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
        else:
            ident = re.match(r"\s*([A-Za-z_$][\w$]*)\s*(?:[;,)\n}]|$)", rhs)
            if ident and ident.group(1) in ALLOWED:
                add(m.start(), "COMPUTED_FUNCTION_ASSIGN")
                continue
            # R2-01: unbekanntes Ziel konservativ melden. Bewiesen ist nur ein Ziel
            # nachweislicher Datenherkunft oder ein Wert, der kein Handler sein kann.
            target = re.search(r"(?<![\w$.\]])(%s)\s*$" % _IDENT, masked[max(0, j - 80):j])
            proven = (bool(target) and _target_is_data(masked, funcs, j, target.group(1))) \
                or bool(_INERT_VALUE_RE.match(masked[m.end():m.end() + 120]))
            if proven:
                continue
            if ELEMENT_TARGET_RE.search(text[max(0, j - 60):j]):
                add(m.start(), "COMPUTED_ELEMENT_PROPERTY")
            else:
                add(m.start(), "COMPUTED_WRITE_UNPROVEN_TARGET")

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


def _findings(front: Path = FRONT) -> list[tuple[str, int, str, str, str]]:
    out = []
    for p in sorted(front.glob("*.js")):
        for line_no, rule, line, func in scan(p.read_text(encoding="utf-8")):
            out.append((p.name, line_no, rule, line, func))
    return out


def _key(finding: tuple[str, int, str, str, str]) -> tuple[str, str, str, str]:
    name, _line_no, rule, line, func = finding
    return (name, func, rule, line)


def _judge(findings, allowlist) -> tuple[list[str], list[str]]:
    """``(ungedeckt, abweichende Trefferzahl)``: eine Fundstelle ist nur gedeckt, wenn
    Datei, Funktion, Regel und Zeile exakt stimmen UND die Trefferzahl dem Eintrag entspricht."""
    counts: dict[tuple[str, str, str, str], int] = {}
    for f in findings:
        counts[_key(f)] = counts.get(_key(f), 0) + 1
    unproven = [f"{n}:{ln}: {func}(): {r}: {t[:160]}" for (n, ln, r, t, func) in findings
                if (n, func, r, t) not in allowlist]
    miscount = [f"{key}: erwartet {allowlist[key][0]}, gefunden {counts.get(key, 0)}"
                for key in allowlist if counts.get(key, 0) != allowlist[key][0]]
    return unproven, miscount


def test_no_unproven_dynamic_handler_form_in_frontend():
    unproven, _miscount = _judge(_findings(), ALLOWLIST)
    assert not unproven, ("Dynamische Handler-Form, die der K-42-Waechter nicht beweisen kann. Statisch "
                          "schreiben (x-click=\"fn(...)\"/xCall), das Ziel als Datenobjekt im selben "
                          "Geltungsbereich anlegen oder in ALLOWLIST mit Funktion, Zeile, Trefferzahl und "
                          "Begruendung eintragen:\n" + "\n".join(unproven))


def test_every_allowlist_entry_matches_exactly_its_expected_count_and_has_a_reason():
    _unproven, miscount = _judge(_findings(), ALLOWLIST)
    assert not miscount, "\n".join(miscount)
    assert all(count >= 1 and len(reason) > 20 for (count, reason) in ALLOWLIST.values())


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
    assert rule in {r for (_l, r, _t, _f) in scan(snippet)}, scan(snippet)


def test_positive_control_function_name_assignment_is_caught():
    # Name einer Handler-Funktion (Positivliste) als Wert einer berechneten Zuweisung.
    assert "savePrivacyOwnerField" in ALLOWED
    assert "COMPUTED_FUNCTION_ASSIGN" in {r for (_l, r, _t, _f) in scan("cfg[k] = savePrivacyOwnerField;")}


def test_negative_control_provable_forms_are_not_flagged():
    safe = "\n".join([
        "el.setAttribute('x-click', \"go('rp')\");",
        "el.setAttribute('aria-label', label);",
        "el.setAttribute('data-id', String(id));",
        "var map = {}; map[key] = value;",
        "var rows = []; rows[i] = row;",
        "var seen = {}; list.forEach(function (x) { seen[x.id] = x; });",
        "counts[k] = 0; flags[k] = true; grid[r] = {}; matrix[i] = Math.sqrt(2);",
        "var [a, b] = pair;",
        "el.onclick = function(){ go(1); };",
        "Object.assign({}, base, {level: 'info'});",
        "// el.setAttribute(nameVar, valueVar) in einem Kommentar",
        "var re = /x-' + y/; var s = 'text';",
    ])
    assert "go" in ALLOWED
    assert scan(safe) == []


# ---------------------------------------------------------------------------
# R2-01 (Codex H-284 Runde 2 / H-287)
# ---------------------------------------------------------------------------

R2_01_UNPROVEN = [
    # Reproducer h284_r2_controls.py: erzeugter Knopf, neutraler Name, berechnete Eigenschaft
    "const widget = document.createElement('button'); widget[key] = action;",
    "var thing = makeThing(); thing[k] = v;",                      # Funktionsergebnis beweist nichts
    "function f(o, k, v){ o[k] = v; }",                            # Parameter
    "function f(k, v){ undeclared[k] = v; }",                      # nirgends angelegt
    "var box = {}; function f(box, k, v){ box[k] = v; }",          # Parameter verdeckt das Datenobjekt
    "var box = {}; box = document.createElement('div'); box[k] = v;",  # spaeter anders belegt
    "var cfg = {}; cfg.node[k] = v;",                              # Kette: Mitglied ist nicht bewiesen
    "var a = {}; list.forEach(function (a) { a[k] = v; });",       # Rueckruf-Parameter verdeckt
    "var x = document.querySelector('#b'); x[prop] = 'go(1)';",    # Text als Wert
]


@pytest.mark.parametrize("snippet", R2_01_UNPROVEN)
def test_r2_01_computed_write_to_unproven_target_is_reported_whatever_the_name(snippet):
    rules = {r for (_l, r, _t, _f) in scan(snippet)}
    assert rules & {"COMPUTED_WRITE_UNPROVEN_TARGET", "COMPUTED_ELEMENT_PROPERTY"}, (snippet, scan(snippet))


def test_r2_01_harmless_write_into_a_proven_data_object_is_not_reported():
    safe = "\n".join([
        "function tally(list){ var counts = {}; list.forEach(function (x) { counts[x.kind] = x; }); return counts; }",
        "function index(rows){ const byId = Object.create(null); for (const r of rows) { byId[r.id] = r; } return byId; }",
        "function copy(src){ let out = src || {}; out = out || {}; return out; }",
        "var cache = {}; function remember(key, value){ cache[key] = value; }",
        "function grid(n){ var g = []; for (var i = 0; i < n; i++) { g[i] = []; } return g; }",
    ])
    assert scan(safe) == [], scan(safe)


def test_r2_01_exception_is_bound_to_function_exact_line_and_count():
    src = "\n".join([
        "function first(o, k, v){",
        "  o[k] = v;",
        "}",
        "function second(o, k, v){",
        "  o[k] = v;",
        "}",
    ])
    findings = [("probe.js", ln, r, t, f) for (ln, r, t, f) in scan(src)]
    assert [(f[1], f[4]) for f in findings] == [(2, "first"), (5, "second")], findings
    allow = {("probe.js", "first", "COMPUTED_WRITE_UNPROVEN_TARGET", "o[k] = v;"): (1, "Begruendung der Probe (Testwert)")}
    unproven, miscount = _judge(findings, allow)
    # identische Zeile in einer anderen Funktion derselben Datei ist NICHT gedeckt
    assert len(unproven) == 1 and "probe.js:5: second()" in unproven[0] and miscount == [], (unproven, miscount)
    # dieselbe Zeile ein zweites Mal in derselben Funktion: Trefferzahl stimmt nicht mehr
    twice = "function first(o, k, v){\n  o[k] = v;\n  o[k] = v;\n}"
    unproven, miscount = _judge([("probe.js", ln, r, t, f) for (ln, r, t, f) in scan(twice)], allow)
    assert unproven == [] and len(miscount) == 1 and "erwartet 1, gefunden 2" in miscount[0], (unproven, miscount)
    # Teiltext reicht nicht: die Zeile muss exakt stimmen
    longer = "function first(o, k, v){\n  if (v) o[k] = v;\n}"
    unproven, miscount = _judge([("probe.js", ln, r, t, f) for (ln, r, t, f) in scan(longer)], allow)
    assert len(unproven) == 1 and len(miscount) == 1, (unproven, miscount)
    # andere Datei, andere Regel: nicht gedeckt
    other = [("other.js", 2, "COMPUTED_WRITE_UNPROVEN_TARGET", "o[k] = v;", "first"),
             ("probe.js", 2, "COMPUTED_ELEMENT_PROPERTY", "o[k] = v;", "first")]
    unproven, _ = _judge(other, allow)
    assert len(unproven) == 2, unproven


def test_r2_01_function_names_are_resolved_for_the_common_forms():
    src = "\n".join([
        "function plain(o,k,v){ o[k] = v; }",
        "var bound = function(o,k,v){ o[k] = v; };",
        "const arrow = (o,k,v) => { o[k] = v; };",
        "var api = { method: function(o,k,v){ o[k] = v; }, short(o,k,v){ o[k] = v; } };",
        "function outer(o,k,v){ [1].forEach(function(){ o[k] = v; }); }",
        "top[k] = v;",
    ])
    assert [f for (_l, _r, _t, f) in scan(src)] == ["plain", "bound", "arrow", "method", "short", "outer", "<Datei>"]


def test_comment_stripper_keeps_strings_and_lines():
    src = "a('//x'); // weg\nb(\"/*y*/\"); /* weg\nweg */ c(1);"
    stripped = strip_comments(src)
    assert stripped.count("\n") == src.count("\n")
    assert "'//x'" in stripped and '"/*y*/"' in stripped and "weg" not in stripped and "c(1)" in stripped
