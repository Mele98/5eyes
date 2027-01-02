"""d1chf3 (H-354, Delta-Pruefung A1186b): Modellreihe Obligationen CHF im
Stress und die Auflagen B-2 bis B-9.

Befunde:
* B-1: Ein CHF-Mandat mit Obligationen zeigte im Stress nur 1 von 5 Szenarien.
  Jetzt rechnen 2008/09 und Covid mit einer kalibrierten Modellreihe aus SNB-
  Renditen (CHF-Anleihen nach Schuldnerkategorie); 2000-2002 und 1973/74
  bleiben ehrlich «nicht berechnet».
* B-4: Der Start-Seed liess eine Zeile mit gleichem Wert und alter
  Versionskennung stehen (ungetestet, Mutant A12 ueberlebte).
* B-5: Grund fuer Immobilien Schweiz 2014 lautete «Provider-Wechsel».
* B-6: Liquiditaet CHF hiess in der App «Ertrag modelliert», im PDF
  «modellierter Zinsertrag».
* B-7: Einleitung «Renditen in CHF umgerechnet ... bilden nicht ... in CHF ab»
  auch dann, wenn Reihen schon in CHF notieren.
* B-8: Eine Ersatzzeile wurde nur nach Waehrung, nicht nach Quelle eingesetzt
  (Altzeilen entfernter Reihen rechneten weiter mit).
* B-9: Hash-Pin nur im Test; Bloomberg-Firmen rechneten den Backtest aus der
  Bloomberg-Reihe, den Stress aus dem Paket.

Alle Tests laufen mit eingefrorenem Datum 2027-01-02 (keine Wanduhr). Orakel
mit Fraction, unabhaengig vom Produktcode aus den Paketwerten gerechnet.
"""
from __future__ import annotations

import hashlib
import json
import shutil
from datetime import date as Date, datetime, timezone
from fractions import Fraction
from pathlib import Path

import pytest

from tests.test_h328_d1_8_chf_proxys import (  # noqa: F401
    SBI_BPS, W_40_30, _FakeYahoo, _backfill_chf, _fx_rows, _run, _usd_top_rows, sf,
)
from models.snapshots import AssetClassAnnualReturn
from tests.stress_fx_helpers import install_stress_model_release  # h357b

BACKEND = Path(__file__).resolve().parents[1]
MODEL = BACKEND / "config" / "stress_model_bonds_chf.json"
MODEL_SHA256 = "8b2a0f4912e65ddbdb643d5f920953bd92278e641e3f395549d85b6010c98ddf"  # h357b: Revision 2
W = {"equities": 4000, "bonds": 3000, "real_estate": 1000, "alternatives": 1000, "liquidity": 1000}


@pytest.fixture(autouse=True)
def _frozen_date(time_machine):
    time_machine.move_to(datetime(2027, 1, 2, 9, 0, tzinfo=timezone.utc), tick=False)


def _model() -> dict:
    return json.loads(MODEL.read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------
# Orakel (eigene Rechnung, Fraction, direkt aus den gespeicherten Renditen)
# ---------------------------------------------------------------------------

def _oracle_window_bps(window: dict) -> int:
    levels = []
    for point in window["points"]:
        ys = [Fraction(v) for _d, v in point["observed"].values()]
        levels.append((Date.fromisoformat(point["date"]), sum(ys) / (100 * len(ys))))
    value = Fraction(1)
    for (d0, y0), (d1, y1) in zip(levels, levels[1:]):
        dy = y1 - y0
        value *= 1 + y0 * Fraction((d1 - d0).days, 365) - 7 * dy + Fraction(56, 2) * dy * dy
    x = (value - 1) * 10000
    return int(x + Fraction(1, 2)) if x >= 0 else -int(-x + Fraction(1, 2))


ORACLE_WINDOWS = {
    ("2007-12-31", "2008-12-31"): 377, ("2008-12-31", "2009-12-31"): 918, ("2019-12-31", "2020-03-23"): -294,
    **{(f"{y - 1}-12-31", f"{y}-12-31"): v for y, v in {
        2014: 861, 2015: 163, 2016: 86, 2017: 3, 2018: -46, 2019: 284, 2020: 21, 2021: -190,
        2022: -1184, 2023: 748, 2024: 555}.items()},
}


def test_model_package_is_pinned_in_product_and_test():
    from services.market_data.stress_bond_model import STRESS_BOND_MODEL_SHA256
    digest = hashlib.sha256(MODEL.read_bytes()).hexdigest()
    assert digest == STRESS_BOND_MODEL_SHA256 == MODEL_SHA256


def test_model_package_documents_method_source_and_every_input():
    pkg = _model()
    assert pkg["method"]["modified_duration"] == "7" and pkg["method"]["convexity"] == "56"
    assert pkg["method"]["day_count"] == "ACT/365"
    assert pkg["source"]["publisher"] == "Schweizerische Nationalbank"
    assert pkg["source"]["series"] == [f"EPB@SNB.rendoblid{{{c}}}" for c in pkg["categories"]]
    assert pkg["calibration"]["max_abs_deviation_bps"] == 200
    assert pkg["calibration"]["max_mean_abs_deviation_bps"] == 50  # h357b: MAE, nicht |Mittel|
    for window in pkg["windows"]:
        for point in window["points"]:
            # Herkunft je Wert: beobachtetes Datum und publizierter Wert je Kategorie
            assert set(point["observed"]) == set(pkg["categories"])
            for seen, value in point["observed"].values():
                assert Date.fromisoformat(seen) <= Date.fromisoformat(point["date"])
                Fraction(value)


def test_model_values_match_the_fraction_oracle():
    from services.market_data.stress_bond_model import STRESS_BOND_MODEL, STRESS_BOND_MODEL_ERROR
    assert STRESS_BOND_MODEL_ERROR is None
    pkg = _model()
    oracle = {(w["start"], w["end"]): _oracle_window_bps(w) for w in pkg["windows"]}
    assert oracle == ORACLE_WINDOWS
    assert STRESS_BOND_MODEL["windows"] == ORACLE_WINDOWS


def test_calibration_table_against_published_index_values():
    from services.market_data.stress_bond_model import STRESS_BOND_MODEL
    table = {r["year"]: (r["model_bps"], r["index_bps"], r["deviation_bps"]) for r in STRESS_BOND_MODEL["calibration"]}
    assert sorted(table) == list(range(2014, 2025))
    for year, (model, index, dev) in table.items():
        assert index == SBI_BPS[year] and model == ORACLE_WINDOWS[(f"{year - 1}-12-31", f"{year}-12-31")]
        assert dev == model - index and abs(dev) <= 200, year
    assert max(abs(d) for _m, _i, d in table.values()) == 181  # 2014
    # h357b (Codex C-H357-04): MAE statt Bias -- Summe der Absolutfehler <= N x 50 bp.
    assert sum(abs(d) for _m, _i, d in table.values()) <= 50 * len(table)


def _copy(tmp_path, change) -> Path:
    pkg = _model()
    change(pkg)
    target = tmp_path / "model.json"
    target.write_text(json.dumps(pkg), encoding="utf-8")
    return target


# h357b: exakt (ohne Anzeigerundung) liegt 2014 bei 181.49 bp: 182 haelt, 181 nicht.
@pytest.mark.parametrize("limit, ok", [(182, True), (181, False)])
def test_calibration_threshold_per_year_both_sides(tmp_path, limit, ok):
    from services.market_data.stress_bond_model import _evaluate
    model, error = _evaluate(_copy(tmp_path, lambda p: p["calibration"].update(max_abs_deviation_bps=limit)))
    assert (model is not None) is ok and (error is None) is ok
    if not ok:
        assert "verfehlt die Kalibrierung" in error and "181.49 bp 2014" in error


# h357b (Codex C-H357-04): Grenze auf dem MAE (exakt 41.97 bp), nicht auf |Mittel|.
@pytest.mark.parametrize("limit, ok", [(42, True), (41, False)])
def test_calibration_threshold_on_the_mean(tmp_path, limit, ok):
    from services.market_data.stress_bond_model import _evaluate
    model, _error = _evaluate(_copy(tmp_path, lambda p: p["calibration"].update(max_mean_abs_deviation_bps=limit)))
    assert (model is not None) is ok


def test_government_only_variant_would_fail_the_calibration(tmp_path):
    """Nur Bundesrenditen (ohne Kreditaufschlaege) verfehlen die Schwelle --
    darum rechnet Ares mit dem Mittel aller Schuldnerkategorien."""
    from services.market_data.stress_bond_model import _evaluate

    def only_confederation(pkg):
        pkg["categories"] = {"E": pkg["categories"]["E"]}
        pkg["source"]["series"] = ["EPB@SNB.rendoblid{E}"]  # h357b: Quellreihe je Kategorie
        for w in pkg["windows"]:
            for point in w["points"]:
                point["observed"] = {"E": point["observed"]["E"]}
    model, error = _evaluate(_copy(tmp_path, only_confederation))
    assert model is None and "verfehlt die Kalibrierung" in error


@pytest.mark.parametrize("lag, ok", [(10, True), (11, False)])
def test_stale_observation_makes_the_package_invalid(tmp_path, lag, ok):
    from datetime import timedelta
    from services.market_data.stress_bond_model import _evaluate

    def stale(pkg):
        point = pkg["windows"][0]["points"][1]
        point["observed"]["K"][0] = (Date.fromisoformat(point["date"]) - timedelta(days=lag)).isoformat()
    model, error = _evaluate(_copy(tmp_path, stale))
    assert (model is not None) is ok
    if not ok:
        assert "zuletzt am" in error


def test_runtime_hash_pin_fails_closed(tmp_path, monkeypatch):
    from services.market_data import stress_bond_model as m
    changed = tmp_path / m.STRESS_BOND_MODEL_FILE
    changed.write_bytes(MODEL.read_bytes().replace(b'"7"', b'"6"', 1))
    monkeypatch.setattr(m, "_package_path", lambda: changed)
    model, error = m._evaluate()
    assert model is None and error == "Modellpaket weicht vom Hash-Pin ab"
    shutil.copyfile(MODEL, changed)
    assert m._evaluate()[0] is not None


def test_pin_is_on_the_content_not_on_line_endings(tmp_path, monkeypatch):
    """Ein Installer, der Zeilenenden umschreibt, sperrt nicht; ein geaenderter Wert schon."""
    from services.market_data import stress_bond_model as m
    crlf = tmp_path / m.STRESS_BOND_MODEL_FILE
    crlf.write_bytes(MODEL.read_bytes().replace(b"\n", b"\r\n"))
    monkeypatch.setattr(m, "_package_path", lambda: crlf)
    assert m._evaluate()[1] is None


# ---------------------------------------------------------------------------
# B-1: Stress eines CHF-Mandats mit Obligationen
# ---------------------------------------------------------------------------

def _cells(sc):
    return [(e["year"], e["bonds"], e["sources"]["bonds"]["source"]) for e in sc["annual_returns_bps"]]


def test_chf_stress_computes_three_of_five_with_labelled_sources(monkeypatch, tmp_path):
    """h357b: mit gueltiger Freigabe der Modellreihe (ohne: test_h357b_stress_model_release)."""
    from services.backtest_stress import reference_stress_catalog
    rel = install_stress_model_release(monkeypatch, tmp_path)
    cat = reference_stress_catalog("CHF", W, release=rel["status"])
    sc = cat["scenarios"]
    assert sc["dotcom_2000_2002"] is None and sc["stagflation_1973_1974"] is None
    gfc = _cells(sc["global_financial_crisis_2008"])
    assert [(y, b) for y, b, _s in gfc] == [(2008, 377), (2009, 918)]
    assert all(s.startswith("Modellreihe snb-rendoblid-d7.") for _y, _b, s in gfc)
    covid = _cells(sc["covid_2020"])
    # Phase 1 modelliert, Phase 2 = Rest bis zur veroeffentlichten Jahresrendite 2020
    rest = (1 + Fraction(SBI_BPS[2020], 10000)) / (1 + Fraction(-294, 10000)) - 1
    assert [b for _y, b, _s in covid] == [-294, int(rest * 10000 + Fraction(1, 2))] == [-294, 396]
    assert covid[1][2].startswith("Referenzpaket sbi-aaa-bbb-tr.") and "Modellreihe" in covid[1][2]
    assert _cells(sc["bonds_crash_2022"]) == [(2022, -1210, "Referenzpaket sbi-aaa-bbb-tr.2026-12-29.1 2022")]
    assert cat["proxy_names"]["bonds"].endswith("; ohne veröffentlichten Jahreswert modelliert (Quelle: SNB)")
    assert "Obligationen Schweiz modelliert aus Renditen von CHF-Anleihen nach Schuldnerkategorie" in cat["source_note"]


def _oracle_cumulative(scenario_cells) -> int:
    value = Fraction(1)
    for cells in scenario_cells:
        value *= 1 + sum(Fraction(W[b], 10000) * Fraction(cells[b], 10000) for b in W)
    x = (value - 1) * 10000
    return int(x + Fraction(1, 2)) if x >= 0 else -int(-x + Fraction(1, 2))


def test_stress_bundle_numbers_match_the_oracle(monkeypatch, tmp_path):
    from core.stress_catalog import STRESS_CATALOG
    install_stress_model_release(monkeypatch, tmp_path)  # h357b
    from services.backtest_stress import compute_stress_bundle
    from tests.stress_fx_helpers import IDENTITY_FX
    bundle = compute_stress_bundle(W, IDENTITY_FX)
    shown = {s["id"]: s for s in bundle["scenarios"]}
    assert sorted(shown) == ["bonds_crash_2022", "covid_2020", "global_financial_crisis_2008"]
    assert sorted(u["id"] for u in bundle["unavailable_scenarios"]) == ["dotcom_2000_2002", "stagflation_1973_1974"]
    catalog = {s["id"]: s for s in STRESS_CATALOG}
    bonds = {"global_financial_crisis_2008": [377, 918], "covid_2020": [-294, 396], "bonds_crash_2022": [-1210]}
    for sid, values in bonds.items():
        phases = [{**{b: int(e[b]) for b in W}, "bonds": v}
                  for e, v in zip(catalog[sid]["annual_returns_bps"], values)]
        assert shown[sid]["cumulative_return_bps"] == _oracle_cumulative(phases), sid


def test_without_a_calibrated_model_the_scenarios_are_not_computed(monkeypatch, tmp_path):
    from services import backtest_stress
    from services.market_data import stress_bond_model
    rel = install_stress_model_release(monkeypatch, tmp_path)
    monkeypatch.setattr(stress_bond_model, "STRESS_BOND_MODEL", None)
    sc = backtest_stress.reference_stress_catalog("CHF", W, release=rel["status"])["scenarios"]
    assert [k for k, v in sc.items() if v is not None] == ["bonds_crash_2022"]


def test_optimizer_panel_uses_the_same_model_cells(monkeypatch, tmp_path):
    from services.optimizer.stress_scenarios import convert_stress_scenarios, evaluate_stress_set
    install_stress_model_release(monkeypatch, tmp_path)  # h357b
    from services.optimizer.scenario_engine import BUCKET_ORDER
    from tests.stress_fx_helpers import IDENTITY_FX
    from services.backtest_stress import compute_stress_bundle
    stress_set = convert_stress_scenarios(IDENTITY_FX)
    import numpy as np
    weights = np.asarray([W[b] / 10000 for b in BUCKET_ORDER])
    out = evaluate_stress_set(stress_set, weights=weights, initial_wealth_rappen=1_000_000_00,
                              cashflow_series_rappen=[0] * 5, liability_path_rappen=None, horizon_years=5)
    available = sorted(k for k, v in out.items() if v["available"])
    assert available == ["bonds_crash_2022", "covid_2020", "global_financial_crisis_2008"]
    bundle = {s["id"]: s for s in compute_stress_bundle(W, IDENTITY_FX)["scenarios"]}
    for sid in available:
        assert out[sid]["cumulative_return_bps"] == bundle[sid]["cumulative_return_bps"], sid


# ---------------------------------------------------------------------------
# B-4: Seed fuehrt die Versionskennung auch bei gleichem Wert nach
# ---------------------------------------------------------------------------

def test_seed_updates_the_version_tag_of_an_unchanged_value(sf):
    from services.market_data.sub_asset_backfill import reference_calendar_version, seed_reference_annual_returns
    from tests.test_h292_bt01_backtest_fx import _annual
    _annual(sf, 2019, {"Obligationen_CH_IG": SBI_BPS[2019]}, currency="CHF", sub=True,
            source="backfill:reference:SBR14T", calendar_version="amtliche-jahreskennzahl:sbi-aaa-bbb-tr.alt")
    with sf() as db:
        out = seed_reference_annual_returns(db)
        db.commit()
        row = db.query(AssetClassAnnualReturn).filter_by(year=2019, sub_asset_class="Obligationen_CH_IG").one()
        assert row.calendar_version == reference_calendar_version()
    assert (out["created"], out["updated"], out["kept"]) == (11, 1, 0)


# ---------------------------------------------------------------------------
# B-5: Grund «Reihe beginnt 2015», kein Anbieterwechsel
# ---------------------------------------------------------------------------

def test_real_estate_2014_reason_names_the_series_start(sf):
    with sf() as db:
        out, _snb = _backfill_chf(db, to_year=2015, from_year=2014)
    reasons = [e["reason"] for e in out["errors"] if e.get("sub_asset_class") == "Immobilien_CH" and e.get("year") == 2014]
    assert reasons == ["Reihe erst ab Renditejahr 2015 belegt (erster Jahresendkurs 2014)."]
    assert not any("Provider-Wechsel" in str(e.get("reason")) for e in out["errors"])


# ---------------------------------------------------------------------------
# B-6 / B-7: ein Begriff fuer die Liquiditaet, Einleitung je Reihenwaehrung
# ---------------------------------------------------------------------------

def _chf_mandate(sf):
    from tests.test_h292_bt01_backtest_fx import _mandate
    _usd_top_rows(sf, range(2015, 2025))
    _fx_rows(sf, "USD", range(2014, 2025))
    with sf() as db:
        _backfill_chf(db, to_year=2024)
    return _mandate(sf, base_currency="CHF", weights=W_40_30)


def _chf_result(sf, mid=None):
    return _run(sf, mid or _chf_mandate(sf), start_year=2019, end_year=2024)


def test_liquidity_term_is_the_same_in_app_and_pdf_and_intro_fits_the_currencies(sf):
    from core.customer_terms import data_basis_table, data_basis_table_note
    res = _chf_result(sf)
    assert not res.get("blocked"), res.get("blocked")
    notices = {n["key"]: n["text"] for n in res["required_notices"]}
    assert "Geldmarkt Schweiz (Zinssatz, modellierter Zinsertrag) (CHF)" in notices["data_source"]
    assert "Ertrag modelliert" not in json.dumps(res, ensure_ascii=False)
    rows = data_basis_table(res["data_source_series"], res["return_basis_series"], "CHF")
    liquidity = next(r for r in rows if r[0] == "Liquidität")
    assert liquidity[2] == "Zinssatz" and liquidity[5] == "modellierter Zinsertrag (SARON)"
    assert notices["currency"] == (
        "Renditen der Reihen in USD in CHF umgerechnet, Währungsrisiko ungesichert; Reihen in CHF ohne Umrechnung.")
    assert data_basis_table_note(res["data_source_series"], "CHF") == (
        "Die Ersatzreihen bilden nicht die Anlageklassen des Mandats ab.")
    assert "bilden nicht die Anlageklassen des Mandats in CHF ab" not in notices["data_source"]


def test_intro_unchanged_when_every_series_is_foreign():
    from core.customer_terms import data_basis_table_note, required_notices
    series = [["Aktien", "Aktien Welt (Industrieländer)", ["USD"], "index_fund"],
              ["Obligationen", "Anleihen USA (Gesamtmarkt, Investment Grade)", ["USD"], "index_fund"]]
    notices = {n["key"]: n["text"] for n in required_notices(
        currency="EUR", resolution_used="annual", return_currency="EUR", converted_currencies=["USD"],
        data_source_series=series)}
    assert notices["currency"] == "Renditen in EUR umgerechnet, Währungsrisiko ungesichert."
    assert data_basis_table_note(series, "EUR") == "Die Ersatzreihen bilden nicht die Anlageklassen des Mandats in EUR ab."


# ---------------------------------------------------------------------------
# B-8: Ersatzzeilen nur aus Quellen aktiver Katalogzeilen
# ---------------------------------------------------------------------------

def test_legacy_libor_rows_are_never_used(sf):
    from core.reason_codes import ReasonCode
    from tests.test_h292_bt01_backtest_fx import _annual
    mid = _chf_mandate(sf)
    assert not _chf_result(sf, mid).get("blocked")
    with sf() as db:
        for row in db.query(AssetClassAnnualReturn).filter_by(sub_asset_class="Liquiditaet_CHF").all():
            if row.year == 2021:
                db.delete(row)
        db.commit()
    # Altbestand einer Bloomberg-Firma: frueherer Geldmarktsatz (LIBOR) als Zinsertrag in CHF
    _annual(sf, 2021, {"Liquiditaet_CHF": -70}, currency="CHF", basis="MODEL_ACCRUAL", sub=True,
            source="backfill:bloomberg:SF0001M Index:yield_accrual", calendar_version="snb-kalendertage")
    res = _chf_result(sf, mid)
    assert res["blocked"]["reason_code"] == ReasonCode.BACKTEST_REFERENCE_SERIES_MISSING.value
    assert "Geldmarkt Schweiz liegt für 2021 kein belegter modellierter Zinsertrag (SARON)" in res["blocked"]["message"]


def test_reference_series_sources_are_the_catalog_rows():
    from services.backtest_data import reference_series_sources
    assert reference_series_sources("Liquiditaet_CHF") == frozenset({"backfill:snb:zirepo/D0(H0):yield_accrual"})
    assert "backfill:reference:SBR14T" in reference_series_sources("Obligationen_CH_IG")
    assert not any("SF0001M" in s for s in reference_series_sources("Liquiditaet_CHF"))


# ---------------------------------------------------------------------------
# B-9: Hash-Pin zur Laufzeit; Bloomberg-Firmen aus derselben Quelle wie der Stress
# ---------------------------------------------------------------------------

def test_reference_package_runtime_pin_fails_closed(tmp_path, monkeypatch):
    from services.market_data import symbol_catalog as c
    changed = tmp_path / c.REFERENCE_PACKAGE_FILE
    changed.write_bytes((BACKEND / "config" / c.REFERENCE_PACKAGE_FILE).read_bytes().replace(b'"-12.1"', b'"-12.0"'))
    monkeypatch.setattr(c, "_reference_package_path", lambda: changed)
    table, version, error = c._reference_tables()
    assert table == {} and version is None and error == "Referenzpaket weicht vom Hash-Pin ab"


class _BloombergIndex:
    """Lizenzierter Indexanbieter mit eigener Jahresendreihe des Index."""
    name = "bloomberg"

    def __init__(self):
        self.calls = []

    def get_history(self, symbol, start, end):
        from services.market_data.base import Bar
        from services.trading_calendar import last_trading_day
        self.calls.append(symbol)
        bars = []
        level = 100.0
        for year in range(2005, 2026):
            day = last_trading_day("XSWX", year)
            if day is None:
                continue
            level *= 1.0123
            if start <= day <= end:
                bars.append(Bar(symbol=symbol, date=day, open=level, high=level, low=level, close=level,
                                currency="CHF", adjusted_close=level, source="bloomberg"))
        return bars


def test_bloomberg_firm_uses_the_published_values_where_the_package_has_them(sf):
    from services.market_data.sub_asset_backfill import backfill_sub_asset_annual_returns
    from tests.test_h328_d1_8_chf_proxys import _Agg, _FakeSNB
    bbg = _BloombergIndex()
    with sf() as db:
        backfill_sub_asset_annual_returns(db, _Agg(bbg), from_year=2012, to_year=2025,
                                          sub_asset_keys=["Obligationen_CH_IG"], snb_provider=_FakeSNB())
        db.commit()
        rows = {r.year: r for r in db.query(AssetClassAnnualReturn).filter_by(sub_asset_class="Obligationen_CH_IG")}
    for year in range(2014, 2026):
        assert (rows[year].source, rows[year].return_bps) == ("backfill:reference:SBR14T", SBI_BPS[year]), year
    for year in (2012, 2013):
        assert rows[year].source == "backfill:bloomberg:SBR14T Index" and rows[year].return_bps == 123, year
