"""contract_documents: eindeutiger Kettenkopf (chain_slot) und unterschriebene Bytes.

pk69h (A1182e P2-1): zwei gleichzeitige Abrufe legten zwei Koepfe derselben
Fassungskette an (erst lesen, dann einfuegen); der Vertrag war danach dauerhaft
gesperrt. ``chain_slot`` (Kennung des Vorgaengers bzw. 'root') mit dem Teilindex
``ux_contract_documents_chain_slot`` UNIQUE(mandate_id, document_type, chain_slot)
WHERE chain_slot IS NOT NULL AND deleted_at IS NULL macht den Kopf DB-seitig
eindeutig; ``services.document_archive.archive_generated_pdf`` liest nach einem
IntegrityError neu und verwendet den bestehenden Kopf.

Bestand: nur eindeutige Plaetze werden nachgetragen. Altbestand mit mehreren
Koepfen bleibt ohne Platz (NULL) und gesperrt (fail-closed), bis das
Admin-Werkzeug ``resolve_ambiguous_chain`` ihn mit Audit-Eintrag aufloest --
die Migration scheitert daran nie und waehlt nie still einen Gewinner.

Legt AUCH die Spalte ``signature_client_document_sha256`` aus #1197/633a0c90
(A1197c P3-4) an, genau einmal (CTO-Entscheid): Nachtrag = checksum_sha256 nur
fuer bereits vom Kunden unterzeichnete Dokumente.

SQL aus ``core.document_chain_slot`` (dieselbe Quelle wie der SQLite-
Laufzeitnachtrag in database.ensure_runtime_columns). Upgrade idempotent
(Spalten/Index nur, wenn sie fehlen), Downgrade entfernt Index und Spalten.

Linearisierung: haengt an den Kopf dieses Branches ``d3b9f6a1c8e7``.

Revision ID: e7c4a9b2d6f1
Revises: d3b9f6a1c8e7
Create Date: 2027-01-01
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import context, op

from core.document_chain_slot import (
    BACKFILL_CHAIN_SLOT_SQL,
    BACKFILL_CLIENT_DOCUMENT_SHA256_SQL,
    CHAIN_SLOT_INDEX,
    CHAIN_SLOT_INDEX_WHERE,
)
from services.tenant_context import BYPASS_GUC


revision: str = "e7c4a9b2d6f1"
down_revision: Union[str, Sequence[str], None] = "d3b9f6a1c8e7"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_TABLE = "contract_documents"
_COLUMNS = ("chain_slot", "signature_client_document_sha256")


def _columns() -> set[str]:
    return {c["name"] for c in sa.inspect(op.get_bind()).get_columns(_TABLE)}


def _indexes() -> set[str]:
    return {i["name"] for i in sa.inspect(op.get_bind()).get_indexes(_TABLE)}


def upgrade() -> None:
    offline = context.is_offline_mode()
    existing = set() if offline else _columns()
    added = [name for name in _COLUMNS if name not in existing]
    for name in added:
        op.add_column(_TABLE, sa.Column(name, sa.String(), nullable=True))
    bind = op.get_bind()
    if not offline and bind.dialect.name == "postgresql":
        bind.execute(sa.text(f"SELECT set_config('{BYPASS_GUC}', 'on', true)"))
    # Nachtraege idempotent (nur leere Felder bzw. eindeutige Plaetze): auch bei
    # schon vorhandener Spalte (z. B. Laufzeitnachtrag) laufen sie unschaedlich.
    op.execute(sa.text(BACKFILL_CLIENT_DOCUMENT_SHA256_SQL))
    op.execute(sa.text(BACKFILL_CHAIN_SLOT_SQL))
    if offline or CHAIN_SLOT_INDEX not in _indexes():
        op.create_index(
            CHAIN_SLOT_INDEX, _TABLE, ["mandate_id", "document_type", "chain_slot"], unique=True,
            sqlite_where=sa.text(CHAIN_SLOT_INDEX_WHERE), postgresql_where=sa.text(CHAIN_SLOT_INDEX_WHERE),
        )


def downgrade() -> None:
    if context.is_offline_mode() or CHAIN_SLOT_INDEX in _indexes():
        op.drop_index(CHAIN_SLOT_INDEX, table_name=_TABLE)
    existing = set() if context.is_offline_mode() else _columns()
    for name in reversed(_COLUMNS):
        if context.is_offline_mode() or name in existing:
            op.drop_column(_TABLE, name)
