"""PK-36 (H-361 Paket 7, H-328 P0-2b): eigene Fonds im Backtest und im
Performancevergleich des Depot-Checks.

Befund (vor dem Fix): Eine Position der Soll-Strategie mit eigenem Fonds und
freigegebener NAV-Reihe (D1-6, #1184) rechnete im Backtest mit der Ersatzreihe
ihrer Anlageklasse; die Reihe wurde nirgends gelesen, die Herkunft nirgends
genannt.

Vertrag (Codex H-356 «Paket 7»):
* Jahresrendite der Position = Gesamtrendite der Fondsreihe zwischen den
  letzten Bewertungstagen zweier Jahre, Ausschuettung am Ex-Tag zum NAV
  wiederangelegt, Fremdwaehrung mit dem beobachteten Kurs dieser Tage;
* Fassung gebunden (Reihe, Version, Pruefwerte, Freigabe), Wissensstand
  ``known_at`` getrennt vom Stichtag, spaeter ersetzte Reihe sperrt;
* Ersatzreihe nur ausdruecklich und je Jahr deklariert (vor dem ersten
  Fondswert, Mindestabdeckung drei volle Jahre), sonst Sperre;
* PR ohne bestaetigte Ausschuettungen: keine Gesamtrendite, Sperre;
* nur Reihen des eigenen Mandanten.

Alle Tests am festen Datum 02.01.2027 (Lehre H-355); Orakel unabhaengig mit
``Fraction`` und der unabhaengigen Kalenderreferenz.
"""
from __future__ import annotations

import datetime
import json
import re
import uuid
from datetime import date
from fractions import Fraction
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import configure_mappers, sessionmaker

from database import Base
from models import (  # noqa: F401
    allocation, clients, mandates, nav_history, profiling, review, snapshots, tenant, users, wealth,
)

configure_mappers()

from core.reason_codes import ReasonCode  # noqa: E402
from models.allocation import OptimizerPolicy, TargetAllocation  # noqa: E402
from models.clients import Client  # noqa: E402
from models.mandates import Mandate  # noqa: E402
from models.nav_history import (  # noqa: E402
    FundNavCalendarPeriod, FundNavImportBatch, FundNavPoint, FundNavSeries,
)
from models.review import Product, RecommendationPosition, RecommendationRun  # noqa: E402
from models.snapshots import AssetClassAnnualReturn, AssetClassFxHistory  # noqa: E402
from models.tenant import Tenant  # noqa: E402
from models.users import User  # noqa: E402
from services.backtest_strategy import run_strategy_backtest  # noqa: E402
from services.fund_nav_series import read_fund_series  # noqa: E402

BACKEND = Path(__file__).resolve().parents[1]
REFERENCE = json.loads((BACKEND / "tests" / "fixtures" / "trading_calendar_reference_2000_2030.json")
                       .read_text("utf-8"))
CLOSED = {mic: {date.fromisoformat(d) for d in days} for mic, days in REFERENCE["closed_weekdays"].items()}
TODAY = date(2027, 1, 2)
T0 = "2027-01-02T08:00:00.000Z"
DE = ("Aktien", "Obligationen", "Immobilien", "Alternative", "Liquiditaet")
# Nicht neutrale Gewichte: Obligationen 40 %, davon der Fonds 3/4 (30 %).
SOLL = {"equities": 5500, "bonds": 4000, "real_estate": 0, "alternatives": 0, "liquidity": 500}
CLASS_BPS = {"Aktien": 700, "Obligationen": 150, "Immobilien": 0, "Alternative": 0, "Liquiditaet": 30}
YEARS = (2019, 2020, 2021, 2022, 2023)
NAMES = {"p-fund": "Hausfonds Obligationen USD", "p-other": "Obligationenfonds CHF", "p-eq": "Aktienfonds Welt",
         "p-liq": "Geldmarktfonds CHF", "p-foreign": "Fremdfonds"}
INTERNAL_CODE = re.compile(r"[A-Z]{2,}_[A-Z0-9_]{3,}")
ISO_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


def last_session(mic: str, year: int) -> date:
    """Letzter Handelstag laut unabhaengiger Referenz (nicht ueber das Produkt)."""
    d = date(year, 12, 31)
    while d.weekday() >= 5 or d in CLOSED[mic]:
        d -= datetime.timedelta(days=1)
    return d


@pytest.fixture()
def sf(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'pk36.db'}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    factory = sessionmaker(autocommit=False, autoflush=False, expire_on_commit=False, bind=engine)
    with factory() as s:
        for tid in ("t-a", "t-b", "main"):
            s.add(Tenant(id=tid, display_name=f"Firma {tid}", slug=tid, created_at=T0, updated_at=T0))
        s.add(User(id="adv", tenant_id="t-a", username="adv", password_hash="h", full_name="A", role="advisor",
                   is_active=1, created_at=T0, updated_at=T0))
        for pid, tid, cls, ccy in (("p-fund", "t-a", "Obligationen", "USD"), ("p-other", "t-a", "Obligationen", "CHF"),
                                   ("p-eq", "t-a", "Aktien", "CHF"), ("p-liq", "t-a", "Liquidität", "CHF"),
                                   ("p-foreign", "t-b", "Obligationen", "USD")):
            s.add(Product(id=pid, tenant_id=tid, isin=None, product_name=NAMES[pid], product_type="Fonds",
                          asset_class=cls, currency=ccy, is_active=1, created_at=T0, updated_at=T0))
        s.commit()
    yield factory
    engine.dispose()


def _mandate(sf, *, positions=(("p-fund", 3000), ("p-other", 1000), ("p-eq", 5500), ("p-liq", 500)),
             tenant="t-a", base_currency="CHF", weights=SOLL):
    sfx = uuid.uuid4().hex[:6]
    cid, mid, pid, ta_id, run_id = (str(uuid.uuid4()) for _ in range(5))
    bands = {f"band_{b}_{k}_bps": v for b in SOLL for k, v in (("min", 0), ("max", 10000))}
    with sf() as s:
        s.add(Client(id=cid, client_number=f"C-{sfx}", first_name="T", last_name="F", advisor_id="adv",
                     created_at=T0, updated_at=T0))
        s.add(Mandate(id=mid, client_id=cid, tenant_id=tenant, mandate_number=f"M-{sfx}",
                      mandate_type="Anlageberatung", opened_at=T0, base_currency=base_currency,
                      created_at=T0, updated_at=T0))
        s.add(OptimizerPolicy(id=pid, policy_name="T", version=1, is_current=1, valid_from=T0,
                              optimizer_engine="goal_based_v1", max_real_estate_bps=2000, max_alternatives_bps=1000,
                              min_liquidity_bps=0, created_by="adv", created_at=T0, updated_at=T0))
        s.add(TargetAllocation(id=ta_id, mandate_id=mid, version=1, is_current=1,
                               **{f"target_{b}_bps": v for b, v in weights.items()}, **bands,
                               advisory_wealth_at_generation_rappen=100_000_00, policy_id=pid, set_by="adv",
                               set_at=T0, created_at=T0, updated_at=T0))
        s.add(RecommendationRun(id=run_id, tenant_id=tenant, mandate_id=mid, client_id=cid,
                                target_allocation_id=ta_id, policy_id=pid, run_type="initial",
                                result_status="Final", created_by="adv", created_at=T0, updated_at=T0))
        s.flush()
        for product_id, w in positions:
            s.add(RecommendationPosition(id=str(uuid.uuid4()), tenant_id=tenant, run_id=run_id,
                                         product_id=product_id, target_weight_bps=w, created_at=T0, updated_at=T0))
        s.commit()
    return mid


def _classes(sf, years=YEARS, bps=CLASS_BPS):
    with sf() as s:
        for y in years:
            for de in DE:
                s.add(AssetClassAnnualReturn(id=str(uuid.uuid4()), year=y, asset_class=de, sub_asset_class=None,
                                             return_bps=bps[de] + (y - 2018) * 7, source="test",
                                             return_currency="CHF", return_basis="TR",
                                             calendar_version="ares-trading-calendar/test",
                                             created_at=T0, updated_at=T0))
        s.commit()


# A1201b P2-1: Kurse zaehlen zum Wissensstand nur, wenn sie bis dahin erfasst
# waren -- die Testkurse sind vor allen Freigaben erfasst.
FX_T = "2025-12-01T08:00:00.000Z"


def _fx(sf, currency, points, *, observation="observed", source="backfill:t", created_at=FX_T, updated_at=None):
    with sf() as s:
        for day, rate in points:
            s.add(AssetClassFxHistory(id=str(uuid.uuid4()), currency=currency, price_date=str(day),
                                      rate_to_chf_x10000=rate, source=source, observation=observation,
                                      created_at=created_at, updated_at=updated_at or created_at))
        s.commit()


def _micros(text: str) -> int:
    return int(Fraction(text) * 1_000_000)


def _batch(sf, *, tenant, product, series_id, rows, mode, decided_at, basis="PR", complete=True, ccy="USD",
           calendar="XNYS", valid_from="2000-01-01", replace=False):
    """Freigegebener Auftrag wie vom Import geschrieben (Zustand, Version,
    Angaben im kanonischen Inhalt); ``replace`` loescht die alten Werte."""
    batch_id = str(uuid.uuid4())
    state = uuid.uuid4().hex + uuid.uuid4().hex
    payload = {"currency": ccy, "nav_frequency": "daily", "return_basis": basis, "source": "Fondsleitung",
               "mode": mode, **({"distributions_complete": complete} if complete is not None else {})}
    with sf() as s:
        series = s.get(FundNavSeries, series_id)
        if series is None:
            series = FundNavSeries(id=series_id, tenant_id=tenant, product_id=product, currency=ccy,
                                   nav_frequency="daily", return_basis=basis, source="Fondsleitung",
                                   distributions_complete=complete, state_sha256=state, version=1,
                                   created_at=decided_at, created_by="adm-b", updated_at=decided_at)
            s.add(series)
            s.add(FundNavCalendarPeriod(id=str(uuid.uuid4()), tenant_id=tenant, series_id=series_id,
                                        calendar=calendar, reference="Prospekt Ziff. 4", valid_from=valid_from,
                                        batch_id=batch_id))
        else:
            series.version = int(series.version) + 1
            series.state_sha256, series.distributions_complete = state, complete
            series.return_basis, series.updated_at = basis, decided_at
        if replace:
            s.query(FundNavPoint).filter(FundNavPoint.series_id == series_id).delete()
        for day, nav, dist in rows:
            s.add(FundNavPoint(id=str(uuid.uuid4()), tenant_id=tenant, series_id=series_id, nav_date=str(day),
                               nav_text=nav, nav_micros=_micros(nav), distribution_text=dist,
                               distribution_micros=_micros(dist) if dist else None,
                               distribution_ex_date=str(day) if dist else None, source="Fondsleitung",
                               batch_id=batch_id, submitted_by="adm-a", approved_by="adm-b", created_at=decided_at))
        s.add(FundNavImportBatch(id=batch_id, tenant_id=tenant, idempotency_key=batch_id, request_sha256="0" * 64,
                                 content_sha256="0" * 64, series_id=series_id, product_id=product, mode=mode,
                                 status="applied", series_state_after=state, row_count=len(rows),
                                 added_count=len(rows), changed_count=0, removed_count=0,
                                 payload=json.dumps(payload), report="{}", submitted_by="adm-a",
                                 submitted_at=decided_at, decided_by="adm-b", decided_at=decided_at))
        s.commit()
    return batch_id


# Fondsreihe USD (NYSE-Kalender): Jahresendwerte 2018-2023 und ein Ex-Tag 2021.
EX_DAY = date(2021, 6, 15)
NAV_YE = {2018: "100.00", 2019: "104.30", 2020: "109.85", 2021: "106.10", 2022: "95.42", 2023: "99.07"}
EX_NAV, EX_DIST = "107.20", "2.35"
FX_USD = {2018: 9840, 2019: 9682, 2020: 8836, 2021: 9123, 2022: 9251, 2023: 8414}


def _fund_rows(years=range(2018, 2024)):
    rows = []
    for y in years:
        if y == 2021:
            rows.append((EX_DAY, EX_NAV, EX_DIST))
        rows.append((last_session("XNYS", y), NAV_YE[y], None))
    return rows


def _seed_fund(sf, *, tenant="t-a", product="p-fund", years=range(2018, 2024), **kw):
    series_id = kw.pop("series_id", f"s-{product}")
    return series_id, _batch(sf, tenant=tenant, product=product, series_id=series_id, rows=_fund_rows(years),
                             mode="create", decided_at=kw.pop("decided_at", "2026-12-20T09:15:00.000Z"), **kw)


def _seed_fx(sf, years=range(2018, 2024)):
    _fx(sf, "USD", [(last_session("XNYS", y), FX_USD[y]) for y in years])


def _run(sf, mid, **kw):
    with sf() as s:
        return run_strategy_backtest(s, s.get(Mandate, mid), **kw)


def _oracle_fund_returns() -> dict[int, Fraction]:
    """Unabhaengig: TR je Kalenderjahr in CHF, Reinvestition am Ex-Tag."""
    out = {}
    for y in YEARS:
        growth = Fraction(NAV_YE[y]) / Fraction(NAV_YE[y - 1])
        if y == 2021:
            growth = (Fraction(EX_NAV) + Fraction(EX_DIST)) / Fraction(NAV_YE[2020]) * Fraction(NAV_YE[2021]) / Fraction(EX_NAV)
        out[y] = growth * Fraction(FX_USD[y], FX_USD[y - 1]) - 1
    return out


def _oracle_end_wealth(fund: dict[int, Fraction | None], start=100_000_00) -> Fraction:
    """Rebalanciert, ohne Kosten: jedes Jahr Summe Gewicht x Rendite."""
    wealth = Fraction(start)
    for y in YEARS:
        cls = {k: Fraction(CLASS_BPS[de] + (y - 2018) * 7, 10000) for k, de in
               zip(("equities", "bonds", "real_estate", "alternatives", "liquidity"), DE)}
        r_fund = fund.get(y)
        r = (Fraction(5500, 10000) * cls["equities"] + Fraction(500, 10000) * cls["liquidity"]
             + Fraction(1000, 10000) * cls["bonds"] + Fraction(3000, 10000) * (r_fund if r_fund is not None else cls["bonds"]))
        wealth *= 1 + r
    return wealth


def _end(res) -> int:
    return int(res["soll"]["rebalanced"]["wealth_path_rappen"][-1][1])


def _customer_texts(res) -> str:
    return json.dumps(res.get("fund_series_rows") or [], ensure_ascii=False) \
        + json.dumps(res.get("fund_metric_origin_rows") or [], ensure_ascii=False)


# ---------------------------------------------------------------------------
# Orakel
# ---------------------------------------------------------------------------
def test_fraction_oracle_fund_position_uses_nav_series_with_ex_day_reinvestment_and_fx(sf):
    _classes(sf)
    _seed_fund(sf)
    _seed_fx(sf)
    mid = _mandate(sf)
    res = _run(sf, mid)
    assert not res.get("blocked"), res.get("warnings")
    (item,) = res["fund_series"]
    oracle = _oracle_fund_returns()
    assert {int(y): Fraction(v) for y, v in item["returns_exact"].items()} == oracle
    assert item["status"] == "fund" and item["fund_years"] == list(YEARS) and item["proxy_years"] == []
    assert item["share_of_bucket"] == "3/4" and Fraction(item["weight_bps_exact"]) == 3000
    # Endwert: Orakel exakt, Pfad in Rappen (Rundung je Jahr hoechstens 1 Rappen).
    assert abs(_end(res) - round(_oracle_end_wealth(oracle))) <= 1
    # ... und messbar anders als mit der Ersatzreihe (der Befund vor dem Fix).
    assert abs(round(_oracle_end_wealth({})) - round(_oracle_end_wealth(oracle))) > 100_00
    # Bucketpfad: Sleeve zurueck im Bucket «bonds», Gewichte bleiben Bucketgewichte.
    assert res["soll"]["weights_bps"] == SOLL
    # Fassung gebunden.
    assert item["series_id"] == "s-p-fund" and item["version"] == 1 and len(item["state_sha256"]) == 64
    # A1201 P2-4: wirksamer Wissensstand = juengste gelesene Freigabe (nie null).
    assert item["approved_at"] == "2026-12-20T09:15:00.000Z" == item["known_at"]
    assert item["known_at_source"] == "latest_approval"
    assert item["valuation_days"]["2018"] == last_session("XNYS", 2018).isoformat()
    assert item["fx_used"][last_session("XNYS", 2023).isoformat()]["native"][1] == FX_USD[2023]


def test_without_own_fund_the_result_is_unchanged_and_carries_no_fund_fields(sf):
    _classes(sf)
    _seed_fx(sf)
    mid = _mandate(sf)
    res = _run(sf, mid)
    assert "fund_series" not in res and "fund_series_rows" not in res
    assert "fund_series" not in json.dumps(res.get("input_evidence") or {})
    assert abs(_end(res) - round(_oracle_end_wealth({}))) <= 1


def test_codex_oracle_public_bond_fund_reinvests_on_ex_day(sf):
    """Echte oeffentliche Reihe (D1-6-Fixture): 42'532'044 / 47'666'681."""
    data = json.loads((BACKEND / "tests" / "fixtures" / "nav" / "public_bond_fund_chf_p_2022.json")
                      .read_text("utf-8"))
    rows = [(date.fromisoformat(r["date"]), r["close"], r.get("dividend")) for r in data["rows"]]
    _batch(sf, tenant="t-a", product="p-other", series_id="s-pub", rows=rows, mode="create",
           decided_at="2026-12-27T10:00:00.000Z", ccy="CHF", calendar="XSWX")
    with sf() as s:
        snap = read_fund_series(s, "t-a", ["p-other"])["p-other"]
    levels = snap.levels()
    assert levels[date(2022, 3, 7)] == 1
    assert levels[date(2023, 1, 12)] == Fraction(42_532_044, 47_666_681)
    assert f"{float(levels[date(2023, 1, 12)] - 1) * 100:.10f}" == "-10.7719624951"
    # Reinvestition genau am Ex-Tag 10.08.2022 (0.68 zu 66.49).
    assert levels[date(2022, 8, 10)] / levels[date(2022, 8, 9)] == (Fraction("66.49") + Fraction("0.68")) / Fraction("67.36")
    # Im Backtest kein volles Kalenderjahr: ausdruecklich Ersatzreihe.
    _classes(sf)
    _seed_fx(sf)
    mid = _mandate(sf)
    res = _run(sf, mid, end_year=2022)
    (pub,) = res["fund_series"]
    assert pub["product_id"] == "p-other" and pub["years"]["2022"] == "proxy"
    assert pub["status"] == "proxy_short" and pub["data_years"] == [] and pub["fund_years"] == []
    assert "im Zeitraum kein volles Kalenderjahr mit Fondsdaten" in _customer_texts(res)
    # Bis 2023: der Wert per 29.12.2023 fehlt (Reihe endet 12.01.2023) -> Sperre.
    blocked = _run(sf, mid)["blocked"]
    assert blocked["cause"] == "stale" and blocked["year"] == 2023 and "12.01.2023" in blocked["message"]


def test_adjusted_total_return_series_is_not_compounded_again(sf):
    _batch(sf, tenant="t-a", product="p-other", series_id="s-tr", basis="TR", complete=None, ccy="CHF",
           calendar="XSWX", mode="create", decided_at="2026-12-27T10:00:00.000Z",
           rows=[(date(2022, 3, 7), "66.8364", None), (date(2022, 8, 10), "64.1000", None),
                 (date(2023, 1, 12), "59.6351", None)])
    with sf() as s:
        snap = read_fund_series(s, "t-a", ["p-other"])["p-other"]
    assert snap.total_return is True
    assert snap.levels()[date(2023, 1, 12)] == Fraction("59.6351") / Fraction("66.8364")


# ---------------------------------------------------------------------------
# Ersatzreihe nur deklariert, Mindestabdeckung
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("first_year,status", [(2020, "mixed"), (2021, "proxy_short"), (2018, "fund")])
def test_proxy_before_inception_is_declared_per_year_with_minimum_three_years(sf, first_year, status):
    _classes(sf)
    _seed_fund(sf, years=range(first_year, 2024))
    _seed_fx(sf)
    mid = _mandate(sf)
    res = _run(sf, mid)
    (item,) = res["fund_series"]
    data_years = [y for y in YEARS if y > first_year]
    assert item["data_years"] == data_years and item["status"] == status
    used = [] if len(data_years) < 3 else data_years
    assert item["fund_years"] == used
    assert item["years"] == {str(y): "fund" if y in used else "proxy" for y in YEARS}
    oracle = _oracle_fund_returns()
    assert abs(_end(res) - round(_oracle_end_wealth({y: oracle[y] for y in used}))) <= 1
    text = _customer_texts(res)
    if status == "mixed":
        assert item["method_change_year"] == 2021
        assert ("Fondsdaten ab 2021 (eigene NAV-Reihe, freigegeben am 20.12.2026), davor Ersatzreihe "
                "Anlageklasse (2019–2020); Methodenwechsel ab 2021") in text
    elif status == "proxy_short":
        assert "Fondsdaten erst ab 2022, das sind 2 von mindestens 3 vollen Kalenderjahren" in text
        # Ganz Ersatzreihe: Pfad wie ohne Fonds.
        assert abs(_end(res) - round(_oracle_end_wealth({}))) <= 1
    else:
        assert "Fondsdaten (eigene NAV-Reihe, freigegeben am 20.12.2026)" in text
    assert not ISO_DATE.search(text) and not INTERNAL_CODE.search(text) and "s-p-fund" not in text
    assert "p-fund" not in text


# ---------------------------------------------------------------------------
# Sperren (nie still die Ersatzreihe)
# ---------------------------------------------------------------------------
def _blocked(res, cause):
    assert res.get("blocked"), res.get("warnings")
    assert res["blocked"]["reason_code"] == ReasonCode.BACKTEST_FUND_SERIES_UNUSABLE.value
    assert res["blocked"]["cause"] == cause
    assert res["soll"] is None
    return res["blocked"]


def test_price_return_without_confirmed_distributions_blocks(sf):
    _classes(sf)
    _seed_fund(sf, complete=None)
    _seed_fx(sf)
    blocked = _blocked(_run(sf, _mandate(sf)), "price_return")
    assert "Gesamtrendite nicht verfügbar: Vollständigkeit der Ausschüttungen nicht bestätigt." in blocked["message"]


def test_series_not_maintained_to_the_last_year_blocks_as_stale(sf):
    _classes(sf)
    _seed_fund(sf, years=range(2018, 2023))
    _seed_fx(sf)
    blocked = _blocked(_run(sf, _mandate(sf)), "stale")
    assert blocked["year"] == 2023 and "reichen bis 30.12.2022" in blocked["message"]


def test_missing_year_end_value_after_inception_blocks_with_the_day(sf):
    _classes(sf)
    rows = [r for r in _fund_rows() if r[0] != last_session("XNYS", 2021)]
    rows.append((date(2021, 12, 30), "106.00", None))  # Nachbartag zaehlt nie
    _batch(sf, tenant="t-a", product="p-fund", series_id="s-x", rows=rows, mode="create",
           decided_at="2026-12-20T09:15:00.000Z")
    _seed_fx(sf)
    blocked = _blocked(_run(sf, _mandate(sf)), "year_end")
    assert blocked["year"] == 2021 and "31.12.2021" in blocked["message"]


def test_missing_year_end_value_in_the_last_year_never_falls_back_to_the_proxy(sf):
    """Auch im letzten Jahr des Zeitraums (spaetere Werte vorhanden): Sperre."""
    _classes(sf)
    rows = [r for r in _fund_rows() if r[0] != last_session("XNYS", 2021)]
    _batch(sf, tenant="t-a", product="p-fund", series_id="s-x", rows=rows, mode="create",
           decided_at="2026-12-20T09:15:00.000Z")
    _seed_fx(sf)
    blocked = _blocked(_run(sf, _mandate(sf), end_year=2021), "year_end")
    assert blocked["year"] == 2021


@pytest.mark.parametrize("back_days,ok", [(0, True), (9, True), (10, False)])
def test_fx_must_be_observed_within_the_year_end_window(sf, back_days, ok):
    _classes(sf)
    _seed_fund(sf)
    _seed_fx(sf, years=range(2018, 2023))
    d = last_session("XNYS", 2023) - datetime.timedelta(days=back_days)
    _fx(sf, "USD", [(d, FX_USD[2023])])
    res = _run(sf, _mandate(sf))
    if ok:
        assert not res.get("blocked")
    else:
        assert _blocked(res, "fx")["ccy"] == "USD"


def test_carried_fx_rate_does_not_count(sf):
    _classes(sf)
    _seed_fund(sf)
    _seed_fx(sf, years=range(2018, 2023))
    _fx(sf, "USD", [(last_session("XNYS", 2023), FX_USD[2023])], observation="carried")
    _fx(sf, "USD", [(last_session("XNYS", 2023), FX_USD[2023])], observation=None, source="daily:t")
    _blocked(_run(sf, _mandate(sf)), "fx")


# ---------------------------------------------------------------------------
# Fassung und Wissensstand
# ---------------------------------------------------------------------------
def test_later_extension_does_not_change_an_old_knowledge_state(sf):
    _classes(sf)
    _seed_fx(sf)
    _seed_fund(sf, years=range(2018, 2023), decided_at="2026-06-01T08:00:00.000Z")
    _batch(sf, tenant="t-a", product="p-fund", series_id="s-p-fund", rows=_fund_rows([2023]), mode="extend",
           decided_at="2026-12-20T09:15:00.000Z")
    mid = _mandate(sf)
    now = _run(sf, mid)
    assert now["fund_series"][0]["version"] == 2
    # Damals reichte die Reihe bis 2022: Sperre «stale» statt heutiger Werte.
    old = _run(sf, mid, known_at="2026-06-30T00:00:00.000Z")
    assert _blocked(old, "stale")["year"] == 2023
    old_2022 = _run(sf, mid, end_year=2022, known_at="2026-06-30T00:00:00.000Z")
    item = old_2022["fund_series"][0]
    assert item["version"] == 1 and item["known_at"] == "2026-06-30T00:00:00.000Z"
    assert item["approved_at"] == "2026-06-01T08:00:00.000Z"
    now_2022 = _run(sf, mid, end_year=2022)
    assert now_2022["fund_series"][0]["returns_exact"] == item["returns_exact"]
    assert now_2022["input_evidence_hash"] != old_2022["input_evidence_hash"]


def test_replaced_series_blocks_an_old_knowledge_state(sf):
    _classes(sf)
    _seed_fx(sf)
    _seed_fund(sf, decided_at="2026-06-01T08:00:00.000Z")
    _batch(sf, tenant="t-a", product="p-fund", series_id="s-p-fund", rows=_fund_rows(), mode="replace",
           decided_at="2026-12-20T09:15:00.000Z", replace=True)
    mid = _mandate(sf)
    assert not _run(sf, mid).get("blocked")
    _blocked(_run(sf, mid, known_at="2026-07-01T00:00:00.000Z"), "version_unavailable")
    _blocked(_run(sf, mid, known_at="2026-01-01T00:00:00.000Z"), "version_unavailable")


def test_statement_added_later_does_not_turn_an_old_state_into_total_return(sf):
    _classes(sf)
    _seed_fx(sf)
    _seed_fund(sf, years=range(2018, 2023), complete=None, decided_at="2026-06-01T08:00:00.000Z")
    _batch(sf, tenant="t-a", product="p-fund", series_id="s-p-fund", rows=_fund_rows([2023]), mode="extend",
           decided_at="2026-12-20T09:15:00.000Z", complete=True)
    mid = _mandate(sf)
    assert _run(sf, mid)["fund_series"][0]["status"] == "fund"
    _blocked(_run(sf, mid, end_year=2022, known_at="2026-07-01T00:00:00.000Z"), "price_return")


def test_identical_replacement_keeps_the_values_but_binds_the_new_version(sf):
    _classes(sf)
    _seed_fx(sf)
    _seed_fund(sf, decided_at="2026-06-01T08:00:00.000Z")
    mid = _mandate(sf)
    before = _run(sf, mid)
    _batch(sf, tenant="t-a", product="p-fund", series_id="s-p-fund", rows=_fund_rows(), mode="replace",
           decided_at="2026-12-20T09:15:00.000Z", replace=True)
    after = _run(sf, mid)
    assert after["soll"]["rebalanced"]["wealth_path_rappen"] == before["soll"]["rebalanced"]["wealth_path_rappen"]
    assert (before["fund_series"][0]["version"], after["fund_series"][0]["version"]) == (1, 2)
    assert before["fund_series"][0]["points_sha256"] == after["fund_series"][0]["points_sha256"]
    # H-294 (D10): gleiche Parameter, andere Daten -> als Datenkorrektur erkennbar.
    assert before["input_evidence_hash"] != after["input_evidence_hash"]
    assert before["input_parameters_hash"] == after["input_parameters_hash"]


def test_stored_state_that_does_not_match_the_last_approval_blocks(sf):
    _classes(sf)
    _seed_fx(sf)
    _seed_fund(sf)
    with sf() as s:
        s.get(FundNavSeries, "s-p-fund").state_sha256 = "f" * 64  # Zustand ohne Freigabe
        s.commit()
    _blocked(_run(sf, _mandate(sf)), "state_inconsistent")


def test_replacing_the_series_changes_the_evidence_hash(sf):
    _classes(sf)
    _seed_fx(sf)
    _seed_fund(sf, decided_at="2026-06-01T08:00:00.000Z")
    mid = _mandate(sf)
    before = _run(sf, mid)
    rows = [(d, n, dist) for d, n, dist in _fund_rows()]
    rows[-1] = (rows[-1][0], "99.08", None)
    _batch(sf, tenant="t-a", product="p-fund", series_id="s-p-fund", rows=rows, mode="replace",
           decided_at="2026-12-20T09:15:00.000Z", replace=True)
    after = _run(sf, mid)
    assert before["input_evidence_hash"] != after["input_evidence_hash"]
    assert after["fund_series"][0]["version"] == 2


# ---------------------------------------------------------------------------
# Mandant, Tagesmodus, Hinweise
# ---------------------------------------------------------------------------
def test_series_of_a_foreign_tenant_is_never_read(sf):
    _classes(sf)
    _seed_fx(sf)
    _seed_fund(sf, tenant="t-b", product="p-foreign", series_id="s-foreign")
    with sf() as s:
        assert read_fund_series(s, "t-a", ["p-foreign"]) == {}
        assert set(read_fund_series(s, "t-b", ["p-foreign"])) == {"p-foreign"}
    mid = _mandate(sf, positions=(("p-foreign", 3000), ("p-other", 1000), ("p-eq", 5500), ("p-liq", 500)))
    res = _run(sf, mid)
    assert "fund_series" not in res
    assert abs(_end(res) - round(_oracle_end_wealth({}))) <= 1
    with pytest.raises(ValueError):
        with sf() as s:
            read_fund_series(s, "", ["p-foreign"])


def test_mandate_without_tenant_reads_the_default_firm_like_the_product_pool(sf):
    _classes(sf)
    _seed_fx(sf)
    _seed_fund(sf, tenant="main", product="p-fund", series_id="s-main")
    _seed_fund(sf, tenant="t-b", product="p-fund", series_id="s-other-firm")
    res = _run(sf, _mandate(sf, tenant=None))
    (item,) = res["fund_series"]
    assert item["series_id"] == "s-main"  # nie die gleichnamige Reihe der Firma t-b


def test_daily_request_with_own_fund_falls_back_to_annual_with_notice(sf, monkeypatch):
    import services.backtest_strategy as bts

    def _no_daily(*a, **k):  # Tagesmodell rechnet nur Klassenreihen: nie aufrufen
        raise AssertionError("Tagesreihen mit eigenem Fonds geladen")

    monkeypatch.setattr(bts, "load_daily_returns_series", _no_daily)
    _classes(sf)
    _seed_fund(sf)
    _seed_fx(sf)
    res = _run(sf, _mandate(sf), resolution="daily")
    assert res["resolution_used"] == "annual" and res["fund_series"][0]["status"] == "fund"
    assert any("Tägliche Auflösung mit eigenen Fondsreihen nicht verfügbar" in w for w in res["warnings"])


def test_required_notice_and_metric_origin_name_the_fund_years(sf):
    _classes(sf)
    _seed_fund(sf, years=range(2020, 2024))
    _seed_fx(sf)
    res = _run(sf, _mandate(sf))
    assert any(n["key"] == "fund_series" for n in res["required_notices"])
    # A1201 P3-4: eine Zeile (gleicher Pfad), im Mischfall mit den Ersatzjahren.
    assert res["fund_metric_origin_rows"] == [
        ["CAGR (annualisiert), Volatilität (annualisiert), Jahresend-Drawdown",
         "Fondsdaten: Hausfonds Obligationen USD (2021–2023, davor Ersatzreihe 2019–2020); "
         "übrige Positionen: Ersatzreihe Anlageklasse"]]
    row = res["fund_series_rows"][0]
    assert row[0] == "Hausfonds Obligationen USD" and row[1] == "30.00 %"
    # A1201 P3-3: PR mit wiederangelegten Ausschuettungen (wie gerechnet).
    assert row[3] == ("Gesamtrendite: Anteilswert (PR), Ausschüttungen zum NAV wiederangelegt, "
                      "in CHF umgerechnet (Fondswährung USD)")


# ---------------------------------------------------------------------------
# PDF: Backtest und Depot-Check (Performancevergleich)
# ---------------------------------------------------------------------------
def _pdfs(sf, mid):
    import io
    from types import SimpleNamespace

    from pypdf import PdfReader

    from routers.pdf_reports import _build_backtest_data, _build_depotcheck_performance
    from services.pdf.base import DepotCheckData, PDFContext
    from services.pdf.reportlab_renderer import ReportLabRenderer

    gate = SimpleNamespace(is_hidden=False, advisor_message=None, to_payload=lambda: {"is_hidden": False})
    ctx = PDFContext(mandate_name="Mandat Test", advisor_name="Beraterin",
                     report_date=TODAY, base_currency="CHF")
    bench = {"equities": 5000, "bonds": 4500, "real_estate": 0, "alternatives": 0, "liquidity": 500}
    with sf() as s:
        mandate = s.get(Mandate, mid)
        data = _build_backtest_data(mandate, s, start_year=None, end_year=None, benchmark_weights_bps=bench,
                                    projection_gate=gate)
        perf = _build_depotcheck_performance(mandate, s, gate, benchmark={
            "weights_bps": bench, "status": {"status": "available"}})
    renderer = ReportLabRenderer()
    bt = renderer.render_backtest(ctx, data)
    dc = renderer.render_depotcheck(ctx, DepotCheckData(
        mandate_number="M-1", total_advisory_wealth_rappen=100_000_00, target_allocation_bps=SOLL,  # = TA-Snapshot (H-396 P6)
        performance=perf))
    text = lambda pdf: " ".join("\n".join(p.extract_text() or "" for p in PdfReader(io.BytesIO(pdf)).pages).split())  # noqa: E731
    # A1201b P3-1: Waechter R-00c auch auf dem gerenderten Text (zusammengesetzte
    # Saetze entgehen der Quelltextpruefung) -- in jedem PDF dieser Tests.
    from tests.test_r00c_ter_claim_guard import CLAIM

    for rendered in (text(bt), text(dc)):
        assert not CLAIM.search(rendered), CLAIM.search(rendered)
    return data, perf, text(bt), text(dc), bt, dc


def test_backtest_and_depotcheck_pdf_name_the_origin_per_position_and_metric(sf):
    _classes(sf)
    _seed_fund(sf, years=range(2020, 2024))
    _seed_fx(sf)
    data, perf, bt, dc, _b, _d = _pdfs(sf, _mandate(sf))
    assert data.fund_series_rows and perf["fund_series_rows"] == [list(r) for r in data.fund_series_rows]
    for text in (bt, dc):
        assert "DATENGRUNDLAGE EIGENER FONDS" in text.upper()
        assert "Hausfonds Obligationen USD" in text and "Methodenwechsel ab 2021" in text
        assert "freigegeben am 20.12.2026" in text
        assert "s-p-fund" not in text and "BACKTEST_FUND_SERIES_UNUSABLE" not in text
    assert "Volatilität" in dc and "Fondsdaten: Hausfonds Obligationen USD (2021–2023, davor Ersatzreihe" in dc
    assert "Positionen mit eigenem Fonds rechnen mit der freigegebenen NAV-Reihe" in bt
    # Rechtliche Hinweise und Hinweis «simuliert» nennen die NAV-Reihe statt «nur Ersatzreihen».
    assert "je Anlageklasse mit einer Ersatzreihe, nicht mit den Produkten einer Umsetzung" not in bt
    assert "Positionen mit eigenem Fonds rechnen mit dessen freigegebener NAV-Reihe" in bt
    assert "für Positionen mit eigenem Fonds dessen NAV-Reihe" in bt and "für Positionen mit eigenem Fonds dessen NAV-Reihe" in dc
    assert "Renditen in CHF umgerechnet, Währungsrisiko ungesichert" in bt


def test_pdfs_without_own_fund_have_no_fund_section(sf):
    _classes(sf)
    _seed_fx(sf)
    data, perf, bt, dc, _b, _d = _pdfs(sf, _mandate(sf))
    assert data.fund_series_rows is None and "fund_series_rows" not in perf
    for text in (bt, dc):
        assert "EIGENER FONDS" not in text.upper() and "NAV-Reihe" not in text
    assert "je Anlageklasse mit einer Ersatzreihe, nicht mit den Produkten einer Umsetzung" in bt


# ---------------------------------------------------------------------------
# App (backtest-view.js im Browser, echtes Backend-Ergebnis)
# ---------------------------------------------------------------------------
FRONTEND = BACKEND.parent / "ares-desktop" / "frontend"
_APP_STUBS = """
function escapeHtml(s){return String(s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;');}
function fmtPct(x,d){return (Number(x)/100).toFixed(d==null?1:d)+' %';}
function fmtSignedPct(x,d){var t=fmtPct(x,d);return Number(x)>0?'+'+t:t;}
function fmtNumber(x,d){return Number(x).toFixed(d);}
function btRender(d){}
"""


def _app_fund_rows(data, screenshot=None):
    sync_api = pytest.importorskip("playwright.sync_api", reason="Playwright fehlt; Pflichtlauf im CI")
    html = ("<html><body><div><table id='bt-metrics-table'></table></div><script>" + _APP_STUBS
            + (FRONTEND / "backtest-view.js").read_text(encoding="utf-8") + "</script></body></html>")
    with sync_api.sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            page = browser.new_page(viewport={"width": 1000, "height": 420})
            page.set_content(html)
            page.evaluate("d => btRender(d)", data)
            if screenshot:
                page.locator("#bt-fund-series").screenshot(path=screenshot)
            return page.evaluate("""() => {
                const host = document.getElementById('bt-fund-series');
                if (!host) return null;
                return Array.from(host.querySelectorAll('table')).map(t =>
                    Array.from(t.querySelectorAll('tr')).map(r =>
                        Array.from(r.children).map(c => c.textContent)));
            }""")
        finally:
            browser.close()


def test_app_shows_the_same_origin_rows_as_the_pdf(sf):
    import os

    _classes(sf)
    _seed_fund(sf, years=range(2020, 2024))
    _seed_fx(sf)
    res = _run(sf, _mandate(sf))
    shot = os.environ.get("PK36_APP_SHOT")
    tables = _app_fund_rows(res, screenshot=shot)
    assert tables[0][0] == ["Position", "Anteil", "Herkunft der Renditen", "Basis"]
    assert tables[0][1:] == res["fund_series_rows"]
    assert tables[1][0] == ["Kennzahl der SOLL-Strategie", "Herkunft"]
    assert tables[1][1:] == res["fund_metric_origin_rows"]
    # Ohne eigenen Fonds kein Abschnitt (und ein alter verschwindet).
    assert _app_fund_rows({k: v for k, v in res.items() if not k.startswith("fund_")}) is None
