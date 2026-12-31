"""w4g (Codex C-H351-02, C-H351-07, C-H355-02): Quantile sind Schwellen.

* C-H351-02: Der Verzehrsatz unter dem App-Faecher behauptete «in mehr als der
  Hälfte der Verläufe», sobald der interpolierte Median unter null lag. Bei
  5 x -200 und 5 x 100 ist der Median -50, negativ sind aber nur 5 von 10. Der
  Satz nennt nur den Median.
* C-H351-07: Aus P25 folgt kein «höchstens ein Viertel liegt darunter» (1'002
  Pfade: 251 darunter). Der Text beschreibt die Schwelle.
* C-H355-02: «in 75 % der simulierten Verläufe mindestens erreicht» ist bei
  Szenariogewichten falsch (Fehlbeträge 0/100/100/100, Gewichte
  0.8/0.1/0.05/0.05: Schwelle 0, nur 1 von 4 Pfaden). Die Aussage spricht vom
  Szenariogewicht; das Quantil wird exakt (ganzzahlig) bestimmt.

Orakel: eigene Rechnung mit ``fractions.Fraction``, nie die Produktfunktion.
"""
from __future__ import annotations

import json
import math
import random
from fractions import Fraction
from pathlib import Path

import numpy as np
import pytest

from core import customer_terms as T
from core import goal_metric_contract as G
from tests.test_k2_nachtrag1_frontend_units import MODULE as GUIDANCE_JS
from tests.test_k2_nachtrag1_frontend_units import _run

# ── C-H351-02: Verzehrsatz nur aus dem Median ───────────────────────────────


def _interpolated(tail: list[int], q: int) -> int:
    """Lineare Interpolation wie numpy (Codex own351): Index q/10 * (N - 1)."""
    pos = Fraction(q * (len(tail) - 1), 10)
    lo = math.floor(pos)
    hi = math.ceil(pos)
    return int(tail[lo] + (pos - lo) * (tail[hi] - tail[lo]))


@pytest.mark.parametrize("tail", [[0] * 6 + [100] * 4, [-200] * 5 + [100] * 5, [-200] * 6 + [100] * 4,
                                  [-200] * 4 + [100] * 6, [-1] * 10])
def test_fan_depletion_sentence_never_claims_a_majority(tail):
    p10, p50, p90 = (_interpolated(sorted(tail), q) for q in (1, 5, 9))
    text = _run(f"return F.fanDepletionSentence({json.dumps(['2026', '2027'])},"
                f"[100,{p10}],[100,{p50}],[100,{p90}]);")
    negative = sum(v < 0 for v in tail)
    assert "Hälfte" not in text and "Mehrheit" not in text and "von 10" not in text, (tail, text)
    if p50 < 0 and p90 >= 0:
        # Median unter null: nur der Median, auch wenn genau die Haelfte negativ ist.
        assert text.startswith("Vermögen aufgebraucht bis Ende 2026" + T.FAN_DEPLETION_MEDIAN_TEXT), (negative, text)
    if p10 >= 0:
        assert text == "", text


def test_codex_probe_5_of_10_and_6_of_10_read_alike_without_frequency():
    """Beide Faelle haben denselben Satz -- er darf also keine Haeufigkeit nennen."""
    a = _run("return F.fanDepletionSentence(['2026','2027'],[100,-200],[100,-50],[100,100]);")
    b = _run("return F.fanDepletionSentence(['2026','2027'],[100,-200],[100,-200],[100,100]);")
    assert a == b == ("Vermögen aufgebraucht bis Ende 2026 (mittlerer Verlauf). "
                      "Die Grafik endet bei null; danach Finanzierungslücke.")


def test_js_median_suffix_is_the_customer_terms_text():
    src = GUIDANCE_JS.read_text(encoding="utf-8")
    assert f"'{T.FAN_DEPLETION_MEDIAN_TEXT}'" in src


# ── C-H355-02: gewichtetes Quantil des Fehlbetrags ──────────────────────────


def _oracle_threshold(values, weights) -> float:
    """Kleinster Wert v mit Gewicht(Fehlbetrag <= v) >= 3/4, exakt (Fraction)."""
    weights = [Fraction(1)] * len(values) if weights is None else [Fraction(float(w)) for w in weights]
    total = sum(weights)
    for v in sorted(set(float(x) for x in values)):
        if sum(w for x, w in zip(values, weights) if float(x) <= v) * 4 >= 3 * total:
            return v
    raise AssertionError("kein Quantil")


def _shown(v: float) -> int:
    return 0 if v <= 0 else max(1, int(round(v)))


@pytest.mark.parametrize("values, weights, expected", [
    ([0, 100, 100, 100], None, 100),                       # Codex: gleichgewichtet
    ([0, 100, 100, 100], [0.8, 0.1, 0.05, 0.05], 0),       # Codex: 80 % Gewicht bei 0
    ([0, 100], [0.75, 0.25], 0),                           # genau 75 %: Schwelle 0
    ([0, 100], [0.75 - 2.0 ** -40, 0.25 + 2.0 ** -40], 100),  # knapp darunter: nie per Toleranz 0
    ([0, 100], [0.75 + 2.0 ** -40, 0.25 - 2.0 ** -40], 0),
    ([100] * 100, None, 100),                              # 100 gleiche Werte
    ([0, 0, 0, 1], None, 0),
    ([0, 1, 2, 3], None, 2),
    ([5, 5, 5, 0], [0.1, 0.1, 0.1, 0.7], 5),               # Bindung oberhalb: 0 deckt nur 70 %
    ([0.4, 3], [0.9, 0.1], 1),                             # positiv nie auf 0 gerundet
])
def test_weighted_shortfall_threshold_matches_fraction_oracle(values, weights, expected):
    from services.optimizer.goal_attribution import weighted_shortfall_p25

    w = None if weights is None else np.array(weights, dtype=np.float64)
    assert _shown(_oracle_threshold(values, weights)) == expected
    assert weighted_shortfall_p25(np.array(values, dtype=np.float64), w) == expected


def test_weighted_shortfall_threshold_random_cases_match_oracle():
    from services.optimizer.goal_attribution import weighted_shortfall_p25

    rng = random.Random(20261229)
    for n in (1, 2, 3, 4, 7, 10, 1000, 1001, 1002, 1003):
        values = [rng.choice([0, 0, 100, 250, 250, 1000]) for _ in range(n)]
        weights = [rng.random() + 1e-9 for _ in range(n)]
        for w in (None, weights):
            got = weighted_shortfall_p25(np.array(values, dtype=np.float64),
                                         None if w is None else np.array(w, dtype=np.float64))
            assert got == _shown(_oracle_threshold(values, w)), (n, w is None)


def test_codex_probe_short355_weighted_threshold_covers_the_weight_not_the_paths():
    from services.optimizer.goal_attribution import weighted_shortfall_p25

    a = np.array([0, 100, 100, 100], dtype=np.float64)
    w = np.array([0.8, 0.1, 0.05, 0.05])
    q = weighted_shortfall_p25(a, w)
    assert q == 0
    assert int(np.sum(a <= q)) == 1  # 1 von 4 Pfaden -- «in 75 % der Verläufe» waere falsch
    assert Fraction(float(np.sum(w[a <= q]))) * 4 >= 3  # 80 % des Szenariogewichts


# ── Ein Textvertrag fuer Note, Glossar und Kanaele ──────────────────────────


def _entry(source, value=0, **over):
    return {"currency": "CHF", "as_of": "2026-12-29", "source": source, "evaluation_status": "evaluated",
            "shortfall_p25_rappen": value, "label": "Haus", **over}


_MIRRORED = ("GOAL_SHORTFALL_PERCENTILE_TEXT", "GOAL_SHORTFALL_WEIGHTED_TEXT", "GOAL_SHORTFALL_DEFINITION_OPTIMIZER",
             "GOAL_SHORTFALL_DEFINITION_SIMULATION", "GOAL_SHORTFALL_DEFINITION_MIXED", "GOAL_SHORTFALL_NOMINAL_TEXT")


@pytest.mark.parametrize("name", _MIRRORED)
def test_leaf_copies_equal_customer_terms(name):
    assert getattr(G, name) == getattr(T, name)


def test_glossary_default_is_both_definitions_with_value_basis():
    assert T.GOAL_SHORTFALL_GLOSSARY_TEXT == T.GOAL_SHORTFALL_DEFINITION_MIXED + " " + T.GOAL_SHORTFALL_NOMINAL_TEXT
    assert G.goal_shortfall_glossary_text([]) == T.GOAL_SHORTFALL_GLOSSARY_TEXT


def test_weighted_text_names_the_smallest_threshold():
    """H-358 F8: jede groessere Schwelle erfuellt «mindestens 75 %» auch."""
    assert T.GOAL_SHORTFALL_WEIGHTED_TEXT.startswith("der kleinste Betrag")


@pytest.mark.parametrize("entries, expected", [
    ([_entry("optimizer")], "GOAL_SHORTFALL_DEFINITION_OPTIMIZER"),
    ([_entry("simulation", 5)], "GOAL_SHORTFALL_DEFINITION_SIMULATION"),
    ([_entry("optimizer"), _entry("simulation", 5)], "GOAL_SHORTFALL_DEFINITION_MIXED"),
    ([_entry("simulation", 5), _entry("optimizer")], "GOAL_SHORTFALL_DEFINITION_MIXED"),
    ([_entry(None, None, evaluation_status="not_evaluated")], "GOAL_SHORTFALL_DEFINITION_MIXED"),
    ([], "GOAL_SHORTFALL_DEFINITION_MIXED"),
])
def test_definition_sentence_per_source(entries, expected):
    assert G.goal_shortfall_definition_text(entries) == getattr(T, expected)


def test_mixed_sentence_pairs_each_source_with_its_definition():
    """H-358 F9 (Mutant A11): im Mischfall steht bei «Optimierung» das
    Szenariogewicht und bei «Simulation» der 25-%-Wert -- nicht vertauscht."""
    mixed = G.goal_shortfall_definition_text([_entry("optimizer"), _entry("simulation", 5)])
    assert ("bei Werten aus der Optimierung " + T.GOAL_SHORTFALL_WEIGHTED_TEXT) in mixed
    assert ("bei Werten aus der Simulation " + T.GOAL_SHORTFALL_PERCENTILE_TEXT) in mixed
    note = G.goal_shortfall_note([_entry("optimizer"), _entry("simulation", 5)])
    assert note.count(":") == 2 and note.startswith(G.GOAL_SHORTFALL_LABEL + ": Der Fehlbetrag ist "), note


@pytest.mark.parametrize("entries, weighted, percentile", [
    ([_entry("optimizer")], True, False),
    ([_entry("optimizer", 100), _entry("optimizer", 100)], True, False),  # Bindung
    ([_entry("simulation", 12_345)], False, True),
    ([_entry("optimizer"), _entry("simulation", 5)], True, True),
    ([_entry(None, None, evaluation_status="not_evaluated")], True, True),
])
def test_shortfall_note_speaks_of_scenario_weight_never_of_paths(entries, weighted, percentile):
    note = G.goal_shortfall_note(entries)
    flat = " ".join(note.split())
    assert "% der simulierten Verläufe" not in flat and "der Verläufe" not in flat, flat
    assert ("Fehlbeträge der Szenarien mit zusammen mindestens 75 % des Szenariogewichts" in flat) == weighted, flat
    # H-358 N1: Simulationswert ohne Interpolation, dieselbe Schwelle wie die Optimierung (gleich gewichtet).
    assert ("Fehlbeträge der simulierten Verläufe mit zusammen mindestens 75 % des Szenariogewichts nicht "
            "überschreiten (alle Verläufe gleich gewichtet)" in flat) == percentile, flat
    assert ("(vor Rundung)" in flat) == weighted, flat


def test_rendered_pdf_note_and_glossary_use_the_contract():
    from services.pdf.components import static_texts as st
    from services.pdf.components.ziele_table import make_goal_shortfall_section

    rows = [{"rank": 1, "label": "Haus", "goal_shortfall": _entry("optimizer", 0)},
            {"rank": 2, "label": "Reise", "goal_shortfall": _entry("optimizer", 0)}]
    texts = [" ".join(f.getPlainText().split()) for f in make_goal_shortfall_section(rows) if hasattr(f, "getPlainText")]
    note = next(t for t in texts if t.startswith(G.GOAL_SHORTFALL_LABEL))
    # H-358 F8: Note in 9 pt (Kundentext >= 9 pt), vorher 8 pt.
    note_flow = [f for f in make_goal_shortfall_section(rows) if hasattr(f, "getPlainText")][-1]
    assert 'size="9"' in note_flow.text and 'size="8"' not in note_flow.text
    assert " ".join(T.GOAL_SHORTFALL_WEIGHTED_TEXT.split()) in note
    assert "Verläufe mindestens" not in note
    glossary = dict(st.kennzahlen_definitions(None))
    assert glossary[G.GOAL_SHORTFALL_LABEL] == T.GOAL_SHORTFALL_GLOSSARY_TEXT
    from services.pdf.components.ziele_table import goal_shortfall_glossary_for_rows
    per_source = dict(st.kennzahlen_definitions(None, shortfall_text=goal_shortfall_glossary_for_rows(rows)))
    assert per_source[G.GOAL_SHORTFALL_LABEL] == T.GOAL_SHORTFALL_DEFINITION_OPTIMIZER + " " + T.GOAL_SHORTFALL_NOMINAL_TEXT
    assert per_source[G.GOAL_SHORTFALL_LABEL].split(" Er ist ")[0] in note  # derselbe Satz wie die Note


# ── C-H351-07: P25 ist eine Schwelle, keine Viertel-Haeufigkeit ────────────


@pytest.mark.parametrize("n", [8, 10, 1000, 1001, 1002, 1003])
def test_p25_is_a_threshold_and_the_quarter_reading_fails_at_1002(n):
    from services.pdf.components import static_texts as st
    from services.portfolio_engine_mc_simulation import _percentile

    x = list(range(0, n * 100, 100))
    q = _percentile(x, 0.25)
    below = sum(v < q for v in x)
    # Was der Text sagt (Schwelle): mindestens 25 % liegen auf oder unter ihr.
    assert Fraction(sum(v <= q for v in x), n) >= Fraction(1, 4)
    # Was er nicht sagen darf: «höchstens ein Viertel darunter» -- bei 1'002 falsch.
    if n == 1002:
        assert below == 251 and Fraction(below, n) > Fraction(1, 4)
    glossary = " ".join(t for _l, t in st.kennzahlen_definitions(None))
    assert "Viertel" not in glossary


# ── H-358 F10: Eingabepruefung des gewichteten Quantils ────────────────────


@pytest.mark.parametrize("values, weights, message", [
    ([0.0, 100.0], [0.5, -0.1], "nicht negativ"),
    ([0.0, 100.0], [0.5, float("nan")], "endlich"),
    ([0.0, 100.0], [0.5, float("inf")], "endlich"),
    ([0.0, float("nan")], [0.5, 0.5], "endliche Zahlen"),
    ([0.0, float("inf")], None, "endliche Zahlen"),
    ([0.0, 100.0], [0.0, 0.0], "Summe"),
    ([0.0, 100.0], [1.0], "Anzahl"),
])
def test_weighted_quantile_rejects_invalid_input_with_a_clear_message(values, weights, message):
    from services.optimizer.goal_attribution import weighted_shortfall_p25

    with pytest.raises(ValueError, match=message):
        weighted_shortfall_p25(np.array(values), None if weights is None else np.array(weights))


def test_weighted_quantile_accepts_zero_weights_next_to_positive_ones():
    from services.optimizer.goal_attribution import weighted_shortfall_p25

    assert weighted_shortfall_p25(np.array([0.0, 100.0, 200.0]), np.array([0.0, 1.0, 0.0])) == 100


# ── H-358 F7: exakter Anteil <=> P25 = 0, Gleitkomma-Anzeige nur dokumentiert ─


def test_exact_success_share_matches_p25_zero_and_float_display_may_differ():
    """Der Kommentar in goal_attribution behauptet die Aequivalenz nur fuer den
    exakten Anteil. Orakel: Fraction; Gegenprobe: im Gitter des Pruefers gibt es
    Faelle, in denen die Gleitkomma-Summe davon abweicht (darum dokumentiert)."""
    from services.optimizer.goal_attribution import weighted_shortfall_p25

    rng = random.Random(7)
    float_differs = 0
    for _ in range(4000):
        n = rng.choice([3, 4, 7, 8, 10, 20])
        w = np.array([rng.choice([0.1, 0.2, 0.05, 0.3, 1 / 3, 0.15, 0.7]) for _ in range(n)])
        s = np.array([float(rng.choice([0, 0, 100])) for _ in range(n)])
        exact = sum(Fraction(float(x)) for x, v in zip(w, s) if v == 0) / sum(Fraction(float(x)) for x in w)
        assert (exact >= Fraction(3, 4)) == (weighted_shortfall_p25(s, w) == 0), (list(w), list(s))
        approx = float(np.sum((s == 0).astype(np.float64) * w) / float(np.sum(w)))
        float_differs += (approx >= 0.75) != (exact >= Fraction(3, 4))
    assert float_differs > 0  # die Grenzabweichung der Anzeige existiert wirklich
    src = (Path(__file__).resolve().parents[1] / "services" / "optimizer" / "goal_attribution.py").read_text(
        encoding="utf-8")
    assert "Daraus folgt: Erfolg >= 75 % <=> Fehlbetrag P25 = 0." not in src
    assert "nur fuer den exakten Anteil" in src


# ── H-358 F5/F6/F12: Wahrscheinlichkeiten als Anteil des Szenariogewichts ──

_FRONT = Path(__file__).resolve().parents[2] / "ares-desktop" / "frontend"
_PROB_TEXTS = ("GOAL_PROBABILITY_WEIGHT_NOTE_TEXT", "PLAN_SOLVENCY_SHORT_TEXT", "GOAL_SUCCESS_PROBABILITY_TEXT", "GOAL_PRIORITY_PROBABILITY_TEXT",
               "GOAL_FAILURE_CAUSE_NOTE_TEXT")


@pytest.mark.parametrize("name", _PROB_TEXTS)
def test_probability_texts_mirror_customer_terms(name):
    assert getattr(G, name) == getattr(T, name)


def test_plan_solvency_note_mirrors_customer_terms():
    assert G.PLAN_SOLVENCY_NOTE == T.PLAN_SOLVENCY_NOTE_TEXT
    assert G.PLAN_SOLVENCY_NOTE.startswith("Gewichteter Anteil der simulierten Verläufe")
    assert "(" + T.GOAL_PROBABILITY_WEIGHT_NOTE_TEXT + ")" in G.PLAN_SOLVENCY_NOTE


def _channel_texts():
    from tests.monolith_source import read_monolith_bundle
    from tests.quantile_frequency_scan import normalize

    files = {
        "bundle": read_monolith_bundle(),
        "integrity": (_FRONT / "goal-analysis-integrity.js").read_text(encoding="utf-8"),
        "goals_tsx": (_FRONT / "reporting" / "src" / "pages" / "Goals.tsx").read_text(encoding="utf-8"),
        "advisory_pdf": (Path(__file__).resolve().parents[1] / "services" / "pdf" / "documents"
                         / "advisory_report.py").read_text(encoding="utf-8"),
        "achievability_pdf": (Path(__file__).resolve().parents[1] / "services" / "pdf" / "components"
                              / "goal_achievability.py").read_text(encoding="utf-8"),
    }
    return {k: normalize(v) for k, v in files.items()}, normalize


def test_no_channel_calls_a_weighted_probability_a_share_of_paths():
    """H-358 F5 / A1189b: jeder «Anteil der … Verläufe» einer Wahrscheinlichkeit ist «gewichtet»."""
    import re as _re

    texts, _n = _channel_texts()
    unweighted = _re.compile(
        r"(?<!gewichteter )(?<!gewichteten )(?<!gewichtete )"
        r"(Anteile? der (simulierten )?Verlaeufe, in denen|Anteile der verfehlten Verlaeufe"
        r"|Anteil der simulierten Pfade, auf denen alle Ziele)", _re.IGNORECASE)
    for name, text in texts.items():
        assert not unweighted.search(text), (name, unweighted.search(text))
    for name in ("bundle", "integrity", "goals_tsx"):
        assert "Anteil des Szenariogewichts der simulierten" not in texts[name], name  # alte Langfassung weg


def test_weight_note_once_per_paragraph_in_the_report():
    """A1189b F5-Text: die Klammer zum Szenariogewicht steht je Absatz nur einmal."""
    src = (Path(__file__).resolve().parents[1] / "services" / "pdf" / "documents" / "advisory_report.py").read_text(
        encoding="utf-8")
    caption = src[src.index("<b>Erfolgswahrscheinlichkeit (Erfolgs-Wkt.):</b>"):]
    caption = caption[:caption.index("_ar_paragraph_style")]
    assert "GOAL_SUCCESS_PROBABILITY_TEXT" in caption and "PLAN_SOLVENCY_SHORT_TEXT" in caption
    assert "PLAN_SOLVENCY_NOTE)" not in caption
    assert T.GOAL_PROBABILITY_WEIGHT_NOTE_TEXT not in G.PLAN_SOLVENCY_SHORT_TEXT


def test_every_channel_uses_the_contract_wording():
    texts, n = _channel_texts()
    assert n(G.GOAL_SUCCESS_PROBABILITY_TEXT) in texts["bundle"] + texts["integrity"]
    assert n(G.GOAL_SUCCESS_PROBABILITY_TEXT) in texts["goals_tsx"]
    assert n(G.PLAN_SOLVENCY_NOTE) in texts["goals_tsx"] and n(G.PLAN_SOLVENCY_NOTE) in texts["integrity"]
    assert n(G.GOAL_FAILURE_CAUSE_NOTE_TEXT) in " ".join(texts["goals_tsx"].replace("' + '", "").split())
    from services.goal_failure_causes import FAILURE_CAUSE_NOTE

    assert FAILURE_CAUSE_NOTE == G.GOAL_FAILURE_CAUSE_NOTE_TEXT
    for name in ("GOAL_SHORTFALL_DEFINITION_OPTIMIZER", "GOAL_SHORTFALL_DEFINITION_SIMULATION",
                 "GOAL_SHORTFALL_DEFINITION_MIXED"):
        assert n(f"var {name}='" + getattr(G, name) + "';") in texts["integrity"], name
    assert n(T.CVAR_TOOLTIP_TEXT) in texts["bundle"]


def test_rendered_pdf_probability_notes_use_the_contract():
    from services.pdf.components.goal_achievability import make_plan_solvency_line

    para = make_plan_solvency_line([{"evaluation_scope": "joint_plan", "probability": 0.2}])
    flat = " ".join(para.getPlainText().split())
    assert G.PLAN_SOLVENCY_NOTE in flat and G.GOAL_PRIORITY_PROBABILITY_TEXT in flat


_SOLLIST_HARNESS = r"""
var DOM={};
function mk(id){return {id:id,innerHTML:'',style:{},dataset:{},attrs:{},textContent:'',
  setAttribute:function(k,v){this.attrs[k]=v;},parentNode:null};}
DOM['aa-goal-sollist']=mk('aa-goal-sollist');
var document={readyState:'complete',getElementById:function(id){return DOM[id]||null;},createElement:function(){return mk('');}};
function escapeHtml(v){return String(v==null?'':v).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;');}
function fmtProbPct(v){return String(v)+' %';}
function formatRappen(v){return 'CHF '+String(v/100);}
function goalStatusView(){return {tone:'var(--n6)'};}
function goalAmpelLegendHtml(){return '';}
"""


def _render_sollist(soll_sources):
    import shutil
    import subprocess

    if shutil.which("node") is None:
        pytest.skip("node fehlt")
    soll = [{"goal_id": f"g{k}", "label": f"Ziel {k}", "path_success_rate_pct": 50,
             "goal_shortfall": {"evaluation_status": "evaluated", "source": src, "shortfall_p25_rappen": 0,
                                "currency": "CHF"}} for k, src in enumerate(soll_sources)]
    ist = [{"goal_id": f"g{k}", "path_success_rate_pct": 40, "pessimistic_shortfall_rappen": 0}
           for k in range(len(soll_sources))]
    script = (_SOLLIST_HARNESS + (_FRONT / "goal-analysis-integrity.js").read_text(encoding="utf-8")
              + "\nrenderGoalAchievementSollIst(" + json.dumps({"goal_analysis": soll, "current_goal_analysis": ist})
              + ");console.log(JSON.stringify(DOM['aa-goal-sollist'].innerHTML));")
    done = subprocess.run(["node", "-e", script], capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert done.returncode == 0, done.stderr[-2000:]
    return json.loads(done.stdout.strip().splitlines()[-1])


@pytest.mark.parametrize("sources, soll_definition", [
    (["optimizer"], "GOAL_SHORTFALL_DEFINITION_OPTIMIZER"),
    (["simulation"], "GOAL_SHORTFALL_DEFINITION_SIMULATION"),
    (["optimizer", "simulation"], "GOAL_SHORTFALL_DEFINITION_MIXED"),
])
def test_app_sollist_has_separate_defined_shortfall_columns(sources, soll_definition):
    """H-358 F6: SOLL und IST je eigene Spalte mit eigener Definition aus dem
    Textvertrag; 0 in beiden Spalten gleich dargestellt."""
    import html as _html

    out = _html.unescape(_render_sollist(sources))
    assert "Fehlbetrag (P25) SOLL" in out and "Fehlbetrag (P25) IST" in out and " S/I</th>" not in out.split(
        "Erreichungsgrad (Median) S/I")[1]
    assert "Fehlbetrag (P25) SOLL: " + getattr(G, soll_definition) in out
    assert "Fehlbetrag (P25) IST: " + G.GOAL_SHORTFALL_DEFINITION_SIMULATION in out
    soll_cells = out.count('data-shortfall="soll" style="text-align:right;padding:6px 8px;color:var(--n6)">CHF 0<')
    ist_cells = out.count('data-shortfall="ist" style="text-align:right;padding:6px 8px;color:var(--n6)">CHF 0<')
    assert soll_cells == ist_cells == len(sources)


# ── H-358 F2: genau eine Fehlbetrag-Definition je Kunden-PDF ──────────────


@pytest.mark.parametrize("sources, definition", [
    (["optimizer", "optimizer"], "GOAL_SHORTFALL_DEFINITION_OPTIMIZER"),
    (["optimizer", "simulation"], "GOAL_SHORTFALL_DEFINITION_MIXED"),
    (["simulation"], "GOAL_SHORTFALL_DEFINITION_SIMULATION"),
])
def test_rendered_strategy_pdf_defines_the_shortfall_once_from_the_contract(sources, definition):
    from datetime import date
    from io import BytesIO

    from pypdf import PdfReader
    from reportlab.lib.pagesizes import A4
    from reportlab.platypus import SimpleDocTemplate

    from services.pdf.base import AnlagestrategieData, PDFContext
    from services.pdf.documents import anlagestrategie as doc

    ctx = PDFContext(mandate_name="Hans Muster", advisor_name="Anna Berater", advisor_org="Muster Partner AG",
                     report_date=date(2026, 12, 20), audit_hash="abc123def456789012345678", locale="de-CH")
    rows = [{"rank": k + 1, "label": f"Ziel {k + 1}", "goal_shortfall": _entry(src, 100 * k)}
            for k, src in enumerate(sources)]
    data = AnlagestrategieData(
        target_allocation_bps={"equities": 6000, "bonds": 3000, "real_estate": 500, "alternatives": 0,
                               "liquidity": 500},
        cma_expected_return_bps=485, cma_expected_vol_bps=1120, horizon_years=10,
        risk_profile_label="Wachstumsorientiert", risk_score_x10=75, mandate_number="M-100001",
        advisory_wealth_rappen=1_000_000_00, goal_shortfall=rows,
    )
    buffer = BytesIO()
    SimpleDocTemplate(buffer, pagesize=A4).build(doc.build_anlagestrategie_flowables(ctx, data))
    pages = [" ".join((p.extract_text() or "").split()) for p in PdfReader(BytesIO(buffer.getvalue())).pages]
    text = " ".join(pages)
    sentence = getattr(G, definition)
    assert text.count(G.GOAL_SHORTFALL_LABEL + ":") == 2  # Note der Zieltabelle + genau ein Glossareintrag
    assert text.count("Erläuterungen zu den Kennzahlen") == 1
    assert text.count("Der Fehlbetrag ist") == text.count(sentence) == 2  # beide Stellen derselbe Satz
    assert text.count(sentence + " " + G.GOAL_SHORTFALL_NOMINAL_TEXT) == 1
    # H-358 N7: der Halbsatz steht wieder in der EINEN Definition (Textvertrag), nicht als Literal.
    assert text.count("Er ist eine Orientierungsgrösse und keine Garantie.") == 1
    assert "Er ist eine Orientierungsgrösse und keine Garantie." in G.GOAL_SHORTFALL_NOMINAL_TEXT
    # Einordnung/Dokumentation schliessen das Glossar an, keine Seite nur fuer sie.
    glossary_page = next(i for i, p in enumerate(pages) if "Erläuterungen zu den Kennzahlen" in p)
    tail = next(i for i, p in enumerate(pages) if "Dokumentation:" in p)
    assert tail in (glossary_page, glossary_page + 1)
    if tail == glossary_page + 1:
        assert "Produkte zur Umsetzung".upper() in pages[tail].upper()
