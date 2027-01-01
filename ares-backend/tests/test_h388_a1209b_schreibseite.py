"""H-388 Pruefer A1209b auf #1209 (h357a): Identitaet auf der Schreibseite.

A1209b-01 (P2): Im Standardbetrieb (``price_refresh_primary_provider =
'yfinance'``) liefen die Produktkurse an der Identitaetspruefung vorbei
(``yf.download``, ``yf.Ticker``, Stooq ``urlopen``, ``twelvedata_client``).
Jetzt laeuft jeder Anbieter des Preis-Updaters ueber seine Provider-Klasse
(``legacy_compat`` mit ``build_provider_aggregator``); geprueft wird an EINER
Stelle, auf der Schreibseite (``confirm_identity``): ``upsert_price_history``,
``_upsert_price`` und ``_upsert_fx`` schreiben nur mit bestaetigtem Symbol und
dessen Herkunft, sonst ``SymbolIdentityRefused``. Jede ``price_history``-Zeile
traegt ``symbol`` und ``symbol_source``.
A1209b-02: struktureller Waechter statt Aufrufnamen -- Netzwerk- und
Anbieterimporte nur in den Provider-Modulen; die Kurstabellen werden nur in
ihren Schreibfunktionen geschrieben, und jeder Aufruf einer Schreibfunktion
uebergibt Symbol und Symbolherkunft.
A1209b-03: nur ASCII wird gefaltet; Nicht-ASCII wird abgelehnt.

Echte DB-Zeilen (Temp-SQLite), Netz nur an der Anbietergrenze ersetzt; Stichtag
fest (Handelstag 30.12.2026), keine Wanduhr in den Erwartungen.
"""
from __future__ import annotations

import ast
import datetime
import inspect
import textwrap
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from tests.test_depot_snapshot_ist_stress import session_factory  # noqa: F401

BACKEND = Path(__file__).resolve().parents[1]
TRADING_DAY = "2026-12-30"
NOW = "2027-01-02T00:00:00"


# ---------------------------------------------------------------------------
# Anbietergrenze: echte Provider-Klassen, nur der Netzabruf ist ersetzt
# ---------------------------------------------------------------------------
class _Ticker:
    def __init__(self, native, meta):
        import pandas as pd

        self.ticker, self._meta = native, meta
        idx = pd.DatetimeIndex([pd.Timestamp(TRADING_DAY)])
        self._df = pd.DataFrame({"Open": [123.45], "High": [123.45], "Low": [123.45], "Close": [123.45],
                                 "Adj Close": [123.45], "Volume": [10]}, index=idx)

    def history(self, **_kw):
        return self._df

    def get_history_metadata(self):
        return self._meta


def _yfinance(monkeypatch, reported):
    """yfinance meldet ``reported`` als Antwortsymbol (``None`` = keine Angabe)."""
    from services.market_data.providers.yfinance_provider import YFinanceProvider

    meta = {"currency": "USD", **({"symbol": reported} if reported is not None else {})}
    monkeypatch.setattr(YFinanceProvider, "is_healthy", lambda self: True)
    monkeypatch.setattr(YFinanceProvider, "_yfinance", lambda self: NS(Ticker=lambda sym: _Ticker(sym, meta)))


def _twelvedata(monkeypatch, reported):
    import config
    from services.market_data.providers.twelvedata_provider import TwelveDataProvider

    payload = {"values": [{"datetime": TRADING_DAY, "open": "123.45", "high": "123.45", "low": "123.45",
                           "close": "123.45", "volume": "10"}],
               "meta": {"currency": "USD", **({"symbol": reported} if reported is not None else {})}}
    monkeypatch.setattr(config.settings, "twelvedata_api_key", "test-key", raising=False)
    monkeypatch.setattr(TwelveDataProvider, "_http_get", lambda self, params: payload)


def _stooq(monkeypatch, _reported=None):
    from services.market_data.providers.stooq_provider import StooqProvider

    csv = f"Date,Open,High,Low,Close,Volume\n{TRADING_DAY},123.45,123.45,123.45,123.45,10\n"
    monkeypatch.setattr(StooqProvider, "is_healthy", lambda self: True)  # Ping waere ein Netzabruf
    monkeypatch.setattr(StooqProvider, "_http_get", lambda self, url, params: csv)


PROVIDERS = {"yfinance": _yfinance, "twelvedata": _twelvedata, "stooq": _stooq}


def _product(s, symbol="VT"):
    from models.review import Product

    p = Product(id=f"prod-{symbol}", symbol=symbol, isin=None, product_name=f"Fonds {symbol}",
                provider="Test", product_type="ETF", asset_class="Equities", currency="CHF", is_active=1,
                created_at=NOW, updated_at=NOW)
    s.add(p)
    s.commit()
    return p


def _refresh(s, monkeypatch, provider):
    import price_updater

    monkeypatch.setattr(price_updater, "PRICE_SOURCE", provider)
    monkeypatch.setattr(price_updater, "FALLBACK_PRICE_SOURCE", "")
    monkeypatch.setattr(price_updater.settings, "stooq_batch_throttle_seconds", 0)
    return price_updater.refresh_all_prices(s)


def _rows(s):
    from models.review import PriceHistory

    return [(r.product_id, r.price_date, r.price_rappen, r.source, r.symbol, r.symbol_source)
            for r in s.query(PriceHistory).order_by(PriceHistory.id)]


@pytest.mark.parametrize("provider,reported,source", [
    ("yfinance", "VT", "provider_response"),
    ("yfinance", "vt", "provider_response"),  # Yahoo-Schreibweise, ASCII gefaltet
    ("yfinance", None, "request_echo"),
    ("twelvedata", "VT", "provider_response"),
    ("twelvedata", None, "request_echo"),
    ("stooq", None, "request_echo"),  # Stooq-CSV traegt nie ein Symbol
])
def test_confirmed_symbol_is_written_with_its_source(session_factory, monkeypatch, provider, reported, source):
    s = session_factory()
    p = _product(s)
    PROVIDERS[provider](monkeypatch, reported)
    summary = _refresh(s, monkeypatch, provider)
    assert (summary["inserted"], summary["failed"]) == (1, 0), summary["failures"]
    assert _rows(s) == [(p.id, TRADING_DAY, 12345, provider, "VT", source)]


@pytest.mark.parametrize("provider,reported", [
    ("yfinance", "IWDA.AS"),  # anderes Instrument
    ("yfinance", "META"),  # Umbenennung FB -> META (Symbol der Antwort weicht ab)
    ("twelvedata", "IWDA"),
    ("twelvedata", "META"),
])
def test_foreign_or_renamed_symbol_is_refused_and_nothing_is_written(session_factory, monkeypatch, provider,
                                                                     reported):
    s = session_factory()
    p = _product(s, symbol="FB" if reported == "META" else "VT")
    PROVIDERS[provider](monkeypatch, reported)
    summary = _refresh(s, monkeypatch, provider)
    assert _rows(s) == []
    (failure,) = summary["failures"]
    assert (summary["inserted"], summary["failed"], failure["product_id"], failure["cause"]) == (
        0, 1, p.id, "symbol_mismatch")
    assert (failure["detail"]["expected"], failure["detail"]["returned"]) == (p.symbol, reported)
    assert "Nichts geschrieben" in failure["error"]


def test_a_refused_rerun_never_touches_an_existing_row(session_factory, monkeypatch):
    from models.review import PriceHistory

    s = session_factory()
    p = _product(s)
    s.add(PriceHistory(id="ph-1", product_id=p.id, price_date=TRADING_DAY, price_rappen=9900, currency="CHF",
                       source="yfinance", symbol="VT", symbol_source="provider_response", fetched_at=NOW))
    s.commit()
    _yfinance(monkeypatch, "IWDA.AS")
    _refresh(s, monkeypatch, "yfinance")
    row = s.get(PriceHistory, "ph-1")
    assert (row.price_rappen, row.symbol, row.symbol_source, row.fetched_at) == (9900, "VT", "provider_response",
                                                                                NOW)


def test_daily_job_refuses_a_foreign_product_price(session_factory, monkeypatch):
    import services.market_data_daily_refresh as d

    s = session_factory()
    p = _product(s)
    _yfinance(monkeypatch, "IWDA.AS")
    import price_updater

    monkeypatch.setattr(price_updater, "PRICE_SOURCE", "yfinance")
    monkeypatch.setattr(price_updater, "FALLBACK_PRICE_SOURCE", "")
    errors = []
    counts = d._refresh_product_prices(s, [p], errors)
    s.commit()
    assert _rows(s) == [] and counts["product_failures"] == 1
    (err,) = errors
    assert (err["scope"], err["product_id"], err["cause"], err["detail"]["returned"]) == (
        "product", p.id, "symbol_mismatch", "IWDA.AS")


# ---------------------------------------------------------------------------
# Schreibseite direkt: ohne Bestaetigung keine Zeile
# ---------------------------------------------------------------------------
def _point(**kw):
    from price_updater import PricePoint

    base = dict(price_date=TRADING_DAY, price_rappen=12345, currency="CHF", source="yfinance",
                requested_symbol="VT", symbol="VT", symbol_source="provider_response")
    base.update(kw)
    return PricePoint(**base)


@pytest.mark.parametrize("over", [
    {"symbol": None},
    {"symbol": "IWDA.AS"},
    {"symbol_source": None},
    {"symbol_source": "guess"},
    {"requested_symbol": "IWDA.AS", "symbol": "IWDA.AS"},  # angefragt ein fremdes Symbol
    {"requested_symbol": None, "symbol": None, "symbol_source": None},  # Punkt ohne Identitaet
    {"source": "synthetic_par", "requested_symbol": None, "symbol": None, "symbol_source": None},
])
def test_upsert_price_history_refuses_without_confirmed_identity(session_factory, monkeypatch, over):
    import price_updater
    from services.market_data.aggregator import SymbolIdentityRefused

    monkeypatch.setattr(price_updater, "PRICE_SOURCE", "yfinance")
    monkeypatch.setattr(price_updater, "FALLBACK_PRICE_SOURCE", "stooq")
    s = session_factory()
    p = _product(s)
    with pytest.raises(SymbolIdentityRefused) as exc:
        price_updater.upsert_price_history(s, p, _point(**over))
    assert exc.value.cause == "symbol_mismatch"
    s.flush()
    assert _rows(s) == []


def test_upsert_price_history_accepts_the_fallback_lookup_symbol(session_factory, monkeypatch):
    import price_updater

    monkeypatch.setattr(price_updater, "PRICE_SOURCE", "yfinance")
    monkeypatch.setattr(price_updater, "FALLBACK_PRICE_SOURCE", "stooq")
    s = session_factory()
    p = _product(s)
    _, outcome = price_updater.upsert_price_history(
        s, p, _point(source="stooq", symbol_source="request_echo"))
    s.flush()
    assert outcome == "inserted" and _rows(s) == [(p.id, TRADING_DAY, 12345, "stooq", "VT", "request_echo")]


def test_synthetic_par_only_for_a_synthetic_product(session_factory, monkeypatch):
    import price_updater

    s = session_factory()
    p = _product(s)
    monkeypatch.setattr(price_updater, "resolve_market_profile",
                        lambda product: {"lookup_mode": "synthetic_par", "lookup_symbol": None})
    _, outcome = price_updater.upsert_price_history(
        s, p, _point(source="synthetic_par", requested_symbol=None, symbol=None, symbol_source=None))
    s.flush()
    assert outcome == "inserted" and _rows(s) == [(p.id, TRADING_DAY, 12345, "synthetic_par", None, None)]
    # Gegenprobe: ein Produkt mit Nachschlagesymbol nimmt keinen symbollosen Parikurs an.
    q = _product(s, symbol="AAPL")
    monkeypatch.setattr(price_updater, "resolve_market_profile",
                        lambda product: {"lookup_mode": "direct", "lookup_symbol": "AAPL"})
    with pytest.raises(price_updater.SymbolIdentityRefused):
        price_updater.upsert_price_history(
            s, q, _point(source="synthetic_par", requested_symbol=None, symbol=None, symbol_source=None))
    assert [r for r in _rows(s) if r[0] == q.id] == []


def test_update_of_an_existing_row_stamps_the_confirmed_symbol(session_factory, monkeypatch):
    import price_updater
    from models.review import PriceHistory

    monkeypatch.setattr(price_updater, "PRICE_SOURCE", "yfinance")
    s = session_factory()
    p = _product(s)
    s.add(PriceHistory(id="ph-1", product_id=p.id, price_date=TRADING_DAY, price_rappen=12345, currency="CHF",
                       source="yfinance", fetched_at=NOW))  # Altbestand ohne Symbol
    s.commit()
    _, outcome = price_updater.upsert_price_history(s, p, _point())
    assert outcome == "updated"
    assert _rows(s) == [(p.id, TRADING_DAY, 12345, "yfinance", "VT", "provider_response")]


@pytest.mark.parametrize("writer", ["_upsert_price", "_upsert_fx"])
def test_asset_class_writers_require_symbol_and_source(writer):
    import services.market_data.asset_class_price_backfill as b

    params = inspect.signature(getattr(b, writer)).parameters
    for name in ("symbol", "symbol_source"):
        assert params[name].kind is inspect.Parameter.KEYWORD_ONLY
        assert params[name].default is inspect.Parameter.empty, (writer, name)


@pytest.mark.parametrize("source,symbol,symbol_source", [
    ("daily:URTH", "FOREIGN-B", "provider_response"),
    ("daily:URTH", "URTH", None),
    ("backfill:GLD", None, "request_echo"),
    ("manual:GLD", "GLD", "request_echo"),  # Quelle ohne Symbolvorgabe: keine Bestaetigung
])
def test_upsert_price_refuses_and_writes_nothing(session_factory, source, symbol, symbol_source):
    from models.snapshots import AssetClassPriceHistory
    from services.market_data.aggregator import SymbolIdentityRefused
    from services.market_data.asset_class_price_backfill import _upsert_price

    s = session_factory()
    with pytest.raises(SymbolIdentityRefused):
        _upsert_price(s, asset_class="Aktien", price_date=TRADING_DAY, close_rappen=100, currency="USD",
                      source=source, overwrite=True, symbol=symbol, symbol_source=symbol_source)
    s.flush()
    assert s.query(AssetClassPriceHistory).count() == 0


def test_upsert_fx_refuses_a_foreign_rate_and_keeps_the_row(session_factory):
    from models.snapshots import AssetClassFxHistory
    from services.market_data.aggregator import SymbolIdentityRefused
    from services.market_data.asset_class_price_backfill import _upsert_fx

    s = session_factory()
    s.add(AssetClassFxHistory(id="fx-1", currency="USD", price_date=TRADING_DAY, rate_to_chf_x10000=7800,
                              source="daily:CHF=X", created_at=NOW, updated_at=NOW))
    s.commit()
    with pytest.raises(SymbolIdentityRefused):
        _upsert_fx(s, currency="USD", price_date=TRADING_DAY, rate_to_chf_x10000=10000, source="daily:CHF=X",
                   overwrite=True, symbol="URTH", symbol_source="provider_response", provider="yfinance",
                   fetched_at=NOW)
    assert s.get(AssetClassFxHistory, "fx-1").rate_to_chf_x10000 == 7800


# ---------------------------------------------------------------------------
# A1209b-03: nur ASCII wird gefaltet
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("canonical,reported", [
    ("IWDA.L", "\u0131WDA.L"),  # dotless i: upper() ergibt I
    ("FIX", "\ufb01X"),  # Ligatur fi: upper() ergibt FI
    ("SSX", "\xdfX"),  # scharfes s: upper() ergibt SS
    ("STOXX", "\u017fTOXX"),  # langes s: upper() ergibt S
    ("URTH", "URTH\xa0"),  # geschuetztes Leerzeichen: strip() entfernt es
    ("URTH", "\uff35RTH"),  # Vollbreite
])
def test_non_ascii_reply_is_never_folded_into_the_requested_symbol(canonical, reported):
    from services.market_data.aggregator import symbol_identity
    from services.market_data.base import response_symbol

    symbol, source = response_symbol(canonical, canonical, reported)
    assert (symbol, source) == (reported, "provider_response")
    assert symbol_identity(canonical, symbol) is False


@pytest.mark.parametrize("reported", ["URTH", "urth", " URTH ", "Urth"])
def test_ascii_reply_is_folded(reported):
    from services.market_data.base import response_symbol

    assert response_symbol("URTH", "URTH", reported) == ("URTH", "provider_response")


# ---------------------------------------------------------------------------
# A1209b-02: struktureller Waechter
# ---------------------------------------------------------------------------
#: Netzwerk- und Anbieterbibliotheken; ``yfinance`` und die Provider-Klassen nur
#: in den Provider-Modulen (Aufbau der Provider: ``provider_registry``).
_NETWORK_LIBS = {"yfinance", "requests", "httpx", "urllib3", "aiohttp", "curl_cffi", "http.client",
                 "urllib.request", "socket"}
_PROVIDER_DIR = "services/market_data/providers/"
#: Module, die Provider-Klassen bauen bzw. als Paket ausgeben (kein Kursabruf).
_PROVIDER_BUILDERS = {"services/market_data/provider_registry.py": "baut die konfigurierten Provider",
                      "services/market_data/__init__.py": "Paketausgabe der Provider-Klassen"}
#: (Datei, Funktion) mit yfinance ausserhalb der Provider, je mit Begruendung.
_YFINANCE_EXCEPTIONS = {
    ("services/jurisdiction/data_pipeline.py", "_fetch_pe_ticker_info"):
        "liest nur die KGV-Kennzahl (Ticker.info) fuer einen CMA-Kandidaten; kein Kurs, keine Kurstabelle",
}
#: Kurstabellen und ihre EINE Schreibfunktion (Datei, Funktion).
_TABLE_WRITERS = {
    "PriceHistory": {("price_updater.py", "upsert_price_history")},
    "AssetClassPriceHistory": {("services/market_data/asset_class_price_backfill.py", "_upsert_price")},
    "AssetClassFxHistory": {("services/market_data/asset_class_price_backfill.py", "_upsert_fx"),
                            # eingebettete amtliche SNB-Monatskurse (SHA256-gebunden), kein Anbieterabruf
                            ("services/market_data/asset_class_price_backfill.py", "import_snb_reference_fx")},
}
_VALUE_COLUMNS = {"price_rappen", "close_rappen", "raw_close_rappen", "rate_to_chf_x10000"}
_GATED_WRITERS = {"upsert_price_history": ("confirmed_price_identity", ()),
                  "_upsert_price": ("confirm_identity", ("symbol", "symbol_source")),
                  "_upsert_fx": ("confirm_identity", ("symbol", "symbol_source"))}
_TABLE_NAMES = ("price_history", "asset_class_price_history", "asset_class_fx_history")


def _product_sources(backend=BACKEND):
    paths = [*(backend / "services").rglob("*.py"), *(backend / "routers").rglob("*.py"),
             *(backend / "core").rglob("*.py"), *backend.glob("*.py")]
    for path in sorted(paths):
        if "__pycache__" in path.parts:
            continue
        yield path.relative_to(backend).as_posix(), ast.parse(path.read_text(encoding="utf-8-sig"))


def _imported_modules(tree, rel):
    """Alle importierten Module (Modulebene, funktionslokal, relativ aufgeloest,
    ``importlib.import_module``/``__import__`` mit Literal)."""
    package = rel.rsplit("/", 1)[0].replace("/", ".") if "/" in rel else ""
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield node.lineno, alias.name
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base = package.split(".")[: len(package.split(".")) - node.level + 1]
                module = ".".join([*base, *([node.module] if node.module else [])])
            else:
                module = node.module or ""
            yield node.lineno, module
            for alias in node.names:
                yield node.lineno, f"{module}.{alias.name}"
        elif isinstance(node, ast.Call):
            fn = node.func
            name = fn.attr if isinstance(fn, ast.Attribute) else getattr(fn, "id", None)
            if name in {"import_module", "__import__"} and node.args and isinstance(node.args[0], ast.Constant):
                yield node.lineno, str(node.args[0].value)


def _is_network(module):
    return any(module == lib or module.startswith(lib + ".") for lib in _NETWORK_LIBS)


def _is_provider(module):
    return module.startswith("services.market_data.providers") or module == "services.twelvedata_client"


def _price_module(tree):
    """Modul, das Kurstabellen, Kursschreiber oder Anbieterbalken anfasst."""
    names = {*_TABLE_WRITERS, *_GATED_WRITERS, "MarketDataAggregator", "get_eod", "get_history",
             "fetch_latest_prices_via_aggregator", "build_default_aggregator", "build_provider_aggregator"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and node.id in names:
            return True
        if isinstance(node, ast.Attribute) and node.attr in names:
            return True
        if isinstance(node, ast.alias) and node.name.rsplit(".", 1)[-1] in names:
            return True
    return False


def network_import_violations(sources):
    bad = []
    for rel, tree in sources:
        if rel.startswith(_PROVIDER_DIR):
            continue
        price_module = _price_module(tree)
        owner = _enclosing(tree)
        lines = {getattr(n, "lineno", None): owner.get(id(n)) for n in ast.walk(tree)
                 if isinstance(n, (ast.Import, ast.ImportFrom, ast.Call))}
        for line, module in _imported_modules(tree, rel):
            if module == "yfinance" or module.startswith("yfinance."):
                if (rel, lines.get(line)) not in _YFINANCE_EXCEPTIONS:
                    bad.append(f"{rel}:{line} {module}")  # ueberall ausser in den Providern
            elif _is_provider(module) and rel not in _PROVIDER_BUILDERS:
                bad.append(f"{rel}:{line} {module}")
            elif price_module and _is_network(module):
                bad.append(f"{rel}:{line} {module}")
    return sorted(set(bad))


def _functions(tree):
    for fn in ast.walk(tree):
        if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            yield fn


def _enclosing(tree):
    """id(Knoten) -> Name der innersten umschliessenden Funktion."""
    owner = {}

    def visit(node, current):
        for child in ast.iter_child_nodes(node):
            inner = child.name if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)) else current
            owner[id(child)] = inner
            visit(child, inner)

    visit(tree, None)
    return owner


def table_write_violations(sources):
    bad = []
    allowed = {(rel, fn) for sites in _TABLE_WRITERS.values() for rel, fn in sites}
    for rel, tree in sources:
        owner = _enclosing(tree)
        for node in ast.walk(tree):
            where = (rel, owner.get(id(node)))
            if isinstance(node, ast.Call):
                fn = node.func
                name = fn.attr if isinstance(fn, ast.Attribute) else getattr(fn, "id", None)
                if name in _TABLE_WRITERS and where not in _TABLE_WRITERS[name]:
                    bad.append(f"{rel}:{node.lineno} {name}(...) in {where[1]}")
                if name in {"insert", "update", "bulk_insert_mappings", "bulk_save_objects", "merge"} and any(
                        isinstance(a, (ast.Name, ast.Attribute)) and getattr(a, "id", getattr(a, "attr", None))
                        in _TABLE_WRITERS for a in node.args):
                    bad.append(f"{rel}:{node.lineno} {name}(<Kurstabelle>) in {where[1]}")
                if name == "setattr" and where not in allowed and len(node.args) >= 2 and isinstance(
                        node.args[1], ast.Constant) and node.args[1].value in _VALUE_COLUMNS:
                    bad.append(f"{rel}:{node.lineno} setattr({node.args[1].value}) in {where[1]}")
            elif isinstance(node, (ast.Assign, ast.AugAssign, ast.AnnAssign)):
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                for t in targets:
                    if isinstance(t, ast.Attribute) and t.attr in _VALUE_COLUMNS and where not in allowed:
                        bad.append(f"{rel}:{node.lineno} .{t.attr} = ... in {where[1]}")
            elif isinstance(node, ast.Constant) and isinstance(node.value, str):
                text = " ".join(node.value.lower().split())
                if any(f"{verb} {table}" in text for verb in ("insert into", "update", "replace into")
                       for table in _TABLE_NAMES):
                    bad.append(f"{rel}:{node.lineno} SQL auf Kurstabelle in {where[1]}")
    return sorted(set(bad))


def _called_name(node):
    fn = node.func
    return fn.attr if isinstance(fn, ast.Attribute) else getattr(fn, "id", None)


def _getattr_target(node):
    """``getattr(x, 'name')`` -> ``'name'``; berechneter Name -> ``<dynamisch>``;
    kein getattr -> ``None``."""
    if isinstance(node, ast.Call) and getattr(node.func, "id", None) == "getattr" and len(node.args) >= 2:
        target = node.args[1]
        return target.value if isinstance(target, ast.Constant) else "<dynamisch>"
    return None


def writer_call_violations(sources):
    """Jeder Aufruf einer geprueften Schreibfunktion uebergibt Symbol und
    Symbolherkunft (Schluesselwort) -- auch ueber einen Alias oder ``getattr``.
    In Kursmodulen ist ein Aufruf ueber einen berechneten Namen verboten."""
    bad = []
    for rel, tree in sources:
        price_module = _price_module(tree)
        aliases = {}
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
                v = node.value
                name = _getattr_target(v) or (v.attr if isinstance(v, ast.Attribute) else getattr(v, "id", None))
                if name in _GATED_WRITERS or name == "<dynamisch>":
                    aliases[node.targets[0].id] = name
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            name = _getattr_target(node.func) or aliases.get(_called_name(node), _called_name(node))
            if name == "<dynamisch>":
                if price_module:
                    bad.append(f"{rel}:{node.lineno} Aufruf ueber berechneten Namen")
                continue
            if name not in _GATED_WRITERS:
                continue
            given = {k.arg for k in node.keywords}
            if None in given:
                continue  # **kwargs: die Signatur erzwingt die Pflichtfelder zur Laufzeit
            missing = [k for k in _GATED_WRITERS[name][1] if k not in given]
            if missing:
                bad.append(f"{rel}:{node.lineno} {name} ohne {', '.join(missing)}")
    return sorted(set(bad))


def test_network_and_provider_imports_only_in_provider_modules():
    assert network_import_violations(_product_sources()) == []


def test_every_exception_of_the_guard_is_still_needed():
    sources = dict(_product_sources())
    for rel, fn_name in _YFINANCE_EXCEPTIONS:
        (fn,) = [f for f in _functions(sources[rel]) if f.name == fn_name]
        assert any(m == "yfinance" for _l, m in _imported_modules(fn, rel)), (rel, fn_name)
        assert not _price_module(fn), (rel, fn_name)
    for rel in _PROVIDER_BUILDERS:
        assert any(_is_provider(m) for _l, m in _imported_modules(sources[rel], rel)), rel
    for name, sites in _TABLE_WRITERS.items():
        for rel, fn_name in sites:
            (fn,) = [f for f in _functions(sources[rel]) if f.name == fn_name]
            assert name in {_called_name(n) for n in ast.walk(fn) if isinstance(n, ast.Call)}, (rel, fn_name)


def test_price_tables_are_written_only_by_their_one_write_function():
    assert table_write_violations(_product_sources()) == []


def test_every_call_of_a_price_writer_passes_symbol_and_source():
    assert writer_call_violations(_product_sources()) == []


def test_each_write_function_runs_the_one_identity_check():
    import price_updater
    import services.market_data.asset_class_price_backfill as b

    for fn in (price_updater.upsert_price_history, b._upsert_price, b._upsert_fx):
        gate = _GATED_WRITERS[fn.__name__][0]
        calls = {_called_name(n) for n in ast.walk(ast.parse(textwrap.dedent(inspect.getsource(fn))))
                 if isinstance(n, ast.Call)}
        assert gate in calls, fn.__name__
    assert "confirm_identity(" in inspect.getsource(price_updater.confirmed_price_identity)
    from services.market_data import aggregator

    assert "symbol_identity(" in inspect.getsource(aggregator.confirm_identity)
    assert "confirm_identity(" in inspect.getsource(aggregator.identity_refusal)


def test_the_old_fetch_code_is_gone():
    import price_updater

    for name in ("fetch_latest_price", "fetch_stooq_price", "_fetch_yfinance_symbol_points",
                 "_fetch_stooq_symbol_points", "_fetch_twelvedata_symbol_points", "_fetch_aggregator_symbol_points",
                 "_download_frame_for_symbol", "_latest_close_point_from_frame", "_stooq_symbol",
                 "_retry_backoff_seconds", "yf"):
        assert not hasattr(price_updater, name), name
    assert not (BACKEND / "services" / "twelvedata_client.py").exists()


# Mutanten des Pruefers (H-388 M1-M3) und Kontrolle M0 -- als Quelltext in die
# echte Datei eingesetzt; der Waechter muss jeden melden.
_ANCHOR = "def _default_aggregator():"
_MUTANTS = {
    "M0_direkt": ("def _refresh_plain(db, aggregator):\n    bar = aggregator.get_eod('URTH', date.today())\n"
                  "    return _upsert_price(db, asset_class='x', price_date=bar.date.isoformat(), close_rappen=1,"
                  " currency='USD', source='daily:URTH', overwrite=True)\n\n\n"),
    "M1_getattr": ("def _refresh_extra(db, aggregator):\n    fetch = getattr(aggregator, 'get_' + 'eod')\n"
                   "    bar = fetch('URTH', date.today())\n"
                   "    return _upsert_price(db, asset_class='x', price_date=bar.date.isoformat(), close_rappen=1,"
                   " currency='USD', source='daily:URTH', overwrite=True)\n\n\n"),
    "M2_alias": ("def _refresh_alias(db, aggregator):\n    read = aggregator.get_history\n"
                 "    bars = read('URTH', date(2026, 1, 1), date(2026, 12, 31))\n"
                 "    return [_upsert_price(db, asset_class='x', price_date=b.date.isoformat(), close_rappen=1,"
                 " currency='USD', source='daily:URTH', overwrite=True) for b in bars]\n\n\n"),
    "M3_yfinance": ("def _refresh_yf(db, sym):\n    import yfinance as yf\n"
                    "    df = yf.Ticker(sym).history(period='5d')\n"
                    "    return _upsert_price(db, asset_class='x', price_date='2026-12-30',"
                    " close_rappen=int(df['Close'].iloc[-1]*100), currency='USD', source='daily:'+sym,"
                    " overwrite=True, symbol=sym, symbol_source='provider_response')\n\n\n"),
    "M4_writer_alias": ("def _refresh_w(db, bar):\n    write = getattr(__import__('services.market_data."
                        "asset_class_price_backfill'), '_upsert_' + 'price')\n    return write(db)\n\n\n"),
    "M5_orm_direkt": ("def _refresh_orm(db, bar):\n    from models.snapshots import AssetClassPriceHistory\n"
                      "    db.add(AssetClassPriceHistory(asset_class='x', price_date='2026-12-30', close_rappen=1))\n\n\n"),
    "M6_sql": ("def _refresh_sql(db):\n    db.execute(text('INSERT INTO asset_class_price_history (id) VALUES (1)'))\n\n\n"),
    "M7_importlib": ("def _refresh_dyn(db):\n    import importlib\n    yf = importlib.import_module('yfinance')\n"
                     "    return yf\n\n\n"),
    "M8_urlopen": ("def _refresh_net(db):\n    from urllib.request import urlopen\n"
                   "    return urlopen('https://stooq.com/q/l/?s=urth.us')\n\n\n"),
}


def _mutated_sources(code):
    rel = "services/market_data_daily_refresh.py"
    text = (BACKEND / rel).read_text(encoding="utf-8")
    assert text.count(_ANCHOR) == 1
    mutated = text.replace(_ANCHOR, code + _ANCHOR)
    return [(r, ast.parse(mutated) if r == rel else t) for r, t in _product_sources()]


@pytest.mark.parametrize("mutant", sorted(_MUTANTS))
def test_the_guard_reports_every_bypass(mutant):
    sources = _mutated_sources(_MUTANTS[mutant])
    found = network_import_violations(sources) + table_write_violations(sources) + writer_call_violations(sources)
    assert found, mutant
    assert all("services/market_data_daily_refresh.py" in f for f in found), found
