"""int4c I-5 / H-349 P2-INT-1 (#1177 x #1178): Sprungpruefung am
fortgeschriebenen Jahresendtag.

#1178 bewertet jede Reihe an ihrem eigenen letzten Handelstag L_i(Y) und
traegt den Kurs auf den Jahresschluss der Achse E(Y) (spaetester L_i(Y)). Die
Sprungpruefung aus #1177 suchte den Rohkurs am Vortag d_prev = E(Y) -- dort
hat die Reihe keinen eigenen Kurs. Folge: «ohne belegten Rohkurs
(Altbestand)» mit dem Datum E(Y). Richtig: der Rohkurs des letzten echten
Handelstags L_i(Y) der Reihe und dieses Datum. Vorlage: Probe n6_jump.py des
Pruefers A1179c.
"""
from __future__ import annotations

import datetime as dt
import uuid

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from database import Base
from models import allocation, clients, mandates, profiling, review, snapshots, tenant, users, wealth  # noqa: F401
from models.snapshots import AssetClassPriceHistory
from services.backtest_data import load_daily_returns_series

SIX = [dt.date(2019, 12, 19), dt.date(2019, 12, 20), dt.date(2019, 12, 23), dt.date(2019, 12, 27),
       dt.date(2019, 12, 30), dt.date(2020, 1, 3), dt.date(2020, 1, 6)]
NYSE = [dt.date(2019, 12, 19), dt.date(2019, 12, 20), dt.date(2019, 12, 23), dt.date(2019, 12, 27),
        dt.date(2019, 12, 30), dt.date(2019, 12, 31), dt.date(2020, 1, 3), dt.date(2020, 1, 6)]


@pytest.fixture()
def sf(tmp_path):
    eng = create_engine(f"sqlite:///{tmp_path / 'jump.db'}")
    Base.metadata.create_all(bind=eng)
    yield sessionmaker(bind=eng, expire_on_commit=False)
    eng.dispose()


def _seed(sf, *, raw_confirms: bool):
    """Aktien: SIX-Reihe (letzter Handelstag 30.12.2019), +20 % bis 3.1.2020;
    die vier anderen Reihen NYSE (31.12.2019). ``raw_confirms``: der Rohkurs
    bewegt sich mit (Marktbewegung) bzw. bleibt (Bereinigungssprung)."""
    t = "2026-12-28T00:00:00"
    with sf() as s:
        for de, days, src in (("Aktien", SIX, "nav:CH1@XSWX"), ("Obligationen", NYSE, "nav:US1@XNYS"),
                              ("Immobilien", NYSE, "nav:US1@XNYS"), ("Alternative", NYSE, "nav:US1@XNYS"),
                              ("Liquiditaet", NYSE, "nav:US1@XNYS")):
            for i, d in enumerate(days):
                close = raw = 1_000_000 + i * 100
                if de == "Aktien" and d >= dt.date(2020, 1, 3):
                    close = 1_200_000 + i * 100
                    raw = close if raw_confirms else raw
                s.add(AssetClassPriceHistory(
                    id=str(uuid.uuid5(uuid.NAMESPACE_URL, f"int4c/{de}/{d}")), asset_class=de,
                    price_date=d.isoformat(), close_rappen=close, raw_close_rappen=raw, currency="CHF",
                    source=src, provider="test", symbol="SYN", return_basis="TR",
                    adjustment_as_of="2026-12-26T00:00:00", created_at=t, updated_at=t))
        s.commit()


def _equities_jump(sf):
    with sf() as s:
        _anchor, _series, meta = load_daily_returns_series(s, 2020, 2020)
    assert meta["year_end_valuation"]["2019"]["equities"] == "2019-12-30"
    checks = [c for c in meta["price_jump_checks"] if c["series"] == "equities"]
    assert len(checks) == 1
    return checks[0], meta.get("series_findings", {}).get("equities") or []


def test_market_move_after_carried_year_end_reads_own_last_trading_day(sf):
    _seed(sf, raw_confirms=True)
    check, findings = _equities_jump(sf)
    assert check["verdict"] == "market_move"
    assert (check["previous_date"], check["date"]) == ("2019-12-30", "2020-01-03")
    # Orakel: (1'200'500 / 1'000'400 - 1) in bp, Rohkurs = Schlusskurs
    expected = (1_200_500 / 1_000_400 - 1) * 10_000
    assert check["move_bps"] == pytest.approx(expected, abs=1e-6)
    assert check["raw_move_bps"] == pytest.approx(expected, abs=1e-6)
    assert findings == []


def test_unexplained_jump_after_carried_year_end_is_blocked_with_its_real_date(sf):
    _seed(sf, raw_confirms=False)
    check, findings = _equities_jump(sf)
    assert check["verdict"] == "adjustment_jump"
    assert (check["previous_date"], check["date"]) == ("2019-12-30", "2020-01-03")
    assert len(findings) == 1
    found = findings[0]
    assert found["reason_code"] == "BACKTEST_DAILY_PRICE_JUMP_UNEXPLAINED"
    assert found["cause"] == "adjustment_jump" and found["previous_date"] == "2019-12-30"
    assert "vom 30.12.2019 auf den 03.01.2020" in found["message"]
    assert "Altbestand" not in found["message"]
