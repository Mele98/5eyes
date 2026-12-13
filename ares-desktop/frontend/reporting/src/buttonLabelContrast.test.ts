/**
 * H-282 P2-3: unsichtbare Knopfbeschriftungen in der Reporting-App.
 *
 * Befund (Kaeuferpruefung, Belege audit-a-ui/shots/sub_crm.png,
 * sub_mandat.png, rep_dark.png): Speichern-/Suchen-Knoepfe der Editoren
 * waren ein dunkler Block ohne lesbare Beschriftung, und im Dunkelmodus
 * verschwand der aktive Navigationspunkt.
 *
 * Ursachen:
 *  1. `text-paper`, `bg-paper`, `text-ink-soft`, `hover:bg-ink-soft` sind
 *     KEINE Tokens der Tailwind-Konfiguration. Tailwind erzeugt fuer
 *     unbekannte Farben stillschweigend keine Regel; die Beschriftung erbt
 *     dann `text-ink` (#0F1C2E) auf `bg-ink` (#0F1C2E) = Kontrast 1:1.
 *  2. Die Seitenleiste nutzte `bg-canvas/95`. Die Dunkelmodus-Regeln in
 *     globals.css ueberschreiben nur `.bg-canvas`, nicht die Variante mit
 *     Deckkraft; die Leiste blieb hell, waehrend `text-ink` hell wurde.
 *
 * Der Test prueft statisch am Quelltext:
 *  a) jede Farbklasse (bg-/text-/border-/ring-) loest auf ein Token der
 *     aufgeloesten Tailwind-Konfiguration auf;
 *  b) jeder <button> erreicht WCAG AA (>= 4.5:1) zwischen Beschriftung und
 *     Hintergrund, hell und dunkel;
 *  c) jede verwendete Canvas-Hintergrundklasse hat eine Dunkelmodus-Regel
 *     (oder eine eigene dark:-Variante).
 */
import { describe, it, expect } from 'vitest';
import { readFileSync, readdirSync, statSync } from 'node:fs';
import { resolve, dirname, join, relative } from 'node:path';
import { fileURLToPath } from 'node:url';
import resolveConfig from 'tailwindcss/resolveConfig';
import type { Config } from 'tailwindcss';

const __dirname = dirname(fileURLToPath(import.meta.url));
const SRC = __dirname;
const GLOBALS_CSS = readFileSync(resolve(SRC, 'styles/globals.css'), 'utf-8');

// tailwind.config.ts gehoert zum Node-Teilprojekt (tsconfig.node.json);
// dynamisch laden, damit `tsc --noEmit` ueber src/ keine Projektgrenze kreuzt.
const CONFIG_PATH = '../tailwind.config' + '.ts';
const tailwindConfig = ((await import(/* @vite-ignore */ CONFIG_PATH)) as { default: Config }).default;

type ColorTree = { [key: string]: string | ColorTree };
const theme = resolveConfig(tailwindConfig).theme as unknown as {
  colors: ColorTree;
  fontSize: Record<string, unknown>;
};

/** Flache Farbtabelle wie Tailwind sie benennt (ink, ink-muted, ac-eq-dark ...). */
function flatten(tree: ColorTree, prefix = ''): Map<string, string> {
  const out = new Map<string, string>();
  for (const [k, v] of Object.entries(tree)) {
    const name = k === 'DEFAULT' ? prefix : prefix ? `${prefix}-${k}` : k;
    if (typeof v === 'string') out.set(name, v);
    else for (const [n, c] of flatten(v, name)) out.set(n, c);
  }
  return out;
}
const COLORS = flatten(theme.colors);

function sourceFiles(folder: string): string[] {
  const out: string[] = [];
  for (const entry of readdirSync(folder)) {
    const full = join(folder, entry);
    if (statSync(full).isDirectory()) {
      if (entry === '__fixtures__' || entry === 'test') continue;
      out.push(...sourceFiles(full));
    } else if (/\.tsx?$/.test(entry) && !/\.test\.tsx?$/.test(entry) && !entry.endsWith('.d.ts')) {
      out.push(full);
    }
  }
  return out;
}
const FILES = sourceFiles(SRC).map((f) => ({ file: relative(SRC, f), text: readFileSync(f, 'utf-8') }));

// Nicht-Farb-Utilities mit denselben Praefixen.
const TEXT_NON_COLOR = new Set([
  'left', 'right', 'center', 'justify', 'start', 'end', 'wrap', 'nowrap', 'balance', 'pretty', 'ellipsis', 'clip',
  ...Object.keys(theme.fontSize),
]);
const BORDER_NON_COLOR = /^(?:[0-9]+|[xytrblse](?:-[0-9]+)?|solid|dashed|dotted|double|none|hidden|collapse|separate|spacing.*)$/;
const RING_NON_COLOR = /^(?:[0-9]+|inset|offset(?:-[0-9]+)?)$/;
const BG_NON_COLOR = /^(?:none|fixed|local|scroll|clip-.*|origin-.*|no-repeat|repeat.*|cover|contain|auto|center|top|bottom|left|right|left-.*|right-.*|gradient-.*|blend-.*)$/;
const SPECIAL = new Set(['transparent', 'current', 'inherit', 'black', 'white']);

const CLASS_RE = /(?<![\w-])((?:[a-z-]+:)*)(bg|text|border|ring|ring-offset)-([a-z][a-z0-9-]*)(?:\/(\d+))?(?![\w-])/g;

function isColorName(name: string): boolean {
  return COLORS.has(name) || SPECIAL.has(name);
}

/** className-Literale (auch mehrzeilige Template-Strings ohne ${}). */
function classLiterals(text: string): string[] {
  const out: string[] = [];
  const re = /className=(?:"([^"]*)"|\{\s*`([^`]*)`\s*\}|\{\s*'([^']*)'\s*\})/g;
  let m: RegExpExecArray | null;
  while ((m = re.exec(text))) out.push(m[1] ?? m[2] ?? m[3] ?? '');
  // Klassenlisten in Arrays/Objekten ('...'), z.B. Sidebar/BarChart-Mappings
  const strRe = /'([^'\n]*\b(?:bg|text|border)-[^'\n]*)'/g;
  while ((m = strRe.exec(text))) out.push(m[1]);
  return out;
}

describe('H-282 P2-3: Farbklassen loesen auf Tokens auf', () => {
  it('keine unbekannte Farbe (z.B. text-paper) in den Quellen', () => {
    const unknown: string[] = [];
    for (const { file, text } of FILES) {
      for (const lit of classLiterals(text)) {
        for (const m of lit.matchAll(CLASS_RE)) {
          const [, , kind, value] = m;
          if (kind === 'text' && TEXT_NON_COLOR.has(value)) continue;
          if (kind === 'border' && BORDER_NON_COLOR.test(value)) continue;
          if (kind === 'ring' && RING_NON_COLOR.test(value)) continue;
          if (kind === 'bg' && BG_NON_COLOR.test(value)) continue;
          if (!isColorName(value)) unknown.push(`${file}: ${m[0]}`);
        }
      }
    }
    expect([...new Set(unknown)]).toEqual([]);
  });
});

// ---------------------------------------------------------------- Kontrast
function hexToRgb(hex: string): [number, number, number] {
  const h = hex.replace('#', '');
  const full = h.length === 3 ? h.split('').map((c) => c + c).join('') : h;
  return [0, 2, 4].map((i) => parseInt(full.slice(i, i + 2), 16)) as [number, number, number];
}
function luminance(hex: string): number {
  const [r, g, b] = hexToRgb(hex).map((v) => {
    const c = v / 255;
    return c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
  });
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}
export function contrastRatio(a: string, b: string): number {
  const [hi, lo] = [luminance(a), luminance(b)].sort((x, y) => y - x);
  return (hi + 0.05) / (lo + 0.05);
}

/** Dunkelmodus-Ueberschreibungen aus globals.css: `html.dark .bg-canvas { background-color: #... }`. */
function darkOverrides(): Map<string, string> {
  const out = new Map<string, string>();
  const re = /((?:html\.dark\s+\.[\w\\/-]+\s*,?\s*)+)\{\s*(background-color|color|border-color):\s*(#[0-9A-Fa-f]{3,6})/g;
  for (const m of GLOBALS_CSS.matchAll(re)) {
    for (const sel of m[1].matchAll(/html\.dark\s+\.([\w\\/-]+)/g)) out.set(sel[1].replace(/\\/g, ''), m[3]);
  }
  return out;
}
const DARK = darkOverrides();
const PAGE = {
  light: { bg: COLORS.get('canvas')!, fg: COLORS.get('ink')! },
  dark: { bg: '#0F1C2E', fg: '#FAFAF6' },
};

/** Aufgeloeste Farbe einer Klasse in einem Modus (ohne Varianten). */
function resolveColor(kind: 'bg' | 'text', classes: string[], mode: 'light' | 'dark'): string | null {
  const pick = (prefix: string) => {
    const re = new RegExp(`^${prefix}${kind}-([a-z][a-z0-9-]*)$`);
    for (const c of classes) {
      const m = re.exec(c);
      if (m && isColorName(m[1]) && !(kind === 'text' && TEXT_NON_COLOR.has(m[1]))) return m[1];
    }
    return null;
  };
  // Reihenfolge wie im Browser: `html.dark .bg-x` (0,2,1) schlaegt
  // `.dark .dark\:bg-y` (0,2,0); diese schlaegt die Basisklasse.
  const base = pick('');
  if (mode === 'dark') {
    const o = base ? DARK.get(`${kind}-${base}`) : undefined;
    if (o) return o;
    const d = pick('dark:');
    if (d) return COLORS.get(d) ?? null;
  }
  if (!base) return null;
  return base === 'white' ? '#FFFFFF' : base === 'black' ? '#000000' : COLORS.get(base) ?? null;
}

function buttons(): { file: string; line: number; classes: string[] }[] {
  const out: { file: string; line: number; classes: string[] }[] = [];
  for (const { file, text } of FILES) {
    const re = /<button\b([\s\S]*?)>/g;
    let m: RegExpExecArray | null;
    while ((m = re.exec(text))) {
      const attrs = m[1];
      const cm = /className=(?:"([^"]*)"|\{\s*`([^`]*)`\s*\})/.exec(attrs);
      if (!cm) continue;
      const literal = (cm[1] ?? cm[2] ?? '').replace(/\$\{[^}]*\}/g, ' ');
      const classes = literal.split(/\s+/).filter(Boolean);
      out.push({ file, line: text.slice(0, m.index).split('\n').length, classes });
    }
  }
  return out;
}

describe('H-282 P2-3: Knopfbeschriftungen erreichen WCAG AA', () => {
  const all = buttons();

  it('findet die Editor-Knoepfe ueberhaupt (Testgrundlage)', () => {
    expect(all.length).toBeGreaterThan(30);
    expect(all.some((b) => b.file.includes('CrmEditor') && b.classes.includes('bg-ink'))).toBe(true);
  });

  for (const mode of ['light', 'dark'] as const) {
    it(`Kontrast Beschriftung/Hintergrund >= 4.5:1 (${mode})`, () => {
      const failures: string[] = [];
      for (const b of all) {
        const bg = resolveColor('bg', b.classes, mode) ?? PAGE[mode].bg;
        const fg = resolveColor('text', b.classes, mode) ?? PAGE[mode].fg;
        const ratio = contrastRatio(fg, bg);
        if (ratio < 4.5) failures.push(`${b.file}:${b.line} ${fg} auf ${bg} = ${ratio.toFixed(2)}:1`);
      }
      expect(failures).toEqual([]);
    });
  }
});

describe('H-282 P2-3: Dunkelmodus deckt alle Canvas-Hintergruende ab', () => {
  it('jede bg-canvas*-Klasse hat eine html.dark-Regel oder eine dark:-Variante', () => {
    const missing: string[] = [];
    for (const { file, text } of FILES) {
      for (const lit of classLiterals(text)) {
        const classes = lit.split(/\s+/);
        if (classes.some((c) => /^dark:bg-/.test(c))) continue;
        for (const c of classes) {
          const m = /^(?:[a-z-]+:)*(bg-canvas(?:-[a-z]+)?(?:\/\d+)?)$/.exec(c);
          if (m && !c.startsWith('dark:') && !DARK.has(m[1])) missing.push(`${file}: ${c}`);
        }
      }
    }
    expect([...new Set(missing)]).toEqual([]);
  });

  it('Selbsttest: 1:1 bei gleicher Farbe, 21:1 schwarz/weiss', () => {
    expect(contrastRatio('#0F1C2E', '#0F1C2E')).toBeCloseTo(1, 5);
    expect(contrastRatio('#000000', '#FFFFFF')).toBeCloseTo(21, 1);
  });
});
