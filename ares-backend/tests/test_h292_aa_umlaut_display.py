"""H-292 (Owner-Screenshot 20.12.): Die SOLL-Quoten nach Anlageklassen zeigten
unter «Aktien» die Unterklasse «Aktien Schwellenlaender» statt «Aktien
Schwellenländer», die Bausteinbegründungen «Europa-Fokus gemaess Mandat»,
«Ergaenzende Diversifikation», «Kurzfristige CHF-Qualitaet», «... fuer ...».

Die Namen in den Daten bleiben ASCII (Schlüssel: CMA, Bausteine, Produkte,
Eignungsregeln, versiegelte Allokationen). Die Anzeige läuft über ``aresTerm``
(kn3-ui.js), wie im Portfolio und in den Kunden-PDFs (``customer_term``).

Geprüft wird der echte Pfad der Maske: ``aaChartAllocItems`` (aa-chart.js) liest
``strategyState.allocation.sub_allocations`` und ``aaChartQuotaHtml`` zeichnet die
aufgeklappten Unterklassen. Eingabe sind ALLE Unterklassen/Begründungen, die die
Engine-Quellen (services/*.py) als Baustein-Tupel führen.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest
from tests.livetest_monolith_js import extract_function
from tests.monolith_source import FRONTEND_DIR, read_monolith_bundle
from tests.test_kn3_u_umlaut_guard import WORD, _is_transcription

SERVICES = Path(__file__).resolve().parents[1] / "services"
BUILDING_BLOCK = re.compile(r'\("([A-Z][^"]*)", (\d+), "([^"]*)"\)')


def _engine_blocks() -> list[tuple[str, str]]:
    found = set()
    for path in SERVICES.rglob("*.py"):
        for name, _bps, rationale in BUILDING_BLOCK.findall(path.read_text(encoding="utf-8")):
            found.add((name, rationale))
    return sorted(found)


def _ares_term_source() -> str:
    src = (FRONTEND_DIR / "kn3-ui.js").read_text(encoding="utf-8")
    start = src.index("function aresTerm(")
    return src[start:src.index("\n  }\n", start) + 4]


def _node(script: str):
    if shutil.which("node") is None:
        pytest.skip("node binary not available")
    proc = subprocess.run(["node", "-"], input=script, capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout.strip().splitlines()[-1])


def _transcriptions(text: str) -> list[str]:
    return sorted({w for w in WORD.findall(text) if _is_transcription(w)})


def test_engine_blocks_cover_the_owner_case():
    blocks = _engine_blocks()
    assert ("Aktien Schwellenlaender", "Wachstumsbaustein") in blocks
    assert any("gemaess" in r for _n, r in blocks)  # Eingabe enthaelt die Altformen wirklich


def test_expanded_quota_rows_show_umlauts_for_every_engine_sub_class():
    blocks = _engine_blocks()
    subs = [{"asset_class": "Aktien", "sub_asset_class": n, "target_weight_bps": 10, "rationale": r}
            for n, r in blocks]
    bundle = read_monolith_bundle()
    helpers = "\n".join(extract_function(bundle, n) for n in (
        "assetDisplayName", "allocationBucketKey", "allocationReserveBreakdown",
        "allocationSubAllocationsForBucket", "allocationTableGroupKey", "aresBandOf"))
    script = (
        (FRONTEND_DIR / "presentation-rounding.js").read_text(encoding="utf-8")
        + "\nvar window={};var document={documentElement:{},querySelectorAll:function(){return [];},getElementById:function(){return null;}};"
        + "function getComputedStyle(){return {getPropertyValue:function(){return '#ffffff';}};}\n"
        + "function xCall(){return '';}\n"
        + helpers + "\n" + _ares_term_source() + "\n"
        + "var alloc=[{n:'Aktien',c:'#000',soll:100,chfTarget:0}];\n"
        + "var strategyState={allocation:" + json.dumps({
            "buckets": [{"asset_class": "Aktien", "target_weight_bps": 10000}],
            "sub_allocations": subs, "advisory_wealth_rappen": 100000000, "strategy_base_rappen": 100000000,
            "external_reserve_rappen": 0}) + "};\n"
        + "var allocationSuballocExpanded={};\n"
        + (FRONTEND_DIR / "aa-chart.js").read_text(encoding="utf-8")
        + "\nallocationSuballocExpanded[allocationTableGroupKey('Aktien')]=true;"
        + "var items=aaChartAllocItems();"
        + "console.log(JSON.stringify({html:aaChartQuotaHtml(items),"
        + "subs:items[0].subs.map(function(s){return [s.name,s.note];})}));"
    )
    out = _node(script)
    html = out["html"]
    assert 'class="aa-q-subs"' in html, "Unterklassen nicht aufgeklappt"
    assert "Aktien Schwellenländer" in html
    assert "Europa-Fokus gemäss Mandat" in html
    assert "laender" not in html.lower()
    visible = " ".join(t for t in re.findall(r">([^<>]+)<", html))
    assert _transcriptions(visible) == [], _transcriptions(visible)
    for name, note in out["subs"]:
        assert _transcriptions(name + " " + note) == [], (name, note)


def test_trade_list_sub_class_uses_display_term():
    js = (FRONTEND_DIR / "trade-list-preview.js").read_text(encoding="utf-8")
    assert "escapeHtml(tradeTerm(p.sub_asset_class||p.asset_class||''))" in js
    out = _node(_ares_term_source() + "\n" + extract_function("\n" + js, "tradeTerm")
                + "\nconsole.log(JSON.stringify([tradeTerm('Aktien Schwellenlaender'),tradeTerm('Aktien')]));")
    assert out == ["Aktien Schwellenländer", "Aktien"]
