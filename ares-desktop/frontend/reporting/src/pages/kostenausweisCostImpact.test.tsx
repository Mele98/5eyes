/**
 * H-314 W4-3: «Wirkung der Kosten über die Zeit» im Reporting -- die Zellen
 * kommen fertig vom Server (cells). Die Literale sind Orakel 1 (H-314 §9);
 * tests/test_w4_3_cost_impact.py prüft, dass der Server genau diese liefert.
 */
import { render, screen, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { describe, expect, it } from 'vitest';

import type { CostDisclosureData } from '@/api/types';

import { Kostenausweis } from './Kostenausweis';

const CELLS = [
  ["1", "1'040'000.00", "1'024'429.12", "15'570.88", "14'972.00", "1.56 %"],
  ["5", "1'216'652.90", "1'128'261.00", "88'391.91", "78'607.97", "1.56 %"],
  ["10", "1'480'244.28", "1'272'972.88", "207'271.41", "167'298.29", "1.56 %"],
  ["20", "2'191'123.14", "1'620'459.95", "570'663.20", "380'264.47", "1.56 %"],
];
const COLUMNS = [
  'Jahre', 'Vermögen vor Kosten', 'Vermögen nach Kosten',
  'Kostenwirkung inkl. entgangener Rendite', 'Bezahlte Kosten', 'Renditeminderung p.a.',
];

function payload(extra: Partial<CostDisclosureData>): CostDisclosureData {
  return {
    data_pending: false, currency: 'CHF', as_of: null, source_run_id: 'run-1',
    fidleg_basis: 'Art. 8/9 FIDLEG; Art. 8/14 FIDLEV', advisory_wealth_rappen: 100_000_000,
    invested_amount_rappen: 100_000_000, product_cost_coverage_bps: 10_000, cost_items: [],
    totals: { one_time_rappen: 0, one_time_bps: 0, annual_rappen: 1_497_200, annual_bps: 150,
      first_year_rappen: 1_497_200, first_year_bps: 150 },
    is_complete: true, has_estimates: false, warnings: [], ...extra,
  } as CostDisclosureData;
}

describe('Kostenausweis: Wirkung der Kosten über die Zeit', () => {
  it('zeigt jede Zelle des Servers unverändert', () => {
    const data = payload({
      cost_impact_over_time: {
        version: 'cost_impact_over_time_v1', title: 'Wirkung der Kosten über die Zeit', columns: COLUMNS,
        intro: 'Wirkung der Kosten über die Zeit (Annahme: erwartete Rendite 4.00 % p.a. vor Kosten, keine Ein- und Auszahlungen).',
        notes: ['Renditeminderung: um so viel ist die jährliche Rendite nach Kosten tiefer als vor Kosten.'],
        reasons: [], mu_bps: 400, horizon_years: 20, is_complete: false,
        rows: CELLS.map((cells) => ({ years: Number(cells[0]), gross_rappen: null, net_rappen: null,
          difference_rappen: null, paid_costs_rappen: null, riy_bps_x100: null, cells })),
      },
    });
    render(<MemoryRouter><Kostenausweis data={data} /></MemoryRouter>);
    const table = screen.getByTestId('cost-impact-table');
    const rows = within(table).getAllByRole('row');
    expect(rows.map((r) => within(r).queryAllByRole('columnheader').map((c) => c.textContent))[0]).toEqual(COLUMNS);
    expect(rows.slice(1).map((r) => within(r).getAllByRole('cell').map((c) => c.textContent))).toEqual(CELLS);
    expect(screen.getByTestId('cost-impact')).toHaveTextContent('Renditeminderung: um so viel');
  });

  it('zeigt bei Snapshot v1/v2 den Satz statt der Tabelle', () => {
    const note = 'Kostenwirkung über die Zeit für diesen Ausweis nicht berechnet.';
    render(<MemoryRouter><Kostenausweis data={payload({ cost_impact_note: note })} /></MemoryRouter>);
    expect(screen.getByTestId('cost-impact-note').textContent).toBe(note);
    expect(screen.queryByTestId('cost-impact-table')).toBeNull();
  });
});
