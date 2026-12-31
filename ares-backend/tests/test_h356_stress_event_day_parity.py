"""Codex H-356, Auflage zu #1179 (Stressparitaet): verschobener Ereignisstichtag,
zwei Reihen -- nur Reihe A hat am Ereignistag eine Beobachtung, Reihe B fehlt.

* A legitimiert B nie (keine Kalender- oder Tagesgleichheit ueber Reihen).
* Am Ereignistag wird nichts still fortgeschrieben: weder eine aeltere
  Beobachtung «innerhalb der Altersgrenze» noch eine als ``carried`` markierte
  Zeile gilt als Ereigniskurs.

Zwei Rechenwege:

1. CHF-Ereignisse E1/E2 (``chf_event_bundle_for``): Tageskurse je Anlageklasse und
   Wechselkurse je Waehrung genau am Stichtag (Bestand, hier als Waechter).
2. Katalogszenarien (``StressFx``, ``services/backtest_stress.py``): Vorher nahm
   ``_observed`` an einer unterjaehrigen Phasengrenze die letzte Beobachtung der
   letzten 7 Tage und auch fortgeschriebene Zeilen -- das ist keine Pruefung des
   eigenen Ereigniskurses. Jetzt: am Ereignistag nur die eigene Beobachtung genau
   an diesem Tag; am Jahresende (31.12. oft ohne Handel) weiter die letzte
   Beobachtung bis 10 Tage, fortgeschriebene Zeilen nie.

Kurse synthetisch; Stichtag der Pruefung fest (keine Wanduhr).
"""
from __future__ import annotations

import datetime
import uuid

import pytest

from tests.test_depot_snapshot_ist_stress import session_factory  # noqa: F401

NOW = datetime.datetime(2027, 1, 2, tzinfo=datetime.UTC).isoformat()

# --- 1. E1/E2 mit verschobenem E2-Beginn (13.1. statt 14.1.2015) -------------
SHIFTED_WINDOWS = (
    {"id": "E1", "phases": ({"key": "a", "start": "2011-06-30", "end": "2011-08-10"},
                            {"key": "b", "start": "2011-08-10", "end": "2011-09-06"})},
    {"id": "E2", "phases": ({"key": "a", "start": "2015-01-13", "end": "2015-01-16"},)},
)
E_DATES = ["2011-06-30", "2011-08-10", "2011-09-06", "2015-01-13", "2015-01-16"]
SHIFTED = "2015-01-13"


@pytest.fixture()
def shifted_events(monkeypatch):
    import core.stress_chf_events as events
    import services.backtest_stress as stress

    monkeypatch.setattr(events, "CHF_EVENT_WINDOWS", SHIFTED_WINDOWS)
    monkeypatch.setattr(stress, "CHF_EVENT_WINDOWS", SHIFTED_WINDOWS)
    assert SHIFTED in events.chf_event_dates()


def _price(s, asset_class, d, close, ccy, obs="observed"):
    from models.snapshots import AssetClassPriceHistory

    s.add(AssetClassPriceHistory(id=str(uuid.uuid4()), asset_class=asset_class, price_date=d,
                                 close_rappen=close, currency=ccy, source="yfinance:test", created_at=NOW,
                                 updated_at=NOW, provider="yfinance", return_basis="TR", observation=obs))


def _fx(s, ccy, d, x10000, obs="observed", source="yfinance:test"):
    from models.snapshots import AssetClassFxHistory

    s.add(AssetClassFxHistory(id=str(uuid.uuid4()), currency=ccy, price_date=d, rate_to_chf_x10000=x10000,
                              source=source, created_at=NOW, updated_at=NOW, observation=obs))


def _seed_events(s, *, bonds_on_shifted=None, usd_on_shifted="observed"):
    """A = Aktien (EUR), B = Obligationen (USD). ``bonds_on_shifted``: None =
    kein Kurs am verschobenen Stichtag (nur Vortag), sonst Status der Zeile."""
    for i, d in enumerate(E_DATES):
        _price(s, "Aktien", d, 100_000 + 1000 * i, "EUR")
        _fx(s, "EUR", d, 12_000 - 100 * i)
        if d == SHIFTED:
            _price(s, "Obligationen", "2015-01-12", 100_500, "USD")
            _fx(s, "USD", "2015-01-12", 10_200)
            if bonds_on_shifted is not None:
                _price(s, "Obligationen", d, 100_500, "USD", obs=bonds_on_shifted)
            if usd_on_shifted is not None:
                _fx(s, "USD", d, 10_150, obs=usd_on_shifted)  # != Kurs am 16.1. (sonst «konstant»)
            continue
        _price(s, "Obligationen", d, 100_000 + 500 * i, "USD")
        _fx(s, "USD", d, 10_000 + 50 * i)
    s.commit()


def _events(s):
    from services.backtest_stress import chf_event_bundle_for

    bundle = chf_event_bundle_for(s, {"equities": 6000, "bonds": 4000}, "CHF")
    return ({x["id"] for x in bundle["scenarios"]},
            {u["id"]: u for u in bundle["unavailable_scenarios"]})


def test_events_positive_control_both_series_observed(session_factory, shifted_events):
    with session_factory() as s:
        _seed_events(s, bonds_on_shifted="observed")
        shown, missing = _events(s)
    assert shown == {"E1", "E2"} and missing == {}


@pytest.mark.parametrize("bonds,cause", [(None, "kurs_fehlt"), ("carried", "fortgeschrieben")])
def test_events_series_a_does_not_legitimise_series_b_on_the_shifted_day(session_factory, shifted_events,
                                                                         bonds, cause):
    with session_factory() as s:
        _seed_events(s, bonds_on_shifted=bonds)
        shown, missing = _events(s)
    assert shown == {"E1"}
    assert missing["E2"]["reason_code"] == "STRESS_HISTORY_DATA_MISSING" and missing["E2"]["cause"] == cause
    assert "cumulative_return_bps" not in missing["E2"]
    assert SHIFTED in missing["E2"]["message"]


@pytest.mark.parametrize("usd", [None, "carried"])
def test_events_fx_of_currency_a_does_not_legitimise_currency_b(session_factory, shifted_events, usd):
    with session_factory() as s:
        _seed_events(s, bonds_on_shifted="observed", usd_on_shifted=usd)
        shown, missing = _events(s)
    assert shown == {"E1"} and set(missing) == {"E2"}
    assert "USD" in missing["E2"]["message"] and "EUR" not in missing["E2"]["message"]


# --- 2. Katalog (StressFx) mit verschobenem Covid-Tief (24.3. statt 23.3.2020) --
COVID = "covid_2020"
SHIFTED_COVID = (("2019-12-31", "2020-03-24"), ("2020-03-24", "2020-12-31"))
W = {"equities": 4000, "bonds": 3000, "real_estate": 1000, "alternatives": 1000, "liquidity": 1000}


@pytest.fixture()
def shifted_covid(monkeypatch):
    import core.stress_catalog as catalog

    monkeypatch.setitem(catalog._FX_WINDOWS, COVID, SHIFTED_COVID)
    assert catalog.fx_windows({"id": COVID}) == SHIFTED_COVID


def _seed_catalog(s, *, eur_on_event, eur_year_end="observed"):
    """EUR-Mandat: USD (A) und EUR (B) je -> CHF. A hat am 24.3. eine Beobachtung.
    ``eur_on_event``: None = B nur am 23.3. (1 Tag aelter), sonst Status am 24.3."""
    for d, x in (("2019-12-31", 9683), ("2020-03-24", 9790), ("2020-12-31", 8812)):
        _fx(s, "USD", d, x)
    _fx(s, "EUR", "2019-12-31", 10854)
    _fx(s, "EUR", "2020-03-23", 10590)
    if eur_on_event is not None:
        _fx(s, "EUR", "2020-03-24", 10600, obs=eur_on_event)
    _fx(s, "EUR", "2020-12-30", 10820)
    if eur_year_end is not None:
        _fx(s, "EUR", "2020-12-31", 10820, obs=eur_year_end)
    s.commit()


def _covid(s):
    from services.backtest_stress import StressFx, compute_stress_bundle

    bundle = compute_stress_bundle(W, StressFx(s, "EUR"))
    shown = {sc["id"]: sc for sc in bundle["scenarios"]}
    missing = {u["id"]: u for u in bundle["unavailable_scenarios"]}
    return shown.get(COVID), missing.get(COVID), bundle


def test_catalog_positive_control_both_currencies_observed_on_the_event_day(session_factory, shifted_covid):
    with session_factory() as s:
        _seed_catalog(s, eur_on_event="observed")
        shown, missing, bundle = _covid(s)
    assert missing is None and shown is not None
    used = {(u["currency"], u["date"]): u["observed"] for u in bundle["fx_basis"]}
    assert used[("EUR", "2020-03-24")] == "2020-03-24" and used[("USD", "2020-03-24")] == "2020-03-24"


@pytest.mark.parametrize("eur", [None, "carried"])
def test_catalog_event_day_needs_the_own_observation_of_each_series(session_factory, shifted_covid, eur):
    """Vorher: B wurde am Ereignistag mit dem 23.3. (Altersgrenze 7 Tage) bzw. mit der
    fortgeschriebenen Zeile gerechnet -- still fortgeschrieben, von A «gedeckt»."""
    with session_factory() as s:
        _seed_catalog(s, eur_on_event=eur)
        shown, missing, _bundle = _covid(s)
    assert shown is None, shown
    assert missing["reason_code"] == "BACKTEST_FX_RATE_MISSING"
    assert "cumulative_return_bps" not in missing and "max_drawdown_bps" not in missing


def test_catalog_year_end_skips_a_carried_row_and_uses_the_last_observation(session_factory, shifted_covid):
    """Jahresende bleibt kalenderbasiert (letzte Beobachtung bis 10 Tage), eine als
    fortgeschrieben markierte Zeile am 31.12. ist aber nie die Beobachtung."""
    with session_factory() as s:
        _seed_catalog(s, eur_on_event="observed", eur_year_end="carried")
        shown, missing, bundle = _covid(s)
    assert missing is None and shown is not None
    used = {(u["currency"], u["date"]): u["observed"] for u in bundle["fx_basis"]}
    assert used[("EUR", "2020-12-31")] == "2020-12-30"


def test_stress_fx_rule_constants():
    import services.backtest_stress as stress

    assert stress.STRESS_FX_MAX_STALENESS_DAYS == 0
    assert stress.STRESS_FX_MAX_STALENESS_YEAR_END_DAYS == 10
