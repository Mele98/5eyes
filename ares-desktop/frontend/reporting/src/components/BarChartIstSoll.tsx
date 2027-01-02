/**
 * U-FE-3: IST-vs-SOLL-Bar-Chart als reusable Component.
 *
 * Editorial-Stil mit dünnen, gleichlangen Bar-Spuren:
 * - IST in Ink (Design-Token `chartPalette.ist`)
 * - SOLL im Brand-Gold (Design-Token `soll`, AA-UX-COLORS-001 -- gleiche
 *   SOLL-Farbe wie die App; Grün bleibt „besser als IST“ vorbehalten)
 * - Asset Allocation (showBands): Farbmarke je Anlageklasse (`assetClass`)
 * - Drift rechts in monospace, tabellarische Ziffern
 * - Optional Toleranzbänder hinter dem SOLL-Bar (Gold-Subtle)
 *
 * REPORT-DRIFT-BAND-COLOR-001 (2026-10-18): Die Drift-Farbe richtet sich
 * nach der TATSAECHLICHEN Bandbreite der Anlageklasse (band_min_bps /
 * band_max_bps bzw. das Backend-Flag `in_band`): ausserhalb = Warnfarbe
 * plus Klartext, innerhalb = neutral. Vorher galt eine fixe 15-pp-Schwelle
 * -- Liquiditaet mit Band 0–10 % und IST 18 % (Drift +8 pp) erschien
 * gruen, obwohl die Position ausserhalb der Bandbreite lag. Die fixe
 * Schwelle bleibt nur fuer Datenreihen OHNE Bandbreite (Sektion 9/10).
 *
 * Wiederverwendet in Sektion 8 (Asset Allocation), 9 (Risikowährungen),
 * 10 (Branchen) — alle drei haben identische Daten-Form.
 */
import { assetClassKey, type AssetClassKey } from '@/design/tokens';
import { formatBpsAsPct } from '@/lib/format';
import { bucketPctMap, bucketShownBpsMap, formatPpDifferenceBps } from '@/lib/presentationRounding';

/** Vollständige Klassennamen (Tailwind-JIT sieht nur Literale). */
const ASSET_CLASS_SWATCH: Record<AssetClassKey, string> = {
  eq: 'bg-ac-eq dark:bg-ac-eq-dark',
  bd: 'bg-ac-bd dark:bg-ac-bd-dark',
  re: 'bg-ac-re dark:bg-ac-re-dark',
  alt: 'bg-ac-alt dark:bg-ac-alt-dark',
  liq: 'bg-ac-liq dark:bg-ac-liq-dark',
  oth: 'bg-ac-oth dark:bg-ac-oth-dark',
};

export interface BarChartItem {
  label: string;
  /** ist1 (H-378 C-H378-04): null = IST unbekannt -- kein Balken, keine Abweichung, kein Bandurteil. */
  ist_bps: number | null;
  soll_bps: number;
  drift_bps: number | null;
  band_min_bps?: number | null;
  band_max_bps?: number | null;
  /** Backend-Bandstatus (depot_check: band_min <= ist <= band_max). */
  in_band?: boolean | null;
}

export interface BarChartIstSollProps {
  items: BarChartItem[];
  /** Toleranzbänder anzeigen (nur bei Asset Allocation, nicht bei FX/Branchen). */
  showBands?: boolean;
  /**
   * Nur fuer Items OHNE Bandbreite: Drift-Schwelle in bps, ab der die
   * Drift-Anzeige rot wird. Default 1500 (15 pp).
   */
  driftThresholdBps?: number;
  /** ist1: Anzeige eines unbekannten IST (Text aus dem Backend, core/customer_terms.py). */
  istUnknownText?: string;
}

export type BandStatus = 'inside' | 'outside';

/**
 * Bandstatus eines Items: 'inside' / 'outside' oder null, wenn keine
 * Bandbreite definiert ist. Das Backend-Flag `in_band` hat Vorrang (eine
 * Quelle der Wahrheit); fehlt es, wird mit derselben Regel wie
 * services/depot_check.py gerechnet: Grenzen inklusive, Band 0/0 = "kein
 * Band definiert".
 */
export function bandStatus(item: BarChartItem): BandStatus | null {
  // ist1: ohne gemessenes IST gibt es kein Bandurteil (eine gemessene 0 schon).
  if (item.ist_bps == null) return null;
  if (item.in_band === true) return 'inside';
  if (item.in_band === false) return 'outside';
  const lo = item.band_min_bps;
  const hi = item.band_max_bps;
  if (lo == null || hi == null || !Number.isFinite(lo) || !Number.isFinite(hi)) return null;
  if (lo === 0 && hi === 0) return null;
  return lo <= item.ist_bps && item.ist_bps <= hi ? 'inside' : 'outside';
}

export function BarChartIstSoll({
  items,
  showBands = false,
  driftThresholdBps = 1500,
  istUnknownText = 'nicht beurteilbar',
}: BarChartIstSollProps) {
  if (items.length === 0) {
    return (
      <p className="italic text-caption text-ink-subtle">
        Keine Datenpunkte erfasst.
      </p>
    );
  }
  // G7 N-894-02: SOLL-Anteile gemeinsam apportioniert (gleiche Regel wie App/PDF).
  const sollRows = items.map((i) => ({ asset_class: i.label, target_weight_bps: i.soll_bps }));
  const sollText = bucketPctMap(sollRows, { typography: 'screen' });
  // H-318b A4: Abweichung aus den angezeigten Quoten (IST half-up, SOLL apportioniert).
  const sollShown = bucketShownBpsMap(sollRows);
  return (
    <div className="space-y-block">
      {items.map((item) => (
        <BarRow
          key={item.label}
          item={item}
          sollText={sollText[item.label] ?? formatBpsAsPct(item.soll_bps)}
          driftText={item.ist_bps == null ? '' : formatPpDifferenceBps(item.ist_bps, sollShown[item.label] ?? item.soll_bps, 1, { typography: 'screen' })}
          istText={item.ist_bps == null ? istUnknownText : formatBpsAsPct(item.ist_bps)}
          showBands={showBands}
          driftThresholdBps={driftThresholdBps}
        />
      ))}
    </div>
  );
}

interface BarRowProps {
  item: BarChartItem;
  sollText: string;
  driftText: string;
  istText: string;
  showBands: boolean;
  driftThresholdBps: number;
}

function BarRow({ item, sollText, driftText, istText, showBands, driftThresholdBps }: BarRowProps) {
  const status = bandStatus(item);
  let driftClass: string;
  if (status === 'outside') {
    driftClass = 'text-status-rot';
  } else if (status === 'inside') {
    driftClass = 'text-ink-muted';
  } else if (item.ist_bps == null) {
    driftClass = 'text-ink-muted';
  } else {
    // Kein Band (Sektion 9/10): bisherige Schwellen-Logik
    const driftAbs = Math.abs(item.drift_bps ?? 0);
    driftClass = 'text-status-gruen';
    if (driftAbs >= driftThresholdBps) {
      driftClass = 'text-status-rot';
    } else if (driftAbs >= driftThresholdBps / 2) {
      driftClass = 'text-status-neutral';
    }
  }

  const istPct = item.ist_bps == null ? 0 : clamp01(item.ist_bps / 10000) * 100;
  const sollPct = clamp01(item.soll_bps / 10000) * 100;
  const hasBand =
    item.band_min_bps != null &&
    item.band_max_bps != null &&
    !(item.band_min_bps === 0 && item.band_max_bps === 0);
  const bandMin = hasBand ? clamp01(item.band_min_bps! / 10000) * 100 : null;
  const bandMax = hasBand ? clamp01(item.band_max_bps! / 10000) * 100 : null;
  const bandSpan = bandMin != null && bandMax != null ? bandMax - bandMin : null;
  const bandText =
    showBands && hasBand
      ? ` · Band ${formatBpsAsPct(item.band_min_bps)} – ${formatBpsAsPct(item.band_max_bps)}`
      : '';

  return (
    <div
      className="grid grid-cols-[minmax(6rem,9rem)_minmax(0,1fr)_minmax(4rem,6rem)] items-center gap-4"
      data-testid={`bar-row-${item.label}`}
      data-band-status={status ?? 'none'}
    >
      <div className="flex items-center gap-2 text-caption font-semibold text-ink">
        {showBands ? (
          <span
            aria-hidden="true"
            data-testid="bar-swatch"
            data-asset-class={assetClassKey(item.label)}
            className={`inline-block h-2 w-2 shrink-0 rounded-sm ${ASSET_CLASS_SWATCH[assetClassKey(item.label)]}`}
          />
        ) : null}
        <span>{item.label}</span>
      </div>

      <div className="space-y-2">
        <Track
          label={`IST  ${istText}`}
          fillPct={istPct}
          fillClass="bg-ink dark:bg-canvas"
          testId="bar-ist-fill"
          hideFill={item.ist_bps == null}
        />
        <Track
          label={`SOLL ${sollText}${bandText}`}
          fillPct={sollPct}
          fillClass="bg-soll dark:bg-soll-dark"
          testId="bar-soll-fill"
          bandStartPct={showBands && bandMin != null ? bandMin : null}
          bandSpanPct={showBands && bandSpan != null ? bandSpan : null}
        />
      </div>

      <div className={`text-right font-mono tabular-nums text-caption ${driftClass}`}>
        <div data-testid="bar-drift">{driftText}</div>
        {status === 'outside' ? (
          <div className="font-sans text-micro uppercase tracking-wider">
            ausserhalb Band
          </div>
        ) : null}
      </div>
    </div>
  );
}

interface TrackProps {
  label: string;
  fillPct: number;
  fillClass: string;
  testId: string;
  /** Wenn gesetzt: Tolerance-Band als hellere Schicht. */
  bandStartPct?: number | null;
  bandSpanPct?: number | null;
  /** ist1: kein Balken fuer ein unbekanntes IST. */
  hideFill?: boolean;
}

function Track({
  label,
  fillPct,
  fillClass,
  testId,
  bandStartPct,
  bandSpanPct,
  hideFill = false,
}: TrackProps) {
  return (
    <div className="space-y-1">
      <div className="text-micro uppercase tracking-widest tabular-nums text-ink-subtle">
        {label}
      </div>
      <div className="relative h-1.5 w-full overflow-hidden rounded-full bg-canvas-subtle">
        {bandStartPct != null && bandSpanPct != null && bandSpanPct > 0 ? (
          <div
            aria-hidden="true"
            className="absolute inset-y-0 bg-gold-subtle/40"
            style={{
              left: `${bandStartPct}%`,
              width: `${bandSpanPct}%`,
            }}
          />
        ) : null}
        {hideFill ? null : (
          <div
            data-testid={testId}
            className={`absolute inset-y-0 left-0 ${fillClass}`}
            style={{ width: `${fillPct}%` }}
          />
        )}
      </div>
    </div>
  );
}

function clamp01(value: number): number {
  if (!Number.isFinite(value)) return 0;
  if (value < 0) return 0;
  if (value > 1) return 1;
  return value;
}
