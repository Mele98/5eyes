"""A1197b P2-1/P2-2/P2-5, A1182c (H-374): EINE Nachweisregel der Kundenunterschrift.

``core.client_signature_proof`` (reines Blatt) fuer #1197 (Gebuehrenvereinbarung)
und #1182 (Vertragswortlaut, Strategie). Echte Zeilen in einer eigenen
SQLite-Datenbank, nichts weggepatcht (Lehre A1182b). Eigenstaendig (nur Modelle
und das Blatt), damit die Datei mit dem Blatt per cherry-pick auf #1182 passt.

Abgesichert:
* E-Signing: Status abgeschlossen, Kunde unterzeichnet, Archiv-Bytes vorhanden,
  sha256(Bytes) = ``checksum_sha256``;
* Vor Ort: Rolle Kunde, finaler und angezeigter Pruefwert = ``checksum_sha256``,
  aktuelle Dokumentversion, Identitaet ``verified``, Ausweis gueltig, Bytes stimmen;
* ein aelteres, ersetztes Dokument zaehlt nie; geloescht, falscher Typ,
  anderes Mandat zaehlen nie;
* Kalendertag der Unterschrift nach Europe/Zurich (nie ``[:10]`` auf UTC);
* Base64 streng wie ``base64.b64decode(validate=True)``.
"""
from __future__ import annotations

import base64
import binascii
import datetime as dt
import hashlib
import random
import uuid
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import Integer, String, create_engine, text
from sqlalchemy.orm import sessionmaker

from core import client_signature_proof as proof
from models.onsite_signature import OnsiteSignatureEvidence
from models.review import ContractDocument

MANDATE = "m-proof-1"
OTHER = "m-proof-2"
SIGNED_AT = "2026-12-20T15:30:00.000Z"
TYPES = ("Beratungsvertrag",)
# pk69h: Typbindung ist Pflicht; diese Tests pruefen die typunabhaengigen Bedingungen.
ANY = {"mandate_type": proof.ANY_MANDATE_TYPE, "mandate_type_of": None}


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
    engine = create_engine(f"sqlite:///{tmp_path / 'proof.db'}")
    ContractDocument.__table__.create(engine)
    OnsiteSignatureEvidence.__table__.create(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    with factory() as s:
        yield s
    engine.dispose()


def _rows(s):
    return lambda sql, params: s.execute(text(sql), params).mappings().all()


def _doc(s, *, raw=b"%PDF-1.4 Vertrag Fassung 2", esigned=True, mandate=MANDATE, **over):
    values = dict(tenant_id="main", mandate_id=mandate, document_type="Beratungsvertrag", title="Vertrag",
                  pdf_base64=base64.b64encode(raw).decode() if raw is not None else None,
                  checksum_sha256=hashlib.sha256(raw if raw is not None else b"").hexdigest(),
                  status="Unterzeichnet" if esigned else "Entwurf", signed_by_advisor=1,
                  signed_by_client=1 if esigned else 0,
                  signature_client_signed_at=SIGNED_AT if esigned else None, deleted_at=None, version=1,
                  supersedes_id=None, created_at="2026-12-01T00:00:00.000Z")
    # A1197c P3-4: beim Unterschreiben festgehaltener Pruefwert der Bytes.
    values["signature_client_document_sha256"] = values["checksum_sha256"] if esigned and raw is not None else None
    values.update(over)
    doc = _row(ContractDocument, **values)
    s.add(doc)
    s.flush()
    return doc


def _onsite(s, doc, **over):
    values = dict(tenant_id="main", transaction_id=str(uuid.uuid4()), mandate_id=doc.mandate_id,
                  document_id=doc.id, document_type=doc.document_type, document_version=doc.version,
                  signer_role="client", signed_at=SIGNED_AT, final_document_hash=doc.checksum_sha256,
                  displayed_document_hash=doc.checksum_sha256, identity_check_result="verified",
                  id_document_valid=1)
    values.update(over)
    s.add(_row(OnsiteSignatureEvidence, **values))
    s.flush()


def _signed(s, doc):
    return proof.client_signed_document(_rows(s), doc.mandate_id, doc.id, types=TYPES, **ANY)


# --- E-Signing ---------------------------------------------------------------------------


def test_esigned_complete_document_with_matching_bytes_counts(session):
    doc = _doc(session)
    found = _signed(session, doc)
    assert found is not None and found["client_signed_at"] == SIGNED_AT and found["channel"] == "e_signing"
    assert found["checksum_sha256"] == hashlib.sha256(b"%PDF-1.4 Vertrag Fassung 2").hexdigest()
    assert proof.client_signed_at(_rows(session), MANDATE, TYPES, **ANY) == SIGNED_AT


@pytest.mark.parametrize("over", [
    pytest.param({"status": "Teilweise unterzeichnet"}, id="status-nicht-abgeschlossen"),
    pytest.param({"signed_by_client": 0}, id="kunde-nicht-unterzeichnet"),
    pytest.param({"signature_client_signed_at": None}, id="ohne-zeitpunkt"),
    pytest.param({"pdf_base64": None}, id="ohne-pdf-bytes"),
    pytest.param({"pdf_base64": ""}, id="leere-pdf-bytes"),
    pytest.param({"pdf_base64": base64.b64encode(b"%PDF-manipuliert").decode()}, id="bytes-geaendert"),
    pytest.param({"pdf_base64": "kein base64!"}, id="bytes-unlesbar"),
    pytest.param({"checksum_sha256": None}, id="ohne-pruefwert"),
    pytest.param({"deleted_at": "2026-12-21T00:00:00.000Z"}, id="geloescht"),
    pytest.param({"document_type": "Sonstiges"}, id="falscher-typ"),
    pytest.param({"signature_client_document_sha256": None}, id="ohne-unterschriebene-bytes"),
    pytest.param({"signature_client_document_sha256": "0" * 64}, id="andere-unterschriebene-bytes"),
])
def test_esigned_document_without_complete_binding_does_not_count(session, over):
    doc = _doc(session, **over)
    assert _signed(session, doc) is None
    assert proof.client_signed_at(_rows(session), MANDATE, TYPES, **ANY) is None


def test_esign_then_bytes_and_checksum_replaced_together_does_not_count(session):
    """Probe A1197c P3-4 umgedreht: Bytes und Pruefwert nach der Unterschrift
    gemeinsam ersetzt -> keine Kundenunterschrift mehr (die unterschriebenen
    Bytes sind festgehalten)."""
    doc = _doc(session)
    assert _signed(session, doc) is not None
    other = b"%PDF-1.4 Vertrag ausgetauscht"
    session.execute(text("UPDATE contract_documents SET pdf_base64 = :b, checksum_sha256 = :c WHERE id = :i"),
                    {"b": base64.b64encode(other).decode(), "c": hashlib.sha256(other).hexdigest(), "i": doc.id})
    assert _signed(session, doc) is None
    assert proof.client_signed_at(_rows(session), MANDATE, TYPES, **ANY) is None


def test_two_signatures_on_one_document_the_earliest_counts(session):
    """A1197c P3-7: E-Signing am 10.12., vor Ort am 15.12. -> Abschluss am 10.12.
    (frueheste belegte Unterschrift, Regel im Blatt); beide Tage genannt."""
    doc = _doc(session, signature_client_signed_at="2026-12-10T09:00:00.000Z")
    _onsite(session, doc, signed_at="2026-12-15T09:00:00.000Z")
    found = _signed(session, doc)
    assert found["client_signed_day"] == "2026-12-10" and found["channel"] == "e_signing"
    assert found["client_signed_days"] == ["2026-12-10", "2026-12-15"]
    assert [f["signed_day"] for f in proof.client_signatures(_rows(session), MANDATE, TYPES, **ANY)] == [
        "2026-12-10", "2026-12-15"]
    # umgekehrte Reihenfolge der Kanaele: wieder die frueheste
    # pk69h: eigenes Mandat (ein zweiter Kopf desselben Mandats waere mehrdeutig)
    doc2 = _doc(session, signature_client_signed_at="2026-12-20T09:00:00.000Z", mandate=OTHER)
    _onsite(session, doc2, signed_at="2026-12-12T09:00:00.000Z")
    assert _signed(session, doc2)["client_signed_day"] == "2026-12-12" and _signed(session, doc2)["channel"] == "onsite"


def test_other_mandate_does_not_count(session):
    doc = _doc(session, mandate=OTHER)
    assert proof.client_signed_document(_rows(session), MANDATE, doc.id, types=TYPES, **ANY) is None
    assert proof.client_signed_at(_rows(session), MANDATE, TYPES, **ANY) is None


def test_superseded_contract_never_counts(session):
    """Aelterer, ersetzter Vertrag: kein Nachweis mehr; der Nachfolger zaehlt nur,
    wenn er selbst unterzeichnet ist."""
    old = _doc(session, raw=b"%PDF alt")
    new = _doc(session, raw=b"%PDF neu", esigned=False, supersedes_id=old.id, version=2)
    assert _signed(session, old) is None
    assert _signed(session, new) is None
    assert proof.client_signed_at(_rows(session), MANDATE, TYPES, **ANY) is None
    assert proof.client_signed_documents(_rows(session), MANDATE, types=TYPES, **ANY) == []
    session.execute(text("UPDATE contract_documents SET deleted_at = '2026-12-22' WHERE id = :id"), {"id": new.id})
    assert _signed(session, old) is not None  # Nachfolger geloescht -> alter wieder aktuell


# --- Vor Ort -----------------------------------------------------------------------------


def test_onsite_evidence_bound_to_document_counts(session):
    doc = _doc(session, esigned=False)
    _onsite(session, doc)
    found = _signed(session, doc)
    assert found is not None and found["channel"] == "onsite" and found["client_signed_at"] == SIGNED_AT


@pytest.mark.parametrize("over", [
    pytest.param({"final_document_hash": "0" * 64}, id="finaler-hash-anders"),
    pytest.param({"displayed_document_hash": "0" * 64}, id="angezeigter-hash-anders"),
    pytest.param({"final_document_hash": hashlib.sha256(b"%PDF frueher").hexdigest()}, id="fruehere-bytes"),
    pytest.param({"document_version": 2}, id="andere-dokumentversion"),
    pytest.param({"identity_check_result": "x"}, id="identitaet-x"),
    pytest.param({"identity_check_result": "failed"}, id="identitaet-failed"),
    pytest.param({"id_document_valid": 0}, id="ausweis-ungueltig"),
    pytest.param({"signer_role": "advisor"}, id="rolle-berater"),
])
def test_onsite_evidence_not_bound_does_not_count(session, over):
    doc = _doc(session, esigned=False)
    _onsite(session, doc, **over)
    assert _signed(session, doc) is None


def test_onsite_evidence_needs_matching_archive_bytes(session):
    doc = _doc(session, esigned=False)
    _onsite(session, doc)
    session.execute(text("UPDATE contract_documents SET pdf_base64 = :b WHERE id = :id"),
                    {"b": base64.b64encode(b"%PDF-manipuliert").decode(), "id": doc.id})
    assert _signed(session, doc) is None


def test_onsite_on_superseded_document_does_not_count(session):
    old = _doc(session, raw=b"%PDF alt", esigned=False)
    _onsite(session, old)
    _doc(session, raw=b"%PDF neu", esigned=False, supersedes_id=old.id, version=2)
    assert _signed(session, old) is None


def test_doc_filter_and_params_bind_further(session):
    """``doc_filter`` ueber den Alias ``cd`` (wie pk69e die Strategie-Bindung)."""
    doc = _doc(session, title="T-1")
    rows = _rows(session)
    assert proof.client_signed_at(rows, MANDATE, TYPES, doc_filter=" AND cd.title = :t", t="T-1", **ANY) == SIGNED_AT
    assert proof.client_signed_at(rows, MANDATE, TYPES, doc_filter=" AND cd.title = :t", t="T-2", **ANY) is None
    assert doc.id


# --- Kalendertag Europe/Zurich -----------------------------------------------------------


@pytest.mark.parametrize("ts,day", [
    ("2026-12-20T23:30:00.000Z", "2026-12-21"),   # Winter: 00:30 in Zuerich
    ("2026-12-20T22:59:59Z", "2026-12-20"),
    ("2026-12-20T23:00:00+00:00", "2026-12-21"),
    ("2026-07-20T22:30:00Z", "2026-07-21"),       # Sommer: 00:30 in Zuerich
    ("2026-07-20T21:59:59.999Z", "2026-07-20"),
    ("2026-12-31T23:30:00Z", "2027-01-01"),       # Jahreswechsel
    ("2027-01-02T00:30:00+01:00", "2027-01-02"),
    ("2028-02-28T23:15:00Z", "2028-02-29"),       # Schalttag
])
def test_zurich_day_edges(ts, day):
    assert proof.zurich_day(ts) == day


def test_zurich_day_matches_zoneinfo_around_every_transition():
    zone = ZoneInfo("Europe/Zurich")
    stamps = []
    for year in range(1996, 2041):
        for month, day in ((3, 25), (10, 25), (12, 31), (2, 28)):
            start = dt.datetime(year, month, day, tzinfo=dt.timezone.utc)
            stamps += [start + dt.timedelta(minutes=30 * k) for k in range(0, 8 * 48)]
    rng = random.Random(20270102)
    stamps += [dt.datetime(2000, 1, 1, tzinfo=dt.timezone.utc) + dt.timedelta(seconds=rng.randrange(10 ** 9))
               for _ in range(2000)]
    for moment in stamps:
        iso = moment.strftime("%Y-%m-%dT%H:%M:%S.000Z")
        assert proof.zurich_day(iso) == moment.astimezone(zone).date().isoformat(), iso


@pytest.mark.parametrize("bad", ["", None, "2026-12-20", "2026-13-01T00:00:00Z", "2026-12-20T24:00:00Z",
                                 "2026-12-20T10:00:00+0100", "gestern"])
def test_zurich_day_invalid_is_none(bad):
    assert proof.zurich_day(bad) is None


# --- Base64 streng -----------------------------------------------------------------------


def _stdlib_sha(text_value):
    try:
        raw = base64.b64decode(text_value, validate=True)
    except (binascii.Error, ValueError):
        return None
    return hashlib.sha256(raw).hexdigest() if raw else None


def test_archived_bytes_sha256_equals_stdlib():
    rng = random.Random(7)
    samples = [base64.b64encode(bytes(rng.randrange(256) for _ in range(n))).decode() for n in range(1, 70)]
    samples += ["QQ==", "QR==", "QUI=", "QUJD", "A===", "AB=C", "ABC", "QQ", "Q===", "QUJD\n", "QU JD", "====",
                "QUJD====", "-_-_", "QUJDRA=="]
    for value in samples:
        assert proof.archived_bytes_sha256(value) == _stdlib_sha(value), value
    assert proof.archived_bytes_sha256(None) is None and proof.archived_bytes_sha256("") is None


def test_base64_table_literal_equals_alphabet():
    assert proof._B64_VALUES == {ch: i for i, ch in enumerate(proof._B64_ALPHABET)}
    assert len(proof._B64_ALPHABET) == 64 == len(set(proof._B64_ALPHABET))
