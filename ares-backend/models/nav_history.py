"""D1-6 (H-328 P0-2a): NAV- und Kurshistorie eigener Fonds.

Eine Reihe je Anteilsklasse und Mandant (``fund_nav_series``), ihre
Bewertungskalender mit Fundstelle und Gueltig-ab (``fund_nav_calendar_periods``,
H-345 N6), die Werte je Bewertungstag (``fund_nav_points``) und die
Importauftraege (``fund_nav_import_batches``: Staging, Vier-Augen-Freigabe,
Pruefspur).

Alle vier Tabellen sind mandantengebunden (``tenant_id`` NOT NULL, strikte
RLS-Policy auf PostgreSQL, ``services.tenant_scope_inventory``). Eine ISIN ist
je Mandant eindeutig, nie global (H-328 P1-6): zwei Firmen fuehren dieselbe
Anteilsklasse unabhaengig voneinander.

Zahlen sind exakt: NAV und Ausschuettung als Dezimaltext (wie geliefert,
hoechstens sechs Nachkommastellen) und zusaetzlich als ganze Millionstel
(``*_micros``) fuer die Rechnung -- nie ``float``. Herkunft je Zahl: Quelle,
Importauftrag, einreichende und freigebende Person, Zeitpunkte.

Schema identisch in Alembic ``f2a6c9e4b8d1`` (SQLite legt die Tabellen ueber
``Base.metadata.create_all`` an).
"""
from __future__ import annotations

from sqlalchemy import BigInteger, Boolean, CheckConstraint, Column, ForeignKey, Index, Integer, String, UniqueConstraint

from database import Base

NAV_FREQUENCIES = ("daily", "weekly", "monthly", "quarterly")
NAV_RETURN_BASES = ("TR", "PR")
NAV_BATCH_STATUSES = ("staged", "applied", "unchanged")
NAV_BATCH_MODES = ("create", "extend", "replace", "unchanged")


class FundNavSeries(Base):
    """Eine Reihe je Anteilsklasse (Produkt) und Mandant."""

    __tablename__ = "fund_nav_series"
    __table_args__ = (
        UniqueConstraint("tenant_id", "product_id", name="uq_fund_nav_series_tenant_product"),
        # Schluessel ist die Anteilsklasse (Produkt) je Mandant; ISIN und
        # interne ID sind Suchfelder (eindeutig je Mandant ueber ``products``).
        Index("ix_fund_nav_series_tenant_isin", "tenant_id", "isin"),
        CheckConstraint("nav_frequency IN ('daily','weekly','monthly','quarterly')",
                        name="ck_fund_nav_series_frequency"),
        CheckConstraint("return_basis IN ('TR','PR')", name="ck_fund_nav_series_basis"),
        CheckConstraint("length(currency) = 3", name="ck_fund_nav_series_currency"),
    )

    id = Column(String, primary_key=True)
    tenant_id = Column(String, ForeignKey("tenants.id"), nullable=False, index=True)
    product_id = Column(String, ForeignKey("products.id"), nullable=False)
    isin = Column(String)
    internal_id = Column(String)
    currency = Column(String, nullable=False)
    nav_frequency = Column(String, nullable=False)
    # TR = thesaurierend bzw. Ausschuettungen reinvestiert (Reihe ist bereits
    # Gesamtrendite); PR = Anteilswert ohne Ausschuettungen, Ausschuettungen
    # getrennt erfasst (Gesamtrendite bildet Ares selbst).
    return_basis = Column(String, nullable=False)
    # Herkunft der Reihe (z. B. «Fondsleitung, NAV-Mitteilung»): Verlaengern
    # nur bei gleicher Herkunft, sonst Ersetzen mit Vier-Augen-Freigabe.
    source = Column(String, nullable=False)
    # H-352 P2-3: Angabe der Firma «Ausschuettungen im Zeitraum vollstaendig
    # erfasst» (nur Basis PR; NULL = keine Angabe). Ohne «ja» ist eine PR-Reihe
    # keine Gesamtrendite. Teil der Herkunft und des Pruefwerts.
    distributions_complete = Column(Boolean, nullable=True)
    # Inhaltspruefwert aller Werte und Kalender (SHA-256 ueber die kanonische
    # Form, services.nav_history_import.series_state_sha256).
    state_sha256 = Column(String(64), nullable=False)
    version = Column(Integer, nullable=False, default=1)
    created_at = Column(String, nullable=False)
    created_by = Column(String, nullable=False)
    updated_at = Column(String, nullable=False)


class FundNavCalendarPeriod(Base):
    """Bewertungskalender einer Reihe ab einem Datum (Fondsvertrag aendert ihn)."""

    __tablename__ = "fund_nav_calendar_periods"
    __table_args__ = (
        UniqueConstraint("series_id", "valid_from", name="uq_fund_nav_calendar_series_from"),
    )

    id = Column(String, primary_key=True)
    tenant_id = Column(String, ForeignKey("tenants.id"), nullable=False, index=True)
    series_id = Column(String, ForeignKey("fund_nav_series.id"), nullable=False)
    # Handelsplatz (MIC) oder NAV-CAL-Code (services.trading_calendar).
    calendar = Column(String, nullable=False)
    # Fundstelle (Fondsvertrag/Prospekt, Paragraf) -- Pflicht (H-345 N6).
    reference = Column(String, nullable=False)
    valid_from = Column(String, nullable=False)  # YYYY-MM-DD
    batch_id = Column(String, nullable=False)


class FundNavPoint(Base):
    """Ein Bewertungstag einer Reihe, mit Herkunft je Zahl."""

    __tablename__ = "fund_nav_points"
    __table_args__ = (
        UniqueConstraint("series_id", "nav_date", name="uq_fund_nav_points_series_date"),
        CheckConstraint("nav_micros > 0", name="ck_fund_nav_points_positive"),
        CheckConstraint("(distribution_micros IS NULL AND distribution_ex_date IS NULL) OR "
                        "(distribution_micros > 0 AND distribution_ex_date IS NOT NULL)",
                        name="ck_fund_nav_points_distribution"),
    )

    id = Column(String, primary_key=True)
    tenant_id = Column(String, ForeignKey("tenants.id"), nullable=False, index=True)
    series_id = Column(String, ForeignKey("fund_nav_series.id"), nullable=False)
    nav_date = Column(String, nullable=False)  # YYYY-MM-DD
    nav_text = Column(String, nullable=False)  # Dezimaltext wie geliefert (kanonisch)
    nav_micros = Column(BigInteger, nullable=False)  # NAV x 10^6, exakt
    # Ausschuettung je Anteil (nur Basis PR) mit Ex-Tag. Der Ex-Tag liegt nach
    # dem vorherigen und spaetestens am eigenen Bewertungstag (bei taeglichem
    # NAV ist er der Bewertungstag); wiederangelegt wird zum NAV dieses Tages.
    distribution_text = Column(String)
    distribution_micros = Column(BigInteger)
    distribution_ex_date = Column(String)
    # Bestaetigte grosse Bewegung (mit Grund, im Vier-Augen-Entscheid sichtbar).
    jump_reason = Column(String)
    source = Column(String, nullable=False)
    batch_id = Column(String, nullable=False)
    submitted_by = Column(String, nullable=False)
    approved_by = Column(String, nullable=False)
    created_at = Column(String, nullable=False)


class FundNavImportBatch(Base):
    """Importauftrag: Probelauf-Ergebnis, Staging-Inhalt, Freigabe, Pruefspur."""

    __tablename__ = "fund_nav_import_batches"
    __table_args__ = (
        UniqueConstraint("tenant_id", "idempotency_key", name="uq_fund_nav_batches_idempotency"),
        CheckConstraint("status IN ('staged','applied','unchanged')", name="ck_fund_nav_batches_status"),
    )

    id = Column(String, primary_key=True)
    tenant_id = Column(String, ForeignKey("tenants.id"), nullable=False, index=True)
    idempotency_key = Column(String, nullable=False)
    request_sha256 = Column(String(64), nullable=False)  # Rohanfrage (Idempotenz)
    content_sha256 = Column(String(64), nullable=False)  # kanonischer Inhalt
    series_id = Column(String)  # NULL = neue Reihe
    product_id = Column(String, nullable=False)
    mode = Column(String, nullable=False)  # create | extend | replace | unchanged
    # staged: wartet auf die Freigabe (Status des Antrags in
    # dual_control_requests); applied: geschrieben; unchanged: nichts zu tun.
    status = Column(String, nullable=False, default="staged")
    # Stand der Reihe beim Staging (Pruefwert); die Freigabe wirkt nur auf ihn.
    series_state_before = Column(String(64))
    series_state_after = Column(String(64), nullable=False)
    row_count = Column(Integer, nullable=False)
    added_count = Column(Integer, nullable=False)
    changed_count = Column(Integer, nullable=False)
    removed_count = Column(Integer, nullable=False)
    payload = Column(String, nullable=False)  # kanonischer Inhalt (JSON)
    report = Column(String, nullable=False)  # Pruefbericht (JSON)
    dual_control_request_id = Column(String)
    submitted_by = Column(String, nullable=False)
    submitted_at = Column(String, nullable=False)
    decided_by = Column(String)
    decided_at = Column(String)
