"""d1chf2 (H-354): Referenzpaket, Start-Seed, Bloomberg-Liquiditaet, Upgrade-Pfad.

Befunde (Pruefer A1186, H-354):
* P1-A: Die Jahreswerte 2015-2017 und 2025 der Schweizer Anleihen waren
  veroeffentlicht, aber nicht erfasst -- der Normalfall-Backtest bis 2025 war
  gesperrt.
* P1-B: Bei Firmen mit Bloomberg schrieb der Backfill keine Liquiditaet CHF
  (erste Zeile ohne Handelskalender); dazu ein Methodenwechsel LIBOR -> SARON.
* P2-C: Nach dem Update waren bestehende CHF-Mandate gesperrt, der Sperrtext
  nannte nur die erste fehlende Reihe und riet zu einem Zeitraum, den es nicht gab.
* P2-E: Immobilien Schweiz (Gesamtrendite-ETF in CHF) ungenutzt; Beleg der
  Ausschuettungen gegen eine unabhaengige Quelle.
* P2-G: Referenzwerte fest im Code, ohne Version, Fundstelle je Zeile und Review.
* P3-1: Lueckengrenze der Zinssatzreihe nicht beidseitig getestet (Mutant M11).

Daten: aufgezeichnete Anbieterantworten (kein Netz); Orakel mit Fraction.
"""
from __future__ import annotations

import hashlib
import json
from datetime import date as Date, timedelta
from decimal import Decimal
from fractions import Fraction
from pathlib import Path

import pytest

from tests.test_h328_d1_8_chf_proxys import (  # noqa: F401
    SBI_BPS, SRECHA, W_40_30, _FakeSNB, _FakeYahoo, _backfill_chf, _fx_rows, _run, _usd_top_rows, sf,
)
from models.snapshots import AssetClassAnnualReturn
from tests.market_data_fake_support import issued

BACKEND = Path(__file__).resolve().parents[1]
PACKAGE = BACKEND / "config" / "reference_returns_sbi_aaa_bbb_tr.json"
REPO = BACKEND.parent

# Hash-Pin (Vier-Augen-Regel ueber den Pull Request): jede Aenderung des
# Referenzpakets macht diesen Test rot und braucht eine Review des neuen Werts.
PACKAGE_SHA256 = "13f34fc4343c6d438d162da5c5d9b2b725271aeae4e252eaa81f699ce9c6903a"


def _package() -> dict:
    return json.loads(PACKAGE.read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------
# P2-G: versioniertes Referenzpaket
# ---------------------------------------------------------------------------

def test_reference_package_is_pinned():
    data = PACKAGE.read_bytes().replace(b"\r\n", b"\n")
    assert hashlib.sha256(data).hexdigest() == PACKAGE_SHA256


def test_every_year_has_a_source_and_matches_its_wording():
    from services.market_data.symbol_catalog import REFERENCE_PACKAGE_ERROR, REFERENCE_PACKAGE_VERSION
    pkg = _package()
    assert REFERENCE_PACKAGE_ERROR is None and REFERENCE_PACKAGE_VERSION == pkg["version"]
    assert pkg["governing_quantity"] == "return_pct"
    assert sorted(int(y) for y in pkg["years"]) == list(range(2014, 2026))
    for year, row in pkg["years"].items():
        src = row["source"]
        assert src["title"].strip() and src["locator"].strip(), year
        assert Date.fromisoformat(src["published"]).year == int(year) + 1, year  # Januar des Folgejahres
        assert Date.fromisoformat(row["retrieved"]) >= Date.fromisoformat(src["published"]), year
        wording = row["wording"]
        assert row["level"] in wording, year
        assert row["return_pct"] in wording or row["return_pct"].replace(".", ",") in wording, year
        assert int(Decimal(row["return_pct"]) * 100) == SBI_BPS[int(year)], year
    # keine Hosts in Code oder Paket; die Links stehen im Runbook
    assert "http" not in PACKAGE.read_text(encoding="utf-8")
    catalog = (BACKEND / "services" / "market_data" / "symbol_catalog.py").read_text(encoding="utf-8")
    assert "six-group.com" not in catalog
    runbook = (REPO / "docs" / "HANDELSKALENDER_JAHRESPFLEGE.md").read_text(encoding="utf-8")
    for year in pkg["years"]:
        assert f"| {year} | https://www.six-group.com/" in runbook, year


def test_chained_levels_are_consistent_with_every_published_return():
    """Stand(J) / Stand(J-1) - 1 liegt im Rundungsintervall der Rendite
    (Stand +-0.05, Rendite +-0.05 Pp.), fuer jedes Jahr ab 2015 -- die
    Reihe ist lueckenlos verkettet."""
    years = _package()["years"]
    for y in range(2015, 2026):
        lvl, prev = Fraction(years[str(y)]["level"]), Fraction(years[str(y - 1)]["level"])
        half = Fraction(1, 20)
        lo = ((lvl - half) / (prev + half) - 1) * 100
        hi = ((lvl + half) / (prev - half) - 1) * 100
        r = Fraction(years[str(y)]["return_pct"])
        assert lo <= r + half and r - half <= hi, y


@pytest.mark.parametrize("breakage", ["no_source_title", "no_published", "float_return", "no_version", "bad_json"])
def test_loader_fails_closed_on_rows_without_evidence(tmp_path, breakage):
    from services.market_data.symbol_catalog import ReferencePackageInvalid, _reference_tables, load_reference_package
    pkg = _package()
    if breakage == "no_source_title":
        pkg["years"]["2020"]["source"]["title"] = ""
    elif breakage == "no_published":
        del pkg["years"]["2025"]["source"]["published"]
    elif breakage == "float_return":
        pkg["years"]["2019"]["return_pct"] = 3.1
    elif breakage == "no_version":
        pkg["version"] = " "
    path = tmp_path / "pkg.json"
    path.write_text("{" if breakage == "bad_json" else json.dumps(pkg), encoding="utf-8")
    with pytest.raises(ReferencePackageInvalid):
        load_reference_package(path)
    table, version, error = _reference_tables(path)
    assert table == {} and version is None and error


def test_unchanged_package_loads_identically_from_a_copy(tmp_path):
    from services.market_data.symbol_catalog import REFERENCE_ANNUAL_RETURNS, _reference_tables
    path = tmp_path / "copy.json"
    path.write_bytes(PACKAGE.read_bytes())
    table, version, error = _reference_tables(path)
    assert error is None and version == _package()["version"] and table == dict(REFERENCE_ANNUAL_RETURNS)


# ---------------------------------------------------------------------------
# P2-C: Start-Seed und Upgrade-Pfad
# ---------------------------------------------------------------------------

def _rows(SF, key):
    with SF() as db:
        return {r.year: r for r in db.query(AssetClassAnnualReturn).filter_by(sub_asset_class=key).all()}


def test_start_seed_writes_package_rows_and_respects_licensed_rows(sf):
    from services.market_data.sub_asset_backfill import seed_reference_annual_returns
    from services.market_data.symbol_catalog import REFERENCE_PACKAGE_VERSION
    from tests.test_h292_bt01_backtest_fx import _annual
    # lizenzierte Zeile 2016 bleibt, veraltete Paketzeile 2020 wird nachgefuehrt
    _annual(sf, 2016, {"Obligationen_CH_IG": 133}, currency="CHF", sub=True,
            source="backfill:bloomberg:SBR14T Index")
    _annual(sf, 2020, {"Obligationen_CH_IG": 95}, currency="CHF", sub=True,
            source="backfill:reference:SBR14T", calendar_version="amtliche-jahreskennzahl")
    with sf() as db:
        first = seed_reference_annual_returns(db)
        db.commit()
    assert (first["created"], first["updated"], first["kept"]) == (10, 1, 1)
    rows = _rows(sf, "Obligationen_CH_IG")
    assert {y: r.return_bps for y, r in rows.items()} == {**SBI_BPS, 2016: 133}
    for y, r in rows.items():
        if y != 2016:
            assert (r.source, r.return_currency, r.return_basis) == ("backfill:reference:SBR14T", "CHF", "TR")
            assert r.calendar_version == f"amtliche-jahreskennzahl:{REFERENCE_PACKAGE_VERSION}"
    with sf() as db:
        again = seed_reference_annual_returns(db)
        db.commit()
    assert (again["created"], again["updated"], again["kept"]) == (0, 0, 12)


def test_reference_data_seed_runs_tax_and_reference_parts(sf):
    from services.reference_data_seed import seed_reference_data
    with sf() as db:
        out = seed_reference_data(db)
        db.commit()
    assert out["reference_annual_returns"]["created"] == 12
    assert set(_rows(sf, "Obligationen_CH_IG")) == set(SBI_BPS)


def test_start_and_migrator_call_the_reference_seed():
    main = (BACKEND / "main.py").read_text(encoding="utf-8")
    migrate = (BACKEND / "scripts" / "server_migrate.py").read_text(encoding="utf-8")
    assert "from services.reference_data_seed import seed_reference_data" in main
    assert "seeded = seed_reference_data(db)" in main
    assert 'result["reference_data"] = seed_reference_data(db)' in migrate


def _upgrade_db(SF):
    """Bestand vor dem Update: nur USD-Hauptzeilen und Kurse, dann Start-Seed."""
    from services.market_data.sub_asset_backfill import seed_reference_annual_returns
    from tests.test_h292_bt01_backtest_fx import _mandate
    _usd_top_rows(SF, range(2015, 2025))
    _fx_rows(SF, "USD", range(2014, 2025))
    with SF() as db:
        seed_reference_annual_returns(db)
        db.commit()
    return _mandate(SF, base_currency="CHF", weights=W_40_30)


@pytest.mark.parametrize("span", [(2018, 2024), (None, None)])
def test_upgrade_block_names_all_missing_series_and_the_way_out(sf, span):
    from core.reason_codes import ReasonCode
    mid = _upgrade_db(sf)
    res = _run(sf, mid, start_year=span[0], end_year=span[1])
    blocked = res["blocked"]
    assert blocked["reason_code"] == ReasonCode.BACKTEST_REFERENCE_SERIES_MISSING.value
    msg = blocked["message"]
    # alle fehlenden Reihen, je mit ihrer Groesse; Obligationen kommen aus dem Seed
    assert "Immobilien Schweiz (Fonds und Gesellschaften) liegt für" in msg
    assert "Geldmarkt Schweiz liegt für" in msg and "kein belegter modellierter Zinsertrag (SARON) in CHF" in msg
    assert "Anleihen Schweiz" not in msg
    # kein Rat zu einem Zeitraum, den es nicht gibt
    assert "bitte einen Zeitraum" not in msg and msg.endswith("Für keinen Zeitraum sind alle Reihen vorhanden.")
    assert sorted(m["series_key"] for m in blocked["missing"]) == ["Immobilien_CH", "Liquiditaet_CHF"]
    assert res["advisor_notes"] == [
        "Jahresrenditen in der Administration aus Marktdaten füllen (Schweizer Reihen: "
        "Geldmarkt Schweiz, Immobilien Schweiz (Fonds und Gesellschaften))."]
    assert msg not in res["advisor_notes"] and res["advisor_notes"][0] not in res["warnings"]


def test_after_upgrade_backfill_the_chf_mandate_runs(sf):
    mid = _upgrade_db(sf)
    with sf() as db:
        _backfill_chf(db, to_year=2024)
    res = _run(sf, mid, start_year=2018, end_year=2024)
    assert not res.get("blocked"), res.get("blocked")


# ---------------------------------------------------------------------------
# P1-B: Bloomberg-Firma, echter Importweg
# ---------------------------------------------------------------------------

class _Bloomberg:
    """Aktiver Anbieter «bloomberg» mit SARON-Tageswerten (wie ein Satzindex)."""
    name = "bloomberg"

    def __init__(self):
        self.calls = []

    def get_history(self, symbol, start, end):
        from services.market_data.base import Bar
        from tests.test_h328_d1_8_chf_proxys import _fixings
        self.calls.append(symbol)
        return [issued(Bar(symbol=symbol, date=d, open=v, high=v, low=v, close=v, currency="CHF", adjusted_close=v,
                    source="bloomberg")) for d, v in _fixings() if start <= d <= end]


def test_bloomberg_firm_writes_chf_liquidity_from_snb(sf):
    from services.market_data.sub_asset_backfill import backfill_sub_asset_annual_returns
    from tests.test_h328_d1_8_chf_proxys import _Agg, _oracle_saron_bps
    bbg = _Bloomberg()
    with sf() as db:
        out = backfill_sub_asset_annual_returns(
            db, _Agg(bbg, _FakeYahoo()), from_year=2015, to_year=2024,
            sub_asset_keys=["Liquiditaet_CHF"], snb_provider=_FakeSNB())
        db.commit()
    assert out["summary"]["rows_written"] == 10 and out["errors"] == []
    assert bbg.calls == []  # kein Bloomberg-Satz in der Bezugsreihenfolge
    rows = _rows(sf, "Liquiditaet_CHF")
    assert sorted(rows) == list(range(2015, 2025))
    for y, r in rows.items():
        assert r.source == "backfill:snb:zirepo/D0(H0):yield_accrual"
        assert r.return_bps == _oracle_saron_bps(Date(y - 1, 12, 31), Date(y, 12, 31)), y


def test_bloomberg_firm_chf_backtest_runs_with_snb_liquidity(sf):
    """Firma mit Bloomberg: Liquiditaet ueber den echten Backfill (SNB), Anleihen
    aus dem Start-Seed, Immobilien vom lizenzierten Index -> CHF-Backtest laeuft."""
    from services.market_data.sub_asset_backfill import (
        backfill_sub_asset_annual_returns, seed_reference_annual_returns,
    )
    from tests.test_h292_bt01_backtest_fx import _annual, _mandate
    from tests.test_h328_d1_8_chf_proxys import _Agg
    _usd_top_rows(sf, range(2015, 2025))
    _fx_rows(sf, "USD", range(2014, 2025))
    for y in range(2015, 2025):
        _annual(sf, y, {"Immobilien_CH": 400 + y % 7}, currency="CHF", sub=True,
                source="backfill:bloomberg:REAL Index")
    with sf() as db:
        seed_reference_annual_returns(db)
        out = backfill_sub_asset_annual_returns(
            db, _Agg(_Bloomberg()), from_year=2015, to_year=2024,
            sub_asset_keys=["Liquiditaet_CHF"], snb_provider=_FakeSNB())
        db.commit()
    assert out["summary"]["rows_written"] == 10
    res = _run(sf, _mandate(sf, base_currency="CHF", weights=W_40_30), start_year=2015, end_year=2024)
    assert not res.get("blocked"), res.get("blocked")
    assert res["series_provenance"]["liquidity"]["currencies"] == ["CHF"]
    assert res["reference_proxy_set"]["buckets"]["liquidity"]["substituted_years"] == list(range(2015, 2025))


# ---------------------------------------------------------------------------
# P3-1 (M11): Lueckengrenze 10 Tage, beidseitig +-1
# ---------------------------------------------------------------------------

def _fix(days):
    base = Date(2021, 1, 1)
    return [(base + timedelta(days=d), Decimal("1.0")) for d in days]


@pytest.mark.parametrize("gap, ok", [(9, True), (10, True), (11, False)])
def test_gap_inside_the_period(gap, ok):
    from services.market_data.sub_asset_backfill import YIELD_MAX_GAP_DAYS, money_market_period_return
    assert YIELD_MAX_GAP_DAYS == 10
    start, end = Date(2021, 1, 1), Date(2021, 1, 1) + timedelta(days=30)
    fixings = _fix([0, 5, 5 + gap] + list(range(5 + gap + 1, 31)))
    growth, reason = money_market_period_return(fixings, start, end)
    assert (growth is not None) is ok, reason
    if ok:  # 1 % p.a. ueber 30 Tage, ACT/360, Intervalle zusammengesetzt
        assert growth > 0


@pytest.mark.parametrize("lag, ok", [(9, True), (10, False)])
def test_gap_across_the_start(lag, ok):
    """Letztes Fixing ``lag`` Tage vor dem Beginn, naechstes am Tag nach dem
    Beginn: die Luecke ueber den Beginn ist ``lag + 1`` Tage (Grenze 10)."""
    from services.market_data.sub_asset_backfill import money_market_period_return
    start = Date(2021, 1, 1) + timedelta(days=lag)
    fixings = _fix([0] + list(range(lag + 1, lag + 20)))
    growth, _reason = money_market_period_return(fixings, start, start + timedelta(days=15))
    assert (growth is not None) is ok


@pytest.mark.parametrize("tail, ok", [(10, True), (11, False)])
def test_gap_before_the_end(tail, ok):
    from services.market_data.sub_asset_backfill import money_market_period_return
    start = Date(2021, 1, 1)
    fixings = _fix(range(0, 6))
    growth, _reason = money_market_period_return(fixings, start, start + timedelta(days=5 + tail))
    assert (growth is not None) is ok


def test_gap_oracle_value_exact():
    """Wert bei genau 10 Tagen Luecke: unabhaengig mit Fraction (ACT/360)."""
    from services.market_data.sub_asset_backfill import money_market_period_return
    start, end = Date(2021, 1, 1), Date(2021, 1, 21)
    fixings = [(start, Decimal("1.2")), (start + timedelta(days=10), Decimal("-0.6"))]
    growth, _ = money_market_period_return(fixings, start, end)
    oracle = (1 + Fraction(12, 1000) * 10 / 360) * (1 + Fraction(-6, 1000) * 10 / 360) - 1
    assert abs(Fraction(growth) - oracle) < Fraction(1, 10**15)


# ---------------------------------------------------------------------------
# P2-E: Immobilien Schweiz -- Ausschuettungen und unabhaengiger Abgleich
# ---------------------------------------------------------------------------

def _srecha_returns():
    ye = {}
    for d, close, adj in SRECHA["december_bars"]:
        ye[int(d[:4])] = (Fraction(str(close)), Fraction(str(adj)))
    return {y: (ye[y][1] / ye[y - 1][1] - 1, ye[y][0] / ye[y - 1][0] - 1) for y in ye if y - 1 in ye}


def test_srecha_distributions_once_a_year_from_2015_no_duplicates():
    by_year: dict[int, list] = {}
    for d, amount in SRECHA["dividends"]:
        by_year.setdefault(int(d[:4]), []).append(Fraction(str(amount)))
    for y in range(2015, 2026):
        assert len(by_year[y]) == 1, y
        assert Fraction(21, 100) <= by_year[y][0] <= Fraction(24, 100), y
    assert len({d for d, _a in SRECHA["dividends"]}) == len(SRECHA["dividends"])
    # Grund fuer den Beginn 2015: 2010-2012 keine, 2013/2014 unvollstaendige
    # Ausschuettungen, 2010 nicht nachgefuehrter Split (Kurs -85 %)
    assert not any(by_year.get(y) for y in (2010, 2011, 2012))
    assert by_year[2013][0] < Fraction(5, 100) and by_year[2014][0] < Fraction(20, 100)
    assert _srecha_returns()[2010][0] < Fraction(-8, 10)


def test_srecha_matches_an_independent_index_source_after_fees():
    """Jahresrendite des Index (unabhaengige Quelle, EUR, 0.1 %), mit den
    EUR/CHF-Jahresendkursen in CHF umgerechnet, gegen die ETF-Reihe: Abstand
    hoechstens 0.6 Pp. nach Fondskosten. Doppelt erfasste Ausschuettungen
    (~2.7 % p. a.) waeren deutlich darueber."""
    from tests.test_h328_d1_8_chf_proxys import _fx_year_end
    check = SRECHA["independent_index_check"]["annual_return_pct_eur"]
    rets = _srecha_returns()
    for year, pct in check.items():
        y = int(year)
        fx = Fraction(_fx_year_end("EUR", y)) / Fraction(_fx_year_end("EUR", y - 1))
        index_chf = (1 + Fraction(pct) / 100) * fx - 1
        etf = rets[y][0]
        assert abs(etf - index_chf) <= Fraction(6, 1000), (y, float(etf), float(index_chf))
        assert etf - rets[y][1] > Fraction(2, 100)  # Ausschuettung im bereinigten Kurs enthalten
