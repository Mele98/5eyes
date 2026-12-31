/**
 * Sprint U-12 (Roadmap-Punkt 12): Goal-Klassifikation gegen
 * Monte-Carlo-Pfade. Reine Funktion, kein React, separat getestet.
 *
 * P5c / N-930-01 (CTO 2026-11-21): Das Ergebnis bestimmt nur noch die Lage
 * der Ziel-Marker (t_index). Der Klassifikations-Status wird nirgends mehr
 * angezeigt; sichtbarer Zielstatus ist allein der M-3-Status vom Server.
 *
 * Entscheidet pro Goal, ob das Ziel nach den p5/p50/p75-Pfaden im
 * `target_date`-Jahr erreichbar ist.
 *
 * Konvention
 * ----------
 * - target_date ISO YYYY-MM-DD; wir matchen aufs Jahr (4-Stellen-Prefix)
 * - time_axis ist Liste von Jahres-Strings (z.B. "2026", "2027", ...)
 * - Wenn Goal-Jahr < time_axis[0]: 'past' (Ziel war in der Vergangenheit)
 * - Sonst Index = Goal-Jahr - Start-Jahr + 1 (Kalenderjahr-Bucket der Engine:
 *   Spalte t = Vermoegen am Ende des Kalenderjahres Start-Jahr + t - 1;
 *   GOAL-CALENDAR-HORIZON-PARITY-001, gleiche Spalte wie Solver und
 *   Haupt-Monte-Carlo, Spiegel von services/pdf/components/goal_classification.py)
 * - Liegt dieser Index hinter der letzten Spalte: 'beyond_horizon'
 *
 * Status
 * ------
 *   p50[t] >= target            -> 'erreichbar' (Median trifft Ziel)
 *   p75[t] >= target > p50[t]   -> 'knapp' (nur im Best-Case)
 *   p75[t] < target             -> 'nicht_erreichbar' (auch Best-Case verfehlt)
 */
import type { GoalEntry, MonteCarloPaths } from '@/api/types';

export type GoalAchievabilityStatus =
  | 'erreichbar'
  | 'knapp'
  | 'nicht_erreichbar'
  | 'past'
  | 'beyond_horizon'
  | 'unknown';

export interface GoalClassification {
  goal_id: string;
  status: GoalAchievabilityStatus;
  /** Index in time_axis (null wenn past / beyond_horizon / unknown) */
  t_index: number | null;
  /** p5/p50/p75 Werte am Goal-Jahr (null wenn nicht verfuegbar) */
  p5_at_target: number | null;
  p50_at_target: number | null;
  p75_at_target: number | null;
}

/**
 * Liefert eine Klassifikation pro Goal.
 *
 * Defensive Asserts:
 * - Wenn `mc.data_pending` -> alle Goals = 'unknown'
 * - Wenn p5/p50/p75 Laengen nicht uebereinstimmen -> alle = 'unknown'
 *   (sichert UI gegen mal-aligned Backend-Daten)
 * - Wenn target_amount_rappen <= 0 -> 'unknown' (kein numerisches Ziel)
 */
export function classifyGoals(
  goals: GoalEntry[],
  mc: MonteCarloPaths | undefined | null,
): GoalClassification[] {
  if (!mc || mc.data_pending) {
    return goals.map((g) => _unknown(g.goal_id));
  }
  const time_axis = mc.time_axis ?? [];
  const p5 = mc.p5 ?? [];
  const p50 = mc.p50 ?? [];
  const p75 = mc.p75 ?? [];

  if (
    time_axis.length === 0 ||
    p5.length !== time_axis.length ||
    p50.length !== time_axis.length ||
    p75.length !== time_axis.length
  ) {
    return goals.map((g) => _unknown(g.goal_id));
  }

  const startYear = Number.parseInt(time_axis[0] ?? '0', 10);
  const endYear = Number.parseInt(time_axis[time_axis.length - 1] ?? '0', 10);
  if (!Number.isFinite(startYear) || !Number.isFinite(endYear)) {
    return goals.map((g) => _unknown(g.goal_id));
  }

  return goals.map((g) => {
    const targetYear = _parseYear(g.target_date);
    const targetAmount = g.target_amount_rappen;

    if (!Number.isFinite(targetYear) || targetAmount <= 0) {
      return _unknown(g.goal_id);
    }
    if (targetYear < startYear) {
      return { ..._unknown(g.goal_id), status: 'past' };
    }
    const t = targetYear - startYear + 1;
    if (targetYear > endYear || t > time_axis.length - 1) {
      return { ..._unknown(g.goal_id), status: 'beyond_horizon' };
    }
    const p5v = p5[t];
    const p50v = p50[t];
    const p75v = p75[t];

    if (p5v === undefined || p50v === undefined || p75v === undefined) {
      return _unknown(g.goal_id);
    }

    let status: GoalAchievabilityStatus;
    if (p50v >= targetAmount) {
      status = 'erreichbar';
    } else if (p75v >= targetAmount) {
      status = 'knapp';
    } else {
      status = 'nicht_erreichbar';
    }

    return {
      goal_id: g.goal_id,
      status,
      t_index: t,
      p5_at_target: p5v,
      p50_at_target: p50v,
      p75_at_target: p75v,
    };
  });
}

function _unknown(goal_id: string): GoalClassification {
  return {
    goal_id,
    status: 'unknown',
    t_index: null,
    p5_at_target: null,
    p50_at_target: null,
    p75_at_target: null,
  };
}

function _parseYear(targetDate: string): number {
  if (!targetDate) return NaN;
  const m = targetDate.match(/^(\d{4})/);
  return m ? Number.parseInt(m[1] ?? '0', 10) : NaN;
}

/**
 * P3-3 (CIO 31.12.): Spalten der ersten und letzten Zahlung eines
 * Zahlungsstroms (Server-Feld `payment_span_years`), auf den Horizont
 * begrenzt; null ohne Strom oder ausserhalb. Spiegel von
 * services/pdf/components/mc_paths_chart.goal_span_indices.
 */
export function goalSpanIndices(
  goal: GoalEntry,
  time_axis: string[],
): { first: number; last: number } | null {
  const span = goal.payment_span_years;
  if (!Array.isArray(span) || span.length !== 2 || time_axis.length < 2) return null;
  const [a, b] = span;
  const start = Number.parseInt(String(time_axis[0] ?? ''), 10);
  if (!Number.isInteger(a) || !Number.isInteger(b) || a > b || !Number.isFinite(start)) return null;
  const first = a - start + 1;
  const last = b - start + 1;
  if (last < 1 || first > time_axis.length - 1) return null;
  return { first: Math.max(1, first), last: Math.min(time_axis.length - 1, last) };
}

/** Ueberlappende Zahlungsstroeme je in eigener Bahn (wie Bericht-PDF), in
 * der Reihenfolge der ersten Zahlung. goal_id -> Bahn 0, 1, ... */
export function goalSpanLanes(goals: GoalEntry[], time_axis: string[]): Record<string, number> {
  const spans = goals
    .map((g) => ({ id: g.goal_id, span: goalSpanIndices(g, time_axis) }))
    .filter((e): e is { id: string; span: { first: number; last: number } } => e.span !== null)
    .sort((a, b) => a.span.first - b.span.first);
  const placed: { first: number; last: number; lane: number }[] = [];
  const out: Record<string, number> = {};
  for (const e of spans) {
    const busy = placed.filter((p) => p.first <= e.span.last && e.span.first <= p.last).map((p) => p.lane);
    let lane = 0;
    while (busy.includes(lane)) lane += 1;
    out[e.id] = lane;
    placed.push({ ...e.span, lane });
  }
  return out;
}
