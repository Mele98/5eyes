"""H8 C-2 (Compliance-Audit 2026-11-07, Dok. 104, Luecke 2): Kundeninformation
nach Art. 8/9 FIDLEG.

Rechtliche Angaben der Firma ohne Vorbelegung (auditiert), Kundeninformations-
PDF aus diesen Daten, Abgabenachweis (Zeitpunkt, Version, Hash) und Gate vor
Finalisierung/Vertragsunterzeichnung. An der Basis r5/h3-monolith-extract @
26061b77 rot: weder Tabellen noch Endpunkte noch Gate existieren.
"""
from __future__ import annotations

import sys
from pathlib import Path

TESTS_ROOT = Path(__file__).resolve().parent
if str(TESTS_ROOT) not in sys.path:
    sys.path.insert(0, str(TESTS_ROOT))

from h8_support import NOW, TENANT, Req, alembic_cfg, codes, mandate, sf, user  # noqa: E402,F401

import json  # noqa: E402
from datetime import datetime, timedelta, timezone  # noqa: E402

import pytest  # noqa: E402
from fastapi import HTTPException  # noqa: E402
from pydantic import ValidationError  # noqa: E402
from sqlalchemy import text  # noqa: E402

from core.reason_codes import DomainError  # noqa: E402
from database import new_uuid  # noqa: E402
from models import review  # noqa: E402
from models.clients import Client  # noqa: E402
from models.mandates import Mandate  # noqa: E402
from models.review import AuditLog, ClientInformationDelivery, ContractDocument  # noqa: E402
from models.tenant import Tenant  # noqa: E402
from models.users import User  # noqa: E402
from routers.review import (  # noqa: E402
    get_tenant_legal_profile, record_client_information_delivery, sign_document,
    update_tenant_legal_profile,
)
from schemas.review import (  # noqa: E402
    ClientInformationDeliveryCreate, ContractDocumentSign, TenantLegalProfileUpdate,
)
from services import recommendation_release_gate as gate  # noqa: E402

from client_onboarding_fixture import (  # noqa: E402
    ensure_test_contract_layer_tenant, ensure_test_legal_profile, record_test_client_information,
    satisfy_client_onboarding,
)
from test_optimizer_shadow_mode import session_factory  # noqa: E402,F401

def test_fresh_tenant_has_no_prefilled_legal_data_and_names_every_missing_field(sf):
    with sf() as db:
        resp = get_tenant_legal_profile(db=db, current_user=user(db, "adm-1"))
    assert resp.present is False
    for name in ("legal_name", "address_street", "ombudsman_name", "supervisory_authority",
                 "supervisory_organisation", "contact_email"):
        assert getattr(resp, name) is None, name
    assert {"legal_name", "address_street", "address_city", "address_country", "business_activity",
            "supervision_type", "ombudsman_name", "ombudsman_address", "contact_phone"} <= set(resp.missing_fields)
    assert resp.complete is False


def test_legal_profile_update_is_admin_audited_field_by_field_and_revisioned(sf):
    with sf() as db:
        body = TenantLegalProfileUpdate(legal_name="Muster VV AG", address_country="ch",
                                        supervision_type="vermoegensverwalter_finig")
        resp = update_tenant_legal_profile(body=body, request=Req(), db=db, current_user=user(db, "adm-1"))
        assert resp.revision == 1 and resp.address_country == "CH"
        # Aufsichtsstatus VV verlangt Aufsichtsbehoerde und AO.
        assert {"supervisory_authority", "supervisory_organisation"} <= set(resp.missing_fields)
        resp2 = update_tenant_legal_profile(
            body=TenantLegalProfileUpdate(legal_name="Muster VV AG"), request=Req(), db=db,
            current_user=user(db, "adm-1"),
        )
        assert resp2.revision == 1  # keine inhaltliche Aenderung -> keine neue Revision
        rows = db.query(AuditLog).filter(AuditLog.table_name == "tenant_legal_profiles").all()
        assert sorted(r.field_name for r in rows) == ["address_country", "legal_name", "supervision_type"]
        legal = next(r for r in rows if r.field_name == "legal_name")
        assert legal.old_value is None and legal.new_value == "Muster VV AG"


def test_tier1_admin_without_tenant_uses_default_tenant_like_the_rest_of_ares(sf):
    """Bootstrap-Admin (Tier 1) hat tenant_id NULL -> Standard-Mandant 'main',
    wie services/auth.py::_resolve_tenant_id_for_user und routers/mandates.py."""
    from models.tenant import DEFAULT_TENANT_ID

    assert gate._DEFAULT_TENANT_ID == DEFAULT_TENANT_ID
    with sf() as db:
        db.add(Tenant(id=DEFAULT_TENANT_ID, display_name="Main", slug="main-h8", created_at=NOW, updated_at=NOW))
        db.add(User(id="adm-t1", username="adm-t1", password_hash="x", full_name="T1", role="admin",
                    is_active=1, tenant_id=None, created_at=NOW, updated_at=NOW))
        db.add(Client(id="c-t1", tenant_id=None, client_number="K-T1", first_name="A", last_name="B",
                      advisor_id="adm-t1", created_at=NOW, updated_at=NOW))
        db.add(Mandate(id="m-t1", tenant_id=None, client_id="c-t1", mandate_number="M-T1",
                       mandate_type="Vermögensverwaltung", opened_at=NOW, created_at=NOW, updated_at=NOW))
        db.commit()
        admin = user(db, "adm-t1")
        resp = update_tenant_legal_profile(body=TenantLegalProfileUpdate(legal_name="Firma T1"),
                                           request=Req(), db=db, current_user=admin)
        assert resp.tenant_id == DEFAULT_TENANT_ID and resp.legal_name == "Firma T1"
        mandate = db.query(Mandate).filter(Mandate.id == "m-t1").first()
        assert gate.mandate_tenant_id(db, mandate) == DEFAULT_TENANT_ID
        assert gate.load_tenant_legal_profile(db, gate.mandate_tenant_id(db, mandate))["legal_name"] == "Firma T1"


def test_adviser_register_status_requires_register_reference_not_ao():
    profile = {k: "x" for k in ("legal_name", "address_street", "address_postal_code", "address_city",
                                "business_activity", "ombudsman_name", "ombudsman_address", "contact_email")}
    profile.update(address_country="CH", supervision_type="anlageberater_ohne_prudenzielle_aufsicht")
    assert gate.legal_profile_missing_fields(profile) == ["license_reference"]
    profile["license_reference"] = "Beraterregister X, Nr. 1"
    assert gate.legal_profile_missing_fields(profile) == []
    profile["supervision_type"] = "erfunden"
    assert gate.legal_profile_missing_fields(profile) == ["supervision_type"]

def test_gate_names_missing_company_data_and_missing_delivery_with_owner_hints(sf):
    with sf() as db:
        findings = gate.client_onboarding_findings(db, mandate(db))
    found = [f["reason_code"] for f in findings]
    assert found[:2] == ["CLIENT_INFORMATION_TENANT_DATA_MISSING", "CLIENT_INFORMATION_NOT_DELIVERED"]
    tenant_finding = findings[0]
    assert "Ombudsstelle: Name" in tenant_finding["owner_action"]
    assert "Administration > Rechtliche Angaben" in tenant_finding["owner_action"]
    assert all(f["owner_action"] for f in findings)


def test_foreign_seat_is_not_silently_released(sf):
    with sf() as db:
        satisfy_client_onboarding(db, mandate(db), actor_id="adv-1")
        ensure_test_legal_profile(db, TENANT, address_country="DE")
        db.commit()
        # C-890-01: die KYC-Bestaetigung ist an die CH-Policy gebunden; mit
        # dem Sitz DE gilt diese Bindung nicht mehr und fuer DE fehlt eine
        # Wiedervorlage-Policy (beides fail-closed).
        assert codes(db) == [
            "CLIENT_INFORMATION_REGIME_UNSUPPORTED",
            "KYC_REVIEW_POLICY_BINDING_INVALID",
            "KYC_REVIEW_POLICY_MISSING",
        ]


def test_client_information_deliveries_are_append_only(sf):
    with sf() as db:
        satisfy_client_onboarding(db, mandate(db), actor_id="adv-1")
        db.commit()
    with sf() as db:
        with pytest.raises(Exception, match="immutable"):
            db.execute(text("UPDATE client_information_deliveries SET delivered_at = 'x'"))
        db.rollback()
        with pytest.raises(Exception, match="immutable"):
            db.execute(text("DELETE FROM client_information_deliveries"))
        db.rollback()


def test_information_handed_over_after_contract_conclusion_blocks(sf):
    with sf() as db:
        satisfy_client_onboarding(db, mandate(db), actor_id="adv-1")
        # Die Fixture-Abgabe ungueltig machen; massgebend ist die spaete Abgabe unten.
        db.query(ContractDocument).filter(ContractDocument.document_type == "Kundeninformation").update(
            {"checksum_sha256": "0" * 64}
        )
        db.add(ContractDocument(
            id="vertrag-1", mandate_id="m-1", document_type="Beratungsvertrag", title="Vertrag",
            status="Teilweise unterzeichnet", signed_by_advisor=1, signed_by_client=0,
            signed_at="2026-01-01T10:00:00.000Z", version=1, created_by="adv-1",
            created_at=NOW, updated_at=NOW,
        ))
        record_test_client_information(db, mandate(db), actor_id="adv-1",
                                       delivered_at="2026-02-01T10:00:00.000Z")
        db.commit()
        findings = gate.client_onboarding_findings(db, mandate(db))
    assert [f["reason_code"] for f in findings] == ["CLIENT_INFORMATION_DELIVERED_AFTER_CONTRACT"]
    assert findings[0]["contract_concluded_at"] == "2026-01-01T10:00:00.000Z"


def test_delivery_whose_archived_pdf_hash_changed_does_not_count(sf):
    with sf() as db:
        satisfy_client_onboarding(db, mandate(db), actor_id="adv-1")
        db.query(ContractDocument).filter(ContractDocument.document_type == "Kundeninformation").update(
            {"checksum_sha256": "0" * 64}
        )
        db.commit()
        assert codes(db) == ["CLIENT_INFORMATION_NOT_DELIVERED"]


def test_contract_signature_blocked_before_any_mutation(sf):
    with sf() as db:
        db.add(ContractDocument(
            id="vertrag-2", mandate_id="m-1", document_type="Beratungsvertrag", title="Vertrag",
            status="Bereit", signed_by_advisor=0, signed_by_client=0, version=1,
            checksum_sha256="a" * 64, pdf_base64="JVBERg==", created_by="adv-1",
            created_at=NOW, updated_at=NOW,
        ))
        db.commit()
        body = ContractDocumentSign(signed_by_advisor=True, signature_image="data:image/png;base64,AAAA",
                                    signer_name="Berater")
        with pytest.raises(DomainError) as exc:
            sign_document(mandate_id="m-1", doc_id="vertrag-2", body=body, request=Req(), db=db,
                          current_user=user(db, "adv-1"))
        assert exc.value.reason_code == "CLIENT_ONBOARDING_INCOMPLETE"
        assert exc.value.http_status == 409
        assert "CLIENT_INFORMATION_NOT_DELIVERED" in exc.value.extra["finding_codes"]
        db.rollback()
        doc = db.query(ContractDocument).filter(ContractDocument.id == "vertrag-2").first()
        assert doc.signed_by_advisor == 0 and doc.signed_at is None


@pytest.fixture()
def ready_run(session_factory):
    from test_finalize_conflict_evidence_gate import _ready_run

    return _ready_run(session_factory, suffix="h8", client_onboarding=False)


def test_finalization_requires_client_information_and_kyc(session_factory, ready_run):
    from test_finalize_conflict_evidence_gate import _finalize

    advisor_id, mandate_id, run_id = ready_run
    with pytest.raises(DomainError) as exc:
        _finalize(session_factory, mandate_id, run_id, advisor_id)
    assert exc.value.reason_code == "CLIENT_ONBOARDING_INCOMPLETE"
    assert exc.value.http_status == 422
    assert {"CLIENT_INFORMATION_TENANT_DATA_MISSING", "CLIENT_INFORMATION_NOT_DELIVERED"} <= set(
        exc.value.extra["finding_codes"])
    with session_factory() as db:
        run = db.query(review.RecommendationRun).filter(review.RecommendationRun.id == run_id).first()
        assert run.result_status == "Draft"
        satisfy_client_onboarding(db, db.query(Mandate).filter(Mandate.id == mandate_id).first())
        db.commit()
    result = _finalize(session_factory, mandate_id, run_id, advisor_id)
    assert result.result_status == "Final"


def _archive_kundeninformation(db, profile_hash: str, version: str = gate.CLIENT_INFORMATION_TEMPLATE_VERSION):
    doc = ContractDocument(
        id=new_uuid(), mandate_id="m-1", document_type="Kundeninformation", title="KI",
        status="Archiviert", signed_by_advisor=0, signed_by_client=0, version=1,
        checksum_sha256="b" * 64, content_json=json.dumps({
            "template_version": version, "legal_profile_hash": profile_hash, "legal_profile_revision": 1,
        }), created_by="adv-1", created_at=NOW, updated_at=NOW,
    )
    db.add(doc)
    db.commit()
    return doc


def test_delivery_endpoint_records_hash_version_and_rejects_outdated_or_future(sf):
    with sf() as db:
        profile = ensure_test_legal_profile(db, TENANT)
        db.commit()
        current = _archive_kundeninformation(db, profile.profile_hash)
        stale = _archive_kundeninformation(db, "f" * 64)
        adv = user(db, "adv-1")
        past = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
        with pytest.raises(HTTPException) as exc:
            record_client_information_delivery(
                mandate_id="m-1", body=ClientInformationDeliveryCreate(
                    contract_document_id=stale.id, delivered_at=past, delivery_channel="post"),
                request=Req(), db=db, current_user=adv)
        assert exc.value.detail["reason_code"] == "CLIENT_INFORMATION_OUTDATED"
        future = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()
        with pytest.raises(HTTPException) as exc:
            record_client_information_delivery(
                mandate_id="m-1", body=ClientInformationDeliveryCreate(
                    contract_document_id=current.id, delivered_at=future, delivery_channel="post"),
                request=Req(), db=db, current_user=adv)
        assert exc.value.detail["reason_code"] == "CLIENT_INFORMATION_DELIVERY_IN_FUTURE"
        rec = record_client_information_delivery(
            mandate_id="m-1", body=ClientInformationDeliveryCreate(
                contract_document_id=current.id, delivered_at=past, delivery_channel="persoenlich_papier"),
            request=Req(), db=db, current_user=adv)
        assert rec.pdf_sha256 == "b" * 64
        assert rec.template_version == gate.CLIENT_INFORMATION_TEMPLATE_VERSION
        assert rec.legal_profile_hash == profile.profile_hash
        assert rec.delivered_at.endswith("Z") and len(rec.delivery_hash) == 64
        assert "CLIENT_INFORMATION_NOT_DELIVERED" not in codes(db)


def test_delivered_at_without_timezone_is_rejected():
    with pytest.raises(ValidationError):
        ClientInformationDeliveryCreate(contract_document_id="d", delivered_at="2026-11-01T10:00:00",
                                        delivery_channel="post")


def test_kundeninformation_pdf_fail_closed_then_archived_with_profile_binding(sf):
    from routers.pdf_reports import get_kundeninformation_pdf

    with sf() as db:
        adv = user(db, "adv-1")
        with pytest.raises(HTTPException) as exc:
            get_kundeninformation_pdf(mandate_id="m-1", request=Req(), db=db, current_user=adv)
        assert exc.value.status_code == 409
        assert exc.value.detail["reason_code"] == "CLIENT_INFORMATION_TENANT_DATA_MISSING"
        assert "ombudsman_name" in exc.value.detail["missing_fields"]
        profile = ensure_test_legal_profile(db, TENANT)
        db.commit()
        # H-179 D-1: ohne freigegebenen Abschnitt Datenbearbeitung kein Dokument.
        with pytest.raises(HTTPException) as privacy:
            get_kundeninformation_pdf(mandate_id="m-1", request=Req(), db=db, current_user=adv)
        assert privacy.value.detail["reason_code"] == "CLIENT_INFORMATION_PRIVACY_MISSING"
        ensure_test_contract_layer_tenant(db, TENANT, actor_id="adm-1")
        db.commit()
        resp = get_kundeninformation_pdf(mandate_id="m-1", request=Req(), db=db, current_user=adv)
        assert resp.body.startswith(b"%PDF")
        doc = db.query(ContractDocument).filter(ContractDocument.document_type == "Kundeninformation").one()
        meta = json.loads(doc.content_json)
        assert meta["legal_profile_hash"] == profile.profile_hash
        assert meta["template_version"] == gate.CLIENT_INFORMATION_TEMPLATE_VERSION
        assert resp.headers["X-Client-Information-Byte-Sha256"] == doc.checksum_sha256
        # Render-once: unveraenderte Daten -> dieselbe archivierte Fassung.
        again = get_kundeninformation_pdf(mandate_id="m-1", request=Req(), db=db, current_user=adv)
        assert again.body == resp.body
        assert db.query(ContractDocument).filter(ContractDocument.document_type == "Kundeninformation").count() == 1


def test_kundeninformation_text_contains_owner_data_and_no_invented_values(sf):
    from routers.pdf_reports import _build_kundeninformation_data
    from services.pdf.documents.vertrag import build_kundeninformation_flowables  # noqa: F401

    with sf() as db:
        profile = ensure_test_legal_profile(db, TENANT, ombudsman_name="Meine Ombudsstelle")
        db.commit()
        data = _build_kundeninformation_data(db, mandate(db), gate.load_tenant_legal_profile(db, TENANT))
    labels = dict(data.provider_lines)
    assert labels["Firma"] == profile.legal_name
    assert labels["Aufsichtsorganisation"] == profile.supervisory_organisation
    assert data.ombudsman_name == "Meine Ombudsstelle"
    assert data.mandate_type == "Anlageberatung"
    assert data.economic_ties == ("Für dieses Mandat sind keine wirtschaftlichen Bindungen an Dritte erfasst.",)
    assert data.cost_lines == ()  # kein Kostenausweis -> Hinweis statt erfundener Zahlen
    assert "Ex-ante-Kostenausweis" in data.cost_note


def test_single_alembic_head_is_h8_revision():
    # H10 (2026-11-11): Folgerevisionen haengen an d8e4b2a6c1f9; geprueft wird
    # die Kette mit genau einem Head, nicht mehr der Head selbst.
    from alembic.script import ScriptDirectory

    script = ScriptDirectory.from_config(alembic_cfg("sqlite://"))
    # C-890-01: f4c2e8a6d1b3 (Wiedervorlage-Policy), Nachtrag 2: a7d3c9e1f5b2
    # (Ablehnungen der Zweitfreigabe), Nachtrag 3: d66fbf0588e3 (Konto-Herkunft,
    # ein Entscheid je Bestaetigung).
    # RC-CH-1 Teil 2a (I-03, Drehbuch v2 / CCX-Vertrag Abschnitt 2): H8 folgt auf
    # H7, H4 a9d4e2c6f1b3 haengt hinter H8, C-890-01 hinter H4, H10 hinter
    # C-890-01; genau ein Head, jede Kante exakt geprueft.
    heads = script.get_heads()
    assert len(heads) == 1, heads
    assert "d8e4b2a6c1f9" in {rev.revision for rev in script.walk_revisions("base", heads[0])}
    # RC-CH-1 Teil 2b: E2 (f3a8c1e5b7d2 -> c4e8a2f6b9d1 -> e7b3d9f1a2c4) hinter H10.
    # CCX-P1 (Platz CCX_P1_REV): 2c62f9012c73 haengt an e7b3d9f1a2c4.
    # CCX-P2 (Platz CCX_P2_REV): d868f4eaa028 haengt an 2c62f9012c73.
    # CCX-P3 (Platz CCX_P3_REV): 6814c14575e9 haengt an d868f4eaa028.
    # CCX-P4 (Platz CCX_P4_REV): 24e7606245d3 haengt an 6814c14575e9.
    # H12 (N-910-14): b3f1c9d2e4a7 haengt an 24e7606245d3.
    # K1 (Property-Gate): 63332bb56098 haengt an b3f1c9d2e4a7 (Integration H12+K1).
    # H-179 L2/L3: c7e1a9d3f5b2 (Vertragsschicht) haengt an 74e3e973ea09 (CCX-P5b).
    # CCX-P5 (Platz CCX_P5_REV): c2546c196134 haengt an 63332bb56098.
    assert heads == ["e7c4a9b2d6f1"]  # pk69h Kettenkopf hinter D1-12 Handelskalender je Jahresrendite hinter H-328 Tageskurs-Herkunft hinter H-314 W4-1 Produkt-Beta hinter W4-4 Planungsstandard Lebensdauer hinter H-316 Seitengebuehren hinter R-00d Fehlbetrags-Snapshot hinter H-297 Produktdaten-Pruefstatus hinter H-292 BT-18 Zinsreihen-Quarantaene hinter H-292 BT-11 Renditeschluessel hinter H-292 BT-12 Renditeprovenienz hinter K-26 CMA-Index je Firma hinter K-25c MWST-Status der Firma hinter K-25b exakter Wechselkurs hinter E-Mail je Firma eindeutig (H-287) hinter H-226 B2c Register der Schluesselversionen hinter H-226 B8 Worker-Fencing hinter H-226 B6 Importauftraege hinter H-226 B7 Ereignis-Outbox hinter H-226 B5f PG-002 hinter H-226 B5c Feldhoheit/Sync-Ledger hinter H-226 B5a Integrationskernel hinter H-226 B3a OIDC hinter H-226 B4b Rate-Limit hinter H-226 B4a Machine Principals hinter H-226 B2 KEK-Umschlag hinter C-H225-03 hinter H-222 Seed-BIGINT hinter H-208-Haertung hinter H-206 hinter C-COMP-02 V2 hinter C-COMP-02 hinter K3 hinter L2d hinter L2c hinter H-179 hinter CCX-P5b hinter CCX-P5
    chain = [
        ("e7c4a9b2d6f1", "d3b9f6a1c8e7"),
        ("d3b9f6a1c8e7", "c4d8e2a6f9b1"),
        ("c4d8e2a6f9b1", "b4d8e2f6a1c3"),
        ("b4d8e2f6a1c3", "b7d4e2a9c615"),
        ("b7d4e2a9c615", "a9e4c2f7b316"),
        ("a9e4c2f7b316", "e3c7a9d2f5b1"),
        ("e3c7a9d2f5b1", "d7a1c4e9b2f6"),
        ("d7a1c4e9b2f6", "c5a8e3f2b7d4"),
        ("c5a8e3f2b7d4", "f1d6b3a8c2e5"),
        ("f1d6b3a8c2e5", "b7e2c4a9d1f6"),
        ("b7e2c4a9d1f6", "a8c4e1f7d2b9"),
        ("a8c4e1f7d2b9", "c25e7a3d9b16"),
        ("c25e7a3d9b16", "b25f1e10a9c4"),
        ("b25f1e10a9c4", "a24e1f7c5b90"),
        ("a24e1f7c5b90", "f4b8d2a6c9e3"),
        ("f4b8d2a6c9e3", "0160355f4282"),
        ("0160355f4282", "c8e2f6a4b9d3"),
        ("c8e2f6a4b9d3", "a5c3e9b7d1f8"),
        ("a5c3e9b7d1f8", "e4a7c1f9b3d6"),
        ("e4a7c1f9b3d6", "b2d8f4a6c1e3"),
        ("b2d8f4a6c1e3", "b7e3d9f1c5a2"),
        ("b7e3d9f1c5a2", "d5e1b9c3a7f4"),
        ("d5e1b9c3a7f4", "a3f9c1e7b5d2"),
        ("a3f9c1e7b5d2", "e6d2a8c4f1b7"),
        ("e6d2a8c4f1b7", "c4b8e2a6d1f9"),
        ("c4b8e2a6d1f9", "f1e7c3a9b5d4"),
        ("f1e7c3a9b5d4", "a9c4e2f7b1d3"),
        ("a9c4e2f7b1d3", "b5e2c9d4a7f1"),
        ("b5e2c9d4a7f1", "e5f1a3c7d9b2"),
        ("e5f1a3c7d9b2", "a7c3e9f1d2b4"),
        ("a7c3e9f1d2b4", "4b8e2d6f1a9c"),
        ("4b8e2d6f1a9c", "9f4c2a7e1b63"),
        ("9f4c2a7e1b63", "d3b7e1f9a5c2"),
        ("d3b7e1f9a5c2", "f3c8a1d6b2e4"),
        ("f3c8a1d6b2e4", "e2b7c4d9a1f3"),
        ("e2b7c4d9a1f3", "c7e1a9d3f5b2"),
        ("c7e1a9d3f5b2", "74e3e973ea09"),
        ("c2546c196134", "63332bb56098"),
        ("74e3e973ea09", "c2546c196134"),
        ("63332bb56098", "b3f1c9d2e4a7"),
        ("b3f1c9d2e4a7", "24e7606245d3"),
        ("24e7606245d3", "6814c14575e9"),
        ("6814c14575e9", "d868f4eaa028"),
        ("d868f4eaa028", "2c62f9012c73"),
        ("2c62f9012c73", "e7b3d9f1a2c4"),
        ("e7b3d9f1a2c4", "c4e8a2f6b9d1"), ("c4e8a2f6b9d1", "f3a8c1e5b7d2"),
        ("f3a8c1e5b7d2", "f2a4c6e8b0d1"),
        ("f2a4c6e8b0d1", "e8f1b3c5a7d9"), ("e8f1b3c5a7d9", "c4e8a2f6d0b7"),
        ("c4e8a2f6d0b7", "a7c3e9f1b5d2"), ("a7c3e9f1b5d2", "f4b8d2e6a3c7"),
        ("f4b8d2e6a3c7", "e2f7c4a9d1b3"), ("e2f7c4a9d1b3", "d66fbf0588e3"),
        ("d66fbf0588e3", "a7d3c9e1f5b2"), ("a7d3c9e1f5b2", "f4c2e8a6d1b3"),
        ("f4c2e8a6d1b3", "a9d4e2c6f1b3"), ("a9d4e2c6f1b3", "d8e4b2a6c1f9"),
        ("d8e4b2a6c1f9", "e1c6a7d4b2f9"),
    ]
    for revision, parent in chain:
        assert script.get_revision(revision).down_revision == parent, revision


def test_alembic_postgres_ddl_creates_client_information_tables_and_triggers():
    from h8_support import h8_postgres_ddl

    ddl = h8_postgres_ddl()
    for table in ("tenant_legal_profiles", "client_information_deliveries"):
        assert f"CREATE TABLE {table}" in ddl, table
    assert "CREATE TRIGGER trg_client_information_deliveries_immutable" in ddl



# ---------------------------------------------------------------------------
# N-890-01: Vor-Ort-Signatur gated + zaehlt als Vertragsabschluss
# ---------------------------------------------------------------------------


def _contract_doc(db, doc_id="vertrag-os", doc_type="Beratungsvertrag"):
    doc = ContractDocument(
        id=doc_id, mandate_id="m-1", document_type=doc_type, title="Vertrag", status="Bereit",
        signed_by_advisor=0, signed_by_client=0, version=1, checksum_sha256="c" * 64,
        pdf_base64="JVBERg==", created_by="adv-1", created_at=NOW, updated_at=NOW,
    )
    db.add(doc)
    db.commit()
    return doc


def test_onsite_signature_release_gates_include_client_onboarding_and_audit(sf):
    from routers.onsite_signature import _release_gates

    with sf() as db:
        doc = _contract_doc(db)
        blocked: list[str] = []
        with pytest.raises(DomainError) as exc:
            _release_gates(db, mandate(db), doc, current_user=user(db, "adv-1"), request=None,
                           on_blocked=blocked.append)
        assert exc.value.reason_code == "CLIENT_ONBOARDING_INCOMPLETE"
        assert blocked == ["CLIENT_ONBOARDING_INCOMPLETE"]
        audit = db.query(AuditLog).filter(AuditLog.field_name == "onsite_signature_blocked").all()
        assert [a.new_value for a in audit] == ["CLIENT_ONBOARDING_INCOMPLETE"]


def _dummy_row(model, **values):
    row = model()
    for column in model.__table__.columns:
        if column.name in values:
            setattr(row, column.name, values[column.name])
        elif not column.nullable and column.default is None and column.server_default is None:
            setattr(row, column.name, 0 if str(column.type).upper().startswith(("INT", "BIGINT")) else "x")
    return row


def test_onsite_customer_signature_counts_as_contract_conclusion(sf):
    from models.onsite_signature import OnsiteSignatureEvidence

    with sf() as db:
        satisfy_client_onboarding(db, mandate(db), actor_id="adv-1")
        db.add(_dummy_row(OnsiteSignatureEvidence, id="ev-1", tenant_id=TENANT, mandate_id="m-1", client_id="c-1",
                          document_type="Beratungsvertrag", signed_at="1999-06-01T10:00:00.000Z"))
        db.commit()
        assert gate.contract_concluded_at(db, "m-1") == "1999-06-01T10:00:00.000Z"
        # Fixture-Abgabe stammt von 2000 -> nach dem Vor-Ort-Abschluss.
        assert "CLIENT_INFORMATION_DELIVERED_AFTER_CONTRACT" in codes(db)


# ---------------------------------------------------------------------------
# N-890-02: keine Rueckdatierung vor die Fassung bzw. ueber den Abschluss
# ---------------------------------------------------------------------------


def test_delivery_cannot_predate_the_document_or_be_silently_backdated(sf):
    with sf() as db:
        profile = ensure_test_legal_profile(db, TENANT)
        db.commit()
        doc = _archive_kundeninformation(db, profile.profile_hash)
        adv = user(db, "adv-1")
        with pytest.raises(HTTPException) as exc:
            record_client_information_delivery(
                mandate_id="m-1", body=ClientInformationDeliveryCreate(
                    contract_document_id=doc.id, delivered_at="2020-01-01T10:00:00+00:00",
                    delivery_channel="post"),
                request=Req(), db=db, current_user=adv)
        assert exc.value.detail["reason_code"] == "CLIENT_INFORMATION_DELIVERY_BEFORE_DOCUMENT"
        three_days_ago = (datetime.now(timezone.utc) - timedelta(days=3)).isoformat()
        # Fassung erstellt vor 4 Tagen, Uebergabe vor 3 Tagen -> Begruendung Pflicht.
        db.query(ContractDocument).filter(ContractDocument.id == doc.id).update(
            {"created_at": (datetime.now(timezone.utc) - timedelta(days=4)).strftime("%Y-%m-%dT%H:%M:%S.000Z")})
        db.commit()
        with pytest.raises(HTTPException) as exc:
            record_client_information_delivery(
                mandate_id="m-1", body=ClientInformationDeliveryCreate(
                    contract_document_id=doc.id, delivered_at=three_days_ago, delivery_channel="post"),
                request=Req(), db=db, current_user=adv)
        assert exc.value.detail["reason_code"] == "CLIENT_INFORMATION_BACKDATING_REASON_REQUIRED"
        rec = record_client_information_delivery(
            mandate_id="m-1", body=ClientInformationDeliveryCreate(
                contract_document_id=doc.id, delivered_at=three_days_ago, delivery_channel="post",
                backdating_reason="Papierquittung im Dossier, Erfassung nachgeholt"),
            request=Req(), db=db, current_user=adv)
        assert rec.delivery_timing == "vor_vertragsabschluss"
        assert rec.backdating_reason.startswith("Papierquittung")


def test_delivery_recorded_after_contract_conclusion_is_marked_late_and_blocks(sf):
    with sf() as db:
        profile = ensure_test_legal_profile(db, TENANT)
        from client_onboarding_fixture import confirm_test_kyc

        confirm_test_kyc(db, "c-1", actor_id="adv-1", tenant_id=TENANT)
        db.add(ContractDocument(
            id="vertrag-alt", mandate_id="m-1", document_type="Beratungsvertrag", title="Vertrag",
            status="Teilweise unterzeichnet", signed_by_advisor=1, signed_by_client=0,
            signed_at="2026-06-01T10:00:00.000Z", version=1, created_by="adv-1",
            created_at=NOW, updated_at=NOW,
        ))
        db.commit()
        doc = _archive_kundeninformation(db, profile.profile_hash)
        db.query(ContractDocument).filter(ContractDocument.id == doc.id).update(
            {"created_at": "2026-05-01T00:00:00.000Z"})
        db.commit()
        # Probe 2 der Pruefrunde: Bestandsvertrag, Abgabe "2026-05-20" heute erfasst.
        rec = record_client_information_delivery(
            mandate_id="m-1", body=ClientInformationDeliveryCreate(
                contract_document_id=doc.id, delivered_at="2026-05-20T10:00:00+00:00",
                delivery_channel="persoenlich_papier",
                backdating_reason="Bestandskunde, Uebergabe nachgetragen"),
            request=Req(), db=db, current_user=user(db, "adv-1"))
        assert rec.delivery_timing == "nachtraeglich"
        findings = gate.client_onboarding_findings(db, mandate(db))
        assert "CLIENT_INFORMATION_DELIVERED_AFTER_CONTRACT" in [f["reason_code"] for f in findings]
        assert any("nachträglich" in f["message"] for f in findings)


def test_tampered_delivery_seal_does_not_count(sf):
    with sf() as db:
        satisfy_client_onboarding(db, mandate(db), actor_id="adv-1")
        db.commit()
        assert "CLIENT_INFORMATION_NOT_DELIVERED" not in codes(db)
        db.execute(text("DROP TRIGGER trg_client_information_deliveries_no_update"))
        db.execute(text("UPDATE client_information_deliveries SET delivered_at = '1990-01-01T00:00:00.000Z'"))
        db.commit()
        assert "CLIENT_INFORMATION_NOT_DELIVERED" in codes(db)


# ---------------------------------------------------------------------------
# N-890-04 / -07 / -11: Inhalt und Fusszeile der Kundeninformation
# ---------------------------------------------------------------------------


def test_company_retrocession_policy_is_printed(sf):
    from routers.pdf_reports import _build_kundeninformation_data

    with sf() as db:
        ensure_test_legal_profile(db, TENANT)
        db.query(Tenant).filter(Tenant.id == TENANT).update({"default_retrocession_reimbursement": 1})
        db.commit()
        data = _build_kundeninformation_data(db, mandate(db), gate.load_tenant_legal_profile(db, TENANT))
    assert any("Grundsatz der Firma ist die Weitergabe" in line for line in data.retrocession_lines)


def test_market_offer_has_no_zero_count_and_no_raw_universe_value(sf):
    from routers.pdf_reports import _build_kundeninformation_data

    with sf() as db:
        ensure_test_legal_profile(db, TENANT)
        db.commit()
        data = _build_kundeninformation_data(db, mandate(db), gate.load_tenant_legal_profile(db, TENANT))
    text_lines = " ".join(data.market_offer_lines)
    assert "0 aktive Produkte" not in text_lines and "0 Produkte" not in text_lines
    assert "Anlageuniversum des Mandats: Standard" not in text_lines
    assert "Standardauswahl des Finanzdienstleisters" in text_lines


def test_client_information_has_its_own_footer():
    from services.pdf.components.footer import footer_disclaimer_key
    from jurisdictions.documents import default_documents

    key = footer_disclaimer_key("Kundeninformation")
    assert key == "legal.footer.disclaimer.kundeninformation"
    text_ = default_documents().text(key)
    assert "Anlageberatung" not in text_ and "vor Vertragsabschluss" in text_


# ---------------------------------------------------------------------------
# N-890-08: Strict-Modus, Admin ohne Firma
# ---------------------------------------------------------------------------


def test_strict_mode_admin_without_tenant_cannot_write_default_tenant_profile(sf, monkeypatch):
    import routers.review as review_router

    monkeypatch.setattr(review_router, "_effective_strict_tenant_isolation", lambda _s: True)
    with sf() as db:
        db.add(User(id="adm-null", username="adm-null", password_hash="x", full_name="N", role="admin",
                    is_active=1, tenant_id=None, created_at=NOW, updated_at=NOW))
        db.commit()
        with pytest.raises(HTTPException) as exc:
            update_tenant_legal_profile(body=TenantLegalProfileUpdate(legal_name="Fremd"), request=Req(),
                                        db=db, current_user=user(db, "adm-null"))
        assert exc.value.status_code == 403
        assert exc.value.detail["reason_code"] == "LEGAL_PROFILE_TENANT_REQUIRED"


# ---------------------------------------------------------------------------
# N-890-12: Handoff an das Asset Management ebenfalls gegated (Altlaeufe)
# ---------------------------------------------------------------------------


# N-890-16: der Verhaltenstest zum Handoff-Gate steht in
# tests/test_portfolio_handoff.py::test_legacy_final_run_handoff_blocked_until_client_onboarding_then_allowed.


# ---------------------------------------------------------------------------
# N-890-14: Vorlagenversion an den Textinhalt gekoppelt
# ---------------------------------------------------------------------------
#
# Entscheid (2026-11-08): die Kundeninformation wurde nie ausgeliefert (keine
# produktive Abgabe). Die aktuelle Fassung wird deshalb als erste freigegebene
# Vorlage ``ARES-KI-FIDLEG-1`` festgeschrieben (kein Sprung auf -2). Ab jetzt
# braucht jede Textaenderung eine neue Version und einen neuen Pin hier --
# sonst liefert render-once/archive-once bei unveraenderten Daten die alte
# Fassung bzw. eine abgegebene Version waere nicht mehr eindeutig.

TEMPLATE_TEXT_PINS = {
    "ARES-KI-FIDLEG-1": "dedefafb64aa317b2ec01276bc3bf67b6f83bf63f3c8655ec1efdd2738c463b6",
    # RC-CH-1 Teil 2b: G7-Formatter + Mandatswaehrung in den Kostenzeilen.
    "ARES-KI-FIDLEG-2": "c2bccb7714fe51343931c907311141dc27aed96a23e4f4690ccd3c7ff44a3165",
    # KN3-B / E2E3-03: Aufsichtsstatus mit echten Umlauten ("Vermögensverwalter ...").
    "ARES-KI-FIDLEG-3": "f45160a1d75bd32203be2cacdcccc7cf449a136d21ebd68c18dcd2cae0c3b477",
    # H-179 D-1/R-1: Abschnitt Datenbearbeitung (Art. 19 DSG), Zuwendungen der Depotbank.
    "ARES-KI-FIDLEG-4": "54d223edb21fe7e6289d7f3f8c6a33f2affc7810ac0c8b76241f436ec666de36",
    # H-187 Fixrunde 1 (N-935-03): ohne Gebuehrenvereinbarung kein Total, Entwurf.
    # L2c (H-192, Merge): nur der Quelltext von _kundeninformation_ties_and_offer
    # geaendert (Beschreibung ueber die zentrale Oeffnung, Sperre bei
    # Veraenderung); der Kundentext ist fuer dieselben Daten byte-gleich
    # (test_l2c_dsg_protocol_texts::test_kundeninformation_ties_text_is_unchanged_for_sealed_description),
    # deshalb keine neue Vorlagenversion. Aus dem Tree neu berechnet.
    # H-193 (ROL-b): nur der Aufruf des Unterschriftsblocks laeuft ueber
    # make_signature_block; die finale Fassung ist unveraendert
    # (test_h193_rolb_contracts::test_final_client_information_signature_block_is_unchanged).
    "ARES-KI-FIDLEG-5": "07002f86b8b35bfe2cbe3c746941d89a0284adaa74b4b9f8bd80f69f75a62347",
    # H-318b (#1167): Kostenzeilen und «Total erstes Jahr» aus cost_display_amounts
    # (groesster Rest, Zeilen ergeben das Total); Kundentext kann um CHF 1 je Zeile abweichen.
    # Runde 3 (A318b2 P2-7, noch unveroeffentlicht): Fussnote zur Verteilung im Kostenhinweis.
    # H-350 P3-4 (#1182, Version weiterhin unveroeffentlicht): Hash der rechtlichen
    # Angaben mit Etikett «Prüfnummer»; Zeilenabstand des Titels (ueberlagerte die
    # Unterzeile, Wortlaut unveraendert). Aus dem Tree neu berechnet.
    # pk69c (#1182, Version weiterhin unveroeffentlicht): rechtliche Angaben nur mit
    # Revision, ohne Hash; «Stand» des Kostenausweises als TT.MM.JJJJ. Aus dem Tree neu berechnet.
    # pk69d (#1182, Version weiterhin unveroeffentlicht): nur der Aufruf des
    # Unterschriftsblocks (append_signature_block bindet ihn an den letzten Absatz);
    # Wortlaut unveraendert. Aus dem Tree neu berechnet.
    # pk69e (A1182b P3-2, #1182, Version weiterhin unveroeffentlicht): VV-Dienstleistungstext
    # vorvertraglich ohne «vereinbart» («das ihm anvertraute Vermögen … im Rahmen der
    # Anlagestrategie, die Sie mit ihm festlegen»). Aus dem Tree neu berechnet.
    # pk69f (A1182c P3-5/P2-6, #1182, Version weiterhin unveroeffentlicht): Rueckfallsatz
    # fuer einen unbekannten Mandatstyp vorvertraglich «Vorgesehene Dienstleistung: …»
    # statt «Vereinbarte …»; Etikett des Finanzdienstleisters je Mandatstyp
    # (VV «Vermögensverwalter», auch im Bestaetigungsblock der Kundeninformation).
    # Aus dem Tree neu berechnet.
    "ARES-KI-FIDLEG-6": "c7ad341518902a5346f976b1710115786302bd61d9f80e49d0dd4c4327eaadca",
}


def _template_text_digest() -> str:
    import hashlib
    import inspect as _inspect

    import routers.pdf_reports as pdf_reports
    from jurisdictions.documents import default_documents
    from services.pdf.documents import vertrag

    vertrag_src = _inspect.getsource(vertrag)
    parts = [vertrag_src[vertrag_src.index("KUNDENINFORMATION_KIND = "):]]
    for name in ("_kundeninformation_provider_lines", "_kundeninformation_cost_parts",
                 "_kundeninformation_ties_and_offer"):
        parts.append(_inspect.getsource(getattr(pdf_reports, name)))
    parts.append(repr(sorted(pdf_reports._KI_UNIVERSE_LABELS.items())))
    parts.append(repr(sorted(pdf_reports._KI_COUNTRY_NAMES.items())))
    parts.append(repr(sorted(gate.SUPERVISION_LABELS.items())))
    parts.append(default_documents().text("legal.footer.disclaimer.kundeninformation"))
    text_ = "\n".join(part.replace("\r\n", "\n") for part in parts)
    return hashlib.sha256(text_.encode("utf-8")).hexdigest()


def test_template_text_is_pinned_to_its_version():
    version = gate.CLIENT_INFORMATION_TEMPLATE_VERSION
    assert version in TEMPLATE_TEXT_PINS, (
        f"Neue Vorlagenversion {version}: Pin in TEMPLATE_TEXT_PINS ergaenzen"
    )
    assert _template_text_digest() == TEMPLATE_TEXT_PINS[version], (
        "Text der Kundeninformation geaendert ohne neue Vorlagenversion "
        "(CLIENT_INFORMATION_TEMPLATE_VERSION erhoehen und Pin nachfuehren)"
    )


def test_template_pin_detects_a_text_change(monkeypatch):
    import routers.pdf_reports as pdf_reports

    before = _template_text_digest()
    monkeypatch.setitem(pdf_reports._KI_UNIVERSE_LABELS, "Standard", "geaenderter Text")
    assert _template_text_digest() != before
