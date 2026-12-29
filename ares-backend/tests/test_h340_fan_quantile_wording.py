"""H-340 / Codex C-H340-06: Faecher-Baender sind Quantile, keine Haeufigkeit.

«Bandbreite P10–P90 (8 von 10 Verläufen)» ist bei Bindungen falsch: Nach dem
Verzehr liegen viele Pfade genau bei 0, dann umfasst das Band dort mehr als
8 von 10 Verlaeufen. Legende und Satz nennen deshalb die Schwellen
(«zwischen 10-%- und 90-%-Wert»), wortgleich aus core/customer_terms in
PDF-Faecher, Report (SVG), App (Chart.js-Satz) und Anlagestrategie.
"""
from __future__ import annotations

import re
from pathlib import Path

import numpy as np
import pytest

from core import customer_terms as T
from tests.monolith_source import read_monolith_bundle

ROOT = Path(__file__).resolve().parents[2]
FRONTEND = ROOT / "ares-desktop" / "frontend"
REPORT_CHART = FRONTEND / "reporting" / "src" / "components" / "MonteCarloPathsChart.tsx"
REPORT_SENTENCE = FRONTEND / "reporting" / "src" / "lib" / "fanAnnotations.ts"
CONTRACT = FRONTEND / "reporting" / "src" / "lib" / "fanAnnotations.contract.json"

# Haeufigkeit aus einem Quantil: «8 von 10 Verläufen», «70 % der Verläufe»,
# «Verlauf (9 von 10)», «drei Viertel aller Verläufe sind besser».
# C-H351-02/-07, C-H355-02 (w4g): auch ausgeschrieben («mehr als die Hälfte»,
# «Mehrheit», «höchstens ein Viertel», «drei Viertel»), «in x % der Verläufe»
# und «x von y» -- ueber mehrzeilige Literale, f-Strings, JS-Verkettungen und
# Template-Strings hinweg (``_literal_texts``).
FREQUENCY = re.compile(
    r"\b[1-9] von 10 (?:simulierten )?Verläufen\b|\b\d+ % der Verläufe\b|Verlauf \([1-9] von 10\)"
    r"|drei Viertel aller Verläufe|in der Hälfte der Verläufe ist"
    r"|mehr als (?:die|der) Hälfte|\bMehrheit\b"
    r"|\b(?:höchstens|mindestens|weniger als|mehr als|knapp|rund|etwa|gut) (?:ein|einem) Viertel"
    r"|\bdrei Viertel|\bein Viertel der"
    r"|\bHälfte (?:aller|der) (?:simulierten )?(?:Verläufe|Szenarien|Pfade|Simulationen|Personen|Paare)"
    r"|\b(?:\d+|\{x\}) von (?:10|100|1000|1'000)\b"
    r"|%\s(?:aller|der) (?:simulierten )?(?:Verläufe|Szenarien|Pfade|Simulationen)"
    r"|\bvon (?:\d[\d']*|\{[^{}]*\}) (?:simulierten )?(?:Verläufen|Szenarien|Pfaden|Simulationen|Paaren|Personen)\b",
    re.IGNORECASE,
)
# Erlaubt sind nur Stellen, deren Zahl nachweislich aus Zaehlern bzw. einer
# Wahrscheinlichkeit entsteht, nie aus einem Quantil: (Datei, Ausschnitt, Grund).
FREQUENCY_ALLOWLIST = (
    ("ares-backend/core/customer_terms.py", "in {x} von {x} simulierten Verläufen aufgebraucht",
     "C-H333-01: longevity_paths_text, k und N aus target_depletion_cumulative_paths_by_column gezaehlt"),
    ("ares-backend/core/customer_terms.py", "von 100 Paaren Ihres Alters und Geschlechts",
     "Sterbetafel: Ueberlebenswahrscheinlichkeit des Paares je Jahr, keine Simulation und kein Quantil"),
    ("ares-backend/core/customer_terms.py", "von 100 Personen Ihres Alters und Geschlechts",
     "Sterbetafel: Ueberlebenswahrscheinlichkeit der Person je Jahr, keine Simulation und kein Quantil"),
    ("ares-backend/services/optimizer/solver.py", "Kish-ESS {x} von {x} Pfaden",
     "Audit-Zeile: effektive Stichprobe aus den Gewichten gerechnet, Pfadzahl gezaehlt"),
    ("ares-backend/services/optimizer/solver.py", "unter der Schwelle {x} % der Pfade",
     "Audit-Zeile: Schwelle der effektiven Stichprobe als Anteil der gezaehlten Pfade"),
    ("ares-desktop/frontend/admin-house-policy.js", "die Hälfte der Personen bzw. Paare lebt länger",
     "Administration, Sterbetafel: Median der Lebensdauer per Definition, kein simuliertes Quantil"),
    ("ares-desktop/frontend/admin-house-policy.js", "nur etwa 20 von 100 leben länger",
     "Administration, Sterbetafel: Ueberlebenswahrscheinlichkeit 20 %, kein simuliertes Quantil"),
    ("ares-desktop/frontend/admin-house-policy.js", "nur etwa 10 von 100 leben länger",
     "Administration, Sterbetafel: Ueberlebenswahrscheinlichkeit 10 %, kein simuliertes Quantil"),
)
# Echte Zaehlungen bleiben erlaubt: «in 9 von 100 simulierten Verläufen
# aufgebraucht» (Pfade gezaehlt), «18 von 100 Paaren» (Sterbetafel).
_JS_SUFFIXES = {".js", ".ts", ".tsx", ".html"}


def _python_literals(text: str):
    """Kundentexte einer .py-Datei: jedes String-Literal (benachbarte Teile und
    mehrzeilige Literale sind im AST schon verbunden), f-Strings mit «{x}» fuer
    Platzhalter; Docstrings und Kommentare zaehlen nicht."""
    import ast

    tree = ast.parse(text)
    skip = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node.body:
            first = node.body[0]
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant):
                skip.add(id(first.value))
        if isinstance(node, ast.JoinedStr):
            skip.update(id(value) for value in node.values)
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in skip:
            yield " ".join(node.value.split())
        elif isinstance(node, ast.JoinedStr):
            yield " ".join("".join(v.value if isinstance(v, ast.Constant) else "{x}" for v in node.values).split())


def _script_text(text: str, suffix: str) -> str:
    """JS/TS/HTML/JSON als eine Zeile: Kommentare weg, «${…}» -> «{x}»,
    verkettete Literale («'a ' + n + ' b'», auch ueber Zeilen) zusammengezogen."""
    if suffix == ".html":
        text = re.sub(r"<!--.*?-->", "", text, flags=re.S)
    if suffix in _JS_SUFFIXES:
        text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
        text = re.sub(r"(?m)(^|[\s;{}(),])//.*$", r"\1", text)
        text = re.sub(r"\$\{[^{}]*\}", "{x}", text)
        for _ in range(3):
            text = re.sub(r"(['\"`])\s*\+\s*\1", "", text)
            text = re.sub(r"(['\"`])\s*\+\s*[A-Za-z_$][\w$.\[\]()']{0,60}?\s*\+\s*\1", "{x}", text)
    return " ".join(text.split())


def _literal_texts(path: Path):
    text = path.read_text(encoding="utf-8", errors="replace")
    if path.suffix == ".py":
        yield from _python_literals(text)
    else:
        yield _script_text(text, path.suffix)


def frequency_hits(rel: str, texts) -> list[tuple[str, str, str]]:
    """(Datei, Treffer, Umgebung) je Haeufigkeitswort."""
    hits = []
    for text in texts:
        for match in FREQUENCY.finditer(text):
            hits.append((rel, match.group(0), text[max(0, match.start() - 80):match.end() + 80]))
    return hits


def _customer_sources():
    roots = [ROOT / "ares-backend" / d for d in ("core", "services", "api", "routers")] + [FRONTEND]
    for base in roots:
        if not base.exists():
            continue
        for path in base.rglob("*"):
            if path.suffix not in {".py", ".js", ".ts", ".tsx", ".json", ".html"}:
                continue
            parts = set(path.parts)
            if parts & {"node_modules", "vendor", "dist", "__pycache__", "tests"} or ".test." in path.name:
                continue
            yield path


def _allowed(rel: str, word: str, context: str) -> tuple | None:
    """Ausnahme nur, wenn der Ausschnitt den Treffer enthaelt und an dieser Stelle steht."""
    return next((entry for entry in FREQUENCY_ALLOWLIST
                 if entry[0] == rel and word in entry[1] and entry[1] in context), None)


def test_no_quantile_is_worded_as_a_frequency_in_any_channel():
    hits, used = [], set()
    for path in _customer_sources():
        rel = path.relative_to(ROOT).as_posix()
        for hit in frequency_hits(rel, _literal_texts(path)):
            entry = _allowed(*hit)
            if entry is None:
                hits.append(hit)
            else:
                used.add(entry)
    assert hits == [], hits
    # Keine verwaiste Ausnahme: jede Zeile der Allowlist trifft noch eine Stelle.
    assert used == set(FREQUENCY_ALLOWLIST), set(FREQUENCY_ALLOWLIST) - used


@pytest.mark.parametrize("suffix, source", [
    (".py", 'X = (\n    "Wert, der in 75 % "\n    "der simulierten Verläufe mindestens erreicht wird"\n)\n'),
    (".py", 'def f(p):\n    return f"in {p} % der Verläufe"\n'),
    (".py", 'X = "Median unter null, also in mehr als der "\\\n    "Hälfte der Verläufe"\n'),
    (".py", 'X = "Die Mehrheit liegt darunter"\n'),
    (".js", "var t = ' (mittlerer Verlauf, in mehr als der Hälfte der Verläufe).';"),
    (".js", "var t = 'in mehr als ' +\n   'der Hälfte der Verläufe';"),
    (".js", "var t = 'in ' + pct + ' % der Verläufe';"),
    (".js", "var t = 'höchstens ein ' +\n   'Viertel liegt darunter';"),  # nur nach Zusammenziehen
    (".js", "var t = 'Median unter null: mehr als die Hälfte';"),
    (".ts", "const t = `höchstens ein Viertel liegt darunter`;"),
    (".tsx", "const t = `${k} von ${n} Verläufen`;"),
    (".ts", "const t = `drei Viertel\n der Szenarien`;"),
    (".html", "<p>Bei 8 von 10\n Verläufen</p>"),
    (".json", '{"t": "in 75 % der simulierten Verläufe"}'),
])
def test_scanner_finds_multiline_template_and_written_out_frequencies(suffix, source, tmp_path):
    path = tmp_path / f"probe{suffix}"
    path.write_text(source, encoding="utf-8")
    assert frequency_hits("probe", _literal_texts(path)), source


@pytest.mark.parametrize("suffix, source", [
    (".py", '"""Docstring: in mehr als der Hälfte der Verläufe."""\n# Kommentar: drei Viertel\nX = 1\n'),
    (".js", "// in mehr als der Hälfte der Verläufe\n/* drei Viertel */ var t = 'Median';"),
    (".js", "var t = 'Seite ' + p + ' von ' + n;"),
])
def test_scanner_ignores_comments_and_docstrings(suffix, source, tmp_path):
    path = tmp_path / f"probe{suffix}"
    path.write_text(source, encoding="utf-8")
    assert frequency_hits("probe", _literal_texts(path)) == [], source


def test_pdf_fan_legend_names_thresholds_from_customer_terms():
    from services.pdf.components.mc_paths_chart import select_fan_bands

    n = 3
    bands = select_fan_bands({"p10": [0.0] * n, "p25": [0.0] * n, "p90": [1.0] * n}, n)
    assert bands["outer_legend"] == T.FAN_BAND_OUTER_LEGEND_TEXT == "Bandbreite zwischen 10-%- und 90-%-Wert"
    assert bands["inner_legend"] == T.FAN_BAND_INNER_LEGEND_TEXT == "Kernbereich zwischen 25-%- und 75-%-Wert"
    legacy = select_fan_bands({"p5": [0.0] * n, "p75": [1.0] * n}, n)
    assert legacy["outer_legend"] == T.FAN_BAND_LEGACY_LEGEND_TEXT


def test_rendered_pdf_fan_shows_threshold_legend_and_no_frequency():
    from reportlab.graphics.shapes import Group, String

    from services.pdf.components.mc_paths_chart import build_mc_paths_drawing

    n = 12
    mc = {
        "time_axis": list(range(2026, 2026 + n)),
        "p5": [max(0.0, 2e6 - 4e5 * k) for k in range(n)],
        "p10": [max(0.0, 2e6 - 3.5e5 * k) for k in range(n)],
        "p25": [max(0.0, 2e6 - 2.5e5 * k) for k in range(n)],
        "p50": [max(0.0, 2e6 - 1.5e5 * k) for k in range(n)],
        "p75": [2e6 + 1e5 * k for k in range(n)],
        "p90": [2e6 + 2e5 * k for k in range(n)],
    }
    texts = []

    def walk(node):
        for item in getattr(node, "contents", []):
            if isinstance(item, String):
                texts.append(item.text)
            elif isinstance(item, Group):
                walk(item)

    walk(build_mc_paths_drawing(mc, [], currency="CHF"))
    assert T.FAN_BAND_OUTER_LEGEND_TEXT in texts and T.FAN_BAND_INNER_LEGEND_TEXT in texts
    assert not [t for t in texts if FREQUENCY.search(t) or "von 10" in t], texts


def test_ties_at_zero_make_the_old_frequency_claim_false():
    """Warum: 1000 Pfade, 60 % genau bei 0 -> P10 = P25 = 0; im Band liegen 90 %, nicht 80 %."""
    paths = np.concatenate([np.zeros(600), np.linspace(1.0, 5e6, 400)])
    p10, p25, p75, p90 = np.percentile(paths, [10, 25, 75, 90])
    assert p10 == p25 == 0.0
    assert np.mean((paths >= p10) & (paths <= p90)) > 0.8  # «8 von 10» waere falsch
    assert np.mean((paths >= p25) & (paths <= p75)) > 0.5  # «5 von 10» waere falsch
    # Die Schwellen-Aussage bleibt wahr: hoechstens 10 % unter P10, hoechstens 10 % ueber P90.
    assert np.mean(paths < p10) <= 0.1 and np.mean(paths > p90) <= 0.1


def test_report_and_app_use_the_same_words_as_customer_terms():
    chart = REPORT_CHART.read_text(encoding="utf-8")
    for text in (T.FAN_BAND_OUTER_LEGEND_TEXT, T.FAN_BAND_INNER_LEGEND_TEXT, T.FAN_BAND_LEGACY_LEGEND_TEXT):
        assert f"'{text}'" in chart, text
    head = T.FAN_RANGE_SENTENCE_TEXT.split("{year}")[1].split("{range}")[0]
    assert head == " liegen der 10-%- und der 90-%-Wert Ihres Vermögens bei "
    assert "${y}" + head + "${range}" in REPORT_SENTENCE.read_text(encoding="utf-8")
    html = read_monolith_bundle()  # ares.html inkl. ausgelagerter Teile (ares-main-*.js)
    assert "return y+'" + head + "'+range" in html
    assert html.count(T.FAN_APP_FOOTNOTE_TEXT) >= 2  # AA-Ansicht + Vergleichsdialog
    assert f'title="{T.FAN_APP_P90_TITLE_TEXT}"' in html and f'title="{T.FAN_APP_P10_TITLE_TEXT}"' in html
    contract = CONTRACT.read_text(encoding="utf-8")
    assert contract.count(head) == 4 and "von 10" not in contract
