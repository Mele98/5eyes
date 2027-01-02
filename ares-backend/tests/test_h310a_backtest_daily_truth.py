"""H-310a (Pruefer pruefA, 24.12.2026): Backtest-Tagesmodus, Kursquellen,
Sub-Asset-Proxy, Stress-Etikett, Depotcheck-Gruende.

Spiegelt die roten Proben aus
``docs/audits/reproducers/h310_bt/test_h310_bt_daily.py`` und
``test_h310_bt_proxy_costs.py`` auf der Dienstebene, mit eigener
(produktfreier) Referenzrechnung. Jede Probe arbeitet auf einer frischen
SQLite-Datei in tmp_path (nie Live-DB).
"""
from __future__ import annotations

import math
import random
import uuid
from datetime import date, timedelta

import pytest

from models.snapshots import AssetClassAnnualReturn, AssetClassPriceHistory
from tests.test_h292_bt01_backtest_fx import DE, _mandate, _now, _run, sf  # noqa: F401

BALANCED = {"equities": 4500, "bonds": 3500, "real_estate": 1000, "alternatives": 500, "liquidity": 500}


def _bdays(start: date, end: date) -> list[date]:
    d, out = start, []
    while d <= end:
        if d.weekday() < 5 and (d.month, d.day) not in ((1, 1), (12, 25), (12, 26)):
            out.append(d)
        d += timedelta(days=1)
    return out


def _random_walk(days, seed, *, jump_on=None):
    """Nicht konstante Reihe je Klasse (CHF); ``jump_on``: +4 % an diesem Tag."""
    rnd = random.Random(seed)
    out = {}
    for k, de in enumerate(DE):
        p, series = 100.0 + 10 * k, {}
        for i, d in enumerate(days):
            if i:
                p *= math.exp(0.0002 + 0.008 * rnd.gauss(0, 1) + (0.04 if d == jump_on else 0.0))
            series[d.isoformat()] = int(round(p * 100))
        out[de] = series
    return out


def _seed_prices(SF, prices, *, source="backfill:SYN"):
    t = _now()
    with SF() as s:
        for de, series in prices.items():
            for d, close in series.items():
                s.add(AssetClassPriceHistory(id=str(uuid.uuid4()), asset_class=de, price_date=d,
                                             close_rappen=int(close), currency="CHF", source=source,
                                             raw_close_rappen=int(close),  # H-328: Rohkurs belegt
                                             provider="test", symbol="SYN", return_basis="TR", adjustment_as_of="2026-12-26T00:00:00",  # H-328: belegte Gesamtrendite
                                             created_at=t, updated_at=t))
        s.commit()


def _oracle_cagr_bps(prices, weights, days):
    """Rebalancing zum Jahreswechsel, CAGR ueber Kalendertage/365.25 (ohne Produktimport)."""
    keys = ("equities", "bonds", "real_estate", "alternatives", "liquidity")
    tw = sum(weights.values())
    vals = {k: weights[k] / tw for k in keys}
    for a, b in zip(days, days[1:]):
        if b.year != a.year:
            tot = sum(vals.values())
            vals = {k: tot * weights[k] / tw for k in keys}
        for k, de in zip(keys, DE):
            vals[k] *= prices[de][b.isoformat()] / prices[de][a.isoformat()]
    span = (days[-1] - days[0]).days / 365.25
    return (sum(vals.values()) ** (1 / span) - 1) * 1e4


# ---------------------------------------------------------------------------
# (a) Explizites Fenster: Anker = letzter gemeinsamer Handelstag vor dem Beginnjahr
# ---------------------------------------------------------------------------
def test_explicit_window_counts_first_daily_return_like_all_data(sf):
    days = _bdays(date(2014, 12, 31), date(2024, 12, 31))
    # Sprung am ersten Handelstag 2015: frueher fiel genau diese Rendite weg.
    prices = _random_walk(days, 310, jump_on=date(2015, 1, 2))
    _seed_prices(sf, prices)
    mid = _mandate(sf, weights=BALANCED)
    all_ = _run(sf, mid, resolution="daily")
    win = _run(sf, mid, resolution="daily", start_year=2015, end_year=2024)
    a, w = all_["soll"]["rebalanced"]["metrics"], win["soll"]["rebalanced"]["metrics"]
    for key in ("cagr_bps", "vol_bps", "max_drawdown_bps", "total_return_bps", "end_value_rappen",
                "years_count", "best_year_bps", "worst_year_bps"):
        assert a[key] == w[key], (key, a[key], w[key])
    assert (win["start_year"], win["end_year"]) == (2015, 2024) == (all_["start_year"], all_["end_year"])
    assert win["period_dates"]["anchor_date"] == "2014-12-31"
    assert win["period_dates"]["first_return_date"] == "2015-01-02"
    assert abs(w["cagr_bps"] - _oracle_cagr_bps(prices, BALANCED, days)) <= 1


def test_anchor_before_start_year_only_as_regular_daily_step(sf):
    """Liegt der letzte Kurs vor dem Beginnjahr mehr als DAILY_MAX_GAP_DAYS vor dem
    ersten Handelstag, ist er kein Anker (keine Mehrtagesrendite als Tagesrendite)."""
    days = [d for d in _bdays(date(2014, 12, 1), date(2024, 12, 31)) if not date(2014, 12, 20) <= d <= date(2014, 12, 31)]
    _seed_prices(sf, _random_walk(days, 7))
    r = _run(sf, _mandate(sf, weights=BALANCED), resolution="daily", start_year=2015, end_year=2024)
    assert r["period_dates"]["anchor_date"] == "2015-01-02"


def test_daily_year_before_anchor_still_refused(sf):
    _seed_prices(sf, _random_walk(_bdays(date(2014, 12, 31), date(2024, 12, 31)), 3))
    r = _run(sf, _mandate(sf, weights=BALANCED), resolution="daily", start_year=2014, end_year=2024)
    assert r["soll"] is None and r["blocked"]["reason_code"] == "BACKTEST_PERIOD_OUTSIDE_DATA"


# ---------------------------------------------------------------------------
# (b) Luecke im Tagesmodus -> BACKTEST_DATA_GAP mit Jahresliste, keine Kennzahlen
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("gap", ["year_2019", "two_months_2019"])
def test_daily_gap_in_chosen_window_is_refused_with_year_list(sf, gap):
    prices = _random_walk(_bdays(date(2014, 12, 31), date(2024, 12, 31)), 11)
    for d in list(prices["Obligationen"]):
        if (gap == "year_2019" and d.startswith("2019")) or (gap == "two_months_2019" and "2019-03-01" <= d <= "2019-04-30"):
            del prices["Obligationen"][d]
    _seed_prices(sf, prices)
    r = _run(sf, _mandate(sf, weights=BALANCED), resolution="daily", start_year=2015, end_year=2024)
    assert r["soll"] is None and r["benchmark"] is None
    assert r["blocked"]["reason_code"] == "BACKTEST_DATA_GAP"
    assert 2019 in r["blocked"]["missing_years"]
    assert r["blocked"]["gaps"] and all(g["days"] > 7 for g in r["blocked"]["gaps"])
    assert "fehlen Tageskurse" in r["blocked"]["message"]


def test_daily_gap_without_choice_uses_latest_block_with_warning(sf):
    prices = _random_walk(_bdays(date(2014, 12, 31), date(2024, 12, 31)), 12)
    for d in list(prices["Obligationen"]):
        if "2019-03-01" <= d <= "2019-04-30":
            del prices["Obligationen"][d]
    _seed_prices(sf, prices)
    r = _run(sf, _mandate(sf, weights=BALANCED), resolution="daily")
    assert r["data_gap"]["reason_code"] == "BACKTEST_DATA_GAP"
    assert r["data_gap"]["used_from_date"] == "2019-05-01"
    assert r["period_dates"]["anchor_date"] == "2019-05-01"
    assert (r["start_year"], r["end_year"]) == (2019, 2024)
    assert any("Lücke in den Tageskursen" in w for w in r["warnings"])
    m = r["soll"]["rebalanced"]["metrics"]
    assert m["annualization"]["status"] == "ok"


def test_regular_holidays_are_no_gap(sf):
    _seed_prices(sf, _random_walk(_bdays(date(2014, 12, 31), date(2024, 12, 31)), 13))
    r = _run(sf, _mandate(sf, weights=BALANCED), resolution="daily", start_year=2015, end_year=2024)
    assert r.get("blocked") is None and r["data_gap"] is None


# ---------------------------------------------------------------------------
# (c) Kursquellen: eine Quelle je Klasse nach fester Prioritaet
# ---------------------------------------------------------------------------
def _seed_dup(SF, base, alt, alt_first):
    order = [("backfill:ALT", alt), ("backfill:SYN", base)] if alt_first else [("backfill:SYN", base), ("backfill:ALT", alt)]
    for src, prices in order:
        _seed_prices(SF, prices, source=src)


@pytest.mark.parametrize("alt_first", [False, True])
def test_duplicate_price_sources_one_source_for_whole_series(tmp_path, alt_first):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from database import Base

    days = _bdays(date(2014, 12, 31), date(2024, 12, 31))
    base = _random_walk(days, 21)
    alt = {"Aktien": {d: int(v * 1.25) for d, v in base["Aktien"].items() if d >= "2020-01-01"}}
    results = []
    for first in (alt_first, not alt_first):
        engine = create_engine(f"sqlite:///{tmp_path / f'd{int(first)}.db'}", connect_args={"check_same_thread": False})
        Base.metadata.create_all(bind=engine)
        SF = sessionmaker(autocommit=False, autoflush=False, expire_on_commit=False, bind=engine)
        try:
            _seed_dup(SF, base, alt, first)
            results.append(_run(SF, _mandate(SF, weights=BALANCED), resolution="daily"))
        finally:
            engine.dispose()
    a, b = (x["soll"]["rebalanced"]["metrics"] for x in results)
    assert a == b
    # Die laengste Reihe (backfill:SYN) gilt fuer die ganze Reihe -> = Referenzrechnung ohne ALT.
    assert abs(a["cagr_bps"] - _oracle_cagr_bps(base, BALANCED, days)) <= 1
    conflicts = results[0]["price_source_conflicts"]
    assert conflicts == results[1]["price_source_conflicts"]
    assert conflicts[0]["series"] == "equities" and conflicts[0]["chosen"]["source"] == "backfill:SYN"
    assert conflicts[0]["ignored"][0]["source"] == "backfill:ALT"
    assert results[0]["price_source_priority"].startswith("price-source-priority.v1")
    # H-337 A1: Kundenhinweis neutral (ohne Quellcodes), Einzelheiten fuer die Beratung.
    assert any("mehrere Abrufe" in w and "backfill:" not in w for w in results[0]["warnings"])
    assert any("Tageskurse aus mehreren Quellen" in n and "backfill:ALT" in n for n in results[0]["advisor_notes"])


def test_price_source_rank_backfill_before_daily_before_other():
    from services.backtest_data import _choose_price_sources

    obs = lambda n: [(f"2020-01-{i + 1:02d}", 100, "CHF") for i in range(n)]  # noqa: E731
    chosen, conflicts = _choose_price_sources({"equities": {"manual:x": obs(9), "daily:y": obs(8), "backfill:z": obs(2)}})
    assert chosen == {"equities": "backfill:z"}
    chosen, _ = _choose_price_sources({"equities": {"backfill:b": obs(3), "backfill:a": obs(3)}})
    assert chosen == {"equities": "backfill:a"}
    chosen, conflicts = _choose_price_sources({"equities": {"backfill:only": obs(3)}})
    assert conflicts == []


# ---------------------------------------------------------------------------
# (d) Sub-Asset-Benchmark-Reihe nennt ihren Proxy wie die Hauptreihen
# ---------------------------------------------------------------------------
def test_sub_asset_series_names_its_proxy():
    from services.market_data.return_provenance import proxy_neutral_name

    assert proxy_neutral_name("backfill:stooq:^smi+div_estimate_250bps", series_key="Aktien_CH_Large") == \
        "Aktien Schweiz (grosse Unternehmen)"
    assert proxy_neutral_name("backfill:yfinance:^IRX:yield_accrual", series_key="Liquiditaet_USD") == \
        "Geldmarkt USA (Staatspapiere 1–3 Monate)"
    assert proxy_neutral_name("manual:ops", series_key="Aktien_CH_Large") is None
    assert proxy_neutral_name("backfill:URTH") == "Aktien Welt (Industrieländer)"
    assert proxy_neutral_name("backfill:URTH", series_key="equities") == "Aktien Welt (Industrieländer)"


def test_sub_asset_benchmark_notice_names_proxy(sf):
    t = _now()
    with sf() as s:
        for y in range(2005, 2025):
            for de in DE:
                s.add(AssetClassAnnualReturn(id=str(uuid.uuid4()), year=y, asset_class=de, return_bps=300,
                                             source="seed", return_currency="CHF", return_basis="TR",
                                             created_at=t, updated_at=t))
            s.add(AssetClassAnnualReturn(id=str(uuid.uuid4()), year=y, asset_class="Aktien",
                                         sub_asset_class="Aktien_CH_Large", return_bps=650, return_currency="CHF",
                                         return_basis="TR", source="backfill:provider:SYM_CH",
                                         calendar_version="ares-trading-calendar/test",  # H-341 P2-D
                                         created_at=t, updated_at=t))
        s.commit()
    r = _run(sf, _mandate(sf, weights=BALANCED), start_year=2015, end_year=2024,
             benchmark_sub_weights_bps={"Aktien_CH_Large": 10000})
    notice = " ".join(next(n["text"] for n in r["required_notices"] if n["key"] == "data_source").split())
    # D1-8: Bezeichnung der Sub-Anlageklasse kanalgleich (customer_terms.SUB_ASSET_CLASS_LABELS)
    assert ("Aktien Schweiz (grosse Unternehmen): Ersatzreihe Aktien Schweiz (grosse Unternehmen) (CHF), "
            "ohne Umrechnung") in notice


# ---------------------------------------------------------------------------
# (e) Covid-Etikett passt zum Kursfenster
# ---------------------------------------------------------------------------
def test_covid_phase_labels_match_fx_windows():
    from core.stress_catalog import STRESS_CATALOG, fx_windows

    covid = next(sc for sc in STRESS_CATALOG if sc["id"] == "covid_2020")
    for entry, (begin, end) in zip(covid["annual_returns_bps"], fx_windows(covid)):
        b, e = date.fromisoformat(begin), date.fromisoformat(end)
        label = entry["period_label"]
        assert f"{e.day}.{e.month}.{e.year}" in label, (label, end)
        assert f"{b.day}.{b.month}." in label, (label, begin)
    assert "Feb" not in covid["period"] and "23.3.2020" in covid["period"]


# ---------------------------------------------------------------------------
# (f) Depotcheck-Performancevergleich: typisierte Gruende statt Pauschal-Ausnahme
# ---------------------------------------------------------------------------
class _Gate:
    is_hidden = False
    advisor_message = ""

    def to_payload(self):
        return {"status": "current"}


def test_depotcheck_performance_blocked_result_is_typed(sf, monkeypatch):
    from routers import pdf_reports

    days = _bdays(date(2014, 12, 31), date(2024, 12, 31))
    _seed_prices(sf, _random_walk(days, 5))
    monkeypatch.setattr(pdf_reports, "_depotcheck_house_matrix_benchmark_with_status",
                        lambda m, db: ({}, {"status": "unavailable", "note": None}))
    from services.backtest_data import BacktestBlocked
    from core.reason_codes import ReasonCode

    def _raise(*_a, **_k):
        raise BacktestBlocked(ReasonCode.BACKTEST_FX_RATE_MISSING, "Kurs USD/CHF fehlt.", extra={"currency": "USD"})

    monkeypatch.setattr(pdf_reports, "_build_backtest_data", _raise)
    mid = _mandate(sf, weights=BALANCED)
    from models.mandates import Mandate

    with sf() as s:
        perf = pdf_reports._build_depotcheck_performance(s.get(Mandate, mid), s, projection_gate=_Gate())
    assert perf["data_pending"] is True
    assert perf["unavailable"]["reason_code"] == "BACKTEST_FX_RATE_MISSING"
    assert perf["note"] == "Historischer Vergleich nicht verfügbar: Kurs USD/CHF fehlt."


def test_depotcheck_performance_blocked_backtest_carries_reason(sf, monkeypatch):
    from models.mandates import Mandate
    from routers import pdf_reports

    monkeypatch.setattr(pdf_reports, "_depotcheck_house_matrix_benchmark_with_status",
                        lambda m, db: ({}, {"status": "unavailable", "note": None}))
    real = pdf_reports._build_backtest_data

    def _daily_window(*a, **k):  # Ablehnung als Ergebnis (blocked), keine Ausnahme
        k.update(resolution="daily", start_year=2014, end_year=2024)
        return real(*a, **k)

    monkeypatch.setattr(pdf_reports, "_build_backtest_data", _daily_window)
    _seed_prices(sf, _random_walk(_bdays(date(2014, 12, 31), date(2024, 12, 31)), 6))
    mid = _mandate(sf, weights=BALANCED)
    with sf() as s:
        perf = pdf_reports._build_depotcheck_performance(s.get(Mandate, mid), s, projection_gate=_Gate())
    assert perf["data_pending"] is True
    assert perf["unavailable"]["reason_code"] == "BACKTEST_PERIOD_OUTSIDE_DATA"
    assert perf["note"].startswith("Historischer Vergleich nicht verfügbar: Zeitraum nicht verfügbar")


def test_depotcheck_performance_unexpected_error_is_not_hidden(sf, monkeypatch):
    from models.mandates import Mandate
    from routers import pdf_reports

    monkeypatch.setattr(pdf_reports, "_depotcheck_house_matrix_benchmark_with_status",
                        lambda m, db: ({}, {"status": "unavailable", "note": None}))

    def _boom(*_a, **_k):
        raise RuntimeError("Programmfehler")

    monkeypatch.setattr(pdf_reports, "_build_backtest_data", _boom)
    mid = _mandate(sf, weights=BALANCED)
    with sf() as s, pytest.raises(RuntimeError):
        pdf_reports._build_depotcheck_performance(s.get(Mandate, mid), s, projection_gate=_Gate())
