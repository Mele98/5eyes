"""H-394 Pruefer A1209c auf #1209: eine Rappen-Regel, Herkunft aus der Provider-Schicht.

OR-1 / A1209c-03: EINE Umrechnung Anbieterwert -> Speicherwert fuer jeden Kurs-
und FX-Schreiber (``services.market_data.base.market_units``: Dezimaltext,
exakt half-up, nie float). Orakel mit ``Fraction`` an Halbstellen.
A1209c-01: ``confirm_identity`` glaubt dem Aufrufer nichts; nur ein Balken aus
der Provider-Schicht belegt Symbol und Herkunft (Prueferfaelle B18/B19).
A1209c-02: der Backtest-Leser nutzt ``symbol_identity``.
A1209c-04: Altzeilen ohne Symbol gelten nur mit eindeutigem Stammsatz
(Nachtrag ``c7e2a9f4d1b6``), sonst «Herkunft unbelegt» mit Sperre.
A1209c-06: nur ``EgressBlocked`` ist eine Egress-Sperre, in jedem Zweig der Kette.
A1209c-07: nur ASCII-Leerzeichen und Tab werden am Symbol entfernt.
Datenkette Ende-zu-Ende (Netz nur an der yfinance-Grenze ersetzt): Tagesjob ->
DB -> Backtest-Leser -> Strategie- und Benchmarkpfad, rappengenau gegen ein
Fraction-Orakel.

Echte DB-Zeilen (Temp-SQLite); Stichtag fest, keine Wanduhr in den Erwartungen.
"""
from __future__ import annotations

import ast
import dataclasses
import datetime as dt
from decimal import Decimal
from fractions import Fraction
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from tests.market_data_fake_support import issued, issued_bar
from tests.test_depot_snapshot_ist_stress import session_factory  # noqa: F401

BACKEND = Path(__file__).resolve().parents[1]
TRADING_DAY = "2026-12-30"
NOW = "2027-01-02T00:00:00"


def _half_up(text, decimals):
    """Unabhaengiges Orakel: Fraction, half-up vom Nullpunkt weg."""
    scaled = Fraction(str(text)) * 10 ** decimals
    units = (abs(scaled) + Fraction(1, 2)).__floor__()
    return -units if scaled < 0 else units


# ---------------------------------------------------------------------------
# OR-1 / A1209c-03: die eine Rappen-Regel
# ---------------------------------------------------------------------------
HALF_PRICES = ["100.005", "0.125", "1.005", "4.935", "2.675", "0.005", "81.235", "1234.565", "-1.005",
               "-0.125", "101.115", "7", "0.004999"]
HALF_FX = ["0.88125", "0.88135", "0.96825", "1.00005", "0.00005", "1.23444999"]


@pytest.mark.parametrize("text", HALF_PRICES)
def test_price_units_are_exact_half_up_from_the_decimal_text(text):
    from services.market_data.base import PRICE_DECIMALS, market_units

    expected = _half_up(text, 2)
    assert market_units(text, PRICE_DECIMALS) == expected
    assert market_units(Decimal(text), PRICE_DECIMALS) == expected
    assert market_units(float(text), PRICE_DECIMALS) == expected  # float ueber seinen Dezimaltext (repr)


@pytest.mark.parametrize("text", HALF_FX)
def test_fx_units_are_exact_half_up_from_the_decimal_text(text):
    from services.market_data.base import FX_DECIMALS, market_units

    assert market_units(Decimal(text), FX_DECIMALS) == _half_up(text, 4)


def test_the_reviewer_values_r8_now_agree_on_both_paths():
    """R8: derselbe Anbieterwert ergab im Produkt- und im Anlageklassenpfad
    verschiedene Rappen (10001 gegen 10000). Jetzt eine Regel, gleiche Werte."""
    from services.market_data.asset_class_price_backfill import _bar_close_rappen, _bar_raw_close_rappen

    for text, rappen in (("100.005", 10001), ("0.125", 13), ("1.005", 101), ("4.935", 494)):
        bar = issued_bar("URTH", TRADING_DAY, text, currency="USD")
        assert (_bar_close_rappen(bar), _bar_raw_close_rappen(bar)) == (rappen, rappen)
        assert int(round(float(Decimal(text)) * 100)) != rappen or text == "4.935"  # frueher: Banker's/float


@pytest.mark.parametrize("value", [None, True, False, "nan", "NaN", "inf", "-Infinity", "", "1,5", "abc",
                                   float("nan"), float("inf")])
def test_no_number_is_no_units(value):
    from services.market_data.base import market_units

    assert market_units(value, 2) is None


def test_every_price_and_fx_writer_path_uses_the_one_rule(monkeypatch):
    from services.market_data import legacy_compat
    from services.market_data.asset_class_price_backfill import _bar_rate_x10000, snb_rate_x10000

    class Agg:
        def get_eod(self, symbol, on_date):
            return issued_bar(symbol, on_date, "100.005", currency="CHF")

    resolved, failures = legacy_compat.fetch_latest_prices_via_aggregator(
        ["NESN.SW"], on_date=dt.date(2026, 12, 30), aggregator=Agg())
    assert failures == {} and resolved["NESN.SW"]["price_rappen"] == 10001  # Produktpfad
    assert _bar_rate_x10000(issued_bar("CHF=X", TRADING_DAY, "0.88125")) == 8813  # FX Backfill + Tagesjob
    assert _bar_rate_x10000(issued_bar("CHF=X", TRADING_DAY, "9", adjusted_close="0.88135")) == 8814
    assert snb_rate_x10000("0.96825") == 9683 and snb_rate_x10000("1.00005") == 10001  # SNB-Referenz


def test_nav_import_and_admin_fx_never_round_a_value():
    """NAV-Import und Administration runden nie: exakt oder Ablehnung."""
    from services.currency.fx_rate_change import _parse_rate
    from services.nav_history_import import AmountError, parse_amount

    assert parse_amount("104.000001") == ("104.000001", 104000001)
    with pytest.raises(AmountError):
        parse_amount("104.0000005")  # sieben Nachkommastellen: abgelehnt, nicht gerundet
    assert _parse_rate("0.8812512345", "USD") == 8812512345
    with pytest.raises(Exception):
        _parse_rate("0.88125123456", "USD")  # elf Nachkommastellen: abgelehnt


_UNIT_WRITER_MODULES = ("price_updater.py", "services/market_data/legacy_compat.py",
                        "services/market_data/asset_class_price_backfill.py", "services/market_data/aggregator.py",
                        "services/market_data/cache.py", "services/market_data_daily_refresh.py",
                        "services/nav_history_import.py")


def _rounding_sites(tree):
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and node.id.startswith("ROUND_"):
            yield node.lineno, node.id
        elif isinstance(node, ast.alias) and node.name.startswith("ROUND_"):
            yield 0, node.name
        elif isinstance(node, ast.Call):
            name = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", None)
            if name == "quantize":
                yield node.lineno, "quantize"
            ops = {type(n.op) for n in ast.walk(node) if isinstance(n, ast.BinOp)}
            # Skalieren ohne Quotient = Einheitenumrechnung; Quoten (a / b * 100, Abdeckung) sind keine Kurse.
            if name == "round" and ast.Mult in ops and ast.Div not in ops:
                yield node.lineno, "round(... * k)"


def test_no_second_rounding_rule_in_any_price_or_fx_writer():
    """Keine Redundanz: keine eigene Rundung mehr in den Schreibmodulen; die
    alten Kopien sind entfernt (``price_updater.to_rappen`` war tot)."""
    import price_updater
    import services.market_data.asset_class_price_backfill as b
    import services.market_data.legacy_compat as lc
    import services.market_data_daily_refresh as d

    for rel in _UNIT_WRITER_MODULES:
        tree = ast.parse((BACKEND / rel).read_text(encoding="utf-8-sig"))
        assert list(_rounding_sites(tree)) == [], rel
    for module, name in ((price_updater, "to_rappen"), (lc, "_to_rappen"), (b, "_price_rappen"),
                         (d, "_decimal_to_x10000"), (d, "_bar_rate_to_chf_x10000")):
        assert not hasattr(module, name), name


# ---------------------------------------------------------------------------
# A1209c-01: Herkunft nur aus der Provider-Schicht (B18, B19)
# ---------------------------------------------------------------------------
def _forged(symbol="URTH", symbol_source="provider_response", close="1.00"):
    from services.market_data.base import Bar

    c = Decimal(close)
    return Bar(symbol=symbol, date=dt.date(2026, 12, 30), open=c, high=c, low=c, close=c, currency="USD",
               source="yfinance", symbol_source=symbol_source)


def test_a_bar_of_a_provider_class_carries_the_seal_and_a_forged_one_does_not():
    from services.market_data.base import Bar, MarketDataProvider, provider_issued, reissue

    class P(MarketDataProvider):
        name = "p"

        def get_eod(self, symbol, on_date):
            return _forged(symbol)

        def get_history(self, symbol, start, end):
            return [_forged(symbol)]

        def lookup_isin(self, isin):
            raise NotImplementedError

    assert provider_issued(P().get_eod("URTH", None)) and all(map(provider_issued, P().get_history("URTH", 0, 0)))
    forged = _forged()
    assert not provider_issued(forged)
    assert not provider_issued(dataclasses.replace(P().get_eod("URTH", None)))  # Kopie ohne Stempel
    assert provider_issued(reissue(P().get_eod("URTH", None), fallback_reason="x"))
    assert not provider_issued(reissue(forged, fallback_reason="x"))
    assert Bar.__dataclass_fields__.keys().isdisjoint({"_ares_provider_issued"})  # kein Konstruktorfeld


def test_b18_a_forged_identity_is_refused_by_every_writer(session_factory, monkeypatch):
    """B18: behauptete Herkunft (``provider_response``) ohne Anbieter."""
    import price_updater
    from models.review import PriceHistory, Product
    from models.snapshots import AssetClassFxHistory, AssetClassPriceHistory
    from services.market_data.aggregator import SymbolIdentityRefused
    from services.market_data.asset_class_price_backfill import _upsert_fx, _upsert_price

    monkeypatch.setattr(price_updater, "PRICE_SOURCE", "yfinance")
    monkeypatch.setattr(price_updater, "FALLBACK_PRICE_SOURCE", "")
    s = session_factory()
    p = Product(id="prod-VT", symbol="VT", isin=None, product_name="Fonds VT", provider="Test", product_type="ETF",
                asset_class="Equities", currency="CHF", is_active=1, created_at=NOW, updated_at=NOW)
    s.add(p)
    s.commit()
    point = price_updater.PricePoint(price_date=TRADING_DAY, price_rappen=100, currency="CHF", source="yfinance",
                                     requested_symbol="VT", bar=_forged("VT"))
    with pytest.raises(SymbolIdentityRefused) as exc:
        price_updater.upsert_price_history(s, p, point)
    assert exc.value.refusal["provider_issued"] is False
    with pytest.raises(SymbolIdentityRefused):
        _upsert_price(s, asset_class="Aktien", price_date=TRADING_DAY, close_rappen=100, currency="USD",
                      source="daily:URTH", overwrite=True, bar=_forged("URTH"))
    with pytest.raises(SymbolIdentityRefused):
        _upsert_fx(s, currency="USD", price_date=TRADING_DAY, rate_to_chf_x10000=8800, source="daily:CHF=X",
                   overwrite=True, bar=_forged("CHF=X"), provider="yfinance", fetched_at=NOW)
    s.flush()
    assert [s.query(m).count() for m in (PriceHistory, AssetClassPriceHistory, AssetClassFxHistory)] == [0, 0, 0]
    # Gegenprobe: derselbe Balken aus der Provider-Schicht wird geschrieben.
    assert _upsert_price(s, asset_class="Aktien", price_date=TRADING_DAY, close_rappen=100, currency="USD",
                         source="daily:URTH", overwrite=True, bar=issued(_forged("URTH")))[0]


def test_b19_keyword_arguments_do_not_bypass_the_writer(session_factory):
    """B19: ``_upsert_price(db, **kw)`` -- die Laufzeitpruefung greift trotzdem."""
    from services.market_data.aggregator import SymbolIdentityRefused
    from services.market_data.asset_class_price_backfill import _upsert_price

    s = session_factory()
    kw = dict(asset_class="Aktien", price_date=TRADING_DAY, close_rappen=100, currency="USD", source="daily:URTH",
              overwrite=True, bar=_forged("URTH"))
    with pytest.raises(SymbolIdentityRefused):
        _upsert_price(s, **kw)
    with pytest.raises(TypeError):
        _upsert_price(s, **{**kw, "bar": None, "symbol": "URTH", "symbol_source": "provider_response"})


def test_a_price_not_taken_from_the_bar_is_refused(session_factory, monkeypatch):
    import price_updater
    from models.review import Product
    from services.market_data.aggregator import SymbolIdentityRefused

    monkeypatch.setattr(price_updater, "PRICE_SOURCE", "yfinance")
    monkeypatch.setattr(price_updater, "FALLBACK_PRICE_SOURCE", "")
    s = session_factory()
    p = Product(id="prod-VT", symbol="VT", isin=None, product_name="Fonds VT", provider="Test", product_type="ETF",
                asset_class="Equities", currency="CHF", is_active=1, created_at=NOW, updated_at=NOW)
    s.add(p)
    s.commit()
    bar = issued_bar("VT", TRADING_DAY, "100.005")
    for rappen, ok in ((10001, True), (10000, False), (10002, False)):
        point = price_updater.PricePoint(price_date=TRADING_DAY, price_rappen=rappen, currency="CHF",
                                         source="yfinance", requested_symbol="VT", bar=bar)
        if ok:
            assert price_updater.upsert_price_history(s, p, point)[1] in {"inserted", "unchanged"}
        else:
            with pytest.raises(SymbolIdentityRefused):
                price_updater.upsert_price_history(s, p, point)


def test_the_cache_never_launders_a_bar_without_seal(tmp_path):
    from services.market_data.base import provider_issued
    from services.market_data.cache import CachedAggregator, _bar_to_dict, _dict_to_bar

    sealed = issued_bar("URTH", TRADING_DAY, "1.00")
    assert provider_issued(_dict_to_bar(_bar_to_dict(sealed)))
    written = []

    class Base_:
        def get_eod(self, symbol, on_date):
            return _forged(symbol)

        def get_history(self, symbol, start, end):
            return [_forged(symbol)]

    cached = CachedAggregator.__new__(CachedAggregator)
    cached._base = Base_()
    cached._read_cache = lambda kind, key: None
    cached._write_cache = lambda kind, key, payload: written.append(kind)
    assert not provider_issued(cached.get_eod("URTH", dt.date(2026, 12, 30)))
    assert not any(map(provider_issued, cached.get_history("URTH", dt.date(2026, 12, 1), dt.date(2026, 12, 30))))
    assert written == []


# ---------------------------------------------------------------------------
# A1209c-06: nur die typisierte Egress-Sperre
# ---------------------------------------------------------------------------
def _blocked():
    from services.egress_manifest import EgressBlocked

    return EgressBlocked("EGRESS_BLOCKED", "gesperrt", channel="market_data", host="stooq.com")


def test_egress_refusal_finds_the_typed_block_in_every_branch():
    from services.market_data.exceptions import egress_refusal

    block = _blocked()
    reason_only = NS()  # urllib3 MaxRetryError: Sperre nur in ``.reason``
    wrapped = ConnectionError("max retries")
    wrapped.reason = block
    assert egress_refusal(wrapped) is block
    assert egress_refusal(ExceptionGroup("g", [ValueError("x"), block])) is block
    hidden = RuntimeError("aussen")
    hidden.__cause__ = ValueError("cause ohne Sperre")
    hidden.__context__ = block
    assert egress_refusal(hidden) is block  # cause verdeckt context nicht mehr
    assert egress_refusal(ConnectionError(block)) is block  # in den args
    loop = RuntimeError("a")
    loop.__context__ = RuntimeError("b")
    loop.__context__.__context__ = loop
    assert egress_refusal(loop) is None  # Zyklus terminiert
    assert egress_refusal(PermissionError(13, "Zugriff verweigert", "C:/cache")) is None
    assert egress_refusal(reason_only) is None


def test_a_file_permission_error_in_a_health_check_is_a_provider_failure():
    from services.market_data.aggregator import MarketDataAggregator
    from services.market_data.base import MarketDataProvider

    class Broken(MarketDataProvider):
        name = "broken"

        def __init__(self, exc):
            self.exc = exc

        def is_healthy(self):
            raise self.exc

        def get_eod(self, symbol, on_date):
            raise AssertionError("nicht gesund")

        def get_history(self, symbol, start, end):
            raise AssertionError("nicht gesund")

        def lookup_isin(self, isin):
            raise NotImplementedError

    class Good(MarketDataProvider):
        name = "good"

        def get_eod(self, symbol, on_date):
            return _forged(symbol)

        def get_history(self, symbol, start, end):
            return []

        def lookup_isin(self, isin):
            raise NotImplementedError

    agg = MarketDataAggregator([Broken(PermissionError(13, "Zugriff verweigert")), Good()])
    assert agg.get_eod("URTH", dt.date(2026, 12, 30)).symbol == "URTH"  # naechster Anbieter
    block = _blocked()
    with pytest.raises(type(block)):
        MarketDataAggregator([Broken(block), Good()]).get_eod("URTH", dt.date(2026, 12, 30))
    wrapped = ConnectionError("x")
    wrapped.reason = block
    with pytest.raises(ConnectionError):
        MarketDataAggregator([Broken(wrapped), Good()]).get_eod("URTH", dt.date(2026, 12, 30))


# ---------------------------------------------------------------------------
# A1209c-07: Randzeichen
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("reported", ["IWDA.L\x1f", "IWDA.L\x1c", "IWDA.L\n", "\x00IWDA.L", "IWDA.L\r",
                                      "IWDA.L\x0b", "IWDA.L\x7f", "IWDA\x1e.L"])
def test_a_control_character_is_never_folded(reported):
    from services.market_data.aggregator import symbol_identity
    from services.market_data.base import response_symbol

    symbol, source = response_symbol("IWDA.L", "IWDA.L", reported)
    assert (symbol, source) == (reported, "provider_response")
    assert symbol_identity("IWDA.L", symbol) is False


def test_a_control_character_never_confirms_even_a_matching_lookup_symbol():
    """Auch ein fehlerhaft gepflegtes Nachschlagesymbol mit Steuerzeichen wird
    nie zur Bestaetigung des kanonischen Symbols gefaltet."""
    from services.market_data.base import response_symbol

    assert response_symbol("IWDA.L", "IWDA.L\x1f", "iwda.l\x1f") == ("iwda.l\x1f", "provider_response")
    assert response_symbol("IWDA.L", "IWDA.L\x1f", " IWDA.L\x1f") == (" IWDA.L\x1f", "provider_response")


@pytest.mark.parametrize("reported", [" iwda.l ", "IWDA.L\t", "\tIWDA.L", "iwda.l"])
def test_ascii_space_and_tab_are_folded(reported):
    from services.market_data.base import response_symbol

    assert response_symbol("IWDA.L", "IWDA.L", reported) == ("IWDA.L", "provider_response")


# ---------------------------------------------------------------------------
# A1209c-02 / A1209c-04: Leser von Backtest und Benchmark
# ---------------------------------------------------------------------------
def _segments(rows):
    from services.backtest_data import _row_segment

    return {r.price_date: _row_segment(r) for r in rows}


def _row(day, source, symbol, provider="yfinance", basis="TR"):
    return NS(price_date=day, source=source, symbol=symbol, provider=provider, return_basis=basis,
              adjustment_as_of="2026-12-31T00:00:00", raw_close_rappen=100)


def test_the_backtest_reader_uses_the_one_symbol_rule_with_aliases(monkeypatch):
    from types import MappingProxyType

    import services.market_data.aggregator as agg
    from services.backtest_data import daily_series_provenance

    rows = [_row("2026-12-29", "backfill:FB", "FB"), _row("2026-12-30", "backfill:FB", "META")]
    assert "finding" in daily_series_provenance("equities", _segments(rows), source="backfill:FB")
    monkeypatch.setattr(agg, "SYMBOL_ALIASES", MappingProxyType({"FB": frozenset({"META"})}))
    assert "finding" not in daily_series_provenance("equities", _segments(rows), source="backfill:FB")


@pytest.mark.parametrize("source,ok", [
    ("backfill:URTH", True),  # Stammsatz gibt das Symbol eindeutig vor
    ("daily:URTH", True),
    ("backfill:yfinance:URTH:price_return", True),
    ("manual:URTH", False),  # keine Vorgabe: Herkunft unbelegt
    ("seed", False),
])
def test_a_legacy_row_without_symbol_counts_only_with_a_unique_master_record(source, ok):
    """Nur Altzeilen (ohne Anbieter/Basis); eine belegte Zeile ohne Symbol
    bleibt ein Befund (``test_a_provenanced_row_without_symbol_stays_a_finding``)."""
    from services.backtest_data import daily_series_provenance

    rows = [_row("2026-12-29", source, None, provider=None, basis=None),
            _row("2026-12-30", source, None, provider=None, basis=None)]
    out = daily_series_provenance("equities", _segments(rows), source=source)
    assert ("finding" not in out) is ok, out


def test_a_provenanced_row_without_symbol_stays_a_finding():
    from services.backtest_data import daily_series_provenance

    rows = [_row("2026-12-29", "backfill:URTH", "URTH"), _row("2026-12-30", "backfill:URTH", None)]
    assert "finding" in daily_series_provenance("equities", _segments(rows), source="backfill:URTH")


def test_the_backfill_migration_uses_the_reader_rule_and_fills_only_null_rows(tmp_path):
    import importlib.util

    import sqlalchemy as sa
    from alembic.operations import Operations
    from alembic.runtime.migration import MigrationContext

    from services.market_data.return_provenance import series_source_symbol

    path = next((BACKEND / "alembic" / "versions").glob("c7e2a9f4d1b6_*.py"))
    spec = importlib.util.spec_from_file_location("mig_c7e2", path)
    mig = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mig)
    samples = ["backfill:URTH", "daily:URTH", "daily:", "backfill:", "backfill:yfinance:URTH",
               "backfill:URTH:price_return", "backfill:^IRX:yield_accrual", "backfill:yfinance:GLD+div_estimate_30bps",
               "backfill:bloomberg:SSARON Index", "manual:URTH", "seed", "", None, " daily:GLD "]
    assert [mig.source_row_symbol(x) for x in samples] == [series_source_symbol(x) for x in samples]
    assert mig.down_revision == "a9d4c7e2f5b8"
    engine = sa.create_engine(f"sqlite:///{tmp_path / 'mig.db'}")
    with engine.begin() as conn:
        conn.execute(sa.text("CREATE TABLE asset_class_price_history (id TEXT, source TEXT, symbol TEXT, "
                             "provider TEXT, return_basis TEXT)"))
        conn.execute(sa.text("INSERT INTO asset_class_price_history VALUES ('a', 'backfill:URTH', NULL, NULL, NULL), "
                             "('b', 'daily:GLD', NULL, 'yfinance', NULL), ('c', 'manual:X', NULL, NULL, NULL), "
                             "('d', 'backfill:URTH', 'ZZZ', NULL, NULL), ('e', 'backfill:URTH', NULL, 'yfinance', 'TR')"))
        with Operations.context(MigrationContext.configure(conn)):
            mig.upgrade()
            mig.upgrade()  # idempotent
        rows = dict(conn.execute(sa.text("SELECT id, symbol FROM asset_class_price_history")).all())
    # vorhandenes Symbol nie ueberschrieben; belegte Zeile ohne Symbol bleibt ein Befund (H-343)
    assert rows == {"a": "URTH", "b": "GLD", "c": None, "d": "ZZZ", "e": None}


# ---------------------------------------------------------------------------
# Datenkette Ende-zu-Ende: Anbieter -> Tagesjob -> DB -> Backtest -> Benchmark
# ---------------------------------------------------------------------------
D0, D1 = "2026-12-29", "2026-12-30"
#: je Symbol eigene Halbstellen-Kurse (die Gewichte muessen wirken)
PX = {"URTH": ("100.005", "101.115"), "AGG": ("0.125", "0.135"), "VNQ": ("1.005", "0.995"),
      "GLD": ("4.935", "4.945"), "BIL": ("2.675", "2.665")}
FXV = ("0.88125", "0.88135")
BUCKET_SYMBOL = {"equities": "URTH", "bonds": "AGG", "real_estate": "VNQ", "alternatives": "GLD",
                 "liquidity": "BIL"}
STRATEGY = {"equities": 5000, "bonds": 2500, "real_estate": 1000, "alternatives": 1000, "liquidity": 500}
BENCHMARK = {"equities": 3000, "bonds": 6000, "real_estate": 0, "alternatives": 500, "liquidity": 500}


def _yfinance_at_the_network_boundary(monkeypatch):
    import pandas as pd

    from services.market_data.providers.yfinance_provider import YFinanceProvider

    class Ticker:
        def __init__(self, symbol):
            self.ticker = symbol

        def history(self, start=None, end=None, **_kw):
            values = FXV if self.ticker.endswith("=X") else PX[self.ticker]
            days = [d for d in (D0, D1) if (start is None or dt.date.fromisoformat(d) >= start)
                    and (end is None or dt.date.fromisoformat(d) < end)]
            v = [float(values[(D0, D1).index(d)]) for d in days]
            return pd.DataFrame({"Open": v, "High": v, "Low": v, "Close": v, "Adj Close": v, "Volume": [1] * len(v)},
                                index=pd.DatetimeIndex([pd.Timestamp(d) for d in days]))

        def get_history_metadata(self):
            return {"currency": "USD", "symbol": self.ticker}

    monkeypatch.setattr(YFinanceProvider, "_yfinance", lambda self: NS(Ticker=Ticker))
    monkeypatch.setattr(YFinanceProvider, "is_healthy", lambda self: True)


def test_the_data_chain_is_exact_to_the_rappen_from_provider_to_benchmark(session_factory, monkeypatch):
    import time_machine

    from models.snapshots import AssetClassFxHistory, AssetClassPriceHistory
    from services.backtest_data import load_daily_returns_series
    from services.backtest_strategy import compound_daily_path
    from services.market_data.factory import build_provider_aggregator
    from services.market_data_daily_refresh import _refresh_asset_class_prices, _refresh_fx_rates

    _yfinance_at_the_network_boundary(monkeypatch)
    s, errors = session_factory(), []
    for day in (D0, D1):
        with time_machine.travel(dt.datetime.fromisoformat(day + "T18:00:00+00:00"), tick=False):
            agg = build_provider_aggregator("yfinance")
            _refresh_asset_class_prices(s, agg, errors)
            _refresh_fx_rates(s, agg, errors, currencies=["USD"])
            s.commit()
    assert errors == []
    # DB: rappengenau nach dem Orakel (Fraction, half-up)
    stored = {(r.symbol, r.price_date): (r.close_rappen, r.raw_close_rappen, r.source)
              for r in s.query(AssetClassPriceHistory)}
    assert stored == {(sym, d): (_half_up(PX[sym][i], 2), _half_up(PX[sym][i], 2), f"daily:{sym}")
                      for sym in PX for i, d in enumerate((D0, D1))}
    fx = {r.price_date: r.rate_to_chf_x10000 for r in s.query(AssetClassFxHistory)}
    assert fx == {D0: _half_up(FXV[0], 4), D1: _half_up(FXV[1], 4)} == {D0: 8813, D1: 8814}
    # Backtest-Leser: Tagesrendite in CHF je Klasse = Orakel auf den Speicherwerten
    anchor, series, meta = load_daily_returns_series(s, 2026, 2026)
    assert anchor == dt.date(2026, 12, 29) and [d for d, _r in series] == [dt.date(2026, 12, 30)]
    oracle = {b: (Fraction(_half_up(PX[sym][1], 2), _half_up(PX[sym][0], 2)) * Fraction(8814, 8813) - 1) * 10000
              for b, sym in BUCKET_SYMBOL.items()}
    (_day, returns), = series
    for bucket, value in returns.items():
        # Leser-Aufloesung 1e-6 bp (``exact_bps``): halbe Einheit plus float-Epsilon
        assert abs(Fraction(value) - oracle[bucket]) <= Fraction(1, 2 * 10 ** 6) + Fraction(1, 10 ** 12), (
            bucket, value, float(oracle[bucket]))
    # Strategie und Benchmark: derselbe Pfad, verschiedene Gewichte -- rappengenau
    start = 100_000_000  # CHF 1'000'000.00
    for weights in (STRATEGY, BENCHMARK):
        path = compound_daily_path(start, weights, anchor, series, rebalance=True)
        end = sum(Fraction(start * w, 10000) * (1 + oracle[b] / 10000) for b, w in weights.items())
        assert path["wealth_path_rappen"][-1][1] == _half_up(end, 0), (weights, float(end))
    assert compound_daily_path(start, STRATEGY, anchor, series, rebalance=True)["wealth_path_rappen"][-1][1] != \
        compound_daily_path(start, BENCHMARK, anchor, series, rebalance=True)["wealth_path_rappen"][-1][1]
