"""H-370 (mcdet): dieselben Eingaben liefern dieselben Monte-Carlo-Zahlen.

Befund (pkq2, Koordinator-Bild): der Fundament-Fall MX-FOUNDATION-01 zeigte ueber
getrennte Prozesslaeufe verschiedene Endwerte (P50 nach 20 Jahren CHF 781k bis
924k) und ein anderes Aufbrauchjahr (2051 statt 2052). Ursache: der Seed der
Allokations-Simulation (``_run_allocation_monte_carlo``) enthielt ``mandate_id``
und ``cma.id`` -- uuid4 der Datenbank, bei jeder Neuanlage anders. Derselbe
Kunde mit denselben Eingaben zog so nach jedem Neuladen des Demo-Falls, jeder
Neuerfassung oder jedem CMA-Reimport mit identischen Werten einen anderen
Wuerfel. Jetzt: Inhalts-Seed (``MC_SEED_SCHEME`` v2), nie Datenbank-IDs.

G1: am Basis-Kopf (tester/2026-12-27a @ f885b642) rot -- die beiden Prozesse
haben verschiedene uuid4-IDs und damit verschiedene Seeds.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
PROBE = Path(__file__).resolve().parent / "h370_mc_seed_probe.py"


def _probe(tmp_dir: Path, hashseed: str) -> dict:
    env = {k: v for k, v in os.environ.items() if not k.startswith("PYTEST")}
    env.update({
        "PYTHONHASHSEED": hashseed,
        "DB_PATH": str(tmp_dir / "h370.db"),
        "PYTHONDONTWRITEBYTECODE": "1",
    })
    out = subprocess.run(
        [sys.executable, str(PROBE), str(tmp_dir)], cwd=str(BACKEND), env=env,
        capture_output=True, text=True, timeout=900,
    )
    assert out.returncode == 0, (out.stdout[-2000:], out.stderr[-4000:])
    lines = [line for line in out.stdout.splitlines() if line.startswith("H370 ")]
    assert len(lines) == 1, out.stdout[-2000:]
    return json.loads(lines[0][5:])


def test_foundation_case_is_bit_identical_across_processes_and_hash_seeds(tmp_path):
    first = _probe(tmp_path / "a", "0")
    second = _probe(tmp_path / "b", "12345")

    # Querschnitt: es sind wirklich zwei Datenbanken mit eigenen IDs ...
    assert first["mandate_id"] != second["mandate_id"]
    assert (first["hashseed"], second["hashseed"]) == ("0", "12345")
    # ... und eine echte Simulation (45 Jahresspalten, Verzehrfall).
    assert len(first["p50"]) == len(first["year_labels"]) > 20
    assert first["first_negative_p50_year"] is not None
    assert first["goal_count"] >= 1  # Ziel-Zeilen sind im Digest (ohne ihre uuid4)

    # Kern: Seed, jedes Quantil jedes Jahres, Aufbrauchjahr und der ganze
    # monte_carlo-Payload sind bitgleich.
    for key in ("seed", "year_labels", "p10", "p50", "p90",
                "first_negative_p50_year", "summary_terminal_p50", "goal_count", "mc_digest"):
        assert first[key] == second[key], key


def test_seed_call_names_no_database_id():
    """Schneller Waechter (ergaenzt den Prozesstest): der Seed-Aufruf der
    Allokations-Simulation nennt keine Datenbank-ID, keine Wanduhr, keine
    PID und kein ``hash()``/``id()`` und beginnt mit der Schema-Version."""
    import inspect
    import re

    import services.portfolio_engine_mc_simulation as sim

    source = inspect.getsource(sim._run_allocation_monte_carlo)
    start = source.index("seed = _monte_carlo_seed(")
    call = source[start:source.index("\n    )\n", start)]
    assert "MC_SEED_SCHEME" in call.splitlines()[1]
    assert sim.MC_SEED_SCHEME == "allocation-mc-seed-v2-content"
    for forbidden in (r"mandate_id", r"\.id\b", r"\bid\(", r"\bhash\(", r"uuid", r"time\(", r"now\(", r"getpid"):
        assert not re.search(forbidden, call), forbidden
    # Momente der CMA statt ihrer ID; kanonisch, unabhaengig von der Dict-Ordnung.
    signature = sim._mc_cma_moment_signature({"b": 2, "a": 1}, {"a": 3}, [0.1], [0.25])
    assert signature == sim._mc_cma_moment_signature({"a": 1, "b": 2}, {"a": 3}, [0.1], [0.25])
    assert json.loads(signature) == {
        "excess_kurt_bps": [2500], "returns_bps": {"a": 1, "b": 2},
        "skew_bps": [1000], "vols_bps": {"a": 3},
    }
