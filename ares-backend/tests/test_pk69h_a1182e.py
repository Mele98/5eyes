"""pk69h: Bedingungen der Pruefung A1182e (H-391) zu PR #1182.

P2-1  Eindeutiger Kettenkopf in der DB (Teilindex ``ux_contract_documents_chain_slot``):
      zwei gleichzeitige Abrufe (2 Threads, 2 Sessions) legen nie zwei Koepfe an;
      Altbestand mit zwei Koepfen -> kein Nachweis, bis ein Admin aufloest (Audit).
P2-2  Archiv-Hash ueber alle gerenderten Eingaben: geaenderte Parteiangaben ->
      unsigniert neue Fassung, unterschrieben Archivbytes + Hinweis.
P2-3  Mandatstypwechsel -> kein Vertragsabschluss, keine «vereinbarte» Strategie.
P3-1  Bytes und Pruefwert gemeinsam ersetzt -> 409 (Audit-Anker, Inhaltskennung).
P3-3  Altbestand ohne Vertragsinhalts-Hash -> einmal nachgerechnet, nie
      faelschlich «Inhalt geaendert».
P3-4  Schwesterdokumente: 409 bei echter Inhaltsaenderung einer unterschriebenen
      Fassung, neue Fassung nur ausdruecklich, Nachdruck = Archivbytes.
P3-6  Inhaltsgleiches Formular ist kein eigener Entwurf.

Echte DB-Zeilen; keine Nachweisfunktion gepatcht.
"""
from __future__ import annotations

import base64
import hashlib
import json
import threading

import pytest
from fastapi import HTTPException
from sqlalchemy import text

from tests.test_h306_dc_rechnung import EXT_A, HOLD_A, _seed, _snapshot_and_analysis, session_factory  # noqa: F401
from tests.test_pk69_customer_pdf_layout import _legal
from tests.test_pk69f_a1182c import _flat, _set_type, _stored_contract, _vertrag
from tests.test_pk69g_a1182d import _advisor_sign, _archive_bytes, _client_esign, _concluded, _form


@pytest.fixture()
def w(session_factory):  # noqa: F811
    from tests.client_onboarding_fixture import confirm_test_kyc

    s = session_factory()
    m, adv = _seed(s, HOLD_A, EXT_A[:3])
    _snapshot_and_analysis(s, m, adv)
    _legal(s, m)
    confirm_test_kyc(s, m.client_id, actor_id=adv.id)
    s.commit()
    yield {"s": s, "m": m, "adv": adv, "sf": session_factory}
    s.close()


def _heads(w, doc_type="Beratungsvertrag"):
    from core.client_signature_proof import chain_heads
    from services.document_archive import _rows

    return chain_heads(_rows(w["s"]), str(w["m"].id), (doc_type,)).get(doc_type, [])


def _archived(w, doc_type="Beratungsvertrag"):
    return w["s"].execute(text(
        "SELECT id, version, supersedes_id, chain_slot FROM contract_documents WHERE mandate_id = :m"
        " AND document_type = :t AND deleted_at IS NULL AND pdf_base64 IS NOT NULL ORDER BY version, created_at"),
        {"m": w["m"].id, "t": doc_type}).fetchall()


def _archive(db, w, pdf=b"%PDF-1.4 Protokoll A", **kw):
    from services.document_archive import archive_generated_pdf

    return archive_generated_pdf(db, mandate_id=w["m"].id, document_type=kw.pop("document_type", "Protokoll"),
                                 title="Protokoll", pdf_bytes=pdf,
                                 content_hash=kw.pop("content_hash", hashlib.sha256(pdf).hexdigest()),
                                 current_user=w["adv"], **kw)


def _race(w, calls):
    """Zwei Abrufe in 2 Threads mit je eigener Session. Beide lesen den Kopf,
    bevor einer schreibt (Barriere nach dem Lesen): echter Wettlauf um den Platz."""
    import services.document_archive as archive

    barrier = threading.Barrier(len(calls), timeout=30)
    real_head = archive.chain_head
    waited = threading.local()

    def head_then_wait(db, mandate_id, document_type):
        found = real_head(db, mandate_id, document_type)
        if not getattr(waited, "done", False):
            waited.done = True
            barrier.wait()
        return found

    results, errors = [None] * len(calls), []
    # Produktions-Engine auf derselben Datei (WAL, busy_timeout, wie database.py)
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from database import attach_sqlite_pragmas, build_connect_args

    url = str(w["s"].get_bind().url)
    engine = create_engine(url, connect_args=build_connect_args(database_url=url))
    attach_sqlite_pragmas(engine)
    factory = sessionmaker(autocommit=False, autoflush=False, expire_on_commit=False, bind=engine)
    w["s"].commit()

    def run(i, call):
        s = factory()
        try:
            results[i] = call(s)
        except BaseException:  # noqa: BLE001 - Test sammelt jeden Fehler (mit Ablauf)
            import traceback

            errors.append(traceback.format_exc()[-2500:])
        finally:
            s.close()

    archive.chain_head = head_then_wait
    try:
        threads = [threading.Thread(target=run, args=(i, c)) for i, c in enumerate(calls)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(60)
    finally:
        archive.chain_head = real_head
        engine.dispose()
    assert not errors, errors
    return results


# ------------------------------------------------------------------ P2-1
def test_parallel_first_archive_leaves_one_head(w):
    """2 Threads, 2 Sessions, gleicher Erstabruf -> eine Fassung; beide liefern sie."""
    docs = _race(w, [lambda s: str(_archive(s, w).id), lambda s: str(_archive(s, w).id)])
    rows = _archived(w, "Protokoll")
    assert len(rows) == 1 and docs[0] == docs[1] == rows[0][0]
    assert rows[0][3] == "root"
    assert _heads(w, "Protokoll") == [rows[0][0]]


def test_parallel_new_version_of_a_signed_head_leaves_one_head(w):
    """Unterschriebene Fassung, zwei gleichzeitige ausdrueckliche Neufassungen ->
    genau ein neuer Kopf (Platz = Vorgaenger), die Unterschrift bleibt im Archiv."""
    v1 = _archive(w["s"], w)
    _client_esign(w, v1.id)
    docs = _race(w, [lambda s: str(_archive(s, w, pdf=b"%PDF-1.4 Protokoll B", new_version=True).id),
                     lambda s: str(_archive(s, w, pdf=b"%PDF-1.4 Protokoll B", new_version=True).id)])
    rows = _archived(w, "Protokoll")
    assert len(rows) == 2 and docs[0] == docs[1] == rows[1][0]
    assert rows[1][2] == v1.id and rows[1][3] == v1.id
    assert _heads(w, "Protokoll") == [rows[1][0]]


def test_parallel_first_contract_fetch_returns_the_same_archive(w):
    """Route: zwei gleichzeitige Erstabrufe des Vertrags (2 Sessions) -> 200, dieselbe
    Fassung, dieselben Bytes, ein Kopf."""
    from routers.pdf_reports import get_vertrag_pdf

    form = _form(w)

    def fetch(s):
        r = get_vertrag_pdf(w["m"].id, document_id=form, db=s, current_user=w["adv"])
        return r.status_code, r.headers["X-Ares-Contract-Document-Id"], r.body

    (c1, d1, b1), (c2, d2, b2) = _race(w, [fetch, fetch])
    assert c1 == c2 == 200 and d1 == d2 and b1 == b2 == _archive_bytes(w, d1)
    assert [r[0] for r in _archived(w)] == [d1]


def test_db_rejects_a_second_head_on_the_same_slot(w):
    """Die DB selbst (Teilindex) verhindert den zweiten Kopf, auch ohne App-Logik."""
    from sqlalchemy.exc import IntegrityError

    def insert(doc_id):
        w["s"].execute(text(
            "INSERT INTO contract_documents (id, mandate_id, document_type, title, status, version, chain_slot,"
            " signed_by_advisor, signed_by_client,"
            " created_by, created_at, updated_at) VALUES (:i, :m, 'Protokoll', 'P', 'Archiviert', 1, 'root', 0, 0,"
            " :u, '2027-01-02T10:00:00.000Z', '2027-01-02T10:00:00.000Z')"), {"i": doc_id, "m": w["m"].id,
                                                                                "u": w["adv"].id})

    insert("slot-a")
    with pytest.raises(IntegrityError):
        insert("slot-b")
    w["s"].rollback()


def _legacy_twin_heads(w):
    """Altbestand vor dem Index: zwei Koepfe ohne Platz (chain_slot NULL), der erste
    vom Kunden unterschrieben."""
    a = _archive(w["s"], w, document_type="Beratungsvertrag", pdf=b"%PDF-1.4 Vertrag A")
    b = _archive(w["s"], w, document_type="Beratungsvertrag", pdf=b"%PDF-1.4 Vertrag B")
    w["s"].execute(text("UPDATE contract_documents SET chain_slot = NULL, supersedes_id = NULL, version = 1,"
                        " content_json = :c WHERE id IN (:a, :b)"),
                   {"a": a.id, "b": b.id, "c": json.dumps({"mandate_type": w["m"].mandate_type})})
    w["s"].commit()
    _client_esign(w, a.id)
    return a.id, b.id


def test_ambiguous_legacy_chain_blocks_evidence_until_an_admin_resolves_it(w):
    from services.document_archive import ContractChainError, current_contract_archive, resolve_ambiguous_chain

    signed, twin = _legacy_twin_heads(w)
    assert sorted(_heads(w)) == sorted([signed, twin])
    assert _concluded(w) is None  # mehrdeutig -> kein Nachweis
    with pytest.raises(ContractChainError):
        current_contract_archive(w["s"], w["m"].id)
    with pytest.raises(HTTPException) as exc:  # Vertrags-PDF fail-closed
        _vertrag(w, document_id=_form(w))
    assert exc.value.status_code == 409
    kw = dict(mandate_id=w["m"].id, document_type="Beratungsvertrag", reason="Doppelabruf 2026 bereinigt")
    with pytest.raises(PermissionError):
        resolve_ambiguous_chain(w["s"], keep_id=signed, current_user=w["adv"], **kw)
    admin = w["adv"]
    admin.role = "admin"
    with pytest.raises(ValueError):  # die unterschriebene Fassung wird nie zurueckgezogen
        resolve_ambiguous_chain(w["s"], keep_id=twin, current_user=admin, **kw)
    assert resolve_ambiguous_chain(w["s"], keep_id=signed, current_user=admin, **kw) == {
        "kept": signed, "retired": [twin]}
    admin.role = "advisor"
    assert _heads(w) == [signed] and _concluded(w) == "2027-01-02T09:00:00.000Z"
    audit = w["s"].execute(text(
        "SELECT action, new_value FROM audit_log WHERE record_id = :d AND field_name = 'chain_resolution'"),
        {"d": twin}).fetchall()
    assert len(audit) == 1 and audit[0][0] == "DELETE" and json.loads(audit[0][1])["kept"] == signed
    assert w["s"].execute(text("SELECT chain_slot FROM contract_documents WHERE id = :d"),
                          {"d": signed}).scalar() == "root"


def test_chain_slot_backfill_only_for_unique_slots_and_idempotent(w):
    """Migration/Laufzeit-Nachtrag: nur eindeutige Plaetze erhalten ``chain_slot``;
    doppelte Altbestaende bleiben ohne (Admin-Aufloesung). Zweiter Lauf aendert nichts."""
    from core.document_chain_slot import BACKFILL_CHAIN_SLOT_SQL

    signed, twin = _legacy_twin_heads(w)
    one = _archive(w["s"], w, pdf=b"%PDF-1.4 Protokoll solo")
    w["s"].execute(text("UPDATE contract_documents SET chain_slot = NULL WHERE id = :d"), {"d": one.id})
    w["s"].commit()
    for _ in range(2):
        w["s"].execute(text(BACKFILL_CHAIN_SLOT_SQL))
        w["s"].commit()
        slots = dict(w["s"].execute(text("SELECT id, chain_slot FROM contract_documents WHERE id IN (:a, :b, :c)"),
                                    {"a": signed, "b": twin, "c": one.id}).fetchall())
        assert slots == {signed: None, twin: None, one.id: "root"}


def test_client_document_sha256_backfill_only_for_client_signed(w):
    from core.document_chain_slot import BACKFILL_CLIENT_DOCUMENT_SHA256_SQL

    signed = _archive(w["s"], w, pdf=b"%PDF-1.4 S")
    open_ = _archive(w["s"], w, document_type="Kostenausweis", pdf=b"%PDF-1.4 O")
    _client_esign(w, signed.id)
    w["s"].execute(text("UPDATE contract_documents SET signature_client_document_sha256 = NULL"))
    w["s"].commit()
    for _ in range(2):
        w["s"].execute(text(BACKFILL_CLIENT_DOCUMENT_SHA256_SQL))
        w["s"].commit()
        got = dict(w["s"].execute(text("SELECT id, signature_client_document_sha256 FROM contract_documents"
                                       " WHERE id IN (:a, :b)"), {"a": signed.id, "b": open_.id}).fetchall())
        assert got == {signed.id: signed.checksum_sha256, open_.id: None}


# ------------------------------------------------------------------ P2-2
def _rename_client(w, last_name):
    from models.clients import Client

    client = w["s"].get(Client, w["m"].client_id)  # ORM: Namen sind verschluesselt gespeichert
    client.last_name = last_name
    w["s"].commit()


def test_party_change_unsigned_makes_a_new_version_with_the_new_name(w):
    form = _form(w)
    first = _vertrag(w, document_id=form)
    v1 = first.headers["X-Ares-Contract-Document-Id"]
    _rename_client(w, "Neuname-Fiktiv")
    second = _vertrag(w, document_id=form)
    v2 = second.headers["X-Ares-Contract-Document-Id"]
    assert v2 != v1 and "Neuname-Fiktiv" in _flat(second.body) and "Neuname-Fiktiv" not in _flat(first.body)
    rows = _archived(w)
    assert [r[0] for r in rows] == [v1, v2] and rows[1][2] == v1 and _heads(w) == [v2]


def test_party_change_after_signature_keeps_the_archive_bytes_and_notes_it(w):
    from urllib.parse import unquote

    from core.customer_terms import CONTRACT_PARTIES_CHANGED_TEXT

    form = _form(w)
    v1 = _vertrag(w, document_id=form).headers["X-Ares-Contract-Document-Id"]
    _client_esign(w, v1)
    _rename_client(w, "Neuname-Fiktiv")
    again = _vertrag(w, document_id=form)
    assert again.headers["X-Ares-Contract-Document-Id"] == v1 and again.body == _archive_bytes(w, v1)
    assert again.headers["X-Ares-Contract-Parties-Changed"] == "true"
    assert unquote(again.headers["X-Ares-Contract-Notice"]) == CONTRACT_PARTIES_CHANGED_TEXT
    assert "Angaben seit der Unterzeichnung geändert" in CONTRACT_PARTIES_CHANGED_TEXT
    assert [r[0] for r in _archived(w)] == [v1] and _concluded(w) == "2027-01-02T09:00:00.000Z"


# ------------------------------------------------------------------ P2-3
def test_mandate_type_switch_removes_contract_and_agreed_strategy(w):
    from routers.pdf_reports import _build_pdf_context

    form = _form(w)
    v1 = _vertrag(w, document_id=form).headers["X-Ares-Contract-Document-Id"]
    _client_esign(w, v1)
    assert _concluded(w) == "2027-01-02T09:00:00.000Z"
    _set_type(w, "Vermögensverwaltung")
    assert _concluded(w) is None
    ctx = _build_pdf_context(w["m"], w["adv"], w["s"], allocation_free=True, document="Vertrag")
    assert ctx.contract_concluded is False and ctx.strategy_agreed is False


# ------------------------------------------------------------------ P3-1
def test_forged_bytes_and_checksum_are_refused(w):
    """Bytes und Pruefwert gemeinsam ersetzt (auch mit passender Inhaltskennung im
    content_json) -> 409, nie die gefaelschten Bytes."""
    from services.document_archive import embedded_archive_mark

    form = _form(w)
    first = _vertrag(w, document_id=form)
    v1 = first.headers["X-Ares-Contract-Document-Id"]
    mark = embedded_archive_mark(first.body)
    assert mark and len(mark) == 64  # Inhaltskennung aus den Quelldaten in den Bytes
    _client_esign(w, v1)
    forged = first.body + b"\n% nachtraeglich veraendert\n"
    assert forged != first.body
    w["s"].execute(text("UPDATE contract_documents SET pdf_base64 = :p, checksum_sha256 = :c,"
                        " signature_client_document_sha256 = :c WHERE id = :d"),
                   {"p": base64.b64encode(forged).decode(), "c": hashlib.sha256(forged).hexdigest(), "d": v1})
    w["s"].commit()
    with pytest.raises(HTTPException) as exc:
        _vertrag(w, document_id=form)
    assert exc.value.status_code == 409


def test_archive_mark_mismatch_is_refused(w):
    """Kennung der Bytes passt nicht zu den Quelldaten (Bytes einer anderen Fassung,
    Audit-Anker mitgefaelscht) -> 409."""
    form = _form(w)
    first = _vertrag(w, document_id=form)
    v1 = first.headers["X-Ares-Contract-Document-Id"]
    other = first.body.replace(b"ares-content:", b"ares-content:").replace(
        first.body.split(b"ares-content:")[1][:64], b"f" * 64)
    _client_esign(w, v1)
    checksum = hashlib.sha256(other).hexdigest()
    w["s"].execute(text("UPDATE contract_documents SET pdf_base64 = :p, checksum_sha256 = :c,"
                        " signature_client_document_sha256 = :c WHERE id = :d"),
                   {"p": base64.b64encode(other).decode(), "c": checksum, "d": v1})
    w["s"].execute(text("UPDATE audit_log SET new_value = :c WHERE record_id = :d AND field_name = 'checksum_sha256'"),
                   {"c": checksum, "d": v1})
    w["s"].commit()
    with pytest.raises(HTTPException) as exc:
        _vertrag(w, document_id=form)
    assert exc.value.status_code == 409


# ------------------------------------------------------------------ P3-3
def _make_legacy(w, doc_id, *, matching=True):
    """Fassung vor dem Vertragsinhalts-Hash: content_json ohne contract_terms_hash/
    archive_mark, content_hash im Schema vor pk69g (``content_hash_for``)."""
    import dataclasses

    from routers.pdf_reports import _contract_data_with_template
    from services.document_archive import archive_source_id, content_hash_for
    from models.review import ContractDocument

    doc = w["s"].get(ContractDocument, doc_id)
    content = json.loads(doc.content_json)
    for key in ("contract_terms_hash", "contract_parties_hash", "archive_mark"):
        content.pop(key, None)
    data, _template = _contract_data_with_template(w["m"], content["source_document_id"], w["s"])
    legacy = content_hash_for(dataclasses.replace(data, source_document_id=archive_source_id(doc)))
    doc.content_json = json.dumps(content, sort_keys=True, ensure_ascii=False)
    doc.content_hash = legacy if matching else "0" * 64
    w["s"].commit()


def test_legacy_contract_is_recomputed_once_and_reprints_the_archive(w):
    form = _form(w)
    v1 = _vertrag(w, document_id=form).headers["X-Ares-Contract-Document-Id"]
    _client_esign(w, v1)
    _make_legacy(w, v1)
    again = _vertrag(w, document_id=form)
    assert again.headers["X-Ares-Contract-Document-Id"] == v1 and again.body == _archive_bytes(w, v1)
    stored = json.loads(w["s"].execute(text("SELECT content_json FROM contract_documents WHERE id = :d"),
                                       {"d": v1}).scalar())
    assert stored["contract_terms_hash_migrated"] is True and len(stored["contract_terms_hash"]) == 64
    assert w["s"].execute(text("SELECT COUNT(*) FROM audit_log WHERE record_id = :d"
                               " AND field_name = 'contract_terms_hash'"), {"d": v1}).scalar() == 1
    _vertrag(w, document_id=form)  # einmal: kein zweiter Migrationseintrag
    assert w["s"].execute(text("SELECT COUNT(*) FROM audit_log WHERE record_id = :d"
                               " AND field_name = 'contract_terms_hash'"), {"d": v1}).scalar() == 1


def test_unverifiable_legacy_contract_is_not_reported_as_changed(w):
    form = _form(w)
    v1 = _vertrag(w, document_id=form).headers["X-Ares-Contract-Document-Id"]
    _client_esign(w, v1)
    _make_legacy(w, v1, matching=False)
    with pytest.raises(HTTPException) as exc:
        _vertrag(w, document_id=form)
    assert exc.value.status_code == 409 and exc.value.detail["reason_code"] == "CONTRACT_LEGACY_UNVERIFIABLE"


# ------------------------------------------------------------------ P3-4
def test_signed_sibling_document_is_locked_until_a_new_version_is_requested(w):
    """Protokoll (Schwesterdokument, derselbe Archivpfad): unterschrieben +
    geaenderter Inhalt -> SignedDocumentChanged/409; ``new_version`` -> neue
    Fassung; gleicher Inhalt -> dieselbe Fassung (Archivbytes)."""
    from routers.pdf_reports import _archive_or_409
    from services.document_archive import SignedDocumentChanged, delivered_bytes

    v1 = _archive(w["s"], w)
    _advisor_sign(w, v1.id)
    with pytest.raises(SignedDocumentChanged):
        _archive(w["s"], w, pdf=b"%PDF-1.4 Protokoll B")
    with pytest.raises(HTTPException) as exc:
        _archive_or_409(w["s"], mandate_id=w["m"].id, document_type="Protokoll", title="Protokoll",
                        pdf_bytes=b"%PDF-1.4 Protokoll B",
                        content_hash=hashlib.sha256(b"%PDF-1.4 Protokoll B").hexdigest(), current_user=w["adv"])
    assert exc.value.status_code == 409 and exc.value.detail["reason_code"] == "DOCUMENT_SIGNED_CONTENT_CHANGED"
    assert exc.value.detail["signed_document_id"] == v1.id
    same = _archive(w["s"], w)  # gleicher Inhalt: Nachdruck der unterschriebenen Fassung
    assert same.id == v1.id and delivered_bytes(w["s"], same, b"%PDF-1.4 anders") == b"%PDF-1.4 Protokoll A"
    v2 = _archive(w["s"], w, pdf=b"%PDF-1.4 Protokoll B", new_version=True)
    assert v2.id != v1.id and v2.supersedes_id == v1.id and _heads(w, "Protokoll") == [v2.id]


@pytest.mark.no_test_fee_model
def test_kundeninformation_route_locks_signed_content(w, monkeypatch):
    """Route Kundeninformation: unterschrieben + geaenderte Kosten -> 409; mit
    ``neue_fassung`` neue Fassung; Nachdruck gleicher Kosten = Archivbytes."""
    from routers.pdf_reports import get_kundeninformation_pdf
    from tests.h8_support import Req
    from tests.test_h187_fixrunde1_n935 import _full_payload, _payload_with_zero_fee

    payload = {"p": _full_payload()}
    monkeypatch.setattr("routers.pdf_reports.build_cost_disclosure", lambda db, m: payload["p"])

    def fetch(**kw):
        return get_kundeninformation_pdf(mandate_id=w["m"].id, request=Req(), db=w["s"], current_user=w["adv"], **kw)

    first = fetch()
    v1 = first.headers["X-Client-Information-Document-Id"]
    _client_esign(w, v1)
    assert fetch().body == first.body == _archive_bytes(w, v1)
    payload["p"] = _payload_with_zero_fee()
    with pytest.raises(HTTPException) as exc:
        fetch()
    assert exc.value.status_code == 409 and exc.value.detail["reason_code"] == "DOCUMENT_SIGNED_CONTENT_CHANGED"
    second = fetch(neue_fassung=True)
    v2 = second.headers["X-Client-Information-Document-Id"]
    assert v2 != v1 and second.body == _archive_bytes(w, v2)
    assert fetch().headers["X-Client-Information-Document-Id"] == v2


# ------------------------------------------------------------------ P3-6
def test_equivalent_form_is_no_own_draft(w):
    from routers.pdf_reports import get_contract_form_state

    form = _form(w)
    v1 = _vertrag(w, document_id=form).headers["X-Ares-Contract-Document-Id"]
    twin = _form(w)  # gleicher Inhalt, eigene Zeile
    other = _form(w, sonder="Andere Sondervereinbarung")
    state = get_contract_form_state(w["m"].id, db=w["s"], current_user=w["adv"])
    assert state["head_id"] == v1 and state["signed"] is False and state["equivalent_forms"] == [twin]
    _client_esign(w, v1)
    state = get_contract_form_state(w["m"].id, db=w["s"], current_user=w["adv"])
    assert state["signed"] is True and state["equivalent_forms"] == [twin] and other not in state["equivalent_forms"]
