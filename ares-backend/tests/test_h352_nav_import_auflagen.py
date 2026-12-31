"""H-352 (Pruefer A1184): Auflagen zum NAV-Import (PR #1184).

* P2-1 Freitexte ohne Steuer-, Format- und Zeilentrennzeichen (NUL, ESC,
  Bidi-Override, Nullbreite, Zeilenumbruch), Klartext je Feld, 422 vor jeder
  Datenbank (SQLite und PostgreSQL gleich).
* P2-2 Taegliche NYSE-Reihe ueber das ganze Jahr 2023 (MLK belegt, #1179
  Teil A); Schliesstage mit «Beleg offen»: eigener NAV belegt den Tag, ohne
  NAV «unbestimmt» mit Datum (weder Luecke noch Schliesstag); Jahresende bleibt
  gesperrt; unbelegtes Kalenderjahr in einer Luecke sperrt mit Datum (M8).
* P2-3 Pflichtangabe «Ausschuettungen vollstaendig» bei PR mit Ausschuettungen.
* P2-4 Migration bricht bei doppelter ISIN je Mandant mit Klartext ab.
* P3: Pruefung nach dem Schreiben (M4), internal_id je Mandant (M5), Sperre
  der Reihe (FOR UPDATE), gleichzeitige Neuanlage 409, zwei Werte je Periode,
  genaue CSV-Meldungen, super_admin gesperrt, Katalog-Doppel erkannt.

Jede Probe auf einer frischen SQLite-Datei in tmp_path (nie Live-DB).
"""
from __future__ import annotations

import importlib.util
import json
import random
import re
from datetime import date, timedelta
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text

from core.customer_terms import NAV_TOTAL_RETURN_UNAVAILABLE
from core.reason_codes import DomainError
from models.nav_history import FundNavImportBatch, FundNavPoint, FundNavSeries
from models.review import AuditLog, Product
from models.users import User
from services import nav_history_import as nav
from tests.test_d1_6_nav_import import (  # noqa: F401 - Fixtures
    ISIN,
    NOW,
    _client,
    _product,
    approve,
    body,
    codes,
    dry,
    env,
    import_ok,
    stage,
)

BACKEND = Path(__file__).resolve().parents[1]
REFERENCE = json.loads((BACKEND / "tests" / "fixtures" / "trading_calendar_reference_2000_2030.json")
                       .read_text("utf-8"))
CLOSED = {mic: {date.fromisoformat(d) for d in days} for mic, days in REFERENCE["closed_weekdays"].items()}
US_ISIN, EU_ISIN, W_ISIN = "CH9990003335", "CH9990004440", "CH9990005553"
NYSE = {"calendar": "XNYS", "reference": "Prospekt Ziff. 4 (Bewertung an NYSE-Handelstagen)",
        "valid_from": "2000-01-01"}
XETRA = {"calendar": "XETR", "reference": "Prospekt Ziff. 4 (Bewertung an Xetra-Handelstagen)",
         "valid_from": "2000-01-01"}
INTERNAL_CODE = re.compile(r"[A-Z]{2,}_[A-Z0-9_]{3,}")


def _sessions(mic, start, end):
    """Handelstage laut unabhaengiger Referenz (nicht ueber das Produkt)."""
    d, out = start, []
    while d <= end:
        if d.weekday() < 5 and d not in CLOSED[mic]:
            out.append(d)
        d += timedelta(days=1)
    return out


def _add(factory, *products):
    with factory() as db:
        for p in products:
            db.add(p)
        db.commit()


def _walk(days, seed=352, start=400.0):
    rnd, p, out = random.Random(seed), start, []
    for d in days:
        out.append({"date": d.isoformat(), "nav": f"{p:.2f}"})
        p *= 1 + rnd.uniform(-0.02, 0.02)
    return out


def _us(rows, **over):
    return body(rows, share_class={"isin": US_ISIN}, currency="USD", valuation_calendars=[NYSE], **over)


def _issue(report, code):
    return [i for i in report["issues"] if i["code"] == code]


# ---------------------------------------------------------------------------
# P2-1 Freitexte
# ---------------------------------------------------------------------------
BAD_CHARS = {"NUL": "\x00", "ESC": "\x1b[31m", "BIDI": "\u202eeyalp", "ZWSP": "\u200b", "LF": "\n",
             "TAB": "\t", "LSEP": "\u2028"}


@pytest.mark.parametrize("name", sorted(BAD_CHARS))
@pytest.mark.parametrize("target", ["source", "reference", "jump_reason", "internal_id"])
def test_p2_1_control_and_format_characters_are_refused_per_field(env, name, target):
    call, factory = env
    bad = "Fonds" + BAD_CHARS[name] + "leitung"
    rows = [{"date": "2022-03-07", "nav": "100.00"}, {"date": "2022-03-08", "nav": "100.10"}]
    payload = body(rows)
    if target == "source":
        payload["source"] = bad
    elif target == "reference":
        payload["valuation_calendars"] = [{**payload["valuation_calendars"][0], "reference": bad}]
    elif target == "jump_reason":
        rows[1]["jump_reason"] = bad
    else:
        payload["share_class"] = {"isin": ISIN, "internal_id": bad}
    report = dry(call, payload)
    assert report["ok"] is False
    hits = _issue(report, "NAV_TEXT_CONTROL")
    assert len(hits) == 1, report["issues"]
    assert f"U+{ord(BAD_CHARS[name][0]):04X}" in hits[0]["message"]
    assert not INTERNAL_CODE.search(hits[0]["message"].split(":", 1)[1])
    response = stage(call, payload)
    assert response.status_code == 422
    with factory() as db:  # vor jeder Datenbank abgelehnt (PG lehnt NUL sonst mit 500 ab)
        assert db.query(FundNavImportBatch).count() == 0


def test_p2_1_lone_surrogate_from_json_escape_is_refused(env):
    call, _factory = env
    raw = json.dumps(body([{"date": "2022-03-07", "nav": "100.00"}], source="Fonds\\ud800x")).replace(
        "\\\\ud800", "\\ud800").encode("ascii")
    response = call("adm-a", "POST", "/nav-history/v1/dry-run", raw=raw)
    assert response.status_code == 200, response.text
    assert "NAV_TEXT_CONTROL" in codes(response.json())


def test_p2_1_ordinary_spaces_stay_allowed(env):
    call, _factory = env
    rows = [{"date": "2022-03-07", "nav": "100.00"}, {"date": "2022-03-08", "nav": "100.10"}]
    assert dry(call, body(rows, source="Fondsleitung\u00a0AG, NAV-Mitteilung Nr. 7"))["ok"] is True


# ---------------------------------------------------------------------------
# P2-2 Kalender
# ---------------------------------------------------------------------------
def test_p2_2_daily_nyse_fund_over_whole_2023_imports(env):
    call, factory = env
    _add(factory, _product("p-us", "t-a", isin=US_ISIN, asset_class="Aktien", currency="USD"))
    days = _sessions("XNYS", date(2023, 1, 3), date(2023, 12, 29))
    assert date(2023, 1, 16) not in days and date(2023, 1, 17) in days
    payload = _us(_walk(days))
    report = dry(call, payload)
    assert report["ok"] is True, report["issues"][:3]
    assert codes(report) == []
    import_ok(call, payload)
    with factory() as db:
        assert db.query(FundNavPoint).count() == len(days)


@pytest.mark.parametrize("with_mlk", [False, True])
def test_p2_2_mlk_is_a_confirmed_closure(env, with_mlk):
    call, factory = env
    _add(factory, _product("p-us", "t-a", isin=US_ISIN, asset_class="Aktien", currency="USD"))
    days = [date(2023, 1, 13)] + ([date(2023, 1, 16)] if with_mlk else []) + [date(2023, 1, 17)]
    report = dry(call, _us(_walk(days)))
    if with_mlk:
        hit = _issue(report, "NAV_DATE_NOT_VALUATION_DAY")
        assert report["ok"] is False and hit and "16.01.2023" in hit[0]["message"]
    else:
        assert report["ok"] is True and codes(report) == []
    assert "NAV_CALENDAR_UNPROVEN" not in codes(report)


@pytest.mark.parametrize("calendar", ["XETR", "NAV-CAL:XETR+DEC31"])
@pytest.mark.parametrize("with_nav", [False, True])
def test_p2_2_open_evidence_day_is_self_evidenced_or_undetermined(env, calendar, with_nav):
    call, factory = env
    _add(factory, _product("p-eu", "t-a", isin=EU_ISIN, asset_class="Aktien", currency="EUR"))
    days = [date(2019, 6, 7)] + ([date(2019, 6, 10)] if with_nav else []) + [date(2019, 6, 11)]
    payload = body(_walk(days), share_class={"isin": EU_ISIN}, currency="EUR",
                   valuation_calendars=[{**XETRA, "calendar": calendar}])
    report = dry(call, payload)
    assert report["ok"] is True, report["issues"]
    code = "NAV_DAY_SELF_EVIDENCED" if with_nav else "NAV_DAY_UNDETERMINED"
    assert codes(report) == [code]
    note = report["issues"][0]
    assert note["severity"] == "note" and note["date"] == "2019-06-10" and "10.06.2019" in note["message"]
    assert "NAV_GAP" not in codes(report)


def test_p2_2_undetermined_day_does_not_hide_a_real_gap(env):
    call, factory = env
    _add(factory, _product("p-eu", "t-a", isin=EU_ISIN, asset_class="Aktien", currency="EUR"))
    payload = body(_walk([date(2019, 6, 6), date(2019, 6, 11)]), share_class={"isin": EU_ISIN}, currency="EUR",
                   valuation_calendars=[XETRA])
    report = dry(call, payload)
    gap = _issue(report, "NAV_GAP")
    assert gap and "1 Bewertungstag" in gap[0]["message"] and "07.06.2019" in gap[0]["message"]
    assert [i["date"] for i in _issue(report, "NAV_DAY_UNDETERMINED")] == ["2019-06-10"]


@pytest.fixture()
def nyse_open_dec31(monkeypatch):
    from services import trading_calendar as tc

    monkeypatch.setattr(tc, "_NYSE_SPECIAL", tc._NYSE_SPECIAL | {date(2019, 12, 31)})
    tc.venue_holidays.cache_clear()
    tc._special_day_set.cache_clear()
    yield tc
    monkeypatch.undo()
    tc.venue_holidays.cache_clear()
    tc._special_day_set.cache_clear()


def test_p2_2_undetermined_year_end_still_blocks_the_year(env, nyse_open_dec31):
    from services.backtest_year_coverage import daily_year_coverage
    from services.market_data.return_provenance import series_calendar

    call, factory = env
    _add(factory, _product("p-us", "t-a", isin=US_ISIN, asset_class="Aktien", currency="USD"))
    days = _sessions("XNYS", date(2019, 12, 2), date(2020, 1, 10))
    days = [d for d in days if d != date(2019, 12, 31)]
    payload = _us(_walk(days))
    report = dry(call, payload)
    assert report["ok"] is True and [i["date"] for i in _issue(report, "NAV_DAY_UNDETERMINED")] == ["2019-12-31"]
    import_ok(call, payload)
    with factory() as db:
        view = nav.read_nav_series(db, "t-a", product_id="p-us")
    cal = series_calendar(view.calendar_source(date(2019, 12, 30)))
    cov = daily_year_coverage([p.date for p in view.points], {"equities": cal.calendar})
    by_year = {y["year"]: y for y in cov["years"]}
    assert by_year[2020]["full"] is False and "calendar_closure_unproven" in by_year[2020]["reasons"]
    assert by_year[2020]["unproven_closures"] == ["2019-12-31"]


def test_m8_unconfirmed_calendar_year_inside_a_gap_blocks_with_the_day(env):
    call, _factory = env
    calendars = [{"calendar": "NAV-CAL:CALENDAR_DAYS", "reference": "Prospekt alt", "valid_from": "1997-01-01"},
                 {"calendar": "XSWX", "reference": "Prospekt neu", "valid_from": "1997-06-01"}]
    rows = [{"date": "1997-05-30", "nav": "100.00"}, {"date": "1998-01-05", "nav": "100.00"}]
    report = dry(call, body(rows, valuation_calendars=calendars))
    hit = _issue(report, "NAV_CALENDAR_UNPROVEN")
    assert report["ok"] is False and len(hit) == 1
    assert "01.06.1997" in hit[0]["message"] and "1997" in hit[0]["message"]
    assert "Für das Jahr" not in hit[0]["message"]


# ---------------------------------------------------------------------------
# P2-3 Ausschuettungen vollstaendig
# ---------------------------------------------------------------------------
PR_ROWS = [{"date": "2022-03-07", "nav": "100.00"}, {"date": "2022-03-08", "nav": "99.10", "distribution": "1.00"},
           {"date": "2022-03-09", "nav": "99.20"}]


def test_p2_3_pr_with_distributions_needs_the_statement(env):
    call, _factory = env
    report = dry(call, body(PR_ROWS, distributions_complete=None))
    assert report["ok"] is False and codes(report, "error") == ["NAV_DISTRIBUTIONS_COMPLETE_MISSING"]
    assert stage(call, body(PR_ROWS, distributions_complete=None)).status_code == 422
    bad = dry(call, body(PR_ROWS, distributions_complete="ja"))
    assert bad["ok"] is False and "distributions_complete" in json.dumps(bad["issues"])


@pytest.mark.parametrize("complete", [True, False])
def test_p2_3_statement_decides_total_return_and_is_provenance(env, complete):
    call, factory = env
    report = dry(call, body(PR_ROWS, distributions_complete=complete))
    assert report["ok"] is True and report["distributions_complete"] is complete
    assert report["total_return"]["admissible"] is complete
    if not complete:
        # Codex H-356: Wortlaut bei fehlendem Beleg (eine Quelle, customer_terms).
        assert report["total_return"]["message"] == NAV_TOTAL_RETURN_UNAVAILABLE
        assert codes(report, "note") == ["NAV_NO_TOTAL_RETURN"]
    staged, _done = import_ok(call, body(PR_ROWS, distributions_complete=complete))
    with factory() as db:
        series = db.query(FundNavSeries).one()
        assert series.distributions_complete is complete
        view = nav.read_nav_series(db, "t-a", product_id="p-a")
        audits = [a.new_value for a in db.query(AuditLog).filter(AuditLog.field_name.like("nav_import:%"))]
    assert view.distributions_complete is complete
    assert (view.total_return_gap is None) is complete
    if not complete:
        with pytest.raises(ValueError):
            view.total_return_index()
    word = "ja" if complete else "nein"
    assert len(audits) == 2 and all(f"Ausschüttungen vollständig={word}" in a for a in audits)
    meta = call("adm-a", "GET", f"/nav-history/v1/series/{series.id}").json()
    assert meta["metadata"]["distributions_complete"] is complete
    assert meta["total_return_admissible"] is complete


def test_p2_3_statement_is_part_of_the_state_and_of_the_metadata(env):
    call, _factory = env
    yes = dry(call, body(PR_ROWS, distributions_complete=True))
    no = dry(call, body(PR_ROWS, distributions_complete=False))
    assert yes["series_state_after"] != no["series_state_after"]
    import_ok(call, body(PR_ROWS, distributions_complete=True))
    more = PR_ROWS + [{"date": "2022-03-10", "nav": "99.30"}]
    changed = dry(call, body(more, distributions_complete=False))
    assert codes(changed, "error") == ["NAV_SERIES_METADATA_DIFFERS"]
    assert "Ausschüttungen vollständig" in changed["issues"][0]["message"]
    assert dry(call, body(more, distributions_complete=True))["ok"] is True


def test_p2_3_statement_only_with_pr(env):
    call, _factory = env
    rows = [{"date": "2022-03-07", "nav": "100.00"}, {"date": "2022-03-08", "nav": "100.10"}]
    payload = body(rows)
    payload["distributions_complete"] = True
    report = dry(call, payload)
    assert report["ok"] is False and "nur bei Basis" in report["issues"][0]["message"]


def test_p2_3_csv_metadata_carries_the_statement(env):
    call, _factory = env
    meta = {k: v for k, v in body(PR_ROWS).items() if k != "rows"}
    meta["distributions_complete"] = False
    csv_data = "date;nav;distribution;ex_date;jump_reason\n2022-03-07;100.00;;;\n2022-03-08;99.10;1.00;;\n"
    response = call("adm-a", "POST", "/nav-history/v1/dry-run/csv",
                    files={"file": ("nav.csv", csv_data.encode(), "text/csv")},
                    data={"metadata": json.dumps(meta)})
    assert response.status_code == 200, response.text
    assert response.json()["total_return"]["admissible"] is False


# ---------------------------------------------------------------------------
# P2-4 Migration
# ---------------------------------------------------------------------------
def _migration():
    path = next((BACKEND / "alembic" / "versions").glob("f2a6c9e4b8d1_*.py"))
    spec = importlib.util.spec_from_file_location("mig_f2a6c9e4b8d1", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _products_db(tmp_path, rows):
    engine = create_engine(f"sqlite:///{tmp_path / 'mig.db'}")
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE products (id TEXT PRIMARY KEY, tenant_id TEXT, isin TEXT, deleted_at TEXT)"))
        for i, (tenant, isin, deleted) in enumerate(rows):
            conn.execute(text("INSERT INTO products VALUES (:i, :t, :s, :d)"),
                         {"i": f"p{i}", "t": tenant, "s": isin, "d": deleted})
    return engine


def test_p2_4_precheck_aborts_with_tenant_isin_count_and_runbook(tmp_path):
    mig = _migration()
    engine = _products_db(tmp_path, [("t-a", ISIN, None), ("t-a", ISIN, None), ("t-b", ISIN, None),
                                     (None, US_ISIN, None), (None, US_ISIN, None), ("t-a", EU_ISIN, None),
                                     ("t-a", EU_ISIN, "2026-01-01")])
    with engine.connect() as conn:
        assert mig.isin_duplicates(conn) == [("", US_ISIN, 2), ("t-a", ISIN, 2)]
        with pytest.raises(RuntimeError) as exc:
            mig.assert_no_isin_duplicates(conn)
        assert conn.execute(text("SELECT COUNT(*) FROM products")).scalar() == 7  # nichts geloescht
    msg = str(exc.value)
    assert f"Mandant t-a: ISIN {ISIN} 2-mal aktiv" in msg
    assert f"Mandant (gemeinsamer Katalog): ISIN {US_ISIN} 2-mal aktiv" in msg
    assert "nichts geaendert" in msg and "docs/api/nav-import.md" in msg
    runbook = (BACKEND.parent / "docs" / "api" / "nav-import.md").read_text("utf-8")
    assert "Betrieb: doppelte ISIN je Mandant" in runbook


def test_p2_4_cross_tenant_and_deleted_duplicates_pass(tmp_path):
    mig = _migration()
    engine = _products_db(tmp_path, [("t-a", ISIN, None), ("t-b", ISIN, None), (None, ISIN, None),
                                     ("t-a", EU_ISIN, None), ("t-a", EU_ISIN, "2026-01-01")])
    with engine.connect() as conn:
        assert mig.isin_duplicates(conn) == []
        mig.assert_no_isin_duplicates(conn)


@pytest.mark.parametrize("dialect", ["postgresql", "sqlite"])
def test_p2_4_upgrade_checks_before_any_change(tmp_path, monkeypatch, dialect):
    """PG-Pfad als Code-Test: Vorpruefung (unter Operator-Bypass) vor jeder
    DDL; bei Doppeln keine einzige Aenderung."""
    mig = _migration()
    engine = _products_db(tmp_path, [("t-a", ISIN, None), ("t-a", ISIN, None)])
    calls = []

    class _Op:
        def __getattr__(self, name):
            def record(*args, **kwargs):
                calls.append((name, args[0] if args else None))
            return record

    with engine.connect() as conn:
        fake = _Op()
        fake.get_bind = lambda: conn
        fake.get_context = lambda: type("C", (), {"dialect": type("D", (), {"name": dialect})()})()
        monkeypatch.setattr(mig, "op", fake)
        with pytest.raises(RuntimeError):
            mig.upgrade()
    expected = [("execute", "SET LOCAL app.rls_bypass = 'on'")] if dialect == "postgresql" else []
    assert calls == expected


# ---------------------------------------------------------------------------
# P3
# ---------------------------------------------------------------------------
ROWS2 = [{"date": "2022-03-07", "nav": "100.00"}, {"date": "2022-03-08", "nav": "100.10"}]


def test_p2_4_offline_postgres_sql_guards_before_the_index():
    """``alembic upgrade --sql`` (Postgres): die Vorpruefung steht als
    abbrechender SQL-Block vor der neuen Tabelle, mit Klartext und Runbook."""
    from io import StringIO

    from alembic import command
    from alembic.config import Config as AlembicConfig

    backend = Path(__file__).resolve().parents[1]
    out = StringIO()
    cfg = AlembicConfig(str(backend / "alembic.ini"), output_buffer=out)
    cfg.set_main_option("sqlalchemy.url", "postgresql://migration-test:unused@localhost/unused")
    cfg.set_main_option("script_location", str(backend / "alembic"))
    command.upgrade(cfg, "head", sql=True)
    ddl = out.getvalue()
    guard = ddl.index("Migration f2a6c9e4b8d1 abgebrochen, nichts geaendert")
    block = ddl[ddl.rindex("DO $$", 0, guard):ddl.index("END $$;", guard)]
    assert "HAVING COUNT(*) > 1" in block and "RAISE EXCEPTION" in block
    assert "doppelte ISIN je Mandant" in block
    assert ddl.rindex("SET LOCAL app.rls_bypass = 'on'", 0, guard) > ddl.rindex("CREATE TABLE", 0, guard)  # nur eigener Bypass
    assert guard < ddl.index("CREATE TABLE fund_nav_series")


def test_m4_check_after_write_refuses_a_divergent_write(env, monkeypatch):
    call, factory = env
    staged = stage(call, body(ROWS2))
    assert staged.status_code == 201
    # Geschriebener Stand weicht vom geplanten ab (z. B. paralleler Schreiber):
    # die Pruefung nach dem Schreiben muss das Ganze verwerfen.
    monkeypatch.setattr(nav, "stored_state_sha256", lambda db, series: "f" * 64)
    done = approve(call, staged.json())
    assert done.status_code == 409, done.text
    with factory() as db:
        assert db.query(FundNavPoint).count() == 0 and db.query(FundNavSeries).count() == 0
        assert db.query(FundNavImportBatch).one().status == "staged"


def test_m5_internal_id_never_resolves_across_tenants(env):
    call, _factory = env
    rows = [{"date": "2022-03-07", "nav": "100.00"}]
    own = dry(call, body(rows, share_class={"internal_id": "EQ-1"}, currency="EUR"), uid="adm-a")
    assert "NAV_SHARE_CLASS_UNKNOWN" not in codes(own)
    other = dry(call, body(rows, share_class={"internal_id": "EQ-1"}, currency="EUR"), uid="adm-x")
    assert codes(other, "error") == ["NAV_SHARE_CLASS_UNKNOWN"]
    assert other["share_class"] is None


def test_p3_5_approval_locks_batch_and_series_before_replanning(env, monkeypatch):
    from sqlalchemy.orm import Query

    call, _factory = env
    import_ok(call, body(ROWS2))
    staged = stage(call, body(ROWS2 + [{"date": "2022-03-09", "nav": "100.20"}]))
    locked, real = [], Query.with_for_update

    def spy(self, *a, **k):
        locked.append(self.column_descriptions[0]["entity"])
        return real(self, *a, **k)

    monkeypatch.setattr(Query, "with_for_update", spy)
    assert approve(call, staged.json()).status_code == 200
    assert FundNavImportBatch in locked and FundNavSeries in locked


def test_p3_5_concurrent_creation_of_the_same_series_is_409_not_500(env, monkeypatch):
    call, factory = env
    staged = stage(call, body(ROWS2))
    real = nav._replan
    calls = []

    def racing(db, record):
        plan = real(db, record)
        calls.append(record.id)
        if len(calls) < 2:  # 1. Aufruf: Vorpruefung (prepare); 2. Aufruf: Schreiben (execute)
            return plan
        # Zwischen Neuplanung und Schreiben hat eine zweite Freigabe die Reihe
        # derselben Anteilsklasse angelegt: der Plan kennt sie nicht.
        assert plan.series is None
        db.add(FundNavSeries(id="race", tenant_id="t-a", product_id="p-a", currency="CHF",
                             nav_frequency="daily", return_basis="TR", source="x", state_sha256="0" * 64,
                             version=1, created_at=NOW, created_by="adm-b", updated_at=NOW))
        db.flush()
        return plan

    monkeypatch.setattr(nav, "_replan", racing)
    done = approve(call, staged.json())
    assert len(calls) == 2
    assert done.status_code == 409, done.text
    assert done.json()["detail"]["reason_code"] == "NAV_BATCH_STATE_CHANGED"
    with factory() as db:
        assert db.query(FundNavPoint).count() == 0


@pytest.mark.parametrize("frequency,days", [
    ("weekly", ["2023-01-09", "2023-01-13"]),
    ("monthly", ["2023-01-16", "2023-01-31"]),
    ("quarterly", ["2023-02-15", "2023-03-31"]),
])
def test_p3_2_two_values_in_one_period_are_refused(env, frequency, days):
    call, factory = env
    _add(factory, _product("p-w", "t-a", isin=W_ISIN, nav_frequency=None))
    payload = body([{"date": d, "nav": "100.00"} for d in days], share_class={"isin": W_ISIN},
                   nav_frequency=frequency)
    report = dry(call, payload)
    hit = _issue(report, "NAV_PERIOD_DUPLICATE")
    assert report["ok"] is False and len(hit) == 1
    first, second = (date.fromisoformat(d).strftime("%d.%m.%Y") for d in days)
    assert first in hit[0]["message"] and second in hit[0]["message"]


def test_p3_2_iso_week_across_new_year_is_not_a_duplicate(env):
    call, factory = env
    _add(factory, _product("p-w", "t-a", isin=W_ISIN, nav_frequency=None))
    payload = body([{"date": d, "nav": "100.00"} for d in ("2022-12-23", "2022-12-30", "2023-01-06")],
                   share_class={"isin": W_ISIN}, nav_frequency="weekly")
    assert dry(call, payload)["ok"] is True


@pytest.mark.parametrize("data,code,needle", [
    ("date;nav;distribution;ex_date;jump_reason\n2022-03-07;100.00;;;".encode("utf-16-be"),
     "NAV_CSV_ENCODING", "Nullbytes"),
    (b"date;nav;distribution;ex_date;jump_reason\r2022-03-07;100.00;;;\r", "NAV_CSV_LINE_ENDING", "(CR)"),
    (("date;nav;distribution;ex_date;jump_reason\n2022-03-07;100.00;;;" + "x" * 140_000 + "\n").encode(),
     "NAV_CSV_CELL_TOO_LONG", "Zeile 2"),
    (b'date;nav;distribution;ex_date;jump_reason\n2022-03-07;"100.00;;;\n', "NAV_CSV_QUOTING", "Zeile"),
])
def test_p3_6_csv_errors_name_the_actual_cause(data, code, needle):
    with pytest.raises(DomainError) as exc:
        nav.csv_rows(data)
    detail = exc.value.as_detail()
    assert detail["reason_code"] == code and needle in detail["message"]
    assert "Kopfzeile" not in detail["message"]


def test_p3_8_platform_role_is_refused(env, monkeypatch):
    from config import settings

    call, factory = env
    # Mehrfirmenbetrieb: dort liesse require_admin die Plattformrolle zu.
    monkeypatch.setattr(settings, "strict_tenant_isolation", True, raising=False)
    with factory() as db:
        db.add(User(id="sup", tenant_id=None, username="sup", password_hash="x", full_name="Plattform",
                    role="super_admin", is_active=1, created_at=NOW, updated_at=NOW))
        db.commit()
    response = call("sup", "POST", "/nav-history/v1/dry-run", body(ROWS2))
    assert response.status_code == 403
    assert "Firmen-Admin" in response.text
    assert call("pm", "POST", "/nav-history/v1/dry-run", body(ROWS2)).status_code == 403
    assert call("adm-a", "POST", "/nav-history/v1/dry-run", body(ROWS2)).status_code == 200


def test_p3_9_catalog_isin_the_firm_already_holds_is_recognised(env):
    call, factory = env
    _add(factory, _product("p-cat", None))
    report = dry(call, body(ROWS2))
    assert codes(report, "error") == ["NAV_SHARE_CLASS_CATALOG_DUPLICATE"]
    assert "gemeinsamen Katalog" in report["issues"][0]["message"]
    other = dry(call, body(ROWS2), uid="adm-x")  # t-b fuehrt die ISIN ebenfalls
    assert codes(other, "error") == ["NAV_SHARE_CLASS_CATALOG_DUPLICATE"]
    with factory() as db:
        assert db.query(Product).filter(Product.isin == ISIN).count() == 3
