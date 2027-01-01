"""Pruefer A1184c (H-366) zu #1184 (NAV-Import), vier Auflagen.

A1184c-01: ``Idempotency-Key`` roh pruefen -- vorher fielen «abcdefgh\\x85»,
    «abcdefgh\\x1f», «abcdefgh\\u2028» und «abcdefgh\\u00a0» per ``strip()`` auf
    «abcdefgh» zusammen.
A1184c-02: besondere Leerzeichen (Kategorie Zs ausser U+0020) am Rand werden in
    JEDEM Feld abgelehnt (``NAV_TEXT_CONTROL`` mit Zeichen), nie still entfernt.
    Vorher wurde «99.70\\u3000» als 99.70 gespeichert und ein Feld nur aus
    U+3000 galt als leer (Ausschuettung fiel still weg). Das normale Leerzeichen
    am Rand ist einheitlich erlaubt und wird entfernt -- auch in den Codefeldern
    ``mode``, ``nav_frequency``, ``return_basis`` (vorher dort ``NAV_BODY_INVALID``,
    in ``currency``/``calendar`` dagegen getrimmt).
A1184c-03: ``\\r\\r\\n`` am Zeilenende ist ``NAV_TEXT_CONTROL`` (vorher
    ``NAV_TEXT_FORMULA``); ein Steuerzeichen im Freitext ist immer CONTROL, die
    Formelpruefung gilt dem sauberen Text. Kopfzeile ``…jump_reason\\r\\r\\n`` ist
    kein gueltiger Kopf mehr.
A1184c-04: Reihenliste: PR-Reihe ohne jede Ausschuettung zeigt «… ohne erfasste
    Ausschuettung.» wie Pruefbericht und Hinweis (ueber ``/terms``).

Stichtag eingefroren auf 2027-01-02.
"""
from __future__ import annotations

import copy
import sys
import unicodedata
import uuid
import pytest

from services import nav_history_import as nav
from tests.test_d1_6_nav_import import (  # noqa: F401 - Fixtures
    ISIN,
    _client,
    _csv_call,
    approve,
    body,
    codes,
    dry,
    env,
    import_ok,
    stage,
)
from tests.test_h356_nav_raw_fields import (
    CSV_HEAD,
    HEADER_FIELDS,
    ROW_FIELDS,
    _base,
    _csv,
    _payload,
    raw_env,  # noqa: F401
)

CONTROL = "NAV_TEXT_CONTROL"
# Alle Zs ausser U+0020, unabhaengig von der Produktfunktion aus der Unicode-Datenbank.
EXOTIC_SPACES = [chr(c) for c in range(sys.maxunicode + 1)
                 if unicodedata.category(chr(c)) == "Zs" and c != 0x20]


def test_exotic_space_inventory():
    assert len(EXOTIC_SPACES) == 16
    assert {"\u00a0", "\u1680", "\u2000", "\u200a", "\u202f", "\u205f", "\u3000"} <= set(EXOTIC_SPACES)


# --- A1184c-01 -------------------------------------------------------------------
@pytest.mark.parametrize("key", ["abcdefgh\x85", "abcdefgh\x1f", "abcdefgh\u2028", "abcdefgh\u00a0",
                                 "\u3000abcdefgh", " abcdefgh", "abcdefgh ", "abcdefgh\t"])
def test_idempotency_key_is_checked_raw(key):
    with pytest.raises(nav.DomainError) as exc:
        nav._check_idempotency_key(key)
    assert exc.value.reason_code == nav.ReasonCode.NAV_IDEMPOTENCY_KEY_MISSING


def test_idempotency_key_valid_raw_passes_unchanged():
    assert nav._check_idempotency_key("abcdefgh") == "abcdefgh"
    assert nav._check_idempotency_key("A-b_9" * 2) == "A-b_9A-b_9"
    for missing in (None, "", 12345678):
        with pytest.raises(nav.DomainError):
            nav._check_idempotency_key(missing)


def test_idempotency_key_with_trailing_nbsp_over_http_is_refused(raw_env):
    """obs-text 0xA0 kommt ueber HTTP an (h11 trimmt nur SP/HTAB): 400, nichts gespeichert."""
    from models.nav_history import FundNavImportBatch

    call, factory = raw_env
    # httpx kodiert str-Koepfe als ASCII -> Rohbytes (obs-text 0xA0), Server liest latin-1
    response = call("adm-a", "POST", "/nav-history/v1/imports", _base(),
                    headers={"Idempotency-Key": b"a1184c-key-01\xa0"})
    assert response.status_code == 400, response.text
    assert response.json()["detail"]["reason_code"] == "NAV_IDEMPOTENCY_KEY_MISSING"
    with factory() as db:
        assert db.query(FundNavImportBatch).count() == 0
    assert stage(call, _base(), key="a1184c-key-01").status_code == 201


# --- A1184c-02 -------------------------------------------------------------------
ALL_FIELDS = sorted(ROW_FIELDS) + sorted(HEADER_FIELDS)


def _value(field):
    return ROW_FIELDS[field][1] if field in ROW_FIELDS else HEADER_FIELDS[field]


def _errors(batch, field):
    return [i for i in batch.issues if i.severity == "error" and i.field == field]


@pytest.mark.parametrize("field", ALL_FIELDS)
def test_exotic_space_at_the_edge_is_refused_in_every_field_parser(field):
    """16 Zeichen x Anfang/Ende x 15 Felder auf Parserebene: genau ein Fehler
    CONTROL im Feld, mit dem Zeichen; nie still entfernt."""
    failures = []
    for ch in EXOTIC_SPACES:
        for position in ("start", "end"):
            raw = ch + _value(field) if position == "start" else _value(field) + ch
            batch = nav.parse_batch(_payload(field, raw))
            hits = _errors(batch, field)
            if [i.code for i in hits] != [CONTROL] or f"U+{ord(ch):04X}" not in hits[0].text:
                failures.append((field, f"U+{ord(ch):04X}", position, [(i.code, i.field) for i in batch.issues]))
    assert failures == []


def test_exotic_space_also_after_ordinary_spaces_at_the_edge():
    batch = nav.parse_batch(_payload("nav", "99.30  \u3000 "))
    assert [(i.code, i.field) for i in _errors(batch, "nav")] == [(CONTROL, "nav")]
    assert "U+3000" in _errors(batch, "nav")[0].text


def test_amount_with_ideographic_space_is_no_longer_99_70():
    with pytest.raises(nav.AmountError) as exc:
        nav.parse_amount("99.70\u3000")
    assert exc.value.kind == "control"
    assert nav.parse_amount(" 99.70 ") == ("99.70", 99_700_000)


@pytest.mark.parametrize("only", ["\u3000", "\u00a0", " \u2007 "])
def test_a_field_of_only_exotic_spaces_is_not_blank_no_silent_drop(raw_env, only):
    """Vorher galt U+3000 als leer: die Ausschuettung fiel still weg."""
    call, _factory = raw_env
    payload = _base()
    payload["rows"][2]["distribution"] = only
    report = call("adm-a", "POST", "/nav-history/v1/dry-run", payload).json()
    assert ("distribution", CONTROL) in {(i.get("field"), i["code"]) for i in report["issues"]}, report["issues"]
    meta = _base()
    rows = meta.pop("rows")
    rows[2]["distribution"] = only
    csv_report = _csv_call(call, "/nav-history/v1/dry-run/csv", meta, _csv(rows)).json()
    assert ("distribution", CONTROL) in {(i.get("field"), i["code"]) for i in csv_report["issues"]}


@pytest.mark.parametrize("channel", ["json", "csv"])
def test_exotic_space_over_http_json_and_csv(raw_env, channel):
    call, factory = raw_env
    from models.nav_history import FundNavImportBatch

    for field, ch in (("nav", "\u3000"), ("date", "\u00a0"), ("currency", "\u2009"), ("source", "\u202f"),
                      ("jump_reason", "\u1680")):
        payload = _payload(field, _value(field) + ch)
        if channel == "json":
            report = call("adm-a", "POST", "/nav-history/v1/dry-run", payload).json()
        else:
            rows = payload.pop("rows")
            report = _csv_call(call, "/nav-history/v1/dry-run/csv", payload, _csv(rows)).json()
        hits = [i for i in report["issues"] if i["severity"] == "error" and i.get("field") == field]
        assert report["ok"] is False and [i["code"] for i in hits] == [CONTROL], (field, report["issues"])
        assert f"U+{ord(ch):04X}" in hits[0]["message"]
    with factory() as db:
        assert db.query(FundNavImportBatch).count() == 0


def test_exotic_space_inside_free_text_stays_allowed():
    """Nur der Rand: ein geschuetztes Leerzeichen im Text (z. B. «Ziff.\u00a01») bleibt."""
    payload = _base()
    payload["source"] = "Fondsleitung,\u00a0Monatsreporting"
    batch = nav.parse_batch(payload)
    assert [i.code for i in batch.issues if i.severity == "error"] == []
    assert batch.source == "Fondsleitung,\u00a0Monatsreporting"


@pytest.mark.parametrize("field,raw,attr,want", [
    ("mode", " auto ", "mode", "auto"),
    ("nav_frequency", " daily", "nav_frequency", "daily"),
    ("return_basis", "PR ", "return_basis", "PR"),
    ("currency", " CHF ", "currency", "CHF"),
    ("share_class.isin", f" {ISIN} ", "isin", ISIN),
    ("source", "  Fondsleitung ", "source", "Fondsleitung"),
])
def test_ordinary_space_at_the_edge_is_removed_uniformly_also_in_code_fields(field, raw, attr, want):
    batch = nav.parse_batch(_payload(field, raw))
    assert [i.code for i in batch.issues if i.severity == "error"] == [], batch.issues
    assert getattr(batch, attr) == want


def test_ordinary_space_in_code_fields_over_http(raw_env):
    call, _factory = raw_env
    payload = _base()
    payload.update({"mode": " auto ", "nav_frequency": "daily ", "return_basis": " PR"})
    payload["valuation_calendars"] = [{**payload["valuation_calendars"][0], "calendar": " XSWX "}]
    report = call("adm-a", "POST", "/nav-history/v1/dry-run", copy.deepcopy(payload)).json()
    assert report["ok"] is True and codes(report, "error") == [], report["issues"]
    staged = stage(call, payload)
    assert staged.status_code == 201, staged.text
    assert approve(call, staged.json()).status_code == 200
    series = call("adm-a", "GET", "/nav-history/v1/series").json()["items"]
    meta = series[0]["metadata"]
    assert meta["return_basis"] == "PR" and meta["nav_frequency"] == "daily"
    assert [c["calendar"] for c in meta["valuation_calendars"]] == ["XSWX"]


# --- A1184c-03 -------------------------------------------------------------------
def _meta():
    out = body([])
    out.pop("rows")
    return out


def test_cr_cr_lf_row_end_is_control_not_formula(raw_env):
    call, _factory = raw_env
    text = f"{CSV_HEAD}\r\n2022-03-07;100.00;;;\r\r\n2022-03-08;100.10;;;\r\n"
    report = _csv_call(call, "/nav-history/v1/dry-run/csv", _meta(), text.encode()).json()
    errors = [(i["code"], i["row"], i["field"]) for i in report["issues"] if i["severity"] == "error"]
    assert report["ok"] is False and errors == [(CONTROL, 1, "jump_reason")], report["issues"]
    assert "U+000D" in next(i["message"] for i in report["issues"] if i["code"] == CONTROL)


@pytest.mark.parametrize("raw,char", [("\tGrund", "U+0009"), ("\rGrund", "U+000D"), ("Grund\r", "U+000D"),
                                      ("\t=1+1", "U+0009")])
def test_control_character_in_free_text_is_always_control(raw, char):
    batch = nav.parse_batch(_payload("jump_reason", raw))
    hits = _errors(batch, "jump_reason")
    assert [i.code for i in hits] == [CONTROL] and char in hits[0].text


@pytest.mark.parametrize("raw", ["=1+1", " =1+1", "+41", "-5", "@SUM(A1)"])
def test_formula_on_clean_text_stays_formula(raw):
    batch = nav.parse_batch(_payload("jump_reason", raw))
    assert [i.code for i in _errors(batch, "jump_reason")] == ["NAV_TEXT_FORMULA"]


def test_header_with_cr_cr_lf_is_not_the_template_header(raw_env):
    call, _factory = raw_env
    text = f"{CSV_HEAD}\r\r\n2022-03-07;100.00;;;\r\n"
    response = _csv_call(call, "/nav-history/v1/dry-run/csv", _meta(), text.encode())
    assert response.status_code == 422 and response.json()["detail"]["reason_code"] == "NAV_CSV_HEADER"
    ok = _csv_call(call, "/nav-history/v1/dry-run/csv", _meta(), f"{CSV_HEAD}\r\n2022-03-07;100.00;;;\r\n".encode())
    assert ok.status_code == 200 and ok.json()["ok"] is True


# --- A1184c-04 -------------------------------------------------------------------
TR_ROWS = [{"date": "2022-03-07", "nav": "100.00"}, {"date": "2022-03-08", "nav": "100.20"}]
DIST_ROWS = [{"date": "2022-03-07", "nav": "100.00"},
             {"date": "2022-03-08", "nav": "99.70", "distribution": "0.40"}]


@pytest.mark.parametrize("rows,over,reason,key", [
    (TR_ROWS, {"return_basis": "PR"}, "no_distributions", "NAV_NO_TOTAL_RETURN"),
    (DIST_ROWS, {"distributions_complete": False}, "incomplete", "NAV_NO_TOTAL_RETURN_INCOMPLETE"),
    (DIST_ROWS, {"distributions_complete": True}, "admissible", None),
    (TR_ROWS, {}, "admissible", None),
])
def test_series_list_names_the_same_reason_as_report_and_hint(raw_env, rows, over, reason, key):
    from core import customer_terms as ct

    call, _factory = raw_env
    payload = body(copy.deepcopy(rows), **over)
    report = dry(call, payload)
    assert report["ok"] is True, report["issues"]
    import_ok(call, payload)
    terms = call("adm-a", "GET", "/nav-history/v1/terms").json()["total_return_status"]
    (item,) = call("adm-a", "GET", "/nav-history/v1/series").json()["items"]
    assert item["total_return_reason"] == reason
    shown = terms[item["total_return_reason"]]
    if key is None:
        assert shown == ct.NAV_TOTAL_RETURN_ADMISSIBLE and report["total_return"]["message"] is None
    else:
        # gleicher Klartext in Reihenliste, Pruefbericht und Hinweis
        assert shown == ct.NAV_IMPORT_MESSAGES[key] == report["total_return"]["message"]
        assert [i["message"] for i in report["issues"] if i["code"] == "NAV_NO_TOTAL_RETURN"] == [shown]
    assert item["total_return_admissible"] is (reason == "admissible")


def test_terms_hold_exactly_the_three_reasons():
    from core import customer_terms as ct

    assert nav.total_return_texts() == {
        "admissible": ct.NAV_TOTAL_RETURN_ADMISSIBLE,
        "no_distributions": ("Gesamtrendite nicht verfügbar: Basis «Anteilswert (PR), Ausschüttungen separat» "
                             "ohne erfasste Ausschüttung."),
        "incomplete": "Gesamtrendite nicht verfügbar: Vollständigkeit der Ausschüttungen nicht bestätigt.",
    }


def test_mask_reads_the_reason_not_the_boolean():
    from pathlib import Path

    source = (Path(__file__).resolve().parents[2] / "ares-desktop" / "frontend" / "nav-import.js").read_text(
        encoding="utf-8")
    assert "trStatus[s.total_return_reason]" in source
    assert "total_return_admissible ? 'true'" not in source
