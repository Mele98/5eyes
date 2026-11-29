"""H-208 live auf PostgreSQL (CI-Job ``postgres-rls``): Referenzpakete.

* Alembic ``a7c3e9f1d2b4`` Up/Down/Up in einem eigenen Schema: Tabellen,
  Spalte ``optimizer_policies.policy_line_id``, Triggerfunktionen und CHECKs
  verschwinden beim Downgrade vollstaendig und kommen beim Upgrade zurueck.
* Gegenmutationen direkt per SQL (C-H207-01/-03): nachtraegliche/zustands-
  fremde Entscheidungsangaben, Einfuegen als freigegeben, Freigabe durch ein
  zweites Konto derselben Person -- alles scheitert in der Datenbank.
* Zwei echte, parallele Entscheide (C-H207-05): die Advisory-Sperre laesst den
  zweiten Schreiber warten; Sequenz eindeutig, lueckenlos, Kette gueltig.

Ohne ``POSTGRES_TEST_DATABASE_URL`` uebersprungen (im CI-Job gesetzt, dort
kein Skip).
"""
from __future__ import annotations

import json
import threading
import time
import uuid

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import sessionmaker

import main as _model_registry  # noqa: F401
import services.optimizer_policy_lifecycle as lc
from models.allocation import ReferencePackageDecision
from models.users import User
from tests.h206_support import svc
from tests.test_postgres_mandate_evidence_tenant_boundary_live import (  # noqa: F401
    POSTGRES_URL, _alembic_cfg, _qi, _scoped_url, pytestmark,
)
from tests.test_tenant_database_boundary import _raw_insert

NOW = "2026-11-29T09:00:00.000Z"
PREVIOUS = "4b8e2d6f1a9c"
HEAD = "a7c3e9f1d2b4"


def _schema_engine(prefix: str):
    token = uuid.uuid4().hex[:12]
    schema = f"{prefix}_{token}"
    admin = create_engine(POSTGRES_URL, future=True)
    with admin.begin() as conn:
        conn.execute(text(f"CREATE SCHEMA {_qi(schema)}"))
    scoped = _scoped_url(POSTGRES_URL, schema)
    return admin, schema, scoped, create_engine(scoped, future=True)


def _drop(admin, schema, engine):
    engine.dispose()
    with admin.begin() as conn:
        conn.execute(text(f"DROP SCHEMA IF EXISTS {_qi(schema)} CASCADE"))
    admin.dispose()


def _inventory(conn, schema: str) -> dict:
    tables = {r[0] for r in conn.execute(text(
        "SELECT table_name FROM information_schema.tables WHERE table_schema = :s "
        "AND table_name IN ('reference_packages', 'reference_package_decisions')"), {"s": schema})}
    column = conn.execute(text(
        "SELECT count(*) FROM information_schema.columns WHERE table_schema = :s "
        "AND table_name = 'optimizer_policies' AND column_name = 'policy_line_id'"), {"s": schema}).scalar()
    functions = {r[0] for r in conn.execute(text(
        "SELECT p.proname FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace WHERE n.nspname = :s "
        "AND p.proname IN ('reference_packages_guard', 'reference_package_decisions_immutable', "
        "'reference_packages_email_identity')"), {"s": schema})}
    triggers = {r[0] for r in conn.execute(text(
        "SELECT t.tgname FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid JOIN pg_namespace n "
        "ON n.oid = c.relnamespace WHERE n.nspname = :s AND NOT t.tgisinternal"), {"s": schema})}
    checks = {r[0] for r in conn.execute(text(
        "SELECT con.conname FROM pg_constraint con JOIN pg_namespace n ON n.oid = con.connamespace "
        "WHERE n.nspname = :s AND con.conname = 'ck_reference_packages_state_fields'"), {"s": schema})}
    return {"tables": tables, "column": column, "functions": functions,
            "triggers": {t for t in triggers if "reference_package" in t}, "checks": checks}


def test_alembic_up_down_up_of_the_reference_package_revision():
    pytest.importorskip("psycopg")
    from alembic import command

    admin, schema, scoped, engine = _schema_engine("h208mig")
    try:
        cfg = _alembic_cfg(scoped)
        command.upgrade(cfg, HEAD)
        with engine.connect() as conn:
            up = _inventory(conn, schema)
        assert up["tables"] == {"reference_packages", "reference_package_decisions"}
        assert up["column"] == 1
        assert up["functions"] == {"reference_packages_guard", "reference_package_decisions_immutable",
                                   "reference_packages_email_identity"}
        assert up["triggers"] == {"trg_reference_packages_guard", "trg_reference_package_decisions_immutable"}
        assert up["checks"] == {"ck_reference_packages_state_fields"}
        command.downgrade(cfg, PREVIOUS)
        with engine.connect() as conn:
            down = _inventory(conn, schema)
        assert down == {"tables": set(), "column": 0, "functions": set(), "triggers": set(), "checks": set()}
        command.upgrade(cfg, HEAD)
        with engine.connect() as conn:
            assert _inventory(conn, schema) == up
    finally:
        _drop(admin, schema, engine)


@pytest.fixture(scope="module")
def pg():
    pytest.importorskip("psycopg")
    from alembic import command

    admin, schema, scoped, engine = _schema_engine("h208")
    try:
        command.upgrade(_alembic_cfg(scoped), "head")
        with engine.begin() as conn:
            _raw_insert(conn, "tenants", id="t-a", display_name="t-a", slug="t-a")
            for uid, email in (("vorbereiter", "Anna.Muster+ic@synthetic.invalid"),
                               ("alias", "anna.muster@synthetic.invalid"),
                               ("freigeber", "beat.beispiel@synthetic.invalid")):
                _raw_insert(conn, "users", id=uid, username=uid, tenant_id="t-a",
                            role="portfolio_management", email=email)
            conn.execute(text(
                "INSERT INTO optimizer_policies (id, policy_name, version, is_current, valid_from, optimizer_engine, "
                "max_real_estate_bps, max_alternatives_bps, min_liquidity_bps, allow_other_assets_for_goals, "
                "created_by, created_at, updated_at) VALUES ('op-h208', 'H208', 1, 0, '2026-01-01', 'goal_based_v1', "
                "2000, 1000, 0, 0, 'freigeber', :n, :n)"
            ), {"n": NOW})
        yield sessionmaker(bind=engine, expire_on_commit=False)
    finally:
        _drop(admin, schema, engine)


def _package_text(version: int) -> str:
    payload = svc.template_package()
    payload["package_id"] = f"h208-{uuid.uuid4().hex[:8]}"
    payload["package_version"] = version
    payload["payload_sha256"] = svc.content_sha256(payload)
    return json.dumps(payload, ensure_ascii=False)


def _released(factory):
    with factory() as db:
        package, _ = svc.import_draft(db, raw_text=_package_text(1), filename=None,
                                      actor=db.get(User, "vorbereiter"))
        svc.submit(db, package, db.get(User, "vorbereiter"))
        svc.approve(db, package, db.get(User, "freigeber"), seen_sha256=package.content_sha256)
        db.commit()
        return package.id


def _expect_db_refusal(factory, sql: str, params: dict) -> None:
    with factory() as db:
        with pytest.raises(DBAPIError):
            db.execute(text(sql), params)
            db.flush()
        db.rollback()


@pytest.mark.parametrize("sql", [
    "UPDATE reference_packages SET rejection_reason = 'nachtraeglich erfunden', rejected_by = 'freigeber', "
    "rejected_at = :t WHERE id = :id",
    "UPDATE reference_packages SET superseded_at = :t WHERE id = :id",
    "UPDATE reference_packages SET status = 'REVOKED', revoked_by = 'freigeber', revoked_at = :t, "
    "revocation_reason = 'Widerruf mit Fremdangaben', superseded_at = :t, superseded_by_id = id WHERE id = :id",
    "UPDATE reference_packages SET released_at = :t WHERE id = :id",
])
def test_released_row_refuses_foreign_or_late_decision_fields(pg, sql):
    package_id = _released(pg)
    _expect_db_refusal(pg, sql, {"t": "2026-11-30T00:00:00.000Z", "id": package_id})


def test_insert_as_released_is_refused(pg):
    package_id = _released(pg)
    _expect_db_refusal(pg, (
        "INSERT INTO reference_packages (id, package_id, package_version, format_version, canonical_payload_json, "
        "content_sha256, status, prepared_by, prepared_at, submitted_by, submitted_at, released_by, released_at, "
        "materialized_policy_id, created_at, updated_at) SELECT 'x-ins', 'eingeschleust', 9, format_version, "
        "canonical_payload_json, :h, 'RELEASED', prepared_by, prepared_at, prepared_by, :t, 'freigeber', :t, "
        "'op-h208', :t, :t FROM reference_packages WHERE id = :id"
    ), {"h": "b" * 64, "t": NOW, "id": package_id})


def test_release_by_alias_account_is_refused_in_the_database(pg):
    with pg() as db:
        package, _ = svc.import_draft(db, raw_text=_package_text(1), filename=None,
                                      actor=db.get(User, "vorbereiter"))
        svc.submit(db, package, db.get(User, "vorbereiter"))
        db.commit()
        package_id = package.id
    _expect_db_refusal(pg, (
        "UPDATE reference_packages SET status = 'RELEASED', released_by = 'alias', released_at = :t, "
        "materialized_policy_id = 'op-h208' WHERE id = :id"
    ), {"t": NOW, "id": package_id})
    with pg() as db:
        with pytest.raises(lc.ReferencePackageError) as excinfo:
            pkg = db.get(lc.ReferencePackage, package_id)
            svc.approve(db, pkg, db.get(User, "alias"), seen_sha256=pkg.content_sha256)
        assert excinfo.value.reason_code == "IC_FOUR_EYES_REQUIRED"
        db.rollback()


def test_parallel_decisions_are_serialised_unique_and_gapless(pg):
    with pg() as db:
        before = db.query(ReferencePackageDecision).count()
    first_holds_lock = threading.Event()
    results: dict[str, float] = {}
    errors: list[BaseException] = []

    def first() -> None:
        try:
            with pg() as db:
                svc.import_draft(db, raw_text=_package_text(1), filename=None, actor=db.get(User, "vorbereiter"))
                first_holds_lock.set()
                time.sleep(1.5)  # Sperre bewusst offen halten
                db.commit()
        except BaseException as exc:  # pragma: no cover
            errors.append(exc)
            first_holds_lock.set()

    def second() -> None:
        try:
            assert first_holds_lock.wait(timeout=30)
            with pg() as db:
                started = time.monotonic()
                svc.import_draft(db, raw_text=_package_text(1), filename=None, actor=db.get(User, "vorbereiter"))
                db.commit()
                results["waited"] = time.monotonic() - started
        except BaseException as exc:  # pragma: no cover
            errors.append(exc)

    threads = [threading.Thread(target=first), threading.Thread(target=second)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=90)
    assert not errors, errors
    assert results["waited"] >= 1.0, results  # der zweite Schreiber hat auf die Sperre gewartet
    with pg() as db:
        seqs = [r.seq for r in db.query(ReferencePackageDecision).order_by(ReferencePackageDecision.seq)]
        assert len(seqs) == before + 2
        assert seqs == list(range(1, len(seqs) + 1))
        assert svc.verify_decision_chain(db) == []
