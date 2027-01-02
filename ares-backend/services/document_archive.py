"""Server-seitiges Dokumenten-Archiv fuer generierte Kunden-PDFs.

Kundenfeedback 2026-08-20: Berater wollen in den Stammdaten eine "saubere,
sachliche Ablage" mit History -- verschiedene PDF-Versionen ueber die Zeit,
FINMA-tauglich (wer hat wann welches Dokument erzeugt, unveraenderlich).

ContractDocument (models/review.py) sah dafuer bereits version/
supersedes_id/checksum_sha256/pdf_path vor, aber niemand befuellte sie --
jeder Report-Endpoint (routers/pdf_reports.py) rendert PDF-Bytes rein
in-memory und schickt sie direkt an den Client, ohne Spur in der DB.

archive_generated_pdf() haengt sich an genau diese Endpoints und legt bei
jeder Generierung eine neue, unveraenderliche Version an -- AUSSER der
zugrundeliegende Fachinhalt ist unveraendert zur zuletzt archivierten
Version desselben (mandate_id, document_type) (content_hash-Vergleich):
wiederholtes Anschauen desselben unveraenderten Dokuments erzeugt dann
keinen Doppel-Eintrag, sondern liefert den bestehenden Datensatz zurueck.
Damit bleibt die History eine echte Aenderungs-Story ("verschiedene
PDFs"), kein Klick-Log.

Bewusst NICHT ueber die PDF-Byte-Checksum dedupliziert: ReportLab bettet
pro Rendering einen wechselnden Font-Subset-Tag ein (services/pdf/
reportlab_renderer.py), zwei Renderings desselben Inhalts ergeben also
unterschiedliche Bytes. content_hash wird vom Aufrufer VOR dem Rendern aus
dem *Data-Dataclass (services/pdf/base.py) berechnet und ist damit ein
echtes Fachinhalt-Fingerprint.
"""
from __future__ import annotations

import base64
import dataclasses
import hashlib
import json
import re
from datetime import datetime, timezone
from typing import Any, Optional

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from database import new_uuid
from models.review import ContractDocument
from models.users import User
from core.sustainability_preference import document_binding
from services.audit import log as audit_log
from core.presentation_rounding import ROUNDING_POLICY_VERSION
from core.document_chain_slot import ARCHIVE_MARK_PREFIX, CHAIN_ROOT_SLOT
from core.client_signature_proof import ANY_MANDATE_TYPE, archived_bytes_sha256, chain_heads, client_signed_document
from core.db_integrity import raise_if_check_violation
from core.evidence import SCHEME_V1, evidence_hash
from core.customer_terms import (
    DOCUMENT_ARCHIVE_DAMAGED_TEXT,
    DOCUMENT_CHAIN_AMBIGUOUS_TEXT,
    contract_mandate_type_key,
    evidence_mandate_type_binding as contract_evidence_binding,
    stored_contract_mandate_type,
)


def current_preference_binding(db: Session, mandate_id: str) -> str:
    """E2a (Codex-Vertrag E2, Negativfall 7): Bindungswert der bei der
    Erzeugung aktuellen Nachhaltigkeitspraeferenz (decision_hash bzw.
    'keine-erfassung:<mandat>'). Signatur/Vor-Ort-Signatur vergleichen ihn mit
    der dann aktuellen Erfassung (services/recommendation_release_gate.py::preference_state)."""
    decision_hash = db.execute(
        text(
            "SELECT decision_hash FROM investment_preference_decisions "
            "WHERE mandate_id = :mandate_id ORDER BY sequence_no DESC LIMIT 1"
        ),
        {"mandate_id": mandate_id},
    ).scalar()
    return document_binding(decision_hash, mandate_id)


_HEAD = object()  # Vorgabe: Kopf der Kette (core.client_signature_proof.chain_heads)


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def content_hash_for(data) -> str:
    """SHA-256 ueber ein *Data-Dataclass aus services/pdf/base.py.

    Aufrufer berechnen dies VOR dem Rendern (aus den Fachdaten, nicht aus
    den PDF-Bytes) und uebergeben das Ergebnis an archive_generated_pdf()
    -- siehe Modul-Docstring fuer den Grund.
    """
    # G7 N-894-04: Die Rundungs-Policy gehoert zur Evidenz -- dieselben Fachdaten
    # unter einer anderen Darstellungs-Policy ergeben eine neue Archivversion.
    # Bestehende Archivdokumente bleiben gueltig (pdf_base64/checksum unberuehrt).
    payload = json.dumps(
        {"data": dataclasses.asdict(data), "rounding_policy": ROUNDING_POLICY_VERSION},
        sort_keys=True, default=str,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


class ContractChainError(Exception):
    """Kette der Fassungen nicht eindeutig oder Archivbytes verletzt (fail-closed)."""

    def __init__(self, message: str, **extra: Any) -> None:
        super().__init__(message)
        self.extra = extra


class SignedDocumentChanged(Exception):
    """pk69h (A1182e P3-4): die aktuelle Fassung ist unterschrieben und der Inhalt
    geaendert; eine neue Fassung entsteht nur ausdruecklich (``new_version``)."""

    def __init__(self, head: Any, state: dict) -> None:
        super().__init__("signed document changed")
        self.head = head
        self.state = state


def evidence_mandate_type_binding(db: Session, mandate_id: str, types: Any) -> dict:
    """pk69h (A1182e P2-3): Typbindung der Nachweisregel fuer ``types`` nach der
    einen Regel ``core.customer_terms.evidence_mandate_type_binding`` (Vertrag nur
    fuer den aktuellen Mandatstyp; andere Typen begruendet ``ANY_MANDATE_TYPE``)."""
    current = db.execute(text("SELECT mandate_type FROM mandates WHERE id = :m"), {"m": str(mandate_id)}).scalar()
    return contract_evidence_binding(types, CONTRACT_DOCUMENT_TYPE, current, unbound=ANY_MANDATE_TYPE)


def _rows(db: Session):
    return lambda sql, params: db.execute(text(sql), params).mappings().all()


def chain_head(db: Session, mandate_id: str, document_type: str) -> Optional[ContractDocument]:
    """Aktuelle Fassung (Kopf der Kette, Regel ``core.client_signature_proof.chain_heads``)
    oder None; mehrere Koepfe -> ``ContractChainError`` (nie still die juengste)."""
    heads = chain_heads(_rows(db), str(mandate_id), (document_type,)).get(document_type, [])
    if not heads:
        return None
    if len(heads) != 1:
        raise ContractChainError(DOCUMENT_CHAIN_AMBIGUOUS_TEXT, heads=sorted(heads), document_type=document_type)
    return db.get(ContractDocument, heads[0])


def _same_fassung(doc: Any, content_hash: str, preference_binding: str, binding: dict) -> bool:
    """Inhaltsgleiche Fassung: gleicher Inhalts-Hash, archivierte Bytes und dieselbe
    Bindung an Nachhaltigkeitspraeferenz (E2a) und Allokation (E2b)."""
    return (
        doc is not None and is_archived(doc) and doc.content_hash == content_hash
        and getattr(doc, "bound_preference_decision_hash", None) == preference_binding
        and getattr(doc, "bound_target_allocation_id", None) == binding.get("target_allocation_id")
        and getattr(doc, "bound_preferences_sha256", None) == binding.get("preferences_sha256")
    )


def reusable_head(db: Session, *, mandate_id: str, document_type: str, content_hash: str,
                  binding: dict | None = None) -> Optional[ContractDocument]:
    """Render-once (Kostenausweis, Kundeninformation): der Kopf der Kette, wenn er
    inhaltsgleich ist (dieselbe Regel wie ``archive_generated_pdf``), sonst None."""
    head = chain_head(db, mandate_id, document_type)
    return head if _same_fassung(head, content_hash, current_preference_binding(db, mandate_id),
                                 binding or {}) else None


def archive_generated_pdf(
    db: Session,
    *,
    mandate_id: str,
    document_type: str,
    title: str,
    pdf_bytes: bytes,
    content_hash: str,
    current_user: User,
    ip_address: str | None = None,
    content_json: str | None = None,
    binding: dict | None = None,
    head=_HEAD,
    new_version: bool = False,
) -> ContractDocument:
    """EIN Archivpfad fuer alle archivierten Kunden-PDFs (pk69h, A1182e).

    * Kopf der Kette nach der einen Regel (``chain_head``); mehrdeutig -> fail-closed.
    * Gleicher Inhalt und gleiche Bindungen -> der Kopf (keine neue Fassung).
    * Kopf unterschrieben (jede Spur, ``signature_state``) und Inhalt oder
      Bindung geaendert -> ``SignedDocumentChanged``; eine neue Fassung nur mit
      ``new_version`` (kein GET entwertet still einen Nachweis, P3-4).
    * Eindeutiger Kettenkopf in der DB (``chain_slot``, Teilindex
      ``ux_contract_documents_chain_slot``): zwei gleichzeitige Abrufe legen nie
      zwei Koepfe an; nach einem ``IntegrityError`` wird neu gelesen und der
      bestehende Kopf verwendet (P2-1).
    """
    # ROL-b (CTO-Entscheid H-187): "Lesend" gibt nie ein Dokument ab -- ein
    # Abruf ist eine Ansicht (routers/pdf_reports.py, watermark "ansicht").
    # Letzte Sperre gegen einen kuenftigen Pfad ohne diese Markierung.
    if getattr(current_user, "role", None) == "readonly":
        raise PermissionError("Rolle 'Lesend' archiviert keine Dokumente (nur Ansicht).")
    latest = head if head is not _HEAD else chain_head(db, mandate_id, document_type)
    preference_binding = current_preference_binding(db, mandate_id)
    # E2b / N-888-09: zusaetzlich an die Soll-Allokation gebunden (Aufrufer).
    binding = binding or {}
    bound_ta = binding.get("target_allocation_id")
    bound_prefs = binding.get("preferences_sha256")
    if _same_fassung(latest, content_hash, preference_binding, binding):
        return latest
    if latest is not None and not new_version:
        state = signature_state(db, mandate_id, latest)
        if state["signed"]:
            raise SignedDocumentChanged(latest, state)

    now = _now()
    doc = ContractDocument(
        id=new_uuid(),
        mandate_id=mandate_id,
        document_type=document_type,
        title=title,
        # H8 C-2: optionale Metadaten der Fassung (z.B. Kundeninformation:
        # Vorlagenversion, Revision/Hash der rechtlichen Angaben).
        content_json=content_json,
        pdf_base64=base64.b64encode(pdf_bytes).decode("ascii"),
        checksum_sha256=hashlib.sha256(pdf_bytes).hexdigest(),
        content_hash=content_hash,
        bound_preference_decision_hash=preference_binding,
        bound_target_allocation_id=bound_ta,
        bound_preferences_sha256=bound_prefs,
        pdf_generated_at=now,
        # "Archiviert" ist ein vorbestehender, bisher ungenutzter Status-Wert
        # (CHECK-Constraint in ares_schema.sql) -- passt exakt:
        # ein automatisch abgelegtes Dokument ist weder Entwurf noch signiert.
        status="Archiviert",
        signed_by_advisor=0,
        signed_by_client=0,
        version=(latest.version + 1) if latest is not None else 1,
        supersedes_id=latest.id if latest is not None else None,
        chain_slot=str(latest.id) if latest is not None else CHAIN_ROOT_SLOT,
        created_by=current_user.id,
        created_at=now,
        updated_at=now,
    )
    try:
        with db.begin_nested():
            if db.get_bind().dialect.name == "sqlite":
                # SQLite (WAL): zuerst die Schreibsperre, dann lesen. Sonst liest der
                # before_insert-Hook (Mandant) im Savepoint einen Stand, der nach dem
                # Commit eines gleichzeitigen Abrufs veraltet ist -> «database is
                # locked» statt des Indexkonflikts. Mit der Sperre sieht der INSERT
                # den neuen Kopf und scheitert sauber am Teilindex (IntegrityError).
                db.execute(text("UPDATE contract_documents SET chain_slot = chain_slot WHERE id = :none"),
                           {"none": ""})
            db.add(doc)
            db.flush()
    except IntegrityError as exc:
        # Ein CHECK-Verstoss ist kein Konflikt (422), nie als Kettenplatz deuten.
        raise_if_check_violation(exc)
        # P2-1: ein gleichzeitiger Abruf hat denselben Kettenplatz belegt --
        # neu lesen und den bestehenden Kopf verwenden (nie ein zweiter Kopf).
        db.expire_all()
        current = chain_head(db, mandate_id, document_type)
        if current is None:  # Platz belegt, aber kein Kopf lesbar: fail-closed
            db.rollback()
            raise ContractChainError(DOCUMENT_CHAIN_AMBIGUOUS_TEXT, document_type=document_type)
        # pk69i (A1182f P3-12): der gelesene Kopf ist committet; die Transaktion
        # dieses Abrufs (SQLite-Schreibsperre aus dem Savepoint, die das Zurueck-
        # setzen des Savepoints nicht freigibt) sofort beenden, damit andere
        # Schreiber nicht bis zum Ende des Requests warten. Beendet wie der
        # Erfolgsweg (commit): der Savepoint ist schon zurueckgesetzt (kein
        # Dokument), ein rollback verwuerfe bereits geflushte Arbeit des Aufrufers.
        db.commit()
        return current
    audit_log(
        db,
        user_id=current_user.id,
        user_name=current_user.full_name,
        table_name="contract_documents",
        record_id=doc.id,
        action="CREATE",
        # P3-1: Pruefwert der archivierten Bytes im unveraenderlichen Audit-Protokoll.
        field_name="checksum_sha256",
        new_value=doc.checksum_sha256,
        mandate_id=mandate_id,
        ip_address=ip_address,
    )
    db.commit()
    db.refresh(doc)
    return doc


def delivered_bytes(db: Session, doc: Any, pdf_bytes: bytes) -> bytes:
    """Bytes, die ein Abruf ausliefert: eine unterschriebene (wiederverwendete)
    Fassung immer mit ihren Archivbytes (Nachdruck = Archiv, Lehre A1182d); sonst
    die gerenderten Bytes."""
    if doc is None or hashlib.sha256(pdf_bytes).hexdigest() == getattr(doc, "checksum_sha256", None):
        return pdf_bytes
    if signature_state(db, str(doc.mandate_id), doc)["signed"]:
        return verified_archive_bytes(db, doc)
    return pdf_bytes


def resolve_ambiguous_chain(db: Session, *, mandate_id: str, document_type: str, keep_id: str,
                            reason: str, current_user: User, ip_address: str | None = None) -> dict:
    """pk69h (A1182e P2-1): Admin-Werkzeug fuer Altbestaende mit mehreren Koepfen.

    Die gewaehlte Fassung bleibt Kopf; jeder andere Kopf wird mit Audit-Eintrag
    (Grund, behaltene Fassung) zurueckgezogen (``deleted_at``). Ein anderer Kopf
    mit einer Unterschriftsspur wird nie zurueckgezogen (ValueError): dann ist
    er zu behalten. Ohne Aufloesung bleibt die Sperre bestehen (fail-closed)."""
    if getattr(current_user, "role", None) != "admin":
        raise PermissionError("Nur Administratoren lösen eine mehrdeutige Fassungskette auf.")
    if not str(reason or "").strip():
        raise ValueError("Begründung fehlt")
    heads = chain_heads(_rows(db), str(mandate_id), (document_type,)).get(document_type, [])
    if len(heads) < 2:
        raise ValueError("Die Kette ist eindeutig; nichts aufzulösen.")
    if keep_id not in heads:
        raise ValueError("Die behaltene Fassung ist kein Kopf dieser Kette.")
    retired = []
    others = [db.get(ContractDocument, h) for h in heads if h != keep_id]
    for other in others:
        if signature_state(db, mandate_id, other)["signed"]:
            raise ValueError(f"Fassung {other.id} trägt eine Unterschrift und wird nicht zurückgezogen.")
    now = _now()
    for other in others:
        other.deleted_at = now
        other.chain_slot = None
        other.updated_at = now
        retired.append(str(other.id))
        audit_log(db, user_id=current_user.id, user_name=current_user.full_name, table_name="contract_documents",
                  record_id=str(other.id), action="DELETE", field_name="chain_resolution",
                  old_value=json.dumps({"heads": sorted(heads)}, sort_keys=True),
                  new_value=json.dumps({"kept": keep_id, "reason": str(reason).strip()}, sort_keys=True,
                                       ensure_ascii=False),
                  mandate_id=mandate_id, ip_address=ip_address)
    db.flush()
    keep = db.get(ContractDocument, keep_id)
    if keep.chain_slot is None:
        keep.chain_slot = str(keep.supersedes_id) if keep.supersedes_id else CHAIN_ROOT_SLOT
    db.commit()
    return {"kept": keep_id, "retired": retired}


# ---------------------------------------------------------------------------
# Fassungen des Beratungsvertrags (pk69g, A1182d P1-1)
#
# pk69g (A1182d P1-1): Fassungen des Beratungsvertrags.
#
# CTO-Vorgabe: ein unterschriebenes Dokument ist unveraenderlich.
#
# * Quelle eines Vertrags-PDF ist immer ein **Formularvertrag** (Zeile
#   ``Beratungsvertrag`` ohne archivierte Bytes), nie eine Archivfassung: eine
#   Archivfassung wird auf ihren ``source_document_id`` aufgeloest.
# * Die **aktuelle Fassung** ist die juengste nicht geloeschte, nicht ersetzte
#   Archivfassung des Mandats (Kopf der Kette ``supersedes_id``). Eine
#   mehrdeutige Kette (mehrere Koepfe) ist eine Integritaetsverletzung
#   (fail-closed), nie still eine Auswahl.
# * Der **Vertragsinhalt** wird kanonisch gehasht (``contract_terms_hash``):
#   Mandatstyp, Titel, Praeambel, Haftung, Sondervereinbarung, Ort, Datum und
#   die Vorlage (Katalogversion, Pruefwert, Klauseln). Ein neuer Formularvertrag
#   mit gleichem Inhalt ist kein neuer Vertrag. Das Beratungsvermoegen ist eine
#   Angabe zum Zeitpunkt des Abschlusses, kein Vertragsinhalt.
# * Eine Fassung gilt als **unterschrieben**, sobald es irgendeine Spur einer
#   Unterschrift gibt (Berater oder Kunde, E-Signing, Vor-Ort-Nachweis, Regel
#   ``core.client_signature_proof``). Dann liefert jeder Abruf mit gleichem
#   Inhalt die Archivbytes (Pruefwert beim Lesen nachgerechnet). Ein geaenderter
#   Inhalt ist ein neuer Vertrag, der nur auf ausdruecklichen Wunsch entsteht
#   (kein GET entwertet still einen Nachweis).
#
# Reine Lese-Hilfen; das Archivieren selbst bleibt in
# ``routers/pdf_reports.get_vertrag_pdf`` (Archivschreiber-Waechter H-297b).
# ---------------------------------------------------------------------------

CONTRACT_TERMS_KIND = "ares.contract_terms/1"
CONTRACT_DOCUMENT_TYPE = "Beratungsvertrag"
#: Statuswerte einer Archivfassung ohne jede Unterschrift.
_UNSIGNED_STATUSES = frozenset({"Archiviert", "Entwurf"})


def _json(content_json: Any) -> dict:
    try:
        parsed = json.loads(content_json) if content_json else {}
    except (TypeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def is_archived(doc: Any) -> bool:
    return bool(getattr(doc, "pdf_base64", None))


def archive_source_id(doc: Any) -> Optional[str]:
    """Formularvertrag, aus dem eine Archivfassung entstand (oder None)."""
    value = _json(getattr(doc, "content_json", None)).get("source_document_id")
    return str(value) if value else None


def stored_terms_hash(doc: Any) -> Optional[str]:
    value = _json(getattr(doc, "content_json", None)).get("contract_terms_hash")
    return str(value) if value else None


def stored_mandate_type(doc: Any) -> Optional[str]:
    """Mandatstyp, fuer den ein gespeicherter Vertrag erfasst wurde
    (``core.customer_terms.stored_contract_mandate_type``)."""
    return stored_contract_mandate_type(_json(getattr(doc, "content_json", None)), getattr(doc, "title", None))


def contract_terms(data: Any, mandate_type: Any) -> dict:
    """Kanonischer Vertragsinhalt (typisiert; None, "" und 0 bleiben verschieden)."""
    return {
        "kind": CONTRACT_TERMS_KIND,
        "mandate_type": contract_mandate_type_key(mandate_type),
        "document_type": data.document_type,
        "document_title": data.document_title,
        "praeambel": data.praeambel,
        "haftungsklausel": data.haftungsklausel,
        "sondervereinbarungen": data.sondervereinbarungen,
        "ort_unterzeichnung": data.ort_unterzeichnung,
        "vereinbarungs_datum": data.vereinbarungs_datum,
        "contract_catalog_version": data.contract_catalog_version,
        "contract_template_hash": data.contract_template_hash,
        "contract_clauses": [[label, body] for label, body in (data.contract_clauses or ())],
    }


def contract_terms_hash(data: Any, mandate_type: Any) -> str:
    """Kanonischer Inhalts-Hash des Vertrags (SCHEME_V1 ueber core.evidence)."""
    return evidence_hash(contract_terms(data, mandate_type), scheme=SCHEME_V1)


def archive_content_data(data: Any) -> Any:
    """Fachdaten fuer den Archiv-Hash ohne die Herkunftskennung: derselbe
    Inhalt aus einem anderen Formular (oder ueber die Archivkennung
    abgerufen) ist dieselbe Fassung."""
    return dataclasses.replace(data, source_document_id=None)


CONTRACT_ARCHIVE_KIND = "ares.contract_archive/1"
#: VertragData-Felder, die NICHT gerendert werden (Herkunft); alle anderen gehen
#: ueber ``contract_terms`` oder ``_CONTRACT_RENDERED_FIELDS`` in den Archiv-Hash.
CONTRACT_UNRENDERED_FIELDS = frozenset({"source_document_id"})
#: pk69i (A1182f P3-14): gerenderte Angaben AUSSERHALB des Archiv-Hashes, mit Grund.
#: Der Fuss-Disclaimer (Wortlaut des Rechtspakets je Mandatstyp) ist Vertragstext
#: gegenueber dem Kunden und steht deshalb IM Hash (``footer_disclaimer``).
CONTRACT_ARCHIVE_EXCLUDED_RENDERED = {
    # Das Erstelldatum gehoert zur Fassung: eine inhaltsgleiche Fassung wird mit
    # ihrem Erstelldatum wieder ausgeliefert (Nachdruck = Archivbytes); ein neues
    # Datum allein ist keine neue Fassung.
    "report_date": "Erstellt am -- Datum der Fassung",
    # Die Dokument-Nr. leitet sich aus mandates.updated_at ab und aendert mit jeder
    # Mandatsaenderung, auch einer vertragsfremden (Freshness-Querschnitt: eine
    # irrelevante Aenderung erzeugt keine neue Fassung).
    "audit_hash": "Dokument-Nr. -- Kennung der Fassung, nicht Vertragsinhalt",
    # Wanduhr des Renderns (Render-once: die Archivbytes tragen die erste Zeit).
    "generated_at": "Erzeugt -- Zeitpunkt des Renderns",
}
_CONTRACT_RENDERED_FIELDS = ("mandate_number", "advisory_wealth_rappen")


def contract_parties(ctx: Any) -> dict:
    """pk69h (A1182e P2-2): gerenderte Partei- und Firmenangaben des Vertrags
    (Kopf: Kunde/Mandat, Berater, Firma; Waehrung der Betraege)."""
    return {
        "client": getattr(ctx, "mandate_name", None),
        "advisor": getattr(ctx, "advisor_name", None),
        "firm": getattr(ctx, "advisor_org", None),
        "currency": getattr(ctx, "base_currency", None),
    }


def contract_parties_hash(ctx: Any) -> str:
    return evidence_hash({"kind": CONTRACT_ARCHIVE_KIND + "/parties", "parties": contract_parties(ctx)},
                         scheme=SCHEME_V1)


def contract_archive_hash(data: Any, mandate_type: Any, ctx: Any, *, footer_disclaimer: str) -> str:
    """pk69h (A1182e P2-2): Archiv-Inhalts-Hash ueber ALLE gerenderten Eingaben --
    Vertragsinhalt (``contract_terms``), die uebrigen gerenderten VertragData-
    Felder, Kunde, Berater und Firma (``contract_parties``) und die
    Rundungs-Policy; EINE Hash-Funktion (core.evidence SCHEME_V1). Unsigniert
    und eine Angabe geaendert -> neue Fassung. Nicht im Hash:
    ``CONTRACT_ARCHIVE_EXCLUDED_RENDERED`` (mit Grund). ``footer_disclaimer``:
    der gerenderte Fuss-Disclaimer (``services.pdf.components.footer.
    footer_disclaimer_text(ctx)``, vom Aufrufer; Pflicht, kein Standardwert)."""
    return evidence_hash({
        "kind": CONTRACT_ARCHIVE_KIND,
        "terms": contract_terms(data, mandate_type),
        "rendered": {name: getattr(data, name) for name in _CONTRACT_RENDERED_FIELDS},
        "parties": contract_parties(ctx),
        "rounding_policy": ROUNDING_POLICY_VERSION,
        # pk69i (A1182f P3-14): der gerenderte Fuss-Disclaimer ist Vertragstext.
        "footer_disclaimer": str(footer_disclaimer),
    }, scheme=SCHEME_V1)


def stored_parties_hash(doc: Any) -> Optional[str]:
    value = _json(getattr(doc, "content_json", None)).get("contract_parties_hash")
    return str(value) if value else None


def migrate_legacy_terms_hash(db: Session, doc: Any, *, data: Any, terms_hash: str, current_user: User) -> bool:
    """pk69h (A1182e P3-3): einmalige Bestandsmigration einer Vertragsfassung vor
    dem Vertragsinhalts-Hash. Ihr gespeicherter Archiv-Hash (Schema vor pk69g,
    ``content_hash_for`` ueber VertragData mit ihrer Formular-Kennung) wird aus
    den heutigen Quelldaten nachgerechnet. Stimmt er, ist der Inhalt belegt
    unveraendert: ``contract_terms_hash`` wird gespeichert (Audit-Eintrag
    ``UPDATE`` auf ``contract_terms_hash``) und True. Sonst False -- der Inhalt ist nicht pruefbar (nie
    faelschlich «Inhalt geaendert»)."""
    if stored_terms_hash(doc) is not None:
        return True
    legacy = content_hash_for(dataclasses.replace(data, source_document_id=archive_source_id(doc)))
    if not getattr(doc, "content_hash", None) or legacy != doc.content_hash:
        return False
    content = _json(getattr(doc, "content_json", None))
    content.update({"contract_terms_hash": terms_hash, "contract_terms_hash_migrated": True})
    doc.content_json = json.dumps(content, sort_keys=True, ensure_ascii=False)
    audit_log(db, user_id=current_user.id, user_name=current_user.full_name, table_name="contract_documents",
              record_id=str(doc.id), action="UPDATE", field_name="contract_terms_hash", new_value=terms_hash,
              mandate_id=str(doc.mandate_id))
    db.commit()
    return True


def current_contract_archive(db: Session, mandate_id: str) -> Optional[ContractDocument]:
    """Aktuelle Vertragsfassung (Kopf der Kette, ``chain_head``) oder None."""
    return chain_head(db, mandate_id, CONTRACT_DOCUMENT_TYPE)


def signature_state(db: Session, mandate_id: str, doc: Any) -> dict:
    """Unterschriftsspuren einer Archivfassung. ``signed`` ist True bei JEDER
    Spur (Berater oder Kunde, E-Signing oder Vor Ort); ``client_signed_at`` nur
    mit dem vollen Kundennachweis (``core.client_signature_proof``)."""
    def rows(sql: str, params: dict):
        return db.execute(text(sql), params).mappings().all()

    types = frozenset({str(getattr(doc, "document_type", "") or "")})
    proof = client_signed_document(rows, str(mandate_id), str(doc.id), types=types,
                                   **evidence_mandate_type_binding(db, mandate_id, types))
    onsite = db.execute(text(
        "SELECT COUNT(*) FROM onsite_signature_evidence WHERE document_id = :d"), {"d": str(doc.id)}).scalar()
    # pk69h: Spuren aus der gespeicherten Zeile (nie aus einem veralteten ORM-Objekt
    # derselben Session -- eine inzwischen gesetzte Unterschrift zaehlt immer).
    row = db.execute(text(
        "SELECT signed_by_advisor, signed_by_client, signature_advisor_signed_at, signature_client_signed_at,"
        " signed_at, status FROM contract_documents WHERE id = :d"), {"d": str(doc.id)}).mappings().first()
    row = row if row is not None else {
        k: getattr(doc, k, None) for k in ("signed_by_advisor", "signed_by_client", "signature_advisor_signed_at",
                                           "signature_client_signed_at", "signed_at", "status")}
    traces = bool(
        int(row["signed_by_advisor"] or 0) or int(row["signed_by_client"] or 0)
        or row["signature_advisor_signed_at"] or row["signature_client_signed_at"] or row["signed_at"]
        or str(row["status"] or "") not in _UNSIGNED_STATUSES
        or int(onsite or 0)
    )
    return {
        "signed": bool(traces or proof),
        "advisor_signed": bool(int(row["signed_by_advisor"] or 0)),
        "client_signed_at": (proof or {}).get("client_signed_at"),
    }


_MARK_RE = re.compile(rb"/Keywords \(" + re.escape(ARCHIVE_MARK_PREFIX.encode("ascii")) + rb"([0-9a-f]{64})\)")


def embedded_archive_mark(pdf_bytes: bytes) -> Optional[str]:
    """Inhaltskennung, die das PDF beim Rendern traegt (oder None)."""
    found = _MARK_RE.findall(pdf_bytes or b"")
    return found[0].decode("ascii") if len(found) == 1 else None


def _anchored_checksum(db: Session, doc_id: str) -> Optional[str]:
    """Pruefwert aus dem ERSTEN Audit-Eintrag der Archivierung (unveraenderliches,
    verkettetes Protokoll); None = Altbestand ohne Anker."""
    return db.execute(text(
        "SELECT new_value FROM audit_log WHERE table_name = 'contract_documents' AND record_id = :d"
        " AND action = 'CREATE' AND field_name = 'checksum_sha256' ORDER BY created_at, id LIMIT 1"),
        {"d": str(doc_id)}).scalar()


def verified_archive_bytes(db: Session, doc: Any, *, expected_mark: Optional[str] = None) -> bytes:
    """Archivbytes, beim Lesen geprueft (sonst ``ContractChainError``, fail-closed,
    nie frisch gerendert):

    * sha256 der Bytes = ``checksum_sha256``;
    * P3-1: ``checksum_sha256`` = Pruefwert im Audit-Eintrag der Archivierung
      (Bytes und Pruefwert gemeinsam ersetzt fallen auf);
    * P3-1: ``expected_mark`` (Inhalts-Hash, aus den QUELLDATEN neu gerechnet)
      = Inhaltskennung in den Bytes. Eine Fassung, die mit Kennung archiviert
      wurde (``content_json.archive_mark``), muss sie tragen."""
    checksum = archived_bytes_sha256(getattr(doc, "pdf_base64", None))
    anchored = _anchored_checksum(db, getattr(doc, "id", ""))
    raw = base64.b64decode(doc.pdf_base64) if checksum else b""
    mark = embedded_archive_mark(raw) if raw else None
    recorded_mark = _json(getattr(doc, "content_json", None)).get("archive_mark")
    broken = (
        not checksum or checksum != getattr(doc, "checksum_sha256", None)
        or (anchored is not None and anchored != checksum)
        or (recorded_mark and mark != recorded_mark)
        or (expected_mark is not None and mark is not None and mark != expected_mark)
    )
    if broken:
        raise ContractChainError(DOCUMENT_ARCHIVE_DAMAGED_TEXT, document_id=str(getattr(doc, "id", "")))
    return raw
