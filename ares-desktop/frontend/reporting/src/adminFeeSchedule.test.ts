/**
 * H-324 P1-1 (a)/(d): Gebührenstaffel in der Admin-Maske «Gebührenvereinbarung».
 *
 * Lädt die Desktop-Module (admin-fee-schedule.js, admin-house-policy.js) mit
 * dem Feldblock aus ares.html. Fixture gemeinsam mit dem Backend-Test
 * (ares-backend/tests/fixtures/h324_fee_schedule_policy.json): Speichern ohne
 * Änderung sendet die Staffel unverändert; der Backend-Test zeigt, dass genau
 * dieser Körper die gespeicherte Vereinbarung bitgleich ergibt.
 */
import { readFileSync } from 'node:fs';
import path from 'node:path';
import { afterEach, beforeEach, describe, expect, it } from 'vitest';

const FRONTEND = path.resolve(__dirname, '../..');
const FIXTURE = JSON.parse(
  readFileSync(path.resolve(FRONTEND, '../../ares-backend/tests/fixtures/h324_fee_schedule_policy.json'), 'utf-8'),
);
const HTML = readFileSync(path.join(FRONTEND, 'ares.html'), 'utf-8');
const SEC = HTML.slice(HTML.indexOf('<div id="sec-fees"'), HTML.indexOf('<div id="sec-refpkg"'));
const SCHEDULE_SRC = readFileSync(path.join(FRONTEND, 'admin-fee-schedule.js'), 'utf-8');
const POLICY_SRC = readFileSync(path.join(FRONTEND, 'admin-house-policy.js'), 'utf-8');

type Call = { url: string; body: any };
const W = window as any;

function setup(withEditor: boolean) {
  document.body.innerHTML = SEC;
  const puts: Call[] = [];
  const posts: Call[] = [];
  W.API = {
    get: async (url: string) =>
      url.startsWith('/admin/optimizer-policies')
        ? [{ id: 'p1', policy_name: 'Haus', version: 3, is_current: 1, created_at: '2026-12-01',
            ic_release_ref: 'r', fee_model_json: FIXTURE.fee_model_json, fee_agreement: FIXTURE.fee_agreement }]
        : { vat_liable: 0, vat_rate_bps: null },
    put: async (url: string, body: any) => { puts.push({ url, body }); return { version: 4 }; },
    post: async (url: string, body: any) => {
      posts.push({ url, body });
      if (W.__previewInvalid) return { valid: false, reason_code: 'FEE_SCHEDULE_INVALID', message: W.__previewInvalid };
      return { valid: true, text: 'Bei CHF 1\'000\'000: Gebühr CHF 10\'000 pro Jahr = effektiv 1.00 % p.a. (ohne MWST).',
        tiers_text: 'bis …', warnings: [] };
    },
  };
  W.fmtPct = (v: number) => (v / 100).toFixed(2) + ' %';
  delete W.AresFeeSchedule;
  delete W.loadAdminFeeAgreement;
  // eslint-disable-next-line no-eval
  if (withEditor) (0, eval)(SCHEDULE_SRC);
  // eslint-disable-next-line no-eval
  (0, eval)(POLICY_SRC);
  return { puts, posts };
}
const flush = () => new Promise((r) => setTimeout(r, 300));
const byId = (id: string) => document.getElementById(id) as HTMLInputElement;

describe('Gebührenstaffel-Editor', () => {
  beforeEach(() => { document.body.innerHTML = ''; });
  afterEach(() => { document.body.innerHTML = ''; });

  it('füllt die gespeicherte Staffel exakt (Rappen ohne Gleitkomma)', async () => {
    setup(true);
    await W.loadAdminFeeAgreement();
    expect(byId('fee-schedule-on').checked).toBe(true);
    // H-329 N5: Tausender-Apostroph schon beim Laden (wie bei der Eingabe)
    expect(byId('fee-schedule-minimum').value).toBe("5'000.05");
    const tiers = document.querySelectorAll('.fee-sched-tier input');
    expect((tiers[0] as HTMLInputElement).value).toBe("1'000'000");
    expect((tiers[2] as HTMLInputElement).value).toBe("5'000'000.50");
    expect(byId('fee-schedule-sample').value).toBe("1'000'000");
    expect(byId('fee-management-bps').disabled).toBe(true); // durch die Staffel ersetzt
  });

  it('Speichern ohne Änderung sendet die Staffel bitgleich zurück', async () => {
    const { puts } = setup(true);
    await W.loadAdminFeeAgreement();
    byId('btn-fee-save').click();
    await flush();
    expect(puts).toHaveLength(1);
    const sent = puts[0].body.fee_agreement;
    expect(sent.schedule).toEqual(FIXTURE.fee_agreement.schedule);
    const { schedule, ...linear } = sent;
    expect(linear).toEqual({ ...FIXTURE.fee_agreement.rates, not_applicable: FIXTURE.fee_agreement.not_applicable });
  });

  it('ohne Editor bleibt die gespeicherte Staffel beim Speichern erhalten (P1-1 a)', async () => {
    const { puts } = setup(false);
    await W.loadAdminFeeAgreement();
    byId('btn-fee-save').click();
    await flush();
    expect(puts[0].body.fee_agreement.schedule).toEqual(FIXTURE.fee_agreement.schedule);
  });

  it('Vorschau rechnet nur der Server (eine Regel, eine Rechenstelle)', async () => {
    const { posts } = setup(true);
    await W.loadAdminFeeAgreement();
    const rate = document.querySelectorAll('.fee-sched-tier input')[1] as HTMLInputElement;
    rate.value = '95';
    rate.dispatchEvent(new Event('input'));
    await flush();
    const last = posts[posts.length - 1];
    expect(last.url).toBe('/admin/fee-schedule/preview');
    expect(last.body.amount_rappen).toBe(100_000_000);
    expect(last.body.fee_agreement.schedule.tiers[0]).toEqual([100_000_000, 95]);
    expect(byId('fee-schedule-preview').textContent).toContain('effektiv 1.00 % p.a.');
    expect(SCHEDULE_SRC).not.toMatch(/innerHTML/);
  });

  it('vom Server abgelehnte Staffel heisst nicht «Vollständig erfasst»', async () => {
    W.__previewInvalid = 'Gebührenstaffel: die Stufengrenzen müssen streng aufsteigen.';
    try {
      setup(true);
      await W.loadAdminFeeAgreement();
      await flush();
      expect(byId('fee-gaps').textContent).toBe(W.__previewInvalid);
      W.__previewInvalid = '';
      byId('fee-schedule-mode').dispatchEvent(new Event('change', { bubbles: true }));
      await flush();
      expect(byId('fee-gaps').textContent).not.toBe('Gebührenstaffel: die Stufengrenzen müssen streng aufsteigen.');
    } finally { W.__previewInvalid = ''; }
  });

  it('Währung der Staffel: gespeichert, sichtbar, in jeder Beschriftung (H-329 N1)', async () => {
    const { puts, posts } = setup(true);
    await W.loadAdminFeeAgreement();
    const ccy = document.getElementById('fee-schedule-currency') as HTMLSelectElement;
    expect(ccy.value).toBe('CHF');
    const labels = () => Array.from(document.querySelectorAll('#fee-schedule label > span')).map((n) => n.textContent);
    expect(labels()).toContain('bis CHF');
    // H-336 e: Grenze im Editor sichtbar
    expect(byId('fee-schedule-currency-scope').textContent).toContain('keinen Kostenausweis');
    expect(labels()).toContain('Mindestgebühr CHF pro Jahr (leer = keine)');
    ccy.value = 'EUR';
    ccy.dispatchEvent(new Event('change'));
    await flush();
    const now = labels();
    expect(now).toContain('bis EUR');
    expect(now).toContain('Mindestgebühr EUR pro Jahr (leer = keine)');
    expect(now).toContain('Pauschale EUR pro Jahr (leer = keine)');
    expect(now).toContain('Vorschau für Vermögen EUR');
    expect(now.filter((t) => /\bCHF\b/.test(t || ''))).toEqual([]);
    expect(posts[posts.length - 1].body.fee_agreement.schedule.currency).toBe('EUR');
    byId('btn-fee-save').click();
    await flush();
    expect(puts[0].body.fee_agreement.schedule.currency).toBe('EUR');
  });

  it('gespeicherte Währung ausserhalb der Kurzliste bleibt erhalten', async () => {
    const original = FIXTURE.fee_agreement.schedule.currency;
    FIXTURE.fee_agreement.schedule.currency = 'JPY';
    try {
      const { puts } = setup(true);
      await W.loadAdminFeeAgreement();
      expect((document.getElementById('fee-schedule-currency') as HTMLSelectElement).value).toBe('JPY');
      byId('btn-fee-save').click();
      await flush();
      expect(puts[0].body.fee_agreement.schedule.currency).toBe('JPY');
    } finally { FIXTURE.fee_agreement.schedule.currency = original; }
  });

  it('Fehlermeldung nennt die Stufe (H-329 N5)', async () => {
    setup(true);
    await W.loadAdminFeeAgreement();
    const rate = document.querySelectorAll('.fee-sched-tier input')[3] as HTMLInputElement;
    rate.value = '12.5';
    rate.dispatchEvent(new Event('input'));
    await flush();
    expect(byId('fee-schedule-preview').textContent).toBe('Stufe 2: Sätze in ganzen Basispunkten von 0 bis 10000.');
    byId('fee-schedule-minimum').value = '5,5';
    expect(W.AresFeeSchedule.read().errors).toContain('Mindestgebühr: Beträge als ganze Zahl oder mit höchstens zwei Nachkommastellen.');
  });

  it('Staffel ausschalten sendet keine Staffel', async () => {
    const { puts } = setup(true);
    await W.loadAdminFeeAgreement();
    const on = byId('fee-schedule-on');
    on.checked = false;
    on.dispatchEvent(new Event('change'));
    byId('fee-management-bps').value = '90';
    byId('btn-fee-save').click();
    await flush();
    expect(puts[0].body.fee_agreement.schedule).toBeUndefined();
    expect(puts[0].body.fee_agreement.management_fee_bps).toBe(90);
  });
});
