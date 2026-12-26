/**
 * W4-4 (H-314) + Integrationsbefund 3 (#1169): Reporting zeigt den Horizont-
 * Satz und die Lebensdauer-Zeilen wortgleich vom Server (keine Rechnung im
 * Browser); die Fächer-Achse endet mit dem Endjahr des Satzes und hat
 * regelmässige Marken (H-321).
 */
import { render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { describe, expect, it, vi } from 'vitest';

vi.mock('@/api/useUserRole', () => ({
  useUserRole: () => ({ role: 'advisor', canEdit: false, loading: false, error: null }),
}));

import { MonteCarloPathsChart } from '@/components/MonteCarloPathsChart';
import { makeGoalsWithPaths } from '@/test/fixtures';

import { Goals } from './Goals';

describe('Lebensdauer im Reporting', () => {
  it('zeigt Horizont-Satz und beide Jahre unverändert', () => {
    const data = makeGoalsWithPaths();
    const lines = [
      'Planungshorizont: bis Ende 2070 (Median). Bei 44 von 100 Paaren Ihres Alters und Geschlechts erlebt nach der verwendeten Sterbetafel mindestens eine Person ihren Geburtstag im Jahr 2070.',
      'Zum Vergleich (80-%-Wert nach Sterbetafel): bis Ende 2074. Bei 18 von 100 Paaren Ihres Alters und Geschlechts erlebt nach der verwendeten Sterbetafel mindestens eine Person ihren Geburtstag im Jahr 2074.',
      'Wahrscheinlichkeit, dass das Vermögen der Anlagestrategie bis Ende 2074 aufgebraucht ist: mindestens 77 % (die Simulation reicht bis Ende 2070; mit dem Planungsstandard 80-%-Wert wird der Wert berechnet).',
    ];
    // H-325 N7: Beraterzeilen (Herkunft des Planungsstandards) nie im Kundenkanal.
    const advisor_lines = ['Herkunft des Planungsstandards: Standard (keine Firmeneinstellung).'];
    const sentence = 'Prognosehorizont bis Ende 2040 (15 Kalenderjahre 2026–2040), hergeleitet aus der Lebenserwartung.';
    data.monte_carlo_paths = { ...data.monte_carlo_paths!, horizon_note: sentence, longevity: { lines, limit_lines: [], advisor_lines } };
    render(<MemoryRouter><Goals data={data} /></MemoryRouter>);
    expect(screen.getByTestId('goals-horizon-note')).toHaveTextContent(sentence);
    const box = screen.getByTestId('goals-longevity');
    expect(Array.from(box.querySelectorAll('p')).map((p) => p.textContent)).toEqual(lines);
    expect(box).not.toHaveTextContent('Firmeneinstellung');
  });

  it('Fächer-Achse: Marken und Jahre vom Server, erste Marke «heute» (H-321 P1-1/P2-3, H-325 N4)', () => {
    const time_axis = Array.from({ length: 50 }, (_, i) => `${2026 + i}`);
    const axis_year_labels = time_axis.map((y, i) => (i === 0 ? y : String(Number(y) - 1)));
    const series = time_axis.map((_, t) => 100_000_00 + 1000 * t);
    const { container } = render(
      <MonteCarloPathsChart
        paths={{
          data_pending: false, time_axis, axis_year_labels, axis_tick_indices: [0, 5, 15, 25, 35, 45, 49],
          p5: series, p10: series, p25: series, p50: series, p75: series, p90: series,
          n_paths: 10, seed: 1, horizon_years: 49, initial_wealth_rappen: series[0], amount_currency: 'CHF',
        }}
        goals={[]}
      />,
    );
    const years = Array.from(container.querySelectorAll('text'))
      .map((t) => t.textContent ?? '')
      .filter((t) => /^(20\d\d|heute)$/.test(t));
    expect(years).toEqual(['heute', '2030', '2040', '2050', '2060', '2070', '2074']);
  });

  it('ohne Serverzeilen kein Block', () => {
    render(<MemoryRouter><Goals data={makeGoalsWithPaths()} /></MemoryRouter>);
    expect(screen.queryByTestId('goals-longevity')).toBeNull();
  });
});
