PRAGMA foreign_keys = ON;
PRAGMA journal_mode = WAL;
PRAGMA encoding = 'UTF-8';
PRAGMA busy_timeout = 5000;
PRAGMA recursive_triggers = OFF;

-- ============================================================
-- ARES
-- Datenbankschema v4.0 — FINAL PRODUCTION
-- ============================================================
-- Changelog v4.0 (gegenüber v3.0):
--
-- KRITISCHE FIXES (GPT-Review):
--   · goals: Composite FK (linked_position_id, client_id) → wealth_positions
--   · goals: Trigger trg_goals_position_validate_insert/update hinzugefügt
--   · goals: CHECK verschärft — pro goal_type dürfen nur passende Felder gesetzt sein
--   · goals: goal_family/goal_type Konsistenz-CHECK (kein Drift)
--   · target_allocations: Composite FK based_on_assessment_id + mandate_id
--   · recommendation_runs: Composite FKs für assessment_id + target_allocation_id
--   · contract_documents: Composite FK supersedes_id + mandate_id
--   · advisory_log: FK document_id → contract_documents
--   · 15 fehlende Indexes auf FK-Kinder-Spalten ergänzt
--   · contract_documents: Signatur-CHECK verschärft
--   · risk_assessments: override_reason NOT NULL wenn overridden
--   · cashflows: 'abgeleitet' aus nature entfernt (konzeptionell unklar)
--   · recommendation_positions: asset_class entfernt (redundant zu products)
--
-- REGULATORISCHE ERGÄNZUNGEN (FIDLEG/FinSA):
--   · clients: client_classification, is_professional_opt_out
--   · NEW TABLE: client_opt_in_out (Opt-in/out-History)
--   · NEW TABLE: suitability_checks (FIDLEG-Nachweis pro Beratungssitzung)
--   · risk_assessments: override_client_confirmed, override_warning_delivered
--   · NEW TABLE: conflict_of_interest_disclosures
--   · NEW TABLE: adviser_registrations (Berater-Registereinträge in users)
-- ============================================================

-- ============================================================
-- 1. BENUTZER & BERATER-REGISTRIERUNG
-- ============================================================

CREATE TABLE IF NOT EXISTS users (
    id                  TEXT PRIMARY KEY,
    username            TEXT NOT NULL COLLATE NOCASE,
    password_hash       TEXT NOT NULL,
    full_name           TEXT NOT NULL,
    email               TEXT COLLATE NOCASE,
    role                TEXT NOT NULL DEFAULT 'advisor'
                        CHECK(role IN ('admin', 'advisor', 'readonly', 'super_admin', 'portfolio_management', 'client', 'compliance_reviewer')),
    is_active           INTEGER NOT NULL DEFAULT 1 CHECK(is_active IN (0,1)),
    last_login_at       TEXT,
    created_at          TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    updated_at          TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    deleted_at          TEXT,
    CHECK(email IS NULL OR instr(email, '@') > 1)
);

CREATE UNIQUE INDEX IF NOT EXISTS ux_users_username_active
    ON users(username) WHERE deleted_at IS NULL;
-- Codex H-287 («K-users-E-Mail»): KEIN globaler E-Mail-Index mehr. Die Adresse
-- ist je Firma eindeutig (ux_users_email_firm_active ueber tenant_id und die
-- normalisierte Adresse). tenant_id kommt erst nach diesem Bootstrap dazu;
-- der Index entsteht deshalb in core/db_integrity.py (SQLite,
-- nach dem Mandanten-Backfill) bzw. per Alembic a24e1f7c5b90 (PostgreSQL).

-- Berater-Registrierung (FIDLEG: Beraterregister, Ombudsstelle)
CREATE TABLE IF NOT EXISTS adviser_registrations (
    id                          TEXT PRIMARY KEY,
    user_id                     TEXT NOT NULL REFERENCES users(id) ON UPDATE CASCADE,
    -- Beraterregister
    register_body               TEXT NOT NULL DEFAULT 'FINMA Beraterregister',
    register_number             TEXT,
    register_status             TEXT NOT NULL DEFAULT 'Aktiv'
                                CHECK(register_status IN ('Aktiv','Suspendiert','Gelöscht','Ausstehend')),
    registered_at               TEXT,
    register_valid_until        TEXT,
    -- Ombudsstelle (FIDLEG Art. 74 ff.)
    ombudsman_body              TEXT,
    ombudsman_affiliated_since  TEXT,
    ombudsman_membership_number TEXT,
    -- Qualifikationen
    qualifications_json         TEXT CHECK(qualifications_json IS NULL OR json_valid(qualifications_json)),
    notes                       TEXT,
    created_at                  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    updated_at                  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    deleted_at                  TEXT
);
CREATE INDEX IF NOT EXISTS idx_adviser_reg_user ON adviser_registrations(user_id);

-- ============================================================
-- 2. KUNDEN (mit Klassifizierung)
-- ============================================================

CREATE TABLE IF NOT EXISTS clients (
    id                      TEXT PRIMARY KEY,
    client_number           TEXT NOT NULL,
    salutation              TEXT CHECK(salutation IN ('Herr','Frau','Divers')),
    first_name              TEXT NOT NULL,
    last_name               TEXT NOT NULL,
    date_of_birth           TEXT,
    investment_horizon_start TEXT,
    investment_horizon_end   TEXT,
    country_of_residence    TEXT NOT NULL DEFAULT 'CH' CHECK(length(country_of_residence) = 2),
    canton                  TEXT,
    civil_status            TEXT CHECK(civil_status IN (
                                'Ledig','Verheiratet','Eingetragene Partnerschaft',
                                'Geschieden','Verwitwet','Getrennt')),
    profession              TEXT,
    employer                TEXT,
    language                TEXT NOT NULL DEFAULT 'DE' CHECK(language IN ('DE','FR','IT','EN')),
    partner_salutation      TEXT CHECK(partner_salutation IN ('Herr','Frau','Divers')),
    partner_first_name      TEXT,
    partner_last_name       TEXT,
    partner_date_of_birth   TEXT,
    partner_profession      TEXT,
    household_type          TEXT NOT NULL DEFAULT 'Einzelperson'
                            CHECK(household_type IN ('Einzelperson','Paar','Familie')),
    -- FIDLEG Klassifizierung (Art. 4/5 FinSA)
    client_classification   TEXT NOT NULL DEFAULT 'Privatkunde'
                            CHECK(client_classification IN (
                                'Privatkunde',
                                'Professioneller Kunde',
                                'Institutioneller Kunde')),
    -- Opt-out: Professioneller Kunde wählt Privatkundenschutz (Art. 5 Abs. 6 FinSA)
    is_professional_opt_out INTEGER NOT NULL DEFAULT 0 CHECK(is_professional_opt_out IN (0,1)),
    -- Qualifizierter Anleger (KAG)
    is_qualified_investor   INTEGER NOT NULL DEFAULT 0 CHECK(is_qualified_investor IN (0,1)),
    -- Beratung
    advisor_id              TEXT NOT NULL REFERENCES users(id) ON UPDATE CASCADE,
    notes                   TEXT,
    created_at              TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    updated_at              TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    deleted_at              TEXT
);

CREATE UNIQUE INDEX IF NOT EXISTS ux_clients_number_active
    ON clients(client_number) WHERE deleted_at IS NULL;
CREATE INDEX IF NOT EXISTS idx_clients_advisor ON clients(advisor_id);
CREATE INDEX IF NOT EXISTS idx_clients_name ON clients(last_name, first_name);

-- Nationalitäten
CREATE TABLE IF NOT EXISTS client_nationalities (
    id              TEXT PRIMARY KEY,
    client_id       TEXT NOT NULL REFERENCES clients(id) ON UPDATE CASCADE,
    country_code    TEXT NOT NULL CHECK(length(country_code) = 2),
    is_primary      INTEGER NOT NULL DEFAULT 0 CHECK(is_primary IN (0,1)),
    created_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    UNIQUE(client_id, country_code)
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_nationality_one_primary
    ON client_nationalities(client_id) WHERE is_primary = 1;
CREATE INDEX IF NOT EXISTS idx_nationalities_client ON client_nationalities(client_id);

-- Opt-in / Opt-out History (FIDLEG Klassifizierungsänderungen)
CREATE TABLE IF NOT EXISTS client_opt_history (
    id                  TEXT PRIMARY KEY,
    client_id           TEXT NOT NULL REFERENCES clients(id) ON UPDATE CASCADE,
    event_type          TEXT NOT NULL CHECK(event_type IN (
                            'Klassifizierung initial',
                            'Opt-out zu Privatkunde',
                            'Opt-in zu Professionell',
                            'Qualifizierter Anleger bestätigt',
                            'Klassifizierung überprüft',
                            -- N-890-13 (H8): Bezeichnungen gemaess FIDLEG; die
                            -- beiden vertauschten Altwerte oben bleiben nur fuer
                            -- Bestandszeilen gueltig (API nimmt sie nicht mehr an).
                            'Opting-out zu Professionell',
                            'Opting-out zu Institutionell',
                            'Opting-in zu Privatkunde',
                            'Opting-in zu Professionell')),
    from_classification TEXT NOT NULL,
    to_classification   TEXT NOT NULL,
    client_requested    INTEGER NOT NULL DEFAULT 1 CHECK(client_requested IN (0,1)),
    documented_by       TEXT NOT NULL REFERENCES users(id) ON UPDATE CASCADE,
    documented_at       TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    document_id         TEXT,
    notes               TEXT,
    created_at          TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);
CREATE INDEX IF NOT EXISTS idx_opt_history_client ON client_opt_history(client_id);

-- ============================================================
-- 3. MANDATE
-- ============================================================

CREATE TABLE IF NOT EXISTS mandates (
    id                  TEXT PRIMARY KEY,
    client_id           TEXT NOT NULL REFERENCES clients(id) ON UPDATE CASCADE,
    mandate_number      TEXT NOT NULL,
    mandate_type        TEXT NOT NULL DEFAULT 'Anlageberatung'
                        CHECK(mandate_type IN (
                            'Vermögensverwaltung','Anlageberatung',
                            'Finanzplanung','Reporting only')),
    status              TEXT NOT NULL DEFAULT 'Aktiv'
                        CHECK(status IN ('Aktiv','Inaktiv','Archiviert')),
    base_currency       TEXT NOT NULL DEFAULT 'CHF' CHECK(length(base_currency) = 3),
    advisory_language   TEXT NOT NULL DEFAULT 'DE' CHECK(advisory_language IN ('DE','FR','IT','EN')),
    depot_bank          TEXT,
    depot_account_number TEXT,
    benchmark_fee_json  TEXT,
    opened_at           TEXT NOT NULL DEFAULT (date('now')),
    closed_at           TEXT,
    created_at          TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    updated_at          TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    deleted_at          TEXT,
    CHECK(closed_at IS NULL OR closed_at >= opened_at)
);

CREATE UNIQUE INDEX IF NOT EXISTS ux_mandates_number_active
    ON mandates(mandate_number) WHERE deleted_at IS NULL;
CREATE UNIQUE INDEX IF NOT EXISTS ux_mandates_id_client
    ON mandates(id, client_id);
CREATE INDEX IF NOT EXISTS idx_mandates_client ON mandates(client_id);
CREATE INDEX IF NOT EXISTS idx_mandates_status ON mandates(status);

-- ============================================================
-- 4. FIDLEG KENNTNISSE (historisiert)
-- ============================================================

CREATE TABLE IF NOT EXISTS client_knowledge (
    id                  TEXT PRIMARY KEY,
    client_id           TEXT NOT NULL REFERENCES clients(id) ON UPDATE CASCADE,
    version             INTEGER NOT NULL DEFAULT 1 CHECK(version >= 1),
    is_current          INTEGER NOT NULL DEFAULT 1 CHECK(is_current IN (0,1)),
    valid_from          TEXT NOT NULL DEFAULT (date('now')),
    valid_to            TEXT,
    supersedes_id       TEXT REFERENCES client_knowledge(id) ON UPDATE CASCADE,
    knowledge_level     TEXT NOT NULL DEFAULT 'Mittel'
                        CHECK(knowledge_level IN ('Keine','Gering','Mittel','Hoch')),
    exp_equities        TEXT NOT NULL DEFAULT 'Keine'
                        CHECK(exp_equities IN ('Keine','< 2 Jahre','2–5 Jahre','> 5 Jahre')),
    exp_bonds           TEXT NOT NULL DEFAULT 'Keine'
                        CHECK(exp_bonds IN ('Keine','< 2 Jahre','2–5 Jahre','> 5 Jahre')),
    exp_funds           TEXT NOT NULL DEFAULT 'Keine'
                        CHECK(exp_funds IN ('Keine','< 2 Jahre','2–5 Jahre','> 5 Jahre')),
    exp_derivatives     TEXT NOT NULL DEFAULT 'Keine'
                        CHECK(exp_derivatives IN ('Keine','< 2 Jahre','2–5 Jahre','> 5 Jahre')),
    exp_alternatives    TEXT NOT NULL DEFAULT 'Keine'
                        CHECK(exp_alternatives IN ('Keine','< 2 Jahre','2–5 Jahre','> 5 Jahre')),
    exp_structured      TEXT NOT NULL DEFAULT 'Keine'
                        CHECK(exp_structured IN ('Keine','< 2 Jahre','2–5 Jahre','> 5 Jahre')),
    confirmed_at        TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    confirmed_by        TEXT NOT NULL REFERENCES users(id) ON UPDATE CASCADE,
    next_review_at      TEXT,
    created_at          TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    updated_at          TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    deleted_at          TEXT,
    CHECK(valid_to IS NULL OR valid_to >= valid_from)
);

CREATE UNIQUE INDEX IF NOT EXISTS ux_knowledge_id_client ON client_knowledge(id, client_id);
CREATE UNIQUE INDEX IF NOT EXISTS ux_knowledge_one_current
    ON client_knowledge(client_id) WHERE is_current = 1 AND deleted_at IS NULL;
CREATE INDEX IF NOT EXISTS idx_knowledge_client ON client_knowledge(client_id, valid_from DESC);
CREATE INDEX IF NOT EXISTS idx_knowledge_confirmed_by ON client_knowledge(confirmed_by);

-- ============================================================
-- 5. RISIKOPROFILIERUNG (historisiert)
-- ============================================================

CREATE TABLE IF NOT EXISTS risk_assessments (
    id                          TEXT PRIMARY KEY,
    mandate_id                  TEXT NOT NULL REFERENCES mandates(id) ON UPDATE CASCADE,
    version                     INTEGER NOT NULL DEFAULT 1 CHECK(version >= 1),
    is_current                  INTEGER NOT NULL DEFAULT 1 CHECK(is_current IN (0,1)),
    valid_from                  TEXT NOT NULL DEFAULT (date('now')),
    valid_to                    TEXT,
    supersedes_id               TEXT,
    -- Risikofähigkeit
    q_income_points             INTEGER NOT NULL CHECK(q_income_points BETWEEN 0 AND 4),
    q_obligations_points        INTEGER NOT NULL CHECK(q_obligations_points BETWEEN 0 AND 4),
    q_savings_points            INTEGER NOT NULL CHECK(q_savings_points BETWEEN 0 AND 12),
    q_wealth_points             INTEGER NOT NULL CHECK(q_wealth_points BETWEEN 0 AND 12),
    risk_capacity_total         INTEGER NOT NULL CHECK(risk_capacity_total BETWEEN 0 AND 32),
    risk_capacity_profile       TEXT NOT NULL CHECK(risk_capacity_profile IN (
                                    'Risikoarm','Sicherheitsorientiert','Ausgewogen',
                                    'Wachstumsorientiert','Dynamisch')),
    investment_horizon_years    INTEGER NOT NULL CHECK(investment_horizon_years BETWEEN 0 AND 100),
    investment_horizon_label    TEXT NOT NULL CHECK(investment_horizon_label IN (
                                    'Bis 2 Jahre','2 bis 3 Jahre','4 bis 5 Jahre',
                                    '6 bis 7 Jahre','8 bis 11 Jahre','Mehr als 12 Jahre')),
    risk_capacity_score_x10     INTEGER NOT NULL CHECK(risk_capacity_score_x10 BETWEEN 0 AND 100),
    -- Risikobereitschaft
    q_investment_goal_points    INTEGER NOT NULL CHECK(q_investment_goal_points BETWEEN 1 AND 4),
    q_risk_preference_points    INTEGER NOT NULL CHECK(q_risk_preference_points BETWEEN 1 AND 4),
    q_risk_behavior_points      INTEGER NOT NULL CHECK(q_risk_behavior_points BETWEEN 1 AND 4),
    risk_willingness_total      INTEGER NOT NULL CHECK(risk_willingness_total BETWEEN 3 AND 12),
    -- RISK-PROFILE-SCHEMA-PARITY-001: Werte von risk_scoring.WILLINGNESS_SCORE_TO_PROFILE;
    -- 'Sicherheitsorientiert' bleibt fuer Bestandszeilen (Upgrade entfernt nie Werte).
    risk_willingness_profile    TEXT NOT NULL CHECK(risk_willingness_profile IN (
                                    'Kapitalschutz','Sicherheitsorientiert','Defensiv',
                                    'Ausgewogen','Wachstumsorientiert','Dynamisch','Aktien')),
    risk_willingness_score_x10  INTEGER NOT NULL CHECK(risk_willingness_score_x10 BETWEEN 0 AND 100),
    -- Gesamtergebnis
    final_score_x10             INTEGER NOT NULL CHECK(final_score_x10 BETWEEN 0 AND 100),
    final_profile               TEXT NOT NULL CHECK(final_profile IN (
                                    'Kapitalschutz','Defensiv','Ausgewogen',
                                    'Wachstumsorientiert','Dynamisch','Aktien')),
    -- Override (FIX v4: override_reason jetzt NOT NULL wenn overridden)
    is_overridden               INTEGER NOT NULL DEFAULT 0 CHECK(is_overridden IN (0,1)),
    override_score_x10          INTEGER CHECK(override_score_x10 BETWEEN 0 AND 100),
    override_profile            TEXT CHECK(override_profile IN (
                                    'Kapitalschutz','Defensiv','Ausgewogen',
                                    'Wachstumsorientiert','Dynamisch','Aktien')),
    override_by                 TEXT REFERENCES users(id) ON UPDATE CASCADE,
    override_at                 TEXT,
    override_reason             TEXT,
    -- NEU v4: FIDLEG Override-Compliance-Nachweis
    override_client_confirmed   INTEGER DEFAULT 0 CHECK(override_client_confirmed IN (0,1)),
    override_warning_delivered  INTEGER DEFAULT 0 CHECK(override_warning_delivered IN (0,1)),
    override_warning_document_id TEXT,
    -- RISK-OVERRIDE-WRITE-BOUNDARY-001 (2026-10-19): Pointer auf die aktuell
    -- wirksame append-only Decision (risk_override_decisions unten).
    override_decision_id        TEXT,
    override_decision_hash      TEXT,
    -- RISK-PROFILE-SIGNOFF-001 (2026-10-20): Pointer auf den aktuell gueltigen
    -- append-only RiskProfileSignoffV1 (risk_profile_signoffs unten) und der
    -- Signoff-Status ('signed' | 'signature_required' | 'legacy_unbound').
    signoff_id                  TEXT,
    signoff_hash                TEXT,
    signoff_status              TEXT,
    assessed_at                 TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    assessed_by                 TEXT NOT NULL REFERENCES users(id) ON UPDATE CASCADE,
    created_at                  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    updated_at                  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    deleted_at                  TEXT,
    -- Arithmetic integrity
    CHECK(valid_to IS NULL OR valid_to >= valid_from),
    CHECK(risk_capacity_total = q_income_points + q_obligations_points + q_savings_points + q_wealth_points),
    CHECK(risk_willingness_total = q_investment_goal_points + q_risk_preference_points + q_risk_behavior_points),
    -- Override: entweder vollständig oder gar nicht (inkl. reason jetzt pflicht)
    CHECK(
        (is_overridden = 0
         AND override_score_x10 IS NULL AND override_profile IS NULL
         AND override_by IS NULL AND override_at IS NULL AND override_reason IS NULL)
        OR
        (is_overridden = 1
         AND override_score_x10 IS NOT NULL AND override_profile IS NOT NULL
         AND override_by IS NOT NULL AND override_at IS NOT NULL AND override_reason IS NOT NULL)
    )
);

CREATE UNIQUE INDEX IF NOT EXISTS ux_risk_id_mandate ON risk_assessments(id, mandate_id);
CREATE UNIQUE INDEX IF NOT EXISTS ux_risk_one_current
    ON risk_assessments(mandate_id) WHERE is_current = 1 AND deleted_at IS NULL;
CREATE INDEX IF NOT EXISTS idx_risk_mandate ON risk_assessments(mandate_id, assessed_at DESC);
CREATE INDEX IF NOT EXISTS idx_risk_assessed_by ON risk_assessments(assessed_by);
CREATE INDEX IF NOT EXISTS idx_risk_override_by ON risk_assessments(override_by);

CREATE TABLE IF NOT EXISTS risk_assessment_answers (
    id                  TEXT PRIMARY KEY,
    assessment_id       TEXT NOT NULL REFERENCES risk_assessments(id) ON UPDATE CASCADE,
    question_number     INTEGER NOT NULL CHECK(question_number BETWEEN 1 AND 11),
    question_section    TEXT NOT NULL CHECK(question_section IN ('Kenntnisse & Erfahrungen','Risikofähigkeit','Risikobereitschaft')),
    answer_label        TEXT NOT NULL,
    answer_points       INTEGER NOT NULL,
    created_at          TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    UNIQUE(assessment_id, question_number)
);
CREATE INDEX IF NOT EXISTS idx_risk_answers ON risk_assessment_answers(assessment_id);

-- ===========================================================================
-- RISK-OVERRIDE-WRITE-BOUNDARY-001 Restbefund B (2026-10-19):
-- RiskOverrideDecisionV1 -- append-only, gehashter Nachweis JEDER Override-
-- Entscheidung (Basis, Anfrage, effektive Requirements, Regelversion).
-- KEIN updated_at, KEIN deleted_at; UPDATE/DELETE per Trigger verboten.
-- Wie audit_log KEIN FK auf risk_assessments/mandates: ein Foundation-/Demo-
-- Purge loescht Assessment und Mandat, die Decisions bleiben als Nachweis.
-- Identisch zu database.py::RISK_OVERRIDE_DECISION_SQLITE_TABLE_DDL.
-- ===========================================================================
CREATE TABLE IF NOT EXISTS risk_override_decisions (
    id                           TEXT PRIMARY KEY,
    schema_version               TEXT NOT NULL DEFAULT 'RiskOverrideDecisionV1',
    assessment_id                TEXT NOT NULL,  -- bewusst ohne FK (Muster audit_log, Purge-fest)
    mandate_id                   TEXT NOT NULL,  -- bewusst ohne FK (Muster audit_log, Purge-fest)
    client_id                    TEXT,
    tenant_id                    TEXT,  -- PG-002: aus mandates.tenant_id abgeleitet
    assessment_version           INTEGER NOT NULL,
    sequence_no                  INTEGER NOT NULL CHECK(sequence_no >= 1),
    previous_decision_id         TEXT,
    basis_final_score_x10        INTEGER NOT NULL,
    basis_final_profile          TEXT,
    basis_capacity_score_x10     INTEGER,
    basis_willingness_score_x10  INTEGER,
    requested_score_x10          INTEGER NOT NULL CHECK(requested_score_x10 BETWEEN 0 AND 100),
    requested_profile            TEXT NOT NULL,
    reason                       TEXT NOT NULL,
    client_confirmed             INTEGER NOT NULL DEFAULT 0 CHECK(client_confirmed IN (0,1)),
    warning_delivered            INTEGER NOT NULL DEFAULT 0 CHECK(warning_delivered IN (0,1)),
    warning_document_id          TEXT,
    required_client_confirmation INTEGER NOT NULL DEFAULT 0 CHECK(required_client_confirmation IN (0,1)),
    required_warning             INTEGER NOT NULL DEFAULT 0 CHECK(required_warning IN (0,1)),
    actor_id                     TEXT NOT NULL REFERENCES users(id),
    decided_at                   TEXT NOT NULL,
    rules_version                TEXT NOT NULL,
    decision_hash                TEXT NOT NULL,
    created_at                   TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_risk_override_decision_sequence
    ON risk_override_decisions(assessment_id, sequence_no);
CREATE INDEX IF NOT EXISTS ix_risk_override_decisions_mandate
    ON risk_override_decisions(mandate_id);
CREATE TRIGGER IF NOT EXISTS trg_risk_override_decisions_no_update
BEFORE UPDATE ON risk_override_decisions FOR EACH ROW
BEGIN SELECT RAISE(ABORT, 'risk_override_decisions is immutable'); END;
CREATE TRIGGER IF NOT EXISTS trg_risk_override_decisions_no_delete
BEFORE DELETE ON risk_override_decisions FOR EACH ROW
BEGIN SELECT RAISE(ABORT, 'risk_override_decisions is immutable'); END;

-- GOAL-REVISION-DECISION-001 (2026-10-21): append-only GoalRevisionDecisionV1,
-- einzige Quelle einer Herabstufung zum nachrangigen Wunschziel. Kein FK auf
-- goals/mandates (Purge-fest); DDL textgleich mit database.py.
CREATE TABLE IF NOT EXISTS goal_revision_decisions (
    id                            TEXT PRIMARY KEY,
    schema_version                TEXT NOT NULL DEFAULT 'GoalRevisionDecisionV1',
    goal_id                       TEXT NOT NULL,
    mandate_id                    TEXT NOT NULL,
    client_id                     TEXT,
    tenant_id                     TEXT,
    sequence_no                   INTEGER NOT NULL CHECK(sequence_no >= 1),
    previous_decision_id          TEXT,
    goal_snapshot_hash            TEXT NOT NULL,
    goal_snapshot_json            TEXT NOT NULL,
    previous_hardness             TEXT NOT NULL,
    new_status                    TEXT NOT NULL CHECK(new_status IN ('nachrangiges_wunschziel')),
    reason                        TEXT NOT NULL,
    evidence_status               TEXT NOT NULL,
    evidence_best_probability_bps INTEGER,
    evidence_wilson_upper_bps     INTEGER,
    evidence_tau_bps              INTEGER,
    evidence_engine_version       TEXT NOT NULL,
    evidence_allocation_id        TEXT,
    evidence_screening_cube_hash  TEXT,
    actor_id                      TEXT NOT NULL REFERENCES users(id),
    decided_at                    TEXT NOT NULL,
    rules_version                 TEXT NOT NULL,
    decision_hash                 TEXT NOT NULL,
    created_at                    TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_goal_revision_decision_sequence
    ON goal_revision_decisions(goal_id, sequence_no);
CREATE INDEX IF NOT EXISTS ix_goal_revision_decisions_mandate
    ON goal_revision_decisions(mandate_id);
CREATE TRIGGER IF NOT EXISTS trg_goal_revision_decisions_no_update
BEFORE UPDATE ON goal_revision_decisions FOR EACH ROW
BEGIN SELECT RAISE(ABORT, 'goal_revision_decisions is immutable'); END;
CREATE TRIGGER IF NOT EXISTS trg_goal_revision_decisions_no_delete
BEFORE DELETE ON goal_revision_decisions FOR EACH ROW
BEGIN SELECT RAISE(ABORT, 'goal_revision_decisions is immutable'); END;

-- ===========================================================================
-- RISK-CAPACITY-PLAUSIBILITY-001 Restbefund A (2026-10-20):
-- FinancialCoverageAttestationV1 -- append-only, gehashte Berater-Bestaetigung,
-- dass Einnahmen, Ausgaben und Verpflichtungen des Haushalts vollstaendig
-- erfasst sind (gebunden an den Cashflow-Fingerprint, Stichtag, Policy).
-- KEIN updated_at, KEIN deleted_at; UPDATE/DELETE per Trigger verboten.
-- Kein FK auf mandates/clients (Muster audit_log, Purge-fest).
-- Identisch zu database.py::FINANCIAL_COVERAGE_ATTESTATION_SQLITE_TABLE_DDL.
-- ===========================================================================
CREATE TABLE IF NOT EXISTS financial_coverage_attestations (
    id                          TEXT PRIMARY KEY,
    schema_version              TEXT NOT NULL DEFAULT 'FinancialCoverageAttestationV1',
    mandate_id                  TEXT NOT NULL,  -- bewusst ohne FK (Purge-fest)
    client_id                   TEXT NOT NULL,  -- bewusst ohne FK (Purge-fest)
    tenant_id                   TEXT,  -- H-226 B5f: aus dem Mandat abgeleitet
    household_persons_json      TEXT NOT NULL,
    household_person_count      INTEGER,
    income_complete             INTEGER NOT NULL CHECK(income_complete IN (0,1)),
    expenses_complete           INTEGER NOT NULL CHECK(expenses_complete IN (0,1)),
    obligations_complete        INTEGER NOT NULL CHECK(obligations_complete IN (0,1)),
    irregular_expenses_reviewed INTEGER NOT NULL CHECK(irregular_expenses_reviewed IN (0,1)),
    as_of_date                  TEXT NOT NULL,
    source                      TEXT NOT NULL,
    note                        TEXT,
    cashflow_fingerprint        TEXT NOT NULL,
    cashflow_row_count          INTEGER NOT NULL,
    actor_id                    TEXT NOT NULL REFERENCES users(id),
    attested_at                 TEXT NOT NULL,
    policy_version              TEXT NOT NULL,
    attestation_hash            TEXT NOT NULL,
    created_at                  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_financial_coverage_attestations_mandate
    ON financial_coverage_attestations(mandate_id, attested_at);
CREATE TRIGGER IF NOT EXISTS trg_financial_coverage_attestations_no_update
BEFORE UPDATE ON financial_coverage_attestations FOR EACH ROW
BEGIN SELECT RAISE(ABORT, 'financial_coverage_attestations is immutable'); END;
CREATE TRIGGER IF NOT EXISTS trg_financial_coverage_attestations_no_delete
BEFORE DELETE ON financial_coverage_attestations FOR EACH ROW
BEGIN SELECT RAISE(ABORT, 'financial_coverage_attestations is immutable'); END;

-- ===========================================================================
-- DEPOT-E2E-SNAPSHOT-001 / DEPOT-E2E-STRESS-001 Option 2: DepotSnapshotV1 --
-- append-only, hash-gebundener IST-Bestand (Positionen, Werte, Waehrung,
-- Stichtag, FX-Evidenz) als Basis des IST-Stress-Replays.
-- KEIN updated_at, KEIN deleted_at; UPDATE/DELETE per Trigger verboten.
-- Kein FK auf mandates/clients (Muster audit_log, Purge-fest).
-- Identisch zu database.py::DEPOT_SNAPSHOT_SQLITE_TABLE_DDL.
-- ===========================================================================
CREATE TABLE IF NOT EXISTS depot_snapshots (
    id              TEXT PRIMARY KEY,
    schema_version  TEXT NOT NULL DEFAULT 'DepotSnapshotV1',
    tenant_id       TEXT,
    mandate_id      TEXT NOT NULL,
    client_id       TEXT NOT NULL,
    as_of_date      TEXT NOT NULL,
    currency        TEXT NOT NULL,
    source          TEXT NOT NULL,
    snapshot_json   TEXT NOT NULL,
    snapshot_hash   TEXT NOT NULL,
    created_by      TEXT NOT NULL REFERENCES users(id),
    created_at      TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_depot_snapshots_mandate
    ON depot_snapshots(mandate_id, as_of_date);
CREATE INDEX IF NOT EXISTS ix_depot_snapshots_tenant_id
    ON depot_snapshots(tenant_id);
CREATE TRIGGER IF NOT EXISTS trg_depot_snapshots_no_update
BEFORE UPDATE ON depot_snapshots FOR EACH ROW
BEGIN SELECT RAISE(ABORT, 'depot_snapshots is immutable'); END;
CREATE TRIGGER IF NOT EXISTS trg_depot_snapshots_no_delete
BEFORE DELETE ON depot_snapshots FOR EACH ROW
BEGIN SELECT RAISE(ABORT, 'depot_snapshots is immutable'); END;

-- ===========================================================================
-- DEPOT-E2E-SNAPSHOT-001: DepotCheckAnalysisSnapshot -- append-only
-- Depot-Check-Ergebnis, gebunden an genau einen DepotSnapshotV1
-- (snapshot_id + snapshot_hash), mit Analyse-Version und Ergebnis-Hash.
-- KEIN updated_at, KEIN deleted_at; UPDATE/DELETE per Trigger verboten.
-- Kein FK auf mandates/clients/depot_snapshots (Purge-fest).
-- Identisch zu database.py::DEPOT_CHECK_ANALYSIS_SQLITE_TABLE_DDL.
-- ===========================================================================
CREATE TABLE IF NOT EXISTS depot_check_analysis_snapshots (
    id                  TEXT PRIMARY KEY,
    schema_version      TEXT NOT NULL DEFAULT 'DepotCheckAnalysisV1',
    tenant_id           TEXT,
    mandate_id          TEXT NOT NULL,
    client_id           TEXT NOT NULL,
    depot_snapshot_id   TEXT NOT NULL,
    depot_snapshot_hash TEXT NOT NULL,
    as_of_date          TEXT NOT NULL,
    analysis_json       TEXT NOT NULL,
    analysis_hash       TEXT NOT NULL,
    result_hash         TEXT NOT NULL,
    created_by          TEXT NOT NULL REFERENCES users(id),
    created_at          TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_depot_check_analysis_snapshots_mandate
    ON depot_check_analysis_snapshots(mandate_id, created_at);
CREATE INDEX IF NOT EXISTS ix_depot_check_analysis_snapshots_tenant_id
    ON depot_check_analysis_snapshots(tenant_id);
CREATE TRIGGER IF NOT EXISTS trg_depot_check_analysis_snapshots_no_update
BEFORE UPDATE ON depot_check_analysis_snapshots FOR EACH ROW
BEGIN SELECT RAISE(ABORT, 'depot_check_analysis_snapshots is immutable'); END;
CREATE TRIGGER IF NOT EXISTS trg_depot_check_analysis_snapshots_no_delete
BEFORE DELETE ON depot_check_analysis_snapshots FOR EACH ROW
BEGIN SELECT RAISE(ABORT, 'depot_check_analysis_snapshots is immutable'); END;

-- ===========================================================================
-- RISK-CAPACITY-EVALUATION-SNAPSHOT-001 (2026-10-26):
-- RiskCapacityPlausibilityEvaluationV1 -- append-only, gehashte Evidenz jeder
-- beim Speichern des Risikoprofils bzw. bei der Generierung gebundenen
-- Plausibilitaetspruefung der Risikofaehigkeit (Eingaben, Regelversion,
-- Ergebnis). KEIN updated_at, KEIN deleted_at; UPDATE/DELETE per Trigger
-- verboten. Kein FK auf mandates/risk_assessments (Purge-fest).
-- Identisch zu database.py::RISK_CAPACITY_EVALUATION_SQLITE_TABLE_DDL.
-- ===========================================================================
CREATE TABLE IF NOT EXISTS risk_capacity_plausibility_evaluations (
    id                 TEXT PRIMARY KEY,
    schema_version     TEXT NOT NULL DEFAULT 'RiskCapacityPlausibilityEvaluationV1',
    tenant_id          TEXT,
    mandate_id         TEXT NOT NULL,  -- bewusst ohne FK (Purge-fest)
    client_id          TEXT,           -- bewusst ohne FK (Purge-fest)
    assessment_id      TEXT,           -- bewusst ohne FK (Purge-fest)
    binding_context    TEXT NOT NULL CHECK(binding_context IN ('risk_assessment_saved','allocation_generated')),
    binding_record_id  TEXT NOT NULL,
    as_of_date         TEXT NOT NULL,
    rules_version      TEXT NOT NULL,
    status             TEXT NOT NULL,
    inputs_json        TEXT,
    inputs_hash        TEXT,
    result_json        TEXT NOT NULL,
    evaluation_hash    TEXT,
    actor_id           TEXT NOT NULL REFERENCES users(id),
    evaluated_at       TEXT NOT NULL,
    snapshot_hash      TEXT NOT NULL,
    created_at         TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_risk_capacity_plausibility_evaluations_mandate
    ON risk_capacity_plausibility_evaluations(mandate_id, evaluated_at);
CREATE INDEX IF NOT EXISTS ix_risk_capacity_plausibility_evaluations_tenant_id
    ON risk_capacity_plausibility_evaluations(tenant_id);
CREATE TRIGGER IF NOT EXISTS trg_risk_capacity_plausibility_evaluations_no_update
BEFORE UPDATE ON risk_capacity_plausibility_evaluations FOR EACH ROW
BEGIN SELECT RAISE(ABORT, 'risk_capacity_plausibility_evaluations is immutable'); END;
CREATE TRIGGER IF NOT EXISTS trg_risk_capacity_plausibility_evaluations_no_delete
BEFORE DELETE ON risk_capacity_plausibility_evaluations FOR EACH ROW
BEGIN SELECT RAISE(ABORT, 'risk_capacity_plausibility_evaluations is immutable'); END;

-- ===========================================================================
-- E1 Nachhaltigkeitspraeferenzen (Dok. 106, 2026-11-07):
-- InvestmentPreferenceDecisionV1 -- append-only Versionen je Mandat
-- (database.py::INVESTMENT_PREFERENCE_DECISION_SQLITE_TABLE_DDL, textgleich).
-- ===========================================================================
CREATE TABLE IF NOT EXISTS investment_preference_decisions (
    id                        TEXT PRIMARY KEY,
    schema_version            TEXT NOT NULL DEFAULT 'InvestmentPreferenceDecisionV1',
    tenant_id                 TEXT,
    mandate_id                TEXT NOT NULL,
    client_id                 TEXT,
    sequence_no               INTEGER NOT NULL CHECK(sequence_no >= 1),
    supersedes_id             TEXT,
    questionnaire_version     TEXT NOT NULL,
    definition_hash           TEXT NOT NULL,
    derivation_version        TEXT NOT NULL,
    response_status           TEXT NOT NULL CHECK(response_status IN ('answered','declined')),
    esg_relevance             TEXT CHECK(esg_relevance IS NULL OR esg_relevance IN ('yes','not_relevant')),
    esg_characteristic        TEXT CHECK(esg_characteristic IS NULL OR esg_characteristic IN ('sdg_alignment','esg_factors','no_specific')),
    exclusions_json           TEXT NOT NULL,
    preference_waived         INTEGER NOT NULL CHECK(preference_waived IN (0,1)),
    waiver_reason_sealed      TEXT,
    profile_code              TEXT NOT NULL CHECK(profile_code IN ('no_preference','sdg_goals','esg_factors','unspecified','declined')),
    information_acknowledged  INTEGER NOT NULL CHECK(information_acknowledged IN (0,1)),
    client_confirmed          INTEGER NOT NULL CHECK(client_confirmed IN (0,1)),
    capture_channel           TEXT NOT NULL CHECK(capture_channel IN ('in_person','phone','video','written')),
    mandate_type_at_capture   TEXT,
    review_policy_version     TEXT NOT NULL,
    review_policy_months      INTEGER NOT NULL,
    review_due_on             TEXT NOT NULL,
    captured_by               TEXT NOT NULL REFERENCES users(id),
    captured_at               TEXT NOT NULL,
    decision_hash             TEXT NOT NULL,
    created_at                TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_investment_preference_decisions_sequence
    ON investment_preference_decisions(mandate_id, sequence_no);
CREATE INDEX IF NOT EXISTS ix_investment_preference_decisions_tenant_id
    ON investment_preference_decisions(tenant_id);
CREATE TRIGGER IF NOT EXISTS trg_investment_preference_decisions_no_update
BEFORE UPDATE ON investment_preference_decisions FOR EACH ROW
BEGIN SELECT RAISE(ABORT, 'investment_preference_decisions is immutable'); END;
CREATE TRIGGER IF NOT EXISTS trg_investment_preference_decisions_no_delete
BEFORE DELETE ON investment_preference_decisions FOR EACH ROW
BEGIN SELECT RAISE(ABORT, 'investment_preference_decisions is immutable'); END;

-- ===========================================================================
-- RISK-PROFILE-SIGNOFF-001 (Codex-Closure-Review zu PR #657, 2026-10-20):
-- RiskProfileSignoffV1 -- append-only, gehashter Nachweis JEDER Signatur des
-- Risikoprofils, gebunden an Assessment-Version, wirksames Profil/Score und
-- die verifizierte Override-Decision (oder ausdruecklich 'no_override').
-- UPDATE/DELETE per Trigger verboten; wie audit_log KEIN FK auf
-- risk_assessments/mandates (Purge-fest).
-- Identisch zu database.py::RISK_PROFILE_SIGNOFF_SQLITE_TABLE_DDL.
-- ===========================================================================
CREATE TABLE IF NOT EXISTS risk_profile_signoffs (
    id                     TEXT PRIMARY KEY,
    schema_version         TEXT NOT NULL DEFAULT 'RiskProfileSignoffV1',
    assessment_id          TEXT NOT NULL,
    mandate_id             TEXT NOT NULL,
    client_id              TEXT,
    tenant_id              TEXT,  -- PG-002: aus mandates.tenant_id abgeleitet
    assessment_version     INTEGER NOT NULL,
    sequence_no            INTEGER NOT NULL CHECK(sequence_no >= 1),
    previous_signoff_id    TEXT,
    effective_score_x10    INTEGER NOT NULL CHECK(effective_score_x10 BETWEEN 0 AND 100),
    effective_profile      TEXT NOT NULL,
    final_score_x10        INTEGER NOT NULL,
    final_profile          TEXT,
    is_overridden          INTEGER NOT NULL DEFAULT 0 CHECK(is_overridden IN (0,1)),
    override_binding       TEXT NOT NULL CHECK(override_binding IN ('decision','no_override')),
    override_decision_id   TEXT,
    override_decision_hash TEXT,
    override_rules_version TEXT,
    assessment_input_hash  TEXT NOT NULL,
    document_id            TEXT,
    document_hash          TEXT,
    method                 TEXT NOT NULL CHECK(method IN ('advisor_recorded','portal')),
    evidence_level         TEXT NOT NULL CHECK(evidence_level IN ('advisor_attested','client_portal')),
    actor_id               TEXT NOT NULL REFERENCES users(id),
    actor_role             TEXT,
    note                   TEXT,
    signed_at              TEXT NOT NULL,
    rules_version          TEXT NOT NULL,
    signoff_hash           TEXT NOT NULL,
    created_at             TEXT NOT NULL,
    CHECK((override_binding = 'decision' AND override_decision_id IS NOT NULL AND override_decision_hash IS NOT NULL)
          OR (override_binding = 'no_override' AND override_decision_id IS NULL AND override_decision_hash IS NULL))
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_risk_profile_signoff_sequence
    ON risk_profile_signoffs(assessment_id, sequence_no);
CREATE INDEX IF NOT EXISTS ix_risk_profile_signoffs_mandate
    ON risk_profile_signoffs(mandate_id);
CREATE TRIGGER IF NOT EXISTS trg_risk_profile_signoffs_no_update
BEFORE UPDATE ON risk_profile_signoffs FOR EACH ROW
BEGIN SELECT RAISE(ABORT, 'risk_profile_signoffs is immutable'); END;
CREATE TRIGGER IF NOT EXISTS trg_risk_profile_signoffs_no_delete
BEFORE DELETE ON risk_profile_signoffs FOR EACH ROW
BEGIN SELECT RAISE(ABORT, 'risk_profile_signoffs is immutable'); END;

-- ===========================================================================
-- SIGN-001 (2026-10-27): Vor-Ort-Signatur mit kundeneigenem Faktor --
-- append-only Ereignisjournal (Zustandsmaschine), dokumentgebundene
-- Kunden-Challenges (nur HMAC des Codes) und Evidence-Paket je Signatur.
-- UPDATE/DELETE per Trigger verboten; kein FK auf mandates/clients (Purge-fest).
-- Identisch zu models/onsite_signature.py und Alembic a9e3c5d7f1b2.
-- ===========================================================================
CREATE TABLE IF NOT EXISTS onsite_signature_events (
    id VARCHAR NOT NULL,
    schema_version VARCHAR NOT NULL,
    tenant_id VARCHAR,
    transaction_id VARCHAR NOT NULL,
    sequence_no INTEGER NOT NULL,
    event_type VARCHAR NOT NULL,
    state VARCHAR NOT NULL,
    mandate_id VARCHAR NOT NULL,
    client_id VARCHAR NOT NULL,
    document_id VARCHAR NOT NULL,
    document_hash VARCHAR(64) NOT NULL,
    challenge_id VARCHAR,
    reason_code VARCHAR,
    payload_json VARCHAR NOT NULL,
    actor_id VARCHAR NOT NULL,
    actor_role VARCHAR NOT NULL,
    occurred_at VARCHAR NOT NULL,
    time_source VARCHAR NOT NULL,
    previous_event_hash VARCHAR(64),
    event_hash VARCHAR(64) NOT NULL,
    created_at VARCHAR NOT NULL,
    PRIMARY KEY (id),
    FOREIGN KEY(actor_id) REFERENCES users (id)
);
CREATE INDEX IF NOT EXISTS ix_onsite_signature_events_document ON onsite_signature_events (document_id);
CREATE INDEX IF NOT EXISTS ix_onsite_signature_events_mandate ON onsite_signature_events (mandate_id);
CREATE UNIQUE INDEX IF NOT EXISTS ux_onsite_signature_events_challenge_use ON onsite_signature_events (challenge_id) WHERE challenge_id IS NOT NULL AND event_type IN ('FACTOR_VERIFIED','FACTOR_REJECTED');
CREATE UNIQUE INDEX IF NOT EXISTS ux_onsite_signature_events_sequence ON onsite_signature_events (transaction_id, sequence_no);
CREATE INDEX IF NOT EXISTS ix_onsite_signature_events_tenant_id ON onsite_signature_events (tenant_id);
CREATE TRIGGER IF NOT EXISTS trg_onsite_signature_events_no_update BEFORE UPDATE ON onsite_signature_events FOR EACH ROW
BEGIN SELECT RAISE(ABORT, 'onsite_signature_events is immutable'); END;
CREATE TRIGGER IF NOT EXISTS trg_onsite_signature_events_no_delete BEFORE DELETE ON onsite_signature_events FOR EACH ROW
BEGIN SELECT RAISE(ABORT, 'onsite_signature_events is immutable'); END;
CREATE TABLE IF NOT EXISTS onsite_signature_challenges (
    id VARCHAR NOT NULL,
    schema_version VARCHAR NOT NULL,
    tenant_id VARCHAR,
    transaction_id VARCHAR NOT NULL,
    mandate_id VARCHAR NOT NULL,
    client_id VARCHAR NOT NULL,
    document_hash VARCHAR(64) NOT NULL,
    purpose VARCHAR NOT NULL,
    nonce VARCHAR NOT NULL,
    issued_at VARCHAR NOT NULL,
    expires_at VARCHAR NOT NULL,
    delivery_channel VARCHAR NOT NULL,
    code_salt VARCHAR NOT NULL,
    code_hmac VARCHAR(64) NOT NULL,
    binding_hash VARCHAR(64) NOT NULL,
    policy_version VARCHAR NOT NULL,
    actor_id VARCHAR NOT NULL,
    created_at VARCHAR NOT NULL,
    PRIMARY KEY (id),
    FOREIGN KEY(actor_id) REFERENCES users (id)
);
CREATE INDEX IF NOT EXISTS ix_onsite_signature_challenges_transaction ON onsite_signature_challenges (transaction_id);
CREATE INDEX IF NOT EXISTS ix_onsite_signature_challenges_tenant_id ON onsite_signature_challenges (tenant_id);
CREATE TRIGGER IF NOT EXISTS trg_onsite_signature_challenges_no_update BEFORE UPDATE ON onsite_signature_challenges FOR EACH ROW
BEGIN SELECT RAISE(ABORT, 'onsite_signature_challenges is immutable'); END;
CREATE TRIGGER IF NOT EXISTS trg_onsite_signature_challenges_no_delete BEFORE DELETE ON onsite_signature_challenges FOR EACH ROW
BEGIN SELECT RAISE(ABORT, 'onsite_signature_challenges is immutable'); END;
CREATE TABLE IF NOT EXISTS onsite_signature_evidence (
    id VARCHAR NOT NULL,
    schema_version VARCHAR NOT NULL,
    tenant_id VARCHAR,
    transaction_id VARCHAR NOT NULL,
    mandate_id VARCHAR NOT NULL,
    client_id VARCHAR NOT NULL,
    document_id VARCHAR NOT NULL,
    document_type VARCHAR NOT NULL,
    document_version INTEGER NOT NULL,
    document_content_hash VARCHAR NOT NULL,
    template_version VARCHAR,
    document_class VARCHAR NOT NULL,
    policy_version VARCHAR NOT NULL,
    language VARCHAR NOT NULL,
    displayed_document_hash VARCHAR(64) NOT NULL,
    final_document_hash VARCHAR(64) NOT NULL,
    signer_role VARCHAR NOT NULL,
    consent_text_version VARCHAR NOT NULL,
    consent_text_hash VARCHAR(64) NOT NULL,
    signed_at VARCHAR NOT NULL,
    time_source VARCHAR NOT NULL,
    timezone VARCHAR NOT NULL,
    identity_check_result VARCHAR NOT NULL,
    identity_check_method VARCHAR NOT NULL,
    id_document_kind VARCHAR NOT NULL,
    id_document_country VARCHAR NOT NULL,
    id_document_valid INTEGER NOT NULL,
    customer_factor_kind VARCHAR NOT NULL,
    customer_factor_challenge_id VARCHAR NOT NULL,
    customer_factor_binding_hash VARCHAR(64) NOT NULL,
    customer_factor_channel VARCHAR NOT NULL,
    customer_factor_verified_at VARCHAR NOT NULL,
    customer_factor_actor_id VARCHAR NOT NULL,
    advisor_id VARCHAR NOT NULL,
    advisor_auth_method VARCHAR NOT NULL,
    witness_statement_version VARCHAR NOT NULL,
    witness_statement_hash VARCHAR(64) NOT NULL,
    device_app_version VARCHAR NOT NULL,
    qes_provider VARCHAR,
    qes_receipt_hash VARCHAR(64),
    qes_certificate_chain_hash VARCHAR(64),
    qes_timestamp VARCHAR,
    qes_validation_result VARCHAR,
    signed_event_hash VARCHAR(64) NOT NULL,
    evidence_hash VARCHAR(64) NOT NULL,
    created_at VARCHAR NOT NULL,
    PRIMARY KEY (id),
    FOREIGN KEY(advisor_id) REFERENCES users (id)
);
CREATE INDEX IF NOT EXISTS ix_onsite_signature_evidence_mandate ON onsite_signature_evidence (mandate_id);
CREATE UNIQUE INDEX IF NOT EXISTS ux_onsite_signature_evidence_transaction ON onsite_signature_evidence (transaction_id);
CREATE INDEX IF NOT EXISTS ix_onsite_signature_evidence_tenant_id ON onsite_signature_evidence (tenant_id);
CREATE TRIGGER IF NOT EXISTS trg_onsite_signature_evidence_no_update BEFORE UPDATE ON onsite_signature_evidence FOR EACH ROW
BEGIN SELECT RAISE(ABORT, 'onsite_signature_evidence is immutable'); END;
CREATE TRIGGER IF NOT EXISTS trg_onsite_signature_evidence_no_delete BEFORE DELETE ON onsite_signature_evidence FOR EACH ROW
BEGIN SELECT RAISE(ABORT, 'onsite_signature_evidence is immutable'); END;

-- ===========================================================================
-- DSG-ERASURE-APPEND-ONLY-001 (2026-10-21): Kundenschluessel fuer das
-- Crypto-Shredding der Freitexte in append-only Evidence-Tabellen
-- (services/pii_vault.py). Shred-only: der Trigger erlaubt nur das
-- Vernichten (key_material -> NULL + shredded_at), kein Ersetzen/Wieder-
-- beleben, kein DELETE (Tombstone bleibt als Nachweis). Kein FK auf clients.
-- Identisch zu database.py::CLIENT_PII_KEYS_SQLITE_TABLE_DDL/_TRIGGERS.
-- ===========================================================================
CREATE TABLE IF NOT EXISTS client_pii_keys (
    client_id     TEXT PRIMARY KEY,
    key_id        TEXT NOT NULL UNIQUE,
    key_material  TEXT,
    created_at    TEXT NOT NULL,
    shredded_at   TEXT,
    tenant_id     TEXT,
    CHECK ((key_material IS NULL) = (shredded_at IS NOT NULL))
);
CREATE TRIGGER IF NOT EXISTS trg_client_pii_keys_shred_only
BEFORE UPDATE ON client_pii_keys FOR EACH ROW
WHEN NEW.client_id IS NOT OLD.client_id OR NEW.key_id IS NOT OLD.key_id
OR (NEW.key_material IS NOT NULL AND NEW.key_material IS NOT OLD.key_material)
OR (OLD.shredded_at IS NOT NULL AND NEW.shredded_at IS NOT OLD.shredded_at)
BEGIN SELECT RAISE(ABORT, 'client_pii_keys is shred-only'); END;
CREATE TRIGGER IF NOT EXISTS trg_client_pii_keys_no_delete
BEFORE DELETE ON client_pii_keys FOR EACH ROW
BEGIN SELECT RAISE(ABORT, 'client_pii_keys is shred-only'); END;

-- ============================================================
-- 6. SUITABILITY CHECKS — NEU v4
-- Pro Beratungssitzung / Empfehlung: FIDLEG Eignungs-/Angemessenheitsnachweis
-- ============================================================

CREATE TABLE IF NOT EXISTS suitability_checks (
    id                          TEXT PRIMARY KEY,
    mandate_id                  TEXT NOT NULL,
    client_id                   TEXT NOT NULL,
    -- Verknüpfung mit Beratungssitzung
    recommendation_run_id       TEXT,
    advisory_log_id             TEXT,
    -- Welche Pflicht gilt? (FIDLEG Art. 12/13)
    duty_type                   TEXT NOT NULL CHECK(duty_type IN (
                                    'Eignungsprüfung',
                                    'Angemessenheitsprüfung',
                                    'Keine Prüfung')),
    -- Grundlage der Prüfung
    knowledge_assessment_id     TEXT,
    risk_assessment_id          TEXT,
    -- Ergebnis
    result                      TEXT NOT NULL CHECK(result IN (
                                    'Geeignet',
                                    'Nicht geeignet',
                                    'Angemessen',
                                    'Nicht angemessen',
                                    'Unvollständige Information',
                                    'Geeignet mit Einschränkung')),
    result_notes                TEXT,
    -- Fehlende Informationen (wenn result = 'Unvollständige Information')
    missing_information_json    TEXT CHECK(missing_information_json IS NULL OR json_valid(missing_information_json)),
    -- Wenn Ergebnis negativ aber Kunde will trotzdem
    client_proceeding_despite   INTEGER NOT NULL DEFAULT 0 CHECK(client_proceeding_despite IN (0,1)),
    warning_delivered           INTEGER NOT NULL DEFAULT 0 CHECK(warning_delivered IN (0,1)),
    warning_delivered_at        TEXT,
    client_acknowledged         INTEGER NOT NULL DEFAULT 0 CHECK(client_acknowledged IN (0,1)),
    client_acknowledged_at      TEXT,
    -- Unterschrift / Dokumentation
    document_id                 TEXT,
    checked_by                  TEXT NOT NULL REFERENCES users(id) ON UPDATE CASCADE,
    checked_at                  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    created_at                  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    updated_at                  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    FOREIGN KEY (mandate_id, client_id) REFERENCES mandates(id, client_id) ON UPDATE CASCADE,
    CHECK(
        (client_proceeding_despite = 0)
        OR (client_proceeding_despite = 1 AND warning_delivered = 1)
    ),
    CHECK(
        (warning_delivered = 0 AND warning_delivered_at IS NULL)
        OR (warning_delivered = 1 AND warning_delivered_at IS NOT NULL)
    )
);

CREATE INDEX IF NOT EXISTS idx_suitability_mandate ON suitability_checks(mandate_id);
CREATE INDEX IF NOT EXISTS idx_suitability_client ON suitability_checks(client_id);
CREATE INDEX IF NOT EXISTS idx_suitability_checked_by ON suitability_checks(checked_by);

-- ============================================================
-- 7. INTERESSENKONFLIKTE & INDUCEMENTS — NEU v4
-- ============================================================

CREATE TABLE IF NOT EXISTS conflict_of_interest_disclosures (
    id                          TEXT PRIMARY KEY,
    mandate_id                  TEXT NOT NULL REFERENCES mandates(id) ON UPDATE CASCADE,
    -- Art des Interessenkonflikts
    conflict_type               TEXT NOT NULL CHECK(conflict_type IN (
                                    'Retrozession / Inducement',
                                    'Eigenhandel / Eigenbestand',
                                    'Konzernverbindung',
                                    'Persönliches Interesse Berater',
                                    'Sonstiger Interessenkonflikt')),
    description                 TEXT NOT NULL,
    -- Retrozession / Inducement Details
    inducement_provider         TEXT,
    inducement_amount_rappen    INTEGER,
    inducement_frequency        TEXT CHECK(inducement_frequency IN ('einmalig','jährlich','laufend')),
    -- Offenlegung
    disclosed_to_client         INTEGER NOT NULL DEFAULT 0 CHECK(disclosed_to_client IN (0,1)),
    disclosed_at                TEXT,
    client_acknowledged         INTEGER NOT NULL DEFAULT 0 CHECK(client_acknowledged IN (0,1)),
    client_acknowledged_at      TEXT,
    -- Behandlung
    mitigation_action           TEXT CHECK(mitigation_action IN (
                                    'Weitergabe an Kunden',
                                    'Ablehnung',
                                    'Offenlegung ohne Mitigation',
                                    'Strukturelle Massnahme')),
    -- Dokumentation
    document_id                 TEXT,
    disclosed_by                TEXT NOT NULL REFERENCES users(id) ON UPDATE CASCADE,
    created_at                  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    updated_at                  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    deleted_at                  TEXT,
    CHECK(
        (disclosed_to_client = 0 AND disclosed_at IS NULL)
        OR (disclosed_to_client = 1 AND disclosed_at IS NOT NULL)
    )
);

CREATE INDEX IF NOT EXISTS idx_coi_mandate ON conflict_of_interest_disclosures(mandate_id);
CREATE INDEX IF NOT EXISTS idx_coi_disclosed_by ON conflict_of_interest_disclosures(disclosed_by);

-- ============================================================
-- 8. ANLAGEPRÄFERENZEN & RESTRIKTIONEN (historisiert)
-- ============================================================

CREATE TABLE IF NOT EXISTS investment_preferences (
    id                      TEXT PRIMARY KEY,
    mandate_id              TEXT NOT NULL REFERENCES mandates(id) ON UPDATE CASCADE,
    version                 INTEGER NOT NULL DEFAULT 1 CHECK(version >= 1),
    is_current              INTEGER NOT NULL DEFAULT 1 CHECK(is_current IN (0,1)),
    valid_from              TEXT NOT NULL DEFAULT (date('now')),
    valid_to                TEXT,
    supersedes_id           TEXT,
    esg_approach            TEXT NOT NULL DEFAULT 'Kein ESG'
                            CHECK(esg_approach IN ('Kein ESG','ESG-Integration','Best-in-Class',
                                'Negativ-Screening','Impact Investing','SDG-Fokus','Paris-aligned')),
    home_bias               TEXT NOT NULL DEFAULT 'Kein Heimmarkt-Bias'
                            CHECK(home_bias IN ('Kein Heimmarkt-Bias','CH-Fokus','Europa-Fokus','USA-Fokus')),
    universe                TEXT NOT NULL DEFAULT 'Standard'
                            CHECK(universe IN ('Standard','Erweitert','Nur Fonds/ETFs')),
    fx_hedging              INTEGER NOT NULL DEFAULT 0 CHECK(fx_hedging IN (0,1)),
    max_foreign_currency_bps INTEGER CHECK(max_foreign_currency_bps BETWEEN 0 AND 10000),
    allowed_currencies      TEXT CHECK(allowed_currencies IS NULL OR json_valid(allowed_currencies)),
    min_liquidity_reserve_rappen INTEGER NOT NULL DEFAULT 0 CHECK(min_liquidity_reserve_rappen >= 0),
    max_illiquid_pct_bps    INTEGER NOT NULL DEFAULT 2000 CHECK(max_illiquid_pct_bps BETWEEN 0 AND 10000),
    max_single_position_bps INTEGER CHECK(max_single_position_bps BETWEEN 0 AND 10000),
    max_single_issuer_bps   INTEGER CHECK(max_single_issuer_bps BETWEEN 0 AND 10000),
    max_sector_weight_bps   INTEGER CHECK(max_sector_weight_bps BETWEEN 0 AND 10000),
    no_derivatives          INTEGER NOT NULL DEFAULT 0 CHECK(no_derivatives IN (0,1)),
    no_leverage             INTEGER NOT NULL DEFAULT 0 CHECK(no_leverage IN (0,1)),
    no_structured           INTEGER NOT NULL DEFAULT 0 CHECK(no_structured IN (0,1)),
    listed_only             INTEGER NOT NULL DEFAULT 0 CHECK(listed_only IN (0,1)),
    funds_etf_only          INTEGER NOT NULL DEFAULT 0 CHECK(funds_etf_only IN (0,1)),
    created_at              TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    updated_at              TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    deleted_at              TEXT,
    CHECK(valid_to IS NULL OR valid_to >= valid_from)
);

CREATE UNIQUE INDEX IF NOT EXISTS ux_inv_pref_id_mandate
    ON investment_preferences(id, mandate_id);
CREATE UNIQUE INDEX IF NOT EXISTS ux_inv_pref_one_current
    ON investment_preferences(mandate_id) WHERE is_current = 1 AND deleted_at IS NULL;
CREATE INDEX IF NOT EXISTS idx_inv_pref_mandate
    ON investment_preferences(mandate_id, valid_from DESC);

CREATE TABLE IF NOT EXISTS investment_restrictions (
    id              TEXT PRIMARY KEY,
    preference_id   TEXT NOT NULL,
    mandate_id      TEXT NOT NULL,
    category        TEXT NOT NULL CHECK(category IN (
                        'ESG','Sektor','Geografie','Währung','Produkt','Konzentration','Custom')),
    restriction_key TEXT NOT NULL,
    restriction_label TEXT NOT NULL,
    is_active       INTEGER NOT NULL DEFAULT 1 CHECK(is_active IN (0,1)),
    notes           TEXT,
    created_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    updated_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    deleted_at      TEXT,
    FOREIGN KEY (preference_id, mandate_id) REFERENCES investment_preferences(id, mandate_id) ON UPDATE CASCADE,
    UNIQUE(preference_id, restriction_key)
);
CREATE INDEX IF NOT EXISTS idx_restrictions_preference ON investment_restrictions(preference_id);
CREATE INDEX IF NOT EXISTS idx_restrictions_mandate ON investment_restrictions(mandate_id);

CREATE TABLE IF NOT EXISTS asset_class_focus (
    id              TEXT PRIMARY KEY,
    preference_id   TEXT NOT NULL,
    mandate_id      TEXT NOT NULL,
    asset_class     TEXT NOT NULL CHECK(asset_class IN (
                        'Aktien','Obligationen','Immobilien','Alternative','Liquidität')),
    equity_geo_focus TEXT CHECK(equity_geo_focus IN ('Schweiz Fokus','Global','Europa','Schwellenländer')),
    equity_large_cap INTEGER NOT NULL DEFAULT 1 CHECK(equity_large_cap IN (0,1)),
    equity_small_mid INTEGER NOT NULL DEFAULT 0 CHECK(equity_small_mid IN (0,1)),
    bond_duration   TEXT CHECK(bond_duration IN ('Langfristig','Kurzfristig','Gemischt')),
    bond_inv_grade  INTEGER NOT NULL DEFAULT 1 CHECK(bond_inv_grade IN (0,1)),
    bond_high_yield INTEGER NOT NULL DEFAULT 0 CHECK(bond_high_yield IN (0,1)),
    bond_em         INTEGER NOT NULL DEFAULT 0 CHECK(bond_em IN (0,1)),
    real_estate_geo TEXT CHECK(real_estate_geo IN ('Schweiz','Ausland','Gemischt')),
    real_estate_funds INTEGER NOT NULL DEFAULT 1 CHECK(real_estate_funds IN (0,1)),
    real_estate_direct INTEGER NOT NULL DEFAULT 0 CHECK(real_estate_direct IN (0,1)),
    alt_gold        INTEGER NOT NULL DEFAULT 0 CHECK(alt_gold IN (0,1)),
    alt_liquid_alt  INTEGER NOT NULL DEFAULT 0 CHECK(alt_liquid_alt IN (0,1)),
    alt_hedge_funds INTEGER NOT NULL DEFAULT 0 CHECK(alt_hedge_funds IN (0,1)),
    alt_private_equity INTEGER NOT NULL DEFAULT 0 CHECK(alt_private_equity IN (0,1)),
    alt_crypto      INTEGER NOT NULL DEFAULT 0 CHECK(alt_crypto IN (0,1)),
    liq_instrument  TEXT CHECK(liq_instrument IN ('Geldmarktfonds','Kontoguthaben','Festgeld')),
    liq_reserve_rappen INTEGER NOT NULL DEFAULT 0 CHECK(liq_reserve_rappen >= 0),
    created_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    updated_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    FOREIGN KEY (preference_id, mandate_id) REFERENCES investment_preferences(id, mandate_id) ON UPDATE CASCADE,
    UNIQUE(preference_id, asset_class)
);
CREATE INDEX IF NOT EXISTS idx_acf_preference ON asset_class_focus(preference_id);

-- ============================================================
-- 9. VERMÖGENSPOSITIONEN
-- ============================================================

CREATE TABLE IF NOT EXISTS wealth_positions (
    id                          TEXT PRIMARY KEY,
    client_id                   TEXT NOT NULL REFERENCES clients(id) ON UPDATE CASCADE,
    label                       TEXT NOT NULL,
    position_type               TEXT NOT NULL CHECK(position_type IN (
                                'Depot','Liquidität','Immobilien','Vorsorge',
                                'Alternative','Hypothek','Custom')),
    assignment                  TEXT NOT NULL DEFAULT 'Anderes Vermögen'
                                CHECK(assignment IN ('Beratungsvermögen','Anderes Vermögen','Verbindlichkeit')),
    current_value_rappen        INTEGER NOT NULL DEFAULT 0 CHECK(current_value_rappen >= 0),
    currency                    TEXT NOT NULL DEFAULT 'CHF' CHECK(length(currency) = 3),
    valuation_date              TEXT,
    depot_bank                  TEXT,
    depot_account_number        TEXT,
    alloc_equities_bps          INTEGER NOT NULL DEFAULT 0 CHECK(alloc_equities_bps BETWEEN 0 AND 10000),
    alloc_bonds_bps             INTEGER NOT NULL DEFAULT 0 CHECK(alloc_bonds_bps BETWEEN 0 AND 10000),
    alloc_real_estate_bps       INTEGER NOT NULL DEFAULT 0 CHECK(alloc_real_estate_bps BETWEEN 0 AND 10000),
    alloc_liquidity_bps         INTEGER NOT NULL DEFAULT 0 CHECK(alloc_liquidity_bps BETWEEN 0 AND 10000),
    alloc_alternatives_bps      INTEGER NOT NULL DEFAULT 0 CHECK(alloc_alternatives_bps BETWEEN 0 AND 10000),
    property_address            TEXT,
    property_zip_city           TEXT,
    property_usage              TEXT CHECK(property_usage IN (
                                'Selbstgenutzt','Renditeobjekt','Ferienimmobilie','Gemischt')),
    property_rental_income_rappen INTEGER NOT NULL DEFAULT 0 CHECK(property_rental_income_rappen >= 0),
    pension_type                TEXT CHECK(pension_type IN (
                                'BVG','Säule 3a','Freizügigkeit','Säule 3b','Lebensversicherung')),
    pension_institution         TEXT,
    pension_technical_rate_bps  INTEGER,
    pension_retirement_age      INTEGER CHECK(pension_retirement_age BETWEEN 0 AND 100),
    pension_payout_form         TEXT CHECK(pension_payout_form IN ('Rente','Kapital','Gemischt','Offen')),
    pension_wef_possible        INTEGER NOT NULL DEFAULT 0 CHECK(pension_wef_possible IN (0,1)),
    pension_vehicle             TEXT CHECK(pension_vehicle IN ('Konto','Wertschriften','Police')),
    pension_interest_rate_bps   INTEGER,
    pension_maturity_value_rappen INTEGER CHECK(pension_maturity_value_rappen >= 0),
    pension_maturity_date       TEXT,
    pension_lumpsum_tax_rappen  INTEGER CHECK(pension_lumpsum_tax_rappen >= 0),
    pension_lumpsum_tax_bps     INTEGER CHECK(pension_lumpsum_tax_bps BETWEEN 0 AND 5000),
    mortgage_bank               TEXT,
    mortgage_type               TEXT CHECK(mortgage_type IN ('Festhypothek','SARON','Gemischt')),
    mortgage_interest_rate_bps  INTEGER,
    mortgage_maturity_date      TEXT,
    mortgage_amortization_rappen INTEGER NOT NULL DEFAULT 0 CHECK(mortgage_amortization_rappen >= 0),
    mortgage_amortization_type  TEXT CHECK(mortgage_amortization_type IN ('Direkt','Indirekt (Säule 3a)','Keine')),
    mortgage_linked_property_id TEXT,
    asset_subtype               TEXT,
    asset_expected_return_bps   INTEGER,
    asset_liquidity             TEXT CHECK(asset_liquidity IN (
                                'Liquide (< 30 Tage)','Eingeschränkt (30–180 Tage)',
                                'Illiquid (> 180 Tage)','Gebunden')),
    asset_valuation_method      TEXT CHECK(asset_valuation_method IN (
                                'Selbstschätzung','Fachgutachten',
                                'Versicherungswert','Marktpreis','PK-Ausweis')),
    asset_location              TEXT,
    liquidity_instrument        TEXT CHECK(liquidity_instrument IN (
                                'Kontoguthaben','Sparkonto','Festgeld',
                                'Kassenobligation','Geldmarktfonds')),
    liquidity_interest_rate_bps INTEGER,
    liquidity_available_from    TEXT,
    is_available_for_goal_funding INTEGER NOT NULL DEFAULT 0 CHECK(is_available_for_goal_funding IN (0,1)),
    goal_funding_method         TEXT CHECK(goal_funding_method IN (
                                'Verkauf','Belehnung','Ignorieren','Automatisch')),
    property_gate_review_json   TEXT,
    external_holdings_json      TEXT,
    provider_fee_json           TEXT,
    notes                       TEXT,
    is_active                   INTEGER NOT NULL DEFAULT 1 CHECK(is_active IN (0,1)),
    created_at                  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    updated_at                  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    deleted_at                  TEXT,
    CHECK(position_type <> 'Hypothek' OR assignment = 'Verbindlichkeit'),
    CHECK(position_type <> 'Depot' OR (
        alloc_equities_bps + alloc_bonds_bps + alloc_real_estate_bps
        + alloc_liquidity_bps + alloc_alternatives_bps = 10000
    ))
);

CREATE UNIQUE INDEX IF NOT EXISTS ux_wealth_id_client ON wealth_positions(id, client_id);
CREATE INDEX IF NOT EXISTS idx_wealth_client ON wealth_positions(client_id);
CREATE INDEX IF NOT EXISTS idx_wealth_assignment ON wealth_positions(assignment);
CREATE INDEX IF NOT EXISTS idx_wealth_type ON wealth_positions(position_type);

-- ============================================================
-- 10. CASHFLOWS (FIX v4: 'abgeleitet' entfernt)
-- ============================================================

CREATE TABLE IF NOT EXISTS cashflows (
    id              TEXT PRIMARY KEY,
    client_id       TEXT NOT NULL REFERENCES clients(id) ON UPDATE CASCADE,
    cashflow_type   TEXT NOT NULL CHECK(cashflow_type IN ('Income','Expense')),
    label           TEXT NOT NULL,
    amount_rappen   INTEGER NOT NULL CHECK(amount_rappen >= 0),
    currency        TEXT NOT NULL DEFAULT 'CHF' CHECK(length(currency) = 3),
    frequency       TEXT NOT NULL DEFAULT 'jährlich'
                    CHECK(frequency IN ('monatlich','quartalsweise','halbjährlich','jährlich','einmalig')),
    nature          TEXT NOT NULL DEFAULT 'wiederkehrend'
                    CHECK(nature IN ('wiederkehrend','einmalig')),
    valid_from      TEXT,
    valid_until     TEXT,
    is_inflation_linked INTEGER NOT NULL DEFAULT 0 CHECK(is_inflation_linked IN (0,1)),
    notes           TEXT,
    is_active       INTEGER NOT NULL DEFAULT 1 CHECK(is_active IN (0,1)),
    -- CASHFLOW-GOAL-INCLUDE-TOGGLE-001 (2026-10-08): siehe models/wealth.py
    -- Cashflow.is_included fuer Semantik (getrennt von is_active).
    is_included     INTEGER NOT NULL DEFAULT 1 CHECK(is_included IN (0,1)),
    created_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    updated_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    deleted_at      TEXT,
    CHECK(valid_until IS NULL OR valid_from IS NULL OR valid_until >= valid_from)
);
CREATE INDEX IF NOT EXISTS idx_cashflows_client ON cashflows(client_id);
CREATE INDEX IF NOT EXISTS idx_cashflows_type ON cashflows(client_id, cashflow_type);

-- ============================================================
-- 11. ZIELE (FIX v4: Composite FK + strenge CHECKs + goal_family/type Konsistenz)
-- ============================================================

CREATE TABLE IF NOT EXISTS goals (
    id                  TEXT PRIMARY KEY,
    mandate_id          TEXT NOT NULL,
    client_id           TEXT NOT NULL,
    -- FIX v4: goal_family/goal_type Mapping via CHECK (kein Drift möglich)
    goal_family         TEXT NOT NULL CHECK(goal_family IN ('Vermögen','Cashflow','Rendite','Maximierung')),
    goal_type           TEXT NOT NULL CHECK(goal_type IN (
                            'Kapitalerhalt','Vermögensziel',
                            'Einmalige_Ausgabe','Wiederkehrende_Ausgabe','Pensionsausgabe',
                            'Renditeziel','Maximierung')),
    label               TEXT NOT NULL,
    rank                INTEGER NOT NULL CHECK(rank >= 1),
    weight_bps          INTEGER CHECK(weight_bps BETWEEN 0 AND 10000),
    goal_scope          TEXT NOT NULL DEFAULT 'Beratungsvermögen'
                        CHECK(goal_scope IN ('Beratungsvermögen','Gesamtvermögen')),
    value_mode          TEXT NOT NULL DEFAULT 'nominal' CHECK(value_mode IN ('nominal','real')),
    target_amount_rappen INTEGER CHECK(target_amount_rappen >= 0),
    target_wealth_rappen INTEGER CHECK(target_wealth_rappen >= 0),
    target_return_bps   INTEGER,
    start_date          TEXT,
    horizon_years       INTEGER CHECK(horizon_years BETWEEN 0 AND 100),
    target_date         TEXT,
    is_ongoing          INTEGER NOT NULL DEFAULT 0 CHECK(is_ongoing IN (0,1)),
    frequency           TEXT CHECK(frequency IN ('monatlich','quartalsweise','halbjährlich','jährlich')),
    hardness            TEXT NOT NULL DEFAULT 'Primär' CHECK(hardness IN ('Hart','Primär','Opportunistisch')),
    -- FIX v4: Composite FK für linked_position_id
    linked_position_id  TEXT,
    notes               TEXT,
    is_active           INTEGER NOT NULL DEFAULT 1 CHECK(is_active IN (0,1)),
    -- CASHFLOW-GOAL-INCLUDE-TOGGLE-001 (2026-10-08): siehe models/wealth.py
    -- Goal.is_included fuer Semantik (getrennt von is_active).
    is_included         INTEGER NOT NULL DEFAULT 1 CHECK(is_included IN (0,1)),
    -- GOAL-PAST-DATE-LIFECYCLE-001 / ADR-3 (2026-10-12): persistierter
    -- Lifecycle-ENTSCHEID. NULL = nicht entschieden; der Zeit-Zustand
    -- (planned/due/overdue) wird dann aus target_date abgeleitet. Nur
    -- Entscheidungen werden gespeichert, weil nur sie Actor und Grund
    -- haben -- siehe services/goal_lifecycle.py.
    lifecycle_decision  TEXT CHECK(lifecycle_decision IN
        ('fulfilled','cancelled','accepted_as_due_now','historical_unknown')),
    achievement_score   INTEGER CHECK(achievement_score BETWEEN 0 AND 100),
    last_scored_at      TEXT,
    created_at          TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    updated_at          TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    deleted_at          TEXT,
    FOREIGN KEY (mandate_id, client_id) REFERENCES mandates(id, client_id) ON UPDATE CASCADE,
    -- FIX v4: Composite FK schützt vor cross-client Position-Zuweisung
    FOREIGN KEY (linked_position_id, client_id) REFERENCES wealth_positions(id, client_id) ON UPDATE CASCADE,
    -- FIX v4: goal_family/goal_type Konsistenz
    CHECK(
        (goal_family = 'Vermögen'      AND goal_type IN ('Kapitalerhalt','Vermögensziel'))
        OR (goal_family = 'Cashflow'   AND goal_type IN ('Einmalige_Ausgabe','Wiederkehrende_Ausgabe','Pensionsausgabe'))
        OR (goal_family = 'Rendite'    AND goal_type = 'Renditeziel')
        OR (goal_family = 'Maximierung' AND goal_type = 'Maximierung')
    ),
    -- FIX v4: Pflichtfelder streng — andere Felder müssen NULL sein
    CHECK(
        (goal_type = 'Renditeziel'
         AND target_return_bps IS NOT NULL
         AND target_amount_rappen IS NULL AND target_wealth_rappen IS NULL)
        OR
        (goal_type IN ('Einmalige_Ausgabe','Wiederkehrende_Ausgabe','Pensionsausgabe')
         AND target_amount_rappen IS NOT NULL
         AND target_return_bps IS NULL AND target_wealth_rappen IS NULL)
        OR
        (goal_type IN ('Kapitalerhalt','Vermögensziel')
         AND target_wealth_rappen IS NOT NULL
         AND target_return_bps IS NULL AND target_amount_rappen IS NULL)
        OR
        (goal_type = 'Maximierung'
         AND target_return_bps IS NULL AND target_amount_rappen IS NULL AND target_wealth_rappen IS NULL)
    ),
    CHECK(target_date IS NULL OR start_date IS NULL OR target_date >= start_date)
);

CREATE UNIQUE INDEX IF NOT EXISTS ux_goals_rank_active
    ON goals(mandate_id, rank) WHERE is_active = 1 AND deleted_at IS NULL;
CREATE INDEX IF NOT EXISTS idx_goals_mandate ON goals(mandate_id);
CREATE INDEX IF NOT EXISTS idx_goals_client ON goals(client_id);
CREATE INDEX IF NOT EXISTS idx_goals_linked_position ON goals(linked_position_id);

-- ============================================================
-- 12. PLANUNGSANNAHMEN
-- ============================================================

-- ===========================================================================
-- GOAL-PAST-DATE-LIFECYCLE-001 / ADR-3 (2026-10-12): append-only Protokoll
-- jeder Lifecycle-Entscheidung. ADR-3c verlangt Begruendung, Zeitstempel und
-- Actor fuer jeden Uebergang in einen Terminal-Zustand.
--
-- Append-only per Schema: KEIN updated_at, KEIN deleted_at. Ein Eintrag wird
-- nie veraendert und nie geloescht; eine Korrektur ist ein neuer Eintrag --
-- genau deshalb ist das Protokoll als Nachweis brauchbar.
--
-- Mandanten-Trennung wie bei der Eltern-Tabelle goals: ueber
-- mandate_id/client_id, nicht ueber tenant_id.
-- ===========================================================================
CREATE TABLE IF NOT EXISTS goal_lifecycle_transitions (
    id                  TEXT PRIMARY KEY,
    goal_id             TEXT NOT NULL,
    mandate_id          TEXT NOT NULL,
    client_id           TEXT NOT NULL,
    from_state          TEXT,
    to_state            TEXT NOT NULL,
    reason              TEXT NOT NULL,
    actor_user_id       TEXT NOT NULL,
    created_at          TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    FOREIGN KEY (goal_id) REFERENCES goals(id) ON UPDATE CASCADE,
    FOREIGN KEY (mandate_id) REFERENCES mandates(id) ON UPDATE CASCADE
);

CREATE INDEX IF NOT EXISTS ix_goal_lifecycle_transitions_goal_id
    ON goal_lifecycle_transitions(goal_id);

CREATE TABLE IF NOT EXISTS planning_assumptions (
    id                      TEXT PRIMARY KEY,
    mandate_id              TEXT NOT NULL,
    client_id               TEXT NOT NULL,
    version                 INTEGER NOT NULL DEFAULT 1 CHECK(version >= 1),
    is_current              INTEGER NOT NULL DEFAULT 1 CHECK(is_current IN (0,1)),
    valid_from              TEXT NOT NULL DEFAULT (date('now')),
    valid_to                TEXT,
    supersedes_id           TEXT,
    retirement_age_primary  INTEGER CHECK(retirement_age_primary BETWEEN 0 AND 100),
    retirement_age_partner  INTEGER CHECK(retirement_age_partner BETWEEN 0 AND 100),
    life_expectancy_primary INTEGER CHECK(life_expectancy_primary BETWEEN 0 AND 130),
    life_expectancy_partner INTEGER CHECK(life_expectancy_partner BETWEEN 0 AND 130),
    inflation_assumption_bps INTEGER,
    pension_indexation_bps  INTEGER,
    notes                   TEXT,
    created_at              TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    updated_at              TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    deleted_at              TEXT,
    FOREIGN KEY (mandate_id, client_id) REFERENCES mandates(id, client_id) ON UPDATE CASCADE,
    CHECK(valid_to IS NULL OR valid_to >= valid_from)
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_planning_one_current
    ON planning_assumptions(mandate_id) WHERE is_current = 1 AND deleted_at IS NULL;

-- ============================================================
-- 13. OPTIMIZER POLICIES
-- ============================================================

CREATE TABLE IF NOT EXISTS optimizer_policies (
    id                      TEXT PRIMARY KEY,
    policy_name             TEXT NOT NULL,
    version                 INTEGER NOT NULL DEFAULT 1 CHECK(version >= 1),
    is_current              INTEGER NOT NULL DEFAULT 1 CHECK(is_current IN (0,1)),
    valid_from              TEXT NOT NULL DEFAULT (date('now')),
    valid_to                TEXT,
    optimizer_engine        TEXT NOT NULL DEFAULT 'goal_based_v1',
    max_real_estate_bps     INTEGER NOT NULL DEFAULT 2000 CHECK(max_real_estate_bps BETWEEN 0 AND 10000),
    max_alternatives_bps    INTEGER NOT NULL DEFAULT 1000 CHECK(max_alternatives_bps BETWEEN 0 AND 10000),
    min_liquidity_bps       INTEGER NOT NULL DEFAULT 0 CHECK(min_liquidity_bps BETWEEN 0 AND 10000),
    allow_other_assets_for_goals INTEGER NOT NULL DEFAULT 1 CHECK(allow_other_assets_for_goals IN (0,1)),
    fee_model_json          TEXT CHECK(fee_model_json IS NULL OR json_valid(fee_model_json)),
    notes                   TEXT,
    created_by              TEXT NOT NULL REFERENCES users(id) ON UPDATE CASCADE,
    created_at              TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    updated_at              TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    ic_release_ref          TEXT,
    ic_released_at          TEXT,
    policy_line_id          TEXT,
    CHECK(valid_to IS NULL OR valid_to >= valid_from)
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_optimizer_one_current
    ON optimizer_policies(is_current) WHERE is_current = 1;

-- ============================================================
-- 14. SOLL-ALLOKATION (FIX v4: Composite FK für based_on_assessment_id)
-- ============================================================

CREATE TABLE IF NOT EXISTS target_allocations (
    id                      TEXT PRIMARY KEY,
    mandate_id              TEXT NOT NULL REFERENCES mandates(id) ON UPDATE CASCADE,
    version                 INTEGER NOT NULL DEFAULT 1 CHECK(version >= 1),
    is_current              INTEGER NOT NULL DEFAULT 1 CHECK(is_current IN (0,1)),
    target_equities_bps     INTEGER NOT NULL DEFAULT 0 CHECK(target_equities_bps BETWEEN 0 AND 10000),
    target_bonds_bps        INTEGER NOT NULL DEFAULT 0 CHECK(target_bonds_bps BETWEEN 0 AND 10000),
    target_real_estate_bps  INTEGER NOT NULL DEFAULT 0 CHECK(target_real_estate_bps BETWEEN 0 AND 10000),
    target_alternatives_bps INTEGER NOT NULL DEFAULT 0 CHECK(target_alternatives_bps BETWEEN 0 AND 10000),
    target_liquidity_bps    INTEGER NOT NULL DEFAULT 0 CHECK(target_liquidity_bps BETWEEN 0 AND 10000),
    band_equities_min_bps   INTEGER NOT NULL CHECK(band_equities_min_bps BETWEEN 0 AND 10000),
    band_equities_max_bps   INTEGER NOT NULL CHECK(band_equities_max_bps BETWEEN 0 AND 10000),
    band_bonds_min_bps      INTEGER NOT NULL CHECK(band_bonds_min_bps BETWEEN 0 AND 10000),
    band_bonds_max_bps      INTEGER NOT NULL CHECK(band_bonds_max_bps BETWEEN 0 AND 10000),
    band_real_estate_min_bps INTEGER NOT NULL CHECK(band_real_estate_min_bps BETWEEN 0 AND 10000),
    band_real_estate_max_bps INTEGER NOT NULL CHECK(band_real_estate_max_bps BETWEEN 0 AND 10000),
    band_alternatives_min_bps INTEGER NOT NULL CHECK(band_alternatives_min_bps BETWEEN 0 AND 10000),
    band_alternatives_max_bps INTEGER NOT NULL CHECK(band_alternatives_max_bps BETWEEN 0 AND 10000),
    band_liquidity_min_bps  INTEGER NOT NULL CHECK(band_liquidity_min_bps BETWEEN 0 AND 10000),
    band_liquidity_max_bps  INTEGER NOT NULL CHECK(band_liquidity_max_bps BETWEEN 0 AND 10000),
    risky_fraction_bps      INTEGER CHECK(risky_fraction_bps BETWEEN 0 AND 10000),
    external_reserve_at_generation_rappen INTEGER CHECK(external_reserve_at_generation_rappen IS NULL OR external_reserve_at_generation_rappen >= 0),
    -- FIX v4: Composite FK für based_on_assessment_id
    based_on_assessment_id  TEXT,
    capital_market_assumptions_id TEXT REFERENCES capital_market_assumptions(id) ON UPDATE CASCADE,
    policy_id               TEXT NOT NULL REFERENCES optimizer_policies(id) ON UPDATE CASCADE,
    set_by                  TEXT NOT NULL REFERENCES users(id) ON UPDATE CASCADE,
    set_at                  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    approved_by             TEXT REFERENCES users(id) ON UPDATE CASCADE,
    approved_at             TEXT,
    created_at              TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    updated_at              TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    deleted_at              TEXT,
    FOREIGN KEY (based_on_assessment_id, mandate_id) REFERENCES risk_assessments(id, mandate_id) ON UPDATE CASCADE,
    CHECK(target_equities_bps + target_bonds_bps + target_real_estate_bps + target_alternatives_bps + target_liquidity_bps = 10000),
    CHECK(band_equities_min_bps <= target_equities_bps AND target_equities_bps <= band_equities_max_bps),
    CHECK(band_bonds_min_bps <= target_bonds_bps AND target_bonds_bps <= band_bonds_max_bps),
    CHECK(band_real_estate_min_bps <= target_real_estate_bps AND target_real_estate_bps <= band_real_estate_max_bps),
    CHECK(band_alternatives_min_bps <= target_alternatives_bps AND target_alternatives_bps <= band_alternatives_max_bps),
    CHECK(band_liquidity_min_bps <= target_liquidity_bps AND target_liquidity_bps <= band_liquidity_max_bps),
    CHECK((approved_by IS NULL AND approved_at IS NULL) OR (approved_by IS NOT NULL AND approved_at IS NOT NULL))
);

CREATE UNIQUE INDEX IF NOT EXISTS ux_target_alloc_id_mandate ON target_allocations(id, mandate_id);
CREATE UNIQUE INDEX IF NOT EXISTS ux_target_alloc_one_current
    ON target_allocations(mandate_id) WHERE is_current = 1 AND deleted_at IS NULL;
CREATE INDEX IF NOT EXISTS idx_target_alloc_mandate ON target_allocations(mandate_id, version DESC);
CREATE INDEX IF NOT EXISTS idx_target_alloc_policy ON target_allocations(policy_id);
CREATE INDEX IF NOT EXISTS idx_target_alloc_assessment ON target_allocations(based_on_assessment_id);

-- ============================================================
-- 15. KAPITALMARKTANNAHMEN
-- ============================================================

CREATE TABLE IF NOT EXISTS capital_market_assumptions (
    id                          TEXT PRIMARY KEY,
    assumption_set_name         TEXT NOT NULL DEFAULT 'Standard',
    version                     INTEGER NOT NULL DEFAULT 1 CHECK(version >= 1),
    valid_from                  TEXT NOT NULL,
    valid_until                 TEXT,
    is_current                  INTEGER NOT NULL DEFAULT 1 CHECK(is_current IN (0,1)),
    bonds_chf_ig_return_bps     INTEGER,
    bonds_chf_ig_vol_bps        INTEGER CHECK(bonds_chf_ig_vol_bps IS NULL OR bonds_chf_ig_vol_bps >= 0),
    bonds_fx_hedged_return_bps  INTEGER,
    bonds_fx_hedged_vol_bps     INTEGER CHECK(bonds_fx_hedged_vol_bps IS NULL OR bonds_fx_hedged_vol_bps >= 0),
    bonds_hy_return_bps         INTEGER,
    bonds_hy_vol_bps            INTEGER CHECK(bonds_hy_vol_bps IS NULL OR bonds_hy_vol_bps >= 0),
    equity_ch_return_bps        INTEGER,
    equity_ch_vol_bps           INTEGER CHECK(equity_ch_vol_bps IS NULL OR equity_ch_vol_bps >= 0),
    equity_intl_return_bps      INTEGER,
    equity_intl_vol_bps         INTEGER CHECK(equity_intl_vol_bps IS NULL OR equity_intl_vol_bps >= 0),
    equity_em_return_bps        INTEGER,
    equity_em_vol_bps           INTEGER CHECK(equity_em_vol_bps IS NULL OR equity_em_vol_bps >= 0),
    real_estate_ch_return_bps   INTEGER,
    real_estate_ch_vol_bps      INTEGER CHECK(real_estate_ch_vol_bps IS NULL OR real_estate_ch_vol_bps >= 0),
    alternatives_gold_return_bps INTEGER,
    alternatives_gold_vol_bps   INTEGER CHECK(alternatives_gold_vol_bps IS NULL OR alternatives_gold_vol_bps >= 0),
    liquidity_return_bps        INTEGER,
    liquidity_vol_bps           INTEGER CHECK(liquidity_vol_bps IS NULL OR liquidity_vol_bps >= 0),
    inflation_path_json         TEXT CHECK(inflation_path_json IS NULL OR json_valid(inflation_path_json)),
    source                      TEXT DEFAULT 'Portfolio Management intern',
    notes                       TEXT,
    created_by                  TEXT NOT NULL REFERENCES users(id) ON UPDATE CASCADE,
    created_at                  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    updated_at                  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    deleted_at                  TEXT,
    CHECK(valid_until IS NULL OR valid_until >= valid_from)
);
-- K-26 / PG-Paritaet (2026-12-20): hoechstens eine aktuelle Version je
-- Annahmensatz-Name und Firma -- ux_cma_one_current (tenant_id IS NULL,
-- globale Referenzzeilen) und ux_cma_one_current_tenant (tenant_id, Name).
-- Beide brauchen tenant_id, das erst ensure_runtime_columns() ergaenzt; sie
-- entstehen deshalb in database.py::ensure_current_anchor_unique_indexes()
-- (ersetzt dort auch den frueheren Index ueber alle Firmen).

-- ============================================================
-- 16. BUILDING BLOCKS & HOUSE MATRIX
-- ============================================================

CREATE TABLE IF NOT EXISTS building_blocks (
    id                          TEXT PRIMARY KEY,
    policy_id                   TEXT NOT NULL REFERENCES optimizer_policies(id) ON UPDATE CASCADE,
    asset_class                 TEXT NOT NULL,
    sub_asset_class             TEXT NOT NULL,
    universe                    TEXT NOT NULL DEFAULT 'Standard' CHECK(universe IN ('Standard','Alternativ')),
    advisory                    INTEGER NOT NULL DEFAULT 1 CHECK(advisory IN (0,1)),
    risky_fraction_bps          INTEGER NOT NULL CHECK(risky_fraction_bps BETWEEN 0 AND 10000),
    contribution_standard_bps   INTEGER CHECK(contribution_standard_bps IS NULL OR contribution_standard_bps BETWEEN 0 AND 10000),
    contribution_alternative_bps INTEGER CHECK(contribution_alternative_bps IS NULL OR contribution_alternative_bps BETWEEN 0 AND 10000),
    is_active                   INTEGER NOT NULL DEFAULT 1 CHECK(is_active IN (0,1)),
    created_at                  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    updated_at                  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    UNIQUE(policy_id, sub_asset_class, universe, advisory)
);
CREATE INDEX IF NOT EXISTS idx_building_blocks_policy ON building_blocks(policy_id);

CREATE TABLE IF NOT EXISTS house_matrix (
    id                      TEXT PRIMARY KEY,
    policy_id               TEXT NOT NULL REFERENCES optimizer_policies(id) ON UPDATE CASCADE,
    score_from              INTEGER NOT NULL CHECK(score_from BETWEEN 1 AND 10),
    score_to                INTEGER NOT NULL CHECK(score_to BETWEEN 1 AND 10),
    profile_name            TEXT NOT NULL CHECK(profile_name IN (
                                'Kapitalschutz','Defensiv','Ausgewogen','Wachstumsorientiert','Dynamisch','Aktien')),
    liq_min_bps             INTEGER NOT NULL CHECK(liq_min_bps BETWEEN 0 AND 10000),
    liq_target_bps          INTEGER NOT NULL CHECK(liq_target_bps BETWEEN 0 AND 10000),
    liq_max_bps             INTEGER NOT NULL CHECK(liq_max_bps BETWEEN 0 AND 10000),
    bonds_min_bps           INTEGER NOT NULL CHECK(bonds_min_bps BETWEEN 0 AND 10000),
    bonds_target_bps        INTEGER NOT NULL CHECK(bonds_target_bps BETWEEN 0 AND 10000),
    bonds_max_bps           INTEGER NOT NULL CHECK(bonds_max_bps BETWEEN 0 AND 10000),
    equity_min_bps          INTEGER NOT NULL CHECK(equity_min_bps BETWEEN 0 AND 10000),
    equity_target_bps       INTEGER NOT NULL CHECK(equity_target_bps BETWEEN 0 AND 10000),
    equity_max_bps          INTEGER NOT NULL CHECK(equity_max_bps BETWEEN 0 AND 10000),
    real_estate_min_bps     INTEGER NOT NULL CHECK(real_estate_min_bps BETWEEN 0 AND 10000),
    real_estate_target_bps  INTEGER NOT NULL CHECK(real_estate_target_bps BETWEEN 0 AND 10000),
    real_estate_max_bps     INTEGER NOT NULL CHECK(real_estate_max_bps BETWEEN 0 AND 10000),
    alt_min_bps             INTEGER NOT NULL CHECK(alt_min_bps BETWEEN 0 AND 10000),
    alt_target_bps          INTEGER NOT NULL CHECK(alt_target_bps BETWEEN 0 AND 10000),
    alt_max_bps             INTEGER NOT NULL CHECK(alt_max_bps BETWEEN 0 AND 10000),
    equity_minimum_bps      INTEGER NOT NULL DEFAULT 0 CHECK(equity_minimum_bps BETWEEN 0 AND 10000),
    max_risky_fraction_bps  INTEGER NOT NULL CHECK(max_risky_fraction_bps BETWEEN 0 AND 10000),
    is_active               INTEGER NOT NULL DEFAULT 1 CHECK(is_active IN (0,1)),
    created_at              TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    updated_at              TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    CHECK(score_from <= score_to),
    CHECK(liq_min_bps <= liq_target_bps AND liq_target_bps <= liq_max_bps),
    CHECK(bonds_min_bps <= bonds_target_bps AND bonds_target_bps <= bonds_max_bps),
    CHECK(equity_min_bps <= equity_target_bps AND equity_target_bps <= equity_max_bps),
    CHECK(real_estate_min_bps <= real_estate_target_bps AND real_estate_target_bps <= real_estate_max_bps),
    CHECK(alt_min_bps <= alt_target_bps AND alt_target_bps <= alt_max_bps),
    CHECK(liq_target_bps + bonds_target_bps + equity_target_bps + real_estate_target_bps + alt_target_bps = 10000),
    UNIQUE(policy_id, score_from, score_to)
);
CREATE INDEX IF NOT EXISTS idx_house_matrix_policy ON house_matrix(policy_id);

-- ============================================================
-- 17. REVIEW TRIGGER & ADVISORY LOG
-- ============================================================

CREATE TABLE IF NOT EXISTS review_triggers (
    id              TEXT PRIMARY KEY,
    mandate_id      TEXT NOT NULL REFERENCES mandates(id) ON UPDATE CASCADE,
    trigger_type    TEXT NOT NULL CHECK(trigger_type IN ('Zeit','Markt','Ereignis')),
    trigger_name    TEXT NOT NULL,
    threshold_bps   INTEGER,
    frequency       TEXT CHECK(frequency IN (
                        'monatlich','quartalsweise','halbjährlich',
                        'jährlich','einmalig','bei Ereignis')),
    status          TEXT NOT NULL DEFAULT 'Aktiv'
                    CHECK(status IN ('Aktiv','Ausgelöst','Erledigt','Übersprungen','Inaktiv')),
    next_due_at     TEXT,
    last_triggered_at TEXT,
    triggered_value TEXT,
    triggered_at    TEXT,
    triggered_notes TEXT,
    calendar_exported INTEGER NOT NULL DEFAULT 0 CHECK(calendar_exported IN (0,1)),
    calendar_exported_at TEXT,
    is_system       INTEGER NOT NULL DEFAULT 0 CHECK(is_system IN (0,1)),
    created_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    updated_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    deleted_at      TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_triggers_id_mandate ON review_triggers(id, mandate_id);
CREATE INDEX IF NOT EXISTS idx_triggers_mandate ON review_triggers(mandate_id);
CREATE INDEX IF NOT EXISTS idx_triggers_status ON review_triggers(status);

-- ============================================================
-- 18. VERTRAGSDOKUMENTE
-- FIX v4: Composite FK supersedes_id, Signatur-CHECK verschärft
-- ============================================================

CREATE TABLE IF NOT EXISTS contract_documents (
    id              TEXT PRIMARY KEY,
    mandate_id      TEXT NOT NULL REFERENCES mandates(id) ON UPDATE CASCADE,
    document_type   TEXT NOT NULL CHECK(document_type IN (
                        'Beratungsvertrag','Anlagestrategie','Anlagerezept',
                        'Beratungsprotokoll','Risikoprofilierung',
                        'Override-Zustimmung','Eignungsprüfung','Sonstiges',
                        -- CERT-COST-PUBLICATION-001 (COST-ARTIFACT-EVIDENCE-001,
                        -- 2026-10-09): Standalone-Kostenausweis wird jetzt
                        -- render-once/archive-once via archive_generated_pdf()
                        -- archiviert, siehe schemas/review.py::ContractDocumentCreate.
                        'Kostenausweis',
                        -- H8 C-2 (2026-11-07): Kundeninformation Art. 8/9 FIDLEG,
                        -- archiviert via archive_generated_pdf() (Abgabenachweis).
                        'Kundeninformation')),
    title           TEXT NOT NULL,
    content_json    TEXT CHECK(content_json IS NULL OR json_valid(content_json)),
    pdf_path        TEXT,
    checksum_sha256 TEXT,
    pdf_generated_at TEXT,
    status          TEXT NOT NULL DEFAULT 'Entwurf'
                    CHECK(status IN ('Entwurf','Bereit','Teilweise unterzeichnet','Unterzeichnet','Archiviert')),
    signed_by_advisor INTEGER NOT NULL DEFAULT 0 CHECK(signed_by_advisor IN (0,1)),
    signed_by_client  INTEGER NOT NULL DEFAULT 0 CHECK(signed_by_client IN (0,1)),
    signed_at       TEXT,
    version         INTEGER NOT NULL DEFAULT 1 CHECK(version >= 1),
    -- FIX v4: Composite FK für supersedes_id
    supersedes_id   TEXT,
    created_by      TEXT NOT NULL REFERENCES users(id) ON UPDATE CASCADE,
    created_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    updated_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    deleted_at      TEXT,
    -- FIX v4: Verschärft — signed_at erfordert mind. einen Unterzeichner
    CHECK(
        (signed_at IS NULL AND signed_by_advisor = 0 AND signed_by_client = 0)
        OR
        (signed_at IS NOT NULL AND (signed_by_advisor = 1 OR signed_by_client = 1))
    ),
    FOREIGN KEY (supersedes_id, mandate_id) REFERENCES contract_documents(id, mandate_id) ON UPDATE CASCADE
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_docs_id_mandate ON contract_documents(id, mandate_id);
CREATE INDEX IF NOT EXISTS idx_documents_mandate ON contract_documents(mandate_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_documents_created_by ON contract_documents(created_by);

-- Advisory Log (FIX v4: document_id als FK)
CREATE TABLE IF NOT EXISTS advisory_log (
    id              TEXT PRIMARY KEY,
    mandate_id      TEXT NOT NULL REFERENCES mandates(id) ON UPDATE CASCADE,
    entry_type      TEXT NOT NULL CHECK(entry_type IN (
                        'Jahresreview','Quartalscheck','Strategie-Anpassung',
                        'Override-Entscheid','Ereignis-Reaktion','Drift-Entscheid',
                        'Zieländerung','Restriktionsänderung',
                        'Initialer Beratungsabschluss','Eignungsprüfung','Sonstiges')),
    title           TEXT NOT NULL,
    description     TEXT,
    decision        TEXT CHECK(decision IN (
                        'Keine Transaktion','Transaktion empfohlen','Strategie angepasst',
                        'Profil angepasst','Override bestätigt','Kein Handlungsbedarf')),
    trigger_id      TEXT,
    advisor_id      TEXT NOT NULL REFERENCES users(id) ON UPDATE CASCADE,
    client_signed   INTEGER NOT NULL DEFAULT 0 CHECK(client_signed IN (0,1)),
    client_signed_at TEXT,
    -- FIX v4: document_id jetzt als Composite FK
    document_id     TEXT,
    entry_date      TEXT NOT NULL DEFAULT (date('now')),
    -- U-FINMA-2.1 (2026-05-28): FIDLEG-Art.-16+17-Pflichtfelder
    entry_datetime               TEXT,
    duration_minutes             INTEGER,
    communication_channel        TEXT CHECK(communication_channel IS NULL OR communication_channel IN
                                     ('persoenlich','video','telefon','schriftlich','hybrid')),
    language                     TEXT CHECK(language IS NULL OR language IN ('de','fr','it','en')),
    location                     TEXT,
    participants_json            TEXT,
    topics_json                  TEXT,
    risk_warnings_given_json     TEXT,
    conflict_disclosure_ids_json TEXT,
    cost_disclosure_given        INTEGER NOT NULL DEFAULT 0 CHECK(cost_disclosure_given IN (0,1)),
    -- Bugfix 2026-08-07 (CEO/CFO/CIO-Audit): siehe models/review.py::AdvisoryLog.
    cost_disclosure_snapshot_json TEXT,
    suitability_check_id         TEXT REFERENCES suitability_checks(id) ON UPDATE CASCADE,
    integrity_hash               TEXT,
    retain_until                 TEXT,
    version                      INTEGER NOT NULL DEFAULT 1,
    supersedes_id                TEXT REFERENCES advisory_log(id),
    superseded_by_id             TEXT REFERENCES advisory_log(id),
    last_read_at                 TEXT,
    last_read_by                 TEXT REFERENCES users(id),
    -- RISK-PROFILE-SIGNOFF-001 (2026-10-20): System-Ereignis statt Beratungs-
    -- gespraech (z.B. 'risk_profile_signoff'); zaehlt nie als "letzter Termin".
    system_event                 TEXT,
    created_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    updated_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    FOREIGN KEY (trigger_id, mandate_id) REFERENCES review_triggers(id, mandate_id) ON UPDATE CASCADE,
    FOREIGN KEY (document_id, mandate_id) REFERENCES contract_documents(id, mandate_id) ON UPDATE CASCADE,
    CHECK((client_signed = 0 AND client_signed_at IS NULL) OR (client_signed = 1 AND client_signed_at IS NOT NULL))
);
CREATE INDEX IF NOT EXISTS idx_advisory_log_mandate ON advisory_log(mandate_id, entry_date DESC);
CREATE INDEX IF NOT EXISTS idx_advisory_log_trigger ON advisory_log(trigger_id);
CREATE INDEX IF NOT EXISTS idx_advisory_log_document ON advisory_log(document_id);
CREATE INDEX IF NOT EXISTS idx_advisory_log_active ON advisory_log(mandate_id, superseded_by_id);
CREATE INDEX IF NOT EXISTS idx_advisory_log_retain ON advisory_log(retain_until);
CREATE INDEX IF NOT EXISTS idx_advisory_log_suitability ON advisory_log(suitability_check_id);

-- ============================================================
-- 19. PRODUKTE & SUITABILITY
-- ============================================================

CREATE TABLE IF NOT EXISTS products (
    id              TEXT PRIMARY KEY,
    isin            TEXT COLLATE NOCASE,
    symbol          TEXT,
    product_name    TEXT NOT NULL,
    provider        TEXT,
    product_type    TEXT NOT NULL CHECK(product_type IN (
                        'ETF','Fonds','Einzeltitel','Strukturiertes Produkt',
                        'Anleihe','Cash','Immobilienfonds','Alternative Anlage','Sonstiges')),
    asset_class     TEXT NOT NULL CHECK(asset_class IN (
                        'Aktien','Obligationen','Immobilien','Alternative','Liquidität')),
    sub_asset_class TEXT,
    currency        TEXT NOT NULL DEFAULT 'CHF' CHECK(length(currency) = 3),
    ter_bps         INTEGER CHECK(ter_bps IS NULL OR ter_bps >= 0),
    sfdr_class      TEXT CHECK(sfdr_class IN ('6','8','9')),
    esg_rating      TEXT,
    is_active       INTEGER NOT NULL DEFAULT 1 CHECK(is_active IN (0,1)),
    created_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    updated_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    deleted_at      TEXT
);
-- D1-6 (H-328 P1-6): ISIN eindeutig je Tenant, nie global (gemeinsamer
-- Katalog = Bereich ''). Den Index ux_products_tenant_isin_active legt der
-- Runtime-Patch an (database.PRODUCT_ISIN_INDEX_DDL), weil products.tenant_id
-- erst dort hinzukommt; er entfernt auch den frueheren globalen Index
-- ux_products_isin_active bestehender Installationen.

CREATE TABLE IF NOT EXISTS product_suitability (
    id                      TEXT PRIMARY KEY,
    product_id              TEXT NOT NULL REFERENCES products(id) ON UPDATE CASCADE,
    profile_from            INTEGER NOT NULL CHECK(profile_from BETWEEN 1 AND 10),
    profile_to              INTEGER NOT NULL CHECK(profile_to BETWEEN 1 AND 10),
    advisory_allowed        INTEGER NOT NULL DEFAULT 1 CHECK(advisory_allowed IN (0,1)),
    discretionary_allowed   INTEGER NOT NULL DEFAULT 1 CHECK(discretionary_allowed IN (0,1)),
    requires_appropriateness INTEGER NOT NULL DEFAULT 0 CHECK(requires_appropriateness IN (0,1)),
    requires_override       INTEGER NOT NULL DEFAULT 0 CHECK(requires_override IN (0,1)),
    max_position_bps        INTEGER CHECK(max_position_bps IS NULL OR max_position_bps BETWEEN 0 AND 10000),
    notes                   TEXT,
    created_at              TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    updated_at              TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    CHECK(profile_from <= profile_to),
    UNIQUE(product_id, profile_from, profile_to)
);
CREATE INDEX IF NOT EXISTS idx_product_suitability_product ON product_suitability(product_id);

-- ============================================================
-- 20. EMPFOHLENE PORTFOLIOS
-- FIX v4: Composite FKs für assessment_id + target_allocation_id
-- ============================================================

CREATE TABLE IF NOT EXISTS recommendation_runs (
    id                          TEXT PRIMARY KEY,
    mandate_id                  TEXT NOT NULL,
    client_id                   TEXT NOT NULL,
    -- FIX v4: Composite FKs
    assessment_id               TEXT,
    target_allocation_id        TEXT,
    policy_id                   TEXT NOT NULL REFERENCES optimizer_policies(id) ON UPDATE CASCADE,
    capital_market_assumptions_id TEXT REFERENCES capital_market_assumptions(id) ON UPDATE CASCADE,
    run_type                    TEXT NOT NULL CHECK(run_type IN ('Initial','Review','WhatIf','Optimizer')),
    objective_summary           TEXT,
    optimizer_version           TEXT,
    -- Optimizer-Methodik für Dokumentation
    weighting_regime            TEXT CHECK(weighting_regime IN ('Equal-Weight','Ranked-Weight','Custom')),
    fee_assumptions_json        TEXT CHECK(fee_assumptions_json IS NULL OR json_valid(fee_assumptions_json)),
    fee_origin_json             TEXT CHECK(fee_origin_json IS NULL OR json_valid(fee_origin_json)),
    other_assets_included       INTEGER NOT NULL DEFAULT 0 CHECK(other_assets_included IN (0,1)),
    product_evidence_snapshot_id TEXT REFERENCES product_evidence_snapshots(id),
    product_evidence_hash       TEXT,
    product_evidence_status     TEXT,
    result_status               TEXT NOT NULL DEFAULT 'Draft'
                                CHECK(result_status IN ('Draft','Final','Rejected','Superseded')),
    created_by                  TEXT NOT NULL REFERENCES users(id) ON UPDATE CASCADE,
    created_at                  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    updated_at                  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    FOREIGN KEY (mandate_id, client_id) REFERENCES mandates(id, client_id) ON UPDATE CASCADE,
    FOREIGN KEY (assessment_id, mandate_id) REFERENCES risk_assessments(id, mandate_id) ON UPDATE CASCADE,
    FOREIGN KEY (target_allocation_id, mandate_id) REFERENCES target_allocations(id, mandate_id) ON UPDATE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_rec_runs_mandate ON recommendation_runs(mandate_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_rec_runs_assessment ON recommendation_runs(assessment_id);
CREATE INDEX IF NOT EXISTS idx_rec_runs_allocation ON recommendation_runs(target_allocation_id);

CREATE TABLE IF NOT EXISTS recommendation_positions (
    id                  TEXT PRIMARY KEY,
    run_id              TEXT NOT NULL REFERENCES recommendation_runs(id) ON UPDATE CASCADE,
    product_id          TEXT NOT NULL REFERENCES products(id) ON UPDATE CASCADE,
    -- FIX v4: asset_class entfernt (redundant zu products.asset_class)
    target_weight_bps   INTEGER NOT NULL CHECK(target_weight_bps BETWEEN 0 AND 10000),
    target_amount_rappen INTEGER CHECK(target_amount_rappen IS NULL OR target_amount_rappen >= 0),
    rationale           TEXT,
    created_at          TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    updated_at          TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    UNIQUE(run_id, product_id)
);
CREATE INDEX IF NOT EXISTS idx_rec_positions_run ON recommendation_positions(run_id);
CREATE INDEX IF NOT EXISTS idx_rec_positions_product ON recommendation_positions(product_id);

-- C-COMP-02: granulare, nach Freigabe unveraenderliche Produktevidenz und
-- unveraenderlicher Snapshot je Empfehlungslauf. Gleiche Spalten/Checks wie
-- ORM und Alembic 9f4c2a7e1b63; die Tenant-Trigger setzt der Laufzeit-Patch
-- (products.tenant_id fehlt im Rohschema).
CREATE TABLE IF NOT EXISTS product_evidence_items (
    id TEXT PRIMARY KEY,
    tenant_id TEXT REFERENCES tenants(id),
    product_id TEXT NOT NULL REFERENCES products(id),
    stable_instrument_id TEXT NOT NULL,
    share_class_id TEXT,
    jurisdiction TEXT NOT NULL,
    evidence_kind TEXT NOT NULL CHECK(evidence_kind IN ('instrument_identity','kid','costs','retrocession','suitability','liquidity','currency','sustainability','price_source')),
    source_type TEXT NOT NULL,
    source_reference TEXT NOT NULL,
    source_document_title TEXT NOT NULL,
    source_document_version TEXT,
    source_document_date TEXT,
    retrieved_at TEXT NOT NULL,
    source_document_sha256 TEXT NOT NULL,
    canonical_payload_json TEXT NOT NULL,
    canonical_payload_hash TEXT NOT NULL,
    as_of TEXT NOT NULL,
    valid_from TEXT NOT NULL,
    valid_until TEXT,
    status TEXT NOT NULL DEFAULT 'draft' CHECK(status IN ('draft','approved','retired','revoked')),
    note TEXT,
    created_by TEXT NOT NULL REFERENCES users(id),
    created_at TEXT NOT NULL,
    approved_by TEXT REFERENCES users(id),
    approved_at TEXT,
    approval_mode TEXT,
    supersedes_id TEXT REFERENCES product_evidence_items(id),
    retired_or_revoked_by TEXT REFERENCES users(id),
    retired_or_revoked_at TEXT,
    reason_code TEXT,
    updated_at TEXT NOT NULL,
    CHECK(valid_until IS NULL OR valid_until >= valid_from),
    CHECK(length(source_document_sha256) = 64 AND length(canonical_payload_hash) = 64 AND ltrim(source_document_sha256, '0123456789abcdef') = '' AND ltrim(canonical_payload_hash, '0123456789abcdef') = ''),
    CHECK(status = 'draft' OR (approved_by IS NOT NULL AND approved_at IS NOT NULL AND approval_mode IS NOT NULL AND approval_mode IN ('four_eyes', 'single_approver_attested'))),
    CHECK(approved_by IS NULL OR approved_by <> created_by OR COALESCE(approval_mode, '') = 'single_approver_attested'),
    CHECK(status NOT IN ('retired', 'revoked') OR (retired_or_revoked_by IS NOT NULL AND retired_or_revoked_at IS NOT NULL AND reason_code IS NOT NULL))
);
CREATE INDEX IF NOT EXISTS ix_product_evidence_item_lookup ON product_evidence_items(product_id, tenant_id, jurisdiction, evidence_kind, status);
CREATE UNIQUE INDEX IF NOT EXISTS ux_product_evidence_item_active_tenant ON product_evidence_items(product_id, stable_instrument_id, COALESCE(share_class_id, ''), tenant_id, jurisdiction, evidence_kind, as_of) WHERE tenant_id IS NOT NULL AND status = 'approved';
CREATE UNIQUE INDEX IF NOT EXISTS ux_product_evidence_item_active_global ON product_evidence_items(product_id, stable_instrument_id, COALESCE(share_class_id, ''), jurisdiction, evidence_kind, as_of) WHERE tenant_id IS NULL AND status = 'approved';
CREATE TRIGGER IF NOT EXISTS trg_product_evidence_immutable_update BEFORE UPDATE ON product_evidence_items FOR EACH ROW WHEN OLD.status <> 'draft' AND NOT (OLD.status = 'approved' AND NEW.status IN ('retired','revoked') AND NEW.id IS OLD.id AND NEW.tenant_id IS OLD.tenant_id AND NEW.product_id IS OLD.product_id AND NEW.stable_instrument_id IS OLD.stable_instrument_id AND NEW.share_class_id IS OLD.share_class_id AND NEW.jurisdiction IS OLD.jurisdiction AND NEW.evidence_kind IS OLD.evidence_kind AND NEW.source_type IS OLD.source_type AND NEW.source_reference IS OLD.source_reference AND NEW.source_document_title IS OLD.source_document_title AND NEW.source_document_version IS OLD.source_document_version AND NEW.source_document_date IS OLD.source_document_date AND NEW.retrieved_at IS OLD.retrieved_at AND NEW.source_document_sha256 IS OLD.source_document_sha256 AND NEW.canonical_payload_json IS OLD.canonical_payload_json AND NEW.canonical_payload_hash IS OLD.canonical_payload_hash AND NEW.as_of IS OLD.as_of AND NEW.valid_from IS OLD.valid_from AND NEW.valid_until IS OLD.valid_until AND NEW.note IS OLD.note AND NEW.created_by IS OLD.created_by AND NEW.created_at IS OLD.created_at AND NEW.approved_by IS OLD.approved_by AND NEW.approved_at IS OLD.approved_at AND NEW.approval_mode IS OLD.approval_mode AND NEW.supersedes_id IS OLD.supersedes_id) BEGIN SELECT RAISE(ABORT, 'product_evidence_items: freigegebener Nachweis ist unveränderlich'); END;
CREATE TRIGGER IF NOT EXISTS trg_product_evidence_immutable_delete BEFORE DELETE ON product_evidence_items FOR EACH ROW WHEN OLD.status <> 'draft' BEGIN SELECT RAISE(ABORT, 'product_evidence_items: freigegebener Nachweis ist unveränderlich'); END;

CREATE TABLE IF NOT EXISTS product_evidence_snapshots (
    id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL REFERENCES tenants(id),
    mandate_id TEXT NOT NULL,
    recommendation_run_id TEXT NOT NULL,
    product_ids_json TEXT NOT NULL,
    item_ids_json TEXT NOT NULL,
    item_hashes_json TEXT NOT NULL,
    eligibility_snapshot_id TEXT,
    cost_snapshot_id TEXT,
    conflict_snapshot_id TEXT,
    as_of TEXT NOT NULL,
    evaluated_at TEXT NOT NULL,
    expires_at TEXT,
    status TEXT NOT NULL CHECK(status IN ('verified','missing','stale','conflict','revoked','hash_mismatch')),
    reason_codes_json TEXT NOT NULL DEFAULT '[]',
    canonical_payload_json TEXT NOT NULL,
    product_evidence_hash TEXT NOT NULL UNIQUE,
    schema_version TEXT NOT NULL DEFAULT 'ares-product-evidence/v1',
    evaluator_version TEXT NOT NULL DEFAULT 'ares-product-evidence/1',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_product_evidence_snapshot_run ON product_evidence_snapshots(recommendation_run_id);
CREATE TRIGGER IF NOT EXISTS trg_product_evidence_snapshot_immutable_update BEFORE UPDATE ON product_evidence_snapshots FOR EACH ROW BEGIN SELECT RAISE(ABORT, 'product_evidence_snapshots: Snapshot ist unveränderlich'); END;
CREATE TRIGGER IF NOT EXISTS trg_product_evidence_snapshot_immutable_delete BEFORE DELETE ON product_evidence_snapshots FOR EACH ROW BEGIN SELECT RAISE(ABORT, 'product_evidence_snapshots: Snapshot ist unveränderlich'); END;
-- C-COMP-02 (6.3, Alembic 4b8e2d6f1a9c): neue Saetze nur mit gebundenen Dimensions-
-- Snapshots (Schema 2). Identitaetstrigger der Nachweise (6.4) setzt der Laufzeit-
-- Patch, weil products.isin/figi/share_class_figi im Rohschema erst dort entstehen.
CREATE TRIGGER IF NOT EXISTS trg_product_evidence_snapshot_binding_insert BEFORE INSERT ON product_evidence_snapshots FOR EACH ROW WHEN NOT ((NEW.eligibility_snapshot_id IS NOT NULL AND substr(NEW.eligibility_snapshot_id, 1, 12) = 'eligibility:' AND length(NEW.eligibility_snapshot_id) = 76 AND ltrim(substr(NEW.eligibility_snapshot_id, 13), '0123456789abcdef') = '') AND (NEW.cost_snapshot_id IS NOT NULL AND substr(NEW.cost_snapshot_id, 1, 5) = 'cost:' AND length(NEW.cost_snapshot_id) = 69 AND ltrim(substr(NEW.cost_snapshot_id, 6), '0123456789abcdef') = '') AND (NEW.conflict_snapshot_id IS NOT NULL AND substr(NEW.conflict_snapshot_id, 1, 9) = 'conflict:' AND length(NEW.conflict_snapshot_id) = 73 AND ltrim(substr(NEW.conflict_snapshot_id, 10), '0123456789abcdef') = '') AND NEW.schema_version = 'ares-product-evidence/v2') BEGIN SELECT RAISE(ABORT, 'product_evidence_snapshots: Eignungs-, Kosten- und Konfliktsnapshot muessen gebunden sein (Schema ares-product-evidence/v2)'); END;

-- ============================================================
-- 21. REPORT ARCHIV
-- ============================================================

CREATE TABLE IF NOT EXISTS report_archive (
    id              TEXT PRIMARY KEY,
    mandate_id      TEXT NOT NULL REFERENCES mandates(id) ON UPDATE CASCADE,
    run_id          TEXT REFERENCES recommendation_runs(id) ON UPDATE CASCADE,
    document_id     TEXT,
    report_type     TEXT NOT NULL CHECK(report_type IN (
                        'Beratungsreport','Anlagevorschlag','Risikoprofil',
                        'Review','Eignungsprüfung','Sonstiges')),
    file_path       TEXT NOT NULL,
    checksum_sha256 TEXT,
    generated_by    TEXT NOT NULL REFERENCES users(id) ON UPDATE CASCADE,
    generated_at    TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    delivered_at    TEXT,
    deleted_at      TEXT,
    FOREIGN KEY (document_id, mandate_id) REFERENCES contract_documents(id, mandate_id) ON UPDATE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_report_archive_mandate ON report_archive(mandate_id, generated_at DESC);
CREATE INDEX IF NOT EXISTS idx_report_archive_run ON report_archive(run_id);
CREATE INDEX IF NOT EXISTS idx_report_archive_document ON report_archive(document_id);

-- ============================================================
-- 22. AUDIT LOG (immutable)
-- ============================================================

CREATE TABLE IF NOT EXISTS audit_log (
    id          TEXT PRIMARY KEY,
    user_id     TEXT REFERENCES users(id) ON UPDATE CASCADE,
    user_name   TEXT NOT NULL,
    table_name  TEXT NOT NULL,
    record_id   TEXT NOT NULL,
    -- Bugfix 2026-08-07 (CEO/CFO/CIO-Audit): die urspruengliche Liste deckte
    -- nur 6 der 32 codebase-weit tatsaechlich genutzten action-Werte ab --
    -- praktisch jeder Admin-Endpunkt (Policy aktivieren/klonen, House-Matrix
    -- ersetzen, FX-Upsert, 2FA-Aktionen, Invites, Marktdaten-Refresh/-Purge
    -- etc.) crashte auf einer echten Bootstrap-DB mit IntegrityError, weil
    -- die pytest-Suite meist Base.metadata.create_all() (keine CHECK-
    -- Constraints) statt dieses Rohschemas nutzt.
    action      TEXT NOT NULL CHECK(action IN (
        'CREATE','UPDATE','DELETE','LOGIN','EXPORT','PASSWORD_RESET',
        '2FA_DISABLE','2FA_ENABLE','2FA_RECOVERY_REGEN','2FA_RECOVERY_USED',
        'ACTIVATE','APPROVE','BACKFILL','BACKUP','CLIENT_ERASE','CLONE',
        'DB_OPTIMIZE','FOUNDATION_EXAMPLE','FOUNDATION_PURGE','INVITE',
        'INVITE_ACCEPT','INVITE_RESEND','INVITE_REVOKE','MARKET_DATA_PURGE',
        'MARKET_DATA_REFRESH','OPTIMIZER_MODE_CHANGE','PASSWORD_CHANGE',
        'PASSWORD_RESET_CONFIRM','PASSWORD_RESET_REQUEST','REPLACE',
        'REPLACE_ALL','SENSITIVITY','SUPPORT_BUNDLE','UPSERT','COMPROMISE','INSERT','lifecycle_decision'
        -- C-890-01 N-897-15: 'COMPROMISE' (Widerruf wegen Kompromittierung),
        -- 'INSERT' (Eignungs-Override, routers/eligibility_overrides.py) und
        -- 'lifecycle_decision' (Zielstatus, services/goal_lifecycle_transitions.py)
        -- -- beide letzteren scheiterten bisher auf echten Installationen.
        -- DSG Art. 32 (2026-08-15): 'CLIENT_ERASE' hinzugefuegt fuer
        -- POST /clients/{id}/erase (services/client_erasure.py).
    )),
    field_name  TEXT,
    old_value   TEXT,
    new_value   TEXT,
    mandate_id  TEXT,
    client_id   TEXT,
    created_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);
CREATE INDEX IF NOT EXISTS idx_audit_record ON audit_log(table_name, record_id);
CREATE INDEX IF NOT EXISTS idx_audit_user ON audit_log(user_id);
CREATE INDEX IF NOT EXISTS idx_audit_time ON audit_log(created_at);
CREATE INDEX IF NOT EXISTS idx_audit_mandate ON audit_log(mandate_id);
-- U-38 (2026-06-01): Composite-Index fuer typische FINMA-Compliance-Queries
-- "alle Audit-Eintraege fuer Mandat X auf Tabelle Y" (DSG-Export, Audit-
-- Trail-Verifikation). idx_audit_mandate allein reicht nicht weil SQLite
-- danach noch table_name filtern muss.
CREATE INDEX IF NOT EXISTS idx_audit_mandate_table ON audit_log(mandate_id, table_name);

-- ============================================================
-- 22b. ADVISORY-REPORT BERATER-OVERRIDES (Sprint U-P28)
-- ============================================================

-- Eine Zeile pro Mandat (UNIQUE) mit Berater-individuellen Texten fuer den
-- Advisory-Report. Leere Felder fallen auf den Auto-Default-Text des
-- Aggregators zurueck.
CREATE TABLE IF NOT EXISTS mandate_report_notes (
    id                              TEXT PRIMARY KEY,
    mandate_id                      TEXT NOT NULL UNIQUE REFERENCES mandates(id) ON UPDATE CASCADE,
    aa_anmerkungen                  TEXT,
    waehrungen_erklaerung           TEXT,
    branchen_analyse                TEXT,
    vorgehen_block_optimierungen    TEXT,
    vorgehen_block_zielstrategie    TEXT,
    vorgehen_offene_fragen_json     TEXT,
    vorgehen_naechster_termin       TEXT,
    vorgehen_todos_json             TEXT,
    vorgehen_dokumente_json         TEXT,
    last_edited_by                  TEXT NOT NULL REFERENCES users(id) ON UPDATE CASCADE,
    last_edited_at                  TEXT NOT NULL,
    created_at                      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    updated_at                      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
);
CREATE INDEX IF NOT EXISTS idx_mandate_report_notes_mandate ON mandate_report_notes(mandate_id);

-- ============================================================
-- 23. SYSTEM KONFIGURATION
-- ============================================================

CREATE TABLE IF NOT EXISTS system_config (
    key         TEXT PRIMARY KEY,
    value       TEXT NOT NULL,
    description TEXT,
    updated_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    updated_by  TEXT REFERENCES users(id) ON UPDATE CASCADE
);

INSERT OR IGNORE INTO system_config (key, value, description, updated_at, updated_by) VALUES
('version',                '4.0.0',    'Ares App Version',                                               strftime('%Y-%m-%dT%H:%M:%fZ','now'), NULL),
('schema_version',         '4.0.0',    'Datenbankschema Version',                                        strftime('%Y-%m-%dT%H:%M:%fZ','now'), NULL),
('default_currency',       'CHF',      'Standard-Währung',                                               strftime('%Y-%m-%dT%H:%M:%fZ','now'), NULL),
('default_language',       'DE',       'Standard-Sprache',                                               strftime('%Y-%m-%dT%H:%M:%fZ','now'), NULL),
('knowledge_review_months','24',       'Monate bis FIDLEG Kenntnisse neu bestätigt werden müssen',        strftime('%Y-%m-%dT%H:%M:%fZ','now'), NULL),
('drift_threshold_bps',    '500',      'Standard Drift-Schwelle in Basispunkten (5%)',                    strftime('%Y-%m-%dT%H:%M:%fZ','now'), NULL),
('annual_review_month',    '9',        'Monat für Jahresreview (1-12)',                                   strftime('%Y-%m-%dT%H:%M:%fZ','now'), NULL),
('backup_enabled',         '1',        'Automatisches Backup aktiviert',                                 strftime('%Y-%m-%dT%H:%M:%fZ','now'), NULL),
('encryption_enabled',     '1',        'Datenbankverschlüsselung aktiviert',                             strftime('%Y-%m-%dT%H:%M:%fZ','now'), NULL),
('ombudsman_body',         'OFD',      'Standardmässige Ombudsstelle (OFD oder SwissFinO)',               strftime('%Y-%m-%dT%H:%M:%fZ','now'), NULL),
('adviser_register_body',  'FINMA',    'Beraterregister-Stelle',                                         strftime('%Y-%m-%dT%H:%M:%fZ','now'), NULL);

-- ============================================================
-- 24. VIEWS
-- ============================================================

CREATE VIEW IF NOT EXISTS v_client_wealth_summary AS
SELECT
    c.id AS client_id,
    c.first_name || ' ' || c.last_name AS client_name,
    c.client_classification,
    COALESCE(SUM(CASE WHEN wp.assignment != 'Verbindlichkeit' THEN wp.current_value_rappen ELSE 0 END),0) AS gross_wealth_rappen,
    COALESCE(SUM(CASE WHEN wp.assignment = 'Verbindlichkeit' THEN wp.current_value_rappen ELSE 0 END),0) AS liabilities_rappen,
    COALESCE(SUM(CASE WHEN wp.assignment != 'Verbindlichkeit' THEN wp.current_value_rappen ELSE 0 END),0)
    - COALESCE(SUM(CASE WHEN wp.assignment = 'Verbindlichkeit' THEN wp.current_value_rappen ELSE 0 END),0) AS net_worth_rappen,
    COALESCE(SUM(CASE WHEN wp.assignment = 'Beratungsvermögen' THEN wp.current_value_rappen ELSE 0 END),0) AS advisory_wealth_rappen
FROM clients c
LEFT JOIN wealth_positions wp ON wp.client_id = c.id AND wp.deleted_at IS NULL AND wp.is_active = 1
WHERE c.deleted_at IS NULL
GROUP BY c.id;

CREATE VIEW IF NOT EXISTS v_client_cashflow_surplus AS
SELECT
    c.id AS client_id,
    c.first_name || ' ' || c.last_name AS client_name,
    COALESCE(SUM(CASE WHEN cf.cashflow_type = 'Income' THEN cf.amount_rappen ELSE 0 END),0) AS total_income_rappen,
    COALESCE(SUM(CASE WHEN cf.cashflow_type = 'Expense' THEN cf.amount_rappen ELSE 0 END),0) AS total_expense_rappen,
    COALESCE(SUM(CASE WHEN cf.cashflow_type = 'Income' THEN cf.amount_rappen ELSE 0 END),0)
    - COALESCE(SUM(CASE WHEN cf.cashflow_type = 'Expense' THEN cf.amount_rappen ELSE 0 END),0) AS surplus_rappen
FROM clients c
LEFT JOIN cashflows cf ON cf.client_id = c.id AND cf.deleted_at IS NULL AND cf.is_active = 1
WHERE c.deleted_at IS NULL
GROUP BY c.id;

CREATE VIEW IF NOT EXISTS v_active_triggers AS
SELECT rt.*, c.first_name || ' ' || c.last_name AS client_name, m.mandate_number
FROM review_triggers rt
JOIN mandates m ON m.id = rt.mandate_id
JOIN clients c ON c.id = m.client_id
WHERE rt.status IN ('Aktiv','Ausgelöst') AND rt.deleted_at IS NULL
  AND m.deleted_at IS NULL AND c.deleted_at IS NULL
ORDER BY CASE rt.status WHEN 'Ausgelöst' THEN 0 ELSE 1 END, rt.next_due_at;

-- ============================================================
-- 25. TRIGGER: IMMUTABILITY
-- ============================================================

CREATE TRIGGER IF NOT EXISTS trg_audit_log_no_update
BEFORE UPDATE ON audit_log FOR EACH ROW
BEGIN SELECT RAISE(ABORT, 'audit_log is immutable'); END;

CREATE TRIGGER IF NOT EXISTS trg_audit_log_no_delete
BEFORE DELETE ON audit_log FOR EACH ROW
BEGIN SELECT RAISE(ABORT, 'audit_log is immutable'); END;

-- ============================================================
-- 26. TRIGGER: CROSS-REFERENCE VALIDATION
-- ============================================================

CREATE TRIGGER IF NOT EXISTS trg_mortgage_validate_insert
BEFORE INSERT ON wealth_positions FOR EACH ROW
WHEN NEW.mortgage_linked_property_id IS NOT NULL
BEGIN
    SELECT CASE WHEN NOT EXISTS (
        SELECT 1 FROM wealth_positions wp
        WHERE wp.id = NEW.mortgage_linked_property_id
          AND wp.client_id = NEW.client_id
          AND wp.position_type = 'Immobilien'
          AND wp.is_active = 1
          AND wp.deleted_at IS NULL
    ) THEN RAISE(ABORT, 'mortgage_linked_property_id muss auf eine aktive Immobilien-Position desselben Kunden zeigen') END;
END;

CREATE TRIGGER IF NOT EXISTS trg_mortgage_validate_update
BEFORE UPDATE OF mortgage_linked_property_id, client_id ON wealth_positions FOR EACH ROW
WHEN NEW.mortgage_linked_property_id IS NOT NULL
BEGIN
    SELECT CASE WHEN NOT EXISTS (
        SELECT 1 FROM wealth_positions wp
        WHERE wp.id = NEW.mortgage_linked_property_id
          AND wp.client_id = NEW.client_id
          AND wp.position_type = 'Immobilien'
          AND wp.is_active = 1
          AND wp.deleted_at IS NULL
    ) THEN RAISE(ABORT, 'mortgage_linked_property_id muss auf eine aktive Immobilien-Position desselben Kunden zeigen') END;
END;

-- ============================================================
-- 27. TRIGGER: AUTO updated_at
-- ============================================================

CREATE TRIGGER IF NOT EXISTS trg_users_uat AFTER UPDATE ON users FOR EACH ROW WHEN NEW.updated_at = OLD.updated_at BEGIN UPDATE users SET updated_at = strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE id = NEW.id; END;
CREATE TRIGGER IF NOT EXISTS trg_clients_uat AFTER UPDATE ON clients FOR EACH ROW WHEN NEW.updated_at = OLD.updated_at BEGIN UPDATE clients SET updated_at = strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE id = NEW.id; END;
CREATE TRIGGER IF NOT EXISTS trg_mandates_uat AFTER UPDATE ON mandates FOR EACH ROW WHEN NEW.updated_at = OLD.updated_at BEGIN UPDATE mandates SET updated_at = strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE id = NEW.id; END;
CREATE TRIGGER IF NOT EXISTS trg_client_knowledge_uat AFTER UPDATE ON client_knowledge FOR EACH ROW WHEN NEW.updated_at = OLD.updated_at BEGIN UPDATE client_knowledge SET updated_at = strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE id = NEW.id; END;
CREATE TRIGGER IF NOT EXISTS trg_risk_assessments_uat AFTER UPDATE ON risk_assessments FOR EACH ROW WHEN NEW.updated_at = OLD.updated_at BEGIN UPDATE risk_assessments SET updated_at = strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE id = NEW.id; END;
CREATE TRIGGER IF NOT EXISTS trg_investment_preferences_uat AFTER UPDATE ON investment_preferences FOR EACH ROW WHEN NEW.updated_at = OLD.updated_at BEGIN UPDATE investment_preferences SET updated_at = strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE id = NEW.id; END;
CREATE TRIGGER IF NOT EXISTS trg_investment_restrictions_uat AFTER UPDATE ON investment_restrictions FOR EACH ROW WHEN NEW.updated_at = OLD.updated_at BEGIN UPDATE investment_restrictions SET updated_at = strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE id = NEW.id; END;
CREATE TRIGGER IF NOT EXISTS trg_asset_class_focus_uat AFTER UPDATE ON asset_class_focus FOR EACH ROW WHEN NEW.updated_at = OLD.updated_at BEGIN UPDATE asset_class_focus SET updated_at = strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE id = NEW.id; END;
CREATE TRIGGER IF NOT EXISTS trg_wealth_positions_uat AFTER UPDATE ON wealth_positions FOR EACH ROW WHEN NEW.updated_at = OLD.updated_at BEGIN UPDATE wealth_positions SET updated_at = strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE id = NEW.id; END;
CREATE TRIGGER IF NOT EXISTS trg_cashflows_uat AFTER UPDATE ON cashflows FOR EACH ROW WHEN NEW.updated_at = OLD.updated_at BEGIN UPDATE cashflows SET updated_at = strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE id = NEW.id; END;
CREATE TRIGGER IF NOT EXISTS trg_goals_uat AFTER UPDATE ON goals FOR EACH ROW WHEN NEW.updated_at = OLD.updated_at BEGIN UPDATE goals SET updated_at = strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE id = NEW.id; END;
CREATE TRIGGER IF NOT EXISTS trg_planning_assumptions_uat AFTER UPDATE ON planning_assumptions FOR EACH ROW WHEN NEW.updated_at = OLD.updated_at BEGIN UPDATE planning_assumptions SET updated_at = strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE id = NEW.id; END;
CREATE TRIGGER IF NOT EXISTS trg_optimizer_policies_uat AFTER UPDATE ON optimizer_policies FOR EACH ROW WHEN NEW.updated_at = OLD.updated_at BEGIN UPDATE optimizer_policies SET updated_at = strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE id = NEW.id; END;
CREATE TRIGGER IF NOT EXISTS trg_target_allocations_uat AFTER UPDATE ON target_allocations FOR EACH ROW WHEN NEW.updated_at = OLD.updated_at BEGIN UPDATE target_allocations SET updated_at = strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE id = NEW.id; END;
CREATE TRIGGER IF NOT EXISTS trg_capital_market_assumptions_uat AFTER UPDATE ON capital_market_assumptions FOR EACH ROW WHEN NEW.updated_at = OLD.updated_at BEGIN UPDATE capital_market_assumptions SET updated_at = strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE id = NEW.id; END;
CREATE TRIGGER IF NOT EXISTS trg_building_blocks_uat AFTER UPDATE ON building_blocks FOR EACH ROW WHEN NEW.updated_at = OLD.updated_at BEGIN UPDATE building_blocks SET updated_at = strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE id = NEW.id; END;
CREATE TRIGGER IF NOT EXISTS trg_house_matrix_uat AFTER UPDATE ON house_matrix FOR EACH ROW WHEN NEW.updated_at = OLD.updated_at BEGIN UPDATE house_matrix SET updated_at = strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE id = NEW.id; END;
CREATE TRIGGER IF NOT EXISTS trg_review_triggers_uat AFTER UPDATE ON review_triggers FOR EACH ROW WHEN NEW.updated_at = OLD.updated_at BEGIN UPDATE review_triggers SET updated_at = strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE id = NEW.id; END;
CREATE TRIGGER IF NOT EXISTS trg_advisory_log_uat AFTER UPDATE ON advisory_log FOR EACH ROW WHEN NEW.updated_at = OLD.updated_at BEGIN UPDATE advisory_log SET updated_at = strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE id = NEW.id; END;
CREATE TRIGGER IF NOT EXISTS trg_contract_documents_uat AFTER UPDATE ON contract_documents FOR EACH ROW WHEN NEW.updated_at = OLD.updated_at BEGIN UPDATE contract_documents SET updated_at = strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE id = NEW.id; END;
CREATE TRIGGER IF NOT EXISTS trg_suitability_checks_uat AFTER UPDATE ON suitability_checks FOR EACH ROW WHEN NEW.updated_at = OLD.updated_at BEGIN UPDATE suitability_checks SET updated_at = strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE id = NEW.id; END;
CREATE TRIGGER IF NOT EXISTS trg_coi_disclosures_uat AFTER UPDATE ON conflict_of_interest_disclosures FOR EACH ROW WHEN NEW.updated_at = OLD.updated_at BEGIN UPDATE conflict_of_interest_disclosures SET updated_at = strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE id = NEW.id; END;
CREATE TRIGGER IF NOT EXISTS trg_adviser_reg_uat AFTER UPDATE ON adviser_registrations FOR EACH ROW WHEN NEW.updated_at = OLD.updated_at BEGIN UPDATE adviser_registrations SET updated_at = strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE id = NEW.id; END;
CREATE TRIGGER IF NOT EXISTS trg_products_uat AFTER UPDATE ON products FOR EACH ROW WHEN NEW.updated_at = OLD.updated_at BEGIN UPDATE products SET updated_at = strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE id = NEW.id; END;
CREATE TRIGGER IF NOT EXISTS trg_product_suitability_uat AFTER UPDATE ON product_suitability FOR EACH ROW WHEN NEW.updated_at = OLD.updated_at BEGIN UPDATE product_suitability SET updated_at = strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE id = NEW.id; END;
CREATE TRIGGER IF NOT EXISTS trg_recommendation_runs_uat AFTER UPDATE ON recommendation_runs FOR EACH ROW WHEN NEW.updated_at = OLD.updated_at BEGIN UPDATE recommendation_runs SET updated_at = strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE id = NEW.id; END;
CREATE TRIGGER IF NOT EXISTS trg_recommendation_positions_uat AFTER UPDATE ON recommendation_positions FOR EACH ROW WHEN NEW.updated_at = OLD.updated_at BEGIN UPDATE recommendation_positions SET updated_at = strftime('%Y-%m-%dT%H:%M:%fZ','now') WHERE id = NEW.id; END;

-- ============================================================
-- PRICE HISTORY (added for automated market data refresh)
-- ============================================================
CREATE TABLE IF NOT EXISTS price_history (
    id              TEXT PRIMARY KEY,
    product_id      TEXT NOT NULL REFERENCES products(id) ON UPDATE CASCADE ON DELETE CASCADE,
    price_date      TEXT NOT NULL,
    price_rappen    INTEGER NOT NULL,
    currency        TEXT NOT NULL DEFAULT 'CHF',
    source          TEXT NOT NULL DEFAULT 'yfinance',
    fetched_at      TEXT NOT NULL,
    UNIQUE(product_id, price_date, source)
);

CREATE INDEX IF NOT EXISTS ix_price_history_product_date
    ON price_history(product_id, price_date);

-- ============================================================
-- CMA-001 (2026-10-27): CMA_POLICY-Modell (models/cma_policy.py).
-- Versionierte Policy je CMA-Version, Komponentenledger, append-only
-- Vier-Augen-Freigaben. Keine Werte; Alembic b5d2e8f1c4a7 fuer PostgreSQL.
-- ============================================================
CREATE TABLE IF NOT EXISTS cma_policies (
    id                            TEXT PRIMARY KEY,
    policy_id                     TEXT NOT NULL,
    version                       INTEGER NOT NULL,
    status                        TEXT NOT NULL,
    capital_market_assumptions_id TEXT NOT NULL REFERENCES capital_market_assumptions(id),
    correlation_policy_ref        TEXT,
    valid_from                    TEXT NOT NULL,
    valid_until                   TEXT,
    data_as_of                    TEXT NOT NULL,
    base_currency                 TEXT NOT NULL,
    return_basis                  TEXT NOT NULL,
    fee_basis                     TEXT NOT NULL,
    method_version                TEXT NOT NULL,
    sources_json                  TEXT NOT NULL,
    rationale                     TEXT NOT NULL,
    impact_report_ref             TEXT,
    supersedes_id                 TEXT REFERENCES cma_policies(id),
    expiry_rule                   TEXT,
    exception_rule                TEXT,
    rollback_rule                 TEXT,
    content_hash                  TEXT,
    created_by                    TEXT NOT NULL REFERENCES users(id),
    created_at                    TEXT NOT NULL,
    updated_at                    TEXT NOT NULL,
    validated_by                  TEXT REFERENCES users(id),
    validated_at                  TEXT,
    approved_at                   TEXT,
    activated_by                  TEXT REFERENCES users(id),
    activated_at                  TEXT,
    retired_at                    TEXT,
    revoked_by                    TEXT REFERENCES users(id),
    revoked_at                    TEXT,
    revocation_reason             TEXT,
    CONSTRAINT uq_cma_policies_policy_version UNIQUE (policy_id, version)
);
CREATE INDEX IF NOT EXISTS ix_cma_policies_cma_status
    ON cma_policies(capital_market_assumptions_id, status);

CREATE TABLE IF NOT EXISTS cma_policy_components (
    id              TEXT PRIMARY KEY,
    policy_row_id   TEXT NOT NULL REFERENCES cma_policies(id),
    asset_key       TEXT NOT NULL,
    component       TEXT NOT NULL,
    value_bps       INTEGER NOT NULL,
    unit            TEXT NOT NULL,
    horizon_years   INTEGER NOT NULL,
    method          TEXT NOT NULL,
    source          TEXT NOT NULL,
    sign            TEXT NOT NULL,
    confidence      TEXT,
    range_min_bps   INTEGER NOT NULL,
    range_max_bps   INTEGER NOT NULL,
    created_at      TEXT NOT NULL,
    CONSTRAINT uq_cma_policy_components_asset_component UNIQUE (policy_row_id, asset_key, component)
);

CREATE TABLE IF NOT EXISTS cma_policy_approvals (
    id              TEXT PRIMARY KEY,
    policy_row_id   TEXT NOT NULL REFERENCES cma_policies(id),
    approver_id     TEXT NOT NULL REFERENCES users(id),
    approved_at     TEXT NOT NULL,
    rationale       TEXT NOT NULL,
    content_hash    TEXT NOT NULL,
    CONSTRAINT uq_cma_policy_approvals_approver UNIQUE (policy_row_id, approver_id)
);
CREATE TRIGGER IF NOT EXISTS trg_cma_policy_approvals_no_update
BEFORE UPDATE ON cma_policy_approvals FOR EACH ROW
BEGIN SELECT RAISE(ABORT, 'cma_policy_approvals is immutable'); END;
CREATE TRIGGER IF NOT EXISTS trg_cma_policy_approvals_no_delete
BEFORE DELETE ON cma_policy_approvals FOR EACH ROW
BEGIN SELECT RAISE(ABORT, 'cma_policy_approvals is immutable'); END;


-- ============================================================
-- H-206 S1/S2 (2026-11-28): Referenzpakete der Risikoparameter
-- (models/reference_package.py). Inhalt/Hash unveraenderlich, Status nur
-- vorwaerts, Vier-Augen-Freigabe, append-only Entscheidungskette. Global
-- wie optimizer_policies; Alembic a7c3e9f1d2b4 fuer PostgreSQL.
-- ============================================================
CREATE TABLE IF NOT EXISTS reference_packages (
    id VARCHAR NOT NULL,
    package_id VARCHAR NOT NULL,
    package_version INTEGER NOT NULL,
    format_version VARCHAR NOT NULL,
    canonical_payload_json VARCHAR NOT NULL,
    content_sha256 VARCHAR(64) NOT NULL,
    source_filename VARCHAR,
    status VARCHAR NOT NULL,
    prepared_by VARCHAR NOT NULL,
    prepared_at VARCHAR NOT NULL,
    submitted_by VARCHAR,
    submitted_at VARCHAR,
    released_by VARCHAR,
    released_at VARCHAR,
    rejected_by VARCHAR,
    rejected_at VARCHAR,
    rejection_reason VARCHAR,
    revoked_by VARCHAR,
    revoked_at VARCHAR,
    revocation_reason VARCHAR,
    superseded_at VARCHAR,
    superseded_by_id VARCHAR,
    materialized_policy_id VARCHAR,
    created_at VARCHAR NOT NULL,
    updated_at VARCHAR NOT NULL,
    PRIMARY KEY (id),
    CONSTRAINT uq_reference_packages_id_version UNIQUE (package_id, package_version),
    CONSTRAINT uq_reference_packages_content_sha256 UNIQUE (content_sha256),
    CONSTRAINT ck_reference_packages_status CHECK (status IN ('DRAFT','SUBMITTED','RELEASED','REJECTED','REVOKED','SUPERSEDED')),
    CONSTRAINT ck_reference_packages_hash_hex CHECK (length(content_sha256) = 64 AND ltrim(content_sha256, '0123456789abcdef') = ''),
    CONSTRAINT ck_reference_packages_four_eyes CHECK (status NOT IN ('RELEASED','SUPERSEDED','REVOKED') OR (released_by IS NOT NULL AND released_at IS NOT NULL AND released_by <> prepared_by)),
    CONSTRAINT ck_reference_packages_revocation CHECK (status <> 'REVOKED' OR (revoked_by IS NOT NULL AND revoked_at IS NOT NULL AND revocation_reason IS NOT NULL AND length(trim(revocation_reason)) >= 10)),
    CONSTRAINT ck_reference_packages_rejection CHECK (status <> 'REJECTED' OR (rejected_by IS NOT NULL AND rejected_at IS NOT NULL AND rejection_reason IS NOT NULL AND length(trim(rejection_reason)) >= 10)),
    CONSTRAINT ck_reference_packages_state_fields CHECK ((status = 'DRAFT' AND submitted_by IS NULL AND submitted_at IS NULL AND released_by IS NULL AND released_at IS NULL AND materialized_policy_id IS NULL AND rejected_by IS NULL AND rejected_at IS NULL AND rejection_reason IS NULL AND revoked_by IS NULL AND revoked_at IS NULL AND revocation_reason IS NULL AND superseded_at IS NULL AND superseded_by_id IS NULL) OR (status = 'SUBMITTED' AND submitted_by IS NOT NULL AND submitted_at IS NOT NULL AND released_by IS NULL AND released_at IS NULL AND materialized_policy_id IS NULL AND rejected_by IS NULL AND rejected_at IS NULL AND rejection_reason IS NULL AND revoked_by IS NULL AND revoked_at IS NULL AND revocation_reason IS NULL AND superseded_at IS NULL AND superseded_by_id IS NULL) OR (status = 'RELEASED' AND submitted_by IS NOT NULL AND submitted_at IS NOT NULL AND released_by IS NOT NULL AND released_at IS NOT NULL AND materialized_policy_id IS NOT NULL AND rejected_by IS NULL AND rejected_at IS NULL AND rejection_reason IS NULL AND revoked_by IS NULL AND revoked_at IS NULL AND revocation_reason IS NULL AND superseded_at IS NULL AND superseded_by_id IS NULL) OR (status = 'SUPERSEDED' AND submitted_by IS NOT NULL AND submitted_at IS NOT NULL AND released_by IS NOT NULL AND released_at IS NOT NULL AND materialized_policy_id IS NOT NULL AND superseded_at IS NOT NULL AND superseded_by_id IS NOT NULL AND rejected_by IS NULL AND rejected_at IS NULL AND rejection_reason IS NULL AND revoked_by IS NULL AND revoked_at IS NULL AND revocation_reason IS NULL) OR (status = 'REVOKED' AND submitted_by IS NOT NULL AND submitted_at IS NOT NULL AND released_by IS NOT NULL AND released_at IS NOT NULL AND materialized_policy_id IS NOT NULL AND revoked_by IS NOT NULL AND revoked_at IS NOT NULL AND revocation_reason IS NOT NULL AND rejected_by IS NULL AND rejected_at IS NULL AND rejection_reason IS NULL AND (superseded_at IS NULL) = (superseded_by_id IS NULL)) OR (status = 'REJECTED' AND rejected_by IS NOT NULL AND rejected_at IS NOT NULL AND rejection_reason IS NOT NULL AND released_by IS NULL AND released_at IS NULL AND materialized_policy_id IS NULL AND revoked_by IS NULL AND revoked_at IS NULL AND revocation_reason IS NULL AND superseded_at IS NULL AND superseded_by_id IS NULL AND (submitted_by IS NULL) = (submitted_at IS NULL))),
    FOREIGN KEY(prepared_by) REFERENCES users (id),
    FOREIGN KEY(submitted_by) REFERENCES users (id),
    FOREIGN KEY(released_by) REFERENCES users (id),
    FOREIGN KEY(rejected_by) REFERENCES users (id),
    FOREIGN KEY(revoked_by) REFERENCES users (id),
    FOREIGN KEY(superseded_by_id) REFERENCES reference_packages (id),
    FOREIGN KEY(materialized_policy_id) REFERENCES optimizer_policies (id)
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_reference_packages_one_released ON reference_packages (package_id) WHERE status = 'RELEASED';
CREATE TABLE IF NOT EXISTS reference_package_decisions (
    id VARCHAR NOT NULL,
    seq INTEGER NOT NULL,
    package_row_id VARCHAR NOT NULL,
    decision VARCHAR NOT NULL,
    actor_id VARCHAR NOT NULL,
    actor_role_snapshot VARCHAR NOT NULL,
    decided_at VARCHAR NOT NULL,
    reason VARCHAR,
    package_hash VARCHAR(64) NOT NULL,
    previous_event_hash VARCHAR(64),
    event_hash VARCHAR(64) NOT NULL,
    PRIMARY KEY (id),
    CONSTRAINT uq_reference_package_decisions_seq UNIQUE (seq),
    CONSTRAINT uq_reference_package_decisions_event_hash UNIQUE (event_hash),
    CONSTRAINT ck_reference_package_decisions_kind CHECK (decision IN ('IMPORT','SUBMIT','APPROVE','REJECT','REVOKE','SUPERSEDE')),
    FOREIGN KEY(package_row_id) REFERENCES reference_packages (id),
    FOREIGN KEY(actor_id) REFERENCES users (id)
);
CREATE TRIGGER IF NOT EXISTS trg_reference_package_decisions_no_update BEFORE UPDATE ON reference_package_decisions FOR EACH ROW BEGIN SELECT RAISE(ABORT, 'reference_package_decisions is immutable'); END;
CREATE TRIGGER IF NOT EXISTS trg_reference_package_decisions_no_delete BEFORE DELETE ON reference_package_decisions FOR EACH ROW BEGIN SELECT RAISE(ABORT, 'reference_package_decisions is immutable'); END;
CREATE TRIGGER IF NOT EXISTS trg_reference_packages_content_immutable BEFORE UPDATE OF id, package_id, package_version, format_version, canonical_payload_json, content_sha256, source_filename, prepared_by, prepared_at, created_at ON reference_packages FOR EACH ROW BEGIN SELECT RAISE(ABORT, 'reference_packages: Inhalt ist unveraenderlich'); END;
CREATE TRIGGER IF NOT EXISTS trg_reference_packages_status_forward BEFORE UPDATE OF status ON reference_packages FOR EACH ROW WHEN NOT (NEW.status = OLD.status OR (OLD.status = 'DRAFT' AND NEW.status IN ('SUBMITTED','REJECTED')) OR (OLD.status = 'SUBMITTED' AND NEW.status IN ('RELEASED','REJECTED')) OR (OLD.status = 'RELEASED' AND NEW.status IN ('SUPERSEDED','REVOKED')) OR (OLD.status = 'SUPERSEDED' AND NEW.status = 'REVOKED')) BEGIN SELECT RAISE(ABORT, 'reference_packages: unzulaessiger Statusuebergang'); END;
CREATE TRIGGER IF NOT EXISTS trg_reference_packages_decision_fields_final BEFORE UPDATE ON reference_packages FOR EACH ROW WHEN (OLD.submitted_at IS NOT NULL AND (NEW.submitted_at IS NOT OLD.submitted_at OR NEW.submitted_by IS NOT OLD.submitted_by)) OR (OLD.released_at IS NOT NULL AND (NEW.released_at IS NOT OLD.released_at OR NEW.released_by IS NOT OLD.released_by OR NEW.materialized_policy_id IS NOT OLD.materialized_policy_id)) OR (OLD.rejected_at IS NOT NULL AND (NEW.rejected_at IS NOT OLD.rejected_at OR NEW.rejected_by IS NOT OLD.rejected_by OR NEW.rejection_reason IS NOT OLD.rejection_reason)) OR (OLD.revoked_at IS NOT NULL AND (NEW.revoked_at IS NOT OLD.revoked_at OR NEW.revoked_by IS NOT OLD.revoked_by OR NEW.revocation_reason IS NOT OLD.revocation_reason)) OR (OLD.superseded_at IS NOT NULL AND (NEW.superseded_at IS NOT OLD.superseded_at OR NEW.superseded_by_id IS NOT OLD.superseded_by_id)) BEGIN SELECT RAISE(ABORT, 'reference_packages: Entscheidungsangaben sind unveraenderlich'); END;
CREATE TRIGGER IF NOT EXISTS trg_reference_packages_no_delete BEFORE DELETE ON reference_packages FOR EACH ROW WHEN OLD.status <> 'DRAFT' BEGIN SELECT RAISE(ABORT, 'reference_packages: nur Entwuerfe duerfen entfernt werden'); END;
CREATE TRIGGER IF NOT EXISTS trg_reference_packages_decision_transition BEFORE UPDATE ON reference_packages FOR EACH ROW WHEN ((NEW.submitted_by IS NOT OLD.submitted_by OR NEW.submitted_at IS NOT OLD.submitted_at) AND NOT (NEW.status = 'SUBMITTED' AND OLD.status = 'DRAFT')) OR ((NEW.released_by IS NOT OLD.released_by OR NEW.released_at IS NOT OLD.released_at OR NEW.materialized_policy_id IS NOT OLD.materialized_policy_id) AND NOT (NEW.status = 'RELEASED' AND OLD.status = 'SUBMITTED')) OR ((NEW.rejected_by IS NOT OLD.rejected_by OR NEW.rejected_at IS NOT OLD.rejected_at OR NEW.rejection_reason IS NOT OLD.rejection_reason) AND NOT (NEW.status = 'REJECTED' AND OLD.status IN ('DRAFT','SUBMITTED'))) OR ((NEW.revoked_by IS NOT OLD.revoked_by OR NEW.revoked_at IS NOT OLD.revoked_at OR NEW.revocation_reason IS NOT OLD.revocation_reason) AND NOT (NEW.status = 'REVOKED' AND OLD.status IN ('RELEASED','SUPERSEDED'))) OR ((NEW.superseded_at IS NOT OLD.superseded_at OR NEW.superseded_by_id IS NOT OLD.superseded_by_id) AND NOT (NEW.status = 'SUPERSEDED' AND OLD.status = 'RELEASED')) BEGIN SELECT RAISE(ABORT, 'reference_packages: Entscheidungsangaben nur mit passendem Statusuebergang'); END;
CREATE TRIGGER IF NOT EXISTS trg_reference_packages_four_eyes_person BEFORE UPDATE ON reference_packages FOR EACH ROW WHEN NEW.status = 'RELEASED' AND OLD.status <> 'RELEASED' AND (NEW.released_by IN (NEW.prepared_by, NEW.submitted_by) OR EXISTS (SELECT 1 FROM users a JOIN users b ON b.id IN (NEW.prepared_by, NEW.submitted_by) WHERE a.id = NEW.released_by AND coalesce(CASE WHEN instr(lower(trim(a.email)),'@') = 0 THEN lower(trim(a.email)) WHEN instr(substr(lower(trim(a.email)),1,instr(lower(trim(a.email)),'@')-1),'+') > 0 THEN substr(lower(trim(a.email)),1,instr(lower(trim(a.email)),'+')-1) || substr(lower(trim(a.email)),instr(lower(trim(a.email)),'@')) ELSE lower(trim(a.email)) END,'') <> '' AND coalesce(CASE WHEN instr(lower(trim(a.email)),'@') = 0 THEN lower(trim(a.email)) WHEN instr(substr(lower(trim(a.email)),1,instr(lower(trim(a.email)),'@')-1),'+') > 0 THEN substr(lower(trim(a.email)),1,instr(lower(trim(a.email)),'+')-1) || substr(lower(trim(a.email)),instr(lower(trim(a.email)),'@')) ELSE lower(trim(a.email)) END,'') = coalesce(CASE WHEN instr(lower(trim(b.email)),'@') = 0 THEN lower(trim(b.email)) WHEN instr(substr(lower(trim(b.email)),1,instr(lower(trim(b.email)),'@')-1),'+') > 0 THEN substr(lower(trim(b.email)),1,instr(lower(trim(b.email)),'+')-1) || substr(lower(trim(b.email)),instr(lower(trim(b.email)),'@')) ELSE lower(trim(b.email)) END,''))) BEGIN SELECT RAISE(ABORT, 'reference_packages: Vier-Augen-Prinzip (dieselbe Person)'); END;
CREATE TRIGGER IF NOT EXISTS trg_reference_packages_insert_draft BEFORE INSERT ON reference_packages FOR EACH ROW WHEN NEW.status <> 'DRAFT' BEGIN SELECT RAISE(ABORT, 'reference_packages: neue Pakete nur als Entwurf'); END;
CREATE TRIGGER IF NOT EXISTS trg_reference_packages_state_fields_insert BEFORE INSERT ON reference_packages FOR EACH ROW WHEN NOT ((NEW.status = 'DRAFT' AND NEW.submitted_by IS NULL AND NEW.submitted_at IS NULL AND NEW.released_by IS NULL AND NEW.released_at IS NULL AND NEW.materialized_policy_id IS NULL AND NEW.rejected_by IS NULL AND NEW.rejected_at IS NULL AND NEW.rejection_reason IS NULL AND NEW.revoked_by IS NULL AND NEW.revoked_at IS NULL AND NEW.revocation_reason IS NULL AND NEW.superseded_at IS NULL AND NEW.superseded_by_id IS NULL) OR (NEW.status = 'SUBMITTED' AND NEW.submitted_by IS NOT NULL AND NEW.submitted_at IS NOT NULL AND NEW.released_by IS NULL AND NEW.released_at IS NULL AND NEW.materialized_policy_id IS NULL AND NEW.rejected_by IS NULL AND NEW.rejected_at IS NULL AND NEW.rejection_reason IS NULL AND NEW.revoked_by IS NULL AND NEW.revoked_at IS NULL AND NEW.revocation_reason IS NULL AND NEW.superseded_at IS NULL AND NEW.superseded_by_id IS NULL) OR (NEW.status = 'RELEASED' AND NEW.submitted_by IS NOT NULL AND NEW.submitted_at IS NOT NULL AND NEW.released_by IS NOT NULL AND NEW.released_at IS NOT NULL AND NEW.materialized_policy_id IS NOT NULL AND NEW.rejected_by IS NULL AND NEW.rejected_at IS NULL AND NEW.rejection_reason IS NULL AND NEW.revoked_by IS NULL AND NEW.revoked_at IS NULL AND NEW.revocation_reason IS NULL AND NEW.superseded_at IS NULL AND NEW.superseded_by_id IS NULL) OR (NEW.status = 'SUPERSEDED' AND NEW.submitted_by IS NOT NULL AND NEW.submitted_at IS NOT NULL AND NEW.released_by IS NOT NULL AND NEW.released_at IS NOT NULL AND NEW.materialized_policy_id IS NOT NULL AND NEW.superseded_at IS NOT NULL AND NEW.superseded_by_id IS NOT NULL AND NEW.rejected_by IS NULL AND NEW.rejected_at IS NULL AND NEW.rejection_reason IS NULL AND NEW.revoked_by IS NULL AND NEW.revoked_at IS NULL AND NEW.revocation_reason IS NULL) OR (NEW.status = 'REVOKED' AND NEW.submitted_by IS NOT NULL AND NEW.submitted_at IS NOT NULL AND NEW.released_by IS NOT NULL AND NEW.released_at IS NOT NULL AND NEW.materialized_policy_id IS NOT NULL AND NEW.revoked_by IS NOT NULL AND NEW.revoked_at IS NOT NULL AND NEW.revocation_reason IS NOT NULL AND NEW.rejected_by IS NULL AND NEW.rejected_at IS NULL AND NEW.rejection_reason IS NULL AND (NEW.superseded_at IS NULL) = (NEW.superseded_by_id IS NULL)) OR (NEW.status = 'REJECTED' AND NEW.rejected_by IS NOT NULL AND NEW.rejected_at IS NOT NULL AND NEW.rejection_reason IS NOT NULL AND NEW.released_by IS NULL AND NEW.released_at IS NULL AND NEW.materialized_policy_id IS NULL AND NEW.revoked_by IS NULL AND NEW.revoked_at IS NULL AND NEW.revocation_reason IS NULL AND NEW.superseded_at IS NULL AND NEW.superseded_by_id IS NULL AND (NEW.submitted_by IS NULL) = (NEW.submitted_at IS NULL))) BEGIN SELECT RAISE(ABORT, 'reference_packages: Entscheidungsangaben passen nicht zum Status'); END;
CREATE TRIGGER IF NOT EXISTS trg_reference_packages_state_fields_update BEFORE UPDATE ON reference_packages FOR EACH ROW WHEN NOT ((NEW.status = 'DRAFT' AND NEW.submitted_by IS NULL AND NEW.submitted_at IS NULL AND NEW.released_by IS NULL AND NEW.released_at IS NULL AND NEW.materialized_policy_id IS NULL AND NEW.rejected_by IS NULL AND NEW.rejected_at IS NULL AND NEW.rejection_reason IS NULL AND NEW.revoked_by IS NULL AND NEW.revoked_at IS NULL AND NEW.revocation_reason IS NULL AND NEW.superseded_at IS NULL AND NEW.superseded_by_id IS NULL) OR (NEW.status = 'SUBMITTED' AND NEW.submitted_by IS NOT NULL AND NEW.submitted_at IS NOT NULL AND NEW.released_by IS NULL AND NEW.released_at IS NULL AND NEW.materialized_policy_id IS NULL AND NEW.rejected_by IS NULL AND NEW.rejected_at IS NULL AND NEW.rejection_reason IS NULL AND NEW.revoked_by IS NULL AND NEW.revoked_at IS NULL AND NEW.revocation_reason IS NULL AND NEW.superseded_at IS NULL AND NEW.superseded_by_id IS NULL) OR (NEW.status = 'RELEASED' AND NEW.submitted_by IS NOT NULL AND NEW.submitted_at IS NOT NULL AND NEW.released_by IS NOT NULL AND NEW.released_at IS NOT NULL AND NEW.materialized_policy_id IS NOT NULL AND NEW.rejected_by IS NULL AND NEW.rejected_at IS NULL AND NEW.rejection_reason IS NULL AND NEW.revoked_by IS NULL AND NEW.revoked_at IS NULL AND NEW.revocation_reason IS NULL AND NEW.superseded_at IS NULL AND NEW.superseded_by_id IS NULL) OR (NEW.status = 'SUPERSEDED' AND NEW.submitted_by IS NOT NULL AND NEW.submitted_at IS NOT NULL AND NEW.released_by IS NOT NULL AND NEW.released_at IS NOT NULL AND NEW.materialized_policy_id IS NOT NULL AND NEW.superseded_at IS NOT NULL AND NEW.superseded_by_id IS NOT NULL AND NEW.rejected_by IS NULL AND NEW.rejected_at IS NULL AND NEW.rejection_reason IS NULL AND NEW.revoked_by IS NULL AND NEW.revoked_at IS NULL AND NEW.revocation_reason IS NULL) OR (NEW.status = 'REVOKED' AND NEW.submitted_by IS NOT NULL AND NEW.submitted_at IS NOT NULL AND NEW.released_by IS NOT NULL AND NEW.released_at IS NOT NULL AND NEW.materialized_policy_id IS NOT NULL AND NEW.revoked_by IS NOT NULL AND NEW.revoked_at IS NOT NULL AND NEW.revocation_reason IS NOT NULL AND NEW.rejected_by IS NULL AND NEW.rejected_at IS NULL AND NEW.rejection_reason IS NULL AND (NEW.superseded_at IS NULL) = (NEW.superseded_by_id IS NULL)) OR (NEW.status = 'REJECTED' AND NEW.rejected_by IS NOT NULL AND NEW.rejected_at IS NOT NULL AND NEW.rejection_reason IS NOT NULL AND NEW.released_by IS NULL AND NEW.released_at IS NULL AND NEW.materialized_policy_id IS NULL AND NEW.revoked_by IS NULL AND NEW.revoked_at IS NULL AND NEW.revocation_reason IS NULL AND NEW.superseded_at IS NULL AND NEW.superseded_by_id IS NULL AND (NEW.submitted_by IS NULL) = (NEW.submitted_at IS NULL))) BEGIN SELECT RAISE(ABORT, 'reference_packages: Entscheidungsangaben passen nicht zum Status'); END;


-- CCX-P1 Snapshot und Hash (Vertrag 2026-11-13 §4): textgleich mit
-- database.py ADVISORY_ENVELOPE_SQLITE_TABLE_DDL / _TRIGGERS.
CREATE TABLE IF NOT EXISTS advisory_decision_envelopes (
    id                      TEXT PRIMARY KEY,
    tenant_id               TEXT NOT NULL REFERENCES tenants(id),
    mandate_id              TEXT NOT NULL,
    schema_version          TEXT NOT NULL DEFAULT 'ares/advisory-envelope/1'
                            CHECK(schema_version IN ('ares/advisory-envelope/1','ares/advisory-envelope/2')),
    status                  TEXT NOT NULL DEFAULT 'DRAFT'
                            CHECK(status IN ('DRAFT','SEALED','SUPERSEDED')),
    locale                  TEXT NOT NULL,
    base_currency           TEXT NOT NULL,
    canonical_payload_json  TEXT,
    envelope_hash           TEXT CHECK(envelope_hash IS NULL OR length(envelope_hash) = 64),
    predecessor_id          TEXT,
    created_at              TEXT NOT NULL,
    created_by              TEXT NOT NULL REFERENCES users(id),
    sealed_at               TEXT,
    sealed_by               TEXT REFERENCES users(id),
    optimistic_version      INTEGER NOT NULL DEFAULT 1 CHECK(optimistic_version >= 1),
    freshness_status        TEXT NOT NULL DEFAULT 'UNKNOWN' CHECK(freshness_status IN ('FRESH','STALE','UNKNOWN')),
    stale_at                TEXT,
    stale_reason_code       TEXT,
    CONSTRAINT ck_advisory_decision_envelopes_sealed_complete CHECK(status = 'DRAFT' OR (
        canonical_payload_json IS NOT NULL AND envelope_hash IS NOT NULL
        AND sealed_at IS NOT NULL AND sealed_by IS NOT NULL)),
    CONSTRAINT uq_advisory_decision_envelopes_tenant_hash UNIQUE (tenant_id, envelope_hash),
    CONSTRAINT uq_advisory_decision_envelopes_tenant_id UNIQUE (tenant_id, id),
    CONSTRAINT fk_advisory_decision_envelopes_predecessor FOREIGN KEY (tenant_id, predecessor_id)
        REFERENCES advisory_decision_envelopes(tenant_id, id)
);
CREATE INDEX IF NOT EXISTS ix_advisory_decision_envelopes_tenant_id ON advisory_decision_envelopes(tenant_id);
CREATE INDEX IF NOT EXISTS ix_advisory_decision_envelopes_mandate ON advisory_decision_envelopes(tenant_id, mandate_id, status);
CREATE UNIQUE INDEX IF NOT EXISTS ux_advisory_decision_envelopes_one_sealed ON advisory_decision_envelopes(tenant_id, mandate_id) WHERE status = 'SEALED';
CREATE UNIQUE INDEX IF NOT EXISTS ux_advisory_decision_envelopes_one_successor ON advisory_decision_envelopes(predecessor_id) WHERE predecessor_id IS NOT NULL;
CREATE TABLE IF NOT EXISTS advisory_envelope_bindings (
    id              TEXT PRIMARY KEY,
    tenant_id       TEXT NOT NULL,
    envelope_id     TEXT NOT NULL,
    binding_kind    TEXT NOT NULL,
    object_type     TEXT NOT NULL,
    object_id       TEXT NOT NULL,
    object_version  INTEGER,
    child_hash      TEXT NOT NULL CHECK(length(child_hash) = 64),
    ordinal         INTEGER NOT NULL CHECK(ordinal >= 0),
    created_at      TEXT NOT NULL,
    created_by      TEXT NOT NULL REFERENCES users(id),
    CONSTRAINT uq_advisory_envelope_bindings_kind_ordinal UNIQUE (envelope_id, binding_kind, ordinal),
    CONSTRAINT fk_advisory_envelope_bindings_envelope FOREIGN KEY (tenant_id, envelope_id)
        REFERENCES advisory_decision_envelopes(tenant_id, id)
);
CREATE INDEX IF NOT EXISTS ix_advisory_envelope_bindings_tenant_id ON advisory_envelope_bindings(tenant_id);
CREATE TABLE IF NOT EXISTS advisory_effective_input_manifests (
    id                      TEXT PRIMARY KEY,
    tenant_id               TEXT NOT NULL REFERENCES tenants(id),
    mandate_id              TEXT NOT NULL,
    client_hash             TEXT NOT NULL,
    mandate_hash            TEXT NOT NULL,
    goals_hash              TEXT NOT NULL,
    cashflows_hash          TEXT NOT NULL,
    risk_hash               TEXT NOT NULL,
    preference_hash         TEXT NOT NULL,
    cma_hash                TEXT NOT NULL,
    policy_hash             TEXT NOT NULL,
    constraints_hash        TEXT NOT NULL,
    holdings_hash           TEXT NOT NULL,
    engine_version          TEXT NOT NULL,
    random_stream_id        TEXT NOT NULL,
    rounding_policy_version TEXT NOT NULL,
    manifest_hash           TEXT NOT NULL CHECK(length(manifest_hash) = 64),
    created_at              TEXT NOT NULL,
    created_by              TEXT NOT NULL REFERENCES users(id),
    CONSTRAINT uq_advisory_effective_input_manifests_tenant_id UNIQUE (tenant_id, id)
);
CREATE INDEX IF NOT EXISTS ix_advisory_effective_input_manifests_tenant_id ON advisory_effective_input_manifests(tenant_id);
CREATE INDEX IF NOT EXISTS ix_advisory_effective_input_manifests_mandate ON advisory_effective_input_manifests(tenant_id, mandate_id);
CREATE TRIGGER IF NOT EXISTS trg_advisory_decision_envelopes_insert_guard BEFORE INSERT ON advisory_decision_envelopes FOR EACH ROW WHEN NEW.status IS NOT 'DRAFT' OR NEW.optimistic_version IS NOT 1 OR NEW.canonical_payload_json IS NOT NULL OR NEW.envelope_hash IS NOT NULL OR NEW.sealed_at IS NOT NULL OR NEW.sealed_by IS NOT NULL BEGIN SELECT RAISE(ABORT, 'advisory_decision_envelopes: insert only as DRAFT'); END;
CREATE TRIGGER IF NOT EXISTS trg_advisory_decision_envelopes_no_replace BEFORE INSERT ON advisory_decision_envelopes FOR EACH ROW WHEN EXISTS (SELECT 1 FROM advisory_decision_envelopes e WHERE e.id = NEW.id) OR (NEW.predecessor_id IS NOT NULL AND EXISTS (SELECT 1 FROM advisory_decision_envelopes e WHERE e.predecessor_id = NEW.predecessor_id)) OR (NEW.envelope_hash IS NOT NULL AND EXISTS (SELECT 1 FROM advisory_decision_envelopes e WHERE e.tenant_id = NEW.tenant_id AND e.envelope_hash = NEW.envelope_hash)) BEGIN SELECT RAISE(ABORT, 'advisory_decision_envelopes row already exists (no replace)'); END;
CREATE TRIGGER IF NOT EXISTS trg_advisory_decision_envelopes_update_guard BEFORE UPDATE ON advisory_decision_envelopes FOR EACH ROW WHEN NEW.id IS NOT OLD.id OR NEW.tenant_id IS NOT OLD.tenant_id OR NEW.mandate_id IS NOT OLD.mandate_id OR NEW.schema_version IS NOT OLD.schema_version OR NEW.locale IS NOT OLD.locale OR NEW.base_currency IS NOT OLD.base_currency OR NEW.predecessor_id IS NOT OLD.predecessor_id OR NEW.created_at IS NOT OLD.created_at OR NEW.created_by IS NOT OLD.created_by OR NEW.optimistic_version IS NOT OLD.optimistic_version + 1 OR NOT ((OLD.status = 'DRAFT' AND NEW.status = 'DRAFT' AND OLD.freshness_status IN ('UNKNOWN', 'STALE') AND NEW.freshness_status IN (OLD.freshness_status, 'STALE')) OR (OLD.status = 'DRAFT' AND NEW.status = 'SEALED' AND OLD.freshness_status = 'UNKNOWN' AND NEW.freshness_status IN ('UNKNOWN', 'FRESH')) OR (OLD.status = 'SEALED' AND NEW.status IN ('SEALED', 'SUPERSEDED') AND NEW.canonical_payload_json IS OLD.canonical_payload_json AND NEW.envelope_hash IS OLD.envelope_hash AND NEW.sealed_at IS OLD.sealed_at AND NEW.sealed_by IS OLD.sealed_by AND ((NEW.status = 'SUPERSEDED' AND NEW.freshness_status IS OLD.freshness_status AND NEW.stale_at IS OLD.stale_at AND NEW.stale_reason_code IS OLD.stale_reason_code) OR (NEW.status = 'SEALED' AND NEW.freshness_status = 'STALE' AND (OLD.freshness_status IS NOT 'STALE' OR (NEW.stale_at IS OLD.stale_at AND NEW.stale_reason_code IS OLD.stale_reason_code)))))) OR (NEW.freshness_status = 'STALE' AND (NEW.stale_at IS NULL OR NEW.stale_reason_code IS NULL)) OR (NEW.freshness_status IS NOT 'STALE' AND (NEW.stale_at IS NOT NULL OR NEW.stale_reason_code IS NOT NULL)) BEGIN SELECT RAISE(ABORT, 'advisory_decision_envelopes is append-only once sealed'); END;
CREATE TRIGGER IF NOT EXISTS trg_advisory_decision_envelopes_seal_binding BEFORE UPDATE ON advisory_decision_envelopes FOR EACH ROW WHEN OLD.status = 'DRAFT' AND NEW.status = 'SEALED' AND NOT EXISTS (SELECT 1 FROM advisory_envelope_bindings b WHERE b.envelope_id = NEW.id AND b.binding_kind = 'effective_input_manifest') BEGIN SELECT RAISE(ABORT, 'CCX_BINDING_MISSING'); END;
CREATE TRIGGER IF NOT EXISTS trg_advisory_decision_envelopes_no_delete BEFORE DELETE ON advisory_decision_envelopes FOR EACH ROW WHEN OLD.status IS NOT 'DRAFT' BEGIN SELECT RAISE(ABORT, 'advisory_decision_envelopes is append-only once sealed'); END;
CREATE TRIGGER IF NOT EXISTS trg_advisory_envelope_bindings_insert_guard BEFORE INSERT ON advisory_envelope_bindings FOR EACH ROW WHEN (SELECT e.status FROM advisory_decision_envelopes e WHERE e.id = NEW.envelope_id) IS NOT 'DRAFT' BEGIN SELECT RAISE(ABORT, 'advisory_envelope_bindings: envelope is not DRAFT'); END;
CREATE TRIGGER IF NOT EXISTS trg_advisory_envelope_bindings_no_replace BEFORE INSERT ON advisory_envelope_bindings FOR EACH ROW WHEN EXISTS (SELECT 1 FROM advisory_envelope_bindings b WHERE b.id = NEW.id) OR EXISTS (SELECT 1 FROM advisory_envelope_bindings b WHERE b.envelope_id = NEW.envelope_id AND b.binding_kind = NEW.binding_kind AND b.ordinal = NEW.ordinal) BEGIN SELECT RAISE(ABORT, 'advisory_envelope_bindings row already exists (no replace)'); END;
CREATE TRIGGER IF NOT EXISTS trg_advisory_envelope_bindings_no_update BEFORE UPDATE ON advisory_envelope_bindings FOR EACH ROW BEGIN SELECT RAISE(ABORT, 'advisory_envelope_bindings is immutable'); END;
CREATE TRIGGER IF NOT EXISTS trg_advisory_envelope_bindings_no_delete BEFORE DELETE ON advisory_envelope_bindings FOR EACH ROW WHEN (SELECT e.status FROM advisory_decision_envelopes e WHERE e.id = OLD.envelope_id) IS NOT 'DRAFT' BEGIN SELECT RAISE(ABORT, 'advisory_envelope_bindings is immutable'); END;
CREATE TRIGGER IF NOT EXISTS trg_advisory_effective_input_manifests_no_replace BEFORE INSERT ON advisory_effective_input_manifests FOR EACH ROW WHEN EXISTS (SELECT 1 FROM advisory_effective_input_manifests m WHERE m.id = NEW.id) BEGIN SELECT RAISE(ABORT, 'advisory_effective_input_manifests row already exists (no replace)'); END;
CREATE TRIGGER IF NOT EXISTS trg_advisory_effective_input_manifests_no_update BEFORE UPDATE ON advisory_effective_input_manifests FOR EACH ROW BEGIN SELECT RAISE(ABORT, 'advisory_effective_input_manifests is immutable'); END;
CREATE TRIGGER IF NOT EXISTS trg_advisory_effective_input_manifests_no_delete BEFORE DELETE ON advisory_effective_input_manifests FOR EACH ROW BEGIN SELECT RAISE(ABORT, 'advisory_effective_input_manifests is immutable'); END;

-- CCX-P2 Invalidation und Staleness (Vertrag 2026-11-13 §5): Abhaengigkeitskanten,
-- Invalidationsereignisse und Frische-Trigger (textgleich database.py
-- ADVISORY_FRESHNESS_SQLITE_*; PostgreSQL: Alembic CCX-P2-Revision).
CREATE TABLE IF NOT EXISTS advisory_dependency_edges (
    id                    TEXT PRIMARY KEY,
    tenant_id             TEXT NOT NULL,
    envelope_id           TEXT NOT NULL,
    dependency_kind       TEXT NOT NULL,
    dependency_object_id  TEXT NOT NULL,
    dependency_version    INTEGER,
    dependency_hash       TEXT NOT NULL CHECK(length(dependency_hash) = 64),
    observed_at           TEXT NOT NULL,
    created_by            TEXT NOT NULL REFERENCES users(id),
    CONSTRAINT uq_advisory_dependency_edges_kind_object UNIQUE (envelope_id, dependency_kind, dependency_object_id),
    CONSTRAINT fk_advisory_dependency_edges_envelope FOREIGN KEY (tenant_id, envelope_id)
        REFERENCES advisory_decision_envelopes(tenant_id, id)
);
CREATE INDEX IF NOT EXISTS ix_advisory_dependency_edges_tenant_id ON advisory_dependency_edges(tenant_id);
CREATE INDEX IF NOT EXISTS ix_advisory_dependency_edges_object ON advisory_dependency_edges(dependency_kind, dependency_object_id);
CREATE TABLE IF NOT EXISTS advisory_invalidation_events (
    id                     TEXT PRIMARY KEY,
    tenant_id              TEXT NOT NULL REFERENCES tenants(id),
    mandate_id             TEXT NOT NULL,
    envelope_id            TEXT NOT NULL,
    source_kind            TEXT NOT NULL,
    source_object_id       TEXT NOT NULL,
    old_hash               TEXT CHECK(old_hash IS NULL OR length(old_hash) = 64),
    new_hash               TEXT CHECK(new_hash IS NULL OR length(new_hash) = 64),
    reason_code            TEXT NOT NULL CHECK(reason_code = 'CCX_INPUT_STALE'),
    invalidation_sequence  INTEGER NOT NULL CHECK(invalidation_sequence >= 1),
    created_at             TEXT NOT NULL,
    created_by             TEXT NOT NULL CHECK(length(created_by) > 0),
    CONSTRAINT uq_advisory_invalidation_events_sequence UNIQUE (envelope_id, invalidation_sequence),
    CONSTRAINT fk_advisory_invalidation_events_envelope FOREIGN KEY (tenant_id, envelope_id)
        REFERENCES advisory_decision_envelopes(tenant_id, id)
);
CREATE INDEX IF NOT EXISTS ix_advisory_invalidation_events_tenant_id ON advisory_invalidation_events(tenant_id);
CREATE INDEX IF NOT EXISTS ix_advisory_invalidation_events_mandate ON advisory_invalidation_events(tenant_id, mandate_id);
CREATE TRIGGER IF NOT EXISTS trg_advisory_decision_envelopes_freshness_insert BEFORE INSERT ON advisory_decision_envelopes FOR EACH ROW WHEN NEW.freshness_status IS NOT 'UNKNOWN' OR NEW.stale_at IS NOT NULL OR NEW.stale_reason_code IS NOT NULL BEGIN SELECT RAISE(ABORT, 'advisory_decision_envelopes: insert only as UNKNOWN'); END;
CREATE TRIGGER IF NOT EXISTS trg_advisory_decision_envelopes_fresh_edges BEFORE UPDATE ON advisory_decision_envelopes FOR EACH ROW WHEN NEW.freshness_status = 'FRESH' AND OLD.freshness_status IS NOT 'FRESH' AND NOT EXISTS (SELECT 1 FROM advisory_dependency_edges d WHERE d.envelope_id = NEW.id) BEGIN SELECT RAISE(ABORT, 'CCX_FRESHNESS_UNKNOWN'); END;
CREATE TRIGGER IF NOT EXISTS trg_advisory_dependency_edges_insert_guard BEFORE INSERT ON advisory_dependency_edges FOR EACH ROW WHEN (SELECT e.status FROM advisory_decision_envelopes e WHERE e.id = NEW.envelope_id) IS NOT 'DRAFT' BEGIN SELECT RAISE(ABORT, 'advisory_dependency_edges: envelope is not DRAFT'); END;
CREATE TRIGGER IF NOT EXISTS trg_advisory_dependency_edges_no_update BEFORE UPDATE ON advisory_dependency_edges FOR EACH ROW BEGIN SELECT RAISE(ABORT, 'advisory_dependency_edges is immutable'); END;
CREATE TRIGGER IF NOT EXISTS trg_advisory_dependency_edges_no_delete BEFORE DELETE ON advisory_dependency_edges FOR EACH ROW WHEN (SELECT e.status FROM advisory_decision_envelopes e WHERE e.id = OLD.envelope_id) IS NOT 'DRAFT' BEGIN SELECT RAISE(ABORT, 'advisory_dependency_edges is immutable'); END;
CREATE TRIGGER IF NOT EXISTS trg_advisory_invalidation_events_insert_mandate BEFORE INSERT ON advisory_invalidation_events FOR EACH ROW WHEN NEW.mandate_id IS NOT (SELECT e.mandate_id FROM advisory_decision_envelopes e WHERE e.id = NEW.envelope_id AND e.tenant_id = NEW.tenant_id) BEGIN SELECT RAISE(ABORT, 'MANDATE_EVIDENCE_TENANT_MISMATCH'); END;
CREATE TRIGGER IF NOT EXISTS trg_advisory_invalidation_events_insert_stale BEFORE INSERT ON advisory_invalidation_events FOR EACH ROW WHEN (SELECT e.freshness_status FROM advisory_decision_envelopes e WHERE e.id = NEW.envelope_id) IS NOT 'STALE' BEGIN SELECT RAISE(ABORT, 'CCX_INPUT_STALE: envelope must be stale'); END;
CREATE TRIGGER IF NOT EXISTS trg_advisory_invalidation_events_insert_sequence BEFORE INSERT ON advisory_invalidation_events FOR EACH ROW WHEN NEW.invalidation_sequence IS NOT (SELECT COALESCE(MAX(i.invalidation_sequence), 0) + 1 FROM advisory_invalidation_events i WHERE i.envelope_id = NEW.envelope_id) BEGIN SELECT RAISE(ABORT, 'CCX_INVALIDATION_RACE'); END;
CREATE TRIGGER IF NOT EXISTS trg_advisory_dependency_edges_no_replace BEFORE INSERT ON advisory_dependency_edges FOR EACH ROW WHEN EXISTS (SELECT 1 FROM advisory_dependency_edges d WHERE d.id = NEW.id OR (d.envelope_id = NEW.envelope_id AND d.dependency_kind = NEW.dependency_kind AND d.dependency_object_id = NEW.dependency_object_id)) BEGIN SELECT RAISE(ABORT, 'advisory_dependency_edges row already exists (no replace)'); END;
CREATE TRIGGER IF NOT EXISTS trg_advisory_invalidation_events_no_replace BEFORE INSERT ON advisory_invalidation_events FOR EACH ROW WHEN EXISTS (SELECT 1 FROM advisory_invalidation_events i WHERE i.id = NEW.id OR (i.envelope_id = NEW.envelope_id AND i.invalidation_sequence = NEW.invalidation_sequence)) BEGIN SELECT RAISE(ABORT, 'advisory_invalidation_events row already exists (no replace)'); END;
CREATE TRIGGER IF NOT EXISTS trg_advisory_invalidation_events_no_update BEFORE UPDATE ON advisory_invalidation_events FOR EACH ROW BEGIN SELECT RAISE(ABORT, 'advisory_invalidation_events is append-only'); END;
CREATE TRIGGER IF NOT EXISTS trg_advisory_invalidation_events_no_delete BEFORE DELETE ON advisory_invalidation_events FOR EACH ROW BEGIN SELECT RAISE(ABORT, 'advisory_invalidation_events is append-only'); END;

-- CCX-P3 Markt- und Depot-Wahrheit (Vertrag 2026-11-13 §6): textgleich mit
-- database.py HOLDINGS_VALUATION_SQLITE_TABLE_DDL / _TRIGGERS.
CREATE TABLE IF NOT EXISTS holdings_valuation_snapshots (
    id                  TEXT PRIMARY KEY,
    tenant_id           TEXT NOT NULL REFERENCES tenants(id),
    mandate_id          TEXT NOT NULL,
    schema_version      TEXT NOT NULL DEFAULT 'ares/holdings-valuation/1'
                        CHECK(schema_version = 'ares/holdings-valuation/1'),
    as_of               TEXT NOT NULL,
    source_observed_at  TEXT,
    source_system       TEXT NOT NULL,
    base_currency       TEXT NOT NULL,
    fx_basis_hash       TEXT NOT NULL CHECK(length(fx_basis_hash) = 64),
    fx_basis_json       TEXT NOT NULL,
    coverage_status     TEXT NOT NULL CHECK(coverage_status IN ('COMPLETE','PARTIAL','UNKNOWN')),
    holdings_basis      TEXT NOT NULL CHECK(holdings_basis IN ('recorded','confirmed_no_holdings')),
    position_count      INTEGER NOT NULL CHECK(position_count >= 0),
    total_base_minor    INTEGER,
    advisory_base_minor INTEGER,
    blocker_codes_json  TEXT NOT NULL,
    manual_valuation_attested INTEGER NOT NULL DEFAULT 0 CHECK(manual_valuation_attested IN (0, 1)),
    manual_valuation_max_age_days INTEGER,
    snapshot_hash       TEXT NOT NULL CHECK(length(snapshot_hash) = 64),
    created_at          TEXT NOT NULL,
    created_by          TEXT NOT NULL REFERENCES users(id),
    CONSTRAINT ck_holdings_valuation_snapshots_complete_total CHECK(coverage_status <> 'COMPLETE' OR (
        total_base_minor IS NOT NULL AND advisory_base_minor IS NOT NULL AND blocker_codes_json = '[]')),
    CONSTRAINT ck_holdings_valuation_snapshots_unknown_total CHECK(coverage_status = 'COMPLETE' OR (
        total_base_minor IS NULL AND advisory_base_minor IS NULL AND blocker_codes_json <> '[]')),
    CONSTRAINT ck_holdings_valuation_snapshots_no_holdings CHECK(holdings_basis = 'recorded' OR position_count = 0),
    CONSTRAINT uq_holdings_valuation_snapshots_tenant_id UNIQUE (tenant_id, id),
    CONSTRAINT uq_holdings_valuation_snapshots_hash UNIQUE (tenant_id, mandate_id, snapshot_hash)
);
CREATE INDEX IF NOT EXISTS ix_holdings_valuation_snapshots_tenant_id ON holdings_valuation_snapshots(tenant_id);
CREATE INDEX IF NOT EXISTS ix_holdings_valuation_snapshots_mandate ON holdings_valuation_snapshots(tenant_id, mandate_id, as_of);
CREATE TABLE IF NOT EXISTS holdings_valuation_rows (
    id                      TEXT PRIMARY KEY,
    tenant_id               TEXT NOT NULL,
    snapshot_id             TEXT NOT NULL,
    position_id             TEXT NOT NULL,
    source_kind             TEXT NOT NULL CHECK(source_kind IN ('wealth_position','depot_holding')),
    instrument_id           TEXT,
    assignment              TEXT,
    quantity_decimal_string TEXT,
    price_minor             INTEGER,
    price_currency          TEXT,
    source_amount_minor     INTEGER,
    fx_rate_ppm             INTEGER,
    fx_rate_ratio           TEXT,
    fx_source               TEXT,
    fx_observed_at          TEXT,
    base_value_minor        INTEGER,
    price_observed_at       TEXT,
    data_quality            TEXT NOT NULL,
    included_in_total       INTEGER NOT NULL CHECK(included_in_total IN (0, 1)),
    row_hash                TEXT NOT NULL CHECK(length(row_hash) = 64),
    CONSTRAINT ck_holdings_valuation_rows_ok_value CHECK(data_quality <> 'OK' OR base_value_minor IS NOT NULL),
    CONSTRAINT uq_holdings_valuation_rows_position UNIQUE (snapshot_id, position_id),
    CONSTRAINT fk_holdings_valuation_rows_snapshot FOREIGN KEY (tenant_id, snapshot_id)
        REFERENCES holdings_valuation_snapshots(tenant_id, id)
);
CREATE INDEX IF NOT EXISTS ix_holdings_valuation_rows_tenant_id ON holdings_valuation_rows(tenant_id);
CREATE TABLE IF NOT EXISTS position_decision_ledger (
    id                    TEXT PRIMARY KEY,
    tenant_id             TEXT NOT NULL REFERENCES tenants(id),
    mandate_id            TEXT NOT NULL,
    envelope_id           TEXT NOT NULL,
    position_id           TEXT NOT NULL,
    decision              TEXT NOT NULL CHECK(decision IN ('KEEP','SELL','REVIEW')),
    reason_code           TEXT NOT NULL,
    source_snapshot_hash  TEXT NOT NULL CHECK(length(source_snapshot_hash) = 64),
    created_at            TEXT NOT NULL,
    created_by            TEXT NOT NULL REFERENCES users(id),
    CONSTRAINT uq_position_decision_ledger_position UNIQUE (envelope_id, position_id),
    CONSTRAINT fk_position_decision_ledger_envelope FOREIGN KEY (tenant_id, envelope_id)
        REFERENCES advisory_decision_envelopes(tenant_id, id)
);
CREATE INDEX IF NOT EXISTS ix_position_decision_ledger_tenant_id ON position_decision_ledger(tenant_id);
CREATE INDEX IF NOT EXISTS ix_position_decision_ledger_mandate ON position_decision_ledger(tenant_id, mandate_id);
CREATE TRIGGER IF NOT EXISTS trg_holdings_valuation_snapshots_no_replace BEFORE INSERT ON holdings_valuation_snapshots FOR EACH ROW WHEN EXISTS (SELECT 1 FROM holdings_valuation_snapshots s WHERE s.id = NEW.id) OR EXISTS (SELECT 1 FROM holdings_valuation_snapshots s WHERE s.tenant_id = NEW.tenant_id AND s.mandate_id = NEW.mandate_id AND s.snapshot_hash = NEW.snapshot_hash) BEGIN SELECT RAISE(ABORT, 'holdings_valuation_snapshots row already exists (no replace)'); END;
CREATE TRIGGER IF NOT EXISTS trg_holdings_valuation_snapshots_no_update BEFORE UPDATE ON holdings_valuation_snapshots FOR EACH ROW BEGIN SELECT RAISE(ABORT, 'holdings_valuation_snapshots is immutable'); END;
CREATE TRIGGER IF NOT EXISTS trg_holdings_valuation_snapshots_no_delete BEFORE DELETE ON holdings_valuation_snapshots FOR EACH ROW BEGIN SELECT RAISE(ABORT, 'holdings_valuation_snapshots is immutable'); END;
CREATE TRIGGER IF NOT EXISTS trg_holdings_valuation_rows_insert_guard BEFORE INSERT ON holdings_valuation_rows FOR EACH ROW WHEN (SELECT s.position_count FROM holdings_valuation_snapshots s WHERE s.id = NEW.snapshot_id AND s.tenant_id = NEW.tenant_id) IS NULL OR (SELECT count(*) FROM holdings_valuation_rows r WHERE r.snapshot_id = NEW.snapshot_id) >= (SELECT s.position_count FROM holdings_valuation_snapshots s WHERE s.id = NEW.snapshot_id) BEGIN SELECT RAISE(ABORT, 'holdings_valuation_rows: snapshot is closed'); END;
CREATE TRIGGER IF NOT EXISTS trg_holdings_valuation_rows_no_replace BEFORE INSERT ON holdings_valuation_rows FOR EACH ROW WHEN EXISTS (SELECT 1 FROM holdings_valuation_rows r WHERE r.id = NEW.id) OR EXISTS (SELECT 1 FROM holdings_valuation_rows r WHERE r.snapshot_id = NEW.snapshot_id AND r.position_id = NEW.position_id) BEGIN SELECT RAISE(ABORT, 'holdings_valuation_rows row already exists (no replace)'); END;
CREATE TRIGGER IF NOT EXISTS trg_holdings_valuation_rows_no_update BEFORE UPDATE ON holdings_valuation_rows FOR EACH ROW BEGIN SELECT RAISE(ABORT, 'holdings_valuation_rows is immutable'); END;
CREATE TRIGGER IF NOT EXISTS trg_holdings_valuation_rows_no_delete BEFORE DELETE ON holdings_valuation_rows FOR EACH ROW BEGIN SELECT RAISE(ABORT, 'holdings_valuation_rows is immutable'); END;
CREATE TRIGGER IF NOT EXISTS trg_position_decision_ledger_insert_guard BEFORE INSERT ON position_decision_ledger FOR EACH ROW WHEN (SELECT e.status FROM advisory_decision_envelopes e WHERE e.id = NEW.envelope_id) IS NOT 'DRAFT' OR (SELECT e.mandate_id FROM advisory_decision_envelopes e WHERE e.id = NEW.envelope_id) IS NOT NEW.mandate_id BEGIN SELECT RAISE(ABORT, 'position_decision_ledger: envelope is not DRAFT'); END;
CREATE TRIGGER IF NOT EXISTS trg_position_decision_ledger_no_replace BEFORE INSERT ON position_decision_ledger FOR EACH ROW WHEN EXISTS (SELECT 1 FROM position_decision_ledger d WHERE d.id = NEW.id) OR EXISTS (SELECT 1 FROM position_decision_ledger d WHERE d.envelope_id = NEW.envelope_id AND d.position_id = NEW.position_id) BEGIN SELECT RAISE(ABORT, 'position_decision_ledger row already exists (no replace)'); END;
CREATE TRIGGER IF NOT EXISTS trg_position_decision_ledger_no_update BEFORE UPDATE ON position_decision_ledger FOR EACH ROW BEGIN SELECT RAISE(ABORT, 'position_decision_ledger is immutable'); END;
CREATE TRIGGER IF NOT EXISTS trg_position_decision_ledger_no_delete BEFORE DELETE ON position_decision_ledger FOR EACH ROW WHEN (SELECT e.status FROM advisory_decision_envelopes e WHERE e.id = OLD.envelope_id) IS NOT 'DRAFT' BEGIN SELECT RAISE(ABORT, 'position_decision_ledger is immutable'); END;

-- CCX-P4 Allocation-Publish (Vertrag 2026-11-13 §7): textgleich mit
-- database.py ALLOCATION_PUBLICATION_SQLITE_TABLE_DDL / _TRIGGERS.
CREATE TABLE IF NOT EXISTS allocation_publication_decisions (
    id                       TEXT PRIMARY KEY,
    tenant_id                TEXT NOT NULL REFERENCES tenants(id),
    mandate_id               TEXT NOT NULL,
    schema_version           TEXT NOT NULL CHECK(schema_version = 'ares/allocation-publication/1'),
    envelope_id              TEXT,
    target_allocation_id     TEXT REFERENCES target_allocations(id),
    publication_sequence     INTEGER NOT NULL CHECK(publication_sequence >= 1),
    validation_hash          TEXT NOT NULL CHECK(length(validation_hash) = 64),
    approval_hash            TEXT CHECK(approval_hash IS NULL OR length(approval_hash) = 64),
    approval_mode            TEXT CHECK(approval_mode IS NULL OR approval_mode IN ('four_eyes','single_approver_attested')),
    approved_at              TEXT,
    approved_by              TEXT REFERENCES users(id),
    publishable              INTEGER NOT NULL CHECK(publishable IN (0, 1)),
    blocker_codes_json       TEXT NOT NULL,
    published_envelope_hash  TEXT CHECK(published_envelope_hash IS NULL OR length(published_envelope_hash) = 64),
    created_at               TEXT NOT NULL,
    created_by               TEXT NOT NULL REFERENCES users(id),
    eligible_approver_count  INTEGER CHECK(eligible_approver_count IS NULL OR eligible_approver_count >= 0),
    single_person_firm       INTEGER CHECK(single_person_firm IS NULL OR single_person_firm IN (0, 1)),
    approval_key_version     INTEGER,
    CONSTRAINT ck_allocation_publication_decisions_published CHECK(publishable = 0 OR (
        envelope_id IS NOT NULL AND target_allocation_id IS NOT NULL AND approval_hash IS NOT NULL
        AND approval_mode IS NOT NULL AND approved_at IS NOT NULL AND approved_by IS NOT NULL
        AND published_envelope_hash IS NOT NULL AND blocker_codes_json = '[]'
        AND eligible_approver_count IS NOT NULL AND single_person_firm IS NOT NULL)),
    CONSTRAINT ck_allocation_publication_decisions_single CHECK(approval_mode IS NULL
        OR approval_mode <> 'single_approver_attested'
        OR (single_person_firm = 1 AND eligible_approver_count = 1)),
    CONSTRAINT ck_allocation_publication_decisions_blocked CHECK(publishable = 1 OR (
        published_envelope_hash IS NULL AND approval_hash IS NULL AND blocker_codes_json <> '[]')),
    CONSTRAINT uq_allocation_publication_decisions_tenant_id UNIQUE (tenant_id, id),
    CONSTRAINT uq_allocation_publication_decisions_sequence UNIQUE (mandate_id, publication_sequence),
    CONSTRAINT fk_allocation_publication_decisions_envelope FOREIGN KEY (tenant_id, envelope_id)
        REFERENCES advisory_decision_envelopes(tenant_id, id)
);
CREATE INDEX IF NOT EXISTS ix_allocation_publication_decisions_tenant_id ON allocation_publication_decisions(tenant_id);
CREATE INDEX IF NOT EXISTS ix_allocation_publication_decisions_mandate ON allocation_publication_decisions(tenant_id, mandate_id);
CREATE UNIQUE INDEX IF NOT EXISTS ux_allocation_publication_decisions_one_per_envelope ON allocation_publication_decisions(envelope_id) WHERE publishable = 1;
CREATE TABLE IF NOT EXISTS allocation_active_publications (
    id                       TEXT PRIMARY KEY,
    tenant_id                TEXT NOT NULL REFERENCES tenants(id),
    mandate_id               TEXT NOT NULL,
    publication_id           TEXT NOT NULL,
    optimistic_version       INTEGER NOT NULL CHECK(optimistic_version >= 1),
    updated_at               TEXT NOT NULL,
    updated_by               TEXT NOT NULL REFERENCES users(id),
    CONSTRAINT uq_allocation_active_publications_mandate UNIQUE (mandate_id),
    CONSTRAINT fk_allocation_active_publications_publication FOREIGN KEY (tenant_id, publication_id)
        REFERENCES allocation_publication_decisions(tenant_id, id)
);
CREATE INDEX IF NOT EXISTS ix_allocation_active_publications_tenant_id ON allocation_active_publications(tenant_id);
CREATE TRIGGER IF NOT EXISTS trg_allocation_publication_decisions_no_replace BEFORE INSERT ON allocation_publication_decisions FOR EACH ROW WHEN EXISTS (SELECT 1 FROM allocation_publication_decisions d WHERE d.id = NEW.id OR (d.mandate_id = NEW.mandate_id AND d.publication_sequence = NEW.publication_sequence)) BEGIN SELECT RAISE(ABORT, 'allocation_publication_decisions row already exists (no replace)'); END;
CREATE TRIGGER IF NOT EXISTS trg_allocation_publication_decisions_sequence BEFORE INSERT ON allocation_publication_decisions FOR EACH ROW WHEN NEW.publication_sequence IS NOT (SELECT COALESCE(MAX(d.publication_sequence), 0) + 1 FROM allocation_publication_decisions d WHERE d.mandate_id = NEW.mandate_id) BEGIN SELECT RAISE(ABORT, 'CCX_PUBLICATION_RACE'); END;
CREATE TRIGGER IF NOT EXISTS trg_allocation_publication_decisions_envelope BEFORE INSERT ON allocation_publication_decisions FOR EACH ROW WHEN NEW.publishable = 1 AND NOT EXISTS (SELECT 1 FROM advisory_decision_envelopes e WHERE e.id = NEW.envelope_id AND e.tenant_id = NEW.tenant_id AND e.mandate_id = NEW.mandate_id AND e.status = 'SEALED' AND e.freshness_status = 'FRESH' AND e.envelope_hash = NEW.published_envelope_hash) BEGIN SELECT RAISE(ABORT, 'CCX_ALLOCATION_NOT_PUBLISHABLE'); END;
CREATE TRIGGER IF NOT EXISTS trg_allocation_publication_decisions_no_update BEFORE UPDATE ON allocation_publication_decisions FOR EACH ROW BEGIN SELECT RAISE(ABORT, 'allocation_publication_decisions is append-only'); END;
CREATE TRIGGER IF NOT EXISTS trg_allocation_publication_decisions_no_delete BEFORE DELETE ON allocation_publication_decisions FOR EACH ROW BEGIN SELECT RAISE(ABORT, 'allocation_publication_decisions is append-only'); END;
CREATE TRIGGER IF NOT EXISTS trg_allocation_active_publications_insert BEFORE INSERT ON allocation_active_publications FOR EACH ROW WHEN EXISTS (SELECT 1 FROM allocation_active_publications p WHERE p.id = NEW.id OR p.mandate_id = NEW.mandate_id) OR NEW.optimistic_version IS NOT 1 OR NOT EXISTS (SELECT 1 FROM allocation_publication_decisions d WHERE d.id = NEW.publication_id AND d.tenant_id = NEW.tenant_id AND d.mandate_id = NEW.mandate_id AND d.publishable = 1) BEGIN SELECT RAISE(ABORT, 'CCX_PUBLICATION_RACE'); END;
CREATE TRIGGER IF NOT EXISTS trg_allocation_active_publications_update BEFORE UPDATE ON allocation_active_publications FOR EACH ROW WHEN NEW.id IS NOT OLD.id OR NEW.tenant_id IS NOT OLD.tenant_id OR NEW.mandate_id IS NOT OLD.mandate_id OR NEW.optimistic_version IS NOT OLD.optimistic_version + 1 OR NOT EXISTS (SELECT 1 FROM allocation_publication_decisions d WHERE d.id = NEW.publication_id AND d.tenant_id = NEW.tenant_id AND d.mandate_id = NEW.mandate_id AND d.publishable = 1 AND d.publication_sequence > (SELECT o.publication_sequence FROM allocation_publication_decisions o WHERE o.id = OLD.publication_id)) BEGIN SELECT RAISE(ABORT, 'CCX_PUBLICATION_RACE'); END;
CREATE TRIGGER IF NOT EXISTS trg_allocation_active_publications_no_delete BEFORE DELETE ON allocation_active_publications FOR EACH ROW BEGIN SELECT RAISE(ABORT, 'allocation_active_publications: pointer is never deleted'); END;

-- CCX-P5 Kanal-Envelope (Vertrag 2026-11-13 §8): textgleich mit
-- database.py CHANNEL_PUBLICATION_SQLITE_TABLE_DDL / _TRIGGERS.
CREATE TABLE IF NOT EXISTS advisory_channel_publications (
    id                            TEXT PRIMARY KEY,
    tenant_id                     TEXT NOT NULL REFERENCES tenants(id),
    mandate_id                    TEXT NOT NULL REFERENCES mandates(id),
    envelope_id                   TEXT NOT NULL,
    channel                       TEXT NOT NULL CHECK(channel IN ('API','CLASSIC','REACT','PDF','ADVISOR_SIGNATURE','ONSITE_SIGNATURE','HANDOFF','ARCHIVE')),
    artifact_id                   TEXT NOT NULL,
    schema_version                TEXT NOT NULL CHECK(schema_version = 'ares/channel-publication/1'),
    channel_payload_hash          TEXT NOT NULL CHECK(length(channel_payload_hash) = 64),
    render_hash                   TEXT CHECK(render_hash IS NULL OR length(render_hash) = 64),
    rounding_policy_version       TEXT NOT NULL,
    bound_envelope_hash           TEXT NOT NULL CHECK(length(bound_envelope_hash) = 64),
    parameter_contract_version    TEXT NOT NULL,
    parameter_set_hash            TEXT NOT NULL CHECK(length(parameter_set_hash) = 64),
    goal_metric_contract_version  TEXT NOT NULL,
    goal_metric_payload_hash      TEXT NOT NULL CHECK(length(goal_metric_payload_hash) = 64),
    status                        TEXT NOT NULL CHECK(status = 'PUBLISHED'),
    created_at                    TEXT NOT NULL,
    created_by                    TEXT NOT NULL REFERENCES users(id),
    channel_sequence              INTEGER NOT NULL CHECK(channel_sequence >= 1),
    CONSTRAINT ck_advisory_channel_publications_render CHECK(
        channel NOT IN ('PDF','ARCHIVE','ADVISOR_SIGNATURE','ONSITE_SIGNATURE') OR render_hash IS NOT NULL),
    CONSTRAINT uq_advisory_channel_publications_tenant_id UNIQUE (tenant_id, id),
    CONSTRAINT uq_advisory_channel_publications_artifact UNIQUE (envelope_id, channel, artifact_id),
    CONSTRAINT fk_advisory_channel_publications_envelope FOREIGN KEY (tenant_id, envelope_id)
        REFERENCES advisory_decision_envelopes(tenant_id, id)
);
CREATE INDEX IF NOT EXISTS ix_advisory_channel_publications_tenant_id ON advisory_channel_publications(tenant_id);
CREATE INDEX IF NOT EXISTS ix_advisory_channel_publications_mandate ON advisory_channel_publications(tenant_id, mandate_id);
CREATE UNIQUE INDEX IF NOT EXISTS ux_advisory_channel_publications_sequence ON advisory_channel_publications(mandate_id, channel_sequence);
CREATE TRIGGER IF NOT EXISTS trg_advisory_channel_publications_envelope BEFORE INSERT ON advisory_channel_publications FOR EACH ROW WHEN NOT EXISTS (SELECT 1 FROM advisory_decision_envelopes e WHERE e.id = NEW.envelope_id AND e.tenant_id = NEW.tenant_id AND e.mandate_id = NEW.mandate_id AND e.status = 'SEALED' AND e.envelope_hash = NEW.bound_envelope_hash) BEGIN SELECT RAISE(ABORT, 'CCX_CHANNEL_BINDING_MISSING'); END;
CREATE TRIGGER IF NOT EXISTS trg_advisory_channel_publications_no_update BEFORE UPDATE ON advisory_channel_publications FOR EACH ROW BEGIN SELECT RAISE(ABORT, 'advisory_channel_publications is append-only'); END;
CREATE TRIGGER IF NOT EXISTS trg_advisory_channel_publications_no_delete BEFORE DELETE ON advisory_channel_publications FOR EACH ROW BEGIN SELECT RAISE(ABORT, 'advisory_channel_publications is append-only'); END;
CREATE TRIGGER IF NOT EXISTS trg_advisory_channel_publications_sequence BEFORE INSERT ON advisory_channel_publications FOR EACH ROW WHEN NEW.channel_sequence IS NOT (SELECT COALESCE(MAX(p.channel_sequence), 0) + 1 FROM advisory_channel_publications p WHERE p.mandate_id = NEW.mandate_id) BEGIN SELECT RAISE(ABORT, 'CCX_CHANNEL_SEQUENCE_RACE'); END;
