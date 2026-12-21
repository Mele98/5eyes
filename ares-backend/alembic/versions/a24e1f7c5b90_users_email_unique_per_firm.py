"""E-Mail-Adresse von Benutzerkonten je Firma eindeutig (Codex H-287).

Vertrag und Herleitung: ``core/db_integrity.py``. PostgreSQL
hatte bisher keinen Index auf ``users.email`` (die Regel galt nur als
Vorpruefung); die SQLite-Auslieferung trug einen GLOBALEN Index, der dieselbe
Adresse in einer zweiten Firma ablehnte.

Bestand: enthaelt eine Firma (oder die Gruppe der Konten ohne Firma) mehrere
aktive Konten mit derselben normalisierten Adresse, bricht die Migration mit
``USER_EMAIL_FIRM_DUPLICATES`` und den betroffenen Konto-IDs ab. Es wird
nichts automatisch zusammengelegt, umbenannt oder geloescht -- eine Person
entscheidet, danach laeuft die Migration erneut.

Hinweis Integration: die parallelen Zweige K-25b/K-25c haengen ebenfalls an
``f4b8d2a6c9e3``; beim Zusammenfuehren eine Linie herstellen (ein Head).

Revision ID: a24e1f7c5b90
Revises: f4b8d2a6c9e3
Create Date: 2026-12-18
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import context, op

from core.db_integrity import (
    CREATE_INDEX_SQL,
    INDEX_NAME,
    LEGACY_GLOBAL_INDEX_NAME,
    UserEmailConflictError,
    find_email_conflicts,
)


revision: str = "a24e1f7c5b90"
down_revision: Union[str, Sequence[str], None] = "f4b8d2a6c9e3"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Offline (--sql) gibt es keinen Bestand zu pruefen; dort nur die DDL.
    if not context.is_offline_mode():
        conflicts = find_email_conflicts(op.get_bind())
        if conflicts:
            raise UserEmailConflictError(conflicts)
    op.execute(sa.text(f"DROP INDEX IF EXISTS {LEGACY_GLOBAL_INDEX_NAME}"))
    op.execute(sa.text(f"DROP INDEX IF EXISTS {INDEX_NAME}"))
    op.execute(sa.text(CREATE_INDEX_SQL))


def downgrade() -> None:
    # Der fruehere Zustand auf PostgreSQL war "kein Index"; der globale
    # SQLite-Index wird bewusst nicht wiederhergestellt (er widersprach dem
    # Firmenvertrag und koennte am inzwischen zulaessigen Bestand scheitern).
    op.execute(sa.text(f"DROP INDEX IF EXISTS {INDEX_NAME}"))
