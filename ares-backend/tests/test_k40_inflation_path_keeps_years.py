"""K-40 (H-282 §8 P0): Speichern der Kapitalmarktannahmen kuerzt den
Inflationspfad nicht mehr.

Der Planer zeigte und sammelte fest 5 Jahre; ein hinterlegter 15-Jahres-Pfad
wurde beim Speichern still auf 5 Jahre gekuerzt (mit Erfolgsmeldung). Der Test
fuehrt die echten Funktionen aus ``ares-main-12.js`` in Node mit einer
minimalen DOM-Attrappe aus: rendern -> sammeln -> Pfad muss gleich bleiben.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

FRONT = Path(__file__).resolve().parents[2] / "ares-desktop" / "frontend"
FUNCS = [
    "adminBpsToPercentValue", "adminPercentInputToBps", "adminPercentLabelFromBps",
    "adminSafeJsonParse", "escapeHtml", "getInputValue", "adminCmaBaseYear",
    "adminDefaultInflationPath", "adminNormalizeInflationPath", "adminEl", "renderAdminInflationPlanner",
    "adminCollectInflationPathJsonFromPlanner",
]
OPTIONAL = ["adminInflationRowCount", "adminLastInflationValue"]

_DOM = r"""
var els = {};
function node(tag) {
  var n = { tagName: tag, style: {}, attrs: {}, children: [], value: '', textContent: '',
    setAttribute: function(k, v) { this.attrs[k] = String(v); },
    getAttribute: function(k) { return this.attrs[k] == null ? null : this.attrs[k]; },
    appendChild: function(c) { this.children.push(c); return c; },
    replaceChildren: function() { this.children = Array.prototype.slice.call(arguments); } };
  Object.defineProperty(n, 'id', { set: function(v) { this._id = v; els[v] = this; }, get: function() { return this._id; } });
  Object.defineProperty(n, 'innerHTML', { set: function() { throw new Error('innerHTML verwendet (H-217)'); } });
  return n;
}
function el(id) { if (!els[id]) { var n = node('div'); n.id = id; } return els[id]; }
el('admin-cma-inflation-grid'); el('admin-cma-inflation-preview');
var document = { getElementById: function(id) { return els[id] || null; }, createElement: node,
  createTextNode: function(t) { return { textContent: String(t) }; } };
el('admin-cma-valid-from').value = '2026-01-01';
"""


def _extract(src: str, name: str) -> str | None:
    match = re.search(r"^function " + re.escape(name) + r"\s*\(", src, re.M)
    if not match:
        return None
    depth, i = 0, src.index("{", match.end())
    for j in range(i, len(src)):
        depth += {"{": 1, "}": -1}.get(src[j], 0)
        if depth == 0:
            return src[match.start(): j + 1]
    raise AssertionError(name)


def _roundtrip(path: dict[str, int]) -> dict[str, int]:
    if shutil.which("node") is None:
        pytest.skip("node nicht verfuegbar")
    src = "\n".join((FRONT / f).read_text(encoding="utf-8") for f in ("ares-main-12.js", "fx-rates-editor.js"))
    parts = []
    for name in FUNCS + OPTIONAL:
        body = _extract(src, name)
        assert body or name in OPTIONAL, name
        if body:
            parts.append(body)
    script = _DOM + "\n".join(parts) + (
        "\nrenderAdminInflationPlanner(" + json.dumps(json.dumps(path)) + ");"
        "\nprocess.stdout.write(adminCollectInflationPathJsonFromPlanner());"
    )
    proc = subprocess.run(["node", "-e", script], capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


def test_fifteen_year_path_survives_render_and_collect():
    path = {str(2026 + i): 50 + 5 * i for i in range(15)}
    assert _roundtrip(path) == path


def test_short_path_is_filled_to_five_years_as_before():
    out = _roundtrip({"2026": 80, "2027": 70})
    assert list(out) == ["2026", "2027", "2028", "2029", "2030"]
    assert out["2026"] == 80 and out["2027"] == 70
