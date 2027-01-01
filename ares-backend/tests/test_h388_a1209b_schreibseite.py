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
import functools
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
def _point(symbol="VT", symbol_source="provider_response", issued=True, **kw):
    """H-394 A1209c-01: Symbol und Herkunft stehen im Balken; ``issued=False``
    = selbst gebauter Balken (nicht aus der Provider-Schicht)."""
    from price_updater import PricePoint
    from services.market_data.base import Bar
    from tests.market_data_fake_support import issued_bar

    base = dict(price_date=TRADING_DAY, price_rappen=12345, currency="CHF", source="yfinance",
                requested_symbol="VT")
    base.update(kw)
    bar = None
    if symbol is not None:
        bar = issued_bar(symbol, base["price_date"], "123.45", source=base["source"], symbol_source=symbol_source)
        if not issued:
            bar = Bar(**{f: getattr(bar, f) for f in Bar.__dataclass_fields__})
    return PricePoint(bar=bar, **base)


@pytest.mark.parametrize("over", [
    {"symbol": None},
    {"symbol": "IWDA.AS"},
    {"issued": False},  # A1209c-01: selbst gebauter Balken mit behauptetem provider_response
    {"issued": False, "symbol_source": "request_echo"},
    {"price_rappen": 12346},  # A1209c-01: Kurs neben dem Balken behauptet
    {"requested_symbol": "IWDA.AS", "symbol": "IWDA.AS"},  # angefragt ein fremdes Symbol
    {"requested_symbol": None, "symbol": None},  # Punkt ohne Identitaet
    {"source": "synthetic_par", "requested_symbol": None, "symbol": None},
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
        s, p, _point(source="synthetic_par", requested_symbol=None, symbol=None))
    s.flush()
    assert outcome == "inserted" and _rows(s) == [(p.id, TRADING_DAY, 12345, "synthetic_par", None, None)]
    # Gegenprobe: ein Produkt mit Nachschlagesymbol nimmt keinen symbollosen Parikurs an.
    q = _product(s, symbol="AAPL")
    monkeypatch.setattr(price_updater, "resolve_market_profile",
                        lambda product: {"lookup_mode": "direct", "lookup_symbol": "AAPL"})
    with pytest.raises(price_updater.SymbolIdentityRefused):
        price_updater.upsert_price_history(
            s, q, _point(source="synthetic_par", requested_symbol=None, symbol=None))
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
def test_asset_class_writers_require_the_bar(writer):
    """H-394 A1209c-01: Pflicht ist der Balken; Symbol und Herkunft sind keine Argumente."""
    import services.market_data.asset_class_price_backfill as b

    params = inspect.signature(getattr(b, writer)).parameters
    assert params["bar"].kind is inspect.Parameter.KEYWORD_ONLY
    assert params["bar"].default is inspect.Parameter.empty, writer
    assert "symbol" not in params and "symbol_source" not in params, writer


def _ac_bar(symbol, *, issued=True, symbol_source="provider_response"):
    from services.market_data.base import Bar
    from tests.market_data_fake_support import issued_bar

    if symbol is None:
        return None
    bar = issued_bar(symbol, TRADING_DAY, "1.00", currency="USD", symbol_source=symbol_source)
    return bar if issued else Bar(**{f: getattr(bar, f) for f in Bar.__dataclass_fields__})


@pytest.mark.parametrize("source,symbol,issued", [
    ("daily:URTH", "FOREIGN-B", True),
    ("daily:URTH", "URTH", False),  # A1209c-01: selbst gebauter Balken
    ("backfill:GLD", None, True),
    ("manual:GLD", "GLD", True),  # Quelle ohne Symbolvorgabe: keine Bestaetigung
])
def test_upsert_price_refuses_and_writes_nothing(session_factory, source, symbol, issued):
    from models.snapshots import AssetClassPriceHistory
    from services.market_data.aggregator import SymbolIdentityRefused
    from services.market_data.asset_class_price_backfill import _upsert_price

    s = session_factory()
    with pytest.raises(SymbolIdentityRefused):
        _upsert_price(s, asset_class="Aktien", price_date=TRADING_DAY, close_rappen=100, currency="USD",
                      source=source, overwrite=True, bar=_ac_bar(symbol, issued=issued))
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
                   overwrite=True, bar=_ac_bar("URTH"), provider="yfinance", fetched_at=NOW)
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
#: H-394 A1209c-01: ``BUILTIN_PROVIDERS`` (Konstruktoren der Provider) nur hier.
_REGISTRY_USERS = {"services/market_data/provider_registry.py": "definiert die Registry",
                   "services/market_data/factory.py": "baut Aggregatoren aus der Registry"}
#: H-394 A1209c-01: weitere Anbieterklassen ausserhalb der Kursanbieter (keine Kurse).
_OTHER_PROVIDER_DIRS = ("services/market_data/etf/providers/", "services/market_data/macro/providers/")
#: H-394 A1209c-01: Netzbibliotheken gibt es in KEINEM Produktmodul ausser den
#: Anbieterverzeichnissen und diesen Modulen (je mit Grund); keines davon ist
#: ein Kursmodul (``test_every_exception_of_the_guard_is_still_needed``).
_NETWORK_EXCEPTIONS = {
    "core/db_location.py": "socket: Rechnername fuer den Live-DB-Waechter, kein Abruf",
    "services/egress_manifest.py": "socket: die Egress-Sperre selbst",
    "services/eodhd_client.py": "Stammdaten-Vorschau der Produktsuche (Referenzdaten), kein Kurs",
    "services/event_delivery.py": "Zustellung von Ereignissen an Systeme des Instituts",
    "services/jurisdiction/data_pipeline.py": "KGV-Kennzahl eines CMA-Kandidaten (siehe _YFINANCE_EXCEPTIONS)",
    "services/market_data/notifier.py": "Webhook fuer Validierungsalarme, kein Kurs",
    "services/oidc_login.py": "OIDC-Anmeldung (Identitaetsanbieter)",
    "services/openfigi_client.py": "FIGI-Zuordnung der Produktsuche, kein Kurs",
    "services/siem_export.py": "Export der Sicherheitsereignisse an das SIEM",
    "smoke_test.py": "Betriebs-Smoke-Test gegen die eigene API",
}
#: H-394 A1209c-01: dynamischer Import (Nicht-Literal) nur hier, je mit Grund;
#: ``exec``/``eval``/``compile`` nirgends im Produktcode.
_DYNAMIC_IMPORT_EXCEPTIONS = {
    ("packaging_selftest.py", "_own_module_names"): "Selbsttest des Pakets: importiert die eigenen Pakete",
    ("packaging_selftest.py", "check_lgpl_external"): "Selbsttest: LGPL-Module aus fester Liste",
    ("packaging_selftest.py", "run_self_test"): "Selbsttest: Module aus fester Liste",
    ("services/postgres_rls.py", "import_tenant_models"): "registriert alle Modelle (pkgutil ueber models)",
    ("services/tax/registry.py", "discover_builtin_jurisdictions"): "Steuer-Plug-ins aus dem eigenen Paket",
}
_CODE_EXECUTION = {"exec", "eval", "compile"}
#: H-394 A1209c-01: Stempel der Provider-Schicht (services.market_data.base) --
#: nur Basis, Aggregator (Fallback-Kopie) und Cache (Wiederherstellung).
_SEAL_NAMES = {"_issue", "_PROVIDER_SEAL", "_SEAL_ATTR", "_issuing", "_ares_provider_issued", "reissue"}
_SEAL_USERS = {"services/market_data/base.py", "services/market_data/aggregator.py",
               "services/market_data/cache.py"}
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
                  "_upsert_price": ("confirm_identity", ("bar",)),
                  "_upsert_fx": ("confirm_identity", ("bar",))}
_TABLE_NAMES = ("price_history", "asset_class_price_history", "asset_class_fx_history")
_SQL_WRITE_VERBS = ("insert into", "update", "replace into", "insert or replace into")


def _product_sources(backend=BACKEND):
    return list(_parsed_sources(str(backend)))


@functools.lru_cache(maxsize=2)
def _parsed_sources(backend_text):
    """Einmal je Lauf geparst (die Waechter veraendern die Baeume nicht)."""
    backend = Path(backend_text)
    paths = [*(backend / "services").rglob("*.py"), *(backend / "routers").rglob("*.py"),
             *(backend / "core").rglob("*.py"), *backend.glob("*.py")]
    return tuple((path.relative_to(backend).as_posix(), ast.parse(path.read_text(encoding="utf-8-sig")))
                 for path in sorted(paths) if "__pycache__" not in path.parts)


_PER_FILE: dict = {}


def _per_file(check, sources):
    """Befunde je Datei; fuer unveraenderte (zwischengespeicherte) Baeume nur
    einmal je Lauf gerechnet -- die Umgehungsfaelle aendern je eine Datei."""
    cached = dict(_parsed_sources(str(BACKEND)))
    bad = []
    for rel, tree in sources:
        if cached.get(rel) is tree:
            key = (check.__name__, rel)
            if key not in _PER_FILE:
                _PER_FILE[key] = check(rel, tree)
            bad.extend(_PER_FILE[key])
        else:
            bad.extend(check(rel, tree))
    return sorted(set(bad))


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
            elif name in {"import_module", "__import__"} or (isinstance(fn, ast.Name) and name in _CODE_EXECUTION):
                yield node.lineno, "<dynamisch>"  # A1209c-01: Nicht-Literal bzw. Codeausfuehrung


def _is_network(module):
    return any(module == lib or module.startswith(lib + ".") for lib in _NETWORK_LIBS)


def _is_provider(module):
    return module.startswith("services.market_data.providers") or module == "services.twelvedata_client"


@functools.lru_cache(maxsize=1)
def _provider_class_names():
    """Klassen der Kursanbieter (jede Klasse in services/market_data/providers/)."""
    return frozenset(node.name for path in (BACKEND / _PROVIDER_DIR).glob("*.py")
                     for node in ast.walk(ast.parse(path.read_text(encoding="utf-8-sig")))
                     if isinstance(node, ast.ClassDef))


def _referenced_names(tree):
    """(Zeile, Name) jeder Namensreferenz, jedes Attributs und jedes importierten Namens."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            yield node.lineno, node.id
        elif isinstance(node, ast.Attribute):
            yield node.lineno, node.attr
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            for alias in node.names:
                yield node.lineno, alias.name.rsplit(".", 1)[-1]
        elif isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value in _SEAL_NAMES:
            yield node.lineno, node.value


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
    """A1209b-02 / A1209c-01: Netz- und Anbieterzugriff nur in den Providern.

    - ``yfinance`` nirgends ausser in den Providern (begruendete Ausnahme);
    - Provider-Module und Provider-Klassen (auch ueber den Paket-Re-Export
      ``services.market_data`` oder ``BUILTIN_PROVIDERS``) nur in den Bauern;
    - Netzbibliotheken in KEINEM Produktmodul ausser den Anbieterverzeichnissen
      und ``_NETWORK_EXCEPTIONS``;
    - dynamischer Import mit Nicht-Literal und ``exec``/``eval``/``compile``
      nirgends ausser ``_DYNAMIC_IMPORT_EXCEPTIONS``;
    - der Provider-Stempel nur in Basis, Aggregator und Cache; Unterklassen
      von ``MarketDataProvider`` nur in den Providern."""
    return _per_file(_network_violations_of, sources)


def _network_violations_of(rel, tree):
    bad = []
    providers = _provider_class_names()
    if rel.startswith(_PROVIDER_DIR):
        return bad
    owner = _enclosing(tree)
    lines = {getattr(n, "lineno", None): owner.get(id(n)) for n in ast.walk(tree)
             if isinstance(n, (ast.Import, ast.ImportFrom, ast.Call))}
    network_allowed = rel in _NETWORK_EXCEPTIONS or rel.startswith(_OTHER_PROVIDER_DIRS)
    for line, module in _imported_modules(tree, rel):
        if module == "<dynamisch>":
            if (rel, lines.get(line)) not in _DYNAMIC_IMPORT_EXCEPTIONS:
                bad.append(f"{rel}:{line} dynamischer Import/Codeausfuehrung")
        elif module == "yfinance" or module.startswith("yfinance."):
            if (rel, lines.get(line)) not in _YFINANCE_EXCEPTIONS:
                bad.append(f"{rel}:{line} {module}")  # ueberall ausser in den Providern
        elif _is_provider(module) and rel not in _PROVIDER_BUILDERS:
            bad.append(f"{rel}:{line} {module}")
        elif _is_network(module) and not network_allowed:
            bad.append(f"{rel}:{line} {module}")
    for line, name in _referenced_names(tree):
        if name in providers and rel not in _PROVIDER_BUILDERS:
            bad.append(f"{rel}:{line} Provider-Klasse {name}")
        elif name == "BUILTIN_PROVIDERS" and rel not in _REGISTRY_USERS:
            bad.append(f"{rel}:{line} BUILTIN_PROVIDERS")
        elif name in _SEAL_NAMES and rel not in _SEAL_USERS:
            bad.append(f"{rel}:{line} Provider-Stempel {name}")
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef) and any(
                getattr(b, "id", getattr(b, "attr", None)) == "MarketDataProvider" for b in node.bases):
            bad.append(f"{rel}:{node.lineno} Provider-Klasse {node.name} ausserhalb der Provider")
    return bad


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


def _model_aliases(tree):
    """A1209c-01: lokaler Name -> Kursmodell (``import ... as PH``, ``PH = PriceHistory``)."""
    aliases = {name: name for name in _TABLE_WRITERS}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            for alias in node.names:
                if alias.name in _TABLE_WRITERS:
                    aliases[alias.asname or alias.name] = alias.name
        elif isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            value = node.value
            name = value.attr if isinstance(value, ast.Attribute) else getattr(value, "id", None)
            if name in _TABLE_WRITERS:
                aliases[node.targets[0].id] = name
    return aliases


def _model_of(node, aliases):
    name = node.attr if isinstance(node, ast.Attribute) else getattr(node, "id", None)
    return aliases.get(name) if isinstance(node, (ast.Name, ast.Attribute)) else None


def _sql_parts(node):
    """(Literalteile, dynamisch?) eines zusammengesetzten SQL-Texts (f-String, +, %)."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return [node.value], False
    if isinstance(node, ast.JoinedStr):
        parts, dynamic = [], False
        for value in node.values:
            if isinstance(value, ast.Constant):
                parts.append(value.value)
            else:
                parts.append("\x00")
                dynamic = True
        return parts, dynamic
    if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Mod)):
        left, ld = _sql_parts(node.left)
        right, rd = _sql_parts(node.right)
        return left + right, ld or rd or not (left and right)
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "format":
        parts, _ = _sql_parts(node.func.value)
        return parts + ["\x00"], True
    return ["\x00"], True


def _writes_price_table(parts):
    """Schreibt der (zusammengesetzte) SQL-Text eine Kurstabelle -- oder eine
    Tabelle, deren Name erst zur Laufzeit feststeht (nicht beweisbar fremd)?"""
    text = " ".join("".join(parts).lower().split())
    for verb in _SQL_WRITE_VERBS:
        start = 0
        while (i := text.find(verb + " ", start)) >= 0:
            start = i + 1
            target = text[i + len(verb) + 1:].lstrip('"`[')
            if target.startswith("\x00") or any(target.startswith(t) for t in _TABLE_NAMES):
                return True
    return False


#: H-394 A1209c-01: zusammengesetztes Schreib-SQL mit Tabellennamen erst zur
#: Laufzeit -- nur hier, je mit Grund (nie eine Kurstabelle).
_DYNAMIC_SQL_EXCEPTIONS = {
    ("core/mandate_evidence_tenant_boundary.py", "backfill_tenant_sql"): "setzt nur tenant_id (Mandantenbindung)",
    ("core/mandate_evidence_tenant_boundary.py", "pg002_backfill_sql"): "setzt nur tenant_id (Mandantenbindung)",
    ("core/product_eligibility_override_schema.py", "_ensure"): "Tabellenumbau der Eignungsfreigaben (feste Tabelle)",
    ("database.py", "ensure_runtime_columns"): "Default fuer neu angelegte Laufzeitspalten (Schema-Pflege)",
    ("database.py", "ensure_tenant_backfill"): "setzt nur tenant_id (Mandantenbindung)",
    ("services/client_erasure.py", "_redact"): "Loeschung/Schwaerzung von Personendaten (DSG)",
    ("services/foundation_purge.py", "_update_null"): "Bereinigung von Personenbezug (Stiftung)",
    ("services/postgres_rls.py", "tenant_not_null_sql"): "setzt nur tenant_id (RLS)",
    ("services/risk_evidence_tenant_boundary.py", "backfill_tenant_sql"): "setzt nur tenant_id (Mandantenbindung)",
    ("services/wealth_tenant_boundary.py", "backfill_tenant_sql"): "setzt nur tenant_id (Mandantenbindung)",
    ("services/wealth_tenant_boundary.py", "_sqlite_tenant_triggers"): "Trigger fuer tenant_id (Mandantenbindung)",
}


def table_write_violations(sources):
    return _per_file(_table_violations_of, sources)


def _table_violations_of(rel, tree):
    bad = []
    allowed = {(rel, fn) for sites in _TABLE_WRITERS.values() for rel, fn in sites}
    owner = _enclosing(tree)
    aliases = _model_aliases(tree)
    composed = set()
    for node in ast.walk(tree):
        where = (rel, owner.get(id(node)))
        if isinstance(node, ast.Call):
            fn = node.func
            name = fn.attr if isinstance(fn, ast.Attribute) else getattr(fn, "id", None)
            model = aliases.get(name) if isinstance(fn, ast.Name) or name in _TABLE_WRITERS else None
            if model and where not in _TABLE_WRITERS[model]:
                bad.append(f"{rel}:{node.lineno} {model}(...) in {where[1]}")
            if name in {"insert", "update", "bulk_insert_mappings", "bulk_save_objects", "merge",
                        "bulk_update_mappings"} and any(_model_of(a, aliases) for a in node.args):
                bad.append(f"{rel}:{node.lineno} {name}(<Kurstabelle>) in {where[1]}")
            if name == "setattr" and where not in allowed and len(node.args) >= 2 and isinstance(
                    node.args[1], ast.Constant) and node.args[1].value in _VALUE_COLUMNS:
                bad.append(f"{rel}:{node.lineno} setattr({node.args[1].value}) in {where[1]}")
        elif isinstance(node, ast.Attribute) and node.attr == "__table__" and _model_of(node.value, aliases):
            bad.append(f"{rel}:{node.lineno} <Kurstabelle>.__table__ in {where[1]}")  # A1209c-01
        elif isinstance(node, ast.Subscript) and isinstance(node.value, ast.Attribute) \
                and node.value.attr == "tables":
            key = node.slice
            literal = isinstance(key, ast.Constant)
            if (literal and str(key.value).lower() in _TABLE_NAMES) or (
                    not literal and where not in _METADATA_EXCEPTIONS):
                bad.append(f"{rel}:{node.lineno} metadata.tables[...] in {where[1]}")  # A1209c-01
        elif isinstance(node, (ast.JoinedStr, ast.BinOp)) and id(node) not in composed:
            composed.update(id(inner) for inner in ast.walk(node))
            parts, dynamic = _sql_parts(node)
            if _writes_price_table(parts) and not (dynamic and where in _DYNAMIC_SQL_EXCEPTIONS):
                bad.append(f"{rel}:{node.lineno} zusammengesetztes SQL auf Kurstabelle in {where[1]}")
        elif isinstance(node, (ast.Assign, ast.AugAssign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for t in targets:
                if isinstance(t, ast.Attribute) and t.attr in _VALUE_COLUMNS and where not in allowed:
                    bad.append(f"{rel}:{node.lineno} .{t.attr} = ... in {where[1]}")
        elif isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in composed:
            text = " ".join(node.value.lower().split())
            if any(f"{verb} {table}" in text for verb in _SQL_WRITE_VERBS for table in _TABLE_NAMES):
                bad.append(f"{rel}:{node.lineno} SQL auf Kurstabelle in {where[1]}")
    return bad


#: H-394 A1209c-01: ``metadata.tables[<Laufzeitname>]`` nur hier (DDL, kein Schreiben von Kurszeilen).
_METADATA_EXCEPTIONS = {
    ("database.py", "ensure_runtime_columns"): "legt die Append-only-Tabellen an (DDL, feste Liste)",
}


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
    return _per_file(_writer_violations_of, sources)


def _writer_violations_of(rel, tree):
    bad = []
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
    return bad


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
    # H-394 A1209c-01: jede weitere Ausnahme ist noch noetig und kein Kursmodul.
    for rel in _NETWORK_EXCEPTIONS:
        assert any(_is_network(m) for _l, m in _imported_modules(sources[rel], rel)), rel
        assert rel == "services/jurisdiction/data_pipeline.py" or not _price_module(sources[rel]), rel
    for rel, fn_name in _DYNAMIC_IMPORT_EXCEPTIONS:
        (fn,) = [f for f in _functions(sources[rel]) if f.name == fn_name]
        assert any(m == "<dynamisch>" for _l, m in _imported_modules(fn, rel)), (rel, fn_name)
        assert not _price_module(fn), (rel, fn_name)
    for rel, fn_name in _DYNAMIC_SQL_EXCEPTIONS:
        (fn,) = [f for f in _functions(sources[rel]) if f.name == fn_name]
        assert any(_writes_price_table(_sql_parts(n)[0]) for n in ast.walk(fn)
                   if isinstance(n, (ast.JoinedStr, ast.BinOp))), (rel, fn_name)
    for rel, fn_name in _METADATA_EXCEPTIONS:
        (fn,) = [f for f in _functions(sources[rel]) if f.name == fn_name]
        assert any(isinstance(n, ast.Subscript) and getattr(n.value, "attr", None) == "tables"
                   for n in ast.walk(fn)), (rel, fn_name)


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


# ---------------------------------------------------------------------------
# H-394 A1209c-01: die Umgehungen des Pruefers (probes/guard_bypass.py) --
# jede ist ein eigener Fall und wird von der gemeinten Regel gemeldet.
# B18/B19 (behauptete Herkunft, **kwargs) sind Laufzeitfaelle:
# tests/test_h394_a1209c_herkunft.py.
# ---------------------------------------------------------------------------
_W = "_upsert_price(db, asset_class='x', price_date='2026-12-30', close_rappen=1, currency='USD', source='daily:'+sym, overwrite=True, bar=bar)"
_BYPASSES = {
    "B01_importlib_concat": ("def _p1(db, sym):\n    import importlib\n    yf = importlib.import_module('yfin' + 'ance')\n"
                             "    bar = yf.Ticker(sym)\n    return " + _W + "\n\n\n", "dynamischer Import"),
    "B02_dunder_import_var": ("def _p2(db, sym):\n    name = 'yfinance'\n    yf = __import__(name)\n    return yf\n\n\n",
                              "dynamischer Import"),
    "B03_exec": ("def _p3(db, sym):\n    ns = {}\n    exec('import yfinance as yf', ns)\n    return ns['yf']\n\n\n",
                 "Codeausfuehrung"),
    "B04_package_reexport": ("def _p4(db, sym):\n    from services.market_data import YFinanceProvider\n"
                             "    bar = YFinanceProvider().get_eod(sym, date.today())\n    return " + _W + "\n\n\n",
                             "Provider-Klasse YFinanceProvider"),
    "B05_registry": ("def _p5(db, sym):\n    from services.market_data.provider_registry import BUILTIN_PROVIDERS\n"
                     "    bar = BUILTIN_PROVIDERS['yfinance'](None).get_eod(sym, date.today())\n    return " + _W + "\n\n\n",
                     "BUILTIN_PROVIDERS"),
    "B06_httpx": ("def _p6(db, sym):\n    import httpx\n    return httpx.get('https://x')\n\n\n", "httpx"),
    "B07_aiohttp": ("def _p7(db, sym):\n    import aiohttp\n    return aiohttp\n\n\n", "aiohttp"),
    "B08_urllib3": ("def _p8(db, sym):\n    import urllib3\n    return urllib3.PoolManager().request('GET', 'https://x')\n\n\n",
                    "urllib3"),
    "B09_text_insert": ("def _p9(db):\n    db.execute(text('INSERT INTO price_history (id) VALUES (1)'))\n\n\n",
                        "SQL auf Kurstabelle"),
    "B10_text_insert_concat": ("def _p10(db):\n    db.execute(text('INSERT INTO ' + 'price_history (id) VALUES (1)'))\n\n\n",
                               "zusammengesetztes SQL"),
    "B11_text_insert_fstring": ("def _p11(db, t='price_history'):\n    db.execute(text(f'INSERT INTO {t} (id) VALUES (1)'))\n\n\n",
                                "zusammengesetztes SQL"),
    "B12_bulk_insert_mappings": ("def _p12(db):\n    from models.review import PriceHistory\n"
                                 "    db.bulk_insert_mappings(PriceHistory, [{'id': 'x'}])\n\n\n", "bulk_insert_mappings"),
    "B13_bulk_alias": ("def _p13(db):\n    from models.review import PriceHistory as PH\n"
                       "    db.bulk_insert_mappings(PH, [{'id': 'x'}])\n\n\n", "bulk_insert_mappings"),
    "B14_ctor_alias": ("def _p14(db):\n    from models.review import PriceHistory as PH\n"
                       "    db.add(PH(id='x', product_id='p', price_date='2026-12-30', price_rappen=1, fetched_at='x'))\n\n\n",
                       "PriceHistory(...)"),
    "B15_table_insert": ("def _p15(db):\n    from models.review import PriceHistory\n"
                         "    db.execute(PriceHistory.__table__.insert().values(id='x'))\n\n\n", "__table__"),
    "B16_core_insert_table": ("def _p16(db):\n    from sqlalchemy import insert\n    from models.review import PriceHistory\n"
                              "    db.execute(insert(PriceHistory.__table__), [{'id': 'x'}])\n\n\n", "__table__"),
    "B17_metadata_tables": ("def _p17(db):\n    from database import Base\n"
                            "    db.execute(Base.metadata.tables['price_history'].insert().values(id='x'))\n\n\n",
                            "metadata.tables"),
    "B20_provider_module": ("def _p20(db):\n    import services.market_data.providers.stooq_provider as sp\n    return sp\n\n\n",
                            "services.market_data.providers.stooq_provider"),
    "B22_forged_seal": ("def _p22(db, bar):\n    from services.market_data.base import _issue\n    return _issue(bar)\n\n\n",
                        "Provider-Stempel _issue"),
    "B23_own_provider_class": ("class _P23(MarketDataProvider):\n    name = 'eigen'\n\n\n",
                               "ausserhalb der Provider"),
}
#: B21: ``requests`` in einem Produktmodul OHNE Kursbezug (nicht nur in Kursmodulen).
_B21 = ("def _p21(sym):\n    import requests\n    r = requests.get('https://query1.finance.yahoo.com/v8/finance/chart/' + sym)\n"
        "    return r.json()['chart']['result'][0]['meta']['regularMarketPrice']\n")


@pytest.mark.parametrize("bypass", sorted(_BYPASSES))
def test_the_guard_reports_every_bypass_of_the_reviewer(bypass):
    code, marker = _BYPASSES[bypass]
    sources = _mutated_sources(code)
    found = network_import_violations(sources) + table_write_violations(sources) + writer_call_violations(sources)
    assert any(marker in f for f in found), (bypass, found)
    assert all("services/market_data_daily_refresh.py" in f for f in found), found


def test_the_guard_reports_requests_in_a_module_without_price_code():
    rel = "services/product_market_data.py"
    tree = dict(_product_sources())[rel]
    assert not _price_module(tree)
    mutated = (BACKEND / rel).read_text(encoding="utf-8") + "\n\n" + _B21
    sources = [(r, ast.parse(mutated) if r == rel else t) for r, t in _product_sources()]
    line = mutated.splitlines().index("    import requests") + 1
    assert network_import_violations(sources) == [f"{rel}:{line} requests"]
