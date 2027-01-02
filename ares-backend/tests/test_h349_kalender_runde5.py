"""H-349 (Pruefer A1179c), Runde 5 zu #1179.

P2-1: Art und Kostenbasis je Reihe. Jede Katalogzeile traegt ihre
Instrumentart (``instrument_kind``); daraus folgen die Kundenbezeichnung
(«Aktien Schwellenländer (ETF, nach Fondskosten)», «… (Index, Gesamtrendite)»)
und die Kostenbasis. «nach Fondskosten» nie, sobald eine Indexreihe (SPXT)
im Benchmark steht.
P3-1: Gold heisst in Hauptreihe und Sub-Asset-Benchmark gleich.
P3-3: Die Quarantaene haengt nicht vom konfigurierten Anbieter ab.
P3-4: Mutanten M3 (Hauptreihe verschiebt ohne «überschreiben») und M4
(belegte Zeilen werden verschoben).
«Beleg offen»: ein solcher Schliesstag gilt nie als bestaetigt.
"""
from __future__ import annotations

import datetime as _dt
import uuid
from datetime import date as Date
from types import SimpleNamespace

import pytest

from models.snapshots import AssetClassAnnualReturn, AssetClassFxHistory
from tests.test_d1_12_annual_calendar_year_end import _Agg, sf  # noqa: F401
from tests.test_h292_bt01_backtest_fx import _annual, _chf_proxy_set, _mandate, _now, _run

W = {"equities": 4000, "bonds": 3000, "real_estate": 1000, "alternatives": 1000, "liquidity": 1000}
MAIN = {"Aktien": "backfill:URTH", "Obligationen": "backfill:AGG", "Immobilien": "backfill:VNQ",
        "Alternative": "backfill:GLD", "Liquiditaet": "backfill:BIL"}


# ---------------------------------------------------------------------------
# P2-1: Instrumentart je Katalogzeile
# ---------------------------------------------------------------------------
def test_every_catalog_row_declares_its_instrument_kind():
    from services.market_data.symbol_catalog import INSTRUMENT_KINDS, SUB_ASSET_CATALOG, ProviderSymbol

    rows = [ps for sub in SUB_ASSET_CATALOG.values() for ps in sub.provider_symbols]
    # D1-8/D1-9: + ^SSHI, SPI, SARON (SNB), amtliche Anleihenzahlen; - CSBGC.SW (delistet), ^SPIEX (tot);
    # d1chf2 (H-354 P1-B): - SSARON/SF0001M (Liquiditaet CHF nur SARON der SNB)
    assert len(rows) == 47 and all(ps.instrument_kind in INSTRUMENT_KINDS for ps in rows)
    kind = {ps.symbol: ps.instrument_kind for ps in rows}
    assert [kind[s] for s in ("EEM", "URTH", "GLD", "SRECHA.SW", "HYG")] == ["ETF"] * 5
    assert [kind[s] for s in ("SPXT Index", "^SP500TR", "MXEF Index", "MXWO Index", "SBR14T Index")] == ["INDEX"] * 5
    assert (kind["GC=F"], kind["BTC-USD"], kind["^IRX"]) == ("FUTURE", "SPOT", "RATE")
    # Fehlt die Angabe, ist das ein Fehler (kein Rueckfall auf eine Annahme).
    with pytest.raises(ValueError, match="Instrumentart"):
        ProviderSymbol("yfinance", "XYZ", currency="USD")
    with pytest.raises(ValueError, match="Instrumentart"):
        ProviderSymbol("yfinance", "XYZ", currency="USD", instrument_kind="Fonds")


def test_fund_cost_basis_follows_the_kind_of_each_series():
    from core.customer_terms import (
        FUND_BASIS_FUNDS,
        FUND_BASIS_INDEX,
        FUND_BASIS_MIXED,
        benchmark_basis_short,
        fund_cost_basis,
    )

    etf = ["Aktien EM", "Aktien Schwellenländer", ["USD"], "index_fund"]
    spxt = ["Aktien USA gross", "Aktien USA (grosse Unternehmen)", ["USD"], "index_total_return"]
    assert fund_cost_basis([etf]) == FUND_BASIS_FUNDS
    assert fund_cost_basis([etf, spxt]) == FUND_BASIS_MIXED
    assert fund_cost_basis([spxt]) == FUND_BASIS_INDEX
    # benannte Reihe ohne belegte Art (aelteres Ergebnis): keine Aussage
    assert fund_cost_basis([etf, ["Gold", "Gold", ["USD"], "market_series"]]) is None
    assert fund_cost_basis([["Aktien", "Aktien Welt (Industrieländer)", ["USD"]]]) is None
    assert benchmark_basis_short(0, [etf, spxt]) == "vor Gebühren"
    assert benchmark_basis_short(0, [etf]) == "nach Fondskosten, ohne Vermögensverwaltungsgebühr"


def _fx_usd(sf):  # noqa: F811
    t = _now()
    with sf() as s:
        d = Date(2014, 12, 1)
        while d <= Date(2025, 1, 10):
            s.add(AssetClassFxHistory(id=str(uuid.uuid4()), currency="USD", price_date=d.isoformat(),
                                      rate_to_chf_x10000=9500 + (d.toordinal() % 7), source="t",
                                      created_at=t, updated_at=t))
            d += _dt.timedelta(days=1)
        s.commit()


def _seed_series(sf, sub_sources, chf_set=True):  # noqa: F811
    for y in range(2015, 2025):
        for i, (key, src) in enumerate(MAIN.items()):
            _annual(sf, y, {key: 150 + 37 * i + y % 5}, currency="USD", source=src)
        for i, (key, (src, ccy)) in enumerate(sub_sources.items()):
            _annual(sf, y, {key: 210 + 53 * i - y % 3}, currency=ccy, source=src, sub=True)
    # D1-8: CHF-Mandat rechnet Obligationen und Liquiditaet mit Schweizer Reihen.
    if chf_set:
        _chf_proxy_set(sf, range(2015, 2025), liquidity_bps=40, real_estate_bps=None if "Immobilien_CH" in sub_sources else 260,
                       bonds_bps=None if "Obligationen_CH_IG" in sub_sources else 120)
    _fx_usd(sf)


def _bench(sf, sub_sources, weights, base_currency="CHF"):  # noqa: F811
    _seed_series(sf, sub_sources, chf_set=base_currency == "CHF")
    res = _run(sf, _mandate(sf, weights=W, base_currency=base_currency), start_year=2015, end_year=2024,
               benchmark_sub_weights_bps=weights)
    assert res.get("blocked") is None, res.get("blocked")
    notice = {n["key"]: n["text"] for n in res["required_notices"]}
    return res, notice


SUB_W = {"Aktien_US_Large": 2000, "Aktien_EM": 1500, "Aktien_Welt": 1500, "Alternative_Gold": 2000,
         "Obligationen_CH_IG": 3000}


@pytest.mark.parametrize("bloomberg", [False, True])
def test_sub_asset_benchmark_names_kind_and_cost_basis_per_series(sf, bloomberg):  # noqa: F811
    us = "backfill:bloomberg:SPXT Index" if bloomberg else "backfill:yfinance:^SP500TR"
    # D1-9: frei = amtliche Jahreskennzahlen (Index), CSBGC.SW ist nicht mehr gelistet.
    ch = "backfill:bloomberg:SBR14T Index" if bloomberg else "backfill:reference:SBR14T"
    res, notice = _bench(sf, {
        "Aktien_US_Large": (us, "USD"), "Aktien_EM": ("backfill:yfinance:EEM", "USD"),
        "Aktien_Welt": ("backfill:yfinance:URTH", "USD"), "Alternative_Gold": ("backfill:yfinance:GLD", "USD"),
        "Obligationen_CH_IG": (ch, "CHF")}, SUB_W)
    text = notice["data_source"]
    assert "Aktien Schwellenländer: Ersatzreihe Aktien Schwellenländer (ETF, nach Fondskosten) (USD)" in text
    assert "Ersatzreihe Aktien Welt (Industrieländer) (ETF, nach Fondskosten) (USD)" in text
    assert "Ersatzreihe Aktien USA (grosse Unternehmen) (Index, Gesamtrendite) (USD)" in text
    # P3-1: Gold in Hauptreihe und Sub-Asset-Benchmark gleich benannt
    assert "Alternative: Ersatzreihe Gold (ETF, nach Fondskosten) (USD)" in text
    assert "Gold: Ersatzreihe Gold (ETF, nach Fondskosten) (USD)" in text
    assert "Ersatzreihe Gold (USD)" not in text
    # d1chf2 (H-354 P3-4/P2-F): frei = veroeffentlichte Jahreswerte mit Quelle; lizenziert = Indexreihe
    ch_kind = "(Index, Gesamtrendite)" if bloomberg else "(Index, Gesamtrendite; Quelle: SIX, veröffentlichte Jahreswerte)"
    assert f"Ersatzreihe Anleihen Schweiz (Investment Grade) {ch_kind} (CHF)" in text
    # Index im Benchmark: nie «nach Fondskosten» (Spaltenkopf und Kostensatz)
    assert res["series_cost_basis"]["benchmark"] == "vor Gebühren"
    assert "Fondskosten sind bereits enthalten und werden nicht" not in notice["costs"]
    assert "Ein Teil der Renditereihen sind Kurse börsengehandelter Indexfonds" in notice["costs"]


def test_all_etf_sub_asset_benchmark_is_after_fund_costs(sf):  # noqa: F811
    res, notice = _bench(sf, {"Aktien_EM": ("backfill:yfinance:EEM", "USD"),
                              "Alternative_Gold": ("backfill:yfinance:GLD", "USD")},
                         {"Aktien_EM": 6000, "Alternative_Gold": 4000},
                         # D1-8: im CHF-Mandat ist die Hauptreihe Obligationen ein Index (Schweizer
                         # Reihe) -> nicht mehr nur Fonds; die reine ETF-Basis gilt im USD-Mandat.
                         base_currency="USD")
    assert res["series_cost_basis"]["benchmark"] == "nach Fondskosten, ohne Vermögensverwaltungsgebühr"
    assert "Fondskosten sind bereits enthalten" in notice["costs"]


def test_bloomberg_sequence_em_and_world_switch_to_the_etf():
    """Folgenliste mit Bloomberg: Aktien EM bis 2002 MXEF (Index, Kursrendite),
    ab 2003 EEM (ETF); Aktien Welt bis 2011 MXWO, ab 2012 URTH."""
    from core.customer_terms import PROXY_KIND_SUFFIX
    from services.market_data.return_provenance import instrument_proxy_kind
    from services.market_data.sub_asset_backfill import _provider_available_for_year
    from services.market_data.symbol_catalog import SUB_ASSET_CATALOG, series_matches_sub_asset

    active = frozenset({"yfinance", "stooq", "bloomberg"})
    for key, switch, index, etf in (("Aktien_EM", 2003, "MXEF Index", "EEM"),
                                    ("Aktien_Welt", 2012, "MXWO Index", "URTH")):
        sub = SUB_ASSET_CATALOG[key]
        cascade = tuple(ps for ps in sub.cascade() if series_matches_sub_asset(ps, sub))
        chosen = {y: _provider_available_for_year(cascade, y, active) for y in range(switch - 2, switch + 2)}
        assert [chosen[y].symbol for y in sorted(chosen)] == [index, index, etf, etf]
        assert PROXY_KIND_SUFFIX[instrument_proxy_kind(chosen[switch - 1])] == "(Index, Kursrendite)"
        assert PROXY_KIND_SUFFIX[instrument_proxy_kind(chosen[switch])] == "(ETF, nach Fondskosten)"


# ---------------------------------------------------------------------------
# P3-3 / P3-4: Quarantaene
# ---------------------------------------------------------------------------
def _legacy(sf, rows):  # noqa: F811
    t = _now()
    with sf() as s:
        for sub, top, year, src, cal in rows:
            s.add(AssetClassAnnualReturn(id=f"{sub or top}-{year}", year=year, asset_class=top,
                                         sub_asset_class=sub, return_bps=777, source=src,
                                         return_currency="USD", return_basis="TR", calendar_version=cal,
                                         created_at=t, updated_at=t))
        s.commit()


class _Bloomberg:
    name = "bloomberg"

    def get_history(self, symbol, start, end):
        return [SimpleNamespace(date=d, close=v, adjusted_close=v, currency="USD")
                for d, v in ((Date(2009, 12, 31), 100), (Date(2010, 12, 31), 110))]


def test_quarantine_does_not_depend_on_the_configured_provider(sf):  # noqa: F811
    """Nur Bloomberg aktiv: Aktien EM rechnet aus MXEF (ohne Kalender), aber EEM
    (yfinance, NYSE) koennte 2010 belegen -> die Altzeile bleibt. STOXX hat in
    keiner Katalogzeile einen Kalender -> verschoben."""
    from services.market_data.sub_asset_backfill import backfill_sub_asset_annual_returns

    _legacy(sf, [("Aktien_EM", "Aktien", 2010, "backfill:yfinance:EEM", None),
                 ("Aktien_EU_Large", "Aktien", 2010, "backfill:stooq:^stoxx", None)])
    with sf() as s:
        res = backfill_sub_asset_annual_returns(s, SimpleNamespace(providers=[_Bloomberg()]),
                                                from_year=2010, to_year=2010,
                                                sub_asset_keys=["Aktien_EM", "Aktien_EU_Large"],
                                                overwrite=True, as_of=Date(2026, 12, 28))
        s.commit()
        left = sorted(r.sub_asset_class for r in s.query(AssetClassAnnualReturn))
    assert [r["series"] for r in res["legacy_rows_retired"]] == ["Aktien_EU_Large"]
    assert left == ["Aktien_EM"]


def test_m3_main_series_never_retires_without_overwrite(sf):  # noqa: F811
    from models.snapshots import AssetClassAnnualReturnQuarantine
    from services.market_data.annual_returns_backfill import backfill_annual_returns
    from tests.test_h341_annual_year_end_and_calendar import _smi_1996_bars

    _legacy(sf, [(None, "Aktien", 1997, "backfill:^SSMI:price_return", None)])
    with sf() as s:
        res = backfill_annual_returns(s, _Agg(_smi_1996_bars()), from_year=1997, to_year=1997,
                                      symbol_map={"Aktien": "^SSMI"}, overwrite=False,
                                      as_of=Date(2026, 12, 28))
        s.commit()
        left = [(r.year, r.return_bps) for r in s.query(AssetClassAnnualReturn)]
        quarantined = s.query(AssetClassAnnualReturnQuarantine).count()
    assert res["legacy_rows_retired"] == [] and quarantined == 0
    assert left == [(1997, 777)]


def test_m4_rows_with_calendar_proof_are_never_retired(sf):  # noqa: F811
    from models.snapshots import AssetClassAnnualReturnQuarantine
    from services.market_data.annual_returns_backfill import retire_unproven_row
    from services.market_data.return_provenance import TRADING_CALENDAR_VERSION

    _legacy(sf, [(None, "Aktien", 1997, "backfill:^SSMI:price_return", TRADING_CALENDAR_VERSION),
                 ("Aktien_EU_Large", "Aktien", 2022, "backfill:stooq:^stoxx", TRADING_CALENDAR_VERSION)])
    cause = {"code": "RETURN_TRADING_CALENDAR_MISSING", "reason": "x"}
    with sf() as s:
        assert retire_unproven_row(s, year=1997, asset_class="Aktien", sub_asset_class=None, cause=cause) is None
        assert retire_unproven_row(s, year=2022, asset_class="Aktien", sub_asset_class="Aktien_EU_Large",
                                   cause=cause) is None
        s.commit()
        assert s.query(AssetClassAnnualReturn).count() == 2
        assert s.query(AssetClassAnnualReturnQuarantine).count() == 0


# ---------------------------------------------------------------------------
# «Beleg offen»
# ---------------------------------------------------------------------------
def test_open_evidence_days_are_not_confirmed_closures_and_hit_no_year_end_today():
    from services.trading_calendar import (
        CALENDAR_CONFIRMED_THROUGH_YEAR_BY_VENUE,
        CALENDAR_FIRST_YEAR_BY_VENUE,
        closure_unproven,
        is_trading_day,
        special_day_source,
        special_days,
        year_end_unproven_closure,
    )

    open_days = [(v, d) for v, d in special_days() if special_day_source(v, d).startswith("Beleg offen")]
    assert open_days and all(closure_unproven(v, d) and is_trading_day(v, d) is None for v, d in open_days)
    assert is_trading_day("XNYS", Date(2024, 1, 15)) is False  # MLK-Regel: primaer belegt (H-352)
    assert is_trading_day("XNYS", Date(2024, 12, 25)) is False  # Regelfeiertag: bestaetigt
    assert is_trading_day("XNYS", Date(2004, 6, 11)) is False  # sekundaer belegt
    hits = [(v, y) for v, first in CALENDAR_FIRST_YEAR_BY_VENUE.items()
            for y in range(first, CALENDAR_CONFIRMED_THROUGH_YEAR_BY_VENUE[v] + 1)
            if year_end_unproven_closure(v, y) is not None]
    assert hits == []


@pytest.fixture()
def nyse_open_dec31(monkeypatch):
    """Konstruierter Fall: NYSE-Schliessung am 31.12.2019 ohne Fundstelle."""
    from services import trading_calendar as tc

    monkeypatch.setattr(tc, "_NYSE_SPECIAL", tc._NYSE_SPECIAL | {Date(2019, 12, 31)})
    tc.venue_holidays.cache_clear()
    tc._special_day_set.cache_clear()
    yield tc
    monkeypatch.undo()
    tc.venue_holidays.cache_clear()
    tc._special_day_set.cache_clear()


def test_year_end_on_an_open_evidence_day_blocks_with_reason(nyse_open_dec31):
    from services.backtest_year_coverage import series_year_ends
    from services.market_data.annual_returns_backfill import year_end_points

    tc = nyse_open_dec31
    assert tc.year_end_unproven_closure("XNYS", 2019) == Date(2019, 12, 31)
    assert tc.last_trading_day("XNYS", 2019) is None
    bars = [SimpleNamespace(date=d, close=v, adjusted_close=v, currency="USD")
            for d, v in ((Date(2018, 12, 31), 100), (Date(2019, 12, 30), 110), (Date(2019, 12, 31), 111))]
    points, errors, _ignored = year_end_points(bars, [2018, 2019], "XNYS")
    assert 2018 in points and 2019 not in points
    assert errors[2019]["code"] == "RETURN_TRADING_CALENDAR_MISSING"
    assert errors[2019]["unproven_closure"] == "2019-12-31"
    assert "am 31.12.2019 ist nicht belegt (Beleg offen)" in errors[2019]["reason"]
    assert series_year_ends({"a": "XNYS", "b": "XSWX"}, 2019) == (None, "calendar_closure_unproven")
    assert series_year_ends({"a": "XNYS"}, 2018)[1] is None
