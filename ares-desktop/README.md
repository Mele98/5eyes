# Ares Electron Wrapper (Windows skeleton)

This desktop shell starts the local FastAPI backend, verifies that the reachable service is really the Ares API, chooses a free localhost port when 8000 is already occupied by something else, and then opens the current `ares.html` frontend inside Electron.

## What is included

- `main.js`
  - starts the backend automatically or reuses a compatible already running local backend
  - selects a free localhost port if the default port is occupied by another service
  - waits for backend readiness and validates the reported app identity
  - opens a hardened `BrowserWindow`
  - prevents navigation away from the local app shell
  - terminates the backend on app quit
  - writes Electron-side logs to the user log directory
- `preload.js`
  - exposes a minimal `window.desktop` bridge
- `frontend/desktop-api.js`
  - resolves the backend base URL from Electron and wraps `fetch()`
- `package.json`
  - Electron + `electron-builder` config for a Windows NSIS installer (`.exe`)
- `scripts/build-backend.js`
  - bundles the Python FastAPI backend into `ares-api.exe` via PyInstaller
  - checks that `main.py` has an executable entrypoint before building
  - optionally includes SQLCipher when `BUILD_WITH_SQLCIPHER=1`
  - never copies a real `ares-backend/.env` into the bundle (secret-free
    `.env.example` only — see "Secrets are never bundled" below)
- `scripts/bundle-secret-scan.js`
  - scans `bundle/backend` after `build:backend` and fails the build if a
    real `.env` file or an embedded private key is found
- `frontend/ares.html`
  - frontend including login flow, bootstrap flow for the first admin, and admin maintenance modal

## Important runtime notes

- Windows only for now.
- Placeholder Windows app icon is included under `assets/icons/` and can be replaced later without changing code.
- The backend scheduler only needs to run while the app is open.
- The installed app always runs with an encrypted (SQLCipher) database. The key is created on first start and stored DPAPI-protected (user scope) as `db-key.dpapi` in the `userData` folder; there is no `DB_KEY` to configure. `DB_USE_SQLCIPHER`/`DB_KEY` in a `.env` apply to source/development runs only.
- Electron writes a local support log to `%APPDATA%/Ares/logs/electron.log` (or the platform equivalent). The folder is the Electron `userData` path, derived from the top-level `productName` in `package.json` (same in dev and packaged builds).
- The packaged backend and the installed shell read **no** `.env` file (`config.packaged_reads_no_env_file`, `main.js`). The installed app inherits only operating-system variables from the user environment; every Ares setting comes from the shell itself. End users never create or edit a `.env`. See `docs/handbuch/installation.md`.
- The frontend contains an in-app bootstrap flow for the first admin account if the database has no users yet.
- For a fully offline release, run `python vendor_assets.py` successfully before the final installer build.

## Setup

### 1) Python dependencies for the backend

From `ares-backend/`:

```bash
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
pip install pyinstaller
python setup.py
```

For encrypted builds additionally:

```bash
pip install sqlcipher3-binary
```

### 2) Node dependencies for Electron

From `ares-desktop/`:

```bash
npm install
```

## Local development run

Make sure the backend dependencies are installed. Then from `ares-desktop/`:

```bash
npm start
```

If your Python executable is not on PATH, set it explicitly before starting Electron:

```bash
set PYTHON_BIN=C:\path\to\python.exe
npm start
```

## Local browser test

Start the backend in `ares-backend/`:

```bash
python main.py
```

Then open `frontend/ares.html` in the browser.

## First-run bootstrap

When no user exists yet, the frontend shows an **Ersteinrichtung** screen and can create the first local admin directly via the API.

You can still use the CLI setup script if you prefer:

```bash
python setup.py
```

## Vendor offline assets

From `ares-desktop/`:

```bash
python vendor_assets.py
```

That downloads Chart.js locally and rewrites the HTML to use local Chart.js plus system fonts.

## Build the Windows installer

Unencrypted build:

```bash
npm run dist:win
```

Encrypted build with SQLCipher included in the backend EXE:

```bash
set BUILD_WITH_SQLCIPHER=1
npm run dist:win
```

What happens during this command:
1. `scripts/build-backend.js` runs PyInstaller in `ares-backend/`
2. PyInstaller builds `ares-api.exe`
3. the executable plus the secret-free `.env.example` template are copied to `ares-desktop/bundle/backend/` — a real `ares-backend/.env`, if one exists on the build machine, is intentionally **not** copied
4. `scripts/bundle-secret-scan.js` scans `ares-desktop/bundle/backend/` and aborts the build if it finds a real `.env` file or an embedded private key
5. `electron-builder` packages the app and produces an NSIS installer in `ares-desktop/dist/`

### Secrets are never bundled

`bundle/backend` is packaged wholesale into every installer via
`extraResources` in `package.json`, so it must never contain real secret
values. `SECRET_KEY` / `DB_KEY` / API keys are **not** generated or
provisioned by the build. Instead:

- `ares-backend/.env.example` ships as a secret-free template with
  placeholder values (`SECRET_KEY=CHANGE_ME_IN_PRODUCTION_USE_STRONG_RANDOM_KEY`,
  empty `DB_KEY`).
- `config.py` refuses to start in `staging`/`production` if `secret_key`
  is still the placeholder default, and refuses `DB_USE_SQLCIPHER=true`
  without a non-empty `DB_KEY` — see `ares-backend/config.py`.
- The installed desktop app needs no operator-made `.env`: on first start
  it creates its own secrets (database key, tenant master key, sign-in key)
  and stores them DPAPI-protected in the `userData` folder. A `.env` next to
  the installed `ares-api.exe` is ignored. A `.env` with real values exists
  only for source/development runs and is never part of the build or the
  installer artifact.
- `scripts/bundle-secret-scan.js` is a hard backstop: it fails the build
  if a `.env` (or anything that looks like an embedded private key) ends
  up in `bundle/backend` regardless of how it got there.

## Quick smoke test

After setup and backend startup, run this from `ares-backend/`:

```bash
python smoke_test.py --username admin --password <dein-passwort>
```

This checks root health, readiness, login, `/auth/me`, `/clients`, and the price status endpoint.

## Windows installer polish

Included in this stage:
- placeholder app/installer/uninstaller icons in `assets/icons/`
- NSIS shortcuts + uninstall display name
- portable Windows target (`npm run dist:win:portable`)
- release preflight check via `npm run preflight:release`
- code-signing placeholders through standard Electron Builder environment variables
- auto-update code via `electron-updater`, disabled by a fail-closed build gate (UPDATE-001)

### Release preflight

From `ares-desktop/`:

```bash
npm run preflight:release
```

This warns you when:
- icons are missing
- `UPDATES_ENABLED=true` is set without a complete update configuration (HTTPS feed URL + code signing) -- this is an error, not a warning
- Windows code-signing variables are missing
- local Chart.js is missing for an offline release
- the frontend still contains external CDN/font references

Set `STRICT_RELEASE=1` to fail the preflight on unresolved release placeholders.

In `npm run pack` / `dist:win` / `dist:win:portable`, `preflight:release`
runs **after** `build:reporting` and `build:backend` (W1-803-03: on a clean
checkout it previously failed because `frontend/reporting/dist` did not exist
yet). It only performs static checks. A separate step,
`npm run scan:bundle-secrets` (`scripts/bundle-secret-scan.js`), runs
**after** `build:backend` — it scans the actual
built `bundle/backend` output for a real `.env` file or an embedded
private key and fails the build if it finds one. See "Secrets are never
bundled" above.

### Windows code-signing placeholders

Electron Builder uses the standard variables:

```bash
set CSC_LINK=C:\path\to\certificate.pfx
set CSC_KEY_PASSWORD=your-password
```

If these are not set, the installer is built unsigned.

### Auto-update skeleton

Auto-update is disabled in production builds (UPDATE-001): `build.publish` is `null`,
`desktopUpdates.enabled` is `false`, and `main.js` never loads `electron-updater`
in that state -- `ENABLE_AUTO_UPDATE=1` alone does not enable it.
`UPDATES_ENABLED=true` without a complete configuration aborts both the preflight
and the electron-builder `beforePack` hook. Activation requirements: `docs/AUTO_UPDATE.md`.
