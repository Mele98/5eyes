/**
 * PK-33c (A1197b P3-4): Spalte «Satz» = Anteil am Vermögen. Die MWST-Zeile zeigt
 * dort Betrag / Anlagebasis; ihr Satz auf die Gebühren steht als eigener Hinweis
 * «8.1 % auf die Gebühren». Ein MWST-Format «8.1 %». Orakel von Hand:
 * CHF 21'600 Gebühr auf CHF 2'700'000 -> MWST 1'749.60 = 0.0648 % -> «0.06 %».
 * tests/test_pk33c_a1197b.py prüft dieselben Werte im PDF (core.customer_terms).
 */
import { render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { describe, expect, it } from 'vitest';

import type { CostDisclosureData, CostDisclosureItem } from '@/api/types';

import { Kostenausweis, costRowBasisText, costRowRateBps, vatRateText } from './Kostenausweis';

function item(key: string, category: string, rate: number, amount: number, basis: number, basisLabel: string) {
  return { key, label: `${category} ${key}`, category, frequency: 'jährlich', rate_bps: rate, amount_rappen: amount, basis_rappen: basis,
    basis_label: basisLabel, source: 'Test', is_estimate: false, included_in_total: true } as CostDisclosureItem;
}

const FEE = item('default_advisory_fee_bps', 'Dienstleistungskosten', 80, 2_160_000, 270_000_000, 'Beratungsvermögen');
const VAT = item('vat_annual', 'Mehrwertsteuer', 810, 174_960, 2_160_000, 'Dienstleistungskosten netto (exkl. MWST)');

describe('Kostenausweis: Spalte «Satz» und MWST', () => {
  it('ein MWST-Format', () => {
    expect([vatRateText(810), vatRateText(2600), vatRateText(775), vatRateText(800)]).toEqual(
      ['8.1 %', '26 %', '7.75 %', '8 %']);
  });

  it('MWST-Zeile: Anteil am Vermögen, Satz auf die Gebühren als Hinweis', () => {
    expect(costRowRateBps(VAT, 270_000_000)).toBe(6);
    expect(costRowRateBps(FEE, 270_000_000)).toBe(80);
    expect(costRowRateBps(VAT, 0)).toBeNull();
    expect(costRowBasisText(VAT)).toBe('Dienstleistungskosten netto (exkl. MWST); 8.1 % auf die Gebühren');
    expect(costRowBasisText(FEE)).toBe('Beratungsvermögen');
    // PK-33d (A1197c P3-8): nennt die Bezeichnung den Satz schon, steht er nicht nochmals in der Basis.
    expect(costRowBasisText({ ...VAT, label: 'Mehrwertsteuer 8.1 % auf Dienstleistungskosten' })).toBe(
      'Dienstleistungskosten netto (exkl. MWST)');
  });

  it('rendert die Zeile ohne «8.10 %» in der Spalte «Satz»', () => {
    const data = {
      data_pending: false, currency: 'CHF', as_of: null, source_run_id: 'run-1',
      fidleg_basis: 'Art. 8/9 FIDLEG; Art. 8/14 FIDLEV', advisory_wealth_rappen: 270_000_000,
      invested_amount_rappen: 270_000_000, product_cost_coverage_bps: 10_000, cost_items: [FEE, VAT],
      vat: { liable: true, rate_bps: 810, complete: true,
        annual: { net_rappen: 2_160_000, vat_rappen: 174_960, gross_rappen: 2_334_960 } },
      totals: { one_time_rappen: 0, one_time_bps: 0, annual_rappen: 2_334_960, annual_bps: 86,
        first_year_rappen: 2_334_960, first_year_bps: 86 },
      is_complete: true, has_estimates: false, warnings: [],
    } as unknown as CostDisclosureData;
    render(<MemoryRouter><Kostenausweis data={data} /></MemoryRouter>);
    const row = screen.getByText(/^Mehrwertsteuer/, { selector: 'td' }).closest('tr')!;
    const cells = Array.from(row.querySelectorAll('td')).map((td) => (td.textContent ?? '').replace(/\s/g, ' '));
    expect(cells[2]).toBe('0.06 %');
    expect(cells[4]).toContain('8.1 % auf die Gebühren');
    const body = (document.body.textContent ?? '').replace(/\s/g, ' ');
    expect(body).not.toContain('8.10 %');
    expect(body).toContain('MWST 8.1 %');
  });
});
