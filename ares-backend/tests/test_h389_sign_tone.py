"""H-389 (#1201 P2-13): EINE Farbregel nach dem angezeigten Wert.

``core.presentation_rounding.sign_tone`` (PDF) und ``AresRounding.signTone``
(App, presentation-rounding.js) sind dieselbe Regel (Paritaet per node):

* neutral: keine Ziffer oder nur Nullen -- «0.0 %» ist neutral, auch wenn der
  Rohwert +4 bp oder -4 bp ist;
* negative: fuehrendes «-» oder «−»;
* positive: sonst.

Die Kanaele (Stresstabelle PDF, Beratungsbericht, Backtest-Kennzahlen, App
Stress/Backtest/A-B) entscheiden nur noch nach ``sign_tone`` des angezeigten
Textes; je Kanal die Faelle -5/-4/0/+4/+5 bp.
"""
from __future__ import annotations

import ast
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
FRONTEND = BACKEND.parent / "ares-desktop" / "frontend"

CASES_BPS = (-5, -4, 0, 4, 5)
# Orakel: 1 Dezimale, halb weg von null -> -0.1 / 0.0 / 0.0 / 0.0 / +0.1
EXPECTED = {-5: "negative", -4: "neutral", 0: "neutral", 4: "neutral", 5: "positive"}
TEXTS = ["0.0 %", "-0.0 %", "+0.0 %", "\u22120.1 %", "-0.1 %", "+0.1 %", "12.9 %", "—", "", None,
         "nicht messbar", "-12'345 CHF", "0 CHF", "+0.0 pp", "-0.0 pp", "0.00", "nicht gebunden"]


def _node(script: str) -> str:
    if shutil.which("node") is None:
        pytest.skip("node nicht verfuegbar")
    proc = subprocess.run(["node", "-"], input=script, capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert proc.returncode == 0, proc.stderr
    return proc.stdout


def _js_function(source: str, name: str) -> str:
    start = source.index(f"function {name}(")
    depth, i = 0, source.index("{", start)
    while True:
        depth += {"{": 1, "}": -1}.get(source[i], 0)
        i += 1
        if depth == 0:
            return source[start:i]


def test_sign_tone_rule():
    from core.presentation_rounding import sign_tone
    assert [sign_tone(t) for t in ["0.0 %", "-0.0 %", "+0.1 %", "-0.1 %", "\u22120.1 %", "12.9 %", "—", None]] == [
        "neutral", "neutral", "positive", "negative", "negative", "positive", "neutral", "neutral"]


@pytest.mark.parametrize("bps", CASES_BPS)
def test_sign_tone_of_the_shown_percent(bps):
    from core.presentation_rounding import format_bps_signed_pct, sign_tone
    assert sign_tone(format_bps_signed_pct(bps, decimals=1)) == EXPECTED[bps]


def test_python_and_js_are_the_same_rule():
    from core.presentation_rounding import format_bps_signed_pct, sign_tone
    texts = TEXTS + [format_bps_signed_pct(b, decimals=1) for b in CASES_BPS]
    js = (FRONTEND / "presentation-rounding.js").read_text(encoding="utf-8")
    out = _node(js + f"\nprocess.stdout.write(JSON.stringify({json.dumps(texts)}.map(globalThis.AresRounding.signTone)));")
    assert json.loads(out) == [sign_tone(t) for t in texts]


# ---------------------------------------------------------------------------
# PDF: Stresstabelle (Einzel-, Hypothese- und Ereignistabelle), Beratungsbericht
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("bps", CASES_BPS)
def test_pdf_stress_table_colours_follow_the_shown_value(bps):
    from services.pdf.components.stress_table import (
        COLOR_TEXT_HEX, GAIN_COLOR_HEX, LOSS_COLOR_HEX, make_stress_table,
    )
    table = make_stress_table([{"label": "Szenario", "period": "2008", "cumulative_return_bps": bps,
                                "max_drawdown_bps": abs(bps)}])
    row = table._cellvalues[1]
    want = {"negative": LOSS_COLOR_HEX, "positive": GAIN_COLOR_HEX, "neutral": COLOR_TEXT_HEX}[EXPECTED[bps]]
    assert want in row[2].text, row[2].text
    loss = LOSS_COLOR_HEX if abs(bps) >= 5 else COLOR_TEXT_HEX  # Verlust wird negativ angezeigt
    assert loss in row[3].text, row[3].text


def test_advisory_report_and_stress_table_colour_sites_use_sign_tone_only():
    """Kein Farbentscheid am Rohwert (``< 0``/``>= 0``) mehr in den
    Stress-/Backtest-Tabellen der PDFs."""
    for rel, funcs in {"services/pdf/documents/advisory_report.py": ("_hypothetical_table", "_chf_event_table"),
                       "services/pdf/components/stress_table.py": ("make_stress_table", "make_hypothetical_table")}.items():
        tree = ast.parse((BACKEND / rel).read_text(encoding="utf-8"))
        for fn in (n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name in funcs):
            src = ast.get_source_segment((BACKEND / rel).read_text(encoding="utf-8"), fn)
            assert not re.search(r"(bps|rappen|ret)\S*\)?\s*(<|>=|>|<=)\s*0\b", src), (rel, fn.name)
    text = (BACKEND / "services/pdf/documents/advisory_report.py").read_text(encoding="utf-8")
    assert "sign_tone(format_bps_signed_pct(return_bps))" in text
    assert "return_bps >= 0" not in text


# ---------------------------------------------------------------------------
# App: Stress (Depot-Check), A/B, Backtest-Kennzahlen
# ---------------------------------------------------------------------------
def _app_colours(expr_by_case: str) -> list:
    rounding = (FRONTEND / "presentation-rounding.js").read_text(encoding="utf-8")
    main = (FRONTEND / "ares-main-12.js").read_text(encoding="utf-8")
    fmt = "\n".join(_js_function(main, n) for n in ("fmtPct", "fmtSignedPct"))
    pp = _js_function((FRONTEND / "goal-analysis-integrity.js").read_text(encoding="utf-8"), "fmtPp")
    script = (rounding + "\nvar AresRounding=globalThis.AresRounding;\n"
              "var signToneColor=AresRounding.signToneColor;\n" + fmt + "\n" + pp
              + f"\nprocess.stdout.write(JSON.stringify({json.dumps(list(CASES_BPS))}.map(function(b){{return {expr_by_case};}})));")
    return json.loads(_node(script))


def test_app_stress_and_ab_colours_follow_the_shown_value():
    tone_css = {"negative": "var(--neg)", "positive": "var(--pos)", "neutral": "var(--n5)"}
    assert _app_colours("signToneColor(fmtSignedPct(b,1))") == [tone_css[EXPECTED[b]] for b in CASES_BPS]
    # A/B-Differenz: Anzeige fmtPp(b, 1, 0)
    assert _app_colours("signToneColor(fmtPp(b,1,0))") == [tone_css[EXPECTED[b]] for b in CASES_BPS]
    # kleiner ist besser (Volatilitaet, TER, Drawdown-Differenz): umgekehrt, 0 neutral
    inverted = {"negative": "var(--pos)", "positive": "var(--neg)", "neutral": "var(--n5)"}
    assert _app_colours("signToneColor(fmtPp(b,1,0),{invert:true})") == [inverted[EXPECTED[b]] for b in CASES_BPS]
    # Max. Verlust: fmtPct(-|dd|) -> rot nur ab angezeigtem «-0.1 %»
    assert _app_colours("signToneColor(fmtPct(-Math.abs(b),1),{neutral:'inherit'})") == [
        "var(--neg)" if abs(b) >= 5 else "inherit" for b in CASES_BPS]


def test_app_colour_sites_decide_on_the_shown_text():
    main = (FRONTEND / "ares-main-12.js").read_text(encoding="utf-8")
    for name in ("abRenderRiskMetrics",):
        body = _js_function(main, name)
        assert "AresRounding.signToneColor(" in body and not re.search(r"d(Ret|Vol|Sh|Ter)\s*[<>]", body)
    start = main.index("var aCumColor")
    block = main[start:start + 1500]
    assert "AresRounding.signToneColor(fmtSignedPct(aCum, 1))" in block and not re.search(r"(aCum|bCum|dCum|dDD)\s*[<>]", block)
    assert "color:var(--neg)\">' + fmtPct(-Math.abs(aDD)" not in main
    assert "(ret<0?'var(--neg)':'var(--pos)')" not in main
    assert "if(row.neg) style += ';color:var(--neg)'" not in main


def _para_colours(cell) -> list:
    """Textfarben einer Zelle (Paragraph; Stil oder <font color>)."""
    texts = []
    for obj in (cell if isinstance(cell, (list, tuple)) else [cell]):
        style = getattr(obj, "style", None)
        if style is not None and getattr(style, "textColor", None) is not None:
            texts.append(style.textColor.hexval().lower().replace("0x", "#"))
    return texts


@pytest.mark.parametrize("bps", CASES_BPS)
def test_advisory_report_stress_replay_colour_follows_the_shown_value(bps):
    from services.pdf.components.advisory_palette import COLOR_INK, COLOR_STATUS_GRUEN, COLOR_STATUS_ROT, make_advisory_styles
    from services.pdf.documents.advisory_report import _stress_replay_table
    table = _stress_replay_table([{"label": "Szenario", "period": "2008", "cumulative_return_bps": bps,
                                   "max_drawdown_bps": abs(bps)}], make_advisory_styles())
    want = {"negative": COLOR_STATUS_ROT, "positive": COLOR_STATUS_GRUEN, "neutral": COLOR_INK}[EXPECTED[bps]]
    assert _para_colours(table._cellvalues[1][1]) == [want.hexval().lower().replace("0x", "#")]


@pytest.mark.parametrize("bps", CASES_BPS)
def test_advisory_report_event_table_colour_follows_the_shown_value(bps):
    from core.presentation_rounding import format_bps_loss_pct, format_bps_signed_pct
    from services.pdf.components.advisory_palette import COLOR_INK, COLOR_STATUS_GRUEN, COLOR_STATUS_ROT, make_advisory_styles
    from services.pdf.documents.advisory_report import _chf_event_table
    events = {"scenarios": [{"id": "e1", "label": "Ereignis", "period": "2011", "cumulative_return_bps": bps,
                             "rendite_text": format_bps_signed_pct(bps, decimals=1),
                             "max_verlust_text": format_bps_loss_pct(abs(bps), decimals=1)}]}
    table = _chf_event_table(events, make_advisory_styles())
    hexv = lambda c: c.hexval().lower().replace("0x", "#")  # noqa: E731
    tone = {"negative": COLOR_STATUS_ROT, "positive": COLOR_STATUS_GRUEN, "neutral": COLOR_INK}
    assert _para_colours(table._cellvalues[1][2]) == [hexv(tone[EXPECTED[bps]])]
    assert _para_colours(table._cellvalues[1][3]) == [hexv(COLOR_STATUS_ROT if abs(bps) >= 5 else COLOR_INK)]
