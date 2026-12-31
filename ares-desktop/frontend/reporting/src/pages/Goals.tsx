/**
 * U-FE-4: Sektion 11 — Zielbasierte Optimierung.
 *
 * Kopfkennzahlen «Erfolgswahrscheinlichkeit je Ziel (gewichtet)» und Plan-Solvenz, Monte-Carlo-Pfade-Chart (p5/p50/p75)
 * mit Goal-Markern (Sprint U-12, Roadmap-Punkt 12) und Goals-Tabelle
 * mit Status-Pills.
 */
import { useReportCurrency } from '@/lib/reportCurrency';
import { useMemo, useState } from 'react';

import type {
  GoalBasedInvestingData,
  GoalEntry,
  ProjectionGateData,
} from '@/api/types';
import { AmpelPill } from '@/components/AmpelPill';
import { MonteCarloPathsChart } from '@/components/MonteCarloPathsChart';
import { ReportPage } from '@/components/ReportPage';
import { formatBpsAsPct, formatBpsAsProbability, formatChfRappen } from '@/lib/format';
import { GoalAnalysisIntegrityForAdvisor } from '@/sections/goals/GoalAnalysisIntegrityNotice';
import {
  nextSortConfig,
  sortGoals,
  type SortColumn,
  type SortConfig,
} from '@/lib/sortGoals';

interface GoalsProps {
  data: GoalBasedInvestingData;
  /** AA-UX-HONEST-FAN-001: bei projections_hidden kein Faecher. */
  projectionGate?: ProjectionGateData;
  /** GOAL-ANALYSIS-INTEGRITY-UI-REACT-001: Mandat fuer den Integritaetshinweis. */
  mandateId?: string;
}

export function Goals({ data, projectionGate, mandateId }: GoalsProps) {
  const projectionsHidden = projectionGate?.projections_hidden === true;
  const goals = data.goals ?? [];
  // Sprint U-48: Three-State-Sort (asc/desc/reset) pro Spalte
  const [sortConfig, setSortConfig] = useState<SortConfig | null>(null);
  const sortedGoals = useMemo(
    () => sortGoals(goals, sortConfig),
    [goals, sortConfig],
  );
  const handleSort = (column: SortColumn) => {
    setSortConfig((prev) => nextSortConfig(prev, column));
  };
  const mc = data.monte_carlo_paths;
  // U-12: Chart erscheint NUR wenn der Aggregator echte Pfade liefert.
  // Bei data_pending=true bleibt der Hinweis-Block (`McPathsHint`).
  // charts-1: Pfad-Arrays müssen dieselbe Länge wie time_axis haben — sonst
  // gibt MonteCarloPathsChart null zurück (Längen-Check dort) und der Chart-Slot
  // bliebe leer ohne Hinweis. Längengleichheit hier mitprüfen.
  const hasRealPaths =
    !!mc &&
    !mc.data_pending &&
    !!mc.time_axis &&
    mc.time_axis.length >= 2 &&
    !!mc.p5 &&
    !!mc.p50 &&
    !!mc.p75 &&
    mc.p5.length === mc.time_axis.length &&
    mc.p50.length === mc.time_axis.length &&
    mc.p75.length === mc.time_axis.length;

  return (
    <ReportPage
      nr={11}
      kicker="Zielbasierte Optimierung"
      title="Zielbasierte Optimierung"
      subtitle="Erfolgswahrscheinlichkeit je Ziel (nach Priorität) und Plan-Solvenz aller Ziele gemeinsam."
    >
      {mandateId ? <GoalAnalysisIntegrityForAdvisor mandateId={mandateId} /> : null}
      {/* R-00d (CIO 24.12.): beide Kopfkennzahlen gleich prominent nebeneinander. */}
      <div className="grid gap-4 md:grid-cols-2" data-testid="goal-headline-kpis">
        <AchievementScoreKpi
          scoreBps={projectionsHidden ? null : data.goal_achievement_score_bps}
          hiddenHint={
            projectionsHidden
              ? projectionGate?.hinweis || 'Projektionen ausgeblendet.'
              : null
          }
        />
        <PlanSolvencyKpi plan={data.plan_solvency ?? null} />
      </div>

      {projectionsHidden ? null : hasRealPaths ? (
        <MonteCarloPathsChart paths={mc!} goals={goals} projectionsHidden={projectionsHidden} />
      ) : (
        <McPathsHint data={data} />
      )}
      {/* H-318c P1-3: Zeitpunkt «aufgebraucht» statt negativer Pfade, Text vom Server. */}
      {!projectionsHidden && hasRealPaths && mc?.depletion_note ? (
        <p data-testid="goals-depletion-note" className="mt-2 text-caption text-ink-muted">
          {mc.depletion_note}
        </p>
      ) : null}
      {/* W4-4 / Integrationsbefund 3: derselbe Horizont-Satz wie App und PDF (Server). */}
      {!projectionsHidden && hasRealPaths && mc?.horizon_note ? (
        <p data-testid="goals-horizon-note" className="mt-2 text-caption text-ink-muted">
          {mc.horizon_note}
        </p>
      ) : null}
      {/* W4-4 (H-314): Planungs- und Vergleichsjahr der Lebensdauer, Sätze vom Server. */}
      {!projectionsHidden && hasRealPaths && mc?.longevity?.lines?.length ? (
        <div data-testid="goals-longevity" className="mt-2 text-caption text-ink-muted">
          {(mc?.longevity?.lines ?? []).map((line) => (
            <p key={line}>{line}</p>
          ))}
        </div>
      ) : null}
      {/* A-9 (H-283): Steuerbasis von Fächer und Zielerreichung, Text vom Server. */}
      {!projectionsHidden && mc?.tax_disclosure ? (
        <p data-testid="goals-tax-disclosure" className="mt-2 text-caption text-ink-muted">
          <span className="font-semibold text-ink">Steuerbasis:</span> {mc.tax_disclosure}
        </p>
      ) : null}
      {/* R-00c (H-307 Q2): Kostenbasis von Fächer und Zielerreichung, Text vom Server. */}
      {!projectionsHidden && mc?.cost_disclosure ? (
        <p
          data-testid="goals-cost-disclosure"
          data-cost-basis-status={mc.cost_basis_status ?? ''}
          data-reason-code={mc.cost_basis_reason_code ?? ''}
          className="mt-2 text-caption text-ink-muted"
        >
          {mc.cost_disclosure}
        </p>
      ) : null}
      {/* H-316: Vergleich IST gegen SOLL nur mit Satz zur Gleichwertigkeit (Server). */}
      {!projectionsHidden && mc?.comparison_label ? (
        <p
          data-testid="goals-comparison-label"
          data-equivalent={mc.comparison_equivalent ? '1' : '0'}
          className="mt-1 text-caption text-ink-muted"
        >
          {mc.comparison_label}
        </p>
      ) : null}

      {goals.length === 0 ? (
        <p className="mt-section italic text-caption text-ink-subtle">
          Keine Ziele erfasst.
        </p>
      ) : (
        <section className="mt-section">
          <h2 className="font-serif text-h2 text-ink">Ziele</h2>
          <table className="mt-3 w-full text-caption">
            <thead>
              <tr className="border-b border-rule">
                <SortableTh column="label" sortConfig={sortConfig} onSort={handleSort}>Ziel</SortableTh>
                <SortableTh column="type" sortConfig={sortConfig} onSort={handleSort}>Typ</SortableTh>
                <SortableTh column="target" sortConfig={sortConfig} onSort={handleSort} align="right">Zielwert</SortableTh>
                <SortableTh column="status" sortConfig={sortConfig} onSort={handleSort}>Status</SortableTh>
                <SortableTh column="probability" sortConfig={sortConfig} onSort={handleSort} align="right" title={SUCCESS_PROBABILITY_TOOLTIP}>Erfolgs-Wkt.</SortableTh>
                <th className="pb-3 pl-4 text-right font-medium uppercase tracking-widest text-micro text-ink-subtle">
                  {SHORTFALL_LABEL}
                </th>
              </tr>
            </thead>
            <tbody>
              {sortedGoals.map((g) => (
                <GoalRow key={g.goal_id || g.label} g={g} />
              ))}
            </tbody>
          </table>
          <p className="mt-3 text-caption text-ink-muted" data-testid="goals-scope-note">
            <span className="font-semibold text-ink">Erfolgswahrscheinlichkeit (Erfolgs-Wkt.):</span>{' '}
            {SUCCESS_PROBABILITY_TOOLTIP}. Auf jedem simulierten Verlauf werden
            die Ziele in der festgelegten Rangfolge finanziert (Rang 1 zuerst).
            Ein Ziel gilt als erreicht, wenn es nach allen höher priorisierten
            Zielen vollständig finanziert ist.
          </p>
          {data.shortfall_note ? (
            <p className="mt-2 text-caption text-ink-muted" data-testid="goals-shortfall-note">
              {data.shortfall_note}
            </p>
          ) : null}
          <GoalEvaluationNotes goals={goals} />
          {data.target_allocation_stale ? null : <FailureCauses goals={goals} />}
        </section>
      )}
    </ReportPage>
  );
}

// UX-1 (Befund 8): eine Primärkennzahl mit derselben Definition wie im
// Monolithen (ares.html, GOAL_SUCCESS_PROBABILITY_TOOLTIP).
const SUCCESS_PROBABILITY_TOOLTIP =
  'Anteil der simulierten Verläufe, in denen das Ziel vollständig erreicht wird';

// R-00d (H-307 Q4): Etikett wie core/goal_metric_contract.GOAL_SHORTFALL_LABEL.
// R-00d (CIO 24.12.): Kopfkennzahlen wie core/goal_metric_contract (alle Kanaele gleich).
const WEIGHTED_SUCCESS_LABEL = 'Erfolgswahrscheinlichkeit je Ziel (gewichtet)';
const WEIGHTED_SUCCESS_NOTE =
  'Nach Zielgewicht gemittelte Erfolgswahrscheinlichkeit der einzelnen Ziele; kein Mass für den Erfolg des ganzen Plans.';
const PLAN_SOLVENCY_LABEL = 'Plan-Solvenz (alle Ziele gemeinsam)';
const PLAN_SOLVENCY_NOTE = 'Anteil der simulierten Verläufe, in denen alle Ziele gemeinsam finanziert sind.';
const SHORTFALL_LABEL = 'Fehlbetrag im ungünstigen Szenario (P25)';

/** Gespeicherter Fehlbetrag: nicht bewertet nie 0, ohne Snapshot «nicht verfügbar». */
/** Offen-P2-1: «CHF 180'000 heutige Kaufkraft (CHF 196'820 bei Fälligkeit)»,
 * Spiegel von core/customer_terms.goal_value_text; Bezeichnungen vom Server. */
function goalValueText(g: GoalEntry, currency: string | null): string {
  const today = g.target_today_rappen != null ? formatChfRappen(g.target_today_rappen, { currency }) : null;
  const due = g.target_due_rappen != null ? formatChfRappen(g.target_due_rappen, { currency }) : null;
  const todayLabel = g.target_value_today_label ?? '';
  const dueLabel = g.target_value_due_label ?? '';
  if (today && due) return `${today} ${todayLabel} (${due} ${dueLabel})`;
  if (due) return `${due} ${dueLabel}`;
  if (today) return `${today} ${todayLabel}`;
  return '—';
}

function shortfallText(entry: GoalEntry['goal_shortfall']): string {
  if (!entry) return 'nicht verfügbar';
  if (entry.evaluation_status !== 'evaluated' || entry.shortfall_p25_rappen == null || !entry.currency) {
    // H-318c: Renditeziel ohne Betrag hat keinen Fehlbetrag (wie core/goal_metric_contract).
    return entry.not_evaluated_reason === 'no_amount_target' ? 'entfällt (kein Betrag)' : 'nicht bewertet';
  }
  const amount = formatChfRappen(entry.shortfall_p25_rappen, { currency: entry.currency });
  // H-310c (7.1): Zahlungsstrom = Summe aller fehlenden Zahlungen (wie core/goal_metric_contract).
  return entry.reference_kind === 'payment_stream_total_nominal' ? `${amount} (Summe)` : amount;
}

// ---------------------------------------------------------------------------
// Sprint U-48: SortableTh — klickbarer Header mit Sort-Indicator
// ---------------------------------------------------------------------------

function SortableTh({
  children,
  column,
  sortConfig,
  onSort,
  align = 'left',
  title,
}: {
  children: React.ReactNode;
  column: SortColumn;
  sortConfig: SortConfig | null;
  onSort: (column: SortColumn) => void;
  align?: 'left' | 'right';
  title?: string;
}) {
  const isActive = sortConfig?.column === column;
  const indicator = isActive
    ? (sortConfig.direction === 'asc' ? ' ▲' : ' ▼')
    : '';
  return (
    <th
      title={title}
      className={[
        'pb-3 font-medium uppercase tracking-widest text-micro text-ink-subtle',
        align === 'right' ? 'pr-0 text-right' : 'pr-4 text-left',
      ].join(' ')}
    >
      <button
        type="button"
        data-testid={`goals-sort-${column}`}
        onClick={() => onSort(column)}
        className={[
          'inline-flex items-baseline',
          align === 'right' ? 'flex-row-reverse' : '',
          'cursor-pointer hover:text-ink focus:outline-none focus:underline',
          isActive ? 'text-ink' : '',
        ].join(' ')}
        aria-sort={
          isActive
            ? (sortConfig.direction === 'asc' ? 'ascending' : 'descending')
            : 'none'
        }
      >
        <span>{children}</span>
        <span className="ml-1 text-[10px]">{indicator}</span>
      </button>
    </th>
  );
}

// ---------------------------------------------------------------------------

// MC-CONTEXT-001 (Codex-Closure-Review PR #663): null = nicht verfuegbar
// ("—"), nie eine gemessene 0 %. Bei ausgeblendetem Projection-Gate ersetzt
// der gemeinsame Gate-Hinweis die Beschreibung.
function AchievementScoreKpi({
  scoreBps,
  hiddenHint,
}: {
  scoreBps: number | null | undefined;
  hiddenHint: string | null;
}) {
  const display = formatBpsAsProbability(scoreBps);
  return (
    <section className="border-l-4 border-accent bg-canvas-subtle px-6 py-5">
      <p className="text-micro uppercase tracking-widest text-ink-subtle">{WEIGHTED_SUCCESS_LABEL}</p>
      <p className="mt-2 font-serif text-display text-ink" data-testid="achievement-score-value">
        {display}
      </p>
      <p className="mt-1 text-caption text-ink-muted" data-testid="achievement-score-note">
        {hiddenHint ?? WEIGHTED_SUCCESS_NOTE}
      </p>
    </section>
  );
}

/**
 * GOAL-ACHIEVABILITY-ATTRIBUTION-001: der gemeinsame Planwert erscheint genau
 * einmal und klar beschriftet — nie als Zielzeile. R-00d: gleich gross wie
 * die gewichtete Erfolgswahrscheinlichkeit, daneben.
 */
function PlanSolvencyKpi({ plan }: { plan: GoalBasedInvestingData['plan_solvency'] }) {
  if (!plan) return null;
  return (
    <section
      className="border-l-4 border-accent bg-canvas-subtle px-6 py-5"
      data-testid="plan-solvency-kpi"
    >
      <p className="text-micro uppercase tracking-widest text-ink-subtle">
        {plan.label || PLAN_SOLVENCY_LABEL}
      </p>
      <p className="mt-2 font-serif text-display text-ink" data-testid="plan-solvency-value">
        {formatBpsAsProbability(plan.probability_bps)}
      </p>
      <p className="mt-1 text-caption text-ink-muted">{PLAN_SOLVENCY_NOTE}</p>
    </section>
  );
}

function GoalRow({ g }: { g: GoalEntry }) {
  const currency = useReportCurrency(); // N-894-10
  const legacy = g.evaluation_scope === 'legacy_aggregate_unknown';
  return (
    <tr className="border-b border-rule last:border-b-0">
      <td className="py-4 pr-4 align-top font-semibold text-ink">
        {g.label || '—'}
      </td>
      <td className="py-4 pr-4 align-top text-ink-muted">{g.goal_type || '—'}</td>
      <td className="py-4 pr-4 text-right align-top font-mono text-ink">
        {/* PB-03: Renditeziel/Maximierung haben keinen Rappen-Zielwert (Backend 0)
            → "CHF 0" wäre irreführend; dann "—". */}
        {/* Offen-P2-1 (CIO 31.12.): beide Werte mit den Server-Bezeichnungen
            (core/customer_terms.goal_value_text), sonst wie bisher. */}
        {g.target_today_rappen != null || g.target_due_rappen != null
          ? goalValueText(g, currency)
          : g.target_amount_rappen
          ? formatChfRappen(g.target_amount_rappen, { currency })
          : g.target_return_bps != null
            ? `${formatBpsAsPct(g.target_return_bps, { decimals: 2 })} p.a.` // H-318c: Zielrendite statt «—»
            : '—'}
        {/* H-311 WM-17: Wertbasis wie gerechnet (nominal/real). */}
        {g.target_today_rappen == null && g.target_due_rappen == null && g.target_amount_rappen && g.target_value_mode === 'real' ? ' real' : ''}
      </td>
      <td className="py-4 pr-4 align-top">
        {legacy ? (
          // Altbewertung: gemeinsamer Planwert, keine Ampel.
          <AmpelPill status="nicht_beurteilbar" label="Altbewertung" />
        ) : (
          <GoalStatusPill goal={g} />
        )}
      </td>
      <td className="py-4 text-right align-top font-mono text-ink">
        {/* H301-02: ausserhalb Horizont = nicht bewertet, nie 0 %. */}
        {/* H-311 WM-19: ganze Prozent (Simulationsgenauigkeit), nur Anzeige. */}
        {g.outside_simulation_horizon ? 'nicht bewertet' : formatBpsAsProbability(g.probability_bps)}
      </td>
      <td className="py-4 pl-4 text-right align-top font-mono text-ink" data-testid="goal-shortfall">
        {shortfallText(g.goal_shortfall)}
      </td>
    </tr>
  );
}

/**
 * P5c / N-930-01 (CTO 2026-11-21): Wort und Ton kommen nur aus dem M-3-Status
 * des Servers (core/goal_metric_contract.GOAL_STATUS_DISPLAY); ohne ihn
 * "nicht bewertbar" (fail-closed). Hier steht keine eigene Statustabelle.
 */
const TONE_TO_AMPEL: Record<string, 'gruen' | 'gelb' | 'rot' | 'nicht_beurteilbar'> = {
  good: 'gruen',
  warn: 'gelb',
  bad: 'rot',
  neutral: 'nicht_beurteilbar',
};

function GoalStatusPill({ goal }: { goal: GoalEntry }) {
  const known = Boolean(goal.status && goal.status_label && goal.status_tone);
  const ampel = known ? TONE_TO_AMPEL[goal.status_tone ?? ''] ?? 'nicht_beurteilbar' : 'nicht_beurteilbar';
  return <AmpelPill status={ampel} label={known ? (goal.status_label as string) : 'nicht bewertbar'} />;
}

/**
 * GOAL-FAILURE-DISTRIBUTION-REPORT-001: verfehlte Verläufe je Ziel nach dem
 * ersten eingetretenen Ereignis (Engine v10). Beschreibend, keine
 * Kausalaussage. Ziele ohne Verteilung (Altbestand, `null`) oder ohne
 * verfehlte Verläufe (`[]`) erscheinen nicht; ohne solche Ziele kein Block.
 */
const FAILURE_CAUSE_INTRO =
  'In den simulierten Verläufen, in denen das Ziel verfehlt wird, tritt zuerst ein';
const FAILURE_CAUSE_NOTE =
  'Anteile der verfehlten Verläufe nach dem ersten eingetretenen Ereignis; ' +
  'beschreibt den Verlauf, keine Ursache im engeren Sinn.';

/**
 * A-7 Auflage (Codex H-291, #1050): Hinweis zur Bewertungsbasis je Ziel im
 * Bericht (nicht nur im Payload), z. B. Ausgabenziel mit Bezug Gesamtvermögen.
 */
function GoalEvaluationNotes({ goals }: { goals: GoalEntry[] }) {
  const rows = goals.filter((g) => typeof g.evaluation_note === 'string' && g.evaluation_note.trim());
  if (rows.length === 0) return null;
  return (
    <ul className="mt-3 space-y-1 text-caption text-ink-muted" data-testid="goal-evaluation-notes">
      {rows.map((g) => (
        <li key={g.goal_id || g.label} data-testid={`goal-evaluation-note-${g.goal_id}`}>
          <span className="font-semibold text-ink">{g.label || 'Ziel'}:</span> {g.evaluation_note}
        </li>
      ))}
    </ul>
  );
}

function FailureCauses({ goals }: { goals: GoalEntry[] }) {
  const rows = goals.filter(
    (g) => Array.isArray(g.failure_cause_summary) && g.failure_cause_summary.length > 0,
  );
  if (rows.length === 0) return null;
  return (
    <div className="mt-4" data-testid="goal-failure-causes">
      <h3 className="font-semibold text-caption text-ink">
        Verfehlte Verläufe nach erstem Ereignis
      </h3>
      <ul className="mt-2 space-y-1 text-caption text-ink">
        {rows.map((g) => (
          <li key={g.goal_id || g.label} data-testid={`goal-failure-causes-${g.goal_id}`}>
            <span className="font-semibold">{g.label || 'Ziel'}:</span>{' '}
            {FAILURE_CAUSE_INTRO}:{' '}
            {(g.failure_cause_summary ?? [])
              .map((c) => `${c.label} (${formatBpsAsPct(c.share_bps, { decimals: 0 })})`)
              .join('; ')}
            .
          </li>
        ))}
      </ul>
      <p className="mt-2 text-caption text-ink-muted">{FAILURE_CAUSE_NOTE}</p>
    </div>
  );
}

function McPathsHint({ data }: { data: GoalBasedInvestingData }) {
  const mc = data.monte_carlo_paths;
  if (!mc || !mc.data_pending) return null;
  return (
    <p className="mt-section text-caption text-ink-muted">
      <span className="font-semibold text-ink">Monte-Carlo-Pfade:</span>{' '}
      {mc.note || 'In Vorbereitung.'}
    </p>
  );
}

