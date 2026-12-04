"""H-217 C-G1-09 (SG1-E, Welle 1): Ratsche fuer HTML-Einfuegestellen der Oberflaeche.

Jede ``innerHTML``-/``outerHTML``-Zuweisung, ``insertAdjacentHTML``,
``document.write`` und ``dangerouslySetInnerHTML`` ist eine moegliche
Einschleusestelle (XSS). Der Bestand je Datei ist eingefroren
(``fixtures/h217_dom_sink_baseline.json``): er darf nur sinken. Neue Dateien
starten mit null; neue Logik nutzt ``textContent``/``createElement``.
Sinkt eine Zahl, die Basis im selben PR mitsenken (Hinweis im Fehlertext).
"""
from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
FRONTEND = ROOT / "ares-desktop" / "frontend"
REPORTING = FRONTEND / "reporting" / "src"
BASELINE = Path(__file__).resolve().parent / "fixtures" / "h217_dom_sink_baseline.json"
SINK = re.compile(r"\.innerHTML\s*\+?=(?!=)|\.outerHTML\s*=(?!=)|insertAdjacentHTML\s*\(|document\.write\s*\(|dangerouslySetInnerHTML")


def current_counts() -> dict[str, int]:
    files = sorted(FRONTEND.glob("*.js")) + [FRONTEND / "ares.html"]
    files += sorted(p for p in REPORTING.rglob("*") if p.suffix in (".ts", ".tsx") and ".test." not in p.name)
    counts = {}
    for path in files:
        count = len(SINK.findall(path.read_text(encoding="utf-8")))
        if count:
            counts[path.relative_to(ROOT).as_posix()] = count
    return counts


def test_html_sinks_never_grow():
    baseline = json.loads(BASELINE.read_text(encoding="utf-8"))
    grown = {f: (baseline.get(f, 0), n) for f, n in current_counts().items() if n > baseline.get(f, 0)}
    assert not grown, ("Neue HTML-Einfuegestellen (Basis -> jetzt); textContent/createElement verwenden: "
                       + ", ".join(f"{f}: {a}->{b}" for f, (a, b) in grown.items()))


def test_baseline_is_tight():
    baseline = json.loads(BASELINE.read_text(encoding="utf-8"))
    counts = current_counts()
    loose = {f: (n, counts.get(f, 0)) for f, n in baseline.items() if counts.get(f, 0) < n}
    assert not loose, ("Basis zu hoch (Stellen wurden entfernt) -- Basis im selben PR senken: "
                       + ", ".join(f"{f}: {a}->{b}" for f, (a, b) in loose.items()))


def test_detector_recognises_every_sink_form():
    sample = ("a.innerHTML = x; b.innerHTML += y; c.outerHTML = z; d.insertAdjacentHTML('x', y);"
              " document.write(q); <div dangerouslySetInnerHTML={{__html: h}} />; if (e.innerHTML === f) {}")
    assert len(SINK.findall(sample)) == 6
