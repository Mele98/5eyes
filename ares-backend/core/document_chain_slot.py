"""pk69h (A1182e P2-1/P3-1): Kettenplatz und Inhaltskennung archivierter Fassungen.

EINE Quelle fuer den Laufzeitpfad (``services.document_archive``), den
SQLite-Laufzeitnachtrag (``database.ensure_runtime_columns``) und die Alembic-
Migration ``e7c4a9b2d6f1`` (reine Daten, nur Standardbibliothek).

``chain_slot`` = Kennung des Vorgaengers bzw. ``CHAIN_ROOT_SLOT`` fuer die erste
Fassung; der Teilindex ``ux_contract_documents_chain_slot`` erlaubt je
(Mandat, Dokumenttyp) genau einen nicht geloeschten Nachfolger je Platz.

Bestandsnachtrag: nur Fassungen, deren Platz eindeutig ist, bekommen ihn.
Altbestand mit mehreren Koepfen bleibt ohne Platz (NULL) und gesperrt (die
Nachweisregel zaehlt ihn nicht), bis ``resolve_ambiguous_chain`` ihn aufloest.
Nie eine stille Gewinnerwahl.
"""

from __future__ import annotations

CHAIN_ROOT_SLOT = "root"
CHAIN_SLOT_INDEX = "ux_contract_documents_chain_slot"
CHAIN_SLOT_INDEX_COLUMNS = "mandate_id, document_type, chain_slot"
CHAIN_SLOT_INDEX_WHERE = "chain_slot IS NOT NULL AND deleted_at IS NULL"

BACKFILL_CHAIN_SLOT_SQL = (
    "UPDATE contract_documents SET chain_slot = COALESCE(supersedes_id, 'root')"
    " WHERE chain_slot IS NULL AND deleted_at IS NULL AND pdf_base64 IS NOT NULL"
    " AND (SELECT COUNT(*) FROM contract_documents o WHERE o.mandate_id = contract_documents.mandate_id"
    " AND o.document_type = contract_documents.document_type AND o.deleted_at IS NULL"
    " AND o.pdf_base64 IS NOT NULL"
    " AND COALESCE(o.supersedes_id, 'root') = COALESCE(contract_documents.supersedes_id, 'root')) = 1"
)

# A1197c P3-4 (#1197/633a0c90): Pruefwert der vom Kunden unterschriebenen Bytes;
# einmaliger Nachtrag fuer bereits vom Kunden unterzeichnete Dokumente.
BACKFILL_CLIENT_DOCUMENT_SHA256_SQL = (
    "UPDATE contract_documents SET signature_client_document_sha256 = checksum_sha256"
    " WHERE signed_by_client = 1 AND signature_client_signed_at IS NOT NULL"
    " AND checksum_sha256 IS NOT NULL AND signature_client_document_sha256 IS NULL"
)

# pk69h (A1182e P3-1): Inhaltskennung im PDF-Info-Feld /Keywords.
ARCHIVE_MARK_PREFIX = "ares-content:"


def archive_mark_keywords(mark):
    """Keywords-Argument fuer den PDF-Aufbau: ``[]`` (Vorgabe, Bytes unveraendert)
    ohne Kennung, sonst ``"ares-content:<sha256>"``."""
    return f"{ARCHIVE_MARK_PREFIX}{mark}" if mark else []
