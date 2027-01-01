"""Versioned, complete tenant-scope inventory of every ORM table (PG-002).

Closure review of PR #666: ``tenant_scoped_table_names()`` discovers RLS
tables only by a physical ``tenant_id`` column. A sensitive table without
that column was silently outside the RLS plan, and the CI guard stayed green
because it only checked tables it had already discovered.

This registry classifies EVERY table of ``Base.metadata`` explicitly:

``tenant_direct``     own ``tenant_id`` column, strict RLS policy.
``global_reference``  shared reference data: either a ``tenant_id`` where NULL
                      means "valid for all tenants" (RLS read-all/write-own,
                      ``services.postgres_rls.GLOBAL_REFERENCE_TABLES``) or no
                      tenant column at all (market data, FX, house matrix ...).
``tenant_derived``    tenant only reachable through a parent
                      (``(column, parent_table)``); NOT yet in the RLS plan.
                      Each such table is an open PG-002 item until it gets
                      a direct ``tenant_id``. The parent route must end in a
                      ``tenant_direct`` table.
``system_only``       installation/system state without tenant data.

``tests/test_tenant_database_boundary.py`` fails when a table is missing
from the registry, when the registry names a table that no longer exists,
or when the classification contradicts the schema / the RLS plan. A new
table therefore cannot ship unclassified.
"""
from __future__ import annotations

INVENTORY_VERSION = "2026-12-07.1"

TENANT_DIRECT = "tenant_direct"
GLOBAL_REFERENCE = "global_reference"
TENANT_DERIVED = "tenant_derived"
SYSTEM_ONLY = "system_only"

CATEGORIES = (TENANT_DIRECT, GLOBAL_REFERENCE, TENANT_DERIVED, SYSTEM_ONLY)

TENANT_DIRECT_TABLES: frozenset[str] = frozenset({
    # H-179 L2/L3 Vertragsschicht (2026-11-21): Owner-Inhalte der Firma samt
    # Vier-Augen-Freigabe (append-only, tenant_id NOT NULL) und Mandats-Evidenz
    # (Gruende der Empfehlung, W033-Bestaetigung) mit INSERT-Guard aus dem Mandat.
    "advice_rationales",
    # L2c (H-192): Berichtsnotiz-Versionen (append-only, Guard aus dem Mandat).
    "mandate_report_note_versions",
    "owner_content_approvals",
    "owner_content_versions",
    "w033_client_declarations",
    # CCX-P1 Snapshot und Hash (2026-11-14): versiegelter Beratungsentscheid,
    # Bindungen, Effective-Input-Manifest -- tenant_id NOT NULL, Mandant aus
    # dem Mandat (INSERT-Guard), Bindungen per (tenant_id, envelope_id)-FK.
    "advisory_decision_envelopes",
    # CCX-P2 Invalidation und Staleness (2026-11-14): Abhaengigkeitskanten
    # (Route ueber envelope_id) und Invalidationsereignisse (mandate_id) --
    # tenant_id NOT NULL, Mandant per (tenant_id, envelope_id)-FK.
    "advisory_dependency_edges",
    # CCX-P5 Kanal-Envelope (2026-11-21): Kanalzeilen -- tenant_id NOT NULL,
    # Mandant per INSERT-Guard aus Mandat/Ersteller, Envelope per (tenant_id,
    # envelope_id)-FK.
    "advisory_channel_publications",
    "advisory_effective_input_manifests",
    "advisory_envelope_bindings",
    "advisory_invalidation_events",
    # CCX-P4 Allocation-Publish (2026-11-14): Publikationsentscheide und
    # Active-Pointer -- tenant_id NOT NULL, Mandant per INSERT-Guard aus dem
    # Mandat, Entscheid per (tenant_id, envelope_id)-FK, Pointer per
    # (tenant_id, publication_id)-FK.
    "allocation_active_publications",
    "allocation_publication_decisions",
    "audit_log",
    # CCX-P3 Markt- und Depot-Wahrheit (2026-11-14): Bewertungs-Snapshot,
    # Positionszeilen, Entscheid je Position -- tenant_id NOT NULL; Snapshot und
    # Ledger per INSERT-Guard aus dem Mandat, Zeilen per (tenant_id,
    # snapshot_id)-FK, Ledger per (tenant_id, envelope_id)-FK.
    "holdings_valuation_rows",
    "holdings_valuation_snapshots",
    "position_decision_ledger",
    # H8 C-2/C-5/Luecke 10 (Compliance-Audit 2026-11-07): Kundeninformation,
    # KYC-Bestaetigung samt Freigabe, Vertretung, rechtliche Angaben der Firma
    # -- tenant_id direkt bei der Erfassung (aus Kunde bzw. Mandat).
    "client_information_deliveries",
    "client_representations",
    "clients",
    # PG-002 (Red-Team 2026-10-28, Befund 6): append-only Mandats-Evidenz,
    # Mandant aus dem Mandat (core/mandate_evidence_tenant_boundary.py).
    "depot_check_analysis_snapshots",
    "depot_snapshots",
    "kyc_confirmation_approvals",
    "kyc_confirmation_decisions",
    "kyc_confirmation_rejections",
    "kyc_confirmations",
    # C-890-01: Wiedervorlage-Policy der KYC-Bestaetigung je Firma/Jurisdiktion
    # samt Vier-Augen-Aktivierung (append-only, tenant_id NOT NULL).
    "kyc_review_policies",
    "kyc_review_policy_activations",
    "mandates",
    "onsite_signature_challenges",
    "onsite_signature_events",
    "onsite_signature_evidence",
    # PRIVACY-001: Aufbewahrungsmatrix, Rollen, Legal Holds, Loeschvorgaenge.
    "privacy_erasure_cases",
    "privacy_erasure_dispositions",
    "privacy_legal_holds",
    # H10 C-DSG-01: Angaben des Verantwortlichen je Mandant.
    "privacy_owner_values",
    # H10 C-DSG-02: Betroffenenanfragen je Mandant.
    "privacy_subject_requests",
    # H10 Nachtrag 1: Freigabefassungen, Ereignisse, Egress-Protokoll.
    "outbound_processing_manifest_versions",
    "privacy_egress_daily_counts",
    "privacy_egress_events",
    "privacy_security_incident_artifacts",
    "privacy_security_incident_events",
    "privacy_subject_request_events",
    "processing_activity_versions",
    "privacy_retention_policies",
    "privacy_role_designations",
    # H10 C-DSG-04: Register der Sicherheitsvorfaelle je Mandant.
    "privacy_security_incidents",
    # PG-002-Folgeauftrag: Mandant ueber Lauf -> Mandat (Guard + Backfill).
    "product_eligibility_overrides",
    "product_eligibility_snapshots",
    # C-COMP-02: unveraenderlicher Lauf-Snapshot, direkt an Tenant und Mandat.
    "product_evidence_snapshots",
    "product_universe_entries",
    "protocol_bausteine",
    # PG-002 (Closure-Review PR #662): append-only Risiko-Evidence, Mandant
    # aus dem Mandat abgeleitet (services/risk_evidence_tenant_boundary.py).
    "risk_override_decisions",
    "risk_profile_signoffs",
    # RISK-CAPACITY-EVALUATION-SNAPSHOT-001: append-only Plausibilitaets-
    # Evidenz, Mandant aus dem Mandat (hash-gebunden).
    "risk_capacity_plausibility_evaluations",
    # E1 Nachhaltigkeitspraeferenzen (Dok. 106): append-only Kundenpraeferenz
    # je Mandat, Mandant aus dem Mandat (core/mandate_evidence_tenant_boundary.py).
    "investment_preference_decisions",
    # AUDIT-2026-11 T1: Hausstandard Nachhaltigkeitsschwellen je Tenant.
    "sustainability_exclusion_standards",
    # D1-6 (H-328 P0-2a): NAV-Historie eigener Fonds je Mandant (Reihen,
    # Bewertungskalender, Werte, Importauftraege; Alembic f2a6c9e4b8d1).
    "fund_nav_series",
    "fund_nav_calendar_periods",
    "fund_nav_points",
    "fund_nav_import_batches",
    "tenant_legal_profiles",
    "users",
    # H-226 B4a: Integrationsclient mit festem Mandanten (einzige Mandantenquelle).
    "machine_clients",
    # H-226 B3a: Verknuepfung Benutzer <-> (Issuer, Subject) des Identitaetsdienstes.
    "user_identities",
    # H-226 B5a: Fremdzuordnung je Mandant und Quelle; Idempotenz-Ergebnisse.
    "external_references",
    "api_idempotency_records",
    # H-226 B5c: Feldhoheit je Integrationsclient; Sync-Ledger der Fachwirkungen.
    "api_field_authority_events",
    "sync_ledger",
    # H-226 B7: Ereignis-Outbox, Abonnements, Zustellung und Zustell-Audit.
    "event_outbox",
    "event_subscriptions",
    "event_deliveries",
    "event_delivery_attempts",
    # H-226 B6: Importauftraege (Staging), Quellversionen, Faelle statt Wirkung.
    "import_jobs",
    "import_records",
    "connector_object_versions",
    "sync_cases",
    # H-226 B5f (AC-66): die 30 bisher abgeleiteten Tabellen mit Kunden-/
    # Mandatsbezug -- tenant_id aus dem Eltern-Datensatz (core/mandate_evidence_tenant_boundary.py, PG002_TABLES).
    "advisory_log",
    "cashflows",
    "client_due_diligence",
    "client_knowledge",
    "client_logins",
    "client_nationalities",
    "client_opt_history",
    "client_pii_keys",
    "client_tax_residencies",
    "conflict_of_interest_disclosures",
    "contract_documents",
    "financial_coverage_attestations",
    "goal_lifecycle_transitions",
    "goal_revision_decisions",
    "goals",
    "mandate_baustein_selections",
    "mandate_report_notes",
    "optimizer_runs",
    "planning_assumptions",
    "portfolio_handoffs",
    "product_eligibility_decisions",
    "recommendation_holdings",
    "recommendation_positions",
    "recommendation_runs",
    "review_triggers",
    "risk_assessment_answers",
    "risk_assessments",
    "strategy_snapshots",
    "suitability_checks",
    "target_allocations",
    # C-H260-01: Vier-Augen-Antraege je Mandant (Antrag und Entscheid).
    "dual_control_requests",
    # PG-002 (Closure-Review PR #666): bisher nur transitiv ueber clients.
    "wealth_inflows",
    "wealth_positions",
})

# Tables with a nullable tenant_id where NULL = global (read for all tenants).
GLOBAL_REFERENCE_TENANT_TABLES: frozenset[str] = frozenset({
    "capital_market_assumptions",
    "product_eligibility_rule_sets",
    "product_eligibility_rules",
    "product_evidence_items",
    # AUDIT-2026-11 T1: NULL = Plattform-Nachweis eines globalen Katalogfonds.
    "product_sustainability_attributes",
    "products",
})

# Shared reference data without any tenant column.
GLOBAL_REFERENCE_PLAIN_TABLES: frozenset[str] = frozenset({
    "asset_class_annual_returns",
    # H-292 BT-18: Quarantaene falscher Jahresrenditen (global wie die Quelle).
    "asset_class_annual_return_quarantine",
    "asset_class_fx_history",
    "asset_class_price_history",
    "building_blocks",
    # CMA-001: CMA_POLICY-Paket (global wie optimizer_policies; Schreiben nur
    # Portfolio Management).
    "cma_policies",
    "cma_policy_approvals",
    "cma_policy_components",
    "fx_rates",
    "house_matrix",
    "jurisdiction_home_bias_defaults",
    "jurisdiction_profiles",
    "market_data_cache",
    "optimizer_policies",
    "price_history",
    "product_suitability",
    # H-206 S1/S2: Referenzpakete der Risikoparameter (global wie
    # optimizer_policies; Schreiben nur Portfolio Management).
    "reference_package_decisions",
    "reference_packages",
    # A1210-02 (H-380): Freigabe der Stress-Modellreihe je Installation (global
    # wie das Modellpaket; Schreiben nur Installationsbetreiber, vier Augen).
    "stress_model_release_decisions",
    "tax_parameter_sets",
})

SYSTEM_ONLY_TABLES: frozenset[str] = frozenset({
    "audit_chain_verification_status",
    "audit_log_sequence_counter",
    "bootstrap_lock",
    "login_attempts",
    "login_lockouts",
    # H-226 B4a: verbrauchte DPoP-Nachweise (nur Hash, keine Personendaten).
    "machine_dpop_proofs",
    # H-226 B4b: Rate-Limit-Zaehler je Bucket und Minute (keine Personendaten).
    "machine_rate_windows",
    # H-226 B3a: kurzlebige OIDC-Anmeldevorgaenge (nur Hashes, Benutzer-ID).
    "oidc_login_states",
    # H-226 B8: Worker-Lease (Fencing) und Job-Ausfuehrungen (keine Personendaten).
    "worker_leases",
    "job_executions",
    # H-226 B2c: Register der Schluesselversionen (nur Umschlag und Hash).
    "kek_key_versions",
    # C-H276-03: Operation-IDs der Loeschvorgaenge (Journal-Abgleich).
    "erasure_journal_operations",
    # H-226 B9: Position des SIEM-Exports (Nummer und Hash der Auditkette).
    "siem_export_state",
    "market_data_validation_log",
    "tenants",
})

# (column, parent table): the route along which the tenant is derived today.
TENANT_DERIVED_TABLES: dict[str, tuple[str, str]] = {
    "adviser_registrations": ("user_id", "users"),
    "refresh_tokens": ("user_id", "users"),
}


# tenant_direct tables without an own client_id/mandate_id column: the route
# to the client/mandate (for the erasure inventory and the ratchet below).
TENANT_DIRECT_PARENT_ROUTES: dict[str, tuple[str, str]] = {
    "product_eligibility_decisions": ("snapshot_id", "product_eligibility_snapshots"),
    "recommendation_holdings": ("run_id", "recommendation_runs"),
    "recommendation_positions": ("run_id", "recommendation_runs"),
    "risk_assessment_answers": ("assessment_id", "risk_assessments"),
    "advisory_dependency_edges": ("envelope_id", "advisory_decision_envelopes"),
    "advisory_envelope_bindings": ("envelope_id", "advisory_decision_envelopes"),
    "holdings_valuation_rows": ("snapshot_id", "holdings_valuation_snapshots"),
    "product_eligibility_overrides": ("recommendation_run_id", "recommendation_runs"),
}

# PG-002 ratchet (tests/test_tenant_direct_ratchet.py): a tenant_derived table
# with a client/mandate reference is allowed ONLY when listed here with a
# reason. New tables get tenant_id directly (pattern:
# core/mandate_evidence_tenant_boundary.py). The list only shrinks.
# H-226 B5f (AC-66): seit 2026-12-07 leer.
TENANT_DERIVED_BACKLOG: dict[str, str] = {
}

_CLIENT_MANDATE_COLUMNS = frozenset({"client_id", "mandate_id"})


def client_scope_routes() -> dict[str, tuple[str, str]]:
    """All known parent routes (tenant_derived + tenant_direct without an own
    client/mandate column), e.g. for the erasure inventory."""
    return {**TENANT_DERIVED_TABLES, **TENANT_DIRECT_PARENT_ROUTES}


def client_or_mandate_bound_derived_tables(
    metadata_tables: dict, derived_routes: dict[str, tuple[str, str]] | None = None,
) -> set[str]:
    """tenant_derived tables with a client/mandate reference: an own
    client_id/mandate_id column, or a route whose parent is clients/mandates
    or itself carries such a reference (transitively)."""
    routes = TENANT_DERIVED_TABLES if derived_routes is None else derived_routes
    bound_parents: set[str] = {"clients", "mandates"}
    for name, table in metadata_tables.items():
        if _CLIENT_MANDATE_COLUMNS & set(table.c.keys()):
            bound_parents.add(name)
    result: set[str] = set()
    changed = True
    while changed:
        changed = False
        for name, (_column, parent) in routes.items():
            if name in result or name not in metadata_tables:
                continue
            if name in bound_parents or parent in bound_parents:
                result.add(name)
                bound_parents.add(name)
                changed = True
    return result


def classification() -> dict[str, str]:
    """table name -> category (each table exactly once)."""
    result: dict[str, str] = {}
    groups = (
        (TENANT_DIRECT, TENANT_DIRECT_TABLES),
        (GLOBAL_REFERENCE, GLOBAL_REFERENCE_TENANT_TABLES | GLOBAL_REFERENCE_PLAIN_TABLES),
        (TENANT_DERIVED, frozenset(TENANT_DERIVED_TABLES)),
        (SYSTEM_ONLY, SYSTEM_ONLY_TABLES),
    )
    for category, names in groups:
        for name in names:
            if name in result:
                raise ValueError(f"Tabelle {name!r} ist doppelt klassifiziert ({result[name]}, {category})")
            result[name] = category
    return result


def rls_planned_tables() -> frozenset[str]:
    """Tables that must carry an RLS policy (strict or reference)."""
    return TENANT_DIRECT_TABLES | GLOBAL_REFERENCE_TENANT_TABLES


def inventory_problems(metadata_tables: dict) -> list[str]:
    """Contradictions between the registry and the ORM schema (empty = consistent)."""
    problems: list[str] = []
    try:
        classified = classification()
    except ValueError as exc:
        return [str(exc)]
    names = set(metadata_tables)
    for name in sorted(names - set(classified)):
        problems.append(f"unklassifizierte Tabelle: {name}")
    for name in sorted(set(classified) - names):
        problems.append(f"Registry nennt unbekannte Tabelle: {name}")
    for name in sorted(names & set(classified)):
        columns = set(metadata_tables[name].c.keys())
        category = classified[name]
        has_tenant = "tenant_id" in columns
        if category == TENANT_DIRECT and not has_tenant:
            problems.append(f"{name}: tenant_direct ohne tenant_id-Spalte")
        if name in GLOBAL_REFERENCE_TENANT_TABLES and not has_tenant:
            problems.append(f"{name}: globale Referenztabelle ohne tenant_id-Spalte")
        if category in (TENANT_DERIVED, SYSTEM_ONLY) and has_tenant:
            problems.append(f"{name}: hat tenant_id, ist aber als {category} klassifiziert")
        if name in GLOBAL_REFERENCE_PLAIN_TABLES and has_tenant:
            problems.append(f"{name}: hat tenant_id, ist aber als tenantlose Referenz klassifiziert")
        if category == TENANT_DERIVED:
            column, parent = TENANT_DERIVED_TABLES[name]
            if column not in columns:
                problems.append(f"{name}: Ableitungsspalte {column} fehlt")
            seen = {name}
            current = parent
            while current in TENANT_DERIVED_TABLES and current not in seen:
                seen.add(current)
                current = TENANT_DERIVED_TABLES[current][1]
            if current not in TENANT_DIRECT_TABLES:
                problems.append(f"{name}: Ableitungskette endet nicht in tenant_direct ({current})")
    return problems
