"""Kundenunterschrift auf einem archivierten Dokument -- Session-Huelle der EINEN
Nachweisregel (Lehre A1182b, PK-33b / A1197 F1).

Regel, SQL und Pruefung stehen im reinen Blatt ``core.fee_agreement``
(``CLIENT_SIGNED_AT_SQL`` wortgleich pk69e auf #1182,
``services.recommendation_release_gate._CLIENT_SIGNED_AT_SQL``). Diese Huelle
bindet sie an eine SQLAlchemy-Session:

* ``client_signed_at(db, mandate_id, types, doc_filter=..., **params)`` -- gleiche
  Signatur und gleiches Ergebnis wie pk69e ``_client_signed_at``; pk69e kann die
  modul-private Funktion 1:1 hierdurch ersetzen.
* ``client_signed_document`` / ``client_signed_documents`` -- ein bestimmtes
  bzw. alle vom Kunden unterzeichneten Dokumente des Mandats (Binden und
  Auswahl in der Maske der Gebuehrenvereinbarung).

Nachweisfunktionen werden in Tests nie weggepatcht: Tests schreiben echte
Zeilen in ``contract_documents`` bzw. ``onsite_signature_evidence``.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
from typing import Any, Callable, Optional

from sqlalchemy import text as _sql_text
from sqlalchemy.orm import Session

from core import fee_agreement as _fa
from core.fee_agreement import CLIENT_SIGNED_AT_SQL, FEE_EVIDENCE_DOCUMENT_TYPES  # noqa: F401

__all__ = ["CLIENT_SIGNED_AT_SQL", "FEE_EVIDENCE_DOCUMENT_TYPES", "archived_bytes_sha256", "client_signed_at",
           "client_signed_document", "client_signed_documents", "session_rows"]


def session_rows(db: Session) -> Callable[[str, dict], list]:
    """``rows(sql, params) -> [Mapping]`` einer Session (Leser im Blatt)."""
    return lambda sql, params: db.execute(_sql_text(sql), params).mappings().all()


def archived_bytes_sha256(pdf_base64: Any) -> Optional[str]:
    """SHA-256 der archivierten Bytes, vom Server gerechnet (nie eingetippt)."""
    if not isinstance(pdf_base64, str) or not pdf_base64:
        return None
    try:
        raw = base64.b64decode(pdf_base64, validate=True)
    except (binascii.Error, ValueError):
        return None
    return hashlib.sha256(raw).hexdigest() if raw else None


def client_signed_at(db: Session, mandate_id: str, types: Any, *, doc_filter: str = "",
                     **params: Any) -> Optional[str]:
    """Frueheste Kundenunterschrift (``core.fee_agreement.client_signed_at``)."""
    return _fa.client_signed_at(session_rows(db), mandate_id, types, doc_filter=doc_filter, **params)


def client_signed_document(db: Session, mandate_id: Any, document_id: Any, *,
                           types: Any = FEE_EVIDENCE_DOCUMENT_TYPES,
                           verify_bytes: bool = False) -> Optional[dict[str, Any]]:
    """Ein vom Kunden unterzeichnetes Dokument dieses Mandats, sonst None."""
    return _fa.client_signed_document(session_rows(db), mandate_id, document_id, types=types,
                                      bytes_sha256=archived_bytes_sha256 if verify_bytes else None)


def client_signed_documents(db: Session, mandate_id: Any, *,
                            types: Any = FEE_EVIDENCE_DOCUMENT_TYPES) -> list[dict[str, Any]]:
    """Alle vom Kunden unterzeichneten Dokumente dieses Mandats, juengste zuerst."""
    return _fa.client_signed_documents(session_rows(db), mandate_id, types=types)
