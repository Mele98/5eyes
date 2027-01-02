"""K-2: ``import main`` registriert ``users`` (B-16).

K-2 hatte den Direktimport ``import models.users`` zunaechst aus ``main.py``
entfernt; seit K-2-Review M1 (``e101ed7d``) steht er dort wieder explizit.
Zusaetzlich registrieren Router, die ``main`` auf Modulebene vor der
App-Erzeugung importiert (``routers.auth`` u. a.), die Tabelle ``users``.
Damit weder ein kuenftiger Umbau von ``main.py`` noch ein Router-Umbau die
Registrierung still verliert, prueft dieser Test in einem frischen Interpreter:

1. Nach ``import main`` steht ``users`` in ``Base.metadata.tables``.
2. ``Base.metadata.sorted_tables`` (Tabellennamen in Reihenfolge) und
   ``app.openapi()`` (kanonisches JSON) haben exakt den Stand vor K-2
   (Golden-Hashes, berechnet auf ``origin/develop`` 1730911e und auf dem
   K-2-Head identisch; ``sorted_tables`` unveraendert seit 9e6b7dd9, der
   OpenAPI-Hash wurde beim Rebase auf 1730911e und mit OF-1 (Audit 2026-11/06,
   neue Felder exchange_code/exchange_code_status/candidates) nachgefuehrt). Aendert eine legitime Schema-/API-Aenderung einen
   Hash, wird der Golden-Wert bewusst im selben Commit nachgefuehrt.

Negativkontrolle: ``database`` allein registriert ``users`` nicht -- die
Pruefung ist also nicht trivial erfuellt.

Frischer Interpreter, damit bereits importierte Module anderer Tests das
Ergebnis nicht faerben; eigene ``DB_PATH`` unter ``tmp_path`` (der Import
oeffnet keine Datenbank, siehe test_openapi_artifact.py).
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent

# H-144 (F6): + audit_chain_verification_status (einzige Abweichung der
# Tabellenliste gegenueber 2e5dfcc3, per Diff der sorted_tables geprueft).
# H8 (2026-11-07): fuenf neue Tabellen (tenant_legal_profiles,
# client_information_deliveries, kyc_confirmations, kyc_confirmation_approvals,
# client_representations), keine bestehende Tabelle umbenannt/entfernt.
# RC-CH-1 (H8-Merge): Pin(s) aus dem Tree neu berechnet, keine Seite gewaehlt.
# C-890-01 (2026-11-11): zwei neue Tabellen (kyc_review_policies,
# kyc_review_policy_activations) und acht nullable Bindungsspalten an
# kyc_confirmations; keine bestehende Tabelle umbenannt/entfernt.
# C-890-01 Nachtrag 2: neue Tabelle kyc_confirmation_rejections.
# C-890-01 Nachtrag 3: neue Tabelle kyc_confirmation_decisions, neun Spalten an users.
# RC-CH-1 (C-890-01-Merge): Pin(s) aus dem Tree neu berechnet, keine Seite gewaehlt.
# H10 (2026-11-11): drei neue Tabellen (privacy_owner_values,
# privacy_subject_requests, privacy_security_incidents), keine bestehende
# Tabelle umbenannt/entfernt.
# H10 Nachtrag 1: fuenf neue Tabellen (processing_activity_versions,
# outbound_processing_manifest_versions, privacy_egress_events,
# privacy_subject_request_events, privacy_security_incident_events).
# H10 Nachtrag 2: neue Tabelle privacy_security_incident_artifacts.
# H10 Nachtrag 3: neue Tabelle privacy_egress_daily_counts.
# RC-CH-1 (H10-Merge): Pin(s) aus dem Tree neu berechnet, keine Seite gewaehlt.
# E2a Nachhaltigkeitspraeferenzen (Dok. 106): neue append-only Tabelle
# investment_preference_decisions (+ tenants.sustainability_review_months,
# contract_documents.bound_preference_decision_hash).
# RC-CH-1 (E2-Merge): Pin(s) aus dem Tree neu berechnet, keine Seite gewaehlt.
# CCX-P1 Snapshot und Hash (2026-11-14): drei neue Tabellen
# (advisory_decision_envelopes, advisory_envelope_bindings,
# advisory_effective_input_manifests), keine bestehende Tabelle umbenannt/entfernt.
# CCX-P2 Invalidation und Staleness (2026-11-14): zwei neue Tabellen
# (advisory_dependency_edges, advisory_invalidation_events), 107 Tabellen,
# keine bestehende Tabelle umbenannt/entfernt.
# CCX-P3 Markt-/Depot-Wahrheit (2026-11-14): drei neue Tabellen
# (holdings_valuation_snapshots, holdings_valuation_rows, position_decision_ledger),
# keine bestehende Tabelle umbenannt/entfernt (Integration P1->P2->P3: 110 Tabellen).
# CCX-P4 Allocation-Publish (2026-11-14): zwei neue Tabellen
# (allocation_publication_decisions, allocation_active_publications), 112 Tabellen,
# keine bestehende Tabelle umbenannt/entfernt.
# CCX-P4 Nachtrag 1 (N-910-06): FK allocation_publication_decisions.target_allocation_id
# -> target_allocations aendert nur die Abhaengigkeitsreihenfolge (112 Tabellen).
# CCX-P5 Kanal-Envelope (2026-11-21): eine neue Tabelle
# (advisory_channel_publications), 113 Tabellen, keine bestehende Tabelle
# umbenannt/entfernt.
# H-179 L2/L3 (2026-11-21): vier neue Tabellen (owner_content_versions,
# owner_content_approvals, advice_rationales, w033_client_declarations),
# keine bestehende Tabelle umbenannt/entfernt.
# P5b (N-925-08): gleiche 113 Tabellen; nur die topologische Reihenfolge
# verschiebt sich durch den neuen FK advisory_channel_publications.mandate_id
# -> mandates. Aus dem Tree neu berechnet.
# Merge H-179 + P5b: 117 Tabellen, aus dem Tree neu berechnet.
# L2c (H-192): eine neue Tabelle (mandate_report_note_versions), 118 Tabellen,
# keine bestehende Tabelle umbenannt/entfernt. Aus dem Tree neu berechnet.
# C-COMP-02: zwei neue Tabellen (product_evidence_items, product_evidence_snapshots),
# 120 Tabellen, keine bestehende Tabelle umbenannt/entfernt. Aus dem Tree neu berechnet.
# H-206 S1/S2: zwei neue Tabellen (reference_packages, reference_package_decisions),
# 122 Tabellen, keine bestehende Tabelle umbenannt/entfernt. Aus dem Tree neu berechnet.
# H-226 B4a: zwei neue Tabellen (machine_clients, machine_dpop_proofs), 124
# Tabellen; ohne sie ergibt die Liste exakt den bisherigen Pin 301a4b71...
# H-226 B4b: neue Tabelle machine_rate_windows, 125 Tabellen; ohne sie exakt
# der B4a-Pin 51e5150b...
# H-226 B3a: zwei neue Tabellen (user_identities, oidc_login_states), 127
# Tabellen; ohne sie exakt der B4b-Pin 902d980a...
# H-226 B5a: zwei neue Tabellen (external_references, api_idempotency_records),
# 129 Tabellen; ohne sie exakt der B3a-Pin f221c6c6...
# H-226 B5c: zwei neue Tabellen (api_field_authority_events, sync_ledger), 131
# Tabellen; ohne sie exakt der B5a-Pin 5c01d336...
# C-H260-01: eine neue Tabelle (dual_control_requests), 132 Tabellen; ohne sie
# exakt der B5c-Pin 9ab8a6e7...
# H-226 B7: vier neue Tabellen (event_outbox, event_subscriptions,
# event_deliveries, event_delivery_attempts), 135 Tabellen; ohne sie exakt der
# B5c-Pin 9ab8a6e7...
# Merge C-H260-01 + B7: 136 Tabellen (B7-Pin 66fa012e plus dual_control_requests).
# H-226 B6: vier neue Tabellen (import_jobs, import_records,
# connector_object_versions, sync_cases), 139 Tabellen; ohne sie exakt der
# B7-Pin 66fa012e...
# Merge Vier-Augen + B7 + B6: B6-Tabellen zusaetzlich zum Merge-Pin von B7.
# H-226 B8: zwei neue Systemtabellen (worker_leases, job_executions), 141
# Tabellen; ohne sie exakt der B6-Pin 01a40036...
# Merge Vier-Augen + B8: B8-Tabellen zusaetzlich zum Merge-Pin von B6.
# C-H276-03: neue Systemtabelle erasure_journal_operations (Operation-ID je Loeschung, Journal-Abgleich), 142
# H-226 B2c: eine neue Systemtabelle (kek_key_versions); ohne sie exakt der
# Merge-Pin von B8/B9 (vor C-H276-03: 4f28926f..., danach b95bccac...), 143.
# H-226 B9: eine neue Systemtabelle (siem_export_state), 144 Tabellen; ohne sie
# exakt der B2c-Pin 30f0752a...
# H-292 BT-18: eine neue Tabelle (asset_class_annual_return_quarantine), 146
# Tabellen; ohne sie exakt der B9-Pin 5c769a82...
# D1-6 (H-328 P0-2a): vier neue Tabellen (fund_nav_series,
# fund_nav_calendar_periods, fund_nav_points, fund_nav_import_batches), 150
# Tabellen; keine bestehende Tabelle umbenannt/entfernt. Vorher 1aa3070f...
GOLDEN_SORTED_TABLES_SHA256 = "c6bd25e5fcfea993dcdd595aa6b56de9b50d4aef775823d68c8772e8cb2c9675"
# N-869-0 (Pruefrunde #869): nachgefuehrt fuer GET /admin/system/audit-log/verify
# und die Schemas AuditChainGap/AuditChainSection/AuditChainVerification/
# AuditLegacySection (H-865-2). Kein bestehender Pfad, kein bestehendes Schema
# geaendert (Feld-Diff von api/openapi.json, vom Pruefer bestaetigt).
# N-869-2: AuditLegacySection + ambiguous/ambiguous_ids/unexpected_unhashed/
# unexpected_unhashed_ids (nur dieses Schema, Feld-Diff geprueft).
# N-869-4: nur die description von GET /admin/system/audit-log/verify
# (Docstring: Operator-Bypass unter PG-RLS), Feld-Diff geprueft.
# N-869-6: AuditChainSection + ambiguous/ambiguous_count, AuditLegacySection
# + field_shift/field_shift_ids (nur additiv, Feld-Diff geprueft).
# Bestandssiegel: AuditLegacySection + seal_present/seal_ok/seal_sequence/
# seal_count (nur additiv, Feld-Diff geprueft).
# N-869-8: AuditLegacySection + seal_missing (nur additiv, Feld-Diff geprueft).
# Integrationsprobe 2026-11-07: Pins aus #856, #862, #868 und #869 zusammen-
# gefuehrt; api/openapi.json (Git-Merge ohne Konflikt) besteht
# scripts/export_openapi.py --check.
# H7 C-1: nur description von POST /clients/{client_id}/erase (Direktpfad stillgelegt, 409), Feld-Diff geprueft.
# H7 C-6: neu POST /privacy/policies/baseline (+BaselineProposal); description GET/POST /clients/{client_id}/due-diligence (GwV-FINMA statt RS 2016/7), Feld-Diff geprueft.
# H-144 (F4/F6): neue Pfade GET /admin/system/audit-log/verification-status,
# POST .../anchor/export und .../anchor/verify, neue Schemas AuditAnchor*,
# AuditChainVerificationStatusOut, AuditVerificationFindings. Kein bestehender
# Pfad, kein bestehendes Schema geaendert (Diff gegen 2e5dfcc3 geprueft).
# Pruefrunde H4: AuditAnchorVerifyRequest + allow_unsigned, AuditAnchorVerification
# + unsigned_accepted/signature "missing" (nur die neuen Schemas).
# RC-CH-1 (H4-Merge): api/openapi.json vollstaendig regeneriert (export_openapi.py),
# Pin aus dem Tree neu berechnet, keine Seite gewaehlt.
# H8 (2026-11-07): neu GET/PUT /compliance/legal-profile, GET
# /mandates/{mandate_id}/client-onboarding/status, POST
# /mandates/{mandate_id}/client-information/deliveries, GET
# /mandates/{mandate_id}/reports/kundeninformation.pdf, GET/POST
# /clients/{client_id}/kyc-confirmations (+ /approve), GET/POST
# /clients/{client_id}/representations (+ /revoke) samt Schemas; geaendert nur
# ClientDueDiligenceUpdate/-Response (acting_for_own_account ohne Default, neu
# acting_for_own_account_answered) und OptHistoryCreate/-Response
# (opt_out_criteria, document_id, opt_out_criteria_json). Feld-Diff geprueft.
# H8 nach Merge H7 (N-890-07): Pins gemeinsam neu. N-890-02/03/12/13: Delivery
# (delivery_timing, backdating_reason), KYC (identification_*, requires_second_approval),
# OptHistoryCreate.event_type als FIDLEG-Werteliste. Feld-Diff geprueft.
# RC-CH-1 (H8-Merge): Pin(s) aus dem Tree neu berechnet, keine Seite gewaehlt.
# C-890-01: neu GET/POST /compliance/kyc-review-policies, POST
# /compliance/kyc-review-policies/{policy_row_id}/activate (+ KycReviewPolicy*-
# Schemas); Request-Body von POST /clients/{client_id}/kyc-confirmations heisst
# KycConfirmationRequest (Felder unveraendert; KycConfirmationCreate ist das
# policy-gebundene Fachobjekt); additiv: KycConfirmationResponse.review_*,
# ClientOnboardingFinding (kyc_review_status, policy_ref, binding_defect,
# bound_next_review_due, current_max_due), ClientOnboardingStatusResponse.
# kyc_review_policy. Feld-Diff geprueft.
# C-890-01 Nachtrag 1: Rolle "compliance_reviewer" in UserCreate/UserUpdate/
# Einladung (Literal erweitert) und description von POST
# /compliance/kyc-review-policies/{policy_row_id}/activate. Feld-Diff geprueft.
# C-890-01 Nachtrag 2: neu GET /compliance/kyc-approvals, POST
# /compliance/kyc-approvals/{confirmation_id}/decision (+ KycPendingApproval*,
# KycSecondApproval*-Schemas); kein bestehender Pfad, kein bestehendes Schema
# geaendert. Feld-Diff geprueft.
# C-890-01 Nachtrag 3: nur additive Felder -- InviteCreate (reviewer_organisation,
# reviewer_reference), UserResponse (Konto-Herkunft), approver_account an
# KycConfirmationApprovalResponse/KycReviewPolicyResponse/
# KycSecondApprovalDecisionResponse, KycConfirmationResponse.
# personal_data_warnings, ClientOnboardingFinding.shortened_by_policy_version.
# Kein Pfad, kein bestehendes Feld geaendert. Feld-Diff geprueft.
# C-890-01 Nachtrag 4: neu POST /users/{user_id}/compromise (+ UserCompromise),
# UserResponse.compromised_since, InviteResponse.link_delivery; einzige
# Aenderung an Bestehendem: InviteResponse.invite_token optional (None, wenn
# der Link einer externen Compliance-Person nur per Mail geht). Feld-Diff geprueft.
# RC-CH-1 (C-890-01-Merge): Pin(s) aus dem Tree neu berechnet, keine Seite gewaehlt.
# H10 (2026-11-11): neu /privacy/processing-register (+ /export),
# /privacy/owner-fields (+ /{field_key}), /privacy/subject-requests (+ /{id},
# /identity, /extension, /decision, /export, /action, /delivery, /withdraw),
# /privacy/egress-manifest, /privacy/incidents (+ /gate, /{id}, /assessment,
# /notification-decision, /edoeb-notification, /subject-notification-decision,
# /subject-notification, /evidence, /close) samt 15 neuen Schemas; geaendert
# nur die description von GET /clients/{client_id}/data-export (stillgelegt,
# 409). Kein bestehendes Schema geaendert (Feld-Diff geprueft).
# H10 Codex-Vertrag 2026-11-12: neu POST /privacy/incidents/{incident_id}/remediation (Schema IncidentClosure wiederverwendet), sonst unveraendert.
# H10 Nachtrag 1: neu POST /privacy/processing-register/approve, POST
# /privacy/egress-manifest/approve, GET /privacy/egress-events (Schema
# VersionApproval); IncidentEvidence + sha256 (Pflicht). Feld-Diff geprueft.
# H10 Nachtrag 2: neu GET /privacy/egress-status (Banner), sonst unveraendert.
# H10 Nachtrag 2 (Codex C-900-03): IncidentEvidence + media_type/size_bytes (Pflicht), neu
# POST /privacy/incidents/{incident_id}/artifacts/{artifact_id}/verify (ArtifactVerification).
# H10 Nachtrag 3: neu POST /privacy/incidents/{incident_id}/notification-note, GET
# /privacy/egress-counts; Feld-Diff geprueft.
# RC-CH-1 (H10-Merge): Pin(s) aus dem Tree neu berechnet, keine Seite gewaehlt.
# G7 H-153 Nachtrag 4 (Grundregel Waehrung): nur additiv WealthSummaryResponse.amount_currency
# (Optional[str]), CashflowSummaryResponse.amount_currency und CashflowProjectionResponse.
# amount_currency (str, Default "CHF"); kein Pfad, kein bestehendes Feld geaendert
# (Feld-Diff von api/openapi.json, export_openapi.py --check gruen).
# RC-CH-1 (G7-Merge): Pin(s) aus dem Tree neu berechnet, keine Seite gewaehlt.
# E2a Nachhaltigkeitspraeferenzen (Dok. 106, Codex-Vertrag E2): GET
# /sustainability-preferences/definition, GET/POST /mandates/{id}/
# sustainability-preferences, Schemas SustainabilityPreference*/
# SustainabilityExclusionOption, ContractDocumentResponse.
# bound_preference_decision_hash und Tenant*.sustainability_review_months
# (nur additiv, alle optional bzw. neue Pfade).
# E2b: GET /mandates/{id}/strategy-option-coverage (StrategyOption*),
# SustainabilityPreferenceState.allocation_floor_* /allocation_stale_notice,
# SustainabilityExclusionOption.missing_sub_asset_classes/evidence,
# ContractDocumentResponse.bound_target_allocation_id (nur additiv).
# E2 Nachtrag 3 (N-901-06): GET /mandates/{id}/sustainability-preferences/
# exclusion-options?selected=... (nur additiv).
# RC-CH-1 (E2-Merge): Pin(s) aus dem Tree neu berechnet, keine Seite gewaehlt.
# H9 Nachtrag 2 (H-150): nachgefuehrt fuer GET /mandates/{mandate_id}/ist-projection-basis
# und die Schemas IstProjectionBasisResponse/IstProjectionCmaReference (nur additiv,
# kein bestehender Pfad/kein bestehendes Schema geaendert; Feld-Diff api/openapi.json).
# RC-CH-1 (H9-Merge): Pin(s) aus dem Tree neu berechnet, keine Seite gewaehlt.
# CCX-P1: GET /mandates/{id}/advisory-envelopes/current (AdvisoryEnvelopeResponse)
# und advisory_envelope_id/_hash in RecommendationFinalizeResponse.
# CCX-P2: GET /mandates/{id}/advisory-envelopes/current/freshness
# (AdvisoryEnvelopeFreshnessResponse), Frische-Felder in AdvisoryEnvelopeResponse,
# Query expected_input_manifest_hash an finalize, vier neue CCX-Reason-Codes.
# CCX-P3: confirm_no_existing_holdings an finalize; mandate_id/target_currency
# an cashflow-summary/-projection; fx_basis_hash/valuation_as_of/mandate_id in
# CashflowSummaryResponse; currency an WealthInflowCreate (Pflicht)/Update/Response.
# CCX-P4: GET/POST /mandates/{id}/allocation-publication, GET
# /mandates/{id}/target-allocation/published, publication_status in
# TargetAllocationResponse, AllocationPublication*-Schemas (inkl. approval_mode_label).
# CCX-P3 Nachtrag 1: finalize `confirm_valuations_current`; Tenant-Policy
# `fx_max_age_days`/`manual_valuation_max_age_days` in Tenant*-Schemas.
# Merge P3 Nachtrag 1 in CCX-P4 (2026-11-18): beide Schema-Erweiterungen.
# CCX-P4 Nachtrag 1 (N-910-02): eligible_approver_count/single_person_firm in den
# Publikations-Schemas, Tenant single_person_firm.
# K1 (2026-11-19): wealth-summary Query mandate_id/target_currency und Felder
# fx_basis_hash/valuation_as_of/mandate_id/amount_block_*, Summen optional (FX-Sperre);
# ter_status in Empfehlungspositionen; property_gate_review_json in Vermoegenspositionen.
# KN-B (2026-11-19): freshness in AllocationPublicationOverviewResponse, causes in
# AdvisoryEnvelopeFreshnessResponse (E2E2-05).
# KN5 (2026-11-20, N-917R4-02): AllocationBucketResponse liefert comparison_basis,
# current_strategy_amount_rappen und reserve_*_rappen (Reserve ausserhalb der Strategie).
# H-179 L2/L3 (2026-11-21): neue Pfade /compliance/owner-content (GET/POST,
# /{row_id}/approve), /mandates/{id}/contract-layer, .../advice-rationale,
# .../w033-declarations und Schemas OwnerContentCreate/OwnerContentApprove/
# AdviceRationaleCreate/W033DeclarationCreate; kein bestehender Pfad geaendert.
# P5b (N-925-04): nur additiv -- TargetAllocationResponse.decision_envelope/
# risk_parameter_set, AllocationPublicationOverviewResponse.decision_envelope,
# Schemas DecisionEnvelopeReference/ChannelPublicationReference; kein Pfad und
# kein bestehendes Feld geaendert (Feld-Diff api/openapi.json, export_openapi.py).
# P5c (N-930-01): nur additiv -- GoalAnalysisResponse.status_label/status_tone/
# status_color/status_bg (M-3-Anzeige, optional); kein Pfad und kein bestehendes
# Feld geaendert (Feld-Diff api/openapi.json: 44 hinzugefuegte Zeilen, export_openapi.py).
# Merge H-179 + P5b: beide additiv, aus dem Tree neu berechnet.
# Merge r5/kern-integration (dedc2f24, L2/L3) in P5c: beide additiv, aus dem Tree
# neu berechnet (api/openapi.json unveraendert gegen export_openapi.py).
# H-187 ROL-05: nur additiv -- neu GET /publication-inbox, POST
# /publication-inbox/{mandate_id}/approve (+ PublicationInboxItem/
# PublicationInboxApproveRequest); kein bestehender Pfad, kein bestehendes Schema
# geaendert (Feld-Diff api/openapi.json: 227 hinzugefuegte Zeilen, export_openapi.py).

# L2c (H-192): nur additiv -- ContractDocumentResponse.source_document_id
# (optional) und Beschreibung von PUT /report-notes; kein Pfad und kein
# bestehendes Feld geaendert (Feld-Diff api/openapi.json, export_openapi.py).
# Merge ROL-05 + L2c: beide additiv, aus dem Tree neu berechnet.
# L2d / N-938-01: mitigation_action ist eine geschlossene Kategorie (Literal);
# kein Pfad geaendert (Feld-Diff api/openapi.json, export_openapi.py).
# K3 (H-189, N-915-06): nur additiv -- GET/PUT /mandates/{id}/external-holdings
# [/{wp_id}] und Schemas ExternalHolding*; kein bestehender Pfad/Feld geaendert.
# K3 auf L2d: aus dem Tree neu berechnet (api/openapi.json, export_openapi.py).
# H-193 ROL-b: nur additiv -- ProductEligibilityApprovalRequest.seen_rules
# (optional, ProductEligibilitySeenRule), PublicationInboxItem.client_name,
# ProductEligibilityDraftItem.product_name/isin/asset_class/authored_by_names/rules
# (optional) und die descriptions der beiden Eignungsregel-Routen bzw. Schemas;
# kein Pfad, kein bestehendes Feld geaendert (Feld-Diff api/openapi.json:
# 99 hinzugefuegte, 3 geaenderte description-Zeilen, export_openapi.py).
# C-COMP-02: neue Pfade /products/evidence/overview, /products/{product_id}/evidence(+/approve),
# /products/evidence/{evidence_id}/retire|revoke samt Schemas ProductEvidence*; nur additiv.
# C-COMP-02 V2 (Vorab-Entscheid 6.1): AdvisoryEnvelopeResponse.product_evidence_set_hash
# (optional, nur additiv) + description (V2, V1 nur historisch); kein Pfad, kein
# bestehendes Feld geaendert (Feld-Diff api/openapi.json: 12 hinzugefuegte,
# 1 geaenderte description-Zeile, export_openapi.py; TS-Typen per gen-api-types).
# H-206 S1/S2/S3: neue Pfade /admin/reference-packages(+/template, /import,
# /{package_id}, /{package_id}/submit|approve|reject|revoke) samt Schemas
# ReferencePackage*, FeeAgreementInput; OptimizerPolicyCreate/Update.fee_agreement
# und OptimizerPolicyResponse.fee_agreement/fee_agreement_error/ic_release_ref/
# ic_released_at (optional). Nur additiv (Feld-Diff api/openapi.json: 963
# hinzugefuegte, 0 entfernte Zeilen, export_openapi.py; TS-Typen per gen-api-types).
# H-214: neue Pfade GET /product-universe/readiness und
# GET /mandates/{mandate_id}/product-universe/readiness (Antwort ohne Schema-Modell);
# kein bestehender Pfad/kein Feld geaendert (Feld-Diff api/openapi.json: 94
# hinzugefuegte, 0 entfernte Zeilen, export_openapi.py; TS-Typen per gen-api-types).
# H-217 C-G1-12: nur die description von POST /auth/change-password (">=8" -> ">=10"
# Zeichen); kein Pfad/kein Feld geaendert (Feld-Diff api/openapi.json: 1 geaenderte
# description-Zeile, export_openapi.py; TS-Typen enthalten keine descriptions).
# H-219 C-G1-20: POST /auth/2fa/enable|disable|recovery/regenerate verlangen jetzt
# current_password (Schema _TwoFACodeRequest -> _TwoFAReauthRequest; regenerate erhaelt
# erstmals einen Request-Body samt 422). Bewusste, sicherheitsbedingte Vertragsaenderung
# (Feld-Diff api/openapi.json: 31 hinzugefuegte, 5 geaenderte Zeilen, export_openapi.py;
# TS-Typen per gen-api-types; Oberflaeche sendet das Feld, twofa-reauth.js).
# H-226 B4a: neue Route GET /api/v1/principal (Machine Principal) samt Schema
# MachinePrincipalOut; kein bestehender Pfad/kein Feld geaendert (Feld-Diff
# api/openapi.json: 52 hinzugefuegte, 0 entfernte Zeilen, export_openapi.py).
# H-226 B3a: drei neue Routen /auth/oidc/start|callback|exchange samt Schemas
# OidcStartOut/OidcExchangeIn; kein bestehender Pfad/kein Feld geaendert
# (Feld-Diff api/openapi.json: 149 hinzugefuegte, 0 entfernte Zeilen).
# H-226 B3b: sechs SCIM-Routen /scim/v2 (Machine Principal); kein bestehender
# Pfad/kein Feld geaendert (Feld-Diff api/openapi.json: 231 hinzugefuegte, 0 entfernte Zeilen).
# H-226 B5a: zwei Routen /api/v1/external-references (POST, GET) samt Schemas;
# kein bestehender Pfad/kein Feld geaendert (Feld-Diff: 183 hinzugefuegte, 0 entfernte Zeilen).
# H-226 B5b: GET /api/v1/clients/{ares_id} und /clients/by-external-id/{external_id};
# kein bestehender Pfad/kein Feld geaendert (Feld-Diff: 96 hinzugefuegte, 0 entfernte Zeilen).
# H-226 B3a (Oberflaeche): BootstrapStatusResponse.enterprise_login (optional,
# Default false); kein Feld entfernt (Feld-Diff: 5 hinzugefuegte, 0 entfernte Zeilen).
# H-226 B5c: PATCH /api/v1/clients/{ares_id} und GET /api/v1/sync-ledger/{entry_id};
# kein bestehender Pfad/kein Feld geaendert (Feld-Diff: 111 hinzugefuegte, 0 entfernte Zeilen).
# C-H260-01: /admin/dual-control/requests (GET, POST) sowie .../approve und
# .../reject samt Schema DualControlCreate; kein bestehender Pfad/kein Feld
# geaendert (Feld-Diff: 215 hinzugefuegte, 0 entfernte Zeilen).
# H-226 B7: GET /api/v1/events/signing-keys; kein bestehender Pfad/kein Feld
# geaendert (Feld-Diff: 20 hinzugefuegte, 0 entfernte Zeilen).
# Merge C-H260-01 + B7: B7-Pin 25665a1c plus /admin/dual-control (wie C-H260-01, 215 Zeilen).
# H-226 B6: POST /api/v1/imports, GET /api/v1/imports/{job_id},
# POST /api/v1/imports/{job_id}/apply; kein bestehender Pfad/kein Feld geaendert
# (Feld-Diff: 145 hinzugefuegte, 0 entfernte Zeilen).
# Merge Vier-Augen + B7 + B6: B6-Routen zusaetzlich zum Merge-Pin von B7.
# Merge Vier-Augen + B8: wie B6-Merge-Pin.
# CSV-Excel-Kodierung (H-282): nur Beschreibungstext des Nachhaltigkeits-CSV-Imports;
# kein Pfad/kein Feld geaendert (Feld-Diff: 1 geaenderte Zeile).
# K-28 (H-282): POST /products/evidence/import samt Schemas ProductEvidenceImport*;
# kein bestehender Pfad/kein Feld geaendert (Feld-Diff: 130 hinzugefuegte, 0 entfernte Zeilen).
# K-24 (H-282): optionales Feld net_wealth_rappen in TargetAllocationGenerateResponse;
# kein bestehender Pfad/kein Feld geaendert (Feld-Diff: 11 hinzugefuegte, 0 entfernte Zeilen).
# K-10 (Kaeuferpruefung H-282): TenantSelfServiceUpdate.max_users (optional,
# >= 1) und TenantSelfResponse.licensed_max_users (optional) neu; Beschreibung
# von TenantSelfServiceUpdate und PUT /tenants/me angepasst. Kein Pfad neu,
# kein Feld entfernt (Feld-Diff: 25 hinzugefuegte, 2 ersetzte Zeilen).
# Codex H-287 (C-H283-13-02): TenantSelfResponse.user_limit_block (optional,
# typisierter Sperrgrund LICENSE_USER_LIMIT_UNCONFIGURED) neu. Kein Pfad neu,
# kein Feld entfernt (Feld-Diff: 11 hinzugefuegte, 0 entfernte Zeilen).
# K-26: POST /clients/{client_id}/client-login nimmt statt eines freien Objekts
# das Schema ClientLoginCreate (username, password, full_name, email) entgegen;
# kein Pfad und kein Antwortfeld geaendert (Feld-Diff: 41 hinzugefuegte, 2 entfernte Zeilen).
# K-05 (H-282): GET /admin/system/recovery-key/status und
# POST /admin/system/recovery-key/export samt Schema RecoveryKeyExportRequest;
# kein bestehender Pfad/kein Feld geaendert (Feld-Diff: 91 hinzugefuegte, 0 entfernte Zeilen).
# K-06 (H-282): POST /admin/system/db/restore, GET /admin/system/db/restore/status,
# POST /admin/system/db/restore/cancel samt Schema RestoreRequest; kein bestehender
# Pfad/kein Feld geaendert (Feld-Diff: 140 hinzugefuegte, 0 entfernte Zeilen).
# K-27: POST /clients/{client_id}/client-login/activation neu; Beschreibung von
# POST /clients/{client_id}/client-login ohne Passwortfeld (Body bleibt freies
# Objekt, kein Schemafeld geaendert). Feld-Diff: 47 hinzugefuegte, 1 entfernte Zeile.
# K-46: GET /products neuer optionaler Query-Parameter include_inactive (Default
# false, nur Administration); kein bestehender Pfad/kein Feld geaendert
# (Feld-Diff: 12 hinzugefuegte, 0 entfernte Zeilen).
# A-8 (H-283): AllocationSimulationResponse um ``projection_basis`` (optional) und
# ``goal_outflow_series_rappen`` (Default []) ergaenzt; kein Pfad, kein bestehendes
# Feld geaendert (Feld-Diff: 18 hinzugefuegte, 0 entfernte Zeilen).
# H285-09/12: POST /products/import und /products/import/csv erhalten die
# Abfrageparameter dry_run und all_or_nothing; ProductImportResponse die Felder
# dry_run, all_or_nothing, written. Kein bestehender Pfad/kein Feld geaendert
# (Feld-Diff: 67 hinzugefuegte, 0 entfernte Zeilen).
# K-25a: MonteCarloResponse um target_volatility_1y_bps, current_volatility_1y_bps,
# risk_free_bps, risk_free_source, risk_free_missing_reason ergaenzt (alle optional);
# kein bestehender Pfad/kein Feld geaendert (Feld-Diff: 55 hinzugefuegte, 0 entfernte Zeilen).
# K-25c: Tenant-Schemas um vat_liable/vat_rate_bps (MWST-Status der Firma) und
# CostDisclosureResponse.vat samt CostVat/CostVatAmounts; kein bestehender
# Pfad/kein Feld geaendert (Feld-Diff: 161 hinzugefuegte, 0 entfernte Zeilen).
# Integration tester/2026-12-20: Gesamtstand aller PR-Koepfe (H-289); nur
# Vereinigung der Einzel-Aenderungen oben, api/openapi.json neu exportiert.
# Codex H-297 C297-01: ProductEligibilityApprovalRequest erhaelt
# seen_product_data_version, ProductEligibilityDraftItem product_data_version
# (beide optional). Kein bestehender Pfad/kein Feld geaendert (Feld-Diff: 23
# hinzugefuegte, 0 entfernte Zeilen in api/openapi.json).
# H-292 BT-04: optionaler Query-Parameter benchmark_sub_assets an
# GET /mandates/{mandate_id}/reports/backtest.pdf (wie /backtest/strategy);
# kein bestehender Pfad/kein Feld geaendert (Feld-Diff: 16 hinzugefuegte,
# 0 entfernte Zeilen).
# H-299 P3: POST /clients/{client_id}/cashflows-derived/adjust (neue Schemas
# DerivedCashflowAdjustRequest/-Response) und Query include_adjusted an
# GET /clients/{client_id}/cashflows-derived; kein bestehendes Feld entfernt.
# H-299 (Owner-Frage Q7): neue Route GET /clients/life-expectancy-preview samt
# Schema LifeExpectancyPreviewResponse; CashflowProjectionResponse + drei
# optionale Felder life_expectancy_year/_reason_code/_note (Default None); kein
# bestehendes Feld geaendert (Feld-Diff api/openapi.json: 180 hinzugefuegte,
# 0 entfernte Zeilen, export_openapi.py; TS-Typen per gen-api-types).
# H300-03: + CashflowProjectionResponse.life_expectancy_basis (optional);
# Feld-Diff gegen 53792250 gesamt: 191 hinzugefuegte, 0 entfernte Zeilen.
# H300-01: CashflowProjectionResponse + valuation_date/first_year_months
# (optional, Default None/12); kein bestehendes Feld geaendert (Feld-Diff
# api/openapi.json: 16 hinzugefuegte, 0 entfernte Zeilen, export_openapi.py).
# Integration tester/2026-12-22b (H-303): Vereinigung der Einzel-Aenderungen oben
# (#1072, #1099..#1105, Backtest-Stapel, #1135, #1138, #1139); api/openapi.json neu exportiert.
# H301-02 (Codex H-301): MonteCarloGoalSummaryResponse-Kennzahlen optional (None = nicht
# bewertet), GoalAnalysisResponse.projected_value_rappen/achievement_score optional, neu
# evaluation_status/not_evaluated_reason in beiden; kein Pfad geaendert (Feld-Diff
# api/openapi.json, export_openapi.py; TS-Typen per gen-api-types).
# Integration 3b nach #1144/#1142 nachgemessen.
# H300-03 (Probelauf 3b, 23.12.): /clients/life-expectancy-preview + optionale
# Query-Parameter client_id, mandate_id (eine Horizontquelle mit der Cashflow-
# Projektion); Feld-Diff 35 hinzugefuegt, 1 geaendert (nur description der Route).
# Integration 3b nach #1135 @2e922a41 nachgemessen (api/openapi.json und openapi.ts unveraendert).
# H-306 AUD-DC-15: LiveRebalancingResponse + external_positions_count/
# external_total_value_rappen/external_unvalued_count (Default 0),
# LiveRebalancingPositionResponse + isin/holding_origin (optional) und
# product_id optional (Fremdtitel ohne Produkt); kein Pfad geaendert (Feld-Diff
# api/openapi.json: 46 hinzugefuegte, 3 entfernte Zeilen = product_id-Typ und
# required-Liste; export_openapi.py; TS-Typen per gen-api-types).
# H-306 AUD-DC-05: CostDisclosureResponse.transaction_cost_basis (optional, neues
# Modell TransactionCostBasisResponse); kein Feld entfernt, kein Pfad geaendert
# (Feld-Diff api/openapi.json: 77 hinzugefuegte, 0 entfernte Zeilen).
# Integration 3c (#1149 auf 3b + #1147/#1150/#1148) nachgemessen.
# R-00d (H-307 Q4): GoalAnalysisResponse.goal_shortfall + GoalShortfallResponse
# (Fehlbetrags-Snapshot je Ziel, optional); kein Pfad geaendert (api/openapi.json
# per export_openapi.py nachgezogen, --check aktuell; TS-Typen per gen-api-types).
# Integration 3c (+ #1153, #1154 R-00d) nachgemessen.
# Codex-Auflage #1135 (Paar = letzter Ueberlebender): LifeExpectancyPreviewResponse
# + label (optional, Default None); Feld-Diff api/openapi.json 11 hinzugefuegt,
# 0 entfernt (export_openapi.py; TS-Typen gen-api-types --check aktuell).
# H-310c (#1159): GoalShortfallResponse + label/source/success_probability_ppm/
# reference_kind/reference_rappen (alle optional); kein Feld entfernt, kein Pfad
# geaendert (Feld-Diff api/openapi.json: 55 hinzugefuegte, 0 entfernte Zeilen;
# export_openapi.py; TS-Typen per gen-api-types). Vorher c0241b3a...4f36d1.
# Integration 3d (#1157 + #1159): nachgemessen (Felder beider Seiten, keine entfernt).
# H-310b (Pruefer B Depotcheck): Felder transaction_cost_basis (grund, basisart,
# depotwert_rappen, inputs_hash, recommendation_run_id), Handelslisten-Vorschau
# ``saldo``, Live-Rebalancing ``fixed_reserve_rappen``; kein Pfad geaendert
# (api/openapi.json per export_openapi.py nachgezogen, TS-Typen per gen-api-types).
# Integration 3d (+ #1160): nachgemessen (Felder beider Seiten, keine entfernt).
# H-316 (VV-Gebuehr je Vergleichsseite): neue Pfade provider-fees/benchmark-fee
# (GET/PUT), Backtest-Query benchmark_fee_vat_status/_rate_bps/product_costs_bps
# (0-500 bp), MonteCarloResponse.comparison_label (optional); Feld-Diff
# api/openapi.json: 685 hinzugefuegte, 0 entfernte Zeilen (export_openapi.py;
# TS-Typen per gen-api-types). Vorher 640a7176...df53b9.
# H-318b (#1167): CostDisplayAmounts + optionales display_amounts im Kostenausweis;
# kein Feld entfernt, kein Pfad geaendert (Feld-Diff api/openapi.json: 60 hinzugefuegte,
# 0 entfernte Zeilen; export_openapi.py; TS-Typen per gen-api-types). Vorher 640a7176...df53b9.
# Runde 3 (A318b2 P2-7): CostDisplayAmounts.hinweis (optional, +12 Zeilen, 0 entfernt).
# Integration 4a (#1165/#1166 aus 3e + #1167): nachgemessen (Felder beider Seiten, keine entfernt;
# api/openapi.json = export_openapi.py).
# W4-4 (H-314): TenantUpdate/TenantSelfServiceUpdate.longevity_planning_quantile_bps
# (optional, enum 5000/8000/9000) und TenantResponse.longevity_planning_quantile_bps
# (Default 5000); kein Pfad, kein Feld entfernt (Feld-Diff api/openapi.json: 42
# hinzugefuegte, 0 entfernte Zeilen; export_openapi.py; TS-Typen per gen-api-types).
# Vorher 155547f0...fe8fa6.
# Integration 4a (+ #1173): nachgemessen (Felder aller Seiten, keine entfernt; api/openapi.json = export_openapi.py).
# H-314 W4-1 (Titelstress): Produktfelder equity_beta_x100 (0-500), beta_source,
# beta_as_of in Create/Update/Response (alle optional); kein Pfad geaendert,
# kein Feld entfernt (Feld-Diff api/openapi.json: 109 hinzugefuegte, 0 entfernte
# Zeilen; export_openapi.py; TS-Typen per gen-api-types). Vorher 155547f0...4fe8fa6.
# Integration 4b (+ #1174): nachgemessen (Felder beider Seiten, keine entfernt;
# api/openapi.json = export_openapi.py). Vorher 47d322e5...0ac8 (4a) bzw. 583672fa...de2c (#1174).
# H-314 W4-2/W4-3: Backtest relative_metrics/annual_table/windows, Kostenausweis
# cost_impact_over_time/cost_impact_note/fee_schedule (alle optional); kein Pfad
# geaendert; Feld-Diff api/openapi.json: 346 hinzugefuegte, 0 entfernte Zeilen
# (export_openapi.py; TS-Typen per gen-api-types). Vorher 155547f0...4fe8fa6.
# H-324 (Pruefer #1175): GET .../backtest/strategy typisiert (StrategyBacktestResponse,
# extra erlaubt: windows/annual_table/relative_metrics/comparison/fee_schedule, alle
# optional, Antwort unveraendert); neuer Pfad POST /admin/fee-schedule/preview;
# FeeAgreementInput.schedule (optional); FeeScheduleSummary.effective_bps number ->
# integer (P2-1) und whole_drop_limits_rappen (P2-7). Feld-Diff api/openapi.json:
# 864 hinzugefuegte, 2 entfernte Zeilen (number->integer; leeres Antwortschema der
# Backtest-Route ersetzt). Vorher bbb7474b...34c2ee.
# H-329 N1 (Pruefer #1175 Runde 2): FeeScheduleInput.currency (Standard CHF, 3 Zeichen),
# FeeScheduleSummary.currency und CostDisclosureResponse.pending_reason_code (optional);
# kein Pfad geaendert. Feld-Diff api/openapi.json: 24 hinzugefuegte, 0 entfernte Zeilen
# (export_openapi.py; TS-Typen per gen-api-types). Vorher 23ca7730...45693b92.
# H-336 e: BacktestAnnualRowOut.benchmark_net_bps mit Beschreibung (Bedeutung bei
# Benchmark vor Gebuehren); kein Feld/Pfad geaendert. Feld-Diff api/openapi.json:
# 1 hinzugefuegte Zeile. Vorher 92a7265f...6fdbd4e.
# H-340: nur Zusaetze -- BacktestWindowOut.gap_years (C-H340-04) und
# FeeScheduleSummary.whole_drops + Schema FeeScheduleWholeDrop (C-H340-02).
# Feld-Diff api/openapi.json: 54 hinzugefuegte Zeilen, keine entfernt. Vorher 22fdbfcc...223a40.
# H-340 (Koordinator, Lueckentexte): BacktestWindowOut.span_text und
# BacktestAnnualTableOut.intro_text; 22 hinzugefuegte Zeilen, keine entfernt. Vorher 7b8d2116...782e4d.
# Integration 4c (+ #1175): nachgemessen (Felder beider Seiten; api/openapi.json =
# export_openapi.py; gegenueber HEAD nur das leere Antwortschema der Backtest-Route ersetzt,
# gegenueber #1175 0 entfernte Zeilen). Vorher 740db07d...16d0 (4b) bzw. 60c2e9ad...b109 (#1175).
# fee6d: nur Zusaetze -- CostDisclosureResponse.fee_origin und .scope_included
# (belegte Gebuehrenherkunft des Laufs, Umfangsatz). Feld-Diff api/openapi.json:
# 22 hinzugefuegte Zeilen, keine entfernt. Vorher 68a8ed40...f479.
# D1-6 (H-328 P0-2a): neue Pfade /nav-history/v1/... (Vorlage, Probelauf,
# Einreichen JSON/CSV, Auftraege, Reihen, Export); Beschreibung von
# POST /products (ISIN je Tenant, P1-6) geaendert; kein Feld entfernt, kein
# bestehender Pfad geaendert (api/openapi.json per export_openapi.py, TS-Typen
# per gen-api-types). Vorher 155547f0...8fa6.
# H-352 P2-3: Feld distributions_complete im JSON-Schema von Probelauf und
# Einreichen (api/openapi.json: 14 hinzugefuegte Zeilen, 0 entfernte; TS-Typen
# per gen-api-types). Vorher c813dec1...153a.
# A1184b P2-B: neuer Pfad GET /nav-history/v1/terms (Bezeichnungen der
# Auswahlfelder aus customer_terms; api/openapi.json: 28 hinzugefuegte Zeilen,
# 0 entfernte; TS-Typen per gen-api-types). Vorher c2127b05...eaeb9.
# D1-8 (H-328 P1-1): DriftResult.unavailable_reason (optional, Text aus
# customer_terms); kein Pfad, kein Feld entfernt (Feld-Diff api/openapi.json:
# 11 hinzugefuegte, 0 entfernte Zeilen; export_openapi.py; TS-Typen per
# gen-api-types). Vorher 68a8ed40...f479.
# Integration 4d (+ #1190/#1176/#1184/#1186): nachgemessen (Felder aller Seiten, keine entfernt;
# api/openapi.json = export_openapi.py ohne Drift, openapi.ts per check:api-types aktuell).
# Vorher 6b56c63a...ad5c8 (int4c + #1176) bzw. 2046a669...b504 (#1184); nach #1184
# 1f9c8ff9...1ab1, dazu #1186 (e287b851...c62a).
# H-375 (mcq): MonteCarloResponse + seed_scheme, draw_scheme, mc_model_version,
# calculation_digest, display_precision (alle optional, Default None); kein Pfad,
# kein bestehendes Feld geaendert (Feld-Diff api/openapi.json: 55 hinzugefuegte,
# 0 entfernte Zeilen, export_openapi.py; openapi.ts per gen:api-types). Vorher 6e787103...8ff2.
# mcq2 (A1212 A1, G5-Befund: pydantic verwarf die Nachbewertungsfelder lautlos):
# GoalAnalysisResponse + success_probability_n_paths, success_precision_note,
# status_reevaluation_note, shortfall_p25_display_rappen; GoalShortfallResponse +
# shortfall_p25_display_rappen; MonteCarloGoalSummaryResponse + success_paths,
# sample_paths, shortfall_p25_display_step_rappen; MonteCarloResponse +
# target_plan_solvency (alle optional, Default None); kein Pfad, kein Feld geaendert
# (Feld-Diff api/openapi.json: 99 hinzugefuegte, 0 entfernte Zeilen, export_openapi.py;
# openapi.ts per gen-api-types). Vorher d81532cc...0aa.
# mcq3 (B9, G5-Befund: pydantic verwarf den Grund, App-IST zeigte beim Renditeziel
# einen CHF-Betrag): GoalAnalysisResponse + shortfall_not_evaluated_reason (optional,
# Default None); kein Pfad, kein Feld geaendert (Feld-Diff api/openapi.json: 11
# hinzugefuegte, 0 entfernte Zeilen, export_openapi.py; openapi.ts per gen-api-types).
# Vorher 84b12c9f...441e.
# mcq4 (N4/N5, A1212c): GoalAnalysisResponse + path_success_probability (optional,
# Default None; exakte Simulationsquote, Quelle der Prozentanzeige); kein Pfad, kein
# Feld geaendert (Feld-Diff api/openapi.json: 11 hinzugefuegte, 0 entfernte Zeilen,
# export_openapi.py; openapi.ts per gen-api-types). Vorher 13f9afdc...df1e.
# mcq5 (H-399 D2): MonteCarloResponse + fuenf exakte Quoten p = k/n (optional, Default None,
# 0..1: target/current_depletion_probability, target/current_loss_probability_1y,
# target_downside_probability); kein Pfad, kein Feld geaendert (Feld-Diff api/openapi.json:
# 65 hinzugefuegte, 0 entfernte Zeilen). Vorher 219564c8...caf99.
GOLDEN_OPENAPI_SHA256 = "3b2910da13832570a555dcbaa81846d4eff21b86c8995b9726aef452c286bbd5"

_PROBE = """
import hashlib, json
{imports}
from database import Base
tables = Base.metadata.tables
out = {{"users": "users" in tables, "count": len(tables)}}
if {with_app}:
    out["sorted_tables"] = hashlib.sha256(
        "\\n".join(t.name for t in Base.metadata.sorted_tables).encode("utf-8")
    ).hexdigest()
    out["openapi"] = hashlib.sha256(
        json.dumps(main.app.openapi(), sort_keys=True, separators=(",", ":"),
                   ensure_ascii=False).encode("utf-8")
    ).hexdigest()
print("PROBE=" + json.dumps(out))
"""


def _isolated_env(db_path: Path) -> dict[str, str]:
    env = dict(os.environ)
    env["DB_PATH"] = str(db_path)
    for key in ("DATABASE_URL", "DB_KEY", "DB_USE_SQLCIPHER"):
        env.pop(key, None)
    return env


def _probe(tmp_path: Path, imports: str, with_app: bool) -> dict:
    result = subprocess.run(
        [sys.executable, "-c", _PROBE.format(imports=imports, with_app=with_app)],
        cwd=BACKEND_DIR,
        env=_isolated_env(tmp_path / "probe.db"),
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert result.returncode == 0, result.stderr[-4000:]
    line = [ln for ln in result.stdout.splitlines() if ln.startswith("PROBE=")][-1]
    return json.loads(line[len("PROBE="):])


def test_import_main_registers_users_and_keeps_pre_k2_schema(tmp_path):
    out = _probe(tmp_path, "import main", with_app=True)
    assert out["users"], "Tabelle users nach import main nicht registriert"
    assert out["sorted_tables"] == GOLDEN_SORTED_TABLES_SHA256, (
        "Base.metadata.sorted_tables weicht vom Stand vor K-2 ab"
    )
    assert out["openapi"] == GOLDEN_OPENAPI_SHA256, "app.openapi() weicht vom Stand vor K-2 ab"


def test_negative_control_database_alone_does_not_register_users(tmp_path):
    out = _probe(tmp_path, "", with_app=False)
    assert out["users"] is False, "users waere auch ohne main registriert -- Test waere trivial"
