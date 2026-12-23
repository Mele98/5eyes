"""H-306 Restbefunde Backtest (Agent btrest), CIO-Massstab.

Je Abschnitt ein Befund aus der Merkliste btpres (H-284): rote Probe ohne Fix,
Mutationsnachweis im PR-Text.
"""
from __future__ import annotations

import re
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]

# ---------------------------------------------------------------------------
# Punkt 7: keine Drittindex-/Anbieternamen im Stress-Katalog (Markenregel).
# ---------------------------------------------------------------------------
_THIRD_PARTY_INDEX_NAMES = re.compile(
    r"MSCI|Bloomberg|HFRX|EPRA|NAREIT|\bSXI\b|S&P|FTSE|\bSPI\b|Euribor|SARON|Global[- ]Agg",
)


def test_stress_catalog_source_names_no_third_party_index():
    text = (BACKEND / "services" / "backtest_stress.py").read_text(encoding="utf-8")
    hits = sorted({m.group(0) for m in _THIRD_PARTY_INDEX_NAMES.finditer(text)})
    assert hits == [], f"Drittindex-Namen in backtest_stress.py: {hits}"
