"""A1210-01..10 (Pruefer H-380 zu #1210): Freigabe der Stress-Modellreihe.

Befund -> Fix (Kurzfassung; Einzelheiten im PR-Kommentar):

* 01 Entscheiddatum: nicht nach heute (Zuercher Kalendertag), nicht vor dem
  Abruf der Modelldaten und nicht vor dem Referenzpaket; ein ungueltiger
  Datensatz sperrt das ganze Verzeichnis.
* 02 Vier Augen ueber Benutzer-IDs (Rolle aus der DB), DB-CHECK und Trigger,
  Pruefwert HMAC mit dem Installationsschluessel.
* 03 acht Punkte strukturiert; Ares rechnet mit genau diesen Werten, Abweichung
  vom Paket oder Pruefzeitraum ohne Daten -> keine Freigabe.
* 04 doppelte JSON-Schluessel -> Fehler.
* 05 gespeicherte Solver-Stresswerte: Gate und Widerruf beim Lesen.
* 06/07 Kundentexte je Phase; nicht berechnete Szenarien als Tabellenzeilen
  (App = PDF), Hinweis zur Strategieberechnung.
* 09 Hinweise im Stressblock >= 9 pt.  * 10 Rundung der Referenz +-5 bp.
  (08: tests/test_h306_bt_rest.py)

Datum eingefroren (2027-01-02, Zuerich). Eigene SQLite-Datei je Test, echte
Datensaetze; keine Pruefung ist gepatcht. Das ausgelieferte Paket hat fuer den
Pruefzeitraum 2025 kein Modellfenster; Tests mit bestandener Pruefung nutzen
ein Testpaket (tests/stress_fx_helpers.install_validation_package).
"""
from __future__ import annotations

import json
from datetime import date, datetime, timezone
from pathlib import Path

import pytest
from sqlalchemy import text

from tests.stress_fx_helpers import (
    IDENTITY_FX,
    VALIDATION_WINDOW,
    install_stress_model_release,
    install_validation_package,
    make_operator,
    record_stress_model_release,
    release_db,
    release_terms,
)

BACKEND = Path(__file__).resolve().parents[1]
W = {"equities": 4000, "bonds": 3000, "real_estate": 1000, "alternatives": 1000, "liquidity": 1000}


@pytest.fixture(autouse=True)
def _frozen_date(time_machine):
    time_machine.move_to(datetime(2027, 1, 2, 9, 0, tzinfo=timezone.utc), tick=False)


@pytest.fixture
def db(tmp_path):
    engine, factory = release_db(tmp_path)
    session = factory()
    yield session
    session.close()
    engine.dispose()


@pytest.fixture
def model(monkeypatch, tmp_path):
    return install_validation_package(monkeypatch, tmp_path)


def _status(db):
    from services.stress_model_release import stress_model_release_status
    return stress_model_release_status(db)


def _propose(db, model, user=None, **kw):
    from services.stress_model_release import propose_stress_model_release
    args = {"committee": "Anlagekomitee (Test)", "decided_on": "2027-01-02",
            "decision_reference": "ic-protokoll:IC-2027-001", "terms": release_terms(model)}
    args.update(kw)
    row = propose_stress_model_release(db, user or make_operator(db, "a@example.ch"), **args)
    db.commit()
    return row


def _domain_error(fn, *args, **kw):
    from core.reason_codes import DomainError
    with pytest.raises(DomainError) as exc:
        fn(*args, **kw)
    return exc.value


# ---------------------------------------------------------------------------
# A1210-01: Entscheiddatum
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("day, ok", [
    ("2027-01-02", True),    # heute (Zuerich)
    ("2027-01-03", False),   # morgen
    ("2026-12-30", True),    # Abruf der Modelldaten
    ("2026-12-29", False),   # Tag vor dem Abruf (= Stand Referenzpaket)
    ("2027-1-2", False), ("2027-02-30", False), ("02.01.2027", False),
])
def test_decided_on_bounds(day, ok):
    from services.market_data.stress_bond_model import (
        STRESS_BOND_MODEL, StressModelReleaseInvalid, check_decided_on,
    )
    data = STRESS_BOND_MODEL["package_data"]
    assert data["source"]["retrieved"] == "2026-12-30"
    if ok:
        assert check_decided_on(day, data) == date.fromisoformat(day)
    else:
        with pytest.raises(StressModelReleaseInvalid):
            check_decided_on(day, data)


def test_reference_package_day_is_a_lower_bound(monkeypatch):
    from services.market_data import stress_bond_model as sbm
    data = sbm.STRESS_BOND_MODEL["package_data"]
    monkeypatch.setattr(sbm, "REFERENCE_PACKAGE_DAY", date(2027, 1, 1))
    with pytest.raises(sbm.StressModelReleaseInvalid, match="Referenzpakets"):
        sbm.check_decided_on("2026-12-31", data)
    assert sbm.check_decided_on("2027-01-01", data) == date(2027, 1, 1)


def test_today_is_the_zurich_calendar_day(time_machine):
    from services.market_data import stress_bond_model as sbm
    time_machine.move_to(datetime(2027, 1, 1, 23, 30, tzinfo=timezone.utc), tick=False)  # Zuerich 00:30
    assert sbm.zurich_today() == date(2027, 1, 2)
    assert sbm.check_decided_on("2027-01-02", sbm.STRESS_BOND_MODEL["package_data"]) == date(2027, 1, 2)


def test_future_date_is_rejected_on_proposal(db, model):
    from services.stress_model_release import propose_stress_model_release
    err = _domain_error(propose_stress_model_release, db, make_operator(db, "a@example.ch"),
                        committee="IC", decided_on="2027-01-03", decision_reference="ic-protokoll:X",
                        terms=release_terms(model))
    assert "Zukunft" in str(err)


def test_one_row_with_a_future_date_closes_the_whole_ledger(db, model):
    rejected, _a, _b = record_stress_model_release(db, model, approve=False)
    record_stress_model_release(db, model)
    assert _status(db)["released"] is True
    # ein anderer (abgelehnter) Datensatz erhaelt am Dienst vorbei ein Datum in der Zukunft
    db.execute(text("DROP TRIGGER IF EXISTS trg_stress_model_release_decisions_update"))
    db.execute(text("UPDATE stress_model_release_decisions SET decided_on='2027-02-01' WHERE id=:i"),
               {"i": rejected.id})
    db.commit()
    db.expire_all()
    got = _status(db)
    assert got["released"] is False and got["status"] == "ledger_invalid" and "Zukunft" in got["reason"]


def test_date_check_runs_again_on_every_read(db, model, time_machine):
    record_stress_model_release(db, model, decided_on="2027-01-02")
    assert _status(db)["released"] is True
    time_machine.move_to(datetime(2027, 1, 1, 12, 0, tzinfo=timezone.utc), tick=False)  # Uhr zurueckgestellt
    got = _status(db)
    assert got["released"] is False and got["status"] == "ledger_invalid"


# ---------------------------------------------------------------------------
# A1210-02: Vier Augen ueber Benutzer-IDs, DB-Regeln, HMAC
# ---------------------------------------------------------------------------

def test_release_binds_two_user_ids_with_roles_from_the_db(db, model):
    row, author, approver = record_stress_model_release(db, model)
    got = _status(db)
    assert got["released"] is True and got["status"] == "released"
    rel = got["release"]
    assert (rel["created_by"], rel["decided_by"]) == (author.id, approver.id)
    assert rel["created_by_role"] == rel["decided_by_role"] == "admin"
    assert len(row.seal_sha256) == 64 and row.seal_key_id


def test_same_user_cannot_approve(db, model):
    from services.stress_model_release import decide_stress_model_release
    author = make_operator(db, "a@example.ch")
    row = _propose(db, model, user=author)
    err = _domain_error(decide_stress_model_release, db, author, row.id, approve=True)
    assert err.http_status == 409 and "derselben Person" in str(err)


def test_second_account_with_the_same_email_cannot_approve(db, model):
    from services.stress_model_release import decide_stress_model_release
    author = make_operator(db, "anna.muster@example.ch")
    second = make_operator(db, "Anna.Muster+freigabe@Example.CH")  # Zweitkonto, Alias
    row = _propose(db, model, user=author)
    _domain_error(decide_stress_model_release, db, second, row.id, approve=True)


@pytest.mark.parametrize("role", ["advisor", "compliance", "portfolio_management"])
def test_only_installation_operators_may_propose(db, model, role):
    err = _domain_error(_propose, db, model, user=make_operator(db, f"{role}@example.ch", role=role))
    assert err.http_status == 403


def test_role_is_read_from_the_db_not_from_the_caller(db, model):
    """Der Aufrufer behauptet «admin», die DB-Zeile sagt «advisor»."""
    from types import SimpleNamespace
    user = make_operator(db, "x@example.ch", role="advisor")
    err = _domain_error(_propose, db, model, user=SimpleNamespace(id=user.id, role="admin"))
    assert err.http_status == 403


def test_db_check_forbids_self_approval_even_past_the_service(db, model):
    from sqlalchemy.exc import DatabaseError
    row = _propose(db, model)
    db.execute(text("DROP TRIGGER IF EXISTS trg_stress_model_release_decisions_update"))
    with pytest.raises(DatabaseError):
        db.execute(text("UPDATE stress_model_release_decisions SET status='released', decided_by=created_by "
                        "WHERE id=:i"), {"i": row.id})
        db.flush()
    db.rollback()


@pytest.mark.parametrize("sql", [
    "UPDATE stress_model_release_decisions SET committee='anders'",
    "UPDATE stress_model_release_decisions SET status='pending_approval'",
    "UPDATE stress_model_release_decisions SET decided_by=NULL",
    "DELETE FROM stress_model_release_decisions",
])
def test_triggers_keep_a_decision_immutable(db, model, sql):
    from sqlalchemy.exc import DatabaseError
    record_stress_model_release(db, model)
    with pytest.raises(DatabaseError):
        db.execute(text(sql))
        db.flush()
    db.rollback()


def test_insert_only_as_pending(db, model):
    from sqlalchemy.exc import DatabaseError
    row = _propose(db, model)
    cols = "id, package, model_version, model_sha256, terms_json, terms_sha256, committee, decided_on, " \
           "decision_reference, status, created_by, created_by_role, created_at"
    with pytest.raises(DatabaseError):
        db.execute(text(f"INSERT INTO stress_model_release_decisions ({cols}) SELECT 'x2', package, model_version, "
                        f"model_sha256, terms_json, terms_sha256, committee, decided_on, decision_reference, "
                        f"'released', created_by, created_by_role, created_at FROM stress_model_release_decisions "
                        f"WHERE id=:i"), {"i": row.id})
        db.flush()
    db.rollback()


def test_a_changed_row_fails_the_hmac(db, model):
    """Eigentuemer umgeht die Trigger und aendert das Gremium: Pruefwert passt nicht."""
    record_stress_model_release(db, model)
    db.execute(text("DROP TRIGGER IF EXISTS trg_stress_model_release_decisions_update"))
    db.execute(text("UPDATE stress_model_release_decisions SET committee='Anderes Gremium'"))
    db.commit()
    db.expire_all()
    got = _status(db)
    assert got["released"] is False and got["status"] == "ledger_invalid" and "Siegel" in got["reason"]


def test_another_installation_key_does_not_release(db, model, monkeypatch):
    from cryptography.fernet import Fernet

    from services import tenant_crypto
    record_stress_model_release(db, model)
    monkeypatch.setattr(tenant_crypto.settings, "tenant_master_kek", Fernet.generate_key().decode("ascii"))
    got = _status(db)
    assert got["released"] is False and got["status"] == "ledger_invalid" and "Schlüssel" in got["reason"]


def test_without_an_installation_key_nothing_is_released(db, model, monkeypatch):
    from services import tenant_crypto
    record_stress_model_release(db, model)
    monkeypatch.setattr(tenant_crypto.settings, "tenant_master_kek", "")
    got = _status(db)
    assert got["released"] is False and got["status"] == "key_unavailable"


def test_rejection_and_revocation(db, model):
    from models.users import User
    from services.stress_model_release import decide_stress_model_release, revoke_stress_model_release
    row, _a, approver = record_stress_model_release(db, model, approve=False)
    assert row.status == "rejected" and _status(db)["status"] == "not_released"
    row2, _a2, approver2 = record_stress_model_release(db, model)
    assert _status(db)["released"] is True
    revoke_stress_model_release(db, db.get(User, approver2.id), row2.id, reason="Neue Daten")
    db.commit()
    assert _status(db)["status"] == "revoked"
    err = _domain_error(decide_stress_model_release, db, approver, row2.id, approve=True)
    assert err.http_status == 409


# ---------------------------------------------------------------------------
# A1210-03: strukturierte Punkte, genau diese Werte
# ---------------------------------------------------------------------------

def _mutate(path, value):
    def change(terms):
        node = terms
        for key in path[:-1]:
            node = node[key]
        if value is KeyError:
            del node[path[-1]]
        else:
            node[path[-1]] = value
    return change


@pytest.mark.parametrize("path, value", [
    (("tolerance", "year_limit_bps"), 201),
    (("tolerance", "mae_limit_bps"), 51),
    (("tolerance", "mae_limit_bps"), True),
    (("tolerance", "mae_limit_bps"), 50.0),
    (("validation_period", "years"), [2024]),          # ueberschneidet die Kalibrierung
    (("validation_period", "years"), [2025, 2027]),    # Luecke
    (("validation_period", "years"), []),
    (("calibration_years",), list(range(2015, 2025))),
    (("universe", "categories"), ["A", "AA", "AAA", "E", "GK", "IKH", "K"]),
    (("stress_windows",), [["2007-12-31", "2008-12-31"]]),
    (("comparison_frequency",), "month"),
    (("coverage_rule", "max_staleness_days"), 11),
    (("abort_criteria", "missing_data"), KeyError),
    (("model", "sha256"), "0" * 64),
    (("extra",), "x"),
])
def test_terms_must_equal_the_package(db, model, path, value):
    terms = release_terms(model)
    _mutate(path, value)(terms)
    err = _domain_error(_propose, db, model, terms=terms)
    assert err.http_status in (400, 422)


def test_terms_of_the_package_are_accepted_and_stored_canonically(db, model):
    from services.stress_model_release import canonical_terms
    terms = release_terms(model)
    row = _propose(db, model, terms=dict(reversed(list(terms.items()))))
    assert row.terms_json == canonical_terms(terms)
    assert json.loads(row.terms_json)["tolerance"] == {"year_limit_bps": 200, "mae_limit_bps": 50}


def test_shipped_package_cannot_be_released_validation_period_without_data(db):
    """Ehrlich fail-closed: fuer 2025 fehlt das Modellfenster -> keine Freigabe.
    H-389 (A1210b-04): schon der Antrag sperrt mit Grund, die Administration
    zeigt «nicht freigebbar» ohne Datensatz."""
    from services.market_data.stress_bond_model import STRESS_BOND_MODEL
    from services.stress_model_release import stress_model_admin_view
    assert VALIDATION_WINDOW not in STRESS_BOND_MODEL["windows"]
    view = stress_model_admin_view(db)
    assert view["label"] == "nicht freigebbar" and view["releasable"] is False
    assert view["not_releasable_reason"].startswith("Prüfzeitraum ohne Daten")
    err = _domain_error(_propose, db, STRESS_BOND_MODEL, terms=release_terms(STRESS_BOND_MODEL))
    assert err.http_status == 422 and "nicht freigebbar: Prüfzeitraum ohne Daten" in str(err)
    assert db.execute(text("SELECT count(*) FROM stress_model_release_decisions")).scalar() == 0
    got = _status(db)
    assert got["released"] is False and got["status"] == "not_released"
    from services.backtest_stress import reference_stress_catalog
    assert reference_stress_catalog("CHF", W, release=got)["scenarios"]["covid_2020"] is None


def test_validation_uses_exactly_the_released_tolerance(db, monkeypatch, tmp_path):
    """Pruefjahr 2025 mit -2.60 % Modell gegen -0.10 % Index: 250 bp > 200 bp -> keine Freigabe."""
    import tests.stress_fx_helpers as h
    monkeypatch.setattr(h, "VALIDATION_YIELD", "-2.6")
    model = install_validation_package(monkeypatch, tmp_path)
    assert abs(model["windows"][VALIDATION_WINDOW] - (-10)) > 200
    err = _domain_error(_propose, db, model)
    assert err.http_status == 422 and "Toleranz" in str(err)


def test_validation_passes_within_tolerance_and_reports_the_table(db, model):
    record_stress_model_release(db, model)
    got = _status(db)
    assert got["released"] is True and got["validation"]["years"] == [2025]
    assert model["windows"][VALIDATION_WINDOW] == -10


# ---------------------------------------------------------------------------
# A1210-04: doppelte JSON-Schluessel
# ---------------------------------------------------------------------------

def test_duplicate_keys_are_rejected_everywhere(tmp_path):
    from services.market_data import stress_bond_model as sbm
    with pytest.raises(ValueError):
        sbm.strict_json_loads('{"a": 1, "a": 2}')
    with pytest.raises(ValueError):
        sbm.strict_json_loads('{"x": {"b": 1, "b": 1}}')
    proposal = tmp_path / "p.json"
    proposal.write_text('{"schema_version": 2, "schema_version": 2, "ledger": "stress-model-release-proposal"}',
                        encoding="utf-8")
    with pytest.raises(sbm.StressModelReleaseInvalid):
        sbm.load_release_proposal(proposal)
    raw = (BACKEND / "config" / "stress_model_bonds_chf.json").read_text(encoding="utf-8")
    dup = tmp_path / "m.json"
    dup.write_text(raw.replace('"schema_version": 2,', '"schema_version": 2, "schema_version": 2,', 1),
                   encoding="utf-8")
    with pytest.raises(sbm.StressBondModelInvalid, match="JSON"):
        sbm.load_stress_bond_model(dup)


def test_shipped_proposal_loads_strictly():
    from services.market_data.stress_bond_model import STRESS_BOND_MODEL, load_release_proposal
    p = load_release_proposal()
    assert (p["model_version"], p["model_sha256"]) == (STRESS_BOND_MODEL["version"], STRESS_BOND_MODEL["sha256"])
    assert p["validation_years"] == [2025]


def test_stored_terms_with_duplicate_keys_close_the_ledger(db, model):
    row = _propose(db, model)
    db.execute(text("DROP TRIGGER IF EXISTS trg_stress_model_release_decisions_update"))
    db.execute(text("UPDATE stress_model_release_decisions SET terms_json = '{\"model\": 1, \"model\": 2}' "
                    "WHERE id=:i"), {"i": row.id})
    db.commit()
    db.expire_all()
    assert _status(db)["status"] == "ledger_invalid"


# ---------------------------------------------------------------------------
# A1210-05: gespeicherte Solver-Stresswerte: Gate und Widerruf beim Lesen
# ---------------------------------------------------------------------------

def _solver_evaluations(release_status):
    import numpy as np

    from services.optimizer.scenario_engine import BUCKET_ORDER
    from services.optimizer.stress_scenarios import convert_stress_scenarios, evaluate_stress_set

    class Fx(type(IDENTITY_FX)):
        model_release = release_status

    return evaluate_stress_set(convert_stress_scenarios(Fx()), weights=np.asarray([W[b] / 10000 for b in BUCKET_ORDER]),
                               initial_wealth_rappen=1_000_000_00, cashflow_series_rappen=[0] * 5,
                               liability_path_rappen=None, horizon_years=5)


def test_solver_entries_carry_the_release_binding(monkeypatch, tmp_path):
    rel = install_stress_model_release(monkeypatch, tmp_path)
    out = _solver_evaluations(rel["status"])
    assert out["covid_2020"]["stress_model"]["release_id"] == rel["row"].id
    assert "seal_sha256" not in out["covid_2020"]["stress_model"]  # H-396 (A1210c-01): Siegel nie in der Bindung
    assert out["bonds_crash_2022"]["stress_model"] is None  # ohne Modellwert


def test_stored_solver_stress_is_withheld_after_revocation(monkeypatch, tmp_path):
    from models.users import User
    from services.stress_model_release import (
        gate_stored_stress_model, revoke_stress_model_release, stored_stress_model_withheld,
        stress_model_release_status,
    )
    rel = install_stress_model_release(monkeypatch, tmp_path)
    stored = json.loads(json.dumps(_solver_evaluations(rel["status"])))  # wie gespeichert
    assert stored_stress_model_withheld(stored)
    kept, withheld = gate_stored_stress_model(stored, stress_model_release_status(rel["db"]))
    assert withheld == set() and kept == stored
    db = rel["db"]
    revoke_stress_model_release(db, db.get(User, rel["row"].decided_by), rel["row"].id, reason="Test")
    db.commit()
    gated, withheld = gate_stored_stress_model(stored, stress_model_release_status(db))
    assert withheld == {"global_financial_crisis_2008", "covid_2020"}
    assert gated["covid_2020"]["available"] is False and "cumulative_return_bps" not in gated["covid_2020"]
    assert gated["bonds_crash_2022"] == stored["bonds_crash_2022"]


def test_legacy_stored_model_values_without_binding_are_withheld():
    from core.customer_terms import STRESS_REFERENCE_MODEL_SUFFIX
    from services.stress_model_release import gate_stored_stress_model
    legacy = {"covid_2020": {"available": True, "cumulative_return_bps": -500,
                             "source_note": f"Obligationen {STRESS_REFERENCE_MODEL_SUFFIX}"},
              "bonds_crash_2022": {"available": True, "cumulative_return_bps": -900, "source_note": "x"}}
    gated, withheld = gate_stored_stress_model(legacy, {"released": True, "release": {"id": "r"}})
    assert withheld == {"covid_2020"} and gated["bonds_crash_2022"]["available"] is True


def test_router_read_path_gates_stored_rows_through_the_one_gate(monkeypatch, tmp_path):
    """H-389 (A1210b-06): gespeicherte Zeilen (Soll-Allokation) ueber das EINE
    Gate des Dienstes; die Router-Stelle rechnet nichts selbst."""
    import routers.allocation as ra
    from models.users import User
    from services.stress_model_release import revoke_stress_model_release
    rel = install_stress_model_release(monkeypatch, tmp_path)
    monkeypatch.setattr(ra, "backtest_customer_release", lambda: True)
    evals = json.loads(json.dumps(_solver_evaluations(rel["status"])))
    row = {"id": "ta-1", "mandate_id": "m-1", "stress_evaluations_json": json.dumps(evals),
           "optimizer_reasoning_json": json.dumps(["Stress 'covid_2020': Portfolio kumuliert -5 %", "andere Zeile"])}
    from pydantic import BaseModel

    class _Row(BaseModel):  # Antwortmodell auf die gegateten Felder reduziert
        id: str
        mandate_id: str
        stress_evaluations_json: str | None = None
        optimizer_reasoning_json: str | None = None

    monkeypatch.setattr(ra, "TargetAllocationResponse", _Row)
    db = rel["db"]
    assert ra._withhold_solver_stress(row, _Row, db) is row  # gueltige Freigabe: unveraendert
    revoke_stress_model_release(db, db.get(User, rel["row"].decided_by), rel["row"].id, reason="Test")
    db.commit()
    out = ra._withhold_solver_stress(row, _Row, db)
    assert json.loads(out.stress_evaluations_json)["covid_2020"]["available"] is False
    assert json.loads(out.optimizer_reasoning_json) == ["andere Zeile"]
    wrapped = ra._withhold_solver_stress({"target_allocation": _Row(**row), "stress_evaluations": {"x": 1}},
                                         ra.TargetAllocationGenerateResponse, db)
    assert wrapped["stress_evaluations"] == {"x": 1}  # Generate: live gerechnet, nicht erneut gegated
    assert json.loads(wrapped["target_allocation"].stress_evaluations_json)["covid_2020"]["available"] is False


# ---------------------------------------------------------------------------
# A1210-06/07/09/10: Texte, Tabellenzeilen, Schriftgroesse, Rundung
# ---------------------------------------------------------------------------

def test_covid_text_names_the_sub_phase_and_the_existing_annual_value():
    from services.backtest_stress import compute_stress_bundle
    bundle = compute_stress_bundle(W, IDENTITY_FX)
    by_id = {u["id"]: u for u in bundle["unavailable_scenarios"]}
    covid = by_id["covid_2020"]["message"]
    assert "für die Teilphase bis 23.3.2020 keinen veröffentlichten Wert; der Jahreswert 2020 liegt vor" in covid
    assert "Kalenderjahr 2020" not in covid
    assert "für die Kalenderjahre 2008 und 2009 keinen veröffentlichten Wert." in \
        by_id["global_financial_crisis_2008"]["message"]
    assert "Der Jahreswert 2020 liegt vor." in bundle["currency_note"]


def test_not_computed_scenarios_are_table_rows_with_a_short_reason():
    from core.customer_terms import STRESS_MODEL_OPTIMIZER_TEXT
    from services.backtest_stress import compute_stress_bundle
    bundle = compute_stress_bundle(W, IDENTITY_FX)
    rows = {u["id"]: u["table_text"] for u in bundle["unavailable_scenarios"]}
    assert rows == {"global_financial_crisis_2008": "nicht berechnet: Modell nicht freigegeben",
                    "covid_2020": "nicht berechnet: Modell nicht freigegeben",
                    "dotcom_2000_2002": "nicht berechnet: keine belegte Reihe",
                    "stagflation_1973_1974": "nicht berechnet: keine belegte Reihe"}
    assert STRESS_MODEL_OPTIMIZER_TEXT + "." in bundle["currency_note"]


def test_pdf_table_has_a_row_per_not_computed_scenario():
    from services.backtest_stress import compute_stress_bundle
    from services.pdf.components.stress_table import make_stress_table
    bundle = compute_stress_bundle(W, IDENTITY_FX)
    table = make_stress_table(bundle["scenarios"], bundle["unavailable_scenarios"])
    assert len(table._cellvalues) == 1 + len(bundle["scenarios"]) + len(bundle["unavailable_scenarios"])
    last = table._cellvalues[-1]
    assert "nicht berechnet: keine belegte Reihe" in last[0].text
    assert [c.text.count("—") for c in last[2:]] == [1, 1, 1]
    assert len(make_stress_table(bundle["scenarios"])._cellvalues) == 1 + len(bundle["scenarios"])


def test_pdf_passes_the_unavailable_rows_in_both_stress_blocks():
    import ast
    src = (BACKEND / "services" / "pdf" / "documents" / "depotcheck.py").read_text(encoding="utf-8")
    calls = [n for n in ast.walk(ast.parse(src)) if isinstance(n, ast.Call)
             and getattr(n.func, "id", "") == "make_stress_table"]
    assert sorted(ast.unparse(c.args[1]) for c in calls) == [
        "data.ist_stress_unavailable_scenarios", "data.stress_unavailable_scenarios"]
    router = (BACKEND / "routers" / "pdf_reports.py").read_text(encoding="utf-8")
    assert 'stress_unavailable_scenarios=list(sr.get("unavailable_scenarios") or [])' in router
    assert 'ist_stress_unavailable_scenarios=list((ist_stress or {}).get("unavailable_scenarios") or [])' in router


def test_app_renders_the_same_rows_from_the_server_text():
    js = (BACKEND.parent / "ares-desktop" / "frontend" / "ares-main-12.js").read_text(encoding="utf-8")
    fn = js[js.index("function dcRenderStressReplays"):js.index("function dcRenderWarnings")]
    assert "(stress.unavailable_scenarios || []).forEach" in fn
    assert "escapeHtml(u.table_text||'')" in fn and "escapeHtml(u.label)" in fn


def test_stress_notes_are_at_least_9_pt():
    from services.backtest_stress import compute_stress_bundle
    from services.pdf.documents import depotcheck
    assert depotcheck.STRESS_NOTE_FONT_SIZE >= 9 and depotcheck.STRESS_NOTE_LEADING > depotcheck.STRESS_NOTE_FONT_SIZE
    paragraphs = depotcheck._stress_note(compute_stress_bundle(W, IDENTITY_FX)["currency_note"])
    assert paragraphs and all('size="9"' in p.text for p in paragraphs)


def test_admin_view_shows_the_reference_rounding_interval():
    from services.stress_model_release import stress_model_admin_view
    view = stress_model_admin_view(None)
    cal = view["calibration"]
    assert cal["reference_rounding_bps"] == 5
    for row in cal["rows"]:
        lo, hi = (float(x) for x in row["deviation_interval_bps"])
        assert hi - lo == pytest.approx(10) and lo + 5 == pytest.approx(float(row["deviation_bps"]), abs=0.006)
    lo, hi = (float(x) for x in cal["mean_abs_deviation_interval_bps"])
    assert lo <= float(cal["mean_abs_deviation_bps"]) <= hi and hi - float(cal["mean_abs_deviation_bps"]) <= 5.005
    assert view["proposal"]["matches_model"] is True
    assert view["proposal"]["terms"]["validation_period"] == {"years": [2025]}
    doc = (BACKEND.parent / "docs" / "HANDELSKALENDER_JAHRESPFLEGE.md").read_text(encoding="utf-8")
    assert "±5 bp" in doc and "stress_model_release_decisions" in doc
    js = (BACKEND.parent / "ares-desktop" / "frontend" / "admin-stress-model.js").read_text(encoding="utf-8")
    assert "Rundung der Referenz ±" in js and "deviation_interval_bps" in js


def test_admin_panel_offers_the_four_eyes_actions_only_through_the_server():
    js = (BACKEND.parent / "ares-desktop" / "frontend" / "admin-stress-model.js").read_text(encoding="utf-8")
    assert "innerHTML" not in js
    assert "API.post('/admin/stress-model/releases'" in js
    assert "'/decision'" in js and "'/revocation'" in js and "uiPrompt(" in js


# ---------------------------------------------------------------------------
# Kanal-DB selbst (ohne Umleitung): StressFx liest die Freigabe aus seiner Sitzung
# ---------------------------------------------------------------------------

def test_stress_fx_reads_the_release_from_its_own_session(db, model):
    from services.backtest_stress import StressFx
    fx = StressFx(db, "CHF")
    assert fx.model_release["released"] is False
    record_stress_model_release(db, model)
    fx = StressFx(db, "CHF")
    assert fx.model_release["released"] is True
    cat = fx.reference_stress_catalog()
    assert cat["scenarios"]["covid_2020"] is not None


# ---------------------------------------------------------------------------
# Migration: eingefrorene Kopie = Produktregeln; ein Kopf; Auf-/Abbau
# ---------------------------------------------------------------------------

def _migration():
    import importlib.util
    path = next((BACKEND / "alembic" / "versions").glob("d4b8e2c6a9f3_*.py"))
    spec = importlib.util.spec_from_file_location("mig_d4b8e2c6a9f3", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_migration_rules_equal_the_product_schema():
    from core import stress_model_release_schema as schema
    mig = _migration()
    assert mig.down_revision == "f2a6c9e4b8d1"
    for name in ("TABLE", "IMMUTABLE_ERROR", "OPEN_INDEX", "OPEN_INDEX_WHERE", "CONTENT_COLUMNS", "DECISION_COLUMNS",
                 "REVOCATION_COLUMNS", "DECISION_CHECK", "SQLITE_TRIGGERS", "POSTGRES_FUNCTION", "POSTGRES_TRIGGER"):
        assert getattr(mig, name) == getattr(schema, name), name


def test_alembic_single_head_and_up_down(tmp_path):
    from alembic import command
    from alembic.script import ScriptDirectory
    from sqlalchemy import create_engine, inspect

    from tests.h10_support import alembic_cfg
    assert ScriptDirectory.from_config(alembic_cfg("sqlite://")).get_heads() == ["d4b8e2c6a9f3"]
    path = tmp_path / "mig.db"
    cfg = alembic_cfg(f"sqlite:///{path}")
    command.upgrade(cfg, "head")
    engine = create_engine(f"sqlite:///{path}")
    with engine.connect() as conn:
        names = {r[0] for r in conn.execute(text(
            "SELECT name FROM sqlite_master WHERE type='trigger' AND tbl_name='stress_model_release_decisions'"))}
    assert names == {"trg_stress_model_release_decisions_insert_pending", "trg_stress_model_release_decisions_update",
                     "trg_stress_model_release_decisions_no_delete"}
    from models.stress_model_release import StressModelReleaseDecision
    cols = {c["name"] for c in inspect(engine).get_columns("stress_model_release_decisions")}
    assert cols == set(StressModelReleaseDecision.__table__.columns.keys())
    engine.dispose()
    command.downgrade(cfg, "f2a6c9e4b8d1")
    engine = create_engine(f"sqlite:///{path}")
    assert not inspect(engine).has_table("stress_model_release_decisions")
    engine.dispose()


# ---------------------------------------------------------------------------
# A1210-08: Waechter auf dem gerenderten Kundentext (App-Payload und PDF-Hinweis)
# ---------------------------------------------------------------------------

def _rendered_without_allowlisted(rendered: str) -> str:
    import re as _re

    from core import customer_terms as terms
    from tests.test_h306_bt_rest import _SOURCE_NAME_ALLOWLIST
    fragments: list[str] = []
    for owner, _name in _SOURCE_NAME_ALLOWLIST:
        value = getattr(terms, owner)
        for text_value in (value.values() if isinstance(value, dict) else [value]):
            fragments += [f for f in _re.split(r"\{[^}]*\}", str(text_value)) if len(f.strip()) > 3]
    for fragment in sorted(set(fragments), key=len, reverse=True):
        rendered = rendered.replace(fragment, " ")
    return rendered


@pytest.mark.parametrize("released", [False, True])
def test_rendered_stress_texts_name_only_allowlisted_sources(monkeypatch, tmp_path, released):
    import re as _re
    import unicodedata

    from services.backtest_stress import compute_stress_bundle
    from services.pdf.documents.depotcheck import _stress_note
    from tests.test_h306_bt_rest import _CHANNEL_SOURCE_NAMES
    if released:
        install_stress_model_release(monkeypatch, tmp_path)
    bundle = compute_stress_bundle(W, IDENTITY_FX)
    pdf_note = " ".join(p.getPlainText() for p in _stress_note(bundle["currency_note"]))
    rendered = unicodedata.normalize("NFKC", json.dumps(bundle, ensure_ascii=False) + " " + pdf_note)
    # Kennungen (Fassung/Quelle in Kleinschrift mit Bindestrich, z. B. «snb-rendoblid-d7.…») sind keine Texte
    rendered = _re.sub(r"\b[a-z0-9]+(?:-[a-z0-9.()]+)+", " ", rendered)
    names = set(m.group(0).upper() for m in _CHANNEL_SOURCE_NAMES.finditer(rendered))
    assert names <= {"SIX", "SNB"} and ("SNB" in names) is released
    rest = _rendered_without_allowlisted(rendered)
    assert not _CHANNEL_SOURCE_NAMES.search(_re.sub(r"\s+", " ", rest)), rest[:400]


# ---------------------------------------------------------------------------
# Abfragebudget: ohne freigebbares Paket liest die Kundenrechnung das Register nicht
# ---------------------------------------------------------------------------

def test_customer_path_reads_no_register_when_the_package_cannot_be_released(tmp_path):
    from sqlalchemy import event

    from services.market_data import stress_bond_model as sbm
    from services.stress_model_release import stress_model_release_status
    from tests.stress_fx_helpers import release_db

    model = sbm.current_stress_bond_model()
    assert model is not None and sbm.out_of_sample_years(model["package_data"]) == []
    engine, factory = release_db(tmp_path)
    db = factory()
    seen: list[str] = []
    event.listen(engine, "before_cursor_execute", lambda *a: seen.append(a[2]))
    try:
        status = stress_model_release_status(db, customer=True)
        assert status["released"] is False and status["status"] == "validation_failed"
        assert not [s for s in seen if "stress_model_release_decisions" in s]
        admin = stress_model_release_status(db)  # Administration liest das Register immer
        assert admin["status"] == "not_released"
        assert [s for s in seen if "stress_model_release_decisions" in s]
    finally:
        db.close()
        engine.dispose()


def test_out_of_sample_years_of_the_test_package_is_the_validation_year(monkeypatch, tmp_path):
    from services.market_data import stress_bond_model as sbm

    model = install_validation_package(monkeypatch, tmp_path)
    assert sbm.out_of_sample_years(model["package_data"]) == [2025]
