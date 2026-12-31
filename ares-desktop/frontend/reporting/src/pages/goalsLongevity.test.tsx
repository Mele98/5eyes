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

// C-H333-01: Ränder der gezählten Verläufe (N = 1'000, Simulation bis Ende 2070,
// Vergleichsjahr 2074) -- wortgleich zu core/customer_terms (Python-Test liest
// diese Tabelle: tests/test_h333_w4_4c_review.py).
const DEPLETION_EDGE_LINES: Record<number, string[]> = {
  0: [
    'Wahrscheinlichkeit, dass das Vermögen der Anlagestrategie aufgebraucht ist, bis Ende 2070: 0 %.',
    "Bis Ende 2070 ist das Vermögen der Anlagestrategie in keinem der 1'000 simulierten Verläufe aufgebraucht; die Jahre danach bis Ende 2074 sind nicht simuliert; mit dem Planungsstandard 80-%-Wert reicht die Simulation bis Ende 2074.",
  ],
  1: [
    'Wahrscheinlichkeit, dass das Vermögen der Anlagestrategie aufgebraucht ist, bis Ende 2070: < 1 %.',
    "Bis Ende 2070 ist das Vermögen der Anlagestrategie in 1 von 1'000 simulierten Verläufen aufgebraucht; die Jahre danach bis Ende 2074 sind nicht simuliert; mit dem Planungsstandard 80-%-Wert reicht die Simulation bis Ende 2074.",
  ],
  750: [
    'Wahrscheinlichkeit, dass das Vermögen der Anlagestrategie aufgebraucht ist, bis Ende 2070: 75 %.',
    "Bis Ende 2070 ist das Vermögen der Anlagestrategie in 750 von 1'000 simulierten Verläufen aufgebraucht; die Jahre danach bis Ende 2074 sind nicht simuliert; mit dem Planungsstandard 80-%-Wert reicht die Simulation bis Ende 2074.",
  ],
  756: [
    'Wahrscheinlichkeit, dass das Vermögen der Anlagestrategie aufgebraucht ist, bis Ende 2070: 76 %.',
    "Bis Ende 2070 ist das Vermögen der Anlagestrategie in 756 von 1'000 simulierten Verläufen aufgebraucht; die Jahre danach bis Ende 2074 sind nicht simuliert; mit dem Planungsstandard 80-%-Wert reicht die Simulation bis Ende 2074.",
  ],
  996: [
    'Wahrscheinlichkeit, dass das Vermögen der Anlagestrategie aufgebraucht ist, bis Ende 2070: > 99 %.',
    "Bis Ende 2070 ist das Vermögen der Anlagestrategie in 996 von 1'000 simulierten Verläufen aufgebraucht; die Jahre danach bis Ende 2074 sind nicht simuliert; mit dem Planungsstandard 80-%-Wert reicht die Simulation bis Ende 2074.",
  ],
  1000: [
    'Wahrscheinlichkeit, dass das Vermögen der Anlagestrategie aufgebraucht ist, bis Ende 2070: 100 %.',
    "Bis Ende 2070 ist das Vermögen der Anlagestrategie in allen 1'000 simulierten Verläufen aufgebraucht; die Jahre danach bis Ende 2074 sind nicht simuliert; mit dem Planungsstandard 80-%-Wert reicht die Simulation bis Ende 2074.",
  ],
};

describe('Lebensdauer im Reporting', () => {
  it.each([0, 1, 750, 756, 996, 1000])('Ränder: %i von 1000 Verläufen wortgleich, nie «mindestens» (C-H333-01)', (k) => {
    const data = makeGoalsWithPaths();
    const lines = DEPLETION_EDGE_LINES[k];
    data.monte_carlo_paths = { ...data.monte_carlo_paths!, longevity: { lines, limit_lines: [] } };
    render(<MemoryRouter><Goals data={data} /></MemoryRouter>);
    const box = screen.getByTestId('goals-longevity');
    expect(Array.from(box.querySelectorAll('p')).map((p) => p.textContent)).toEqual(lines);
    expect(box).not.toHaveTextContent('mindestens');
  });

  it('zeigt Horizont-Satz und beide Jahre unverändert', () => {
    const data = makeGoalsWithPaths();
    const lines = [
      'Planungshorizont: bis Ende 2070 (Median). Bei 44 von 100 Paaren Ihres Alters und Geschlechts erlebt nach der verwendeten Sterbetafel mindestens eine Person im Jahr 2070 noch ihren Geburtstag (94 bzw. 92 Jahre).',
      'Zum Vergleich (80-%-Wert nach Sterbetafel): bis Ende 2074. Bei 18 von 100 Paaren Ihres Alters und Geschlechts erlebt nach der verwendeten Sterbetafel mindestens eine Person im Jahr 2074 noch ihren Geburtstag (98 bzw. 96 Jahre).',
      ...DEPLETION_EDGE_LINES[756],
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
