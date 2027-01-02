"""H-352 Delta-Pruefung A1184b: Auflagen P2-A, P2-B, P3-a, P3-b zum NAV-Import (PR #1184).

* P2-A  Basis PR + «Ausschuettungen vollstaendig = ja» + 0 Ausschuettungszeilen
        wird abgelehnt (CSV, JSON, Maske); nichts Widerspruechliches gespeichert.
* P2-B  Eine Bezeichnung je Basis (customer_terms); die Maske fuehrt keine
        eigenen Kundentexte.
* P3-a  Jahres-Backfill: ``is_trading_day`` ist dreiwertig, None ist kein Schliesstag.
* P3-b  Steuerzeichen am Rand werden abgelehnt (erst pruefen, dann trimmen);
        Leerzeichen am Rand werden still entfernt.
"""
from __future__ import annotations

import re
from datetime import date as Date
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest

from core import customer_terms as ct
from models.nav_history import FundNavImportBatch, FundNavSeries
from services import nav_history_import as nav
from services.market_data import annual_returns_backfill as arb
from tests.test_d1_6_nav_import import (  # noqa: F401 - Fixtures
    ISIN,
    NOW,
    _client,
    _csv_call,
    _meta,
    body,
    codes,
    dry,
    env,
    import_ok,
    stage,
)

BACKEND = Path(__file__).resolve().parents[1]
NAV_JS = BACKEND.parent / "ares-desktop" / "frontend" / "nav-import.js"
CODE = "NAV_DISTRIBUTIONS_COMPLETE_NO_ROWS"
NO_DIST = [{"date": "2022-03-07", "nav": "100.00"}, {"date": "2022-03-08", "nav": "100.10"}]
WITH_DIST = [{"date": "2022-03-07", "nav": "100.00"}, {"date": "2022-03-08", "nav": "99.10", "distribution": "1.00"}]
CSV_NO_DIST = b"date;nav;distribution;ex_date;jump_reason\n2022-03-07;100.00;;;\n2022-03-08;100.10;;;\n"


def _stored(factory):
    with factory() as db:
        return db.query(FundNavSeries).count(), db.query(FundNavImportBatch).count()


# ---------------------------------------------------------------------------
# P2-A
# ---------------------------------------------------------------------------
def test_p2a_json_pr_complete_yes_without_distribution_is_refused(env):
    call, factory = env
    payload = body(NO_DIST, return_basis="PR", distributions_complete=True)
    report = dry(call, payload)
    assert report["ok"] is False and codes(report, "error") == [CODE]
    assert report["total_return"]["message"] is None  # Grund steht nur im Fehler
    assert codes(report) == [CODE]  # kein widerspruechlicher Hinweis «keine Gesamtrendite» daneben
    text = next(i["message"] for i in report["issues"] if i["code"] == CODE)
    assert text == ct.NAV_IMPORT_MESSAGES[CODE]
    assert ct.NAV_BASIS_LABELS["TR"] in text and "Ausschüttungen erfassen" in text
    assert stage(call, payload).status_code == 422
    assert _stored(factory) == (0, 0)  # nichts mit widerspruechlicher Herkunft gespeichert


def test_p2a_csv_pr_complete_yes_without_distribution_is_refused(env):
    call, factory = env
    meta = _meta(return_basis="PR", distributions_complete=True)
    report = _csv_call(call, "/nav-history/v1/dry-run/csv", meta, CSV_NO_DIST).json()
    assert report["ok"] is False and codes(report, "error") == [CODE]
    staged = _csv_call(call, "/nav-history/v1/imports/csv", meta, CSV_NO_DIST, key="k-a1184b-csv")
    assert staged.status_code == 422
    assert _stored(factory) == (0, 0)


def test_p2a_neighbours_stay_valid(env):
    call, _factory = env
    # «nein» ohne Ausschuettung: zulaessig, gilt aber nicht als Gesamtrendite
    no = dry(call, body(NO_DIST, return_basis="PR", distributions_complete=False))
    assert no["ok"] is True and no["total_return"]["admissible"] is False
    # «ja» mit mindestens einer Ausschuettung: zulaessig
    yes = dry(call, body(WITH_DIST, distributions_complete=True))
    assert yes["ok"] is True and yes["total_return"]["admissible"] is True
    # Basis TR ohne Angabe: zulaessig
    assert dry(call, body(NO_DIST))["ok"] is True


def test_p2a_extension_counts_stored_distributions(env):
    call, _factory = env
    import_ok(call, body(WITH_DIST, distributions_complete=True))
    more = body([{"date": "2022-03-09", "nav": "99.20"}], return_basis="PR", distributions_complete=True)
    assert dry(call, more)["ok"] is True  # die gespeicherte Ausschuettung zaehlt


# ---------------------------------------------------------------------------
# P2-B
# ---------------------------------------------------------------------------
def test_p2b_terms_endpoint_serves_customer_terms_only(env):
    call, _factory = env
    res = call("adm-a", "GET", "/nav-history/v1/terms")
    assert res.status_code == 200, res.text
    data = res.json()
    assert data["return_bases"] == [["PR", ct.NAV_BASIS_LABELS["PR"]], ["TR", ct.NAV_BASIS_LABELS["TR"]]]
    assert data["distributions_complete"] == [list(o) for o in ct.NAV_COMPLETE_OPTIONS]
    assert data["distributions_complete_label"] == ct.NAV_COMPLETE_FIELD_LABEL
    assert dict(data["frequencies"]) == {k: ct.NAV_FREQUENCY_LABELS[k] for k in ("daily", "weekly", "monthly", "quarterly")}
    assert call("adv", "GET", "/nav-history/v1/terms").status_code == 403


def test_p2b_one_label_per_basis_in_report_and_messages(env):
    call, _factory = env
    pr, tr = ct.NAV_BASIS_LABELS["PR"], ct.NAV_BASIS_LABELS["TR"]
    assert dry(call, body(WITH_DIST, distributions_complete=True))["return_basis_label"] == pr
    assert dry(call, body(NO_DIST))["return_basis_label"] == tr
    # Jede Meldung, die eine Basis in «…» nennt, nennt genau diese Bezeichnung.
    quoted = {k: re.findall(r"«([^»]*)»", v) for k, v in ct.NAV_IMPORT_MESSAGES.items() if "Basis" in v}
    assert {"NAV_DISTRIBUTION_ON_TR", "NAV_NO_TOTAL_RETURN", "NAV_DISTRIBUTIONS_COMPLETE_MISSING", "NAV_DISTRIBUTIONS_COMPLETE_ON_TR",
            CODE} <= set(quoted)
    allowed = {pr, tr, ct.NAV_COMPLETE_FIELD_LABEL}
    for key, names in quoted.items():
        assert names and set(names) <= allowed, (key, names)
    assert "Anteilswert ohne Ausschüttungen»" not in "".join(ct.NAV_IMPORT_MESSAGES.values())  # alte Kurzform


def test_p2b_mask_script_holds_no_customer_text_literals():
    source = NAV_JS.read_text(encoding="utf-8")
    assert not re.search(r"\bvar\s+(BASES|COMPLETE|FREQUENCIES)\b", source)
    literals = [*ct.NAV_BASIS_LABELS.values(), ct.NAV_COMPLETE_FIELD_LABEL,
                *[t for _v, t in ct.NAV_COMPLETE_OPTIONS if t], *ct.NAV_FREQUENCY_LABELS.values(),
                "Anteilswert", "thesaurierend", "reinvestiert"]
    assert [t for t in literals if t in source] == []
    assert "/terms" in source


# ---------------------------------------------------------------------------
# P3-a
# ---------------------------------------------------------------------------
def _bar(d, v):
    return SimpleNamespace(date=d, close=Decimal(v), adjusted_close=Decimal(v), currency="USD")


def _year_end(monkeypatch, status):
    """NYSE 2023/2024; der 27.12.2024 (Kurs 105, Vortag-Handelstag 100) liefert ``status``."""
    real = arb.is_trading_day
    monkeypatch.setattr(arb, "is_trading_day",
                        lambda venue, day: status if day == Date(2024, 12, 27) else real(venue, day))
    bars = [_bar(Date(2023, 12, 29), "100"), _bar(Date(2024, 12, 27), "105"), _bar(Date(2024, 12, 31), "110")]
    return arb.year_end_points(bars, [2023, 2024], "XNYS")


def test_p3a_undetermined_day_is_neither_closed_nor_conflict(monkeypatch):
    points, errors, ignored = _year_end(monkeypatch, None)  # unbestimmt: kein Schliesstag, kein Konflikt
    assert errors == {} and ignored == [] and sorted(points) == [2023, 2024]


def test_p3a_confirmed_closed_day_with_deviating_price_still_conflicts(monkeypatch):
    _points, errors, _ignored = _year_end(monkeypatch, False)
    assert errors[2024]["code"] == arb.RETURN_NON_SESSION_BAR_CONFLICT and errors[2024]["date"] == "2024-12-27"


def test_p3a_trading_day_is_untouched(monkeypatch):
    points, errors, ignored = _year_end(monkeypatch, True)
    assert errors == {} and ignored == [] and sorted(points) == [2023, 2024]


# ---------------------------------------------------------------------------
# P3-b
# ---------------------------------------------------------------------------
EDGE = {"LF vorn": "\nFondsleitung", "LF hinten": "Fondsleitung\n", "Tab vorn": "\tFondsleitung",
        "RLO vorn": "\u202eFondsleitung", "FS hinten": "Fondsleitung\x1c", "NEL vorn": "\x85Fondsleitung",
        "LSEP hinten": "Fondsleitung\u2028"}


@pytest.mark.parametrize("name", sorted(EDGE))
@pytest.mark.parametrize("target", ["source", "reference", "jump_reason", "internal_id"])
def test_p3b_control_characters_at_the_edge_are_refused_not_trimmed(env, name, target):
    call, _factory = env
    rows = [dict(r) for r in NO_DIST]
    payload = body(rows)
    if target == "source":
        payload["source"] = EDGE[name]
    elif target == "reference":
        payload["valuation_calendars"] = [{**payload["valuation_calendars"][0], "reference": EDGE[name]}]
    elif target == "jump_reason":
        rows[1]["jump_reason"] = EDGE[name]
    else:
        payload["share_class"] = {"isin": ISIN, "internal_id": EDGE[name]}
    report = dry(call, payload)
    # A1184c-03: Steuerzeichen vor Formelpruefung -- auch «Tab vorn» ist CONTROL.
    expected = "NAV_TEXT_CONTROL"
    assert report["ok"] is False and codes(report, "error") == [expected], report["issues"]


def test_p3b_csv_jump_reason_with_edge_control_is_refused(env):
    call, _factory = env
    data = b"date;nav;distribution;ex_date;jump_reason\n2022-03-07;100.00;;;\n2022-03-08;100.10;;;\x1cWeil\n"
    report = _csv_call(call, "/nav-history/v1/dry-run/csv", _meta(), data).json()
    assert report["ok"] is False and "NAV_TEXT_CONTROL" in codes(report, "error")


def test_p3b_spaces_at_the_edge_are_trimmed_silently(env):
    call, factory = env
    for spaced in ("  Fondsleitung  ", "Fonds\u00a0leitung"):
        report = dry(call, body(NO_DIST, source=spaced))
        assert report["ok"] is True and report["issues"] == [], report["issues"]
    # A1184c-02: am Rand wird nur U+0020 entfernt; ein geschuetztes Leerzeichen dort
    # wird abgelehnt (nie still entfernt), im Text bleibt es erlaubt (oben).
    report = dry(call, body(NO_DIST, source="\u00a0Fondsleitung"))
    assert report["ok"] is False and codes(report, "error") == ["NAV_TEXT_CONTROL"], report["issues"]
    import_ok(call, body(NO_DIST, source="   Fondsleitung, Monatsreporting   "))
    with factory() as db:
        assert db.query(FundNavSeries).one().source == "Fondsleitung, Monatsreporting"
