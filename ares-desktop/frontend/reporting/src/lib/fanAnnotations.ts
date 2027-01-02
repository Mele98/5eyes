/**
 * AA-UX-HONEST-FAN-001 (UX-Audit „Signature-Verbesserungen", Punkt 1):
 * Beschriftung des Vermoegensfaechers -- EIN Vertrag fuer App (Chart.js im
 * Monolithen ares.html, gleichnamige Funktionen) und Report (SVG).
 *
 *  - Endwerte direkt am rechten Rand: „2.41 Mio. · Median"
 *  - Zielmarker als Pille mit Erfolgswahrscheinlichkeit: „Ruhestand · 82 %"
 *  - Ziel oberhalb der Skala: „▲ CHF 5.00 Mio. über Skala"
 *  - Klartext aus P10/P90 des Endjahres: „2050 liegen der 10-%- und der
 *    90-%-Wert Ihres Vermögens bei CHF 1.60 und 3.40 Mio." (C-H340-06: Schwellen,
 *    keine Haeufigkeit -- bei Bindungen, etwa vielen Pfaden bei 0, liegen mehr als
 *    8 von 10 Verlaeufen im Band)
 *
 * Die Falltabelle fanAnnotations.contract.json wird gegen BEIDE
 * Implementierungen ausgefuehrt (vitest + ares-backend/tests/
 * test_monolith_fan_annotations_contract.py). Keine Zusicherung: der Satz
 * beschreibt nur die simulierte Verteilung (Quantile).
 */
import { fmtChfCompactAmount, fmtProb } from './format';

export type FanEndKey = 'p90' | 'p50' | 'p10';

const END_SUFFIX: Record<FanEndKey, string> = {
  p90: 'P90',
  p50: 'Median',
  p10: 'P10',
};

function finite(v: unknown): v is number {
  return typeof v === 'number' && Number.isFinite(v);
}

/** mcq4 (N2): wortgleich zu core/customer_terms FAN_DEPLETED_SHORT_TEXT/FAN_DEPLETED_GAP_TEXT. */
export const FAN_DEPLETED_SHORT_TEXT = 'aufgebraucht';
export const FAN_DEPLETED_GAP_TEXT = 'aufgebraucht, Finanzierungslücke {amount}';

/** mcq4 (N2): EINE Darstellung eines Endwerts (= App fanEndValueText). Kurz
 * (Endlabel): „2.41 Mio." bzw. „aufgebraucht"; lang (Satz): „CHF 2.41 Mio." bzw.
 * „aufgebraucht, Finanzierungslücke CHF 7.65 Mio." -- nie ein Minusbetrag;
 * H-399 D10: die Lücke im selben Format wie jeder Endwert (kompakt). */
export function fanEndValueText(chf: number, full = false, currency: string | null = null): string {
  const compact = (v: number) => `${currency ? `${currency} ` : ''}${fmtChfCompactAmount(v)}`;
  if (chf < 0) return full ? FAN_DEPLETED_GAP_TEXT.replace('{amount}', compact(-chf)) : FAN_DEPLETED_SHORT_TEXT;
  return full ? compact(chf) : fmtChfCompactAmount(chf);
}

/** „2.41 Mio. · Median" -- leer bei nicht-endlichem Wert; unter null
 * „aufgebraucht · Median" (die Grafik endet bei null, kein Minusbetrag). */
export function fanEndLabelText(chf: number | null | undefined, key: FanEndKey): string {
  if (!finite(chf)) return '';
  return `${fanEndValueText(chf)} · ${END_SUFFIX[key] ?? END_SUFFIX.p50}`;
}

/**
 * „Ruhestand · 82 %" aus der Wahrscheinlichkeit 0..1 (mcq4 N5: direkt aus p,
 * fmtProb). Ohne belastbare Wahrscheinlichkeit nur das Label. `estimate` =
 * Simulationsquelle: „Ruhestand · ~82 %".
 */
export function fanGoalPillText(
  label: string | null | undefined,
  probability: number | null | undefined,
  estimate = false,
): string {
  const l = String(label ?? '').trim() || 'Ziel';
  if (!finite(probability)) return l;
  return `${l} · ${estimate ? '~' : ''}${fmtProb(probability)}`;
}

/** Zielzeile (App: goal_analysis; Report: auf dieselbe Form abgebildet). */
export interface FanGoalRow {
  success_probability?: number | null;
  success_probability_pct?: number | null;
  path_success_probability?: number | null;
  path_success_rate_pct?: number | null;
  success_probability_source?: string | null;
  evaluation_status?: string | null;
  outside_simulation_horizon?: boolean | null;
}

function present(v: unknown): boolean {
  return v !== null && v !== undefined && v !== '' && Number.isFinite(Number(v));
}

/** mcq4 (N6): Spiegel von goalSuccessProbability (goal-analysis-integrity.js). */
export function goalSuccessProbability(row: FanGoalRow | null | undefined): number | null {
  if (!row) return null;
  if (present(row.success_probability)) return Number(row.success_probability);
  if (present(row.success_probability_pct)) return Math.max(0, Math.min(100, Number(row.success_probability_pct))) / 100;
  if (present(row.path_success_probability)) return Number(row.path_success_probability);
  if (present(row.path_success_rate_pct)) return Math.max(0, Math.min(100, Number(row.path_success_rate_pct))) / 100;
  return null;
}

/** mcq4 (N6): EINE Stern-/Schaetzungsregel (Spiegel von goalSuccessIsEstimate):
 * nur die Simulationsquelle bzw. ohne Quelle und ohne kanonischen Wert. */
export function goalSuccessIsEstimate(row: FanGoalRow | null | undefined): boolean {
  if (!row || goalSuccessProbability(row) === null) return false;
  const src = row.success_probability_source;
  if (src === 'simulation') return true;
  return !src && !present(row.success_probability) && !present(row.success_probability_pct);
}

/**
 * mcq4 (N6): Ziel-Pille aus DERSELBEN Zielzeile und Regel wie die Zielliste
 * (goalSuccessProbability/goalSuccessIsEstimate). Nicht bewertet bzw. ausserhalb
 * des Horizonts -> null (nur Label).
 */
export function fanGoalProbability(
  row: FanGoalRow | null | undefined,
): { probability: number; estimate: boolean } | null {
  if (!row || row.outside_simulation_horizon || row.evaluation_status === 'not_evaluated') return null;
  const p = goalSuccessProbability(row);
  return p === null ? null : { probability: p, estimate: goalSuccessIsEstimate(row) };
}

/** „▲ CHF 5.00 Mio. über Skala" (Ziel liegt oberhalb der y-Skala). */
export function fanAboveScaleText(targetChf: number | null | undefined, currency: string | null): string {
  if (!finite(targetChf)) return '';
  // Waehrung unbekannt -> Zahl ohne Einheit (keine geratene Waehrung).
  return `▲ ${currency ? `${currency} ` : ''}${fmtChfCompactAmount(targetChf)} über Skala`;
}

/**
 * Klartext aus P10/P90 des Endjahres. Leer, wenn Jahr oder Werte fehlen
 * oder P10 > P90 (inkonsistente Daten -> lieber kein Satz als ein falscher).
 */
export function fanRangeSentence(
  year: string | number | null | undefined,
  p10Chf: number | null | undefined,
  p90Chf: number | null | undefined, currency: string | null): string {
  const y = String(year ?? '').trim();
  // Waehrung unbekannt -> kein Satz (lieber keiner als ein falsch beschrifteter).
  if (!currency || !y || !finite(p10Chf) || !finite(p90Chf) || p10Chf > p90Chf) return '';
  // mcq4 (N2): ein Endwert unter null nie als Minusbetrag (customer_terms FAN_RANGE_SENTENCE_GAP_TEXT).
  if (p10Chf < 0) {
    const gap = `${y}: 10-%-Wert Ihres Vermögens ${fanEndValueText(p10Chf, true, currency)}; 90-%-Wert ${fanEndValueText(p90Chf, true, currency)}`;
    return gap.endsWith('.') ? gap : `${gap}.`;
  }
  const lo = fmtChfCompactAmount(p10Chf);
  const hi = fmtChfCompactAmount(p90Chf);
  const MIO = ' Mio.';
  const range =
    lo.endsWith(MIO) && hi.endsWith(MIO)
      ? `${currency} ${lo.slice(0, -MIO.length)} und ${hi}`
      : `${currency} ${lo} und ${currency} ${hi}`;
  const end = range.endsWith('.') ? '' : '.';
  // C-H340-06: wortgleich zu core/customer_terms.FAN_RANGE_SENTENCE_TEXT.
  return `${y} liegen der 10-%- und der 90-%-Wert Ihres Vermögens bei ${range}${end}`;
}

/**
 * Entzerrt Beschriftungen am rechten Rand: Rueckgabe in Eingabereihenfolge,
 * Mindestabstand `gap` (Pixel, y waechst nach unten), moeglichst innerhalb
 * [top, bottom]. Reihenfolge der Labels bleibt erhalten.
 */
export function fanSpreadLabelYs(
  ys: number[],
  gap: number,
  top: number,
  bottom: number,
): number[] {
  const order = ys.map((y, i) => ({ y: Number(y), i })).sort((a, b) => a.y - b.y || a.i - b.i);
  const out = order.map((o) => o.y);
  for (let k = 0; k < out.length; k++) {
    if (k === 0) out[k] = Math.max(out[k], top);
    else out[k] = Math.max(out[k], out[k - 1] + gap);
  }
  for (let k = out.length - 1; k >= 0; k--) {
    if (k === out.length - 1) out[k] = Math.min(out[k], bottom);
    else out[k] = Math.min(out[k], out[k + 1] - gap);
  }
  if (out.length && out[0] < top) {
    const shift = top - out[0];
    for (let k = 0; k < out.length; k++) out[k] += shift;
  }
  const result = new Array<number>(ys.length);
  order.forEach((o, k) => {
    result[o.i] = out[k];
  });
  return result;
}
