"""A1210-02 (Pruefer H-380): Freigabedatensatz der Stress-Modellreihe.

Installationsweit (globale Referenzdaten wie ``cma_policies``, ohne
Tenant-Spalte): ein Antrag bindet Modellfassung (Version, Paket-Hash), die
strukturiert fixierten Punkte (``terms_json`` kanonisch, ``terms_sha256``),
Gremium, Entscheiddatum und Protokollreferenz; die Freigabe durch eine
ZWEITE Person (CHECK ``decided_by <> created_by``, Rolle aus der DB zum
Zeitpunkt). H-389: jeder Datensatz traegt das Siegel der Installation
(``seal_key_id``, ``seal_sha256``, core/install_seal.py) ueber den ganzen
Datensatz samt Status (services/stress_model_release.py). Regeln in
``core.stress_model_release_schema`` (Migration d4b8e2c6a9f3 friert sie ein).
"""
from __future__ import annotations

from sqlalchemy import DDL, CheckConstraint, Column, ForeignKey, Index, String, event, text

from core.stress_model_release_schema import (
    DECISION_CHECK, OPEN_INDEX, OPEN_INDEX_WHERE, SQLITE_TRIGGERS, TABLE,
)
from database import Base


class StressModelReleaseDecision(Base):
    __tablename__ = TABLE
    __table_args__ = (
        CheckConstraint(DECISION_CHECK, name=f"ck_{TABLE}_decision"),
        Index(OPEN_INDEX, "package", "model_version", "model_sha256", unique=True,
              sqlite_where=text(OPEN_INDEX_WHERE), postgresql_where=text(OPEN_INDEX_WHERE)),
    )

    id = Column(String, primary_key=True)
    package = Column(String, nullable=False)
    model_version = Column(String, nullable=False)
    model_sha256 = Column(String(64), nullable=False)
    terms_json = Column(String, nullable=False)
    terms_sha256 = Column(String(64), nullable=False)
    committee = Column(String, nullable=False)
    decided_on = Column(String, nullable=False)
    decision_reference = Column(String, nullable=False)
    status = Column(String, nullable=False, default="pending_approval")
    created_by = Column(String, ForeignKey("users.id"), nullable=False)
    created_by_role = Column(String, nullable=False)
    created_at = Column(String, nullable=False)
    decided_by = Column(String, ForeignKey("users.id"))
    decided_by_role = Column(String)
    decided_at = Column(String)
    seal_key_id = Column(String, nullable=False)
    seal_sha256 = Column(String(64), nullable=False)
    revoked_by = Column(String, ForeignKey("users.id"))
    revoked_at = Column(String)
    revocation_reason = Column(String)


for _ddl in SQLITE_TRIGGERS:
    event.listen(StressModelReleaseDecision.__table__, "after_create", DDL(_ddl).execute_if(dialect="sqlite"))
