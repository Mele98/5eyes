"""BFSMortalityTable Tests — Plausibilitaet der Werte + Methoden."""
from __future__ import annotations

import numpy as np
import pytest

from services.mortality.bfs import BFS_PERIOD_TABLE, BFSMortalityTable


def test_max_age_119():
    assert BFS_PERIOD_TABLE.max_age == 119


def test_q_119_is_one():
    """Schluss-Tafel: q(119) = 1.0 fuer beide Geschlechter."""
    assert BFS_PERIOD_TABLE.qx(119, "M") == 1.0
    assert BFS_PERIOD_TABLE.qx(119, "F") == 1.0


def test_q_negative_age_raises():
    with pytest.raises(ValueError, match="age"):
        BFS_PERIOD_TABLE.qx(-1, "M")


def test_q_invalid_sex_raises():
    with pytest.raises(ValueError, match="sex"):
        BFS_PERIOD_TABLE.qx(50, "X")


def test_q_above_max_age_returns_one():
    assert BFS_PERIOD_TABLE.qx(150, "M") == 1.0


def test_q_increases_with_age_above_30():
    """Mortalitaet steigt monoton ab Alter 30."""
    qs_m = [BFS_PERIOD_TABLE.qx(age, "M") for age in range(30, 110)]
    for i in range(1, len(qs_m)):
        assert qs_m[i] >= qs_m[i - 1], f"q decreases at age {30+i}: {qs_m[i-1]} → {qs_m[i]}"


def test_female_lower_mortality_than_male_at_65():
    """Frauen leben statistisch laenger — q(65) sollte tiefer sein."""
    qm = BFS_PERIOD_TABLE.qx(65, "M")
    qf = BFS_PERIOD_TABLE.qx(65, "F")
    assert qf < qm


def test_life_expectancy_at_birth_male():
    """CH Maenner Lebenserwartung bei Geburt: BFS 2025 82.7 Jahre."""
    e0 = BFS_PERIOD_TABLE.life_expectancy(0, "M")
    assert 82.65 <= e0 <= 82.75, f"e(0,M)={e0:.2f} sollte 82.7 sein"


def test_life_expectancy_at_birth_female():
    """CH Frauen Lebenserwartung bei Geburt: BFS 2025 86.3 Jahre."""
    e0 = BFS_PERIOD_TABLE.life_expectancy(0, "F")
    assert 86.25 <= e0 <= 86.35, f"e(0,F)={e0:.2f} sollte 86.3 sein"


def test_life_expectancy_at_65_male():
    """CH Maenner bei 65: BFS 2025 noch 20.7 Jahre → bis ~85.7."""
    e65 = BFS_PERIOD_TABLE.life_expectancy(65, "M")
    assert 20.65 <= e65 <= 20.75, f"e(65,M)={e65:.2f} sollte 20.7 sein"


def test_life_expectancy_at_65_female():
    """CH Frauen bei 65: BFS 2025 noch 23.2 Jahre."""
    e65 = BFS_PERIOD_TABLE.life_expectancy(65, "F")
    assert 23.15 <= e65 <= 23.25, f"e(65,F)={e65:.2f} sollte 23.2 sein"


def test_life_expectancy_at_80_decreases():
    """Lebenserwartung sinkt mit Alter — e(80) < e(65)."""
    assert BFS_PERIOD_TABLE.life_expectancy(80, "M") < BFS_PERIOD_TABLE.life_expectancy(65, "M")
    assert BFS_PERIOD_TABLE.life_expectancy(80, "F") < BFS_PERIOD_TABLE.life_expectancy(65, "F")


def test_survival_curve_starts_at_one():
    """S(0) = 1.0 (definitionsgemaess noch lebend bei t=0)."""
    s = BFS_PERIOD_TABLE.survival_curve(65, "M")
    assert s[0] == 1.0


def test_survival_curve_ends_near_zero():
    """S(max_age - current_age) ist sehr klein (alle gestorben)."""
    s = BFS_PERIOD_TABLE.survival_curve(65, "M")
    assert s[-1] < 0.001


def test_survival_curve_monotonic_decreasing():
    """S(t) ist monoton fallend."""
    s = BFS_PERIOD_TABLE.survival_curve(65, "M")
    diffs = np.diff(s)
    assert (diffs <= 0).all(), "survival should be non-increasing"


def test_survival_curve_shape():
    """Shape = max_age - current_age + 1."""
    s = BFS_PERIOD_TABLE.survival_curve(50, "M")
    assert s.shape == (BFS_PERIOD_TABLE.max_age - 50 + 1,)


def test_survival_curve_invalid_current_age_raises():
    with pytest.raises(ValueError):
        BFS_PERIOD_TABLE.survival_curve(-1, "M")
    with pytest.raises(ValueError):
        BFS_PERIOD_TABLE.survival_curve(200, "M")


def test_survival_curve_invalid_sex_raises():
    with pytest.raises(ValueError):
        BFS_PERIOD_TABLE.survival_curve(50, "Z")


def test_default_instance_matches_class_default():
    """BFS_PERIOD_TABLE Default-Instanz hat Standard-Werte."""
    fresh = BFSMortalityTable()
    assert fresh.name == BFS_PERIOD_TABLE.name
    assert fresh.max_age == BFS_PERIOD_TABLE.max_age


def test_q_at_infant_mortality_higher_than_at_10():
    """q(0) > q(10) (Saeuglingssterblichkeit)."""
    assert BFS_PERIOD_TABLE.qx(0, "M") > BFS_PERIOD_TABLE.qx(10, "M")
    assert BFS_PERIOD_TABLE.qx(0, "F") > BFS_PERIOD_TABLE.qx(10, "F")


def test_male_higher_mortality_than_female_at_80():
    """Maennliche Hochaltrige sterben schneller als weibliche."""
    qm = BFS_PERIOD_TABLE.qx(80, "M")
    qf = BFS_PERIOD_TABLE.qx(80, "F")
    assert qm > qf


def test_120_values_per_sex():
    """Q-Arrays haben genau 120 Werte (Alter 0..119)."""
    assert len(BFS_PERIOD_TABLE._q_male) == 120
    assert len(BFS_PERIOD_TABLE._q_female) == 120
