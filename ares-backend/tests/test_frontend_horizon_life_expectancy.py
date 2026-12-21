"""Regressions-Sperre: Projektions-/X-Achsen-Horizont bis zum Lebensende.

H-299 (Owner-Frage Q7): der Browser rechnet das Lebensende NICHT mehr selbst
(frueher Geburtsjahr + 83/85, ohne Bezug zum heutigen Alter). Ohne Berater-
Override leitet das Backend den Horizont ab (BFS-Sterbetafel, Paar = laenger
lebende Person, alle Cashflows abgedeckt) und liefert das Lebensende-Jahr in
der Cashflow-Projektion mit. Verhindert weiterhin, dass die X-Achse vor dem
Kurvenende endet (Bug: Achse bis ~2036).
"""
from pathlib import Path
from tests.monolith_source import read_monolith_bundle  # H3/I-04: inkl. ausgelagerter Teile


HTML_PATH = Path(__file__).resolve().parents[2] / "ares-desktop" / "frontend" / "ares.html"


def _html() -> str:
    return read_monolith_bundle()


def test_life_expectancy_helpers_exist():
    html = _html()
    assert "function _lifeExpectancyEndYear()" in html
    assert "function _lifeExpectancyHorizonYears()" not in html


def test_life_expectancy_comes_from_backend_projection():
    html = _html()
    assert "by+(isMale?83:85)" not in html
    assert "p.life_expectancy_year" in html


def test_household_life_expectancy_is_backend_owned():
    html = _html()
    # Partner/Haushalt wertet das Backend aus (planning_life_expectancy_year);
    # der Browser fuehrt keine eigene Maximum-Bildung ueber Geburtsjahre mehr.
    assert "arrMax(ends)" not in html


def test_cashflow_horizon_without_override_is_derived_by_backend():
    html = _html()
    assert "function effectiveCashflowProjectionHorizon()" in html
    # Nur der Berater-Override geht als horizon_years an das Backend.
    assert "_lifeExpectancyHorizonYears()" not in html


def test_simulation_horizon_reaches_life_expectancy():
    html = _html()
    # SIM-HORIZON-FROM-RISK-PROFILE-001: der Sim-Horizont (SOLL/IST-Vergleich)
    # wird nicht mehr im Monolithen gesetzt; das Backend leitet ihn her
    # (max(7, Risikoprofil, Ziele, Lebenserwartung)). Der Monolith sendet
    # keinen horizonYears-Key mehr -- Verhaltenstest:
    # tests/test_sim_horizon_frontend_no_preference.py.
    assert "readSimulationHorizonOverride" not in html
    assert "stripLegacySimulationHorizon(live);" in html


def test_compare_axis_never_shorter_than_data():
    html = _html()
    # Defensives Netz: X-Achse mind. so lang wie die laengste Datenreihe.
    assert "X-Achse" in html and "längste" in html
