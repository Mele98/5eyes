/**
 * PK-10 (H-323 C6): Standard-Wertbasis neuer Ziele, gleiche Tabelle wie der
 * Classic-Test ares-backend/tests/test_pk10_classic_real_spending_goals.py
 * (DEFAULT_VALUE_MODE). Ausgaben real, Vermögen nominal, ohne Betrag nominal.
 */
import { describe, expect, it } from 'vitest';
import type { GoalType } from '@/api/types';
import { buildGoalPayload, defaultValueModeFor } from './goalForm';

const DEFAULT_VALUE_MODE: Record<string, 'real' | 'nominal'> = {
  Einmalige_Ausgabe: 'real',
  Wiederkehrende_Ausgabe: 'real',
  Pensionsausgabe: 'real',
  Kapitalerhalt: 'nominal',
  'Vermögensziel': 'nominal',
  Renditeziel: 'nominal',
  Maximierung: 'nominal',
};

describe('PK-10 defaultValueModeFor', () => {
  it.each(Object.entries(DEFAULT_VALUE_MODE))('%s -> %s', (type, mode) => {
    expect(defaultValueModeFor(type as GoalType)).toBe(mode);
  });

  it('Payload eines Ausgabenziels traegt die Wahl (real und nominal)', () => {
    for (const mode of ['real', 'nominal'] as const) {
      const payload = buildGoalPayload({
        goal_type: 'Wiederkehrende_Ausgabe', label: 'L', rank: 1, value_mode: mode,
        target_amount_rappen: 6_000_000, frequency: 'jaehrlich', start_date: '2027-03-01',
        target_date: '2051-12-31',
      } as never);
      expect(payload.value_mode).toBe(mode);
    }
  });
});
