/**
 * ist1 (Codex H-378 C-H378-04): unbekanntes IST (API null) bleibt bis zur
 * Anzeige null -- kein «IST 0.0 %», kein Driftwert, kein «ausserhalb Band».
 * Eine gemessene 0 bleibt darstellbar und beurteilbar.
 */
import { render, screen, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { makeAssetAllocation } from '@/test/fixtures';
import { AssetAllocation, toBarChartItems } from './AssetAllocation';

function unknownIst() {
  const data = makeAssetAllocation();
  data.ist_basiert_auf_soll = true;
  data.ist_nicht_beurteilbar_text = 'nicht beurteilbar';
  data.items = data.items.map((it) => ({ ...it, ist_bps: null, drift_bps: null, in_band: null }));
  return data;
}

describe('AssetAllocation ist1', () => {
  it('toBarChartItems behaelt null und reicht das Bandurteil durch', () => {
    const rows = toBarChartItems([
      { label: 'Aktien', ist_bps: null, soll_bps: 7500, drift_bps: null, band_min_bps: 6000, band_max_bps: 7500, in_band: null },
      { label: 'Obligationen', ist_bps: 0, soll_bps: 1000, drift_bps: -1000, band_min_bps: 1000, band_max_bps: 2500, in_band: false },
    ]);
    expect(rows[0].ist_bps).toBeNull();
    expect(rows[0].drift_bps).toBeNull();
    expect(rows[0].in_band).toBeNull();
    expect(rows[1].ist_bps).toBe(0);
    expect(rows[1].in_band).toBe(false);
  });

  it('zeigt unbekanntes IST als «nicht beurteilbar», ohne Balken, Drift und Bandurteil', () => {
    render(<AssetAllocation data={unknownIst()} mandateId="m" onReload={() => {}} />);
    for (const label of ['Aktien', 'Obligationen']) {
      const row = screen.getByTestId(`bar-row-${label}`);
      expect(row.getAttribute('data-band-status')).toBe('none');
      expect(within(row).getByText('IST nicht beurteilbar', { normalizer: (t) => t.replace(/\s+/g, ' ') })).toBeInTheDocument();
      expect(within(row).queryByText(/IST\s+0\.0 %/)).toBeNull();
      expect(within(row).queryByText(/ausserhalb Band/)).toBeNull();
      expect(within(row).queryByTestId('bar-ist-fill')).toBeNull();
      expect(within(row).getByTestId('bar-drift').textContent).toBe('');
    }
  });

  it('eine gemessene 0 bleibt «0.0 %» mit Bandurteil', () => {
    const data = makeAssetAllocation();
    data.items = [{ key: 'bonds', label: 'Obligationen', ist_bps: 0, soll_bps: 1000, drift_bps: -1000,
      band_min_bps: 1000, band_max_bps: 2500, in_band: false }];
    render(<AssetAllocation data={data} mandateId="m" onReload={() => {}} />);
    const row = screen.getByTestId('bar-row-Obligationen');
    expect(row.getAttribute('data-band-status')).toBe('outside');
    expect(within(row).getByText(/IST\s+0\.0 %/)).toBeInTheDocument();
    expect(within(row).getByText('ausserhalb Band')).toBeInTheDocument();
  });

  it('zeigt die Basis von Anteil heute und Ziel, wenn gesetzt', () => {
    const data = makeAssetAllocation();
    data.basis_hinweis = "Anteil heute, Ziel, Abweichung und Bandbreite in % des Beratungsvermögens CHF 530'000.";
    render(<AssetAllocation data={data} mandateId="m" onReload={() => {}} />);
    expect(screen.getByTestId('aa-basis-hinweis').textContent).toContain('Beratungsvermögens');
  });
});
