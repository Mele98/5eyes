"""H-208/H-210: Referenzpakete gehaertet (Folgerevision von a7c3e9f1d2b4).

H-210 Pflichtfix 4: die H-208-Haertung steht als eigene Revision, damit auch
eine bereits auf ``a7c3e9f1d2b4`` gestempelte Datenbank sie erhaelt (eine
geteilte Revision wird nie nachtraeglich geaendert).

* ``optimizer_policies.policy_line_id`` (C-H207-02; Bestandszeilen leer, eine
  leere Linie ist nie IC-freigegeben).
* Zustandsregel der Entscheidungsangaben (C-H207-03): PostgreSQL als CHECK
  ``ck_reference_packages_state_fields``; SQLite als Trigger (ein CHECK liesse
  sich nur mit Tabellen-Neuaufbau nachruesten), textgleich mit
  database.py::REFERENCE_PACKAGE_SQLITE_TRIGGERS.
* Uebergangs-, Nur-Entwurf- und Personen-Trigger (C-H207-01/-03). Die
  PostgreSQL-Personenpruefung liest ``users`` firmenuebergreifend (H-210
  Pflichtfix 2, FORCE RLS), eng begrenzt auf die Ja/Nein-Pruefung.

Revision ID: e5f1a3c7d9b2
Revises: a7c3e9f1d2b4
Create Date: 2026-11-29
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "e5f1a3c7d9b2"
down_revision = "a7c3e9f1d2b4"
branch_labels = None
depends_on = None

# Textgleich mit database.py::REFERENCE_PACKAGE_STATE_CHECK (Test).
_STATE_FIELDS = "(status = 'DRAFT' AND submitted_by IS NULL AND submitted_at IS NULL AND released_by IS NULL AND released_at IS NULL AND materialized_policy_id IS NULL AND rejected_by IS NULL AND rejected_at IS NULL AND rejection_reason IS NULL AND revoked_by IS NULL AND revoked_at IS NULL AND revocation_reason IS NULL AND superseded_at IS NULL AND superseded_by_id IS NULL) OR (status = 'SUBMITTED' AND submitted_by IS NOT NULL AND submitted_at IS NOT NULL AND released_by IS NULL AND released_at IS NULL AND materialized_policy_id IS NULL AND rejected_by IS NULL AND rejected_at IS NULL AND rejection_reason IS NULL AND revoked_by IS NULL AND revoked_at IS NULL AND revocation_reason IS NULL AND superseded_at IS NULL AND superseded_by_id IS NULL) OR (status = 'RELEASED' AND submitted_by IS NOT NULL AND submitted_at IS NOT NULL AND released_by IS NOT NULL AND released_at IS NOT NULL AND materialized_policy_id IS NOT NULL AND rejected_by IS NULL AND rejected_at IS NULL AND rejection_reason IS NULL AND revoked_by IS NULL AND revoked_at IS NULL AND revocation_reason IS NULL AND superseded_at IS NULL AND superseded_by_id IS NULL) OR (status = 'SUPERSEDED' AND submitted_by IS NOT NULL AND submitted_at IS NOT NULL AND released_by IS NOT NULL AND released_at IS NOT NULL AND materialized_policy_id IS NOT NULL AND superseded_at IS NOT NULL AND superseded_by_id IS NOT NULL AND rejected_by IS NULL AND rejected_at IS NULL AND rejection_reason IS NULL AND revoked_by IS NULL AND revoked_at IS NULL AND revocation_reason IS NULL) OR (status = 'REVOKED' AND submitted_by IS NOT NULL AND submitted_at IS NOT NULL AND released_by IS NOT NULL AND released_at IS NOT NULL AND materialized_policy_id IS NOT NULL AND revoked_by IS NOT NULL AND revoked_at IS NOT NULL AND revocation_reason IS NOT NULL AND rejected_by IS NULL AND rejected_at IS NULL AND rejection_reason IS NULL AND (superseded_at IS NULL) = (superseded_by_id IS NULL)) OR (status = 'REJECTED' AND rejected_by IS NOT NULL AND rejected_at IS NOT NULL AND rejection_reason IS NOT NULL AND released_by IS NULL AND released_at IS NULL AND materialized_policy_id IS NULL AND revoked_by IS NULL AND revoked_at IS NULL AND revocation_reason IS NULL AND superseded_at IS NULL AND superseded_by_id IS NULL AND (submitted_by IS NULL) = (submitted_at IS NULL))"

# Textgleich mit dem H-208-Teil von database.py::REFERENCE_PACKAGE_SQLITE_TRIGGERS (Test).
_SQLITE_TRIGGERS: tuple[str, ...] = (
    "CREATE TRIGGER IF NOT EXISTS trg_reference_packages_decision_transition BEFORE UPDATE ON reference_packages FOR EACH ROW WHEN ((NEW.submitted_by IS NOT OLD.submitted_by OR NEW.submitted_at IS NOT OLD.submitted_at) AND NOT (NEW.status = 'SUBMITTED' AND OLD.status = 'DRAFT')) OR ((NEW.released_by IS NOT OLD.released_by OR NEW.released_at IS NOT OLD.released_at OR NEW.materialized_policy_id IS NOT OLD.materialized_policy_id) AND NOT (NEW.status = 'RELEASED' AND OLD.status = 'SUBMITTED')) OR ((NEW.rejected_by IS NOT OLD.rejected_by OR NEW.rejected_at IS NOT OLD.rejected_at OR NEW.rejection_reason IS NOT OLD.rejection_reason) AND NOT (NEW.status = 'REJECTED' AND OLD.status IN ('DRAFT','SUBMITTED'))) OR ((NEW.revoked_by IS NOT OLD.revoked_by OR NEW.revoked_at IS NOT OLD.revoked_at OR NEW.revocation_reason IS NOT OLD.revocation_reason) AND NOT (NEW.status = 'REVOKED' AND OLD.status IN ('RELEASED','SUPERSEDED'))) OR ((NEW.superseded_at IS NOT OLD.superseded_at OR NEW.superseded_by_id IS NOT OLD.superseded_by_id) AND NOT (NEW.status = 'SUPERSEDED' AND OLD.status = 'RELEASED')) BEGIN SELECT RAISE(ABORT, 'reference_packages: Entscheidungsangaben nur mit passendem Statusuebergang'); END",
    "CREATE TRIGGER IF NOT EXISTS trg_reference_packages_four_eyes_person BEFORE UPDATE ON reference_packages FOR EACH ROW WHEN NEW.status = 'RELEASED' AND OLD.status <> 'RELEASED' AND (NEW.released_by IN (NEW.prepared_by, NEW.submitted_by) OR EXISTS (SELECT 1 FROM users a JOIN users b ON b.id IN (NEW.prepared_by, NEW.submitted_by) WHERE a.id = NEW.released_by AND coalesce(CASE WHEN instr(lower(trim(a.email)),'@') = 0 THEN lower(trim(a.email)) WHEN instr(substr(lower(trim(a.email)),1,instr(lower(trim(a.email)),'@')-1),'+') > 0 THEN substr(lower(trim(a.email)),1,instr(lower(trim(a.email)),'+')-1) || substr(lower(trim(a.email)),instr(lower(trim(a.email)),'@')) ELSE lower(trim(a.email)) END,'') <> '' AND coalesce(CASE WHEN instr(lower(trim(a.email)),'@') = 0 THEN lower(trim(a.email)) WHEN instr(substr(lower(trim(a.email)),1,instr(lower(trim(a.email)),'@')-1),'+') > 0 THEN substr(lower(trim(a.email)),1,instr(lower(trim(a.email)),'+')-1) || substr(lower(trim(a.email)),instr(lower(trim(a.email)),'@')) ELSE lower(trim(a.email)) END,'') = coalesce(CASE WHEN instr(lower(trim(b.email)),'@') = 0 THEN lower(trim(b.email)) WHEN instr(substr(lower(trim(b.email)),1,instr(lower(trim(b.email)),'@')-1),'+') > 0 THEN substr(lower(trim(b.email)),1,instr(lower(trim(b.email)),'+')-1) || substr(lower(trim(b.email)),instr(lower(trim(b.email)),'@')) ELSE lower(trim(b.email)) END,''))) BEGIN SELECT RAISE(ABORT, 'reference_packages: Vier-Augen-Prinzip (dieselbe Person)'); END",
    "CREATE TRIGGER IF NOT EXISTS trg_reference_packages_insert_draft BEFORE INSERT ON reference_packages FOR EACH ROW WHEN NEW.status <> 'DRAFT' BEGIN SELECT RAISE(ABORT, 'reference_packages: neue Pakete nur als Entwurf'); END",
    "CREATE TRIGGER IF NOT EXISTS trg_reference_packages_state_fields_insert BEFORE INSERT ON reference_packages FOR EACH ROW WHEN NOT ((NEW.status = 'DRAFT' AND NEW.submitted_by IS NULL AND NEW.submitted_at IS NULL AND NEW.released_by IS NULL AND NEW.released_at IS NULL AND NEW.materialized_policy_id IS NULL AND NEW.rejected_by IS NULL AND NEW.rejected_at IS NULL AND NEW.rejection_reason IS NULL AND NEW.revoked_by IS NULL AND NEW.revoked_at IS NULL AND NEW.revocation_reason IS NULL AND NEW.superseded_at IS NULL AND NEW.superseded_by_id IS NULL) OR (NEW.status = 'SUBMITTED' AND NEW.submitted_by IS NOT NULL AND NEW.submitted_at IS NOT NULL AND NEW.released_by IS NULL AND NEW.released_at IS NULL AND NEW.materialized_policy_id IS NULL AND NEW.rejected_by IS NULL AND NEW.rejected_at IS NULL AND NEW.rejection_reason IS NULL AND NEW.revoked_by IS NULL AND NEW.revoked_at IS NULL AND NEW.revocation_reason IS NULL AND NEW.superseded_at IS NULL AND NEW.superseded_by_id IS NULL) OR (NEW.status = 'RELEASED' AND NEW.submitted_by IS NOT NULL AND NEW.submitted_at IS NOT NULL AND NEW.released_by IS NOT NULL AND NEW.released_at IS NOT NULL AND NEW.materialized_policy_id IS NOT NULL AND NEW.rejected_by IS NULL AND NEW.rejected_at IS NULL AND NEW.rejection_reason IS NULL AND NEW.revoked_by IS NULL AND NEW.revoked_at IS NULL AND NEW.revocation_reason IS NULL AND NEW.superseded_at IS NULL AND NEW.superseded_by_id IS NULL) OR (NEW.status = 'SUPERSEDED' AND NEW.submitted_by IS NOT NULL AND NEW.submitted_at IS NOT NULL AND NEW.released_by IS NOT NULL AND NEW.released_at IS NOT NULL AND NEW.materialized_policy_id IS NOT NULL AND NEW.superseded_at IS NOT NULL AND NEW.superseded_by_id IS NOT NULL AND NEW.rejected_by IS NULL AND NEW.rejected_at IS NULL AND NEW.rejection_reason IS NULL AND NEW.revoked_by IS NULL AND NEW.revoked_at IS NULL AND NEW.revocation_reason IS NULL) OR (NEW.status = 'REVOKED' AND NEW.submitted_by IS NOT NULL AND NEW.submitted_at IS NOT NULL AND NEW.released_by IS NOT NULL AND NEW.released_at IS NOT NULL AND NEW.materialized_policy_id IS NOT NULL AND NEW.revoked_by IS NOT NULL AND NEW.revoked_at IS NOT NULL AND NEW.revocation_reason IS NOT NULL AND NEW.rejected_by IS NULL AND NEW.rejected_at IS NULL AND NEW.rejection_reason IS NULL AND (NEW.superseded_at IS NULL) = (NEW.superseded_by_id IS NULL)) OR (NEW.status = 'REJECTED' AND NEW.rejected_by IS NOT NULL AND NEW.rejected_at IS NOT NULL AND NEW.rejection_reason IS NOT NULL AND NEW.released_by IS NULL AND NEW.released_at IS NULL AND NEW.materialized_policy_id IS NULL AND NEW.revoked_by IS NULL AND NEW.revoked_at IS NULL AND NEW.revocation_reason IS NULL AND NEW.superseded_at IS NULL AND NEW.superseded_by_id IS NULL AND (NEW.submitted_by IS NULL) = (NEW.submitted_at IS NULL))) BEGIN SELECT RAISE(ABORT, 'reference_packages: Entscheidungsangaben passen nicht zum Status'); END",
    "CREATE TRIGGER IF NOT EXISTS trg_reference_packages_state_fields_update BEFORE UPDATE ON reference_packages FOR EACH ROW WHEN NOT ((NEW.status = 'DRAFT' AND NEW.submitted_by IS NULL AND NEW.submitted_at IS NULL AND NEW.released_by IS NULL AND NEW.released_at IS NULL AND NEW.materialized_policy_id IS NULL AND NEW.rejected_by IS NULL AND NEW.rejected_at IS NULL AND NEW.rejection_reason IS NULL AND NEW.revoked_by IS NULL AND NEW.revoked_at IS NULL AND NEW.revocation_reason IS NULL AND NEW.superseded_at IS NULL AND NEW.superseded_by_id IS NULL) OR (NEW.status = 'SUBMITTED' AND NEW.submitted_by IS NOT NULL AND NEW.submitted_at IS NOT NULL AND NEW.released_by IS NULL AND NEW.released_at IS NULL AND NEW.materialized_policy_id IS NULL AND NEW.rejected_by IS NULL AND NEW.rejected_at IS NULL AND NEW.rejection_reason IS NULL AND NEW.revoked_by IS NULL AND NEW.revoked_at IS NULL AND NEW.revocation_reason IS NULL AND NEW.superseded_at IS NULL AND NEW.superseded_by_id IS NULL) OR (NEW.status = 'RELEASED' AND NEW.submitted_by IS NOT NULL AND NEW.submitted_at IS NOT NULL AND NEW.released_by IS NOT NULL AND NEW.released_at IS NOT NULL AND NEW.materialized_policy_id IS NOT NULL AND NEW.rejected_by IS NULL AND NEW.rejected_at IS NULL AND NEW.rejection_reason IS NULL AND NEW.revoked_by IS NULL AND NEW.revoked_at IS NULL AND NEW.revocation_reason IS NULL AND NEW.superseded_at IS NULL AND NEW.superseded_by_id IS NULL) OR (NEW.status = 'SUPERSEDED' AND NEW.submitted_by IS NOT NULL AND NEW.submitted_at IS NOT NULL AND NEW.released_by IS NOT NULL AND NEW.released_at IS NOT NULL AND NEW.materialized_policy_id IS NOT NULL AND NEW.superseded_at IS NOT NULL AND NEW.superseded_by_id IS NOT NULL AND NEW.rejected_by IS NULL AND NEW.rejected_at IS NULL AND NEW.rejection_reason IS NULL AND NEW.revoked_by IS NULL AND NEW.revoked_at IS NULL AND NEW.revocation_reason IS NULL) OR (NEW.status = 'REVOKED' AND NEW.submitted_by IS NOT NULL AND NEW.submitted_at IS NOT NULL AND NEW.released_by IS NOT NULL AND NEW.released_at IS NOT NULL AND NEW.materialized_policy_id IS NOT NULL AND NEW.revoked_by IS NOT NULL AND NEW.revoked_at IS NOT NULL AND NEW.revocation_reason IS NOT NULL AND NEW.rejected_by IS NULL AND NEW.rejected_at IS NULL AND NEW.rejection_reason IS NULL AND (NEW.superseded_at IS NULL) = (NEW.superseded_by_id IS NULL)) OR (NEW.status = 'REJECTED' AND NEW.rejected_by IS NOT NULL AND NEW.rejected_at IS NOT NULL AND NEW.rejection_reason IS NOT NULL AND NEW.released_by IS NULL AND NEW.released_at IS NULL AND NEW.materialized_policy_id IS NULL AND NEW.revoked_by IS NULL AND NEW.revoked_at IS NULL AND NEW.revocation_reason IS NULL AND NEW.superseded_at IS NULL AND NEW.superseded_by_id IS NULL AND (NEW.submitted_by IS NULL) = (NEW.submitted_at IS NULL))) BEGIN SELECT RAISE(ABORT, 'reference_packages: Entscheidungsangaben passen nicht zum Status'); END",
)

_EMAIL_IDENTITY_FUNCTION = """
    CREATE FUNCTION reference_packages_email_identity(raw text) RETURNS text AS $$
      SELECT CASE WHEN e IS NULL OR e = '' THEN ''
                  WHEN position('@' in e) = 0 THEN e
                  ELSE split_part(split_part(e, '@', 1), '+', 1) || '@' || substr(e, position('@' in e) + 1) END
      FROM (SELECT lower(btrim(raw)) AS e) AS s
    $$ LANGUAGE sql IMMUTABLE
"""

_GUARD_H208 = """
    CREATE OR REPLACE FUNCTION reference_packages_guard() RETURNS trigger AS $$
    DECLARE
      same_person boolean := false;
      previous_bypass text;
      visible_actors integer;
      expected_actors integer;
    BEGIN
      IF TG_OP = 'INSERT' THEN
        IF NEW.status <> 'DRAFT' THEN
          RAISE EXCEPTION 'reference_packages: neue Pakete nur als Entwurf';
        END IF;
        RETURN NEW;
      END IF;
      IF TG_OP = 'DELETE' THEN
        IF OLD.status <> 'DRAFT' THEN
          RAISE EXCEPTION 'reference_packages: nur Entwuerfe duerfen entfernt werden';
        END IF;
        RETURN OLD;
      END IF;
      IF NEW.id IS DISTINCT FROM OLD.id OR NEW.package_id IS DISTINCT FROM OLD.package_id
         OR NEW.package_version IS DISTINCT FROM OLD.package_version
         OR NEW.format_version IS DISTINCT FROM OLD.format_version
         OR NEW.canonical_payload_json IS DISTINCT FROM OLD.canonical_payload_json
         OR NEW.content_sha256 IS DISTINCT FROM OLD.content_sha256
         OR NEW.source_filename IS DISTINCT FROM OLD.source_filename
         OR NEW.prepared_by IS DISTINCT FROM OLD.prepared_by
         OR NEW.prepared_at IS DISTINCT FROM OLD.prepared_at
         OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
        RAISE EXCEPTION 'reference_packages: Inhalt ist unveraenderlich';
      END IF;
      IF NOT (NEW.status = OLD.status
         OR (OLD.status = 'DRAFT' AND NEW.status IN ('SUBMITTED','REJECTED'))
         OR (OLD.status = 'SUBMITTED' AND NEW.status IN ('RELEASED','REJECTED'))
         OR (OLD.status = 'RELEASED' AND NEW.status IN ('SUPERSEDED','REVOKED'))
         OR (OLD.status = 'SUPERSEDED' AND NEW.status = 'REVOKED')) THEN
        RAISE EXCEPTION 'reference_packages: unzulaessiger Statusuebergang';
      END IF;
      IF (OLD.submitted_at IS NOT NULL AND (NEW.submitted_at IS DISTINCT FROM OLD.submitted_at
            OR NEW.submitted_by IS DISTINCT FROM OLD.submitted_by))
         OR (OLD.released_at IS NOT NULL AND (NEW.released_at IS DISTINCT FROM OLD.released_at
            OR NEW.released_by IS DISTINCT FROM OLD.released_by
            OR NEW.materialized_policy_id IS DISTINCT FROM OLD.materialized_policy_id))
         OR (OLD.rejected_at IS NOT NULL AND (NEW.rejected_at IS DISTINCT FROM OLD.rejected_at
            OR NEW.rejected_by IS DISTINCT FROM OLD.rejected_by
            OR NEW.rejection_reason IS DISTINCT FROM OLD.rejection_reason))
         OR (OLD.revoked_at IS NOT NULL AND (NEW.revoked_at IS DISTINCT FROM OLD.revoked_at
            OR NEW.revoked_by IS DISTINCT FROM OLD.revoked_by
            OR NEW.revocation_reason IS DISTINCT FROM OLD.revocation_reason))
         OR (OLD.superseded_at IS NOT NULL AND (NEW.superseded_at IS DISTINCT FROM OLD.superseded_at
            OR NEW.superseded_by_id IS DISTINCT FROM OLD.superseded_by_id)) THEN
        RAISE EXCEPTION 'reference_packages: Entscheidungsangaben sind unveraenderlich';
      END IF;
      IF ((NEW.submitted_by IS DISTINCT FROM OLD.submitted_by OR NEW.submitted_at IS DISTINCT FROM OLD.submitted_at) AND NOT (NEW.status = 'SUBMITTED' AND OLD.status = 'DRAFT'))
         OR ((NEW.released_by IS DISTINCT FROM OLD.released_by OR NEW.released_at IS DISTINCT FROM OLD.released_at OR NEW.materialized_policy_id IS DISTINCT FROM OLD.materialized_policy_id) AND NOT (NEW.status = 'RELEASED' AND OLD.status = 'SUBMITTED'))
         OR ((NEW.rejected_by IS DISTINCT FROM OLD.rejected_by OR NEW.rejected_at IS DISTINCT FROM OLD.rejected_at OR NEW.rejection_reason IS DISTINCT FROM OLD.rejection_reason) AND NOT (NEW.status = 'REJECTED' AND OLD.status IN ('DRAFT','SUBMITTED')))
         OR ((NEW.revoked_by IS DISTINCT FROM OLD.revoked_by OR NEW.revoked_at IS DISTINCT FROM OLD.revoked_at OR NEW.revocation_reason IS DISTINCT FROM OLD.revocation_reason) AND NOT (NEW.status = 'REVOKED' AND OLD.status IN ('RELEASED','SUPERSEDED')))
         OR ((NEW.superseded_at IS DISTINCT FROM OLD.superseded_at OR NEW.superseded_by_id IS DISTINCT FROM OLD.superseded_by_id) AND NOT (NEW.status = 'SUPERSEDED' AND OLD.status = 'RELEASED')) THEN
        RAISE EXCEPTION 'reference_packages: Entscheidungsangaben nur mit passendem Statusuebergang';
      END IF;
      IF NEW.status = 'RELEASED' AND OLD.status <> 'RELEASED' THEN
        IF NEW.released_by IN (NEW.prepared_by, NEW.submitted_by) THEN
          same_person := true;
        ELSE
          -- H-210: users ist je Firma per FORCE RLS getrennt, Referenzpakete
          -- sind global. Nur fuer diese Ja/Nein-Pruefung firmenuebergreifend
          -- sichtbar, danach exakt der vorherige Zustand; nie eine E-Mail nach
          -- aussen. Ein nicht lesbares beteiligtes Konto gilt als dieselbe
          -- Person (fail-closed).
          previous_bypass := current_setting('app.rls_bypass', true);
          PERFORM set_config('app.rls_bypass', 'on', true);
          SELECT EXISTS (
            SELECT 1 FROM users a JOIN users b ON b.id IN (NEW.prepared_by, NEW.submitted_by)
            WHERE a.id = NEW.released_by AND reference_packages_email_identity(a.email) <> ''
              AND reference_packages_email_identity(a.email) = reference_packages_email_identity(b.email)
          ) INTO same_person;
          SELECT count(DISTINCT id) INTO visible_actors FROM users
            WHERE id IN (NEW.prepared_by, NEW.submitted_by, NEW.released_by);
          SELECT count(DISTINCT x) INTO expected_actors
            FROM unnest(ARRAY[NEW.prepared_by, NEW.submitted_by, NEW.released_by]) AS x WHERE x IS NOT NULL;
          PERFORM set_config('app.rls_bypass', coalesce(previous_bypass, ''), true);
          IF visible_actors < expected_actors THEN
            same_person := true;
          END IF;
        END IF;
        IF same_person THEN
          RAISE EXCEPTION 'reference_packages: Vier-Augen-Prinzip (dieselbe Person)';
        END IF;
      END IF;
      RETURN NEW;
    END; $$ LANGUAGE plpgsql
"""

# Fassung von a7c3e9f1d2b4 (fuer den Downgrade, unveraendert).
_GUARD_H207 = """
    CREATE OR REPLACE FUNCTION reference_packages_guard() RETURNS trigger AS $$
    BEGIN
      IF TG_OP = 'DELETE' THEN
        IF OLD.status <> 'DRAFT' THEN
          RAISE EXCEPTION 'reference_packages: nur Entwuerfe duerfen entfernt werden';
        END IF;
        RETURN OLD;
      END IF;
      IF NEW.id IS DISTINCT FROM OLD.id OR NEW.package_id IS DISTINCT FROM OLD.package_id
         OR NEW.package_version IS DISTINCT FROM OLD.package_version
         OR NEW.format_version IS DISTINCT FROM OLD.format_version
         OR NEW.canonical_payload_json IS DISTINCT FROM OLD.canonical_payload_json
         OR NEW.content_sha256 IS DISTINCT FROM OLD.content_sha256
         OR NEW.source_filename IS DISTINCT FROM OLD.source_filename
         OR NEW.prepared_by IS DISTINCT FROM OLD.prepared_by
         OR NEW.prepared_at IS DISTINCT FROM OLD.prepared_at
         OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
        RAISE EXCEPTION 'reference_packages: Inhalt ist unveraenderlich';
      END IF;
      IF NOT (NEW.status = OLD.status
         OR (OLD.status = 'DRAFT' AND NEW.status IN ('SUBMITTED','REJECTED'))
         OR (OLD.status = 'SUBMITTED' AND NEW.status IN ('RELEASED','REJECTED'))
         OR (OLD.status = 'RELEASED' AND NEW.status IN ('SUPERSEDED','REVOKED'))
         OR (OLD.status = 'SUPERSEDED' AND NEW.status = 'REVOKED')) THEN
        RAISE EXCEPTION 'reference_packages: unzulaessiger Statusuebergang';
      END IF;
      IF (OLD.submitted_at IS NOT NULL AND (NEW.submitted_at IS DISTINCT FROM OLD.submitted_at
            OR NEW.submitted_by IS DISTINCT FROM OLD.submitted_by))
         OR (OLD.released_at IS NOT NULL AND (NEW.released_at IS DISTINCT FROM OLD.released_at
            OR NEW.released_by IS DISTINCT FROM OLD.released_by
            OR NEW.materialized_policy_id IS DISTINCT FROM OLD.materialized_policy_id))
         OR (OLD.rejected_at IS NOT NULL AND (NEW.rejected_at IS DISTINCT FROM OLD.rejected_at
            OR NEW.rejected_by IS DISTINCT FROM OLD.rejected_by
            OR NEW.rejection_reason IS DISTINCT FROM OLD.rejection_reason))
         OR (OLD.revoked_at IS NOT NULL AND (NEW.revoked_at IS DISTINCT FROM OLD.revoked_at
            OR NEW.revoked_by IS DISTINCT FROM OLD.revoked_by
            OR NEW.revocation_reason IS DISTINCT FROM OLD.revocation_reason))
         OR (OLD.superseded_at IS NOT NULL AND (NEW.superseded_at IS DISTINCT FROM OLD.superseded_at
            OR NEW.superseded_by_id IS DISTINCT FROM OLD.superseded_by_id)) THEN
        RAISE EXCEPTION 'reference_packages: Entscheidungsangaben sind unveraenderlich';
      END IF;
      RETURN NEW;
    END; $$ LANGUAGE plpgsql
"""


def _trigger_name(statement: str) -> str:
    return statement.split("IF NOT EXISTS ", 1)[1].split()[0]


def upgrade() -> None:
    op.add_column("optimizer_policies", sa.Column("policy_line_id", sa.String(), nullable=True))
    bind = op.get_bind()
    if bind.dialect.name == "sqlite":
        for statement in _SQLITE_TRIGGERS:
            op.execute(statement)
        return
    if bind.dialect.name != "postgresql":
        return
    op.execute(
        "ALTER TABLE reference_packages ADD CONSTRAINT ck_reference_packages_state_fields "
        f"CHECK ({_STATE_FIELDS})"
    )
    op.execute(_EMAIL_IDENTITY_FUNCTION)
    op.execute(_GUARD_H208)
    op.execute("DROP TRIGGER IF EXISTS trg_reference_packages_guard ON reference_packages")
    op.execute(
        "CREATE TRIGGER trg_reference_packages_guard BEFORE INSERT OR UPDATE OR DELETE "
        "ON reference_packages FOR EACH ROW EXECUTE FUNCTION reference_packages_guard()"
    )


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "sqlite":
        for statement in reversed(_SQLITE_TRIGGERS):
            op.execute(f"DROP TRIGGER IF EXISTS {_trigger_name(statement)}")
    elif bind.dialect.name == "postgresql":
        op.execute("DROP TRIGGER IF EXISTS trg_reference_packages_guard ON reference_packages")
        op.execute(_GUARD_H207)
        op.execute(
            "CREATE TRIGGER trg_reference_packages_guard BEFORE UPDATE OR DELETE "
            "ON reference_packages FOR EACH ROW EXECUTE FUNCTION reference_packages_guard()"
        )
        op.execute("DROP FUNCTION IF EXISTS reference_packages_email_identity(text)")
        op.execute("ALTER TABLE reference_packages DROP CONSTRAINT IF EXISTS ck_reference_packages_state_fields")
    op.drop_column("optimizer_policies", "policy_line_id")
