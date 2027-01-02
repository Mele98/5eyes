"""H-398 (Codex-Urteil #1209): Schluessel der Zeile gebunden, eine Rappen-Regel, Zuercher Tag.

C-H398-02 (P2): die Schreiber binden den Zeilenschluessel an sein Symbol --
Wechselkurs: Zielwaehrung -> ``_fx_symbol_for``; Klassenkurs: Anlageklasse ->
autorisierter Serienkatalog (``DEFAULT_SYMBOL_MAP`` bzw. Symboltabelle des
laufenden Backfills). Quelle UND Rueckgabesymbol werden dagegen geprueft, vor
jeder Aenderung (auch an einer vorhandenen Zeile).
C-H398-03 (P3): 1.125 x 100 -> 113 an beiden Stellen (Produktkurs, Klassenkurs).
P2 «Zuercher Tag»: der Tagesabruf nimmt EINEN injizierbaren Zeitpunkt und
rechnet ihn auf den Zuercher Kalendertag um (31.12. 23:30 UTC = 01.01.).

Echte DB-Zeilen (Temp-SQLite); Zeitpunkte fest, keine Wanduhr in den Erwartungen.
"""
from __future__ import annotations

import ast
import datetime as dt
from pathlib import Path

import pytest

from tests.market_data_fake_support import issued_bar
from tests.test_depot_snapshot_ist_stress import session_factory  # noqa: F401

BACKEND = Path(__file__).resolve().parents[1]
TRADING_DAY = "2026-12-30"
FETCHED = "2027-01-02T10:00:00Z"
UTC = dt.timezone.utc


def _bar(symbol, close="0.9500"):
    return issued_bar(symbol, TRADING_DAY, close, currency="CHF", symbol_source="provider_response")


# ---------------------------------------------------------------------------
# C-H398-02: Wechselkurs -- Zielwaehrung gebunden
# ---------------------------------------------------------------------------
def test_fx398_codex_red_probe(session_factory):
    """Rotprobe des Pruefers (test_fx398.py), an die Schreiber-Signatur dieses
    Kopfs angepasst: Symbol und Herkunft kommen aus dem Balken (A1209c-01),
    nicht mehr als freie Argumente."""
    from services.market_data.aggregator import SymbolIdentityRefused
    from services.market_data.asset_class_price_backfill import _fx_symbol_for, _upsert_fx

    with session_factory() as s:
        def save(ccy, sym):
            return _upsert_fx(s, currency=ccy, price_date=TRADING_DAY, rate_to_chf_x10000=1234,
                              source="daily:" + _fx_symbol_for("EUR"), bar=_bar(sym), provider="synthetic",
                              fetched_at=FETCHED, overwrite=True)

        with pytest.raises(SymbolIdentityRefused):
            save("EUR", _fx_symbol_for("USD"))
        assert save("EUR", _fx_symbol_for("EUR"))
        s.flush()
        with pytest.raises(SymbolIdentityRefused):
            save("USD", _fx_symbol_for("EUR"))
            s.flush()


@pytest.mark.parametrize("currency, source, returned", [
    ("USD", "daily:EURCHF=X", "EURCHF=X"),   # Quelle und Rueckgabe passen zueinander, nicht zur Waehrung
    ("USD", "daily:CHF=X", "EURCHF=X"),      # Quelle passt, Rueckgabe nicht
    ("EUR", "daily:CHF=X", "EURCHF=X"),      # Rueckgabe passt, Quelle nicht
    ("eur", "daily:EURCHF=X", "EURCHF=X"),   # Schluessel nicht kanonisch
    ("", "daily:CHF=X", "CHF=X"),            # leere Waehrung ist nicht USD
    ("CHF", "daily:CHFCHF=X", "CHFCHF=X"),   # CHF hat keinen Wechselkurs
])
def test_an_fx_row_is_bound_to_its_currency(session_factory, currency, source, returned):
    from models.snapshots import AssetClassFxHistory, MarketObservationEvidence
    from services.market_data.aggregator import SymbolIdentityRefused
    from services.market_data.asset_class_price_backfill import _upsert_fx

    with session_factory() as s:
        with pytest.raises(SymbolIdentityRefused):
            _upsert_fx(s, currency=currency, price_date=TRADING_DAY, rate_to_chf_x10000=9500, source=source,
                       bar=_bar(returned), provider="synthetic", fetched_at=FETCHED, overwrite=True)
        s.flush()
        assert s.query(AssetClassFxHistory).count() == 0
        assert s.query(MarketObservationEvidence).count() == 0


def test_an_existing_fx_row_under_a_foreign_key_is_not_touched(session_factory):
    """Auch das Update einer vorhandenen Zeile scheitert VOR jeder Aenderung:
    kein neuer Kurs, kein Zeitstempel, kein Nachmessungseintrag."""
    from models.snapshots import AssetClassFxHistory, MarketObservationEvidence
    from services.market_data.aggregator import SymbolIdentityRefused
    from services.market_data.asset_class_price_backfill import _upsert_fx

    with session_factory() as s:
        s.add(AssetClassFxHistory(id="fx-alt", currency="USD", price_date=TRADING_DAY, rate_to_chf_x10000=9000,
                                  source="daily:EURCHF=X", created_at="2026-12-30T00:00:00",
                                  updated_at="2026-12-30T00:00:00", observation=None))
        s.commit()
        with pytest.raises(SymbolIdentityRefused):
            _upsert_fx(s, currency="USD", price_date=TRADING_DAY, rate_to_chf_x10000=9500,
                       source="daily:EURCHF=X", bar=_bar("EURCHF=X"), provider="synthetic", fetched_at=FETCHED,
                       overwrite=True, observation="confirmed")
        s.flush()
        row = s.query(AssetClassFxHistory).one()
        assert (row.rate_to_chf_x10000, row.updated_at, row.observation) == (9000, "2026-12-30T00:00:00", None)
        assert s.query(MarketObservationEvidence).count() == 0


def test_a_bound_fx_row_is_written_for_usd_and_eur(session_factory):
    from models.snapshots import AssetClassFxHistory
    from services.market_data.asset_class_price_backfill import _upsert_fx

    with session_factory() as s:
        for ccy, sym in (("USD", "CHF=X"), ("EUR", "EURCHF=X")):
            assert _upsert_fx(s, currency=ccy, price_date=TRADING_DAY, rate_to_chf_x10000=9500,
                              source=f"backfill:{sym}", bar=_bar(sym), provider="synthetic", fetched_at=FETCHED,
                              overwrite=True)
        s.flush()
        assert {(r.currency, r.source) for r in s.query(AssetClassFxHistory)} == {
            ("USD", "backfill:CHF=X"), ("EUR", "backfill:EURCHF=X")}


# ---------------------------------------------------------------------------
# C-H398-02: Klassenkurs -- Anlageklasse an den autorisierten Serienkatalog gebunden
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("asset_class, source, returned", [
    ("Aktien", "daily:AGG", "AGG"),        # Symbol einer anderen Klasse
    ("Aktien", "daily:URTH", "AGG"),       # Quelle passt, Rueckgabe nicht
    ("Aktien", "daily:AGG", "URTH"),       # Rueckgabe passt, Quelle nicht
    ("Unbekannt", "daily:URTH", "URTH"),   # Klasse ausserhalb des Katalogs
])
def test_a_class_price_row_is_bound_to_the_series_catalog(session_factory, asset_class, source, returned):
    from models.snapshots import AssetClassPriceHistory
    from services.market_data.aggregator import SymbolIdentityRefused
    from services.market_data.asset_class_price_backfill import _upsert_price

    with session_factory() as s:
        with pytest.raises(SymbolIdentityRefused):
            _upsert_price(s, asset_class=asset_class, price_date=TRADING_DAY, close_rappen=100, currency="USD",
                          source=source, overwrite=True, bar=_bar(returned, "1.00"), provider="synthetic",
                          fetched_at=FETCHED)
        s.flush()
        assert s.query(AssetClassPriceHistory).count() == 0


def test_an_existing_class_row_under_a_foreign_symbol_is_not_touched(session_factory):
    from models.snapshots import AssetClassPriceHistory
    from services.market_data.aggregator import SymbolIdentityRefused
    from services.market_data.asset_class_price_backfill import _upsert_price

    with session_factory() as s:
        s.add(AssetClassPriceHistory(id="px-alt", asset_class="Aktien", price_date=TRADING_DAY, close_rappen=90,
                                     currency="USD", source="daily:AGG", created_at="2026-12-30T00:00:00",
                                     updated_at="2026-12-30T00:00:00"))
        s.commit()
        with pytest.raises(SymbolIdentityRefused):
            _upsert_price(s, asset_class="Aktien", price_date=TRADING_DAY, close_rappen=100, currency="USD",
                          source="daily:AGG", overwrite=True, bar=_bar("AGG", "1.00"), provider="synthetic",
                          fetched_at=FETCHED)
        s.flush()
        row = s.query(AssetClassPriceHistory).one()
        assert (row.close_rappen, row.updated_at) == (90, "2026-12-30T00:00:00")


def test_the_symbol_table_of_the_backfill_run_authorizes_its_own_classes(session_factory):
    from services.market_data.aggregator import SymbolIdentityRefused
    from services.market_data.asset_class_price_backfill import _upsert_price

    kw = dict(price_date=TRADING_DAY, close_rappen=100, currency="USD", overwrite=True, provider="synthetic",
              fetched_at=FETCHED)
    with session_factory() as s:
        ok, action = _upsert_price(s, asset_class="equities", source="backfill:SYN-A", bar=_bar("SYN-A", "1.00"),
                                   authorized_symbols={"equities": "SYN-A"}, **kw)
        assert ok and action == "created"
        with pytest.raises(SymbolIdentityRefused):
            _upsert_price(s, asset_class="bonds", source="backfill:SYN-A", bar=_bar("SYN-A", "1.00"),
                          authorized_symbols={"equities": "SYN-A"}, **kw)


# ---------------------------------------------------------------------------
# C-H398-03: 1.125 x 100 -> 113 an beiden Stellen
# ---------------------------------------------------------------------------
def test_one_point_125_is_113_rappen_on_both_paths():
    from services.market_data import legacy_compat
    from services.market_data.asset_class_price_backfill import _bar_close_rappen, _bar_raw_close_rappen

    class Agg:
        def get_eod(self, symbol, on_date):
            return issued_bar(symbol, on_date, "1.125", currency="CHF")

    resolved, failures = legacy_compat.fetch_latest_prices_via_aggregator(
        ["NESN.SW"], on_date=dt.date(2026, 12, 30), aggregator=Agg())
    assert failures == {} and resolved["NESN.SW"]["price_rappen"] == 113  # Produktkurs (price_updater)
    bar = issued_bar("URTH", TRADING_DAY, "1.125")
    assert _bar_raw_close_rappen(bar) == 113 and _bar_close_rappen(bar) == 113  # Klassenkurs (Backfill/Tagesjob)
    assert round(float("1.125") * 100) == 112  # die alte float-Regel haette 112 ergeben


# ---------------------------------------------------------------------------
# P2 «Zuercher Tag»
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("moment, day", [
    (dt.datetime(2026, 12, 31, 23, 30, tzinfo=UTC), dt.date(2027, 1, 1)),
    (dt.datetime(2026, 12, 31, 22, 59, 59, tzinfo=UTC), dt.date(2026, 12, 31)),
    (dt.datetime(2026, 12, 31, 23, 0, 0, tzinfo=UTC), dt.date(2027, 1, 1)),
    (dt.datetime(2027, 12, 31, 23, 30, tzinfo=UTC), dt.date(2028, 1, 1)),
    (dt.datetime(2027, 7, 1, 21, 59, tzinfo=UTC), dt.date(2027, 7, 1)),   # Sommerzeit +2
    (dt.datetime(2027, 7, 1, 22, 0, tzinfo=UTC), dt.date(2027, 7, 2)),
])
def test_zurich_day_of_a_moment(moment, day):
    from services.trading_calendar import zurich_day

    assert zurich_day(moment) == day


@pytest.mark.parametrize("bad", [dt.datetime(2026, 12, 31, 23, 30), dt.date(2026, 12, 31), "2026-12-31T23:30Z", None])
def test_a_moment_without_zone_is_invalid(bad):
    from services.trading_calendar import zurich_day

    with pytest.raises(ValueError):
        zurich_day(bad)


class _DayAgg:
    def __init__(self):
        self.asked = []

    def get_eod(self, symbol, on_date):
        self.asked.append((symbol, on_date))
        return issued_bar(symbol, on_date, "0.9000", currency="USD", symbol_source="provider_response")


@pytest.mark.parametrize("moment, target", [
    (dt.datetime(2026, 12, 31, 23, 30, tzinfo=UTC), dt.date(2027, 1, 1)),    # Fr 01.01. in Zuerich
    (dt.datetime(2026, 12, 31, 22, 30, tzinfo=UTC), dt.date(2026, 12, 31)),
    (dt.datetime(2027, 1, 2, 12, 0, tzinfo=UTC), dt.date(2027, 1, 1)),       # Sa -> Fr
])
def test_the_daily_refresh_asks_for_the_zurich_day_of_the_injected_moment(session_factory, moment, target):
    import time_machine

    from services.market_data_daily_refresh import _refresh_asset_class_prices, _refresh_fx_rates

    agg = _DayAgg()
    with session_factory() as s:
        # Die Host-Uhr steht woanders: nur der injizierte Zeitpunkt zaehlt.
        with time_machine.travel(dt.datetime(2027, 3, 15, 12, 0, tzinfo=UTC), tick=False):
            _refresh_asset_class_prices(s, agg, [], now=moment)
            _refresh_fx_rates(s, agg, [], currencies=["USD"], now=moment)
    assert agg.asked and {d for _sym, d in agg.asked} == {target}


def test_without_injection_the_refresh_uses_the_zurich_day_of_now(session_factory):
    import time_machine

    from services.market_data_daily_refresh import _refresh_fx_rates

    agg = _DayAgg()
    with session_factory() as s:
        with time_machine.travel(dt.datetime(2026, 12, 31, 23, 30, tzinfo=UTC), tick=False):
            _refresh_fx_rates(s, agg, [], currencies=["USD"])
    assert agg.asked == [("CHF=X", dt.date(2027, 1, 1))]


def test_one_run_uses_one_moment_for_prices_and_fx(session_factory, monkeypatch):
    import services.market_data_daily_refresh as mdr

    agg = _DayAgg()
    monkeypatch.setattr(mdr, "_default_aggregator", lambda: agg)
    monkeypatch.setattr(mdr, "_active_position_products", lambda db, max_symbols: [])
    with session_factory() as s:
        # Abend des 31.12. in Zuerich; die (eingefrorene) Uhr des Laufs zeigt einen anderen Tag.
        mdr.run_daily_market_data_refresh(s, now=dt.datetime(2026, 12, 31, 22, 30, tzinfo=UTC))
    assert {d for _sym, d in agg.asked} == {dt.date(2026, 12, 31)}
    assert {sym for sym, _d in agg.asked} >= {"URTH", "CHF=X"}


def test_the_daily_refresh_never_reads_the_host_date():
    tree = ast.parse((BACKEND / "services" / "market_data_daily_refresh.py").read_text(encoding="utf-8"))
    bad = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            owner = node.func.value
            name = owner.id if isinstance(owner, ast.Name) else getattr(owner, "attr", None)
            if node.func.attr == "today" and name in {"date", "datetime"}:
                bad.append(node.lineno)
            if node.func.attr == "now" and name == "datetime" and not node.args and not node.keywords:
                bad.append(node.lineno)
    assert bad == []
