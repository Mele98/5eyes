"""Pruefer A1199 (H-366) zu #1199 (Stressparitaet), drei Auflagen.

A1199-01 (P2): Wechselkurszeilen ohne Beobachtungsstatus (Altbestand, NULL)
    zaehlten am unterjaehrigen Katalog-Ereignistag (Covid-Tief 23.3.2020) als
    Beobachtung -- E1/E2 verlangen dagegen ``observed``. Jetzt gilt am
    Ereignistag dieselbe Regel: nur ``observed``; NULL sperrt. Der Nachlauf
    (``pending_event_observation``) nimmt die Ereignistage des Katalogs auf --
    abgeleitet aus ``fx_windows``, nie eine feste Liste -- und bestaetigt nur
    (gleicher Wert), ueberschreibt nie. Jahresende (letzte Beobachtung bis 10
    Tage) und die amtlichen SNB-Monatszeilen bleiben kalenderbasiert.
A1199-02 (P3): «Backtest unveraendert» -- der Backtest liest fortgeschriebene
    Wechselkurse weiter (``exclude_carried=False``); Waechter gegen Mutant S3.
A1199-03 (P3): Katalogwaechter -- jeder unterjaehrige Ereignistag ist laut
    Handelskalender ein FX-Handelstag (sonst waere das Szenario dauerhaft gesperrt).

Kurse: USD/CHF und EUR/CHF wie h317 (EZB/SNB-Referenz, 23.3.2020 USD/CHF
0.9821, EUR/CHF 1.0590); Stichtag der Pruefung fest 2027-01-02 (keine Wanduhr).
"""
from __future__ import annotations

import datetime
import inspect
import uuid
from decimal import Decimal
from fractions import Fraction

import pytest

from tests.test_depot_snapshot_ist_stress import session_factory  # noqa: F401
from tests.test_h292_bt01_backtest_fx import sf  # noqa: F401

NOW = datetime.datetime(2027, 1, 2, tzinfo=datetime.UTC).isoformat()
COVID = "covid_2020"
EVENT = "2020-03-23"
W = {"equities": 4000, "bonds": 3000, "real_estate": 1000, "alternatives": 1000, "liquidity": 1000}
# USD->CHF x10000 (h317): Jahresenden des Covid-Fensters und der Ereignistag
USD = {"2019-12-31": 9683, EVENT: 9821, "2020-12-31": 8812}
EUR = {"2019-12-31": 10854, EVENT: 10590, "2020-12-31": 10802}
FX_SYMBOL = "CHF=X"
# [INT] int4e (#1186 d1chf2 x #1190 d1chf3 x #1199): fuer eine CHF-Referenz rechnet
# der Stress die Obligationen mit der Schweizer Reihe in CHF (Covid: Phase 1
# Modellreihe SNB -294, Phase 2 Rest bis Referenzpaket 2020 = 396; Handwerte wie
# test_d1chf3_stress_model). Literale, keine Produktfunktion.
CHF_BONDS_COVID_BPS = (-294, 396)
# ohne Obligationen-Gewicht gelten die Katalogzellen (alle Szenarien, d1chf2)
W_NO_BONDS = {"equities": 7000, "bonds": 0, "real_estate": 1000, "alternatives": 1000, "liquidity": 1000}


@pytest.fixture(autouse=True)
def _released_stress_model(monkeypatch, tmp_path):
    """h357b: diese Tests pruefen die Kursregel am Ereignistag (Covid mit
    Obligationen Schweiz). Die Covid-Phase 1 traegt nur die Modellreihe; sie
    rechnet im Kundenkanal erst mit Freigabe -- hier deshalb mit gueltigem
    Freigabeeintrag (der Zustand ohne Freigabe: test_h357b_stress_model_release)."""
    from tests.stress_fx_helpers import install_stress_model_release

    install_stress_model_release(monkeypatch, tmp_path)


def _fx(s, ccy, d, x10000, obs, source=f"backfill:{FX_SYMBOL}"):
    from models.snapshots import AssetClassFxHistory

    s.add(AssetClassFxHistory(id=str(uuid.uuid4()), currency=ccy, price_date=d, rate_to_chf_x10000=x10000,
                              source=source, created_at=NOW, updated_at=NOW, observation=obs))


def _seed(s, *, usd_event="observed", eur_event="observed", year_end=None):
    """Jahresenden bewusst OHNE Status (``year_end``=None: Altbestand) -- dort
    bleibt die Regel kalenderbasiert; nur der Ereignistag verlangt ``observed``."""
    for ccy, table, event_status in (("USD", USD, usd_event), ("EUR", EUR, eur_event)):
        for d, x in table.items():
            source = f"backfill:{FX_SYMBOL}" if ccy == "USD" else "backfill:EURCHF=X"
            _fx(s, ccy, d, x, event_status if d == EVENT else year_end, source=source)
    s.commit()


def _covid(s, ref="CHF"):
    from services.backtest_stress import StressFx, compute_stress_bundle

    bundle = compute_stress_bundle(W, StressFx(s, ref))
    shown = {sc["id"]: sc for sc in bundle["scenarios"]}
    missing = {u["id"]: u for u in bundle["unavailable_scenarios"]}
    return shown.get(COVID), missing.get(COVID), bundle


def _covid_oracle(ref):
    """Unabhaengig (Fraction): zwei Phasen, je Klasse (1+r)*fx1/fx0 - 1."""
    from core.stress_catalog import STRESS_CATALOG, STRESS_CATALOG_CURRENCY

    entries = next(sc for sc in STRESS_CATALOG if sc["id"] == COVID)["annual_returns_bps"]
    windows = (("2019-12-31", EVENT), (EVENT, "2020-12-31"))

    def chf(ccy, d):
        return Fraction(1) if ccy == "CHF" else Fraction({"USD": USD, "EUR": EUR}[ccy][d], 10000)

    path = peak = Fraction(1)
    mdd = Fraction(0)
    for phase, (entry, (d0, d1)) in enumerate(zip(entries, windows)):
        port = Fraction(0)
        for b, w in W.items():
            r = Fraction(entry[b], 10000)
            c = STRESS_CATALOG_CURRENCY[b]
            if ref == "CHF" and b == "bonds":  # [INT] int4e: Schweizer Reihe, in CHF
                r, c = Fraction(CHF_BONDS_COVID_BPS[phase], 10000), "CHF"
            if c != ref:
                r = (1 + r) * (chf(c, d1) / chf(ref, d1)) / (chf(c, d0) / chf(ref, d0)) - 1
            port += Fraction(w, 10000) * r
        path *= 1 + port
        peak = max(peak, path)
        mdd = max(mdd, (peak - path) / peak)
    return (path - 1) * 10000, mdd * 10000


# --- A1199-01: Status am Ereignistag ------------------------------------------
def test_event_dates_are_derived_from_the_catalog_never_hard_wired():
    from core.stress_catalog import STRESS_CATALOG, fx_windows, stress_event_dates

    independent = set()
    for scenario in STRESS_CATALOG:
        for start, end in fx_windows(scenario):
            for d in (start, end):
                if (d[5:7], d[8:10]) != ("12", "31"):
                    independent.add(d)
    assert stress_event_dates() == tuple(sorted(independent)) == (EVENT,)


def test_new_catalog_event_day_flows_into_rule_and_followup(monkeypatch):
    import core.stress_catalog as catalog
    from services.market_data.asset_class_price_backfill import event_fx_dates, event_price_dates

    monkeypatch.setitem(catalog._FX_WINDOWS, "global_financial_crisis_2008",
                        (("2007-12-31", "2009-03-09"), ("2009-03-09", "2009-12-31")))
    assert catalog.stress_event_dates() == ("2009-03-09", EVENT)
    assert {"2009-03-09", EVENT} <= set(event_fx_dates())
    # Kurse der Katalogszenarien kommen aus dem Katalog -> keine Statuspflicht dort
    assert "2009-03-09" not in event_price_dates() and EVENT not in event_price_dates()


@pytest.mark.parametrize("ref", ["CHF", "EUR"])
def test_observed_on_the_event_day_computes_like_the_fraction_oracle(session_factory, ref):
    with session_factory() as s:
        _seed(s)
        shown, missing, bundle = _covid(s, ref)
    assert missing is None, missing
    cum, mdd = _covid_oracle(ref)
    assert abs(shown["cumulative_return_bps"] - cum) <= Fraction(1, 2)
    assert abs(shown["max_drawdown_bps"] - mdd) <= Fraction(1, 2)
    used = {(u["currency"], u["date"]): u["observed"] for u in bundle["fx_basis"]}
    assert used[("USD", EVENT)] == EVENT
    # Jahresende ohne Status (Altbestand) zaehlt weiter kalenderbasiert
    assert used[("USD", "2020-12-31")] == "2020-12-31"


@pytest.mark.parametrize("ref,usd,eur", [
    ("CHF", None, "observed"),      # USD ohne Status am Ereignistag
    ("EUR", "observed", None),      # Referenzwaehrung ohne Status: A legitimiert B nicht
    ("EUR", None, "observed"),
    ("CHF", "carried", "observed"),
])
def test_row_without_status_on_the_event_day_blocks_like_e1_e2(session_factory, ref, usd, eur):
    with session_factory() as s:
        _seed(s, usd_event=usd, eur_event=eur)
        shown, missing, _bundle = _covid(s, ref)
    assert shown is None, shown
    assert missing["reason_code"] == "BACKTEST_FX_RATE_MISSING"
    assert EVENT in missing["message"]
    assert "cumulative_return_bps" not in missing and "max_drawdown_bps" not in missing


def test_better_ranked_row_without_status_is_not_rescued_by_another_source(session_factory):
    """Die gewaehlte Zeile (Quellenprioritaet backfill vor uebrigen) entscheidet;
    eine beobachtete Zeile einer nachrangigen Quelle legitimiert sie nicht still."""
    with session_factory() as s:
        _seed(s, usd_event=None)
        _fx(s, "USD", EVENT, 9821, "observed", source="yfinance:other")
        s.commit()
        shown, missing, _bundle = _covid(s)
    assert shown is None and missing["reason_code"] == "BACKTEST_FX_RATE_MISSING"


def test_snb_monthly_reference_rows_stay_exempt(session_factory):
    """Amtliche SNB-Monatszeilen (ohne Status) tragen Stagflation/Dotcom weiter.

    [INT] int4e: Mit Obligationen-Gewicht sind Stagflation/Dotcom fuer CHF seit
    d1chf2/d1chf3 «nicht berechnet» (keine Schweizer Reihe) -- das ist kein
    Kursgrund. Die Kursregel wird deshalb ohne Obligationen geprueft (Katalogzellen);
    mit Obligationen darf der Ausfall nur den Referenzreihen-Grund tragen."""
    from services.market_data.asset_class_price_backfill import import_snb_reference_fx

    with session_factory() as s:
        import_snb_reference_fx(s)
        s.commit()
        _seed(s)
        from services.backtest_stress import StressFx, compute_stress_bundle

        bundle = compute_stress_bundle(W_NO_BONDS, StressFx(s, "CHF"))
        with_bonds = compute_stress_bundle(W, StressFx(s, "CHF"))
    shown = {sc["id"] for sc in bundle["scenarios"]}
    assert {"stagflation_1973_1974", "dotcom_2000_2002", COVID} <= shown, bundle["unavailable_scenarios"]
    missing = {u["id"]: str(u["reason_code"]) for u in with_bonds["unavailable_scenarios"]}
    assert COVID in {sc["id"] for sc in with_bonds["scenarios"]}
    # (2022 hat in diesem Aufbau keine Kurse; das betrifft die Regel hier nicht)
    assert {sid: missing.get(sid) for sid in ("stagflation_1973_1974", "dotcom_2000_2002")} == {
        sid: "STRESS_REFERENCE_SERIES_MISSING" for sid in ("stagflation_1973_1974", "dotcom_2000_2002")}, missing


class _Aggregator:
    def __init__(self, rates):
        self.rates, self.calls = rates, []

    def get_history(self, symbol, start, end):
        from services.market_data.base import Bar

        self.calls.append((symbol, start, end))
        out = []
        for d, x in self.rates.get(symbol, {}).items():
            day = datetime.date.fromisoformat(d)
            if start <= day <= end:
                c = Decimal(x) / 10000
                out.append(Bar(symbol=symbol, date=day, open=c, high=c, low=c, close=c, adjusted_close=c,
                               currency="CHF", volume=None, source="yfinance"))
        return out


def _usd_rows(s):
    from models.snapshots import AssetClassFxHistory

    return {r.price_date: (r.rate_to_chf_x10000, r.observation)
            for r in s.query(AssetClassFxHistory).filter_by(currency="USD").all()}


def test_followup_confirms_the_catalog_event_day_and_covid_returns(session_factory):
    from services.market_data.asset_class_price_backfill import (
        backfill_event_observation, pending_event_observation,
    )

    with session_factory() as s:
        _seed(s, usd_event=None, eur_event="observed")
        assert pending_event_observation(s)["fx"] == ["USD"]
        assert _covid(s)[0] is None
        agg = _Aggregator({FX_SYMBOL: {EVENT: USD[EVENT]}})
        result = backfill_event_observation(s, agg)
        s.commit()
        assert result["status"] == "done" and result["confirmed"] == 1 and result["conflicts"] == []
        assert _usd_rows(s)[EVENT] == (USD[EVENT], "observed")
        # nur der Ereignistag; die Jahresenden ohne Status bleiben unberuehrt
        assert _usd_rows(s)["2019-12-31"] == (USD["2019-12-31"], None)
        shown, missing, _b = _covid(s)
        assert missing is None and abs(shown["cumulative_return_bps"] - _covid_oracle("CHF")[0]) <= Fraction(1, 2)
        assert pending_event_observation(s)["fx"] == []


def test_followup_never_overwrites_a_differing_value(session_factory):
    from services.market_data.asset_class_price_backfill import backfill_event_observation

    with session_factory() as s:
        _seed(s, usd_event=None)
        agg = _Aggregator({FX_SYMBOL: {EVENT: USD[EVENT] + 1}})
        result = backfill_event_observation(s, agg)
        s.commit()
        assert result["status"] == "blocked" and result["confirmed"] == 0
        assert [c["date"] for c in result["conflicts"]] == [EVENT]
        assert _usd_rows(s)[EVENT] == (USD[EVENT], None)  # Wert und Status unveraendert
        assert _covid(s)[0] is None


# --- A1199-02: Backtest unveraendert --------------------------------------------
def test_fx_loader_default_keeps_carried_rows_for_the_backtest(session_factory):
    """Mutant S3 (Standard ``exclude_carried=True``) verwirft den fortgeschriebenen
    Kurs am 31.12.; der Backtest liest ihn wie bisher (Jahresende <= 10 Tage)."""
    from services.backtest_data import _FxTable, _load_fx_to_chf

    with session_factory() as s:
        _fx(s, "USD", "2024-12-30", 9000, "observed")
        _fx(s, "USD", "2024-12-31", 9100, "carried")
        s.commit()
        loaded = _load_fx_to_chf(s, {"USD"})
        assert loaded["USD"][0] == ["2024-12-30", "2024-12-31"]
        assert _FxTable(s, ["USD"]).year_end("USD", "CHF", 2024) == pytest.approx(0.91, abs=1e-12)
        assert _load_fx_to_chf(s, {"USD"}, exclude_carried=True)["USD"][0] == ["2024-12-30"]


def test_backtest_calls_the_fx_loader_without_excluding_carried(sf, monkeypatch):
    """Beide Backtestwege (Jahresrenditen und Tagesreihe) laden mit
    ``exclude_carried=False`` -- effektiver Wert, auch wenn der Standard kippt."""
    import services.backtest_data as bd
    from tests.test_cdx02_trading_calendar_year_end import _seed as seed_prices
    from tests.test_cdx02_trading_calendar_year_end import _sessions
    from tests.test_h292_bt01_backtest_fx import DE, _annual, _mandate, _run
    from tests.test_h310a_backtest_daily_truth import _random_walk

    real = bd._load_fx_to_chf
    seen = []

    def spy(*args, **kwargs):
        bound = inspect.signature(real).bind(*args, **kwargs)
        bound.apply_defaults()
        seen.append(bound.arguments["exclude_carried"])
        return real(*args, **kwargs)

    monkeypatch.setattr(bd, "_load_fx_to_chf", spy)
    mid = _mandate(sf)
    _annual(sf, 2022, {de: 1000 for de in DE}, currency="USD")
    with sf() as s:
        _fx(s, "USD", "2021-12-31", 10000, "observed")
        _fx(s, "USD", "2022-12-30", 9000, "observed")
        _fx(s, "USD", "2022-12-31", 9000, "carried")
        s.commit()
    _run(sf, mid)
    annual_calls = len(seen)
    days = _sessions("XNYS", datetime.date(2019, 12, 31), datetime.date(2024, 12, 31))
    seed_prices(sf, _random_walk(days, 77), source="backfill:URTH", currency="USD")
    res = _run(sf, mid, resolution="daily")
    assert res["resolution_used"] == "daily", res.get("blocked")
    assert annual_calls >= 1 and len(seen) > annual_calls, seen
    assert seen and all(v is False for v in seen), seen


# --- A1199-03: Katalogwaechter Handelskalender ----------------------------------
def _not_fx_trading_days(dates):
    from services.market_data.asset_class_price_backfill import is_fx_fixing_day
    from services.trading_calendar import VENUE_NYSE, is_trading_day

    bad = []
    for d in dates:
        day = datetime.date.fromisoformat(d)
        # FX-Handelstag (Kalender der Beobachtungsregel: Werktag ohne 1.1./25.12.)
        # und Sitzung der Katalog-Proxies (USD, New Yorker Boerse).
        if not is_fx_fixing_day(day) or is_trading_day(VENUE_NYSE, day) is not True:
            bad.append(d)
    return bad


def test_every_intra_year_catalog_boundary_is_an_fx_trading_day():
    from core.stress_catalog import stress_event_dates

    assert stress_event_dates(), "Katalog ohne Ereignistag: Waechter waere leer"
    assert _not_fx_trading_days(stress_event_dates()) == []


@pytest.mark.parametrize("bad", ["2020-03-21", "2020-03-22", "2019-12-25", "2020-01-01", "2020-04-10"])
def test_catalog_guard_turns_red_on_weekend_or_holiday(monkeypatch, bad):
    """Sa/So, Weihnachten, Neujahr (FX ohne Fixing), Karfreitag (Boerse zu)."""
    import core.stress_catalog as catalog

    monkeypatch.setitem(catalog._FX_WINDOWS, COVID, (("2019-12-31", bad), (bad, "2020-12-31")))
    assert _not_fx_trading_days(catalog.stress_event_dates()) == [bad]
