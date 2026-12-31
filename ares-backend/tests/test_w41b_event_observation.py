"""w41b (Codex C-H351-04 / H-347 N-P2-1, C-H351-05): Ereigniskurse nur
beobachtet, Waehrung und Basis je Symbol belegt.

* E1/E2 verwenden je Stichtag nur Kurse mit Beobachtungsstatus «observed».
  Fortgeschriebene (``carried``) zaehlen nie, Kurse ohne Status (Altbestand)
  sperren mit «Herkunft unbekannt»; widersprechen sich zwei vollstaendige
  Quellen um mehr als 1 %, wird gesperrt statt gewaehlt. Gleichheit zweier
  Kurse ist kein Fuellbeleg.
* Codex-Fall: nur 10.08.2011 ist in der priorisierten Quelle wie 30.06.2011
  gefuellt, die zweite Quelle ist vollstaendig -> E1 -237 bp / Verlust
  1'584 bp (nicht -371 / 900), E2 -1'446 bp.
* Kurse je Zeile: Gesamtrendite und Herkunft wie #1177 v3 (Basis, Anbieter,
  Symbol passend zur Quelle).
* Import: Status je Balken (Kalender, Umsatz 0, Wochenende); Waehrung und
  Basis gegen den Katalog (kein stilles USD fuer ein fremdes Symbol, ein
  Kursindex bleibt PR); ein gleicher Schlusskurs ist kein Feiertag.

Orakel: Fraction je Phase 2/5 + 3/5 x Kursverhaeltnis x Devisenverhaeltnis.
Testkurse sind synthetisch, keine realen Marktdaten.
"""
from __future__ import annotations

import datetime
import uuid
from decimal import Decimal
from fractions import Fraction

import pytest

from tests.test_depot_snapshot_ist_stress import session_factory  # noqa: F401

DATES = ["2011-06-30", "2011-08-10", "2011-09-06", "2015-01-14", "2015-01-16"]
EQ = [1000, 850, 935, 1000, 900]
RATES = [12071, 10451, 12036, 12010, 10128]
WEIGHTS = {"equities": 6000, "bonds": 4000}
NOW = datetime.datetime(2026, 12, 29, tzinfo=datetime.UTC).isoformat()


def _oracle(rates=RATES):
    """(E1 kumuliert, E1 Verlust ab Hoch, E2 kumuliert) in bp."""
    def factor(i):
        return Fraction(2, 5) + Fraction(3 * EQ[i] * rates[i], 5 * EQ[i - 1] * rates[i - 1])
    a = factor(1)
    b = a * factor(2)
    c = factor(4)
    return tuple(round(10000 * x) for x in (b - 1, max(Fraction(0), 1 - a), c - 1))


def test_oracle_matches_the_codex_values():
    assert _oracle() == (-237, 1584, -1446)
    filled = RATES[:1] + RATES[:1] + RATES[2:]
    assert _oracle(filled)[:2] == (-371, 900)


def _seed(s, fx_rows, *, price_obs="observed", price_extra=None, equity_source="yfinance:test"):
    from models.snapshots import AssetClassFxHistory, AssetClassPriceHistory

    for i, d in enumerate(DATES):
        extra = dict(price_extra or {})
        obs = price_obs(d) if callable(price_obs) else price_obs
        s.add(AssetClassPriceHistory(
            id=str(uuid.uuid4()), asset_class="Aktien", price_date=d, close_rappen=EQ[i] * 100, currency="EUR",
            source=equity_source, created_at=NOW, updated_at=NOW,
            **{"provider": "yfinance", "return_basis": "TR", "observation": obs, **extra}))
        s.add(AssetClassPriceHistory(
            id=str(uuid.uuid4()), asset_class="Obligationen", price_date=d, close_rappen=100_000, currency="CHF",
            source="yfinance:test", created_at=NOW, updated_at=NOW,
            provider="yfinance", return_basis="TR", observation="observed"))
    for source, rates, status in fx_rows:
        for i, d in enumerate(DATES):
            if rates[i] is None:
                continue
            st = status(d) if callable(status) else status
            s.add(AssetClassFxHistory(id=str(uuid.uuid4()), currency="EUR", price_date=d,
                                      rate_to_chf_x10000=rates[i], source=source, created_at=NOW,
                                      updated_at=NOW, observation=st))
    s.commit()


def _bundle(s):
    from services.backtest_stress import chf_event_bundle_for

    return chf_event_bundle_for(s, WEIGHTS, "CHF")


def _got(bundle):
    by = {x["id"]: x for x in bundle["scenarios"]}
    return (by["E1"]["cumulative_return_bps"] if "E1" in by else None,
            by["E1"]["max_drawdown_bps"] if "E1" in by else None,
            by["E2"]["cumulative_return_bps"] if "E2" in by else None)


def test_codex_case_carried_date_is_never_used(session_factory):
    """Nur 10.08.2011 ist in backfill:a wie 30.06.2011 fortgeschrieben; daily:b
    vollstaendig -> E1 aus daily:b (-237 / 1'584), E2 -1'446; die Kursbasis
    nennt fuer E1 nur daily:b."""
    filled = RATES[:1] + RATES[:1] + RATES[2:]
    with session_factory() as s:
        _seed(s, [("backfill:a", filled, lambda d: "carried" if d == "2011-08-10" else "observed"),
                  ("daily:b", RATES, "observed")])
        got = _bundle(s)
    assert _got(got) == _oracle() == (-237, 1584, -1446)
    e1_dates = set(DATES[:3])
    assert {p["source"] for p in got["fx_basis"] if p["date"] in e1_dates} == {"daily:b"}
    assert {p["source"] for p in got["fx_basis"] if p["date"] not in e1_dates} == {"backfill:a"}


def test_equal_rates_alone_are_no_fill_evidence(session_factory):
    """Gleichheit zweier Kurse beweist keine Fortschreibung: ist backfill:a an
    allen Tagen als beobachtet belegt und die einzige Quelle, wird sie mit genau
    diesen Kursen gerechnet (-371 / 900)."""
    filled = RATES[:1] + RATES[:1] + RATES[2:]
    with session_factory() as s:
        _seed(s, [("backfill:a", filled, "observed")])
        got = _bundle(s)
    assert _got(got)[:2] == _oracle(filled)[:2] == (-371, 900)


def test_conflicting_observed_sources_block_instead_of_choosing(session_factory):
    """Beide Quellen als beobachtet belegt, sie widersprechen sich am 10.08.2011
    (12'071 gegen 10'451): E1 gesperrt mit Grund, nie -371; E2 unveraendert."""
    filled = RATES[:1] + RATES[:1] + RATES[2:]
    with session_factory() as s:
        _seed(s, [("backfill:a", filled, "observed"), ("daily:b", RATES, "observed")])
        got = _bundle(s)
    assert _got(got) == (None, None, -1446)
    (u,) = got["unavailable_scenarios"]
    assert u["id"] == "E1" and u["reason_code"] == "STRESS_HISTORY_DATA_MISSING"
    assert "widersprechen sich am 2011-08-10" in u["message"]
    # w41b2: genau der zutreffende Grund (nicht mehr der Sammelsatz).
    assert u["cause"] == "quellen_widersprechen" and "Kursquellen" in u["grund"] and "widersprechen" in u["grund"]


@pytest.mark.parametrize("delta,blocked", [(120, False), (121, True)])
def test_conflict_limit_is_exact_at_100_bp(session_factory, delta, blocked):
    """1 % Grenze ganzzahlig: 10000 * |a - b| > 100 * min(a, b). Bei 12'010 ist
    120.10 die Grenze: +120 (unter 1 %) waehlt nach Rang, +121 sperrt E2."""
    other = RATES[:3] + [RATES[3] + delta, RATES[4]]
    with session_factory() as s:
        _seed(s, [("backfill:a", RATES, "observed"), ("daily:b", other, "observed")])
        got = _bundle(s)
    assert ("E2" in {u["id"] for u in got["unavailable_scenarios"]}) is blocked
    if not blocked:
        assert _got(got) == _oracle()


def test_legacy_rows_without_status_are_blocked_as_unknown(session_factory):
    """Altbestand ohne Beobachtungsstatus: «Herkunft unbekannt», beide Ereignisse
    gesperrt, keine Zahl."""
    with session_factory() as s:
        _seed(s, [("backfill:a", RATES, None)])
        got = _bundle(s)
    assert got["scenarios"] == []
    assert {u["id"] for u in got["unavailable_scenarios"]} == {"E1", "E2"}
    assert all("Herkunft unbekannt" in u["message"] for u in got["unavailable_scenarios"])


@pytest.mark.parametrize("case,expect", [
    ("carried", "fortgeschrieben"),
    ("unknown", "Herkunft unbekannt"),
    ("price_return", "keine Gesamtrendite"),
    ("no_provider", "Herkunft unbekannt"),
    ("symbol", "widerspricht der Quelle"),
])
def test_price_rows_need_observation_tr_and_provenance_per_row(session_factory, case, expect):
    """Je Zeile (nie die erste fuer alle): nur der 10.08.2011 verletzt die Regel ->
    nur E1 gesperrt, E2 gerechnet."""
    bad = "2011-08-10"
    obs = (lambda d: "carried" if d == bad else "observed") if case == "carried" else (
        (lambda d: None if d == bad else "observed") if case == "unknown" else "observed")
    extra, source = {}, "yfinance:test"
    if case == "price_return":
        extra = {"return_basis": "PR"}
    elif case == "no_provider":
        extra = {"provider": None}
    elif case == "symbol":
        source, extra = "backfill:URTH", {"symbol": "SPY"}
    with session_factory() as s:
        _seed(s, [("backfill:a", RATES, "observed")], price_obs=obs, equity_source=source)
        if extra:
            from models.snapshots import AssetClassPriceHistory

            row = s.query(AssetClassPriceHistory).filter_by(asset_class="Aktien", price_date=bad).one()
            for k, v in extra.items():
                setattr(row, k, v)
            if case == "symbol":
                for r in s.query(AssetClassPriceHistory).filter_by(asset_class="Aktien"):
                    r.symbol = r.symbol or "URTH"
            s.commit()
        got = _bundle(s)
    assert [x["id"] for x in got["scenarios"]] == ["E2"]
    (u,) = got["unavailable_scenarios"]
    assert u["id"] == "E1" and expect in u["message"], u["message"]


def test_result_names_versioned_rules():
    from services.backtest_data import EVENT_OBSERVATION_RULE_VERSION
    from services.backtest_stress import CHF_EVENT_FX_PRIORITY_VERSION, compute_chf_event_bundle

    got = compute_chf_event_bundle(WEIGHTS, None, None, reference_currency="CHF")
    assert got["observation_rule"] == EVENT_OBSERVATION_RULE_VERSION
    assert CHF_EVENT_FX_PRIORITY_VERSION.startswith("fx-event-source-priority.v3:observed-only")


# --- Import: Beobachtungsstatus, Waehrung und Basis ---------------------------

def _bar(symbol, day, close, *, currency="USD", adjusted=None, volume=None, source="yfinance"):
    from services.market_data.base import Bar

    c = Decimal(str(close))
    return Bar(symbol=symbol, date=datetime.date.fromisoformat(day), open=c, high=c, low=c, close=c,
               adjusted_close=None if adjusted is None else Decimal(str(adjusted)), currency=currency,
               volume=volume, source=source)


@pytest.mark.parametrize("ccy", ["USD", "CHF"])
def test_foreign_symbol_keeps_the_stated_currency(ccy):
    """Codex ccy355: synthetisches Symbol, Bar 111 -> vorher beide Male 11'100 USD;
    jetzt die Anbieterangabe (ohne Beleg nie still die Klassenwaehrung)."""
    from services.market_data.asset_class_price_backfill import _fresh_series

    fresh, _provider, basis, currency, refusal = _fresh_series(
        "Aktien", [_bar("SYN", "2024-01-12", 111, currency=ccy, adjusted=111, source="test")])
    assert refusal is None and currency == ccy and basis == "TR"
    assert fresh["2024-01-12"][:3] == (11100, 11100, ccy)


def test_swiss_price_index_stays_chf_price_return():
    """Codex: Schweizer Kursindex als CHF unter «Aktien» -> vorher USD/TR; jetzt
    CHF und PR laut Katalog, gespeichert der Rohkurs (nicht der «bereinigte»)."""
    from services.market_data.asset_class_price_backfill import _fresh_series

    fresh, _p, basis, currency, refusal = _fresh_series(
        "Aktien", [_bar("^SSMI", "2009-12-30", 6545.91, currency="CHF", adjusted=6600)])
    assert refusal is None and (currency, basis) == ("CHF", "PR")
    assert fresh["2009-12-30"][:3] == (654591, 654591, "CHF")


def test_catalog_currency_wins_over_a_provider_guess():
    """Belegte Katalogwaehrung (^SSMI = CHF) gilt auch, wenn der Anbieter USD rät."""
    from services.market_data.asset_class_price_backfill import _fresh_series

    _f, _p, _b, currency, refusal = _fresh_series("Aktien", [_bar("^SSMI", "2009-12-30", 6545.91, currency="USD")])
    assert refusal is None and currency == "CHF"


def test_missing_or_mixed_currency_is_refused():
    from services.market_data.asset_class_price_backfill import REFUSAL_CAUSES, _fresh_series

    *_r, refusal = _fresh_series("Aktien", [_bar("SYN", "2024-01-12", 111, currency="")])
    assert refusal["cause"] == "currency_unproven"
    *_r, refusal = _fresh_series("Aktien", [_bar("SYN", "2024-01-11", 111, currency="USD"),
                                            _bar("SYN", "2024-01-12", 111, currency="CHF")])
    assert refusal["cause"] == "currency_mixed"
    assert {"currency_unproven", "currency_mixed"} <= set(REFUSAL_CAUSES)


def test_same_close_is_no_holiday_the_calendar_decides():
    """30./31.12.2008 mit identischem Schlusskurs: der 30.12. ist ein SIX-
    Handelstag (beobachtet), der 31.12. geschlossen (fortgeschrieben). Ein
    gleicher Kurs an einem Handelstag bleibt beobachtet; ein vom Kalender nicht
    belegter Tag (15.01.2024) bleibt ohne Status (Herkunft unbekannt)."""
    from services.market_data.asset_class_price_backfill import _fresh_series

    fresh, *_r = _fresh_series("Aktien", [_bar("^SSMI", "2008-12-30", 5534.53, currency="CHF"),
                                          _bar("^SSMI", "2008-12-31", 5534.53, currency="CHF")])
    assert fresh["2008-12-30"][3] == "observed" and fresh["2008-12-31"][3] == "carried"
    fresh, *_r = _fresh_series("Aktien", [_bar("URTH", "2024-01-11", 100, adjusted=100, volume=10),
                                          _bar("URTH", "2024-01-12", 100, adjusted=100, volume=10),
                                          _bar("URTH", "2024-01-15", 100, adjusted=100, volume=10),
                                          _bar("URTH", "2024-01-16", 100, adjusted=100, volume=0)])
    # [INT] pk36: seit #1179 @3908503a (H-352 P2-2, im Integrationszweig ueber
    # #1184) belegt der NYSE-Kalender den 15.01.2024 (MLK) als geschlossen ->
    # fortgeschrieben. «Ohne Status» bleibt ein Tag, den der Kalender nicht
    # belegt: hier ausserhalb seiner Pflege (04.01.2027).
    assert [fresh[d][3] for d in sorted(fresh)] == ["observed", "observed", "carried", "carried"]
    from services.trading_calendar import is_trading_day

    assert is_trading_day("XNYS", datetime.date(2027, 1, 4)) is None  # Voraussetzung: Tag unbelegt
    fresh, *_r = _fresh_series("Aktien", [_bar("URTH", "2026-12-31", 100, adjusted=100, volume=10),
                                          _bar("URTH", "2027-01-04", 100, adjusted=100, volume=10)])
    assert fresh["2027-01-04"][3] is None


def test_fx_weekend_is_carried_and_status_is_written(session_factory):
    from models.snapshots import AssetClassFxHistory
    from services.market_data.asset_class_price_backfill import _upsert_fx, bar_observation

    assert bar_observation(_bar("CHF=X", "2024-01-13", 0.85), fx=True) == "carried"
    assert bar_observation(_bar("CHF=X", "2024-01-12", 0.85), fx=True) == "observed"
    with session_factory() as s:
        s.add(AssetClassFxHistory(id="x", currency="USD", price_date="2024-01-12", rate_to_chf_x10000=8500,
                                  source="backfill:CHF=X", created_at=NOW, updated_at=NOW))
        s.commit()
        # Altbestand mit gleichem Kurs erhaelt den Status nachgetragen.
        assert _upsert_fx(s, currency="USD", price_date="2024-01-12", rate_to_chf_x10000=8500,
                          source="backfill:CHF=X", overwrite=True, observation="observed") is True
        assert _upsert_fx(s, currency="USD", price_date="2024-01-12", rate_to_chf_x10000=8500,
                          source="backfill:CHF=X", overwrite=True, observation="observed") is False
        s.commit()
        assert s.get(AssetClassFxHistory, "x").observation == "observed"
