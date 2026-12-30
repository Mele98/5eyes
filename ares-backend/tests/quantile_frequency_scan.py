"""Waechter H-340 / C-H351 / C-H355 / H-358: ein Quantil ist eine Schwelle,
keine Haeufigkeit. Findet Haeufigkeitsaussagen («in mehr als der Hälfte der
Verläufe», «8 von 10», «75 % der Fälle», «jeder vierte Verlauf») in
Kundentexten aller Kanaele.

Ablauf je Datei:

1. Kundentexte herausloesen (``literal_texts``): Python ueber den AST (jedes
   String-Literal, f-Strings, ``+``-Ketten, ``" ".join([...])``, Namen, die auf
   ein Literal gebunden sind); JS/TS/HTML/JSON/YAML als Text ohne Kommentare,
   verkettete Literale zusammengezogen, Variablen und Objekt-Schluessel
   (i18n-Objekte), die auf ein Literal gebunden sind, eingesetzt.
2. Normalisieren (``normalize``): HTML-Entities, ``\\uXXXX``/``\\xXX``, NFKC,
   weiche Trennzeichen und Zero-Width-Zeichen entfernt, Unicode-Leerzeichen
   zu Leerzeichen, Umlaute gefaltet (ä -> ae, auch Ä -> Ae), Leerraum
   zusammengezogen. Gross/klein entscheidet ``re.IGNORECASE`` (nicht die
   Normalisierung), damit das Flag nicht stillschweigend entbehrlich ist.
   H-358 N2 (A1189b): vorher HTML-Tags im Satz (``der <b>Hälfte</b>``), TSX-
   Ausdruecke ``{'…'}``, Markdown-Fett, JSON-Escapes ``\\n``/``\\t`` und die
   Silbentrennung am Zeilenende («Hälf-\\nte») entfernt.
3. Muster ``FREQUENCY`` (in gefalteter Schreibweise) suchen.

Aufgeloest (H-358 N2): Python ``%``-Format und ``.format(...)`` mit Literal-
bzw. gebundenen Argumenten, ``.replace(a, b)`` mit Literalen, bedingte
Ausdruecke (beide Zweige), Alias-Variablen (``b = a``) in Python und JS,
JS-Template-Ausdruecke aus Literal-Ketten (``${'Häl' + 'fte'}``).

Grenzen (bewusst, H-358 F4/N2): nicht aufgeloest werden Werte aus
Funktionsaufrufen, Importen aus anderen Dateien, berechneten Schluesseln und
Indizes (``M[k]``, ``W[0]``, Dict-Index im f-String), Template-Sprachen
(``{{ word }}``), Serverantworten und Zahlen, die erst zur Laufzeit zu
Woertern werden. Ein Objekt-Schluessel wird nur ueber seinen Namen
aufgeloest (bei gleichem Namen in zwei Objekten gilt der erste).
Zeichenketten, die ueber mehr als drei Variablen-Stufen zusammengesetzt sind,
werden nicht verfolgt. Sprachen: nur Deutsch -- Ares hat heute keine
englischen oder franzoesischen Kundenkanaele (``docs/I18N.md``); kommt eine
Sprache dazu, braucht der Waechter deren Muster. Diese Faelle deckt der
Text-Vertrag (core/customer_terms) und die Kanal-Tests ab, nicht der
Waechter.
"""
from __future__ import annotations

import ast
import hashlib
import html
import re
import unicodedata
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "ares-backend"
FRONTEND = ROOT / "ares-desktop" / "frontend"

SUFFIXES = {".py", ".js", ".ts", ".tsx", ".json", ".html", ".yaml", ".yml"}
_JS_SUFFIXES = {".js", ".ts", ".tsx", ".html"}

# Nomen, ueber die eine Haeufigkeit ausgesagt wuerde (gefaltet: ä -> ae).
_N = (r"(?:simulierten |berechneten |moeglichen )?"
      r"(?:verlaeufen?|verlauf|szenarien|szenarios|pfaden?|simulationen|faellen?|personen|paaren?"
      r"|entwicklungen|simulationslaeufen?|simulationslauf|durchlaeufen?|durchlauf)\b")
_TENS = r"(?:zwanzig|dreissig|vierzig|fuenfzig|sechzig|siebzig|achtzig|neunzig)"
_NUMWORD = (r"(?:(?:ein|zwei|drei|vier|fuenf|sechs|sieben|acht|neun)und" + _TENS + "|" + _TENS
            + r"|ein|eine|einer|einem|zwei|drei|vier|fuenf|sechs|sieben|acht|neun|zehn|elf|zwoelf)")
FREQUENCY = re.compile(
    "|".join((
        # «8 von 10», «neun von zehn», «{x} von 100»
        rf"\b(?:\d+|\{{x\}}|{_NUMWORD}) von (?:10|100|1000|1'000|zehn|hundert|tausend)\b",
        # «drei von vier», «zwei von drei» (Zahlwort von Zahlwort)
        rf"\b{_NUMWORD} von (?:zwei|drei|vier|fuenf|sechs|sieben|acht|neun|zwanzig)\b",
        # Bruch: «3/4 der Verläufe», «0.75 der Verläufe»
        r"\b\d+\s*/\s*\d+ (?:aller |der )",
        rf"\b0[.,]\d+ (?:aller |der )?{_N}",
        # «von 1'000 simulierten Verläufen»
        rf"\bvon (?:\d[\d']*|\{{x\}}) {_N}",
        # «75 % der Verläufe», «75% der Fälle», «75 Prozent der Szenarien»
        rf"(?:%|\bprozent) (?:aller |der |von )?{_N}",
        # Haelfte
        r"\bmehr als (?:die|der) haelfte\b",
        rf"\bhaelfte (?:aller |der )?{_N}",
        r"\bin der haelfte der\b",
        # Viertel, Drittel
        r"\b(?:hoechstens|mindestens|weniger als|mehr als|knapp|rund|etwa|gut) (?:ein|einem) viertel\b",
        r"\bdrei viertel\b|\bein viertel der\b",
        r"\b(?:ein|einem|zwei) drittel\b",
        r"\bdreiviertel\b",
        # Grossteil, ueberwiegend, meistens
        r"\bgrossteil\b|\bmeistens\b",
        r"\bueberwiegende[nr]? (?:zahl|teil|anteil|mehrheit)\b",
        # Mehrheit, Mehrzahl, die meisten
        r"\bmehrheit(?:lich)?\b|\bmehrzahl\b",
        rf"\bmeisten (?:der )?{_N}",
        # «jeder vierte Verlauf»
        r"\bjede[rsnm]? (?:zweite|dritte|vierte|fuenfte|zehnte)[rsnm]?\b",
    )),
    re.IGNORECASE,
)

_INVISIBLE = dict.fromkeys(map(ord, "\u00ad\u200c\u200d\u2060\ufeff"), None)
_UNICODE_SPACE = re.compile(r"[\u00a0\u1680\u2000-\u200b\u202f\u205f\u3000]")
_FOLD = str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue", "Ä": "Ae", "Ö": "Oe", "Ü": "Ue", "ß": "ss"})


_INLINE_TAG = re.compile(r"</?(?:b|i|em|strong|span|a|u|small|sup|sub|mark|abbr|code)(?:\s[^<>]{0,300})?/?>",
                         re.IGNORECASE)
_TAG = re.compile(r"</?[A-Za-z][A-Za-z0-9-]*(?:\s[^<>]{0,300})?/?>")
_JSX_LITERAL = re.compile(r"\{\s*(['\"`])([^'\"`{}\n]{0,200})\1\s*\}")


def _tag_attributes(match: re.Match, glue: str) -> str:
    """Tag entfernen, Attributwerte (``title``, ``aria-label`` ...) behalten:
    sie sind Kundentext (Tooltips)."""
    values = [v for _q, v in re.findall(r"([\"'])(.*?)\1", match.group(0)) if v.strip()]
    return " " + " ".join(values) + " " if values else glue


def normalize(text: str) -> str:
    """Eine Schreibweise fuer den Vergleich (siehe Modul-Docstring, Schritt 2)."""
    text = html.unescape(str(text))
    text = re.sub(r"\\u\{?([0-9a-fA-F]{4})\}?", lambda m: chr(int(m.group(1), 16)), text)
    text = re.sub(r"\\x([0-9a-fA-F]{2})", lambda m: chr(int(m.group(1), 16)), text)
    # H-358 N2: Silbentrennung am Zeilenende, JSON-Escapes, Markup im Satz.
    text = re.sub(r"(\w)-(?:\n|\\n)[ \t]*(?=[a-zäöüß])", r"\1", text)
    text = re.sub(r"\\[ntr]", " ", text)
    text = _JSX_LITERAL.sub(r"\2", text)
    text = _INLINE_TAG.sub(lambda m: _tag_attributes(m, ""), text)
    text = _TAG.sub(lambda m: _tag_attributes(m, " "), text)
    text = text.replace("**", "").replace("__", "")
    text = _UNICODE_SPACE.sub(" ", text)  # vor NFKC: ZWSP trennt Woerter
    text = unicodedata.normalize("NFKC", text).translate(_INVISIBLE)
    return " ".join(text.translate(_FOLD).split())


def snippet_hash(context: str) -> str:
    """Ortsbindung einer Ausnahme: Hash des normalisierten Ausschnitts."""
    return hashlib.sha256(normalize(context).encode("utf-8")).hexdigest()[:12]


# ── Python ──────────────────────────────────────────────────────────────


def _python_texts(source: str):
    tree = ast.parse(source)
    skip: set[int] = set()
    for node in ast.walk(tree):
        # Docstrings und Attribut-Docstrings (alleinstehende Zeichenketten) sind keine Kundentexte.
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
            skip.add(id(node.value))
        if isinstance(node, ast.JoinedStr):
            skip.update(id(value) for value in node.values)
    env: dict[str, str] = {}

    def resolve(node, depth=0):
        if depth > 3:
            return None
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return node.value
        if isinstance(node, ast.Name):
            return env.get(node.id)
        if isinstance(node, ast.JoinedStr):
            parts = []
            for value in node.values:
                if isinstance(value, ast.Constant):
                    parts.append(str(value.value))
                else:
                    inner = resolve(value.value, depth + 1) if isinstance(value, ast.FormattedValue) else None
                    parts.append("{x}" if inner is None else inner)
            return "".join(parts)
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            left, right = resolve(node.left, depth + 1), resolve(node.right, depth + 1)
            if left is None and right is None:
                return None
            return ("{x}" if left is None else left) + ("{x}" if right is None else right)
        if isinstance(node, ast.IfExp):  # H-358 N2: bedingter Ausdruck, erster aufloesbarer Zweig
            branch = resolve(node.body, depth + 1)
            return branch if branch is not None else resolve(node.orelse, depth + 1)
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Mod):  # H-358 N2: «%s» % ...
            fmt = resolve(node.left, depth + 1)
            if fmt is None:
                return None
            args = node.right.elts if isinstance(node.right, ast.Tuple) else [node.right]
            values = iter(["{x}" if (v := resolve(a, depth + 1)) is None else v for a in args])
            return re.sub(r"%(?:\([^)]*\))?[-+ #0]*\d*(?:\.\d+)?[sdrfi]", lambda _m: next(values, "{x}"), fmt)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in ("format", "replace"):
            base = resolve(node.func.value, depth + 1)
            if base is None:
                return None
            args = ["{x}" if (v := resolve(a, depth + 1)) is None else v for a in node.args]
            if node.func.attr == "replace":
                return base.replace(args[0], args[1]) if len(args) >= 2 else base
            kwargs = {k.arg: ("{x}" if (v := resolve(k.value, depth + 1)) is None else v) for k in node.keywords if k.arg}
            positional = iter(args)

            def field(m):
                name = m.group(1)
                if name == "":
                    return next(positional, "{x}")
                if name.isdigit():
                    return args[int(name)] if int(name) < len(args) else "{x}"
                return kwargs.get(name, "{x}")
            return re.sub(r"\{([^{}!:]*)(?:![rsa])?(?::[^{}]*)?\}", field, base)
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "join"
                and isinstance(node.func.value, ast.Constant) and isinstance(node.func.value.value, str)
                and len(node.args) == 1 and isinstance(node.args[0], (ast.List, ast.Tuple))):
            items = [resolve(item, depth + 1) for item in node.args[0].elts]
            if any(item is not None for item in items):
                return node.func.value.value.join("{x}" if item is None else item for item in items)
        return None

    for _round in range(3):  # Bindungen ueber bis zu drei Stufen
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
                value = resolve(node.value)
                if value is not None:
                    env[node.targets[0].id] = value
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in skip:
            yield node.value
        elif isinstance(node, (ast.JoinedStr, ast.BinOp, ast.Call, ast.IfExp)):
            value = resolve(node)
            if value is not None and not isinstance(node, ast.Constant):
                yield value


# ── JS / TS / HTML / JSON / YAML ────────────────────────────────────────

_LIT = r"'(?:\\.|[^'\\\n])*'|\"(?:\\.|[^\"\\\n])*\"|`(?:\\.|[^`\\])*`"
_IDENT = r"[A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*)*"
_OPERAND = rf"(?:{_LIT}|{_IDENT})"
_CHAIN = re.compile(rf"{_OPERAND}(?:\s*\+\s*{_OPERAND})+")
_VAR_BIND = re.compile(rf"\b(?:var|let|const)\s+([A-Za-z_$][\w$]*)\s*=\s*({_LIT})\s*[;,\n]")
_VAR_ALIAS = re.compile(r"\b(?:var|let|const)\s+([A-Za-z_$][\w$]*)\s*=\s*([A-Za-z_$][\w$]*)\s*[;,\n]")
_PROP_BIND = re.compile(rf"(?:[{{,]\s*)([A-Za-z_$][\w$]*|'[^'\n]*'|\"[^\"\n]*\")\s*:\s*({_LIT})(?=\s*[,}}])")
_ARRAY_JOIN = re.compile(rf"\[\s*((?:{_LIT})(?:\s*,\s*(?:{_LIT}))*)\s*,?\s*\]\s*\.join\(\s*({_LIT})\s*\)")


def _template_expression(match: re.Match) -> str:
    """H-358 N2: ``${'Häl' + 'fte'}`` -- reine Literal-Kette; sonst «{x}»."""
    tokens = re.findall(_LIT, match.group(1))
    rest = re.sub(_LIT, "", match.group(1)).replace("+", "").strip()
    return "".join(t[1:-1] for t in tokens) if tokens and not rest else "{x}"


def _unquote(literal: str) -> str:
    return re.sub(r"\$\{([^{}]*)\}", _template_expression, literal[1:-1])


def _strip_comments(text: str, suffix: str) -> str:
    if suffix == ".html":
        text = re.sub(r"<!--.*?-->", "", text, flags=re.S)
    if suffix in _JS_SUFFIXES:
        text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
        text = re.sub(r"(?m)(^|[\s;{}(),])//.*$", r"\1", text)
    if suffix in {".yaml", ".yml"}:
        text = re.sub(r"(?m)(^|\s)#.*$", r"\1", text)
    return text


def _script_texts(text: str, suffix: str):
    text = _strip_comments(text, suffix)
    # H-358 N2: Silbentrennung am Zeilenende vor dem Zusammenziehen der Zeilen.
    text = re.sub(r"(\w)-\n[ \t]*(?=[a-zäöüß])", r"\1", text)
    if suffix not in _JS_SUFFIXES:
        yield " ".join(text.split())
        return
    env: dict[str, str] = {}
    for match in _VAR_BIND.finditer(text):
        env.setdefault(match.group(1), _unquote(match.group(2)))
    for match in _PROP_BIND.finditer(text):
        key = match.group(1).strip("'\"")
        env.setdefault(key, _unquote(match.group(2)))
    for _round in range(3):  # H-358 N2: Alias ``var b = a`` (bis drei Stufen)
        for match in _VAR_ALIAS.finditer(text):
            if match.group(2) in env:
                env.setdefault(match.group(1), env[match.group(2)])

    def operand(token: str) -> str:
        if token[:1] in "'\"`":
            return _unquote(token)
        return env.get(token, env.get(token.rsplit(".", 1)[-1], "{x}"))

    for match in _CHAIN.finditer(text):
        tokens = re.findall(_OPERAND, match.group(0))
        if any(t[:1] in "'\"`" for t in tokens) or any(t in env or t.rsplit(".", 1)[-1] in env for t in tokens):
            yield "".join(operand(t) for t in tokens)
    for match in _ARRAY_JOIN.finditer(text):
        items = [_unquote(t) for t in re.findall(_LIT, match.group(1))]
        yield _unquote(match.group(2)).join(items)
    # Ganzer Text mit zusammengezogenen Literalen (auch ueber Zeilen).
    flat = re.sub(r"\$\{([^{}]*)\}", _template_expression, text)
    for _ in range(3):
        flat = re.sub(r"(['\"`])\s*\+\s*\1", "", flat)
        flat = re.sub(r"(['\"`])\s*\+\s*[A-Za-z_$][\w$.\[\]()']{0,60}?\s*\+\s*\1", "{x}", flat)
    yield " ".join(flat.split())


def literal_texts(path: Path):
    text = path.read_text(encoding="utf-8-sig", errors="replace")
    if path.suffix == ".py":
        yield from _python_texts(text)
    else:
        yield from _script_texts(text, path.suffix)


def frequency_hits(rel: str, texts) -> list[tuple[str, str, str, str]]:
    """(Datei, Treffer, Ausschnitt, Ausschnitt-Hash) je Haeufigkeitswort."""
    hits = []
    for raw in texts:
        text = normalize(raw)
        for match in FREQUENCY.finditer(text):
            context = text[max(0, match.start() - 60):match.end() + 60]
            hit = (rel, match.group(0), context, snippet_hash(context))
            if hit not in hits:  # dieselbe Stelle aus Literal und aufgeloester Kette
                hits.append(hit)
    return hits


def customer_sources():
    roots = [BACKEND / d for d in ("core", "services", "api", "routers", "schemas", "config", "jurisdictions")]
    roots.append(FRONTEND)
    for base in roots:
        if not base.exists():
            continue
        for path in base.rglob("*"):
            if path.suffix not in SUFFIXES or not path.is_file():
                continue
            parts = set(path.parts)
            if parts & {"node_modules", "vendor", "dist", "__pycache__", "tests"} or ".test." in path.name:
                continue
            yield path
    yield from sorted(p for p in BACKEND.glob("*.py") if p.is_file())  # main.py, config.py, ...


def allowed(allowlist, rel: str, word: str, context: str, digest: str):
    """Ausnahme nur an ihrer Stelle: Datei gleich, Treffer im Ausschnitt der
    Ausnahme, Ausschnitt an der Fundstelle und dessen Hash gleich."""
    word = normalize(word).lower()
    for entry in allowlist:
        entry_rel, snippet, entry_hash = entry[0], normalize(entry[1]), entry[2]
        if (entry_rel == rel and word in snippet.lower() and snippet.lower() in context.lower()
                and entry_hash == digest):
            return entry
    return None
