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


def test_leaf_copies_equal_customer_terms():
    assert G.GOAL_SHORTFALL_PERCENTILE_TEXT == T.GOAL_SHORTFALL_PERCENTILE_TEXT
    assert G.GOAL_SHORTFALL_WEIGHTED_TEXT == T.GOAL_SHORTFALL_WEIGHTED_TEXT
    assert T.GOAL_SHORTFALL_PERCENTILE_TEXT in T.GOAL_SHORTFALL_GLOSSARY_TEXT


@pytest.mark.parametrize("entries, weighted, percentile", [
    ([_entry("optimizer")], True, False),
    ([_entry("optimizer", 100), _entry("optimizer", 100)], True, False),  # Bindung
    ([_entry("simulation", 12_345)], False, True),
    ([_entry("optimizer"), _entry("simulation", 5)], True, True),
    ([_entry(None, None, evaluation_status="not_evaluated")], False, True),
])
def test_shortfall_note_speaks_of_scenario_weight_never_of_paths(entries, weighted, percentile):
    note = G.goal_shortfall_note(entries)
    flat = " ".join(note.split())
    assert "% der simulierten Verläufe" not in flat and "der Verläufe" not in flat, flat
    assert ("mindestens 75 % des Szenariogewichts" in flat) == weighted, flat
    assert ("25-%-Wert (25. Perzentil, eine Schwelle) der simulierten Werte" in flat) == percentile, flat
    assert "(vor Rundung)" in flat if weighted else True


def test_rendered_pdf_note_and_glossary_use_the_contract():
    from services.pdf.components import static_texts as st
    from services.pdf.components.ziele_table import make_goal_shortfall_section

    rows = [{"rank": 1, "label": "Haus", "goal_shortfall": _entry("optimizer", 0)},
            {"rank": 2, "label": "Reise", "goal_shortfall": _entry("optimizer", 0)}]
    texts = [" ".join(f.getPlainText().split()) for f in make_goal_shortfall_section(rows) if hasattr(f, "getPlainText")]
    note = next(t for t in texts if t.startswith(G.GOAL_SHORTFALL_LABEL))
    assert " ".join(T.GOAL_SHORTFALL_WEIGHTED_TEXT.split()) in note
    assert "Verläufe mindestens" not in note
    glossary = dict(st.kennzahlen_definitions(None))
    assert glossary[G.GOAL_SHORTFALL_LABEL] == T.GOAL_SHORTFALL_GLOSSARY_TEXT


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
