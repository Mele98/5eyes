/**
 * TypeScript-Typen für das Advisory-Report Schema v2.
 *
 * Spiegelt 1:1 die Datenstruktur aus
 * `ares-backend/services/advisory_report.py::compute_advisory_report`
 * (Sprint U-P21). Schema-Version wird über `schema_version` verifiziert.
 *
 * Bei Schema-Änderungen im Backend: hier nachziehen + Schema-Version
 * hochsetzen. Tests verhindern stilles Drift via Top-Level-Key-Vergleich.
 */

import type { RiskCapacityPlausibilityCompact } from './riskCapacityPlausibility';
import type { ApiRequest, ApiResponse } from './schema';

// ---------------------------------------------------------------------------
// Gemeinsame Bausteine
// ---------------------------------------------------------------------------

/** Allokations-Bucket-Identifier (5 institutionelle Anlageklassen). */
export type BucketKey =
  | 'liquidity'
  | 'bonds'
  | 'equities'
  | 'real_estate'
  | 'alternatives';

/** Verdict-Status für Erkenntnisse-Ampel. */
export type AmpelStatus = 'gruen' | 'gelb' | 'rot' | 'nicht_beurteilbar';

/** Hardness-Kategorisierung gemäss Stochastic-Optimizer-Spec. */
export type GoalHardness = 'Hart' | 'Primaer' | 'Opportunistisch' | '';

/** Status der Zielerreichung. */
export type GoalStatus =
  | 'erreichbar'
  | 'knapp'
  | 'nicht_erreichbar'
  /**
   * Zu wenig unabhängige Evidenz für eine Zertifizierung
   * (OPTIMIZER-POST-SELECTION-CERTIFICATION-001). Das Backend liefert diesen
   * Wert seit 2026-10-10; im Typ fehlte er — Drift, hier mitkorrigiert.
   */
  | 'unreliable'
  /**
   * GOAL-OUTSIDE-HORIZON-001: der Zahlungsplan des Ziels liegt komplett
   * hinter dem Simulationshorizont, es wurde also nicht bewertet. Vorher
   * meldete der Optimizer für genau diesen Zustand `erreichbar` mit 100 %.
   * Weder grün noch rot darstellen — es ist keine Bewertung.
   */
  | 'ausserhalb_horizont'
  /** P5c / N-930-01: kein M-3-Status fuer dieses Ziel (fail-closed). */
  | 'nicht_bewertbar'
  | 'data_pending'
  | '';

export type RiskProfileName =
  | 'Kapitalschutz'
  | 'Defensiv'
  | 'Ausgewogen'
  | 'Wachstumsorientiert'
  | 'Dynamisch'
  | 'Aktien';

export interface RiskOverride {
  override_score_x10: number;
  override_profile: RiskProfileName;
  override_reason: string;
  override_client_confirmed?: boolean;
  override_warning_delivered?: boolean;
  override_warning_document_id?: string | null;
  /** RISK-OVERRIDE-WRITE-BOUNDARY-001: optionale Optimistic-Concurrency-Werte (409 bei Abweichung). */
  expected_assessment_version?: number;
  expected_override_decision_id?: string | null;
}

/**
 * RISK-CAPACITY-RECHECK-UI-001: zuletzt gebundene Bewertung der
 * Plausibilitaetspruefung (GET /mandates/{id}/risk-capacity-plausibility,
 * Feld `bound_evaluation`, betragsfrei). `needs_recheck` = sie entspricht
 * nicht mehr der aktuellen Datenlage ("neu zu prüfen").
 */
export interface RiskCapacityBoundEvaluation {
  evaluation_id: string;
  binding_context?: string | null;
  evaluated_at?: string | null;
  needs_recheck: boolean;
  recheck_code: string | null;
  recheck_label: string | null;
  recheck_text: string | null;
  stale_reasons: string[];
}

export interface RiskAssessmentAnswer {
  id: string;
  question_number: number;
  question_section: string;
  answer_label: string;
  answer_points: number;
  created_at: string;
}

export interface RiskAssessment {
  id: string;
  mandate_id: string;
  version: number;
  is_current: number;
  valid_from: string;
  q_income_points: number;
  q_obligations_points: number;
  q_savings_points: number;
  q_wealth_points: number;
  risk_capacity_total: number;
  risk_capacity_profile: string;
  investment_horizon_years: number;
  investment_horizon_label: string;
  risk_capacity_score_x10: number;
  q_investment_goal_points: number;
  q_risk_preference_points: number;
  q_risk_behavior_points: number;
  risk_willingness_total: number;
  risk_willingness_profile: string;
  risk_willingness_score_x10: number;
  final_score_x10: number;
  final_profile: string;
  is_overridden: number;
  override_score_x10?: number | null;
  override_profile?: string | null;
  override_at?: string | null;
  override_reason?: string | null;
  override_client_confirmed?: number | null;
  override_warning_delivered?: number | null;
  /** Pointer auf die wirksame append-only RiskOverrideDecisionV1. */
  override_decision_id?: string | null;
  override_decision_hash?: string | null;
  /** RISK-PROFILE-SIGNOFF-001: Signatur-Projektion + Pointer auf den aktuellen RiskProfileSignoffV1. */
  client_signed_at?: string | null;
  client_signed_method?: string | null;
  signoff_id?: string | null;
  signoff_hash?: string | null;
  signoff_status?: string | null;
  /** signed | signature_required | legacy_unbound | remediation_required | unsigned */
  signoff_state?: string | null;
  assessed_at: string;
  assessed_by: string;
  created_at: string;
  answers: RiskAssessmentAnswer[];
  knowledge_services_json?: string | null;
  knowledge_instruments_json?: string | null;
  income_sources_json?: string | null;
}

// ---------------------------------------------------------------------------
// Sektion 1 — Cover
// ---------------------------------------------------------------------------

export interface CoverData {
  title: string;
  subtitle: string;
  client_name: string;
  mandate_number: string;
  /** ISO-Datum YYYY-MM-DD */
  report_date: string;
  advisor_name: string;
}

// ---------------------------------------------------------------------------
// Sektion 2 — Disclaimer
// ---------------------------------------------------------------------------

export interface DisclaimerData {
  hinweise: string[];
}

// ---------------------------------------------------------------------------
// Sektion 3 — Inhaltsverzeichnis
// ---------------------------------------------------------------------------

export interface Kapitel {
  nr: number;
  title: string;
}

export interface InhaltsverzeichnisData {
  kapitel: Kapitel[];
}

// ---------------------------------------------------------------------------
// Sektion 4 — Ausgangslage
// ---------------------------------------------------------------------------

export interface ClientInfo {
  alter: number;
  anlagehorizont_jahre: number;
  risikoprofil: string;
  anlageziel: string;
  liquiditaetsbedarf_rappen: number;
  /** G7 N4: Waehrung der Rohsumme (Ausgaben-Cashflows ohne FX); null = gemischt/unbekannt. */
  liquiditaetsbedarf_currency?: string | null;
  steuerdomizil: string;
  referenzwaehrung: string;
}

export interface CashflowEntry {
  label: string;
  type: string;
  amount_rappen: number;
  frequency: string;
}

export interface ZielEntry {
  label: string;
  goal_type: string;
  target_amount_rappen: number;
  target_date: string;
  hardness: GoalHardness;
}

export interface WealthSummary {
  gesamtvermoegen_rappen: number;
  beratungsvermoegen_rappen: number;
  immobilien_rappen: number;
  vorsorge_rappen: number;
  kredite_rappen: number;
  cashflows: CashflowEntry[];
  ziele: ZielEntry[];
}

export interface KeyMetrics {
  risky_fraction_bps: number | null;
  zielerreichung_bps: number | null;
  /** mcq4 (N5): exakter Wert 0..1 -- Quelle DER Anzeige (formatProbability). */
  zielerreichung_probability?: number | null;
  /** H-318c P1-4: Plan-Solvenz (alle Ziele gemeinsam), derselbe Wert wie Sektion 11. */
  plan_solvency_bps?: number | null;
  /** mcq4 (N5): exakter Wert 0..1 der Plan-Solvenz (Quelle der Anzeige). */
  plan_solvency_probability?: number | null;
  exp_vol_bps: number | null;
  exp_return_bps: number | null;
  max_drawdown_bps: number | null;
  var_95_bps: number | null;
}

export interface AusgangslageData {
  client_info: ClientInfo;
  wealth_summary: WealthSummary;
  key_metrics: KeyMetrics;
}

// ---------------------------------------------------------------------------
// Sektion 5 — Positionen
// ---------------------------------------------------------------------------

export interface PositionEntry {
  isin: string;
  product_name: string;
  product_type: string;
  sub_asset_class: string;
  currency: string;
  market_value_rappen: number;
  ter_bps: number | null;
  provider: string;
  share_bps: number;
}

export interface PositionGroup {
  key: BucketKey;
  label: string;
  positions: PositionEntry[];
  total_rappen: number;
  share_bps: number;
}

export interface PositionenData {
  groups: PositionGroup[];
  total_rappen: number;
  has_recommendation_run: boolean;
  hinweis: string;
}

// ---------------------------------------------------------------------------
// Sektion 6 — Was wir prüfen
// ---------------------------------------------------------------------------

export interface PruefBlock {
  key: string;
  title: string;
  beschreibung: string;
}

export interface PruefpunkteData {
  bloecke: PruefBlock[];
}

// ---------------------------------------------------------------------------
// Sektion 7 — Erkenntnisse (Ampel)
// ---------------------------------------------------------------------------

export interface ErkenntnisCheck {
  pruefpunkt: string;
  bewertung: AmpelStatus;
  beurteilung: string;
  handlungsempfehlung: string;
}

export interface ErkenntnisseData {
  checks: ErkenntnisCheck[];
}

// ---------------------------------------------------------------------------
// Sektion 8 — Asset Allocation
// ---------------------------------------------------------------------------

export interface AssetAllocationItem {
  key: BucketKey;
  label: string;
  /** null nur bei soll_ausgeblendet + ist_basiert_auf_soll (IST = alte Empfehlung). */
  ist_bps: number | null;
  /** STALE-ALLOCATION-HIDE-TARGETS-001: null wenn soll_ausgeblendet. */
  soll_bps: number | null;
  drift_bps: number | null;
  band_min_bps: number | null;
  band_max_bps: number | null;
  in_band: boolean | null;
}

export interface AssetAllocationData {
  items: AssetAllocationItem[];
  ist_bps: Record<string, number> | null;
  soll_bps: Record<string, number> | null;
  drift_bps: Record<string, number> | null;
  ist_basiert_auf_soll: boolean;
  anmerkungen: string;
  /** Soll-Allokation veraltet (Risikoprofil oder geaenderte Inputs). */
  target_allocation_stale?: boolean;
  /**
   * STALE-ALLOCATION-HIDE-TARGETS-001: alte Zielzahlen sind im Payload
   * genullt -- nur staleness_hinweis anzeigen, kein IST/SOLL-Chart.
   */
  soll_ausgeblendet?: boolean;
  staleness_hinweis?: string | null;
  /** H-318c P1-5: gewaehlte Zielfunktion, bei Rueckfall mit Begruendung. */
  strategy_objective_text?: string | null;
}

// ---------------------------------------------------------------------------
// Sektion 9 — Risikowährungen
// ---------------------------------------------------------------------------

export interface CurrencyItem {
  label: string;
  /** null nur bei soll_ausgeblendet + ist_basiert_auf_soll (IST = alte Empfehlung). */
  ist_bps: number | null;
  /** STALE-ALLOCATION-HIDE-TARGETS-001: null wenn soll_ausgeblendet. */
  soll_bps: number | null;
  drift_bps: number | null;
}

export interface RisikowaehrungenData {
  items: CurrencyItem[];
  ist_bps: Record<string, number> | null;
  soll_bps: Record<string, number> | null;
  drift_bps: Record<string, number> | null;
  ist_basiert_auf_soll: boolean;
  erklaerung: string;
  /** Soll-Allokation veraltet (Risikoprofil oder geaenderte Inputs). */
  target_allocation_stale?: boolean;
  /**
   * STALE-ALLOCATION-HIDE-TARGETS-001: SOLL-Exposures der alten Empfehlung
   * sind genullt -- nur staleness_hinweis anzeigen, kein IST/SOLL-Chart.
   */
  soll_ausgeblendet?: boolean;
  staleness_hinweis?: string | null;
}

// ---------------------------------------------------------------------------
// Sektion 10 — Branchen
// ---------------------------------------------------------------------------

export interface SectorItem {
  label: string;
  /** null nur bei soll_ausgeblendet + ist_basiert_auf_soll (IST = alte Empfehlung). */
  ist_bps: number | null;
  /** STALE-ALLOCATION-HIDE-TARGETS-001: null wenn soll_ausgeblendet. */
  soll_bps: number | null;
  drift_bps: number | null;
}

export interface BranchenData {
  items: SectorItem[];
  ist_bps: Record<string, number> | null;
  soll_bps: Record<string, number> | null;
  drift_bps: Record<string, number> | null;
  /** null bei soll_ausgeblendet + ist_basiert_auf_soll (Aktienquote = alte Empfehlung). */
  anteil_aktien_bps: number | null;
  hinweis: string | null;
  ist_basiert_auf_soll: boolean;
  analyse: string;
  /** Soll-Allokation veraltet (Risikoprofil oder geaenderte Inputs). */
  target_allocation_stale?: boolean;
  /**
   * STALE-ALLOCATION-HIDE-TARGETS-001: SOLL-Exposures der alten Empfehlung
   * sind genullt -- nur staleness_hinweis anzeigen, kein IST/SOLL-Chart.
   */
  soll_ausgeblendet?: boolean;
  staleness_hinweis?: string | null;
}

// ---------------------------------------------------------------------------
// Sektion 11 — Goal-Based Investing
// ---------------------------------------------------------------------------

/**
 * GOAL-ACHIEVABILITY-ATTRIBUTION-001: was `probability_bps` einer Zielzeile
 * bedeutet.
 * - `priority_funded`: Zielerreichung nach Priorität — auf jedem Pfad werden
 *   die Ziele in Rangfolge finanziert (Rang 1 zuerst); das Ziel gilt als
 *   erreicht, wenn es nach allen höher priorisierten Zielen voll finanziert ist.
 * - `legacy_aggregate_unknown`: Altbewertung ohne Prioritätszuordnung —
 *   gemeinsamer Planwert, darf keine Ampel tragen.
 * - `data_pending`: noch keine stochastische Bewertung.
 */
export type GoalEvaluationScope =
  | 'priority_funded'
  | 'legacy_aggregate_unknown'
  | 'data_pending'
  | '';

/**
 * GOAL-ACHIEVABILITY-ATTRIBUTION-001: Plan-Solvenz — alle Ziele gemeinsam auf
 * dem simulierten Pfad. Genau EIN Wert pro Bericht, nie als Zielzeile.
 */
export interface PlanSolvency {
  label: string;
  evaluation_scope: 'joint_plan';
  /** Anteil der Pfade, auf denen alle Ziele gemeinsam finanziert sind (bps). */
  probability_bps: number;
  /** mcq4 (N5): exakter Wert 0..1 -- Quelle DER Anzeige (formatProbability). */
  probability: number;
  status: GoalStatus;
  goal_count: number;
  failure_event_id: string | null;
}

export interface GoalEntry {
  goal_id: string;
  label: string;
  goal_type: string;
  target_amount_rappen: number;
  /** H-318c: Zielrendite eines Renditeziels ohne Betrag (bps), sonst null. */
  target_return_bps?: number | null;
  /** H-311 WM-17: Wertbasis des Zielbetrags (Goal.value_mode); fehlt = Altpayload. */
  target_value_mode?: 'nominal' | 'real' | null;
  /** Offen-P2-1: Zielwert in heutiger Kaufkraft / bei Faelligkeit (Snapshot). */
  target_today_rappen?: number | null;
  target_due_rappen?: number | null;
  /** zielwk2 (CIO 3/7/8): fertiger Zielwert-Text vom Server
   * (services/goal_value_display), z. B. «CHF 180'000 heute · CHF 196'820 fällig». */
  target_value_text?: string;
  /** P3-3: Zahlungsstrom = Zeitmarke [erstes, letztes Zahlungsjahr], sonst null. */
  payment_span_years?: [number, number] | null;
  /** zielwk2 (CIO 7): Spalten und Bahn der Zeitmarke im Faecher (Server). */
  payment_span_mark?: { first: number; last: number; lane: number } | null;
  /** zielwk2 (CIO 7): Spalte des Ziel-Markers im Faecher (Server), null ausserhalb. */
  fan_t_index?: number | null;
  target_date: string;
  hardness: GoalHardness;
  /** Wahrscheinlichkeit in bps (8500 = 85%) */
  probability_bps: number | null;
  /** mcq4 (N5): exakter Wert 0..1 (bps daraus) -- Quelle DER Anzeige; null = keine Zahl. */
  probability?: number | null;
  status: GoalStatus;
  /**
   * P5c / N-930-01: Wort, Ton und Farbe des M-3-Status (Server-Tabelle
   * core/goal_metric_contract.GOAL_STATUS_DISPLAY). Fehlen sie, zeigt die
   * Oberflaeche "nicht bewertbar".
   */
  status_label?: string;
  status_tone?: string;
  status_color?: string;
  status_bg?: string;
  /**
   * GOAL-OUTSIDE-HORIZON-001: true, wenn der Zahlungsplan komplett hinter dem
   * Simulationshorizont liegt. Dann ist das Ziel "nicht bewertet" und
   * `probability_bps` null (H301-02), KEINE Messung und nie 0 % als Ersatz.
   */
  outside_simulation_horizon: boolean;
  /**
   * A-7 Auflage (Codex H-291, #1050): Hinweis zur Bewertungsbasis, z. B.
   * Ausgabenziel mit Bezug Gesamtvermögen, bewertet auf dem Beratungsvermögen.
   * `null`/fehlend = kein Hinweis.
   */
  evaluation_note?: string | null;
  /** GOAL-ACHIEVABILITY-ATTRIBUTION-001: Bedeutung von `probability_bps`. */
  evaluation_scope: GoalEvaluationScope;
  /** Kanonischer Funding-Rang (1 = zuerst finanziert); null = unbekannt. */
  funding_rank: number | null;
  /**
   * Typisierte Ursache, wenn das Ziel nicht auf jedem Pfad erreicht wird
   * (z. B. `liquiditaetsengpass-jahr-3`). Ziele mit derselben ID scheitern am
   * selben Engpass — ein Konflikt, nicht mehrere.
   */
  failure_event_id: string | null;
  /**
   * GOAL-FAILURE-DISTRIBUTION-REPORT-001: volle Verteilung des ersten
   * Ereignisses über die verfehlten Verläufe (Engine v10). `null` =
   * Altbestand / nicht deutbar / Projektion ausgeblendet → nichts anzeigen;
   * `[]` = in keinem Verlauf verfehlt. Ältere Payloads liefern das Feld nicht.
   */
  failure_event_distribution?: FailureEventShare[] | null;
  /** Kompakte, kundenverständliche Gruppen je Ereignisart (Anteil absteigend). */
  failure_cause_summary?: FailureCauseGroup[] | null;
  /**
   * Closure-Review PR #671: `row_consistent` = Verteilung an Ziel-ID,
   * primäres Ereignis/Anteil und Wahrscheinlichkeit gebunden (keine
   * dauerhafte Snapshot-Bindung); `integrity_mismatch` = widersprüchliche
   * Zeile, nichts angezeigt; `unavailable` = keine Verteilung.
   */
  failure_evidence_status?: 'row_consistent' | 'integrity_mismatch' | 'unavailable';
  /**
   * R-00d (H-307 Q4): gespeicherter Fehlbetrag im ungünstigen Szenario (P25)
   * aus dem Snapshot der Soll-Allokation (dieselbe Quelle wie App und PDF).
   * `null`/fehlend = kein Snapshot → «nicht verfügbar», nie 0.
   */
  goal_shortfall?: GoalShortfall | null;
}

export interface GoalShortfall {
  goal_id: string;
  metric_id: string;
  metric_label: string;
  evaluation_status: 'evaluated' | 'not_evaluated';
  not_evaluated_reason: string | null;
  /** Rappen/Cents in `currency`; null = nicht bewertet. */
  shortfall_p25_rappen: number | null;
  currency: string | null;
  as_of: string | null;
  value_basis: string;
  value_basis_label: string;
  target_value_mode: string;
  cost_basis: Record<string, unknown>;
  snapshot_version: string;
  /** H-310c: Quelle der Auswertung, Bindung und Bezugsgroesse. */
  label?: string | null;
  source?: string | null;
  success_probability_ppm?: number | null;
  reference_kind?: string | null;
  reference_rappen?: number | null;
  /** mcq2 (P25): Anzeigewert auf die Genauigkeit der Simulation (0 bleibt 0). */
  shortfall_p25_display_rappen?: number | null;
}

export type FailureEventKind = 'liquiditaetsengpass' | 'zielschwelle' | 'renditeziel';

export interface FailureEventShare {
  event_id: string;
  kind: FailureEventKind;
  /** Simulationsjahr (Spalte t des Vermögenspfads); nur bei Liquiditätsengpass. */
  plan_year: number | null;
  share_bps: number;
}

export interface FailureCauseGroup {
  kind: FailureEventKind;
  label: string;
  share_bps: number;
  first_plan_year: number | null;
  last_plan_year: number | null;
}

export interface MonteCarloPaths {
  data_pending: boolean;
  note?: string;
  /**
   * Zeitliche Pfade p5/p50/p75 in Rappen. Befuellt ab U-11 (PR #111)
   * via services.monte_carlo_paths. Bei data_pending=true bleiben sie []
   * (Sub-App rendert dann Empty-State statt Chart).
   */
  p5?: number[];
  p50?: number[];
  p75?: number[];
  /**
   * REPORT-FAN-CHART-BANDS-001: Faecher-Baender in Rappen. P10–P90 =
   * zentrale 80 %, P25–P75 = zentrale 50 % der Pfade. Aeltere Payloads
   * liefern sie nicht -> Chart faellt ehrlich beschriftet auf p5–p75 zurueck.
   */
  p10?: number[];
  p25?: number[];
  p90?: number[];
  /** ISO-Jahresstrings, Laenge = horizon_years + 1, gleich-laenge wie pX. */
  time_axis?: string[];
  /** Integrationsbefund 2: Achsenmarken als Jahresende (Spalte 0 = Stichtag). */
  axis_year_labels?: string[];
  /** H-321 P2-3: Indizes der beschrifteten Marken (Startjahr, 5/10-Jahres-Schritte, Endjahr). */
  axis_tick_indices?: number[];
  /** U-11 metadata fuer Audit / Reproduktion. */
  n_paths?: number;
  seed?: number | null;
  horizon_years?: number;
  initial_wealth_rappen?: number;
  /**
   * MC-CONTEXT-001: `current` = Projektion der aktuellen, gueltigen
   * Soll-Allokation; `stale`/`blocked` = Allokation veraltet bzw. nicht
   * pruefbar (keine Kurve, `note` nennt "Strategie neu berechnen");
   * `data_pending` = Daten fehlen.
   */
  projection_status?: 'current' | 'stale' | 'blocked' | 'data_pending';
  /** SIM-HORIZON-FROM-RISK-PROFILE-001: bestimmende Groesse des Horizonts. */
  horizon_note?: string;
  /**
   * H-318c P1-3 / H-321 P2-2: «Vermögen im Median aufgebraucht bis Ende JJJJ» (P25/P10); die
   * Grafik zeigt kein negatives Vermögen. Fehlt, wenn kein Quantil aufgebraucht ist.
   */
  depletion_note?: string | null;
  /** mcq2 (A1/A2): Genauigkeit je Quelle und «Neu berechnet (Rechenstand vX)» (Saetze vom Server). */
  precision_note?: string | null;
  goal_precision_note?: string | null;
  version_note?: string | null;
  /**
   * W4-4 (H-314): Planungs- und Vergleichsjahr der Lebensdauer samt
   * Verzehrwahrscheinlichkeit an beiden Jahren (Saetze vom Server, gleich in
   * App und PDF; keine Rechnung im Reporting). Grenzen getrennt.
   * ``advisor_lines`` (H-325 N7) nur fuer die Beratersicht der App, im Reporting nie gezeigt.
   */
  longevity?: { lines?: string[]; limit_lines?: string[]; advisor_lines?: string[] } | null;
  /**
   * A-9 (H-283): Steuerbasis der Pfadsimulation (reporting.tax_disclosure der
   * Modellbasis). Nur gesetzt, wenn Faecher und Zielerreichung nach der
   * modellierten Vermoegenssteuer gerechnet sind.
   */
  tax_disclosure?: string;
  /**
   * R-00c (H-307 Q2): Kostenbasis von Fächer und Zielerreichung (Text vom
   * Server, gleich in App und PDF): nach Mandatsgebühren gemäss
   * Gebührenvereinbarung oder sichtbar «vor Mandatsgebühren» mit Reason-Code.
   */
  cost_disclosure?: string;
  cost_basis_status?: string;
  cost_basis_reason_code?: string | null;
  /**
   * H-316: Vergleich IST gegen SOLL (Text vom Server, core.fee_agreement):
   * «nach Gebühren beider Seiten» nur, wenn beide Seiten ihre Gebühr tragen.
   */
  comparison_label?: string;
  comparison_equivalent?: boolean;
  /**
   * G7 N4: Waehrung der Pfadwerte. Startvermoegen und Netto-Cashflow sind
   * Rohsummen ohne FX; nur bei einheitlicher Datensatzwaehrung gesetzt, sonst null.
   */
  amount_currency?: string | null;
  /** MORT-CHANNEL-001: `disabled` = kein Mortalitaets-Cutoff (wie Solver). */
  mortality_mode?: 'disabled' | 'fixed_override' | 'planning_quantile' | null;
  mortality_cutoff_year_index?: number | null;
}

export interface GoalBasedInvestingData {
  goals: GoalEntry[];
  /** Gewichteter Achievement-Score in bps (10000 = 100%). MC-CONTEXT-001
   * (PR #663): null = nicht verfuegbar (keine Bewertung oder Projection-Gate
   * ausgeblendet) -- nie als 0 % darstellen. */
  goal_achievement_score_bps: number | null;
  /** mcq4 (N5): exakter gewichteter Wert 0..1 -- Quelle DER Anzeige. */
  goal_achievement_score_probability?: number | null;
  /** GOAL-ACHIEVABILITY-ATTRIBUTION-001: Plan-Solvenz, null ohne Bewertung. */
  plan_solvency: PlanSolvency | null;
  monte_carlo_paths: MonteCarloPaths;
  /** MC-CONTEXT-001: Zielerreichung gehoert zu einer veralteten Allokation. */
  target_allocation_stale?: boolean;
  staleness_hinweis?: string | null;
  /** R-00d: Definition, Währung, Stand und Bezugsgrösse des Fehlbetrags. */
  shortfall_note?: string | null;
  /** zielwk2 (CIO 5): Statusschwelle (Zielniveau je Härtegrad) vom Server. */
  status_legend?: string | null;
}

// ---------------------------------------------------------------------------
// Sektion 12 — Risikoprofilierung
// ---------------------------------------------------------------------------

export interface RiskQuestion {
  key: string;
  frage: string;
  points: number | null;
}

export interface RisikoprofilierungData {
  risky_fraction_bps: number | null;
  risk_capacity_score_x10: number | null;
  risk_willingness_score_x10: number | null;
  final_score_x10: number | null;
  final_profile: string;
  is_overridden: boolean;
  override_reason: string | null;
  questions: RiskQuestion[];
}

// ---------------------------------------------------------------------------
// Sektion 13 — Building Blocks / iSAA
// ---------------------------------------------------------------------------

export interface BuildingBlock {
  key: BucketKey;
  label: string;
  /** STALE-ALLOCATION-HIDE-TARGETS-001: null wenn soll_ausgeblendet. */
  target_bps: number | null;
  band_min_bps: number | null;
  band_max_bps: number | null;
}

export interface BuildingBlockConstraint {
  key: string;
  label: string;
  value_bps: number;
  beschreibung: string;
}

export interface BuildingBlocksData {
  blocks: BuildingBlock[];
  constraints: BuildingBlockConstraint[];
  methodologie: string;
  /** ALLOCATION-INPUT-STALENESS-001: Soll-Allokation veraltet (Risikoprofil oder geaenderte Inputs). */
  target_allocation_stale?: boolean;
  /** Hinweistext, gesetzt wenn target_allocation_stale. */
  staleness_hinweis?: string | null;
  /**
   * STALE-ALLOCATION-HIDE-TARGETS-001: Zielgewichte/Bandbreiten/Constraints
   * sind genullt -- nur den Hinweis anzeigen, keine Tabelle.
   */
  soll_ausgeblendet?: boolean;
}

// ---------------------------------------------------------------------------
// Sektion 14 — Statement aus dem Portfoliomanagement
// ---------------------------------------------------------------------------

export interface InvestmentPrinciple {
  key: string;
  title: string;
  body: string;
}

export interface StatementPmData {
  principles: InvestmentPrinciple[];
}

// ---------------------------------------------------------------------------
// Sektion 15 — Weiteres Vorgehen
// ---------------------------------------------------------------------------

export interface WeiteresVorgehenData {
  block_optimierungen: string;
  block_zielstrategie: string;
  offene_fragen: string[];
  naechster_termin: string | null;
  todos: string[];
  dokumente: string[];
}

// ---------------------------------------------------------------------------
// Top-Level Schema
// ---------------------------------------------------------------------------

// ---------------------------------------------------------------------------
// Sektion 16 — Beratungsprotokoll (U-FINMA-2.2)
// ---------------------------------------------------------------------------

export interface BeratungsprotokollEntry {
  id: string;
  entry_type: string;
  title: string;
  description: string | null;
  decision: string | null;
  status: string;
  entry_datetime: string | null;
  duration_minutes: number | null;
  communication_channel: string | null;
  language: string | null;
  location: string | null;
  participants: Array<{ role: string; name: string; note?: string }>;
  topics: string[];
  risk_warnings_given: string[];
  cost_disclosure_given: number;
  conflict_disclosure_ids: string[];
  suitability_check_id: string | null;
  integrity_hash: string | null;
  /** True = Prüfsumme passt, False = Eintrag verändert/beschädigt, null = kein Hash. */
  integrity_verified?: boolean | null;
  retain_until: string | null;
  version: number;
  supersedes_id: string | null;
  superseded_by_id: string | null;
  last_read_at: string | null;
  last_read_by: string | null;
  created_at: string;
  updated_at: string;
}

export interface BeratungsprotokollData {
  total_active: number;
  latest_entry: BeratungsprotokollEntry | null;
  last_review_date: string | null;
  days_since_last_review: number | null;
  suitability_mismatches: string[];
  has_active_mismatches: boolean;
  /** SUITABILITY-DETECTOR-AVAILABILITY-001: Status der HouseMatrix-Cap-Pruefung.
   *  "unavailable" zaehlt nie als geeignet; die Meldung steht zusaetzlich in
   *  suitability_mismatches (Banner). */
  suitability_cap_check?: SuitabilityCapCheckData;
  retention_audit_ok: boolean;
}

export type SuitabilityCapCheckStatus =
  | 'ok'
  | 'violation'
  | 'unavailable'
  | 'not_applicable';

export interface SuitabilityCapCheckData {
  status: SuitabilityCapCheckStatus;
  reason_code: string | null;
  message: string | null;
  score_bucket: number | null;
  cap_bps: number | null;
  profile_name: string | null;
  risky_fraction_bps: number | null;
  counts_as_suitable: boolean;
}

// ---------------------------------------------------------------------------
// Sektion 17 — Historische Stress-Szenarien (U-70)
// ---------------------------------------------------------------------------

export interface StressReplayScenario {
  id: string;
  label: string;
  period: string;
  cumulative_return_bps: number;
  max_drawdown_bps: number;
  recovery_months: number | null;
  annual_breakdown: unknown[];
}

export interface StressReplayData {
  data_pending: boolean;
  note: string;
  weights_bps: Record<string, number>;
  scenarios: StressReplayScenario[];
  /** H-306 AUD-BT-11: Waehrungsbasis der Szenariozahlen (nicht umgerechnet). */
  reference_currency?: string | null;
  currency_converted?: boolean;
  currency_note?: string;
}

// ---------------------------------------------------------------------------
// Sektion 18 - Interessenkonflikt-Offenlegungen (U-68)
// ---------------------------------------------------------------------------

export interface ConflictDisclosureEntry {
  id: string | null;
  conflict_type: string;
  description: string;
  inducement_provider: string | null;
  inducement_amount_rappen: number | null;
  inducement_frequency: string | null;
  disclosed_to_client: boolean;
  disclosed_at: string | null;
  client_acknowledged: boolean;
  client_acknowledged_at: string | null;
  mitigation_action: string | null;
  document_id: string | null;
  /**
   * CONFLICT-STATE-001 (2026-10-12): typisierter Erledigungszustand.
   * `acknowledged_without_disclosure` ist ein Datenwiderspruch, kein
   * Zustand -- der Kunde kann nicht bestaetigt haben, was ihm nie
   * offengelegt wurde.
   */
  resolution_state:
    | 'resolved'
    | 'disclosed_unacknowledged'
    | 'evidence_incomplete'
    | 'undisclosed'
    | 'acknowledged_without_disclosure';
  /**
   * Stabile Begruendungscodes fuer die FEHLENDEN Nachweise. Leer genau dann,
   * wenn `resolution_state === 'resolved'`. `resolved` folgt nicht aus zwei
   * gesetzten Haken, sondern aus Offenlegungszeitpunkt,
   * Bestaetigungszeitpunkt und abgelegtem Dokument (FIDLEG Art. 9).
   */
  missing_evidence: string[];
}

export interface ConflictDisclosuresData {
  entries: ConflictDisclosureEntry[];
  counts: {
    total: number;
    by_type: Record<string, number>;
  };
  /**
   * CONFLICT-STATE-001: true, solange IRGENDEIN Konflikt nicht vollstaendig
   * offengelegt UND bestaetigt ist. Vorher blieb der schlimmste Fall -- nie
   * offengelegt -- faelschlich false.
   */
  has_unacknowledged: boolean;
  /** true, wenn mindestens ein Konflikt dem Kunden nie offengelegt wurde. */
  has_undisclosed: boolean;
  /**
   * true, wenn die Konfliktdaten nicht gelesen werden konnten. Dann sind
   * die Flags oben fail-closed gesetzt und `entries` ist leer -- zu
   * unterscheiden von "keine Konflikte vorhanden".
   */
  data_unavailable: boolean;
  /**
   * Aggregat-Tri-State: EIN Feld, auf das ein Finalisierungs-Gate oder eine
   * Publikation schauen kann, statt die Booleans selbst zu verknuepfen.
   *
   * - `clear`: alles offengelegt, bestaetigt und belegt
   * - `action_required`: ein Berater muss etwas tun
   * - `indeterminate`: Datenstand widerspruechlich oder nicht lesbar
   *
   * `indeterminate` dominiert `action_required`.
   */
  evidence_status: 'clear' | 'action_required' | 'indeterminate';
  fidleg_basis: string;
}

// ---------------------------------------------------------------------------
// Sektion 26 — Szenariovergleich (Erwartungswerte), U-71, re-architektiert 2026-06-09
// ---------------------------------------------------------------------------

export interface AbPolicySummary {
  policy_id: string;
  policy_name: string;
  version: number;
  is_current: boolean;
  profile_name?: string;
  max_risky_fraction_bps?: number;
  weights_bps?: Record<string, number>;
  expected_return_bps?: number;
  expected_volatility_bps?: number;
  /** R-00c: null = keine Produktauswahl gebunden (nie 0 als Ersatz). */
  expected_ter_bps?: number | null;
  // H-306: null = nicht messbar (nie 0), Grund in sharpe_missing_reason.
  sharpe_ratio_x100?: number | null;
  sharpe_missing_reason?: string | null;
}

export interface AbBucketDiff {
  key: string;
  label: string;
  a_bps: number;
  b_bps: number;
  delta_bps: number;
}

export interface AbStressDiff {
  id: string;
  label: string;
  period: string;
  a_cumulative_return_bps: number;
  b_cumulative_return_bps: number;
  delta_cumulative_return_bps: number;
  a_max_drawdown_bps: number;
  b_max_drawdown_bps: number;
  delta_max_drawdown_bps: number;
  a_recovery_months: number;
  b_recovery_months: number;
}

export interface AbBacktestData {
  data_pending: boolean;
  note: string;
  score_bucket?: number;
  cma_id?: string;
  cma_version?: number;
  policy_a: AbPolicySummary | null;
  policy_b: AbPolicySummary | null;
  buckets_diff: AbBucketDiff[];
  risk_metrics_diff: Record<string, number>;
  stress_diff: AbStressDiff[];
  warnings: string[];
  /** H-294 (D8): Basis -- erwartete Renditen, keine historische Wertentwicklung. */
  return_basis?: 'expected_cma_returns';
  label?: string;
}

// ---------------------------------------------------------------------------
// Sektion 27 — Suitability-Summary (U-FINMA-3, re-architektiert 2026-06-09)
// ---------------------------------------------------------------------------

/** SuitabilityCheck-Result aus models/profiling.py::SuitabilityCheck.result. */
export type SuitabilityResult =
  | 'passed'
  | 'mismatch'
  | 'incomplete'
  | string;

/** Pflichttyp gemaess FIDLEG. */
export type SuitabilityDutyType =
  | 'suitability'
  | 'appropriateness'
  | 'informational'
  | 'execution_only'
  | string;

export interface SuitabilityReferences {
  risk_assessment_id: string | null;
  knowledge_assessment_id: string | null;
  advisory_log_id: string | null;
  recommendation_run_id: string | null;
  document_id: string | null;
}

export interface SuitabilitySummaryData {
  has_check: boolean;
  check_id: string | null;
  performed_at: string | null;
  duty_type: SuitabilityDutyType | null;
  result: SuitabilityResult | null;
  result_notes: string | null;
  missing_information: string[];
  client_proceeded_despite: boolean;
  warning_delivered: boolean;
  warning_delivered_at: string | null;
  client_acknowledged: boolean;
  client_acknowledged_at: string | null;
  references: SuitabilityReferences;
  checked_by_id: string | null;
  checked_by_name: string;
  linked_log_present: boolean;
  /**
   * RISK-CAPACITY-REPORT-001: betragsfreier Auszug der Plausibilitaets-
   * pruefung Risikofaehigkeit; null ohne aktuelles Risikoprofil. Optional,
   * damit aeltere Payloads weiter validieren.
   */
  risk_capacity_plausibility?: RiskCapacityPlausibilityCompact | null;
}

// ---------------------------------------------------------------------------
// Top-Level Schema
// ---------------------------------------------------------------------------

// MC-CONTEXT-001: Report-Projection-Gate
export interface ProjectionGateData {
  /** 'current' | 'stale' | 'blocked' | 'no_allocation' -- unbekannte Werte
   * sind fail-closed (projections_hidden=true). */
  status: string;
  reason_code: string | null;
  projections_hidden: boolean;
  /** Berater-Kurzhinweis, z.B. "Kein aktuelles Risikoprofil – Projektionen ausgeblendet." */
  hinweis: string | null;
  note: string | null;
  hidden_channels: string[];
  historical_ist_channels: string[];
}

export interface AdvisoryReport {
  schema_version: 2;
  /** CCX-P4: Publikationsstatus der Soll-Allokation (Serverwahrheit, tiefe
   * Pruefung). Nur PUBLISHED ist kundenwirksam; sonst Entwurf. */
  allocation_publication?: {
    status: string;
    reason_code: string | null;
    approval_mode_label?: string | null;
    /** P5b / N-925-04: Envelope-Bezug (Pruefnummer, Fassung) des Beratungsentscheids. */
    decision_envelope?: {
      state: 'deliverable' | 'sealed_not_deliverable' | 'none';
      reason_code?: string | null;
      pruefnummer?: string | null;
      fassung?: number | null;
    } | null;
  } | null;
  /** CCX-P4: Hinweis "Entwurf – Soll-Allokation nicht publiziert", sonst null. */
  allocation_draft_notice?: string | null;
  mandate_id: string;
  /** Mandatswaehrung (immer vorhanden; G7 N-894-10: Betragsbeschriftung im Bericht). */
  mandate_currency?: string;
  /** ISO-Timestamp YYYY-MM-DDTHH:MM:SS.SSSZ */
  generated_at: string;
  /** TAX-01 (Audit-Finding, 2026-10-07): Hinweistext bei Steuerdomizil-Mismatch
   * zwischen Client.country_of_residence und Mandate.tax_jurisdiction, sonst null.
   * Rein informativ, NIE ueber hidden_report_sections ausblendbar. */
  tax_domicile_mismatch_warning: string | null;
  /** MC-CONTEXT-001 (Codex-Closure-Review PR #652): EIN Gate-Entscheid fuer
   * alle Projektionskanaele. Bei projections_hidden (stale ODER blocked)
   * sind Key-Metrics, Zielwahrscheinlichkeiten, MC, Stress, Attribution und
   * Soll-Werte leer; IST-Kanaele bleiben sichtbar. Nie ausblendbar. */
  projection_gate?: ProjectionGateData;
  cover: CoverData;
  disclaimer: DisclaimerData;
  inhaltsverzeichnis: InhaltsverzeichnisData;
  ausgangslage: AusgangslageData;
  positionen: PositionenData;
  pruefpunkte: PruefpunkteData;
  erkenntnisse: ErkenntnisseData;
  asset_allocation: AssetAllocationData;
  risikowaehrungen: RisikowaehrungenData;
  branchen: BranchenData;
  goal_based_investing: GoalBasedInvestingData;
  risikoprofilierung: RisikoprofilierungData;
  building_blocks: BuildingBlocksData;
  statement_pm: StatementPmData;
  weiteres_vorgehen: WeiteresVorgehenData;
  /** U-FINMA-2.2: FINMA-konforme Beratungsprotokoll-Übersicht */
  beratungsprotokoll: BeratungsprotokollData;
  /** U-70: Stress-Replay der empfohlenen SOLL-Allokation (nicht des aktuellen Depots) */
  stress_replay: StressReplayData;
  /** U-68: FIDLEG Interessenkonflikt-Offenlegungen */
  conflict_disclosures: ConflictDisclosuresData;
  /** U-66: FIDLEG-Suitability-Compliance-Audit */
  suitability_compliance: SuitabilityComplianceData;
  /** U-73+U-74: Engine-Modell-Audit */
  methodology_models: MethodologyModelsData;
  /** U-69: Recommendation-Methodology-Audit */
  recommendation_methodology: RecommendationMethodologyData;
  /** U-22: Mandate-Lock-Status */
  mandate_lock_status: MandateLockStatusData;
  /** U-21: Liquidity-Cascade Stage-3 Warning */
  liquidity_cascade: LiquidityCascadeData;
  /** Roadmap #61 (2026-07-22): Reserve-Erklaerbarkeit (Herleitung Liquiditaetsreserve) */
  reserve_explainability: ReserveExplainabilityData;
  /** U-94: Optimizer-Run-History */
  optimizer_run_history: OptimizerRunHistoryData;
  /** U-97: Performance-Attribution */
  performance_attribution: PerformanceAttributionData;
  /** C2-Wiring: Engine-Configuration-Audit */
  engine_configuration: EngineConfigurationData;
  /** U-71 (re-architektiert 2026-06-09): A/B-HouseMatrix-Policy-Vergleich */
  ab_backtest: AbBacktestData;
  /** U-FINMA-3 (re-architektiert 2026-06-09): SuitabilityCheck per Mandat */
  suitability_summary: SuitabilitySummaryData;
  /** CERT-COST-PUBLICATION-001 (COST-PUBLICATION-001, 2026-10-09): FIDLEG
   * Art. 8/9 Ex-ante-Kostenausweis -- derselbe geschuetzte Backend-Report
   * wie im Standalone- und Advisory-PDF (services/advisory_report.py:411
   * / services/cost_disclosure.py::calculate_cost_disclosure). Vorher gab
   * es dafuer KEINEN React-Typ, KEINE Schema-Pflicht und KEINE Sektion --
   * das PDF zeigte die Kosten, die Reporting-App verwarf sie komplett. */
  cost_disclosure: CostDisclosureData;
}

/** CERT-COST-PUBLICATION-001 (COST-PUBLICATION-001 / COST-RENDER-SEMANTICS-001):
 * 1:1 das Shape von services.cost_disclosure.calculate_cost_disclosure() /
 * services.advisory_report._build_cost_disclosure_section() -- keine zweite
 * Kostenberechnung in React, nur Typisierung + currency-/null-/frequency-
 * sichere Darstellung derselben Zahlen. */
export interface CostDisclosureItem {
  key: string;
  label: string;
  category: string;
  /** Lokalisierter Backend-Text ("einmalig" | "jährlich" | "monatlich" |
   * "quartalsweise" | "nicht erfasst" | ...) -- NIE auf "p.a." zusammen-
   * falten (COST-RENDER-SEMANTICS-001). */
  frequency: string;
  /** null = absoluter Betrag ohne Satz (z. B. eine Retrozession ohne
   * Prozent-Angabe) -- muss als "—", NIE als "0.00%" dargestellt werden. */
  rate_bps: number | null;
  amount_rappen: number;
  basis_rappen: number;
  basis_label: string;
  source: string;
  is_estimate: boolean;
  /** Fehlt bei aelteren/degraded Payloads -> Default true (siehe Backend). */
  included_in_total?: boolean;
}

export interface CostDisclosureTotals {
  one_time_rappen: number;
  one_time_bps: number | null;
  annual_rappen: number;
  annual_bps: number | null;
  first_year_rappen: number;
  first_year_bps: number | null;
}

/** H-318b: ausgewiesene Betraege der Kostentabelle (core/customer_terms.py::
 * cost_display_amounts). Die Zeilen ergeben exakt die Totale (groesster Rest,
 * ganze Einheiten bei decimals 0); `items` parallel zu cost_items. */
export interface CostDisclosureDisplayAmounts {
  rule: string;
  decimals: number;
  items: (number | null)[];
  one_time_rappen: number;
  annual_rappen: number;
  first_year_rappen: number;
  /** H-318b P2-7: Fussnote zur Verteilung auf ganze Einheiten. */
  hinweis?: string | null;
}

/** K-25c: Mehrwertsteuer auf die Dienstleistungskosten der Firma (Rappen). */
export interface CostDisclosureVatAmounts {
  net_rappen: number;
  vat_rappen: number;
  gross_rappen: number;
}

export interface CostDisclosureVat {
  liable: boolean;
  /** null = steuerpflichtig, aber ohne gueltigen Satz (keine MWST-Zeile). */
  rate_bps: number | null;
  complete: boolean;
  annual?: CostDisclosureVatAmounts | null;
  one_time?: CostDisclosureVatAmounts | null;
}

/** H-314 W4-3: Zeile der Kostenwirkung ueber die Zeit; ``cells`` sind die
 * fertigen Anzeigezellen des Servers (alle Kanaele zeigen genau diese). */
export interface CostImpactRow {
  years: number;
  gross_rappen: number | null;
  net_rappen: number | null;
  difference_rappen: number | null;
  paid_costs_rappen: number | null;
  riy_bps_x100: number | null;
  cells: string[];
}

export interface CostImpactOverTime {
  version: string;
  title: string;
  columns: string[];
  intro: string | null;
  notes: string[];
  reasons: { reason_code: string; text: string }[];
  rows: CostImpactRow[];
  mu_bps: number | null;
  horizon_years: number | null;
  is_complete: boolean;
}

export interface CostFeeSchedule {
  mode: string;
  applies_to: string;
  texts: string[];
}

export interface CostDisclosureData {
  /** H-314 W4-3: Wirkung der Kosten ueber die Zeit (fehlt bei Snapshot v1/v2). */
  cost_impact_over_time?: CostImpactOverTime | null;
  cost_impact_note?: string | null;
  fee_schedule?: CostFeeSchedule | null;
  /** Fehlt, wenn die Firma nicht mehrwertsteuerpflichtig ist. */
  vat?: CostDisclosureVat | null;
  data_pending: boolean;
  /** ISO-4217, aus mandate.base_currency -- NIE hartkodiert als "CHF"
   * annehmen (COST-RENDER-SEMANTICS-001). */
  currency: string;
  as_of: string | null;
  source_run_id: string | null;
  fidleg_basis: string;
  advisory_wealth_rappen: number;
  invested_amount_rappen: number;
  product_cost_coverage_bps: number;
  cost_items: CostDisclosureItem[];
  totals: CostDisclosureTotals;
  /** H-318b: fehlt bei aelteren Payloads (dann gilt der Rohbetrag). */
  display_amounts?: CostDisclosureDisplayAmounts | null;
  is_complete: boolean;
  has_estimates: boolean;
  warnings: string[];
  /** Nur im Fehlerpfad von services/advisory_report.py::
   * _build_cost_disclosure_section gesetzt (Berechnung fehlgeschlagen) --
   * degraded Evidence darf nie als client-ready dargestellt werden
   * (COST-PUBLICATION-GATE-001). */
  audit_degraded?: boolean;
  /** COST-SNAPSHOT-BINDING-001: diskriminierter Nachweis-Status.
   * 'blocked' = eingefrorener Nachweis vorhanden, aber ungueltig (fremder
   * Lauf, unbekannte Schema-Version, Hash-Bruch) -- keine Zahlen, Grund in
   * `evidence_error`. */
  evidence_status?: 'certified' | 'preview' | 'legacy_unverified' | 'blocked' | 'pending' | null;
  evidence_error?: string | null;
  evidence_frozen?: boolean;
  content_hash?: string | null;
  frozen_at?: string | null;
  source_run_status?: string | null;
  snapshot_schema_version?: number | null;
  /** H-310b A1 / H-318b P0: Herkunft der Transaktionskosten-Basis;
   * 'nicht_ausweisbar' -> eigene Zeile «nicht ausweisbar», Totale gekennzeichnet. */
  transaction_cost_basis?: { status: string; grund?: string | null } | null;
  /** fee6d: belegte Herkunft der Gebuehren des Laufs (core.fee_agreement.
   * recommendation_run_fee_origin) und der Umfangsatz daraus
   * (core.customer_terms.cost_scope_included); fehlt bei blockierten oder
   * aelteren Payloads -> unbelegt. */
  fee_origin?: string | null;
  scope_included?: string | null;
}

/** C2-Wiring (2026-06-07): Stub-Type fuer engine_configuration.
 * Vollstaendige Struktur kommt mit naechstem Engine-Audit-Sprint —
 * Drift-Test verlangt nur den Top-Level-Key. */
export type EngineConfigurationData = Record<string, unknown>;

// Sprint U-66/U-73+74/U-69/U-22/U-21 (2026-06-04, konsolidiert):
// Aggregator-Sektionen 19-23. Stub-Type-Aliases damit der Drift-
// Konsistenz-Test (tests/test_reporting_api_and_cover.py) passiert.
// Vollständige Interface-Definitionen folgen im Sub-App-Render-Sprint.
export type SuitabilityComplianceData = {
  total_advisory_logs: number;
  logs_requiring_suitability: number;
  logs_with_suitability: number;
  logs_without_suitability: Array<Record<string, unknown>>;
  freshness_issues: Array<Record<string, unknown>>;
  result_issues: Array<Record<string, unknown>>;
  is_compliant: boolean;
  fidleg_basis: string;
};

export type MethodologyModelsData = {
  cma_id: string | null;
  cma_version: number | null;
  models: Array<Record<string, unknown>>;
  active_count: number;
  methodology_notes: string[];
};

export type RecommendationMethodologyData = {
  latest_run: Record<string, unknown> | null;
  latest_active_run: Record<string, unknown> | null;
  total_runs: number;
  shadow_count: number;
  active_count: number;
  fallback_count: number;
  is_compliant: boolean;
  fidleg_basis: string;
};

export type MandateLockStatusData = {
  is_editable: boolean;
  lock_reasons: string[];
  lock_reason_labels: Record<string, string>;
  mandate_status: string | null;
  latest_optimizer_status: string | null;
  fidleg_basis: string;
};

export type LiquidityCascadeData = {
  stage: 'normal' | 'hard_cap' | 'emergency' | 'unknown';
  stage_label: string;
  liquidity_bps: number | null;
  hard_cap_bps: number;
  emergency_cap_bps: number;
  over_hard_cap_by_bps: number | null;
  warning_required: boolean;
  beratungsgespraech_pruefen: boolean;
  fidleg_basis: string;
};

// Roadmap #61 (2026-07-22): Reserve-Erklaerbarkeit — Herleitung der
// Liquiditaetsreserve (near-term-Shortfall, Nahziele, SAA-Ceiling, externe
// Reserve) als Berater-Narrativ. Zahlen sind IMMER die bei der Allokations-
// Generierung persistierten Werte; die Komposition (narrative) wird nur bei
// exaktem Match einer read-only Nachrechnung gezeigt (sonst drift_detected).
export type ReserveExplainabilityData = {
  available: boolean;
  reserve_needed_rappen: number | null;
  external_reserve_rappen: number | null;
  saa_liquidity_ceiling_bps: number | null;
  external_reserve_recommended: boolean;
  external_reserve_reason: string | null;
  other_assets_absorption_rappen: number | null;
  composition_available: boolean;
  narrative: string[];
  drift_detected: boolean;
  hinweis: string | null;
  fidleg_basis: string;
};

// Sprint U-94 (2026-06-05): Optimizer-Run-History — Audit-Trace der letzten
// Solver-Laeufe pro Mandat fuer FIDLEG Art. 9/14 Nachvollziehbarkeit.
export type OptimizerRunHistoryItem = {
  id: string;
  /** ISO-Timestamp YYYY-MM-DDTHH:MM:SS.SSSZ */
  run_at: string;
  optimizer_mode: string;
  role: string;
  method: string;
  status: string;
  seed: number;
  n_iterations: number;
  n_paths: number;
  objective_value_milli: number | null;
  target_allocation_id: string | null;
};

export type OptimizerRunHistoryData = {
  items: OptimizerRunHistoryItem[];
  limit: number;
  total_persisted: number;
  fidleg_basis: string;
  error?: string;
};

// Sprint U-97 (2026-06-06): Performance-Attribution — Brinson-Decomposition
// der erwarteten Excess-Return vs House-Matrix-Default-Benchmark.
export type AttributionBucket = {
  bucket: string;
  weight_portfolio_bps: number;
  weight_benchmark_bps: number;
  return_portfolio_bps: number;
  return_benchmark_bps: number;
  allocation_effect_bps: number;
  selection_effect_bps: number;
  interaction_effect_bps: number;
};

export type PerformanceAttributionData = {
  buckets: AttributionBucket[];
  total_portfolio_return_bps: number;
  total_benchmark_return_bps: number;
  total_excess_return_bps: number;
  total_allocation_effect_bps: number;
  total_selection_effect_bps: number;
  total_interaction_effect_bps: number;
  method: string;
  benchmark_source: string;
  fidleg_basis: string;
  error?: string;
  /** SUITABILITY-DETECTOR-AVAILABILITY-001: Grund, wenn keine eindeutige
   *  House-Matrix-Referenz aufloesbar ist (z.B. SCORE_BUCKET_AMBIGUOUS). */
  reason_code?: string;
};

// ---------------------------------------------------------------------------
// Goal-Editor (Track #64, FE-React-Migration) — Mutations-Schema.
//
// Spiegelt 1:1 die Pydantic-Modelle in `ares-backend/schemas/wealth.py`:
//   GoalCreate (410-438), GoalUpdate (453-476), GoalResponse (485-514),
//   MaxPensionSpendingRequest (230-240), MaxPensionSpendingResponse (243-256).
//
// WICHTIG: NICHT mit `GoalEntry` (Sektion 11, Read-Model des Advisory-Reports)
// verwechseln — `GoalRecord` ist das vollständige CRUD-Modell des Editors.
// `is_ongoing` und `is_active` liefert das Backend als int (0/1), NICHT boolean.
// ---------------------------------------------------------------------------

export type GoalFamily = 'Vermögen' | 'Cashflow' | 'Rendite' | 'Maximierung';

export type GoalType =
  | 'Kapitalerhalt'
  | 'Vermögensziel'
  | 'Vermoegensziel'
  | 'Einmalige_Ausgabe'
  | 'Wiederkehrende_Ausgabe'
  | 'Pensionsausgabe'
  | 'Renditeziel'
  | 'Maximierung';

export type GoalScope = 'Beratungsvermögen' | 'Gesamtvermögen';
export type GoalValueMode = 'nominal' | 'real';
export type PensionPillar = 'AHV' | 'BVG' | '3a' | '1e' | 'FZG';

/** UI-Auswahlwerte für Härtegrad. Backend normalisiert ä→ae; Default "Primär". */
export type GoalHardnessInput = 'Hart' | 'Primär' | 'Opportunistisch';

export interface GoalCreatePayload {
  goal_family: GoalFamily;
  goal_type: GoalType;
  label: string;
  rank: number;
  weight_bps?: number | null;
  goal_scope?: GoalScope;
  value_mode?: GoalValueMode;
  target_amount_rappen?: number | null;
  target_wealth_rappen?: number | null;
  target_return_bps?: number | null;
  success_probability_min_x100?: number | null;
  start_date?: string | null;
  horizon_years?: number | null;
  target_date?: string | null;
  is_ongoing?: boolean;
  frequency?: string | null;
  hardness?: string;
  probability_pct?: number;
  pension_pillar?: PensionPillar | null;
  linked_position_id?: string | null;
  notes?: string | null;
  /** Berater-App sendet implizit "synthetic"; NICHT im Edit-UI erfassen. */
  data_classification?: 'synthetic' | 'real';
}

/** Partial-Update (Backend `exclude_unset=True`) + reaktivierbares `is_active`. */
export type GoalUpdatePayload = Partial<GoalCreatePayload> & {
  is_active?: boolean;
};

export interface GoalRecord {
  id: string;
  mandate_id: string;
  client_id: string;
  goal_family: string;
  goal_type: string;
  label: string;
  rank: number;
  weight_bps: number | null;
  goal_scope: string;
  value_mode: string;
  target_amount_rappen: number | null;
  target_wealth_rappen: number | null;
  target_return_bps: number | null;
  success_probability_min_x100: number | null;
  start_date: string | null;
  horizon_years: number | null;
  target_date: string | null;
  /** int 0/1 (kein boolean). */
  is_ongoing: number;
  frequency: string | null;
  hardness: string;
  probability_pct: number | null;
  pension_pillar: string | null;
  linked_position_id: string | null;
  notes: string | null;
  /** int 0/1 (kein boolean). */
  is_active: number;
  achievement_score: number | null;
  last_scored_at: string | null;
  created_at: string;
  updated_at: string;
}

export interface MaxPensionSpendingRequest {
  retirement_year: number;
  life_expectancy_year: number;
  /** Default im Backend "real" (konservativer/tieferer Wert). */
  value_mode?: GoalValueMode;
  safety_margin_pct?: number;
}

export interface MaxPensionSpendingResponse {
  max_monthly_chf_rappen: number;
  max_annual_chf_rappen: number;
  retirement_year: number;
  life_expectancy_year: number;
  years_in_retirement: number;
  value_mode: string;
  expected_return_bps: number;
  expected_volatility_bps: number;
  real_return_bps: number;
  inflation_bps: number;
  advisory_wealth_rappen: number;
  safety_margin_pct: number;
  reasoning: string[];
}

// ---------------------------------------------------------------------------
// Asset-Allocation-Editor (Track #67, FE-React-Migration).
// Spiegelt schemas/allocation.py: TargetAllocationCreate (6-24),
// TargetAllocationResponse (51-100), Sensitivity (417/439).
// ---------------------------------------------------------------------------

export type AllocationBucketKey =
  | 'equities'
  | 'bonds'
  | 'real_estate'
  | 'alternatives'
  | 'liquidity';

/** POST-Body /mandates/{id}/target-allocation (TargetAllocationCreate). */
export interface TargetAllocationCreatePayload {
  target_equities_bps: number;
  target_bonds_bps: number;
  target_real_estate_bps: number;
  target_alternatives_bps: number;
  target_liquidity_bps: number;
  band_equities_min_bps: number;
  band_equities_max_bps: number;
  band_bonds_min_bps: number;
  band_bonds_max_bps: number;
  band_real_estate_min_bps: number;
  band_real_estate_max_bps: number;
  band_alternatives_min_bps: number;
  band_alternatives_max_bps: number;
  band_liquidity_min_bps: number;
  band_liquidity_max_bps: number;
  risky_fraction_bps?: number | null;
  based_on_assessment_id?: string | null;
  policy_id: string;
  /** Pflicht beim manuellen Speichern (MANUAL-SAVE-DEADEND-001, FIDLEG Art. 13). */
  override_reason?: string | null;
  /**
   * ALLOC-EDITOR-STALE-001: ID/Version der bearbeiteten Allokation
   * (Optimistic Concurrency). Abweichung -> 409 `[allocation_version_conflict]`.
   */
  expected_current_allocation_id?: string | null;
  expected_current_allocation_version?: number | null;
}

/** Response-Kernfelder (TargetAllocationResponse hat zusätzliche Audit-Felder). */
export interface TargetAllocationRecord extends TargetAllocationCreatePayload {
  id: string;
  mandate_id: string;
  version: number;
  is_current: number;
  set_by: string;
  set_at: string;
  created_at: string;
  updated_at: string;
  /** Nur in der Antwort des manuellen Speicherns: Bandbreiten ausserhalb der Hausmatrix. */
  manual_override_warnings?: string[];
}

/**
 * GOAL-ANALYSIS-INTEGRITY-UI-REACT-001: Status von Zielanalyse und
 * Shadow-Container der aktuellen Soll-Allokation
 * (GET /mandates/{id}/target-allocation/current/analysis-integrity).
 * `needs_attention` = mindestens eine Analyse ist `integrity_mismatch`.
 */
export interface AnalysisIntegrityReport {
  goal_analysis: string;
  shadow_analysis: string;
  needs_attention: boolean;
  label: string | null;
  text: string | null;
}

/** Minimal getypte Teilmenge von TargetAllocationGenerateResponse. */
export interface AllocationGenerateResult {
  target_allocation: TargetAllocationRecord;
  expected_return_bps: number;
  expected_volatility_bps: number;
  risky_fraction_total_bps: number;
  limiting_factor: string | null;
  reasoning: string[];
  messages: Array<Record<string, unknown>>;
}

export interface AllocationSensitivityRequestPayload {
  goal_id: string;
  target_delta_pct: number;
  horizon_delta_years?: number;
}

export interface AllocationSensitivityResult {
  goal_id: string;
  delta_pct: number;
  horizon_delta_years: number;
  target_amount_rappen_baseline: number;
  target_amount_rappen_new: number;
  objective_value_milli_baseline: number | null;
  objective_value_milli_new: number | null;
  delta_objective_pct: number | null;
  weights_bps_baseline: Record<string, number>;
  weights_bps_new: Record<string, number>;
  status_baseline: string;
  status_new: string;
}

// ---------------------------------------------------------------------------
// Cashflow-Editor (Track #68, FE-React-Migration).
// Spiegelt schemas/wealth.py: CashflowCreate (171-185), Update (188-203),
// Response (206-224). DerivedCashflow (services/wealth_cashflows.py:31) READ-ONLY.
// valid_until INKLUSIV. is_inflation_linked/is_active = int 0/1. Am CLIENT.
// ---------------------------------------------------------------------------

export type CashflowType = 'Income' | 'Expense';
export type CashflowNature = 'wiederkehrend' | 'einmalig';

export interface CashflowCreatePayload {
  cashflow_type: CashflowType;
  label: string;
  amount_rappen: number;
  gross_amount_rappen?: number | null;
  tax_amount_rappen?: number | null;
  timing_precision?: string | null;
  currency?: string;
  frequency?: string;
  nature?: CashflowNature;
  valid_from?: string | null;
  valid_until?: string | null;
  is_inflation_linked?: boolean;
  notes?: string | null;
  data_classification?: 'synthetic' | 'real';
}

export type CashflowUpdatePayload = Partial<CashflowCreatePayload> & {
  is_active?: boolean;
};

export interface CashflowRecord {
  id: string;
  client_id: string;
  cashflow_type: string;
  label: string;
  amount_rappen: number;
  gross_amount_rappen: number | null;
  tax_amount_rappen: number | null;
  timing_precision: string | null;
  currency: string;
  frequency: string;
  nature: string;
  valid_from: string | null;
  valid_until: string | null;
  is_inflation_linked: number;
  notes: string | null;
  is_active: number;
  created_at: string;
  updated_at: string;
}

/** Read-only, aus Vermögenspositionen abgeleitet (Hypozins, Amortisation, Mieten). */
export interface DerivedCashflow {
  id: string;
  client_id: string;
  cashflow_type: string;
  label: string;
  amount_rappen: number;
  currency: string;
  frequency: string;
  nature: string;
  valid_from: string | null;
  valid_until: string | null;
  is_inflation_linked: number;
  notes: string | null;
  is_active: number;
  is_derived: number;
  source: string;
  origin_position_id: string | null;
  origin_position_type: string | null;
}

// ---------------------------------------------------------------------------
// Mandate-Editor (Track #65) und CRM / Stammdaten-Editor (Track #66).
//
// U-1 (A3 P1-1): Diese Typen sind Aliase auf die aus `api/openapi.json`
// generierten Schemas (schemas/mandates.py, schemas/clients.py) und werden
// nicht mehr von Hand gepflegt. Aenderungen am Backend-Schema: Artefakt mit
// `export_openapi.py` erzeugen, dann `npm run gen:api-types`.
// Mandate am Client (/clients/{id}/mandates), Einzel via /mandates/{id}.
// ---------------------------------------------------------------------------

export type MandateType = NonNullable<ApiRequest<'MandateCreate'>['mandate_type']>;
export type MandateStatus = NonNullable<ApiRequest<'MandateUpdate'>['status']>;
export type AdvisoryLanguage = NonNullable<ApiRequest<'MandateCreate'>['advisory_language']>;
export type InvestmentUniverse = NonNullable<ApiRequest<'MandateCreate'>['investment_universe']>;
export type ClientSex = NonNullable<ApiRequest<'MandateCreate'>['client_sex']>;

export type MandateCreatePayload = ApiRequest<'MandateCreate'>;
export type MandateUpdatePayload = ApiRequest<'MandateUpdate'>;
export type MandateRecord = ApiResponse<'MandateResponse'>;

export type Salutation = NonNullable<ApiRequest<'ClientCreate'>['salutation']>;
export type HouseholdType = NonNullable<ApiRequest<'ClientCreate'>['household_type']>;
export type ClientClassification = NonNullable<
  ApiRequest<'ClientCreate'>['client_classification']
>;
export type ClientLanguage = NonNullable<ApiRequest<'ClientCreate'>['language']>;

export type ClientCreatePayload = ApiRequest<'ClientCreate'>;
/**
 * FIDLEG-STATE-001 / DUAL-STACK-01: client_classification,
 * is_professional_opt_out und is_qualified_investor gibt es im Update nicht
 * (Aenderung nur ueber POST /clients/{id}/opt-history).
 */
export type ClientUpdatePayload = ApiRequest<'ClientUpdate'>;
export type ClientRecord = ApiResponse<'ClientResponse'>;
export type NationalityRecord = ApiResponse<'NationalityResponse'>;

// ---------------------------------------------------------------------------
// Opt-History (DUAL-STACK-01, 2026-10-Audit).
// Spiegelt schemas/clients.py: OptHistoryCreate (155-176), OptHistoryResponse
// (179-189). Einziger gueltiger, beleggebundener Pfad fuer eine Aenderung von
// client_classification (siehe ClientUpdate, die das Feld nicht mehr hat).
// POST /clients/{id}/opt-history, GET /clients/{id}/opt-history.
// ---------------------------------------------------------------------------

export interface OptHistoryCreatePayload {
  // N-890-13: optional; der Server leitet es aus dem Uebergang ab
  // (FIDLEG-Werteliste wie OptHistoryCreate.event_type).
  event_type?:
    | 'Opting-out zu Professionell'
    | 'Opting-out zu Institutionell'
    | 'Opting-in zu Privatkunde'
    | 'Opting-in zu Professionell'
    | 'Qualifizierter Anleger bestätigt'
    | 'Klassifizierung überprüft'
    | null;
  from_classification: ClientClassification;
  to_classification: ClientClassification;
  client_requested?: boolean;
  notes?: string | null;
  document_id?: string | null;
  data_classification: 'synthetic' | 'real';
}

export interface OptHistoryRecord {
  id: string;
  client_id: string;
  event_type: string;
  from_classification: string;
  to_classification: string;
  client_requested: number;
  documented_by: string;
  documented_at: string;
  notes: string | null;
  created_at: string;
}

// ---------------------------------------------------------------------------
// Vermögenszuflüsse / WealthInflow-Editor (Roadmap #54, FE-React-Migration).
// Spiegelt schemas/wealth.py: WealthInflowCreate (264-274), Update (286-296),
// Response (299-314). Am CLIENT (/clients/{id}/wealth-inflows), Mutation via
// /wealth-inflows/{id}. is_recurring/is_active = int 0/1.
// ---------------------------------------------------------------------------

export type WealthInflowSourceType =
  | 'Erbschaft'
  | 'Bonus'
  | 'Saeule3b'
  | 'Verkaufserloes'
  | 'Andere';
export type WealthInflowFrequency = 'einmalig' | 'jaehrlich' | 'monatlich';
export type WealthInflowCertainty = 'sicher' | 'unsicher';

export interface WealthInflowCreatePayload {
  label: string;
  source_type: WealthInflowSourceType;
  amount_rappen: number;
  /** CCX-P3-FX: Pflicht (ISO 4217) -- die Waehrung wird nie geraten. */
  currency: string;
  expected_year: number;
  is_recurring?: number;
  frequency?: WealthInflowFrequency | null;
  duration_years?: number | null;
  value_mode?: 'nominal' | 'real';
  mandate_id?: string | null;
  notes?: string | null;
  /** VORSORGE-PROJECTION-001: Zufluss ist der Bezug dieser Vorsorge-Position. */
  linked_position_id?: string | null;
  /** INFLOW-CERTAINTY-001: 'unsicher' = weder Reserve noch Simulation. */
  certainty?: WealthInflowCertainty | null;
}

export type WealthInflowUpdatePayload = Partial<
  Omit<WealthInflowCreatePayload, 'mandate_id'>
> & {
  is_active?: number;
};

export interface WealthInflowRecord {
  id: string;
  client_id: string;
  mandate_id: string | null;
  label: string;
  source_type: string;
  amount_rappen: number;
  expected_year: number;
  /** CCX-P3-FX: null = Bestand ohne erfasste Waehrung (unbekannt). */
  currency?: string | null;
  is_recurring: number;
  frequency: string | null;
  duration_years: number | null;
  value_mode: string;
  notes: string | null;
  linked_position_id?: string | null;
  certainty?: WealthInflowCertainty;
  is_active: number;
  created_at: string;
  updated_at: string;
}
