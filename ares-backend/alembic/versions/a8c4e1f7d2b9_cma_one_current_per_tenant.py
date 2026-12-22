"""capital_market_assumptions: eine aktuelle Version je Name und Firma, auch auf PostgreSQL.

K-26 / PR #1018 (Befund aus der Pruefung): Das SQLite-Rohschema fuehrte
``ux_cma_one_current ON capital_market_assumptions(assumption_set_name)
WHERE is_current = 1 AND deleted_at IS NULL``; die Alembic-Kette (einziger
Schemaweg fuer PostgreSQL, Bankpfad) hatte keinen Index. Auf PostgreSQL
konnten zwei Versionen desselben Annahmensatzes gleichzeitig aktuell sein;
die Invariante galt nur auf SQLite.

Geltungsbereich = Mandantenbindung der Tabelle: ``tenant_id`` (FK tenants,
NULL = globale Referenzzeile, unter RLS fuer alle lesbar, nur per
Operator-Bypass schreibbar; e2b7c4f9a1d6). Ein Index ueber alle Firmen
meldete unter FORCE RLS einen Konflikt mit einer Zeile, die die Sitzung
nicht sieht (500 bzw. Namens-Leck, dieselbe Klasse wie K-26); jede Firma
hat ihre eigene Komiteefreigabe ihrer CMA. Deshalb zwei Teilindizes:

* ``ux_cma_one_current`` (assumption_set_name) WHERE ... AND tenant_id IS NULL
  -- globale Zeilen bleiben eindeutig (NULL kollidiert in einem Unique-Index
  nie mit NULL, ein Index ueber (tenant_id, Name) allein schuetzte sie nicht);
* ``ux_cma_one_current_tenant`` (tenant_id, assumption_set_name)
  WHERE ... AND tenant_id IS NOT NULL.

Im SQLite-Einzelfirmenbetrieb ist "je Firma" gleich "global"; derselbe
Indexsatz entsteht dort ueber database.py::ensure_current_anchor_unique_indexes
(bewusst nicht im ORM-Modell, Muster ux_goals_rank_active).

Fail-closed (Muster f8c1d5a3e7b2): vor dem Anlegen prueft die Revision im
RLS-Operator-Bypass auf doppelte aktuelle Versionen je (Firma, Name) und
bricht mit der Liste ab. Keine stille Abloesung, keine Zeile geht verloren.
Idempotent: ein vorhandener gleichnamiger Index (z.B. die fruehere globale
Definition) wird ersetzt, nicht doppelt angelegt.

Downgrade (Codex H-297 / C297-02): stellt die fruehere Definition
``ux_cma_one_current (assumption_set_name) WHERE is_current = 1 AND
deleted_at IS NULL`` wieder her. Ist derselbe Name in mehreren Firmen bzw.
global und in einer Firma aktuell (nach dieser Revision zulaessig), bricht er
VOR jeder DDL mit der Liste ab; nichts geht verloren, kein ungeschuetzter
Rueckweg.

Revision ID: a8c4e1f7d2b9
Revises: c25e7a3d9b16
Create Date: 2026-12-20
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import context, op

from services.tenant_context import BYPASS_GUC


revision: str = "a8c4e1f7d2b9"
down_revision: Union[str, Sequence[str], None] = "c25e7a3d9b16"  # Integration: hinter K-25c
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE = "capital_market_assumptions"
_LIVE = "is_current = 1 AND deleted_at IS NULL"
INDEXES = (
    ("ux_cma_one_current", ["assumption_set_name"], f"{_LIVE} AND tenant_id IS NULL"),
    (
        "ux_cma_one_current_tenant",
        ["tenant_id", "assumption_set_name"],
        f"{_LIVE} AND tenant_id IS NOT NULL",
    ),
)
_DUPLICATES_SQL = (
    "SELECT COALESCE(tenant_id, '(global)') AS firm, assumption_set_name, count(*) AS n "
    f"FROM {TABLE} WHERE {_LIVE} GROUP BY tenant_id, assumption_set_name "
    "HAVING count(*) > 1 ORDER BY 1, 2 LIMIT 50"
)


def _dialect() -> str:
    if context.is_offline_mode():
        return context.get_context().dialect.name
    return op.get_bind().dialect.name


def _precheck(dialect: str) -> None:
    bind = op.get_bind()
    if dialect == "postgresql":
        bind.execute(sa.text(f"SELECT set_config('{BYPASS_GUC}', 'on', true)"))
    duplicates = bind.execute(sa.text(_DUPLICATES_SQL)).all()
    if duplicates:
        raise RuntimeError(
            "K-26-CMA-Migration abgebrochen: mehrere aktuelle Versionen je Firma und "
            "Annahmensatz (Firma/Name/Anzahl): "
            + ", ".join(f"{firm}/{name}/{int(n)}" for firm, name, n in duplicates)
            + ". Bitte je Annahmensatz genau eine Version als aktuell belassen "
            "(PUT /capital-market-assumptions bzw. Freigabe, auditiert) und die "
            "Migration erneut starten. Keine stille Abloesung."
        )


def upgrade() -> None:
    dialect = _dialect()
    if not context.is_offline_mode():
        _precheck(dialect)
    for name, columns, where in INDEXES:
        op.drop_index(name, table_name=TABLE, if_exists=True)
        op.create_index(
            name,
            TABLE,
            columns,
            unique=True,
            sqlite_where=sa.text(where),
            postgresql_where=sa.text(where),
        )


# Codex H-297 / C297-02: der Rueckweg darf nicht ungeschuetzt enden. Vor der
# Revision schuetzte das SQLite-Rohschema (ares_schema.sql) mit EINER aktuellen
# Version je Name ueber alle Firmen. Der Downgrade stellt genau diese
# Altdefinition wieder her (auf beiden Dialekten: auf PostgreSQL gab es vorher
# gar keinen Schutz, ein erfolgreicher Downgrade soll aber nie schutzlos sein).
LEGACY_INDEX = ("ux_cma_one_current", ["assumption_set_name"], _LIVE)
# Zulaessig nach dieser Revision, von der Altdefinition aber abgelehnt: derselbe
# Name ist in mehreren Geltungsbereichen (Firmen bzw. global) aktuell.
_LEGACY_CONFLICTS_SQL = (
    "SELECT assumption_set_name, count(*) AS n FROM "
    f"{TABLE} WHERE {_LIVE} GROUP BY assumption_set_name "
    "HAVING count(*) > 1 ORDER BY 1 LIMIT 50"
)


def _downgrade_precheck(dialect: str) -> None:
    """Vor jeder DDL: wuerde die Altdefinition zulaessige Daten ablehnen, bricht
    der Downgrade verstaendlich ab. Keine Zeile wird geaendert, beide
    Firmen-Indizes bleiben bestehen."""
    bind = op.get_bind()
    if dialect == "postgresql":
        bind.execute(sa.text(f"SELECT set_config('{BYPASS_GUC}', 'on', true)"))
    conflicts = bind.execute(sa.text(_LEGACY_CONFLICTS_SQL)).all()
    if conflicts:
        raise RuntimeError(
            "K-26-CMA-Downgrade abgebrochen: die fruehere Eindeutigkeit (eine aktuelle "
            "Version je Annahmensatz ueber alle Firmen) wuerde zulaessige Daten "
            "ablehnen. Mehrfach aktuell (Name/Anzahl): "
            + ", ".join(f"{name}/{int(n)}" for name, n in conflicts)
            + ". Es wurde nichts geaendert (Indizes und Daten unveraendert). Fuer den "
            "Rueckweg die Datenbank aus der Sicherung vor dem Upgrade wiederherstellen "
            "oder je Name nur eine aktuelle Version belassen und erneut starten."
        )


def downgrade() -> None:
    dialect = _dialect()
    if not context.is_offline_mode():
        _downgrade_precheck(dialect)
    for name, _columns, _where in reversed(INDEXES):
        op.drop_index(name, table_name=TABLE, if_exists=True)
    name, columns, where = LEGACY_INDEX
    op.create_index(
        name,
        TABLE,
        columns,
        unique=True,
        sqlite_where=sa.text(where),
        postgresql_where=sa.text(where),
    )
