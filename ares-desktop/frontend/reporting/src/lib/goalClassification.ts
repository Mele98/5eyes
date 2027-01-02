/**
 * zielwk2 (CIO 01.01.2027, Punkt 7): Lage der Ziel-Marker im Faecher -- vom
 * Server, keine eigene Formel. Spalte des Markers: `fan_t_index`
 * (services/pdf/components/goal_classification.classify_goals, dieselbe
 * Spalte wie im Bericht-PDF); Zahlungsstrom: `payment_span_mark`
 * (services/pdf/components/mc_paths_chart.goal_span_marks).
 *
 * P5c / N-930-01: sichtbarer Zielstatus ist allein der M-3-Status vom Server;
 * die Lage erzeugt keinen Status.
 */
import type { GoalEntry } from '@/api/types';

export interface GoalClassification {
  goal_id: string;
  /** Spalte in time_axis (null: ausserhalb, vergangen oder ohne Betrag) */
  t_index: number | null;
}

/** Lage je Ziel aus der Payload. */
export function classifyGoals(goals: GoalEntry[]): GoalClassification[] {
  return goals.map((g) => ({
    goal_id: g.goal_id,
    t_index: typeof g.fan_t_index === 'number' ? g.fan_t_index : null,
  }));
}

/**
 * P3-3 / zielwk2 (CIO 7): Spalten der ersten und letzten Zahlung eines
 * Zahlungsstroms -- vom Server (`payment_span_mark`, aus
 * services/pdf/components/mc_paths_chart.goal_span_marks); keine eigene Formel.
 */
export function goalSpanIndices(goal: GoalEntry): { first: number; last: number } | null {
  const mark = goal.payment_span_mark;
  return mark ? { first: mark.first, last: mark.last } : null;
}

/** Bahn je Zahlungsstrom (ueberlappende Stroeme je eigene Bahn), vom Server. */
export function goalSpanLanes(goals: GoalEntry[]): Record<string, number> {
  const out: Record<string, number> = {};
  for (const g of goals) {
    if (g.payment_span_mark) out[g.goal_id] = g.payment_span_mark.lane;
  }
  return out;
}
