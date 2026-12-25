"""client_pii_keys: Verpacken und Umverpacken durch den Schluesselprovider (H-226 B2).

Der Shred-only-Trigger (e8a4c2f7d913) erlaubte genau eine Aenderung:
key_material -> NULL (Vernichtung). Fuer den Schluesselprovider (ADR-016 E13)
kommen zwei Uebergaenge hinzu, beide ohne Aenderung von client_id/key_id:

* Verpacken:     Klartext-Altbestand -> Umschlag ``akw1.``;
* Umverpacken:   Umschlag ``akw1.`` -> Umschlag ``akw1.`` (Rotation).

Weiter verboten: Umschlag -> Klartext (Rueckstufung), Wiederbeleben eines
vernichteten Schluessels, jede Aenderung von client_id/key_id/shredded_at nach
der Vernichtung, DELETE. Ein untergeschobener Umschlag eines anderen Kunden
laesst sich nicht entpacken (AAD bindet die Kunden-ID, core/kek_provider.py).

Revision ID: f1e7c3a9b5d4
Revises: a9c4e2f7b1d3
Create Date: 2026-12-06
"""
from typing import Sequence, Union

from alembic import op


revision: str = "f1e7c3a9b5d4"
down_revision: Union[str, Sequence[str], None] = "a9c4e2f7b1d3"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


_SQLITE_SHRED_ONLY_V2 = (
    "CREATE TRIGGER trg_client_pii_keys_shred_only "
    "BEFORE UPDATE ON client_pii_keys FOR EACH ROW "
    "WHEN NEW.client_id IS NOT OLD.client_id OR NEW.key_id IS NOT OLD.key_id "
    "OR (NEW.key_material IS NOT NULL AND NEW.key_material IS NOT OLD.key_material "
    "AND NOT (OLD.key_material IS NOT NULL AND substr(NEW.key_material, 1, 5) = 'akw1.')) "
    "OR (OLD.shredded_at IS NOT NULL AND NEW.shredded_at IS NOT OLD.shredded_at) "
    "BEGIN SELECT RAISE(ABORT, 'client_pii_keys is shred-only'); END"
)

_SQLITE_SHRED_ONLY_V1 = (
    "CREATE TRIGGER trg_client_pii_keys_shred_only "
    "BEFORE UPDATE ON client_pii_keys FOR EACH ROW "
    "WHEN NEW.client_id IS NOT OLD.client_id OR NEW.key_id IS NOT OLD.key_id "
    "OR (NEW.key_material IS NOT NULL AND NEW.key_material IS NOT OLD.key_material) "
    "OR (OLD.shredded_at IS NOT NULL AND NEW.shredded_at IS NOT OLD.shredded_at) "
    "BEGIN SELECT RAISE(ABORT, 'client_pii_keys is shred-only'); END"
)

_PG_FUNCTION_V2 = """
CREATE OR REPLACE FUNCTION client_pii_keys_shred_only()
RETURNS trigger AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'client_pii_keys is shred-only';
    END IF;
    IF NEW.client_id IS DISTINCT FROM OLD.client_id
       OR NEW.key_id IS DISTINCT FROM OLD.key_id
       OR (OLD.shredded_at IS NOT NULL AND NEW.shredded_at IS DISTINCT FROM OLD.shredded_at) THEN
        RAISE EXCEPTION 'client_pii_keys is shred-only';
    END IF;
    IF NEW.key_material IS NOT NULL AND NEW.key_material IS DISTINCT FROM OLD.key_material
       AND NOT (OLD.key_material IS NOT NULL AND left(NEW.key_material, 5) = 'akw1.') THEN
        RAISE EXCEPTION 'client_pii_keys is shred-only';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql
"""

_PG_FUNCTION_V1 = """
CREATE OR REPLACE FUNCTION client_pii_keys_shred_only()
RETURNS trigger AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'client_pii_keys is shred-only';
    END IF;
    IF NEW.client_id IS DISTINCT FROM OLD.client_id
       OR NEW.key_id IS DISTINCT FROM OLD.key_id
       OR (NEW.key_material IS NOT NULL AND NEW.key_material IS DISTINCT FROM OLD.key_material)
       OR (OLD.shredded_at IS NOT NULL AND NEW.shredded_at IS DISTINCT FROM OLD.shredded_at) THEN
        RAISE EXCEPTION 'client_pii_keys is shred-only';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql
"""


def upgrade() -> None:
    dialect = op.get_context().dialect.name
    if dialect == "postgresql":
        op.execute(_PG_FUNCTION_V2)
    elif dialect == "sqlite":
        op.execute("DROP TRIGGER IF EXISTS trg_client_pii_keys_shred_only")
        op.execute(_SQLITE_SHRED_ONLY_V2)


_PG_DOWNGRADE_GUARD = """
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM client_pii_keys
               WHERE key_material IS NOT NULL AND left(key_material, 5) = 'akw1.') THEN
        RAISE EXCEPTION 'KEK_DOWNGRADE_BLOCKED: verpackte Kundenschluessel (akw1.) vorhanden; '
                        'die Vorversion kann sie nicht lesen -- Downgrade abgebrochen, nichts geaendert.';
    END IF;
END
$$
"""

# SQLite kennt kein DO/RAISE ausserhalb von Triggern: die benannte CHECK-Bedingung
# einer temporaeren Hilfstabelle scheitert, sobald ein Umschlag existiert.
_SQLITE_DOWNGRADE_GUARD = (
    "CREATE TEMP TABLE kek_downgrade_guard (n INTEGER, "
    "CONSTRAINT kek_downgrade_blocked_wrapped_akw1_keys_exist CHECK (n = 0))",
    "INSERT INTO kek_downgrade_guard (n) SELECT count(*) FROM client_pii_keys "
    "WHERE key_material IS NOT NULL AND substr(key_material, 1, 5) = 'akw1.'",
    "DROP TABLE kek_downgrade_guard",
)


def downgrade() -> None:
    # C-H238-01: Die Vorversion liest key_material direkt mit Fernet und kennt
    # keine Umschlaege; ihr Trigger sperrt zudem jede Rotation. Existiert ein
    # verpackter Schluessel, bricht der Downgrade in derselben Transaktion ab,
    # bevor der Trigger angefasst wird (keine Datenmutation, kein Rueckschreiben
    # von Klartext). Reines SQL -- gilt online wie offline.
    dialect = op.get_context().dialect.name
    if dialect == "postgresql":
        op.execute(_PG_DOWNGRADE_GUARD)
        op.execute(_PG_FUNCTION_V1)
    elif dialect == "sqlite":
        for statement in _SQLITE_DOWNGRADE_GUARD:
            op.execute(statement)
        op.execute("DROP TRIGGER IF EXISTS trg_client_pii_keys_shred_only")
        op.execute(_SQLITE_SHRED_ONLY_V1)
