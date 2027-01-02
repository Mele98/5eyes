from sqlalchemy import DDL, CheckConstraint, Column, ForeignKey, Integer, String, UniqueConstraint, event
from sqlalchemy.orm import relationship
from database import Base


class Mandate(Base):
    __tablename__ = "mandates"

    id = Column(String, primary_key=True)
    # Sprint T1 (2026-06-08): tenant_id fuer 3-Tier-Architektur. Nullable
    # in Stage 9 fuer Backwards-Compat (Default-Tenant 'main' via Migration).
    tenant_id = Column(String, ForeignKey("tenants.id"))
    client_id = Column(String, ForeignKey("clients.id"), nullable=False)
    mandate_number = Column(String, nullable=False, unique=True)
    mandate_type = Column(String, nullable=False, default="Anlageberatung")
    status = Column(String, nullable=False, default="Aktiv")
    base_currency = Column(String, nullable=False, default="CHF")
    advisory_language = Column(String, nullable=False, default="DE")
    depot_bank = Column(String)
    depot_account_number = Column(String)
    opened_at = Column(String, nullable=False)
    closed_at = Column(String)
    # Sprint A3 (2026-05-06): Lebenserwartung & Rentenalter pro Mandat anpassbar.
    # NULL = nutzen Defaults (65 / 85 berechnet aus Geburtsjahr).
    retirement_year = Column(Integer)
    life_expectancy_year = Column(Integer)
    # Sprint B4 (2026-05-07): Anlageuniversum (Advisory-Methodik-Pattern).
    # 'Standard' = Referenzanbieter Anteil hoeher; 'Alternativ' = breiter Marktdurchschnitt.
    # Default 'Standard' (kompatibel zu existierenden Mandaten).
    investment_universe = Column(String, nullable=False, default="Standard")
    # Sprint B1 (2026-05-07): Persistierte Building-Block-Wahl pro Mandat.
    # JSON mit {equitiesGeo, bondsDuration, realestateMarket, altsXxx}.
    # NULL = nutze System-Defaults (Schweiz-Fokus, Langfristig, Schweiz, Gold-only).
    default_building_blocks_json = Column(String)
    # Sprint 4 Phase 3 (2026-05-17): Mortalitaets-Sampling fuer Cashflow-MC.
    # Wenn use_mortality_simulation=True und client_birth_year + client_sex
    # gesetzt: portfolio_engine sampled Sterbe-Alter aus BFS-Tafel und
    # ueberreicht death_year_index_per_path an scenario_engine.
    # Default: Off (Backwards-Compat fuer alle bestehenden Mandate).
    client_birth_year = Column(Integer)
    client_sex = Column(String)  # 'M' | 'F'
    use_mortality_simulation = Column(Integer, default=0)  # SQLite bool via int
    # Sprint U-P3 (2026-05-19): Steuersitz für tax-aware Allokations-MC.
    # NULL = tax-naiv (Backwards-Compat). Pattern matched gegen
    # services.tax.registry.REGIME_REGISTRY: 'CH', 'DE', 'CH-ZH', 'DE-BY', etc.
    # Fallback '*' = GenericFlatRateRegime (Pauschal-Rate).
    tax_jurisdiction = Column(String)
    # JSON-Overrides für TaxConfig-Felder (z.B. {"capital_gain_rate_bps": 1500}).
    # NULL = nur Plugin-Defaults aus dem registrierten Regime.
    tax_overrides_json = Column(String)
    # 2026-07-27 (Laender-Skalierung, Fonds-Kuratierung): Länder-Code fuer
    # dieses Mandat (z.B. "CH", "DE") -- NICHT dasselbe wie tax_jurisdiction
    # (kann kantonal sein, z.B. "CH-ZH"). Steuert, welche
    # ProductUniverseEntry-Zeilen (models/review.py) fuer die Fonds-Auswahl
    # in generate_recommendation_run gelten. NULL = "CH" (Backwards-Compat,
    # Schweiz bleibt fuer alle Bestandsmandate unveraendert) -- gleiches
    # Nullable-Pattern wie tax_jurisdiction, Code interpretiert NULL als "CH".
    jurisdiction = Column(String)
    # 2026-07-27 (HUD-Konfiguration): JSON-Array von Sektions-Keys aus dem
    # Advisory-Report-Aggregator (services/advisory_report.py), die fuer
    # DIESES Mandat ausgeblendet werden sollen. NULL = alles sichtbar
    # (Backwards-Compat, unveraendertes Verhalten fuer alle Bestandsmandate).
    hidden_report_sections = Column(String)
    # Roadmap #39 (Standpunkt 2026-08-07): geschaetzte Vermoegenssteuer als
    # optionale, abgeleitete jaehrliche Ausgabe in der deterministischen
    # Cashflow-Projektion (services.wealth_cashflows.derive_tax_cashflow).
    # Default 0 = aus (Backwards-Compat, unveraendertes Verhalten fuer alle
    # Bestandsmandate). Nutzt denselben tax_jurisdiction/tax_overrides_json
    # wie der steuer-bewusste Optimizer-Pfad (Single-Source-of-Truth).
    tax_estimate_in_cashflow_enabled = Column(Integer, default=0)
    # H-316 (Owner H-315): Gebuehr eines investierbaren Benchmarks (kanonisches
    # JSON, core.fee_agreement). NULL = Index vor Kosten. Kein Input der
    # Allokation (wirkt nur auf Backtest und den eigenen Depotcheck-Snapshot V3):
    # nicht im Siegel des Beratungsentscheids (= models.clients.ADVISORY_HASH_EXEMPT_INFO_KEY,
    # Gleichheitstest tests/test_h316_side_fees_freshness.py).
    benchmark_fee_json = Column(String, info={"advisory_hash_exempt": True})
    created_at = Column(String, nullable=False)
    updated_at = Column(String, nullable=False)
    deleted_at = Column(String)

    client = relationship("Client", back_populates="mandates")
    # W4-4 (H-314): Firma des Mandats (nur lesend), Quelle des Planungsstandards
    # der Lebensdauer (services.mortality.horizon.planning_quantile_bps_for).
    tenant = relationship("Tenant", viewonly=True, lazy="select")
    risk_assessments = relationship("RiskAssessment", back_populates="mandate")
    goals = relationship("Goal", back_populates="mandate")
    planning_assumptions = relationship("PlanningAssumption", back_populates="mandate")
    target_allocations = relationship("TargetAllocation", back_populates="mandate")
    review_triggers = relationship("ReviewTrigger", back_populates="mandate")
    advisory_log = relationship("AdvisoryLog", back_populates="mandate")
    contract_documents = relationship("ContractDocument", back_populates="mandate")
    suitability_checks = relationship("SuitabilityCheck", back_populates="mandate")
    conflict_disclosures = relationship("ConflictOfInterestDisclosure", back_populates="mandate")
    recommendation_runs = relationship("RecommendationRun", back_populates="mandate")
    report_notes = relationship(
        "MandateReportNotes", back_populates="mandate", uselist=False
    )
    portfolio_handoffs = relationship("PortfolioHandoff", back_populates="mandate")


# PK-33 (H-361, 30.12.): Gebuehrenvereinbarung JE MANDAT als Rechengrundlage
# (kein Vertrag, keine Vorlage). Versioniert; eine Aenderung erzeugt eine neue
# Fassung (``supersedes_id``). Vier-Augen-Freigabe: erfasst -> freigegeben |
# abgelehnt | zurueckgezogen; danach unveraenderlich (Trigger in SQLite und
# PostgreSQL, Alembic b4e7d2a9c6f1). ``content_sha256`` = Pruefwert ueber den
# kanonischen Inhalt (core.fee_agreement.mandate_agreement_content_sha256),
# beim Lesen neu gerechnet. Mandant aus dem Mandat (INSERT-Guard
# core.mandate_evidence_tenant_boundary), PostgreSQL-RLS strikt (FORCE).
MANDATE_FEE_AGREEMENT_IMMUTABLE_COLUMNS = (
    "id", "content_sha256", "tenant_id", "mandate_id", "client_id", "version", "supersedes_id",
    "valid_from", "valid_until", "fee_model_json", "vat_treatment", "billing_frequency",
    "evidence_kind", "evidence_date", "evidence_reference", "evidence_document_sha256",
    "created_by", "created_at", "evidence_document_id",  # PK-33b
)
# PK-33b (A1197 F3, Alembic c3a7e5b9d2f4): der Entscheid ist in der DB erzwungen
# -- offen ohne Entscheid, entschieden mit Entscheider, Zeitpunkt und Entscheid-
# Pruefwert, freigegeben nie durch die erfassende Person; INSERT nur offen.
MANDATE_FEE_AGREEMENT_DECISION_CHECK = (
    "(status = 'pending_approval' AND decided_by IS NULL AND decided_at IS NULL AND decision_reason IS NULL "
    "AND decision_sha256 IS NULL) OR (status <> 'pending_approval' AND decided_by IS NOT NULL "
    "AND decided_at IS NOT NULL AND decision_sha256 IS NOT NULL "
    "AND (status <> 'approved' OR lower(trim(decided_by)) <> lower(trim(created_by))))"
)


class MandateFeeAgreement(Base):
    __tablename__ = "mandate_fee_agreements"
    __table_args__ = (
        CheckConstraint("version > 0", name="ck_mandate_fee_agreements_version"),
        CheckConstraint("status IN ('pending_approval','approved','rejected','withdrawn')",
                        name="ck_mandate_fee_agreements_status"),
        CheckConstraint("vat_treatment IN ('plus_vat','no_vat')", name="ck_mandate_fee_agreements_vat"),
        CheckConstraint("billing_frequency IN ('monthly','quarterly','semiannual','annual')",
                        name="ck_mandate_fee_agreements_frequency"),
        CheckConstraint("evidence_kind IN ('signed_agreement','meeting_minutes')",
                        name="ck_mandate_fee_agreements_evidence"),
        CheckConstraint("valid_until IS NULL OR valid_until >= valid_from", name="ck_mandate_fee_agreements_validity"),
        CheckConstraint(MANDATE_FEE_AGREEMENT_DECISION_CHECK, name="ck_mandate_fee_agreements_decision"),
        UniqueConstraint("mandate_id", "version", name="uq_mandate_fee_agreements_version"),
    )

    id = Column(String, primary_key=True)
    tenant_id = Column(String, ForeignKey("tenants.id"), nullable=False, index=True)
    mandate_id = Column(String, ForeignKey("mandates.id"), nullable=False, index=True)
    client_id = Column(String, ForeignKey("clients.id"), nullable=False)
    version = Column(Integer, nullable=False)
    supersedes_id = Column(String, ForeignKey("mandate_fee_agreements.id"))
    status = Column(String, nullable=False)
    valid_from = Column(String, nullable=False)
    valid_until = Column(String)
    fee_model_json = Column(String, nullable=False)
    vat_treatment = Column(String, nullable=False)
    billing_frequency = Column(String, nullable=False)
    evidence_kind = Column(String, nullable=False)
    evidence_date = Column(String, nullable=False)
    evidence_reference = Column(String, nullable=False)
    evidence_document_sha256 = Column(String)
    # PK-33b (A1197 F1): vom Kunden unterzeichnetes Archivdokument (Kundennachweis);
    # der Pruefwert oben kommt dann aus den archivierten Bytes (serverseitig).
    evidence_document_id = Column(String, ForeignKey("contract_documents.id"))
    content_sha256 = Column(String(64), nullable=False)
    decision_sha256 = Column(String(64))  # PK-33b (A1197 F3): Pruefwert des Entscheids
    created_by = Column(String, ForeignKey("users.id"), nullable=False)
    created_at = Column(String, nullable=False)
    decided_by = Column(String, ForeignKey("users.id"))
    decided_at = Column(String)
    decision_reason = Column(String)


_MFA = MandateFeeAgreement.__tablename__
MANDATE_FEE_AGREEMENT_IMMUTABLE_ERROR = f"{_MFA} is immutable"
MANDATE_FEE_AGREEMENT_SQLITE_TRIGGERS = (
    f"CREATE TRIGGER IF NOT EXISTS trg_{_MFA}_immutable BEFORE UPDATE ON {_MFA} FOR EACH ROW "
    "WHEN OLD.status <> 'pending_approval' OR "
    + " OR ".join(f"NEW.{c} IS NOT OLD.{c}" for c in MANDATE_FEE_AGREEMENT_IMMUTABLE_COLUMNS)
    + f" BEGIN SELECT RAISE(ABORT, '{MANDATE_FEE_AGREEMENT_IMMUTABLE_ERROR}'); END",
    f"CREATE TRIGGER IF NOT EXISTS trg_{_MFA}_no_delete BEFORE DELETE ON {_MFA} FOR EACH ROW "
    f"BEGIN SELECT RAISE(ABORT, '{MANDATE_FEE_AGREEMENT_IMMUTABLE_ERROR}'); END",
    # PK-33b (A1197 F3): nie als entschieden einfuegen.
    f"CREATE TRIGGER IF NOT EXISTS trg_{_MFA}_insert_pending BEFORE INSERT ON {_MFA} FOR EACH ROW "
    "WHEN NEW.status <> 'pending_approval' OR NEW.decided_by IS NOT NULL OR NEW.decided_at IS NOT NULL "
    "OR NEW.decision_reason IS NOT NULL OR NEW.decision_sha256 IS NOT NULL "
    f"BEGIN SELECT RAISE(ABORT, '{MANDATE_FEE_AGREEMENT_IMMUTABLE_ERROR}'); END",
)
for _ddl in MANDATE_FEE_AGREEMENT_SQLITE_TRIGGERS:
    event.listen(MandateFeeAgreement.__table__, "after_create", DDL(_ddl).execute_if(dialect="sqlite"))
