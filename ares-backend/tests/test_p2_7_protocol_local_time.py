"""P2-7 (H-282/H-284): Protokoll zeigte UTC statt Ortszeit.

Gespeichert wird UTC (``...Z``; aeltere Zeilen ohne Zonenangabe). Die Anzeige
rechnete mit der Zone des Rechners (``toLocaleString`` ohne ``timeZone``) bzw.
schnitt den UTC-Text ab (``slice(0, 16)``/``slice(0, 10)``). Folge: auf einem
Rechner/Server in UTC zeigte das Audit-Protokoll 10:00 statt 11:00, und ein
Beratungsgespraech am 14.12. um 00:30 stand im Beratungsprotokoll (Maske und
PDF) als 13.12.

Soll: Anzeige und PDF immer in Europe/Zurich, sommerzeitrichtig, unabhaengig
von der Rechnerzone; Speicherung bleibt UTC. Die Faelle liegen beidseits der
Zeitumstellungen 29.03.2026 (01:00 UTC) und 25.10.2026 (01:00 UTC).
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
FRONT = REPO / "ares-desktop" / "frontend"

DATETIME_CASES = {
    "2026-03-29T00:59:00Z": "29.03.2026, 01:59",   # letzte Minute Winterzeit (UTC+1)
    "2026-03-29T01:00:00Z": "29.03.2026, 03:00",   # erste Minute Sommerzeit (UTC+2)
    "2026-10-25T00:59:00.000Z": "25.10.2026, 02:59",  # letzte Minute Sommerzeit
    "2026-10-25T01:00:00.000Z": "25.10.2026, 02:00",  # erste Minute Winterzeit
    "2026-07-01 10:00:00": "01.07.2026, 12:00",    # aeltere Zeile ohne Zone = UTC
    "2026-12-13T23:30:00.000Z": "14.12.2026, 00:30",  # Tageswechsel
    "2026-12-13T10:00:00+00:00": "13.12.2026, 11:00",
}
DATE_CASES = {
    "2026-12-13T23:30:00.000Z": "14.12.2026",
    "2026-06-30T22:15:00.000Z": "01.07.2026",
    "2026-12-13": "13.12.2026",  # reines Kalenderdatum: nicht verschieben
    "2026-03-29T00:30:00Z": "29.03.2026",
}

_NODE = r"""
global.window = global;
const fs = require('fs');
const [moduleFile, mainNine, mainTwelve] = process.argv.slice(1);
require(moduleFile);
function extract(src, header, endRe) {
  const start = src.indexOf(header);
  if (start < 0) throw new Error('nicht gefunden: ' + header);
  const rest = src.slice(start);
  const m = endRe.exec(rest.slice(header.length));
  return rest.slice(0, header.length + (m ? m.index : rest.length));
}
eval(extract(fs.readFileSync(mainNine, 'utf8'), 'function formatIsoLocal(', /\nfunction /));
eval(extract(fs.readFileSync(mainTwelve, 'utf8'), '  function formatDateSwiss(', /\n  function /).replace(/^  /, ''));
const cases = JSON.parse(fs.readFileSync(0, 'utf8'));
const out = {dt: {}, d: {}, tz: Intl.DateTimeFormat().resolvedOptions().timeZone};
for (const v of cases.dt) out.dt[v] = formatIsoLocal(v);
for (const v of cases.d) out.d[v] = formatDateSwiss(v);
process.stdout.write(JSON.stringify(out));
"""


def _run(tz: str) -> dict:
    if shutil.which("node") is None:
        pytest.skip("node nicht verfuegbar")
    env = dict(os.environ, TZ=tz)
    proc = subprocess.run(
        ["node", "-e", _NODE, str(FRONT / "local-time.js"), str(FRONT / "ares-main-09.js"),
         str(FRONT / "ares-main-12.js")],
        input=json.dumps({"dt": list(DATETIME_CASES), "d": list(DATE_CASES)}),
        capture_output=True, text=True, encoding="utf-8", timeout=60, env=env)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


@pytest.mark.parametrize("tz", ["UTC", "America/New_York", "Europe/Zurich"])
def test_protocol_datetime_is_zurich_local_regardless_of_machine_zone(tz):
    out = _run(tz)
    assert out["tz"] == tz  # Positivkontrolle: die Rechnerzone ist wirklich gesetzt
    assert out["dt"] == DATETIME_CASES


@pytest.mark.parametrize("tz", ["UTC", "Pacific/Auckland"])
def test_advisory_log_date_is_zurich_calendar_day(tz):
    out = _run(tz)
    assert out["d"] == DATE_CASES


def test_unreadable_values_are_shown_as_given():
    if shutil.which("node") is None:
        pytest.skip("node nicht verfuegbar")
    script = (
        "global.window=global;require(process.argv[1]);"
        "process.stdout.write(JSON.stringify([AresLocalTime.dateTime('kein Datum'),AresLocalTime.date('x'),"
        "AresLocalTime.dateTime(''),AresLocalTime.dateTime(null)]))"
    )
    proc = subprocess.run(["node", "-e", script, str(FRONT / "local-time.js")], capture_output=True, text=True,
                          encoding="utf-8", timeout=60)
    assert json.loads(proc.stdout) == [None, None, None, None]


def test_protocol_pdf_entry_date_is_zurich_calendar_day():
    from services.pdf.documents.protokoll import _format_date

    for raw, expected in DATE_CASES.items():
        assert _format_date(raw) == expected, raw
    assert _format_date("2026-07-01 23:10:00") == "02.07.2026"  # ohne Zone = UTC
    assert _format_date("") == "-"
    assert _format_date("unbekannt") == "unbekannt"


def test_pdf_footer_generation_time_uses_zurich_zone():
    src = (REPO / "ares-backend" / "services" / "pdf" / "components" / "footer.py").read_text(encoding="utf-8")
    assert 'datetime.now(ZoneInfo("Europe/Zurich"))' in src
    assert "datetime.now()." not in src


def test_protocol_surfaces_no_longer_cut_utc_text():
    """Audit-Protokoll, Weitergabe-Verlauf, KYC-Erfassung, Datenschutzvorfall,
    Marktdaten-Stand und Planer nutzen den Ortszeit-Formatter statt den
    UTC-Text abzuschneiden."""
    checks = {
        "client-compliance.js": "var ts = AresLocalTime.dateTime(rawTs) || '—';",
        "kyc-review-policy.js": "esc(AresLocalTime.dateTime(i.recorded_at)||'—')",
        "privacy-governance.js": "esc(AresLocalTime.dateTime(i.discovered_at)||'—')",
        "ares-main-12.js": "var when=formatIsoLocal(h.created_at);",
    }
    for name, needle in checks.items():
        assert needle in (FRONT / name).read_text(encoding="utf-8"), name
    main12 = (FRONT / "ares-main-12.js").read_text(encoding="utf-8")
    assert "replace('Z', ' UTC')" not in main12
    assert "'Stand: ' + formatIsoLocal(status.generated_at)" in main12
    assert not re.search(r"(?:created_at|recorded_at|discovered_at|unhealthy_until|next_run_at)\b[^;\n]{0,40}"
                         r"(?:slice|substring)\(0, ?(?:16|19)\)", "\n".join(
                             (FRONT / n).read_text(encoding="utf-8") for n in checks))


def test_module_is_loaded_and_packaged():
    from tests.monolith_source import read_monolith_bundle

    html = read_monolith_bundle()
    assert html.count('<script src="./local-time.js"></script>') == 1
    head = html.split("</head>", 1)[0]
    assert '<script src="./local-time.js"></script>' in head
    files = json.loads((REPO / "ares-desktop" / "package.json").read_text(encoding="utf-8"))["build"]["files"]
    assert "frontend/local-time.js" in files
