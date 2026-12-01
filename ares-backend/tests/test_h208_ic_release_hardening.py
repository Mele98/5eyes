"""H-208: Pflichtfixes C-H207-01 bis -05 nach der Abnahme von H-207 (PR #955).

* C-H207-01 Vier Augen gegen die natuerliche Person (zweites Konto, ``+alias``),
  Rolle/Aktivitaet/Kompromittierung beim Entscheid, Kompromittierung entwertet
  eine erteilte Freigabe; dieselbe Regel in der Datenbank.
* C-H207-02 Freigabe an die unveraenderliche Policy-Linie gebunden.
* C-H207-03 Entscheidungsangaben nur mit dem passenden Statusuebergang.
* C-H207-04 Duplicate-Key-Parser, strukturierte Quellreferenz, Platzhalter.
* C-H207-05 Entscheidungs-Sequenz serialisiert (zwei echte Schreiber).

Nur Wegwerf-SQLite (tmp_path); PostgreSQL live: test_postgres_h208_reference_packages_live.py.
"""
from __future__ import annotations

import json
import sys
import threading
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DatabaseError
from sqlalchemy.orm import sessionmaker

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

import models  # noqa: E402,F401
from core.person_identity import normalize_email_identity, same_natural_person  # noqa: E402
from core.reference_package import DECISION_ROLES  # noqa: E402
from core.risk_parameter_set import (  # noqa: E402
    format_release_ref,
    ic_release_for,
    parse_release_ref,
    policy_release_fingerprint,
)
from database import Base  # noqa: E402
from models.allocation import OptimizerPolicy, ReferencePackage, ReferencePackageDecision  # noqa: E402
from models.users import User  # noqa: E402
import services.optimizer_policy_lifecycle as lc  # noqa: E402
from services.optimizer_policy_lifecycle import new_draft_version  # noqa: E402
from tests.h206_support import svc  # noqa: E402

NOW = "2026-11-29T09:00:00.000Z"


def _user(uid: str, *, email: str | None = None, role: str = "portfolio_management", active: int = 1,
          compromised_since: str | None = None) -> User:
    return User(id=uid, username=uid, password_hash="h", full_name="Synthetische Person", email=email,
                role=role, is_active=active, compromised_since=compromised_since,
                created_at=NOW, updated_at=NOW)


@pytest.fixture()
def factory(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'h208.db'}", connect_args={"timeout": 30})
    Base.metadata.create_all(bind=engine)
    make = sessionmaker(bind=engine, expire_on_commit=False)
    with make() as session:
        session.add_all([
            _user("vorbereiter", email="Anna.Muster+ic@synthetic.invalid"),
            _user("alias", email="anna.muster@synthetic.invalid"),
            _user("freigeber", email="beat.beispiel@synthetic.invalid"),
            _user("ohne-mail"),
            _user("berater", email="berater@synthetic.invalid", role="advisor"),
            _user("inaktiv", email="inaktiv@synthetic.invalid", active=0),
            _user("kompromittiert", email="k@synthetic.invalid", compromised_since="2026-11-01T00:00:00.000Z"),
        ])
        session.commit()
    try:
        yield make
    finally:
        engine.dispose()


@pytest.fixture()
def db(factory):
    with factory() as session:
        yield session


def _package_text(version: int = 1, **changes) -> str:
    payload = svc.template_package()
    payload["package_version"] = version
    payload.update(changes)
    payload["payload_sha256"] = svc.content_sha256(payload)
    return json.dumps(payload, ensure_ascii=False)


def _submitted(db, *, version: int = 1, preparer: str = "vorbereiter"):
    package, created = svc.import_draft(db, raw_text=_package_text(version), filename="paket.json",
                                        actor=db.get(User, preparer))
    assert created
    svc.submit(db, package, db.get(User, preparer))
    return package


def _released(db, *, approver: str = "freigeber"):
    package = _submitted(db)
    policy = svc.approve(db, package, db.get(User, approver), seen_sha256=package.content_sha256)
    db.commit()
    return package, policy


def _existing_policy_id(db) -> str:
    """Echte Policy-Zeile, damit eine eingeschleuste Zeile alle Zustandsregeln
    erfuellt und nur der jeweils gepruefte Trigger sie aufhalten kann."""
    db.add(OptimizerPolicy(id="eingeschleust-policy", policy_name="Fremd", version=1, is_current=0,
                           valid_from=NOW, created_by="freigeber", created_at=NOW, updated_at=NOW))
    db.flush()
    return "eingeschleust-policy"


# --- C-H207-01: natuerliche Person, Rolle, Aktivitaet, Kompromittierung -------
def test_identity_rule_is_shared_with_services_auth():
    from services.auth import normalize_email_identity as auth_rule

    for raw in ("Anna.Muster+ic@Synthetic.Invalid", " x@y.ch ", "ohne-at", "", None):
        assert auth_rule(raw) == normalize_email_identity(raw)
    assert same_natural_person("a", "Max+kyc@Firma.ch", "b", "max@firma.ch")
    assert not same_natural_person("a", None, "b", None)
    assert not same_natural_person("a", "", "b", "")


def test_decision_roles_match_the_portfolio_management_guard(monkeypatch):
    """Jede Entscheidungsrolle kommt in mindestens einer Betriebsart durch den
    Guard der IC-Routen, und der Guard laesst keine andere Rolle durch.
    H-212 C-H212-956-01: super_admin nur im Mehrfirmenbetrieb, admin nur im
    Einzelfirmenbetrieb (verhaltensbasiert statt Quelltextvergleich)."""
    from types import SimpleNamespace

    from fastapi import HTTPException

    from config import settings
    from services.auth import require_portfolio_management

    def admitted(strict: bool) -> set[str]:
        monkeypatch.setattr(settings, "strict_tenant_isolation", strict)
        monkeypatch.setattr(settings, "deployment_tier", "tier2" if strict else "tier1", raising=False)
        monkeypatch.setattr(settings, "tenancy_mode", "multi" if strict else "single", raising=False)
        result = set()
        for role in ("portfolio_management", "admin", "super_admin", "advisor", "readonly",
                     "compliance_reviewer", "client"):
            try:
                require_portfolio_management(SimpleNamespace(role=role, tenant_id="t-a", id="u"))
                result.add(role)
            except HTTPException:
                pass
        return result

    single, multi = admitted(False), admitted(True)
    assert single | multi == set(DECISION_ROLES)
    assert single == {"portfolio_management", "admin"} and multi == {"portfolio_management", "super_admin"}


def test_alias_account_of_the_preparer_cannot_approve(db):
    package = _submitted(db)
    with pytest.raises(lc.ReferencePackageError) as excinfo:
        svc.approve(db, package, db.get(User, "alias"), seen_sha256=package.content_sha256)
    assert excinfo.value.reason_code == "IC_FOUR_EYES_REQUIRED"
    assert db.get(ReferencePackage, package.id).status == "SUBMITTED"


def test_genuine_second_person_still_approves(db):
    package, policy = _released(db)
    assert package.status == "RELEASED" and ic_release_for(policy)[0] == "RELEASED"


def test_accounts_without_email_are_distinct_persons(db):
    package, policy = _released(db, approver="ohne-mail")
    assert package.status == "RELEASED"


@pytest.mark.parametrize("approver", ["berater", "inaktiv", "kompromittiert"])
def test_approver_must_be_active_authorised_and_not_compromised(db, approver):
    package = _submitted(db)
    with pytest.raises(lc.ReferencePackageError) as excinfo:
        svc.approve(db, package, db.get(User, approver), seen_sha256=package.content_sha256)
    assert excinfo.value.reason_code == "IC_FOUR_EYES_REQUIRED"
    assert excinfo.value.http_status == 403


@pytest.mark.parametrize("preparer", ["berater", "inaktiv", "kompromittiert"])
def test_preparer_must_be_active_authorised_and_not_compromised(db, preparer):
    with pytest.raises(lc.ReferencePackageError) as excinfo:
        svc.import_draft(db, raw_text=_package_text(), filename=None, actor=db.get(User, preparer))
    assert excinfo.value.reason_code == "IC_FOUR_EYES_REQUIRED"


def test_compromise_reported_later_voids_the_release_everywhere(db):
    package, policy = _released(db)
    record = {"ic_release_status": "RELEASED", "ic_release_ref": policy.ic_release_ref}
    svc.assert_release_not_revoked(db, record)  # vorher gueltig
    db.execute(text("UPDATE users SET compromised_since = :t WHERE id = 'freigeber'"), {"t": package.released_at})
    db.commit()
    assert lc.release_package_status(db, policy.ic_release_ref) == "COMPROMISED"
    with pytest.raises(Exception) as excinfo:
        svc.assert_release_not_revoked(db, record)
    assert getattr(excinfo.value, "reason_code", None) == "IC_RELEASE_REVOKED"
    with pytest.raises(lc.ReferencePackageError) as excinfo:
        svc.assert_policy_activatable(db, policy, production_mode=True)
    assert excinfo.value.reason_code == "IC_RELEASE_REVOKED"


def test_compromise_reported_for_a_time_after_the_release_keeps_it(db):
    package, policy = _released(db)
    db.execute(text("UPDATE users SET compromised_since = '2099-01-01T00:00:00.000Z' WHERE id = 'freigeber'"))
    db.commit()
    assert lc.release_package_status(db, policy.ic_release_ref) == "RELEASED"


def test_later_deactivation_of_the_preparer_keeps_a_documented_release(db):
    package, policy = _released(db)
    db.execute(text("UPDATE users SET is_active = 0 WHERE id = 'vorbereiter'"))
    db.commit()
    assert lc.release_package_status(db, policy.ic_release_ref) == "RELEASED"
    assert ic_release_for(db.get(OptimizerPolicy, policy.id))[0] == "RELEASED"


def test_database_refuses_release_by_alias_account_directly(db):
    package = _submitted(db)
    pid = _existing_policy_id(db)
    db.commit()
    with pytest.raises(DatabaseError, match="Vier-Augen-Prinzip"):
        db.execute(text(
            "UPDATE reference_packages SET status = 'RELEASED', released_by = 'alias', released_at = :t, "
            "materialized_policy_id = :pid WHERE id = :id"
        ), {"t": NOW, "id": package.id, "pid": pid})


# --- C-H207-02: Policy-Linie ----------------------------------------------------
def test_release_reference_names_the_policy_line(db):
    _package, policy = _released(db)
    parsed = parse_release_ref(policy.ic_release_ref)
    assert parsed is not None and parsed[1] == policy.policy_line_id and parsed[0] == _package.id


def test_fee_or_note_draft_of_the_same_line_keeps_the_release(db):
    _package, policy = _released(db)
    draft = new_draft_version(db, policy, now=NOW, created_by="freigeber",
                              overrides={"notes": "Nur Notiz geaendert", "fee_model_json": '{"management_fee_bps": 50}'})
    db.flush()
    assert draft.policy_line_id == policy.policy_line_id
    assert ic_release_for(draft)[0] == "RELEASED"


def test_renamed_copy_starts_a_new_line_without_release(db):
    _package, policy = _released(db)
    renamed = new_draft_version(db, policy, now=NOW, created_by="freigeber",
                                overrides={"policy_name": "Andere synthetische Linie"})
    db.flush()
    assert renamed.policy_line_id != policy.policy_line_id
    assert ic_release_for(renamed)[0] == "UNRELEASED"


def test_transplanted_reference_on_another_line_with_identical_values_is_unreleased(db):
    _package, policy = _released(db)
    copy = new_draft_version(db, policy, now=NOW, created_by="freigeber")
    db.flush()
    assert ic_release_for(copy)[0] == "RELEASED"  # Kindentwurf derselben Linie
    copy.policy_line_id = "fremde-linie"
    assert ic_release_for(copy)[0] == "UNRELEASED"
    copy.policy_line_id = None
    assert ic_release_for(copy)[0] == "UNRELEASED"


def test_reference_naming_another_line_is_refused_even_with_a_matching_fingerprint(db):
    """Zweite Sicherung neben dem Fingerabdruck: die in der Referenz genannte
    Linie muss die Linie der Policy sein, auch wenn der Fingerabdruck stimmt."""
    package, policy = _released(db)
    assert ic_release_for(policy)[0] == "RELEASED"
    policy.ic_release_ref = format_release_ref(package.id, "andere-linie", policy_release_fingerprint(policy))
    assert ic_release_for(policy)[0] == "UNRELEASED"


def test_fingerprint_itself_binds_the_policy_line(db):
    """Erste Sicherung: gleiche Werte auf einer anderen Linie ergeben einen
    anderen Fingerabdruck (unabhaengig von der Referenzpruefung)."""
    _package, policy = _released(db)
    before = policy_release_fingerprint(policy)
    policy.policy_line_id = "fremde-linie"
    assert policy_release_fingerprint(policy) != before


def test_line_less_legacy_source_gets_a_fresh_line_on_edit(db):
    legacy = OptimizerPolicy(id="legacy", policy_name="Alt", version=1, is_current=0, valid_from=NOW,
                             created_by="freigeber", created_at=NOW, updated_at=NOW, policy_line_id=None)
    db.add(legacy)
    db.flush()
    draft = new_draft_version(db, legacy, now=NOW, created_by="freigeber")
    assert draft.policy_line_id


def test_clone_endpoint_never_inherits_the_release():
    import inspect

    from routers import allocation as alloc_router

    source = inspect.getsource(alloc_router.clone_optimizer_policy)
    assert "ic_release_ref" not in source and "policy_line_id" not in source


# --- C-H207-03: Entscheidungsangaben nur mit passendem Statusuebergang ----------
@pytest.mark.parametrize("sql", [
    "UPDATE reference_packages SET rejection_reason = 'nachtraeglich erfunden', rejected_by = 'freigeber', "
    "rejected_at = :t WHERE id = :id",
    "UPDATE reference_packages SET revocation_reason = 'nachtraeglich erfunden', revoked_by = 'freigeber', "
    "revoked_at = :t WHERE id = :id",
    "UPDATE reference_packages SET superseded_at = :t WHERE id = :id",
    "UPDATE reference_packages SET status = 'REVOKED', revoked_by = 'freigeber', revoked_at = :t, "
    "revocation_reason = 'Widerruf mit Fremdangaben', superseded_at = :t, superseded_by_id = id WHERE id = :id",
    "UPDATE reference_packages SET status = 'REJECTED', rejected_by = 'freigeber', rejected_at = :t, "
    "rejection_reason = 'Ablehnung nach Freigabe' WHERE id = :id",
])
def test_released_package_rejects_foreign_or_late_decision_fields(db, sql):
    package, _policy = _released(db)
    with pytest.raises(DatabaseError):
        db.execute(text(sql), {"t": NOW, "id": package.id})


def test_revoked_package_rejects_late_supersede_fields(db):
    package, _policy = _released(db)
    svc.revoke(db, package, db.get(User, "freigeber"), reason="IC-Beschluss aufgehoben (Test)")
    db.commit()
    with pytest.raises(DatabaseError):
        db.execute(text("UPDATE reference_packages SET superseded_at = :t WHERE id = :id"),
                   {"t": NOW, "id": package.id})


def test_rejected_draft_rejects_late_submit_fields(db):
    package, _created = svc.import_draft(db, raw_text=_package_text(), filename=None,
                                         actor=db.get(User, "vorbereiter"))
    svc.reject(db, package, db.get(User, "freigeber"), reason="Synthetische Ablehnung")
    db.commit()
    with pytest.raises(DatabaseError):
        db.execute(text("UPDATE reference_packages SET submitted_by = 'vorbereiter', submitted_at = :t "
                        "WHERE id = :id"), {"t": NOW, "id": package.id})


def test_submit_without_submit_fields_violates_the_state_check(db):
    package, _created = svc.import_draft(db, raw_text=_package_text(), filename=None,
                                         actor=db.get(User, "vorbereiter"))
    db.commit()
    with pytest.raises(DatabaseError):
        db.execute(text("UPDATE reference_packages SET status = 'SUBMITTED' WHERE id = :id"), {"id": package.id})


def test_new_rows_only_as_draft(db):
    package, _created = svc.import_draft(db, raw_text=_package_text(), filename=None,
                                         actor=db.get(User, "vorbereiter"))
    pid = _existing_policy_id(db)
    db.commit()
    with pytest.raises(DatabaseError, match="nur als Entwurf"):
        db.execute(text(
            "INSERT INTO reference_packages (id, package_id, package_version, format_version, "
            "canonical_payload_json, content_sha256, status, prepared_by, prepared_at, submitted_by, submitted_at, "
            "released_by, released_at, materialized_policy_id, created_at, updated_at) "
            "SELECT 'x', 'eingeschleust', 9, format_version, canonical_payload_json, :h, 'RELEASED', prepared_by, "
            "prepared_at, prepared_by, :t, 'freigeber', :t, :pid, :t, :t FROM reference_packages WHERE id = :id"
        ), {"h": "a" * 64, "t": NOW, "id": package.id, "pid": pid})


def test_regular_workflow_still_passes_all_guards(db):
    package, policy = _released(db)
    second = _submitted(db, version=2)
    svc.approve(db, second, db.get(User, "freigeber"), seen_sha256=second.content_sha256)
    db.commit()
    assert db.get(ReferencePackage, package.id).status == "SUPERSEDED"
    svc.revoke(db, db.get(ReferencePackage, package.id), db.get(User, "freigeber"),
               reason="Alte Fassung zurueckgezogen (Test)")
    db.commit()
    assert db.get(ReferencePackage, package.id).status == "REVOKED"
    assert svc.verify_decision_chain(db) == []


# --- C-H207-04: Parser und Quellreferenz ----------------------------------------
_LOCAL_DRIVE = "D:"


@pytest.mark.parametrize("reference", [
    "../private/evidence.pdf",
    "Akten/ic.pdf",
    "~/ic.pdf",
    "~user/ic.pdf",
    _LOCAL_DRIVE + "\\Akten\\ic.pdf",
    _LOCAL_DRIVE + "/Akten/ic.pdf",
    "\\\\server\\share\\ic.pdf",
    "//server/share/ic.pdf",
    "/etc/ic.pdf",
    "file:///" + _LOCAL_DRIVE + "/ic.pdf",
    "FILE://server/ic.pdf",
    "http://example.org/ic.pdf",
    "https://user:pw@example.org/ic.pdf",
    "https://example.org:8443/ic.pdf",
    "https://localhost/ic.pdf",
    "https://example.org/../ic.pdf",
    "dokument:../ic.pdf",
    "dokument:a/b",
    "ic-protokoll:",
    "ic-protokoll: 7",
    "smb:server/ic",
])
def test_non_structured_or_local_source_references_are_refused(reference):
    payload = svc.template_package()
    payload["source_evidence"][0]["reference"] = reference
    payload["payload_sha256"] = svc.content_sha256(payload)
    with pytest.raises(lc.ReferencePackageError) as excinfo:
        svc.validate_package_text(json.dumps(payload, ensure_ascii=False))
    assert excinfo.value.reason_code == "REFERENCE_DATA_PACKAGE_INVALID"


@pytest.mark.parametrize("reference", [
    "ic-protokoll:IC-2026-11-07",
    "dokument:cma_2026.v2",
    "https://www.example.org/publikationen/cma-2026.pdf",
])
def test_structured_source_references_are_accepted(reference):
    payload = svc.template_package()
    payload["source_evidence"][0]["reference"] = reference
    payload["payload_sha256"] = svc.content_sha256(payload)
    assert svc.validate_package_text(json.dumps(payload, ensure_ascii=False)).payload


@pytest.mark.parametrize("needle, doubled", [
    ('"package_version": 1', '"package_version": 1, "package_version": 1'),
    ('"policy": {', '"policy": {"policy_name": "Schatten", '),
])
def test_duplicate_json_keys_are_refused_at_every_level(needle, doubled):
    raw = _package_text()
    assert needle in raw
    with pytest.raises(lc.ReferencePackageError) as excinfo:
        svc.validate_package_text(raw.replace(needle, doubled, 1))
    assert excinfo.value.reason_code == "REFERENCE_DATA_PACKAGE_INVALID"


def test_template_placeholder_imports_as_draft_but_can_never_be_submitted(db):
    raw = json.dumps(svc.raw_template_package(), ensure_ascii=False)
    package, created = svc.import_draft(db, raw_text=raw, filename=None, actor=db.get(User, "vorbereiter"))
    assert created and package.status == "DRAFT"
    with pytest.raises(lc.ReferencePackageError) as excinfo:
        svc.submit(db, package, db.get(User, "vorbereiter"))
    assert excinfo.value.reason_code == "REFERENCE_PACKAGE_EVIDENCE_PLACEHOLDER"
    assert db.get(ReferencePackage, package.id).status == "DRAFT"


def test_placeholder_scheme_under_another_title_is_still_a_placeholder(db):
    payload = svc.raw_template_package()
    payload["source_evidence"][0]["title"] = "Umbenannter Platzhalter"
    payload["payload_sha256"] = svc.content_sha256(payload)
    package, _created = svc.import_draft(db, raw_text=json.dumps(payload, ensure_ascii=False), filename=None,
                                         actor=db.get(User, "vorbereiter"))
    with pytest.raises(lc.ReferencePackageError) as excinfo:
        svc.submit(db, package, db.get(User, "vorbereiter"))
    assert excinfo.value.reason_code == "REFERENCE_PACKAGE_EVIDENCE_PLACEHOLDER"


def test_placeholder_is_also_refused_at_approval(db, monkeypatch):
    raw = json.dumps(svc.raw_template_package(), ensure_ascii=False)
    package, _created = svc.import_draft(db, raw_text=raw, filename=None, actor=db.get(User, "vorbereiter"))
    monkeypatch.setattr(lc, "_assert_no_placeholder_evidence", lambda payload: None)
    svc.submit(db, package, db.get(User, "vorbereiter"))
    monkeypatch.undo()
    with pytest.raises(lc.ReferencePackageError) as excinfo:
        svc.approve(db, package, db.get(User, "freigeber"), seen_sha256=package.content_sha256)
    assert excinfo.value.reason_code == "REFERENCE_PACKAGE_EVIDENCE_PLACEHOLDER"


# --- C-H207-05: Entscheidungs-Sequenz mit zwei echten Schreibern -----------------
def test_concurrent_decisions_get_unique_gapless_sequence(factory):
    barrier = threading.Barrier(2)
    errors: list[BaseException] = []

    def worker(version: int) -> None:
        try:
            with factory() as session:
                barrier.wait(timeout=10)
                svc.import_draft(session, raw_text=_package_text(version), filename=None,
                                 actor=session.get(User, "vorbereiter"))
                session.commit()
        except BaseException as exc:  # pragma: no cover - im Fehlerfall Diagnose
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(v,)) for v in (11, 12)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)
    assert not errors, errors
    with factory() as session:
        seqs = [row.seq for row in session.query(ReferencePackageDecision).order_by(ReferencePackageDecision.seq)]
        assert seqs == [1, 2]
        assert svc.verify_decision_chain(session) == []


def test_sequence_collision_is_a_typed_conflict(db, monkeypatch):
    package = _submitted(db)
    db.commit()
    real_query = db.query

    class _Stale:
        def __init__(self, inner):
            self._inner = inner

        def order_by(self, *args):
            return self

        def first(self):
            return None  # simuliert einen Schreiber mit veralteter Sicht

    def fake_query(*entities):
        if entities == (ReferencePackageDecision,):
            return _Stale(real_query(*entities))
        return real_query(*entities)

    monkeypatch.setattr(db, "query", fake_query)
    with pytest.raises(lc.ReferencePackageError) as excinfo:
        svc.reject(db, package, db.get(User, "freigeber"), reason="Ablehnung mit Kollision")
    assert excinfo.value.reason_code == "REFERENCE_PACKAGE_CONFLICT"


# --- H-210 Pflichtfix 3: Linie aus der Paket-Abstammung, nie aus dem Namen ------
def test_package_update_keeps_its_line_even_if_an_unrelated_same_name_line_is_newer(db):
    package_v1, policy_v1 = _released(db)
    original_line = policy_v1.policy_line_id
    collision = new_draft_version(db, policy_v1, now=NOW, created_by="freigeber")
    collision.policy_line_id = "synthetisch-fremde-linie"
    db.commit()
    package_v2, created = svc.import_draft(
        db, raw_text=_package_text(package_v1.package_version + 1, package_id=package_v1.package_id),
        filename=None, actor=db.get(User, "vorbereiter"))
    assert created
    svc.submit(db, package_v2, db.get(User, "vorbereiter"))
    policy_v2 = svc.approve(db, package_v2, db.get(User, "freigeber"), seen_sha256=package_v2.content_sha256)
    db.commit()
    assert policy_v2.policy_line_id == original_line
    assert db.get(OptimizerPolicy, collision.id).policy_line_id == "synthetisch-fremde-linie"
    assert ic_release_for(policy_v2)[0] == "RELEASED"


def test_another_package_with_the_same_policy_name_starts_its_own_line(db):
    package_a, policy_a = _released(db)
    package_b, created = svc.import_draft(
        db, raw_text=_package_text(1, package_id=package_a.package_id + "-anderes"),
        filename=None, actor=db.get(User, "vorbereiter"))
    assert created
    svc.submit(db, package_b, db.get(User, "vorbereiter"))
    policy_b = svc.approve(db, package_b, db.get(User, "freigeber"), seen_sha256=package_b.content_sha256)
    db.commit()
    assert policy_b.policy_name == policy_a.policy_name
    assert policy_b.policy_line_id and policy_b.policy_line_id != policy_a.policy_line_id


# --- H-210 Pflichtfix 2: nicht lesbares frueheres Konto = keine belegte zweite Person
def test_unreadable_earlier_actor_counts_as_the_same_person(db):
    from types import SimpleNamespace

    approver = db.get(User, "freigeber")
    ghost = SimpleNamespace(id="pkg-x", prepared_by="nicht-lesbar", submitted_by=None)
    assert lc._same_person_as_earlier_actor(db, approver, ghost) is True
    known = SimpleNamespace(id="pkg-y", prepared_by="vorbereiter", submitted_by="vorbereiter")
    assert lc._same_person_as_earlier_actor(db, approver, known) is False
