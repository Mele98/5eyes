"""h357a (Codex H-357 C-H357-02 P1, C-H357-03 P2; H-372 C-H372-01, #1199).

C-H357-02: Angefragt Symbol A, geliefert Symbol B -- bisher «1 bestaetigt,
observed, Symbol A». Jetzt belegt jeder Balken (Kurse und Wechselkurse) das
angefragte Instrument, sonst Konflikt vor jeder Aenderung; ein gesetztes
Bestandssymbol muss das Instrument der Quelle sein; Aliasse nur aus der
versionierten Liste.
C-H357-03: Status nur bei Gleichheit im Speichermass (100 gegen 101 Rp. ist
keine Beobachtung); abweichende Nachmessung nur als Vergleich
(``market_observation_evidence``), bestaetigende Quelle, Abrufstand und
Regel getrennt von der urspruenglichen Herkunft.

Gegenproben aus proof357.py/row357.py (Codex) als Tests. Kurse synthetisch.
Stichtag fest (Zeitstempel NOW), keine Wanduhr in den Erwartungen.
"""
from __future__ import annotations
from tests.alembic_head import ALEMBIC_HEAD

import ast
import datetime
import uuid
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import MagicMock

import pytest

from tests.market_data_fake_support import issued  # H-394 A1209c-01: Balken wie aus der Provider-Schicht

from tests.test_depot_snapshot_ist_stress import session_factory  # noqa: F401

NOW = datetime.datetime(2027, 1, 2, tzinfo=datetime.UTC).isoformat()
DAY = "2011-08-10"  # Mittwoch, NYSE offen (E1-Stichtag)
DAYS = ["2011-08-09", DAY, "2011-08-11"]
BACKEND = Path(__file__).resolve().parents[1]


def _bar(symbol, day, close, *, currency="USD", volume=12, source="yfinance", raw=None):
    from services.market_data.base import Bar

    c = Decimal(str(close))
    return issued(Bar(symbol=symbol, date=datetime.date.fromisoformat(day), open=c, high=c, low=c,
               close=Decimal(str(raw)) if raw is not None else c, adjusted_close=c, currency=currency,
               volume=volume, source=source))


@pytest.fixture(autouse=True)
def _terms(monkeypatch):
    """Katalogdoppel wie proof357.py: A und B gleiche Waehrung, Basis, Handelsplatz."""
    import services.market_data.asset_class_price_backfill as b

    real = b.series_terms
    monkeypatch.setattr(b, "series_terms", lambda cls, sym, provider=None: (
        dict(currency="USD", basis="TR", venue="XNYS") if sym in ("SYN-A", "SYN-B") else real(cls, sym, provider)))


class _Agg:
    def __init__(self, bars):
        self.bars, self.calls = bars, []

    def get_history(self, symbol, start, end):
        self.calls.append((symbol, start, end))
        return [b for b in self.bars if start <= b.date <= end]


def _seed(s, closes, *, symbol=None, source="backfill:SYN-A", raw=None, observation=None, provider=None):
    from models.snapshots import AssetClassPriceHistory

    for d, c in closes.items():
        s.add(AssetClassPriceHistory(id=str(uuid.uuid4()), asset_class="equities", price_date=d, close_rappen=c,
                                     currency="USD", source=source, symbol=symbol, provider=provider,
                                     raw_close_rappen=raw, observation=observation,
                                     created_at=NOW, updated_at=NOW))
    s.commit()


def _rows(s):
    from models.snapshots import AssetClassPriceHistory

    return {r.price_date: (r.close_rappen, r.observation, r.symbol, r.provider, r.return_basis, r.updated_at)
            for r in s.query(AssetClassPriceHistory).all()}


def _evidence(s):
    from models.snapshots import MarketObservationEvidence

    return s.query(MarketObservationEvidence).order_by(MarketObservationEvidence.price_date).all()


def _confirm(s, bars, dates=(DAY,), symbol="SYN-A"):
    from services.market_data.asset_class_price_backfill import _confirm_price_status

    errors, conflicts = [], []
    agg = _Agg(bars)
    n = _confirm_price_status(s, agg, "equities", symbol, list(dates), errors, conflicts)
    s.commit()
    return n, errors, conflicts, agg


# --- Codex-Probe proof357.py woertlich (Doppel fuer DB) -----------------------------

@pytest.mark.parametrize("returned, confirmed", [("SYN-A", 1), ("SYN-B", 0)])
def test_codex_probe_requested_a_answer_b(returned, confirmed):
    from services.market_data import asset_class_price_backfill as b

    db = MagicMock()
    r = NS(price_date=DAY, currency="USD", close_rappen=10000, provider=None, return_basis=None, symbol=None,
           observation=None, raw_close_rappen=None, source="backfill:SYN-A")
    db.query.return_value.filter.return_value.all.return_value = [r]
    db.query.return_value.filter_by.return_value.first.return_value = None
    a = MagicMock()
    a.get_history.return_value = [_bar(returned, DAY, "100")]
    e, c = [], []
    assert b._confirm_price_status(db, a, "equities", "SYN-A", [DAY], e, c) == confirmed
    if confirmed:
        assert (r.observation, r.symbol, c) == ("observed", "SYN-A", [])
    else:
        assert (r.observation, r.symbol, r.provider, r.return_basis) == (None, None, None, None)
        assert [x["cause"] for x in c] == ["symbol_mismatch"] and c[0]["detail"]["returned"] == "SYN-B"
        db.add.assert_not_called()


def test_codex_probe_mixed_series_is_refused():
    from services.market_data.asset_class_price_backfill import _fresh_series

    fresh, *_x, refusal = _fresh_series("equities", [_bar("SYN-A", "2011-08-09", "99"), _bar("SYN-B", DAY, "100")],
                                        expected_symbol="SYN-A")
    assert fresh == {} and refusal == {"cause": "symbol_mismatch", "expected": "SYN-A", "returned": "SYN-B",
                                       "symbol_source": "request_echo", "date": DAY}  # H-379: Symbolherkunft


# --- echte DB: A/A, A/B, B am mittleren Tag, A/B am selben Tag ----------------------

def test_a_a_confirms_status_and_separate_evidence(session_factory):
    with session_factory() as s:
        _seed(s, {DAY: 10000})
        n, errors, conflicts, _agg = _confirm(s, [_bar("SYN-A", DAY, "100")])
        got = _rows(s)[DAY]
        (ev,) = _evidence(s)
    assert (n, errors, conflicts) == (1, [], [])
    assert got[:5] == (10000, "observed", "SYN-A", "yfinance", "TR") and got[5] != NOW
    assert (ev.outcome, ev.expected_symbol, ev.returned_symbol, ev.provider, ev.value_unit) == (
        "confirmed", "SYN-A", "SYN-A", "yfinance", "rappen")
    assert (ev.stored_value, ev.fetched_value, ev.source, ev.series_kind, ev.series_key) == (
        10000, 10000, "backfill:SYN-A", "price", "equities")
    assert ev.rule == "observation-confirm.v1:symbol-identity+exact-storage-unit"
    assert ev.alias_version == "symbol-alias.v1:empty" and ev.fetched_at


@pytest.mark.parametrize("bars", [
    pytest.param(lambda: [_bar("SYN-B", DAY, "100")], id="A/B"),
    pytest.param(lambda: [_bar("SYN-A", "2011-08-09", "99"), _bar("SYN-B", DAY, "100"),
                          _bar("SYN-A", "2011-08-11", "101")], id="B-mittlerer-Tag"),
    pytest.param(lambda: [_bar("SYN-A", "2011-08-09", "99"), _bar("SYN-A", DAY, "100"),
                          _bar("SYN-B", "2011-08-11", "101")], id="B-anderer-Tag"),
    pytest.param(lambda: [_bar("SYN-A", DAY, "100"), _bar("SYN-B", DAY, "100")], id="A/B-selber-Tag"),
    pytest.param(lambda: [_bar("SYN-B", DAY, "100"), _bar("SYN-A", DAY, "100")], id="B/A-selber-Tag"),
    pytest.param(lambda: [_bar("", DAY, "100")], id="Symbol-leer"),
    pytest.param(lambda: [_bar("syn-a", DAY, "100")], id="Symbol-Schreibweise"),
    pytest.param(lambda: [_bar("SYN-A ", DAY, "100")], id="Symbol-Leerzeichen"),
])
def test_foreign_or_missing_symbol_is_a_conflict_before_any_change(session_factory, bars):
    with session_factory() as s:
        _seed(s, dict(zip(DAYS, (9900, 10000, 10100))))
        before = _rows(s)
        n, errors, conflicts, _agg = _confirm(s, bars(), dates=DAYS)
        after = _rows(s)
        evidence = _evidence(s)
    assert n == 0 and errors == [] and [c["cause"] for c in conflicts] == ["symbol_mismatch"]
    assert after == before and evidence == []


def test_two_different_bars_on_the_same_day_are_a_conflict(session_factory):
    with session_factory() as s:
        _seed(s, {DAY: 10000})
        n, _e, conflicts, _a = _confirm(s, [_bar("SYN-A", DAY, "100"), _bar("SYN-A", DAY, "101")])
        assert _rows(s)[DAY][1] is None and _evidence(s) == []
    assert n == 0 and [c["cause"] for c in conflicts] == ["bar_duplicate"]
    # gleiche Balken doppelt sind eindeutig
    from services.market_data.asset_class_price_backfill import _fresh_series

    assert _fresh_series("equities", [_bar("SYN-A", DAY, "100")] * 2, expected_symbol="SYN-A")[-1] is None


def test_stored_symbol_b_at_source_a_is_a_conflict_without_fetch(session_factory):
    with session_factory() as s:
        _seed(s, {DAY: 10000, "2011-08-11": 10100}, symbol=None)
        from models.snapshots import AssetClassPriceHistory

        s.query(AssetClassPriceHistory).filter_by(price_date="2011-08-11").update({"symbol": "SYN-B"})
        s.commit()
        before = _rows(s)
        n, _e, conflicts, agg = _confirm(s, [_bar("SYN-A", DAY, "100"), _bar("SYN-A", "2011-08-11", "101")],
                                         dates=[DAY, "2011-08-11"])
        assert _rows(s) == before and _evidence(s) == []
    assert n == 0 and agg.calls == []
    (c,) = conflicts
    assert c["cause"] == "symbol_mismatch" and c["detail"] == {"expected": "SYN-A", "stored": ["SYN-B"]}


def test_stored_symbol_a_stays_and_is_never_overwritten(session_factory):
    with session_factory() as s:
        _seed(s, {DAY: 10000}, symbol="SYN-A", provider="yfinance")
        n, *_r = _confirm(s, [_bar("SYN-A", DAY, "100")])
        assert _rows(s)[DAY][:4] == (10000, "observed", "SYN-A", "yfinance")
    assert n == 1


def test_explicit_alias_only_from_the_versioned_list(monkeypatch, session_factory):
    import services.market_data.asset_class_price_backfill as b

    assert dict(b.SYMBOL_ALIASES) == {} and b.SYMBOL_ALIAS_VERSION == "symbol-alias.v1:empty"
    assert b.symbol_identity("SYN-A", "SYN-A") and not b.symbol_identity("SYN-A", "SYN-B")
    assert not b.symbol_identity("SYN-A", None) and not b.symbol_identity(None, "SYN-A")
    import services.market_data.aggregator as agg  # H-379: die eine Aliasliste (Identitaetsweg)

    assert b.SYMBOL_ALIASES is agg.SYMBOL_ALIASES and b.symbol_identity is agg.symbol_identity
    monkeypatch.setattr(agg, "SYMBOL_ALIASES", {"SYN-A": frozenset({"SYN-A.X"})})
    assert b.symbol_identity("SYN-A", "SYN-A.X") and not b.symbol_identity("SYN-A.X", "SYN-A")
    with session_factory() as s:
        _seed(s, {DAY: 10000})
        n, *_r = _confirm(s, [_bar("SYN-A.X", DAY, "100")])
        (ev,) = _evidence(s)
        assert _rows(s)[DAY][2] == "SYN-A"  # kanonisches Symbol, nicht der Alias
    assert n == 1 and (ev.expected_symbol, ev.returned_symbol, ev.outcome) == ("SYN-A", "SYN-A.X", "confirmed")


# --- C-H357-03: Gleichheit im Speichermass ------------------------------------------

@pytest.mark.parametrize("fetched, rappen, ok", [("1.00", 100, True), ("1.01", 101, False), ("0.99", 99, False),
                                                  ("1.02", 102, False), ("1.004", 100, True), ("1.006", 101, False)])
def test_100_against_101_rappen_is_no_observation(session_factory, fetched, rappen, ok):
    """Bestand 100 Rp.: nur 100 Rp. im Speichermass bestaetigt (1.004 ergibt
    100 Rp., 1.006 ergibt 101); bisher bestaetigte die Nahttoleranz 100 und 101."""
    with session_factory() as s:
        _seed(s, {DAY: 100})
        n, _e, conflicts, _a = _confirm(s, [_bar("SYN-A", DAY, fetched)])
        row = _rows(s)[DAY]
        (ev,) = _evidence(s)
    assert n == int(ok) and row[0] == 100
    assert row[1:5] == (("observed", "SYN-A", "yfinance", "TR") if ok else (None, None, None, None))
    assert ev.outcome == ("confirmed" if ok else "deviation") and ev.stored_value == 100
    assert ev.fetched_value == rappen
    if not ok:
        assert [c["fetched_rappen"] for c in conflicts] == [ev.fetched_value]


def test_raw_close_must_match_where_both_are_stored(session_factory):
    with session_factory() as s:
        _seed(s, {DAY: 10000}, raw=9000)
        n, *_r = _confirm(s, [_bar("SYN-A", DAY, "100", raw="90.01")])
        (ev,) = _evidence(s)
        assert _rows(s)[DAY][1] is None
    assert n == 0 and (ev.outcome, ev.stored_raw_value, ev.fetched_raw_value) == ("deviation", 9000, 9001)


@pytest.mark.parametrize("step", [100, 1])
def test_alternating_deviation_never_confirms(session_factory, step):
    """Alternierend +-100 bp (bzw. +-1 Rp.): Summe der Abweichungen 0, jeder Tag
    weicht ab -- kein Tag beobachtet, jeder Vergleich gespeichert."""
    days = ["2011-08-08", "2011-08-09", DAY, "2011-08-11"]
    stored = {d: 10000 for d in days}
    bars = [_bar("SYN-A", d, Decimal(10000 + (step if i % 2 == 0 else -step)) / 100) for i, d in enumerate(days)]
    with session_factory() as s:
        _seed(s, stored)
        n, _e, conflicts, _a = _confirm(s, bars, dates=days)
        rows = _rows(s)
        outcomes = [(e.price_date, e.outcome, e.fetched_value - e.stored_value) for e in _evidence(s)]
    assert n == 0 and len(conflicts) == 4 and all(v[1] is None and v[0] == 10000 for v in rows.values())
    assert outcomes == [(d, "deviation", step if i % 2 == 0 else -step) for i, d in enumerate(days)]


def test_repeated_followup_stores_the_same_deviation_once(session_factory):
    with session_factory() as s:
        _seed(s, {DAY: 100})
        for _ in range(3):
            _confirm(s, [_bar("SYN-A", DAY, "1.01")])
        assert [(e.outcome, e.fetched_value) for e in _evidence(s)] == [("deviation", 101)]
        _confirm(s, [_bar("SYN-A", DAY, "1.02")])
        assert [e.fetched_value for e in _evidence(s)] == [101, 102]


# --- Wechselkurse (auch #1199 event_fx_dates) ----------------------------------------

def _fx_bar(symbol, day, x10000, source="yfinance"):
    c = Decimal(x10000) / 10000
    from services.market_data.base import Bar

    return issued(Bar(symbol=symbol, date=datetime.date.fromisoformat(day), open=c, high=c, low=c, close=c,
               adjusted_close=c, currency="CHF", volume=None, source=source))


def _fx_rows(s):
    from models.snapshots import AssetClassFxHistory

    return {(r.currency, r.price_date): (r.rate_to_chf_x10000, r.observation, r.updated_at)
            for r in s.query(AssetClassFxHistory).all()}


@pytest.mark.parametrize("returned, x, ok, cause", [
    ("CHF=X", 9821, True, None),
    ("EURCHF=X", 9821, False, "symbol_mismatch"),
    ("", 9821, False, "symbol_mismatch"),
    ("CHF=X", 9822, False, None),
])
def test_1199_catalog_fx_day_uses_the_same_identity_and_exact_path(session_factory, returned, x, ok, cause):
    """#1199: der Ereignis-Nachlauf (``event_fx_dates``, Covid-Tief 23.03.2020
    aus dem Stresskatalog) laeuft ueber ``_confirm_fx_status`` -- Identitaet je
    Balken und exakter Kurs x10000 gelten auch hier."""
    from services.market_data.asset_class_price_backfill import (
        backfill_event_observation, event_fx_dates, event_price_dates,
    )
    from tests.test_a1199_stress_event_status import EVENT, USD, _seed as seed_fx

    assert EVENT in event_fx_dates() and EVENT not in event_price_dates()
    with session_factory() as s:
        seed_fx(s, usd_event=None)
        before = _fx_rows(s)
        result = backfill_event_observation(s, _Agg([_fx_bar(returned, EVENT, x)]))
        s.commit()
        after = _fx_rows(s)
        evidence = [(e.series_kind, e.series_key, e.outcome, e.expected_symbol, e.returned_symbol,
                     e.value_unit, e.stored_value, e.fetched_value) for e in _evidence(s)]
    assert after[("USD", EVENT)][0] == USD[EVENT]
    assert after[("USD", EVENT)][1] == ("observed" if ok else None)
    assert result["confirmed"] == int(ok) and result["status"] == ("done" if ok else "blocked")
    if cause:
        assert [c.get("cause") for c in result["conflicts"]] == [cause] and evidence == []
        assert after == before
    else:
        assert evidence == [("fx", "USD", "confirmed" if ok else "deviation", "CHF=X", "CHF=X", "rate_x10000",
                             USD[EVENT], x)]


def test_fx_backfill_refuses_a_foreign_fx_symbol(session_factory):
    from services.market_data.asset_class_price_backfill import _backfill_fx_series

    with session_factory() as s:
        errors = []
        out = _backfill_fx_series(s, _Agg([_fx_bar("CHF=X", "2020-03-20", 9800), _fx_bar("EURCHF=X", "2020-03-23", 10590)]),
                                  currencies={"USD"}, fetch_start=datetime.date(2020, 3, 1),
                                  fetch_end=datetime.date(2020, 3, 31), overwrite=True, errors=errors)
        s.commit()
        assert _fx_rows(s) == {}
    assert out["fx_rows_written"] == 0 and [e["cause"] for e in errors] == ["symbol_mismatch"]


# --- Hauptweg (Backfill) und Verlaengern ---------------------------------------------

def test_backfill_refuses_a_series_with_a_foreign_bar(session_factory):
    from services.market_data.asset_class_price_backfill import backfill_asset_class_prices

    bars = [_bar("SYN-A", "2011-08-09", "99"), _bar("SYN-B", DAY, "100")]
    with session_factory() as s:
        out = backfill_asset_class_prices(s, _Agg(bars), from_year=2011, to_year=2011,
                                          symbol_map={"equities": "SYN-A"})
        s.commit()
        assert _rows(s) == {}
    assert out["series"]["equities"] == {"action": "refused", "cause": "symbol_mismatch"}


def test_extending_sets_status_only_on_exact_equality(session_factory):
    """Verlaengern innerhalb der Nahttoleranz bleibt erlaubt (H-337), der Status
    der gespeicherten Tage aber nur bei Gleichheit (gleicher Bestaetigungsweg)."""
    from services.market_data.asset_class_price_backfill import backfill_asset_class_prices

    with session_factory() as s:
        _seed(s, {"2011-08-09": 9900, DAY: 1000000}, symbol="SYN-A", provider="yfinance")
        from models.snapshots import AssetClassPriceHistory

        s.query(AssetClassPriceHistory).update({"return_basis": "TR", "adjustment_as_of": "e0"})
        s.commit()
        bars = [_bar("SYN-A", "2011-08-09", "99"), _bar("SYN-A", DAY, "10000.5"), _bar("SYN-A", "2011-08-11", "101")]
        out = backfill_asset_class_prices(s, _Agg(bars), from_year=2011, to_year=2011,
                                          symbol_map={"equities": "SYN-A"})
        s.commit()
        rows = _rows(s)
        evidence = {e.price_date: e.outcome for e in _evidence(s)}
    assert out["series"]["equities"]["action"] == "extended"
    assert rows["2011-08-09"][:2] == (9900, "observed")
    assert rows[DAY][:2] == (1000000, None)  # 1'000'050 liegt in 1 bp, ist aber nicht gleich
    assert rows["2011-08-11"][:2] == (10100, "observed")
    assert evidence == {"2011-08-09": "confirmed", DAY: "deviation"}


# --- Waechter: jeder Produktaufrufer uebergibt das erwartete Symbol ------------------

def test_every_product_caller_passes_the_expected_symbol():
    calls = []
    for path in (BACKEND / "services").rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and getattr(node.func, "id", getattr(node.func, "attr", None)) in (
                    "_fresh_series", "_fx_bars_by_date"):
                calls.append((path.name, node.lineno, node))
    assert len(calls) >= 4, calls
    for name, line, node in calls:
        func = getattr(node.func, "id", getattr(node.func, "attr", None))
        if func == "_fresh_series":
            ok = "expected_symbol" in {k.arg for k in node.keywords}
        else:
            ok = len(node.args) + len(node.keywords) >= 2
        assert ok, f"{name}:{line} ohne erwartetes Symbol"


def test_observation_evidence_table_is_registered_and_migrated():
    from alembic.script import ScriptDirectory

    from services.tenant_scope_inventory import GLOBAL_REFERENCE_PLAIN_TABLES
    from tests.h10_support import alembic_cfg

    assert "market_observation_evidence" in GLOBAL_REFERENCE_PLAIN_TABLES
    script = ScriptDirectory.from_config(alembic_cfg("sqlite://"))
    assert script.get_heads() == [ALEMBIC_HEAD]  # Kopf und Kette: tests/alembic_head.py
    assert script.get_revision("a9d4c7e2f5b8").down_revision == "f2a6c9e4b8d1"
