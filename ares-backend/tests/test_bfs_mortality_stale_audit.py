"""Sprint U-34 (Roadmap-Punkt 34, 2026-06-04): BFS-Mortality Stale-Audit
+ Plausibilitaets-Tests.

Pre-U-34
--------
services/mortality/bfs.py hatte eine Period-Tafel hartcoded, aber
keinen Stale-Detection-Helper. Berater hatte keine Sichtbarkeit ob die
Tafel veraltet ist (BFS publiziert alle ~3 Jahre eine neue Period-Tafel).

Post-U-34
---------
- BFS_VINTAGE_START_YEAR / BFS_VINTAGE_END_YEAR / BFS_STALE_THRESHOLD_YEARS
- is_stale_for_year(ref_year) -> bool
- BFSMortalityTable.is_stale(ref_year) Convenience
- Plausibilitaets-Tests fuer Life-Expectancy gegen BFS-Werte
- Update-Strategie im Modul-Docstring
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from services.mortality.bfs import (  # noqa: E402
    BFS_PERIOD_TABLE,
    BFS_STALE_THRESHOLD_YEARS,
    BFS_VINTAGE_END_YEAR,
    BFS_VINTAGE_START_YEAR,
    BFSMortalityTable,
    is_stale_for_year,
)


# ---------------------------------------------------------------------------
# Vintage-Konstanten
# ---------------------------------------------------------------------------

def test_vintage_constants_2025():
    assert BFS_VINTAGE_START_YEAR == 2025
    assert BFS_VINTAGE_END_YEAR == 2025


def test_stale_threshold_5_years():
    """BFS-Update-Rhythmus ~3 Jahre + 2 Jahre Puffer."""
    assert BFS_STALE_THRESHOLD_YEARS == 5


def test_table_carries_vintage():
    """Tafel selbst muss Vintage-Info tragen fuer Audit-Trail."""
    assert BFS_PERIOD_TABLE.vintage_start_year == 2025
    assert BFS_PERIOD_TABLE.vintage_end_year == 2025


# ---------------------------------------------------------------------------
# is_stale_for_year — Stale-Logik
# ---------------------------------------------------------------------------

def test_not_stale_within_threshold():
    """2026 = 1 Jahr nach Vintage-Ende, nicht stale."""
    assert is_stale_for_year(2026) is False
    assert is_stale_for_year(2028) is False
    assert is_stale_for_year(2030) is False  # genau 5 Jahre = noch nicht stale


def test_stale_after_threshold():
    """2031 = 6 Jahre nach Vintage-Ende -> stale."""
    assert is_stale_for_year(2031) is True
    assert is_stale_for_year(2033) is True


def test_not_stale_for_reference_before_vintage():
    """Pre-vintage Reference (z.B. historischer Audit) -> nicht stale."""
    assert is_stale_for_year(2020) is False
    assert is_stale_for_year(2010) is False
    assert is_stale_for_year(2024) is False


def test_not_stale_at_vintage_end():
    assert is_stale_for_year(2025) is False


def test_stale_with_custom_threshold():
    """Mit threshold=2 ist 2028 schon stale (3 Jahre Differenz)."""
    assert is_stale_for_year(2028, threshold_years=2) is True
    assert is_stale_for_year(2027, threshold_years=2) is False


def test_stale_with_custom_vintage_year():
    """Wenn neue Tafel publiziert wird (z.B. 2024), kann threshold neu gesetzt."""
    assert is_stale_for_year(2030, vintage_end_year=2024) is True
    assert is_stale_for_year(2028, vintage_end_year=2024) is False


def test_table_is_stale_convenience_method():
    """BFSMortalityTable.is_stale() Wrapper."""
    assert BFS_PERIOD_TABLE.is_stale(2031) is True
    assert BFS_PERIOD_TABLE.is_stale(2030) is False


# ---------------------------------------------------------------------------
# Plausibilitaets-Tests fuer Life-Expectancy
#
# H-310 «bfs» (24.12.2026): die Tafel ist die amtliche BFS-Tafel 2025 (siehe
# services/mortality/bfs.py). Die frueher bewusst weiten Baender, die die zu
# niedrigen Naeherungswerte durchliessen, sind auf +-0.05 Jahre um die
# BFS-Publikation verengt (Orakel aus der Rohdatei:
# tests/test_bfs_sterbetafel_verified.py).
# ---------------------------------------------------------------------------

def test_life_expectancy_male_at_birth_plausible():
    """e0 Maenner, BFS 2025: 82.7."""
    le = BFS_PERIOD_TABLE.life_expectancy(0, "M")
    assert abs(le - 82.7) <= 0.05, f"LE Maenner Geburt {le:.2f} nicht 82.7 +-0.05"


def test_life_expectancy_female_at_birth_plausible():
    """e0 Frauen, BFS 2025: 86.3."""
    le = BFS_PERIOD_TABLE.life_expectancy(0, "F")
    assert abs(le - 86.3) <= 0.05, f"LE Frauen Geburt {le:.2f} nicht 86.3 +-0.05"


def test_life_expectancy_male_at_65_plausible():
    """e65 Maenner, BFS 2025: 20.7."""
    remaining = BFS_PERIOD_TABLE.life_expectancy(65, "M")
    assert abs(remaining - 20.7) <= 0.05, f"Remaining @65 M {remaining:.2f}"


def test_life_expectancy_female_at_65_plausible():
    """e65 Frauen, BFS 2025: 23.2."""
    remaining = BFS_PERIOD_TABLE.life_expectancy(65, "F")
    assert abs(remaining - 23.2) <= 0.05, f"Remaining @65 F {remaining:.2f}"


def test_female_outlives_male_at_every_age():
    """Gender-Gap: Frauen leben laenger als Maenner in jedem
    Standard-Alter (5, 30, 65, 80)."""
    for age in (5, 30, 65, 80):
        m = BFS_PERIOD_TABLE.life_expectancy(age, "M")
        f = BFS_PERIOD_TABLE.life_expectancy(age, "F")
        assert f > m, f"At age {age}: F={f:.2f} <= M={m:.2f}"


# ---------------------------------------------------------------------------
# qx-Properties (Sanity gegen Daten-Korruption)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("sex", ["M", "F"])
@pytest.mark.parametrize("age", [0, 25, 50, 75, 100, 118])
def test_qx_in_valid_probability_range(age, sex):
    """q(x) muss in [0, 1] sein."""
    q = BFS_PERIOD_TABLE.qx(age, sex)
    assert 0.0 <= q <= 1.0, f"q({age}, {sex}) = {q} outside [0, 1]"


def test_qx_terminal_age_is_one():
    """Bei max_age = 119: q = 1.0 (Schluss-Tafel)."""
    assert BFS_PERIOD_TABLE.qx(119, "M") == 1.0
    assert BFS_PERIOD_TABLE.qx(119, "F") == 1.0


def test_qx_monotonically_increases_in_adult_age():
    """Ab Alter 30 muss q(x) monoton steigen (Gompertz-typisch)."""
    prev_q_m = BFS_PERIOD_TABLE.qx(30, "M")
    prev_q_f = BFS_PERIOD_TABLE.qx(30, "F")
    for age in range(31, 100):
        q_m = BFS_PERIOD_TABLE.qx(age, "M")
        q_f = BFS_PERIOD_TABLE.qx(age, "F")
        assert q_m >= prev_q_m, f"q monotonicity break M @ age {age}"
        assert q_f >= prev_q_f, f"q monotonicity break F @ age {age}"
        prev_q_m, prev_q_f = q_m, q_f


def test_qx_raises_for_invalid_sex():
    with pytest.raises(ValueError, match="sex"):
        BFS_PERIOD_TABLE.qx(40, "X")


def test_qx_raises_for_negative_age():
    with pytest.raises(ValueError, match="age"):
        BFS_PERIOD_TABLE.qx(-1, "M")


# ---------------------------------------------------------------------------
# Survival-Curve Properties
# ---------------------------------------------------------------------------

def test_survival_curve_starts_at_one():
    s = BFS_PERIOD_TABLE.survival_curve(40, "M")
    assert s[0] == 1.0


def test_survival_curve_monotonically_decreasing():
    s = BFS_PERIOD_TABLE.survival_curve(40, "F")
    for i in range(1, len(s)):
        assert s[i] <= s[i - 1], f"Survival increases at idx {i}"


def test_survival_curve_at_max_age_terminal():
    """S(t) am Ende ist sehr klein (kein 1.0)."""
    s = BFS_PERIOD_TABLE.survival_curve(40, "M")
    assert s[-1] < 0.01, f"S terminal = {s[-1]} zu hoch"
