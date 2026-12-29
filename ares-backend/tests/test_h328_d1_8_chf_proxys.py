"""D1-8 / D1-9 (H-328 P1-1, P1-3): Ersatzreihen nach Referenzwaehrung CHF.

Befund: Ein CHF-Mandat rechnete Liquiditaet und Obligationen mit US-Reihen
(Geldmarkt USA, Anleihen USA), ungesichert in CHF umgerechnet. Fuer einen
Schweizer Kunden ist das eine falsche Datengrundlage.

Vertrag (alle Daten aus aufgezeichneten Anbieterantworten, kein Netz):
* Liquiditaet CHF = SARON (SNB-Datenportal) ueber Kalendertage aufgezinst --
  dieselbe Funktion liefert die Liquiditaet des Stresskatalogs;
* Obligationen CHF = Gesamtrendite-Reihe Anleihen Schweiz aus den amtlichen
  Jahreskennzahlen (2018-2024); fehlende Jahre gesperrt, nie die US-Reihe;
* Aktien Schweiz = SPI-Gesamtrendite-Index (^SSHI), mit den amtlichen
  Jahresendstaenden abgeglichen;
* EUR- und USD-Mandate unveraendert;
* Katalog: Anbieter-Vertrag (Waehrung, Instrumentart, Datenbeginn,
  Ausschuettungen) gegen die aufgezeichnete Antwort;
* Erholungsdauer nur aus Gesamtrendite, sonst «nicht berechnet»;
* Drift ohne Umrechnung fail-closed;
* Bezeichnungen der Sub-Anlageklassen eine Quelle (App, PDF, API).
"""
from __future__ import annotations

import datetime
import json
import re
import uuid
from datetime import date as Date
from decimal import Decimal
from fractions import Fraction
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import configure_mappers, sessionmaker

from database import Base
from models import (  # noqa: F401
    allocation, clients, mandates, profiling, review, snapshots, tenant, users, wealth,
)

configure_mappers()

from core.reason_codes import ReasonCode  # noqa: E402
from models.mandates import Mandate  # noqa: E402
from models.snapshots import AssetClassAnnualReturn  # noqa: E402

FIX = Path(__file__).resolve().parent / "fixtures" / "market_data"
ROOT = Path(__file__).resolve().parents[2]
SNB = json.loads((FIX / "snb_zirepo_saron_H0_2026-12-28.json").read_text(encoding="utf-8"))
YAHOO = json.loads((FIX / "d1chf_yahoo_raw_2026-12-28.json").read_text(encoding="utf-8"))
META = json.loads((FIX / "yahoo_catalog_metadata_2026-12-28.json").read_text(encoding="utf-8"))
SIX = json.loads((FIX / "six_year_end_key_figures_2018_2024.json").read_text(encoding="utf-8"))

W_40_30 = {"equities": 4000, "bonds": 3000, "real_estate": 1000, "alternatives": 1000, "liquidity": 1000}
TOP = {"equities": ("Aktien", "URTH"), "bonds": ("Obligationen", "AGG"), "real_estate": ("Immobilien", "VNQ"),
       "alternatives": ("Alternative", "GLD"), "liquidity": ("Liquiditaet", "BIL")}
CAL = "ares-trading-calendar/test"


def _fixings():
    return [(Date.fromisoformat(d), Decimal(str(v))) for d, v in SNB["values"]]


def _year_end(symbol: str, year: int, field: int = 2) -> float:
    """Letzter Dezemberkurs (Adj Close = 2, Close = 1) der aufgezeichneten Reihe."""
    rows = [r for r in YAHOO["december_bars"][symbol] if r[0].startswith(f"{year}-12")]
    return rows[-1][field]


def _fx_year_end(ccy: str, year: int) -> float:
    rows = [r for r in YAHOO["fx_december"][ccy] if r[0].startswith(f"{year}-12")]
    return rows[-1][1]


# ---------------------------------------------------------------------------
# Katalog (D1-9 / P1-3)
# ---------------------------------------------------------------------------

def test_catalog_chf_series_and_removed_dead_symbols():
    from services.market_data.symbol_catalog import (
        HEDGE_UNPROVEN, KIND_FUTURE, KIND_INDEX, KIND_RATE, PROVIDER_REFERENCE, PROVIDER_SNB,
        SUB_ASSET_CATALOG, series_matches_sub_asset,
    )
    rows = {(ps.provider, ps.symbol): (key, ps) for key, sub in SUB_ASSET_CATALOG.items()
            for ps in sub.provider_symbols}
    key, sshi = rows[("yfinance", "^SSHI")]
    assert key == "Aktien_CH" and sshi.instrument_kind == KIND_INDEX and sshi.currency == "CHF"
    assert sshi.is_total_return and sshi.trading_venue == "XSWX"
    key, saron = rows[(PROVIDER_SNB, "zirepo/D0(H0)")]
    assert key == "Liquiditaet_CHF" and saron.instrument_kind == KIND_RATE and saron.is_yield
    assert saron.calendar_day_accrual and saron.currency == "CHF"
    key, sbi = rows[(PROVIDER_REFERENCE, "SBR14T")]
    assert key == "Obligationen_CH_IG" and sbi.is_total_return and sbi.data_starts == 2018
    # tote bzw. nicht belegte Reihen
    assert ("yfinance", "CSBGC.SW") not in rows and ("yfinance", "^SPIEX") not in rows
    assert META["CSBGC.SW"]["rows"] == 0 and META["^SPIEX"]["rows"] == 0
    # AGGG.L: belegt ungesichert USD (Anteilsklasse), passt nie zu «in CHF abgesichert»
    key, aggg = rows[("yfinance", "AGGG.L")]
    assert aggg.hedged_to is None and aggg.hedged_to != HEDGE_UNPROVEN and aggg.currency == "USD"
    assert "USD (Dist)" in META["AGGG.L"]["longName"] and "Hedged" not in META["AGGG.L"]["longName"]
    assert not series_matches_sub_asset(aggg, SUB_ASSET_CATALOG[key])
    # Gold: Gesamtrendite ueber GLD, der Terminkontrakt bleibt Kursreihe
    gold = SUB_ASSET_CATALOG["Alternative_Gold"]
    assert gold.provider_symbols[0].symbol == "GLD" and gold.provider_symbols[0].is_total_return
    _key, gcf = rows[("yfinance", "GC=F")]
    assert gcf.instrument_kind == KIND_FUTURE and not gcf.is_total_return


_KIND_BY_TYPE = {"ETF": {"ETF"}, "INDEX": {"INDEX", "RATE"}, "FUTURE": {"FUTURE"},
                 "CRYPTOCURRENCY": {"SPOT"}, "CURRENCY": {"SPOT"}}


def test_provider_contract_against_recorded_response():
    """Jede yfinance-Katalogzeile: Waehrung und Instrumentart wie in der
    aufgezeichneten Anbieterantwort, Daten vorhanden, Datenbeginn nicht
    frueher als der erste Kurs, Gesamtrendite-ETF ohne doppelt erfasste
    Ausschuettungen."""
    from services.market_data.symbol_catalog import SUB_ASSET_CATALOG
    checked = 0
    for key, sub in SUB_ASSET_CATALOG.items():
        for ps in sub.provider_symbols:
            if ps.provider != "yfinance":
                continue
            meta = META[ps.symbol]
            assert meta["rows"] > 0, ps.symbol
            assert meta["currency"] == (ps.currency or sub.currency), ps.symbol
            assert ps.instrument_kind in _KIND_BY_TYPE[meta["instrumentType"]], ps.symbol
            assert ps.data_starts >= int(meta["first_bar"][:4]), ps.symbol
            if ps.instrument_kind == "ETF" and ps.is_total_return:
                assert meta["duplicate_dividend_events"] == [], ps.symbol
            checked += 1
    assert checked == 21


def test_rejected_chf_funds_have_duplicated_distributions():
    """Belegter Ausschlussgrund: CH-Fondsreihen mit doppelt erfassten Ausschuettungen."""
    from services.market_data.symbol_catalog import SUB_ASSET_CATALOG
    rejected = ("CHSPI.SW", "CSSMI.SW", "CHCORP.SW", "CSBGC7.SW", "CSBGC0.SW", "CSBGC3.SW")
    for symbol in rejected:
        assert len(META[symbol]["duplicate_dividend_events"]) >= 11, symbol
    # keine abgelehnte (und keine delistete) Fondsreihe im Katalog
    used = {ps.symbol for sub in SUB_ASSET_CATALOG.values() for ps in sub.provider_symbols}
    assert used.isdisjoint({*rejected, "CSBGC.SW"})


# ---------------------------------------------------------------------------
# Aktien Schweiz: ^SSHI = amtliche SPI-Jahresendstaende
# ---------------------------------------------------------------------------

SPI_OFFICIAL = {2018: ("9'830.1", "-8,6%"), 2019: ("12'837.5", "30.6%"), 2020: ("13,327.9", "3.8%"),
                2021: ("16,444.5", "23.4%"), 2022: ("13,734.9", "-16.5%"), 2023: ("14,571.2", "6.1%"),
                2024: ("15,472.3", "6.2%")}


def _num(text: str) -> Fraction:
    return Fraction(text.replace("'", "").replace(",", "") if "," in text and "." in text
                    else text.replace("'", "").replace(",", "."))


def test_sshi_matches_official_spi_year_end_levels():
    from services.market_data.symbol_catalog import SUB_ASSET_CATALOG
    first = SUB_ASSET_CATALOG["Aktien_CH"].provider_symbols[0]
    assert (first.symbol, first.is_total_return, first.currency) == ("^SSHI", True, "CHF")
    for year, (level, change) in SPI_OFFICIAL.items():
        excerpt = " ".join(SIX[str(year)]["excerpts"])
        assert level in excerpt and change.rstrip("%") in excerpt
        ours = Fraction(str(_year_end("^SSHI", year, field=1)))
        # publiziert auf 0.1 Punkte: |Abweichung| <= 0.05 (exakt, ganzzahlig in 1/100)
        assert abs(ours - _num(level)) * 100 <= 5, year
        prev = Fraction(str(_year_end("^SSHI", year - 1, field=1)))
        pct = (ours / prev - 1) * 100
        published = _num(change.rstrip("%"))
        assert abs(pct - published) * 100 <= 5, year


def test_chf_fund_adjusted_close_overstates_spi():
    """Beleg der Ablehnung: bereinigter Kurs der Fondsreihe 2020 >1 Pp ueber dem Index."""
    sshi = _year_end("^SSHI", 2020, 1) / _year_end("^SSHI", 2019, 1) - 1
    fund = _year_end("CHSPI.SW", 2020) / _year_end("CHSPI.SW", 2019) - 1
    assert fund - sshi > 0.03
    from services.market_data.symbol_catalog import SUB_ASSET_CATALOG
    assert all(ps.instrument_kind == "INDEX" for ps in SUB_ASSET_CATALOG["Aktien_CH"].provider_symbols)


# ---------------------------------------------------------------------------
# Anleihen Schweiz: amtliche Jahreskennzahlen
# ---------------------------------------------------------------------------

def test_reference_bond_returns_are_published_and_consistent_with_levels():
    from services.market_data.symbol_catalog import (
        PROVIDER_REFERENCE, REFERENCE_ANNUAL_RETURNS, SUB_ASSET_CATALOG, reference_annual_return_bps,
    )
    ps = next(p for p in SUB_ASSET_CATALOG["Obligationen_CH_IG"].provider_symbols if p.provider == PROVIDER_REFERENCE)
    table = REFERENCE_ANNUAL_RETURNS[(ps.provider, ps.symbol)]
    assert sorted(table) == list(range(2018, 2025))
    expected = {2018: 10, 2019: 310, 2020: 90, 2021: -180, 2022: -1210, 2023: 740, 2024: 540}
    for year, (ret, level) in table.items():
        assert reference_annual_return_bps(ps, year) == expected[year]
        text = " ".join(SIX[str(year)]["excerpts"])
        assert re.search(rf"SBI\S* AAA-BBB Total Return (reached )?{re.escape(level)}", text), year
        assert ret.replace(".", ",") in text or ret in text, year
        if year - 1 in table:
            # Rundungsintervalle schneiden: Stand +-0.05, Rendite +-0.05 Pp.
            lo_l, hi_l = _num(level) - Fraction(1, 20), _num(level) + Fraction(1, 20)
            prev = _num(table[year - 1][1])
            lo_p, hi_p = prev - Fraction(1, 20), prev + Fraction(1, 20)
            ratio_lo, ratio_hi = (lo_l / hi_p - 1) * 100, (hi_l / lo_p - 1) * 100
            r = _num(ret)
            assert ratio_lo <= r + Fraction(1, 20) and r - Fraction(1, 20) <= ratio_hi, year
    assert reference_annual_return_bps(ps, 2017) is None and reference_annual_return_bps(ps, 2025) is None


# ---------------------------------------------------------------------------
# Liquiditaet CHF: eine Funktion fuer Backtest und Stress
# ---------------------------------------------------------------------------

_STRESS_WINDOWS = {
    "2000": (Date(1999, 12, 31), Date(2000, 12, 31)), "2001": (Date(2000, 12, 31), Date(2001, 12, 31)),
    "2002": (Date(2001, 12, 31), Date(2002, 12, 31)), "2008": (Date(2007, 12, 31), Date(2008, 12, 31)),
    "2009": (Date(2008, 12, 31), Date(2009, 12, 31)), "2022": (Date(2021, 12, 31), Date(2022, 12, 31)),
    "31.12.2019–23.3.2020": (Date(2019, 12, 31), Date(2020, 3, 23)),
    "23.3.–31.12.2020": (Date(2020, 3, 23), Date(2020, 12, 31)),
}


def test_stress_catalog_liquidity_is_the_backtest_function():
    from core.stress_catalog import STRESS_CATALOG
    from services.market_data.sub_asset_backfill import money_market_period_return, money_market_return_bps
    seen = 0
    for scenario in STRESS_CATALOG:
        for entry in scenario["annual_returns_bps"]:
            src = entry["sources"]["liquidity"]
            if not str(src["source"]).startswith("H-317 S2 "):
                continue
            start, end = _STRESS_WINDOWS[src["source"][len("H-317 S2 "):]]
            growth, reason = money_market_period_return(_fixings(), start, end)
            assert reason is None
            assert money_market_return_bps(growth) == entry["liquidity"], (scenario["id"], start)
            seen += 1
    assert seen == 8


def _oracle_saron_bps(start: Date, end: Date) -> int:
    """Unabhaengig: Tag fuer Tag, Satz des letzten Fixings, ACT/360 je Intervall."""
    fix = {Date.fromisoformat(d): Fraction(str(v)) for d, v in SNB["values"]}
    days = sorted(fix)
    growth = Fraction(1)
    current = max(d for d in days if d <= start)
    seg_start, rate = start, fix[current]
    day = start
    while day < end:
        nxt = day + datetime.timedelta(days=1)
        if nxt in fix or nxt == end:
            growth *= 1 + rate / 100 * (nxt - seg_start).days / 360
            seg_start = nxt
            rate = fix.get(nxt, rate)
        day = nxt
    bps = (growth - 1) * 10000
    return int(bps + Fraction(1, 2)) if bps >= 0 else -int(-bps + Fraction(1, 2))


def test_money_market_function_matches_independent_oracle():
    from services.market_data.sub_asset_backfill import money_market_period_return, money_market_return_bps
    for year in range(2015, 2026):
        growth, _r = money_market_period_return(_fixings(), Date(year - 1, 12, 31), Date(year, 12, 31))
        assert money_market_return_bps(growth) == _oracle_saron_bps(Date(year - 1, 12, 31), Date(year, 12, 31)), year


def test_money_market_function_fails_closed_on_gaps_and_quote():
    from services.market_data.sub_asset_backfill import money_market_period_return
    fx = [(d, r) for d, r in _fixings() if not (Date(2021, 3, 1) <= d <= Date(2021, 3, 20))]
    assert money_market_period_return(fx, Date(2020, 12, 31), Date(2021, 12, 31))[0] is None
    assert money_market_period_return(_fixings(), Date(2020, 12, 31), Date(2021, 12, 31), "DISCOUNT_ACT360")[0] is None
    assert money_market_period_return(_fixings(), Date(1999, 1, 1), Date(1999, 12, 31))[0] is None


# ---------------------------------------------------------------------------
# Backfill: Quelle -> Import (SNB, amtliche Jahreswerte)
# ---------------------------------------------------------------------------

class _FakeSNB:
    def __init__(self):
        self.calls = []

    def get_series(self, code, start, end):
        from services.market_data.macro.base import MacroPoint
        self.calls.append((code, start, end))
        return [MacroPoint(date=d, value=v, series_code=code, source="snb")
                for d, v in _fixings() if start <= d <= end]


@pytest.fixture()
def sf(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'd1chf.db'}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    SF = sessionmaker(autocommit=False, autoflush=False, expire_on_commit=False, bind=engine)
    yield SF
    engine.dispose()


def _backfill_chf(db, to_year=2025):
    from services.market_data.aggregator import MarketDataAggregator
    from services.market_data.sub_asset_backfill import backfill_sub_asset_annual_returns
    snb = _FakeSNB()
    out = backfill_sub_asset_annual_returns(
        db, MarketDataAggregator([]), from_year=2015, to_year=to_year,
        sub_asset_keys=["Liquiditaet_CHF", "Obligationen_CH_IG"], snb_provider=snb)
    db.commit()
    return out, snb


def test_backfill_writes_saron_and_reference_rows(sf):
    with sf() as db:
        out, snb = _backfill_chf(db)
        assert snb.calls and snb.calls[0][0] == "zirepo/D0(H0)"
        rows = {(r.sub_asset_class, r.year): r for r in db.query(AssetClassAnnualReturn).all()}
    for year in range(2015, 2026):
        row = rows[("Liquiditaet_CHF", year)]
        assert row.return_bps == _oracle_saron_bps(Date(year - 1, 12, 31), Date(year, 12, 31))
        assert row.return_basis == "MODEL_ACCRUAL" and row.return_currency == "CHF"
        assert row.source == "backfill:snb:zirepo/D0(H0):yield_accrual"
        assert row.calendar_version == "kalendertage-act360" and row.trading_venue is None
    for year, bps in {2018: 10, 2019: 310, 2020: 90, 2021: -180, 2022: -1210, 2023: 740, 2024: 540}.items():
        row = rows[("Obligationen_CH_IG", year)]
        assert (row.return_bps, row.return_basis, row.return_currency) == (bps, "TR", "CHF")
        assert row.source == "backfill:reference:SBR14T" and row.calendar_version == "amtliche-jahreskennzahl"
    assert not any((("Obligationen_CH_IG", y) in rows) for y in (2015, 2016, 2017, 2025))
    codes = {(e.get("sub_asset_class"), e.get("year"), e.get("code")) for e in out["errors"]}
    assert ("Obligationen_CH_IG", 2025, "RETURN_REFERENCE_YEAR_MISSING") in codes


def test_snb_provider_selects_one_series_and_range():
    from services.market_data.exceptions import ProviderError
    from services.market_data.macro.providers.snb import SNBMacroProvider

    class _Resp:
        status_code = 200

        def __init__(self, payload):
            self._p = payload

        def json(self):
            return self._p

    class _Session:
        def __init__(self, payload):
            self.payload, self.calls = payload, []

        def get(self, url, headers=None, timeout=None, params=None):
            self.calls.append((url, params))
            return _Resp(self.payload)

    one = {"timeseries": [{"values": [{"date": "2024-01-03", "value": 1.7}]}]}
    session = _Session(one)
    points = SNBMacroProvider(session=session).get_series("zirepo/D0(H0)", Date(2024, 1, 1), Date(2024, 1, 31))
    assert [p.value for p in points] == [Decimal("1.7")]
    assert session.calls[0][1] == {"dimSel": "D0(H0)", "fromDate": "2024-01-01", "toDate": "2024-01-31"}
    two = {"timeseries": [one["timeseries"][0], one["timeseries"][0]]}
    with pytest.raises(ProviderError):
        SNBMacroProvider(session=_Session(two)).get_series("zirepo/D0(H0)", Date(2024, 1, 1), Date(2024, 1, 31))


# ---------------------------------------------------------------------------
# Backtest: CHF-Set, EUR/USD unveraendert, Orakel
# ---------------------------------------------------------------------------

def _usd_top_rows(SF, years):
    from tests.test_h292_bt01_backtest_fx import _annual
    for year in years:
        for bucket, (de, symbol) in TOP.items():
            r = _year_end(symbol, year) / _year_end(symbol, year - 1) - 1
            _annual(SF, year, {de: int(round(r * 10000))}, currency="USD", source=f"backfill:{symbol}",
                    calendar_version=CAL)


def _fx_rows(SF, ccy, years):
    from tests.test_h292_bt01_backtest_fx import _fx
    pts = []
    for year in years:
        rows = [r for r in YAHOO["fx_december"][ccy] if r[0].startswith(f"{year}-12")]
        pts.append((rows[-1][0], int(round(rows[-1][1] * 10000))))
    _fx(SF, ccy, pts)


def _setup(SF, base_currency="CHF", bloomberg_bonds=False):
    from tests.test_h292_bt01_backtest_fx import _annual, _mandate
    years = range(2015, 2025)
    _usd_top_rows(SF, years)
    _fx_rows(SF, "USD", range(2014, 2025))
    _fx_rows(SF, "EUR", range(2014, 2025))
    with SF() as db:
        _backfill_chf(db, to_year=2024)
    if bloomberg_bonds:
        for year, bps in {2015: 210, 2016: 130, 2017: 10}.items():
            _annual(SF, year, {"Obligationen_CH_IG": bps}, currency="CHF", sub=True,
                    source="backfill:bloomberg:SBR14T Index", calendar_version=CAL)
    return _mandate(SF, base_currency=base_currency, weights=W_40_30)


def _run(SF, mid, **kw):
    from services.backtest_strategy import run_strategy_backtest
    with SF() as s:
        return run_strategy_backtest(s, s.get(Mandate, mid), **kw)


def _round_half_away(x: Fraction) -> int:
    return int(x + Fraction(1, 2)) if x >= 0 else -int(-x + Fraction(1, 2))


def _oracle_chf(years):
    """Unabhaengig aus den Rohreihen: USD-Reihen auf ganze bp (Speichervertrag),
    in CHF ueber Jahresend-Kurse (4 Dezimalen), CHF-Reihen direkt, jaehrlich
    auf 40/30/10/10/10 zurueckgefuehrt."""
    sbi = {2018: 10, 2019: 310, 2020: 90, 2021: -180, 2022: -1210, 2023: 740, 2024: 540}
    out = {}
    for year in years:
        # Speichervertrag des Kursimports: int(round(Kurs * 10000)) (wie
        # services.market_data.asset_class_price_backfill), dokumentierte Rundung.
        fx = Fraction(int(round(_fx_year_end("USD", year) * 10000)),
                      int(round(_fx_year_end("USD", year - 1) * 10000)))
        r = {}
        for bucket in ("equities", "real_estate", "alternatives"):
            sym = TOP[bucket][1]
            native = Fraction(int(round((_year_end(sym, year) / _year_end(sym, year - 1) - 1) * 10000)), 10000)
            r[bucket] = (1 + native) * fx - 1
        r["bonds"] = Fraction(sbi[year], 10000)
        r["liquidity"] = Fraction(_oracle_saron_bps(Date(year - 1, 12, 31), Date(year, 12, 31)), 10000)
        out[year] = sum(Fraction(W_40_30[b], 10000) * r[b] for b in W_40_30)
    return out


def test_chf_mandate_uses_swiss_bonds_and_saron_oracle(sf):
    mid = _setup(sf)
    res = _run(sf, mid, start_year=2018, end_year=2024)
    assert not res.get("blocked"), res.get("blocked")
    prov = res["series_provenance"]
    assert prov["bonds"] == {"currencies": ["CHF"], "proxy_name": "Anleihen Schweiz (Investment Grade)",
                             "proxy_kind": "index_total_return"}
    assert prov["liquidity"] == {"currencies": ["CHF"], "proxy_name": "Geldmarkt Schweiz", "proxy_kind": "rate"}
    assert prov["equities"]["currencies"] == ["USD"]  # Welt-Aktien, ungesichert umgerechnet
    assert res["reference_proxy_set"]["buckets"]["bonds"]["substituted_years"] == list(range(2018, 2025))
    assert res["risk_free_bps"] is not None  # SARON in CHF
    oracle = _oracle_chf(range(2018, 2025))
    ares = res["soll"]["rebalanced"]["annual_returns_bps"]
    assert ares == [_round_half_away(oracle[y] * 10000) for y in range(2018, 2025)]
    wealth = Fraction(100_000_00)
    for y in range(2018, 2025):
        wealth *= 1 + oracle[y]
    assert abs(res["soll"]["rebalanced"]["wealth_path_rappen"][-1][1] - wealth) <= 1


def test_chf_period_with_unbacked_bond_years_is_blocked(sf):
    mid = _setup(sf)
    res = _run(sf, mid, start_year=2015, end_year=2024)
    assert res["blocked"]["reason_code"] == ReasonCode.BACKTEST_REFERENCE_SERIES_MISSING.value
    assert "Anleihen Schweiz (Investment Grade)" in res["blocked"]["message"]
    assert "2015–2017" in res["blocked"]["message"]
    assert res["blocked"]["missing"][0]["years"] == [2015, 2016, 2017]


def test_chf_without_period_shortens_with_reason(sf):
    mid = _setup(sf)
    res = _run(sf, mid)
    assert (res["start_year"], res["end_year"]) == (2018, 2024)
    assert any("2015–2017 keine belegte Gesamtrendite in CHF" in w for w in res["warnings"])


def test_chf_with_licensed_bonds_covers_full_period(sf):
    mid = _setup(sf, bloomberg_bonds=True)
    res = _run(sf, mid, start_year=2015, end_year=2024)
    assert not res.get("blocked")
    assert res["series_provenance"]["bonds"]["currencies"] == ["CHF"]


@pytest.mark.parametrize("ccy", ["EUR", "USD"])
def test_eur_and_usd_mandates_unchanged(sf, ccy, monkeypatch):
    mid = _setup(sf, base_currency=ccy)
    res = _run(sf, mid, start_year=2015, end_year=2024)
    assert not res.get("blocked")
    assert "reference_proxy_set" not in res
    assert res["series_provenance"]["bonds"]["proxy_name"] == "Anleihen USA (Gesamtmarkt, Investment Grade)"
    assert res["series_provenance"]["liquidity"]["currencies"] == ["USD"]
    assert "reference_proxy_set" not in _evidence(sf, res, monkeypatch)["payload"]["used"]


def test_chf_daily_request_with_weighted_bonds_runs_annual(sf):
    """Tageskurse der Standard-Proxies lauten auf USD: ein CHF-Mandat mit
    Obligationen/Liquiditaet rechnet dann im Jahresmodus mit den Schweizer
    Reihen; ohne Gewicht auf diesen Klassen bleibt der Tagesmodus."""
    from core.customer_terms import BACKTEST_DAILY_REFERENCE_SERIES_TEXT
    from tests.test_h292_bt01_backtest_fx import _mandate
    from tests.test_h328_daily_provenance import Agg, _backfill
    _backfill(sf, Agg(), 2022, 2023)
    _usd_top_rows(sf, range(2022, 2024))
    _fx_rows(sf, "USD", range(2021, 2024))
    with sf() as db:
        _backfill_chf(db, to_year=2024)
    res = _run(sf, _mandate(sf, weights=W_40_30), start_year=2023, end_year=2023, resolution="daily")
    assert res["resolution_used"] == "annual"
    assert BACKTEST_DAILY_REFERENCE_SERIES_TEXT in res["warnings"]
    assert res["series_provenance"]["bonds"]["currencies"] == ["CHF"]


def test_chf_daily_without_bonds_and_liquidity_stays_daily(sf):
    from core.customer_terms import BACKTEST_DAILY_REFERENCE_SERIES_TEXT
    from tests.test_h292_bt01_backtest_fx import _mandate
    from tests.test_h328_daily_provenance import Agg, _backfill
    _backfill(sf, Agg(), 2022, 2023)
    eq = {"equities": 10000, "bonds": 0, "real_estate": 0, "alternatives": 0, "liquidity": 0}
    res = _run(sf, _mandate(sf, weights=eq), start_year=2023, end_year=2023, resolution="daily")
    assert res["resolution_used"] == "daily"
    assert BACKTEST_DAILY_REFERENCE_SERIES_TEXT not in res["warnings"]


def _evidence(SF, res, monkeypatch=None):
    """Fingerabdruck; mit ``monkeypatch`` zusaetzlich die gehashte Nutzlast."""
    import services.backtest_strategy as bs
    seen = []
    if monkeypatch is not None:
        real = bs.evidence_hash
        monkeypatch.setattr(bs, "evidence_hash", lambda payload, **kw: (seen.append(payload), real(payload, **kw))[1])
    with SF() as s:
        out = bs.backtest_input_evidence(s, res, parameters={})
    if monkeypatch is not None:
        monkeypatch.undo()
        out = {**out, "payload": seen[0]}
    return out


def test_fingerprint_contains_substituted_rows(sf, monkeypatch):
    mid = _setup(sf)
    res = _run(sf, mid, start_year=2018, end_year=2024)
    ev = _evidence(sf, res, monkeypatch)["payload"]
    assert ev["used"]["reference_proxy_set"]["buckets"]["liquidity"]["series_key"] == "Liquiditaet_CHF"
    subs = {row[2] for row in ev["data"]["annual_returns"] if row[2]}
    assert subs == {"Liquiditaet_CHF", "Obligationen_CH_IG"}
    # eine geaenderte Schweizer Reihe aendert den Fingerabdruck
    before = _evidence(sf, res)["input_evidence_hash"]
    with sf() as s:
        row = s.query(AssetClassAnnualReturn).filter_by(sub_asset_class="Obligationen_CH_IG", year=2020).one()
        row.return_bps += 1
        s.commit()
    assert _evidence(sf, res)["input_evidence_hash"] != before


def test_data_basis_table_rows(sf):
    from core.customer_terms import data_basis_table
    mid = _setup(sf)
    res = _run(sf, mid, start_year=2018, end_year=2024)
    rows = data_basis_table(res["data_source_series"], res["return_basis_series"], "CHF")
    assert rows == [
        ("Aktien", "Aktien Welt (Industrieländer)", "ETF (nach Fondskosten)", "USD",
         "ungesichert in CHF umgerechnet", "Gesamtrendite"),
        ("Obligationen", "Anleihen Schweiz (Investment Grade)", "Index", "CHF", "keine (in CHF)", "Gesamtrendite"),
        ("Immobilien", "Immobilienaktien USA (REIT)", "ETF (nach Fondskosten)", "USD",
         "ungesichert in CHF umgerechnet", "Gesamtrendite"),
        ("Alternative", "Gold", "ETF (nach Fondskosten)", "USD", "ungesichert in CHF umgerechnet", "Gesamtrendite"),
        ("Liquidität", "Geldmarkt Schweiz", "Zinssatz", "CHF", "keine (in CHF)", "Zinsertrag modelliert"),
    ]


# ---------------------------------------------------------------------------
# Stress: Erholungsdauer nur aus Gesamtrendite
# ---------------------------------------------------------------------------

def test_stress_recovery_not_computed_for_price_index_events():
    from core.customer_terms import STRESS_RECOVERY_NOT_COMPUTED
    from core.stress_catalog import STRESS_CATALOG
    from services.backtest_stress import compute_stress_for_weights
    from tests.stress_fx_helpers import IDENTITY_FX
    by_id = {s["id"]: s for s in compute_stress_for_weights({"equities": 6000, "bonds": 4000}, IDENTITY_FX)}
    for sc in STRESS_CATALOG:
        out = by_id.get(sc["id"])
        if out is None or out["max_drawdown_bps"] <= 0:
            continue
        if sc.get("recovery_basis") == "total_return":
            assert out["recovery_months"] == sc["recovery_months"]
        else:
            assert out["recovery_months"] is None
            assert out["recovery_status"] == "not_computed"
            assert out["recovery_text"] == STRESS_RECOVERY_NOT_COMPUTED


# ---------------------------------------------------------------------------
# Drift: ohne Umrechnung fail-closed
# ---------------------------------------------------------------------------

def _drift(SF, mid, base_rows):
    from models.snapshots import StrategySnapshot
    from models.users import User
    from routers.snapshots import get_drift
    from tests.test_h292_bt01_backtest_fx import _annual
    t = "2020-01-01T00:00:00.000Z"
    with SF() as db:
        m = db.get(Mandate, mid)
        adv = db.query(User).first()
        db.add(StrategySnapshot(
            id=str(uuid.uuid4()), mandate_id=mid, snapshot_date="2021-01-01", advisory_assets_rappen=10_000_000,
            risk_profile_score=50, risk_profile_label="Testwert", soll_equities_bps=4000, soll_bonds_bps=3000,
            soll_real_estate_bps=1000, soll_liquidity_bps=1000, soll_alternatives_bps=1000, created_by=adv.id,
            created_at=t, updated_at=t))
        db.commit()
        assert m.base_currency
    for year, ccy, basis in base_rows:
        _annual(SF, year, {de: 500 for de, _s in TOP.values()}, currency=ccy, basis=basis, source="test")
    with SF() as db:
        from models.users import User as U
        return get_drift(mid, db, db.query(U).first())


def test_drift_fail_closed_without_conversion(sf):
    from tests.test_h292_bt01_backtest_fx import _mandate
    mid = _mandate(sf, base_currency="CHF", weights=W_40_30)
    res = _drift(sf, mid, [(2021, "USD", "TR")])
    assert res.has_drift_data is False and "Mandatswährung" in res.unavailable_reason
    assert res.drifted == res.original


def test_drift_ignores_sub_asset_rows(sf):
    from tests.test_h292_bt01_backtest_fx import _annual, _mandate
    mid = _mandate(sf, base_currency="CHF", weights=W_40_30)
    _annual(sf, 2021, {"Aktien_CH": -5000}, currency="CHF", sub=True, source="test")
    res = _drift(sf, mid, [(2021, "CHF", "TR")])
    assert res.has_drift_data is True and res.unavailable_reason is None
    assert res.chart_strategy[-1] == 105.0  # alle Klassen +5 %, die Sub-Zeile (-50 %) zaehlt nicht


def test_drift_needs_total_return(sf):
    from tests.test_h292_bt01_backtest_fx import _mandate
    mid = _mandate(sf, base_currency="CHF", weights=W_40_30)
    res = _drift(sf, mid, [(2022, "CHF", "PR")])
    assert res.has_drift_data is False and "Gesamtrendite" in res.unavailable_reason


# ---------------------------------------------------------------------------
# Bezeichnungen: eine Quelle
# ---------------------------------------------------------------------------

def test_sub_asset_labels_single_source_in_all_channels():
    from core.customer_terms import SUB_ASSET_CLASS_LABELS
    from services.backtest_strategy import SUB_ASSET_LABELS_DE
    from services.market_data.return_provenance import SUB_ASSET_PROXY_NEUTRAL_NAMES
    from services.market_data.symbol_catalog import SUB_ASSET_CATALOG
    assert SUB_ASSET_LABELS_DE == SUB_ASSET_PROXY_NEUTRAL_NAMES == SUB_ASSET_CLASS_LABELS
    assert set(SUB_ASSET_CLASS_LABELS) == set(SUB_ASSET_CATALOG)
    assert SUB_ASSET_CLASS_LABELS["Aktien_EM"] == "Aktien Schwellenländer"
    assert SUB_ASSET_CLASS_LABELS["Aktien_US_Large"] == "Aktien USA (grosse Unternehmen)"
    js = (ROOT / "ares-desktop" / "frontend" / "ares-main-12.js").read_text(encoding="utf-8")
    block = js[js.index("var BT_SUB_ASSET_CATALOG = ["):]
    block = block[:block.index("];")]
    app = dict(re.findall(r"\['([A-Za-z_]+)','[A-Za-z]+','([^']+)'\],", block))
    assert app == SUB_ASSET_CLASS_LABELS
    assert "Emerging Markets" not in block and "(Proxy)" not in block


def test_proxy_set_never_substitutes_a_foreign_currency_sub_row():
    """Eine Sub-Asset-Zeile in anderer Waehrung ist keine Schweizer Reihe:
    das Jahr fehlt (gewichtet -> entfernt), keine Ersetzung."""
    from services.backtest_data import apply_reference_proxy_set
    matrix = {2020: {"bonds": {"bps": 100, "currency": "USD"}, "equities": {"bps": 50, "currency": "USD"}},
              2021: {"bonds": {"bps": 200, "currency": "USD"}, "equities": {"bps": 60, "currency": "USD"}}}
    sub = {2020: {"Obligationen_CH_IG": {"bps": 30, "currency": "USD"}},
           2021: {"Obligationen_CH_IG": {"bps": 40, "currency": "CHF"}}}
    out, meta = apply_reference_proxy_set(matrix, sub, "CHF", {"bonds", "equities"})
    assert sorted(out) == [2021]
    assert out[2021]["bonds"] == {"bps": 40, "currency": "CHF", "series_key": "Obligationen_CH_IG"}
    assert meta["bonds"]["missing_years"] == [2020] and meta["bonds"]["substituted_years"] == [2021]


def test_proxy_set_leaves_rows_without_currency_to_the_currency_check():
    """Altbestand ohne Waehrung ist keine Fremdwaehrung: keine Ersetzung, kein
    Jahresverlust -- die Waehrungspruefung sperrt danach (UNKNOWN)."""
    from services.backtest_data import apply_reference_proxy_set
    matrix = {2022: {"bonds": {"bps": 300, "currency": None}, "liquidity": {"bps": 300, "currency": None}}}
    out, meta = apply_reference_proxy_set(matrix, {}, "CHF", {"bonds", "liquidity"})
    assert out == matrix and meta == {}
