"""Codex H-297b F5 (zu H-291 3.1) live auf PostgreSQL: Produktfreigabe-Gate und
wesentliche Produktaenderung laufen nie verschraenkt (CI-Job ``postgres-rls``).

Echte Migrationskette bis Head, App-Rolle ohne Superuser/BYPASSRLS, zwei echte
Transaktionen:

* Ein Kanal haelt das Gate (FOR SHARE + geteilte Advisory-Sperre) offen: die
  Aenderung (``_lock_product_for_change``: Advisory exklusiv + FOR UPDATE)
  wartet, bis der Kanal committet; danach sperrt jeder neue Kanal typisiert.
* Eine laufende Aenderung (Sperre gehalten, noch nicht committet): das Gate
  wartet und sieht nach dem Commit die Sperre -- nie die halbe Aenderung.
* Plattformprodukt (``tenant_id`` NULL): FOR SHARE trifft die Zeile unter RLS
  nicht; die Advisory-Sperre erzwingt die Reihenfolge trotzdem.
* Gegenprobe: ohne Gate im offenen Kanal wartet die Aenderung nicht.

Ohne ``POSTGRES_TEST_DATABASE_URL`` uebersprungen. Fiktive Testwerte.
"""
from __future__ import annotations

import itertools
import threading
import uuid

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker

import main as _model_registry  # noqa: F401
from core.reason_codes import DomainError, ReasonCode
from models.mandates import Mandate
from models.product_eligibility import ProductEligibilityRule, ProductEligibilityRuleSet
from models.review import Product, RecommendationPosition, RecommendationRun
from tests.test_postgres_mandate_evidence_tenant_boundary_live import (  # noqa: F401
    POSTGRES_URL, _alembic_cfg, _mandate, _qi, _scoped_url, pytestmark,
)
from tests.test_tenant_database_boundary import _raw_insert

NOW = "2026-12-01T00:00:00.000000Z"
CODE = ReasonCode.PRODUCT_DATA_REAPPROVAL_REQUIRED.value
# Die Datenbank lebt je Modul: jedes Regelset eine eigene Version derselben
# Linie (ux_product_eligibility_rule_sets_lineage_*).
_RULE_SET_VERSIONS = itertools.count(1)


@pytest.fixture(scope="module")
def pg():
    pytest.importorskip("psycopg")
    from alembic import command

    from services.postgres_rls import ensure_postgres_rls_policies
    from services.tenant_context import attach_tenant_context_reset

    token = uuid.uuid4().hex[:12]
    schema, role, password = f"h297b_{token}", f"h297b_app_{token}", f"pw_{token}"
    admin = create_engine(POSTGRES_URL, future=True)
    with admin.begin() as conn:
        conn.execute(text(f"CREATE SCHEMA {_qi(schema)}"))
    scoped = _scoped_url(POSTGRES_URL, schema)
    owner = create_engine(scoped, future=True)
    app = None
    try:
        command.upgrade(_alembic_cfg(scoped), "head")
        with owner.begin() as conn:
            _raw_insert(conn, "tenants", id="t-a", display_name="t-a", slug="t-a")
            for uid in ("adv", "adv2"):
                _raw_insert(conn, "users", id=uid, username=uid, tenant_id="t-a")
            _raw_insert(conn, "clients", id="c-a", client_number="c-a", tenant_id="t-a")
            _mandate(conn, "m-a", "c-a", "t-a")
            conn.execute(text(
                "INSERT INTO optimizer_policies (id, policy_name, version, is_current, valid_from, optimizer_engine, "
                "max_real_estate_bps, max_alternatives_bps, min_liquidity_bps, allow_other_assets_for_goals, "
                "created_by, created_at, updated_at) VALUES ('op-h', 'H', 1, 1, '2026-01-01', 'goal_based_v1', "
                "10000, 10000, 0, 0, 'adv', :n, :n)"
            ), {"n": NOW})
            ensure_postgres_rls_policies(conn)
            conn.execute(text(f"CREATE ROLE {_qi(role)} LOGIN NOSUPERUSER NOBYPASSRLS PASSWORD '{password}'"))
            conn.execute(text(f"GRANT USAGE ON SCHEMA {_qi(schema)} TO {_qi(role)}"))
            conn.execute(text(
                f"GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA {_qi(schema)} TO {_qi(role)}"
            ))
        app_url = make_url(scoped).set(username=role, password=password).render_as_string(hide_password=False)
        app = create_engine(app_url, future=True, pool_size=4, max_overflow=0)
        attach_tenant_context_reset(app)
        yield {"app": app, "owner": owner}
    finally:
        if app is not None:
            app.dispose()
        owner.dispose()
        with admin.begin() as conn:
            conn.execute(text(f"DROP SCHEMA IF EXISTS {_qi(schema)} CASCADE"))
            conn.execute(text(f"DROP ROLE IF EXISTS {_qi(role)}"))
        admin.dispose()


def _session(ctx, tenant, engine="app"):
    from services.tenant_context import set_tenant_context

    session = sessionmaker(bind=ctx[engine], expire_on_commit=False)()
    set_tenant_context(session, tenant)
    return session


def _approved_product(ctx, *, tenant_id):
    """Produkt mit freigegebener exakter Eignungsregel (Owner-Seed) und einem
    Lauf des Mandats m-a, der es empfiehlt."""
    pid = f"p-{uuid.uuid4().hex[:8]}"
    scope = "tenant" if tenant_id else "global"
    with sessionmaker(bind=ctx["owner"])() as db:
        db.add(Product(id=pid, tenant_id=tenant_id, product_name=pid, provider="Synthetisch", product_type="Fonds",
                       asset_class="Aktien", sub_asset_class="Aktien Schweiz", currency="CHF", ter_bps=25,
                       is_active=1, created_at=NOW, updated_at=NOW))
        db.flush()
        rule_set = ProductEligibilityRuleSet(
            id=f"rs-{pid}", tenant_scope=scope, tenant_id=tenant_id, jurisdiction="CH", status="approved",
            valid_from=NOW, created_by="adv", approved_by="adv2", approved_at=NOW, rule_set_hash="0" * 64,
            version=next(_RULE_SET_VERSIONS), created_at=NOW, updated_at=NOW)
        db.add(rule_set)
        db.flush()
        db.add(ProductEligibilityRule(
            id=f"r-{pid}", rule_set_id=rule_set.id, product_id=pid, tenant_scope=scope, tenant_id=tenant_id,
            jurisdiction="CH", service_modes_json='["investment_advice"]', profile_from=1, profile_to=7,
            valid_from=NOW, status="approved", created_by="adv", approved_by="adv2", approved_at=NOW,
            approval_mode="four_eyes", rule_hash="0" * 64, created_at=NOW, updated_at=NOW))
        db.commit()
    run_id = f"run-{pid}"
    with _session(ctx, "t-a") as db:
        db.add(RecommendationRun(id=run_id, mandate_id="m-a", client_id="c-a", policy_id="op-h",
                                 run_type="Optimizer", result_status="Draft", created_by="adv",
                                 created_at=NOW, updated_at=NOW))
        db.flush()
        db.add(RecommendationPosition(id=uuid.uuid4().hex, run_id=run_id, product_id=pid,
                                      target_weight_bps=10_000, created_at=NOW, updated_at=NOW))
        db.commit()
    return pid, run_id


def _gate(db, run_id):
    from services.recommendation_release_gate import _assert_product_data_release

    _assert_product_data_release(db, db.get(Mandate, "m-a"), [run_id], channel="advisory_pdf")


def _change(ctx, pid, engine, tenant, started, finished, errors):
    """Wesentliche Aenderung wie PUT /products: Sperre, Waehrung, Aussetzung."""
    import routers.review as review
    from services.product_eligibility import suspend_rules_for_material_change

    try:
        with _session(ctx, tenant, engine) as other:
            product = other.get(Product, pid)
            started.set()
            review._lock_product_for_change(other, product)
            product.currency = "EUR"
            assert suspend_rules_for_material_change(other, product)
            other.commit()
    except Exception as exc:  # noqa: BLE001 - im Hauptthread ausgewertet
        errors.append(exc)
    finally:
        finished.set()


@pytest.mark.parametrize("product_tenant,changer_engine,changer_tenant", [
    ("t-a", "app", "t-a"),   # Tenant-Produkt: FOR SHARE/FOR UPDATE + Advisory-Sperre
    (None, "owner", None),    # Plattformprodukt: unter RLS nur die Advisory-Sperre
])
def test_change_waits_for_the_open_channel_and_then_blocks_new_channels(pg, product_tenant, changer_engine,
                                                                        changer_tenant):
    pid, run_id = _approved_product(pg, tenant_id=product_tenant)
    started, finished, errors = threading.Event(), threading.Event(), []
    with _session(pg, "t-a") as channel:
        _gate(channel, run_id)  # Kanal offen: Sperren gehalten
        worker = threading.Thread(target=_change, args=(pg, pid, changer_engine, changer_tenant,
                                                        started, finished, errors))
        worker.start()
        assert started.wait(20)
        assert not finished.wait(2), "Aenderung lief trotz offenem Kanal durch"
        assert channel.execute(text("SELECT currency FROM products WHERE id = :p"), {"p": pid}).scalar_one() == "CHF"
        channel.commit()
    worker.join(30)
    assert finished.is_set() and not errors, errors
    with _session(pg, "t-a") as db, pytest.raises(DomainError) as exc:
        _gate(db, run_id)
    assert exc.value.reason_code == CODE and exc.value.extra["product_ids"] == [pid]


def test_channel_waits_for_a_running_change_and_sees_the_lock(pg):
    import routers.review as review
    from services.product_eligibility import suspend_rules_for_material_change

    pid, run_id = _approved_product(pg, tenant_id="t-a")
    started, finished, outcome = threading.Event(), threading.Event(), []

    def channel():
        try:
            with _session(pg, "t-a") as db:
                started.set()
                _gate(db, run_id)
                outcome.append("frei")
        except DomainError as exc:
            outcome.append(exc.reason_code)
        except Exception as exc:  # noqa: BLE001
            outcome.append(repr(exc))
        finally:
            finished.set()

    with _session(pg, "t-a") as changing:
        product = changing.get(Product, pid)
        review._lock_product_for_change(changing, product)
        product.currency = "EUR"
        suspend_rules_for_material_change(changing, product)
        changing.flush()
        worker = threading.Thread(target=channel)
        worker.start()
        assert started.wait(20)
        assert not finished.wait(2), "Gate lief an der laufenden Aenderung vorbei"
        changing.commit()
    worker.join(30)
    assert outcome == [CODE], outcome


def test_negative_control_without_the_gate_the_change_does_not_wait(pg):
    """Ohne Gate im offenen Kanal (nur Lesen) wartet die Aenderung nicht: es
    sind die Sperren des Gates, die die Reihenfolge erzwingen."""
    pid, _run_id = _approved_product(pg, tenant_id="t-a")
    started, finished, errors = threading.Event(), threading.Event(), []
    with _session(pg, "t-a") as channel:
        assert channel.execute(text("SELECT currency FROM products WHERE id = :p"), {"p": pid}).scalar_one() == "CHF"
        worker = threading.Thread(target=_change, args=(pg, pid, "app", "t-a", started, finished, errors))
        worker.start()
        assert started.wait(20)
        assert finished.wait(20), "Gegenprobe: ohne Gate haette die Aenderung nicht warten duerfen"
        channel.rollback()
    worker.join(30)
    assert not errors, errors
