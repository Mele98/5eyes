"""H-365 (Pruefer A1189c): EINE Regel fuer jede Wahrscheinlichkeits- und Anteilsanzeige.

Regel (einstufig, aus dem exakten Wert): exakt 0 -> «0 %», exakt 1 -> «100 %»,
99.5 % <= v < 100 % -> «> 99 %», 0 < v <= 0.5 % -> «< 1 %», sonst ganze Prozent
kaufmaennisch (half-up). Transport sind bps (``probability_bps`` /
``share_probability_bps``); eine Halbstelle x50 entsteht nur aus exakt x.50 %
(N-c4), damit die zweistufige Anzeige gleich der einstufigen Regel ist.

Abgedeckt (Befund -> Test):
* A1  Zielliste/Review-Text bei p = 0.9975 bzw. 0.004 = Tabelle = Bericht.
* A2  Verzehr-Kachel: 1 bis 4 von 1'000 -> «< 1 %», nur 0 -> «0 %».
* N-c1 gewichteter Kopf (Bericht + Cockpit) exakt, mit Clamp.
* N-c2 Downside/Verlust-Wkt. aus Zaehler/Nenner.
* N-c3 Konfliktmeldung = Tabelle, «72 %».
* N-c4 15/1001 = 1.4985 % -> «1 %».
* N-c5 Scope-Pfad mit x.5 bps (n = 800, 2400).
* N-c7 Ursachenanteile ergeben sichtbar 100 %.
Orakel: ``fractions.Fraction`` (unabhaengig von der Produktfunktion).
"""
from __future__ import annotations

import json
import random
import re
import shutil
import subprocess
from fractions import Fraction
from pathlib import Path

import pytest

from core.presentation_rounding import (
    exact_ratio, format_bps_as_probability, probability_bps, share_probability_bps, share_whole_pct,
)

ROOT = Path(__file__).resolve().parents[2]
_FRONT = ROOT / "ares-desktop" / "frontend"
CLASSIC = _FRONT / "presentation-rounding.js"
REACT = _FRONT / "reporting" / "src" / "lib" / "presentationRounding.ts"


# ── Orakel (Fraction, ohne Produktfunktion) ──────────────────────────────


def _oracle_text(exact: Fraction) -> str:
    """Einstufige Regel auf dem exakten Anteil 0..1."""
    pct = exact * 100
    if exact == 0:
        return "0 %"
    if exact == 1:
        return "100 %"
    if Fraction(995, 10) <= pct < 100:
        return "> 99 %"
    if 0 < pct <= Fraction(1, 2):
        return "< 1 %"
    return f"{int(pct + Fraction(1, 2))} %"


def _exact_of_float(value: float) -> Fraction:
    return Fraction(repr(value))  # Dezimalform (repr), wie die Anzeige sie liest


def _screen(text: str) -> str:
    return " ".join(str(text).replace("\u202f", " ").replace("\u00a0", " ").split())


def _cases() -> list[tuple[object, Fraction]]:
    """(Eingabe, exakter Wert): Gleitkommawerte und Anteile k/n mit Grenzen."""
    rng = random.Random(365)
    out: list[tuple[object, Fraction]] = []
    floats = [0.0, 1.0, 0.9975, 0.995, 0.99496, 0.99504, 0.004, 0.005, 0.00502, 0.00498, 0.745, 0.74496,
              0.74504, 0.725, 0.285, 0.99996, 0.00004, 0.4908, 0.014985, 0.49495, 1 - 2 ** -53]
    floats += [round(rng.randint(0, 999999) / 1e6, 6) for _ in range(1500)]
    floats += [(rng.randint(0, 19999) * 5 + rng.choice((-1, 0, 1))) / 1e6 for _ in range(1500)]  # um x.5 bp
    out += [(f, _exact_of_float(f)) for f in floats if 0 <= f <= 1]
    pairs = [(15, 1001), (4949, 10000), (1, 1000), (4, 1000), (996, 1000), (999, 1000), (1, 800), (3, 2400),
             (5, 1000), (6, 1001), (995, 1000), (9949, 10000), (52, 160), (745, 1000), (749, 1000)]
    pairs += [(rng.randint(0, n), n) for n in (rng.randint(1, 99999) for _ in range(2500))]
    out += [((k, n), Fraction(k, n)) for k, n in pairs]
    return out


def _py_bps(value) -> int:
    return share_probability_bps(*value) if isinstance(value, tuple) else probability_bps(value)


def test_oracle_self_check_by_hand():
    """Orakel zuerst von Hand: 15/1001 = 1.4985 % -> 1 %, 0.9975 -> > 99 %, 1/1000 -> < 1 %."""
    assert _oracle_text(Fraction(15, 1001)) == "1 %"
    assert _oracle_text(Fraction(9975, 10000)) == "> 99 %"
    assert _oracle_text(Fraction(1, 1000)) == "< 1 %"
    assert _oracle_text(Fraction(5, 1000)) == "< 1 %"  # genau 0.5 %
    assert _oracle_text(Fraction(6, 1001)) == "1 %"  # 0.5994 %
    assert _oracle_text(Fraction(725, 1000)) == "73 %"
    assert _oracle_text(Fraction(52, 160)) == "33 %"  # 32.5 %, half-up
    assert _oracle_text(Fraction(0)) == "0 %" and _oracle_text(Fraction(1)) == "100 %"


def test_python_display_equals_single_stage_oracle_and_bps_stay_within_one_bp():
    """N-c4: zweistufig (bps -> %) = einstufig (exakt -> %); bps < 1 bp vom exakten Wert."""
    bad = []
    for value, exact in _cases():
        bps = _py_bps(value)
        if format_bps_as_probability(bps) != _oracle_text(exact):
            bad.append((value, bps, format_bps_as_probability(bps), _oracle_text(exact)))
        assert abs(Fraction(bps) - exact * 10000) < 1, (value, bps)
        if bps % 100 == 50:  # Halbstelle nie aus einem kleineren Wert, an 0.5 % nur exakt
            assert exact * 10000 >= bps and (bps != 50 or exact * 10000 == 50), (value, bps)
    assert bad == [], bad[:10]
    assert share_probability_bps(15, 1001) == 149 and format_bps_as_probability(149) == "1 %"
    assert probability_bps(0.74496) == 7449 and probability_bps(0.745) == 7450
    assert probability_bps(0.00502) == 51 and format_bps_as_probability(51) == "1 %"


def _node_or_skip():
    if shutil.which("node") is None:
        pytest.skip("node fehlt")


def test_classic_js_and_react_ts_give_the_same_bps_and_text(tmp_path):
    """Py = Classic-JS = React-TS fuer dieselben Faelle (Halbstelle, Clamp, k/n)."""
    _node_or_skip()
    cases = _cases()
    payload = [["share", list(v)] if isinstance(v, tuple) else ["p", repr(v)] for v, _ in cases]
    expected = [[_py_bps(v), format_bps_as_probability(_py_bps(v))] for v, _ in cases]
    data = tmp_path / "cases.json"
    data.write_text(json.dumps(payload), encoding="utf-8")
    classic = tmp_path / "c.js"
    classic.write_text(
        "const R=require(" + json.dumps(str(CLASSIC)) + ");const C=JSON.parse(require('fs').readFileSync(process.argv[2],'utf8'));"
        "process.stdout.write(JSON.stringify(C.map(c=>{const b=c[0]==='share'?R.shareProbabilityBps(c[1][0],c[1][1]):"
        "R.probabilityBps(c[1]);return [b,R.formatBpsAsProbability(b)];})));", encoding="utf-8")
    out = subprocess.run(["node", str(classic), str(data)], capture_output=True, text=True, encoding="utf-8", timeout=240)
    assert out.returncode == 0, out.stderr[-2000:]
    assert [[b, _screen(t)] for b, t in json.loads(out.stdout)] == expected
    react = tmp_path / "r.mts"
    react.write_text(
        "import * as R from " + json.dumps(REACT.as_uri()) + ";import {formatBpsAsProbability as F} from "
        + json.dumps((_FRONT / "reporting" / "src" / "lib" / "format.ts").as_uri()) + ";"
        "import {readFileSync} from 'node:fs';const C=JSON.parse(readFileSync(process.argv[2],'utf8'));"
        "process.stdout.write(JSON.stringify(C.map((c: any)=>{const b=c[0]==='share'?R.shareProbabilityBps(c[1][0],c[1][1]):"
        "R.probabilityBps(c[1]);return [b,F(b)];})));", encoding="utf-8")
    out = subprocess.run(["node", "--experimental-strip-types", "--no-warnings", str(react), str(data)],
                         capture_output=True, text=True, encoding="utf-8", timeout=240)
    if out.returncode != 0 and ("strip-types" in out.stderr or "ERR_" in out.stderr and "format.ts" in out.stderr):
        pytest.skip("Node ohne Type-Stripping/ESM-Aufloesung fuer format.ts")
    assert out.returncode == 0, out.stderr[-2000:]
    got = json.loads(out.stdout)
    assert [g[0] for g in got] == [e[0] for e in expected]
    assert [_screen(g[1]) for g in got] == [e[1] for e in expected]


# ── A1: Zielliste / Review-Text = Tabelle = Bericht ──────────────────────


def _bundle() -> str:
    """Monolith samt Teilen und das Modul mit den Anzeige-Helfern (goal-analysis-integrity.js)."""
    from tests.monolith_source import read_monolith_bundle

    return read_monolith_bundle() + "\n" + (_FRONT / "goal-analysis-integrity.js").read_text(encoding="utf-8")


def _fn(src: str, name: str) -> str:
    from test_monolith_fan_annotations_contract import _extract_function

    return _extract_function(src, name)


_GOAL_FUNCS = ("goalSuccessPct", "goalSuccessBps", "fmtGoalSuccess", "fmtProbBps", "fmtProbPct", "fmtProb",
               "fmtMcProb", "goalSuccessIsEstimate")


def _run_goal_list(rows: list[dict]) -> str:
    """renderGoalList (goal-review-runtime.js) mit der echten Anzeige-Kette; alles
    Uebrige (DOM, Texte) als neutraler Stub ueber ``with(Proxy)``."""
    _node_or_skip()
    src = _bundle()
    defs = "\n".join(_fn(src, n) for n in _GOAL_FUNCS + ("renderGoalList",))
    real = list(_GOAL_FUNCS) + ["renderGoalList", "AresRounding", "escapeHtml", "document", "ROWS", "ITEMS"]
    script = (
        "var AresRounding=require(" + json.dumps(str(CLASSIC)) + ");"
        "var ROWS=" + json.dumps({r["goal_id"]: r for r in rows}) + ";"
        "var ZL={innerHTML:'',querySelectorAll:function(){return [];}};"
        "var document={getElementById:function(id){return id==='zl'?ZL:null;}};"
        "function escapeHtml(v){return String(v==null?'':v).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;');}"
        "var REAL=" + json.dumps(real) + ";"
        "var stub=function(){return '';};"
        "var STUBS={goalSuccessFromCurrentAllocation:function(id){return ROWS[id]||null;},"
        "goalStatusView:function(){return {bar:'',tag:'',label:'',tone:'',key:''};},"
        "GOAL_SUCCESS_PROBABILITY_TOOLTIP:'t',GOAL_SUCCESS_ESTIMATE_HINT:'h'};"
        "var S=new Proxy({}, {has:function(t,k){return typeof k==='string'&&REAL.indexOf(k)<0&&!(k in globalThis);},"
        "get:function(t,k){return k in STUBS?STUBS[k]:stub;}});"
        "var ITEMS=" + json.dumps([{"id": r["goal_id"], "label": r["label"], "hardness": "Primär", "is_included": 1}
                                   for r in rows]) + ";"
        "var run=new Function('S','ITEMS'," + json.dumps("with(S){" + defs + "\nrenderGoalList(ITEMS,false);}") + ");"
        "run(S,ITEMS);"
        "process.stdout.write(JSON.stringify(ZL.innerHTML));"
    )
    done = subprocess.run(["node", "-e", script], capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert done.returncode == 0, done.stderr[-3000:]
    return json.loads(done.stdout)


def _ga_rows():
    return [
        {"goal_id": "reserve", "label": "Reserve", "success_probability_source": "optimizer",
         "success_probability": 0.9975, "success_probability_pct": 100},
        {"goal_id": "chalet", "label": "Chalet", "success_probability_source": "optimizer",
         "success_probability": 0.004, "success_probability_pct": 0},
        {"goal_id": "studium", "label": "Studium", "success_probability_source": "simulation",
         "success_probability": 0.4908, "success_probability_pct": 49, "path_success_rate_bps": 4908},
    ]


def test_app_goal_list_shows_the_same_text_as_the_soll_ist_table():
    """A1: Zielliste «> 99 %» / «< 1 %» wie die SOLL/IST-Tabelle (vorher «100 %» / «0 %»)."""
    from test_w4g4_goal_probability_boundary import _app_cells

    rows = _ga_rows()
    html = _screen(_run_goal_list(rows))
    import html as _html

    gp = [_screen(_html.unescape(t)) for t in re.findall(r'<div class="gp"[^>]*>([^<]*)</div>', html)]
    table = [_screen(soll) for soll, _ist in _app_cells(rows, [{"goal_id": r["goal_id"]} for r in rows])]
    assert gp == ["> 99 %", "< 1 %", "49 %"], gp
    assert gp == table, (gp, table)
    assert gp == [_oracle_text(Fraction(9975, 10000)), _oracle_text(Fraction(4, 1000)), _oracle_text(Fraction(4908, 10000))]


def test_review_attention_text_uses_the_same_rule():
    """A1: review_engine «Chalet: < 1 %» statt «Chalet: 0%» neben «< 1 %» im Bericht."""
    from services.review_engine import _goal_attention_value

    goal = {"label": "Chalet", "status": "nicht_erreichbar", "success_probability": 0.004, "success_probability_pct": 0}
    assert _goal_attention_value(goal) == "Chalet: < 1 %"
    goal = {"label": "Haus", "status": "nicht_erreichbar", "success_probability": 0.725, "success_probability_pct": 73}
    assert _goal_attention_value(goal) == "Haus: 73 %"
    legacy = {"label": "Alt", "status": "nicht_erreichbar", "success_probability_pct": 41}
    assert _goal_attention_value(legacy) == "Alt: 41 %"


def test_goal_list_and_primary_goal_sentence_do_not_format_the_integer():
    """A1: die Ganzzahl bleibt Balken/Ampel; jede sichtbare Zahl laeuft ueber fmtGoalSuccess."""
    src = (_FRONT / "goal-review-runtime.js").read_text(encoding="utf-8")
    body = _fn(src, "renderGoalList")
    assert "fmtGoalSuccess(successRow)" in body and "fmtProbPct(pct)" not in body
    assert "fmtGoalSuccess(primaryGoal)" in _fn(src, "renderActionCards")


# ── A2 / N-c2: Verzehr, Downside, Verlust ────────────────────────────────


@pytest.mark.parametrize("depleted,expected_bps,expected_pct,text", [
    (0, 0, 0, "0 %"), (1, 10, 1, "< 1 %"), (4, 40, 1, "< 1 %"), (5, 50, 1, "< 1 %"), (6, 60, 1, "1 %"),
    (996, 9960, 99, "> 99 %"), (999, 9990, 99, "> 99 %"), (1000, 10000, 100, "100 %"),
])
def test_depletion_share_at_0_1_n_minus_1_and_n(depleted, expected_bps, expected_pct, text):
    from services.portfolio_engine_mc_simulation import _depletion_probability_bps, _sequence_of_returns_depletion

    offsets = [3] * depleted + [None] * (1000 - depleted)
    random.Random(depleted).shuffle(offsets)
    assert _depletion_probability_bps(offsets) == expected_bps
    assert _sequence_of_returns_depletion(offsets, 2027)[0] == expected_pct == share_whole_pct(depleted, 1000)
    assert format_bps_as_probability(expected_bps) == text == _oracle_text(Fraction(depleted, 1000))


def _run_depletion_tile(mc: dict) -> dict:
    _node_or_skip()
    src = (_FRONT / "ares-main-12.js").read_text(encoding="utf-8")
    m = re.search(r"var _fmtDepletion=function\(pct,year,bps\)\{.*?\n  \};", src, re.DOTALL)
    assert m, "_fmtDepletion fehlt"
    bundle = _bundle()
    script = (
        "var AresRounding=require(" + json.dumps(str(CLASSIC)) + ");" + _fn(bundle, "fmtProbPct") + _fn(bundle, "fmtProbBps")
        + "var mc=" + json.dumps(mc) + ";" + m.group(0)
        + "process.stdout.write(JSON.stringify({t:_fmtDepletion(mc.target_depletion_probability_pct,mc.target_depletion_median_year,"
        "mc.target_depletion_probability_bps),c:_fmtDepletion(mc.current_depletion_probability_pct,null,mc.current_depletion_probability_bps)}));"
    )
    done = subprocess.run(["node", "-e", script], capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert done.returncode == 0, done.stderr[-2000:]
    return {k: _screen(v) for k, v in json.loads(done.stdout).items()}


def test_app_depletion_tile_shows_less_than_one_percent_for_one_of_1000():
    """A2: 1 von 1'000 -> «< 1 %» (vorher «0 %»), 999 -> «> 99 %», 0 -> «0 %», fehlend -> n/a."""
    mc = {"start_year": 2027, "target_depletion_probability_pct": share_whole_pct(1, 1000),
          "target_depletion_probability_bps": share_probability_bps(1, 1000), "target_depletion_median_year": 2051,
          "current_depletion_probability_pct": share_whole_pct(999, 1000),
          "current_depletion_probability_bps": share_probability_bps(999, 1000)}
    assert _run_depletion_tile(mc) == {"t": "< 1 % (bis Ende 2050)", "c": "> 99 %"}
    mc0 = {"start_year": 2027, "target_depletion_probability_pct": 0, "target_depletion_probability_bps": 0,
           "target_depletion_median_year": None, "current_depletion_probability_pct": None}
    assert _run_depletion_tile(mc0) == {"t": "0 %", "c": "n/a"}
    legacy = {"start_year": 2027, "target_depletion_probability_pct": 7, "target_depletion_median_year": None,
              "current_depletion_probability_pct": 0}
    assert _run_depletion_tile(legacy) == {"t": "7 %", "c": "0 %"}


def test_monte_carlo_payload_carries_display_bps_for_depletion_downside_and_loss():
    """A2/N-c2: dieselben Pfade -> bps; *_pct bleibt half-up (nicht Banker's) mit Clamp."""
    from schemas.allocation import MonteCarloResponse

    fields = MonteCarloResponse.model_fields
    for key in ("target_depletion_probability_bps", "current_depletion_probability_bps", "target_downside_probability_bps",
                "target_loss_probability_1y_bps", "current_loss_probability_1y_bps"):
        assert key in fields, key
    src = (ROOT / "ares-backend" / "services" / "portfolio_engine_mc_simulation.py").read_text(encoding="utf-8")
    assert "int(round(sum(1 for value in target_terminal_values" not in src
    assert "int(round(sum(1 for value in target_year_one_returns" not in src
    assert '"target_downside_probability_bps": share_probability_bps(*downside_paths)' in src
    assert share_whole_pct(52, 160) == 33 and round(52 / 160 * 100) == 32  # Banker's gab 32


def test_app_mc_probability_reads_bps_and_falls_back_to_the_integer():
    _node_or_skip()
    bundle = _bundle()
    mc = {"target_downside_probability_bps": 3250, "target_downside_probability_pct": 33,
          "target_loss_probability_1y_bps": 10, "target_loss_probability_1y_pct": 1,
          "current_loss_probability_1y_pct": 12}
    script = ("var AresRounding=require(" + json.dumps(str(CLASSIC)) + ");" + _fn(bundle, "fmtProbPct")
              + _fn(bundle, "fmtProbBps") + _fn(bundle, "fmtMcProb") + "var mc=" + json.dumps(mc) + ";"
              "process.stdout.write(JSON.stringify([fmtMcProb(mc,'target_downside_probability'),"
              "fmtMcProb(mc,'target_loss_probability_1y'),fmtMcProb(mc,'current_loss_probability_1y'),"
              "fmtMcProb(mc,'current_depletion_probability'),fmtMcProb(null,'x')]));")
    done = subprocess.run(["node", "-e", script], capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert done.returncode == 0, done.stderr[-2000:]
    assert [_screen(t) for t in json.loads(done.stdout)] == ["33 %", "< 1 %", "12 %", "n/a", "n/a"]


def test_longevity_sentence_uses_the_same_rule():
    from core.customer_terms import longevity_probability_text

    for k, n in ((0, 1000), (1, 1000), (5, 1000), (6, 1001), (15, 1001), (995, 1000), (999, 1000), (1000, 1000)):
        assert longevity_probability_text(share_whole_pct(k, n), k, n) == _oracle_text(Fraction(k, n)), (k, n)


# ── N-c1: gewichteter Kopf (Bericht, Cockpit) ────────────────────────────


def _weighted_oracle(pairs) -> Fraction:
    num = sum(min(Fraction(1), max(Fraction(0), Fraction(repr(float(p))))) * Fraction(repr(float(w))) for p, w in pairs)
    return num / sum(Fraction(repr(float(w))) for _, w in pairs)


def _weighted_cases():
    rng = random.Random(3651)
    cases = [[(0.99996, 1.0)], [(0.00004, 1.0)], [(0.9975, 5000), (0.9975, 3000)],
             [(1.0, 5000), (0.9995, 3000), (0.0815, 1500), (0.6725, 500)], [(0.745, 1), (0.745, 1)],
             [(0.72495, 3), (0.72505, 3)], [(0.725, 1.0)]]
    for _ in range(400):
        cases.append([(round(rng.random(), rng.choice((2, 4, 5, 6))), float(rng.choice((1, 500, 1500, 2500, 3333))))
                      for _ in range(rng.randint(1, 5))])
    return cases


def test_weighted_success_is_exact_and_clamped_in_python():
    from services.goal_success_status import weighted_success_probability_bps

    for pairs in _weighted_cases():
        bps = weighted_success_probability_bps(pairs)
        assert format_bps_as_probability(bps) == _oracle_text(_weighted_oracle(pairs)), pairs
    assert weighted_success_probability_bps([(0.99996, 1.0)]) == 9999  # vorher 10000 -> Kopf «100 %»
    assert weighted_success_probability_bps([(0.00004, 1.0)]) == 1
    assert weighted_success_probability_bps([(1.0, 5000), (0.9995, 3000), (0.0815, 1500), (0.6725, 500)]) == 8457
    assert weighted_success_probability_bps([]) is None


def test_cockpit_tile_mirrors_the_python_weighted_value(tmp_path):
    """N-c1: JS goalSuccessSummary = Python (exakter Bruch), Kachel-Text = Regel."""
    from services.goal_success_status import weighted_success_probability_bps

    _node_or_skip()
    bundle = _bundle()
    cases = _weighted_cases()
    items = [[{"success_probability": p, "success_probability_pct": 50, "success_weight_bps": w,
               "success_probability_source": "optimizer"} for p, w in pairs] for pairs in cases]
    script = ("var AresRounding=require(" + json.dumps(str(CLASSIC)) + ");"
              + "".join(_fn(bundle, n) for n in ("fmtProbPct", "fmtProbBps", "goalSuccessPct", "goalSuccessIsEstimate",
                                                   "goalWeightedSuccessBps", "goalSuccessSummary", "goalSuccessTileText"))
              + "function goalStatusView(){return {key:'erreichbar'};}var GOAL_SUCCESS_ESTIMATE_HINT='h';"
              "var C=" + json.dumps(items) + ";process.stdout.write(JSON.stringify(C.map(function(c){"
              "var s=goalSuccessSummary(c);return [s.weightedBps,goalSuccessTileText(s)];})));")
    js = tmp_path / "tile.js"
    js.write_text(script, encoding="utf-8")
    done = subprocess.run(["node", str(js)], capture_output=True, text=True, encoding="utf-8", timeout=120)
    assert done.returncode == 0, done.stderr[-2000:]
    got = json.loads(done.stdout)
    for pairs, (bps, text) in zip(cases, got):
        assert bps == weighted_success_probability_bps(pairs), pairs  # Py = JS
        assert _screen(text) == _oracle_text(_weighted_oracle(pairs)), pairs


# ── N-c3: Konfliktmeldung = Tabelle ──────────────────────────────────────


def test_allocation_message_probability_text_equals_the_table():
    from services.allocation_messages import _prob_pct

    for p in (0.725, 0.004, 0.9975, 0.0, 1.0, 0.64999, 0.745):
        assert _prob_pct({"probability": p}) == format_bps_as_probability(probability_bps(p)) == _oracle_text(_exact_of_float(p))
    assert _prob_pct({"probability": 0.725}) == "73 %"  # Banker's gab «ca. 72%»
    assert _prob_pct({"probability": None}) == "0 %"


def test_allocation_message_templates_have_no_bare_percent_after_the_placeholder():
    from services.allocation_messages import MESSAGE_TEMPLATES

    text = json.dumps(MESSAGE_TEMPLATES, ensure_ascii=False)
    assert "{prob}%" not in text and "ca. {prob}" not in text and "≈ {prob}" not in text


# ── N-c4 / N-c6: exakter Bruch, Feldwert ─────────────────────────────────


def test_exact_ratio_reads_the_decimal_form():
    assert exact_ratio(0.4908) == (4908, 10000)
    assert exact_ratio(3) == (3, 1) and exact_ratio(None) is None
    assert probability_bps(0.4908) == 4908 and format_bps_as_probability(4908) == "49 %"


# ── N-c5: Scope-Pfad mit x.5 bps ─────────────────────────────────────────


@pytest.mark.parametrize("reached,samples,expected", [(1, 800, 13), (3, 2400, 13), (799, 800, 9988), (7, 800, 88),
                                                       (1, 2400, 4), (2399, 2400, 9996)])
def test_scope_path_success_bps_half_up_at_x5(reached, samples, expected):
    """N-c5 (Mutant M5 ueberlebte): 1/800 = 12.5 bps -> 13 (Banker's/round gab 12)."""
    from services.portfolio_engine_mc_simulation import _goal_scope_success

    own = 100_000
    column = [0] * reached + [-own] * (samples - reached)
    random.Random(samples + reached).shuffle(column)
    plan_entry = {"scope": 0, "due_columns": (1,), "own_total_rappen": own, "own_by_column": {1: own},
                  "rank_by_column": {1: own}, "member_key": ("g",), "rank_members_by_column": {}}
    result = _goal_scope_success(plan_entry, [[[0] * samples, column]])
    q = Fraction(reached * 10000, samples)
    assert result["success_rate_bps"] == expected == int(q + Fraction(1, 2))
    assert format_bps_as_probability(result["success_rate_bps"]) == _oracle_text(Fraction(reached, samples))


# ── N-c7: Ursachenanteile ergeben sichtbar 100 % ─────────────────────────


@pytest.mark.parametrize("shares", [(3350, 6650), (3333, 3333, 3334), (30, 9970), (5, 9995), (4950, 5050), (10000,)])
def test_failure_cause_shares_add_up_to_100_visibly(shares):
    from services.goal_failure_causes import failure_cause_sentence, summarize_failure_causes

    kinds = ("zielschwelle", "liquiditaetsengpass", "renditeziel")
    dist = [{"kind": kinds[i], "share_bps": s, "plan_year": 3 if kinds[i] == "liquiditaetsengpass" else None}
            for i, s in enumerate(shares)]
    groups = summarize_failure_causes(dist)
    shown = [g["share_display_bps"] for g in groups]
    assert sum(shown) == 10000 and all(s % 100 == 0 for s in shown), shown
    assert all(s > 0 for s in shown)  # kein Anteil > 0 erscheint als «0 %»
    for g in groups:  # Largest Remainder: hoechstens 1 Prozentpunkt neben dem exakten Anteil
        assert abs(Fraction(g["share_display_bps"]) - g["share_bps"]) < 100
    sentence = failure_cause_sentence({"failure_cause_summary": groups},
                                      format_share=lambda bps: format_bps_as_probability(bps))
    assert sum(int(x) for x in re.findall(r"\((\d+) %\)", sentence)) == 100, sentence
    assert [g["share_bps"] for g in groups] == sorted(shares, reverse=True)  # Rohwert unveraendert


def test_reporting_failure_causes_show_the_apportioned_share():
    src = (_FRONT / "reporting" / "src" / "pages" / "Goals.tsx").read_text(encoding="utf-8")
    assert "formatBpsAsPct(c.share_display_bps ?? c.share_bps, { decimals: 0 })" in src
