"""H-292 BT-01 (kritisch, D1): Backtest rechnet jede Renditereihe in die
Referenzwaehrung des Mandats um.

Befund: Der Jahres-Backtest wandte USD-Gesamtrenditen der Standard-Proxys ohne
FX auf ein Startkapital in Mandatswaehrung an (+10 % in USD bei -10 % USD/CHF
erschien als +10 % statt -1 %); der Tagesmodus rechnete fest nach CHF, auch
fuer EUR-Mandate; der Sub-Asset-Benchmark mischte CHF- und USD-Indizes.

Vertrag:
* Jahresrenditen: r_ref = (1+r) * fx(Jahresende t) / fx(Jahresende t-1) - 1,
  Kreuzkurse ueber asset_class_fx_history (1 <ccy> = rate CHF);
* Tagesrenditen: in die Mandatswaehrung, nicht fest nach CHF;
* fehlende Waehrung -> BACKTEST_RETURN_CURRENCY_UNKNOWN, fehlender Kurs ->
  BACKTEST_FX_RATE_MISSING: Ergebnis ohne Pfade/Kennzahlen, typisierter Grund;
* das Ergebnis traegt return_currency, return_basis und den Waehrungshinweis.
"""
from __future__ import annotations

import datetime
import uuid

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import configure_mappers, sessionmaker

from database import Base
from models import (  # noqa: F401
    allocation, clients, mandates, profiling, review, snapshots, tenant, users, wealth,
)

configure_mappers()

from core.reason_codes import ReasonCode  # noqa: E402
from models.allocation import OptimizerPolicy, TargetAllocation  # noqa: E402
from models.clients import Client  # noqa: E402
from models.mandates import Mandate  # noqa: E402
from models.snapshots import (  # noqa: E402
    AssetClassAnnualReturn, AssetClassFxHistory, AssetClassPriceHistory,
)
from models.users import User  # noqa: E402
from services.backtest_strategy import run_strategy_backtest  # noqa: E402

DE = ("Aktien", "Obligationen", "Immobilien", "Alternative", "Liquiditaet")
ALL_EQ = {"equities": 10000, "bonds": 0, "real_estate": 0, "alternatives": 0, "liquidity": 0}


def _now() -> str:
    return datetime.datetime.now(datetime.UTC).isoformat().replace("+00:00", "Z")


@pytest.fixture()
def sf(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'bt01.db'}",
                           connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    SF = sessionmaker(autocommit=False, autoflush=False, expire_on_commit=False, bind=engine)
    yield SF
    engine.dispose()


def _mandate(SF, *, base_currency="CHF", weights=ALL_EQ):
    sfx = uuid.uuid4().hex[:6]
    adv, cid, mid, pid = f"adv-{sfx}", str(uuid.uuid4()), str(uuid.uuid4()), str(uuid.uuid4())
    t = _now()
    bands = {f"band_{b}_{k}_bps": v for b in ("equities", "bonds", "real_estate", "alternatives", "liquidity")
             for k, v in (("min", 0), ("max", 10000))}
    with SF() as s:
        s.add(User(id=adv, username=adv, password_hash="h", full_name="A", role="advisor",
                   is_active=1, created_at=t, updated_at=t))
        s.add(Client(id=cid, client_number=f"C-{sfx}", first_name="T", last_name="F",
                     advisor_id=adv, created_at=t, updated_at=t))
        s.add(Mandate(id=mid, client_id=cid, mandate_number=f"M-{sfx}", mandate_type="Anlageberatung",
                      opened_at=t, base_currency=base_currency, created_at=t, updated_at=t))
        s.add(OptimizerPolicy(id=pid, policy_name="T", version=1, is_current=1, valid_from=t,
                              optimizer_engine="goal_based_v1", max_real_estate_bps=2000,
                              max_alternatives_bps=1000, min_liquidity_bps=0,
                              created_by=adv, created_at=t, updated_at=t))
        s.add(TargetAllocation(
            id=str(uuid.uuid4()), mandate_id=mid, version=1, is_current=1,
            **{f"target_{b}_bps": v for b, v in weights.items()}, **bands,
            advisory_wealth_at_generation_rappen=100_000_00,
            policy_id=pid, set_by=adv, set_at=t, created_at=t, updated_at=t,
        ))
        s.commit()
    return mid


def _annual(SF, year, bps_by_key, *, currency, basis="TR", sub=False, source="test",
            calendar_version="ares-trading-calendar/test"):
    # H-341 P2-D: Zeilen wie vom heutigen Backfill (mit Kalendernachweis);
    # ``calendar_version=None`` bildet eine Altzeile ohne Nachweis nach.
    t = _now()
    with SF() as s:
        for key, bps in bps_by_key.items():
            s.add(AssetClassAnnualReturn(
                id=str(uuid.uuid4()), year=year,
                asset_class=key.split("_")[0] if sub else key,
                sub_asset_class=key if sub else None,
                return_bps=bps, source=source, return_currency=currency, return_basis=basis,
                calendar_version=calendar_version, created_at=t, updated_at=t,
            ))
        s.commit()


def _chf_proxy_set(SF, years, *, bonds_bps=None, liquidity_bps=None, real_estate_bps=None):
    """D1-8 (H-328 P1-1): Schweizer Reihen eines CHF-Mandats (Anleihen Schweiz,
    amtliche Jahreskennzahl; SARON ueber Kalendertage; d1chf2: Immobilien
    Schweiz, Gesamtrendite-ETF in CHF) wie vom Backfill geschrieben.
    ``*_bps``: Zahl oder {Jahr: bp}; ``None`` = Reihe nicht anlegen."""
    for key, value, source, basis, cal in (
        ("Obligationen_CH_IG", bonds_bps, "backfill:reference:SBR14T", "TR", "amtliche-jahreskennzahl"),
        ("Immobilien_CH", real_estate_bps, "backfill:yfinance:SRECHA.SW", "TR", "ares-trading-calendar/test"),
        ("Liquiditaet_CHF", liquidity_bps, "backfill:snb:zirepo/D0(H0):yield_accrual", "MODEL_ACCRUAL",
         "kalendertage-act360"),
    ):
        if value is None:
            continue
        for year in years:
            bps = value[year] if isinstance(value, dict) else value
            _annual(SF, year, {key: bps}, currency="CHF", basis=basis, sub=True, source=source,
                    calendar_version=cal)


def _fx(SF, currency, points):
    t = _now()
    with SF() as s:
        for ds, rate in points:
            s.add(AssetClassFxHistory(id=str(uuid.uuid4()), currency=currency, price_date=ds,
                                      rate_to_chf_x10000=rate, source="t", created_at=t, updated_at=t))
        s.commit()


def _run(SF, mid, **kw):
    with SF() as s:
        return run_strategy_backtest(s, s.get(Mandate, mid), **kw)


def _cagr(res, key="soll"):
    # Einjahres-Faelle: die Jahresrendite des Pfads (Kennzahlen wie die CAGR
    # gibt es erst ab 5 vollen Jahren, H-292 BT-08).
    (ret,) = res[key]["rebalanced"]["annual_returns_bps"]
    return ret


def test_usd_returns_are_converted_into_chf_at_year_end_rates(sf):
    mid = _mandate(sf)
    _annual(sf, 2022, {de: 1000 for de in DE}, currency="USD")
    _fx(sf, "USD", [("2021-12-31", 10000), ("2022-12-30", 9000)])
    res = _run(sf, mid)
    assert _cagr(res) == -100  # 1.10 * 0.90 - 1
    assert res["return_currency"] == "CHF"
    assert res["return_basis"] == "TR"
    assert res["fx_conversion"]["converted_currencies"] == ["USD"]
    assert res["currency_note"] == "Renditen in CHF umgerechnet, Währungsrisiko ungesichert."


def test_eur_mandate_uses_usd_eur_cross_rate(sf):
    mid = _mandate(sf, base_currency="EUR")
    _annual(sf, 2022, {de: 1000 for de in DE}, currency="USD")
    # USD/CHF 1.00 -> 0.90, EUR/CHF 1.00 -> 0.90: USD/EUR unveraendert
    _fx(sf, "USD", [("2021-12-31", 10000), ("2022-12-30", 9000)])
    _fx(sf, "EUR", [("2021-12-31", 10000), ("2022-12-30", 9000)])
    res = _run(sf, mid)
    assert _cagr(res) == 1000
    assert res["return_currency"] == "EUR"


def test_chf_rows_in_chf_mandate_need_no_fx(sf):
    mid = _mandate(sf)
    _annual(sf, 2022, {de: 500 for de in DE}, currency="CHF")
    res = _run(sf, mid)
    assert _cagr(res) == 500
    assert res["currency_note"] == "Renditen in CHF, keine Umrechnung erforderlich."


def test_missing_fx_is_typed_block_without_metrics(sf):
    mid = _mandate(sf)
    _annual(sf, 2022, {de: 1000 for de in DE}, currency="USD")
    _fx(sf, "USD", [("2022-12-30", 9000)])  # Jahresende 2021 fehlt
    res = _run(sf, mid)
    assert res["soll"] is None and res["benchmark"] is None
    assert res["blocked"]["reason_code"] == ReasonCode.BACKTEST_FX_RATE_MISSING
    assert "Jahresende 2021" in res["blocked"]["message"]
    assert res["return_currency"] == "CHF"


def test_fx_outside_year_end_window_is_not_used(sf):
    mid = _mandate(sf)
    _annual(sf, 2022, {de: 1000 for de in DE}, currency="USD")
    _fx(sf, "USD", [("2021-12-31", 10000), ("2022-11-30", 9000)])  # kein Dezember-Kurs 2022
    res = _run(sf, mid)
    assert res["blocked"]["reason_code"] == ReasonCode.BACKTEST_FX_RATE_MISSING


def test_row_without_currency_is_typed_block(sf):
    mid = _mandate(sf)
    _annual(sf, 2022, {de: 400 for de in DE}, currency=None, basis=None, source="admin")
    res = _run(sf, mid)
    assert res["soll"] is None
    assert res["blocked"]["reason_code"] == ReasonCode.BACKTEST_RETURN_CURRENCY_UNKNOWN


def test_sub_asset_benchmark_converts_each_index_currency(sf):
    mid = _mandate(sf)
    _annual(sf, 2022, {de: 0 for de in DE}, currency="CHF")
    _annual(sf, 2022, {"Aktien_CH_Large": 0}, currency="CHF", sub=True)
    _annual(sf, 2022, {"Aktien_US_Large": 1000}, currency="USD", sub=True)
    _fx(sf, "USD", [("2021-12-31", 10000), ("2022-12-30", 9000)])
    res = _run(sf, mid, benchmark_sub_weights_bps={"Aktien_CH_Large": 5000, "Aktien_US_Large": 5000})
    # 0.5*0 + 0.5*(1.1*0.9-1) = -0.5 %
    assert _cagr(res, "benchmark_sub_asset") == -50
    assert res["benchmark_sub_asset_meta"]["converted_currencies"] == ["USD"]


def test_sub_asset_benchmark_without_fx_is_dropped_typed(sf):
    mid = _mandate(sf)
    _annual(sf, 2022, {de: 0 for de in DE}, currency="CHF")
    _annual(sf, 2022, {"Aktien_US_Large": 1000}, currency="USD", sub=True)
    res = _run(sf, mid, benchmark_sub_weights_bps={"Aktien_US_Large": 10000})
    assert res["soll"] is not None
    assert res["benchmark_sub_asset"] is None
    assert res["benchmark_sub_asset_status"]["reason_code"] == ReasonCode.BACKTEST_FX_RATE_MISSING


def _dense(pts):
    """H-310a: Stuetzpunkte [(iso, close)] zu einer Tagesreihe (alle Werktage
    dazwischen, geometrisch interpoliert). Der Tagesmodus lehnt Schritte ueber
    DAILY_MAX_GAP_DAYS als Luecke ab; Halbjahrespunkte sind keine Tageskurse."""
    out = []
    for (d0, p0), (d1, p1) in zip(pts, pts[1:]):
        a, b = datetime.date.fromisoformat(d0), datetime.date.fromisoformat(d1)
        days = [a + datetime.timedelta(days=i) for i in range((b - a).days + 1)]
        days = [d for d in days if d.weekday() < 5 or d in (a, b)]
        n = len(days) - 1
        for k, d in enumerate(days[:-1]):
            out.append((d.isoformat(), int(round(p0 * (p1 / p0) ** (k / n)))))
    out.append(pts[-1])
    return out


def _daily(SF, currency, pts):
    t = _now()
    with SF() as s:
        for de in DE:
            for ds, close in pts:
                s.add(AssetClassPriceHistory(id=str(uuid.uuid4()), asset_class=de, price_date=ds,
                                             close_rappen=close, currency=currency, source="t",
                                             raw_close_rappen=close,  # H-328: Rohkurs belegt
                                             provider="test", symbol="SYN", return_basis="TR", adjustment_as_of="2026-12-26T00:00:00",  # H-328: belegte Gesamtrendite
                                             created_at=t, updated_at=t))
        s.commit()


def test_daily_eur_mandate_is_converted_into_eur_not_chf(sf):
    mid = _mandate(sf, base_currency="EUR")
    _daily(sf, "USD", [("2023-01-02", 100_00), ("2023-01-03", 100_00)])
    _fx(sf, "USD", [("2023-01-02", 9000), ("2023-01-03", 9000)])
    _fx(sf, "EUR", [("2023-01-02", 10000), ("2023-01-03", 9000)])
    res = _run(sf, mid, resolution="daily")
    assert res["resolution_used"] == "daily"
    assert res["return_currency"] == "EUR"
    # USD in EUR: 0.90 -> 1.00 = +11.11 %; in CHF waere es 0 %.
    assert res["soll"]["rebalanced"]["annual_returns_bps"] == [1111]
    assert "in EUR umgerechnet" in res["note"]


def test_daily_eur_mandate_without_eur_rates_is_typed_block(sf):
    mid = _mandate(sf, base_currency="EUR")
    _daily(sf, "USD", [("2023-01-02", 100_00), ("2023-01-03", 101_00)])
    _fx(sf, "USD", [("2023-01-02", 9000), ("2023-01-03", 9000)])
    res = _run(sf, mid, resolution="daily")
    assert res["resolution_used"] == "daily"
    assert res["soll"] is None
    assert res["blocked"]["reason_code"] == ReasonCode.BACKTEST_FX_RATE_MISSING


def test_daily_prices_without_currency_are_typed_block(sf):
    mid = _mandate(sf)
    _daily(sf, None, [("2023-01-02", 100_00), ("2023-01-03", 101_00)])
    res = _run(sf, mid, resolution="daily")
    assert res["blocked"]["reason_code"] == ReasonCode.BACKTEST_RETURN_CURRENCY_UNKNOWN
