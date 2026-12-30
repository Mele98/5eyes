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

from core import customer_terms as T
from tests.monolith_source import read_monolith_bundle

ROOT = Path(__file__).resolve().parents[2]
FRONTEND = ROOT / "ares-desktop" / "frontend"
REPORT_CHART = FRONTEND / "reporting" / "src" / "components" / "MonteCarloPathsChart.tsx"
REPORT_SENTENCE = FRONTEND / "reporting" / "src" / "lib" / "fanAnnotations.ts"
CONTRACT = FRONTEND / "reporting" / "src" / "lib" / "fanAnnotations.contract.json"

# Haeufigkeit aus einem Quantil: «8 von 10 Verläufen», «70 % der Verläufe»,
# «Verlauf (9 von 10)», «drei Viertel aller Verläufe sind besser».
FREQUENCY = re.compile(
    r"\b[1-9] von 10 (?:simulierten )?Verläufen\b|\b\d+ % der Verläufe\b|Verlauf \([1-9] von 10\)"
    r"|drei Viertel aller Verläufe|in der Hälfte der Verläufe ist"
)
# Echte Zaehlungen bleiben erlaubt: «in 9 von 100 simulierten Verläufen
# aufgebraucht» (Pfade gezaehlt), «18 von 100 Paaren» (Sterbetafel).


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


def test_no_quantile_is_worded_as_a_frequency_in_any_channel():
    hits = []
    for path in _customer_sources():
        for number, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
            if FREQUENCY.search(line):
                hits.append(f"{path.relative_to(ROOT).as_posix()}:{number}: {line.strip()[:120]}")
    assert hits == [], hits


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
