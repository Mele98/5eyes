"""H-206 S1/S2: Referenzpaket importieren, vieraeugig freigeben, binden, widerrufen.

Rot vor H-206: in Produktion (app_env=production oder gepackte EXE) war jede
Allokation gesperrt (``UNRELEASED``), und kein Weg konnte das aendern.
Jetzt: ein gueltiges Paket wird als Entwurf importiert, vom Vorbereiter
eingereicht und von einer ZWEITEN berechtigten Person freigegeben; die daraus
entstandene Policy-Version ist ``RELEASED`` und darf in Produktion rechnen.

Gegenproben: Selbstfreigabe 409, Byte-Mutation -> Hash-Abweichung, jede
Aenderung der Risikoparameter nach der Freigabe -> wieder ``UNRELEASED``,
reine Gebuehrenaenderung -> bleibt ``RELEASED``, Widerruf -> Bindung weg und
Kanal/Siegel gesperrt. Die Werte im Paket sind die Vorlagewerte dieser
Version (``template_package``) -- im Test nur als formal gueltiger Inhalt.
"""
from __future__ import annotations

import copy
import json
import sqlite3
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DatabaseError
from sqlalchemy.orm import sessionmaker

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

import models  # noqa: E402,F401
from core.risk_parameter_set import (  # noqa: E402
    ICReleaseRevoked,
    ParameterSetMissing,
    assert_release_allowed,
    ic_release_for,
)
from database import Base, get_db  # noqa: E402
from models.allocation import BuildingBlock, HouseMatrix, OptimizerPolicy  # noqa: E402
from models.allocation import ReferencePackage, ReferencePackageDecision  # noqa: E402
from models.users import User  # noqa: E402
import services.optimizer_policy_lifecycle as lc  # noqa: E402
from tests.h206_support import svc  # noqa: E402
from services.optimizer_policy_lifecycle import new_draft_version  # noqa: E402

NOW = "2026-11-28T09:00:00.000Z"
SCHEMA_FILE = BACKEND_ROOT / "ares_schema.sql"
_LOCAL_DRIVE = "D:"  # Laufwerksangabe einer lokalen Datei (muss abgelehnt bzw. entfernt werden)


def _user(uid: str, role: str = "portfolio_management") -> User:
    return User(id=uid, username=uid, password_hash="h", full_name=uid, role=role,
                is_active=1, created_at=NOW, updated_at=NOW)


@pytest.fixture()
def db(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'h206.db'}")
    Base.metadata.create_all(bind=engine)
    session = sessionmaker(bind=engine, expire_on_commit=False)()
    for uid in ("vorbereiter", "freigeber", "dritter"):
        session.add(_user(uid))
    session.commit()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


def _package_text(**changes) -> str:
    payload = svc.template_package()
    payload.update(changes)
    payload["payload_sha256"] = svc.content_sha256(payload)
    return json.dumps(payload, ensure_ascii=False)


def _released(db):
    package, created = svc.import_draft(db, raw_text=_package_text(), filename="C:\\x\\paket.json",
                                        actor=db.get(User, "vorbereiter"))
    assert created and package.status == "DRAFT"
    svc.submit(db, package, db.get(User, "vorbereiter"))
    policy = svc.approve(db, package, db.get(User, "freigeber"), seen_sha256=package.content_sha256)
    db.commit()
    return package, policy


def _record_for(policy):
    status, ref = ic_release_for(policy)
    return {"ic_release_status": status, "ic_release_ref": ref}


# --- Format (S2) -------------------------------------------------------------
def test_template_is_a_valid_package_and_never_claims_a_release():
    validated = svc.validate_package_text(json.dumps(svc.raw_template_package(), ensure_ascii=False))
    evidence = validated.payload["source_evidence"][0]["title"]
    assert "nicht freigegeben" in evidence and "zu prüfen" in evidence
    assert validated.content_sha256 == validated.payload["payload_sha256"]


@pytest.mark.parametrize("mutate, code", [
    (lambda p: p.update(unbekannt=1), "REFERENCE_DATA_PACKAGE_INVALID"),
    (lambda p: p["policy"].update(max_real_estate_bps=12.5), "REFERENCE_DATA_PACKAGE_INVALID"),
    (lambda p: p["policy"].update(max_real_estate_bps=True), "REFERENCE_DATA_PACKAGE_INVALID"),
    (lambda p: p["house_matrix"].pop(), "REFERENCE_DATA_PACKAGE_INVALID"),
    (lambda p: p["house_matrix"].reverse(), "REFERENCE_DATA_PACKAGE_INVALID"),
    (lambda p: p["building_blocks"].append(dict(p["building_blocks"][0])), "REFERENCE_DATA_PACKAGE_INVALID"),
    (lambda p: p["building_blocks"][0].update(is_provisional=1), "REFERENCE_DATA_PACKAGE_INVALID"),
    (lambda p: p["source_evidence"][0].update(reference=_LOCAL_DRIVE + "\\Akten\\ic.pdf"), "REFERENCE_DATA_PACKAGE_INVALID"),
    (lambda p: p.update(model_contract_version="ares-risk-parameter-set/0"), "REFERENCE_DATA_PACKAGE_INVALID"),
])
def test_invalid_packages_are_refused_typed(mutate, code):
    payload = svc.template_package()
    mutate(payload)
    payload["payload_sha256"] = svc.content_sha256(payload) if not any(
        isinstance(v, float) for v in payload["policy"].values()) else "0" * 64
    raw = json.dumps(payload)
    with pytest.raises(svc.ReferencePackageError) as excinfo:
        svc.validate_package_text(raw)
    assert excinfo.value.reason_code == code
    assert excinfo.value.http_status == 422


def test_byte_mutation_after_hashing_is_a_hash_mismatch():
    payload = svc.template_package()
    payload["house_matrix"][0]["liq_max_bps"] += 1  # weiterhin gueltig, aber Pruefwert alt
    with pytest.raises(svc.ReferencePackageError) as excinfo:
        svc.validate_package_text(json.dumps(payload))
    assert excinfo.value.reason_code == "REFERENCE_PACKAGE_HASH_MISMATCH"


def test_import_is_idempotent_and_same_line_version_with_other_content_is_refused(db):
    actor = db.get(User, "vorbereiter")
    first, created = svc.import_draft(db, raw_text=_package_text(), filename="paket.json", actor=actor)
    again, created_again = svc.import_draft(db, raw_text=_package_text(), filename="paket.json", actor=actor)
    assert created and not created_again and again.id == first.id
    other = svc.template_package()
    other["policy"]["policy_name"] = "Andere Fassung"
    other["payload_sha256"] = svc.content_sha256(other)
    with pytest.raises(svc.ReferencePackageError) as excinfo:
        svc.import_draft(db, raw_text=json.dumps(other), filename=None, actor=actor)
    assert excinfo.value.reason_code == "REFERENCE_PACKAGE_CONFLICT"


def test_import_only_drafts_never_seeds_or_activates(db):
    package, _ = svc.import_draft(db, raw_text=_package_text(), filename=_LOCAL_DRIVE + "\\Akten\\paket.json",
                                  actor=db.get(User, "vorbereiter"))
    db.commit()
    assert package.status == "DRAFT"
    assert package.source_filename == "paket.json"  # kein lokaler Pfad gespeichert
    assert db.query(OptimizerPolicy).count() == 0
    assert db.query(HouseMatrix).count() == 0 and db.query(BuildingBlock).count() == 0


# --- Vier Augen und Bindung (S1) ---------------------------------------------
def test_preparer_cannot_release_own_package(db):
    package, _ = svc.import_draft(db, raw_text=_package_text(), filename=None, actor=db.get(User, "vorbereiter"))
    svc.submit(db, package, db.get(User, "vorbereiter"))
    with pytest.raises(svc.ReferencePackageError) as excinfo:
        svc.approve(db, package, db.get(User, "vorbereiter"), seen_sha256=package.content_sha256)
    assert excinfo.value.reason_code == "IC_FOUR_EYES_REQUIRED"
    assert package.status == "SUBMITTED"


def test_approval_must_name_the_seen_hash(db):
    package, _ = svc.import_draft(db, raw_text=_package_text(), filename=None, actor=db.get(User, "vorbereiter"))
    svc.submit(db, package, db.get(User, "vorbereiter"))
    with pytest.raises(svc.ReferencePackageError) as excinfo:
        svc.approve(db, package, db.get(User, "freigeber"), seen_sha256="0" * 64)
    assert excinfo.value.reason_code == "REFERENCE_PACKAGE_HASH_MISMATCH"


def test_inactive_second_person_cannot_release(db):
    package, _ = svc.import_draft(db, raw_text=_package_text(), filename=None, actor=db.get(User, "vorbereiter"))
    svc.submit(db, package, db.get(User, "vorbereiter"))
    db.get(User, "freigeber").is_active = 0
    db.flush()
    with pytest.raises(svc.ReferencePackageError) as excinfo:
        svc.approve(db, package, db.get(User, "freigeber"), seen_sha256=package.content_sha256)
    assert excinfo.value.reason_code == "IC_FOUR_EYES_REQUIRED"


def test_release_materializes_an_inactive_bound_policy_that_may_calculate_in_production(db):
    package, policy = _released(db)
    assert package.status == "RELEASED" and package.released_by == "freigeber"
    assert policy.is_current == 0  # Aktivierung bleibt ein eigener Schritt
    status, ref = ic_release_for(policy)
    assert status == "RELEASED" and ref.startswith(package.id + ":")
    assert_release_allowed(_record_for(policy), release_required=True)  # Produktion: rechnet
    payload = json.loads(package.canonical_payload_json)
    assert len(policy.house_matrix_entries) == len(payload["house_matrix"])
    assert len(policy.building_blocks) == len(payload["building_blocks"])


def test_unreleased_policy_still_fails_closed_in_production(db):
    package, policy = _released(db)
    clone = new_draft_version(db, policy, now=NOW, created_by="dritter")
    clone.ic_release_ref = None
    db.flush()
    with pytest.raises(ParameterSetMissing):
        assert_release_allowed(_record_for(clone), release_required=True)


def test_changing_any_risk_parameter_after_release_drops_the_release(db):
    _package, policy = _released(db)
    draft = new_draft_version(db, policy, now=NOW, created_by="dritter")
    db.refresh(draft)
    assert ic_release_for(draft)[0] == "RELEASED"  # Kopie identisch: Bindung traegt
    row = sorted(draft.house_matrix_entries, key=lambda r: r.score_from)[0]
    row.liq_max_bps = row.liq_max_bps + 1
    db.flush()
    assert ic_release_for(draft)[0] == "UNRELEASED"
    draft2 = new_draft_version(db, policy, now=NOW, created_by="dritter",
                               overrides={"max_alternatives_bps": int(policy.max_alternatives_bps) + 1})
    db.refresh(draft2)
    assert ic_release_for(draft2)[0] == "UNRELEASED"


def test_fee_or_note_change_keeps_the_release(db):
    _package, policy = _released(db)
    draft = new_draft_version(db, policy, now=NOW, created_by="dritter",
                              overrides={"fee_model_json": '{"default_advisory_fee_bps":0}', "notes": "neu"})
    db.refresh(draft)
    assert ic_release_for(draft)[0] == "RELEASED"


def test_forged_release_ref_is_not_a_release(db):
    _package, policy = _released(db)
    forged = new_draft_version(db, policy, now=NOW, created_by="dritter")
    forged.ic_release_ref = "erfunden:" + "a" * 64
    db.flush()
    assert ic_release_for(forged)[0] == "UNRELEASED"


def test_new_version_of_the_line_supersedes_and_blocks_activation_of_the_old(db):
    old_package, old_policy = _released(db)
    newer = svc.template_package()
    newer["package_version"] = 2
    newer["payload_sha256"] = svc.content_sha256(newer)
    package2, _ = svc.import_draft(db, raw_text=json.dumps(newer), filename=None, actor=db.get(User, "vorbereiter"))
    svc.submit(db, package2, db.get(User, "vorbereiter"))
    svc.approve(db, package2, db.get(User, "dritter"), seen_sha256=package2.content_sha256)
    db.commit()
    assert old_package.status == "SUPERSEDED" and old_package.superseded_by_id == package2.id
    with pytest.raises(svc.ReferencePackageError) as excinfo:
        svc.assert_policy_activatable(db, old_policy, production_mode=False)
    assert excinfo.value.reason_code == "IC_RELEASE_SUPERSEDED"


def test_revocation_unbinds_policies_and_blocks_channels(db):
    package, policy = _released(db)
    record_before = _record_for(policy)
    svc.assert_release_not_revoked(db, record_before)  # gilt
    with pytest.raises(svc.ReferencePackageError):
        svc.revoke(db, package, db.get(User, "dritter"), reason="kurz")
    unbound = svc.revoke(db, package, db.get(User, "dritter"), reason="IC-Beschluss vom 28.11. aufgehoben")
    db.commit()
    assert unbound == [policy.id]
    assert ic_release_for(policy)[0] == "UNRELEASED"
    with pytest.raises(ICReleaseRevoked) as excinfo:
        svc.assert_release_not_revoked(db, record_before)  # alter Satz -> Kanal gesperrt
    assert excinfo.value.reason_code == "IC_RELEASE_REVOKED"
    with pytest.raises(svc.ReferencePackageError) as excinfo:
        svc.assert_policy_activatable(db, SimpleNamespace(ic_release_ref=record_before["ic_release_ref"],
                                                          fee_model_json=None), production_mode=False)
    assert excinfo.value.reason_code == "IC_RELEASE_REVOKED"


def test_unrelated_record_without_release_is_not_judged_by_the_revocation_check(db):
    svc.assert_release_not_revoked(db, {"ic_release_status": "UNRELEASED", "ic_release_ref": None})
    svc.assert_release_not_revoked(db, None)


def test_decision_chain_is_complete_and_tamper_evident(db):
    package, _policy = _released(db)
    svc.revoke(db, package, db.get(User, "dritter"), reason="Testwiderruf mit Begruendung")
    db.commit()
    decisions = [row.decision for row in db.query(ReferencePackageDecision).order_by(ReferencePackageDecision.seq)]
    assert decisions == ["IMPORT", "SUBMIT", "APPROVE", "REVOKE"]
    assert svc.verify_decision_chain(db) == []


# --- Datenbankschutz -----------------------------------------------------------
def test_released_content_and_decisions_are_immutable_in_sqlite(db):
    package, _policy = _released(db)
    with pytest.raises(DatabaseError):
        db.execute(text("UPDATE reference_packages SET canonical_payload_json = '{}' WHERE id = :i"), {"i": package.id})
    db.rollback()
    with pytest.raises(DatabaseError):
        db.execute(text("UPDATE reference_packages SET status = 'DRAFT' WHERE id = :i"), {"i": package.id})
    db.rollback()
    with pytest.raises(DatabaseError):
        db.execute(text("UPDATE reference_packages SET released_by = 'dritter' WHERE id = :i"), {"i": package.id})
    db.rollback()
    with pytest.raises(DatabaseError):
        db.execute(text("DELETE FROM reference_packages WHERE id = :i"), {"i": package.id})
    db.rollback()
    with pytest.raises(DatabaseError):
        db.execute(text("UPDATE reference_package_decisions SET reason = 'x'"))
    db.rollback()
    with pytest.raises(DatabaseError):
        db.execute(text("DELETE FROM reference_package_decisions"))
    db.rollback()


def test_self_release_is_also_refused_by_the_database(db):
    package, _ = svc.import_draft(db, raw_text=_package_text(), filename=None, actor=db.get(User, "vorbereiter"))
    svc.submit(db, package, db.get(User, "vorbereiter"))
    db.commit()
    with pytest.raises(DatabaseError):
        db.execute(text(
            "UPDATE reference_packages SET status = 'RELEASED', released_by = prepared_by, "
            "released_at = '2026-11-28' WHERE id = :i"), {"i": package.id})
    db.rollback()


def test_bootstrap_schema_creates_the_same_guards(tmp_path):
    con = sqlite3.connect(tmp_path / "bootstrap.db")
    try:
        con.executescript(SCHEMA_FILE.read_text(encoding="utf-8-sig"))
        tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        triggers = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='trigger'")}
    finally:
        con.close()
    assert {"reference_packages", "reference_package_decisions"} <= tables
    from database import REFERENCE_PACKAGE_SQLITE_TRIGGERS

    names = {stmt.split("IF NOT EXISTS ")[1].split()[0] for stmt in REFERENCE_PACKAGE_SQLITE_TRIGGERS}
    assert names <= triggers


def test_alembic_sqlite_triggers_match_runtime_triggers():
    import importlib.util

    from database import REFERENCE_PACKAGE_SQLITE_TRIGGERS

    path = BACKEND_ROOT / "alembic" / "versions" / "a7c3e9f1d2b4_h206_reference_packages.py"
    spec = importlib.util.spec_from_file_location("h206_migration", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    # H-210: die geteilte Revision traegt den H-207-Teil, die Folgerevision
    # e5f1a3c7d9b2 den Rest (test_h210_reference_package_upgrade.py).
    assert module._SQLITE_TRIGGERS == REFERENCE_PACKAGE_SQLITE_TRIGGERS[:len(module._SQLITE_TRIGGERS)]
    assert module.down_revision == "4b8e2d6f1a9c"


# --- HTTP-Workflow -----------------------------------------------------------
@pytest.fixture()
def api(tmp_path):
    from main import app
    from services.auth import get_current_user

    engine = create_engine(f"sqlite:///{tmp_path / 'h206_api.db'}", connect_args={"check_same_thread": False})
    factory = sessionmaker(autocommit=False, autoflush=False, expire_on_commit=False, bind=engine)
    Base.metadata.create_all(bind=engine)
    with factory() as session:
        session.add(_user("vorbereiter"))
        session.add(_user("freigeber"))
        session.add(_user("berater", role="advisor"))
        session.commit()
    who = {"id": "vorbereiter"}

    def override_get_db():
        with factory() as session:
            yield session

    def current():
        with factory() as session:
            return session.get(User, who["id"])

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_current_user] = current
    with TestClient(app) as client:
        yield SimpleNamespace(client=client, who=who, factory=factory)
    app.dependency_overrides.clear()
    engine.dispose()


def test_http_four_eyes_workflow_end_to_end(api):
    c = api.client
    template = c.get("/admin/reference-packages/template")
    assert template.status_code == 200
    raw = json.dumps(template.json(), ensure_ascii=False)
    imported = c.post("/admin/reference-packages/import", json={"filename": "paket.json", "content": raw})
    assert imported.status_code == 201, imported.text
    placeholder_id = imported.json()["package"]["id"]
    # Die unveraenderte Vorlage traegt den Quellen-Platzhalter: nicht einreichbar.
    blocked = c.post(f"/admin/reference-packages/{placeholder_id}/submit")
    assert blocked.status_code == 409
    assert blocked.json()["detail"]["reason_code"] == "REFERENCE_PACKAGE_EVIDENCE_PLACEHOLDER"
    # Der Bediener traegt die IC-Quelle ein und importiert als neue Version.
    completed = template.json()
    completed["package_version"] = 2
    completed["source_evidence"] = [{"title": "IC-Protokoll (synthetisch)",
                                     "reference": "ic-protokoll:synthetisch-7", "date": "2026-11-01"}]
    completed["payload_sha256"] = svc.content_sha256(completed)
    imported = c.post("/admin/reference-packages/import",
                      json={"filename": "paket.json", "content": json.dumps(completed, ensure_ascii=False)})
    assert imported.status_code == 201, imported.text
    package = imported.json()["package"]
    assert package["status"] == "DRAFT" and package["summary"]["house_matrix_rows"] > 0
    pid, digest = package["id"], package["content_sha256"]
    assert c.post(f"/admin/reference-packages/{pid}/submit").json()["status"] == "SUBMITTED"
    selbst = c.post(f"/admin/reference-packages/{pid}/approve", json={"seen_sha256": digest})
    assert selbst.status_code == 409 and selbst.json()["detail"]["reason_code"] == "IC_FOUR_EYES_REQUIRED"
    api.who["id"] = "berater"
    assert c.post(f"/admin/reference-packages/{pid}/approve", json={"seen_sha256": digest}).status_code == 403
    api.who["id"] = "freigeber"
    ok = c.post(f"/admin/reference-packages/{pid}/approve", json={"seen_sha256": digest})
    assert ok.status_code == 200, ok.text
    body = ok.json()
    assert body["package"]["status"] == "RELEASED"
    assert [d["decision"] for d in body["package"]["decisions"]] == ["IMPORT", "SUBMIT", "APPROVE"]
    with api.factory() as session:
        policy = session.get(OptimizerPolicy, body["policy_id"])
        assert ic_release_for(policy)[0] == "RELEASED"
        blocked = session.execute(text(
            "SELECT count(*) FROM audit_log WHERE table_name = 'reference_packages' AND field_name = 'approve_blocked'"
        )).scalar()
        assert blocked == 1  # die Selbstfreigabe ist protokolliert
    revoke = c.post(f"/admin/reference-packages/{pid}/revoke", json={"reason": "IC-Beschluss aufgehoben (Test)"})
    assert revoke.status_code == 200 and revoke.json()["unbound_policy_ids"] == [body["policy_id"]]


def test_http_import_refuses_invalid_content_typed(api):
    response = api.client.post("/admin/reference-packages/import", json={"content": "{\"format\": 1}"})
    assert response.status_code == 422
    assert response.json()["detail"]["reason_code"] == "REFERENCE_DATA_PACKAGE_INVALID"


# --- Produktion: nach der Freigabe rechnet die Allokation (Kern von S1) -------
@pytest.fixture()
def production_engine(tmp_path, monkeypatch):
    """Isolierte Datenbank wie im Strategie-Selbsttest; ``database.SessionLocal``
    zeigt waehrend des Tests darauf. Produktionsmodus = app_env=production
    (dieselbe Linie wie die gepackte EXE)."""
    import database
    from config import settings
    from packaging_selftest_strategy import _isolated_engine

    engine, _label, restore = _isolated_engine(tmp_path)
    try:
        database.init_db(target_engine=engine)
        monkeypatch.setattr(settings, "app_env", "production")
        assert settings.ic_release_required and not settings.runtime_reference_seed_allowed
        yield database.SessionLocal
    finally:
        restore()


def _production_inputs(session):
    """Synthetisches Mandat und eine aktuelle CMA (Vorlagewerte nur als
    formal gueltige Testeingabe; die CMA hat ihren eigenen Freigabeweg)."""
    from datetime import date

    from models.allocation import CapitalMarketAssumption
    from packaging_selftest_strategy import _seed_synthetic_mandate
    from services.portfolio_engine import _default_cma_values

    advisor_id, mandate_id = _seed_synthetic_mandate(session)
    for uid in ("vorbereiter", "freigeber"):
        session.add(_user(uid))
    session.add(CapitalMarketAssumption(
        id="cma-h206", assumption_set_name="Test", version=1, valid_from=date.today().isoformat(),
        is_current=1, **_default_cma_values(), source="Test", created_by=advisor_id,
        created_at=NOW, updated_at=NOW,
    ))
    session.commit()
    return advisor_id, mandate_id


def _activate(session, policy):
    svc.assert_policy_activatable(session, policy, production_mode=False)
    for other in session.query(OptimizerPolicy).filter(OptimizerPolicy.is_current == 1).all():
        other.is_current = 0
    session.flush()
    policy.is_current = 1
    session.commit()


def test_production_calculates_after_four_eyes_release_and_not_before(production_engine):
    from models.mandates import Mandate
    from services.portfolio_engine import generate_target_allocation

    with production_engine() as session:
        advisor_id, mandate_id = _production_inputs(session)
        package, _ = svc.import_draft(session, raw_text=_package_text(), filename=None,
                                      actor=session.get(User, "vorbereiter"))
        svc.submit(session, package, session.get(User, "vorbereiter"))
        released = svc.approve(session, package, session.get(User, "freigeber"),
                               seen_sha256=package.content_sha256)
        session.commit()

        # Gegenprobe zuerst: dieselben Werte OHNE Freigabebindung sperren.
        unbound = new_draft_version(session, released, now=NOW, created_by="vorbereiter")
        unbound.ic_release_ref = None
        unbound.ic_released_at = None
        _activate(session, unbound)
        with pytest.raises(ParameterSetMissing):
            generate_target_allocation(session, session.get(Mandate, mandate_id), advisor_id, preferences=None)
        session.rollback()

        _activate(session, released)
        result = generate_target_allocation(session, session.get(Mandate, mandate_id), advisor_id, preferences=None)
        session.commit()
        record = result["risk_parameter_set"]
        assert record["ic_release_status"] == "RELEASED"
        assert record["ic_release_ref"].startswith(package.id + ":")
        assert record["policy"]["policy_id"] == released.id
        labels = [m.get("code") for m in result.get("messages") or [] if isinstance(m, dict)]
        assert "WARN_RISK_PARAMETERS_UNRELEASED" not in labels


def test_sealing_path_refuses_a_release_compromised_later(db, monkeypatch):
    """H-208/H-210: wird ein beteiligtes Konto spaeter fuer einen Zeitpunkt vor
    seiner Handlung als kompromittiert gemeldet, sperrt auch der Siegel-/
    Kanalpfad (p5_decision_hashes), nicht nur Status und Aktivierung."""
    import services.advisory_decision_envelope as ade

    package, policy = _released(db)
    record = _record_for(policy)
    monkeypatch.setattr(ade, "stored_risk_parameter_set", lambda ta: record)
    monkeypatch.setattr(ade, "verify_parameter_set", lambda rec, persisted_coefficients=None: "h")

    class Reached(Exception):
        pass

    def goal_payload(*_a, **_k):
        raise Reached

    monkeypatch.setattr(ade, "build_goal_metric_payload", goal_payload)
    monkeypatch.setattr(ade, "active_included_goals", lambda *_a, **_k: [])
    ta = SimpleNamespace(effective_constraints_json="{}")
    mandate = SimpleNamespace(id="m-1")
    with pytest.raises(Reached):
        ade.p5_decision_hashes(db, mandate=mandate, ta=ta)
    db.execute(text("UPDATE users SET compromised_since = :t WHERE id = :u"),
               {"t": package.released_at, "u": package.released_by})
    db.flush()
    with pytest.raises(ICReleaseRevoked):
        ade.p5_decision_hashes(db, mandate=mandate, ta=ta)


def test_sealing_path_refuses_a_revoked_release(db, monkeypatch):
    """services/advisory_decision_envelope.p5_decision_hashes -- der Pfad, den
    Siegel und Kundenkanal (allocation_publication_gate) gehen -- sperrt nach
    dem Widerruf mit IC_RELEASE_REVOKED; vor dem Widerruf laeuft er weiter."""
    import services.advisory_decision_envelope as ade

    package, policy = _released(db)
    record = _record_for(policy)
    monkeypatch.setattr(ade, "stored_risk_parameter_set", lambda ta: record)
    monkeypatch.setattr(ade, "verify_parameter_set", lambda rec, persisted_coefficients=None: "h")

    class Reached(Exception):
        pass

    def goal_payload(*_a, **_k):
        raise Reached

    monkeypatch.setattr(ade, "build_goal_metric_payload", goal_payload)
    monkeypatch.setattr(ade, "active_included_goals", lambda *_a, **_k: [])
    ta = SimpleNamespace(effective_constraints_json="{}")
    mandate = SimpleNamespace(id="m-1")
    with pytest.raises(Reached):  # Freigabe gilt -> weiter bis zur Zielkennzahl
        ade.p5_decision_hashes(db, mandate=mandate, ta=ta)
    svc.revoke(db, package, db.get(User, "dritter"), reason="Widerruf fuer den Siegeltest")
    db.flush()
    with pytest.raises(ICReleaseRevoked):
        ade.p5_decision_hashes(db, mandate=mandate, ta=ta)
