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
# «drei Viertel aller Verläufe», «mehr als die Hälfte», «jeder vierte Verlauf».
# H-358 F4/F9/F12: Scanner, Normalisierung, Synonyme, Umfang und Grenzen in
# tests/quantile_frequency_scan.py (eigenes Modul, hier nur Vertrag und Proben).
from tests.quantile_frequency_scan import (  # noqa: E402
    FREQUENCY, allowed, customer_sources, frequency_hits, literal_texts as _literal_texts, normalize,
    snippet_hash,
)

# Erlaubt sind nur Stellen, deren Zahl nachweislich aus Zaehlern bzw. einer
# Wahrscheinlichkeit entsteht oder die eine Definition sind, nie aus einem
# Quantil: (Datei, Ausschnitt, Hash des Ausschnitts an der Fundstelle, Grund).
# Der Hash bindet die Ausnahme an ihre Stelle; aendert sich die Umgebung,
# wird die Ausnahme neu geprueft (Hash im Fehlertext des Waechters).
FREQUENCY_ALLOWLIST = (
    ("ares-backend/core/customer_terms.py", "in {x} von {x} simulierten Verläufen aufgebraucht", "9f770e26f832",
     "C-H333-01: longevity_paths_text, k und N aus target_depletion_cumulative_paths_by_column gezaehlt"),
    ("ares-backend/services/optimizer/solver.py", "Kish-ESS {x} von {x} Pfaden", "aeb6c3a1c1f6",
     "Audit-Zeile: effektive Stichprobe aus den Gewichten gerechnet, Pfadzahl gezaehlt"),
    ("ares-backend/services/optimizer/solver.py", "unter der Schwelle {x} % der Pfade", "147858745d9e",
     "Audit-Zeile: Schwelle der effektiven Stichprobe als Anteil der gezaehlten Pfade"),
    # H-358 N2: Sterbetafel (vorher 3f4445cfec1d / 84b55f406b2b). Seit der Waechter
    # bedingte Ausdruecke aufloest (``count = "weniger als 1" if ... else ...``),
    # steht der Rand im Ausschnitt; der Hash bindet die neue Fassung derselben Stelle.
    ("ares-backend/core/customer_terms.py", "1 von 100 Paaren Ihres Alters und Geschlechts", "3b9b456c98f0",
     "Sterbetafel (_longevity_share_text, Paar, Rand «weniger als 1»): Ueberlebensanteil, kein Quantil"),
    ("ares-backend/core/customer_terms.py", "von 100 Personen Ihres Alters und Geschlechts wird", "b064ba572690",
     "Sterbetafel (_longevity_share_text, Person, mit Alter): Ueberlebensanteil, kein Quantil"),
    ("ares-backend/services/optimizer/solver.py", "Kish-ESS {x} von {x} Pfaden ({x} %)", "7984841a002a",
     "Audit-Zeile: effektive Stichprobe aus den Gewichten gerechnet, Pfadzahl gezaehlt"),
    ("ares-desktop/frontend/admin-house-policy.js", "die Hälfte der Personen bzw. Paare lebt länger", "e3b0910118b7",
     "Administration, Sterbetafel: Median der Lebensdauer per Definition, kein simuliertes Quantil"),
    ("ares-desktop/frontend/admin-house-policy.js", "nur etwa 20 von 100 leben länger", "abe02cf8aadc",
     "Administration, Sterbetafel: Ueberlebenswahrscheinlichkeit 20 %, kein simuliertes Quantil"),
    ("ares-desktop/frontend/admin-house-policy.js", "nur etwa 10 von 100 leben länger", "7ff24806c649",
     "Administration, Sterbetafel: Ueberlebenswahrscheinlichkeit 10 %, kein simuliertes Quantil"),
)


def _allowed(rel: str, word: str, context: str, digest: str) -> tuple | None:
    return allowed(FREQUENCY_ALLOWLIST, rel, word, context, digest)


def test_no_quantile_is_worded_as_a_frequency_in_any_channel():
    hits, used = [], set()
    for path in customer_sources():
        rel = path.relative_to(ROOT).as_posix()
        for hit in frequency_hits(rel, _literal_texts(path)):
            entry = _allowed(*hit)
            if entry is None:
                hits.append(hit)
            else:
                used.add(entry)
    assert hits == [], hits  # (Datei, Treffer, Ausschnitt, Hash)
    # Keine verwaiste Ausnahme: jede Zeile der Allowlist trifft noch ihre Stelle.
    assert used == set(FREQUENCY_ALLOWLIST), set(FREQUENCY_ALLOWLIST) - used


def test_scan_scope_covers_every_customer_text_root():
    """H-358 F4: auch schemas, config, jurisdictions (YAML-Dokumente) und die
    Module auf oberster Ebene von ares-backend."""
    rels = {p.relative_to(ROOT).as_posix() for p in customer_sources()}
    for expected in ("ares-backend/main.py", "ares-backend/config.py",
                     "ares-backend/jurisdictions/ch/documents/de-CH/legal.yaml"):
        assert expected in rels, expected
    for root in ("schemas", "config", "jurisdictions", "core", "services", "routers"):
        assert any(r.startswith(f"ares-backend/{root}/") for r in rels), root
    assert any(r.startswith("ares-desktop/frontend/reporting/src/") for r in rels)


def test_allowlist_is_bound_to_its_location():
    """H-358 F9 (Mutant A8): eine Ausnahme gilt nur an ihrer Stelle."""
    entry = next(e for e in FREQUENCY_ALLOWLIST if e[2] == "3b9b456c98f0")  # Sterbetafel, Paar
    rel = entry[0]
    real = [hit for hit in frequency_hits(rel, _literal_texts(ROOT / rel)) if _allowed(*hit) == entry]
    assert len(real) == 1
    _rel, word, context, digest = real[0]
    assert _allowed(rel, word, context, "000000000000") is None  # andere Umgebung (Hash)
    assert _allowed("ares-backend/core/andere_datei.py", word, context, digest) is None  # andere Datei
    assert _allowed(rel, word, "Bei 3 von 100 Paaren in 9 von 10 Verläufen", digest) is None  # Ausschnitt fehlt
    # Dasselbe Wort an anderer Stelle derselben Datei bleibt ein Treffer.
    elsewhere = frequency_hits(rel, ["Bei 3 von 100 Paaren liegt der Wert"])
    assert elsewhere and all(_allowed(*hit) is None for hit in elsewhere)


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
    # H-358 F4: die 23 Proben des Pruefers (B1-B23), ohne Ausnahme erkannt.
    (".py", 'A = "in mehr als der"\nB = f"{A} Hälfte aller Fälle"\nC = A + " Hälfte"\n'),
    (".py", 'X = " ".join(["in mehr als der", "Hälfte der Verläufe"])\n'),
    (".js", "var t = ['in mehr als der', 'Hälfte der Verläufe'].join(' ');"),
    (".json", '{"fan.depl": "in mehr als der H\\u00e4lfte der Verl\\u00e4ufe"}'),
    (".js", "var t = 'in mehr als der H\\u00e4lfte der Verl\\u00e4ufe';"),
    (".py", 'X = "in mehr als der\u200bHälfte der Verläufe"\n'),
    (".py", 'X = "in mehr als der Häl\u00adfte der Verläufe"\n'),
    (".html", "<p>in mehr als der H&auml;lfte der Verl&auml;ufe</p>"),
    (".py", 'X = "in mehr als der\u00a0Hälfte"\n'),
    (".js", "var t = 'in mehr als der Häl' +\n  'fte der Verläufe';"),
    (".py", 'X = "in der Mehrzahl der Verläufe"\n'),
    (".py", 'X = "die meisten Verläufe liegen darüber"\n'),
    (".py", 'X = "zwei Drittel der Verläufe"\n'),
    (".py", 'X = "in neun von zehn Verläufen"\n'),
    (".py", 'X = "in 75 % der Fälle mindestens erreicht"\n'),
    (".py", 'X = "in 75% der Verläufe"\n'),
    (".py", 'X = "in 75 Prozent der Verläufe"\n'),
    (".py", 'X = "jeder vierte Verlauf liegt darunter"\n'),
    (".js", "var M={a:'in mehr als der',b:'Hälfte'}; var t=M.a+' '+M.b;"),
    (".py", 'X = "in mehr als der Haelfte der Verlaeufe"\n'),
    (".js", "var w='Hälfte'; var t='in mehr als der ' + w + ' der Verläufe';"),
    (".tsx", "const C = () => <p>in mehr als der Hälfte der Verläufe</p>;"),
    (".yaml", "text: in mehr als der Hälfte der Verläufe\n"),
    # H-358 F9 (Mutant A13): Grossschreibung am Satzanfang.
    (".py", 'X = "Drei Viertel der Szenarien liegen darüber"\n'),
    (".js", "var t = 'MEHRHEIT der Pfade';"),
    # H-358 F12: «Fälle» als Haeufigkeitsnomen.
    (".html", '<td title="Verlust in den schlimmsten 5% der Fälle">CVaR</td>'),
    (".py", 'X = "in der Hälfte der Fälle"\n'),
    # H-358 N2 (A1189b bypass_new.py): Markup, Formatierung, Alias, Synonyme.
    (".html", "<p>in mehr als der <b>Hälfte</b> der Verläufe</p>"),
    (".tsx", "const C = () => <p>in mehr als der {'Hälfte'} der Verläufe</p>;"),
    (".json", '{"t": "in mehr als der\\nHälfte der Verläufe"}'),
    (".html", "<p>in mehr als der Hälf-\nte der Verläufe</p>"),
    (".js", "var t = `in mehr als der ${'Häl'+'fte'} der Verläufe`;"),
    (".py", 'X = "in mehr als der %s der Verläufe" % "Hälfte"\n'),
    (".py", 'X = "in mehr als der {} der Verläufe".format("Hälfte")\n'),
    (".py", 'X = "in mehr als der {w} der Verläufe".format(w="Hälfte")\n'),
    (".py", 'X = "in mehr als der XX der Verläufe".replace("XX", "Hälfte")\n'),
    (".py", 'X = "in mehr als der " + ("Hälfte" if ok else "Mitte") + " der Verläufe"\n'),
    (".py", 'A = "Hälfte"\nB = A\nX = "in mehr als der " + B + " der Verläufe"\n'),
    (".js", "var a='Hälfte'; var b=a; var t='in mehr als der '+b+' der Verläufe';"),
    (".py", 'X = "in 3/4 der Verläufe"\n'),
    (".py", 'X = "in drei von vier Verläufen"\n'),
    (".py", 'X = "in fünfundsiebzig von hundert Verläufen"\n'),
    (".py", 'X = "in Dreiviertel der Verläufe"\n'),
    (".py", 'X = "im Großteil der Verläufe"\n'),
    (".py", 'X = "in der überwiegenden Zahl der Szenarien"\n'),
    (".py", 'X = "Das Ziel wird in den Simulationen meistens erreicht"\n'),
    (".py", 'X = "in 75 % der Simulationsläufe"\n'),
    (".py", 'X = "jeder vierte Durchlauf"\n'),
    (".py", 'X = "in 0.75 der Verläufe"\n'),
])
def test_scanner_finds_multiline_template_and_written_out_frequencies(suffix, source, tmp_path):
    path = tmp_path / f"probe{suffix}"
    path.write_text(source, encoding="utf-8")
    assert frequency_hits("probe", _literal_texts(path)), source


@pytest.mark.parametrize("suffix, source", [
    (".py", '"""Docstring: in mehr als der Hälfte der Verläufe."""\n# Kommentar: drei Viertel\nX = 1\n'),
    (".py", 'class A:\n    a: float = 0.15\n    """Attribut-Docstring: ein Drittel pro Jahr."""\n'),
    (".js", "// in mehr als der Hälfte der Verläufe\n/* drei Viertel */ var t = 'Median';"),
    (".js", "var t = 'Seite ' + p + ' von ' + n;"),
    (".yaml", "# Kommentar: in mehr als der Hälfte der Verläufe\ntext: Median\n"),
    (".py", 'X = "Der 25-%-Wert ist eine Schwelle."\n'),
    (".py", 'X = "Anteil des Szenariogewichts der simulierten Verläufe"\n'),
])
def test_scanner_ignores_comments_and_docstrings(suffix, source, tmp_path):
    path = tmp_path / f"probe{suffix}"
    path.write_text(source, encoding="utf-8")
    assert frequency_hits("probe", _literal_texts(path)) == [], source


def test_normalize_folds_entities_escapes_invisible_and_unicode_spaces():
    assert normalize("H&auml;lfte\\u00e4\u00ad x\u2009y\u200bz") == "Haelfteae x y z"
    assert normalize("Ä Ö Ü ß") == "Ae Oe Ue ss"
    assert FREQUENCY.flags & re.IGNORECASE  # Gross/klein entscheidet das Flag, nicht normalize()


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
