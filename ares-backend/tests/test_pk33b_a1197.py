"""PK-33b (Pruefer A1197, H-368, CHANGES REQUESTED auf #1197 @165ac1c7): F1-F7.

F1 «gemäss Vereinbarung» nur mit gebundenem KUNDENnachweis (Lehre A1182b), sonst
   «gemäss erfasstem Gebührenmodell des Mandats, Kundenbestätigung ausstehend».
F2 eine beschaedigte Fassung sperrt fail-closed (``integrity_failed``), keine
   Wiederbelebung der Altfassung, kein stiller Rueckfall auf die Firmenvorgabe.
F3 Freigabe in der DB erzwungen (INSERT nur offen, Entscheid-Regel, Entscheid-Pruefwert).
F4 Backtest-Satz zur rueckwirkend angewendeten Fassung; Plausibilitaet der Gueltigkeit.
F5 zeitgesteuerter Fassungswechsel wird beim Lesen erkannt.
F6 Mutanten M4, M9, M12 des Pruefers; Zurueckziehen begruendet, nur Einreicher/Admin.
F7 Verweis auf die Fassung, Sprung an der Stufengrenze, App-Kostenfelder.

Nachweise mit ECHTEN DB-Zeilen (contract_documents, onsite_signature_evidence),
nie weggepatcht. Stichtag 2027-01-02 (eingefroren). Orakel mit Fraction.
"""
from __future__ import annotations

import base64
import importlib.util
import json
import pathlib
import uuid
from fractions import Fraction
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import Integer, String, create_engine, text
from sqlalchemy.exc import IntegrityError

import core.customer_terms as ct
import core.fee_agreement as fa
from models.mandates import Mandate, MandateFeeAgreement
from tests.pk33_support import add_agreement, add_client_signed_contract, decide, mandate_evidence
from tests.test_pk33_mandate_fee_agreement import (  # noqa: F401  (Fixture env)
    NA, POLICY_JSON, STAFFEL_JSON, STICHTAG, USERS, _act, _as, _create, _Policy, _with, env,
)

# PK-33c (A1197b P3-3): ohne Klammer (steht oft selbst in einer Klammer).
RECORDED_CLAIM = "gemäss erfasstem Gebührenmodell des Mandats, Kundenbestätigung ausstehend"


def _list(env):
    return _as(env, "adv").get(f"/mandates/{env['mids']['own']}/fee-agreements").json()


def _basis(s, m, day=STICHTAG, chf=2_500_000):
    from services.portfolio_engine_payload import mandate_forecast_cost_basis

    return mandate_forecast_cost_basis(s, m, _Policy(), day, basis_rappen=chf * 100, basis_currency="CHF")


def _run(row, mandate_id):
    return SimpleNamespace(fee_origin_json=mandate_evidence(row), fee_assumptions_json=row.fee_model_json,
                           mandate_id=mandate_id, policy_id="pol-1")


def _tamper(s, sql, **params):
    s.execute(text("DROP TRIGGER IF EXISTS trg_mandate_fee_agreements_immutable"))
    s.execute(text(sql), params)
    s.commit()


def _fill(model, **values):
    """Pflichtspalten mit neutralen Werten fuellen (nur fuer Nachweiszeilen)."""
    for col in model.__table__.columns:
        if col.name in values or col.nullable or col.default is not None or col.primary_key:
            continue
        values[col.name] = 1 if isinstance(col.type, Integer) else ("0" * 64 if isinstance(col.type, String)
                                                                     and col.type.length == 64 else "x")
    values.setdefault("id", str(uuid.uuid4()))
    return model(**values)


def _firm_policy(s, fee_model_json=POLICY_JSON, policy_id="pol-1"):
    """PK-33e (A1197d P1-1): Policy mit Firmenvorgabe -- ohne sie gilt nach einer
    Fassung keine Firmenvorgabe (409 ``MFA_ENDED_NO_DEFAULT``)."""
    from models.allocation import OptimizerPolicy

    s.add(OptimizerPolicy(id=policy_id, policy_name="Testhaus", version=1, valid_from="2026-01-01", is_current=1,
                          fee_model_json=fee_model_json, created_by="pk33-admin",
                          created_at="2026-01-01T00:00:00Z", updated_at="2026-01-01T00:00:00Z"))
    s.flush()


# --- F1 -------------------------------------------------------------------------------------


def test_f1_client_signed_archive_document_makes_it_an_agreement(env):
    """Erfassen mit einem vom Kunden unterzeichneten Vertrag: der Server bindet den
    Pruefwert der archivierten Bytes und das Datum der Kundenunterschrift."""
    with env["sf"]() as s:
        doc = add_client_signed_contract(s, env["mids"]["own"], signed_at="2026-12-20T15:30:00.000Z")
        s.commit()
        doc_id, doc_sha = doc.id, doc.checksum_sha256
    body = _with(evidence__document_id=doc_id)
    created = _create(env, body)
    assert created.status_code == 201, created.text
    item = created.json()
    assert item["evidence"]["document_sha256"] == doc_sha  # vom Server, nie eingetippt
    assert item["client_evidence_ok"] is True
    assert item["client_evidence_text"].startswith("vom Kunden unterzeichnet am 20.12.2026: Beratungsvertrag «")
    assert _act(env, item["id"], "approve").status_code == 200
    listed = _list(env)
    assert listed["status_text"] == "Am Stichtag 02.01.2027 gilt Fassung 1."
    assert listed["evidence_documents"] == [[doc_id, "Beratungsvertrag «Vermögensverwaltungsvertrag mit "
                                             "Gebührenteil», vom Kunden unterzeichnet am 20.12.2026"]]
    with env["sf"]() as s:
        basis = _basis(s, s.get(Mandate, env["mids"]["own"]))
    assert basis["fee_origin"] == fa.FEE_ORIGIN_AGREED_MANDATE
    assert "nach Mandatsgebühren gemäss Vereinbarung (Mandat)" in basis["label"]


def test_f1_internal_approval_without_client_is_recorded_in_every_channel(env):
    """Befund-Probe test_p1_meeting_minutes...: Gesprächsprotokoll + Vier-Augen ->
    nie «Vereinbarung». Gerechnet wird gleich (nur die Behauptung aendert sich)."""
    from services.backtest_data import _RUN_SOURCES, _STRATEGY_BASIS_SOURCES
    from services.portfolio_engine_payload import run_fee_origin_for

    with env["sf"]() as s:
        signed = add_agreement(s, env["mids"]["other"], STAFFEL_JSON)
        minutes = add_agreement(s, env["mids"]["own"], STAFFEL_JSON, client_signed=False)
        s.commit()
        own, other = s.get(Mandate, env["mids"]["own"]), s.get(Mandate, env["mids"]["other"])
        recorded, agreed = _basis(s, own), _basis(s, other)
        assert run_fee_origin_for(s, _run(minutes, own.id), own.id) == fa.FEE_ORIGIN_MANDATE_RECORDED
        assert run_fee_origin_for(s, _run(signed, other.id), other.id) == fa.FEE_ORIGIN_AGREED_MANDATE
    assert recorded["fee_origin"] == fa.FEE_ORIGIN_MANDATE_RECORDED
    assert f"nach Mandatsgebühren {RECORDED_CLAIM}" in recorded["label"]
    assert "Vereinbarung" not in recorded["label"] + recorded["note"]
    # dieselbe Rechnung: Fraction-Orakel 1 % bis 1 Mio. + 0.8 % darueber auf CHF 2.5 Mio.
    fee = Fraction(1, 100) * 1_000_000 + Fraction(8, 1000) * 1_500_000
    assert fee == 22_000 and int(fee / 2_500_000 * 10_000 + Fraction(1, 2)) == 88
    assert recorded["fee_schedule"]["effective_bps"] == agreed["fee_schedule"]["effective_bps"] == 88
    assert recorded["annual_cost_bps"] == agreed["annual_cost_bps"]
    # Kanaele: Kostenausweis, Backtest-Kopf/Legende, Pflichthinweis, Seitengebuehr
    assert ct.cost_scope_included(fa.FEE_ORIGIN_MANDATE_RECORDED).startswith(f"Enthalten: Gebühren {RECORDED_CLAIM}, ")
    assert fa.with_fee_origin("nach Gebühren", fa.FEE_ORIGIN_MANDATE_RECORDED) == f"nach Gebühren {RECORDED_CLAIM}"
    assert ct.with_fee_origin("x", fa.FEE_ORIGIN_MANDATE_RECORDED) == fa.with_fee_origin("x", fa.FEE_ORIGIN_MANDATE_RECORDED)
    run_source = _RUN_SOURCES[fa.FEE_ORIGIN_MANDATE_RECORDED]
    basis_source = _STRATEGY_BASIS_SOURCES[fa.FEE_ORIGIN_MANDATE_RECORDED]
    for source in (run_source, basis_source):
        assert ct.fee_origin(ct.FEE_BASIS_AGREEMENT, source) == fa.FEE_ORIGIN_MANDATE_RECORDED
        assert ct.strategy_basis_short(87, ct.FEE_BASIS_AGREEMENT, source) == f"nach Gebühren {RECORDED_CLAIM}"
        notice = ct.required_notices(currency="CHF", resolution_used="annual", fee_label="0.87 %",
                                     fee_basis=ct.FEE_BASIS_AGREEMENT, fee_source=source, fee_bps=87)
        costs = next(n["text"] for n in notice if n["key"] == "costs")
        assert RECORDED_CLAIM in costs and "Kundenbestätigung ausstehend" in ct.FEE_SOURCE_NOTICES[source]
        assert "gemäss Vereinbarung" not in costs
    side = fa.side_fee(fa.SIDE_SOLL, origin=fa.FEE_ORIGIN_MANDATE_RECORDED, annual_bps=87, vat_status=fa.SIDE_VAT_NONE)
    assert fa.side_fee_text(side).endswith(RECORDED_CLAIM)


def _onsite(s, mandate_id, doc, role):
    from models.onsite_signature import OnsiteSignatureEvidence

    m = s.get(Mandate, mandate_id)
    s.add(_fill(OnsiteSignatureEvidence, tenant_id=m.tenant_id, mandate_id=mandate_id, client_id=m.client_id,
                document_id=doc.id, document_type=doc.document_type, signer_role=role,
                signed_at="2026-12-20T15:30:00.000Z", advisor_id="pk33-advisor"))


CASES = {
    "nicht vom Kunden unterzeichnet": (dict(signed_by_client=0), None, "MFA_EVIDENCE_DOCUMENT"),
    "geloescht": (dict(deleted_at="2026-12-21T00:00:00.000Z"), None, "MFA_EVIDENCE_DOCUMENT"),
    "falscher Typ": (dict(document_type="Sonstiges"), None, "MFA_EVIDENCE_DOCUMENT"),
    "anderes Mandat": (dict(), "other", "MFA_EVIDENCE_DOCUMENT"),
    "Pruefwert passt nicht zu den Bytes": (dict(pdf=b""), None, "MFA_EVIDENCE_DOCUMENT"),
    "Datum nicht das der Unterschrift": (dict(signed_at="2026-12-19T10:00:00.000Z"), None,
                                         "MFA_EVIDENCE_DATE_MISMATCH"),
    "Vor-Ort-Nachweis des Beraters": (dict(signed_by_client=0), "onsite:advisor", "MFA_EVIDENCE_DOCUMENT"),
    # PK-33c (A1197b P2-1): ein Vor-Ort-Nachweis ohne Bindung an das Dokument
    # (Pruefwerte 0*64, Identitaet «x») zaehlt nicht -- vorher pinnte dieser Fall
    # den Defekt (201). Der gebundene Fall: tests/test_pk33c_a1197b.py.
    "Vor-Ort-Nachweis des Kunden ohne Bindung": (dict(signed_by_client=0), "onsite:client", "MFA_EVIDENCE_DOCUMENT"),
}


@pytest.mark.parametrize("name", sorted(CASES))
def test_f1_only_a_real_client_signature_on_this_mandate_counts(env, name):
    doc_kwargs, where, code = CASES[name]
    with env["sf"]() as s:
        target = env["mids"]["other"] if where == "other" else env["mids"]["own"]
        kwargs = dict(signed_at="2026-12-20T15:30:00.000Z") | doc_kwargs
        pdf = kwargs.pop("pdf", None)
        doc = add_client_signed_contract(s, target, **kwargs)
        if pdf is not None:  # gespeicherter Pruefwert ohne passende Bytes
            s.execute(text("UPDATE contract_documents SET pdf_base64 = :b WHERE id = :id"),
                      {"b": base64.b64encode(b"%PDF-andere-bytes").decode(), "id": doc.id})
        if where and where.startswith("onsite:"):
            _onsite(s, target, doc, where.split(":")[1])
        s.commit()
        doc_id = doc.id
    resp = _create(env, _with(evidence__document_id=doc_id))
    if code is None:
        assert resp.status_code == 201 and resp.json()["client_evidence_ok"] is True, resp.text
        return
    assert resp.status_code == 422 and resp.json()["detail"]["reason_code"] == code, resp.text
    with env["sf"]() as s:
        assert s.query(MandateFeeAgreement).count() == 0


def test_f1_minutes_never_bind_a_document_and_never_agree(env):
    with env["sf"]() as s:
        doc = add_client_signed_contract(s, env["mids"]["own"], signed_at="2026-12-20T15:30:00.000Z")
        s.commit()
    resp = _create(env, _with(evidence__kind="meeting_minutes", evidence__document_id=doc.id))
    assert resp.status_code == 422 and resp.json()["detail"]["reason_code"] == "MFA_EVIDENCE_MINUTES_DOCUMENT"
    with env["sf"]() as s:  # auch eine direkt geschriebene Zeile: Art «Gesprächsprotokoll» zaehlt nie
        row = add_agreement(s, env["mids"]["own"], STAFFEL_JSON, valid_from="2026-12-20", document=doc)
        s.commit()
        from services.portfolio_engine_payload import mandate_fee_agreement_records, mandate_fee_record_in

        def mandate_fee_agreement_by_id(s, rid):  # PK-33c: nur noch ueber alle Fassungen
            return mandate_fee_record_in(mandate_fee_agreement_records(s, env["mids"]["own"]), rid)

        assert mandate_fee_agreement_by_id(s, row.id)["client_evidence_ok"] is True  # Positivkontrolle
        _tamper(s, "UPDATE mandate_fee_agreements SET evidence_kind = 'meeting_minutes', content_sha256 = :c "
                "WHERE id = :id", id=row.id, c=fa.mandate_agreement_content_sha256(
                    {**{c: getattr(row, c) for c in fa.MANDATE_AGREEMENT_CONTENT_FIELDS},
                     "evidence_kind": "meeting_minutes"}))
        record = mandate_fee_agreement_by_id(s, row.id)
    assert record["content_ok"] is True and record["client_evidence_ok"] is False


@pytest.mark.parametrize("change", ["deleted", "checksum", "unsigned", "valid_before_signature"])
def test_f1_client_evidence_is_rechecked_on_every_read(env, change):
    """Regel 5: geloeschtes/ersetztes Dokument -> «Kundenbestätigung ausstehend», nie
    still «Vereinbarung» (gleicher Lauf, gleiche Fassung)."""
    from services.portfolio_engine_payload import run_fee_origin_for, strategy_basis_origin_for

    with env["sf"]() as s:
        m = s.get(Mandate, env["mids"]["own"])
        if change == "valid_before_signature":
            doc = add_client_signed_contract(s, m.id, signed_at="2026-06-01T10:00:00.000Z")
            row = add_agreement(s, m.id, STAFFEL_JSON, valid_from="2026-01-01", document=doc)
        else:
            row = add_agreement(s, m.id, STAFFEL_JSON)
        s.commit()
        basis = _basis(s, m)
        if change != "valid_before_signature":
            assert run_fee_origin_for(s, _run(row, m.id), m.id) == fa.FEE_ORIGIN_AGREED_MANDATE
            assert strategy_basis_origin_for(s, m.id, None, basis) == fa.FEE_ORIGIN_AGREED_MANDATE
            sql = {"deleted": "UPDATE contract_documents SET deleted_at = '2026-12-30T00:00:00.000Z'",
                   "checksum": "UPDATE contract_documents SET checksum_sha256 = '" + "b" * 64 + "'",
                   "unsigned": "UPDATE contract_documents SET signed_by_client = 0"}[change]
            s.execute(text(sql + " WHERE id = :id"), {"id": row.evidence_document_id})
            s.commit()
        assert run_fee_origin_for(s, _run(row, m.id), m.id) == fa.FEE_ORIGIN_MANDATE_RECORDED
        assert strategy_basis_origin_for(s, m.id, None, basis) == fa.FEE_ORIGIN_MANDATE_RECORDED
        assert _basis(s, m)["fee_origin"] == fa.FEE_ORIGIN_MANDATE_RECORDED


# --- F2 -------------------------------------------------------------------------------------


def test_f2_tampered_single_record_blocks_instead_of_falling_back(env):
    from services.portfolio_engine_payload import MandateFeeAgreementIntegrityFailed

    with env["sf"]() as s:
        row = add_agreement(s, env["mids"]["own"], STAFFEL_JSON)
        s.commit()
        _tamper(s, "UPDATE mandate_fee_agreements SET fee_model_json = :j WHERE id = :id", id=row.id, j=POLICY_JSON)
        m = s.get(Mandate, env["mids"]["own"])
        with pytest.raises(MandateFeeAgreementIntegrityFailed) as exc:
            _basis(s, m)
    assert exc.value.status_code == 409
    assert exc.value.detail["message"].startswith("Integritätsprüfung der Gebührenvereinbarung fehlgeschlagen")
    listed = _list(env)
    assert listed["integrity_failed"] is True and listed["active_version"] is None
    assert listed["status_text"].startswith("Am Stichtag 02.01.2027: Integritätsprüfung fehlgeschlagen")
    assert "Firmenvorgabe" in listed["status_text"] and "kein Rückfall" in listed["status_text"]
    assert listed["items"][0]["integrity_text"] == "Integritätsprüfung fehlgeschlagen"


@pytest.mark.parametrize("tamper", ["evidence_reference", "status_rejected", "decided_by", "deleted_v1"])
def test_f2_damaged_successor_never_revives_the_superseded_version(env, tamper):
    with env["sf"]() as s:
        v1 = add_agreement(s, env["mids"]["own"], POLICY_JSON.replace("120", "50"), valid_from="2026-01-01")
        v2 = add_agreement(s, env["mids"]["own"], STAFFEL_JSON, valid_from="2026-07-01", supersedes_id=v1.id)
        s.commit()
        from services.portfolio_engine_payload import mandate_fee_agreement_records

        before = mandate_fee_agreement_records(s, env["mids"]["own"])
        assert fa.select_active_mandate_agreement(before, "2026-12-31")[0]["version"] == 2
        sql = {"evidence_reference": "UPDATE mandate_fee_agreements SET evidence_reference = 'x' WHERE id = :id",
               "status_rejected": "UPDATE mandate_fee_agreements SET status = 'rejected' WHERE id = :id",
               "decided_by": "UPDATE mandate_fee_agreements SET decided_by = 'pk33-admin-x' WHERE id = :id"}
        if tamper == "deleted_v1":
            s.execute(text("DROP TRIGGER IF EXISTS trg_mandate_fee_agreements_no_delete"))
            s.execute(text("PRAGMA foreign_keys = OFF"))
            _tamper(s, "DELETE FROM mandate_fee_agreements WHERE id = :id", id=v1.id)
        else:
            _tamper(s, sql[tamper], id=v2.id)
        after = mandate_fee_agreement_records(s, env["mids"]["own"])
    for day in ("2026-03-01", "2026-06-30", "2026-07-01", "2026-12-31"):
        assert fa.select_active_mandate_agreement(after, day) == (None, fa.MANDATE_AGREEMENT_INTEGRITY_FAILED), day


def test_f2_backtest_and_cost_disclosure_stop(env):
    from fastapi import HTTPException

    from services.backtest_data import resolve_fee_terms
    from services.cost_disclosure import with_fee_origin_scope
    from services.portfolio_engine_payload import MandateFeeAgreementIntegrityFailed

    with env["sf"]() as s:
        row = add_agreement(s, env["mids"]["own"], STAFFEL_JSON)
        s.commit()
        m = s.get(Mandate, env["mids"]["own"])
        resolve_fee_terms(s, m, None)  # unversehrt: laeuft wie bisher
        _tamper(s, "UPDATE mandate_fee_agreements SET valid_from = '2025-01-01' WHERE id = :id", id=row.id)
        with pytest.raises(MandateFeeAgreementIntegrityFailed):
            resolve_fee_terms(s, m, None)
        with pytest.raises(HTTPException) as cost:  # Kostenausweis: gleicher Code, gleicher Text
            with_fee_origin_scope({}, _run(row, m.id), m.id, s)
    assert cost.value.status_code == 409
    assert cost.value.detail == MandateFeeAgreementIntegrityFailed().detail


# --- F3 -------------------------------------------------------------------------------------


@pytest.mark.parametrize("values", [
    {"status": "approved", "decided_by": "pk33-admin", "decided_at": "2026-12-21T09:00:00.000Z",
     "decision_sha256": "a" * 64},
    {"status": "pending_approval", "decided_by": "pk33-admin"},
    {"status": "pending_approval", "decision_sha256": "a" * 64},
])
def test_f3_insert_is_only_possible_as_pending(env, values):
    with env["sf"]() as s:
        row = add_agreement(s, env["mids"]["own"], STAFFEL_JSON, status="pending_approval")
        data = {c.name: getattr(row, c.name) for c in MandateFeeAgreement.__table__.columns}
        s.rollback()
    with env["sf"]() as s, pytest.raises(Exception) as exc:
        s.add(MandateFeeAgreement(**(data | values | {"id": str(uuid.uuid4())})))
        s.flush()
    assert "immutable" in str(exc.value) or "CHECK" in str(exc.value)


@pytest.mark.parametrize("values", [
    {"status": "approved", "decided_by": None, "decided_at": "2026-12-21T09:00:00.000Z", "decision_sha256": "a" * 64},
    {"status": "approved", "decided_by": "pk33-advisor", "decided_at": "2026-12-21T09:00:00.000Z",
     "decision_sha256": "a" * 64},
    {"status": "approved", "decided_by": "pk33-admin", "decided_at": "2026-12-21T09:00:00.000Z",
     "decision_sha256": None},
    {"status": "withdrawn", "decided_by": "pk33-admin", "decided_at": None, "decision_sha256": "a" * 64},
])
def test_f3_decision_rule_is_enforced_by_the_database(env, values):
    with env["sf"]() as s:
        row = add_agreement(s, env["mids"]["own"], STAFFEL_JSON, status="pending_approval")
        s.commit()
        with pytest.raises(IntegrityError):
            s.execute(MandateFeeAgreement.__table__.update().where(MandateFeeAgreement.id == row.id).values(**values))
            s.flush()


def test_f3_decision_is_bound_on_read():
    base = {c: f"v-{c}" for c in fa.MANDATE_AGREEMENT_COLUMNS} | {"version": 1, "status": "approved",
                                                                  "created_by": "adv", "decided_by": "admin"}
    base["decision_sha256"] = fa.mandate_agreement_decision_sha256(base)
    assert fa.mandate_agreement_decision_ok(base) is True
    for key in ("status", "decided_by", "decided_at", "decision_reason", "content_sha256"):
        assert fa.mandate_agreement_decision_ok(base | {key: "anders"}) is False, key
    own = base | {"decided_by": "adv"}  # Vier-Augen auch beim Lesen, selbst mit passendem Pruefwert
    own["decision_sha256"] = fa.mandate_agreement_decision_sha256(own)
    assert fa.mandate_agreement_decision_ok(own) is False
    rejected = own | {"status": "rejected"}  # Ablehnen/Zurueckziehen durch die erfassende Person bleibt gueltig
    rejected["decision_sha256"] = fa.mandate_agreement_decision_sha256(rejected)
    assert fa.mandate_agreement_decision_ok(rejected) is True
    assert fa.mandate_agreement_decision_ok(base | {"decision_sha256": None}) is False
    pending = base | {"status": "pending_approval", "decided_by": None, "decided_at": None, "decision_sha256": None,
                      "decision_reason": None}
    assert fa.mandate_agreement_decision_ok(pending) is True
    assert fa.mandate_agreement_decision_ok(pending | {"decided_by": "admin"}) is False


def _migration(name):
    path = pathlib.Path(__file__).resolve().parents[1] / "alembic" / "versions" / name
    spec = importlib.util.spec_from_file_location(name[:-3], path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.context = SimpleNamespace(is_offline_mode=lambda: False)
    return module


def test_f3_sqlite_migration_enforces_the_same_rules(tmp_path):
    """Alembic-Weg (ohne CHECK der Tabelle): Trigger der Folgerevision c3a7e5b9d2f4."""
    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    engine = create_engine(f"sqlite:///{tmp_path / 'mig.db'}")
    with engine.begin() as conn, Operations.context(MigrationContext.configure(conn)):
        _migration("b4e7d2a9c6f1_pk33_mandate_fee_agreements.py").upgrade()
        _migration("c3a7e5b9d2f4_pk33b_fee_agreement_evidence_decision.py").upgrade()
    row = {"id": "a1", "tenant_id": "t", "mandate_id": "m", "client_id": "c", "version": 1, "status": "pending_approval",
           "valid_from": "2027-01-01", "fee_model_json": "{}", "vat_treatment": "plus_vat",
           "billing_frequency": "annual", "evidence_kind": "signed_agreement", "evidence_date": "2026-12-20",
           "evidence_reference": "r", "content_sha256": "c" * 64, "created_by": "adv", "created_at": "t0"}
    insert = text("INSERT INTO mandate_fee_agreements (" + ", ".join(row) + ") VALUES ("
                  + ", ".join(f":{k}" for k in row) + ")")
    with engine.begin() as conn, pytest.raises(Exception, match="immutable"):
        conn.execute(insert, row | {"id": "a2", "status": "approved", "decided_by": "adm"})
    with engine.begin() as conn:
        conn.execute(insert, row)
    for bad in ({"decided_by": None}, {"decided_by": "adv"}, {"decision_sha256": None}):
        values = {"status": "approved", "decided_by": "adm", "decided_at": "t1", "decision_sha256": "d" * 64} | bad
        with engine.begin() as conn, pytest.raises(Exception, match="decision invalid"):
            conn.execute(text("UPDATE mandate_fee_agreements SET status = :status, decided_by = :decided_by, "
                              "decided_at = :decided_at, decision_sha256 = :decision_sha256 WHERE id = 'a1'"), values)
    with engine.begin() as conn:  # der regulaere Entscheid geht
        conn.execute(text("UPDATE mandate_fee_agreements SET status = 'approved', decided_by = 'adm', "
                          "decided_at = 't1', decision_sha256 = :d WHERE id = 'a1'"), {"d": "d" * 64})
    with engine.begin() as conn, pytest.raises(Exception, match="immutable"):
        conn.execute(text("UPDATE mandate_fee_agreements SET evidence_document_id = 'x' WHERE id = 'a1'"))
    engine.dispose()


def test_f3_migration_refuses_decided_rows_without_decision_hash(tmp_path):
    """Fail-closed: ein vor PK-33b entschiedener Datensatz wird nicht still nachgetragen."""
    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    engine = create_engine(f"sqlite:///{tmp_path / 'mig2.db'}")
    with engine.begin() as conn, Operations.context(MigrationContext.configure(conn)):
        _migration("b4e7d2a9c6f1_pk33_mandate_fee_agreements.py").upgrade()
        conn.execute(text(
            "INSERT INTO mandate_fee_agreements (id, tenant_id, mandate_id, client_id, version, status, valid_from, "
            "fee_model_json, vat_treatment, billing_frequency, evidence_kind, evidence_date, evidence_reference, "
            "content_sha256, created_by, created_at, decided_by, decided_at) VALUES ('a1', 't', 'm', 'c', 1, "
            "'approved', '2027-01-01', '{}', 'plus_vat', 'annual', 'signed_agreement', '2026-12-20', 'r', :c, "
            "'adv', 't0', 'adm', 't1')"), {"c": "c" * 64})
    with engine.begin() as conn, Operations.context(MigrationContext.configure(conn)), \
            pytest.raises(RuntimeError, match="fail-closed"):
        _migration("c3a7e5b9d2f4_pk33b_fee_agreement_evidence_decision.py").upgrade()
    engine.dispose()


# --- F4 -------------------------------------------------------------------------------------


def test_f4_backtest_names_the_version_applied_to_the_whole_period(env):
    from models.allocation import TargetAllocation
    from services.backtest_data import FEE_SOURCE_STRATEGY_BASIS_MANDATE, fee_version_notice

    # PK-33d (A1197c P3-2): die Gueltigkeit steht im Verweis (fee_version_texts), nicht im Hinweis.
    expected = ("Gebühren: Die Gebührenvereinbarung (Fassung 1) ist für den ganzen Zeitraum angewendet, auch für "
                "Jahre vor ihrer Gültigkeit.")
    with env["sf"]() as s:
        m = s.get(Mandate, env["mids"]["own"])
        row = add_agreement(s, m.id, STAFFEL_JSON, valid_from="2026-01-01")
        basis = _basis(s, m)
        _firm_policy(s)  # vor der Gueltigkeit (31.12.2025) gilt die Firmenvorgabe
        ta = _fill(TargetAllocation, mandate_id=m.id, tenant_id=m.tenant_id, policy_id="pol-1",
                   effective_constraints_json=json.dumps({"mandate_cost_basis": basis}))
        s.add(ta)
        s.commit()
        assert basis["agreement_record"]["id"] == row.id
        assert fee_version_notice(s, m, ta.id, FEE_SOURCE_STRATEGY_BASIS_MANDATE, STICHTAG) == expected
        assert fee_version_notice(s, m, ta.id, "firm_current_policy", STICHTAG) is None  # ohne Mandatsfassung nie
        # nicht mehr heute geltend (abgelaufen vor dem Stichtag): «im Empfehlungslauf festgehaltene»
        later = fee_version_notice(s, m, ta.id, FEE_SOURCE_STRATEGY_BASIS_MANDATE, "2025-12-31")
    assert later == expected
    notices = ct.required_notices(currency="CHF", resolution_used="annual", fee_label="0.88 %",
                                  fee_basis=ct.FEE_BASIS_AGREEMENT, fee_source=FEE_SOURCE_STRATEGY_BASIS_MANDATE,
                                  fee_bps=88, fee_version_notice=expected)
    costs = next(n["text"] for n in notices if n["key"] == "costs")
    assert costs.count(expected) == 1 and costs.index(expected) > costs.index("gemäss Vereinbarung")


@pytest.mark.parametrize("valid_from,valid_until,code", [
    ("1999-12-31", None, "MFA_DATE_RANGE"), ("2000-01-01", None, None),
    ("2027-01-02", "2037-01-02", None), ("2027-01-02", "2037-01-03", "MFA_DATE_RANGE"),
    ("2037-01-02", None, None), ("2037-01-03", None, "MFA_DATE_RANGE"),
])
def test_f4_validity_bounds_exact_plus_minus_one_day(env, valid_from, valid_until, code):
    """2000-01-01 bis Stichtag + 10 Jahre (2037-01-02), beide inklusiv."""
    evidence_day = min(valid_from, "2027-01-02")
    resp = _create(env, _with(valid_from=valid_from, valid_until=valid_until, evidence__date=evidence_day))
    if code is None:
        assert resp.status_code == 201, resp.text
    else:
        assert resp.status_code == 422 and resp.json()["detail"]["reason_code"] == code, resp.text
        assert "01.01.2000" in resp.json()["detail"]["message"] and "02.01.2037" in resp.json()["detail"]["message"]


@pytest.mark.parametrize("valid_from,code", [("2026-12-19", "MFA_BACKDATED"), ("2026-12-20", None)])
def test_f4_valid_from_never_before_the_evidence(env, valid_from, code):
    resp = _create(env, _with(valid_from=valid_from, evidence__date="2026-12-20"))
    if code is None:
        assert resp.status_code == 201, resp.text
    else:
        assert resp.status_code == 422 and resp.json()["detail"]["reason_code"] == code
        assert "20.12.2026" in resp.json()["detail"]["message"]


# --- F5 -------------------------------------------------------------------------------------


def test_f5_scheduled_version_change_is_detected_on_read(env, monkeypatch):
    import services.portfolio_engine_payload as payload
    from services.portfolio_engine_payload import fee_agreement_drift_for

    def run_fee_agreement_drift(s, m, run, day):  # PK-33c: eine Funktion, Stichtag aus der Zuercher Uhr
        monkeypatch.setattr(payload, "_utc_now_stamp", lambda: f"{day}T12:00:00.000000Z")
        records = payload.mandate_fee_agreement_records(s, m.id)
        return fee_agreement_drift_for(s, m, fa.run_fee_origin_record_id(run.fee_origin_json), records=records)

    with env["sf"]() as s:
        m = s.get(Mandate, env["mids"]["own"])
        v1 = add_agreement(s, m.id, STAFFEL_JSON, valid_from="2026-01-01")
        policy_run = SimpleNamespace(fee_origin_json=fa.run_fee_origin_evidence(
            fa.RUN_FEE_SOURCE_POLICY, "pol-1", POLICY_JSON, version=3), mandate_id=m.id, policy_id="pol-1")
        assert run_fee_agreement_drift(s, m, policy_run, "2025-12-31") is None  # noch keine Fassung
        assert run_fee_agreement_drift(s, m, policy_run, "2026-01-01") == "fee_agreement=changed"
        v2 = add_agreement(s, m.id, STAFFEL_JSON.replace("80]", "70]"), valid_from="2027-03-01", supersedes_id=v1.id)
        s.commit()
        run_v1 = _run(v1, m.id)
        assert run_fee_agreement_drift(s, m, run_v1, "2027-02-28") is None
        assert run_fee_agreement_drift(s, m, run_v1, "2027-03-01") == "fee_agreement=changed"
        assert run_fee_agreement_drift(s, m, _run(v2, m.id), "2027-03-01") is None
        _tamper(s, "UPDATE mandate_fee_agreements SET evidence_reference = 'x' WHERE id = :id", id=v2.id)
        assert run_fee_agreement_drift(s, m, run_v1, "2027-02-28") == "fee_agreement=integrity_failed"


def test_f5_pull_freshness_checks_the_fee_agreement_at_the_stichtag():
    """Verdrahtung: die Pull-Pruefung des versiegelten Entscheids ruft die
    Fassungspruefung am Stichtag (Ergebnis STALE, wie der Ablauf der Produktevidenz)."""
    import inspect

    from services import advisory_decision_envelope as envelope

    src = inspect.getsource(envelope.pull_freshness)
    assert "fee_drift = _fee_agreement_drift(db, mandate, run)" in src
    assert "return ReasonCode.CCX_INPUT_STALE, fee_drift, []" in src
    helper = inspect.getsource(envelope._fee_agreement_drift)
    assert "zurich_day(utc_now())" in helper and "fee_agreement_drift(read_mandate_fee_agreements(" in helper


def test_f5_envelope_drift_reads_real_rows(env, monkeypatch):
    """Die Freigabe-Frische liest dieselben Zeilen: Wechsel am Kalendertag Zuerich."""
    from services import advisory_decision_envelope as envelope

    with env["sf"]() as s:
        m = s.get(Mandate, env["mids"]["own"])
        v1 = add_agreement(s, m.id, STAFFEL_JSON, valid_from="2026-01-01")
        add_agreement(s, m.id, STAFFEL_JSON.replace("80]", "70]"), valid_from="2027-03-01", supersedes_id=v1.id)
        s.commit()
        run = _run(v1, m.id)
        monkeypatch.setattr(envelope, "utc_now", lambda: "2027-02-28T22:59:59.000Z")  # 23:59:59 in Zuerich
        assert envelope._fee_agreement_drift(s, m, run) is None
        monkeypatch.setattr(envelope, "utc_now", lambda: "2027-02-28T23:00:00.000Z")  # 01.03. 00:00 in Zuerich
        assert envelope._fee_agreement_drift(s, m, run) == "fee_agreement=changed"


# --- F6 (Mutanten M4, M9, M12) --------------------------------------------------------------


def test_m4_cut_of_a_superseded_version_ends_the_day_before(env):
    v1 = _create(env, _with(valid_from="2026-01-01", evidence__date="2025-12-20")).json()
    assert _act(env, v1["id"], "approve").status_code == 200
    v2 = _create(env, _with(valid_from="2027-03-01", supersedes_version=1)).json()
    assert _act(env, v2["id"], "approve").status_code == 200
    on_cut = _create(env, _with(valid_from="2027-03-01", valid_until="2027-03-01"))
    assert on_cut.status_code == 422 and "Fassung 2 " in on_cut.json()["detail"]["message"], on_cut.text
    day_before = _create(env, _with(valid_from="2027-02-28", valid_until="2027-02-28"))
    assert day_before.status_code == 422 and "Fassung 1 " in day_before.json()["detail"]["message"]


def test_m9_two_versions_valid_at_once_are_ambiguous_fail_closed(env):
    with env["sf"]() as s:
        m = s.get(Mandate, env["mids"]["own"])
        add_agreement(s, m.id, STAFFEL_JSON, valid_from="2026-01-01")
        add_agreement(s, m.id, POLICY_JSON.replace("120", "50"), valid_from="2026-06-01")
        s.commit()
        from services.portfolio_engine_payload import mandate_fee_agreement_records

        records = mandate_fee_agreement_records(s, m.id)
        assert fa.select_active_mandate_agreement(records, "2026-05-31")[0]["version"] == 1
        assert fa.select_active_mandate_agreement(records, "2026-06-01") == (None, fa.MANDATE_AGREEMENT_CONFLICT)
        basis = _basis(s, m)
    assert basis["fee_origin"] == fa.FEE_ORIGIN_FIRM_POLICY
    assert "(mehrere Fassungen gelten zugleich); gerechnet ist mit der Firmenvorgabe." in basis["note"]


def test_m12_withdraw_only_by_the_submitter_or_the_firm_admin_with_a_reason(env):
    import services.mandate_fee_agreements as mfa

    aid = _create(env).json()["id"]
    with env["sf"]() as s:
        m = s.get(Mandate, env["mids"]["own"])
        with pytest.raises(mfa.MandateFeeAgreementError) as other:
            mfa.withdraw_agreement(s, USERS["adv2"], m, aid, "nicht meine")
        assert other.value.status_code == 403 and other.value.detail["reason_code"] == "MFA_WITHDRAW_ROLE"
        assert mfa.may_withdraw(USERS["adv2"], "pk33-advisor") is False
        assert mfa.may_withdraw(USERS["adv"], "pk33-advisor") is True
        assert mfa.may_withdraw(USERS["admin"], "pk33-advisor") is True
        assert mfa.may_withdraw(USERS["root"], "pk33-root") is False
        with pytest.raises(mfa.MandateFeeAgreementError) as silent:
            mfa.withdraw_agreement(s, USERS["adv"], m, aid, "  ")
        assert silent.value.status_code == 422 and silent.value.detail["reason_code"] == "MFA_WITHDRAW_REASON_REQUIRED"
    done = _act(env, aid, "withdraw", who="admin", reason="Doppelt erfasst")
    assert done.status_code == 200 and done.json()["decision_reason"] == "Doppelt erfasst"


# --- F7 -------------------------------------------------------------------------------------


def _rappen_half_up(x: Fraction) -> int:
    return int(x + Fraction(1, 2))


def test_f7_whole_mode_jump_is_shown_with_exact_amounts():
    import services.mandate_fee_agreements as mfa

    whole = json.dumps({"management_fee_bps": None, "not_applicable": NA, "schedule": {
        "applies_to": "management_fee_bps", "currency": "CHF", "mode": "whole",
        "tiers": [[100_000_000, 100], [None, 80]], "minimum_fee_rappen": 500_000, "flat_fee_rappen": 120_000}})
    at = _rappen_half_up(Fraction(100_000_000) * Fraction(100, 10_000)) + 120_000   # 1 % auf CHF 1 Mio. + Pauschale
    above = _rappen_half_up(Fraction(100_000_001) * Fraction(80, 10_000)) + 120_000  # 0.8 % auf 1 Mio. + 1 Rappen
    assert (at, above) == (1_120_000, 920_000)
    assert mfa.fees_out(whole)["notes"] == [ct.FEE_SCHEDULE_WHOLE_DROP_TEXT.format(
        limit="CHF 1'000'000.00", at="CHF 11'200.00", above="CHF 9'200.00")]
    assert mfa.fees_out(STAFFEL_JSON)["notes"] == []  # marginal: stetig, kein Hinweis


def test_f7_cost_disclosure_names_the_version(env):
    from services.cost_disclosure import with_fee_origin_scope

    with env["sf"]() as s:
        m = s.get(Mandate, env["mids"]["own"])
        row = add_agreement(s, m.id, STAFFEL_JSON, valid_from="2026-01-01")
        minutes = add_agreement(s, env["mids"]["other"], STAFFEL_JSON, valid_from="2026-01-01", client_signed=False)
        s.commit()
        agreed = with_fee_origin_scope({}, _run(row, m.id), m.id, s)
        recorded = with_fee_origin_scope({}, _run(minutes, minutes.mandate_id), minutes.mandate_id, s)
        policy_run = SimpleNamespace(fee_origin_json=None, fee_assumptions_json=None, mandate_id=m.id,
                                     policy_id="pol-1")
        # PK-33e (A1197d P1-1): Gebuehren NULL ohne Firmenvorgabe sind nie «Firmenvorgabe».
        with pytest.raises(HTTPException) as no_default:
            with_fee_origin_scope({}, policy_run, m.id, s)
        assert no_default.value.detail["reason_code"] == "MFA_ENDED_NO_DEFAULT"
        _firm_policy(s)
        policy = with_fee_origin_scope({}, policy_run, m.id, s)
    assert agreed["fee_agreement_reference"] == "Gebühren gemäss Gebührenvereinbarung Fassung 1, gültig ab 01.01.2026."
    assert recorded["fee_agreement_reference"] == ("Gebühren gemäss erfasstem Gebührenmodell des Mandats, Fassung 1, "
                                                   "gültig ab 01.01.2026, Kundenbestätigung ausstehend.")
    # PK-33c (A1197b P2-3): Lauf auf Firmenvorgabe, obwohl heute eine Vereinbarung gilt
    # -> nur der Veraltet-Hinweis; ohne Vereinbarung bitgleich (test_pk33c_a1197b).
    # PK-33d (A1197c P2-1): Tatsache statt Anweisung; der Verweis steht vor den Zahlen, nicht im Umfang.
    assert policy["fee_agreement_reference"] == ("Berechnet mit der Firmenvorgabe. Heute gilt Fassung 1 der "
                                                 "Gebührenvereinbarung (gültig ab 01.01.2026).")
    from services.pdf.components.kostenausweis import _scope_note_xml

    assert agreed["fee_agreement_reference"] not in _scope_note_xml(agreed)


def test_f7_app_fee_fields_explain_zero_input():
    assert ct.backtest_fee_input_hint(fa.FEE_ORIGIN_AGREED_MANDATE) == (
        "Eingabe 0 %: keine freie Annahme – abgezogen ist die Gebühr gemäss Vereinbarung (siehe Kostenhinweis).")
    assert ct.backtest_fee_input_hint(fa.FEE_ORIGIN_FIRM_POLICY).endswith(
        "abgezogen ist die Gebühr gemäss Firmenvorgabe (siehe Kostenhinweis).")
    src = (pathlib.Path(__file__).resolve().parents[2] / "ares-desktop" / "frontend" / "backtest-view.js").read_text(
        encoding="utf-8")
    assert "el.textContent = (data && data.strategy_fee_input_hint) || '';" in src
    assert "function btStartMeta(data){\n  btFeeInputHint(data);" in src


def test_f1_shared_signature_rule_is_the_pk69e_rule():
    """Eine Nachweisregel fuer pk69e (#1182) und PK-33: ``core.client_signature_proof``
    (PK-33c, A1197b P2-1 / H-374); die Session-Huelle haelt kein eigenes SQL."""
    import inspect

    import services.client_signature_evidence as hull
    from core.client_signature_proof import CLIENT_SIGNATURES_SQL

    for clause in ("cd.deleted_at IS NULL", "cd.signed_by_client = 1", "cd.signature_client_signed_at IS NOT NULL",
                   "ev.signer_role = 'client'", "cd.document_type IN :types", "cd.status = 'Unterzeichnet'",
                   "ev.final_document_hash = cd.checksum_sha256", "ev.identity_check_result = 'verified'"):
        assert CLIENT_SIGNATURES_SQL.count(clause) == (2 if clause in ("cd.deleted_at IS NULL",
                                                                       "cd.document_type IN :types") else 1), clause
    assert "SELECT" not in inspect.getsource(hull)


def test_record_sql_literals_list_exactly_the_columns():
    """Die Abfragen sind Literale (reines Blatt); sie nennen genau die Spalten."""
    head = "SELECT " + ", ".join(fa.MANDATE_AGREEMENT_COLUMNS) + " FROM mandate_fee_agreements "
    assert fa.MANDATE_FEE_AGREEMENTS_SQL == head + "WHERE mandate_id = :m ORDER BY version"
    assert not hasattr(fa, "MANDATE_FEE_AGREEMENT_BY_ID_SQL")  # PK-33c: keine Lesestelle per Kennung
    from core.client_signature_proof import expand_in_types

    assert expand_in_types("x IN :types AND y IN :types", ("b", "a")) == (
        "x IN (:type_0, :type_1) AND y IN (:type_0, :type_1)", {"type_0": "a", "type_1": "b"})


@pytest.mark.parametrize("change", [None, "deleted", "unsigned", "type", "other_mandate"])
def test_f1_shared_client_signed_at_for_pk69e_on_real_rows(env, change):
    """Die gemeinsame Funktion fuer pk69e (``_client_signed_at`` -> ``client_signed_at``)."""
    from services.client_signature_evidence import client_signed_at

    with env["sf"]() as s:
        own = env["mids"]["own"]
        kwargs = {"deleted": dict(deleted_at="2026-12-21T00:00:00.000Z"), "unsigned": dict(signed_by_client=0),
                  "type": dict(document_type="Sonstiges")}.get(change, {})
        add_client_signed_contract(s, env["mids"]["other"] if change == "other_mandate" else own,
                                   signed_at="2026-12-20T15:30:00.000Z", **kwargs)
        s.commit()
        got = client_signed_at(s, own, ("Beratungsvertrag",))
    assert got == ("2026-12-20T15:30:00.000Z" if change is None else None)
