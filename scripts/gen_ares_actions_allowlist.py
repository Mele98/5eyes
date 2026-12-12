"""H-226 B3c (AC-37): Positivliste des Ereignis-Verteilers erzeugen/pruefen.

Die Liste steht in ``ares-actions.js`` zwischen ``ALLOWLIST-BEGIN`` und
``ALLOWLIST-END``. Quellen (eigenes Frontend, ohne vendor/):
  * ``x-<ereignis>``-Attribute (Aufruf-Texte), auch mit eingesetzten
    Argumenten wie ``x-click="fn(' + i + ')"``;
  * ``xCall('name', …)`` in erzeugtem HTML;
  * feste Aufruf-Texte in JS-String-Literalen (z. B. ``'adminBackup()'`` oder
    ``"cm('m-tl');openPortfolioPositionHelper()"``), die als ganzer Handler-Text
    eingesetzt werden.
Aufgenommen werden nur Namen, die im Frontend als Funktion deklariert sind.

    python scripts/gen_ares_actions_allowlist.py          # schreibt die Liste
    python scripts/gen_ares_actions_allowlist.py --check  # Exit 1, wenn veraltet
"""
from __future__ import annotations

import html
import json
import re
import sys
from pathlib import Path

FRONT = Path(__file__).resolve().parents[1] / "ares-desktop" / "frontend"
TARGET = FRONT / "ares-actions.js"
NAME = r"[A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*)*"
ARG = r"(?:'[^'\\\"]*'|-?\d+(?:\.\d+)?|true|false|null|this(?:\.value|\.checked)?|event|\{[^{}]*\}|\[[^\[\]]*\])"
CALL = r"\$?" + NAME + r"\((?:\s*" + ARG + r"(?:\s*,\s*" + ARG + r")*)?\s*\)"
CODE = re.compile(r"^" + CALL + r"(?:\s*;\s*" + CALL + r")*;?$")
ATTR = re.compile(r"x-(?:click|change|input|keydown|keyup|blur|toggle|submit|focus)=(\\?[\"'])([\s\S]*?)\1")
ARES_CALL = re.compile(r"xCall\(\s*'(" + NAME + r")'")
STRING = re.compile(r"'((?:[^'\\\n]|\\.)*)'|\"((?:[^\"\\\n]|\\.)*)\"")
BEGIN, END = "/* ALLOWLIST-BEGIN (erzeugt, nicht von Hand aendern) */\n", "  /* ALLOWLIST-END */"


def sources() -> dict[str, str]:
    files = [FRONT / "ares.html"] + sorted(p for p in FRONT.glob("*.js"))
    return {p.name: p.read_text(encoding="utf-8") for p in files}


def declared(text: str, name: str) -> bool:
    if "." in name:
        return name == "window.print"
    return bool(re.search(r"(?:^|[\s;{}()])(?:async\s+)?function\s+" + re.escape(name) + r"\s*\(", text, re.M))


def _calls(code: str) -> list[str]:
    return [m.group(1) for m in re.finditer(r"(?:^|;)\s*(" + NAME + r")\(", code) if not m.group(1).startswith("$")]


def names() -> list[str]:
    srcs = sources()
    every = "\n".join(srcs.values())
    found: set[str] = set()
    for name, text in srcs.items():
        for m in ATTR.finditer(text):
            # Auch zusammengesetzte Texte (``x-click="fn(' + i + ')"``): der
            # Funktionsname steht fest im Text, nur die Argumente sind erzeugt.
            # Frueher uebersprungen -> K-42 (tote Knoepfe).
            code = html.unescape(m.group(2).replace("\\'", "'").replace('\\"', '"'))
            found.update(_calls(code))
        found.update(ARES_CALL.findall(text))
        if name.endswith(".js") and name != TARGET.name:
            for m in STRING.finditer(text):
                literal = (m.group(1) if m.group(1) is not None else m.group(2)).replace("\\'", "'").strip()
                if CODE.match(literal):
                    found.update(_calls(literal))
    return sorted(n for n in found if declared(every, n))


def render(text: str, allowed: list[str]) -> str:
    start = text.index(BEGIN) + len(BEGIN)
    end = text.index(END, start)
    body = "  var ALLOWED_NAMES = [\n" + ",\n".join(f"    {json.dumps(n)}" for n in allowed) + "\n  ];\n"
    return text[:start] + body + text[end:]


def main() -> int:
    text = TARGET.read_text(encoding="utf-8").replace("\r\n", "\n")
    expected = render(text, names())
    if "--check" in sys.argv:
        if text != expected:
            print("Positivliste in ares-actions.js ist veraltet: python scripts/gen_ares_actions_allowlist.py")
            return 1
        return 0
    TARGET.write_text(expected, encoding="utf-8", newline="\n")
    print(f"{len(names())} Namen")
    return 0


if __name__ == "__main__":
    sys.exit(main())
