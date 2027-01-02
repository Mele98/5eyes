/**
 * zielwk2 (CIO 01.01.2027, Punkt 7): die Lage der Ziel-Marker kommt vom
 * Server (`fan_t_index`, `payment_span_mark`); das Frontend rechnet keine
 * eigene Formel. Die Spaltenregeln selbst (Kalenderjahr-Bucket, vergangen,
 * jenseits des Horizonts, ohne Betrag) prueft das Backend
 * (services/pdf/components/goal_classification.classify_goals,
 * tests/test_zielwk2_goal_display_contract.py).
 */
import { describe, expect, it } from 'vitest';

import type { GoalEntry } from '@/api/types';
import { classifyGoals, goalSpanIndices, goalSpanLanes } from './goalClassification';

function makeGoal(overrides: Partial<GoalEntry> = {}): GoalEntry {
  return {
    goal_id: 'g1',
    label: 'Pension',
    goal_type: 'Vermoegen',
    target_amount_rappen: 3_000_000_00,
    target_date: '2035-01-01',
    hardness: 'Primaer',
    probability_bps: null,
    status: '',
    outside_simulation_horizon: false,
    evaluation_scope: 'priority_funded',
    funding_rank: null,
    failure_event_id: null,
    ...overrides,
  };
}

describe('classifyGoals — Spalte vom Server', () => {
  it('uebernimmt fan_t_index unveraendert', () => {
    const out = classifyGoals([makeGoal({ goal_id: 'a', fan_t_index: 9 }), makeGoal({ goal_id: 'b', fan_t_index: 1 })]);
    expect(out).toEqual([
      { goal_id: 'a', t_index: 9 },
      { goal_id: 'b', t_index: 1 },
    ]);
  });

  it('ohne Server-Spalte kein Marker (null), nie aus dem Zieldatum geschaetzt', () => {
    const out = classifyGoals([
      makeGoal({ goal_id: 'a', fan_t_index: null }),
      makeGoal({ goal_id: 'b', target_date: '2030-01-01' }),
    ]);
    expect(out.map((c) => c.t_index)).toEqual([null, null]);
  });
});

describe('Zeitmarke eines Zahlungsstroms — vom Server', () => {
  it('goalSpanIndices liest payment_span_mark', () => {
    const goal = makeGoal({ payment_span_years: [2033, 2042], payment_span_mark: { first: 7, last: 16, lane: 1 } });
    expect(goalSpanIndices(goal)).toEqual({ first: 7, last: 16 });
    expect(goalSpanIndices(makeGoal({ payment_span_years: [2033, 2042] }))).toBeNull();
  });

  it('goalSpanLanes liest die Bahn je Strom', () => {
    const goals = [
      makeGoal({ goal_id: 'c', payment_span_mark: { first: 7, last: 16, lane: 1 } }),
      makeGoal({ goal_id: 'e', payment_span_mark: { first: 4, last: 13, lane: 0 } }),
      makeGoal({ goal_id: 'x' }),
    ];
    expect(goalSpanLanes(goals)).toEqual({ c: 1, e: 0 });
  });
});
