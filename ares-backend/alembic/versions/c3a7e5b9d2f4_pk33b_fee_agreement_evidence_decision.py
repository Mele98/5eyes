"""PK-33b (Pruefer A1197, 31.12.): Kundennachweis und Entscheid der Gebuehrenvereinbarung.

* F1: ``evidence_document_id`` -- vom Kunden unterzeichnetes Archivdokument
  (``contract_documents``) als Kundennachweis; Teil des Inhalts-Pruefwerts und
  unveraenderlich wie die uebrigen Inhaltsspalten.
* F3: ``decision_sha256`` -- Pruefwert des Entscheids (Stand, Entscheider,
  Zeitpunkt, Begruendung), beim Lesen neu gerechnet. In der DB erzwungen
  (PK-33c, A1197b P3-2: dieselbe Person ohne Unterscheidung der Gross- und
  Kleinschreibung, ``lower(trim(...))``, wie ``core.fee_agreement.same_person_id``):
  - kein INSERT als entschieden (nur ``pending_approval`` ohne Entscheid);
  - Entscheid-Regel ``models.mandates.MANDATE_FEE_AGREEMENT_DECISION_CHECK``
    (entschieden nur mit Entscheider, Zeitpunkt und Pruefwert; freigegeben nie
    durch die erfassende Person). PostgreSQL: CHECK-Constraint; SQLite
    (``ALTER TABLE ADD CONSTRAINT`` gibt es nicht): Trigger BEFORE INSERT /
    BEFORE UPDATE mit derselben Bedingung.
  - Der Unveraenderlichkeits-Trigger deckt jetzt auch ``evidence_document_id``.
* PK-33d (A1197c P3-4): ``contract_documents.signature_client_document_sha256``
  -- Pruefwert der beim Unterschreiben des Kunden archivierten Bytes (der
  Nachweis ``core.client_signature_proof`` verlangt ihn = ``checksum_sha256``);
  bereits vom Kunden unterzeichnete Dokumente einmal aus dem Bestand
  nachgetragen (wie ``database.ensure_runtime_columns``).

Integration: haengt an ``b4e7d2a9c6f1`` (PK-33). Auf der Integration gilt fuer
b4e7d2a9c6f1 ``down_revision = f2a6c9e4b8d1``; diese Revision bleibt dahinter,
es gibt genau einen Kopf.

Revision ID: c3a7e5b9d2f4
Revises: b4e7d2a9c6f1
Create Date: 2026-12-31
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import context, op


revision: str = "c3a7e5b9d2f4"
down_revision: Union[str, Sequence[str], None] = "b4e7d2a9c6f1"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE = "mandate_fee_agreements"
IMMUTABLE_ERROR = f"{TABLE} is immutable"
DECISION_ERROR = f"{TABLE} decision invalid"
# Eingefroren (= models.mandates.MANDATE_FEE_AGREEMENT_IMMUTABLE_COLUMNS, Test).
IMMUTABLE_COLUMNS = (
    "id", "content_sha256", "tenant_id", "mandate_id", "client_id", "version", "supersedes_id",
    "valid_from", "valid_until", "fee_model_json", "vat_treatment", "billing_frequency",
    "evidence_kind", "evidence_date", "evidence_reference", "evidence_document_sha256",
    "created_by", "created_at", "evidence_document_id",
)
# Eingefroren (= models.mandates.MANDATE_FEE_AGREEMENT_DECISION_CHECK, Test).
DECISION_CHECK = (
    "(status = 'pending_approval' AND decided_by IS NULL AND decided_at IS NULL AND decision_reason IS NULL "
    "AND decision_sha256 IS NULL) OR (status <> 'pending_approval' AND decided_by IS NOT NULL "
    "AND decided_at IS NOT NULL AND decision_sha256 IS NOT NULL "
    "AND (status <> 'approved' OR lower(trim(decided_by)) <> lower(trim(created_by))))"
)
_INSERT_DECIDED = (
    "NEW.status <> 'pending_approval' OR NEW.decided_by IS NOT NULL OR NEW.decided_at IS NOT NULL "
    "OR NEW.decision_reason IS NOT NULL OR NEW.decision_sha256 IS NOT NULL"
)


def _dialect() -> str:
    if context.is_offline_mode():
        return context.get_context().dialect.name
    return op.get_bind().dialect.name


DOCS = "contract_documents"
SIGNED_BYTES = "signature_client_document_sha256"


def _has_contract_documents() -> bool:
    """Offline (SQL-Ausgabe) immer; online nur, wenn die Tabelle besteht (reine
    Migrationsproben legen nur die Vereinbarungstabelle an)."""
    if context.is_offline_mode():
        return True
    return DOCS in sa.inspect(op.get_bind()).get_table_names()


def _new(expr: str) -> str:
    """Bedingung der Tabelle auf die Spalten von NEW (Trigger)."""
    out = expr
    for column in ("status", "decided_by", "decided_at", "decision_reason", "decision_sha256", "created_by"):
        out = out.replace(column, f"NEW.{column}")
    return out


def upgrade() -> None:
    # Fail-closed: ein vor PK-33b entschiedener Datensatz hat keinen Entscheid-
    # Pruefwert (PK-33 war nie freigegeben, nur Entwicklungsstaende). Er wuerde
    # die neue Regel verletzen -- abbrechen statt still nachtragen.
    if not context.is_offline_mode():
        decided = op.get_bind().execute(
            sa.text(f"SELECT count(*) FROM {TABLE} WHERE status <> 'pending_approval'")).scalar()
        if decided:
            raise RuntimeError(
                f"PK-33b Upgrade abgelehnt (fail-closed): {decided} entschiedene Gebührenvereinbarung(en) ohne "
                "Entscheid-Prüfwert. Neu erfassen und freigeben lassen statt nachtragen."
            )
    op.add_column(TABLE, sa.Column("evidence_document_id", sa.String(), nullable=True))
    op.add_column(TABLE, sa.Column("decision_sha256", sa.String(64), nullable=True))
    if _has_contract_documents():
        op.add_column(DOCS, sa.Column(SIGNED_BYTES, sa.String(), nullable=True))
        op.execute(
            f"UPDATE {DOCS} SET {SIGNED_BYTES} = checksum_sha256 WHERE signed_by_client = 1 "
            "AND signature_client_signed_at IS NOT NULL AND checksum_sha256 IS NOT NULL"
        )
    dialect = _dialect()
    if dialect == "sqlite":
        changed = " OR ".join(f"NEW.{c} IS NOT OLD.{c}" for c in IMMUTABLE_COLUMNS)
        op.execute(f"DROP TRIGGER IF EXISTS trg_{TABLE}_immutable")
        op.execute(
            f"CREATE TRIGGER IF NOT EXISTS trg_{TABLE}_immutable BEFORE UPDATE ON {TABLE} FOR EACH ROW "
            f"WHEN OLD.status <> 'pending_approval' OR {changed} "
            f"BEGIN SELECT RAISE(ABORT, '{IMMUTABLE_ERROR}'); END"
        )
        op.execute(
            f"CREATE TRIGGER IF NOT EXISTS trg_{TABLE}_insert_pending BEFORE INSERT ON {TABLE} FOR EACH ROW "
            f"WHEN {_INSERT_DECIDED} BEGIN SELECT RAISE(ABORT, '{IMMUTABLE_ERROR}'); END"
        )
        op.execute(
            f"CREATE TRIGGER IF NOT EXISTS trg_{TABLE}_decision_check BEFORE UPDATE ON {TABLE} FOR EACH ROW "
            f"WHEN NOT ({_new(DECISION_CHECK)}) BEGIN SELECT RAISE(ABORT, '{DECISION_ERROR}'); END"
        )
    elif dialect == "postgresql":
        changed = " OR ".join(f"NEW.{c} IS DISTINCT FROM OLD.{c}" for c in IMMUTABLE_COLUMNS)
        op.execute(
            f"CREATE OR REPLACE FUNCTION {TABLE}_immutable() RETURNS trigger AS $$\n"
            "BEGIN\n"
            "    IF TG_OP = 'DELETE' OR OLD.status <> 'pending_approval' OR " + changed + " THEN\n"
            f"        RAISE EXCEPTION '{IMMUTABLE_ERROR}';\n"
            "    END IF;\n"
            "    RETURN NEW;\n"
            "END;\n"
            "$$ LANGUAGE plpgsql"
        )
        op.execute(
            f"CREATE OR REPLACE FUNCTION {TABLE}_insert_pending() RETURNS trigger AS $$\n"
            "BEGIN\n"
            f"    IF {_INSERT_DECIDED} THEN\n"
            f"        RAISE EXCEPTION '{IMMUTABLE_ERROR}';\n"
            "    END IF;\n"
            "    RETURN NEW;\n"
            "END;\n"
            "$$ LANGUAGE plpgsql"
        )
        op.execute(
            f"CREATE TRIGGER trg_{TABLE}_insert_pending BEFORE INSERT ON {TABLE} "
            f"FOR EACH ROW EXECUTE FUNCTION {TABLE}_insert_pending()"
        )
        op.execute(f"ALTER TABLE {TABLE} ADD CONSTRAINT ck_{TABLE}_decision CHECK ({DECISION_CHECK})")
        op.execute(
            f"ALTER TABLE {TABLE} ADD CONSTRAINT fk_{TABLE}_evidence_document "
            "FOREIGN KEY (evidence_document_id) REFERENCES contract_documents (id)"
        )


def downgrade() -> None:
    # Fail-closed wie b4e7d2a9c6f1: erfasste Vereinbarungen sind Nachweise.
    if not context.is_offline_mode():
        count = op.get_bind().execute(sa.text(f"SELECT count(*) FROM {TABLE}")).scalar()
        if count:
            raise RuntimeError(
                f"PK-33b Downgrade abgelehnt (fail-closed): {count} Gebührenvereinbarung(en) erfasst. "
                "Datenbank aus Sicherung wiederherstellen statt zurueckzumigrieren."
            )
    dialect = _dialect()
    if _has_contract_documents():
        op.drop_column(DOCS, SIGNED_BYTES)
    previous = tuple(c for c in IMMUTABLE_COLUMNS if c != "evidence_document_id")
    if dialect == "sqlite":
        op.execute(f"DROP TRIGGER IF EXISTS trg_{TABLE}_decision_check")
        op.execute(f"DROP TRIGGER IF EXISTS trg_{TABLE}_insert_pending")
        op.execute(f"DROP TRIGGER IF EXISTS trg_{TABLE}_immutable")
        op.execute(f"DROP TRIGGER IF EXISTS trg_{TABLE}_no_delete")
        # PK-33c (A1197b P3-2): auf einer per create_all angelegten DB steht der
        # Modell-CHECK ck_<tabelle>_decision (mit decision_sha256) in der Tabelle;
        # SQLite kann eine darin genannte Spalte nicht loeschen -> Tabelle neu
        # bauen ohne diesen CHECK (die uebrigen CHECKs bleiben), danach die
        # Trigger des Vorgaengerstands (b4e7d2a9c6f1) wieder anlegen.
        checks = {c.get("name") for c in sa.inspect(op.get_bind()).get_check_constraints(TABLE)}
        # PK-33d (A1197c P3-6): der Neubau der Tabelle verwirft ALLE Trigger --
        # weitere Trigger der Tabelle (der Mandanten-Guard
        # trg_<tabelle>_tenant_guard) werden mit ihrem gespeicherten SQL danach
        # wieder angelegt, nie still verloren.
        kept = op.get_bind().execute(sa.text(
            "SELECT name, sql FROM sqlite_master WHERE type = 'trigger' AND tbl_name = :t AND sql IS NOT NULL "
            "ORDER BY name"), {"t": TABLE}).all() if not context.is_offline_mode() else []
        if f"ck_{TABLE}_decision" in checks:
            with op.batch_alter_table(TABLE, recreate="always") as batch:
                batch.drop_constraint(f"ck_{TABLE}_decision", type_="check")
                batch.drop_column("decision_sha256")
                batch.drop_column("evidence_document_id")
        else:  # Alembic-Weg: die Spalten stehen in keinem CHECK
            op.drop_column(TABLE, "decision_sha256")
            op.drop_column(TABLE, "evidence_document_id")
        changed = " OR ".join(f"NEW.{c} IS NOT OLD.{c}" for c in previous)
        op.execute(
            f"CREATE TRIGGER IF NOT EXISTS trg_{TABLE}_immutable BEFORE UPDATE ON {TABLE} FOR EACH ROW "
            f"WHEN OLD.status <> 'pending_approval' OR {changed} "
            f"BEGIN SELECT RAISE(ABORT, '{IMMUTABLE_ERROR}'); END"
        )
        op.execute(
            f"CREATE TRIGGER IF NOT EXISTS trg_{TABLE}_no_delete BEFORE DELETE ON {TABLE} FOR EACH ROW "
            f"BEGIN SELECT RAISE(ABORT, '{IMMUTABLE_ERROR}'); END"
        )
        present = {row[0] for row in op.get_bind().execute(sa.text(
            "SELECT name FROM sqlite_master WHERE type = 'trigger' AND tbl_name = :t"), {"t": TABLE}).all()} \
            if not context.is_offline_mode() else set()
        for name, sql in kept:
            if name not in present:
                op.execute(sql)
        return
    elif dialect == "postgresql":
        op.execute(f"ALTER TABLE {TABLE} DROP CONSTRAINT IF EXISTS fk_{TABLE}_evidence_document")
        op.execute(f"ALTER TABLE {TABLE} DROP CONSTRAINT IF EXISTS ck_{TABLE}_decision")
        op.execute(f"DROP TRIGGER IF EXISTS trg_{TABLE}_insert_pending ON {TABLE}")
        op.execute(f"DROP FUNCTION IF EXISTS {TABLE}_insert_pending()")
        changed = " OR ".join(f"NEW.{c} IS DISTINCT FROM OLD.{c}" for c in previous)
        op.execute(
            f"CREATE OR REPLACE FUNCTION {TABLE}_immutable() RETURNS trigger AS $$\n"
            "BEGIN\n"
            "    IF TG_OP = 'DELETE' OR OLD.status <> 'pending_approval' OR " + changed + " THEN\n"
            f"        RAISE EXCEPTION '{IMMUTABLE_ERROR}';\n"
            "    END IF;\n"
            "    RETURN NEW;\n"
            "END;\n"
            "$$ LANGUAGE plpgsql"
        )
    op.drop_column(TABLE, "decision_sha256")
    op.drop_column(TABLE, "evidence_document_id")
