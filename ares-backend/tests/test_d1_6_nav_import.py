"""D1-6 (H-328 P0-2a): NAV- und Kurshistorie eigener Fonds importieren.

Jede Regel aus docs/api/nav-import.md hat hier einen Test, Schwellen je einen
Cent darunter und darueber. Das Orakel rechnet unabhaengig mit ``Fraction``
auf einer echten, oeffentlich publizierten NAV-Reihe (Fixture
``tests/fixtures/nav/public_bond_fund_chf_p_2022.json``, Herkunft dort).

Personen und ISIN sind fiktiv (die ISIN ist pruefziffergueltig, aber nicht die
des Fonds der Fixture).
"""
from __future__ import annotations

import csv
import io
import json
import random
import sys
from datetime import date, timedelta
from decimal import Decimal, localcontext
from fractions import Fraction
from pathlib import Path

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from config import settings  # noqa: E402
from database import Base, get_db  # noqa: E402
from main import app  # noqa: E402
from models.nav_history import FundNavImportBatch, FundNavPoint, FundNavSeries  # noqa: E402
from models.review import AuditLog, Product  # noqa: E402
from models.tenant import Tenant  # noqa: E402
from models.users import User  # noqa: E402
from services import nav_history_import as nav  # noqa: E402
from services.auth import get_current_user  # noqa: E402
from services.market_data.return_provenance import series_calendar  # noqa: E402
from services.trading_calendar import is_trading_day  # noqa: E402

NOW = "2026-12-27T08:00:00.000Z"
ISIN = "CH9990001115"
OTHER_ISIN = "CH9990002220"
FIXTURE = BACKEND_ROOT / "tests" / "fixtures" / "nav" / "public_bond_fund_chf_p_2022.json"
PEOPLE = {
    "adm-a": ("t-a", "admin"), "adm-b": ("t-a", "admin"), "pm": ("t-a", "portfolio_management"),
    "adv": ("t-a", "advisor"), "adm-x": ("t-b", "admin"), "adm-y": ("t-b", "admin"),
}
SIX = {"calendar": "XSWX", "reference": "Fondsvertrag § 16 Ziff. 1 (Bewertung an Bankwerktagen)",
       "valid_from": "2020-01-01"}
DAYS = {"calendar": "NAV-CAL:CALENDAR_DAYS", "reference": "Prospekt Ziff. 5.2 (Bewertung an jedem Kalendertag)",
        "valid_from": "2020-01-01"}


def _product(pid, tenant, isin=ISIN, **extra):
    return Product(id=pid, tenant_id=tenant, isin=isin, product_name=f"Fonds {pid}", product_type="Fonds",
                   asset_class=extra.pop("asset_class", "Obligationen"), currency=extra.pop("currency", "CHF"),
                   nav_frequency=extra.pop("nav_frequency", "daily"), internal_product_id=extra.pop("internal", None),
                   is_active=1, created_at=NOW, updated_at=NOW, **extra)


@pytest.fixture(scope="module")
def _client():
    # Ein App-Start je Modul (Lifespan gegen die isolierte Test-DB); jede
    # Testfunktion bekommt ihre eigene Wegwerf-DB ueber die Overrides.
    with TestClient(app) as client:
        yield client


@pytest.fixture()
def env(tmp_path, monkeypatch, _client):
    engine = create_engine(f"sqlite:///{tmp_path / 'd1_6.db'}", connect_args={"check_same_thread": False})
    factory = sessionmaker(autocommit=False, autoflush=False, expire_on_commit=False, bind=engine)
    Base.metadata.create_all(bind=engine)
    with factory() as db:
        for tid in ("t-a", "t-b"):
            db.add(Tenant(id=tid, display_name=f"Firma {tid}", slug=tid, created_at=NOW, updated_at=NOW))
        db.flush()
        for uid, (tenant, role) in PEOPLE.items():
            db.add(User(id=uid, tenant_id=tenant, username=uid, password_hash="x", full_name=f"Person {uid}",
                        role=role, is_active=1, created_at=NOW, updated_at=NOW))
        db.add(_product("p-a", "t-a"))
        db.add(_product("p-b", "t-b"))  # gleiche ISIN in einer anderen Firma (P1-6)
        db.add(_product("p-eq", "t-a", isin=OTHER_ISIN, asset_class="Aktien", currency="EUR",
                        nav_frequency=None, internal="EQ-1"))
        db.commit()
    acting = {"uid": "adm-a"}

    def override_db():
        with factory() as session:
            yield session

    def override_user():
        if not acting["uid"]:  # wie get_current_user ohne gueltiges Token
            raise HTTPException(status_code=401, detail="Nicht angemeldet")
        with factory() as session:
            return session.get(User, acting["uid"])

    monkeypatch.setattr(settings, "dual_control_policy", "", raising=False)
    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_current_user] = override_user
    def call(uid, method, path, body=None, *, raw=None, headers=None, files=None, data=None):
        acting["uid"] = uid
        kwargs = {"headers": headers or {}}
        if raw is not None:
            kwargs["content"] = raw
            kwargs["headers"].setdefault("Content-Type", "application/json")
        elif files is not None:
            kwargs["files"], kwargs["data"] = files, data
        elif body is not None:
            kwargs["json"] = body
        return _client.request(method, path, **kwargs)
    try:
        yield call, factory
    finally:
        app.dependency_overrides.clear()
    Base.metadata.drop_all(bind=engine)
    engine.dispose()


def body(rows, **over):
    # Basis PR, sobald eine Zeile eine Ausschuettung hat, sonst TR (ohne den
    # Hinweis «keine Gesamtrendite» in jedem Regeltest).
    basis = "PR" if any(isinstance(r, dict) and r.get("distribution") for r in rows) else "TR"
    out = {"share_class": {"isin": ISIN}, "currency": "CHF", "nav_frequency": "daily", "return_basis": basis,
           "source": "Fondsleitung, Monatsreporting", "valuation_calendars": [SIX], "rows": rows}
    if basis == "PR":  # H-352 P2-3: Angabe Pflicht, sobald Ausschuettungen erfasst sind
        out["distributions_complete"] = True
    out.update(over)
    if out.get("return_basis") == "TR" or out.get("distributions_complete", True) is None:
        out.pop("distributions_complete", None)
    return out


def rows_from(pairs):
    out = []
    for item in pairs:
        day, value = item[0], item[1]
        row = {"date": day, "nav": value}
        if len(item) > 2 and item[2] is not None:
            row["distribution"] = item[2]
        if len(item) > 3:
            row["jump_reason"] = item[3]
        out.append(row)
    return out


def dry(call, payload, uid="adm-a"):
    response = call(uid, "POST", "/nav-history/v1/dry-run", payload)
    assert response.status_code == 200, response.text
    return response.json()


def codes(report, severity=None):
    return [i["code"] for i in report["issues"] if severity is None or i["severity"] == severity]


_KEYS = iter(f"key-{n:06d}" for n in range(1, 10_000))


def stage(call, payload, uid="adm-a", key=None):
    return call(uid, "POST", "/nav-history/v1/imports", payload,
                headers={"Idempotency-Key": key or next(_KEYS)})


def approve(call, staged, uid="adm-b"):
    return call(uid, "POST", f"/admin/dual-control/requests/{staged['dual_control_request_id']}/approve")


def import_ok(call, payload, submit="adm-a", approver="adm-b"):
    staged = stage(call, payload, uid=submit)
    assert staged.status_code == 201, staged.text
    done = approve(call, staged.json(), uid=approver)
    assert done.status_code == 200, done.text
    return staged.json(), done.json()


def fixture_rows():
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    return [{"date": r["date"], "nav": r["close"], **({"distribution": r["dividend"]} if "dividend" in r else {})}
            for r in data["rows"]], data


# Zwei aufeinanderfolgende SIX-Bewertungstage fuer kurze Regeltests.
D1, D2, D3 = "2022-03-07", "2022-03-08", "2022-03-09"


# ---------------------------------------------------------------------------
# Orakel auf echter Reihe
# ---------------------------------------------------------------------------
def test_real_public_fund_history_passes_and_total_return_matches_fraction_oracle(env):
    call, factory = env
    rows, data = fixture_rows()
    assert len(rows) == data["_provenance"]["rows"] == 217
    report = dry(call, body(rows))
    assert report["ok"] is True, report["issues"]
    assert report["summary"] == {"rows": 217, "errors": 0, "notes": 0, "added": 217, "changed": 0, "removed": 0,
                                 "unchanged": 0}
    assert report["total_return"] == {"admissible": True, "message": None}
    import_ok(call, body(rows))

    # Unabhaengig: jeder Tag ein SIX-Bewertungstag, kein Bewertungstag fehlt.
    days = [date.fromisoformat(r["date"]) for r in rows]
    assert all(is_trading_day("XSWX", d) is True for d in days)
    span = (days[-1] - days[0]).days
    assert sum(is_trading_day("XSWX", days[0] + timedelta(n)) is True for n in range(span + 1)) == len(days)

    # Orakel: TR_t = TR_t-1 * (NAV_t + D_t) / NAV_t-1, exakt.
    level, expected = Fraction(1), [(days[0], Fraction(1))]
    for prev, cur in zip(rows, rows[1:]):
        level *= (Fraction(cur["nav"]) + Fraction(cur.get("distribution", "0"))) / Fraction(prev["nav"])
        expected.append((date.fromisoformat(cur["date"]), level))
    with factory() as db:
        view = nav.read_nav_series(db, "t-a", product_id="p-a")
    assert view.total_return_index() == expected
    # Einzeltag mit Ausschuettung: (66.49 + 0.68) / 67.36
    ex = [i for i, r in enumerate(rows) if "distribution" in r]
    assert [rows[i]["date"] for i in ex] == ["2022-08-10"]
    assert expected[ex[0]][1] / expected[ex[0] - 1][1] == Fraction(6717, 6736)
    # Gegenprobe zur Anpassung des Anbieters (Faktor 1 - D/NAV_t-1 am Ex-Tag):
    # andere Konvention, Abstand ueber die ganze Reihe unter 0.01 %.
    adj = [Fraction(r["adjclose"]) for r in data["rows"]]
    provider = adj[-1] / adj[0]
    assert abs(float(expected[-1][1] / provider) - 1) < 1e-4
    assert expected[-1][1] != provider  # nicht kopiert, selbst gerechnet


def test_g1_without_distributions_a_pr_series_is_not_total_return(env):
    call, factory = env
    rows, _ = fixture_rows()
    stripped = [{k: v for k, v in r.items() if k != "distribution"} for r in rows]
    report = dry(call, body(stripped, return_basis="PR"))
    # Ohne Ausschuettung faellt der Ex-Tag nur um 1.29 % (unter der Schranke),
    # die Reihe wird angenommen, aber nicht als Gesamtrendite zugelassen.
    assert report["ok"] is True
    assert report["total_return"]["admissible"] is False
    # Codex H-356: Wortlaut aus customer_terms (eine Quelle)
    assert report["total_return"]["message"] == nav.message("NAV_NO_TOTAL_RETURN")
    assert report["total_return"]["message"].startswith("Gesamtrendite nicht verfügbar: ")
    assert codes(report, "note") == ["NAV_NO_TOTAL_RETURN"]
    import_ok(call, body(stripped, return_basis="PR"))
    with factory() as db:
        view = nav.read_nav_series(db, "t-a", product_id="p-a")
    assert view.total_return_gap == "price_return"
    with pytest.raises(ValueError):
        view.total_return_index()


# ---------------------------------------------------------------------------
# Zahlen
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("value,code", [
    ("0", "NAV_VALUE_NOT_POSITIVE"), ("0.000000", "NAV_VALUE_NOT_POSITIVE"), ("-1.00", "NAV_VALUE_NOT_POSITIVE"),
    ("1'000.00", "NAV_VALUE_FORMAT"), ("100,25", "NAV_VALUE_FORMAT"), ("1e2", "NAV_VALUE_FORMAT"),
    ("+100", "NAV_VALUE_FORMAT"), ("100.1234567", "NAV_VALUE_FORMAT"), ("01.5", "NAV_VALUE_FORMAT"),
    ("NaN", "NAV_VALUE_FORMAT"), ("1 000", "NAV_VALUE_FORMAT"), ("", "NAV_VALUE_MISSING"), (None, "NAV_VALUE_MISSING"),
])
def test_nav_must_be_an_exact_positive_point_decimal(env, value, code):
    call, _ = env
    report = dry(call, body([{"date": D1, "nav": value}]))
    assert codes(report, "error") == [code]
    assert report["issues"][0]["row"] == 1 and report["issues"][0]["field"] == "nav"


def test_exact_decimals_are_kept_exactly_including_json_numbers(env):
    call, factory = env
    raw = ('{"share_class":{"isin":"%s"},"currency":"CHF","nav_frequency":"daily","return_basis":"PR",'
           '"source":"Fondsleitung","valuation_calendars":[%s],"rows":[{"date":"%s","nav":100.000001},'
           '{"date":"%s","nav":"100.1"}]}' % (ISIN, json.dumps(SIX), D1, D2)).encode()
    staged = call("adm-a", "POST", "/nav-history/v1/imports", raw=raw, headers={"Idempotency-Key": "exact-0001"})
    assert staged.status_code == 201, staged.text
    assert approve(call, staged.json()).status_code == 200
    with factory() as db:
        points = db.query(FundNavPoint).order_by(FundNavPoint.nav_date).all()
        view = nav.read_nav_series(db, "t-a", product_id="p-a")
    assert [(p.nav_text, p.nav_micros) for p in points] == [("100.000001", 100_000_001), ("100.1", 100_100_000)]
    assert view.points[0].nav == Fraction(100_000_001, 1_000_000)
    # Exponent in einer JSON-Zahl: abgelehnt, nicht gerundet
    raw_exp = raw.replace(b"100.000001", b"1.00000001E2")
    report = call("adm-a", "POST", "/nav-history/v1/dry-run", raw=raw_exp).json()
    assert codes(report, "error") == ["NAV_VALUE_FORMAT"]


@pytest.mark.parametrize("value,code", [
    ("0", "NAV_DISTRIBUTION_NOT_POSITIVE"), ("0,68", "NAV_DISTRIBUTION_FORMAT"), ("x", "NAV_DISTRIBUTION_FORMAT"),
])
def test_distribution_format(env, value, code):
    call, _ = env
    report = dry(call, body(rows_from([(D1, "100.00"), (D2, "99.00", value)])))
    assert codes(report, "error") == [code]


# ---------------------------------------------------------------------------
# Datum und Kalender
# ---------------------------------------------------------------------------
def test_dates_ascending_without_duplicates(env):
    call, _ = env
    report = dry(call, body(rows_from([(D1, "100"), (D1, "100"), (D3, "100"), (D2, "100")])))
    assert codes(report, "error") == ["NAV_DATE_DUPLICATE", "NAV_GAP", "NAV_DATE_NOT_ASCENDING"]
    by_row = {i["row"]: i for i in report["issues"]}
    assert "mehrfach vor (07.03.2022)" in by_row[2]["message"]
    assert "liegt nicht nach 09.03.2022" in by_row[4]["message"]
    for bad in ("2022-3-7", "07.03.2022", "2022-02-30", 20220307, None):
        assert codes(dry(call, body([{"date": bad, "nav": "100"}])), "error") == ["NAV_DATE_INVALID"]


def test_no_future_dates_in_zurich_time(env, monkeypatch):
    call, _ = env
    monkeypatch.setattr(nav, "zurich_today", lambda: date(2022, 3, 8))
    assert dry(call, body(rows_from([(D1, "100"), (D2, "100")])))["ok"] is True
    report = dry(call, body(rows_from([(D1, "100"), (D2, "100"), (D3, "100")])))
    assert codes(report, "error") == ["NAV_DATE_FUTURE"]


@pytest.mark.parametrize("day,ok", [
    ("2022-12-23", True), ("2022-12-24", False), ("2022-12-26", False), ("2022-12-28", True),
    ("2022-12-30", True), ("2022-12-31", False), ("2021-12-24", False), ("2021-12-31", False),
    ("2022-04-15", False), ("2022-03-12", False),
])
def test_dates_must_be_valuation_days_of_the_calendar_edge_days(env, day, ok):
    call, _ = env
    report = dry(call, body([{"date": day, "nav": "100"}]))
    assert report["ok"] is ok, report["issues"]
    if not ok:
        assert codes(report, "error") == ["NAV_DATE_NOT_VALUATION_DAY"]
        assert "kein Bewertungstag" in report["issues"][0]["message"]
        assert "Schweizer Börse" in report["issues"][0]["message"]


def test_calendar_days_nav_cal_allows_year_end_and_holidays(env):
    call, _ = env
    for day in ("2022-12-24", "2022-12-25", "2022-12-31", "2022-03-12"):
        assert dry(call, body([{"date": day, "nav": "100"}], valuation_calendars=[DAYS]))["ok"] is True
    # taeglich nach Kalendertagen: der 30.12. fehlt -> Luecke
    report = dry(call, body(rows_from([("2022-12-29", "100"), ("2022-12-31", "100")]), valuation_calendars=[DAYS]))
    assert codes(report, "error") == ["NAV_GAP"]
    assert "30.12.2022" in report["issues"][0]["message"]


def test_calendar_with_valid_from_switches_and_dates_before_are_rejected(env):
    call, _ = env
    switch = [dict(SIX, valid_from="2022-03-01"), dict(DAYS, valid_from="2022-03-12")]
    ok = dry(call, body(rows_from([("2022-03-10", "100"), ("2022-03-11", "100"), ("2022-03-12", "100"),
                                   ("2022-03-13", "100")]), valuation_calendars=switch))
    assert ok["ok"] is True, ok["issues"]
    before = dry(call, body(rows_from([("2022-02-28", "100")]), valuation_calendars=switch))
    assert codes(before, "error") == ["NAV_DATE_BEFORE_CALENDAR"]
    # Gueltig-ab nicht aufsteigend, Kalender unbekannt, Fundstelle fehlt
    for bad in ([switch[1], switch[0]], [dict(SIX, calendar="XXXX")], [dict(SIX, reference="")],
                [{"calendar": "XSWX", "valid_from": "2022-01-01"}], []):
        report = dry(call, body(rows_from([(D1, "100")]), valuation_calendars=bad))
        assert codes(report, "error")[:1] in (["NAV_CALENDAR_INVALID"], ["NAV_BODY_INVALID"]), (bad, report)
        assert report["ok"] is False


def test_year_without_proven_calendar_is_rejected(env):
    call, _ = env
    old = [dict(SIX, valid_from="1990-01-01")]
    report = dry(call, body(rows_from([("1997-03-03", "100")]), valuation_calendars=old))
    assert codes(report, "error") == ["NAV_CALENDAR_UNPROVEN"]
    assert "1997" in report["issues"][0]["message"]


# ---------------------------------------------------------------------------
# Luecken je Rhythmus
# ---------------------------------------------------------------------------
def test_daily_gap_counts_missing_valuation_days_holidays_are_not_gaps(env):
    call, _ = env
    # 14.04.2022 -> 19.04.2022: Karfreitag und Ostermontag geschlossen, keine Luecke
    assert dry(call, body(rows_from([("2022-04-14", "100"), ("2022-04-19", "100")])))["ok"] is True
    report = dry(call, body(rows_from([(D1, "100"), (D3, "100")])))
    assert codes(report, "error") == ["NAV_GAP"]
    assert "1 Bewertungstag" in report["issues"][0]["message"] and "08.03.2022" in report["issues"][0]["message"]
    report = dry(call, body(rows_from([(D1, "100"), ("2022-03-11", "100")])))
    assert "3 Bewertungstage" in report["issues"][0]["message"]


@pytest.mark.parametrize("frequency,dates,missing", [
    ("weekly", ["2022-03-07", "2022-03-18"], 0), ("weekly", ["2022-03-11", "2022-03-14"], 0),
    ("weekly", ["2022-03-07", "2022-03-21"], 1), ("monthly", ["2022-01-31", "2022-02-28"], 0),
    ("monthly", ["2022-01-31", "2022-03-31"], 1), ("monthly", ["2022-11-30", "2022-12-30"], 0),
    ("quarterly", ["2022-03-31", "2022-06-30"], 0), ("quarterly", ["2022-03-31", "2022-09-30"], 1),
    ("quarterly", ["2021-12-30", "2022-03-31"], 0),
])
def test_gap_against_nav_frequency(env, frequency, dates, missing):
    call, factory = env
    with factory() as db:
        db.get(Product, "p-a").nav_frequency = frequency
        db.commit()
    report = dry(call, body(rows_from([(d, "100") for d in dates]), nav_frequency=frequency))
    assert report["ok"] is (missing == 0), report["issues"]
    if missing:
        assert codes(report, "error") == ["NAV_GAP"]
        assert f"{missing} " in report["issues"][0]["message"]


def test_frequency_and_currency_must_match_the_share_class(env):
    call, _ = env
    report = dry(call, body(rows_from([(D1, "100")]), nav_frequency="weekly", currency="EUR"))
    assert codes(report, "error") == ["NAV_CURRENCY_MISMATCH", "NAV_FREQUENCY_MISMATCH"]
    assert "EUR" in report["issues"][0]["message"] and "CHF" in report["issues"][0]["message"]


# ---------------------------------------------------------------------------
# Spruenge (Schranke je Anlageklasse, Log-Rendite symmetrisch)
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("value,ok", [
    ("105.99", True), ("106.01", False), ("94.34", True), ("94.33", False),
])
def test_bond_jump_bound_one_cent_below_and_above(env, value, ok):
    call, _ = env
    report = dry(call, body(rows_from([(D1, "100.00"), (D2, value)])))
    assert report["ok"] is ok, report["issues"]
    if not ok:
        assert codes(report, "error") == ["NAV_JUMP_UNEXPLAINED"]
        assert "Obligationen" in report["issues"][0]["message"] and "-5.7 % bis +6.0 %" in report["issues"][0]["message"]


@pytest.mark.parametrize("value,ok", [("114.99", True), ("115.01", False), ("86.96", True), ("86.95", False)])
def test_equity_bound_one_cent_below_and_above(env, value, ok):
    call, _ = env
    report = dry(call, body(rows_from([(D1, "100.00"), (D2, value)]), share_class={"internal_id": "EQ-1"},
                            currency="EUR"))
    assert report["ok"] is ok, report["issues"]


def test_jump_bound_scales_with_valuation_days_between_values(env):
    call, factory = env
    with factory() as db:
        db.get(Product, "p-a").nav_frequency = "weekly"
        db.commit()
    # 07.03. -> 14.03.2022: 5 Bewertungstage, Schranke 1.06^sqrt(5) (Orakel: Decimal, 60 Stellen)
    limit = _decimal_bound("0.06", 5)
    below = f"{(limit * 100).quantize(Decimal('0.01'), rounding='ROUND_FLOOR')}"
    above = f"{(limit * 100).quantize(Decimal('0.01'), rounding='ROUND_CEILING')}"
    ok = dry(call, body(rows_from([(D1, "100.00"), ("2022-03-14", below)]), nav_frequency="weekly"))
    bad = dry(call, body(rows_from([(D1, "100.00"), ("2022-03-14", above)]), nav_frequency="weekly"))
    assert ok["ok"] is True and codes(bad, "error") == ["NAV_JUMP_UNEXPLAINED"]


def _decimal_bound(threshold: str, steps: int) -> Decimal:
    """Unabhaengiges Orakel: (1 + Schranke)^sqrt(steps) mit 60 Stellen."""
    with localcontext() as ctx:
        ctx.prec = 60
        return ((1 + Decimal(threshold)).ln() * Decimal(steps).sqrt()).exp()


def test_jump_decision_is_exact_in_integers_at_the_bound():
    # C-H343-02-Muster: an der Schranke kein Gleitkomma. Genau 1.06 bzw. 1/1.06
    # ist zulaessig, ein Millionstel darueber nicht; Quadrate exakt (4 Tage: 1.06^2).
    exceeds = nav.jump_exceeds
    assert exceeds(Fraction(106, 100), "bonds", 1) is False
    assert exceeds(Fraction(100, 106), "bonds", 1) is False
    assert exceeds(Fraction(106_000_001, 100_000_000), "bonds", 1) is True
    assert exceeds(Fraction(100_000_000, 106_000_001), "bonds", 1) is True
    assert exceeds(Fraction(53, 50) ** 2, "bonds", 4) is False
    assert exceeds(Fraction(53, 50) ** 2 + Fraction(1, 10**12), "bonds", 4) is True
    assert exceeds(Fraction(102, 100), "liquidity", 1) is False
    assert exceeds(Fraction(10201, 10000), "liquidity", 1) is True
    assert exceeds(Fraction(0), "bonds", 1) is True  # ungueltig -> fail-closed
    assert "math.log(" not in Path(nav.__file__).read_text(encoding="utf-8")


@pytest.mark.parametrize("steps", [2, 3, 5, 7, 10])
def test_jump_decision_matches_a_high_precision_oracle_next_to_the_bound(steps):
    rng = random.Random(1328 + steps)
    for bucket, threshold in (("bonds", "0.06"), ("equities", "0.15"), ("liquidity", "0.02")):
        bound = _decimal_bound(threshold, steps)
        for _ in range(40):
            # bis 1e-15 neben der Schranke, nach oben und unten, auch als Rueckgang
            with localcontext() as ctx:
                ctx.prec = 60
                offset = Decimal(rng.randint(1, 10**6)) / Decimal(10**21) * rng.choice((-1, 1))
                ratio = Fraction((bound * (1 + offset)).quantize(Decimal(10) ** -30))
            expected = offset > 0
            assert nav.jump_exceeds(ratio, bucket, steps) is expected, (bucket, steps, offset)
            assert nav.jump_exceeds(1 / ratio, bucket, steps) is expected, (bucket, steps, offset)


def test_jump_decision_undecided_within_the_precision_limit_is_fail_closed(monkeypatch):
    # Nur 5 Stellen: 1e-8 unter der Schranke ist nicht entscheidbar -> Sprung.
    monkeypatch.setattr(nav, "JUMP_DECIMAL_PRECISIONS", (5,))
    with localcontext() as ctx:
        ctx.prec = 60
        near = Fraction((_decimal_bound("0.06", 5) * (1 - Decimal("1e-8"))).quantize(Decimal(10) ** -30))
    assert nav.jump_exceeds(near, "bonds", 5) is True
    monkeypatch.setattr(nav, "JUMP_DECIMAL_PRECISIONS", (60,))
    assert nav.jump_exceeds(near, "bonds", 5) is False


def test_overlap_checks_provenance_per_row(env):
    # C-H343-04-Muster: Herkunft je Zeile, nicht nur je Reihe. Ein gespeicherter
    # Wert anderer Herkunft wird beim Verlaengern nie als «gleich» bestaetigt.
    call, factory = env
    import_ok(call, body(rows_from([(D1, "100.00"), (D2, "100.00")])))
    with factory() as db:
        point = db.query(FundNavPoint).filter(FundNavPoint.nav_date == D1).one()
        point.source = "Altbestand, andere Quelle"
        db.commit()
    report = dry(call, body(rows_from([(D1, "100.00"), (D2, "100.00"), (D3, "100.00")])))
    assert codes(report, "error") == ["NAV_OVERLAP_OTHER_SOURCE"]
    issue = report["issues"][0]
    assert issue["date"] == D1 and "Altbestand, andere Quelle" in issue["message"]
    assert "NAV_" not in issue["message"]
    same = dry(call, body(rows_from([(D2, "100.00"), (D3, "100.00")])))
    assert same["ok"] is True and same["summary"]["unchanged"] == 1


def test_distribution_explains_the_drop_and_reason_confirms_a_real_jump(env):
    call, _ = env
    explained = dry(call, body(rows_from([(D1, "100.00"), (D2, "90.00", "10.00")])))
    assert explained["ok"] is True and codes(explained, "note") == ["NAV_JUMP_EXPLAINED"]
    confirmed = dry(call, body(rows_from([(D1, "100.00"), (D2, "110.00", None, "Rückgabe Sacheinlage 08.03.")])))
    assert confirmed["ok"] is True and codes(confirmed, "note") == ["NAV_JUMP_CONFIRMED"]
    assert "Rückgabe Sacheinlage" in confirmed["issues"][0]["message"]
    unused = dry(call, body(rows_from([(D1, "100.00"), (D2, "101.00", None, "Begründung ohne Sprung")])))
    assert codes(unused, "error") == ["NAV_JUMP_REASON_UNUSED"]
    # Ausschuettung erklaert nur ihren Betrag: 100 -> 80 mit 10 ist -10 %
    partial = dry(call, body(rows_from([(D1, "100.00"), (D2, "80.00", "10.00")])))
    assert codes(partial, "error") == ["NAV_JUMP_UNEXPLAINED"]


def test_distribution_rules_basis_and_ex_date(env):
    call, _ = env
    on_tr = dry(call, body(rows_from([(D1, "100"), (D2, "99", "1")]), return_basis="TR"))  # ausdruecklich TR
    assert codes(on_tr, "error") == ["NAV_DISTRIBUTION_ON_TR"]
    first = dry(call, body(rows_from([(D1, "100", "1")])))
    assert codes(first, "error") == ["NAV_DISTRIBUTION_WITHOUT_PREVIOUS"]
    too_big = dry(call, body(rows_from([(D1, "100.00"), (D2, "1.00", "100.00")])))
    assert codes(too_big, "error") == ["NAV_DISTRIBUTION_NOT_BELOW_NAV"]
    ex_ok = dry(call, body([{"date": D1, "nav": "100"}, {"date": D2, "nav": "99", "distribution": "1",
                                                         "ex_date": D2}]))
    assert ex_ok["ok"] is True
    ex_bad = dry(call, body([{"date": D1, "nav": "100"}, {"date": D2, "nav": "99", "distribution": "1",
                                                          "ex_date": D1}]))
    assert codes(ex_bad, "error") == ["NAV_BODY_INVALID"] and "Ex-Tag" in ex_bad["issues"][0]["message"]
    basis_missing = dry(call, {k: v for k, v in body(rows_from([(D1, "100")])).items() if k != "return_basis"})
    assert codes(basis_missing, "error") == ["NAV_BODY_INVALID"] and "return_basis" in basis_missing["issues"][0]["message"]
    tr = dry(call, body(rows_from([(D1, "100")]), return_basis="TR"))
    assert tr["ok"] is True and tr["total_return"]["admissible"] is True


# ---------------------------------------------------------------------------
# Ueberschneidung, Verlaengern, Ersetzen
# ---------------------------------------------------------------------------
def test_extend_with_same_provenance_within_one_bp(env):
    call, factory = env
    import_ok(call, body(rows_from([(D1, "100.00"), (D2, "100.00")])))
    within = dry(call, body(rows_from([(D2, "100.010"), (D3, "100.20")])))
    assert within["ok"] is True and within["mode"] == "extend", within["issues"]
    assert within["summary"]["added"] == 1 and within["summary"]["unchanged"] == 1
    assert codes(within, "note") == ["NAV_OVERLAP_SAME"]
    above = dry(call, body(rows_from([(D2, "100.011"), (D3, "100.20")])))
    assert codes(above, "error") == ["NAV_OVERLAP_DIFFERS"]
    assert "+1.10 bp" in above["issues"][0]["message"]
    below = dry(call, body(rows_from([(D2, "99.990"), (D3, "100.20")])))
    assert below["ok"] is True
    below2 = dry(call, body(rows_from([(D2, "99.989"), (D3, "100.20")])))
    assert codes(below2, "error") == ["NAV_OVERLAP_DIFFERS"]
    # Verlaengern behaelt den gespeicherten Wert
    import_ok(call, body(rows_from([(D2, "100.010"), (D3, "100.20")])))
    with factory() as db:
        assert [p.nav_text for p in db.query(FundNavPoint).order_by(FundNavPoint.nav_date)] == ["100.00", "100.00",
                                                                                                "100.20"]
    nothing = dry(call, body(rows_from([(D2, "100.00")])))
    assert nothing["mode"] == "unchanged" and nothing["message"].startswith("Alle Werte sind bereits gespeichert")


def test_other_provenance_needs_replace_with_four_eyes_and_audit_trail(env):
    call, factory = env
    first, _ = import_ok(call, body(rows_from([(D1, "100.00"), (D2, "100.00"), (D3, "100.00")])))
    other = body(rows_from([(D2, "101.00")]), source="Depotbank, Tagesbericht")
    report = dry(call, other)
    assert codes(report, "error") == ["NAV_SERIES_METADATA_DIFFERS"] and "Herkunft" in report["issues"][0]["message"]
    diff = dry(call, body(rows_from([(D2, "101.00")])))
    assert codes(diff, "error") == ["NAV_OVERLAP_DIFFERS"]
    window = dry(call, body(rows_from([(D2, "101.00")]), mode="replace"))
    assert window["ok"] is True and window["mode"] == "replace"
    assert (window["summary"]["changed"], window["summary"]["removed"]) == (1, 0)
    full = dry(call, dict(other, mode="replace"))
    assert full["ok"] is True and full["summary"]["removed"] == 2  # ganze Reihe ersetzt
    staged = stage(call, dict(other, mode="replace"))
    assert staged.status_code == 201, staged.text
    with factory() as db:  # vor der Freigabe unveraendert
        assert db.query(FundNavPoint).count() == 3
    same = approve(call, staged.json(), uid="adm-a")
    assert same.status_code == 403 and same.json()["detail"]["reason_code"] == "DUAL_CONTROL_SAME_PERSON"
    done = approve(call, staged.json())
    assert done.status_code == 200, done.text
    with factory() as db:
        points = db.query(FundNavPoint).all()
        assert [(p.nav_date, p.nav_text, p.source, p.submitted_by, p.approved_by) for p in points] == [
            (D2, "101.00", "Depotbank, Tagesbericht", "adm-a", "adm-b")]
        audit = db.query(AuditLog).filter(AuditLog.table_name == "fund_nav_series",
                                          AuditLog.action == "REPLACE").one()
        series = db.query(FundNavSeries).one()
    assert audit.action == "REPLACE" and audit.user_id == "adm-b"
    assert audit.old_value == f"state={first['series_state_after']}"
    assert f"state={series.state_sha256}" in audit.new_value
    assert "eingereicht von adm-a" in audit.new_value and "freigegeben von adm-b" in audit.new_value


def test_approval_is_bound_to_the_state_at_submission(env):
    call, factory = env
    import_ok(call, body(rows_from([(D1, "100.00")])))
    one = stage(call, body(rows_from([(D2, "100.10")])))
    two = stage(call, body(rows_from([(D2, "100.20")]), mode="replace"))
    assert one.status_code == two.status_code == 201
    assert approve(call, one.json()).status_code == 200
    late = approve(call, two.json())
    assert late.status_code == 409
    assert late.json()["detail"]["reason_code"] in ("DUAL_CONTROL_STATE_CHANGED", "NAV_BATCH_STATE_CHANGED")
    with factory() as db:
        assert [p.nav_text for p in db.query(FundNavPoint).order_by(FundNavPoint.nav_date)] == ["100.00", "100.10"]
    listed = call("adm-a", "GET", "/nav-history/v1/imports").json()["items"]
    assert sorted(i["status"] for i in listed) == ["applied", "applied", "staged"]


def test_reject_leaves_the_series_untouched(env):
    call, factory = env
    staged = stage(call, body(rows_from([(D1, "100.00")]))).json()
    rejected = call("adm-b", "POST", f"/admin/dual-control/requests/{staged['dual_control_request_id']}/reject")
    assert rejected.status_code == 200
    with factory() as db:
        assert db.query(FundNavSeries).count() == 0 and db.query(FundNavPoint).count() == 0
    item = call("adm-a", "GET", f"/nav-history/v1/imports/{staged['id']}").json()
    assert item["status"] == "rejected"


def test_second_request_for_a_batch_cannot_bypass_the_submitter_rule(env):
    call, factory = env
    staged = stage(call, body(rows_from([(D1, "100.00")]))).json()
    # Person B stellt einen zweiten Antrag zum Auftrag von A; A gibt frei.
    second = call("adm-b", "POST", "/admin/dual-control/requests",
                  {"action": "nav_history_import", "params": {"batch_id": staged["id"]}})
    assert second.status_code == 201, second.text
    bypass = call("adm-a", "POST", f"/admin/dual-control/requests/{second.json()['id']}/approve")
    # nur der beim Einreichen erzeugte Antrag schreibt
    assert bypass.status_code == 409, bypass.text
    assert bypass.json()["detail"]["reason_code"] == "NAV_BATCH_STATE_CHANGED"
    with factory() as db:
        assert db.query(FundNavPoint).count() == 0


def test_invalid_batch_is_never_staged(env):
    call, factory = env
    response = stage(call, body(rows_from([(D1, "100.00"), (D2, "0")])))
    assert response.status_code == 422
    problem = response.json()["detail"]
    assert problem["reason_code"] == "NAV_IMPORT_INVALID" and problem["report"]["summary"]["errors"] == 1
    with factory() as db:
        assert db.query(FundNavImportBatch).count() == 0


# ---------------------------------------------------------------------------
# Mandanten, Rollen, Grenzen
# ---------------------------------------------------------------------------
def test_two_tenants_same_isin_are_separate_and_invisible_to_each_other(env):
    call, factory = env
    a, _ = import_ok(call, body(rows_from([(D1, "100.00")])))
    b, _ = import_ok(call, body(rows_from([(D1, "200.00")])), submit="adm-x", approver="adm-y")
    with factory() as db:
        series = {s.tenant_id: s for s in db.query(FundNavSeries).all()}
        assert series["t-a"].isin == series["t-b"].isin == ISIN
        assert series["t-a"].product_id == "p-a" and series["t-b"].product_id == "p-b"
        assert nav.read_nav_series(db, "t-b", series_id=series["t-a"].id) is None
    sid_a = series["t-a"].id
    for path in (f"/nav-history/v1/series/{sid_a}", f"/nav-history/v1/series/{sid_a}/export.csv",
                 f"/nav-history/v1/imports/{a['id']}"):
        response = call("adm-x", "GET", path)
        assert response.status_code == 404, path
        assert "t-a" not in response.text and "Firma" not in response.text
    assert [s["id"] for s in call("adm-x", "GET", "/nav-history/v1/series").json()["items"]] == [series["t-b"].id]
    # Freigabe ueber Mandantengrenzen: abgelehnt
    other = stage(call, body(rows_from([(D2, "100.10")]))).json()
    cross = approve(call, other, uid="adm-x")
    assert cross.status_code in (403, 404)
    # Mandant im Auftrag wird nicht angenommen (nie aus dem Body)
    report = dry(call, dict(body(rows_from([(D1, "100")])), tenant_id="t-b"))
    assert codes(report, "error") == ["NAV_BODY_INVALID"] and "tenant_id" in report["issues"][0]["message"]


def test_share_class_of_another_tenant_is_unknown_with_a_neutral_message(env):
    call, factory = env
    with factory() as db:
        db.add(_product("p-only-b", "t-b", isin="US0378331005"))
        db.commit()
    report = dry(call, body(rows_from([(D1, "100")]), share_class={"isin": "US0378331005"}))
    assert codes(report, "error") == ["NAV_SHARE_CLASS_UNKNOWN"]
    assert "Mandant" not in report["issues"][0]["message"] and "Firma" not in report["issues"][0]["message"]


def test_roles(env):
    call, _ = env
    payload = body(rows_from([(D1, "100")]))
    assert call("adv", "POST", "/nav-history/v1/dry-run", payload).status_code == 403
    # Alle Wege der NAV-Historie nur Firmen-Admin (wie Administration > NAV-Historie).
    assert call("pm", "POST", "/nav-history/v1/dry-run", payload).status_code == 403
    assert call("pm", "GET", "/nav-history/v1/template.csv").status_code == 403
    assert call("pm", "GET", "/nav-history/v1/series").status_code == 403
    assert stage(call, payload, uid="pm").status_code == 403
    assert call("adm-a", "POST", "/nav-history/v1/dry-run", payload).status_code == 200
    assert call(None, "POST", "/nav-history/v1/dry-run", payload).status_code == 401
    assert call("adv", "GET", "/nav-history/v1/series").status_code == 403


def test_size_limits(env, monkeypatch):
    call, factory = env
    monkeypatch.setattr(nav, "MAX_ROWS", 3)
    many = call("adm-a", "POST", "/nav-history/v1/dry-run",
                           body(rows_from([(D1, "1"), (D2, "1"), (D3, "1"), ("2022-03-10", "1")])))
    assert many.status_code == 413 and many.json()["detail"]["reason_code"] == "NAV_TOO_MANY_ROWS"
    monkeypatch.setattr(nav, "MAX_PAYLOAD_BYTES", 500)
    big = call("adm-a", "POST", "/nav-history/v1/dry-run", raw=b"{" + b" " * 600 + b"}")
    assert big.status_code == 413 and big.json()["detail"]["reason_code"] == "NAV_PAYLOAD_TOO_LARGE"
    staged = stage(call, body(rows_from([(D1, "1")]), source="x" * 300))
    assert staged.status_code in (413, 422)
    with factory() as db:
        assert db.query(FundNavImportBatch).count() == 0


def test_rate_limit_per_person(env, monkeypatch):
    call, _ = env
    monkeypatch.setattr(nav, "RATE_LIMIT_PER_MINUTE", 2)
    payload = body(rows_from([(D1, "100")]))
    statuses = [call("adm-a", "POST", "/nav-history/v1/dry-run", payload).status_code for _ in range(3)]
    assert statuses[:2] == [200, 200]
    if statuses[2] != 429:  # Minutenwechsel zwischen den Aufrufen
        statuses.append(call("adm-a", "POST", "/nav-history/v1/dry-run", payload).status_code)
        statuses.append(call("adm-a", "POST", "/nav-history/v1/dry-run", payload).status_code)
    limited = call("adm-a", "POST", "/nav-history/v1/dry-run", payload)
    assert limited.status_code == 429 and limited.json()["detail"]["reason_code"] == "NAV_RATE_LIMITED"
    assert int(limited.headers["Retry-After"]) >= 1
    assert call("adm-b", "POST", "/nav-history/v1/dry-run", payload).status_code == 200


def test_idempotency_key(env):
    call, factory = env
    payload = body(rows_from([(D1, "100")]))
    missing = call("adm-a", "POST", "/nav-history/v1/imports", payload)
    assert missing.status_code == 400 and missing.json()["detail"]["reason_code"] == "NAV_IDEMPOTENCY_KEY_MISSING"
    first = stage(call, payload, key="same-key-01")
    again = stage(call, payload, key="same-key-01")
    assert (first.status_code, again.status_code) == (201, 200)
    assert again.headers["Idempotent-Replayed"] == "true" and again.json()["id"] == first.json()["id"]
    conflict = stage(call, body(rows_from([(D1, "101")])), key="same-key-01")
    assert conflict.status_code == 409 and conflict.json()["detail"]["reason_code"] == "NAV_IDEMPOTENCY_CONFLICT"
    # gleicher Schluessel in einer anderen Firma ist ein eigener Auftrag
    assert stage(call, payload, uid="adm-x", key="same-key-01").status_code == 201
    with factory() as db:
        assert db.query(FundNavImportBatch).count() == 2


# ---------------------------------------------------------------------------
# CSV, Export, Reimport, Injection
# ---------------------------------------------------------------------------
def _csv_call(call, path, metadata, data, uid="adm-a", key=None):
    headers = {"Idempotency-Key": key} if key else None
    return call(uid, "POST", path, files={"file": ("nav.csv", data, "text/csv")},
                data={"metadata": json.dumps(metadata)}, headers=headers)


def _meta(**over):
    out = body([])
    out.pop("rows")
    out.update(over)
    return out


def test_csv_template_and_parsing(env):
    call, _ = env
    template = call("adm-a", "GET", "/nav-history/v1/template.csv")
    assert template.status_code == 200 and template.content == b"date;nav;distribution;ex_date;jump_reason\n"
    ok = _csv_call(call, "/nav-history/v1/dry-run/csv", _meta(return_basis="PR", distributions_complete=True),
                   "\ufeffdate;nav;distribution;ex_date;jump_reason\r\n2022-03-07;100.00;;;\r\n\r\n"
                   "2022-03-08;99.50;0.40;;\r\n".encode())
    assert ok.status_code == 200 and ok.json()["ok"] is True, ok.text
    comma = _csv_call(call, "/nav-history/v1/dry-run/csv", _meta(),
                      b"date,nav,distribution,ex_date,jump_reason\n2022-03-07,100.00,,,\n")
    assert comma.json()["ok"] is True
    apostrophe = _csv_call(call, "/nav-history/v1/dry-run/csv", _meta(),
                           b"date;nav;distribution;ex_date;jump_reason\n2022-03-07;1'000.00;;;\n")
    assert codes(apostrophe.json(), "error") == ["NAV_VALUE_FORMAT"]
    decimal_comma = _csv_call(call, "/nav-history/v1/dry-run/csv", _meta(),
                              b"date;nav;distribution;ex_date;jump_reason\n2022-03-07;100,25;;;\n")
    assert codes(decimal_comma.json(), "error") == ["NAV_VALUE_FORMAT"]
    columns = _csv_call(call, "/nav-history/v1/dry-run/csv", _meta(),
                        b"date;nav;distribution;ex_date;jump_reason\n2022-03-07;100;;\n")
    assert codes(columns.json(), "error") == ["NAV_CSV_COLUMNS"]
    header = _csv_call(call, "/nav-history/v1/dry-run/csv", _meta(), b"Datum;NAV\n2022-03-07;100\n")
    assert header.status_code == 422 and header.json()["detail"]["reason_code"] == "NAV_CSV_HEADER"
    latin = _csv_call(call, "/nav-history/v1/dry-run/csv", _meta(),
                      "date;nav;distribution;ex_date;jump_reason\n2022-03-07;100;;;Rückgabe\n".encode("latin-1"))
    assert latin.status_code == 422 and latin.json()["detail"]["reason_code"] == "NAV_CSV_ENCODING"


@pytest.mark.parametrize("text", ["=HYPERLINK(\"x\")", "+1", "-1", "@SUM(A1)", "\tx"])
def test_formula_texts_are_rejected_on_import_and_escaped_on_export(env, text):
    call, _ = env
    # A1184c-03: ein Steuerzeichen (Tab) ist auch am Anfang CONTROL; abgelehnt bleibt es.
    want = "NAV_TEXT_CONTROL" if text.startswith("\t") else "NAV_TEXT_FORMULA"
    report = dry(call, body(rows_from([(D1, "100.00"), (D2, "110.00", None, text)])))
    assert want in codes(report, "error")
    assert want in codes(dry(call, body(rows_from([(D1, "100")]), source=text)), "error")
    assert nav.csv_cell(text) == "'" + text
    assert nav.csv_cell("Sacheinlage") == "Sacheinlage"


def test_export_reimport_is_bit_identical(env):
    call, factory = env
    rows, _ = fixture_rows()
    rows[100]["jump_reason"] = None
    import_ok(call, body(rows))
    with factory() as db:
        series = db.query(FundNavSeries).filter(FundNavSeries.tenant_id == "t-a").one()
    exported = call("adm-a", "GET", f"/nav-history/v1/series/{series.id}/export.csv")
    assert exported.status_code == 200
    data = exported.content
    assert data.startswith(b"date;nav;distribution;ex_date;jump_reason\n2022-03-07;71.69;;;\n")
    assert b"\r" not in data and not data.startswith(b"\xef\xbb\xbf")
    assert b"2022-08-10;66.49;0.68;;\n" in data
    assert exported.headers["X-Series-State"] == series.state_sha256
    meta = call("adm-a", "GET", f"/nav-history/v1/series/{series.id}").json()["metadata"]
    same = _csv_call(call, "/nav-history/v1/dry-run/csv", meta, data).json()
    assert same["mode"] == "unchanged" and same["series_state_after"] == series.state_sha256
    # Reimport in die andere Firma (gleiche ISIN) -> gleicher Pruefwert, gleicher Export
    staged = _csv_call(call, "/nav-history/v1/imports/csv", meta, data, uid="adm-x", key="reimport-0001")
    assert staged.status_code == 201, staged.text
    assert approve(call, staged.json(), uid="adm-y").status_code == 200
    with factory() as db:
        other = db.query(FundNavSeries).filter(FundNavSeries.tenant_id == "t-b").one()
    assert other.state_sha256 == series.state_sha256
    assert call("adm-x", "GET", f"/nav-history/v1/series/{other.id}/export.csv").content == data
    parsed = list(csv.reader(io.StringIO(data.decode()), delimiter=";"))
    assert len(parsed) == 218


# ---------------------------------------------------------------------------
# Pruefspur, Lesefunktion, Schnittstellenbeschreibung
# ---------------------------------------------------------------------------
def test_audit_trail_names_both_persons_and_state_hashes(env):
    call, factory = env
    staged, done = import_ok(call, body(rows_from([(D1, "100.00"), (D2, "100.10")])))
    with factory() as db:
        rows = db.query(AuditLog).filter(AuditLog.table_name.in_(["fund_nav_import_batches", "fund_nav_series"])) \
            .order_by(AuditLog.sequence).all()
        series = db.query(FundNavSeries).one()
    assert [(r.table_name, r.action, r.user_id) for r in rows] == [
        ("fund_nav_import_batches", "CREATE", "adm-a"), ("fund_nav_series", "APPROVE", "adm-b")]
    assert rows[0].old_value == "state=-" and f"state={staged['series_state_after']}" in rows[0].new_value
    assert rows[1].old_value == "state=-" and f"state={series.state_sha256}" in rows[1].new_value
    assert "eingereicht von adm-a" in rows[1].new_value and "freigegeben von adm-b" in rows[1].new_value
    assert done["result"]["series_state"] == series.state_sha256 == staged["series_state_after"]
    listed = call("adm-b", "GET", f"/nav-history/v1/imports/{staged['id']}").json()
    assert (listed["submitted_by"], listed["decided_by"]) == ("adm-a", "adm-b")
    assert (listed["submitted_by_name"], listed["decided_by_name"]) == ("Person adm-a", "Person adm-b")


def test_read_function_carries_provenance_for_package_7(env):
    call, factory = env
    staged, _ = import_ok(call, body(rows_from([("2022-12-29", "100.00"), ("2022-12-30", "100.10")]),
                                     valuation_calendars=[SIX, dict(DAYS, valid_from="2022-12-31")]))
    with factory() as db:
        view = nav.read_nav_series(db, "t-a", product_id="p-a")
        with pytest.raises(ValueError):
            nav.read_nav_series(db, "", product_id="p-a")
    point = view.points[-1]
    assert (point.source, point.batch_id, point.submitted_by, point.approved_by) == (
        "Fondsleitung, Monatsreporting", staged["id"], "adm-a", "adm-b")
    assert point.nav == Fraction(1001, 10)
    six = series_calendar(view.calendar_source(date(2022, 12, 30)))
    assert six.calendar == "XSWX"
    days = series_calendar(view.calendar_source(date(2023, 1, 2)))
    assert (days.calendar, days.reference, days.valid_from) == (
        "NAV-CAL:CALENDAR_DAYS", DAYS["reference"], date(2022, 12, 31))
    assert view.calendar_source(date(2019, 1, 1)) is None


def test_openapi_documents_the_versioned_interface(env):
    call, _ = env
    schema = call("adm-a", "GET", "/openapi.json").json()
    paths = schema["paths"]
    for path in ("/nav-history/v1/dry-run", "/nav-history/v1/dry-run/csv", "/nav-history/v1/imports",
                 "/nav-history/v1/imports/csv", "/nav-history/v1/template.csv",
                 "/nav-history/v1/series/{series_id}/export.csv"):
        assert path in paths, path
    request = paths["/nav-history/v1/imports"]["post"]
    assert request["requestBody"]["content"]["application/json"]["schema"]["required"][-1] == "rows"
    assert any(p["name"] == "Idempotency-Key" and p["required"] for p in request["parameters"])


def test_messages_are_plain_german_without_internal_codes(env):
    from core.customer_terms import NAV_IMPORT_MESSAGES

    for code, text in NAV_IMPORT_MESSAGES.items():
        assert "NAV_" not in text and "ß" not in text, code
