/**
 * H-217 C-G1-05: React Router 7 (Sicherheitskorrekturen nur in v7). Die
 * frueheren v6-Future-Flags sind in v7 Standard; main.tsx setzt kein
 * future-Prop mehr.
 */
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { describe, expect, it } from 'vitest';

const root = resolve(__dirname, '../..');

describe('React Router 7', () => {
  it('installierte Version ist 7.x', () => {
    const pkg = JSON.parse(readFileSync(resolve(root, 'node_modules/react-router/package.json'), 'utf-8'));
    expect(pkg.version.split('.')[0]).toBe('7');
  });

  it('main.tsx setzt kein future-Prop mehr', () => {
    const main = readFileSync(resolve(root, 'src/main.tsx'), 'utf-8');
    expect(main).not.toMatch(/future=\{/);
    expect(main).toContain('<BrowserRouter basename="/reporting">');
  });
});
