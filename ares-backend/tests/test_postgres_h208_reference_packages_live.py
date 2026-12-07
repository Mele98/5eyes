"""H-208/H-210 live auf PostgreSQL (CI-Job ``postgres-rls``): Referenzpakete.

* Bestands-Upgrade (H-210 Pflichtfix 4): eine Datenbank auf der geteilten
  Revision ``a7c3e9f1d2b4`` mit Bestandszeilen erhaelt die Haertung ueber die
  Folgerevision ``e5f1a3c7d9b2`` (Spalte ``policy_line_id``, CHECK
  ``ck_reference_packages_state_fields``, Identitaetsfunktion, Guard auch fuer
  INSERT); Up/Down/Up, Bestand bleibt, Gegenmutation scheitert erst danach.
* Gegenmutationen direkt per SQL (C-H207-01/-03): nachtraegliche/zustands-
  fremde Entscheidungsangaben, Einfuegen als freigegeben, Freigabe durch ein
  zweites Konto derselben Person -- alles scheitert in der Datenbank.
* Vier Augen unter FORCE RLS (H-210 Pflichtfix 2): unprivilegierte App-Rolle
  (Startparameter jeder Verbindung, C-H254-01), ``users`` je Firma getrennt, Alias-Konto in Firma B
  (``tenant_id="t-b"``) zum Vorbereiter in Firma A: Service **und** Datenbank
  sperren; eine echte zweite Person gibt frei; die Firmentrennung bleibt
  danach unveraendert (keine fremden Konten sichtbar).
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
SHARED = "a7c3e9f1d2b4"  # geteilte H-206/H-207-Revision
HEAD = "e5f1a3c7d9b2"  # H-208/H-210-Folgerevision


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


def _guard_events(conn, schema: str) -> int:
    return conn.execute(text(
        "SELECT t.tgtype FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid JOIN pg_namespace n "
        "ON n.oid = c.relnamespace WHERE n.nspname = :s AND t.tgname = 'trg_reference_packages_guard'"),
        {"s": schema}).scalar()


_LATE_SUPERSEDE = "UPDATE reference_packages SET superseded_at = :t WHERE id = :id"


def test_existing_database_on_the_shared_revision_is_hardened_by_the_successor():
    pytest.importorskip("psycopg")
    from alembic import command

    admin, schema, scoped, engine = _schema_engine("h210mig")
    try:
        cfg = _alembic_cfg(scoped)
        command.upgrade(cfg, SHARED)
        with engine.begin() as conn:
            shared = _inventory(conn, schema)
            _raw_insert(conn, "tenants", id="t-a", display_name="t-a", slug="t-a")
            _raw_insert(conn, "users", id="vorbereiter", username="vorbereiter", tenant_id="t-a",
                        role="portfolio_management", email="v@synthetic.invalid")
            for pid in ("bestand-1", "bestand-2"):
                conn.execute(text(
                    "INSERT INTO reference_packages (id, package_id, package_version, format_version, "
                    "canonical_payload_json, content_sha256, status, prepared_by, prepared_at, submitted_by, "
                    "submitted_at, created_at, updated_at) VALUES (:id, :id, 1, 'ares-reference-package/1', '{}', "
                    ":h, 'SUBMITTED', 'vorbereiter', :n, 'vorbereiter', :n, :n, :n)"),
                    {"id": pid, "h": pid[-1] * 64, "n": NOW})
            # Gegenprobe: auf dem alten Stand laesst sich die Angabe noch einschleusen
            # (an einem Entwurf, der danach entfernt werden darf -- eine ungueltige
            # Bestandszeile wuerde das Upgrade bewusst stoppen: der CHECK prueft den
            # Bestand, manipulierte Zeilen werden nie still uebernommen).
            conn.execute(text(
                "INSERT INTO reference_packages (id, package_id, package_version, format_version, "
                "canonical_payload_json, content_sha256, status, prepared_by, prepared_at, created_at, updated_at) "
                "VALUES ('probe', 'probe', 1, 'x', '{}', :h, 'DRAFT', 'vorbereiter', :n, :n, :n)"),
                {"h": "c" * 64, "n": NOW})
            conn.execute(text(_LATE_SUPERSEDE), {"t": NOW, "id": "probe"})
            conn.execute(text("DELETE FROM reference_packages WHERE id = 'probe'"))
        assert shared["column"] == 0 and shared["checks"] == set()
        assert shared["functions"] == {"reference_packages_guard", "reference_package_decisions_immutable"}
        with engine.connect() as conn:
            rows_before = conn.execute(text("SELECT id, status FROM reference_packages ORDER BY id")).all()
            shared_events = _guard_events(conn, schema)

        command.upgrade(cfg, HEAD)
        with engine.connect() as conn:
            up = _inventory(conn, schema)
            assert _guard_events(conn, schema) != shared_events  # jetzt auch INSERT
            assert conn.execute(text("SELECT id, status FROM reference_packages ORDER BY id")).all() == rows_before
        assert up["column"] == 1 and up["checks"] == {"ck_reference_packages_state_fields"}
        assert up["functions"] == {"reference_packages_guard", "reference_package_decisions_immutable",
                                   "reference_packages_email_identity"}
        with pytest.raises(DBAPIError):
            with engine.begin() as conn:
                conn.execute(text(_LATE_SUPERSEDE), {"t": NOW, "id": "bestand-2"})

        command.downgrade(cfg, SHARED)
        with engine.connect() as conn:
            assert _inventory(conn, schema) == shared
            assert _guard_events(conn, schema) == shared_events
            assert conn.execute(text("SELECT id, status FROM reference_packages ORDER BY id")).all() == rows_before

        command.upgrade(cfg, HEAD)
        with engine.connect() as conn:
            assert _inventory(conn, schema) == up
        with pytest.raises(DBAPIError):
            with engine.begin() as conn:
                conn.execute(text(_LATE_SUPERSEDE), {"t": NOW, "id": "bestand-2"})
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


# --- H-210 Pflichtfix 2: Vier Augen unter FORCE RLS, Alias in einer anderen Firma ---
@pytest.fixture(scope="module")
def pg_rls():
    pytest.importorskip("psycopg")
    from alembic import command

    from services.postgres_rls import ensure_postgres_rls_policies

    admin, schema, scoped, engine = _schema_engine("h210rls")
    role = f"h210_app_{uuid.uuid4().hex[:8]}"
    ctx: dict = {}
    try:
        command.upgrade(_alembic_cfg(scoped), "head")
        with engine.begin() as conn:
            for tid in ("t-a", "t-b"):
                _raw_insert(conn, "tenants", id=tid, display_name=tid, slug=tid)
            _raw_insert(conn, "users", id="vorbereiter-a", username="vorbereiter-a", tenant_id="t-a",
                        role="portfolio_management", email="Anna.Muster+ic@synthetic.invalid")
            # zweites Konto derselben Person in einer anderen Firma
            _raw_insert(conn, "users", id="alias-b", username="alias-b", tenant_id="t-b",
                        role="portfolio_management", email="anna.muster@synthetic.invalid")
            _raw_insert(conn, "users", id="freigeber-b", username="freigeber-b", tenant_id="t-b",
                        role="portfolio_management", email="beat.beispiel@synthetic.invalid")
            conn.execute(text(
                "INSERT INTO optimizer_policies (id, policy_name, version, is_current, valid_from, optimizer_engine, "
                "max_real_estate_bps, max_alternatives_bps, min_liquidity_bps, allow_other_assets_for_goals, "
                "created_by, created_at, updated_at) VALUES ('op-h210', 'H210', 1, 0, '2026-01-01', 'goal_based_v1', "
                "2000, 1000, 0, 0, 'freigeber-b', :n, :n)"
            ), {"n": NOW})
            ensure_postgres_rls_policies(conn)
            forced = conn.execute(text(
                "SELECT c.relforcerowsecurity FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
                "WHERE n.nspname = :s AND c.relname = 'users'"), {"s": schema}).scalar()
            assert forced is True  # users steht unter FORCE ROW LEVEL SECURITY
            conn.execute(text(f"CREATE ROLE {_qi(role)} NOLOGIN NOSUPERUSER NOBYPASSRLS"))
            conn.execute(text(f"GRANT USAGE ON SCHEMA {_qi(schema)} TO {_qi(role)}"))
            conn.execute(text(f"GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA {_qi(schema)} TO {_qi(role)}"))
            conn.execute(text(f"GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA {_qi(schema)} TO {_qi(role)}"))
        ctx = {"engine": engine, "role": role, "schema": schema}
        yield ctx
    finally:
        if ctx.get("app_engine") is not None:
            ctx["app_engine"].dispose()
        _drop(admin, schema, engine)
        with create_engine(POSTGRES_URL, future=True).begin() as conn:
            conn.execute(text(f"DROP ROLE IF EXISTS {_qi(role)}"))


def _app_engine(ctx):
    """Eigene Engine der unprivilegierten App-Rolle (C-H254-01): die Rolle ist
    Startparameter jeder Verbindung (``connect_args``), nicht ein einmaliges
    ``SET ROLE``. Auch eine nach einem Commit neu aus dem Pool gezogene
    Verbindung laeuft deshalb nie als Tabellen-Owner."""
    if ctx.get("app_engine") is None:
        options = f"-csearch_path={ctx['schema']} -crole={ctx['role']}"
        ctx["app_engine"] = create_engine(POSTGRES_URL, future=True, connect_args={"options": options})
    return ctx["app_engine"]


def _assert_unprivileged(session, role: str) -> None:
    current, privileged = session.execute(text(
        "SELECT current_user, rolsuper OR rolbypassrls FROM pg_roles WHERE rolname = current_user")).one()
    assert (current, privileged) == (role, False), (current, privileged)


def _app_session(ctx, tenant: str):
    """Sitzung als unprivilegierte App-Rolle (Verbindungsrolle) im Firmenkontext."""
    from services.tenant_context import set_tenant_context

    session = sessionmaker(bind=_app_engine(ctx), expire_on_commit=False)()
    _assert_unprivileged(session, ctx["role"])
    set_tenant_context(session, tenant)
    # set_config ist transaktional: festschreiben, damit ein spaeteres Rollback
    # (erwartete Ablehnung) den Firmenkontext nicht zuruecknimmt. Der Kontext
    # wird je Transaktion neu gesetzt (tenant_context.after_begin); die Rolle
    # haengt an der Verbindung selbst.
    session.commit()
    _assert_unprivileged(session, ctx["role"])
    return session


def _close(session) -> None:
    from services.tenant_context import reset_tenant_context

    session.rollback()
    reset_tenant_context(session)
    session.commit()
    session.close()


def _visible_users(session) -> set[str]:
    return {r[0] for r in session.execute(text("SELECT id FROM users"))}


def test_alias_account_in_another_firm_is_refused_by_service_and_database_under_force_rls(pg_rls):
    db = _app_session(pg_rls, "t-a")
    try:
        assert db.execute(text("SELECT rolbypassrls OR rolsuper FROM pg_roles WHERE rolname = current_user")).scalar() is False
        package, _ = svc.import_draft(db, raw_text=_package_text(1), filename=None,
                                      actor=db.get(User, "vorbereiter-a"))
        svc.submit(db, package, db.get(User, "vorbereiter-a"))
        db.commit()
        package_id = package.id
    finally:
        _close(db)

    db = _app_session(pg_rls, "t-b")
    try:
        # Firmentrennung: Firma B sieht das Konto aus Firma A nicht.
        assert _visible_users(db) == {"alias-b", "freigeber-b"}
        pkg = db.get(lc.ReferencePackage, package_id)
        with pytest.raises(lc.ReferencePackageError) as excinfo:
            svc.approve(db, pkg, db.get(User, "alias-b"), seen_sha256=pkg.content_sha256)
        assert excinfo.value.reason_code == "IC_FOUR_EYES_REQUIRED"
        db.rollback()
        # die eng begrenzte Sicht ist danach wieder zu
        assert _visible_users(db) == {"alias-b", "freigeber-b"}
        assert db.execute(text("SELECT current_setting('app.rls_bypass', true)")).scalar() != "on"
    finally:
        _close(db)

    db = _app_session(pg_rls, "t-b")
    try:
        with pytest.raises(DBAPIError, match="Vier-Augen-Prinzip"):
            db.execute(text(
                "UPDATE reference_packages SET status = 'RELEASED', released_by = 'alias-b', released_at = :t, "
                "materialized_policy_id = 'op-h210' WHERE id = :id"), {"t": NOW, "id": package_id})
            db.flush()
        db.rollback()
        assert _visible_users(db) == {"alias-b", "freigeber-b"}
    finally:
        _close(db)

    db = _app_session(pg_rls, "t-b")
    try:
        pkg = db.get(lc.ReferencePackage, package_id)
        policy = svc.approve(db, pkg, db.get(User, "freigeber-b"), seen_sha256=pkg.content_sha256)
        db.commit()
        assert policy.policy_line_id
        assert db.get(lc.ReferencePackage, package_id).status == "RELEASED"
        assert _visible_users(db) == {"alias-b", "freigeber-b"}
        assert db.execute(text("SELECT current_setting('app.rls_bypass', true)")).scalar() != "on"
    finally:
        _close(db)


def test_identity_scope_is_transaction_local_and_never_outlives_its_query(pg_rls):
    """H-210 Pflichtfix 2 (Nachtrag H-211): der Bypass gilt nur in der Abfrage
    und nur transaktionslokal -- nach Erfolg exakt der vorherige Wert, nach
    einer Ausnahme spaetestens mit dem Rollback weg, nie auf Sitzungsebene."""
    guc = "SELECT current_setting('app.rls_bypass', true)"
    db = _app_session(pg_rls, "t-b")
    try:
        before = db.execute(text(guc)).scalar()
        with lc._cross_tenant_identity_scope(db):
            assert db.execute(text(guc)).scalar() == "on"
            assert "vorbereiter-a" in _visible_users(db)  # Konto der anderen Firma, nur hier
        assert db.execute(text(guc)).scalar() == before
        assert _visible_users(db) == {"alias-b", "freigeber-b"}

        with pytest.raises(DBAPIError):
            with lc._cross_tenant_identity_scope(db):
                db.execute(text("SELECT 1/0"))
        db.rollback()
        assert db.execute(text(guc)).scalar() != "on"
        assert _visible_users(db) == {"alias-b", "freigeber-b"}

        # transaktionslokal: auch ohne Wiederherstellung endet die Sicht mit der
        # Transaktion -- selbst bei COMMIT (eine Sitzungseinstellung ueberlebte ihn).
        db.execute(text("SELECT set_config('app.rls_bypass', 'off', false)"))
        db.commit()
        scope = lc._cross_tenant_identity_scope(db)
        scope.__enter__()  # absichtlich ohne __exit__
        assert db.execute(text(guc)).scalar() == "on"
        db.commit()
        assert db.execute(text(guc)).scalar() == "off"
        assert _visible_users(db) == {"alias-b", "freigeber-b"}
    finally:
        _close(db)


def test_pending_foreign_tenant_write_never_rides_the_identity_window(pg_rls):
    """H-212 C-H212-955-01: eine offene ORM-Aenderung fuer eine FREMDE Firma
    darf im Bypass-Fenster der Personenpruefung nicht (per Autoflush) mit
    durchrutschen. Sie wird vorher unter normaler RLS geschrieben und scheitert
    dort; danach ist nichts gespeichert und kein Bypass aktiv."""
    from types import SimpleNamespace

    db = _app_session(pg_rls, "t-b")
    try:
        approver = db.get(User, "freigeber-b")
        _ = approver.email  # eigenes Konto vor dem Test geladen
        db.add(User(id="eingeschleust-a", username="eingeschleust-a", tenant_id="t-a", role="admin",
                    password_hash="x", full_name="Fremdfirma (Test)", email="x@synthetic.invalid",
                    is_active=1, created_at=NOW, updated_at=NOW))
        package = SimpleNamespace(prepared_by="vorbereiter-a", submitted_by="vorbereiter-a")
        with pytest.raises(DBAPIError):
            lc._same_person_as_earlier_actor(db, approver, package)
        db.rollback()
        assert db.execute(text("SELECT current_setting('app.rls_bypass', true)")).scalar() != "on"
    finally:
        _close(db)
    with pg_rls["engine"].connect() as conn:  # Eigentuemer-Sicht: nichts gespeichert
        assert conn.execute(text("SELECT count(*) FROM users WHERE id = 'eingeschleust-a'")).scalar() == 0

    db = _app_session(pg_rls, "t-b")
    try:  # ohne offene Aenderung: Pruefung laeuft und erkennt die Person der anderen Firma
        package = SimpleNamespace(prepared_by="vorbereiter-a", submitted_by="vorbereiter-a")
        assert lc._same_person_as_earlier_actor(db, db.get(User, "alias-b"), package) is True
        assert lc._same_person_as_earlier_actor(db, db.get(User, "freigeber-b"), package) is False
        assert _visible_users(db) == {"alias-b", "freigeber-b"}
    finally:
        _close(db)


def test_pending_foreign_tenant_write_never_rides_the_sealing_compromise_window(pg_rls):
    """H-212 C-H212-955-01 (Versiegelungspfad p5): dieselbe Abschirmung."""
    import services.advisory_decision_envelope as ade

    db = _app_session(pg_rls, "t-b")
    try:
        db.add(User(id="eingeschleust-p5", username="eingeschleust-p5", tenant_id="t-a", role="admin",
                    password_hash="x", full_name="Fremdfirma (Test)", email="p5@synthetic.invalid",
                    is_active=1, created_at=NOW, updated_at=NOW))
        with pytest.raises(DBAPIError):
            ade._release_compromised(db, "gibt-es-nicht")
        db.rollback()
        assert db.execute(text("SELECT current_setting('app.rls_bypass', true)")).scalar() != "on"
        assert ade._release_compromised(db, "gibt-es-nicht") is False  # ohne offene Aenderung: laeuft
    finally:
        _close(db)
    with pg_rls["engine"].connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM users WHERE id = 'eingeschleust-p5'")).scalar() == 0


def test_preflight_lists_inconsistent_legacy_rows_and_the_upgrade_stays_fail_closed():
    """H-212 Betriebsauflage: der rein lesende Preflight nennt die zustandsfremde
    Altzeile mit ID; das Upgrade bricht dann ab (CHECK prueft den Bestand),
    der Bestand bleibt unveraendert -- erst nach Bereinigung laeuft es durch."""
    pytest.importorskip("psycopg")
    import importlib.util
    from pathlib import Path

    from alembic import command

    path = Path(__file__).resolve().parents[1] / "scripts" / "preflight_reference_packages.py"
    spec = importlib.util.spec_from_file_location("preflight_reference_packages", path)
    preflight = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(preflight)

    admin, schema, scoped, engine = _schema_engine("h212pre")
    try:
        cfg = _alembic_cfg(scoped)
        command.upgrade(cfg, SHARED)
        with engine.begin() as conn:
            _raw_insert(conn, "tenants", id="t-a", display_name="t-a", slug="t-a")
            _raw_insert(conn, "users", id="vorbereiter", username="vorbereiter", tenant_id="t-a",
                        role="portfolio_management", email="v@synthetic.invalid")
            conn.execute(text(
                "INSERT INTO reference_packages (id, package_id, package_version, format_version, "
                "canonical_payload_json, content_sha256, status, prepared_by, prepared_at, created_at, updated_at) "
                "VALUES ('alt-1', 'alt-1', 1, 'x', '{}', :h, 'DRAFT', 'vorbereiter', :n, :n, :n)"),
                {"h": "d" * 64, "n": NOW})
            conn.execute(text(_LATE_SUPERSEDE), {"t": NOW, "id": "alt-1"})  # zustandsfremd
        rows = preflight._postgres(POSTGRES_URL, schema)
        assert rows == [("alt-1", "alt-1", 1, "DRAFT")]
        assert preflight.report(rows) == 2
        with pytest.raises(Exception):
            command.upgrade(cfg, HEAD)
        with engine.connect() as conn:
            assert conn.execute(text("SELECT superseded_at FROM reference_packages WHERE id = 'alt-1'")).scalar() == NOW
            assert conn.execute(text("SELECT version_num FROM alembic_version")).scalar() == SHARED
        # Entscheidungsangaben bleiben auch fuer den Betrieb unveraenderlich (Guard) ...
        with pytest.raises(DBAPIError, match="unveraenderlich"):
            with engine.begin() as conn:
                conn.execute(text("UPDATE reference_packages SET superseded_at = NULL WHERE id = 'alt-1'"))
        # ... freigegebener Weg fuer einen zustandsfremden ENTWURF: entfernen (danach neu importieren)
        with engine.begin() as conn:
            conn.execute(text("DELETE FROM reference_packages WHERE id = 'alt-1'"))
        assert preflight._postgres(POSTGRES_URL, schema) == []
        command.upgrade(cfg, HEAD)
        with engine.connect() as conn:
            assert conn.execute(text("SELECT version_num FROM alembic_version")).scalar() == HEAD
    finally:
        _drop(admin, schema, engine)
