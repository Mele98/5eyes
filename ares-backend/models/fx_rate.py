"""FXRate-Model: Wechselkurse zu CHF mit valid_from/until-Versionierung.

Spec: docs/planning/2026-05-17-sprint-9-multi-currency.md Phase 2
"""
from __future__ import annotations

from sqlalchemy import BigInteger, Column, Index, Integer, String, text

from database import Base


class FXRate(Base):
    """Wechselkurs zu CHF (Basis-Waehrung Ares).

    K-25b: massgebend ist ``rate_e10`` = Kurs * 10^10 als exakte Ganzzahl
    (zehn Dezimalen; JPY 0.005678 -> 56780000). ``rate_x10000`` (vier
    Dezimalen) ist das fruehere Speicherformat: bei JPY nur zwei gueltige
    Stellen, bis 0.9 % neben dem Kurs. Es bleibt als gerundeter Altwert
    gefuellt (Rueckwaertskompatibilitaet, Downgrade). Leser gehen immer ueber
    ``services.currency.fx_rates.row_rate_e10``: ohne ``rate_e10`` (Altzeile)
    gilt ``rate_x10000 * 10^6``; widersprechen sich beide Spalten, ist die
    Zeile kein Kurs (fail-closed).

    Versionierung: pro currency mehrere Eintraege moeglich, der mit
    is_current=1 wird vom FXRateSource genutzt. Historische Eintraege
    bleiben fuer Audit-Reproduzierbarkeit.

    FX-REF-001 (2026-09-04, Marktpreis-/FX-Referenzintegritaetsaudit): das
    "hoechstens eine Current-Zeile pro Waehrung"-Invariant wurde bislang
    ausschliesslich in ``routers/fx_rates.py`` per ``with_for_update()``
    durchgesetzt (Defense-in-depth, kein atomarer Garant). Der partial
    Unique-Index unten spiegelt exakt das bereits etablierte Muster fuer
    andere "current anchor"-Tabellen (siehe
    ``alembic/versions/d4e8f1a9c2b7_current_anchor_unique_indexes.py`` und
    ``database.py::_SQLITE_CURRENT_ANCHOR_INDEXES``) und macht die Invariante
    DB-seitig atomar: ein zweiter gleichzeitiger Insert fuer dieselbe
    Waehrung mit is_current=1 schlaegt mit IntegrityError fehl statt zwei
    effektive Current-Zeilen zu hinterlassen.
    """

    __tablename__ = "fx_rates"
    __table_args__ = (
        Index(
            "ux_fx_rate_one_current",
            "currency",
            unique=True,
            sqlite_where=text("is_current = 1 AND valid_until IS NULL"),
            postgresql_where=text("is_current = 1 AND valid_until IS NULL"),
        ),
    )

    id = Column(String, primary_key=True)
    currency = Column(String, nullable=False)  # ISO 3-Letter Code
    rate_x10000 = Column(Integer, nullable=False)  # Altformat: rate-to-CHF * 10000, gerundet
    rate_e10 = Column(BigInteger)  # K-25b: rate-to-CHF * 10^10, exakt; NULL = Altzeile
    valid_from = Column(String, nullable=False)
    valid_until = Column(String)
    is_current = Column(Integer, nullable=False, default=1)
    source = Column(String, default="Manual")  # 'Manual' | 'API' | 'Default'
    notes = Column(String)
    created_at = Column(String, nullable=False)
    updated_at = Column(String, nullable=False)
    created_by = Column(String)
