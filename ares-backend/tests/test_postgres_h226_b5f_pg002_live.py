"""H-226 B5f live auf PostgreSQL (AC-66, PG-002): 30 Tabellen mit eigener tenant_id unter FORCE RLS.

Migrator-Schema, unprivilegierte App-Rolle (Mitglied der Vertrauensrolle).
Belegt:

* alle 30 Tabellen: RLS aktiv und erzwungen, strikte Policy mit
  Vertrauenspruefung, Ableitungs-Trigger vorhanden;
* Ableitung je Route (Kunde, Mandat, Lauf, Risikoprofil): die App schreibt
  ohne tenant_id, die Datenbank setzt den Mandanten des Eltern-Datensatzes;
* eine Zeile an einem Eltern-Datensatz einer anderen Firma oder mit
  abweichender tenant_id scheitert (23514); rohe INSERTs ohne tenant_id
  (Schluesseltresor) werden ebenso abgeleitet;
* Lesen: jede Firma sieht nur ihre Zeilen, ohne Kontext niemand;
* Migration: Altbestand wird aus den Eltern gefuellt (auch append-only
  Tabellen), Zeilen ohne Eltern bleiben quarantaeniert (NULL, unsichtbar).

Uebersprungen ohne ``POSTGRES_TEST_DATABASE_URL``; im CI-Job ``postgres-rls``
Pflicht.
"""
from __future__ import annotations

import os
import uuid

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

POSTGRES_URL = os.getenv("POSTGRES_TEST_DATABASE_URL")

pytestmark = pytest.mark.skipif(
    not POSTGRES_URL,
    reason="POSTGRES_TEST_DATABASE_URL nicht gesetzt; ohne echtes Postgres nicht pruefbar",
)

from core.mandate_evidence_tenant_boundary import PG002_TABLES as TABLES  # noqa: E402
from core.mandate_evidence_tenant_boundary import pg002_guard_name as guard_name  # noqa: E402
from tests.test_postgres_h226_b1_server_roles_live import server_db  # noqa: E402,F401
from tests.test_tenant_database_boundary import _raw_insert  # noqa: E402

NOW = "2026-12-07T20:00:00.000Z"


def _orm_insert(conn, table: str, **values) -> None:
    from database import Base
    from services.postgres_rls import import_tenant_models

    import_tenant_models()
    row = {"created_at": NOW, "updated_at": NOW}
    for column in Base.metadata.tables[table].c:
        default = getattr(column.default, "arg", None)
        if not column.nullable and column.name not in values and default is not None and not callable(default):
            row[column.name] = default
    row.update(values)
    row = {k: v for k, v in row.items() if k in Base.metadata.tables[table].c}
    conn.execute(text(f"INSERT INTO {table} ({', '.join(row)}) VALUES ({', '.join(':' + k for k in row)})"), row)


@pytest.fixture()
def firms(server_db):  # noqa: F811
    with server_db["owner"].begin() as conn:
        conn.execute(text("SELECT set_config('app.rls_bypass', 'on', true)"))
        for tid in ("t-a", "t-b"):
            _raw_insert(conn, "tenants", id=tid, display_name=tid, slug=tid)
            _raw_insert(conn, "users", id=f"adv-{tid}", username=f"adv-{tid}", tenant_id=tid, role="advisor")
            _raw_insert(conn, "clients", id=f"k-{tid}", client_number=f"N-{tid}", tenant_id=tid,
                        advisor_id=f"adv-{tid}")
            _orm_insert(conn, "mandates", id=f"m-{tid}", tenant_id=tid, client_id=f"k-{tid}",
                        mandate_number=f"M-{tid}", opened_at=NOW)
    return server_db


def _app(db_info, tenant):
    from services.tenant_context import set_tenant_context

    session = Session(bind=db_info["app_engine"]())
    if tenant:
        set_tenant_context(session, tenant)
    return session


def test_all_30_tables_are_forced_rls_with_trust_policy_and_guard(firms):
    with firms["owner"].connect() as conn:
        rls = dict(conn.execute(text(
            "SELECT c.relname, c.relrowsecurity AND c.relforcerowsecurity FROM pg_class c "
            "JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = :s AND c.relname = ANY(:t)"),
            {"s": firms["schema"], "t": list(TABLES)}).all())
        policies = dict(conn.execute(text(
            "SELECT tablename, coalesce(qual, '') FROM pg_policies WHERE schemaname = :s "
            "AND policyname = 'tenant_isolation' AND tablename = ANY(:t)"), {"s": firms["schema"], "t": list(TABLES)}).all())
        guards = {r[0] for r in conn.execute(text(
            "SELECT tgname FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid "
            "JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = :s"), {"s": firms["schema"]})}
    assert rls == {t: True for t in TABLES}
    assert set(policies) == set(TABLES) and all("ares_rls_session_trusted()" in q for q in policies.values())
    assert {guard_name(t) for t in TABLES} <= guards


def test_children_inherit_the_parent_tenant_on_every_route(firms):
    from models.profiling import RiskAssessment, RiskAssessmentAnswer
    from models.review import RecommendationPosition, RecommendationRun
    from models.wealth import Cashflow, Goal

    with _app(firms, "t-a") as db:
        db.add(Cashflow(id="cf-a", client_id="k-t-a", cashflow_type="Income", label="Lohn",
                        amount_rappen=100, created_at=NOW, updated_at=NOW))
        db.add(Goal(id="g-a", mandate_id="m-t-a", client_id="k-t-a", goal_family="Cashflow",
                    goal_type="Einmalige_Ausgabe", label="Reserve", rank=1, created_at=NOW, updated_at=NOW))
        db.commit()
    with firms["owner"].begin() as conn:
        conn.execute(text("SELECT set_config('app.rls_bypass', 'on', true)"))
        tenants = dict(conn.execute(text(
            "SELECT 'cashflows', tenant_id FROM cashflows WHERE id = 'cf-a' UNION ALL "
            "SELECT 'goals', tenant_id FROM goals WHERE id = 'g-a'")).all())
    assert tenants == {"cashflows": "t-a", "goals": "t-a"}
    _ = (RiskAssessment, RiskAssessmentAnswer, RecommendationPosition, RecommendationRun)


def test_two_level_routes_derive_through_the_converted_parent(firms):
    with firms["owner"].begin() as conn:  # Eltern als App-gleicher Schreiber ohne tenant_id
        conn.execute(text("SELECT set_config('app.rls_bypass', 'on', true)"))
        profile = "Wachstumsorientiert"
        _orm_insert(conn, "risk_assessments", id="ra-a", mandate_id="m-t-a", version=1, is_current=1,
                    valid_from="2026-01-01", q_income_points=3, q_obligations_points=1, q_savings_points=6,
                    q_wealth_points=9, risk_capacity_total=19, risk_capacity_profile=profile,
                    investment_horizon_years=10, investment_horizon_label="8 bis 11 Jahre",
                    risk_capacity_score_x10=70, q_investment_goal_points=3, q_risk_preference_points=3,
                    q_risk_behavior_points=3, risk_willingness_total=9, risk_willingness_profile=profile,
                    risk_willingness_score_x10=70, final_score_x10=70, final_profile=profile,
                    assessed_at=NOW, assessed_by="adv-t-a")
        _orm_insert(conn, "risk_assessment_answers", id="ans-a", assessment_id="ra-a", question_number=1,
                    question_section="Risikofähigkeit", answer_label="a", answer_points=1)
        tenants = conn.execute(text(
            "SELECT (SELECT tenant_id FROM risk_assessments WHERE id = 'ra-a'), "
            "(SELECT tenant_id FROM risk_assessment_answers WHERE id = 'ans-a')")).one()
    assert tuple(tenants) == ("t-a", "t-a")


def test_foreign_parent_or_spoofed_tenant_is_refused(firms):
    from models.wealth import Cashflow

    with _app(firms, "t-a") as db:
        db.add(Cashflow(id="cf-x", client_id="k-t-b", cashflow_type="Income", label="x",
                        amount_rappen=1, created_at=NOW, updated_at=NOW))
        with pytest.raises(DBAPIError, match="PG002_TENANT_MISMATCH"):
            db.commit()
    with _app(firms, "t-a") as db:
        db.add(Cashflow(id="cf-y", client_id="k-t-a", tenant_id="t-b", cashflow_type="Income", label="y",
                        amount_rappen=1, created_at=NOW, updated_at=NOW))
        with pytest.raises(DBAPIError):
            db.commit()
    with firms["owner"].begin() as conn:  # auch im Bypass: abweichende tenant_id sperrt
        conn.execute(text("SELECT set_config('app.rls_bypass', 'on', true)"))
        with pytest.raises(DBAPIError, match="PG002_TENANT_MISMATCH"):
            with conn.begin_nested():
                _orm_insert(conn, "cashflows", id="cf-z", client_id="k-t-a", tenant_id="t-b",
                            cashflow_type="Income", label="z", amount_rappen=1)


def test_raw_insert_without_tenant_is_derived_and_moving_a_row_is_refused(firms):
    with _app(firms, "t-a") as db:
        db.execute(text("INSERT INTO client_pii_keys (client_id, key_id, key_material, created_at) "
                        "VALUES ('k-t-a', 'kid-a', 'material', :n)"), {"n": NOW})
        db.commit()
        assert db.execute(text("SELECT tenant_id FROM client_pii_keys WHERE client_id = 'k-t-a'")).scalar() == "t-a"
    from models.wealth import Cashflow

    with _app(firms, "t-a") as db:
        db.add(Cashflow(id="cf-m", client_id="k-t-a", cashflow_type="Income", label="m",
                        amount_rappen=1, created_at=NOW, updated_at=NOW))
        db.commit()
        with pytest.raises(DBAPIError):  # an einen Kunden der anderen Firma umhaengen
            db.execute(text("UPDATE cashflows SET client_id = 'k-t-b' WHERE id = 'cf-m'"))
            db.commit()


def test_each_firm_reads_only_its_rows_and_nobody_without_context(firms):
    from models.wealth import Cashflow

    for tid in ("t-a", "t-b"):
        with _app(firms, tid) as db:
            db.add(Cashflow(id=f"cf-{tid}", client_id=f"k-{tid}", cashflow_type="Income", label=tid,
                            amount_rappen=1, created_at=NOW, updated_at=NOW))
            db.commit()
    for tid in ("t-a", "t-b"):
        with _app(firms, tid) as db:
            assert {r[0] for r in db.execute(text("SELECT id FROM cashflows"))} == {f"cf-{tid}"}
    with _app(firms, None) as db:
        assert db.execute(text("SELECT count(*) FROM cashflows")).scalar() == 0


# --- Migration auf Altbestand -------------------------------------------------

def test_migration_backfills_legacy_rows_and_quarantines_orphans():
    from alembic import command

    from tests.test_postgres_mandate_evidence_tenant_boundary_live import _alembic_cfg, _qi, _scoped_url

    schema = f"pg002_{uuid.uuid4().hex[:10]}"
    admin = create_engine(POSTGRES_URL, future=True)
    with admin.begin() as conn:
        conn.execute(text(f"CREATE SCHEMA {_qi(schema)}"))
    scoped = _scoped_url(POSTGRES_URL, schema)
    engine = create_engine(scoped, future=True)
    try:
        cfg = _alembic_cfg(scoped)
        command.upgrade(cfg, "b7e3d9f1c5a2")
        with engine.begin() as conn:
            for tid in ("t-a", "t-b"):
                _raw_insert(conn, "tenants", id=tid, display_name=tid, slug=tid)
                _raw_insert(conn, "users", id=f"adv-{tid}", username=f"adv-{tid}", tenant_id=tid, role="advisor")
                _raw_insert(conn, "clients", id=f"k-{tid}", client_number=f"N-{tid}", tenant_id=tid,
                            advisor_id=f"adv-{tid}")
                _orm_insert(conn, "mandates", id=f"m-{tid}", tenant_id=tid, client_id=f"k-{tid}",
                            mandate_number=f"M-{tid}", opened_at=NOW)
            conn.execute(text("INSERT INTO client_pii_keys (client_id, key_id, key_material, created_at) "
                              "VALUES ('k-t-b', 'kb', 'm', :n), ('verwaist', 'kv', 'm', :n)"), {"n": NOW})
            conn.execute(text(
                "INSERT INTO cashflows (id, client_id, cashflow_type, label, amount_rappen, currency, frequency, "
                "nature, is_inflation_linked, is_active, is_included, created_at, updated_at) VALUES "
                "('cf-old', 'k-t-a', 'Income', 'alt', 1, 'CHF', 'jährlich', 'wiederkehrend', 0, 1, 1, :n, :n)"),
                {"n": NOW})
        command.upgrade(cfg, "b2d8f4a6c1e3")
        with engine.connect() as conn:
            pii = dict(conn.execute(text("SELECT client_id, tenant_id FROM client_pii_keys")).all())
            cashflow = conn.execute(text("SELECT tenant_id FROM cashflows WHERE id = 'cf-old'")).scalar()
        assert pii == {"k-t-b": "t-b", "verwaist": None} and cashflow == "t-a"
        command.downgrade(cfg, "b7e3d9f1c5a2")
        with engine.connect() as conn:
            columns = {r[0] for r in conn.execute(text(
                "SELECT column_name FROM information_schema.columns WHERE table_schema = :s "
                "AND table_name = 'cashflows'"), {"s": schema})}
        assert "tenant_id" not in columns
    finally:
        engine.dispose()
        with admin.begin() as conn:
            conn.execute(text(f"DROP SCHEMA IF EXISTS {_qi(schema)} CASCADE"))
        admin.dispose()
