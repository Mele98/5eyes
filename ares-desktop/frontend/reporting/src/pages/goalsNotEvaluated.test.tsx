/**
 * H301-02 (Codex H-301, 22.12.2026): ein Ziel ausserhalb des simulierten
 * Horizonts ist "nicht bewertet" -- die Tabelle zeigt nie 0 % (oder 100 %)
 * als Ersatz.
 */
import { render, screen, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { describe, expect, it, vi } from 'vitest';

vi.mock('@/api/useUserRole', () => ({
  useUserRole: () => ({ role: 'advisor', canEdit: false, loading: false, error: null }),
}));

import { makeGoals } from '@/test/fixtures';

import { Goals } from './Goals';

describe('Ziel ausserhalb des Horizonts', () => {
  it('zeigt "nicht bewertet" statt einer Erfolgs-Wkt.', () => {
    const data = makeGoals();
    data.goals = data.goals.map((g, i) =>
      i === 0 ? { ...g, probability_bps: null, probability: null, outside_simulation_horizon: true, status: 'ausserhalb_horizont' } : g,
    );
    render(<MemoryRouter><Goals data={data} /></MemoryRouter>);
    const row = screen.getByText(data.goals[0].label).closest('tr') as HTMLElement;
    expect(within(row).getByText('nicht bewertet')).toBeInTheDocument();
    expect(row).not.toHaveTextContent('0 %');
    expect(row).not.toHaveTextContent('100 %');
  });
});
