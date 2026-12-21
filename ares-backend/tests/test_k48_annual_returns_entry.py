"""K-48 (H-282 §8): Jahresrenditen sauber erfassen.

Befund: ein leeres Vorjahr hatte keine Zeile (nicht erfassbar), und «12.5»
wurde still zu 12 (parseInt im Frontend, int() im Backend). Jetzt: Eingabe in
Prozent mit hoechstens 2 Dezimalen, jedes Jahr bis heute hat eine Zeile, und
der Server kuerzt nie still.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from main import app  # noqa: E402
from test_optimizer_shadow_mode import session_factory  # noqa: E402,F401
from test_system_admin_audit_trail import _client  # noqa: E402

FRONT = Path(__file__).resolve().parents[2] / "ares-desktop" / "frontend"


_DOM = r"""
function mk(tag) {
  var n = { tagName: tag, style: {}, attrs: {}, children: [], value: '', textContent: '',
    setAttribute: function(k, v) { this.attrs[k] = String(v); },
    appendChild: function(c) { this.children.push(c); return c; },
    replaceChildren: function() { this.children = Array.prototype.slice.call(arguments); } };
  Object.defineProperty(n, 'innerHTML', { set: function() { throw new Error('innerHTML verwendet (H-217)'); } });
  return n;
}
var els = { 'admin-ar-grid': mk('div'), 'admin-ar-error': mk('div') };
var document = { getElementById: function(id) { return els[id] || null; }, createElement: mk };
var API = { get: async function() { return { "2025": { "Aktien": { return_bps: 1250 } } }; } };
function walk(n, out) { (n.children || []).forEach(function(c) { if (c.tagName === 'input') out.push(c); walk(c, out); }); return out; }
function heads(n, out) { (n.children || []).forEach(function(c) { if (c.tagName === 'th') out.push(c.textContent); heads(c, out); }); return out; }
"""


def _node(expr: str):
    if shutil.which("node") is None:
        pytest.skip("node nicht verfuegbar")
    src = (FRONT / "fx-rates-editor.js").read_text(encoding="utf-8")
    funcs = []
    for name in ("adminAnnualReturnYears", "adminPercentTextToBps", "adminEl", "loadAdminAnnualReturns"):
        match = re.search(r"^(?:async )?function " + name + r"\s*\(", src, re.M)
        assert match, name
        depth, i = 0, src.index("{", match.end())
        for j in range(i, len(src)):
            depth += {"{": 1, "}": -1}.get(src[j], 0)
            if depth == 0:
                funcs.append(src[match.start(): j + 1])
                break
    script = _DOM + "\n".join(funcs) + (
        "\nPromise.resolve(" + expr + ").then(function(v){process.stdout.write(JSON.stringify(v));});")
    proc = subprocess.run(["node", "-e", script], capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


def test_percent_input_becomes_exact_bps_and_bad_input_is_rejected():
    cases = ["12.5", "12,5", "-3.25", "7", "0.07", "0.29", "-0.5", "12.555", "abc", "1e3", ""]
    got = _node("[" + ",".join(json.dumps(c) for c in cases) + "].map(adminPercentTextToBps)")
    assert got == [1250, 1250, -325, 700, 7, 29, -50, None, None, None, None]


def test_every_year_up_to_now_has_a_row_including_an_empty_previous_year():
    # Daten enden 2023, heute 2026 -> 2026, 2025, 2024, 2023 (vorher fehlten 2024/2025).
    assert _node('adminAnnualReturnYears({"2023": {}, "2021": {}}, 2026)') == [2026, 2025, 2024, 2023, 2022, 2021]
    assert _node("adminAnnualReturnYears({}, 2026)") == [2026, 2025]


def test_server_rejects_fractional_bps_instead_of_truncating(session_factory):
    try:
        with _client(session_factory) as client:
            bad = client.put("/admin/system/annual-returns/2035/Aktien", json={"return_bps": 12.5, "source": "test"})
            assert bad.status_code == 422, bad.text
            ok = client.put("/admin/system/annual-returns/2035/Aktien", json={"return_bps": 1250, "source": "test"})
            assert ok.status_code == 200, ok.text
    finally:
        app.dependency_overrides.clear()
    with session_factory() as s:
        from models.snapshots import AssetClassAnnualReturn

        row = s.query(AssetClassAnnualReturn).filter_by(year=2035, asset_class="Aktien").one()
        assert row.return_bps == 1250


def test_annual_returns_grid_is_built_without_html_sinks():
    got = _node("loadAdminAnnualReturns().then(function(){ var g = els['admin-ar-grid'];"
                " return {inputs: walk(g, []).filter(function(i){return i.value;}).map(function(i){"
                " return [i.attrs['data-ar-year'], i.attrs['data-ar-ac'], i.value];}), heads: heads(g, [])}; })")
    assert got["inputs"] == [["2025", "Aktien", "12.5"]]
    assert "Liquidität %" in got["heads"]
