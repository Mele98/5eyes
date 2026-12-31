"""Codex H-356 C-H356-01: Rohfeld vor jeder Normalisierung -- fuer JEDES Feld.

Vorher entfernte ``parse_amount`` (und ``_parse_date``, ISIN, Waehrung, Kalender)
Tabulator und andere Steuerzeichen am Rand still per ``strip()``: «1» mit
angehaengtem U+0009 wurde als Betrag 1 angenommen. Jetzt wird jedes Feld zuerst
roh geprueft (``NAV_TEXT_CONTROL`` mit Feld und Zeichen), normale Leerzeichen
bleiben erlaubt. In der CSV sind LF und CR+LF Zeilentrenner; ein einzelnes CR,
NUL oder NEL in einer Zelle ist Feldinhalt.

Matrix: Feld x Position (Anfang, Ende, Mitte) x Kanal (JSON-Probelauf,
JSON-Einreichen, CSV-Probelauf, CSV-Einreichen) x Zeichen (Tab, NUL, Bidi, NEL,
ZWSP). Jeder Kanal ueber echtes HTTP (TestClient), kein Schluss aus der
Parserprobe. Stichtag eingefroren auf 2027-01-02 (Jahreswechsel).
"""
from __future__ import annotations

import copy
import uuid
from datetime import date as Date

import pytest

from models.nav_history import FundNavImportBatch, FundNavSeries
from services import nav_history_import as nav
from tests.test_d1_6_nav_import import (  # noqa: F401 - Fixtures
    ISIN,
    _client,
    _csv_call,
    body,
    codes,
    env,
    stage,
)

FROZEN_TODAY = Date(2027, 1, 2)
CHARS = {"TAB": "\t", "NUL": "\x00", "BIDI": "\u202e", "NEL": "\x85", "ZWSP": "\u200b"}
POSITIONS = ("start", "end", "middle")
CONTROL = "NAV_TEXT_CONTROL"
# Freitexte (A1184c-03): ein Steuerzeichen ist auch am Anfang CONTROL, nie FORMULA.
TEXT_FIELDS = {"jump_reason", "source", "share_class.internal_id", "valuation_calendars.reference"}

ROWS = [
    {"date": "2022-03-07", "nav": "100.00"},
    {"date": "2022-03-08", "nav": "99.70", "distribution": "0.40", "ex_date": "2022-03-08"},
    {"date": "2022-03-09", "nav": "99.30", "distribution": "0.40"},
]
# Zeilenfeld -> (Zeile 1-basiert, Grundwert)
ROW_FIELDS = {"date": (3, "2022-03-09"), "nav": (3, "99.30"), "distribution": (3, "0.40"),
              "ex_date": (2, "2022-03-08"), "jump_reason": (3, "Fondsmitteilung")}
HEADER_FIELDS = {"share_class.isin": ISIN, "share_class.internal_id": "EQ-1", "currency": "CHF",
                 "nav_frequency": "daily", "return_basis": "PR", "source": "Fondsleitung, Monatsreporting",
                 "mode": "auto", "valuation_calendars.calendar": "XSWX",
                 "valuation_calendars.reference": "Fondsvertrag § 16 Ziff. 1 (Bewertung an Bankwerktagen)",
                 "valuation_calendars.valid_from": "2020-01-01"}
CSV_HEAD = "date;nav;distribution;ex_date;jump_reason"


@pytest.fixture()
def raw_env(env, monkeypatch):
    monkeypatch.setattr(nav, "zurich_today", lambda: FROZEN_TODAY)
    monkeypatch.setattr(nav, "RATE_LIMIT_PER_MINUTE", 100_000)
    return env


def _poison(value: str, char: str, position: str) -> str:
    if position == "start":
        return char + value
    if position == "end":
        return value + char
    return value[:1] + char + value[1:]


def _base() -> dict:
    return body(copy.deepcopy(ROWS), return_basis="PR", distributions_complete=True)


def _payload(field: str, value: str) -> dict:
    payload = _base()
    if field in ROW_FIELDS:
        payload["rows"][ROW_FIELDS[field][0] - 1][field] = value
    elif field.startswith("share_class."):
        key = field.split(".", 1)[1]
        payload["share_class"] = {"isin": ISIN, key: value} if key == "internal_id" else {key: value}
    elif field.startswith("valuation_calendars."):
        payload["valuation_calendars"] = [{**payload["valuation_calendars"][0], field.split(".", 1)[1]: value}]
    else:
        payload[field] = value
    return payload


def _csv(rows: list[dict]) -> bytes:
    lines = [CSV_HEAD]
    for r in rows:
        lines.append(";".join(r.get(k) or "" for k in nav.CSV_COLUMNS))
    return ("\r\n".join(lines) + "\r\n").encode("utf-8")


def _expected(field: str, char: str, position: str) -> str:  # noqa: ARG001
    return CONTROL


def _send(call, channel: str, payload: dict):
    """-> (Pruefbericht, HTTP-Status). Einreichen mit Fehler: 422 + Bericht im Problem."""
    if channel.startswith("json"):
        path = "/nav-history/v1/dry-run" if channel == "json-dry" else "/nav-history/v1/imports"
        response = (call("adm-a", "POST", path, payload) if channel == "json-dry" else stage(call, payload))
    else:
        rows = payload.pop("rows")
        path = "/nav-history/v1/dry-run/csv" if channel == "csv-dry" else "/nav-history/v1/imports/csv"
        key = None if channel == "csv-dry" else f"h356-{uuid.uuid4().hex}"
        response = _csv_call(call, path, payload, _csv(rows), key=key)
    if channel.endswith("dry"):
        assert response.status_code == 200, response.text
        return response.json(), 200
    assert response.status_code == 422, response.text
    detail = response.json()["detail"]
    assert detail["reason_code"] == "NAV_IMPORT_INVALID", detail
    return detail["report"], 422


def _check(call, factory, channel: str, field: str) -> list[str]:
    value = ROW_FIELDS[field][1] if field in ROW_FIELDS else HEADER_FIELDS[field]
    failures = []
    for cname, char in CHARS.items():
        for position in POSITIONS:
            report, _status = _send(call, channel, _payload(field, _poison(value, char, position)))
            expected = _expected(field, char, position)
            hits = [i for i in report["issues"] if i["severity"] == "error" and i.get("field") == field]
            label = f"{channel}/{field}/{cname}/{position}"
            if report["ok"] is not False or [i["code"] for i in hits] != [expected]:
                failures.append(f"{label}: {[(i['code'], i.get('field')) for i in report['issues']]}")
                continue
            if field in ROW_FIELDS and hits[0]["row"] != ROW_FIELDS[field][0]:
                failures.append(f"{label}: Zeile {hits[0]['row']}")
            if expected == CONTROL and f"U+{ord(char):04X}" not in hits[0]["message"]:
                failures.append(f"{label}: Zeichen fehlt in {hits[0]['message']!r}")
    with factory() as db:
        assert db.query(FundNavImportBatch).count() == 0 and db.query(FundNavSeries).count() == 0
    return failures


def test_base_payload_is_valid_in_json_and_csv(raw_env):
    """Positivkontrolle: ohne Steuerzeichen ist der Grundauftrag fehlerfrei (beide Kanaele)."""
    call, _factory = raw_env
    report = call("adm-a", "POST", "/nav-history/v1/dry-run", _base()).json()
    assert report["ok"] is True and codes(report, "error") == [], report["issues"]
    payload = _base()
    rows = payload.pop("rows")
    csv_report = _csv_call(call, "/nav-history/v1/dry-run/csv", payload, _csv(rows)).json()
    assert csv_report["ok"] is True and codes(csv_report, "error") == [], csv_report["issues"]


CHANNELS = ("json-dry", "json-import", "csv-dry", "csv-import")


@pytest.mark.parametrize("field", sorted(ROW_FIELDS))
def test_row_field_with_control_character_is_refused(raw_env, field):
    """Je Feld alle 4 Kanaele x 5 Zeichen x 3 Positionen (60 HTTP-Aufrufe)."""
    call, factory = raw_env
    assert [f for channel in CHANNELS for f in _check(call, factory, channel, field)] == []


@pytest.mark.parametrize("field", sorted(HEADER_FIELDS))
def test_header_field_with_control_character_is_refused(raw_env, field):
    """CSV-Kanaele: die Angaben kommen als ``metadata`` neben der Datei."""
    call, factory = raw_env
    assert [f for channel in CHANNELS for f in _check(call, factory, channel, field)] == []


def test_amount_one_with_trailing_tab_is_refused_not_one(raw_env):
    """Codex-Reproduktion: «1» + U+0009 ist kein Betrag 1 (JSON 422, CSV-Probelauf Zeilenfehler)."""
    call, factory = raw_env
    rows = [{"date": "2022-03-07", "nav": "1"}, {"date": "2022-03-08", "nav": "1\t"}]
    response = stage(call, body(rows))
    assert response.status_code == 422, response.text
    issues = response.json()["detail"]["report"]["issues"]
    assert [(i["code"], i["row"], i["field"]) for i in issues if i["severity"] == "error"] == [(CONTROL, 2, "nav")]
    meta = body([])
    meta.pop("rows")
    data = f"{CSV_HEAD}\n2022-03-07;1;;;\n2022-03-08;1\t;;;\n".encode()
    report = _csv_call(call, "/nav-history/v1/dry-run/csv", meta, data).json()
    assert report["ok"] is False
    assert [(i["code"], i["row"], i["field"]) for i in report["issues"] if i["severity"] == "error"] == [
        (CONTROL, 2, "nav")]
    with factory() as db:
        assert db.query(FundNavImportBatch).count() == 0


def test_parse_amount_checks_the_raw_field():
    for raw in ("1\t", "\t1", "1\x00", "\u202e1", "1\x85", "1\u200b", "1\r", "1\n"):
        with pytest.raises(nav.AmountError) as exc:
            nav.parse_amount(raw)
        assert exc.value.kind == "control", raw
    assert nav.parse_amount("  1.20  ") == ("1.20", 1_200_000)  # normale Leerzeichen bleiben erlaubt


def test_ordinary_spaces_at_the_edge_stay_allowed_in_every_channel(raw_env):
    call, factory = raw_env
    payload = _base()
    payload["rows"][2].update({"nav": " 99.30 ", "distribution": " 0.40", "date": "2022-03-09 "})
    payload["rows"][1]["ex_date"] = " 2022-03-08"
    payload["share_class"] = {"isin": f" {ISIN} "}
    payload["currency"] = " CHF "
    report = call("adm-a", "POST", "/nav-history/v1/dry-run", copy.deepcopy(payload)).json()
    assert report["ok"] is True and codes(report, "error") == [], report["issues"]
    rows = payload.pop("rows")
    csv_report = _csv_call(call, "/nav-history/v1/dry-run/csv", payload, _csv(rows)).json()
    assert csv_report["ok"] is True and codes(csv_report, "error") == [], csv_report["issues"]


@pytest.mark.parametrize("blank", ["\t", "\x85", "\u2028"])
def test_a_field_of_only_control_characters_is_not_blank(raw_env, blank):
    """Vorher galt «\\t» als leer (``strip()``) und die Ausschuettung fiel still weg."""
    call, _factory = raw_env
    payload = _base()
    payload["rows"][2]["distribution"] = blank
    report = call("adm-a", "POST", "/nav-history/v1/dry-run", payload).json()
    assert ("distribution", CONTROL) in {(i.get("field"), i["code"]) for i in report["issues"]}, report["issues"]
    meta = _base()
    rows = meta.pop("rows")
    rows[2]["distribution"] = blank
    csv_report = _csv_call(call, "/nav-history/v1/dry-run/csv", meta, _csv(rows)).json()
    assert ("distribution", CONTROL) in {(i.get("field"), i["code"]) for i in csv_report["issues"]}, csv_report


def test_csv_line_terminators_versus_field_content(raw_env):
    """LF und CR+LF trennen Zeilen; ein einzelnes CR, NUL oder ein quotiertes LF in
    einer Zelle ist Feldinhalt und wird in DIESER Zeile und DIESEM Feld abgelehnt."""
    call, _factory = raw_env
    meta = body([])
    meta.pop("rows")
    cases = {
        "CR in Zelle": f"{CSV_HEAD}\r\n2022-03-07;100.00;;;\r\n2022-03-08;100.10\r;;;\r\n",
        "CR in Zelle, LF-Datei": f"{CSV_HEAD}\n2022-03-07;100.00;;;\n2022-03-08;1\r00.10;;;\n",
        "NUL in Zelle": f"{CSV_HEAD}\n2022-03-07;100.00;;;\n2022-03-08;100.10\x00;;;\n",
        "LF quotiert": f'{CSV_HEAD}\n2022-03-07;100.00;;;\n2022-03-08;"100.10\n";;;\n',
        "CRLF quotiert": f'{CSV_HEAD}\n2022-03-07;100.00;;;\n2022-03-08;"100.10\r\n";;;\n',
    }
    for label, text in cases.items():
        report = _csv_call(call, "/nav-history/v1/dry-run/csv", meta, text.encode()).json()
        errors = [(i["code"], i["row"], i["field"]) for i in report["issues"] if i["severity"] == "error"]
        assert report["ok"] is False and errors == [(CONTROL, 2, "nav")], (label, report["issues"])
    # Gegenprobe: dieselben Werte mit LF bzw. CR+LF als Zeilentrenner sind gueltig.
    for sep in ("\n", "\r\n"):
        text = sep.join([CSV_HEAD, "2022-03-07;100.00;;;", "2022-03-08;100.10;;;"]) + sep
        report = _csv_call(call, "/nav-history/v1/dry-run/csv", meta, text.encode()).json()
        assert report["ok"] is True, report["issues"]
    # Reine CR-Zeilenenden bleiben ein Dateifehler; Nullbytes in der Kopfzeile (UTF-16) ebenso.
    only_cr = _csv_call(call, "/nav-history/v1/dry-run/csv", meta, f"{CSV_HEAD}\r2022-03-07;100.00;;;\r".encode())
    assert only_cr.status_code == 422 and only_cr.json()["detail"]["reason_code"] == "NAV_CSV_LINE_ENDING"
    utf16 = _csv_call(call, "/nav-history/v1/dry-run/csv", meta, f"{CSV_HEAD}\n2022-03-07;100.00;;;\n".encode("utf-16-be"))
    assert utf16.status_code == 422 and utf16.json()["detail"]["reason_code"] == "NAV_CSV_ENCODING"


# ---------------------------------------------------------------------------
# Wortlaut nach Codex H-356 (eine Quelle: customer_terms, Maske ueber /terms)
# ---------------------------------------------------------------------------
PR_LABEL = "Anteilswert (PR), Ausschüttungen separat"
TR_UNAVAILABLE = "Gesamtrendite nicht verfügbar: Vollständigkeit der Ausschüttungen nicht bestätigt."


def test_wording_basis_label_and_missing_evidence_sentence():
    from core import customer_terms as ct

    assert ct.NAV_BASIS_LABELS["PR"] == PR_LABEL
    assert ct.NAV_TOTAL_RETURN_UNAVAILABLE == TR_UNAVAILABLE
    assert ct.NAV_IMPORT_MESSAGES["NAV_NO_TOTAL_RETURN_INCOMPLETE"] == TR_UNAVAILABLE
    assert ct.NAV_IMPORT_MESSAGES["NAV_NO_TOTAL_RETURN"] == (
        "Gesamtrendite nicht verfügbar: Basis «" + PR_LABEL + "» ohne erfasste Ausschüttung.")
    every = " ".join([*ct.NAV_IMPORT_MESSAGES.values(), *ct.NAV_BASIS_LABELS.values()])
    assert "Anteilswert ohne Ausschüttungen" not in every and "Ausschüttungen getrennt" not in every


@pytest.mark.parametrize("rows,complete,key", [
    ([{"date": "2022-03-07", "nav": "100.00"}, {"date": "2022-03-08", "nav": "99.70", "distribution": "0.40"}],
     False, "NAV_NO_TOTAL_RETURN_INCOMPLETE"),
    ([{"date": "2022-03-07", "nav": "100.00"}, {"date": "2022-03-08", "nav": "100.10"}], None, "NAV_NO_TOTAL_RETURN"),
])
def test_wording_in_the_report_when_completeness_is_not_confirmed(raw_env, rows, complete, key):
    from core import customer_terms as ct

    call, _factory = raw_env
    report = call("adm-a", "POST", "/nav-history/v1/dry-run",
                  body(rows, return_basis="PR", distributions_complete=complete)).json()
    assert report["ok"] is True and report["return_basis_label"] == PR_LABEL
    assert report["total_return"]["admissible"] is False
    assert report["total_return"]["message"] == ct.NAV_IMPORT_MESSAGES[key]
    assert report["total_return"]["message"].startswith("Gesamtrendite nicht verfügbar: ")


def test_wording_terms_endpoint_serves_series_list_labels(raw_env):
    from core import customer_terms as ct

    call, _factory = raw_env
    data = call("adm-a", "GET", "/nav-history/v1/terms").json()
    assert data["return_basis_labels"] == {"PR": PR_LABEL, "TR": ct.NAV_BASIS_LABELS["TR"]}
    # A1184c-04: je Grund (Reihenliste), nicht nur zulaessig/nicht zulaessig
    assert data["total_return_status"] == {"admissible": ct.NAV_TOTAL_RETURN_ADMISSIBLE,
                                           "no_distributions": ct.NAV_IMPORT_MESSAGES["NAV_NO_TOTAL_RETURN"],
                                           "incomplete": TR_UNAVAILABLE}


def test_wording_mask_holds_no_total_return_literals():
    from pathlib import Path

    source = (Path(__file__).resolve().parents[2] / "ares-desktop" / "frontend" / "nav-import.js").read_text(
        encoding="utf-8")
    assert "zulässig" not in source and "Gesamtrendite nicht" not in source
    assert "total_return_status" in source and "return_basis_labels" in source
