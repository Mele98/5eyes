/**
 * W4-4 (H-314) + Integrationsbefund 3 (#1169): Reporting zeigt den Horizont-
 * Satz und die Lebensdauer-Zeilen wortgleich vom Server (keine Rechnung im
 * Browser); die Fächer-Achse endet mit dem Endjahr des Satzes.
 */
import { render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { describe, expect, it, vi } from 'vitest';

vi.mock('@/api/useUserRole', () => ({
  useUserRole: () => ({ role: 'advisor', canEdit: false, loading: false, error: null }),
}));

import { makeGoalsWithPaths } from '@/test/fixtures';

import { Goals } from './Goals';

describe('Lebensdauer im Reporting', () => {
  it('zeigt Horizont-Satz und beide Jahre unverändert', () => {
    const data = makeGoalsWithPaths();
    const lines = [
      'Planungshorizont: bis Ende 2074 (80-%-Wert). Bei etwa 20 von 100 Paaren Ihres Alters lebt nach der verwendeten Sterbetafel mindestens eine Person länger.',
      'Zum Vergleich (Median nach Sterbetafel): bis Ende 2070. Bei etwa 50 von 100 Paaren Ihres Alters lebt nach der verwendeten Sterbetafel mindestens eine Person länger.',
    ];
    const sentence = 'Prognosehorizont bis Ende 2040 (15 Kalenderjahre 2026–2040), hergeleitet aus der Lebenserwartung.';
    data.monte_carlo_paths = { ...data.monte_carlo_paths!, horizon_note: sentence, longevity: { lines, limit_lines: [] } };
    render(<MemoryRouter><Goals data={data} /></MemoryRouter>);
    expect(screen.getByTestId('goals-horizon-note')).toHaveTextContent(sentence);
    const box = screen.getByTestId('goals-longevity');
    expect(Array.from(box.querySelectorAll('p')).map((p) => p.textContent)).toEqual(lines);
  });

  it('ohne Serverzeilen kein Block', () => {
    render(<MemoryRouter><Goals data={makeGoalsWithPaths()} /></MemoryRouter>);
    expect(screen.queryByTestId('goals-longevity')).toBeNull();
  });
});
