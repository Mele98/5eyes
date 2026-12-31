"""Codex H-297 C297-01 (Release-Blocker, zu H-291 3.1): der offene Pruefstatus
der Produktdaten liegt AM Produkt und seiner wesentlichen Version.

(a) Vorher wurde bei einer wesentlichen Aenderung nur eine EXAKTE Regel des
    Produkts ausgesetzt. Ein Produkt, das nur ueber eine Selektor-/Gruppenregel
    zugelassen ist, blieb nach der Aenderung nutzbar. Jetzt: neue offene
    Version am Produkt -> gesperrt in jedem Kanal, bis eine zweite Person genau
    diese Version freigibt; unveraenderte Produkte derselben Regel bleiben
    nutzbar (kein firmenweiter Stopp).
(b) Ein versiegelter historischer Entscheid wird nicht veraendert: das
    unveraenderte Archivexemplar bleibt byte-identisch abrufbar. Neue Drucke aus
    aktuellen Daten, Signatur, Publikation und Handoff verwenden den alten
    Entscheid nicht als aktuelle Freigabe.
(c) Gate und alle ausgegebenen Werte gehoeren zu DERSELBEN freigegebenen
    Version: eine Aenderung ueber eine zweite Verbindung zwischen Pruefung und
    Lesen sperrt die Ausgabe.

Alle Namen und Werte sind fiktive Testwerte.
"""
from __future__ import annotations

import base64
import hashlib

import pytest

from core.reason_codes import DomainError, ReasonCode
from models.product_eligibility import ProductEligibilityRule
from models.review import ContractDocument, Product, RecommendationPosition
from tests.test_ccx_p1_snapshot_hash import session_factory  # noqa: F401
from tests.test_ccx_p4_allocation_publish import _finalized, _published, _second_approver
from tests.test_finalize_mandate_lock import _FakeRequest
from tests.test_h12_ccx_hygiene import _user
from tests.test_h291_product_data_reapproval import CHANNELS, _change_product_of_run, _gate
from tests.test_rol_b_role_followups import elig  # noqa: F401 -- Fixture
from tests.test_product_eligibility_governance_fix import (  # noqa: F401 -- Fixture
    _approved_set,
    _product,
    _selector_rule,
    sf,
)

CODE = ReasonCode.PRODUCT_DATA_REAPPROVAL_REQUIRED.value
STALE = ReasonCode.PRODUCT_DATA_CHANGED_AFTER_CALCULATION.value


def _allowed(db, product) -> bool:
    from services.product_eligibility import is_eligible_candidate

    return is_eligible_candidate(db, product, service_mode="investment_advice", score_bucket=5,
                                 tenant_id=None, jurisdiction="CH")


# ------------------------------------------------------------ (a) Selektor
def test_selector_only_product_is_suspended_and_the_control_stays_usable(sf):
    from services.product_eligibility import suspend_rules_for_material_change

    with sf() as db:
        changed, control = _product(db, "h297-sel-a"), _product(db, "h297-sel-b")
        _selector_rule(db, _approved_set(db), '{"asset_class":"Aktien"}')
        assert _allowed(db, changed) and _allowed(db, control)
        changed.ter_bps += 1
        assert suspend_rules_for_material_change(db, changed, changed_by="user-a") == []  # keine exakte Regel
        db.flush()
        assert (changed.product_data_version, changed.product_data_approved_version) == (1, None)
        assert not _allowed(db, changed)
        assert _allowed(db, control) and control.product_data_version is None


def test_selector_only_version_needs_a_second_person_and_exactly_the_seen_version(sf):
    from services.product_eligibility import suspend_rules_for_material_change
    from services.product_eligibility_governance import (
        ProductDataVersionMismatch,
        RuleApprovalConflict,
        approve_product_data_version,
    )

    with sf() as db:
        changed = _product(db, "h297-sel-c")
        _selector_rule(db, _approved_set(db), '{"asset_class":"Aktien"}')
        changed.ter_bps += 1
        suspend_rules_for_material_change(db, changed, changed_by="user-a")
        changed.ter_bps += 1  # zweite Aenderung vor der Freigabe -> Version 2
        suspend_rules_for_material_change(db, changed, changed_by="user-a")
        with pytest.raises(RuleApprovalConflict, match="Vier-Augen"):
            approve_product_data_version(db, changed, approver_id="user-a", tenant_id=None, seen_version=2)
        with pytest.raises(ProductDataVersionMismatch):  # gesehen war Version 1
            approve_product_data_version(db, changed, approver_id="user-b", tenant_id=None, seen_version=1)
        assert not _allowed(db, changed)
        assert approve_product_data_version(
            db, changed, approver_id="user-b", tenant_id=None, seen_version=2) == "four_eyes"
        db.flush()
        assert _allowed(db, changed)
        with pytest.raises(RuleApprovalConflict, match="Keine offene"):
            approve_product_data_version(db, changed, approver_id="user-b", tenant_id=None, seen_version=2)


def test_every_channel_blocks_a_product_with_an_open_version_without_any_rule_suspension(session_factory):
    """Gate-Sicht: der Status am Produkt allein sperrt (wie bei Zulassung nur
    ueber eine Selektorregel, wo keine exakte Regel ausgesetzt wird)."""
    from services.product_eligibility_governance import mark_product_data_changed

    advisor_id, mid, _aid, run_id = _finalized(session_factory, "h297-gate")
    with session_factory() as db:
        pid = db.query(RecommendationPosition.product_id).filter_by(run_id=run_id).first()[0]
        mark_product_data_changed(db.get(Product, pid), now="2999-01-01T00:00:00+00:00", changed_by=advisor_id)
        db.commit()
        assert not any(r.valid_to for r in db.query(ProductEligibilityRule).filter_by(product_id=pid))
    for channel, with_run in CHANNELS:
        with pytest.raises(DomainError) as exc:
            _gate(session_factory, mid, channel, run_id if with_run else None)
        assert exc.value.reason_code == CODE and exc.value.extra["product_ids"] == [pid], channel


def test_router_approves_a_selector_only_product_version(sf):
    """Weg zur Freigabe ohne eigene Regel: der Router nimmt die gesehene
    Version (Pflicht) und prueft Vier Augen gegen die aendernde Person."""
    from fastapi import HTTPException

    import routers.review as review
    from schemas.review import ProductEligibilityApprovalRequest

    with sf() as db:
        changed = _product(db, "h297-sel-api", tenant_id=None)
        changed.product_data_version, changed.product_data_changed_by = 1, "user-a"
        db.commit()  # die Freigabe rollt bei einem Fehler zurueck

        class _Approver:
            id, role, full_name, email = "user-b", "admin", "Zweite Person", "b@example.invalid"

        with pytest.raises(DomainError) as missing:
            review._approve_pending_product_data(db, changed, ProductEligibilityApprovalRequest(), _Approver(),
                                                 None, False)
        assert missing.value.reason_code == ReasonCode.PRODUCT_ELIGIBILITY_SEEN_VERSION_REQUIRED.value
        with pytest.raises(DomainError) as stale_seen:
            review._approve_pending_product_data(
                db, changed, ProductEligibilityApprovalRequest(seen_product_data_version=2), _Approver(), None, False)
        assert stale_seen.value.reason_code == ReasonCode.PRODUCT_ELIGIBILITY_SEEN_VERSION_MISMATCH.value
        changed = db.get(Product, "h297-sel-api")

        class _Changer(_Approver):
            id = "user-a"

        with pytest.raises(HTTPException) as own:
            review._approve_pending_product_data(
                db, changed, ProductEligibilityApprovalRequest(seen_product_data_version=1), _Changer(), None, False)
        assert own.value.status_code == 409
        resp = review._approve_pending_product_data(
            db, db.get(Product, "h297-sel-api"), ProductEligibilityApprovalRequest(seen_product_data_version=1),
            _Approver(), None, False)
        assert resp.approved_rule_ids == [] and resp.approval_mode == "four_eyes"
        assert db.get(Product, "h297-sel-api").product_data_approved_version == 1


VERSION_COLUMNS = ("product_data_version", "product_data_approved_version", "product_data_changed_at",
                   "product_data_changed_by")


def test_migration_adds_the_version_and_refuses_a_downgrade_with_an_open_version(tmp_path, monkeypatch):
    """Alembic d7a1c4e9b2f6: genau ein Kopf; Upgrade/Downgrade/Upgrade; ein
    Downgrade mit offener Version bricht ohne Datenverlust ab (sonst waere das
    Produkt danach wieder nutzbar); ORM und SQLite-Laufzeitpatch identisch."""
    import sqlite3

    from alembic import command
    from alembic.script import ScriptDirectory
    from sqlalchemy import create_engine

    import database as db_module
    from tests.h10_support import alembic_cfg

    script = ScriptDirectory.from_config(alembic_cfg("sqlite://"))
    assert script.get_heads() == ["d9e4b7a2c6f1"]  # R5 sqlock Trigger-Generation hinter int4d: D1-6 NAV-Historie hinter fee6d Lauf-Gebuehrenherkunft hinter w41b Beobachtungsstatus hinter D1-12 Handelskalender je Jahresrendite hinter H-328 Tageskurs-Herkunft hinter H-314 W4-1 Produkt-Beta hinter W4-4 Planungsstandard Lebensdauer hinter H-316 Seitengebuehren hinter R-00d Fehlbetrags-Snapshot hinter H-297
    previous = script.get_revision("d7a1c4e9b2f6").down_revision
    path = tmp_path / "h297.db"
    cfg = alembic_cfg(f"sqlite:///{path}")

    def columns():
        with sqlite3.connect(path) as conn:
            return {r[1]: r for r in conn.execute("PRAGMA table_info(products)")}

    command.upgrade(cfg, "head")
    cols = columns()
    assert set(VERSION_COLUMNS) <= set(cols)
    required = [name for name, row in cols.items() if row[3] and row[4] is None and not row[5]]
    with sqlite3.connect(path) as conn:
        conn.execute(
            f"INSERT INTO products (id, {', '.join(required)}, product_data_version) "
            f"VALUES ('h297-mig', {', '.join('?' for _ in required)}, 1)", ["x"] * len(required))
    with pytest.raises(Exception, match="Downgrade abgebrochen"):
        command.downgrade(cfg, previous)
    assert set(VERSION_COLUMNS) <= set(columns())
    with sqlite3.connect(path) as conn:
        assert conn.execute("SELECT product_data_version FROM products WHERE id='h297-mig'").fetchone() == (1,)
        conn.execute("UPDATE products SET product_data_approved_version = 1 WHERE id='h297-mig'")
    command.downgrade(cfg, previous)
    assert not set(VERSION_COLUMNS) & set(columns())
    command.upgrade(cfg, "head")
    assert set(VERSION_COLUMNS) <= set(columns())

    assert set(VERSION_COLUMNS) <= {c.name for c in Product.__table__.columns}
    patched = tmp_path / "patched.db"
    db_module.bootstrap_sqlite_schema(db_path=patched, schema_path=db_module.resolve_schema_path())
    with sqlite3.connect(patched) as conn:
        for name in VERSION_COLUMNS:
            if name in {r[1] for r in conn.execute("PRAGMA table_info(products)")}:
                conn.execute(f"ALTER TABLE products DROP COLUMN {name}")
    engine = create_engine(f"sqlite:///{patched}")
    monkeypatch.setattr(db_module, "engine", engine)
    db_module.ensure_runtime_columns()
    engine.dispose()
    with sqlite3.connect(patched) as conn:
        assert set(VERSION_COLUMNS) <= {r[1] for r in conn.execute("PRAGMA table_info(products)")}


# ------------------------------------------- (b) Archivbytes vs. neue Nutzung
def _archived_copy(session_factory, mid, advisor_id):
    import routers.review as review

    with session_factory() as db:
        doc = (db.query(ContractDocument).filter(ContractDocument.mandate_id == mid,
                                                  ContractDocument.pdf_base64.isnot(None))
               .order_by(ContractDocument.created_at.desc()).first())
        assert doc is not None
        resp = review.get_document_pdf(mid, doc.id, db=db, current_user=_user(db, advisor_id))
        return doc.id, hashlib.sha256(resp.body).hexdigest(), hashlib.sha256(
            base64.b64decode(doc.pdf_base64)).hexdigest()


def test_unchanged_archive_bytes_stay_available_while_new_customer_use_is_blocked(session_factory):
    import routers.pdf_reports as pdf
    from services.recommendation_release_gate import CHANNEL_PUBLICATION

    advisor_id, _approver, mid, _aid, run_id, _decision = _published(session_factory, "h297-arch")
    with session_factory() as db:
        pdf.get_portfolio_pdf(mandate_id=mid, request=_FakeRequest(), db=db, current_user=_user(db, advisor_id))
    doc_id, served, stored = _archived_copy(session_factory, mid, advisor_id)
    assert served == stored

    pid, changes = _change_product_of_run(session_factory, run_id, advisor_id, ter_bps=61)
    assert changes == ["ter_bps"]
    # offen: Archivexemplar unveraendert, neue Nutzung gesperrt
    assert _archived_copy(session_factory, mid, advisor_id) == (doc_id, served, stored)
    with session_factory() as db:
        with pytest.raises(DomainError) as exc:
            pdf.get_portfolio_pdf(mandate_id=mid, request=_FakeRequest(), db=db, current_user=_user(db, advisor_id))
    assert exc.value.reason_code == CODE

    # freigegeben: der alte Entscheid ist keine aktuelle Freigabe (veraltet)
    from tests.test_h297b_finalized_run_stale import _approve_draft

    _approve_draft(session_factory, pid, _second_approver(session_factory, advisor_id))
    assert _archived_copy(session_factory, mid, advisor_id) == (doc_id, served, stored)
    with session_factory() as db:
        with pytest.raises(DomainError) as exc:
            pdf.get_portfolio_pdf(mandate_id=mid, request=_FakeRequest(), db=db, current_user=_user(db, advisor_id))
    assert exc.value.reason_code == STALE
    for channel, with_run in (*CHANNELS, (CHANNEL_PUBLICATION, True)):
        with pytest.raises(DomainError) as exc:
            _gate(session_factory, mid, channel, run_id if with_run else None)
        assert exc.value.reason_code == STALE, channel
    with session_factory() as db:
        assert db.query(ContractDocument).filter(ContractDocument.mandate_id == mid,
                                                 ContractDocument.pdf_base64.isnot(None)).count() == 1


def test_released_selector_only_change_after_calculation_makes_the_old_decision_stale(session_factory):
    """(b) ohne exakte Regel: auch nach der Freigabe der neuen Version ist ein
    vorher berechneter Entscheid keine aktuelle Freigabe (Zeitpunkt der
    Aenderung am Produkt, ``product_data_changed_at``)."""
    from datetime import datetime, timezone

    from services.product_eligibility_governance import mark_product_data_changed

    advisor_id, mid, _aid, run_id = _finalized(session_factory, "h297-sel-stale")
    with session_factory() as db:
        pid = db.query(RecommendationPosition.product_id).filter_by(run_id=run_id).first()[0]
        product = db.get(Product, pid)
        mark_product_data_changed(product, now=datetime.now(timezone.utc).isoformat(), changed_by=advisor_id)
        product.product_data_approved_version = product.product_data_version  # zweite Person hat freigegeben
        db.commit()
        assert not any(r.valid_to for r in db.query(ProductEligibilityRule).filter_by(product_id=pid))
    for channel, with_run in CHANNELS:
        with pytest.raises(DomainError) as exc:
            _gate(session_factory, mid, channel, run_id if with_run else None)
        assert exc.value.reason_code == STALE and exc.value.extra["product_ids"] == [pid], channel


def test_reviewer_api_lists_and_approves_a_selector_only_product(elig):
    """Ende-zu-Ende ueber die API: das Produkt ohne eigene Regel erscheint in
    der Freigabeliste (mit offener Version) und wird als zweite Person mit
    genau dieser Version freigegeben."""
    from datetime import datetime, timezone

    from tests.test_rol_b_role_followups import USERS, _h

    factory, api = elig
    changer = USERS["admin"][0]
    now = datetime.now(timezone.utc).isoformat()
    with factory() as db:
        db.add(Product(id="h297-api-sel", product_name="Selektorfonds H297 Fiktiv", product_type="Fonds",
                       asset_class="Aktien", currency="CHF", ter_bps=21, is_active=1, tenant_id="f-a",
                       jurisdiction="CH", created_at=now, updated_at=now, product_data_version=1,
                       product_data_changed_at=now, product_data_changed_by=changer))
        db.commit()
    listed = api.get("/products/eligibility-drafts", headers=_h("reviewer"))
    assert listed.status_code == 200, listed.text
    (item,) = [d for d in listed.json()["drafts"] if d["product_id"] == "h297-api-sel"]
    assert (item["rule_ids"], item["product_data_version"]) == ([], 1)
    assert item["authored_by_names"] == [f"Testperson {changer}"]
    own = api.post("/products/h297-api-sel/eligibility-rule/approve", headers=_h("admin"),
                   json={"seen_rules": [], "seen_product_data_version": 1})
    assert own.status_code == 409, own.text
    resp = api.post("/products/h297-api-sel/eligibility-rule/approve", headers=_h("reviewer"),
                    json={"seen_rules": [], "seen_product_data_version": 1})
    assert resp.status_code == 200, resp.text
    with factory() as db:
        assert db.get(Product, "h297-api-sel").product_data_approved_version == 1
    listed = api.get("/products/eligibility-drafts", headers=_h("reviewer")).json()["drafts"]
    assert not [d for d in listed if d["product_id"] == "h297-api-sel"]


# ------------------------------- (c) Aenderung zwischen Pruefung und Lesen
def _change_during_read(monkeypatch, module, name, session_factory, run_id, advisor_id, *, approve=False, **values):
    original = getattr(module, name)

    def _read(*args, **kwargs):
        # zweite Verbindung: die Aenderung wird committet, NACHDEM das Vorgate
        # geprueft hat und BEVOR die Ausgabe ihre Werte liest
        pid, _changes = _change_product_of_run(session_factory, run_id, advisor_id, **values)
        if approve:
            from tests.test_h297b_finalized_run_stale import _approve_draft

            _approve_draft(session_factory, pid, _second_approver(session_factory, advisor_id))
        return original(*args, **kwargs)

    monkeypatch.setattr(module, name, _read)


@pytest.mark.parametrize("approve,code", [(False, CODE), (True, STALE)])
def test_material_change_between_gate_and_read_blocks_the_react_report(session_factory, monkeypatch, approve, code):
    import routers.allocation as allocation

    advisor_id, _approver, mid, _aid, run_id, _decision = _published(session_factory, f"h297-react-{approve}")
    _change_during_read(monkeypatch, allocation, "cached_compute_advisory_report", session_factory, run_id,
                        advisor_id, approve=approve, ter_bps=62)
    with session_factory() as db:
        with pytest.raises(DomainError) as exc:
            allocation.get_advisory_report(mid, db=db, current_user=_user(db, advisor_id))
    assert exc.value.reason_code == code, exc.value.as_detail()


def test_material_change_between_gate_and_read_blocks_the_pdf_and_its_archive(session_factory, monkeypatch):
    import routers.pdf_reports as pdf

    advisor_id, _approver, mid, _aid, run_id, _decision = _published(session_factory, "h297-pdf-race")
    _change_during_read(monkeypatch, pdf, "_build_portfolio_data", session_factory, run_id, advisor_id,
                        approve=True, ter_bps=63)
    with session_factory() as db:
        with pytest.raises(DomainError) as exc:
            pdf.get_portfolio_pdf(mandate_id=mid, request=_FakeRequest(), db=db, current_user=_user(db, advisor_id))
    assert exc.value.reason_code == STALE
    with session_factory() as db:
        assert db.query(ContractDocument).filter(ContractDocument.mandate_id == mid,
                                                 ContractDocument.pdf_base64.isnot(None)).count() == 0


@pytest.mark.parametrize("approve,code", [(False, CODE), (True, STALE)])
def test_material_change_between_gate_and_read_blocks_a_pdf_without_archive(session_factory, monkeypatch,
                                                                              approve, code):
    """assetallocation.pdf legt kein Archivexemplar ab: nur die erneute
    Pruefung vor der Auslieferung faengt die Aenderung."""
    import routers.pdf_reports as pdf

    advisor_id, _approver, mid, _aid, run_id, _decision = _published(session_factory, f"h297-aa-{approve}")
    _change_during_read(monkeypatch, pdf, "_build_anlagestrategie_data", session_factory, run_id, advisor_id,
                        approve=approve, ter_bps=64)
    with session_factory() as db:
        with pytest.raises(DomainError) as exc:
            pdf.get_assetallocation_pdf(mandate_id=mid, db=db, current_user=_user(db, advisor_id),
                                        expected_allocation_id=None)
    assert exc.value.reason_code == code, exc.value.as_detail()


def test_non_material_change_between_gate_and_read_still_delivers(session_factory, monkeypatch):
    """Kontrolle: nur wesentliche Aenderungen sperren."""
    import routers.allocation as allocation

    advisor_id, _approver, mid, _aid, run_id, _decision = _published(session_factory, "h297-react-plain")
    _change_during_read(monkeypatch, allocation, "cached_compute_advisory_report", session_factory, run_id,
                        advisor_id, product_name="Test ETF umbenannt")
    with session_factory() as db:
        report = allocation.get_advisory_report(mid, db=db, current_user=_user(db, advisor_id))
    assert isinstance(report, dict)


def _returns_without_check(func, checks: set[str]) -> list[int]:
    """Zeilen der ``return``-Anweisungen, denen nicht unmittelbar eine
    Anweisung mit einem der ``checks`` vorausgeht."""
    import ast
    import inspect
    import textwrap

    def _called(stmt) -> set[str]:
        return {getattr(n.func, "id", getattr(n.func, "attr", ""))
                for n in ast.walk(stmt) if isinstance(n, ast.Call)}

    missing = []
    for node in ast.walk(ast.parse(textwrap.dedent(inspect.getsource(func)))):
        for field in ("body", "orelse", "finalbody"):
            block = getattr(node, field, None)
            if not isinstance(block, list):
                continue
            for index, stmt in enumerate(block):
                if isinstance(stmt, ast.Return) and not (index and _called(block[index - 1]) & checks):
                    missing.append(stmt.lineno)
    return missing


def test_every_gated_client_output_checks_again_right_before_delivery():
    """(c) statisch: jede kundenwirksame Ausgabe mit Vorgate prueft nach dem
    Lesen unmittelbar vor JEDER Auslieferung erneut."""
    import routers.allocation as allocation
    import routers.client_portal as portal
    import routers.pdf_reports as pdf
    from tests.test_h297b_client_output_product_gate import (
        EXEMPT_CLIENT_ROUTES,
        PRE_GATES,
        _calls,
        _client_facing_endpoints,
    )

    unchecked = {}
    for key, endpoint in _client_facing_endpoints().items():
        if key in EXEMPT_CLIENT_ROUTES or endpoint.__module__ != pdf.__name__:
            continue
        assert _calls(endpoint) & PRE_GATES, key
        lines = _returns_without_check(endpoint, {"_assert_client_pdf_output_unchanged"})
        if lines:
            unchecked[key] = lines
    assert not unchecked, f"Auslieferung ohne erneute Produktpruefung: {unchecked}"
    assert _returns_without_check(allocation.get_advisory_report, {"assert_client_output_product_release"}) == []
    assert _returns_without_check(portal.client_portal_mandate_report, {"_assert_portal_output_unchanged"}) == []
