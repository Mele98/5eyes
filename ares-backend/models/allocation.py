from sqlalchemy import DDL, BigInteger, CheckConstraint, Column, String, Integer, ForeignKey, Index, UniqueConstraint, event, text
from sqlalchemy.orm import relationship
from database import REFERENCE_PACKAGE_SQLITE_TRIGGERS, REFERENCE_PACKAGE_STATE_CHECK, Base, new_uuid


class OptimizerPolicy(Base):
    __tablename__ = "optimizer_policies"
    __table_args__ = (
        Index(
            "ux_optimizer_one_current",
            "is_current",
            unique=True,
            sqlite_where=text("is_current = 1"),
            postgresql_where=text("is_current = 1"),
        ),
    )

    id = Column(String, primary_key=True)
    policy_name = Column(String, nullable=False)
    version = Column(Integer, nullable=False, default=1)
    is_current = Column(Integer, nullable=False, default=1)
    valid_from = Column(String, nullable=False)
    valid_to = Column(String)
    optimizer_engine = Column(String, nullable=False, default="goal_based_v1")
    max_real_estate_bps = Column(Integer, nullable=False, default=2000)
    max_alternatives_bps = Column(Integer, nullable=False, default=1000)
    min_liquidity_bps = Column(Integer, nullable=False, default=0)
    # Deprecated since audit-B4 (2026-05-01): goals are always evaluated against
    # advisory_wealth (ASIP §3.2). Field is retained for schema compatibility but
    # has no effect on scoring. Do not read or write from new code.
    allow_other_assets_for_goals = Column(Integer, nullable=False, default=1)
    fee_model_json = Column(String)
    notes = Column(String)
    created_by = Column(String, ForeignKey("users.id"), nullable=False)
    created_at = Column(String, nullable=False)
    updated_at = Column(String, nullable=False)
    # P5b (N-925-08 / M-4): IC-Freigabe der Risikoparameter dieser Policy --
    # leer, bis das Anlagekomitee freigibt (nie vorbelegt). Nicht Teil des
    # Abhaengigkeits-Hashs (Siegel bleiben beim Nachtrag der Spalten aktuell);
    # der Freigabestatus ist im Parametersatz jeder Allokation gebunden.
    ic_release_ref = Column(String, info={"advisory_hash_exempt": True})
    ic_released_at = Column(String, info={"advisory_hash_exempt": True})
    # C-H207-02: unveraenderliche Policy-Linie. Jede neu angelegte Policy
    # (Erfassen, Klonen) beginnt eine eigene Linie; nur ein Kindentwurf
    # derselben Linie (services/optimizer_policy_lifecycle.py::new_draft_version)
    # uebernimmt sie. Teil der IC-Freigabereferenz und ihres Fingerabdrucks.
    policy_line_id = Column(String, default=new_uuid, info={"advisory_hash_exempt": True})

    building_blocks = relationship("BuildingBlock", back_populates="policy")
    house_matrix_entries = relationship("HouseMatrix", back_populates="policy")


class TargetAllocation(Base):
    __tablename__ = "target_allocations"
    # H-226 B5f (AC-66): Mandant aus dem Eltern-Datensatz (core/mandate_evidence_tenant_boundary.py, PG002_TABLES).
    tenant_id = Column(String, index=True)
    __table_args__ = (
        Index(
            "ux_target_alloc_one_current",
            "mandate_id",
            unique=True,
            sqlite_where=text("is_current = 1 AND deleted_at IS NULL"),
            postgresql_where=text("is_current = 1 AND deleted_at IS NULL"),
        ),
    )

    id = Column(String, primary_key=True)
    mandate_id = Column(String, ForeignKey("mandates.id"), nullable=False)
    version = Column(Integer, nullable=False, default=1)
    is_current = Column(Integer, nullable=False, default=1)
    target_equities_bps = Column(Integer, nullable=False, default=0)
    target_bonds_bps = Column(Integer, nullable=False, default=0)
    target_real_estate_bps = Column(Integer, nullable=False, default=0)
    target_alternatives_bps = Column(Integer, nullable=False, default=0)
    target_liquidity_bps = Column(Integer, nullable=False, default=0)
    band_equities_min_bps = Column(Integer, nullable=False)
    band_equities_max_bps = Column(Integer, nullable=False)
    band_bonds_min_bps = Column(Integer, nullable=False)
    band_bonds_max_bps = Column(Integer, nullable=False)
    band_real_estate_min_bps = Column(Integer, nullable=False)
    band_real_estate_max_bps = Column(Integer, nullable=False)
    band_alternatives_min_bps = Column(Integer, nullable=False)
    band_alternatives_max_bps = Column(Integer, nullable=False)
    band_liquidity_min_bps = Column(Integer, nullable=False)
    band_liquidity_max_bps = Column(Integer, nullable=False)
    risky_fraction_bps = Column(Integer)
    risky_fraction_bps_at_generation = Column(Integer)
    risk_budget_bps_at_generation = Column(Integer)
    limiting_factor = Column(String)
    goal_achievability_json = Column(String)
    # Immutable decision artefacts. These prevent a reload from rebuilding a
    # historic stochastic allocation with today's BuildingBlocks/preferences.
    sub_allocations_json = Column(String)
    effective_constraints_json = Column(String)
    allocation_context_hash = Column(String)
    # Explicit provenance discriminator. New engine allocations set this to
    # 1, so deleting all payloads cannot disguise a modern decision as legacy.
    context_artifacts_required = Column(Integer, nullable=False, default=0)
    based_on_assessment_id = Column(String)
    capital_market_assumptions_id = Column(String, ForeignKey("capital_market_assumptions.id"))
    # C8: Audit-Anker fuer Reproduzierbarkeit / Drift-Erkennung.
    preferences_json = Column(String)
    input_snapshot_hash = Column(String)
    advisory_wealth_at_generation_rappen = Column(BigInteger)
    total_wealth_at_generation_rappen = Column(BigInteger)
    reserve_needed_at_generation_rappen = Column(BigInteger)
    external_reserve_at_generation_rappen = Column(BigInteger)
    # RESERVE-LEDGER-SNAPSHOT-001: der beim Generate publizierte
    # ReserveFundingLedgerV1 als kanonisches JSON + Contract-Hash. Die Referenz
    # steht zusaetzlich in effective_constraints (-> allocation_context_hash).
    # NULL = Legacy ohne Snapshot (replay-unverifizierbar).
    reserve_funding_ledger_json = Column(String)
    reserve_funding_ledger_hash = Column(String(64))
    # AR-2 (FIDLEG-Report): persistierte Monte-Carlo-Risiko-Kennzahlen auf
    # Beratungsvermoegens-Ebene (target_*), erzeugt beim Strategie-Lauf. Der
    # Report liest sie in _build_key_metrics; NULL bei Alt-TAs -> Karte zeigt "—".
    # Semantik/Quelle (aus _run_allocation_monte_carlo, alle in bps):
    #   mc_exp_vol_bps      <- target_volatility_1y_bps        (1-J-Vola, stddev der 1-J-Returns)
    #   mc_exp_return_bps   <- target_annualized_return_p50_bps (annualisierter Median-Return)
    #   mc_max_drawdown_bps <- target_max_drawdown_p50_bps     (Median Max-Drawdown)
    #   mc_var_95_bps       <- target_var_95_1y_bps            (1-J-VaR95, positiver Loss)
    mc_exp_vol_bps = Column(Integer)
    mc_exp_return_bps = Column(Integer)
    mc_max_drawdown_bps = Column(Integer)
    mc_var_95_bps = Column(Integer)
    policy_id = Column(String, ForeignKey("optimizer_policies.id"), nullable=False)
    set_by = Column(String, ForeignKey("users.id"), nullable=False)
    set_at = Column(String, nullable=False)
    approved_by = Column(String, ForeignKey("users.id"))
    approved_at = Column(String)
    # Optimizer-Audit-Anchor (Spec 2026-05-05). Wenn None: Allocation
    # kommt aus House-Matrix-Default (vor-Optimizer Baseline).
    optimization_method = Column(String)  # 'house_matrix' | 'iterative' | 'stochastic'
    optimization_objective_value_milli = Column(BigInteger)  # objective in milli (Praezision)
    optimization_iterations = Column(Integer)
    optimization_seed = Column(BigInteger)  # H-222: 64-Bit-Seed (PG-Breite, Alembic b5e2c9d4a7f1)
    optimization_status = Column(String)  # 'converged' | 'converged_robustified' | 'diverged' | 'timeout' | 'fallback_house_matrix'
    # Phase 6: persistierte Stress-Auswertungen aus dem Solver (Phase 5.2),
    # JSON-serialisiertes dict[scenario_name, dict]. NULL bei house_matrix-Modus.
    # Damit kann das FE-Optimizer-Panel auch beim Reload (GET-Endpoint) die
    # Stress-Tabelle ohne erneuten Solver-Lauf rendern.
    stress_evaluations_json = Column(String)
    # Phase 6.2: persistierter Reasoning-Trace des Solvers (list[str] als JSON).
    # Nur die optimizer-spezifischen Zeilen werden gespeichert; die generischen
    # House-Matrix-Sätze und dynamischen Drift-Warnings werden im Read-Pfad
    # frisch berechnet. NULL bei house_matrix-Modus.
    optimizer_reasoning_json = Column(String)
    # V3 Sprint 2.1 (2026-05-09 / Plan §4.1): Verknuepfung zur optimizer_runs-
    # Zeile, die diese TA produziert hat. NULL bei house_matrix-Modus oder
    # bei shadow_stochastic (TA bleibt House-Matrix-basiert; der Run gehoert
    # nicht zur TA — nur stochastic-Modus aktualisiert die TA aus dem Solver).
    optimization_run_id = Column(String, ForeignKey("optimizer_runs.id"))
    # Stochastic Goal Engine Stage 5: persistierter Shadow-Vergleich fuer
    # Admin-/Compliance-Auswertung. Nur im shadow_stochastic-Modus befuellt.
    shadow_optimization_json = Column(String)
    # SIM-HORIZON-CONFIRM-001 (2026-10-17, Alembic e7b2c9d41f08): Berater-
    # Bestaetigung eines Alt-Horizonts. Seit SIM-HORIZON-FROM-RISK-PROFILE-001
    # (2026-10-18) gibt es keinen Berater-Horizont mehr -- die Spalten bleiben
    # (keine Down-Migration), werden aber weder geschrieben noch gelesen.
    sim_horizon_confirmed_at = Column(String)
    sim_horizon_confirmed_by = Column(String)
    # PENSION-TRANSFER-LEDGER-001 (2026-10-21, Alembic b8e4d2a7c913):
    # unveraenderlicher PensionTransferLedgerSnapshotV1 (kanonisches JSON).
    # NULL = keine externe Vorsorge im Run; die Referenz liegt gehasht in
    # effective_constraints_json (siehe services/pension_transfer_ledger_snapshot.py).
    pension_transfer_ledger_snapshot_json = Column(String)
    # OPTIMIZER-OBJECTIVE-EVIDENCE-PRECISION-001 (2026-10-24): gehashter,
    # an den Objective-Vertrag gebundener Goal-Driver-Snapshot
    # (services/allocation_evidence_replay.py). NULL = Bestand ohne Snapshot.
    goal_driver_evidence_json = Column(String)
    # GOAL-CALENDAR-HORIZON-PARITY-001 / ADR-1b (2026-10-25): beim Berechnen
    # gebundener Bewertungsstichtag (ISO-Datum). Reload, Staleness-Pruefung
    # und Report-Simulation lesen ihn statt der Wanduhr
    # (services/valuation_clock.py). NULL = Bestand vor ADR-1b.
    valuation_date = Column(String)
    # R-00d (H-307 Q4, Alembic e3c7a9d2f5b1): eingefrorener Fehlbetrag je Ziel
    # (core/goal_metric_contract.build_goal_shortfall_snapshot), gebunden wie
    # der Shadow-Container (Referenz in effective_constraints_json). App,
    # Reporting und PDF lesen ihn statt neu zu rechnen. NULL = kein Snapshot
    # (Bestand, manuelle Allokation, keine Ziele oder invalidiert).
    goal_shortfall_snapshot_json = Column(String)
    created_at = Column(String, nullable=False)
    updated_at = Column(String, nullable=False)
    deleted_at = Column(String)

    mandate = relationship("Mandate", back_populates="target_allocations")
    policy = relationship("OptimizerPolicy")
    optimization_run = relationship("OptimizerRun", foreign_keys=[optimization_run_id])


class OptimizerRun(Base):
    """V3 Sprint 2 (Plan §4.1): persistierter Audit-Trail aller Solver-Laufe.

    Im Gegensatz zur TargetAllocation, die nur den jeweils aktiven Stand
    haelt, sammelt diese Tabelle JEDEN Solver-Lauf — auch shadow_stochastic
    Laufe, die die TargetAllocation nicht ersetzen. Damit ist eine Advisory-Methodik-
    artige Risk-Engine-Historie moeglich (mehrere Runs, Seeds, Szenarien,
    Versionen).

    Persistenz-Trigger (siehe portfolio_engine._persist_optimizer_run):
    - 'shadow_stochastic'-Modus + Solver lief: ja
    - 'stochastic'-Modus + Solver lief: ja
    - 'house_matrix' / 'iterative': nein (Solver lief nicht)

    Verknuepfung optional zu target_allocation_id: bei stochastic-Modus
    zeigt sie auf die zugehoerige TA; bei shadow_stochastic ist sie NULL,
    weil die TA House-Matrix-basiert ist und nicht zum Run gehoert.
    """
    __tablename__ = "optimizer_runs"
    # H-226 B5f (AC-66): Mandant aus dem Eltern-Datensatz (core/mandate_evidence_tenant_boundary.py, PG002_TABLES).
    tenant_id = Column(String, index=True)

    id = Column(String, primary_key=True)
    mandate_id = Column(String, ForeignKey("mandates.id"), nullable=False)
    # use_alter=True bricht den Zyklus optimizer_runs <-> target_allocations
    # fuer SQLAlchemy DROP-Sortierung in Tests. Production-Lauf unbeeinflusst.
    target_allocation_id = Column(
        String, ForeignKey("target_allocations.id", use_alter=True, name="fk_optimizer_runs_target_allocation"),
    )
    run_at = Column(String, nullable=False)
    optimizer_mode = Column(String, nullable=False)  # 'shadow_stochastic' | 'stochastic'
    role = Column(String, nullable=False)  # 'shadow' | 'active'
    method = Column(String, nullable=False)  # 'stochastic' | 'fallback_house_matrix'
    status = Column(String, nullable=False)  # converged | converged_robustified | diverged | diverged_infeasible | fallback_house_matrix
    seed = Column(BigInteger, nullable=False)  # H-222: 64-Bit-Seed
    n_paths = Column(Integer, nullable=False, default=0)
    n_iterations = Column(Integer, nullable=False, default=0)
    n_starts_attempted = Column(Integer, nullable=False, default=0)
    objective_value_milli = Column(BigInteger)
    weights_bps_json = Column(String, nullable=False)  # {"equities":...,"bonds":...,...}
    constraint_violations_json = Column(String)  # JSON list[str]
    reasoning_json = Column(String)  # JSON list[str]
    stress_evaluations_json = Column(String)  # JSON dict
    restart_results_json = Column(String)  # JSON list[dict] with Stage-9 start diagnostics
    robustification_json = Column(String)  # JSON effective/rejected candidate audit envelope
    # OPTIMIZER-POST-SELECTION-CERTIFICATION-001 (2026-10-10): Anker der
    # UNABHAENGIGEN Validierungsstichprobe. `seed`/`n_paths` oben beschreiben
    # den Trainings-Cube, auf dem selektiert wurde; diese drei Spalten
    # beschreiben den davon getrennten Cube, auf dem der Gewinner
    # nachzertifiziert wurde.
    #
    # Bewusst nullable: NULL bedeutet "dieser Lauf wurde NIE unabhaengig
    # validiert" und ist damit vom validierten Lauf unterscheidbar. Vorher
    # existierte kein Feld, dessen NULL-heit das ausdruecken konnte -- ein
    # nicht validierter Lauf war von einem validierten nicht zu trennen.
    validation_seed = Column(BigInteger)  # H-222: 64-Bit-Seed
    validation_cube_hash = Column(String)
    validation_n_paths = Column(Integer)
    # OPTIMIZER-OBJECTIVE-CONTRACT-FREEZE-001 (2026-10-24): der eingefrorene
    # Objective-Vertrag des Laufs (Version, Hash, vollstaendiger Nachweis-
    # block). NULL = Bestand ohne Vertragsnachweis ("unverifiable").
    objective_contract_version = Column(String)
    objective_contract_hash = Column(String)
    objective_contract_json = Column(String)
    set_by = Column(String, ForeignKey("users.id"))
    created_at = Column(String, nullable=False)

    mandate = relationship("Mandate")
    target_allocation = relationship("TargetAllocation", foreign_keys=[target_allocation_id])


class CapitalMarketAssumption(Base):
    """Kapitalmarktannahmen (CMA) -- versioniert pro assumption_set_name.

    Roadmap #51 (CMA-Werte-Pflegeprozess, 2026-07-23): dokumentiert hier den
    Pflegeprozess fuer eine neue CMA-Version, damit Versionierung, Quelle/
    Datum-Dokumentation und die Konservativitaets-Maxime (Memory
    feedback_conservative_values: "immer der tiefere Wert bei Rendite-
    erwartungen", relevant fuer Ruhestandsgelder) nicht nur Konvention,
    sondern nachvollziehbar sind.

    Ablauf einer neuen CMA-Version (z.B. neues Quartals-CMA-Update):
      1. Vorherige aktuelle Zeile ermitteln (gleicher assumption_set_name,
         is_current=1, deleted_at IS NULL) -- siehe
         services/cma_import.py:diff_against_current / apply_cma_row fuer
         das etablierte Muster.
      2. Neue Zeile mit version = alte version + 1 anlegen, is_current=1.
         Die alte Zeile bekommt is_current=0 (NICHT geloescht -- Audit-Trail
         bleibt erhalten). valid_from = Datum, ab dem die neue Annahme in der
         Engine wirkt (scenario_inputs_from_cma liest nur is_current=1).
      3. Quelle/Datum dokumentieren (Roadmap #51 Kernforderung):
         - source: Herkunft der Zahlen, z.B. "Haus-CMA 2026Q3" oder bei
           manueller/konservativer Schaetzung "konservativ manuell".
         - source_date: ISO-Datum der zugrunde liegenden Publikation (kann
           von valid_from abweichen -- z.B. Research-Papier vom 2026-06-15,
           aber Inkraftsetzung im System erst valid_from=2026-07-01).
         - notes: Methodik-Anmerkungen (z.B. Abweichungen vom Original,
           angewandte konservative Abschlaege).
      4. VOR dem Speichern validate_cma_conservative(cma_new, cma_previous)
         aus services/cma_import.py aufrufen (dry-run-freundlich, blockiert
         NICHT): warnt fuer jedes *_return_bps-Feld, das in der neuen Version
         HOEHER (optimistischer) liegt als in der Vorgaenger-Version. Eine
         Warnung bedeutet nicht automatisch "falsch" -- der Berater/Admin
         kann bewusst abweichen (z.B. begruendete Neubewertung der
         Marktlage) -- aber die Abweichung von der Konservativitaets-Maxime
         muss sichtbar auffallen und im Zweifel per `notes` begruendet werden.
         Diese Funktion aendert NIE automatisch Werte, sie ist reines
         Warnsystem (kein hartes Gate).
      5. CSV-Import: services/cma_import.py:import_cma_csv() automatisiert
         Schritte 1-4 fuer Batch-Updates (mehrere Buckets pro Zeile).
    """

    __tablename__ = "capital_market_assumptions"
    # K-26 / PG-Paritaet (2026-12-20): hoechstens EINE aktuelle Version je
    # Annahmensatz-Name und Firma -- ux_cma_one_current (tenant_id IS NULL)
    # und ux_cma_one_current_tenant (tenant_id, Name). Bewusst NICHT hier
    # deklariert (Muster ux_goals_rank_active): PostgreSQL erhaelt sie ueber
    # Alembic a8c4e1f7d2b9, SQLite ueber database.py::
    # ensure_current_anchor_unique_indexes (beide bei jedem init_db).

    id = Column(String, primary_key=True)
    assumption_set_name = Column(String, nullable=False, default="Standard")
    version = Column(Integer, nullable=False, default=1)
    valid_from = Column(String, nullable=False)
    valid_until = Column(String)
    is_current = Column(Integer, nullable=False, default=1)
    bonds_chf_ig_return_bps = Column(Integer)
    bonds_chf_ig_vol_bps = Column(Integer)
    bonds_fx_hedged_return_bps = Column(Integer)
    bonds_fx_hedged_vol_bps = Column(Integer)
    bonds_hy_return_bps = Column(Integer)
    bonds_hy_vol_bps = Column(Integer)
    equity_ch_return_bps = Column(Integer)
    equity_ch_vol_bps = Column(Integer)
    equity_intl_return_bps = Column(Integer)
    equity_intl_vol_bps = Column(Integer)
    equity_em_return_bps = Column(Integer)
    equity_em_vol_bps = Column(Integer)
    real_estate_ch_return_bps = Column(Integer)
    real_estate_ch_vol_bps = Column(Integer)
    alternatives_gold_return_bps = Column(Integer)
    alternatives_gold_vol_bps = Column(Integer)
    liquidity_return_bps = Column(Integer)
    liquidity_vol_bps = Column(Integer)
    inflation_path_json = Column(String)
    correlation_matrix_json = Column(String)
    sub_asset_class_assumptions_json = Column(String)
    # Optimizer-Phase 1 (Spec 2026-05-05): Skewness und Excess-Kurtosis pro
    # Bucket. Default None bzw. 0 -> Cornish-Fisher faellt auf Normal zurueck
    # (backwards-compat, kein Verhaltens-Change ohne CMA-Daten). Werte in bps
    # (z.B. equities_skewness_bps=-5000 = -0.5 skew, excess_kurt_bps=25000 = 2.5).
    equities_skewness_bps = Column(Integer)
    equities_excess_kurt_bps = Column(Integer)
    bonds_skewness_bps = Column(Integer)
    bonds_excess_kurt_bps = Column(Integer)
    real_estate_skewness_bps = Column(Integer)
    real_estate_excess_kurt_bps = Column(Integer)
    alternatives_skewness_bps = Column(Integer)
    alternatives_excess_kurt_bps = Column(Integer)
    liquidity_skewness_bps = Column(Integer)
    liquidity_excess_kurt_bps = Column(Integer)
    # Sprint 6 Phase 2 (2026-05-17): Nelson-Siegel Yield-Curve fuer Bonds.
    # Wenn alle 4 Felder gesetzt (!= None): scenario_inputs_from_cma nutzt
    # die NS-Curve fuer Bond-Returns (yield_at(maturity)) statt der fixen
    # bonds_*_return_bps Werte. lambda_x100 = lambda * 100 (Integer-DB).
    # Beispiel ZH-CHF-Kurve 2024: beta0=400, beta1=-200, beta2=80, lambda=60 (=0.6).
    bonds_ns_beta0_bps = Column(Integer)
    bonds_ns_beta1_bps = Column(Integer)
    bonds_ns_beta2_bps = Column(Integer)
    bonds_ns_lambda_x100 = Column(Integer)
    # Sprint 7 (2026-05-17): KGV-Mean-Reversion fuer Equity-Returns.
    # Wenn alle 3 Felder gesetzt: scenario_inputs_from_cma addiert ein
    # KGV-MR-Adjustment auf equity_*_return_bps. Werte als Integer skaliert:
    # kgv_*_x10 = KGV * 10 (z.B. 220 = 22.0), alpha_x100 = alpha*100 (15 = 0.15).
    # Beispiel SPX 2026: kgv_current=220, kgv_fair=170, alpha=15.
    equity_kgv_current_x10 = Column(Integer)
    equity_kgv_fair_x10 = Column(Integer)
    equity_kgv_alpha_x100 = Column(Integer)
    # Sprint 8 (2026-05-17): Risikopraemien-Modell fuer RE + Alternatives.
    # Wenn gesetzt UND NS-Curve aktiv: re_return = NS.short_rate + premium.
    # Typische Werte: real_estate 150-250 bps, alternatives 200-400 bps.
    real_estate_risk_premium_bps = Column(Integer)
    alternatives_risk_premium_bps = Column(Integer)
    source = Column(String, default="Portfolio Management intern")
    # Roadmap #51 (2026-07-23): ISO-Datum der Quellpublikation (z.B. Datum des
    # zitierten CMA-Reports), NICHT identisch mit valid_from (= Inkraftsetzung
    # im System). NULL = nicht dokumentiert (Altbestand / manuelle Annahme
    # ohne explizites Publikationsdatum). Additive Spalte, siehe
    # database.py:ensure_runtime_columns() fuer die Migration auf Alt-DBs.
    source_date = Column(String)
    notes = Column(String)
    created_by = Column(String, ForeignKey("users.id"), nullable=False)
    created_at = Column(String, nullable=False)
    updated_at = Column(String, nullable=False)
    deleted_at = Column(String)
    # WP1 (Home-Bias/CMA-Parametrisierung pro Jurisdiktion, 2026-07-30):
    # Laender-Code fuer diese CMA-Zeile (z.B. "CH", "DE"). NULL = "CH"
    # (Backwards-Compat, gleiches Nullable-Pattern wie Mandate.jurisdiction
    # in models/mandates.py -- Code interpretiert NULL ueberall als "CH").
    # KEIN DB-Default (additive Migration in database.py::ensure_runtime_
    # columns() unterstuetzt nur int_default fuer TEXT-Spalten nicht).
    jurisdiction = Column(String)
    # Governance-Status DIESER Zeile (nicht der Jurisdiktion als Ganzes,
    # siehe models/jurisdiction.py::JurisdictionProfile.status fuer letzteres).
    # Erlaubte Werte (Validierung folgt in einem spaeteren Schema/Router-
    # Paket, hier nur die Spalte):
    #   "provisional"        -- keine/unsichere Daten
    #   "data_derived"        -- automatisch aus echten Marktdaten berechnet,
    #                            mit Quellenangabe (source_detail)
    #   "committee_approved" -- vom Investment Committee geprueft
    # NUR "committee_approved"-Zeilen duerfen (spaeteres Arbeitspaket) in
    # Kundendokumente einfliessen. NULL = nicht klassifiziert (kein DB-
    # Default fuer neue Inserts von aussen; Bestandszeilen werden per
    # idempotentem Backfill in database.py auf 'committee_approved' gesetzt,
    # weil sie bereits IC-freigegebene CH-Zahlen repraesentieren).
    status = Column(String)
    # Freitext/JSON zur Datenherkunft, z.B. "FRED-Serie DGS10 vom 2026-07-29,
    # Nelson-Siegel-Fit" -- Pflichtangabe (fachlich, nicht DB-erzwungen) fuer
    # status="data_derived".
    source_detail = Column(String)
    computed_at = Column(String)
    computed_by = Column(String)
    # Generische Home-Bias-Gegenstuecke zu equity_ch_*/bonds_chf_ig_*/
    # real_estate_ch_* fuer Nicht-CH-Jurisdiktionen. Die bestehenden CH-
    # Spalten oben bleiben UNVERAENDERT und werden weiterhin ausschliesslich
    # vom CH-Pfad gelesen -- diese neuen Spalten sind additiv und werden von
    # der Engine in diesem Arbeitspaket noch NICHT gelesen (spaeteres WP).
    equity_home_return_bps = Column(Integer)
    equity_home_vol_bps = Column(Integer)
    bonds_home_ig_return_bps = Column(Integer)
    bonds_home_ig_vol_bps = Column(Integer)
    real_estate_home_return_bps = Column(Integer)
    real_estate_home_vol_bps = Column(Integer)
    # 2026-07-31 (Tenant-Override, Entscheid Auftraggeber): NULL = firmenweite
    # CMA-Zeile fuer diese Jurisdiktion (Default). Gesetzt = eine einzelne
    # Verwaltung (Tenant) hat fuer diese Jurisdiktion eigene Kapitalmarkt-
    # annahmen hinterlegt, die Vorrang vor der firmenweiten Zeile haben --
    # gleiches Override-Prinzip wie ProductUniverseEntry (models/review.py),
    # nur fuer CMA-Zahlen statt Fonds. KEINE Aenderung am CH-Pfad: fuer
    # jurisdiction in (None, "CH") wird tenant_id von der Engine nicht
    # beruecksichtigt (siehe services/jurisdiction/resolve.py).
    tenant_id = Column(String, ForeignKey("tenants.id"))


class BuildingBlock(Base):
    __tablename__ = "building_blocks"

    id = Column(String, primary_key=True)
    policy_id = Column(String, ForeignKey("optimizer_policies.id"), nullable=False)
    asset_class = Column(String, nullable=False)
    sub_asset_class = Column(String, nullable=False)
    universe = Column(String, nullable=False, default="Standard")
    advisory = Column(Integer, nullable=False, default=1)
    risky_fraction_bps = Column(Integer, nullable=False)
    contribution_standard_bps = Column(Integer)
    contribution_alternative_bps = Column(Integer)
    is_active = Column(Integer, nullable=False, default=1)
    created_at = Column(String, nullable=False)
    updated_at = Column(String, nullable=False)
    # WP1 (Home-Bias/CMA-Parametrisierung pro Jurisdiktion, 2026-07-30):
    # NULL = "CH" (Backwards-Compat, gleiches Nullable-Pattern wie
    # Mandate.jurisdiction / CapitalMarketAssumption.jurisdiction).
    jurisdiction = Column(String)
    # 1 = dieser Baustein ist noch nicht IC-geprueft (analog zu
    # CapitalMarketAssumption.status="provisional", aber als einfaches
    # Boolean-Flag statt Tri-State, da BuildingBlock keine Kapitalmarkt-
    # Zahlen enthaelt). int-Default 0 ist zulaessig (INTEGER-Spalte).
    is_provisional = Column(Integer, nullable=False, default=0)
    # Semantischer Tag (z.B. "core", "satellite", "home_bias_overlay") --
    # reine Kennzeichnung, keine Logik in diesem Arbeitspaket.
    role = Column(String)

    policy = relationship("OptimizerPolicy", back_populates="building_blocks")


class HouseMatrix(Base):
    __tablename__ = "house_matrix"

    id = Column(String, primary_key=True)
    policy_id = Column(String, ForeignKey("optimizer_policies.id"), nullable=False)
    score_from = Column(Integer, nullable=False)
    score_to = Column(Integer, nullable=False)
    profile_name = Column(String, nullable=False)
    liq_min_bps = Column(Integer, nullable=False)
    liq_target_bps = Column(Integer, nullable=False)
    liq_max_bps = Column(Integer, nullable=False)
    bonds_min_bps = Column(Integer, nullable=False)
    bonds_target_bps = Column(Integer, nullable=False)
    bonds_max_bps = Column(Integer, nullable=False)
    equity_min_bps = Column(Integer, nullable=False)
    equity_target_bps = Column(Integer, nullable=False)
    equity_max_bps = Column(Integer, nullable=False)
    real_estate_min_bps = Column(Integer, nullable=False)
    real_estate_target_bps = Column(Integer, nullable=False)
    real_estate_max_bps = Column(Integer, nullable=False)
    alt_min_bps = Column(Integer, nullable=False)
    alt_target_bps = Column(Integer, nullable=False)
    alt_max_bps = Column(Integer, nullable=False)
    equity_minimum_bps = Column(Integer, nullable=False, default=0)
    max_risky_fraction_bps = Column(Integer, nullable=False)
    is_active = Column(Integer, nullable=False, default=1)
    created_at = Column(String, nullable=False)
    updated_at = Column(String, nullable=False)

    policy = relationship("OptimizerPolicy", back_populates="house_matrix_entries")


# ---------------------------------------------------------------------------
# H-206 S1/S2: freigegebene Referenzpakete der Risikoparameter.
#
# Ein Referenzpaket (Format ``ares-reference-package/1``, core/reference_package.py)
# traegt die IC-geschuetzten Risikoparameter einer Policy: Obergrenzen, House
# Matrix und Bausteine (Risikoanteil je Unterklasse). Die Kapitalmarktannahmen
# haben ihren eigenen Vier-Augen-Weg (CMA_POLICY, models/cma_policy.py).
#
# Lebenszyklus (services/optimizer_policy_lifecycle.py): DRAFT -> SUBMITTED ->
# RELEASED -> SUPERSEDED/REVOKED, Abzweige DRAFT/SUBMITTED -> REJECTED. Inhalt
# und Hash sind ab dem Import unveraenderlich (Trigger); die Freigabe verlangt
# eine andere Person als den Vorbereiter (CHECK + Dienstlogik). Jede
# Entscheidung steht append-only und hash-verkettet in
# ``reference_package_decisions``. Globale Referenzdaten ohne Tenant-Spalte wie
# ``optimizer_policies``, an die das Paket gebunden wird (Tier 1).
# ---------------------------------------------------------------------------
PACKAGE_STATUSES = ("DRAFT", "SUBMITTED", "RELEASED", "REJECTED", "REVOKED", "SUPERSEDED")
DECISION_KINDS = ("IMPORT", "SUBMIT", "APPROVE", "REJECT", "REVOKE", "SUPERSEDE")


class ReferencePackage(Base):
    __tablename__ = "reference_packages"
    __table_args__ = (
        UniqueConstraint("package_id", "package_version", name="uq_reference_packages_id_version"),
        UniqueConstraint("content_sha256", name="uq_reference_packages_content_sha256"),
        Index(
            "ux_reference_packages_one_released",
            "package_id",
            unique=True,
            sqlite_where=text("status = 'RELEASED'"),
            postgresql_where=text("status = 'RELEASED'"),
        ),
        CheckConstraint(
            "status IN ('DRAFT','SUBMITTED','RELEASED','REJECTED','REVOKED','SUPERSEDED')",
            name="ck_reference_packages_status",
        ),
        CheckConstraint(
            "length(content_sha256) = 64 AND ltrim(content_sha256, '0123456789abcdef') = ''",
            name="ck_reference_packages_hash_hex",
        ),
        CheckConstraint(
            "status NOT IN ('RELEASED','SUPERSEDED','REVOKED') OR (released_by IS NOT NULL "
            "AND released_at IS NOT NULL AND released_by <> prepared_by)",
            name="ck_reference_packages_four_eyes",
        ),
        CheckConstraint(
            "status <> 'REVOKED' OR (revoked_by IS NOT NULL AND revoked_at IS NOT NULL "
            "AND revocation_reason IS NOT NULL AND length(trim(revocation_reason)) >= 10)",
            name="ck_reference_packages_revocation",
        ),
        CheckConstraint(
            "status <> 'REJECTED' OR (rejected_by IS NOT NULL AND rejected_at IS NOT NULL "
            "AND rejection_reason IS NOT NULL AND length(trim(rejection_reason)) >= 10)",
            name="ck_reference_packages_rejection",
        ),
        # H-208 (C-H207-03): je Status genau die passenden Entscheidungsangaben;
        # alle zustandsfremden bleiben NULL (Textgleich: Alembic a7c3e9f1d2b4,
        # ares_schema.sql).
        CheckConstraint(
            REFERENCE_PACKAGE_STATE_CHECK,
            name="ck_reference_packages_state_fields",
        ),
    )

    id = Column(String, primary_key=True)
    package_id = Column(String, nullable=False)
    package_version = Column(Integer, nullable=False)
    format_version = Column(String, nullable=False)
    canonical_payload_json = Column(String, nullable=False)
    content_sha256 = Column(String(64), nullable=False)
    source_filename = Column(String)
    status = Column(String, nullable=False, default="DRAFT")
    prepared_by = Column(String, ForeignKey("users.id"), nullable=False)
    prepared_at = Column(String, nullable=False)
    submitted_by = Column(String, ForeignKey("users.id"))
    submitted_at = Column(String)
    released_by = Column(String, ForeignKey("users.id"))
    released_at = Column(String)
    rejected_by = Column(String, ForeignKey("users.id"))
    rejected_at = Column(String)
    rejection_reason = Column(String)
    revoked_by = Column(String, ForeignKey("users.id"))
    revoked_at = Column(String)
    revocation_reason = Column(String)
    superseded_at = Column(String)
    superseded_by_id = Column(String, ForeignKey("reference_packages.id"))
    materialized_policy_id = Column(String, ForeignKey("optimizer_policies.id"))
    created_at = Column(String, nullable=False)
    updated_at = Column(String, nullable=False)


class ReferencePackageDecision(Base):
    """Append-only Entscheidungskette; ``event_hash`` verkettet jede
    Entscheidung mit ihrer Vorgaengerin (``previous_event_hash``)."""

    __tablename__ = "reference_package_decisions"
    __table_args__ = (
        UniqueConstraint("seq", name="uq_reference_package_decisions_seq"),
        UniqueConstraint("event_hash", name="uq_reference_package_decisions_event_hash"),
        CheckConstraint(
            "decision IN ('IMPORT','SUBMIT','APPROVE','REJECT','REVOKE','SUPERSEDE')",
            name="ck_reference_package_decisions_kind",
        ),
    )

    id = Column(String, primary_key=True)
    seq = Column(Integer, nullable=False)
    package_row_id = Column(String, ForeignKey("reference_packages.id"), nullable=False)
    decision = Column(String, nullable=False)
    actor_id = Column(String, ForeignKey("users.id"), nullable=False)
    actor_role_snapshot = Column(String, nullable=False)
    decided_at = Column(String, nullable=False)
    reason = Column(String)
    package_hash = Column(String(64), nullable=False)
    previous_event_hash = Column(String(64))
    event_hash = Column(String(64), nullable=False)


for _trigger_ddl in REFERENCE_PACKAGE_SQLITE_TRIGGERS:
    event.listen(
        ReferencePackageDecision.__table__,
        "after_create",
        DDL(_trigger_ddl).execute_if(dialect="sqlite"),
    )
