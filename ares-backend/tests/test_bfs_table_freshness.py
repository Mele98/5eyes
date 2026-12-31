"""H-310 «bfs»: ein Wechsel der Sterbetafel macht betroffene Empfehlungen
"Neuberechnung noetig" -- und nur diese.

Aufbau wie tests/test_dynamic_retirement_phase.py: die Allokation wird unter
dem Vorher-Zustand erzeugt (andere Tafel, ohne Tafel-Feld im Snapshot-Hash),
danach gilt der Nachher-Zustand. Die Vorher-Tafel ist die aktuelle mit um
25 % erhoehten Sterbewahrscheinlichkeiten (kuerzerer Horizont, wie die
fruehere Naeherung).
"""
from __future__ import annotations

import dataclasses

import pytest


@pytest.fixture()
def db_session(tmp_path):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import configure_mappers, sessionmaker

    from database import Base
    from models import (  # noqa: F401
        allocation, clients, mandates, profiling, review, snapshots, users, wealth,
    )
    from models import tenant as _tenant  # noqa: F401

    configure_mappers()
    engine = create_engine(
        f"sqlite:///{tmp_path / 'bfs_table_freshness.db'}",
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(bind=engine)
    factory = sessionmaker(autocommit=False, autoflush=False, expire_on_commit=False, bind=engine)
    s = factory()
    try:
        yield s
    finally:
        s.close()
        engine.dispose()


def _previous_table():
    import services.mortality.bfs as bfs

    current = bfs.BFS_PERIOD_TABLE
    return dataclasses.replace(
        current,
        name="vorher",
        _q_male=tuple(min(1.0, q * 1.25) for q in current._q_male),
        _q_female=tuple(min(1.0, q * 1.25) for q in current._q_female),
    )


def _generate_under_previous_state(
    s, monkeypatch, *, hash_field: bool, life_expectancy_year=None, cutoff_only: bool = False,
):
    import services.mortality.bfs as bfs
    import services.mortality.horizon as horizon
    import services.portfolio_engine as pe
    from models.allocation import TargetAllocation
    from models.mandates import Mandate
    from models.users import User
    from services.foundation_example import FOUNDATION_MANDATE_NUMBER, upsert_foundation_example_case
    from services.portfolio_engine import generate_target_allocation

    previous = _previous_table()
    monkeypatch.setattr(bfs, "BFS_PERIOD_TABLE", previous)
    monkeypatch.setattr(horizon, "_BFS_TABLE", previous)
    if hash_field:
        # Vorher-Tafel mit eigener Version (der Hash-Beitrag liest sie hier).
        monkeypatch.setattr(horizon, "BFS_TABLE_VERSION", "BFS-Sterbetafel-vorher.v0")
    else:
        # Vorher-Code: kein Tafel-Feld im Snapshot-Hash.
        monkeypatch.setattr(pe, "mortality_table_snapshot_fields", lambda mandate: {})
    adv = User(
        id="advisor-1", username="advisor", password_hash="h", full_name="Advisor",
        role="advisor", is_active=1,
        created_at="2026-03-27T00:00:00.000Z", updated_at="2026-03-27T00:00:00.000Z",
    )
    s.add(adv)
    s.commit()
    upsert_foundation_example_case(s, adv)
    s.commit()
    mandate = s.query(Mandate).filter(Mandate.mandate_number == FOUNDATION_MANDATE_NUMBER).one()
    mandate.tax_jurisdiction = None
    mandate.tax_overrides_json = None
    mandate.tax_estimate_in_cashflow_enabled = 0
    mandate.life_expectancy_year = life_expectancy_year
    if cutoff_only:
        # Zielhorizont bis 2110 bestimmt die Serienlaenge; die Tafel wirkt nur
        # noch ueber den Solver-Cutoff der aktiven Mortalitaets-Simulation.
        from models.wealth import Goal

        mandate.use_mortality_simulation = 1
        mandate.client_birth_year = 1976
        mandate.client_sex = "M"
        goal = s.query(Goal).filter(Goal.mandate_id == mandate.id, Goal.goal_type == "Verm\u00f6gensziel").one()
        goal.target_date = "2110-12-31"
        goal.horizon_years = 84
    s.commit()
    generate_target_allocation(db=s, mandate=mandate, user_id=adv.id, preferences=None)
    s.commit()
    ta = s.query(TargetAllocation).filter(
        TargetAllocation.mandate_id == mandate.id,
        TargetAllocation.is_current == 1,
        TargetAllocation.deleted_at.is_(None),
    ).one()
    assert ta.input_snapshot_hash
    return mandate, ta


def test_table_change_marks_recommendation_stale(db_session, monkeypatch):
    """Vorher-Code (fruehere Tafel, kein Tafel-Feld) -> nach dem Update veraltet."""
    from services.allocation_input_staleness import allocation_inputs_stale

    mandate, ta = _generate_under_previous_state(db_session, monkeypatch, hash_field=False)
    assert allocation_inputs_stale(db_session, mandate, ta) is False  # Positivkontrolle
    monkeypatch.undo()
    assert allocation_inputs_stale(db_session, mandate, ta) is True


def test_future_table_change_is_caught_by_the_table_field(db_session, monkeypatch):
    """Mit Tafel-Feld: ein spaeterer Tafelwechsel (andere Version) macht die
    Empfehlung veraltet, auch wenn das Feld schon im Hash war."""
    from services.allocation_input_staleness import allocation_inputs_stale

    mandate, ta = _generate_under_previous_state(db_session, monkeypatch, hash_field=True)
    assert allocation_inputs_stale(db_session, mandate, ta) is False
    monkeypatch.undo()
    assert allocation_inputs_stale(db_session, mandate, ta) is True


def test_override_mandate_stays_current_after_table_change(db_session, monkeypatch):
    """Querschnitt: Berater-Vorgabe life_expectancy_year -> Horizont haengt nicht
    an der Tafel; der Tafelwechsel laesst die Empfehlung FRESH."""
    from services.allocation_input_staleness import allocation_inputs_stale

    mandate, ta = _generate_under_previous_state(
        db_session, monkeypatch, hash_field=False, life_expectancy_year=2075,
    )
    assert allocation_inputs_stale(db_session, mandate, ta) is False
    monkeypatch.undo()
    assert allocation_inputs_stale(db_session, mandate, ta) is False


def test_cutoff_only_change_needs_the_table_field(db_session, monkeypatch):
    """Ohne Tafel-Feld erkennt der Hash einen Tafelwechsel NICHT, wenn die
    Serienlaenge von einem Ziel bestimmt ist und die Tafel nur den Solver-
    Cutoff verschiebt (Luecke der Cashflow-Serie); mit Feld: veraltet."""
    from services.allocation_input_staleness import allocation_inputs_stale
    import services.portfolio_engine as pe

    mandate, ta = _generate_under_previous_state(
        db_session, monkeypatch, hash_field=False, cutoff_only=True,
    )
    assert allocation_inputs_stale(db_session, mandate, ta) is False
    monkeypatch.undo()
    monkeypatch.setattr(pe, "mortality_table_snapshot_fields", lambda mandate: {})
    assert allocation_inputs_stale(db_session, mandate, ta) is False  # Luecke ohne Feld
    monkeypatch.undo()
    assert allocation_inputs_stale(db_session, mandate, ta) is True
