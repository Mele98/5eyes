"""[INT] Integration 3d (#1159 x #1162): ganze Prozent nur in der Anzeige.

#1162 (H-311 WM-19) zeigt die Erfolgswahrscheinlichkeit in ganzen Prozent;
#1159 (H-310c) koppelt Fehlbetrag P25 und Erfolg >= 75 % an dieselben Pfade.
Grenzfall 74.6 % / 75.4 %: beide werden «75 %» angezeigt, Status und
Fehlbetrag rechnen aber mit dem ungerundeten Wert -- 74.6 % hat einen
Fehlbetrag > 0, 75.4 % keinen. Die Rundung darf die #1159-Invariante nicht
beruehren (weder ueber den Status noch ueber den Fehlbetrag).
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.presentation_rounding import format_bps_as_pct  # noqa: E402
from services.optimizer.goal_attribution import publish_goal_achievability  # noqa: E402
from services.optimizer.goal_liabilities import GoalLiability  # noqa: E402
from services.pdf.components.goal_achievability import _prob_cell  # noqa: E402


def _row(successes: int, n_paths: int = 1_000) -> dict:
    target = 100_000.0
    column = np.array(
        [target + 1] * successes
        + [target - 10.0 * (i + 1) for i in range(n_paths - successes)]
    )
    paths = np.column_stack([np.zeros(n_paths), column])
    goal = GoalLiability(
        goal_id="g", label="g", goal_type="x", target_kind="wealth_at_t",
        target_amount_rappen=int(target), target_year_index=1,
        liability_path_rappen=[], rank=1,
    )
    return publish_goal_achievability(paths, [goal], 1)[0]


@pytest.mark.parametrize("successes,below", [(746, True), (754, False)])
def test_whole_percent_display_status_and_shortfall_on_unrounded_value(successes, below):
    row = _row(successes)
    p = row["probability"]
    assert p == successes / 1_000
    # Anzeige: beide Kanaele ganze Prozent, beide Faelle «75 %»
    assert _prob_cell(p) == "75 %", _prob_cell(p)
    assert format_bps_as_pct(round(p * 10_000), decimals=0) == "75 %"
    # #1159-Invariante auf dem ungerundeten Wert
    shortfall = row["shortfall_p25_rappen"]
    assert isinstance(shortfall, int) and shortfall >= 0
    assert (shortfall > 0) is below, (p, shortfall)
    assert (p >= 0.75) == (shortfall == 0)
    # Status aus dem ungerundeten Wert: beide Faelle liegen im Band «knapp»;
    # die Anzeige «75 %» aendert ihn nicht, der Fehlbetrag trennt die Faelle.
    assert row["status"] == "knapp", row["status"]
