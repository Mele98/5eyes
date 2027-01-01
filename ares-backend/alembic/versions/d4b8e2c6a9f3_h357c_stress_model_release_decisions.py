"""h357c (Pruefer H-380, A1210-02): Freigabedatensatz der Stress-Modellreihe.

Neue Tabelle ``stress_model_release_decisions`` (installationsweit, ohne
Tenant-Spalte, globale Referenzdaten wie ``cma_policies``):

* Antrag mit Modellfassung, strukturiert fixierten Punkten (``terms_json``,
  ``terms_sha256``), Gremium, Entscheiddatum, Protokollreferenz und der
  beantragenden Benutzer-ID samt Rolle aus der DB.
* Freigabe/Ablehnung durch eine Benutzer-ID mit Rolle, Zeitpunkt,
  Schluesselkennung und ``decision_sha256`` (HMAC, Installationsschluessel).
* CHECK: freigegeben/widerrufen nie durch die beantragende Person
  (``decided_by <> created_by``); Entscheid nur vollstaendig.
* Trigger: Einfuegen nur als Antrag; Inhalt unveraenderlich; nur Antrag ->
  freigegeben/abgelehnt und freigegeben -> widerrufen; kein Loeschen.
* Teil-Unique-Index: hoechstens ein offener oder freigegebener Datensatz je
  Modellfassung.

Regeln eingefroren (= ``core.stress_model_release_schema``, Test).

Linearisierung: haengt an ``f2a6c9e4b8d1`` (Kopf von tester/2026-12-27a).
Kommt auf der Integration eine andere Revision hinter f2a6c9e4b8d1 (z. B.
PK-33 ``b4e7d2a9c6f1``/``c3a7e5b9d2f4``), wird ``down_revision`` dieser Datei
auf den jeweils letzten Kopf gesetzt (Inhalt unabhaengig, keine gemeinsamen
Tabellen) -- genau ein Kopf.

Revision ID: d4b8e2c6a9f3
Revises: f2a6c9e4b8d1
Create Date: 2027-01-01
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import context, op


revision: str = "d4b8e2c6a9f3"
down_revision: Union[str, Sequence[str], None] = "f2a6c9e4b8d1"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE = "stress_model_release_decisions"
IMMUTABLE_ERROR = f"{TABLE} is immutable"
OPEN_INDEX = f"ux_{TABLE}_open_per_model"
OPEN_INDEX_WHERE = "status IN ('pending_approval', 'released')"
CONTENT_COLUMNS = (
    "id", "package", "model_version", "model_sha256", "terms_json", "terms_sha256", "committee",
    "decided_on", "decision_reference", "created_by", "created_by_role", "created_at",
)
DECISION_COLUMNS = ("decided_by", "decided_by_role", "decided_at", "decision_key_id", "decision_sha256")
REVOCATION_COLUMNS = ("revoked_by", "revoked_at", "revocation_reason")
# Eingefroren (= core.stress_model_release_schema.DECISION_CHECK, Test).
DECISION_CHECK = (
    "status IN ('pending_approval', 'released', 'rejected', 'revoked') AND ("
    "(status = 'pending_approval' AND decided_by IS NULL AND decided_by_role IS NULL AND decided_at IS NULL "
    "AND decision_key_id IS NULL AND decision_sha256 IS NULL AND revoked_by IS NULL AND revoked_at IS NULL "
    "AND revocation_reason IS NULL) "
    "OR (status = 'rejected' AND decided_by IS NOT NULL AND decided_by_role IS NOT NULL AND decided_at IS NOT NULL "
    "AND decision_key_id IS NOT NULL AND decision_sha256 IS NOT NULL AND revoked_by IS NULL AND revoked_at IS NULL "
    "AND revocation_reason IS NULL) "
    "OR (status IN ('released', 'revoked') AND decided_by IS NOT NULL AND decided_by_role IS NOT NULL "
    "AND decided_at IS NOT NULL AND decision_key_id IS NOT NULL AND decision_sha256 IS NOT NULL "
    "AND decided_by <> created_by "
    "AND ((status = 'released' AND revoked_by IS NULL AND revoked_at IS NULL AND revocation_reason IS NULL) "
    "OR (status = 'revoked' AND revoked_by IS NOT NULL AND revoked_at IS NOT NULL AND revocation_reason IS NOT NULL))))"
)
_INSERT_NOT_PENDING = (
    "NEW.status <> 'pending_approval' OR " + " OR ".join(
        f"NEW.{c} IS NOT NULL" for c in (*DECISION_COLUMNS, *REVOCATION_COLUMNS))
)
_TRANSITION_OK = (
    "(OLD.status = 'pending_approval' AND NEW.status IN ('released', 'rejected')) "
    "OR (OLD.status = 'released' AND NEW.status = 'revoked')"
)


def _changed(columns, distinct: str) -> str:
    return " OR ".join(f"NEW.{c} {distinct} OLD.{c}" for c in columns)


def _update_forbidden(distinct: str) -> str:
    return (
        f"NOT ({_TRANSITION_OK}) OR {_changed(CONTENT_COLUMNS, distinct)} "
        f"OR (OLD.status <> 'pending_approval' AND ({_changed(DECISION_COLUMNS, distinct)}))"
    )


SQLITE_TRIGGERS = (
    f"CREATE TRIGGER IF NOT EXISTS trg_{TABLE}_insert_pending BEFORE INSERT ON {TABLE} FOR EACH ROW "
    f"WHEN {_INSERT_NOT_PENDING} BEGIN SELECT RAISE(ABORT, '{IMMUTABLE_ERROR}'); END",
    f"CREATE TRIGGER IF NOT EXISTS trg_{TABLE}_update BEFORE UPDATE ON {TABLE} FOR EACH ROW "
    f"WHEN {_update_forbidden('IS NOT')} BEGIN SELECT RAISE(ABORT, '{IMMUTABLE_ERROR}'); END",
    f"CREATE TRIGGER IF NOT EXISTS trg_{TABLE}_no_delete BEFORE DELETE ON {TABLE} FOR EACH ROW "
    f"BEGIN SELECT RAISE(ABORT, '{IMMUTABLE_ERROR}'); END",
)
POSTGRES_FUNCTION = (
    f"CREATE OR REPLACE FUNCTION {TABLE}_guard() RETURNS trigger AS $$\n"
    "BEGIN\n"
    "    IF TG_OP = 'DELETE' THEN\n"
    f"        RAISE EXCEPTION '{IMMUTABLE_ERROR}';\n"
    "    ELSIF TG_OP = 'INSERT' THEN\n"
    f"        IF {_INSERT_NOT_PENDING} THEN RAISE EXCEPTION '{IMMUTABLE_ERROR}'; END IF;\n"
    "    ELSIF " + _update_forbidden("IS DISTINCT FROM") + " THEN\n"
    f"        RAISE EXCEPTION '{IMMUTABLE_ERROR}';\n"
    "    END IF;\n"
    "    IF TG_OP = 'DELETE' THEN RETURN OLD; END IF;\n"
    "    RETURN NEW;\n"
    "END;\n"
    "$$ LANGUAGE plpgsql"
)
POSTGRES_TRIGGER = (
    f"CREATE TRIGGER trg_{TABLE}_guard BEFORE INSERT OR UPDATE OR DELETE ON {TABLE} "
    f"FOR EACH ROW EXECUTE FUNCTION {TABLE}_guard()"
)


def _dialect() -> str:
    if context.is_offline_mode():
        return context.get_context().dialect.name
    return op.get_bind().dialect.name


def upgrade() -> None:
    op.create_table(
        TABLE,
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("package", sa.String(), nullable=False),
        sa.Column("model_version", sa.String(), nullable=False),
        sa.Column("model_sha256", sa.String(64), nullable=False),
        sa.Column("terms_json", sa.String(), nullable=False),
        sa.Column("terms_sha256", sa.String(64), nullable=False),
        sa.Column("committee", sa.String(), nullable=False),
        sa.Column("decided_on", sa.String(), nullable=False),
        sa.Column("decision_reference", sa.String(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("created_by", sa.String(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("created_by_role", sa.String(), nullable=False),
        sa.Column("created_at", sa.String(), nullable=False),
        sa.Column("decided_by", sa.String(), sa.ForeignKey("users.id")),
        sa.Column("decided_by_role", sa.String()),
        sa.Column("decided_at", sa.String()),
        sa.Column("decision_key_id", sa.String()),
        sa.Column("decision_sha256", sa.String(64)),
        sa.Column("revoked_by", sa.String(), sa.ForeignKey("users.id")),
        sa.Column("revoked_at", sa.String()),
        sa.Column("revocation_reason", sa.String()),
        sa.CheckConstraint(DECISION_CHECK, name=f"ck_{TABLE}_decision"),
    )
    op.create_index(OPEN_INDEX, TABLE, ["package", "model_version", "model_sha256"], unique=True,
                    sqlite_where=sa.text(OPEN_INDEX_WHERE), postgresql_where=sa.text(OPEN_INDEX_WHERE))
    dialect = _dialect()
    if dialect == "sqlite":
        for ddl in SQLITE_TRIGGERS:
            op.execute(ddl)
    elif dialect == "postgresql":
        op.execute(POSTGRES_FUNCTION)
        op.execute(POSTGRES_TRIGGER)


def downgrade() -> None:
    # Fail-closed: ein erfasster Freigabedatensatz ist ein Nachweis.
    if not context.is_offline_mode():
        count = op.get_bind().execute(sa.text(f"SELECT count(*) FROM {TABLE}")).scalar()
        if count:
            raise RuntimeError(
                f"h357c Downgrade abgelehnt (fail-closed): {count} Freigabedatensatz/-sätze erfasst. "
                "Datenbank aus Sicherung wiederherstellen statt zurueckzumigrieren."
            )
    dialect = _dialect()
    if dialect == "postgresql":
        op.execute(f"DROP TRIGGER IF EXISTS trg_{TABLE}_guard ON {TABLE}")
        op.execute(f"DROP FUNCTION IF EXISTS {TABLE}_guard()")
    op.drop_index(OPEN_INDEX, table_name=TABLE)
    op.drop_table(TABLE)
