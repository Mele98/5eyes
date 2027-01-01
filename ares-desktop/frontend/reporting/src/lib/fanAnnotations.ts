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
import { fmtChfCompactAmount, fmtProbPct, probabilityBps } from './format';

export type FanEndKey = 'p90' | 'p50' | 'p10';

const END_SUFFIX: Record<FanEndKey, string> = {
  p90: 'P90',
  p50: 'Median',
  p10: 'P10',
};

function finite(v: unknown): v is number {
  return typeof v === 'number' && Number.isFinite(v);
}

/** „2.41 Mio. · Median" -- leer bei nicht-endlichem Wert. mcq3: unter null
 * „aufgebraucht · Median" (die Grafik endet bei null, kein Minusbetrag). */
export function fanEndLabelText(chf: number | null | undefined, key: FanEndKey): string {
  if (!finite(chf)) return '';
  return `${chf < 0 ? 'aufgebraucht' : fmtChfCompactAmount(chf)} · ${END_SUFFIX[key] ?? END_SUFFIX.p50}`;
}

/**
 * „Ruhestand · 82 %". Ohne belastbare Wahrscheinlichkeit (null/undefined/
 * nicht-endlich) nur das Label -- nie eine erfundene Prozentzahl.
 * `estimate` = Simulations-Fallback (keine publizierte Optimizer-Evidenz):
 * gekennzeichnet als „Ruhestand · ~82 %".
 */
export function fanGoalPillText(
  label: string | null | undefined,
  probPct: number | null | undefined,
  estimate = false,
): string {
  const l = String(label ?? '').trim() || 'Ziel';
  if (!finite(probPct)) return l;
  return `${l} · ${estimate ? '~' : ''}${fmtProbPct(probPct)}`;
}

/** Publizierte Zielerreichung des Optimizers (goal_achievability-Zeile). */
export interface FanCanonicalGoalProbability {
  /** 0..1 */
  probability?: number | null;
  evaluation_scope?: string | null;
  outside_simulation_horizon?: boolean | null;
}

/**
 * CIO-Entscheid (AA-UX-HONEST-FAN-001, gilt auch fuer #667): kanonische
 * Quelle der Ziel-Pille ist die priorisierte, vom Optimizer publizierte
 * Erfolgswahrscheinlichkeit (goal_achievability, `priority_funded`) --
 * derselbe Wert wie `probability_bps` im Report.
 *  - priority_funded, im Horizont, Wert vorhanden -> {pct, estimate:false}
 *  - priority_funded, aber ausserhalb des Horizonts -> null (nur Label;
 *    die 0 ist eine Konvention, keine Messung)
 *  - keine/keine priorisierte Evidenz -> Simulationswert als Schaetzung
 *    {pct, estimate:true}, sonst null.
 */
export function fanGoalProbability(
  canonical: FanCanonicalGoalProbability | null | undefined,
  simulationPct: number | null | undefined,
): { pct: number; estimate: boolean } | null {
  if (canonical && canonical.evaluation_scope === 'priority_funded') {
    if (canonical.outside_simulation_horizon) return null;
    if (finite(canonical.probability)) {
      // bps-genau wie probability_bps im Report (kein 82.00000000000001); mcq3 (B8): dieselbe Rundung
      return { pct: (probabilityBps(canonical.probability) as number) / 100, estimate: false };
    }
  }
  if (finite(simulationPct)) return { pct: simulationPct, estimate: true };
  return null;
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
