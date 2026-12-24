"""H-292 bt15 (Integration 3c, 24.12.2026, Entscheid Koordinator): angepasste
Kopie von ``h292/test_bt15_stress_repro.py`` (Doku-Ordner
docs/audits/reproducers/h292/, Original unveraendert).

Begruendung: Seit #1150 (H-306 Rest 1) rechnet der Stresstest jede Phase mit
den Kursen des Stresszeitraums in die Referenzwaehrung um; dafuer verlangt
``compute_stress_for_weights(weights_bps, fx)`` die Kursquelle ``fx``
(``StressFx``). Das Original ruft die Funktion ohne ``fx`` auf und bricht mit
TypeError ab -- ein Signaturwechsel, kein Befund. Die Kopie uebergibt
``tests.stress_fx_helpers.IDENTITY_FX`` (Kursverhaeltnis 1, keine
Waehrungswirkung); damit prueft sie unveraendert die Katalogarithmetik von
BT-15 (Erholung haengt vom Portfolio ab). Die Umrechnung selbst prueft
tests/test_h306_bt_rest.py. Alle uebrigen Proben (BT-16/17) sind unveraendert.

conftest.py ist eine unveraenderte Kopie von h292/conftest.py.

Aufruf: ARES_BACKEND=<checkout>/ares-backend NPROC=0 bash /c/tmp/t.sh <name> <dieser Ordner>
"""
import inspect

from conftest import DE, mandate, seed_annual, seed_mandate


# BT-15 (mittel): "Erholung" ist ein fester Katalogwert, unabhaengig vom Portfolio.
def test_stress_recovery_depends_on_portfolio():
    from services.backtest_stress import compute_stress_for_weights
    from tests.stress_fx_helpers import IDENTITY_FX

    cash = {"equities": 0, "bonds": 0, "real_estate": 0, "alternatives": 0, "liquidity": 10000}
    equity = {"equities": 10000, "bonds": 0, "real_estate": 0, "alternatives": 0, "liquidity": 0}
    dot_cash = next(s for s in compute_stress_for_weights(cash, IDENTITY_FX) if s["id"] == "dotcom_2000_2002")
    dot_eq = next(s for s in compute_stress_for_weights(equity, IDENTITY_FX) if s["id"] == "dotcom_2000_2002")
    assert dot_cash["max_drawdown_bps"] == 0
    assert dot_cash["recovery_months"] in (0, None), (
        f"100 % Liquiditaet ohne Verlust, ausgewiesen 'Erholung {dot_cash['recovery_months']} Mt.'")
    assert dot_cash["recovery_months"] != dot_eq["recovery_months"]


# BT-16 (mittel): Backtest weder versiegelt noch archiviert; Eingangsdaten
# werden ueberschrieben (overwrite=True) ohne Version.
def test_backtest_result_carries_input_fingerprint(sf):
    from services.backtest_strategy import run_strategy_backtest

    mid = seed_mandate(sf)
    seed_annual(sf, {y: {de: 300 for de in DE} for y in range(2015, 2020)})
    with sf() as s:
        res = run_strategy_backtest(s, mandate(s, mid))
    keys = {k for k in res if "hash" in k or "evidence" in k or "data_version" in k}
    assert keys, "kein Daten-/Ergebnis-Fingerabdruck im Backtest -- nicht nachweisbar wiederholbar"


def test_backtest_pdf_is_archived_like_other_customer_pdfs():
    from routers import pdf_reports

    src = inspect.getsource(pdf_reports.get_backtest_pdf)
    assert "_archive_final" in src, (
        "Backtest-PDF (Kundendokument mit Vergangenheitswerten) wird weder archiviert noch gehasht")


# BT-17 (niedrig): erfundenes Startkapital 100'000 mit fester CHF-Angabe.
def test_fallback_start_capital_uses_mandate_currency(sf):
    from services.backtest_strategy import run_strategy_backtest

    mid = seed_mandate(sf, base_currency="EUR", advisory_wealth=0)
    seed_annual(sf, {y: {de: 300 for de in DE} for y in range(2015, 2020)})
    with sf() as s:
        try:
            res = run_strategy_backtest(s, mandate(s, mid))
        except Exception:  # noqa: BLE001 - Ablehnung statt erfundenem Startkapital ist korrekt
            return
    assert not any("CHF 100'000" in w for w in res["warnings"]), (
        "EUR-Mandat: Hinweis nennt 'CHF 100'000', das PDF zeigt 'EUR 100'000' als Startkapital")
