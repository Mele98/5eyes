/**
 * mcq2 (CIO 01.01.2027, A1212 A1/A2/P25): das Reporting zeigt dieselben
 * Saetze wie das Bericht-PDF (Neuberechnung, Genauigkeit je Quelle) und den
 * auf die Genauigkeit gerundeten Fehlbetrag -- 0 bleibt 0.
 */
import { render, screen, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { describe, expect, it, vi } from 'vitest';

vi.mock('@/api/useUserRole', () => ({
  useUserRole: () => ({ role: 'advisor', canEdit: false, loading: false, error: null }),
}));

import { makeGoalsWithPaths } from '@/test/fixtures';

import { Goals } from './Goals';

const GOAL_NOTE =
  "Zielwahrscheinlichkeiten, Zielstatus und Fehlbetrag: Nachbewertung der gewählten Strategie mit denselben 20'000 simulierten Verläufen, Wahrscheinlichkeiten auf etwa ± 0.7 Prozentpunkte genau (95-%-Band).";

describe('Genauigkeit je Quelle und gerundeter Fehlbetrag', () => {
  it('zeigt Neuberechnung, Faecher- und Zielgenauigkeit vom Server', () => {
    const data = makeGoalsWithPaths();
    data.monte_carlo_paths = {
      ...data.monte_carlo_paths!,
      version_note: 'Neu berechnet (Rechenstand v1): Zahlen können abweichen.',
      precision_note: "Fächer und Verzehr: gerechnet mit 20'000 simulierten Verläufen.",
      goal_precision_note: GOAL_NOTE,
    };
    render(<MemoryRouter><Goals data={data} /></MemoryRouter>);
    expect(screen.getByTestId('goals-version-note')).toHaveTextContent('Neu berechnet (Rechenstand v1)');
    expect(screen.getByTestId('goals-precision-note')).toHaveTextContent("20'000");
    expect(screen.getByTestId('goals-goal-precision-note')).toHaveTextContent('Nachbewertung');
  });

  it('druckt den Anzeigewert des Fehlbetrags, nie den Rohwert', () => {
    const data = makeGoalsWithPaths();
    const entry = {
      goal_id: 'g2', metric_id: 'shortfall_p25',
      metric_label: 'Fehlbetrag im ungünstigen Szenario (P25)', evaluation_status: 'evaluated' as const,
      not_evaluated_reason: null, shortfall_p25_rappen: 293_138_413, shortfall_p25_display_rappen: 295_000_000,
      currency: 'CHF', as_of: '2027-01-02', value_basis: 'nominal_at_due', value_basis_label: 'nominal',
      target_value_mode: 'nominal', cost_basis: {}, snapshot_version: 'goal-shortfall-snapshot/2',
      label: 'Haus-Umbau', source: 'reevaluation', success_probability_ppm: 550_000,
      reference_kind: 'goal_amount_nominal', reference_rappen: null,
    };
    data.goals = data.goals.map((g) => (g.goal_id === 'g2' ? { ...g, goal_shortfall: entry } : g));
    render(<MemoryRouter><Goals data={data} /></MemoryRouter>);
    const row = screen.getByText('Haus-Umbau').closest('tr') as HTMLElement;
    expect(row).toHaveTextContent("2'950'000");
    expect(row).not.toHaveTextContent("2'931'384");
    expect(within(row).queryByText(/^CHF 0$/)).toBeNull();
  });
});
