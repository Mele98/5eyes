"""Kundenunterschrift auf einem archivierten Dokument -- Session-Huelle der EINEN
Nachweisregel (Lehre A1182b; PK-33b A1197 F1, PK-33c A1197b P2-1/P2-2/P2-5).

Regel, SQL und Pruefung stehen im reinen Blatt ``core.client_signature_proof``
(gemeinsam mit pk69e #1182, das die Funktionen dort direkt mit einem
``rows``-Leser aufruft). Diese Huelle bindet sie an eine SQLAlchemy-Session:

* ``client_signed_at(db, mandate_id, types, doc_filter=..., **params)`` --
  frueheste belegte Kundenunterschrift;
* ``client_signed_document`` / ``client_signed_documents`` -- ein bestimmtes
  bzw. alle aktuellen, vom Kunden unterzeichneten Dokumente des Mandats (Binden
  und Auswahl in der Maske der Gebuehrenvereinbarung). Die Archiv-Bytes werden
  bei jedem Aufruf neu geprueft; ``client_signed_day`` ist der Zuercher
  Kalendertag der Unterschrift.

Nachweisfunktionen werden in Tests nie weggepatcht: Tests schreiben echte
Zeilen in ``contract_documents`` bzw. ``onsite_signature_evidence``.
"""
from __future__ import annotations

from typing import Any, Callable, Optional

from sqlalchemy import text as _sql_text
from sqlalchemy.orm import Session

from core import client_signature_proof as _proof
from core.fee_agreement import FEE_EVIDENCE_DOCUMENT_TYPES

__all__ = ["FEE_EVIDENCE_DOCUMENT_TYPES", "client_signed_at", "client_signed_document", "client_signed_documents",
           "session_rows"]


def session_rows(db: Session) -> Callable[[str, dict], list]:
    """``rows(sql, params) -> [Mapping]`` einer Session (Leser im Blatt)."""
    return lambda sql, params: db.execute(_sql_text(sql), params).mappings().all()


def client_signed_at(db: Session, mandate_id: str, types: Any, *, doc_filter: str = "",
                     **params: Any) -> Optional[str]:
    """Frueheste belegte Kundenunterschrift (``core.client_signature_proof``)."""
    return _proof.client_signed_at(session_rows(db), mandate_id, types, doc_filter=doc_filter, **params)


def client_signed_document(db: Session, mandate_id: Any, document_id: Any, *,
                           types: Any = FEE_EVIDENCE_DOCUMENT_TYPES) -> Optional[dict[str, Any]]:
    """Ein aktuelles, vom Kunden unterzeichnetes Dokument dieses Mandats, sonst None."""
    return _proof.client_signed_document(session_rows(db), mandate_id, document_id, types=types)


def client_signed_documents(db: Session, mandate_id: Any, *,
                            types: Any = FEE_EVIDENCE_DOCUMENT_TYPES) -> list[dict[str, Any]]:
    """Alle aktuellen, vom Kunden unterzeichneten Dokumente dieses Mandats, juengste zuerst."""
    return _proof.client_signed_documents(session_rows(db), mandate_id, types=types)
