from datetime import date
from types import SimpleNamespace

import pytest

from services.planning_horizon import life_expectancy_year_for
from services.portfolio_engine import _simulation_horizon_years
from services.valuation_clock import bound_valuation_date


def _client(**values):
    defaults = {
        "date_of_birth": None,
        "salutation": None,
        "partner_date_of_birth": None,
        "partner_salutation": None,
    }
    defaults.update(values)
    return SimpleNamespace(**defaults)


def _mandate(client=None, **values):
    defaults = {
        "client": client,
        "life_expectancy_year": None,
        "client_birth_year": None,
        "client_sex": None,
    }
    defaults.update(values)
    return SimpleNamespace(**defaults)


# H-299 (Owner-Frage Q7): die folgenden Erwartungen pinnten das flache Modell
# (Geburtsjahr + 83/85: 2043/2045). Seit H-299 delegiert life_expectancy_year_for
# an die BFS-Sterbetafel bedingt auf das heutige Alter (Bewertungsjahr 2026);
# Details: tests/test_h299_life_expectancy_single_source.py.
# H-310 (24.12.2026): amtliche BFS-Tafel 2025 statt Naeherung; Mann 1960
# 2046 -> 2047, Frau 1960 2049 -> 2050, Paar 2049 -> 2050.


def test_man_1960_has_bfs_life_expectancy_year_2047():
    client = _client(date_of_birth="1960-03-20", salutation="Herr")
    with bound_valuation_date(date(2026, 1, 1)):
        assert life_expectancy_year_for(client=client) == 2047


def test_woman_1960_has_bfs_life_expectancy_year_2050():
    client = _client(date_of_birth="1960-03-20", salutation="Frau")
    with bound_valuation_date(date(2026, 1, 1)):
        assert life_expectancy_year_for(client=client) == 2050


def test_couple_uses_last_survivor_median_year():
    client = _client(
        date_of_birth="1960-03-20",
        salutation="Herr",
        partner_date_of_birth="1955-04-10",
        partner_salutation="Frau",
    )
    # Mann: 2047, Frau (71): 2045. Codex-Auflage #1135: Median des letzten
    # Ueberlebenden 2050 (vorher das spaetere Einzeljahr 2047).
    with bound_valuation_date(date(2026, 1, 1)):
        assert life_expectancy_year_for(client=client) == 2050


def test_unknown_salutation_is_typed_not_plus_85():
    from services.planning_horizon import LifeExpectancyUnavailableError

    client = _client(date_of_birth="1960-03-20", salutation=None)
    with pytest.raises(LifeExpectancyUnavailableError):
        life_expectancy_year_for(client=client)


def test_missing_client_salutation_falls_back_to_mandate_client_sex():
    """Kontrollrunde 2026-09-21: client.salutation fehlt, mandate.client_sex
    ="M" ist gesetzt -> Maenner-Tafel (2047) statt Frauen-Tafel (2050)."""
    client = _client(date_of_birth="1960-03-20", salutation=None)
    mandate = _mandate(client, client_sex="M")
    with bound_valuation_date(date(2026, 1, 1)):
        assert life_expectancy_year_for(mandate=mandate) == 2047


def test_client_salutation_takes_priority_over_mandate_client_sex():
    """Wenn client.salutation vorhanden ist, bleibt es massgeblich, auch
    wenn mandate.client_sex widersprechen wuerde."""
    client = _client(date_of_birth="1960-03-20", salutation="Frau")
    mandate = _mandate(client, client_sex="M")
    with bound_valuation_date(date(2026, 1, 1)):
        assert life_expectancy_year_for(mandate=mandate) == 2050


def test_manual_mandate_year_has_priority():
    client = _client(date_of_birth="1960-03-20", salutation="Herr")
    mandate = _mandate(client, life_expectancy_year=2050)
    assert life_expectancy_year_for(mandate=mandate) == 2050


def test_simulation_default_uses_derived_life_expectancy_inclusive():
    """Kontrollrunde 2026-09-23 (Phase 2, Mortalitaetsmodell-
    Vereinheitlichung): _simulation_horizon_years nutzt jetzt
    services.mortality.horizon (BFS-Sterbetafel) statt
    services.planning_horizon (flach) fuer diesen internen Modell-Floor --
    siehe test_mortality_horizon_client_partner_support.py fuer die
    Modell-Details. 1960 geboren, maennlich, Bewertungsjahr 2026
    (GOAL-AXIS-VALUATION-YEAR-001: gebundener Stichtag, nicht opened_at) ->
    Sterbejahr 2047 (BFS 2025, H-310; mit der Naeherung 2046), nicht mehr
    2043 (altes flaches Modell)."""
    from services.valuation_clock import bound_valuation_date

    client = _client(date_of_birth="1960-03-20", salutation="Herr")
    mandate = _mandate(client, opened_at="2026-01-01")
    expected = 2047 - 2026 + 1
    with bound_valuation_date(date(2026, 1, 1)):
        assert _simulation_horizon_years({}, [], mandate) == max(10, expected)


def test_simulation_horizon_de_mandate_falls_back_to_generic_floor():
    """Kontrollrunde 2026-09-23 (Phase 2): die BFS-Sterbetafel ist CH-only
    (bewusstes Jurisdiktions-Gate, siehe test_bfs_mortality_jurisdiction_
    gate.py). Das alte flache Modell (planning_horizon) hatte KEINE
    Jurisdiktions-Pruefung und wandte die CH-Konstanten (83/85) blind auch
    auf DE/AT-Mandate an -- fachlich falsch. Nach dem Swap liefert ein DE-
    Mandat keinen Lebenserwartungs-Floor mehr (None -> 0), der generische
    7-Jahre-Minimum bleibt die einzige Untergrenze.

    SIM-HORIZON-FROM-RISK-PROFILE-001 (2026-10-18): die 10-Jahres-Untergrenze
    heisst jetzt SIMULATION_HORIZON_MIN_YEARS (Solver-Mindesthorizont);
    ohne Risikoprofil, Ziele und Lebenserwartung greift nur sie."""
    from services.portfolio_engine_mc_simulation import SIMULATION_HORIZON_MIN_YEARS

    client = _client(date_of_birth="1960-03-20", salutation="Herr")
    mandate = _mandate(client, opened_at="2026-01-01", jurisdiction="DE")
    assert SIMULATION_HORIZON_MIN_YEARS == 10
    assert _simulation_horizon_years({}, [], mandate) == SIMULATION_HORIZON_MIN_YEARS


def test_preference_horizon_is_ignored_life_default_applies():
    """SIM-HORIZON-FROM-RISK-PROFILE-001: ein (Alt-)Praeferenz-Horizont wirkt
    nicht mehr -- frueher hatte "12" Vorrang vor der Lebenserwartung."""
    client = _client(date_of_birth="1990-03-20", salutation="Frau")
    mandate = _mandate(client)
    auto = _simulation_horizon_years({}, [], mandate)
    assert auto > 12
    assert _simulation_horizon_years({"horizonYears": "12"}, [], mandate) == auto


def test_dated_pension_goal_extends_horizon_even_without_horizon_years():
    """Ein datiertes Pensionsziel verlaengert den Horizont ueber die
    Mindestdauer hinaus, auch ohne eigenes horizon_years.

    ERGAENZT am 2026-10-11 (ADR-2): der Mock trug vorher nur drei Felder und
    KEINEN goal_type -- er war damit gar kein Pensionsziel, obwohl der Test
    so heisst. Seit der Horizont fuer wiederkehrende Stroeme aus der letzten
    tatsaechlichen Faelligkeit kommt (statt aus target_date.year), liest die
    Herleitung den Zieltyp, und die Luecke im Mock fiel auf.

    Das Fenster 1.1.(heute+5) bis 31.12.(heute+30) ist jaehrlich: die letzte
    Faelligkeit ist der 1.1.(heute+30), liegt also im Kalenderjahr
    heute+30 -> 31 Buckets.
    """
    future_year = date.today().year + 30
    goal = SimpleNamespace(
        goal_type="Pensionsausgabe",
        horizon_years=None,
        start_date=f"{date.today().year + 5}-01-01",
        target_date=f"{future_year}-12-31",
        is_ongoing=0,
        frequency="jährlich",
        target_amount_rappen=24_000_00,
    )
    horizon = _simulation_horizon_years({}, [goal], None)
    assert horizon == future_year - date.today().year + 1
    assert horizon >= 30
