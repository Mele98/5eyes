import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';
import path from 'node:path';

/**
 * Vite-Konfiguration der Ares Reporting-Sub-App.
 *
 * Build-Output landet in `dist/` relativ zu diesem Verzeichnis. Die
 * Electron-Shell (ares-desktop/main/electron-main.cjs) lädt das
 * Resultat als statische Dateien — kein Dev-Server in Production.
 *
 * Dev-Modus: `npm run dev` öffnet http://localhost:5173 für lokales
 * Iterieren. API-Calls gehen an http://localhost:8000 (FastAPI-Backend),
 * Proxy konfiguriert weiter unten.
 */
export default defineConfig({
  plugins: [react()],
  // Bug-#6 (2026-06-07): Reporting-App wird vom Ares-Backend unter
  // /reporting/ als Static-Mount serviert (keine separate Vite-Instanz im
  // Demo/Production). `base` muss daher mit dem Backend-Mount-Pfad
  // uebereinstimmen, sonst zeigen Asset-URLs ins Leere.
  base: '/reporting/',
  resolve: {
    alias: {
      '@': path.resolve(__dirname, './src'),
    },
  },
  server: {
    port: 5173,
    strictPort: true,
    // DL-4: Dev-Proxy muss ALLE Backend-Routen der Editor-Workflows abdecken,
    // nicht nur advisory-report — sonst scheitern Goals/Allocation/Cashflow/
    // Mandate/CRM/WealthInflow-Calls in `npm run dev`.
    proxy: {
      '^/mandates/': { target: 'http://localhost:8000', changeOrigin: true },
      '^/clients': { target: 'http://localhost:8000', changeOrigin: true },
      '^/wealth-inflows': { target: 'http://localhost:8000', changeOrigin: true },
      '/admin': { target: 'http://localhost:8000', changeOrigin: true },
    },
  },
  build: {
    outDir: 'dist',
    emptyOutDir: true,
    // H-220 / C-G1-14: keine Source-Maps im Kundenartefakt (sie enthielten den
    // kompletten TypeScript-/React-Quelltext). release-check.js und
    // build-backend.js brechen zusaetzlich fail-closed ab.
    sourcemap: false,
    target: 'es2022',
  },
});
