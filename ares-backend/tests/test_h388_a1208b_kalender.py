"""h388: Auflagen A1208b zu #1208 (Handelskalender).

* A1208b-01: der Hinweis in der Administration nennt die Folge eines nicht
  erneut abgeglichenen Jahres wie der Sperrgrund (``metrics_block_cause``:
  Kalender-Teiljahr), mit demselben Wortlaut wie beim unbestaetigten Jahr.
* A1208b-02: der NAV-Import meldet ein ueberfaelliges Jahr mit eigenem Grund
  ``NAV_CALENDAR_RECHECK_OVERDUE``, nicht als Jahr ausserhalb der Reichweite.
* A1208b-03 (CIO): eine Regel fuer alle Plaetze. Jedes bestaetigte Jahr ab
  2027 wird im Q4 des Vorjahres erneut abgeglichen; ab dem 1.1. (Kalendertag
  Europe/Zurich) ohne Abgleich sind seine Tage unbestimmt, Grund
  ``calendar_recheck_overdue``. Keine Sonderlogik fuer Xetra.
* A1208b-04: der Waechter mit Systemzeit traegt den Marker ``wallclock`` und
  laeuft nicht in der PR-CI; die Faelligkeit meldet ein woechentlicher
  Wartungslauf per Issue.

Alle Proben mit eingefrorener Uhr (time_machine), nie gegen die Live-DB.
"""
from __future__ import annotations

import datetime as dt
import importlib.util
from datetime import date
from pathlib import Path

import pytest
import yaml

BACKEND = Path(__file__).resolve().parents[1]
REPO = BACKEND.parent
CONFIRMED = ("XNYS", "XLON", "XETR")  # 2028 bestaetigt (Stand 30.12.2026)
LABEL = {"XNYS": "New Yorker Börse", "XLON": "Londoner Börse", "XETR": "Xetra", "XSWX": "SIX Swiss Exchange"}
# ein Handelstag und ein Schliesstag 2028 je Platz (Regel des Kalenders)
OPEN_2028 = {"XNYS": date(2028, 7, 5), "XLON": date(2028, 5, 2), "XETR": date(2028, 5, 2), "XSWX": date(2028, 5, 2)}
CLOSED_2028 = {"XNYS": date(2028, 7, 4), "XLON": date(2028, 5, 1), "XETR": date(2028, 5, 1), "XSWX": date(2028, 5, 1)}


def _at(*args):
    import time_machine

    return time_machine.travel(dt.datetime(*args, tzinfo=dt.timezone.utc), tick=False)


@pytest.fixture
def six_2028_confirmed(monkeypatch):
    """SIX 2028 als bestaetigt angenommen (der Kalender ist noch nicht
    veroeffentlicht): dieselbe Regel muss auch dort greifen."""
    import services.trading_calendar as tc

    monkeypatch.setitem(tc.CALENDAR_CONFIRMED_THROUGH_YEAR_BY_VENUE, "XSWX", 2028)
    monkeypatch.setitem(tc.CALENDAR_YEAR_SOURCES, ("XSWX", 2028), "Probe: SIX «Trading Calendar 2028»")
    tc.venue_holidays.cache_clear()
    yield tc
    tc.venue_holidays.cache_clear()


# ---------------------------------------------------------------------------
# A1208b-03: eine Regel fuer alle Plaetze
# ---------------------------------------------------------------------------
def test_no_venue_has_special_recheck_logic():
    import services.trading_calendar as tc

    src = (BACKEND / "services" / "trading_calendar.py").read_text(encoding="utf-8")
    assert not hasattr(tc, "CALENDAR_RECHECK_BEFORE_USE")
    assert "CALENDAR_RECHECK_BEFORE_USE" not in src
    assert set(tc.CALENDAR_YEAR_CHECKED_ON) == set(tc.CALENDAR_YEAR_SOURCES)
    assert set(tc.CALENDAR_YEAR_CHECKED_ON.values()) == {date(2026, 12, 30)}


@pytest.mark.parametrize("venue", ["XNYS", "XLON", "XETR", "XSWX"])
@pytest.mark.parametrize("utc,overdue", [
    ((2027, 12, 31, 22, 59), False),  # 23:59 in Zuerich
    ((2027, 12, 31, 23, 0), True),  # 00:00 in Zuerich, UTC noch 31.12.
    ((2028, 1, 2, 10, 0), True),
])
def test_every_confirmed_year_turns_undetermined_at_zurich_new_year(six_2028_confirmed, venue, utc, overdue):
    tc = six_2028_confirmed
    with _at(*utc):
        assert tc.recheck_overdue(venue, 2028) is overdue
        expected_open, expected_closed = (None, None) if overdue else (True, False)
        assert tc.is_trading_day(venue, OPEN_2028[venue]) is expected_open
        assert tc.is_trading_day(venue, CLOSED_2028[venue]) is expected_closed
        assert (tc.venue_holidays(venue, 2028) is None) is overdue
        assert (tc.last_trading_day(venue, 2028) is None) is overdue
        status = tc.calendar_maintenance_status(tc.calendar_today())["venues"][venue]
        assert status["recheck_years"] == [{"year": 2028, "due_from": "2027-10-01", "overdue": overdue}]
        # das laufende, im Q4 2026 abgeglichene Jahr bleibt bestimmt
        assert tc.last_trading_day(venue, 2027) is not None


@pytest.mark.parametrize("venue", CONFIRMED)
def test_recheck_in_q4_releases_the_year(monkeypatch, venue):
    import services.trading_calendar as tc

    monkeypatch.setitem(tc.CALENDAR_YEAR_CHECKED_ON, (venue, 2028), date(2027, 9, 30))  # vor Q4: zaehlt nicht
    with _at(2028, 1, 2, 10, 0):
        assert tc.recheck_overdue(venue, 2028) is True
    monkeypatch.setitem(tc.CALENDAR_YEAR_CHECKED_ON, (venue, 2028), date(2027, 10, 1))
    with _at(2028, 1, 2, 10, 0):
        assert tc.recheck_overdue(venue, 2028) is False
        assert tc.is_trading_day(venue, OPEN_2028[venue]) is True
        assert tc.calendar_maintenance_status(tc.calendar_today())["venues"][venue]["recheck_years"] == []
    monkeypatch.delitem(tc.CALENDAR_YEAR_CHECKED_ON, (venue, 2028))  # ohne Eintrag: nie abgeglichen
    with _at(2028, 1, 2, 10, 0):
        assert tc.recheck_overdue(venue, 2028) is True


def test_unconfirmed_and_historical_years_are_not_rechecked():
    import services.trading_calendar as tc

    with _at(2028, 1, 2, 10, 0):
        assert tc.recheck_overdue("XSWX", 2028) is False  # unbestaetigt: calendar_not_confirmed
        assert tc.is_trading_day("XSWX", OPEN_2028["XSWX"]) is None
        assert tc.recheck_overdue("XNYS", 2026) is False  # vor 2027: Referenzbibliotheken
        assert tc.last_trading_day("XNYS", 2026) == date(2026, 12, 31)


@pytest.mark.parametrize("today,due", [
    (date(2027, 9, 30), []), (date(2027, 10, 1), ["XNYS", "XSWX", "XLON", "XETR"]),
    (date(2027, 12, 31), ["XNYS", "XSWX", "XLON", "XETR"]),
])
def test_recheck_is_due_from_october_first_at_every_confirmed_venue(today, due):
    from services.trading_calendar import calendar_maintenance_status

    st = calendar_maintenance_status(today)
    assert st["due_venues"] == due
    for venue in CONFIRMED:
        assert bool(st["venues"][venue]["recheck_years"]) is bool(due)
        assert st["venues"][venue]["confirmation_due"] is False  # Pflege 2029 erst ab 1.10.2028
    assert st["venues"]["XSWX"]["recheck_years"] == []


@pytest.mark.parametrize("venues", [{"eq": "XNYS"}, {"eq": "XLON"}, {"eq": "XETR"},
                                    {"eq": "NAV-CAL:XNYS+DEC31", "us": "XNYS"}])
def test_overdue_year_blocks_typed_at_every_venue(venues):
    from services import backtest_year_coverage as cov

    with _at(2027, 12, 31, 22, 59):
        assert cov.series_year_ends(venues, 2028)[1] is None
    with _at(2028, 1, 2, 10, 0):
        assert cov.series_year_ends(venues, 2028) == (None, "calendar_recheck_overdue")
        assert cov.series_year_ends(venues, 2027)[1] is None


def test_six_overdue_year_blocks_typed(six_2028_confirmed):
    from services import backtest_year_coverage as cov

    with _at(2028, 1, 2, 10, 0):
        assert cov.series_year_ends({"ch": "XSWX"}, 2028) == (None, "calendar_recheck_overdue")


# ---------------------------------------------------------------------------
# A1208b-01: Hinweis in der Administration = Folge laut Sperrgrund
# ---------------------------------------------------------------------------
def test_overdue_notice_says_partial_year_like_the_unconfirmed_year():
    from core.customer_terms import trading_calendar_maintenance_notice
    from services.trading_calendar import calendar_maintenance_status

    late = trading_calendar_maintenance_notice(calendar_maintenance_status(date(2028, 1, 3)))
    assert late == (
        "Handelskalender 2028 (New Yorker Börse, Londoner Börse und Xetra) nicht erneut abgeglichen: Backtests "
        "werten 2028 als Teiljahr, und neue Tageskurse erhalten keinen Beobachtungsstatus, bis der Kalender "
        "gemäss Jahrespflege-Checkliste erneut abgeglichen und ausgeliefert ist. "
        "Handelskalender 2028 (SIX Swiss Exchange) nicht bestätigt: Backtests werten 2028 als Teiljahr, und neue "
        "Tageskurse erhalten keinen Beobachtungsstatus, bis der Kalender gemäss Jahrespflege-Checkliste bestätigt "
        "und ausgeliefert ist.")
    assert "gesperrt" not in late and "XETR" not in late


def test_due_notice_names_every_venue_and_the_deadline():
    from core.customer_terms import trading_calendar_maintenance_notice
    from services.trading_calendar import calendar_maintenance_status

    due = trading_calendar_maintenance_notice(calendar_maintenance_status(date(2027, 10, 1)))
    assert due == (
        "Handelskalender 2028 (New Yorker Börse, Londoner Börse und Xetra) erneut abgleichen: bis 31.12.2027 "
        "gemäss Jahrespflege-Checkliste gegen den veröffentlichten Jahreskalender prüfen und ausliefern, sonst "
        "gilt 2028 in Backtests als Teiljahr. "
        "Handelskalender 2028 (SIX Swiss Exchange) bestätigen: bis 31.12.2027 gemäss Jahrespflege-Checkliste "
        "prüfen und ausliefern, sonst gilt 2028 in Backtests als Teiljahr.")


def test_notice_follows_the_block_cause_of_the_backtest():
    """Das ueberfaellige Jahr ist im Backtest ein Kalender-Teiljahr
    (``metrics_block_cause`` -> ``calendar``), so wie es der Hinweis sagt."""
    from services import backtest_year_coverage as cov

    with _at(2028, 1, 2, 10, 0):
        got = cov.daily_year_coverage([date(2027, 12, 30), date(2028, 6, 30), date(2028, 12, 29)], {"eq": "XETR"})
        cause, parts = cov.metrics_block_cause(got, 0, 1)
    assert cause == cov.METRICS_BLOCK_CALENDAR
    assert [p["year"] for p in parts] == [2028] and parts[0]["reasons"] == ["calendar_recheck_overdue"]


# ---------------------------------------------------------------------------
# A1208b-02: NAV-Import mit eigenem Grund
# ---------------------------------------------------------------------------
nav = pytest.importorskip("services.nav_history_import")
from tests.test_d1_6_nav_import import _client, body, dry, env  # noqa: E402,F401

XETR_NAV = {"calendar": "XETR", "reference": "Fondsvertrag § 18 (Bewertung an Xetra-Handelstagen)",
            "valid_from": "2000-01-01"}


@pytest.mark.parametrize("rows", [
    [{"date": "2028-01-03", "nav": "100"}],  # Tag selbst unbestimmt
    [{"date": "2027-12-30", "nav": "100"}, {"date": "2028-01-03", "nav": "101"}],  # Schritt ueber den Jahreswechsel
])
def test_nav_import_names_the_overdue_recheck(env, monkeypatch, rows):
    import services.trading_calendar as tc

    call, _ = env
    with _at(2028, 1, 5, 10, 0):
        report = dry(call, body(rows, valuation_calendars=[XETR_NAV]))
    errors = [i for i in report["issues"] if i["severity"] == "error"]
    assert report["ok"] is False and errors
    assert {i["code"] for i in errors} == {"NAV_CALENDAR_RECHECK_OVERDUE"}
    assert errors[0]["message"].startswith("Kalender (Xetra) 2028 nicht erneut abgeglichen, die Tage sind unbestimmt")
    monkeypatch.setitem(tc.CALENDAR_YEAR_CHECKED_ON, ("XETR", 2028), date(2027, 11, 15))  # Abgleich im Q4
    with _at(2028, 1, 5, 10, 0):
        assert dry(call, body(rows, valuation_calendars=[XETR_NAV]))["ok"] is True


def test_nav_import_outside_the_reach_keeps_its_reason(env):
    call, _ = env
    with _at(2028, 1, 5, 10, 0):
        report = dry(call, body([{"date": "2028-01-03", "nav": "100"}]))  # SIX 2028 unbestaetigt
    assert [i["code"] for i in report["issues"] if i["severity"] == "error"] == ["NAV_CALENDAR_UNPROVEN"]


# ---------------------------------------------------------------------------
# A1208b-04: keine Systemzeit in der PR-CI, woechentlicher Wartungslauf
# ---------------------------------------------------------------------------
WORKFLOWS = REPO / ".github" / "workflows"


def test_wall_clock_watchdog_is_marked_and_excluded_from_pr_ci():
    src = (BACKEND / "tests" / "test_h359_kalender_2027_2028.py").read_text(encoding="utf-8")
    assert "@pytest.mark.wallclock\ndef test_reach_watchdog_wall_clock" in src
    test = yaml.safe_load((WORKFLOWS / "test.yml").read_text(encoding="utf-8"))["jobs"]
    plan = " ".join(s.get("run", "") for s in test["backend-test-plan"]["steps"])
    assert 'pytest tests/ --collect-only -q -p no:cacheprovider -m "not wallclock"' in plan
    shard = [s["run"] for s in test["backend-test-shard"]["steps"] if "pytest tests/" in s.get("run", "")]
    assert len(shard) == 2 and all('-m "not wallclock_budget and not wallclock"' in r for r in shard)
    cover = [s["run"] for s in test["coverage"]["steps"] if "pytest tests/" in s.get("run", "")]
    assert len(cover) == 1 and '-m "not wallclock"' in cover[0]
    pyproject = (BACKEND / "pyproject.toml").read_text(encoding="utf-8")
    assert '"wallclock: ' in pyproject


def test_pr_ci_selection_drops_only_the_wall_clock_watchdog():
    import re

    from tests import test_h359_kalender_2027_2028 as h359

    marks = [m.name for m in getattr(h359.test_reach_watchdog_wall_clock, "pytestmark", [])]
    assert marks == ["wallclock"]
    hits = sorted(p.name for p in (BACKEND / "tests").glob("test_*.py")
                  if re.search(r"mark\.wallclock\b(?!_)", p.read_text(encoding="utf-8"))
                  and p.name != Path(__file__).name)
    assert hits == ["test_h359_kalender_2027_2028.py"]


def test_weekly_maintenance_workflow_opens_an_issue_when_due():
    wf = yaml.safe_load((WORKFLOWS / "calendar_maintenance.yml").read_text(encoding="utf-8"))
    triggers = wf[True] if True in wf else wf["on"]  # YAML 1.1: «on» -> True
    assert triggers["schedule"] == [{"cron": "17 5 * 9-12,1 1"}]  # montags, September bis Januar
    assert "pull_request" not in triggers and "push" not in triggers
    assert wf["permissions"] == {"contents": "read"}
    job = wf["jobs"]["check"]
    assert job["permissions"] == {"contents": "read", "issues": "write"}
    runs = " ".join(s.get("run", "") for s in job["steps"])
    assert "python scripts/calendar_maintenance_check.py" in runs
    assert "gh issue list --state open" in runs and "gh issue create" in runs
    create = next(s for s in job["steps"] if "gh issue create" in s.get("run", ""))
    assert create["if"] == "steps.status.outputs.due == 'true'"


def _check_script():
    spec = importlib.util.spec_from_file_location("ares_calendar_maintenance_check", REPO / "scripts" /
                                                  "calendar_maintenance_check.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.mark.parametrize("utc,due", [((2027, 9, 30, 12, 0), False), ((2027, 10, 4, 5, 17), True),
                                     ((2028, 1, 3, 5, 17), True)])
def test_maintenance_check_uses_the_zurich_day_and_the_admin_notice(tmp_path, monkeypatch, utc, due):
    from core.customer_terms import trading_calendar_maintenance_notice
    from services.trading_calendar import calendar_maintenance_status, calendar_today

    out, body_file = tmp_path / "out", tmp_path / "issue.md"
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    with _at(*utc):
        assert _check_script().main(["--body-file", str(body_file)]) == 0
        notice = trading_calendar_maintenance_notice(calendar_maintenance_status(calendar_today()))
        today = calendar_today()
    lines = out.read_text(encoding="utf-8").splitlines()
    assert lines == [f"due={'true' if due else 'false'}", "title=Handelskalender-Jahrespflege fällig"]
    assert body_file.exists() is due
    if due:
        text = body_file.read_text(encoding="utf-8")
        assert text.startswith(f"Stand {today.isoformat()} (Kalendertag Europe/Zurich)")
        assert notice in text and "docs/HANDELSKALENDER_JAHRESPFLEGE.md" in text
        assert "@" not in text  # keine Personendaten, keine Adressen
