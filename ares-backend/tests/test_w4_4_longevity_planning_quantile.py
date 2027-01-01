"""W4-4 (H-314): Langlebigkeit -- Planungsquantil als Firmeneinstellung.

Orakel (G3): eigene Rechnung mit ``fractions.Fraction`` auf den Datentabellen
``_Q_MALE``/``_Q_FEMALE`` (aus dem Quelltext von ``services/mortality/bfs.py``
per ``ast`` gelesen -- Daten, keine Produktfunktion). Die Spezifikation H-314
rechnete noch auf der frueheren Naeherungstafel (Mann 65: 20/27/30); auf der
verifizierten BFS-Tafel 2025 (#1163) gilt:

| Fall (Bezugsjahr 2026)          | Median | P80 | P90 | max. Einzelwerte |
|---------------------------------|--------|-----|-----|------------------|
| Mann 65 (1961)                  | 22     | 29  | 31  |                  |
| Frau 63 (1963)                  | 27     | 32  | 35  |                  |
| Paar, letzte ueberlebende Person| 29     | 33  | 36  | Median 27, P80 32|

Der Paarbefund: das Maximum der Einzelwerte plant 2 Jahre (Median) bzw. 1 Jahr
(P80) zu kurz; der P80-Plan liegt 4 Jahre nach dem Median.
"""
from __future__ import annotations

import ast
import datetime
import json
import re
import shutil
import subprocess
from fractions import Fraction
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

BACKEND = Path(__file__).resolve().parents[1]
REPO = BACKEND.parent
FRONTEND = REPO / "ares-desktop" / "frontend"


# ------------------------------------------------------------- Orakel (G3) ----

def _q_tables() -> dict[str, list[Fraction]]:
    tree = ast.parse((BACKEND / "services" / "mortality" / "bfs.py").read_text(encoding="utf-8"))
    out: dict[str, list[Fraction]] = {}
    for node in tree.body:
        if isinstance(node, ast.AnnAssign) and getattr(node.target, "id", "") in ("_Q_MALE", "_Q_FEMALE"):
            out[node.target.id[3]] = [Fraction(elt.value) for elt in node.value.elts]
    assert set(out) == {"M", "F"} and all(len(v) == 120 for v in out.values())
    return out


_Q = _q_tables()


def _survival(age: int, sex: str) -> list[Fraction]:
    s = [Fraction(1)]
    for k in range(119 - age + 1):
        q = _Q[sex][age + k] if age + k < 119 else Fraction(1)
        s.append(s[-1] * (1 - q))
    return s


def _last_survivor(curves):
    n = max(len(c) for c in curves)
    out = []
    for t in range(n):
        dead = Fraction(1)
        for c in curves:
            dead *= 1 - (c[t] if t < len(c) else 0)
        out.append(1 - dead)
    return out


def _quantile(s, p: Fraction) -> int:
    for t in range(1, len(s)):
        if s[t] <= 1 - p:
            return t
    return len(s)


def _oracle(persons, p: Fraction) -> int:
    curves = [_survival(a, x) for a, x in persons]
    return _quantile(curves[0] if len(curves) == 1 else _last_survivor(curves), p)


MEDIAN, P80, P90 = Fraction(1, 2), Fraction(4, 5), Fraction(9, 10)
REF = datetime.date(2026, 6, 30)

from tests.import_day_clock import fixed_import_clock  # noqa: E402

#: zb33 (Zeitbombe 01.01.2027): Der Engine-Fall (Fundament-Mandat, Paar 1976/1978)
#: rechnet im Bezugsjahr der Wanduhr; die Pins (Alter 50/48, Median 44, P80 48,
#: Planungsjahr 2074, «49 Kalenderjahre 2026–2074») sind die Orakelwerte des
#: Bezugsjahrs 2026. Fester Stichtag im Bezugsjahr statt Wanduhr; Werte unveraendert.
_fixed_clock = fixed_import_clock(datetime.date(2026, 12, 22))


def test_oracle_values_on_verified_bfs_2025_table():
    """Spezifikationskorrektur (gemeldet): Werte auf der BFS-Tafel 2025."""
    assert [_oracle([(65, "M")], p) for p in (MEDIAN, P80, P90)] == [22, 29, 31]
    assert [_oracle([(63, "F")], p) for p in (MEDIAN, P80)] == [27, 32]
    couple = [(65, "M"), (63, "F")]
    assert [_oracle(couple, p) for p in (MEDIAN, P80, P90)] == [29, 33, 36]
    assert max(_oracle([x], MEDIAN) for x in couple) == 27
    assert max(_oracle([x], P80) for x in couple) == 32


def _mandate(bps=None, *, sim=0, override=None, tenant=True):
    return NS(
        client_birth_year=1961, client_sex="M", jurisdiction="CH", life_expectancy_year=override,
        use_mortality_simulation=sim, client=None,
        tenant=NS(longevity_planning_quantile_bps=bps) if tenant else None,
    )


COUPLE = NS(date_of_birth="1961-03-01", salutation="Herr",
            partner_date_of_birth="1963-05-01", partner_salutation="Frau")


@pytest.fixture()
def clock():
    from services.valuation_clock import bound_valuation_date

    with bound_valuation_date(REF):
        yield


@pytest.mark.parametrize("bps", [5000, 8000, 9000])
def test_firm_quantile_sets_the_horizon_single_and_couple(clock, bps):
    """G1: am Basiskopf gibt es keine Firmeneinstellung -- 8000/9000 ergaben
    den Median (Einzel 22, Paar 29) statt 29/31 bzw. 33/36."""
    from services.mortality.horizon import expected_death_year_offset_from_mandate

    p = Fraction(bps, 10_000)
    m = _mandate(bps)
    assert expected_death_year_offset_from_mandate(m) == _oracle([(65, "M")], p)
    assert expected_death_year_offset_from_mandate(m, client=COUPLE) == _oracle([(65, "M"), (63, "F")], p)


def test_couple_p80_is_last_survivor_not_max_of_single_values(clock):
    """Mutation 2: Maximum der Einzelquantile (32) statt letzter Ueberlebender (33)."""
    from services.mortality.horizon import expected_death_year_offset_from_mandate

    assert expected_death_year_offset_from_mandate(_mandate(8000), client=COUPLE) == 33


def test_quantile_is_decoupled_from_mortality_simulation(clock):
    """Mutation 1: Quantil wieder an use_mortality_simulation koppeln -> rot.
    Simulation AUS + Firma 80 % -> 80-%-Wert; Simulation AN -> fest 80 %."""
    from services.mortality.horizon import expected_death_year_offset_from_mandate, planning_quantile_for

    off = _mandate(8000, sim=0)
    assert planning_quantile_for(off) == 0.8
    assert expected_death_year_offset_from_mandate(off, client=COUPLE) == 33
    assert expected_death_year_offset_from_mandate(_mandate(5000, sim=1), client=COUPLE) == 33


def test_default_is_the_previous_standard_bit_for_bit(clock):
    """Bestehende Laeufe bitgleich: ohne Firma bzw. mit 5000 genau der
    bisherige Median-Pfad; Pruefwert und Constraints ohne neuen Schluessel."""
    from services.mortality import horizon as h

    for m in (_mandate(5000), _mandate(None, tenant=False)):
        persons, _ = h._planning_persons(m, reference_year=2026, client=COUPLE)
        assert h.expected_death_year_offset_from_mandate(m, client=COUPLE) == h._median_household_offset(persons) == 29
        assert h.expected_death_year_offset_from_mandate(m) == h._bfs_death_age_offset(65, "M") == 22
        assert h.LONGEVITY_QUANTILE_KEY not in h.mortality_table_snapshot_fields(m)
        assert h.LONGEVITY_QUANTILE_KEY not in h.mortality_table_constraint_fields(m)
    assert h.mortality_table_snapshot_fields(_mandate(8000))[h.LONGEVITY_QUANTILE_KEY] == 8000
    assert h.LONGEVITY_QUANTILE_KEY not in h.mortality_table_snapshot_fields(_mandate(8000, sim=1))


def test_invalid_stored_quantile_is_an_error_not_a_silent_default(clock):
    from services.mortality.horizon import planning_quantile_bps_for

    with pytest.raises(ValueError):
        planning_quantile_bps_for(_mandate(7000))
    assert planning_quantile_bps_for(None) == 5000


def test_quantile_boundary_counts_as_reached():
    """Mutation 3: ``<=`` durch ``<`` in quantile_offset_from_survival. Die
    synthetische Kurve trifft die Schwelle 1 - p exakt (samt der Toleranz der
    Vergleichsstelle)."""
    from services.mortality.horizon import quantile_offset_from_survival

    edge = (1.0 - 0.8) + 1e-12
    assert quantile_offset_from_survival([1.0, 0.9, edge, 0.1], 0.8) == 2
    assert quantile_offset_from_survival([1.0, 0.9, 0.5 + 1e-12, 0.1], 0.5) == 2


def test_both_years_are_reported_with_basis(clock):
    from services.mortality.horizon import longevity_planning_summary, planning_horizon_basis

    s = longevity_planning_summary(_mandate(8000), client=COUPLE, reference_year=2026)
    assert (s["planning_year"], s["planning_quantile_bps"], s["comparison_year"], s["comparison_quantile_bps"]) == (
        2026 + 33, 8000, 2026 + 29, 5000)
    assert s["couple"] and s["planning_basis"] == "firm" and s["table_kind"] == "period" and s["table_verified"]
    s = longevity_planning_summary(_mandate(5000), client=COUPLE, reference_year=2026)
    assert (s["planning_year"], s["comparison_year"], s["comparison_quantile_bps"]) == (2055, 2059, 8000)
    s = longevity_planning_summary(_mandate(5000, sim=1), client=COUPLE, reference_year=2026)
    assert (s["planning_basis"], s["planning_year"], s["comparison_year"]) == ("mortality_simulation", 2059, 2055)
    s = longevity_planning_summary(_mandate(8000, override=2070), client=COUPLE, reference_year=2026)
    assert (s["planning_basis"], s["planning_year"], s["comparison_year"]) == ("override", 2070, 2059)
    basis = planning_horizon_basis(_mandate(8000), client=COUPLE, reference_year=2026)
    assert basis["year"] == 2059 and basis["comparison_year"] == 2055 and basis["planning_quantile_bps"] == 8000
    assert "80-%-Wert" in basis["label"] and "Zum Vergleich (Median): Ende 2055." in basis["text"]
    # Standard: Text des Datensatzes unveraendert (bitgleich), neue Felder daneben.
    default = planning_horizon_basis(_mandate(5000), client=COUPLE, reference_year=2026)
    assert default["text"].endswith("Längerer Planungshorizont (80-%-Quantil, letzter Überlebender): Ende 2059.")


def test_customer_lines(clock):
    from core.customer_terms import longevity_limit_lines, longevity_lines
    from services.mortality.horizon import longevity_planning_summary

    s = longevity_planning_summary(_mandate(8000), client=COUPLE, reference_year=2026)
    s["depletion"] = {"horizon_end_year": 2059, "items": [{"year": 2055, "pct": 7}, {"year": 2059, "pct": 12}]}
    assert longevity_lines(s) == [
        "Planungshorizont: bis Ende 2059 (80-%-Wert). Bei 19 von 100 Paaren Ihres Alters und Geschlechts "
        "erlebt nach der verwendeten Sterbetafel mindestens eine Person im Jahr 2059 noch ihren Geburtstag "
        "(98 bzw. 96 Jahre).",
        "Zum Vergleich (Median nach Sterbetafel): bis Ende 2055. Bei 46 von 100 Paaren Ihres Alters und "
        "Geschlechts erlebt nach der verwendeten Sterbetafel mindestens eine Person im Jahr 2055 noch ihren "
        "Geburtstag (94 bzw. 92 Jahre).",
        "Wahrscheinlichkeit, dass das Vermögen der Anlagestrategie aufgebraucht ist, bis Ende 2055: 7 %; "
        "bis Ende 2059: 12 %.",
    ]
    # H-325 N5 / C-H333-01: nach dem Ende der Simulation die gezaehlten Verlaeufe.
    s["depletion"] = {"horizon_end_year": 2057, "items": [
        {"year": 2055, "pct": 7}, {"year": 2059, "pct": None, "depleted_paths": 9, "paths": 100, "lower_bound_pct": 9}]}
    assert longevity_lines(s)[2:4] == [
        "Wahrscheinlichkeit, dass das Vermögen der Anlagestrategie aufgebraucht ist, bis Ende 2055: 7 %.",
        "Bis Ende 2057 ist das Vermögen der Anlagestrategie in 9 von 100 simulierten Verläufen aufgebraucht; "
        "die Jahre danach bis Ende 2059 sind nicht simuliert.",
    ]
    limits = " ".join(longevity_limit_lines(s))
    assert "Periodentafel" in limits and "Generationentafel ist nicht hinterlegt" in limits and "unabhängig" in limits


def test_unverified_table_is_a_hint_not_a_block(clock, monkeypatch):
    """G5-Fall «unverifizierte Tafel»: Hinweis in jedem Kanal, keine Sperre."""
    from core.customer_terms import LONGEVITY_TABLE_UNVERIFIED_TEXT, longevity_lines
    from services.mortality import horizon as h

    monkeypatch.setattr(h, "BFS_TABLE_VERIFIED", False)
    s = h.longevity_planning_summary(_mandate(8000), client=COUPLE, reference_year=2026)
    assert s["table_verified"] is False and s["reason_codes"] == ["LONGEVITY_TABLE_UNVERIFIED"] == [s["reason_code"]]
    assert s["planning_year"] == 2059  # gerechnet wie sonst
    assert longevity_lines(s)[-1] == LONGEVITY_TABLE_UNVERIFIED_TEXT
    basis = h.planning_horizon_basis(_mandate(8000), client=COUPLE, reference_year=2026)
    assert basis["text"].endswith(LONGEVITY_TABLE_UNVERIFIED_TEXT) and basis["reason_codes"] == ["LONGEVITY_TABLE_UNVERIFIED"]
    assert "LONGEVITY_TABLE_UNVERIFIED" not in LONGEVITY_TABLE_UNVERIFIED_TEXT  # Kundentext ohne Code


def test_simulation_with_longer_firm_standard_is_rejected_typed(clock):
    from services.mandate_model_inputs import MandateModelInputError, validate_mortality_model_inputs
    from services.mortality.horizon import LifeExpectancyUnavailableError, expected_death_year_offset_from_mandate

    m = _mandate(9000, sim=1)
    with pytest.raises(LifeExpectancyUnavailableError) as exc:
        expected_death_year_offset_from_mandate(m)
    assert exc.value.reason_code == "LONGEVITY_QUANTILE_CONFLICT"
    with pytest.raises(MandateModelInputError, match="90-%-Wert"):
        validate_mortality_model_inputs(m)
    validate_mortality_model_inputs(_mandate(8000, sim=1))  # vereinbar


def test_reason_codes_registered():
    from core.reason_codes import ReasonCode

    assert ReasonCode.LONGEVITY_TABLE_UNVERIFIED.value == "LONGEVITY_TABLE_UNVERIFIED"
    assert ReasonCode.LONGEVITY_QUANTILE_CONFLICT.value == "LONGEVITY_QUANTILE_CONFLICT"


# ---------------------------------------- Verzehr an zwei Jahren (Mutation 4) --

def test_cumulative_depletion_from_the_same_offsets():
    from services.portfolio_engine_mc_simulation import _depletion_cumulative_pct, _sequence_of_returns_depletion

    offsets = [None, 3, 5, None, 5, 1, None, None, 2, None, None, 4]
    series = _depletion_cumulative_pct(offsets, 7)
    n = len(offsets)
    oracle = [int(round(Fraction(sum(1 for o in offsets if o is not None and o <= c), n) * 100)) for c in range(7)]
    assert series == oracle
    assert series[-1] == _sequence_of_returns_depletion(offsets, 2026)[0]


def test_longevity_depletion_reads_the_run_series_only():
    from services.portfolio_engine_mc_simulation import with_longevity_depletion

    horizon = {"years": 5, "sentence": "x", "longevity": {
        "planning_year": 2030, "planning_quantile_bps": 8000, "planning_basis": "firm",
        "comparison_year": 2028, "comparison_quantile_bps": 5000, "couple": False,
        "table_period": "2025", "table_verified": True}}
    mc = {"seed": 42, "start_year": 2026, "target_depletion_cumulative_pct_by_column": [0, 1, 2, 3, 4, 5]}
    out = with_longevity_depletion(horizon, mc)["longevity"]["depletion"]
    # Spalte = Jahr - Start + 1: 2028 -> 3, 2030 -> 5 (= Ende der Simulation).
    assert out["items"] == [{"year": 2028, "pct": 3}, {"year": 2030, "pct": 5}]
    assert (out["seed"], out["horizon_end_year"]) == (42, 2030)
    horizon["longevity"]["planning_year"] = 2031
    # C-H333-01: ohne Zaehler (Altdaten) keine Schranke ...
    assert with_longevity_depletion(horizon, mc)["longevity"]["depletion"]["items"][1] == {"year": 2031, "pct": None}
    # ... mit Zaehlern die gezaehlten Pfade am Ende und floor(100 k / N).
    mc["target_depletion_cumulative_paths_by_column"] = {"paths": 200, "depleted": [0, 2, 4, 6, 8, 9]}
    assert with_longevity_depletion(horizon, mc)["longevity"]["depletion"]["items"][1] == {
        "year": 2031, "pct": None, "depleted_paths": 9, "paths": 200, "lower_bound_pct": 4}
    assert "longevity" not in with_longevity_depletion({"years": 5}, mc)


# ------------------------------------- Veraltung bei Wechsel des Standards ----

def _foundation(tmp_path):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import configure_mappers, sessionmaker

    from database import Base
    from models import allocation, clients, mandates, profiling, review, snapshots, users, wealth  # noqa: F401
    from models.mandates import Mandate
    from models.tenant import Tenant
    from models.users import User
    from services.foundation_example import FOUNDATION_MANDATE_NUMBER, upsert_foundation_example_case

    configure_mappers()
    engine = create_engine(f"sqlite:///{tmp_path / 'w44.db'}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    s = sessionmaker(autocommit=False, autoflush=False, expire_on_commit=False, bind=engine)()
    now = "2026-03-27T00:00:00.000Z"
    s.add(Tenant(id="main", display_name="Firma", slug="firma", created_at=now, updated_at=now))
    adv = User(id="advisor-1", username="advisor", password_hash="h", full_name="Advisor", role="advisor",
               is_active=1, tenant_id="main", created_at=now, updated_at=now)
    s.add(adv)
    s.commit()
    upsert_foundation_example_case(s, adv)
    s.commit()
    mandate = s.query(Mandate).filter(Mandate.mandate_number == FOUNDATION_MANDATE_NUMBER).one()
    mandate.tax_jurisdiction = None
    mandate.tax_overrides_json = None
    mandate.tax_estimate_in_cashflow_enabled = 0
    s.commit()
    return engine, s, adv, mandate


def test_firm_setting_change_marks_recommendation_stale_with_typed_reason(tmp_path):
    """G5-Fall «Firmeneinstellung gewechselt»: typisierter Grund (Muster
    Tafel-/Personengrund #1163/#1169); Querschnitt: Firmenname bleibt frisch.
    Positivkontrolle: Standard 5000 -> frisch, Constraints ohne neuen Schluessel."""
    from models.allocation import TargetAllocation
    from services.allocation_input_staleness import allocation_inputs_stale_cause
    from services.mortality.horizon import LONGEVITY_QUANTILE_KEY, expected_death_year_offset_from_mandate
    from services.portfolio_engine import generate_target_allocation

    engine, s, adv, mandate = _foundation(tmp_path)
    try:
        assert mandate.tenant.longevity_planning_quantile_bps == 5000
        # Orakel Paar 1976 (M) / 1978 (F), Bezugsjahr 2026: Median 44, P80 48.
        persons = [(50, "M"), (48, "F")]
        assert expected_death_year_offset_from_mandate(mandate, client=mandate.client) == _oracle(persons, MEDIAN) == 44
        generate_target_allocation(db=s, mandate=mandate, user_id=adv.id, preferences=None)
        s.commit()
        ta = s.query(TargetAllocation).filter(
            TargetAllocation.mandate_id == mandate.id, TargetAllocation.is_current == 1).one()
        assert LONGEVITY_QUANTILE_KEY not in json.loads(ta.effective_constraints_json)
        assert allocation_inputs_stale_cause(s, mandate, ta) is None

        mandate.tenant.display_name = "Firma neu"
        s.commit()
        assert allocation_inputs_stale_cause(s, mandate, ta) is None

        mandate.tenant.longevity_planning_quantile_bps = 8000
        s.commit()
        assert expected_death_year_offset_from_mandate(mandate, client=mandate.client) == _oracle(persons, P80) == 48
        cause = allocation_inputs_stale_cause(s, mandate, ta)
        # [INT] 4a: #1167 gibt die Ursache ueber freshness_cause mit Waehrungsliste aus.
        assert cause == {"kind": "longevity_quantile", "text": (
            "Planungsstandard der Lebensdauer geändert (Median → 80-%-Wert) – Planungshorizont neu berechnen"),
            "currencies": []}

        mandate.tenant.longevity_planning_quantile_bps = 5000
        s.commit()
        assert allocation_inputs_stale_cause(s, mandate, ta) is None

        # Neu gerechnet mit 8000: Schluessel gebunden, Verzehr an beiden Jahren
        # aus derselben Simulation (ein Lauf, gleicher Seed).
        mandate.tenant.longevity_planning_quantile_bps = 8000
        s.commit()
        import services.portfolio_engine_mc_simulation as mcs

        calls = []
        original = mcs._run_allocation_monte_carlo

        def counting(**kwargs):
            calls.append(1)
            return original(**kwargs)

        mcs._MC_MEMO.clear()
        mcs._run_allocation_monte_carlo = counting
        try:
            result = generate_target_allocation(db=s, mandate=mandate, user_id=adv.id, preferences=None)
        finally:
            mcs._run_allocation_monte_carlo = original
        s.commit()
        assert len(calls) == 1
        ta2 = s.query(TargetAllocation).filter(
            TargetAllocation.mandate_id == mandate.id, TargetAllocation.is_current == 1).one()
        assert json.loads(ta2.effective_constraints_json)[LONGEVITY_QUANTILE_KEY] == 8000
        assert allocation_inputs_stale_cause(s, mandate, ta2) is None
        longevity = result["projection_horizon"]["longevity"]
        mc = result["monte_carlo"]
        assert (longevity["planning_year"], longevity["comparison_year"]) == (2074, 2070)
        assert longevity["depletion"]["seed"] == mc["seed"]
        series = mc["target_depletion_cumulative_pct_by_column"]
        assert series[-1] == mc["target_depletion_probability_pct"]
        items = {i["year"]: i["pct"] for i in longevity["depletion"]["items"]}
        assert items == {2070: series[2070 - mc["start_year"] + 1], 2074: series[2074 - mc["start_year"] + 1]}
        assert items[2074] == mc["target_depletion_probability_pct"]  # Planungsjahr = Horizontende
        assert result["projection_horizon"]["sentence"].startswith("Prognosehorizont bis Ende 2074 (49 Kalenderjahre 2026–2074)")
        assert longevity["lines"][0].startswith("Planungshorizont: bis Ende 2074 (80-%-Wert).")
    finally:
        s.close()
        engine.dispose()


# -------------------------------------------------------- Firmen-API ---------

@pytest.fixture()
def api(tmp_path):
    from fastapi.testclient import TestClient
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from database import Base, get_db
    from main import app
    from models.tenant import Tenant
    from models.users import User
    from services.auth import get_current_user

    engine = create_engine(f"sqlite:///{tmp_path / 'w44api.db'}", connect_args={"check_same_thread": False})
    factory = sessionmaker(autocommit=False, autoflush=False, expire_on_commit=False, bind=engine)
    Base.metadata.create_all(bind=engine)
    now = "2026-03-27T00:00:00.000Z"
    with factory() as s:
        s.add(Tenant(id="main", display_name="Firma", slug="firma", created_at=now, updated_at=now))
        s.commit()
    user = User(id="adm-w44", username="adm-w44", password_hash="h", full_name="Admin", role="admin",
                is_active=1, tenant_id="main", created_at=now, updated_at=now)

    def override_db():
        with factory() as s:
            yield s

    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_current_user] = lambda: user
    with TestClient(app) as client:
        yield client, factory
    app.dependency_overrides.clear()
    engine.dispose()


def test_firm_setting_api_default_validation_and_audit(api):
    from models.review import AuditLog

    client, factory = api
    assert client.get("/tenants/me").json()["longevity_planning_quantile_bps"] == 5000
    for bad in (7000, 0, 10000, "8000x"):
        assert client.put("/tenants/me", json={"longevity_planning_quantile_bps": bad}).status_code == 422, bad
    resp = client.put("/tenants/me", json={"longevity_planning_quantile_bps": 8000})
    assert resp.status_code == 200, resp.text
    assert resp.json()["longevity_planning_quantile_bps"] == 8000
    # Andere Aenderung laesst den Standard stehen (kein stilles Zuruecksetzen).
    assert client.put("/tenants/me", json={"display_name": "Firma AG"}).json()["longevity_planning_quantile_bps"] == 8000
    with factory() as s:
        entry = s.query(AuditLog).filter(AuditLog.field_name == "tenant.longevity_planning_quantile_bps").one()
        assert (entry.old_value, entry.new_value) == ("5000", "8000")


def test_migration_default_matches_model_and_runtime_patch():
    import database
    from models.tenant import Tenant

    source = Path(database.__file__).read_text(encoding="utf-8")
    assert "('longevity_planning_quantile_bps', 'INTEGER', 5000)" in source
    column = Tenant.__table__.columns["longevity_planning_quantile_bps"]
    assert column.nullable is False and str(column.server_default.arg) == "5000"
    migration = (BACKEND / "alembic" / "versions" / "b7d4e2a9c615_tenant_longevity_planning_quantile.py").read_text(encoding="utf-8")
    assert 'server_default="5000"' in migration and 'down_revision: Union[str, Sequence[str], None] = "a9e4c2f7b316"' in migration


# ------------------------------------------- Kanaele (G4) und Waechter -------

_SECOND_FORMULA = re.compile(
    r"target_depletion_cumulative_pct_by_column|(?<![a-z_])planning_quantile_bps|comparison_quantile_bps|"
    r"last_survivor|survival_curve|quantile_offset"
)


def _channel_files():
    roots = [FRONTEND, BACKEND / "services" / "pdf"]
    for root in roots:
        for path in root.rglob("*"):
            if path.suffix not in (".js", ".ts", ".tsx", ".py") or "node_modules" in path.parts:
                continue
            if "generated" in path.parts or path.name.endswith(".test.ts") or path.name.endswith(".test.tsx"):
                continue
            yield path


def test_no_second_longevity_formula_in_frontend_or_pdf():
    hits = [str(p) for p in _channel_files() if _SECOND_FORMULA.search(p.read_text(encoding="utf-8", errors="ignore"))]
    assert hits == []


def test_channels_print_the_server_lines():
    pdf = (BACKEND / "services" / "pdf" / "documents" / "advisory_report.py").read_text(encoding="utf-8")
    assert 'out.extend(_longevity_flowables(longevity, styles, lines=merged))' in pdf
    assert 'longevity = mc.get("longevity") if isinstance(mc.get("longevity"), dict) else None' in pdf
    report = (BACKEND / "services" / "advisory_report.py").read_text(encoding="utf-8")
    assert 'result["longevity"] = (payload.get("projection_horizon") or {}).get("longevity")' in report
    goals = (FRONTEND / "reporting" / "src" / "pages" / "Goals.tsx").read_text(encoding="utf-8")
    assert "mc?.longevity?.lines" in goals and "mc.horizon_note" in goals
    app = (FRONTEND / "goal-analysis-integrity.js").read_text(encoding="utf-8")
    assert "longevity.lines" in app
    admin = (FRONTEND / "admin-house-policy.js").read_text(encoding="utf-8")
    assert "API.put('/tenants/me', {longevity_planning_quantile_bps: value})" in admin
    assert "if (secId === 'sec-policy') loadLongevity();" in admin


def _node_run(script: str) -> dict:
    node = shutil.which("node")
    if not node:
        pytest.skip("node nicht verfuegbar")
    from tests.monolith_source import read_frontend_sources

    bundle = read_frontend_sources()
    funcs = []
    for name in ("simulationPayload", "renderSimulationHorizonInfo", "renderLongevityPlanningLines"):
        match = re.search(r"\nfunction " + name + r"\(", bundle)
        assert match, name
        start = match.start() + 1
        i, depth = bundle.index("{", start) + 1, 1
        while depth:
            depth += {"{": 1, "}": -1}.get(bundle[i], 0)
            i += 1
        funcs.append(bundle[start:i])
    harness = r"""
var __all=[];
function mk(id){var e={id:id,textContent:'',title:'',style:{},children:[],parentNode:null,
  appendChild:function(c){this.children.push(c);c.parentNode=this;},
  insertBefore:function(c){this.children.push(c);c.parentNode=this;}};__all.push(e);return e;}
var parent=mk('parent'), info=mk('aa-sim-horizon-info'); parent.appendChild(info);
var document={getElementById:function(id){for(var i=0;i<__all.length;i++){if(__all[i].id===id)return __all[i];}return null;},
  createElement:function(){return mk('');}};
"""
    out = subprocess.run([node, "-e", harness + "\n".join(funcs) + "\nconsole.log(JSON.stringify((function(){" + script + "})()));"],
                         capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout.strip().splitlines()[-1])


def test_app_label_is_the_report_sentence_and_shows_both_years():
    """Integrationsbefund 3 und Kanalparitaet: App-Satz = PDF-Satz (Server),
    darunter die Zeilen der Lebensdauer unveraendert."""
    sentence = "Prognosehorizont bis Ende 2074 (49 Kalenderjahre 2026–2074), hergeleitet aus der Lebenserwartung."
    lines = ["Planungshorizont: bis Ende 2074 (80-%-Wert). x", "Zum Vergleich (Median nach Sterbetafel): bis Ende 2070. y"]
    out = _node_run(
        "renderSimulationHorizonInfo({projection_horizon:{years:49,sentence:" + json.dumps(sentence)
        + ",longevity:{lines:" + json.dumps(lines) + "}}});"
        "var box=document.getElementById('aa-longevity-info');"
        "return {text:document.getElementById('aa-sim-horizon-info').textContent,"
        "lines:box?box.children.map(function(c){return c.textContent;}):null};"
    )
    assert out == {"text": sentence, "lines": lines}


# ------------------------------------------ Integrationsbefunde 1 und 2 ------

def test_fan_axis_ends_with_the_horizon_sentence_year():
    """Befund 2: Spalte c = Stand Ende Jahr start + c - 1; die letzte Marke ist
    das Endjahr des Satzes (45 Kalenderjahre 2026-2070 -> 2070, nicht 2071)."""
    from core.depletion_display import fan_axis_year_labels
    from reportlab.graphics.shapes import String

    from services.pdf.components.mc_paths_chart import build_mc_paths_drawing

    time_axis = [str(2026 + c) for c in range(46)]
    labels = fan_axis_year_labels(time_axis)
    assert labels[0] == "2026" and labels[1] == "2026" and labels[-1] == "2070"
    assert labels == ["2026"] + [str(2026 + c - 1) for c in range(1, 46)]
    series = [100_000_00 + 1000 * c for c in range(46)]
    paths = {"time_axis": time_axis, "axis_year_labels": labels, **{k: series for k in ("p5", "p10", "p25", "p50", "p75", "p90")}}
    drawing = build_mc_paths_drawing(paths, [])
    texts = [item.text for item in drawing.contents if isinstance(item, String)]
    assert "2070" in texts and "2071" not in texts


def test_goal_table_repeats_its_header_on_a_page_break():
    """Befund 1: nie eine Zielzeile ohne Tabellenkopf (Kopf wiederholt)."""
    from services.pdf.documents.advisory_report import _goals_table, make_advisory_styles

    goal = {"goal_id": "g", "label": "Mindestrendite Beratungsvermögen", "goal_type": "Renditeziel",
            "hardness": "opportunistisch", "target_date": "2035-12-31", "target_return_bps": 450}
    table = _goals_table([goal], make_advisory_styles())
    assert table.repeatRows == 1


def test_strategy_pdf_prints_the_same_lines():
    """G4: Anlagestrategie-PDF druckt die Serverzeilen wortgleich (Quelle
    projection_horizon.longevity des Laufs, routers/pdf_reports.py)."""
    from services.pdf.documents.anlagestrategie import _longevity_section
    from services.pdf.styles import make_paragraph_styles

    lines = ["Planungshorizont: bis Ende 2074 (80-%-Wert). A", "Zum Vergleich (Median nach Sterbetafel): bis Ende 2070. B"]
    block = _longevity_section({"lines": lines, "limit_lines": ["Periodentafel."]}, make_paragraph_styles())
    texts = [p.getPlainText() for p in block[0]._content if hasattr(p, "getPlainText")]
    assert texts[1:3] == lines and texts[3] == "Grenzen der Lebensdauer-Annahme: Periodentafel."
    assert _longevity_section(None, make_paragraph_styles()) == []
    router = (BACKEND / "routers" / "pdf_reports.py").read_text(encoding="utf-8")
    assert 'longevity=((engine_payload or {}).get("projection_horizon") or {}).get("longevity"),  # W4-4' in router


def test_strategy_goal_table_never_leaves_its_header_alone():
    """Befund 1 auch in der Anlagestrategie (Bildpruefung W4-4: Kopf am
    Seitenende, Zeilen auf der Folgeseite ohne Kopf)."""
    from services.pdf.components.goal_achievability import make_goal_achievability_table

    table = make_goal_achievability_table([{
        "goal_id": "g", "label": "Mindestrendite Beratungsvermögen", "goal_type": "return_target",
        "hardness": "opportunistisch", "probability": 0.61, "status": "erreichbar"}])
    assert table.repeatRows == 1
