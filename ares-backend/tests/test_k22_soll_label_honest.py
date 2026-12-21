"""K-22 (H-282 P2): «Verbesserte Situation (SOLL)» stand auch dann im Chart,
wenn die Soll-Linie unter der heutigen lag. Jetzt nur, wenn SOLL am Ende ueber
IST liegt; sonst neutral «Situation mit SOLL-Strategie»."""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

FRONT = Path(__file__).resolve().parents[2] / "ares-desktop" / "frontend"


def _label(improved, ist):
    if shutil.which("node") is None:
        pytest.skip("node nicht verfuegbar")
    src = (FRONT / "ist-projection-gate.js").read_text(encoding="utf-8")
    fn = src[re.search(r"^function istSollSeriesLabel\(", src, re.M).start():]
    script = fn + "\nprocess.stdout.write(JSON.stringify(istSollSeriesLabel(" + json.dumps(improved) + "," + json.dumps(ist) + ")));"
    proc = subprocess.run(["node", "-e", script], capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


def test_label_says_improved_only_when_soll_ends_above_ist():
    assert _label([100, 120, 150], [100, 110, 130]) == "Verbesserte Situation (SOLL)"
    assert _label([100, 95, 90], [100, 110, 130]) == "Situation mit SOLL-Strategie"
    assert _label([100, 130, None], [100, 110, 130]) == "Situation mit SOLL-Strategie"  # gleich hoch
    assert _label([], [100]) == "Situation mit SOLL-Strategie"


def test_chart_uses_the_conditional_label():
    src = (FRONT / "ist-projection-gate.js").read_text(encoding="utf-8")
    assert "label:'Verbesserte Situation (SOLL)'" not in src
    assert "label:istSollSeriesLabel(improved,totalSeries)" in src
