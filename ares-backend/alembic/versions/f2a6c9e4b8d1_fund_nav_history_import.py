"""NAV- und Kurshistorie eigener Fonds (D1-6, H-328 P0-2a) und ISIN je Tenant (P1-6).

Vier neue, strikt tenant-gebundene Tabellen (``models/nav_history.py``):

``fund_nav_series``
    Eine Reihe je Anteilsklasse (Produkt) und Mandant: Waehrung, NAV-Rhythmus,
    Basis TR/PR, Herkunft, Pruefwert und Version.
``fund_nav_calendar_periods``
    Bewertungskalender je Reihe mit Fundstelle und Gueltig-ab (H-345 N6).
``fund_nav_points``
    Ein Wert je Bewertungstag: NAV als Dezimaltext und exakt in Millionstel,
    Ausschuettung mit Ex-Tag, Begruendung grosser Bewegungen, Herkunft je Zahl
    (Quelle, Auftrag, einreichende und freigebende Person, Zeitpunkt).
``fund_nav_import_batches``
    Importauftraege: Idempotenz-Schluessel je Mandant, Staging-Inhalt,
    Pruefbericht, Stand der Reihe vorher/nachher, Vier-Augen-Antrag.

``products``: ISIN eindeutig je Tenant (``ux_products_tenant_isin_active``;
gemeinsamer Katalog = Bereich ''). Auf PostgreSQL gab es keinen globalen
ISIN-Index (nur im SQLite-Bootstrap, dort entfernt der Runtime-Patch ihn).
H-352 P2-4: Auf PostgreSQL koennen deshalb Doppel je Mandant bestehen
(Referenzdaten-Uebernahme ohne Konfliktpruefung, gleichzeitige Anlage). Vor
jeder Aenderung prueft ``assert_no_isin_duplicates`` das und bricht mit
Klartext ab (Mandant, ISIN, Anzahl, Loesungsweg im Runbook
docs/api/nav-import.md, «Betrieb: doppelte ISIN je Mandant»); es wird nichts
geaendert und nichts geloescht.

Postgres-RLS: alle vier Tabellen strikt (``tenant_isolation`` wie
``services/postgres_rls.py::rls_policy_sql``), hier eingefroren wie in
``d7f3b1a9c5e2``. SQLite: kein RLS, Tabellen ueber ``Base.metadata.create_all``.

Revision ID: f2a6c9e4b8d1
Revises: e7b2c9d4a6f1 ([INT] pk36: hinter #1190 w41b; im PR d3b9f6a1c8e7, auf der Integration e8f1 (#1176))
Create Date: 2026-12-27
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "f2a6c9e4b8d1"
down_revision: Union[str, Sequence[str], None] = "e7b2c9d4a6f1"  # [INT] pk36 hinter #1190; Integration: hinter e8f1 (#1176), im PR d3b9f6a1c8e7
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


SERIES = "fund_nav_series"
CALENDARS = "fund_nav_calendar_periods"
POINTS = "fund_nav_points"
BATCHES = "fund_nav_import_batches"
TABLES = (SERIES, CALENDARS, POINTS, BATCHES)
PRODUCT_ISIN_INDEX = "ux_products_tenant_isin_active"
_ISIN_WHERE = "isin IS NOT NULL AND deleted_at IS NULL"

_TENANT = "NULLIF(current_setting('app.tenant_id', true), '')"
_BYPASS = "current_setting('app.rls_bypass', true) = 'on'"
_WRITE = f"(tenant_id::text = {_TENANT} OR {_BYPASS})"


def _is_postgres() -> bool:
    return op.get_context().dialect.name.startswith("postgresql")


ISIN_DUPLICATES_SQL = (
    "SELECT COALESCE(tenant_id, '') AS tenant, isin, COUNT(*) AS n FROM products "
    f"WHERE {_ISIN_WHERE} GROUP BY COALESCE(tenant_id, ''), isin HAVING COUNT(*) > 1 "
    "ORDER BY COALESCE(tenant_id, ''), isin"
)
RUNBOOK = "docs/api/nav-import.md, Abschnitt «Betrieb: doppelte ISIN je Mandant»"


def isin_duplicates(bind) -> list[tuple[str, str, int]]:
    """Aktive Produkte mit gleicher ISIN im selben Mandanten (gemeinsamer
    Katalog = ''): ``[(Mandant, ISIN, Anzahl)]``."""
    if not sa.inspect(bind).has_table("products"):
        return []
    return [(str(r[0]), str(r[1]), int(r[2])) for r in bind.execute(sa.text(ISIN_DUPLICATES_SQL))]


def assert_no_isin_duplicates(bind) -> None:
    """H-352 P2-4: Vorpruefung des Unique-Index, vor jeder Aenderung."""
    duplicates = isin_duplicates(bind)
    if not duplicates:
        return
    cases = "; ".join(f"Mandant {t or '(gemeinsamer Katalog)'}: ISIN {i} {n}-mal aktiv" for t, i, n in duplicates[:50])
    more = f"; und {len(duplicates) - 50} weitere" if len(duplicates) > 50 else ""
    raise RuntimeError(
        f"Migration f2a6c9e4b8d1 abgebrochen, nichts geaendert: {len(duplicates)} ISIN sind je Mandant nicht "
        f"eindeutig ({cases}{more}). Vor dem Upgrade je Fall ein Produkt als geloescht markieren oder die ISIN "
        f"berichtigen, siehe {RUNBOOK}."
    )


def _offline_guard_sql() -> str:
    """Offline (``alembic upgrade --sql``): dieselbe Vorpruefung als
    SQL-Block, der beim Einspielen mit Klartext abbricht, statt still
    uebersprungen zu werden (Muster BT-18 c5a8e3f2b7d4)."""
    text = (f"Migration f2a6c9e4b8d1 abgebrochen, nichts geaendert: Mandant %: ISIN % %-mal aktiv "
            f"(ISIN je Mandant nicht eindeutig). Vor dem Upgrade je Fall ein Produkt als geloescht markieren "
            f"oder die ISIN berichtigen, siehe {RUNBOOK}.").replace("'", "''")
    return ("DO $$ DECLARE r record; BEGIN " + ISIN_DUPLICATES_SQL.replace(
                "SELECT COALESCE(tenant_id, '') AS tenant, isin, COUNT(*) AS n FROM products ",
                "SELECT COALESCE(tenant_id, '') AS tenant, isin, COUNT(*) AS n INTO r FROM products ")
            + f" LIMIT 1; IF FOUND THEN RAISE EXCEPTION '{text}', r.tenant, r.isin, r.n; END IF; END $$;")


def upgrade() -> None:
    offline = bool(getattr(op.get_context(), "as_sql", False))
    if _is_postgres():
        # products steht unter FORCE RLS: Vorpruefung ueber alle Mandanten nur
        # mit Operator-Bypass (nur in dieser Transaktion).
        op.execute("SET LOCAL app.rls_bypass = 'on'")
        if offline:
            op.execute(_offline_guard_sql())
        else:
            assert_no_isin_duplicates(op.get_bind())
        op.execute("SET LOCAL app.rls_bypass = 'off'")
    elif not offline:
        assert_no_isin_duplicates(op.get_bind())
    op.create_table(
        SERIES,
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("tenant_id", sa.String(), nullable=False),
        sa.Column("product_id", sa.String(), nullable=False),
        sa.Column("isin", sa.String(), nullable=True),
        sa.Column("internal_id", sa.String(), nullable=True),
        sa.Column("currency", sa.String(), nullable=False),
        sa.Column("nav_frequency", sa.String(), nullable=False),
        sa.Column("return_basis", sa.String(), nullable=False),
        sa.Column("source", sa.String(), nullable=False),
        sa.Column("distributions_complete", sa.Boolean(), nullable=True),
        sa.Column("state_sha256", sa.String(64), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.String(), nullable=False),
        sa.Column("created_by", sa.String(), nullable=False),
        sa.Column("updated_at", sa.String(), nullable=False),
        sa.CheckConstraint("nav_frequency IN ('daily','weekly','monthly','quarterly')",
                           name="ck_fund_nav_series_frequency"),
        sa.CheckConstraint("return_basis IN ('TR','PR')", name="ck_fund_nav_series_basis"),
        sa.CheckConstraint("length(currency) = 3", name="ck_fund_nav_series_currency"),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"]),
        sa.ForeignKeyConstraint(["product_id"], ["products.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "product_id", name="uq_fund_nav_series_tenant_product"),
    )
    op.create_index("ix_fund_nav_series_tenant_id", SERIES, ["tenant_id"])
    op.create_index("ix_fund_nav_series_tenant_isin", SERIES, ["tenant_id", "isin"])

    op.create_table(
        CALENDARS,
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("tenant_id", sa.String(), nullable=False),
        sa.Column("series_id", sa.String(), nullable=False),
        sa.Column("calendar", sa.String(), nullable=False),
        sa.Column("reference", sa.String(), nullable=False),
        sa.Column("valid_from", sa.String(), nullable=False),
        sa.Column("batch_id", sa.String(), nullable=False),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"]),
        sa.ForeignKeyConstraint(["series_id"], [f"{SERIES}.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("series_id", "valid_from", name="uq_fund_nav_calendar_series_from"),
    )
    op.create_index("ix_fund_nav_calendar_periods_tenant_id", CALENDARS, ["tenant_id"])

    op.create_table(
        POINTS,
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("tenant_id", sa.String(), nullable=False),
        sa.Column("series_id", sa.String(), nullable=False),
        sa.Column("nav_date", sa.String(), nullable=False),
        sa.Column("nav_text", sa.String(), nullable=False),
        sa.Column("nav_micros", sa.BigInteger(), nullable=False),
        sa.Column("distribution_text", sa.String(), nullable=True),
        sa.Column("distribution_micros", sa.BigInteger(), nullable=True),
        sa.Column("distribution_ex_date", sa.String(), nullable=True),
        sa.Column("jump_reason", sa.String(), nullable=True),
        sa.Column("source", sa.String(), nullable=False),
        sa.Column("batch_id", sa.String(), nullable=False),
        sa.Column("submitted_by", sa.String(), nullable=False),
        sa.Column("approved_by", sa.String(), nullable=False),
        sa.Column("created_at", sa.String(), nullable=False),
        sa.CheckConstraint("nav_micros > 0", name="ck_fund_nav_points_positive"),
        sa.CheckConstraint("(distribution_micros IS NULL AND distribution_ex_date IS NULL) OR "
                           "(distribution_micros > 0 AND distribution_ex_date IS NOT NULL)",
                           name="ck_fund_nav_points_distribution"),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"]),
        sa.ForeignKeyConstraint(["series_id"], [f"{SERIES}.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("series_id", "nav_date", name="uq_fund_nav_points_series_date"),
    )
    op.create_index("ix_fund_nav_points_tenant_id", POINTS, ["tenant_id"])

    op.create_table(
        BATCHES,
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("tenant_id", sa.String(), nullable=False),
        sa.Column("idempotency_key", sa.String(), nullable=False),
        sa.Column("request_sha256", sa.String(64), nullable=False),
        sa.Column("content_sha256", sa.String(64), nullable=False),
        sa.Column("series_id", sa.String(), nullable=True),
        sa.Column("product_id", sa.String(), nullable=False),
        sa.Column("mode", sa.String(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("series_state_before", sa.String(64), nullable=True),
        sa.Column("series_state_after", sa.String(64), nullable=False),
        sa.Column("row_count", sa.Integer(), nullable=False),
        sa.Column("added_count", sa.Integer(), nullable=False),
        sa.Column("changed_count", sa.Integer(), nullable=False),
        sa.Column("removed_count", sa.Integer(), nullable=False),
        sa.Column("payload", sa.String(), nullable=False),
        sa.Column("report", sa.String(), nullable=False),
        sa.Column("dual_control_request_id", sa.String(), nullable=True),
        sa.Column("submitted_by", sa.String(), nullable=False),
        sa.Column("submitted_at", sa.String(), nullable=False),
        sa.Column("decided_by", sa.String(), nullable=True),
        sa.Column("decided_at", sa.String(), nullable=True),
        sa.CheckConstraint("status IN ('staged','applied','unchanged')", name="ck_fund_nav_batches_status"),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "idempotency_key", name="uq_fund_nav_batches_idempotency"),
    )
    op.create_index("ix_fund_nav_import_batches_tenant_id", BATCHES, ["tenant_id"])

    op.create_index(PRODUCT_ISIN_INDEX, "products", [sa.text("COALESCE(tenant_id, '')"), "isin"], unique=True,
                    sqlite_where=sa.text(_ISIN_WHERE), postgresql_where=sa.text(_ISIN_WHERE))

    if not _is_postgres():
        return
    for table in TABLES:
        op.execute(f'ALTER TABLE "{table}" ENABLE ROW LEVEL SECURITY')
        op.execute(f'ALTER TABLE "{table}" FORCE ROW LEVEL SECURITY')
        op.execute(f'DROP POLICY IF EXISTS tenant_isolation ON "{table}"')
        op.execute(f'CREATE POLICY tenant_isolation ON "{table}" USING ({_WRITE}) WITH CHECK ({_WRITE})')


def downgrade() -> None:
    # DROP TABLE entfernt Policies und Indizes mit.
    op.drop_index(PRODUCT_ISIN_INDEX, table_name="products")
    op.drop_index("ix_fund_nav_import_batches_tenant_id", table_name=BATCHES)
    op.drop_table(BATCHES)
    op.drop_index("ix_fund_nav_points_tenant_id", table_name=POINTS)
    op.drop_table(POINTS)
    op.drop_index("ix_fund_nav_calendar_periods_tenant_id", table_name=CALENDARS)
    op.drop_table(CALENDARS)
    op.drop_index("ix_fund_nav_series_tenant_isin", table_name=SERIES)
    op.drop_index("ix_fund_nav_series_tenant_id", table_name=SERIES)
    op.drop_table(SERIES)
