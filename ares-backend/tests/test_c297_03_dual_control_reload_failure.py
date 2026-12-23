"""Codex H-297 / C297-03: Vier-Augen-Entscheid gespeichert, Liste nicht neu geladen.

Befund (dual-control.js, #1119): POST des Entscheids erfolgreich, das
anschliessende GET der Liste scheitert. ``reload()`` fing den Fehler ab, der
Aufrufer meldete trotzdem unqualifiziert «Freigegeben.».

Vertrag: ``reload()`` gibt den Erfolg des Neuladens ausdruecklich zurueck
(true/false). Bei gespeichertem Entscheid und fehlgeschlagenem GET lautet die
Meldung «Entscheid gespeichert; Liste nicht aktualisiert.» -- keine
Aufforderung, erneut freizugeben. Die Originalfunktionen werden wie in der
Codex-Probe (h297_edges.py) mit genau diesen Antworten unter node aufgerufen.
"""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

MODULE = (Path(__file__).resolve().parents[2] / "ares-desktop" / "frontend" / "dual-control.js").read_text(
    encoding="utf-8")
DECIDE = MODULE[MODULE.index("async function decide"):MODULE.index("async function loadDualControl")]
RELOAD = MODULE[MODULE.index("async function reload"):MODULE.index("    renderForm(panel, msg, reload);")]


def _run(verb: str, *, post_ok: bool, get_ok: bool) -> tuple[str, bool, bool]:
    if shutil.which("node") is None:
        pytest.skip("node not available")
    script = DECIDE + RELOAD + f"""
var out = {{}};
const list = {{appendChild(){{}}, removeChild(){{}}, firstChild: null}}, msg = {{}};
const reasonOf = () => "Grund aus der Antwort", el = () => ({{}});
const renderList = () => {{ out.rendered = true; }};
const API = {{
  post: async () => {{ if (!{json.dumps(post_ok)}) throw Error("abgelehnt"); }},
  get: async () => {{ if (!{json.dumps(get_ok)}) throw Error("offline"); return {{items: []}}; }},
}};
function setMessage(box, text, ok) {{ out.text = text; out.ok = ok; }}
(async () => {{
  out.reloadResult = await reload();
  out.rendered = false;
  await decide({{id: "synthetic"}}, {json.dumps(verb)}, msg, reload);
  console.log(JSON.stringify(out));
}})();
"""
    done = subprocess.run(["node", "-"], input=script, capture_output=True, text=True, encoding="utf-8",
                          timeout=60, check=True)
    out = json.loads(done.stdout.strip().splitlines()[-1])
    return out["text"], out["ok"], out.get("reloadResult")


def test_reload_reports_success_explicitly():
    assert _run("approve", post_ok=True, get_ok=True)[2] is True
    assert _run("approve", post_ok=True, get_ok=False)[2] is False


@pytest.mark.parametrize("verb, done", [("approve", "Freigegeben."), ("reject", "Abgelehnt.")])
def test_saved_decision_with_fresh_list_is_reported_plainly(verb, done):
    assert _run(verb, post_ok=True, get_ok=True)[:2] == (done, True)


@pytest.mark.parametrize("verb", ["approve", "reject"])
def test_saved_decision_with_failed_reload_is_qualified(verb):
    text, ok, _ = _run(verb, post_ok=True, get_ok=False)
    assert text == "Entscheid gespeichert; Liste nicht aktualisiert."
    assert "Freigegeben" not in text and "Abgelehnt" not in text
    assert "erneut" not in text.lower()  # keine Aufforderung, nochmals freizugeben
    assert ok is True  # Entscheid ist gespeichert, kein Fehlerzustand


def test_failed_decision_keeps_the_server_reason():
    for get_ok in (True, False):
        assert _run("approve", post_ok=False, get_ok=get_ok)[:2] == ("Grund aus der Antwort", False)


def test_request_form_uses_the_reload_result():
    form = MODULE[MODULE.index("function renderForm"):MODULE.index("function renderList")]
    assert "var listed = await reload();" in form
    assert "'Antrag gestellt; Liste nicht aktualisiert.'" in form
