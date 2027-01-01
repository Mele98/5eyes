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
from datetime import datetime, timezone
from typing import Any, Optional

from sqlalchemy import text
from sqlalchemy.orm import Session

from database import new_uuid
from models.review import ContractDocument
from models.users import User
from core.sustainability_preference import document_binding
from services.audit import log as audit_log
from core.presentation_rounding import ROUNDING_POLICY_VERSION
from core.client_signature_proof import archived_bytes_sha256, client_signed_document
from core.evidence import SCHEME_V1, evidence_hash
from core.customer_terms import contract_mandate_type_key, stored_contract_mandate_type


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


_LATEST = object()  # Vorgabe: juengste Zeile desselben Typs (bisheriges Verhalten)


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
    chain_head=_LATEST,
) -> ContractDocument:
    # ROL-b (CTO-Entscheid H-187): "Lesend" gibt nie ein Dokument ab -- ein
    # Abruf ist eine Ansicht (routers/pdf_reports.py, watermark "ansicht").
    # Letzte Sperre gegen einen kuenftigen Pfad ohne diese Markierung.
    if getattr(current_user, "role", None) == "readonly":
        raise PermissionError("Rolle 'Lesend' archiviert keine Dokumente (nur Ansicht).")
    # pk69g (A1182d P1-1): der Vertrag bestimmt den Kopf seiner Kette selbst
    # (juengste nicht ersetzte Archivfassung, nie ein Formularvertrag).
    latest = chain_head if chain_head is not _LATEST else (
        db.query(ContractDocument)
        .filter(
            ContractDocument.mandate_id == mandate_id,
            ContractDocument.document_type == document_type,
            ContractDocument.deleted_at.is_(None),
        )
        .order_by(ContractDocument.version.desc())
        .first()
    )
    preference_binding = current_preference_binding(db, mandate_id)
    # E2b / N-888-09: zusaetzlich an die Soll-Allokation gebunden (Aufrufer).
    binding = binding or {}
    bound_ta = binding.get("target_allocation_id")
    bound_prefs = binding.get("preferences_sha256")
    # Inhaltsgleiche Dokumente werden nur wiederverwendet, wenn sie an dieselbe
    # Nachhaltigkeitspraeferenz (E2a) und Allokation (E2b) gebunden sind.
    if (
        latest is not None and latest.content_hash == content_hash
        and getattr(latest, "bound_preference_decision_hash", None) == preference_binding
        and getattr(latest, "bound_target_allocation_id", None) == bound_ta
        and getattr(latest, "bound_preferences_sha256", None) == bound_prefs
    ):
        return latest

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
        created_by=current_user.id,
        created_at=now,
        updated_at=now,
    )
    db.add(doc)
    audit_log(
        db,
        user_id=current_user.id,
        user_name=current_user.full_name,
        table_name="contract_documents",
        record_id=doc.id,
        action="CREATE",
        mandate_id=mandate_id,
        ip_address=ip_address,
    )
    db.commit()
    db.refresh(doc)
    return doc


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


class ContractChainError(Exception):
    """Kette der Vertragsfassungen nicht eindeutig oder Archivbytes verletzt."""

    def __init__(self, message: str, **extra: Any) -> None:
        super().__init__(message)
        self.extra = extra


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


def current_contract_archive(db: Session, mandate_id: str) -> Optional[ContractDocument]:
    """Aktuelle Vertragsfassung (Kopf der Kette) oder None; mehrere Koepfe ->
    ``ContractChainError`` (nie still die juengste)."""
    archived = (
        db.query(ContractDocument)
        .filter(
            ContractDocument.mandate_id == mandate_id,
            ContractDocument.document_type == CONTRACT_DOCUMENT_TYPE,
            ContractDocument.deleted_at.is_(None),
            ContractDocument.pdf_base64.isnot(None),
        )
        .all()
    )
    if not archived:
        return None
    superseded = {
        str(row[0]) for row in db.execute(text(
            "SELECT supersedes_id FROM contract_documents WHERE mandate_id = :m AND deleted_at IS NULL"
            " AND supersedes_id IS NOT NULL"), {"m": str(mandate_id)}).fetchall()
    }
    heads = [doc for doc in archived if str(doc.id) not in superseded]
    if len(heads) != 1:
        raise ContractChainError(
            "Die Fassungen des Vertrags sind nicht eindeutig verkettet; das Vertrags-PDF wird nicht erstellt.",
            heads=sorted(str(doc.id) for doc in heads),
        )
    return heads[0]


def signature_state(db: Session, mandate_id: str, doc: Any) -> dict:
    """Unterschriftsspuren einer Archivfassung. ``signed`` ist True bei JEDER
    Spur (Berater oder Kunde, E-Signing oder Vor Ort); ``client_signed_at`` nur
    mit dem vollen Kundennachweis (``core.client_signature_proof``)."""
    def rows(sql: str, params: dict):
        return db.execute(text(sql), params).mappings().all()

    proof = client_signed_document(rows, str(mandate_id), str(doc.id), types=frozenset({CONTRACT_DOCUMENT_TYPE}))
    onsite = db.execute(text(
        "SELECT COUNT(*) FROM onsite_signature_evidence WHERE document_id = :d"), {"d": str(doc.id)}).scalar()
    traces = bool(
        int(getattr(doc, "signed_by_advisor", 0) or 0) or int(getattr(doc, "signed_by_client", 0) or 0)
        or getattr(doc, "signature_advisor_signed_at", None) or getattr(doc, "signature_client_signed_at", None)
        or getattr(doc, "signed_at", None)
        or str(getattr(doc, "status", "") or "") not in _UNSIGNED_STATUSES
        or int(onsite or 0)
    )
    return {
        "signed": bool(traces or proof),
        "advisor_signed": bool(int(getattr(doc, "signed_by_advisor", 0) or 0)),
        "client_signed_at": (proof or {}).get("client_signed_at"),
    }


def verified_archive_bytes(doc: Any) -> bytes:
    """Archivbytes mit beim Lesen nachgerechnetem Pruefwert; sonst
    ``ContractChainError`` (fail-closed, nie frisch gerendert)."""
    checksum = archived_bytes_sha256(getattr(doc, "pdf_base64", None))
    if not checksum or checksum != getattr(doc, "checksum_sha256", None):
        raise ContractChainError(
            "Die archivierte Vertragsfassung ist beschädigt (Prüfwert stimmt nicht); sie wird nicht ausgeliefert.",
            document_id=str(getattr(doc, "id", "")),
        )
    return base64.b64decode(doc.pdf_base64)
