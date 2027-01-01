"""H-379 Pruefer A1209 auf #1209 (h357a): Identitaet fuer JEDEN Schreiber.

A1209-01: Der Tagesjob speicherte eine fremde Antwort als «observed» unter dem
angefragten Symbol (Kurs URTH <- FOREIGN-B; FX CHF=X <- URTH-Kurs 100 als
USD/CHF). Jetzt derselbe Identitaetsweg (``identity_refusal``) im Tagesjob,
in den Jahresrenditen, Sub-Anlageklassen und Produktkursen; ein AST-Waechter
erfasst jeden Produktleser von ``get_eod``/``get_history``.
A1209-02: Das Balkensymbol war bei allen echten Anbietern das Echo der Anfrage.
Jetzt ``Bar.symbol_source`` (``provider_response`` | ``request_echo``), aus der
Antwort, wo die API das Symbol liefert (yfinance History-Metadaten, Twelve Data
``meta.symbol``, Alpha Vantage ``Meta Data``/``2. Symbol``; Stooq-CSV ohne
Symbol = Echo), gespeichert in der Evidenz.
P3: ``expected_symbol`` Pflicht (A1209-03), FX-Ueberschreiben mit Evidenz
(A1209-04), Unique-Index fuer Abweichungen (A1209-06), Restore an einer
einmal gelesenen Kopie (A1209-07), Alembic-Kopf an einem Ort.

Stichtag fest; der Tagesjob bekommt seinen Handelstag gesetzt (keine Wanduhr).
"""
from __future__ import annotations

import ast
import datetime
import hashlib
import json
import uuid
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from tests.test_depot_snapshot_ist_stress import session_factory  # noqa: F401
from tests.test_h357a_observation_identity import _bar, _confirm, _evidence, _seed, _terms  # noqa: F401

BACKEND = Path(__file__).resolve().parents[1]
NOW = datetime.datetime(2027, 1, 2, tzinfo=datetime.UTC).isoformat()
TRADING_DAY = datetime.date(2026, 12, 30)  # Mittwoch, NYSE offen, Fixing-Tag
DAY = "2011-08-10"


def _ebar(symbol, close, *, day=TRADING_DAY, source="yfinance", symbol_source="request_echo"):
    from services.market_data.base import Bar

    c = Decimal(str(close))
    return Bar(symbol=symbol, date=day, open=c, high=c, low=c, close=c, adjusted_close=c, currency="USD",
               volume=12, source=source, symbol_source=symbol_source)


class _EodAgg:
    """Tagesabruf-Doppel: liefert je Anfrage das in ``returned`` hinterlegte Symbol."""

    def __init__(self, returned=None, close="100.00", **bar_kw):
        self.returned, self.close, self.bar_kw, self.calls = returned or {}, close, bar_kw, []

    def get_eod(self, symbol, on_date):
        self.calls.append((symbol, on_date))
        return _ebar(self.returned.get(symbol, symbol), self.close, day=on_date, **self.bar_kw)


@pytest.fixture()
def daily(monkeypatch):
    import services.market_data_daily_refresh as d

    monkeypatch.setattr(d, "_most_recent_business_day", lambda _today: TRADING_DAY)
    monkeypatch.setattr(d, "DEFAULT_SYMBOL_MAP", {"Aktien": "URTH"})
    return d


# ---------------------------------------------------------------------------
# A1209-01: Tagesjob Kurs und FX (Prueferprobe probe1209.py)
# ---------------------------------------------------------------------------
def test_daily_price_a_a_is_written_observed(session_factory, daily):
    from models.snapshots import AssetClassPriceHistory

    s, errors = session_factory(), []
    assert daily._refresh_asset_class_prices(s, _EodAgg(), errors) == 1
    s.commit()
    rows = [(r.price_date, r.symbol, r.source, r.observation, r.close_rappen)
            for r in s.query(AssetClassPriceHistory).all()]
    assert errors == [] and rows == [("2026-12-30", "URTH", "daily:URTH", "observed", 10000)]


def test_daily_price_a_b_is_a_conflict_and_nothing_is_written(session_factory, daily):
    from models.snapshots import AssetClassPriceHistory

    s, errors = session_factory(), []
    agg = _EodAgg({"URTH": "FOREIGN-B"})
    assert daily._refresh_asset_class_prices(s, agg, errors) == 0
    s.commit()
    assert s.query(AssetClassPriceHistory).count() == 0
    assert agg.calls == [("URTH", TRADING_DAY)]
    (err,) = errors
    assert (err["scope"], err["asset_class"], err["symbol"], err["cause"]) == ("asset_class", "Aktien", "URTH",
                                                                               "symbol_mismatch")
    assert err["detail"]["expected"] == "URTH" and err["detail"]["returned"] == "FOREIGN-B"
    assert "Nichts geschrieben" in err["reason"]


def test_daily_price_a_b_never_touches_an_existing_row(session_factory, daily):
    from models.snapshots import AssetClassPriceHistory

    s = session_factory()
    s.add(AssetClassPriceHistory(id="p1", asset_class="Aktien", price_date="2026-12-30", close_rappen=9900,
                                 currency="USD", source="daily:URTH", symbol="URTH", observation=None,
                                 created_at=NOW, updated_at=NOW))
    s.commit()
    errors = []
    assert daily._refresh_asset_class_prices(s, _EodAgg({"URTH": "FOREIGN-B"}), errors) == 0
    s.commit()
    row = s.get(AssetClassPriceHistory, "p1")
    assert (row.close_rappen, row.observation, row.updated_at) == (9900, None, NOW)


def test_daily_fx_a_a_is_written(session_factory, daily):
    from models.snapshots import AssetClassFxHistory

    s, errors = session_factory(), []
    assert daily._refresh_fx_rates(s, _EodAgg(close="0.7800"), errors, currencies=["USD"]) == 1
    s.commit()
    rows = [(r.price_date, r.source, r.observation, r.rate_to_chf_x10000) for r in s.query(AssetClassFxHistory)]
    assert errors == [] and rows == [("2026-12-30", "daily:CHF=X", "observed", 7800)]


def test_daily_fx_a_b_urth_price_is_never_stored_as_usd_chf(session_factory, daily):
    from models.snapshots import AssetClassFxHistory

    s, errors = session_factory(), []
    assert daily._refresh_fx_rates(s, _EodAgg({"CHF=X": "URTH"}), errors, currencies=["USD"]) == 0
    s.commit()
    assert s.query(AssetClassFxHistory).count() == 0
    (err,) = errors
    assert (err["scope"], err["currency"], err["symbol"], err["cause"]) == ("fx", "USD", "CHF=X", "symbol_mismatch")
    assert err["detail"]["returned"] == "URTH"


@pytest.mark.parametrize("returned", [None, "", "chf=x "])
def test_daily_fx_missing_or_other_spelling_is_a_conflict(session_factory, daily, returned):
    """Fehlendes Symbol oder andere Schreibweise ist kein Beleg (nur exakt oder
    Alias aus der versionierten Liste)."""
    s, errors = session_factory(), []
    agg = _EodAgg()
    agg.returned = {"CHF=X": returned}
    assert daily._refresh_fx_rates(s, agg, errors, currencies=["USD"]) == 0
    assert errors[0]["cause"] == "symbol_mismatch"


def test_daily_fx_rerun_writes_evidence_replaced_and_confirmed(session_factory, daily):
    """A1209-04 im Tagesjob: ein zweiter Tagesabruf aendert eine bestehende
    Wechselkurszeile nur mit Evidenz (neuer Kurs = replaced; gleicher Kurs und
    fehlender Status = confirmed)."""
    from models.snapshots import AssetClassFxHistory

    s = session_factory()
    s.add(AssetClassFxHistory(id="f1", currency="USD", price_date="2026-12-30", rate_to_chf_x10000=7800,
                              source="daily:CHF=X", observation=None, created_at=NOW, updated_at=NOW))
    s.commit()
    assert daily._refresh_fx_rates(s, _EodAgg(close="0.7800", symbol_source="provider_response"), [],
                                   currencies=["USD"]) == 1
    assert daily._refresh_fx_rates(s, _EodAgg(close="0.7810"), [], currencies=["USD"]) == 1
    s.commit()
    assert s.get(AssetClassFxHistory, "f1").rate_to_chf_x10000 == 7810
    got = [(e.series_kind, e.source, e.outcome, e.stored_value, e.fetched_value, e.symbol_source)
           for e in _evidence(s)]
    assert sorted(got) == sorted([("fx", "daily:CHF=X", "confirmed", 7800, 7800, "provider_response"),
                                  ("fx", "daily:CHF=X", "replaced", 7800, 7810, "request_echo")])


# ---------------------------------------------------------------------------
# A1209-01: Jahresrenditen, Sub-Anlageklassen, Produktkurse
# ---------------------------------------------------------------------------
class _HistAgg:
    def __init__(self, returned_symbol):
        self.returned_symbol = returned_symbol

    def get_history(self, symbol, start, end):
        out, d = [], start
        while d <= end:
            if d.weekday() < 5:
                out.append(_ebar(self.returned_symbol, "100", day=d))
            d += datetime.timedelta(days=1)
        return out


def test_annual_returns_refuse_a_foreign_instrument(session_factory):
    from models.snapshots import AssetClassAnnualReturn
    from services.market_data.annual_returns_backfill import backfill_annual_returns

    s = session_factory()
    res = backfill_annual_returns(s, _HistAgg("FOREIGN-B"), from_year=2024, to_year=2024,
                                  symbol_map={"Aktien": "URTH"}, as_of=datetime.date(2027, 1, 2))
    s.commit()
    assert s.query(AssetClassAnnualReturn).count() == 0 and res["processed"] == []
    assert [(e["symbol"], e["cause"], e["detail"]["returned"]) for e in res["errors"]] == [
        ("URTH", "symbol_mismatch", "FOREIGN-B")]


def test_sub_asset_returns_refuse_a_foreign_instrument(session_factory, monkeypatch):
    import services.market_data.sub_asset_backfill as sab

    class _Prov:
        def get_history(self, symbol, start, end):
            return _HistAgg("FOREIGN-B").get_history(symbol, start, end)

    monkeypatch.setattr(sab, "_provider_by_name", lambda agg, name: _Prov())
    s = session_factory()
    res = sab.backfill_sub_asset_annual_returns(
        s, NS(providers=[NS(name="yfinance")]), from_year=2024, to_year=2024, sub_asset_keys=["Aktien_Welt"],
        as_of=datetime.date(2027, 1, 2), dry_run=True)
    refused = [e for e in res["errors"] if e.get("cause") == "symbol_mismatch"]
    assert [(e["symbol"], e["detail"]["returned"]) for e in refused] == [("URTH", "FOREIGN-B")], res["errors"][:5]
    assert all(e["detail"]["returned"] == "FOREIGN-B" and e["detail"]["expected"] == e["symbol"] for e in refused)
    assert not [p for p in res["processed"] if p.get("written")]


def test_product_prices_refuse_a_foreign_instrument():
    from services.market_data.legacy_compat import fetch_latest_prices_via_aggregator

    resolved, failures = fetch_latest_prices_via_aggregator(
        ["UBSG.SW", "AAPL"], on_date=TRADING_DAY, aggregator=_EodAgg({"UBSG.SW": "UBSN.SW"}))
    assert list(resolved) == ["AAPL"]
    assert failures == {"UBSG.SW": "symbol-mismatch: angefragt UBSG.SW, geliefert 'UBSN.SW'"}


# ---------------------------------------------------------------------------
# A1209-01: Waechter -- jeder Produktleser von Anbieterbalken prueft die Identitaet
# ---------------------------------------------------------------------------
#: Infrastruktur ohne eigenen Schreibweg fuer Kurs-/FX-/Renditezeilen: Anbieter
#: selbst, Aggregator (Ausfallreihenfolge), Cache (gibt den Balken unveraendert
#: weiter) und die Quervalidierung (schreibt nur ihr Vergleichsprotokoll).
_INFRA = {"services/market_data/aggregator.py", "services/market_data/cache.py",
          "services/market_data/validation.py"}
_GATES = {"identity_refusal", "_fresh_series", "_fx_bars_by_date"}


def _calls(node):
    return {getattr(n.func, "id", getattr(n.func, "attr", None)) for n in ast.walk(node) if isinstance(n, ast.Call)}


def test_every_product_reader_of_provider_bars_runs_the_identity_check():
    readers = []
    for path in sorted([*(BACKEND / "services").rglob("*.py"), *(BACKEND / "routers").rglob("*.py"),
                        *BACKEND.glob("*.py")]):
        rel = path.relative_to(BACKEND).as_posix()
        if rel in _INFRA or rel.startswith("services/market_data/providers/"):
            continue
        tree = ast.parse(path.read_text(encoding="utf-8-sig"))
        for fn in ast.walk(tree):
            if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)) and {"get_eod", "get_history"} & _calls(fn):
                readers.append((rel, fn.name, fn))
    names = {(r, n) for r, n, _ in readers}
    # die bekannten Schreiber (Grep 31.12.2026) sind alle erfasst
    assert {("services/market_data_daily_refresh.py", "_refresh_asset_class_prices"),
            ("services/market_data_daily_refresh.py", "_refresh_fx_rates"),
            ("services/market_data/annual_returns_backfill.py", "backfill_annual_returns"),
            ("services/market_data/sub_asset_backfill.py", "backfill_sub_asset_annual_returns"),
            ("services/market_data/legacy_compat.py", "fetch_latest_prices_via_aggregator"),
            ("services/market_data/asset_class_price_backfill.py", "backfill_asset_class_prices"),
            ("services/market_data/asset_class_price_backfill.py", "_backfill_fx_series"),
            ("services/market_data/asset_class_price_backfill.py", "_confirm_price_status"),
            ("services/market_data/asset_class_price_backfill.py", "_confirm_fx_status")} <= names, sorted(names)
    missing = [f"{r}:{fn.lineno} {n}" for r, n, fn in readers if not (_GATES & _calls(fn))]
    assert missing == [], f"Anbieterbalken ohne Identitaetspruefung gelesen: {missing}"


def test_the_gates_are_the_one_identity_path():
    import inspect

    import services.market_data.asset_class_price_backfill as b

    for fn in (b._fresh_series, b._fx_bars_by_date):
        assert "identity_refusal(" in inspect.getsource(fn), fn.__name__
    assert "symbol_identity(" in inspect.getsource(b.identity_refusal)


# ---------------------------------------------------------------------------
# A1209-02: Symbolherkunft je Anbieter
# ---------------------------------------------------------------------------
class _Ticker:
    def __init__(self, meta, native="URTH"):
        import pandas as pd

        self.ticker, self._meta = native, meta
        idx = pd.DatetimeIndex([pd.Timestamp("2026-12-30")])
        self._df = pd.DataFrame({"Open": [100.0], "High": [100.0], "Low": [100.0], "Close": [100.0],
                                 "Adj Close": [100.0], "Volume": [10]}, index=idx)

    def history(self, **_kw):
        return self._df

    def get_history_metadata(self):
        if isinstance(self._meta, Exception):
            raise self._meta
        return self._meta


@pytest.mark.parametrize("meta,symbol,source", [
    ({"symbol": "URTH", "currency": "USD"}, "URTH", "provider_response"),
    ({"symbol": "urth", "currency": "USD"}, "URTH", "provider_response"),  # Yahoo-Schreibweise ohne Bedeutung
    ({"symbol": "IWDA.AS", "currency": "USD"}, "IWDA.AS", "provider_response"),  # fremd -> fremdes Symbol
    ({"currency": "USD"}, "URTH", "request_echo"),
    (RuntimeError("kein Metadatenabruf"), "URTH", "request_echo"),
])
def test_yfinance_symbol_from_history_metadata(monkeypatch, meta, symbol, source):
    from services.market_data.providers.yfinance_provider import YFinanceProvider

    prov = YFinanceProvider()
    monkeypatch.setattr(prov, "_ticker_obj", lambda sym, exchange=None: _Ticker(meta))
    eod = prov.get_eod("URTH", TRADING_DAY)
    hist = prov.get_history("URTH", TRADING_DAY, TRADING_DAY)
    for bar in (eod, *hist):
        assert (bar.symbol, bar.symbol_source) == (symbol, source)


@pytest.mark.parametrize("meta,symbol,source", [
    ({"symbol": "URTH", "currency": "USD"}, "URTH", "provider_response"),
    ({"symbol": "IWDA", "currency": "USD"}, "IWDA", "provider_response"),
    ({"currency": "USD"}, "URTH", "request_echo"),
    (None, "URTH", "request_echo"),
])
def test_twelvedata_symbol_from_meta(monkeypatch, meta, symbol, source):
    from services.market_data.providers.twelvedata_provider import TwelveDataProvider

    prov = TwelveDataProvider(api_key="k")
    payload = {"values": [{"datetime": "2026-12-30", "open": "100", "high": "100", "low": "100",
                           "close": "100", "volume": "10"}]}
    if meta is not None:
        payload["meta"] = meta
    monkeypatch.setattr(prov, "_http_get", lambda params: payload)
    for bar in (prov.get_eod("URTH", TRADING_DAY), *prov.get_history("URTH", TRADING_DAY, TRADING_DAY)):
        assert (bar.symbol, bar.symbol_source) == (symbol, source)


@pytest.mark.parametrize("meta,symbol,source", [
    ({"2. Symbol": "URTH"}, "URTH", "provider_response"),
    ({"2. Symbol": "IBM"}, "IBM", "provider_response"),
    ({"1. Information": "Daily Prices"}, "URTH", "request_echo"),
])
def test_alphavantage_symbol_from_meta_data(monkeypatch, meta, symbol, source):
    from services.market_data.providers.alphavantage_provider import AlphaVantageProvider

    prov = AlphaVantageProvider(api_key="k")
    payload = {"Meta Data": meta, "Time Series (Daily)": {"2026-12-30": {
        "1. open": "100", "2. high": "100", "3. low": "100", "4. close": "100", "5. volume": "10"}}}
    monkeypatch.setattr(prov, "_http_get", lambda params: payload)
    for bar in (prov.get_eod("URTH", TRADING_DAY), *prov.get_history("URTH", TRADING_DAY, TRADING_DAY)):
        assert (bar.symbol, bar.symbol_source) == (symbol, source)


def test_stooq_csv_has_no_symbol_and_stays_request_echo(monkeypatch):
    from services.market_data.providers.stooq_provider import StooqProvider

    prov = StooqProvider()
    monkeypatch.setattr(prov, "_http_get", lambda url, params: (
        "Date,Open,High,Low,Close,Volume\n2026-12-30,100,100,100,100,10\n"))
    for bar in (prov.get_eod("URTH", TRADING_DAY), *prov.get_history("URTH", TRADING_DAY, TRADING_DAY)):
        assert (bar.symbol, bar.symbol_source) == ("URTH", "request_echo")


def test_default_is_echo_and_cache_keeps_the_provider_evidence():
    from services.market_data.base import SYMBOL_SOURCES, Bar
    from services.market_data.cache import _bar_to_dict, _dict_to_bar

    assert SYMBOL_SOURCES == ("provider_response", "request_echo")
    echo = _ebar("URTH", "100")
    assert echo.symbol_source == "request_echo"
    assert "symbol_source" not in _bar_to_dict(echo)  # bestehende Cache-Payloads unveraendert
    assert _dict_to_bar(_bar_to_dict(echo)) == echo
    resp = _ebar("URTH", "100", symbol_source="provider_response")
    assert _bar_to_dict(resp)["symbol_source"] == "provider_response"
    assert _dict_to_bar(_bar_to_dict(resp)) == resp
    assert _dict_to_bar({**_bar_to_dict(echo), "symbol_source": "erfunden"}).symbol_source == "request_echo"
    assert Bar.__dataclass_fields__["symbol_source"].default == "request_echo"


@pytest.mark.parametrize("symbol_source", ["provider_response", "request_echo"])
def test_evidence_stores_where_the_symbol_came_from(session_factory, symbol_source):
    s = session_factory()
    _seed(s, {DAY: 10000})
    bars = [_bar("SYN-A", DAY, "100")]
    import dataclasses

    bars = [dataclasses.replace(b, symbol_source=symbol_source) for b in bars]
    n, errors, conflicts, _agg = _confirm(s, bars)
    assert (n, errors, conflicts) == (1, [], [])
    (ev,) = _evidence(s)
    assert (ev.returned_symbol, ev.symbol_source, ev.outcome) == ("SYN-A", symbol_source, "confirmed")


def test_texts_claim_instrument_evidence_only_for_provider_response():
    """Keine Aussage ohne Bau: «Instrument belegt» nur bei provider_response."""
    model = (BACKEND / "models" / "snapshots.py").read_text(encoding="utf-8")
    block = model[model.index("class MarketObservationEvidence"):model.index("class DepotSnapshot")]
    assert "angefragtes = geliefertes" not in block
    assert "``provider_response`` = der Anbieter hat das Instrument in\n    seiner Antwort gemeldet (Instrument belegt)" in block
    assert "``returned_symbol`` ist das Symbol der Anfrage (kein\n    Anbieterbeleg)" in block
    for path in (*(BACKEND / "services").rglob("*.py"), *(BACKEND / "core").rglob("*.py"),
                 BACKEND / "config" / "processing_activities.json",
                 *(BACKEND / "alembic" / "versions").glob("a9d4c7e2f5b8*.py")):
        text = path.read_text(encoding="utf-8-sig")
        assert "Symbolbeleg" not in text, path
        for i in [i for i in range(len(text)) if text.startswith("Instrument belegt", i)]:
            near = text[max(0, i - 300):i + 300]
            assert "provider_response" in near, (path, near)


# ---------------------------------------------------------------------------
# A1209-03: expected_symbol ist Pflicht
# ---------------------------------------------------------------------------
def test_fresh_series_requires_the_expected_symbol():
    import inspect

    from services.market_data.asset_class_price_backfill import _fresh_series

    param = inspect.signature(_fresh_series).parameters["expected_symbol"]
    assert param.kind is inspect.Parameter.KEYWORD_ONLY and param.default is inspect.Parameter.empty
    with pytest.raises(TypeError):
        _fresh_series("Aktien", [_ebar("URTH", "100")])  # type: ignore[call-arg]


def test_upsert_fx_requires_evidence():
    import inspect

    from services.market_data.asset_class_price_backfill import _upsert_fx

    assert inspect.signature(_upsert_fx).parameters["evidence"].default is inspect.Parameter.empty


# ---------------------------------------------------------------------------
# A1209-04: FX-Backfill mit «ueberschreiben» schreibt Evidenz (Prueferprobe)
# ---------------------------------------------------------------------------
def _fx_seed(s, rate, observation=None, day=DAY):
    from models.snapshots import AssetClassFxHistory

    s.add(AssetClassFxHistory(id=str(uuid.uuid4()), currency="USD", price_date=day, rate_to_chf_x10000=rate,
                              source="backfill:CHF=X", observation=observation, created_at=NOW, updated_at=NOW))
    s.commit()


def _fx_backfill(s, close, *, overwrite=True, symbol_source="request_echo"):
    from services.market_data.asset_class_price_backfill import _backfill_fx_series

    day = datetime.date.fromisoformat(DAY)

    class A:
        def get_history(self, symbol, start, end):
            return [_ebar(symbol, close, day=day, source="yfinance", symbol_source=symbol_source)]

    errors = []
    res = _backfill_fx_series(s, A(), currencies={"USD"}, fetch_start=day, fetch_end=day, overwrite=overwrite,
                              errors=errors)
    s.commit()
    return res, errors


def test_fx_overwrite_replacing_the_rate_writes_evidence_replaced(session_factory):
    from models.snapshots import AssetClassFxHistory

    s = session_factory()
    _fx_seed(s, 7700)
    res, errors = _fx_backfill(s, "0.7800")
    row = s.query(AssetClassFxHistory).one()
    assert (row.rate_to_chf_x10000, row.observation, errors, res["fx_rows_written"]) == (7800, "observed", [], 1)
    (ev,) = _evidence(s)
    assert (ev.series_kind, ev.series_key, ev.source, ev.outcome, ev.stored_value, ev.fetched_value,
            ev.expected_symbol, ev.returned_symbol, ev.symbol_source, ev.provider, ev.value_unit) == (
        "fx", "USD", "backfill:CHF=X", "replaced", 7700, 7800, "CHF=X", "CHF=X", "request_echo", "yfinance",
        "rate_x10000")


def test_fx_overwrite_same_rate_missing_status_is_a_confirmation_with_evidence(session_factory):
    s = session_factory()
    _fx_seed(s, 7800)
    _fx_backfill(s, "0.7800", symbol_source="provider_response")
    (ev,) = _evidence(s)
    assert (ev.outcome, ev.stored_value, ev.fetched_value, ev.observation, ev.symbol_source) == (
        "confirmed", 7800, 7800, "observed", "provider_response")


def test_fx_same_rate_and_status_or_no_overwrite_changes_nothing(session_factory):
    from models.snapshots import AssetClassFxHistory

    s = session_factory()
    _fx_seed(s, 7800, observation="observed")
    _fx_backfill(s, "0.7800")
    _fx_backfill(s, "0.7900", overwrite=False)
    assert s.query(AssetClassFxHistory).one().rate_to_chf_x10000 == 7800 and _evidence(s) == []


# ---------------------------------------------------------------------------
# A1209-06: Unique-Index fuer gleiche Abweichungen
# ---------------------------------------------------------------------------
def _deviation(s, **over):
    from services.market_data.asset_class_price_backfill import _record_evidence

    kw = dict(series_kind="price", series_key="equities", source="backfill:SYN-A", price_date=DAY,
              outcome="deviation", expected_symbol="SYN-A", returned_symbol="SYN-A", symbol_source="request_echo",
              provider="yfinance", return_basis="TR", currency="USD", value_unit="rappen", stored_value=10000,
              fetched_value=10100, observation="observed", fetched_at=NOW)
    kw.update(over)
    _record_evidence(s, **kw)


@pytest.mark.parametrize("message", ["NOT NULL constraint failed: market_observation_evidence.source",
                                     "CHECK constraint failed: ck_moe_outcome"])
def test_other_integrity_errors_of_a_deviation_are_not_swallowed(session_factory, monkeypatch, message):
    """Nur der Unique-Index ist ein Duplikat; NOT NULL oder CHECK beim
    Speichern einer Abweichung bleibt ein Fehler (kein stilles Verwerfen)."""
    from sqlalchemy.exc import IntegrityError

    s = session_factory()

    def failing_flush(*_a, **_k):
        raise IntegrityError("INSERT market_observation_evidence", {}, Exception(message))

    monkeypatch.setattr(s, "flush", failing_flush)
    with pytest.raises(IntegrityError):
        _deviation(s)


def test_dedupe_key_has_a_unique_index_in_model_and_migration():
    from models.snapshots import MarketObservationEvidence

    idx = {i.name: i for i in MarketObservationEvidence.__table__.indexes}
    assert idx["uq_moe_dedupe_key"].unique is True
    assert [c.name for c in idx["uq_moe_dedupe_key"].columns] == ["dedupe_key"]
    mig = next((BACKEND / "alembic" / "versions").glob("a9d4c7e2f5b8_*.py")).read_text(encoding="utf-8")
    assert 'op.create_index("uq_moe_dedupe_key", "market_observation_evidence", ["dedupe_key"], unique=True)' in mig
    assert 'sa.Column("symbol_source", sa.String(), nullable=False)' in mig


def test_same_deviation_twice_is_stored_once_even_past_the_precheck(session_factory, monkeypatch):
    """Zwei gleichzeitige Nachlaeufe: die Vorabfrage sieht die Zeile des
    anderen noch nicht -- der Unique-Index haelt trotzdem genau eine."""
    import services.market_data.asset_class_price_backfill as b
    from models.snapshots import MarketObservationEvidence

    s = session_factory()
    _deviation(s)
    s.commit()
    real_query = s.query

    def blind_query(*entities):
        q = real_query(*entities)
        if entities == (MarketObservationEvidence.id,):
            return real_query(*entities).filter(MarketObservationEvidence.id == "__keine__")
        return q

    monkeypatch.setattr(s, "query", blind_query)
    _deviation(s)
    s.commit()
    monkeypatch.undo()
    rows = s.query(MarketObservationEvidence).all()
    assert len(rows) == 1 and rows[0].dedupe_key
    # andere Messung = eigene Zeile; bestaetigte Messungen ohne Kennung
    _deviation(s, fetched_value=10200)
    _deviation(s, outcome="confirmed", fetched_value=10000)
    _deviation(s, outcome="confirmed", fetched_value=10000)
    s.commit()
    got = sorted((r.outcome, r.fetched_value, r.dedupe_key is None) for r in s.query(MarketObservationEvidence))
    assert got == [("confirmed", 10000, True), ("confirmed", 10000, True), ("deviation", 10100, False),
                   ("deviation", 10200, False)]
    assert b.deviation_dedupe_key(series_kind="price", series_key="equities", source="backfill:SYN-A",
                                  price_date=DAY, returned_symbol="SYN-A", symbol_source="request_echo",
                                  provider=None, fetched_value=1, fetched_raw_value=None) != b.deviation_dedupe_key(
        series_kind="price", series_key="equities", source="backfill:SYN-A", price_date=DAY,
        returned_symbol="SYN-A", symbol_source="request_echo", provider="", fetched_value=1, fetched_raw_value=None)


def test_unknown_outcome_or_symbol_source_is_refused(session_factory):
    s = session_factory()
    with pytest.raises(ValueError):
        _deviation(s, outcome="bestaetigt")
    with pytest.raises(ValueError):
        _deviation(s, symbol_source="response")


# ---------------------------------------------------------------------------
# A1209-07: Restore liest die Sicherung genau einmal (TOCTOU)
# ---------------------------------------------------------------------------
def test_restore_checks_and_reads_one_verified_copy(monkeypatch, tmp_path):
    from config import settings
    from services import backup as backup_engine
    from services.maintenance import restore_backup
    from tests.test_tier1_single_company_gate import _db_with, _tenant

    monkeypatch.setattr(settings, "deployment_mode", "single_company", raising=False)
    monkeypatch.setattr(settings, "deployment_mode_change_confirmation", "", raising=False)
    monkeypatch.setattr(settings, "database_url", None, raising=False)
    from models.tenant import DEFAULT_TENANT_ID

    live = _db_with(tmp_path / "live.db", _tenant(DEFAULT_TENANT_ID, "main"))
    backup = _db_with(tmp_path / "sicherung.db", _tenant(DEFAULT_TENANT_ID, "geprueft"))
    verified = backup.read_bytes()
    digest = hashlib.sha256(verified).hexdigest()
    backup.with_suffix(".db.sha256").write_text(f"{digest}  {backup.name}\n", encoding="utf-8")
    foreign = _db_with(tmp_path / "fremd.db", _tenant(DEFAULT_TENANT_ID, "main"), _tenant("t-2", "zwei"))
    real_verify = backup_engine.verify_backup_sidecars
    seen = []

    def verify_then_swap(src, **kw):
        out = real_verify(src, **kw)
        seen.append((Path(src) == backup, kw.get("sidecar_of")))
        backup.write_bytes(foreign.read_bytes())  # Tausch im Sicherungsordner NACH der Pruefung
        return out

    monkeypatch.setattr(backup_engine, "verify_backup_sidecars", verify_then_swap)
    result = restore_backup(backup, target_db_path=live, verify_hash=True, verify_hmac=False)
    assert result["hash_verified"] is True
    import sqlite3

    conn = sqlite3.connect(f"file:{live.as_posix()}?mode=ro", uri=True)
    try:  # die gepruefte Fassung, nie die getauschte (Mehrfirmen-Datei)
        assert conn.execute("SELECT slug FROM tenants ORDER BY slug").fetchall() == [("geprueft",)]
    finally:
        conn.close()
    assert seen and all(not is_original and sidecar_of == backup.resolve() for is_original, sidecar_of in seen)


def test_restore_without_file_still_reports_it_typed(tmp_path):
    from services.maintenance import restore_backup

    with pytest.raises(FileNotFoundError):
        restore_backup(tmp_path / "fehlt.db", target_db_path=tmp_path / "live.db")


# ---------------------------------------------------------------------------
# Alembic-Kopf an einem Ort
# ---------------------------------------------------------------------------
def test_alembic_head_is_pinned_in_one_place():
    import re

    from alembic.script import ScriptDirectory

    from tests.alembic_head import ALEMBIC_HEAD
    from tests.h10_support import alembic_cfg

    assert ScriptDirectory.from_config(alembic_cfg("sqlite://")).get_heads() == [ALEMBIC_HEAD]
    literal = re.compile(r"""(get_heads\(\)|heads)\s*==\s*\[\s*["'][0-9a-f]{12}["']\s*\]""")
    offenders = [p.name for p in (BACKEND / "tests").glob("*.py")
                 if literal.search(p.read_text(encoding="utf-8-sig"))]
    assert offenders == [], offenders
    users = [p.name for p in (BACKEND / "tests").glob("test_*.py")
             if "ALEMBIC_HEAD" in p.read_text(encoding="utf-8-sig")]
    assert len(users) >= 18, users
    json.dumps(users)
