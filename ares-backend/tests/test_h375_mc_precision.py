"""H-375 F1 (mcq): Anzeige an die Praezision der Simulation gebunden.

Vertrag ``core/mc_precision.py`` (Policy ``ares-mc-precision/1``), gleich in
App (``presentation-rounding.js``: ``roundToStepMinor``/``mcDisplayView``/
``mcDepletionYear``), Bericht (``report_fan_from_artifact``) und
Anlagestrategie (``routers/pdf_reports``): Golden-Vektor
``core/mc_precision_golden.json`` fuer beide Sprachen.
"""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from core import mc_precision as mp
from core.depletion_display import depletion_note, fan_depletion_note

ROOT = Path(__file__).resolve().parents[2]
GOLDEN = Path(mp.__file__).with_name("mc_precision_golden.json")
JS = ROOT / "ares-desktop" / "frontend" / "presentation-rounding.js"


def _golden() -> dict:
    return json.loads(GOLDEN.read_text(encoding="utf-8"))


def test_round_to_step_golden_python():
    for value, step, expected in _golden()["round_to_step"]:
        assert mp.round_to_step(value, step) == expected, (value, step)


def test_display_step_is_at_least_two_standard_errors():
    assert mp.display_step_rappen(0) == 100_000
    for se in (1, 49_999, 50_000, 50_001, 333_333, 2_400_000, 2_600_000, 9_000_000):
        step = mp.display_step_rappen(se)
        assert step >= 2 * se
        smaller = [s for s in (1, 2, 5, 10, 20, 50, 100, 200, 500, 1000) if s * 100_000 < step]
        assert all(s * 100_000 < 2 * se for s in smaller)  # kleinste passende Stufe


def test_quantile_standard_error_matches_normal_theory():
    """Ordnungsstatistik-SE einer Standardnormalverteilung: SE(Median) =
    sqrt(pi/2)/sqrt(n) (Asymptotik) -- innerhalb von 10 %."""
    import numpy as np

    n = 20_000
    values = np.sort(np.random.default_rng(1).standard_normal(n))
    se = mp.quantile_standard_error(values, 0.5)
    assert abs(se / (1.2533141373155 / n ** 0.5) - 1) < 0.10


def test_wilson_and_depletion_ambiguity():
    n = 20_000
    # Vorspalte 49 %, Spalte 51 %: Intervall [50.3, 51.7] -> eindeutig.
    assert mp.depletion_ambiguous_column(2, [0, 9_800, 10_200], n) is None
    # Spalte 50.2 %: Intervall schliesst 50 % ein -> Nachbar danach.
    assert mp.depletion_ambiguous_column(2, [0, 9_000, 10_040, 12_000], n) == 3
    # Vorspalte 49.9 %: obere Grenze ueber 50 % -> Nachbar davor.
    assert mp.depletion_ambiguous_column(2, [0, 9_980, 10_400], n) == 1
    # Quantil P10 (Schwelle 10 %).
    assert mp.depletion_ambiguous_column(1, [0, 2_100], n, 0.10) is None
    assert mp.depletion_ambiguous_column(1, [0, 2_010, 2_500], n, 0.10) == 2


def test_probability_band_text_follows_paths():
    assert mp.probability_band_text(2_500) == "± 2.0"
    assert mp.probability_band_text(20_000) == "± 0.7"


def _payload(alt):
    return {
        "year_labels": [2027, 2028, 2029, 2030],
        "target_p50_series_rappen": [100_000_00, 40_123_45, -149_999, -3_000_000_00],
        "display_precision": {
            "policy": mp.MC_PRECISION_POLICY,
            "target_fan_steps_rappen": {"p50": [100_000, 500_000, 200_000, 5_000_000], "p10": [1, 1, 1, 1]},
            "target_depletion_columns": {"p50": {"column": 2, "alt": alt}},
        },
    }


def test_display_series_and_depletion_text_python():
    mc = _payload(3)
    assert mp.display_series(mc, "target_p50_series_rappen") == [100_000_00, 40_000_00, -200_000, -3_000_000_00]
    series = mp.display_series(mc, "target_p50_series_rappen")
    note = depletion_note(mc["year_labels"], series, precision=mc["display_precision"])
    assert note == "Vermögen aufgebraucht um 2028/2029"
    assert depletion_note(mc["year_labels"], series, precision=_payload(None)["display_precision"]) == (
        "Vermögen aufgebraucht bis Ende 2028"
    )
    # Altlauf ohne Block: unveraendert.
    legacy = {k: v for k, v in mc.items() if k != "display_precision"}
    assert mp.display_series(legacy, "target_p50_series_rappen") == legacy["target_p50_series_rappen"]
    assert depletion_note(mc["year_labels"], series) == "Vermögen aufgebraucht bis Ende 2028"
    fan = {"time_axis": ["2027", "2028", "2029", "2030"], "p50": series, "p25": series, "p10": series,
           "display_precision": mc["display_precision"]}
    assert fan_depletion_note(fan).startswith("Vermögen im Median aufgebraucht um 2028/2029")


@pytest.mark.skipif(shutil.which("node") is None, reason="node fehlt")
def test_app_uses_the_same_contract():
    golden = _golden()
    cases = {
        "round": golden["round_to_step"],
        "payload_alt": _payload(3),
        "payload_plain": _payload(None),
    }
    script = """
const R = require(process.argv[1]);
const cases = JSON.parse(process.argv[2]);
const out = {round: cases.round.map(([v, s]) => R.roundToStepMinor(v, s))};
for (const key of ['payload_alt', 'payload_plain']) {
  const mc = cases[key];
  const view = R.mcDisplayView(mc);
  const series = view.target_p50_series_rappen;
  out[key] = {series, year: R.mcDepletionYear(mc.year_labels, series),
              when: R.mcDepletionWhen(R.mcDepletionYear(mc.year_labels, series)),
              same: R.mcDisplayView(mc) === view, raw_untouched: mc.target_p50_series_rappen[1]};
}
console.log(JSON.stringify(out));
"""
    result = subprocess.run(["node", "-e", script, str(JS), json.dumps(cases)], capture_output=True, text=True,
                            check=True, encoding="utf-8")
    out = json.loads(result.stdout)
    assert out["round"] == [expected for _v, _s, expected in golden["round_to_step"]]
    py_series = mp.display_series(cases["payload_alt"], "target_p50_series_rappen")
    assert out["payload_alt"]["series"] == py_series
    assert out["payload_alt"]["year"] == "2028/2029" and out["payload_alt"]["when"] == "um 2028/2029"
    assert out["payload_plain"]["year"] == "2028" and out["payload_plain"]["when"] == "bis Ende 2028"
    assert out["payload_alt"]["same"] is True and out["payload_alt"]["raw_untouched"] == 40_123_45
