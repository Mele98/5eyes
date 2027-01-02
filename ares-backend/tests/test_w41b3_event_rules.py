"""w41b3 (A1190 zu #1190 @7df0c051, H-359): Auflagen des Pruefers.

-01 Waehrungswechsel mitten in der Reihe: nie verlaengert, ohne Beleg abgelehnt.
-02 Kurs ohne Status, der dem gewaehlten um mehr als 1 % widerspricht: gesperrt.
-03 Nachlauf traegt nur den Status nach; gespeicherte Werte bleiben, Konflikt protokolliert.
-04 Kundenportal-JSON: E1/E2 nur mit dem neutralen Kundengrund.
-05 «observed» nur mit Handelsplatz und Kalender bzw. Quelle und Werktag (FX).
-06/-07/-08 Grenzgleichheit, gesetzter Status beim Verlaengern, Rangfolge der Gruende.
-09 Backoff im Nachlauf.  -10 kein Nachlauf-Job in Tests.

Testkurse sind synthetisch, keine realen Marktdaten.
"""
from __future__ import annotations

import datetime
import json
import uuid
from decimal import Decimal
from types import SimpleNamespace

import pytest

from tests.test_depot_snapshot_ist_stress import session_factory  # noqa: F401
from tests.test_w41b_event_observation import DATES, EQ, RATES, _bundle, _got, _oracle, _seed
from tests.market_data_fake_support import issued

NOW = datetime.datetime(2026, 12, 29, tzinfo=datetime.UTC).isoformat()


def _bar(symbol, day, close, *, currency="USD", volume=None, source="yfinance"):
    from services.market_data.base import Bar

    c = Decimal(str(close))
    return issued(Bar(symbol=symbol, date=datetime.date.fromisoformat(day), open=c, high=c, low=c, close=c,
               adjusted_close=c, currency=currency, volume=volume, source=source))


@pytest.fixture(autouse=True)
def _fresh_followup_state(monkeypatch):
    import services.market_data_daily_refresh as mdr

    monkeypatch.setattr(mdr, "_followup_state", {"failures": 0, "last_attempt_at": None, "last_status": None,
                                                 "conflicts": [], "errors": []})


# --- -01 Waehrungswechsel -------------------------------------------------------

def _row(day, close, ccy, *, observation="observed"):
    return SimpleNamespace(price_date=day, close_rappen=close, currency=ccy, provider="yfinance",
                           return_basis="TR", adjustment_as_of="x", symbol="SYN", observation=observation)


@pytest.mark.parametrize("overlap", [True, False])
@pytest.mark.parametrize("overwrite", [True, False])
def test_currency_switch_is_never_extended_and_refused_without_proof(overlap, overwrite):
    from services.market_data.asset_class_price_backfill import plan_series_write

    existing = [_row("2024-01-09", 10000, "USD"), _row("2024-01-10", 10100, "USD")]
    days = ["2024-01-09", "2024-01-10", "2024-01-11"] if overlap else ["2024-01-11", "2024-01-12"]
    fresh = {d: (10000 + 100 * i, None, "CHF", "observed") for i, d in enumerate(days)}
    plan, refusal = plan_series_write(existing, fresh, provider="yfinance", basis="TR", overwrite=overwrite,
                                      symbol="SYN", source="backfill:SYN")
    assert plan is None and refusal["cause"] == "currency_switch", (plan, refusal)
    assert refusal["stored"] == ["USD"] and refusal["fetched"] == ["CHF"]


def test_proven_currency_is_only_replaced_as_a_whole_never_extended():
    from services.market_data.asset_class_price_backfill import plan_series_write

    existing = [_row("2024-01-09", 10000, "EUR"), _row("2024-01-10", 10100, "EUR")]
    fresh = {d: (10000 + 100 * i, None, "USD", "observed")
             for i, d in enumerate(["2024-01-09", "2024-01-10", "2024-01-11"])}
    kw = dict(provider="yfinance", basis="TR", symbol="SYN", source="backfill:SYN", currency_proven=True)
    assert plan_series_write(existing, fresh, overwrite=True, **kw) == ("replaced", None)
    assert plan_series_write(existing, fresh, overwrite=False, **kw)[1]["cause"] == "currency_switch"
    same = [_row("2024-01-09", 10000, "USD"), _row("2024-01-10", 10100, "USD")]
    assert plan_series_write(same, fresh, overwrite=False, **kw) == ("extended", None)


def test_currency_switch_in_the_backfill_writes_nothing(session_factory):
    """Probe A1190 test_currency_switch_mid_series: gespeichert USD, Abruf CHF."""
    from models.snapshots import AssetClassPriceHistory
    from services.market_data.asset_class_price_backfill import backfill_asset_class_prices

    class Agg:
        def get_history(self, symbol, start, end):
            days = ["2024-01-09", "2024-01-10", "2024-01-11", "2024-01-12"]
            return [_bar("SYN", d, 100 + i, currency="CHF") for i, d in enumerate(days)]

    with session_factory() as s:
        for i, d in enumerate(["2024-01-09", "2024-01-10"]):
            s.add(AssetClassPriceHistory(id=str(uuid.uuid4()), asset_class="Aktien", price_date=d,
                                         close_rappen=(100 + i) * 100, currency="USD", source="backfill:SYN",
                                         created_at=NOW, updated_at=NOW, provider="yfinance", return_basis="TR",
                                         symbol="SYN", adjustment_as_of="x", observation="observed"))
        s.commit()
        for overwrite in (False, True):
            res = backfill_asset_class_prices(s, Agg(), from_year=2024, to_year=2024,
                                              symbol_map={"Aktien": "SYN"}, overwrite=overwrite)
            s.commit()
            assert [e["cause"] for e in res["errors"]] == ["currency_switch"], res["errors"]
        rows = sorted((r.price_date, r.currency) for r in s.query(AssetClassPriceHistory).all())
    assert rows == [("2024-01-09", "USD"), ("2024-01-10", "USD")]


# --- -02 Kurs ohne Status widerspricht ------------------------------------------

def test_null_rate_contradicting_the_chosen_source_blocks(session_factory):
    """Probe test_mixed_null_conflicting_with_observed: backfill:a am 10.08. ohne
    Status mit 12'071 (15 % ab), daily:b vollstaendig beobachtet -> E1 gesperrt
    («Herkunft unbekannt»), nie -371 und nie still daily:b; E2 unveraendert."""
    filled = [RATES[0], RATES[0]] + RATES[2:]
    with session_factory() as s:
        _seed(s, [("backfill:a", filled, lambda d: None if d == DATES[1] else "observed"),
                  ("daily:b", RATES, "observed")])
        got = _bundle(s)
    assert _got(got) == (None, None, _oracle()[2])
    (u,) = got["unavailable_scenarios"]
    assert u["id"] == "E1" and u["cause"] == "herkunft_unbekannt"
    assert "ohne Beobachtungsstatus backfill:a" in u["message"] and "2011-08-10" in u["message"]


def test_null_rate_agreeing_with_the_chosen_source_does_not_block(session_factory):
    with session_factory() as s:
        _seed(s, [("backfill:a", RATES, lambda d: None if d == DATES[1] else "observed"),
                  ("daily:b", RATES, "observed")])
        got = _bundle(s)
    assert _got(got) == _oracle() == (-237, 1584, -1446)


def test_carried_rate_contradicting_never_blocks_codex_case(session_factory):
    """Fortgeschriebene Kurse sind nie Beleg (auch nicht fuer eine Sperre): Codex-Fall -237."""
    filled = [RATES[0], RATES[0]] + RATES[2:]
    with session_factory() as s:
        _seed(s, [("backfill:a", filled, lambda d: "carried" if d == DATES[1] else "observed"),
                  ("daily:b", RATES, "observed")])
        assert _got(_bundle(s)) == (-237, 1584, -1446)


def test_rule_text_is_v2_and_names_the_unknown_block():
    from services.backtest_data import EVENT_OBSERVATION_RULE_VERSION

    assert EVENT_OBSERVATION_RULE_VERSION.startswith("event-observation.v2:")
    assert "fx-unknown-excluded-unless-conflict-over-100bp-then-blocked" in EVENT_OBSERVATION_RULE_VERSION


# --- -03 Nachlauf nur Status -------------------------------------------------------

class _Agg:
    def __init__(self, fx=None, prices=None, raises=None):
        self.fx, self.prices, self.raises, self.calls = fx or {}, prices or {}, raises, []

    def get_history(self, symbol, start, end):
        from services.market_data.exceptions import MarketDataError

        self.calls.append((symbol, start, end))
        if self.raises:
            raise MarketDataError(self.raises)
        if symbol == "CHF=X":
            bars = [_bar(symbol, d, Decimal(r) / 10000, currency="CHF") for d, r in self.fx.items()]
        elif symbol == "URTH":
            bars = [_bar(symbol, d, c, currency="USD") for d, c in self.prices.items()]
        else:
            bars = []
        return [b for b in bars if start <= b.date <= end]


def _seed_fx(s, rows):
    from models.snapshots import AssetClassFxHistory

    for d, (rate, status) in rows.items():
        s.add(AssetClassFxHistory(id=str(uuid.uuid4()), currency="USD", price_date=d, rate_to_chf_x10000=rate,
                                  source="backfill:CHF=X", created_at=NOW, updated_at=NOW, observation=status))
    s.commit()


def _fx_rows(s):
    from models.snapshots import AssetClassFxHistory

    return {r.price_date: (r.rate_to_chf_x10000, r.observation) for r in s.query(AssetClassFxHistory).all()}


def test_followup_never_touches_values_outside_the_event_dates(session_factory):
    """Probe test_followup_overwrites_observed_fx_outside_event_dates: der
    beobachtete 07.05.2012 bleibt 12'009, auch wenn der Abruf 12'100 liefert."""
    from services.market_data.asset_class_price_backfill import backfill_event_observation

    rows = {d: (r, None if d == DATES[1] else "observed") for d, r in zip(DATES, RATES)}
    rows["2012-05-07"] = (12009, "observed")
    agg = _Agg(fx={**dict(zip(DATES, RATES)), "2012-05-07": 12100})
    with session_factory() as s:
        _seed_fx(s, rows)
        result = backfill_event_observation(s, agg)
        s.commit()
        got = _fx_rows(s)
    assert result["status"] == "done" and result["confirmed"] == 1 and result["conflicts"] == []
    assert got["2012-05-07"] == (12009, "observed")
    assert got[DATES[1]] == (RATES[1], "observed")
    assert {d: v[0] for d, v in got.items() if d in DATES} == dict(zip(DATES, RATES))


def test_followup_conflict_keeps_the_stored_rate_and_the_block(session_factory):
    from services.market_data.asset_class_price_backfill import backfill_event_observation

    rows = {d: (r, None if d == DATES[1] else "observed") for d, r in zip(DATES, RATES)}
    agg = _Agg(fx={**dict(zip(DATES, RATES)), DATES[1]: RATES[1] + 50})
    with session_factory() as s:
        _seed_fx(s, rows)
        result = backfill_event_observation(s, agg)
        s.commit()
        got = _fx_rows(s)
    assert result["status"] == "blocked" and result["confirmed"] == 0
    (c,) = result["conflicts"]
    assert c["date"] == DATES[1] and c["stored_x10000"] == RATES[1] and c["fetched_x10000"] == RATES[1] + 50
    assert got[DATES[1]] == (RATES[1], None)  # Wert bleibt, Status bleibt offen -> Sperre bleibt


def _seed_legacy_prices(s, closes):
    from models.snapshots import AssetClassPriceHistory

    for d, c in closes.items():
        s.add(AssetClassPriceHistory(id=str(uuid.uuid4()), asset_class="Aktien", price_date=d,
                                     close_rappen=c * 100, currency="USD", source="backfill:URTH",
                                     created_at=NOW, updated_at=NOW))
    s.commit()


def test_followup_price_conflict_keeps_the_stored_close(session_factory):
    from models.snapshots import AssetClassPriceHistory
    from services.market_data.asset_class_price_backfill import backfill_event_observation

    agg = _Agg(prices={**dict(zip(DATES, EQ)), DATES[1]: 900})
    with session_factory() as s:
        _seed_legacy_prices(s, dict(zip(DATES, EQ)))
        result = backfill_event_observation(s, agg)
        s.commit()
        got = {r.price_date: (r.close_rappen, r.observation, r.provider, r.return_basis)
               for r in s.query(AssetClassPriceHistory).all()}
    assert result["status"] == "blocked" and result["confirmed"] == len(DATES) - 1
    assert [c["date"] for c in result["conflicts"]] == [DATES[1]]
    assert got[DATES[1]] == (85_000, None, None, None)
    assert got[DATES[0]] == (100_000, "observed", "yfinance", "TR")  # bestaetigt: Status + fehlende Herkunft


def test_followup_db_error_leaves_only_that_series_open(session_factory, monkeypatch):
    import services.market_data.asset_class_price_backfill as m
    from models.snapshots import AssetClassPriceHistory

    def boom(*a, **k):
        raise RuntimeError("DB weg")

    monkeypatch.setattr(m, "_confirm_fx_status", boom)
    agg = _Agg(prices=dict(zip(DATES, EQ)), fx=dict(zip(DATES, RATES)))
    with session_factory() as s:
        _seed_legacy_prices(s, dict(zip(DATES, EQ)))
        _seed_fx(s, {d: (r, None) for d, r in zip(DATES, RATES)})
        result = m.backfill_event_observation(s, agg)
        s.commit()
        price_status = {r.observation for r in s.query(AssetClassPriceHistory).all()}
        fx_status = {v[1] for v in _fx_rows(s).values()}
    assert result["status"] == "blocked" and any("DB-Fehler" in e["reason"] for e in result["errors"])
    assert price_status == {"observed"} and fx_status == {None}


# --- -04 Kundenportal -----------------------------------------------------------------

def test_customer_filter_keeps_only_the_neutral_reason():
    from core import customer_terms as terms
    from services.backtest_stress import compute_chf_event_bundle, customer_chf_events_in
    from tests.test_w41b2_event_followup import CAUSES, WEIGHTS, _case

    for cause in CAUSES:
        fx, prices = _case(cause)
        events = compute_chf_event_bundle(WEIGHTS, fx, prices, reference_currency="CHF")
        assert events["berater_hinweise"]  # Vorbedingung: der Beraterkanal hat den Hinweis
        payload = customer_chf_events_in({"stress_replay": {"chf_events": events},
                                          "depot": [{"ist_chf_events": events}]})
        for block in (payload["stress_replay"]["chf_events"], payload["depot"][0]["ist_chf_events"]):
            text = json.dumps(block, ensure_ascii=False)
            for leak in ("Systemverwaltung", terms.CHF_EVENT_ADVISOR_TITLE, "berater", "backfill:", "daily:",
                         "message", "fx_basis", "price_basis"):
                assert leak not in text, (cause, leak)
            assert block["unavailable_scenarios"][0]["grund"] == terms.CHF_EVENT_CAUSE_TEXTS[cause]
            assert block["texte"] == events["texte"] and block["scenarios"] == events["scenarios"]


@pytest.mark.timeout(600)
def test_portal_report_json_has_no_advisor_hint_with_release_on(session_factory, monkeypatch):  # noqa: F811
    import config
    from services.advisory_report import compute_advisory_report
    from services.advisory_report_cache import clear_all
    from tests.stress_fx_helpers import seed_flat_stress_fx
    from tests.test_depot_e2e_snapshot_identity import _seed_with_holdings

    monkeypatch.setattr(config.settings, "backtest_customer_release", True)
    clear_all()
    with session_factory() as s:
        mandate, advisor = _seed_with_holdings(s)
        seed_flat_stress_fx(s)
        advisor_view = compute_advisory_report(s, mandate, advisor=advisor)
        clear_all()
        portal = compute_advisory_report(s, mandate, client_facing=True)
    ev = advisor_view["stress_replay"]["chf_events"]
    assert ev and ev["unavailable_scenarios"] and ev.get("berater_hinweise"), ev  # Vorbedingung
    cev = portal["stress_replay"]["chf_events"]
    assert cev["unavailable_scenarios"] and all(set(u) <= {"id", "label", "period", "reason_code", "grund"}
                                                for u in cev["unavailable_scenarios"])
    text = json.dumps(portal, ensure_ascii=False)
    for leak in ("Systemverwaltung", "Für die Beratung", "berater_hinweis", "berater_titel"):
        assert leak not in text, leak
    assert "backfill:" not in json.dumps(portal["stress_replay"]) and "daily:" not in json.dumps(
        portal["stress_replay"])


# --- -05 Bedeutung von «observed» --------------------------------------------------

def test_observed_needs_a_venue_calendar_or_fx_source_and_weekday():
    from services.market_data.asset_class_price_backfill import _fresh_series, bar_observation

    wed, sat = "2024-01-10", "2024-01-13"
    assert bar_observation(_bar("SYN", wed, 1)) is None            # kein Handelsplatz: nie observed
    assert bar_observation(_bar("SYN", sat, 1)) == "carried"
    assert bar_observation(_bar("URTH", wed, 1), "XNYS") == "observed"
    # Kalender ohne Abdeckung: erster Werktag ab dem 9.1. nach dem letzten belegten
    # NYSE-Jahr. int4d (#1190 x #1193): fest «2027-01-05» war ab #1193 (NYSE bis 2028
    # belegt) ein Handelstag und damit zu Recht «observed».
    from datetime import date, timedelta
    from services.trading_calendar import CALENDAR_CONFIRMED_THROUGH_YEAR_BY_VENUE
    beyond = date(CALENDAR_CONFIRMED_THROUGH_YEAR_BY_VENUE["XNYS"] + 1, 1, 9)
    while beyond.weekday() >= 5:
        beyond += timedelta(days=1)
    assert bar_observation(_bar("URTH", beyond.isoformat(), 1), "XNYS") is None
    assert bar_observation(_bar("URTH", "2027-01-05", 1), "XNYS") == "observed"  # ab #1193 belegt
    assert bar_observation(_bar("CHF=X", wed, 1), fx=True) == "observed"
    assert bar_observation(_bar("CHF=X", wed, 1, source=""), fx=True) is None  # Quelle nicht belegt
    for day in (sat, "2024-01-14", "2024-01-01", "2024-12-25"):
        assert bar_observation(_bar("CHF=X", day, 1), fx=True) == "carried", day
    fresh, *_r = _fresh_series("Aktien", [_bar("SYN", wed, 100, currency="USD")], expected_symbol=None)
    assert fresh[wed][3] is None


# --- -06 / -07 / -08 Mutantenluecken --------------------------------------------------

@pytest.mark.parametrize("other,blocked", [(10100, False), (10101, True)])
def test_conflict_at_exactly_one_percent_is_not_blocked(other, blocked):
    """10000 * |a - b| > 100 * min(a, b): bei 10'000 gegen 10'100 genau 1 % -> nicht gesperrt."""
    from services.backtest_stress import _EventDataMissing, _fx_conflict
    from tests.test_w41b2_event_followup import _fx

    assert _fx_conflict(10000, other) is blocked and _fx_conflict(other, 10000) is blocked
    rates = {d: 10000 + 37 * i for i, d in enumerate(DATES)}
    fx = _fx({"backfill:a": rates, "daily:b": dict(rates, **{DATES[0]: other})})
    if blocked:
        with pytest.raises(_EventDataMissing):
            fx.source_for("EUR", DATES[:2])
    else:
        assert fx.source_for("EUR", DATES[:2]) in ("backfill:a", "daily:b")


def test_extending_never_overwrites_a_set_status(session_factory):
    """Gespeichert beobachtet, der Abruf sagt am selben Tag fortgeschrieben (Umsatz 0):
    der gesetzte Status bleibt; nur der Tag ohne Status erhaelt ihn."""
    from models.snapshots import AssetClassPriceHistory
    from services.market_data.asset_class_price_backfill import backfill_asset_class_prices

    class Agg:
        def get_history(self, symbol, start, end):
            if symbol != "URTH":  # h357a: Wechselkurs mit eigenem Symbol (vorher URTH-Kurse als USD/CHF)
                return [_bar(symbol, d, "0.9", currency="CHF") for d in ("2024-01-09", "2024-01-10", "2024-01-11")]
            return [_bar("URTH", "2024-01-09", 100, volume=0), _bar("URTH", "2024-01-10", 101, volume=0),
                    _bar("URTH", "2024-01-11", 102, volume=10)]

    with session_factory() as s:
        for d, c, st in (("2024-01-09", 10000, "observed"), ("2024-01-10", 10100, None)):
            s.add(AssetClassPriceHistory(id=str(uuid.uuid4()), asset_class="Aktien", price_date=d,
                                         close_rappen=c, currency="USD", source="backfill:URTH",
                                         created_at=NOW, updated_at=NOW, provider="yfinance", return_basis="TR",
                                         symbol="URTH", adjustment_as_of="x", observation=st))
        s.commit()
        res = backfill_asset_class_prices(s, Agg(), from_year=2024, to_year=2024,
                                          symbol_map={"Aktien": "URTH"}, overwrite=False)
        s.commit()
        got = {r.price_date: r.observation for r in s.query(AssetClassPriceHistory).all()}
    assert res["errors"] == [], res["errors"]
    assert got == {"2024-01-09": "observed", "2024-01-10": "carried", "2024-01-11": "observed"}


@pytest.mark.parametrize("price_carried,expect", [(True, "fortgeschrieben"), (False, "herkunft_unbekannt")])
def test_two_causes_report_the_first_in_computation_order(session_factory, price_carried, expect):
    """Probe test_two_causes_at_once: Aktie 10.08. fortgeschrieben (Phase a, Kurs),
    FX a 10.08. fortgeschrieben, FX b 06.09. ohne Status -> E1 «fortgeschrieben»
    (Kurs vor Wechselkurs). Ohne den Kursgrund: «Herkunft unbekannt» (FX:
    unbekannt vor fortgeschrieben)."""
    fx_rows = [("backfill:a", RATES, lambda d: "carried" if d == DATES[1] else "observed"),
               ("daily:b", RATES, lambda d: None if d == DATES[2] else "observed")]
    obs = (lambda d: "carried" if d == DATES[1] else "observed") if price_carried else "observed"
    with session_factory() as s:
        _seed(s, fx_rows, price_obs=obs)
        got = {u["id"]: u["cause"] for u in _bundle(s)["unavailable_scenarios"]}
    assert got == {"E1": expect}


# --- -09 Backoff ----------------------------------------------------------------------

def test_followup_backs_off_to_weekly_after_three_failures(session_factory, monkeypatch):
    import services.market_data.factory as factory
    from services.market_data_daily_refresh import (
        event_observation_followup_status, run_event_observation_followup,
    )

    agg = _Agg(raises="kein Netz")
    monkeypatch.setattr(factory, "build_default_aggregator", lambda: agg)
    t0 = datetime.datetime(2027, 1, 2, 9, tzinfo=datetime.UTC)
    with session_factory() as s:
        _seed_fx(s, {d: (r, None) for d, r in zip(DATES, RATES)})
        for day in range(3):
            assert run_event_observation_followup(s, now=t0 + datetime.timedelta(days=day))["status"] == "blocked"
        calls = len(agg.calls)
        status = event_observation_followup_status()
        assert status["failures"] == 3 and status["backoff_until"].startswith("2027-01-11")
        assert "kein Netz" in json.dumps(status["errors"], ensure_ascii=False)
        held = run_event_observation_followup(s, now=t0 + datetime.timedelta(days=8))
        assert held["status"] == "backoff" and len(agg.calls) == calls  # kein Abruf
        agg.raises = None
        agg.fx = dict(zip(DATES, RATES))
        done = run_event_observation_followup(s, now=t0 + datetime.timedelta(days=9))
        assert done["status"] == "done" and event_observation_followup_status()["failures"] == 0


def test_advisor_hint_is_honest_about_the_followup():
    from core import customer_terms as terms

    hint = terms.CHF_EVENT_ADVISOR_HINTS["herkunft_unbekannt"]
    assert "automatisch neu" not in hint and "bestätigt" in hint and "wöchentlich" in hint
    assert "ß" not in hint


# --- -10 kein Nachlauf-Job in Tests ---------------------------------------------------

def test_no_followup_job_under_tests(monkeypatch):
    from unittest.mock import MagicMock

    import config
    import price_updater

    assert config.settings.market_data_event_followup_enabled is False  # conftest
    assert config.Settings.model_fields["market_data_event_followup_enabled"].default is True
    monkeypatch.setattr(price_updater.settings, "market_data_daily_refresh_enabled", True)
    fake = MagicMock()
    price_updater._register_event_observation_followup(fake)
    assert fake.add_job.call_count == 0
