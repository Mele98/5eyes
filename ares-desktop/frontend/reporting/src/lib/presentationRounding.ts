/**
 * G7 -- gemeinsamer Rundungsformatter (Policy "ares-rounding/1") fuer den
 * React-Report. Identischer Vertrag zu
 *   - ares-backend/core/presentation_rounding.py (PDF/Backend)
 *   - ares-desktop/frontend/presentation-rounding.js  (Classic-App)
 * gekoppelt ueber den Golden-Vektor
 * ares-backend/core/presentation_rounding_golden.json (presentationRounding.test.ts
 * und test_presentation_rounding_parity.py lesen ihn).
 *
 * Exakte Dezimalarithmetik (BigInt), ROUND_HALF_UP symmetrisch, kein
 * toFixed/Math.round auf Anzeigewerten; Zahlen ueber String(n). Auf 0
 * gerundet ohne Vorzeichen; Apostroph U+0027; keine Angabe -> U+2014.
 * Typografie "screen" (Default, App): Minus U+2212, U+00A0 vor "%".
 */

export const POLICY_VERSION = 'ares-rounding/1';
export const NO_VALUE = '—';
export const CANONICAL_ASSET_CLASS_ORDER = [
  'equities', 'bonds', 'real_estate', 'alternatives', 'liquidity',
] as const;

export type Typography = 'plain' | 'screen';
export interface FormatOptions { typography?: Typography; signed?: boolean }
interface Dec { neg: boolean; coef: bigint; exp: number }
export type Numeric = number | string | bigint | null | undefined;

const TYPO: Record<Typography, { minus: string; pctSep: string }> = {
  plain: { minus: '-', pctSep: ' ' },
  screen: { minus: '−', pctSep: ' ' },
};
export const CURRENCY_EXPONENTS: Record<string, number> = {
  CHF: 2, EUR: 2, USD: 2, GBP: 2, SEK: 2, NOK: 2, DKK: 2, CAD: 2, AUD: 2, JPY: 0,
};
const NUM_RE = /^([+-]?)(\d*)(?:\.(\d*))?(?:e([+-]?\d+))?$/i;
const ZERO = BigInt(0);
const ONE = BigInt(1);
const TWO = BigInt(2);
const TEN = BigInt(10);

function glyphs(t?: Typography) {
  return TYPO[t ?? 'screen'];
}
function pow10(n: number): bigint {
  let r = ONE;
  for (let i = 0; i < n; i += 1) r *= TEN;
  return r;
}
function isDec(v: unknown): v is Dec {
  return typeof v === 'object' && v !== null && typeof (v as Dec).coef === 'bigint';
}

export function toDecimal(value: Numeric | Dec): Dec | null {
  if (value === null || value === undefined || typeof value === 'boolean') return null;
  if (isDec(value)) return value;
  if (typeof value === 'bigint') return { neg: value < ZERO, coef: value < ZERO ? -value : value, exp: 0 };
  let s: string;
  if (typeof value === 'number') {
    if (!Number.isFinite(value)) return null;
    s = String(value);
  } else {
    s = String(value).trim();
    if (!s) return null;
  }
  const m = NUM_RE.exec(s);
  if (!m || (m[2] === '' && (m[3] === undefined || m[3] === ''))) return null;
  const frac = m[3] ?? '';
  const coef = BigInt((m[2] || '0') + frac);
  return { neg: m[1] === '-' && coef !== ZERO, coef, exp: (m[4] ? parseInt(m[4], 10) : 0) - frac.length };
}
function scale(d: Dec, k: number): Dec {
  return { neg: d.neg, coef: d.coef, exp: d.exp + k };
}
function roundUnits(d: Dec, decimals: number): { neg: boolean; units: bigint } {
  const shift = d.exp + decimals;
  let units: bigint;
  if (shift >= 0) units = d.coef * pow10(shift);
  else {
    const p = pow10(-shift);
    const q = d.coef / p;
    const r = d.coef % p;
    units = TWO * r >= p ? q + ONE : q;
  }
  return { neg: d.neg && units !== ZERO, units };
}
function group(intDigits: string): string {
  return intDigits.replace(/\B(?=(\d{3})+(?!\d))/g, "'");
}
function digits(units: bigint, decimals: number): string {
  let s = units.toString();
  if (decimals <= 0) return group(s);
  while (s.length <= decimals) s = `0${s}`;
  return `${group(s.slice(0, s.length - decimals))}.${s.slice(s.length - decimals)}`;
}

export function formatDecimal(value: Numeric | Dec, decimals = 0, opts: FormatOptions = {}): string {
  const d = toDecimal(value);
  if (!d) return NO_VALUE;
  const r = roundUnits(d, decimals);
  const body = digits(r.units, decimals);
  if (r.neg) return glyphs(opts.typography).minus + body;
  if (opts.signed && r.units !== ZERO) return `+${body}`;
  return body;
}
export function formatPercent(valuePct: Numeric | Dec, decimals = 1, opts: FormatOptions = {}): string {
  const core = formatDecimal(valuePct, decimals, opts);
  return core === NO_VALUE ? core : `${core}${glyphs(opts.typography).pctSep}%`;
}
export function formatPercentBps(bps: Numeric, decimals = 1, opts: FormatOptions = {}): string {
  const d = toDecimal(bps);
  if (!d) return NO_VALUE;
  return formatPercent(scale(d, -2), decimals, opts);
}
/** H-318b A2: Differenz zweier Quoten in Prozentpunkten (EINE Einheit, = PDF/Classic). */
export function formatPpBps(bps: Numeric | Dec, decimals = 1, opts: FormatOptions = {}): string {
  const d = toDecimal(bps);
  if (!d) return NO_VALUE;
  return `${formatDecimal(scale(d, -2), decimals, { typography: opts.typography, signed: true })}${glyphs(opts.typography).pctSep}Pp`;
}
/** H-318b A4: Abweichung aus den ANGEZEIGTEN Quoten (half-up je Zelle), damit die Zeile aufgeht. */
export function formatPpDifferenceBps(aBps: Numeric, bBps: Numeric, decimals = 1, opts: FormatOptions = {}): string {
  const a = toDecimal(aBps);
  const b = toDecimal(bBps);
  if (!a || !b) return NO_VALUE;
  const ra = roundUnits(scale(a, -2), decimals);
  const rb = roundUnits(scale(b, -2), decimals);
  const diff = (ra.neg ? -ra.units : ra.units) - (rb.neg ? -rb.units : rb.units);
  return formatPpBps({ neg: diff < ZERO, coef: diff < ZERO ? -diff : diff, exp: 2 - decimals }, decimals, opts);
}
/** H-318c P2-5 (Bankpraxis): nie 100 % bzw. 0 %, ausser exakt:
 * >= 99.5 -> "> 99 %", ]0, 0.5] -> "< 1 %". */
export function formatProbabilityPct(valuePct: Numeric, opts: FormatOptions = {}): string {
  const v = valuePct === null || valuePct === undefined || valuePct === '' ? NaN : Number(valuePct);
  const sep = glyphs(opts.typography).pctSep;
  if (v >= 99.5 && v < 100) return `>${sep}99${sep}%`;
  if (v > 0 && v <= 0.5) return `<${sep}1${sep}%`;
  return formatPercent(valuePct, 0, opts);
}
/** H-358 N1: Erfolgs-Wkt. eines Ziels neben seinem Fehlbetrag (P25). Exakter Anteil >= 3/4
 * <=> Fehlbetrag 0 (wie core/presentation_rounding.format_goal_probability_pct): bei
 * Fehlbetrag > 0 und gerundet «75 %» steht «< 75 %». */
// H-358 w4g5: EINE Regel fuer jede Wahrscheinlichkeit: 0..1 -> ganze bps exakt half-up
// (Zahl ueber String(n) = Python repr), nur exakt 0/1 wird 0/10000 (H-318c).
function clampProbabilityBps(bps: number, positive: boolean, belowOne: boolean): number {
  const b = Math.max(0, Math.min(10000, bps));
  if (belowOne && b >= 10000) return 9999;
  if (positive && b <= 0) return 1;
  return b;
}

// H-365 N-c4 (= Python _faithful_bps): ganze Prozent einstufig aus dem exakten Wert --
// half-up, ausser eine Halbstelle x50 aus einem kleineren Wert (-> x49) bzw. knapp ueber
// 0.5 % (-> 51); Fehler < 1 bp.
function faithfulBps(num: bigint, den: bigint): bigint {
  let units = (TWO * num + den) / (TWO * den);
  if (units % BigInt(100) === BigInt(50) && units * den !== num) {
    if (num < units * den) units -= ONE;
    else if (units === BigInt(50)) units = BigInt(51);
  }
  return units;
}

export function probabilityBps(probability: Numeric | Dec): number | null {
  const d = toDecimal(probability);
  if (d === null) return null;
  if (d.neg && d.coef !== ZERO) return 0;
  const shift = d.exp + 4;
  const r = { units: shift >= 0 ? faithfulBps(d.coef * pow10(shift), ONE) : faithfulBps(d.coef, pow10(-shift)) };
  const belowOne = d.neg || (d.exp >= 0 ? d.coef * pow10(d.exp) < ONE : d.coef < pow10(-d.exp));
  return clampProbabilityBps(Number(r.units), !d.neg && d.coef !== ZERO, belowOne);
}

export function shareProbabilityBps(numerator: number, denominator: number): number | null {
  const den = Math.trunc(Number(denominator));
  let num = Math.trunc(Number(numerator));
  if (!(den > 0)) return null;
  num = Math.max(0, Math.min(den, num));
  return clampProbabilityBps(Number(faithfulBps(BigInt(10000) * BigInt(num), BigInt(den))), num > 0, num < den);
}

export function formatGoalProbabilityPct(
  valuePct: Numeric,
  shortfallP25Rappen: number | null | undefined,
  opts: FormatOptions = {},
): string {
  const text = formatProbabilityPct(valuePct, opts);
  if (shortfallP25Rappen == null || !(Number(shortfallP25Rappen) > 0)) return text;
  const sep = glyphs(opts.typography).pctSep;
  return text === formatProbabilityPct(75, opts) ? `<${sep}75${sep}%` : text;
}
export function currencyExponent(currency: string): number {
  const c = String(currency ?? '').toUpperCase().trim();
  if (!(c in CURRENCY_EXPONENTS)) throw new Error(`Minor-Unit-Exponent unbekannt: ${currency}`);
  return CURRENCY_EXPONENTS[c];
}
/** N-894-01: Speicher-Exponent aller *_rappen-Felder (auch JPY). */
export const STORAGE_EXPONENT = 2;
function requireInt(v: unknown, what: string): number {
  // N-894-07: wie Python -- nur Integer-Zahl oder Dezimalliteral; bool/''/null/"0x10" werfen.
  if (typeof v === 'string' && !/^[+-]?\d+(\.0*)?$/.test(v.trim())) throw new Error(`${what}: Ganzzahl erwartet`);
  const n = typeof v === 'string' ? Number(v.trim()) : v;
  if (typeof n !== 'number' || !Number.isFinite(n) || Math.floor(n) !== n) throw new Error(`${what}: Ganzzahl erwartet`);
  return n;
}
export function displayDecimals(currency: string): number {
  return minorExponent(currency);
}
/** Gespeicherter Ares-Betrag (Exponent 2) -> Anzeige, hoechstens ISO-Nachkommastellen. */
export function formatStoredAmount(rappen: Numeric, currency: string, decimals = 0, opts: FormatOptions = {}): string {
  const unit = String(currency ?? '').toUpperCase().trim();
  if (!unit) throw new Error('Waehrung ist Pflicht');
  return formatMoneyMinor(rappen, unit, STORAGE_EXPONENT, Math.min(decimals, displayDecimals(unit)), opts);
}
export function minorExponent(currency: string): number {
  const c = String(currency ?? '').toUpperCase().trim();
  return c in CURRENCY_EXPONENTS ? CURRENCY_EXPONENTS[c] : 2;
}
function unitOf(currency: string): string {
  const c = String(currency ?? '').toUpperCase().trim();
  if (!c) throw new Error('Waehrung ist Pflicht');
  return c;
}
export function formatMoneyMinor(
  minor: Numeric, currency: string, exponent: number, decimals: number | null = null,
  opts: FormatOptions = {},
): string {
  const unit = unitOf(currency);
  const d = toDecimal(minor);
  if (!d) return NO_VALUE;
  const shown = decimals == null ? exponent : decimals;
  return `${unit} ${formatDecimal(scale(d, -exponent), shown, opts)}`;
}
export function formatSignedMoneyMinor(
  minor: Numeric, currency: string, exponent: number, decimals: number | null = null,
  opts: FormatOptions = {},
): string {
  const unit = unitOf(currency);
  const d = toDecimal(minor);
  if (!d) return NO_VALUE;
  const shown = decimals == null ? exponent : decimals;
  const r = roundUnits(scale(d, -exponent), shown);
  const body = digits(r.units, shown);
  if (r.units === ZERO) return `${unit} ${body}`;
  return `${r.neg ? glyphs(opts.typography).minus : '+'}${unit} ${body}`;
}
function absGreaterEqualMillion(d: Dec): boolean {
  const shift = d.exp - 6;
  if (shift >= 0) return d.coef !== ZERO;
  return d.coef >= pow10(-shift);
}
export function formatCompactAmount(major: Numeric | Dec, opts: FormatOptions = {}): string {
  const d = toDecimal(major);
  if (!d) return NO_VALUE;
  if (absGreaterEqualMillion(d)) return `${formatDecimal(scale(d, -6), 2, opts)} Mio.`;
  return formatDecimal(d, 0, opts);
}
export function formatMoneyCompactMinor(
  minor: Numeric, currency: string, exponent: number, opts: FormatOptions = {},
): string {
  const unit = String(currency ?? '').toUpperCase().trim();
  const d = toDecimal(minor);
  if (!d) return NO_VALUE;
  return `${unit} ${formatCompactAmount(scale(d, -exponent), opts)}`;
}

/** Largest Remainder; Einheit = 10^-decimals Prozent; Gleichstand = Eingabereihenfolge. */
export function apportionUnits(values: Numeric[], decimals: number, targetUnits: bigint | null): bigint[] {
  const ds = values.map((v) => {
    const d = toDecimal(v);
    if (!d) throw new Error('Apportionierung braucht Werte');
    if (d.neg) throw new Error('Apportionierung nur fuer nicht-negative Gewichte');
    return scale(d, decimals - 2);
  });
  let e = 0;
  ds.forEach((d) => { if (d.exp < e) e = d.exp; });
  const p = pow10(-e);
  const ints = ds.map((d) => d.coef * pow10(d.exp - e));
  const units = ints.map((v) => v / p);
  const rems = ints.map((v) => v % p);
  const sum = ints.reduce((a, b) => a + b, ZERO);
  const target = targetUnits ?? roundUnits({ neg: false, coef: sum, exp: e }, 0).units;
  const missing = target - units.reduce((a, b) => a + b, ZERO);
  const withRem = rems.filter((r) => r !== ZERO).length;
  if (missing < ZERO || missing > BigInt(withRem)) throw new Error('Ziel der Apportionierung unvereinbar');
  const order = units.map((_, i) => i).sort((a, b) => {
    if (rems[a] !== rems[b]) return rems[a] > rems[b] ? -1 : 1;
    return a - b;
  });
  for (let k = 0; BigInt(k) < missing; k += 1) units[order[k]] += ONE;
  return units;
}
function targetUnitsFromDisplay(targetDisplay: Numeric, decimals: number): bigint | null {
  if (targetDisplay === null || targetDisplay === undefined) return null;
  const d = toDecimal(targetDisplay);
  if (!d) throw new Error('targetDisplay fehlt');
  return roundUnits(d, decimals).units;
}
function unitsToDecimal(u: bigint, decimals: number): Dec {
  return { neg: false, coef: u, exp: -decimals };
}
export function formatApportionedPercentBps(
  values: Numeric[], decimals = 1, opts: FormatOptions & { targetDisplay?: Numeric } = {},
): string[] {
  const units = apportionUnits(values, decimals, targetUnitsFromDisplay(opts.targetDisplay, decimals));
  return units.map((u) => formatPercent(unitsToDecimal(u, decimals), decimals, opts));
}
const ASSET_KEYS: Record<string, string> = {
  aktien: 'equities', equities: 'equities', obligationen: 'bonds', anleihen: 'bonds', bonds: 'bonds',
  immobilien: 'real_estate', real_estate: 'real_estate', 'real estate': 'real_estate', alternative: 'alternatives',
  alternativen: 'alternatives', alternatives: 'alternatives', liquiditaet: 'liquidity', 'liquidität': 'liquidity',
  liquidity: 'liquidity',
};
export function assetClassKey(label: unknown): string {
  const raw = String(label ?? '').trim();
  return ASSET_KEYS[raw.toLowerCase()] ?? raw;
}
function wholeUnits(minor: Numeric, exponent: number): bigint {
  const d = toDecimal(minor);
  if (!d) return ZERO;
  const r = roundUnits(scale(d, -exponent), 0);
  return r.neg ? -r.units : r.units;
}
/** Largest Remainder; Gleichstand: groesseres Gewicht, dann Label, dann Position. */
export function splitLargestRemainder(total: bigint, weights: Numeric[], labels: string[]): bigint[] {
  const clean = weights.map((w) => BigInt(Math.max(0, requireInt(w, 'Gewicht'))));
  const sum = clean.reduce((a, b) => a + b, ZERO);
  if (sum <= ZERO || total <= ZERO) return clean.map(() => ZERO);
  const floors = clean.map((w) => (total * w) / sum);
  const rems = clean.map((w) => (total * w) % sum);
  const order = clean.map((_, i) => i).sort((a, b) => {
    if (rems[a] !== rems[b]) return rems[a] > rems[b] ? -1 : 1;
    if (clean[a] !== clean[b]) return clean[a] > clean[b] ? -1 : 1;
    if (labels[a] !== labels[b]) return labels[a] < labels[b] ? -1 : 1;
    return a - b;
  });
  const missing = total - floors.reduce((a, b) => a + b, ZERO);
  for (let k = 0; BigInt(k) < missing; k += 1) floors[order[k]] += ONE;
  return floors;
}
/** Soll-Betraege in ganzen Einheiten (identisch zu core/presentation_rounding.py). */
export function presentationAmounts(
  advisoryMinor: Numeric, baseMinor: Numeric, weights: Numeric[], labels: unknown[], exponent = STORAGE_EXPONENT,
) {
  const adv = Math.max(0, requireInt(advisoryMinor, 'Beratungsvermoegen'));
  const baseRaw = baseMinor === null || baseMinor === undefined ? adv : Math.max(0, requireInt(baseMinor, 'Strategiebasis'));
  const base = wholeUnits(Math.min(baseRaw, adv), exponent);
  const advisory = wholeUnits(adv, exponent);
  const keys = labels.map(assetClassKey);
  const buckets = base > ZERO ? splitLargestRemainder(base, weights, keys) : keys.map(() => ZERO);
  const reserve = advisory - base;
  return {
    advisory: Number(advisory), base: Number(base), reserve: Number(reserve > ZERO ? reserve : ZERO),
    buckets: buckets.map((u) => Number(u)),
  };
}
export function canonicalRank(key: string): number {
  const i = (CANONICAL_ASSET_CLASS_ORDER as readonly string[]).indexOf(String(key ?? ''));
  return i < 0 ? CANONICAL_ASSET_CLASS_ORDER.length : i;
}
/** N-894-02: Soll-Anteile einer Bucket-Liste gemeinsam apportionieren -> Map asset_class -> Anzeige. */
export function bucketPctMap(
  buckets: { asset_class?: string | null; target_weight_bps?: number | null }[] | null | undefined,
  opts: FormatOptions = {},
): Record<string, string> {
  const list = (buckets ?? []).map((b, i) => ({ b, i }))
    .filter((x) => x.b && Number(x.b.target_weight_bps) > 0)
    .sort((x, y) => (canonicalRank(assetClassKey(x.b.asset_class)) - canonicalRank(assetClassKey(y.b.asset_class))) || (x.i - y.i));
  const out: Record<string, string> = {};
  if (!list.length) return out;
  const shown = formatApportionedPercentBps(list.map((x) => Math.round(Number(x.b.target_weight_bps))), 1, opts);
  list.forEach((x, k) => {
    out[String(x.b.asset_class)] = shown[k];
    out[assetClassKey(x.b.asset_class)] = shown[k];
  });
  return out;
}
/** H-318b A4: dieselbe Soll-Anzeige wie ``bucketPctMap`` als bps (Vielfaches von 10). */
export function bucketShownBpsMap(
  buckets: { asset_class?: string | null; target_weight_bps?: number | null }[] | null | undefined,
): Record<string, number> {
  const list = (buckets ?? []).map((b, i) => ({ b, i }))
    .filter((x) => x.b && Number(x.b.target_weight_bps) > 0)
    .sort((x, y) => (canonicalRank(assetClassKey(x.b.asset_class)) - canonicalRank(assetClassKey(y.b.asset_class))) || (x.i - y.i));
  const out: Record<string, number> = {};
  if (!list.length) return out;
  const units = apportionUnits(list.map((x) => Math.round(Number(x.b.target_weight_bps))), 1, null);
  list.forEach((x, k) => { out[String(x.b.asset_class)] = Number(units[k]) * 10; });
  return out;
}
export function presentationArtifact(raw: unknown, unit: string, display: string) {
  return { raw, unit, policy_version: POLICY_VERSION, display };
}

/** Golden-Fall ausfuehren (gleiche Funktionsnamen wie Python/Classic). */
function probabilityCase(bps: number | null, shortfall: number | null, o: FormatOptions): string[] {
  return [bps === null ? NO_VALUE : String(bps), bps === null ? NO_VALUE : formatGoalProbabilityPct(bps / 100, shortfall, o)];
}

export function runCase(fn: string, args: unknown[], typography: Typography): string | string[] {
  const o: FormatOptions = { typography };
  const a = args as Numeric[];
  const opt = (i: number, dflt: number) => (args.length > i ? Number(args[i]) : dflt);
  switch (fn) {
    case 'number': return formatDecimal(a[0], opt(1, 0), o);
    case 'signed_number': return formatDecimal(a[0], opt(1, 0), { typography, signed: true });
    case 'percent_bps': return formatPercentBps(a[0], opt(1, 1), o);
    case 'signed_percent_bps': return formatPercentBps(a[0], opt(1, 1), { typography, signed: true });
    case 'pp_bps': return formatPpBps(a[0], opt(1, 1), o);
    case 'pp_difference_bps': return formatPpDifferenceBps(a[0], a[1], opt(2, 1), o);
    case 'percent': return formatPercent(a[0], opt(1, 1), o);
    case 'probability_pct': return formatProbabilityPct(a[0], o);
    case 'goal_probability_pct': return formatGoalProbabilityPct(a[0], a[1] as number | null, o);
    case 'probability_bps': return probabilityCase(probabilityBps(a[0]), args.length > 1 ? (args[1] as number | null) : null, o);
    case 'share_probability_bps':
      return probabilityCase(shareProbabilityBps(Number(a[0]), Number(a[1])), args.length > 2 ? (args[2] as number | null) : null, o);
    case 'money_minor':
      return formatMoneyMinor(a[0], String(args[1]), Number(args[2]), args.length > 3 ? Number(args[3]) : null, o);
    case 'signed_money_minor':
      return formatSignedMoneyMinor(a[0], String(args[1]), Number(args[2]), args.length > 3 ? Number(args[3]) : null, o);
    case 'money_compact_minor': return formatMoneyCompactMinor(a[0], String(args[1]), Number(args[2]), o);
    case 'apportion_percent_bps':
      return formatApportionedPercentBps(args[0] as Numeric[], Number(args[1]), {
        typography, targetDisplay: args.length > 2 ? (args[2] as Numeric) : null,
      });
    case 'stored_amount':
      return formatStoredAmount(a[0], String(args[1]), opt(2, 0), o);
    case 'presentation_amounts': {
      const pa = presentationAmounts(a[0], a[1], args[2] as Numeric[], args[3] as unknown[], opt(4, 2));
      return [String(pa.advisory), String(pa.base), String(pa.reserve), ...pa.buckets.map(String)];
    }
    case 'apportioned_sum': {
      const n = opt(1, 1);
      const u = apportionUnits(args[0] as Numeric[], n, null).reduce((x, y) => x + y, ZERO);
      return formatPercent(unitsToDecimal(u, n), n, o);
    }
    default: throw new Error(`unbekannte Golden-Funktion ${fn}`);
  }
}
