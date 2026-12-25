"""Codex-Auflage #1135 (H-305, 24.12.2026): Haushalts-Lebensende eines Paares.

Befund: Fuer Paare nahm Ares das MAXIMUM der beiden Einzelmediane als
Haushalts-Lebensende. Das ist nicht der Median der Lebensdauer des letzten
Ueberlebenden. Unter Unabhaengigkeit gilt P(beide verstorben bis t) =
F1(t) * F2(t); Median = kleinstes t mit F1(t) * F2(t) >= 0.5, P80 analog
>= 0.8. Koordinator-Entscheid: statistisch korrekt rechnen.

Orakel: eigene Implementierung direkt aus den Rohwerten der Tafel
(``_Q_MALE``/``_Q_FEMALE``, ohne ``qx`` und ohne die Produktfunktionen
``person_survival_curve``/``last_survivor_survival``/``quantile_offset_from_survival``).
Zusaetzlich die unabhaengig von Codex gerechnete Tabelle aus H-300 §3
(gleichaltriges Paar Mann/Frau, P50/P80).

Vertraege:
1. Codex-Faelle 90/88 und 65/60: Produkt = Orakel (Median und P80).
2. Gleichaltriges Paar 30/50/65/80/90 = Codex-Tabelle H-300.
3. Partner ohne Geschlecht: Einzelperson wie bisher, Grund im Text.
4. Eigenschaft: Paar-Median >= max(Einzelmediane), P80 >= Median;
   Einzelpersonen unveraendert.
5. Mutation: Max-Regel zurueck -> jede Ansicht (Vorschau/Server/Engine liest
   planning_life_expectancy_year bzw. expected_death_year_offset_from_mandate)
   weicht vom Orakel ab.
"""
from __future__ import annotations

from datetime import date
from types import SimpleNamespace

import pytest

from services.mortality import bfs as _bfs
from services.mortality import horizon
from services.valuation_clock import bound_valuation_date

REF = date(2026, 12, 24)
_RAW = {"M": _bfs._Q_MALE, "F": _bfs._Q_FEMALE}
_LAST_AGE = 119  # Schluss-Tafel: q(119) = 1


def _raw_q(sex: str, age: int) -> float:
    return 1.0 if age >= _LAST_AGE else float(_RAW[sex][age])


def _death_cdf(age: int, sex: str, t: int) -> float:
    """F(t) = P(Tod innerhalb von t Jahren) = 1 - prod_{k<t} (1 - q(age+k))."""
    alive = 1.0
    for k in range(t):
        alive *= 1.0 - _raw_q(sex, age + k)
    return 1.0 - alive


def oracle_offset(persons, p: float) -> int:
    """Kleinstes t >= 1 mit prod_i F_i(t) >= p (Unabhaengigkeit)."""
    for t in range(1, 200):
        both_dead = 1.0
        for age, sex in persons:
            both_dead *= _death_cdf(age, sex, t)
        if both_dead >= p - 1e-12:
            return t
    raise AssertionError("Orakel fand kein Quantil")


def _single_median_oracle(age: int, sex: str) -> int:
    """Bisherige Einzelperson-Regel: erstes t mit Ueberleben < 50 %, min. 1."""
    for t in range(1, 200):
        if 1.0 - _death_cdf(age, sex, t) < 0.5:
            return max(1, t)
    raise AssertionError


def _client(**values):
    base = {"date_of_birth": None, "salutation": None,
            "partner_date_of_birth": None, "partner_salutation": None,
            "partner_first_name": None, "partner_last_name": None}
    base.update(values)
    return SimpleNamespace(**base)


def _mandate(client, **values):
    base = {"client": client, "life_expectancy_year": None, "client_birth_year": None,
            "client_sex": None, "jurisdiction": "CH", "use_mortality_simulation": 0}
    base.update(values)
    return SimpleNamespace(**base)


def _couple(age_man: int, age_woman: int):
    return _client(date_of_birth=f"{REF.year - age_man}-01-15", salutation="Herr",
                   partner_date_of_birth=f"{REF.year - age_woman}-07-01", partner_salutation="Frau")


# ---------------------------------------------------------------- 1 Codex-Faelle

@pytest.mark.parametrize(
    ("man", "woman", "p50", "p80", "old_max"),
    # H-310 (BFS 2025): Naeherung 90/88 = (7, 11, 6), 65/60 = (30, 35, 28).
    [(90, 88, 7, 10, 6), (65, 60, 31, 36, 30)],
)
def test_codex_couples_use_last_survivor(man, woman, p50, p80, old_max):
    persons = [(man, "M"), (woman, "F")]
    assert oracle_offset(persons, 0.5) == p50 and oracle_offset(persons, 0.8) == p80
    assert max(_single_median_oracle(a, s) for a, s in persons) == old_max < p50
    for sim, expected in ((0, p50), (1, p80)):
        with bound_valuation_date(REF):
            basis = horizon.planning_horizon_basis(_mandate(_couple(man, woman), use_mortality_simulation=sim))
        assert basis["year"] == REF.year + expected, sim
        assert basis["longevity_year_p80"] == REF.year + p80
        assert basis["couple"] is True
    with bound_valuation_date(REF):
        basis = horizon.planning_horizon_basis(_mandate(_couple(man, woman)))
    assert basis["method"] == "median_last_survivor"
    assert basis["label"] == f"Lebenserwartung Haushalt (letzter Überlebender, Median) Ende {REF.year + p50}"
    assert f"(80-%-Quantil, letzter Überlebender): Ende {REF.year + p80}" in basis["text"]
    assert "F₁(t)·F₂(t)" in basis["text"] and "Unabhängigkeit" in basis["text"]


# ---------------------------------------------------------------- 2 Codex-Tabelle H-300

@pytest.mark.parametrize(
    ("age", "p50", "p80"),
    # H-310: neu gerechnet mit der BFS-Tafel 2025 (unabhaengiges Orakel aus der
    # BFS-Rohdatei); die Codex-Tabelle H-300 (30: 61/66, 50: 41/46, 65: 27/32,
    # 80: 13/18, 90: 7/10) galt fuer die fruehere Naeherung.
    [(30, 62, 67), (50, 42, 47), (65, 28, 32), (80, 14, 18), (90, 7, 10)],
)
def test_equal_age_couple_matches_codex_h300_table(age, p50, p80):
    persons = [(age, "M"), (age, "F")]
    assert (oracle_offset(persons, 0.5), oracle_offset(persons, 0.8)) == (p50, p80)
    with bound_valuation_date(REF):
        basis = horizon.planning_horizon_basis(_mandate(_couple(age, age)))
    assert (basis["year"], basis["longevity_year_p80"]) == (REF.year + p50, REF.year + p80)


# ---------------------------------------------------------------- 3 Partner ohne Geschlecht

def test_partner_without_sex_stays_single_with_reason():
    client = _client(date_of_birth=f"{REF.year - 65}-01-15", salutation="Herr",
                     partner_date_of_birth=f"{REF.year - 60}-07-01", partner_first_name="P")
    with bound_valuation_date(REF):
        basis = horizon.planning_horizon_basis(_mandate(client))
    assert basis["year"] == REF.year + _single_median_oracle(65, "M")
    assert basis["couple"] is False and basis["partner_incomplete"] is True
    assert basis["method"] == "median_longer_living_person"
    assert basis["text"].endswith("Partner ohne vollständiges Geburtsdatum/Anrede: ohne Partner gerechnet.")
    assert basis["label"] == f"Ende {basis['year']} (Lebenserwartung BFS-Sterbetafel)"


# ---------------------------------------------------------------- 4 Eigenschaften

_AGES = list(range(0, 120, 7)) + [118, 119, 125]


@pytest.mark.parametrize("sexes", [("M", "F"), ("M", "M"), ("F", "F")])
def test_couple_median_never_below_longer_living_single(sexes):
    for a in _AGES:
        assert horizon._median_household_offset([(a, sexes[0])]) == _single_median_oracle(min(a, 119), sexes[0])
        for b in _AGES:
            persons = [(a, sexes[0]), (b, sexes[1])]
            clamped = [(min(x, 119), s) for x, s in persons]
            median = horizon._median_household_offset(persons)
            singles = max(_single_median_oracle(x, s) for x, s in clamped)
            assert median == oracle_offset(clamped, 0.5), persons
            assert median >= singles, persons
            assert oracle_offset(clamped, 0.8) >= median, persons


# ---------------------------------------------------------------- 5 Mutation

def test_max_rule_mutation_is_red(monkeypatch):
    """Max-Regel zurueck: die eine Quelle (Vorschau, Cashflow-Projektion,
    Engine) liefert das alte Jahr und widerspricht dem Orakel."""
    def max_rule(persons):
        if not persons:
            return None
        return max(horizon._bfs_death_age_offset(a, s) for a, s in persons)

    mandate = _mandate(_couple(90, 88))
    with bound_valuation_date(REF):
        good = horizon.planning_life_expectancy_year(mandate)
        monkeypatch.setattr(horizon, "_median_household_offset", max_rule)
        bad = horizon.planning_life_expectancy_year(mandate)
        bad_engine = horizon.life_expectancy_year_from_mandate(mandate, client=mandate.client)
    assert good == REF.year + oracle_offset([(90, "M"), (88, "F")], 0.5)
    assert bad == bad_engine == REF.year + 6 != good
