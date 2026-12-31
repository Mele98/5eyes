"""A1197b P2-1: Vor-Ort-Nachweis zaehlt nur, gebunden an den Inhalt des Dokuments.

Eine Nachweisregel (``CLIENT_SIGNED_AT_SQL``, wortgleich auf #1182 pk69e). Der
Zweig ``onsite_signature_evidence`` belegt eine Kundenunterschrift nur, wenn
* ``signer_role = 'client'``,
* ``final_document_hash`` = ``checksum_sha256`` DES Dokuments (eine Unterschrift
  auf einer frueheren Fassung mit anderen Bytes zaehlt nicht) und
* die Identitaetspruefung bestanden ist (``identity_check_result = 'verified'``,
  Ausweis gueltig).

Echte Zeilen in einer eigenen SQLite-Datenbank (nie weggepatcht, Lehre A1182b).
Die Datei ist eigenstaendig (nur Modelle und die Regel), damit sie auch auf #1182
passt: die Regel steht dort in ``services.recommendation_release_gate``.
"""
from __future__ import annotations

import hashlib
import uuid

import pytest
from sqlalchemy import Integer, String, bindparam, create_engine, text
from sqlalchemy.orm import sessionmaker

from models.review import ContractDocument
from models.onsite_signature import OnsiteSignatureEvidence

try:  # #1197: reines Blatt
    from core.fee_agreement import CLIENT_SIGNED_AT_SQL as RULE_SQL
except ImportError:  # pragma: no cover - #1182 (pk69e)
    from services.recommendation_release_gate import _CLIENT_SIGNED_AT_SQL as RULE_SQL

MANDATE = "m-onsite-1"
SIGNED_AT = "2026-12-20T15:30:00.000Z"
TYPES = ["Beratungsvertrag"]


def _row(model, **values):
    """Pflichtspalten mit unverfaenglichen Werten; die geprueften Spalten setzt der Test."""
    for col in model.__table__.columns:
        if col.name in values or col.nullable or col.default is not None or col.primary_key:
            continue
        values[col.name] = 1 if isinstance(col.type, Integer) else (
            "f" * 64 if isinstance(col.type, String) and col.type.length == 64 else "n/a")
    values.setdefault("id", str(uuid.uuid4()))
    return model(**values)


@pytest.fixture()
def session(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'onsite.db'}")
    ContractDocument.__table__.create(engine)
    OnsiteSignatureEvidence.__table__.create(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    with factory() as s:
        yield s
    engine.dispose()


def _document(s, raw: bytes = b"%PDF-1.4 Vertrag Fassung 2") -> ContractDocument:
    doc = _row(ContractDocument, tenant_id="main", mandate_id=MANDATE, document_type="Beratungsvertrag", title="Vertrag",
               checksum_sha256=hashlib.sha256(raw).hexdigest(), signed_by_client=0,
               signature_client_signed_at=None, deleted_at=None)
    s.add(doc)
    s.flush()
    return doc


def _evidence(s, doc, **overrides):
    values = dict(tenant_id="main", transaction_id=str(uuid.uuid4()), mandate_id=MANDATE, document_id=doc.id,
                  document_type=doc.document_type, signer_role="client",
                  signed_at=SIGNED_AT, final_document_hash=doc.checksum_sha256,
                  identity_check_result="verified", id_document_valid=1)
    values.update(overrides)
    s.add(_row(OnsiteSignatureEvidence, **values))
    s.flush()


def _signed_at(s, doc) -> str | None:
    sql = RULE_SQL.format(doc_filter=" AND cd.id = :doc")
    stmt = text(sql).bindparams(bindparam("types", expanding=True))
    row = s.execute(stmt, {"mid": MANDATE, "types": TYPES, "doc": doc.id}).first()
    return str(row[0]) if row is not None and row[0] else None


def test_onsite_evidence_bound_to_this_document_counts(session):
    doc = _document(session)
    _evidence(session, doc)
    assert _signed_at(session, doc) == SIGNED_AT


@pytest.mark.parametrize("override", [
    pytest.param({"final_document_hash": "0" * 64}, id="hash-einer-anderen-fassung"),
    pytest.param({"final_document_hash": hashlib.sha256(b"%PDF-1.4 Vertrag Fassung 1").hexdigest()},
                 id="hash-der-frueheren-bytes"),
    pytest.param({"identity_check_result": "x"}, id="identitaet-nicht-verified"),
    pytest.param({"identity_check_result": "failed"}, id="identitaet-failed"),
    pytest.param({"id_document_valid": 0}, id="ausweis-ungueltig"),
    pytest.param({"signer_role": "advisor"}, id="rolle-berater"),
])
def test_onsite_evidence_not_bound_to_the_document_or_identity_does_not_count(session, override):
    doc = _document(session)
    _evidence(session, doc, **override)
    assert _signed_at(session, doc) is None


def test_onsite_evidence_counts_again_only_with_the_new_bytes(session):
    """Unterschrift auf Fassung 1 (andere Bytes, gleiche Kennung) zaehlt nicht fuer
    die heutige Fassung; ein zweiter Nachweis mit dem heutigen Pruefwert zaehlt."""
    doc = _document(session)
    _evidence(session, doc, final_document_hash=hashlib.sha256(b"alt").hexdigest(),
              signed_at="2026-12-01T10:00:00.000Z")
    assert _signed_at(session, doc) is None
    _evidence(session, doc)
    assert _signed_at(session, doc) == SIGNED_AT
