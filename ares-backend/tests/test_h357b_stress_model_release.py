"""h357b (Codex H-357, C-H357-04 P1): Modellreihe Obligationen Schweiz im Stress.

Befund (Codex): ``services/market_data/stress_bond_model.py`` pruefte den
Betrag des Mittelwerts (Bias) statt des Mittels der Absolutbetraege (MAE);
Fehler von 100 bp je Jahr mit wechselndem Vorzeichen bestanden. Fehlten
Vergleichswerte, genuegten einzelne Jahre. Die Schwellen 200/50 bp sind
nachtraeglich gesetzt und keine unabhaengige Freigabe.

Fix:
1. Validierung: feste, lueckenlose Jahresmenge (Paket), gebundene Fassung des
   Referenzpakets, exakt (Fraction, ohne Anzeigerundung) je Jahr
   |Abweichung| <= 200 bp und Summe |Abweichung| <= N x 50 bp (MAE); Bias nur
   ausgewiesen. Gegenproben 50/51, fehlendes Jahr, einseitig, gegenlaeufig
   (alternierend +-100 bp ist rot).
2. Kunden-Gate: Phasen, die nur die Modellreihe traegt, sind im Kundenkanal
   «Nicht berechnet: Modell nicht freigegeben», bis ein gueltiger Eintrag im
   Freigabeverzeichnis Gremium, Datum, Version und Hash bindet (zwei Personen).
   Geprueft bei jedem Lesen. Diagnose nur in der Administration.

Datum eingefroren auf 2027-01-02 (keine Wanduhr). Orakel mit Fraction aus den
gespeicherten Renditen, unabhaengig vom Produktcode.
"""
from __future__ import annotations

import hashlib
import json
from datetime import date as Date, datetime, timezone
from fractions import Fraction
from pathlib import Path

import pytest

from tests.stress_fx_helpers import (
    CHF_BOND_MODEL_UNRELEASED_SCENARIOS,
    CHF_BOND_UNBACKED_SCENARIOS,
    IDENTITY_FX,
    install_stress_model_release,
    stress_model_release_record,
    write_stress_model_ledger,
)

BACKEND = Path(__file__).resolve().parents[1]
MODEL = BACKEND / "config" / "stress_model_bonds_chf.json"
LEDGER = BACKEND / "config" / "stress_model_releases.json"
W = {"equities": 4000, "bonds": 3000, "real_estate": 1000, "alternatives": 1000, "liquidity": 1000}
# Veroeffentlichte Jahresrenditen (Referenzpaket sbi-aaa-bbb-tr.2026-12-29.1), bp.
SBI = {2014: 680, 2015: 180, 2016: 130, 2017: 10, 2018: 10, 2019: 310, 2020: 90, 2021: -180,
       2022: -1210, 2023: 740, 2024: 540}
YEARS = list(range(2014, 2025))


@pytest.fixture(autouse=True)
def _frozen_date(time_machine):
    time_machine.move_to(datetime(2027, 1, 2, 9, 0, tzinfo=timezone.utc), tick=False)


def _pkg() -> dict:
    return json.loads(MODEL.read_text(encoding="utf-8"))


def _copy(tmp_path, change=None) -> Path:
    pkg = _pkg()
    if change:
        change(pkg)
    target = tmp_path / "model.json"
    target.write_text(json.dumps(pkg), encoding="utf-8")
    return target


def _oracle_exact(window: dict) -> Fraction:
    """Eigene Rechnung: Mittel der acht Kategorien, Faktor je Intervall."""
    levels = []
    for point in window["points"]:
        ys = [Fraction(v) for _d, v in point["observed"].values()]
        levels.append((Date.fromisoformat(point["date"]), sum(ys) / (100 * len(ys))))
    value = Fraction(1)
    for (d0, y0), (d1, y1) in zip(levels, levels[1:]):
        dy = y1 - y0
        value *= 1 + y0 * Fraction((d1 - d0).days, 365) - 7 * dy + 28 * dy * dy
    return value - 1


def _oracle_year_exact() -> dict[int, Fraction]:
    out = {}
    for w in _pkg()["windows"]:
        y = int(w["end"][:4])
        if (w["start"], w["end"]) == (f"{y - 1}-12-31", f"{y}-12-31") and y in SBI:
            out[y] = _oracle_exact(w) * 10000
    return out


def _round(x: Fraction) -> int:
    return int(x + Fraction(1, 2)) if x >= 0 else -int(-x + Fraction(1, 2))


# ---------------------------------------------------------------------------
# 1. Validierung
# ---------------------------------------------------------------------------

def test_package_fixes_the_year_set_the_mae_limit_and_the_reference_version():
    from services.market_data.symbol_catalog import REFERENCE_PACKAGE_SHA256, REFERENCE_PACKAGE_VERSION
    cal = _pkg()["calibration"]
    assert cal["years"] == YEARS
    assert cal["max_abs_deviation_bps"] == 200 and cal["max_mean_abs_deviation_bps"] == 50
    assert "max_abs_mean_deviation_bps" not in cal
    assert cal["reference_package_version"] == REFERENCE_PACKAGE_VERSION == "sbi-aaa-bbb-tr.2026-12-29.1"
    assert cal["reference_package_sha256"] == REFERENCE_PACKAGE_SHA256
    assert "keine unabhaengige Freigabe" in cal["threshold_note"]


def test_model_sha_is_the_file_hash():
    from services.market_data.stress_bond_model import STRESS_BOND_MODEL
    assert STRESS_BOND_MODEL["sha256"] == hashlib.sha256(MODEL.read_bytes()).hexdigest()
    assert STRESS_BOND_MODEL["version"] == _pkg()["version"] == "snb-rendoblid-d7.2026-12-30.2"


def test_mae_bias_and_maximum_match_the_independent_oracle():
    """Exakt (ohne Rundung): MAE, Bias, Maximum aus eigener Rechnung."""
    from services.market_data.stress_bond_model import STRESS_BOND_MODEL
    exact = _oracle_year_exact()
    assert sorted(exact) == YEARS
    devs = {y: exact[y] - SBI[y] for y in YEARS}
    v = STRESS_BOND_MODEL["verdict"]
    assert v["years"] == YEARS
    assert v["abs_deviation_sum_bps"] == sum(abs(d) for d in devs.values())
    assert v["mean_abs_deviation_bps"] == sum(abs(d) for d in devs.values()) / 11
    assert v["bias_bps"] == sum(devs.values()) / 11
    assert v["max_abs_deviation_bps"] == max(abs(d) for d in devs.values())
    assert v["max_abs_deviation_year"] == 2014
    # Anzeige (gerundetes Modell) wie Codex: +181, -17, ..., +15; Summe 1, |Summe| 459
    shown = [_round(exact[y]) - SBI[y] for y in YEARS]
    assert shown == [181, -17, -44, -7, -56, -26, -69, -10, 26, 8, 15]
    assert [r["deviation_bps"] for r in STRESS_BOND_MODEL["calibration"]] == shown
    assert sum(abs(d) for d in shown) == 459 and sum(shown) == 1
    # MAE besteht (exakt ~41.97 bp <= 50), Bias getrennt ausgewiesen
    assert v["passes_mae_limit"] and v["passes_year_limit"]
    assert v["mean_abs_deviation_bps"] <= 50 < Fraction(459 + 11 * 1, 11) + 50


def _rows(devs):
    return [{"year": 2014 + i, "model_bps": 0, "index_bps": 0, "deviation_bps": 0,
             "deviation_exact_bps": Fraction(d)} for i, d in enumerate(devs)]


@pytest.mark.parametrize("devs, year_ok, mae_ok", [
    ([50, -50] * 5 + [50], True, True),          # alternierend 50: Summe 550 = 11 x 50
    ([51, -51] * 5 + [51], True, False),         # alternierend 51: 561 > 550
    ([100, -100] * 5 + [100], True, False),      # Codex: Bias 9.09, MAE 100 -> rot
    ([200, -200] * 5 + [200], True, False),      # Codex: bestand bisher
    ([50] * 11, True, True),                     # einseitig 50
    ([51] * 11, True, False),                    # einseitig 51
    ([200] + [0] * 10, True, True),              # Jahresmaximum genau 200
    ([201] + [0] * 10, False, True),             # 201 -> rot
    ([Fraction(5001, 100)] + [50] * 10, True, False),  # 0.01 bp ueber der Summe: ohne Rundung rot
])
def test_verdict_mae_and_year_limit_exact(devs, year_ok, mae_ok):
    from services.market_data.stress_bond_model import calibration_verdict
    v = calibration_verdict(_rows(devs), 200, 50)
    assert v["passes_year_limit"] is year_ok and v["passes_mae_limit"] is mae_ok
    assert v["bias_bps"] == Fraction(sum(Fraction(d) for d in devs), 11)
    assert v["mean_abs_deviation_bps"] == Fraction(sum(abs(Fraction(d)) for d in devs), 11)


def test_alternating_100_bp_on_the_real_model_is_red(tmp_path):
    """Codex-Gegenprobe: nur die Vergleichstabelle geaendert, +-100 bp je Jahr."""
    from services.market_data.stress_bond_model import _evaluate
    exact = _oracle_year_exact()
    index = {y: _round(exact[y]) - (100 if i % 2 == 0 else -100) for i, y in enumerate(YEARS)}
    model, error = _evaluate(_copy(tmp_path), index_bps=index.get)
    assert model is None and "verfehlt die Kalibrierung" in error and "MAE" in error


def test_one_sided_error_is_reported_as_bias_and_judged_by_mae(tmp_path):
    from services.market_data.stress_bond_model import _evaluate
    exact = _oracle_year_exact()
    index = {y: _round(exact[y]) - 40 for y in YEARS}
    model, error = _evaluate(_copy(tmp_path), index_bps=index.get)
    assert error is None
    bias = sum(exact[y] - index[y] for y in YEARS) / 11
    assert model["verdict"]["bias_bps"] == bias and abs(bias - 40) < 1


def test_a_missing_reference_year_makes_the_model_unavailable(tmp_path):
    """Nie «einzelne Jahre genuegen»: jedes Jahr der Menge braucht seinen Wert."""
    from services.market_data.stress_bond_model import _evaluate
    index = {y: v for y, v in SBI.items() if y != 2016}
    model, error = _evaluate(_copy(tmp_path), index_bps=index.get)
    assert model is None and error == "Modellpaket: Kalibrierungsjahr 2016 ohne veröffentlichten Indexwert"


def test_a_missing_calibration_window_makes_the_model_unavailable(tmp_path):
    from services.market_data.stress_bond_model import _evaluate

    def drop(pkg):
        pkg["windows"] = [w for w in pkg["windows"] if w["end"] != "2019-12-31"]
    model, error = _evaluate(_copy(tmp_path, drop))
    assert model is None and error == "Modellpaket: Kalibrierungsjahr 2019 ohne Kalenderjahresfenster"


@pytest.mark.parametrize("years", [
    [2014, 2015, 2017], [2015, 2014], [], [2014, 2014], ["2014"], [True],
])
def test_year_set_must_be_gapless_ascending_integers(tmp_path, years):
    from services.market_data.stress_bond_model import _evaluate
    model, error = _evaluate(_copy(tmp_path, lambda p: p["calibration"].update(years=years)))
    assert model is None and "Kalibrierungsjahre" in error


def test_product_pin_rejects_a_changed_year_set(tmp_path, monkeypatch):
    from services.market_data import stress_bond_model as m
    changed = _copy(tmp_path, lambda p: p["calibration"].update(years=[2019, 2020]))
    monkeypatch.setattr(m, "_package_path", lambda: changed)
    assert m._evaluate() == (None, "Modellpaket weicht vom Hash-Pin ab")


def test_old_bias_field_is_never_read_as_mae(tmp_path):
    from services.market_data.stress_bond_model import _evaluate

    def old(pkg):
        cal = pkg["calibration"]
        cal["max_abs_mean_deviation_bps"] = cal.pop("max_mean_abs_deviation_bps")
    model, error = _evaluate(_copy(tmp_path, old))
    assert model is None and "Altfeld max_abs_mean_deviation_bps" in error


@pytest.mark.parametrize("field, value", [
    ("reference_package_version", "sbi-aaa-bbb-tr.2026-12-28.1"),
    ("reference_package_sha256", "0" * 64),
])
def test_calibration_is_bound_to_the_reference_package_version(tmp_path, field, value):
    from services.market_data.stress_bond_model import _evaluate
    model, error = _evaluate(_copy(tmp_path, lambda p: p["calibration"].update({field: value})))
    assert model is None and "andere Fassung des Referenzpakets" in error


def test_every_category_has_exactly_one_versioned_source_series(tmp_path):
    from services.market_data.stress_bond_model import _evaluate
    model, error = _evaluate(_copy(tmp_path, lambda p: p["source"]["series"].pop()))
    assert model is None and error == "Modellpaket: Quellreihen passen nicht zu den Kategorien"
    model, error = _evaluate(_copy(tmp_path, lambda p: p["source"].update(retrieved="30.12.2026")))
    assert model is None and error == "Modellpaket: Abrufdatum der Quelle ungültig"


def test_duplicate_window_is_rejected(tmp_path):
    from services.market_data.stress_bond_model import _evaluate
    model, error = _evaluate(_copy(tmp_path, lambda p: p["windows"].append(p["windows"][0])))
    assert model is None and "doppelt" in error


# ---------------------------------------------------------------------------
# 2. Kunden-Gate
# ---------------------------------------------------------------------------

def test_shipped_ledger_has_no_release():
    data = json.loads(LEDGER.read_text(encoding="utf-8"))
    assert data["schema_version"] == 1 and data["releases"] == []
    from services.market_data.stress_bond_model import stress_bond_model_release
    status = stress_bond_model_release()
    assert status["released"] is False and status["status"] == "not_released"


def test_customer_text_comes_from_customer_terms():
    from core import customer_terms as t
    assert t.STRESS_MODEL_NOT_RELEASED_TEXT == "Nicht berechnet: Modell nicht freigegeben"
    assert t.stress_model_not_released_text(["Anleihen Schweiz"]).startswith(t.STRESS_MODEL_NOT_RELEASED_TEXT + ". ")


def test_without_release_the_model_phases_are_not_computed_in_the_customer_channel():
    from core.reason_codes import ReasonCode
    from services.backtest_stress import compute_stress_bundle
    bundle = compute_stress_bundle(W, IDENTITY_FX)
    assert [s["id"] for s in bundle["scenarios"]] == ["bonds_crash_2022"]
    reasons = {u["id"]: u["reason_code"] for u in bundle["unavailable_scenarios"]}
    assert reasons == {**{s: ReasonCode.STRESS_MODEL_NOT_RELEASED for s in CHF_BOND_MODEL_UNRELEASED_SCENARIOS},
                       **{s: ReasonCode.STRESS_REFERENCE_SERIES_MISSING for s in CHF_BOND_UNBACKED_SCENARIOS}}
    for u in bundle["unavailable_scenarios"]:
        if u["id"] in CHF_BOND_MODEL_UNRELEASED_SCENARIOS:
            assert u["message"].startswith("Nicht berechnet: Modell nicht freigegeben. ")
    note = bundle["currency_note"]
    assert "• Nicht berechnet: Modell nicht freigegeben: Globale Finanzkrise 2008 und Covid-Crash 2020." in note
    # keine Modellzahl, kein Modellhinweis und keine Modellquelle im Kundenkanal
    text = json.dumps(bundle, ensure_ascii=False)
    assert "Modellreihe snb-" not in text and "Quelle: SNB" not in text
    assert "modelliert aus Renditen" not in text


def _scenario_bonds(bundle_or_catalog_scenarios, sid):
    return [e["bonds"] for e in bundle_or_catalog_scenarios[sid]["annual_returns_bps"]]


def test_with_a_valid_release_the_model_phases_are_computed(monkeypatch, tmp_path):
    from services.backtest_stress import compute_stress_bundle, reference_stress_catalog
    install_stress_model_release(monkeypatch, tmp_path)
    sc = reference_stress_catalog("CHF", W)["scenarios"]
    exact = {(w["start"], w["end"]): _round(_oracle_exact(w) * 10000) for w in _pkg()["windows"]}
    assert _scenario_bonds(sc, "global_financial_crisis_2008") == [
        exact[("2007-12-31", "2008-12-31")], exact[("2008-12-31", "2009-12-31")]] == [377, 918]
    covid1 = exact[("2019-12-31", "2020-03-23")]
    rest = _round(((1 + Fraction(SBI[2020], 10000)) / (1 + Fraction(covid1, 10000)) - 1) * 10000)
    assert _scenario_bonds(sc, "covid_2020") == [covid1, rest] == [-294, 396]
    bundle = compute_stress_bundle(W, IDENTITY_FX)
    assert sorted(s["id"] for s in bundle["scenarios"]) == [
        "bonds_crash_2022", "covid_2020", "global_financial_crisis_2008"]
    assert "Modell nicht freigegeben" not in bundle["currency_note"]


def test_release_is_read_on_every_call(monkeypatch, tmp_path):
    """Pruefung beim Lesen: Freigabe wirkt ohne Neustart, Entfernen sperrt wieder."""
    from services.backtest_stress import reference_stress_catalog
    ledger = install_stress_model_release(monkeypatch, tmp_path, releases=[])
    assert reference_stress_catalog("CHF", W)["scenarios"]["covid_2020"] is None
    write_stress_model_ledger(ledger, [stress_model_release_record()])
    assert reference_stress_catalog("CHF", W)["scenarios"]["covid_2020"] is not None
    write_stress_model_ledger(ledger, [stress_model_release_record(),
                                       stress_model_release_record(status="revoked")])
    assert reference_stress_catalog("CHF", W)["scenarios"]["covid_2020"] is None


def _released(monkeypatch, tmp_path, releases):
    from services.market_data.stress_bond_model import stress_bond_model_release
    install_stress_model_release(monkeypatch, tmp_path, releases=releases)
    return stress_bond_model_release()


@pytest.mark.parametrize("change, status", [
    (dict(proposed=("Anna Muster", "CIO"), approved=("anna  MUSTER", "Risk")), "ledger_invalid"),  # Vier Augen
    (dict(version="snb-rendoblid-d7.2026-12-30.1"), "not_released"),                             # alte Version
    (dict(sha256="b0e945bcd2d458216c0fd0972f5062c2885c963e8f42fee1642f9c28bd0c1c24"), "not_released"),
    (dict(committee="  "), "ledger_invalid"),
    (dict(decided_on="2.1.2027"), "ledger_invalid"),
    (dict(decision_reference="C:/protokoll.pdf"), "ledger_invalid"),
    (dict(record_sha256="0" * 64), "ledger_invalid"),
    (dict(status="draft"), "ledger_invalid"),
    (dict(status="revoked"), "revoked"),
])
def test_invalid_or_foreign_release_records_do_not_release(monkeypatch, tmp_path, change, status):
    got = _released(monkeypatch, tmp_path, [stress_model_release_record(**change)])
    assert got["released"] is False and got["status"] == status


def test_missing_fixed_term_is_invalid(monkeypatch, tmp_path):
    rec = stress_model_release_record()
    terms = dict(rec["fixed_terms"])
    terms.pop("abort_criteria")
    got = _released(monkeypatch, tmp_path, [stress_model_release_record(fixed_terms=terms)])
    assert got["status"] == "ledger_invalid" and "fixierte Punkte" in got["reason"]


def test_one_broken_record_invalidates_the_whole_ledger(monkeypatch, tmp_path):
    """Nie still wegfiltern (fail-closed): ein gueltiger Eintrag neben einem kaputten gilt nicht."""
    got = _released(monkeypatch, tmp_path, [stress_model_release_record(),
                                            stress_model_release_record(committee="")])
    assert got["released"] is False and got["status"] == "ledger_invalid"


def test_unreadable_or_missing_ledger_is_closed(monkeypatch, tmp_path):
    from services.market_data import stress_bond_model as m
    broken = tmp_path / "broken.json"
    broken.write_text("{", encoding="utf-8")
    monkeypatch.setattr(m, "_releases_path", lambda: broken)
    assert m.stress_bond_model_release()["status"] == "ledger_invalid"
    monkeypatch.setattr(m, "_releases_path", lambda: tmp_path / "fehlt.json")
    assert m.released_stress_bond_model() is None


def test_release_record_hash_is_independent_of_key_order(monkeypatch, tmp_path):
    rec = stress_model_release_record()
    reordered = dict(reversed(list(rec.items())))
    assert _released(monkeypatch, tmp_path, [reordered])["released"] is True


def test_admin_view_is_read_only_diagnosis_with_not_released_label(monkeypatch, tmp_path):
    from services.market_data.stress_bond_model import stress_bond_model_admin_view
    view = stress_bond_model_admin_view()
    assert view["label"] == "nicht freigegeben" and view["released"] is False
    assert view["calibration"]["mae_limit_bps"] == 50 and view["calibration"]["year_limit_bps"] == 200
    exact = _oracle_year_exact()
    mae = sum(abs(exact[y] - SBI[y]) for y in YEARS) / 11
    bias = sum(exact[y] - SBI[y] for y in YEARS) / 11
    assert view["calibration"]["mean_abs_deviation_bps"] == f"{float(mae):.2f}"
    assert view["calibration"]["bias_bps"] == f"{float(bias):.2f}"
    assert {(w["start"], w["end"]): w["model_bps"] for w in view["windows"]}[("2019-12-31", "2020-03-23")] == -294
    json.dumps(view)  # serialisierbar (API)
    install_stress_model_release(monkeypatch, tmp_path)
    released = stress_bond_model_admin_view()
    assert released["label"] == "freigegeben" and released["release"]["committee"] == "Anlagekomitee (Test)"


def test_admin_route_is_read_only_and_installation_scoped():
    """GET /admin/stress-model: nur lesend, zentrale Installationssperre (k30/h180-Inventar)."""
    from fastapi.routing import APIRoute

    from main import app
    from routers.allocation import get_stress_model_status
    routes = [r for r in app.routes if isinstance(r, APIRoute) and r.path == "/admin/stress-model"]
    assert [sorted(r.methods) for r in routes] == [["GET"]]
    deps = {getattr(d.call, "__name__", "") for d in routes[0].dependant.dependencies}
    assert "require_installation_operator" in deps
    assert get_stress_model_status(current_user=None)["label"] == "nicht freigegeben"


def test_admin_panel_renders_only_text_from_the_server():
    from tests.monolith_source import read_monolith_bundle
    front = BACKEND.parent / "ares-desktop" / "frontend"
    html = read_monolith_bundle()
    js = (front / "admin-stress-model.js").read_text(encoding="utf-8")
    # eigenes Modul, im Monolithen nur die Einbindung (Groessenbudget)
    assert html.count('<script src="./admin-stress-model.js"></script>') == 1
    assert "admin-mdata-stress-model" not in html and "/admin/stress-model" not in html
    assert '"frontend/admin-stress-model.js"' in (BACKEND.parent / "ares-desktop" / "package.json").read_text(encoding="utf-8")
    assert "innerHTML" not in js and "textContent" in js
    assert "value.id = 'admin-mdata-stress-model'" in js
    assert "API.get('/admin/stress-model')" in js
    assert "window.loadMarketDataStatus = hooked" in js and "original.apply(this, arguments)" in js

def test_optimizer_panel_has_the_same_gate():
    import numpy as np
    from core.reason_codes import ReasonCode
    from services.optimizer.scenario_engine import BUCKET_ORDER
    from services.optimizer.stress_scenarios import convert_stress_scenarios, evaluate_stress_set
    out = evaluate_stress_set(convert_stress_scenarios(IDENTITY_FX),
                              weights=np.asarray([W[b] / 10000 for b in BUCKET_ORDER]),
                              initial_wealth_rappen=1_000_000_00, cashflow_series_rappen=[0] * 5,
                              liability_path_rappen=None, horizon_years=5)
    assert sorted(k for k, v in out.items() if v["available"]) == ["bonds_crash_2022"]
    for sid in CHF_BOND_MODEL_UNRELEASED_SCENARIOS:
        assert out[sid]["reason_code"] == ReasonCode.STRESS_MODEL_NOT_RELEASED
        assert out[sid]["message"].startswith("Nicht berechnet: Modell nicht freigegeben. ")
    for sid in CHF_BOND_UNBACKED_SCENARIOS:
        assert out[sid]["reason_code"] == ReasonCode.STRESS_REFERENCE_SERIES_MISSING
