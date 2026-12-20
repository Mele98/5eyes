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
    "2026-10-25T00:59:00.000Z": "25.10.2026, 02:59 (UTC+2)",  # letzte Minute Sommerzeit
    "2026-10-25T01:00:00.000Z": "25.10.2026, 02:00 (UTC+1)",  # erste Minute Winterzeit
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


def _run(tz: str, dates: list[str] | None = None) -> dict:
    if shutil.which("node") is None:
        pytest.skip("node nicht verfuegbar")
    env = dict(os.environ, TZ=tz)
    proc = subprocess.run(
        ["node", "-e", _NODE, str(FRONT / "local-time.js"), str(FRONT / "ares-main-09.js"),
         str(FRONT / "ares-main-12.js")],
        input=json.dumps({"dt": list(DATETIME_CASES), "d": list(DATE_CASES) if dates is None else dates}),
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


@pytest.mark.parametrize("tz", ["UTC", "America/New_York", "Europe/Zurich"])
def test_h287_repeated_hour_at_end_of_summer_time_stays_distinguishable(tz):
    """Codex H-284 Runde 2 / H-287 (Auflage): am 25.10.2026 tragen 00:30Z und 01:30Z
    beide die Ortszeit 02:30. Die Anzeige nennt genau in dieser Stunde den Abstand zu
    UTC; ausserhalb bleibt sie unveraendert. UTC und Abstand sind abrufbar."""
    if shutil.which("node") is None:
        pytest.skip("node nicht verfuegbar")
    values = ["2026-10-25T00:30:00Z", "2026-10-25T01:30:00Z", "2026-10-24T23:59:00Z", "2026-10-25T02:00:00Z",
              "2026-03-29T00:59:00Z", "2026-03-29T01:00:00Z", "2026-12-13T23:30:00Z", "2026-10-25 00:30:00"]
    script = (
        "global.window=global;require(process.argv[1]);const v=" + json.dumps(values) + ";"
        "process.stdout.write(JSON.stringify({dt:v.map((x)=>AresLocalTime.dateTime(x)),"
        "detail:v.map((x)=>AresLocalTime.utcDetail(x)),bad:AresLocalTime.utcDetail('x')}))"
    )
    proc = subprocess.run(["node", "-e", script, str(FRONT / "local-time.js")], capture_output=True, text=True,
                          encoding="utf-8", timeout=60, env=dict(os.environ, TZ=tz))
    assert proc.returncode == 0, proc.stderr
    out = json.loads(proc.stdout)
    assert out["dt"] == [
        "25.10.2026, 02:30 (UTC+2)", "25.10.2026, 02:30 (UTC+1)",   # doppelte Stunde: unterscheidbar
        "25.10.2026, 01:59", "25.10.2026, 03:00",                   # davor und danach unveraendert
        "29.03.2026, 01:59", "29.03.2026, 03:00",                   # Vorstellung im Fruehling: keine doppelte Stunde
        "14.12.2026, 00:30", "25.10.2026, 02:30 (UTC+2)",           # aelteres Format ohne Zonenangabe
    ], out
    assert out["dt"][0] != out["dt"][1]
    assert out["detail"][0] == {"utc": "2026-10-25T00:30:00Z", "offset": "UTC+2"}
    assert out["detail"][1] == {"utc": "2026-10-25T01:30:00Z", "offset": "UTC+1"}
    assert out["detail"][6] == {"utc": "2026-12-13T23:30:00Z", "offset": "UTC+1"} and out["bad"] is None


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


# ---------------------------------------------------------------------------
# Auflage unabhaengige Abnahme 15.12.: der echte Datenpfad.
#
# ``entry_date`` ist ein reines Kalenderdatum. Ohne Angabe des Clients wurde es
# als ``entry_datetime[:10]`` gespeichert, also als UTC-Tag: ein Gespraech am
# 14.12. um 00:30 (Zuerich) = 2026-12-13T23:30Z stand in Maske und PDF als
# 13.12. Die Formatierer verschieben ein reines Datum bewusst nicht -- der
# Fehler lag beim Speichern. Der Test geht ueber API -> gespeicherte Zeile ->
# Maske (formatDateSwiss) und gerendertes Beratungsprotokoll-PDF.
# ---------------------------------------------------------------------------

from tests.test_advisory_log_endpoints import (  # noqa: E402,F401  (Fixtures)
    _valid_payload,
    http_client,
    session_factory,
)

_MIDNIGHT_UTC = "2026-12-13T23:30:00.000Z"  # Zuerich: 14.12.2026 00:30


def _post_entry(client, mandate, **overrides) -> dict:
    payload = _valid_payload()
    payload.pop("entry_date", None)
    payload["entry_datetime"] = _MIDNIGHT_UTC
    payload.update(overrides)
    resp = client.post(f"/mandates/{mandate.id}/advisory-log", json=payload)
    assert resp.status_code == 201, resp.text
    return resp.json()


def _protocol_pdf_text(mandate, session) -> str:
    import datetime as _dt
    import io

    from routers.pdf_reports import _build_protokoll_data
    from services.pdf.base import PDFContext
    from services.pdf.reportlab_renderer import ReportLabRenderer

    pypdf = pytest.importorskip("pypdf")
    data = _build_protokoll_data(mandate, session)
    ctx = PDFContext(mandate_name="Daniel Beispiel", advisor_name="Anna Beispiel",
                     report_date=_dt.date(2026, 12, 15), base_currency="CHF")
    pdf_bytes = ReportLabRenderer().render_protokoll(ctx, data)
    return "\n".join(page.extract_text() or "" for page in pypdf.PdfReader(io.BytesIO(pdf_bytes)).pages)


def test_entry_without_date_is_stored_and_shown_as_zurich_day(http_client):
    from models.review import AdvisoryLog

    client, _advisor, mandate, session = http_client
    body = _post_entry(client, mandate)

    # API-Antwort und gespeicherte Zeile: Zuercher Kalendertag, Zeitpunkt bleibt UTC.
    assert body["entry_date"] == "2026-12-14"
    assert body["entry_datetime"] == _MIDNIGHT_UTC
    session.expire_all()
    row = session.query(AdvisoryLog).filter(AdvisoryLog.id == body["id"]).one()
    assert row.entry_date == "2026-12-14"
    assert row.entry_datetime == _MIDNIGHT_UTC

    # Liste (Quelle der Maske) -> Anzeige wie ares-main-12.js / advisory-log-finma.js.
    listed = client.get(f"/mandates/{mandate.id}/advisory-log").json()
    assert [item["entry_date"] for item in listed] == ["2026-12-14"]
    shown = _run("UTC", dates=[listed[0]["entry_date"]])
    assert shown["d"] == {"2026-12-14": "14.12.2026"}

    # Gerendertes Beratungsprotokoll-PDF.
    text = _protocol_pdf_text(mandate, session)
    assert "14.12.2026" in text
    assert "13.12.2026" not in text


def test_client_supplied_plain_date_is_kept(http_client):
    """Die Erfassungsmaske sendet das eingetippte Datum mit -- es bleibt, wie
    es ist (auch wenn es vom Zuercher Tag des Zeitpunkts abweicht)."""
    client, _advisor, mandate, session = http_client
    body = _post_entry(client, mandate, entry_date="2026-12-13")
    assert body["entry_date"] == "2026-12-13"
    text = _protocol_pdf_text(mandate, session)
    assert "13.12.2026" in text
    assert "14.12.2026" not in text


@pytest.mark.parametrize("raw, expected", [
    ("2026-12-13T23:30:00.000Z", "2026-12-14"),   # Winterzeit, Tageswechsel
    ("2026-06-30T22:15:00.000Z", "2026-07-01"),   # Sommerzeit, Monatswechsel
    ("2026-12-31T23:00:00Z", "2027-01-01"),       # Jahreswechsel
    ("2026-12-13T22:59:59.000Z", "2026-12-13"),   # letzte Sekunde vor Mitternacht
    ("2026-12-14T00:30:00+01:00", "2026-12-14"),  # Zonenangabe des Clients
    ("2026-07-01 23:10:00", "2026-07-02"),        # ohne Zone = UTC
    ("2026-12-13", "2026-12-13"),                 # reines Datum bleibt
    ("", ""),
    (None, ""),
])
def test_zurich_calendar_day(raw, expected):
    from services.advisory_log_service import zurich_calendar_day

    assert zurich_calendar_day(raw) == expected


def test_auto_entry_title_and_report_use_zurich_day():
    """Automatischer Eintrag (Report-Erzeugung) und «letztes Gespraech» im
    Advisory-Report schnitten ebenfalls den UTC-Text ab."""
    from services import advisory_log_service as svc

    src = (REPO / "ares-backend" / "services" / "advisory_log_service.py").read_text(encoding="utf-8")
    assert "entry_datetime[:10]" not in src
    assert svc._entry_label({"entry_datetime": _MIDNIGHT_UTC, "title": "x"}).startswith(
        "des Beratungsprotokoll-Eintrags vom 14.12.2026")
    report = (REPO / "ares-backend" / "services" / "advisory_report.py").read_text(encoding="utf-8")
    assert 'zurich_calendar_day(latest.entry_datetime) or latest.entry_date' in report
