/**
 * CERT-COST-PUBLICATION-001 (COST-PUBLICATION-001, 2026-10-09): Sektion 17 —
 * FIDLEG Art. 8/9 Ex-ante-Kostenausweis.
 *
 * Derselbe geschuetzte Backend-Report, den der Standalone- und der
 * Advisory-PDF bereits zeigen (services/cost_disclosure.py::
 * calculate_cost_disclosure(), services/advisory_report.py:411) -- diese
 * Seite rendert NUR, berechnet nichts neu (spec Section 13: "Keine zweite
 * Kostenberechnung in React, Monolith oder PDF einfuehren").
 *
 * Currency-/null-/frequency-sichere Darstellung (COST-RENDER-SEMANTICS-001):
 * - Betraege nutzen IMMER data.currency, nie ein hartkodiertes "CHF".
 * - rate_bps=null wird als "—" dargestellt, nie als "0.00 %".
 * - frequency ist der bereits lokalisierte Backend-Text, unveraendert
 *   uebernommen (nie auf "p.a." zusammengefaltet).
 * - audit_degraded=true zeigt einen sichtbaren Blocked-Status statt die
 *   Zahlen als vollstaendig/verlaesslich darzustellen
 *   (COST-PUBLICATION-GATE-001).
 */
import type {
  CostDisclosureData,
  CostDisclosureDisplayAmounts,
  CostDisclosureItem,
  CostDisclosureVat,
  CostImpactOverTime,
} from '@/api/types';
import { ReportPage } from '@/components/ReportPage';
import { formatBpsAsPct } from '@/lib/format';
import { formatStoredAmount } from '@/lib/presentationRounding';

/** H-311 WM-13: Umfang des Ausweises -- welche Kostenarten enthalten sind und
 * welche nicht. fee6d: der Satz «Enthalten: …» nennt die belegte Herkunft der
 * Gebuehren und kommt vom Server (``scope_included``); ohne Feld ein Satz ohne
 * Herkunft (dieser Kanal behauptet selbst keine). Wortgleich mit
 * core/customer_terms.py (COST_SCOPE_INCLUDED_NO_ORIGIN /
 * COST_SCOPE_NOT_CAPTURED; Gleichheit per Backend-Test). */
const COST_SCOPE_INCLUDED =
  'Enthalten: Gebühren, Produktkosten (TER), geschätzte Transaktionskosten der Umsetzung und MWST, soweit ausgewiesen.';
const COST_SCOPE_NOT_CAPTURED =
  'Nicht erfasst: Ausgabe- und Rücknahmekommissionen, Ausstiegs- und Saldierungskosten, Performance Fees, produktinterne Transaktionskosten ausserhalb der TER und Kosten späteren Rebalancings.';

/** H-318b P0: nicht ausweisbare Transaktionskosten -- eigene Zeile «nicht
 * ausweisbar» (nie CHF 0) und gekennzeichnete Totale. Wortgleich mit
 * core/customer_terms.py (NOT_DISCLOSABLE_TEXT, TOTAL_WITHOUT_TRANSACTION_TEXT,
 * TURNOVER_NOT_VALUED_TEXT; Gleichheit per Backend-Test). */
const NOT_DISCLOSABLE_TEXT = 'nicht ausweisbar';
const TOTAL_WITHOUT_TRANSACTION_TEXT = 'ohne Transaktionskosten (nicht ausweisbar)';
const TURNOVER_NOT_VALUED_TEXT = 'Transaktionskosten nicht ausweisbar – Depot zuerst bewerten (Depotcheck).';

interface KostenausweisProps {
  data: CostDisclosureData;
}

/** Lokaler, currency-bewusster Rappen-Formatter -- bewusst NICHT der
 * geteilte `formatChfRappen()` aus lib/format.ts, der (wie der Monolith vor
 * diesem Fix) die Einheit hartkodiert auf "CHF" setzt. Diese Sektion ist die
 * einzige im Reporting-App, die eine vom Mandat abweichende Fremdwaehrung
 * (EUR/USD) korrekt ausweisen muss. */
function formatMoneyRappen(rappen: number | null | undefined, currency: string | null): string {
  if (rappen === null || rappen === undefined || !Number.isFinite(Number(rappen))) return '—';
  const unit = String(currency ?? '').toUpperCase().trim();
  if (!unit) return '—'; // G7 N4: Waehrung unbekannt -> keine geratene Einheit
  // N-894-01: Rappen-Felder immer Faktor 100 (auch JPY); Anzeige ganze Einheiten.
  return formatStoredAmount(Number(rappen), unit, 0, { typography: 'screen' });
}

/** H-318b: Anzeigebetrag aus `display_amounts` (core/customer_terms.py::
 * cost_display_amounts) -- die Zeilen ergeben exakt die Totale; ohne
 * Verteilung (aeltere Payloads) der Rohbetrag. */
function shownMoney(
  display: CostDisclosureDisplayAmounts | null | undefined,
  shown: number | null | undefined,
  raw: number | null | undefined,
  currency: string | null,
): string {
  if (!display) return formatMoneyRappen(raw, currency);
  const unit = String(currency ?? '').toUpperCase().trim();
  if (display.decimals && unit && shown !== null && shown !== undefined) {
    return formatStoredAmount(Number(shown), unit, 2, { typography: 'screen' });
  }
  return formatMoneyRappen(shown, currency);
}

function formatRate(rateBps: number | null): string {
  if (rateBps === null || rateBps === undefined) return '—';
  return formatBpsAsPct(rateBps, { decimals: 2 });
}

/** PK-33c (A1197b P3-4): wie core/customer_terms.py::vat_rate_text -- ein
 * MWST-Format «8.1 %» (810 -> 8.1 %, 2600 -> 26 %, 775 -> 7.75 %). */
export function vatRateText(rateBps: number): string {
  const whole = Math.trunc(rateBps / 100);
  const rest = rateBps % 100;
  return `${rest ? `${whole}.${String(rest).padStart(2, '0')}`.replace(/0+$/, '').replace(/\.$/, '') : whole} %`;
}

const COST_VAT_CATEGORY = 'Mehrwertsteuer';

/** PK-33c (A1197b P3-4): wie core/customer_terms.py::cost_row_rate_bps -- die
 * Spalte «Satz» ist ein Anteil am Vermögen; die MWST-Zeile zeigt Betrag /
 * Anlagebasis (ganze bps, kaufmännisch), ihr Satz auf die Gebühren steht in der Basis. */
export function costRowRateBps(item: CostDisclosureItem, assetBasis: number | null | undefined): number | null {
  if (item.category !== COST_VAT_CATEGORY) return item.rate_bps ?? null;
  if (!Number.isInteger(assetBasis) || !(Number(assetBasis) > 0)) return null;
  const basis = Number(assetBasis);
  const scaled = item.amount_rappen * 1e4;
  const whole = Math.floor(scaled / basis);
  return whole + (2 * (scaled - whole * basis) >= basis ? 1 : 0);
}

/** wie core/customer_terms.py::cost_row_basis_text (PK-33d: der Satz nicht doppelt, wenn die Bezeichnung ihn nennt). */
export function costRowBasisText(item: CostDisclosureItem): string {
  const base = item.basis_label || '—';
  if (item.category === COST_VAT_CATEGORY && item.rate_bps !== null && item.rate_bps !== undefined
      && !(item.label || '').includes(vatRateText(item.rate_bps))) {
    return `${base}; ${vatRateText(item.rate_bps)} auf die Gebühren`;
  }
  return base;
}

export function Kostenausweis({ data }: KostenausweisProps) {
  const currency = String(data?.currency ?? '').toUpperCase().trim() || null;
  const totals = data?.totals;
  const items = data?.cost_items ?? [];
  const display = data?.display_amounts ?? null;
  const warnings = (data?.warnings ?? []).filter(Boolean);
  const isEvidenceBlocked = data?.evidence_status === 'blocked';
  const isDegraded = Boolean(data?.audit_degraded);
  const isPending = Boolean(data?.data_pending);
  const txMissing = !isPending && data?.transaction_cost_basis?.status === 'nicht_ausweisbar';
  const txNote = txMissing ? ` ${TOTAL_WITHOUT_TRANSACTION_TEXT}` : '';

  return (
    <ReportPage
      nr={17}
      kicker="FIDLEG Kostentransparenz"
      title="Kostenausweis ex-ante"
      subtitle="Voraussichtliche Kosten der empfohlenen Finanzdienstleistung und des Zielportfolios."
    >
      {isEvidenceBlocked ? (
        <StatusBanner
          tone="blocked"
          title="Kostennachweis ungültig"
          body={`Der eingefrorene Kostennachweis des freigegebenen Empfehlungslaufs ist ungültig (${data?.evidence_error || 'unbekannt'}). Es werden bewusst keine Zahlen gezeigt – auch keine neu berechneten. Strategie neu berechnen und finalisieren.`}
        />
      ) : isDegraded ? (
        <StatusBanner
          tone="blocked"
          title="Kostenausweis nicht verfügbar"
          body="Die Kostenberechnung ist fehlgeschlagen (degraded evidence). Dieser Bericht darf unter dem Publikations-Gate nicht als client-ready Dokument gelten, solange keine vollständige Kostenbasis vorliegt."
        />
      ) : isPending ? (
        <StatusBanner
          tone="pending"
          title="Daten ausstehend"
          body={warnings[0] || 'Noch keine Portfolioempfehlung vorhanden; ein konkreter Ex-ante-Kostenausweis kann noch nicht berechnet werden.'}
        />
      ) : (
        <>
          {/* PK-33d (A1197c P2-1): der Verweis auf die Fassung vor den Zahlen (Serverfeld, Text aus core/customer_terms.py). */}
          {data.fee_agreement_reference ? (
            <p className="mb-3 text-body text-ink" data-testid="fee-agreement-reference">
              {data.fee_agreement_reference}
            </p>
          ) : null}
          <dl className="grid grid-cols-2 gap-3 border border-rule bg-canvas-subtle p-4 md:grid-cols-4">
            <SummaryTile label="Anlagebasis" value={formatMoneyRappen(data.advisory_wealth_rappen, currency)} />
            <SummaryTile label="Einmalig" value={shownMoney(display, display?.one_time_rappen, totals?.one_time_rappen, currency) + txNote} />
            <SummaryTile label="Laufend p.a." value={shownMoney(display, display?.annual_rappen, totals?.annual_rappen, currency)} />
            <SummaryTile label="Erstes Jahr" value={shownMoney(display, display?.first_year_rappen, totals?.first_year_rappen, currency) + txNote} />
          </dl>

          {items.length === 0 && !txMissing ? (
            <p className="mt-block italic text-caption text-ink-subtle">
              Keine Kostenposten ausweisbar.
            </p>
          ) : (
            <table className="mt-block w-full text-caption" aria-label="Kostenausweis-Positionen">
              <caption className="sr-only">
                Kostenposten des Ex-ante-Kostenausweises, mit Turnus, Satz, Betrag und Berechnungsbasis.
              </caption>
              <thead>
                <tr className="border-b border-rule">
                  <th scope="col" className="pb-2 pr-3 text-left font-medium uppercase tracking-widest text-micro text-ink-subtle">Kostenart</th>
                  <th scope="col" className="pb-2 pr-3 text-right font-medium uppercase tracking-widest text-micro text-ink-subtle">Turnus</th>
                  <th scope="col" className="pb-2 pr-3 text-right font-medium uppercase tracking-widest text-micro text-ink-subtle">Satz</th>
                  <th scope="col" className="pb-2 pr-3 text-right font-medium uppercase tracking-widest text-micro text-ink-subtle">Betrag</th>
                  <th scope="col" className="pb-2 text-left font-medium uppercase tracking-widest text-micro text-ink-subtle">Basis</th>
                </tr>
              </thead>
              <tbody>
                {items.map((item, index) => (
                  <CostItemRow
                    key={item.key}
                    item={item}
                    assetBasis={data.advisory_wealth_rappen}
                    amount={shownMoney(display, display?.items[index], item.amount_rappen, currency)}
                  />
                ))}
                {txMissing ? (
                  <tr className="border-b border-rule last:border-b-0" data-testid="cost-tx-not-disclosable">
                    <td className="py-2 pr-3 align-top text-ink">Transaktionskosten Umsetzung</td>
                    <td className="py-2 pr-3 text-right align-top text-ink-muted">einmalig</td>
                    <td className="py-2 pr-3 text-right align-top font-mono text-ink">{NOT_DISCLOSABLE_TEXT}</td>
                    <td className="py-2 pr-3 text-right align-top font-mono font-semibold text-ink">{NOT_DISCLOSABLE_TEXT}</td>
                    <td className="py-2 align-top text-micro text-ink-subtle">{TURNOVER_NOT_VALUED_TEXT}</td>
                  </tr>
                ) : null}
              </tbody>
            </table>
          )}
          {display?.hinweis ? (
            // H-318b P2-7: Verteilung auf ganze Einheiten erklaert (Text aus core/customer_terms.py)
            <p className="mt-2 italic text-caption text-ink-subtle" data-testid="cost-display-note">{display.hinweis}</p>
          ) : null}

          <VatBlock vat={data.vat} currency={currency} />

          {data.fee_schedule?.texts?.length ? (
            <p className="mt-block text-caption text-ink" data-testid="cost-fee-schedule">
              {data.fee_schedule.texts.join(' ')}
            </p>
          ) : null}

          <CostImpactBlock block={data.cost_impact_over_time} note={data.cost_impact_note} />

          <p className="mt-block text-caption text-ink-muted" data-testid="cost-scope">
            <span className="font-semibold">Umfang des Ausweises.</span> {data.scope_included || COST_SCOPE_INCLUDED} {COST_SCOPE_NOT_CAPTURED}
          </p>

          {warnings.length > 0 ? (
            <div className="mt-block border-l-4 border-accent bg-canvas-subtle px-5 py-4">
              <p className="text-micro uppercase tracking-widest text-ink-subtle">
                Annahmen und Datenqualität
              </p>
              <ul className="mt-2 space-y-1 text-caption text-ink-muted">
                {warnings.map((w, idx) => (
                  <li key={idx}>{w}</li>
                ))}
              </ul>
            </div>
          ) : null}
        </>
      )}

      <p className="mt-section border-t border-rule pt-3 text-micro text-ink-subtle">
        {data?.fidleg_basis || 'Art. 8/9 FIDLEG; Art. 8/14 FIDLEV'}
        {data?.source_run_id ? ` · Snapshot ${data.source_run_id}` : ''}
      </p>
    </ReportPage>
  );
}

/** K-25c: Netto, MWST und Brutto der Dienstleistungskosten -- nur Anzeige der
 * Backend-Zahlen (Rappen-genau), nichts wird hier gerechnet. */
function VatBlock({ vat, currency }: { vat: CostDisclosureVat | null | undefined; currency: string | null }) {
  if (!vat || vat.rate_bps === null || vat.rate_bps === undefined || !currency) return null;
  const rows = (
    [
      ['Laufend p.a.', vat.annual],
      ['Einmalig', vat.one_time],
    ] as const
  ).filter(([, part]) => part && part.net_rappen > 0);
  if (rows.length === 0) return null;
  const money = (rappen: number) => formatStoredAmount(Number(rappen), currency, 2, { typography: 'screen' });
  return (
    <table className="mt-block w-full text-caption" aria-label="Mehrwertsteuer auf Dienstleistungskosten">
      <caption className="pb-2 text-left text-micro font-semibold uppercase tracking-widest text-ink-subtle">
        Mehrwertsteuer auf Dienstleistungskosten
      </caption>
      <thead>
        <tr className="border-b border-rule">
          <th scope="col" className="pb-2 pr-3 text-left font-medium uppercase tracking-widest text-micro text-ink-subtle">Dienstleistungskosten</th>
          <th scope="col" className="pb-2 pr-3 text-right font-medium uppercase tracking-widest text-micro text-ink-subtle">Netto (exkl. MWST)</th>
          <th scope="col" className="pb-2 pr-3 text-right font-medium uppercase tracking-widest text-micro text-ink-subtle">MWST {vatRateText(vat.rate_bps)}</th>
          <th scope="col" className="pb-2 text-right font-medium uppercase tracking-widest text-micro text-ink-subtle">Brutto (inkl. MWST)</th>
        </tr>
      </thead>
      <tbody>
        {rows.map(([label, part]) => (
          <tr key={label} className="border-b border-rule last:border-b-0">
            <td className="py-2 pr-3 text-ink">{label}</td>
            <td className="py-2 pr-3 text-right font-mono text-ink">{money(part!.net_rappen)}</td>
            <td className="py-2 pr-3 text-right font-mono text-ink">{money(part!.vat_rappen)}</td>
            <td className="py-2 text-right font-mono font-semibold text-ink">{money(part!.gross_rappen)}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

/** H-314 W4-3: «Wirkung der Kosten über die Zeit» -- Zellen und Texte fertig
 * vom Server (services/cost_disclosure.py, core/cost_impact.py); nichts
 * wird hier gerechnet. */
function CostImpactBlock({ block, note }: { block: CostImpactOverTime | null | undefined; note: string | null | undefined }) {
  if (!block) {
    return note ? (
      <p className="mt-block text-caption text-ink-muted" data-testid="cost-impact-note">{note}</p>
    ) : null;
  }
  return (
    <div className="mt-block" data-testid="cost-impact">
      <p className="text-micro font-semibold uppercase tracking-widest text-ink-subtle">{block.title}</p>
      {block.intro ? <p className="mt-1 text-caption text-ink">{block.intro}</p> : null}
      {block.rows.length > 0 ? (
        <table className="mt-2 w-full text-caption" aria-label={block.title} data-testid="cost-impact-table">
          <thead>
            <tr className="border-b border-rule">
              {block.columns.map((col, idx) => (
                <th key={col} scope="col" className={`pb-2 pr-3 font-medium uppercase tracking-widest text-micro text-ink-subtle ${idx ? 'text-right' : 'text-left'}`}>{col}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {block.rows.map((row) => (
              <tr key={row.years} className="border-b border-rule last:border-b-0">
                {row.cells.map((cell, idx) => (
                  <td key={idx} className={`py-2 pr-3 font-mono text-ink ${idx ? 'text-right' : 'text-left'}`}>{cell}</td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      ) : null}
      {block.notes.length > 0 ? (
        <ul className="mt-2 list-disc pl-4 text-micro text-ink-muted" data-testid="cost-impact-notes">
          {block.notes.map((note) => (
            <li key={note}>{note}</li>
          ))}
        </ul>
      ) : null}
    </div>
  );
}

function SummaryTile({ label, value }: { label: string; value: string }) {
  return (
    <div>
      <dt className="text-micro font-semibold uppercase tracking-widest text-ink-subtle">{label}</dt>
      <dd className="mt-1 font-mono text-h3 text-ink">{value}</dd>
    </div>
  );
}

function CostItemRow({ item, amount, assetBasis }: { item: CostDisclosureItem; amount: string; assetBasis: number | null | undefined }) {
  const label = item.is_estimate ? `${item.label} *` : item.label;
  // COST-RENDER-SEMANTICS-001: frequency ist bereits der lokalisierte
  // Backend-Text (einmalig/jährlich/monatlich/quartalsweise/"nicht
  // erfasst") -- unveraendert uebernommen, nie auf "p.a." zusammengefaltet.
  const frequency = item.frequency?.trim() || 'nicht erfasst';
  return (
    <tr className="border-b border-rule last:border-b-0">
      <td className="py-2 pr-3 align-top text-ink">{label}</td>
      <td className="py-2 pr-3 text-right align-top text-ink-muted">{frequency}</td>
      <td className="py-2 pr-3 text-right align-top font-mono text-ink">{formatRate(costRowRateBps(item, assetBasis))}</td>
      <td className="py-2 pr-3 text-right align-top font-mono font-semibold text-ink">
        {amount}
      </td>
      <td className="py-2 align-top text-micro text-ink-subtle">{costRowBasisText(item) + rateRoundingNote(item)}</td>
    </tr>
  );
}

/** H-318b P2-6: wie core/customer_terms.py::cost_rate_rounding_note -- passt der
 * gerundete Satz nicht zum Betrag, steht der exakte Satz daneben. */
function rateRoundingNote(item: CostDisclosureItem): string {
  const basis = Number(item.basis_rappen ?? 0);
  if (item.rate_bps === null || item.rate_bps === undefined || !(basis > 0)) return '';
  // Satz x Basis trifft den Betrag auf den halben Rappen genau: keine Erklaerung noetig.
  if (Math.abs(item.rate_bps * basis - item.amount_rappen * 1e4) <= 5e3) return '';
  return `; Satz gerundet, exakt ${formatBpsAsPct((item.amount_rappen * 1e4) / basis, { decimals: 4 })}`;
}

// Volle Klassennamen literal je Zweig (statt Template-Interpolation) --
// Tailwinds Content-Scan erkennt nur statische Literale zuverlaessig,
// siehe exakt dasselbe Muster in pages/Beratungsprotokoll.tsx.
function StatusBanner({
  tone,
  title,
  body,
}: {
  tone: 'pending' | 'blocked';
  title: string;
  body: string;
}) {
  if (tone === 'blocked') {
    return (
      <section className="border-l-4 border-status-rot bg-status-rot/10 px-5 py-4" role="status">
        <p className="text-micro uppercase tracking-widest text-status-rot">{title}</p>
        <p className="mt-2 text-caption text-ink-muted">{body}</p>
      </section>
    );
  }
  return (
    <section className="border-l-4 border-status-gelb bg-status-gelb/10 px-5 py-4" role="status">
      <p className="text-micro uppercase tracking-widest text-status-gelb">{title}</p>
      <p className="mt-2 text-caption text-ink-muted">{body}</p>
    </section>
  );
}
