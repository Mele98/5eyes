/**
 * H-314 W4-2 Auftrag (Punkt 5, vvfee H-315/H-316): der Satz zum Vergleich IST
 * gegen SOLL (Gebühr je Seite) steht wörtlich vom Server im Reporting, nur
 * wenn Prognosen sichtbar sind. Die Literale unten sind die Servertexte
 * (core/fee_agreement.py); tests/test_w4bt_vvfee_comparison_label.py prüft,
 * dass sie wortgleich bleiben.
 */
import { render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { describe, expect, it, vi } from 'vitest';

vi.mock('@/api/useUserRole', () => ({
  useUserRole: () => ({ role: 'advisor', canEdit: false, loading: false, error: null }),
}));

import { makeGoals } from '@/test/fixtures';

import { Goals } from './Goals';

const SAME_FEE =
  'IST mit derselben Mandatsgebühr wie SOLL gerechnet; die Vermögensverwaltungsgebühr des heutigen Anbieters ist nicht erfasst. Der Unterschied zeigt nur die Wirkung der Anlagestrategie, nicht der Kosten.';
const NOT_EQUIVALENT_PREFIX = 'Vergleich nicht gleichwertig: ';

function withLabel(label: string | undefined, equivalent: boolean) {
  const data = makeGoals();
  data.monte_carlo_paths = {
    ...(data.monte_carlo_paths ?? {}),
    comparison_label: label,
    comparison_equivalent: equivalent,
  } as typeof data.monte_carlo_paths;
  return data;
}

describe('Vergleichssatz Gebühr je Seite (goals-comparison-label)', () => {
  it('zeigt den Servertext wörtlich und markiert die Gleichwertigkeit', () => {
    render(<MemoryRouter><Goals data={withLabel(SAME_FEE, false)} /></MemoryRouter>);
    const el = screen.getByTestId('goals-comparison-label');
    expect(el.textContent).toBe(SAME_FEE);
    expect(el.getAttribute('data-equivalent')).toBe('0');
  });

  it('übernimmt einen gleichwertigen Vergleich mit data-equivalent=1', () => {
    const label = 'Beide Seiten nach Vermögensverwaltungsgebühr: SOLL 1.00 % p.a., IST 1.20 % p.a.';
    render(<MemoryRouter><Goals data={withLabel(label, true)} /></MemoryRouter>);
    const el = screen.getByTestId('goals-comparison-label');
    expect(el.textContent).toBe(label);
    expect(el.getAttribute('data-equivalent')).toBe('1');
  });

  it('zeigt einen nicht gleichwertigen Vergleich ohne Umformulierung', () => {
    const label = `${NOT_EQUIVALENT_PREFIX}Gebührenvereinbarung seit der Strategieberechnung geändert – Strategie neu berechnen.`;
    render(<MemoryRouter><Goals data={withLabel(label, false)} /></MemoryRouter>);
    expect(screen.getByTestId('goals-comparison-label').textContent).toBe(label);
  });

  it('fehlt ohne Servertext und bei verborgenen Prognosen', () => {
    const { unmount } = render(<MemoryRouter><Goals data={withLabel(undefined, false)} /></MemoryRouter>);
    expect(screen.queryByTestId('goals-comparison-label')).toBeNull();
    unmount();
    render(
      <MemoryRouter>
        <Goals
          data={withLabel(SAME_FEE, false)}
          projectionGate={{ projections_hidden: true } as never}
        />
      </MemoryRouter>,
    );
    expect(screen.queryByTestId('goals-comparison-label')).toBeNull();
  });
});
