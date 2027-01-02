#!/usr/bin/env python3
"""Packaging-Smoke fuer das gepackte Windows-Backend (W1-803-03).

Prueft das Artefakt, das tatsaechlich ausgeliefert wird -- nicht den
Quellbaum:

1. Digests: sha256 von Backend-EXE und (falls --unpacked-dir) app.asar
   sowie der in ``resources/backend`` eingebetteten EXE; die eingebettete
   EXE muss byte-identisch mit dem Bundle sein.
2. Paketinhalt (statisch, PyInstaller-CArchive): ``ares_schema.sql``,
   alle PDF-Fonts (byte-identisch mit ``ares-backend/assets/fonts``) und
   die Reporting-Sub-App (``reporting_dist/index.html``) liegen IN der EXE.
   Laenderpakete (X1): jedes ``jurisdictions/<code>/pack.yaml`` des
   Quellbaums liegt byte-identisch im Paket und wird aus den Paket-Bytes
   mit dem produktiven Loader (``load_default_registry``) gelesen --
   inklusive Pflicht-Pack CH. Texte (X3): jede Textdatei
   ``jurisdictions/<code>/documents/<locale>/<namespace>.yaml`` liegt
   byte-identisch im Paket, und jeder Pack laedt sein DocumentSet aus den
   Paket-Bytes (``load_document_set``).
3. Start-Smoke (Laufzeit): die EXE wird als Kopie in einem frischen
   Temp-Verzeichnis gestartet. HOME/USERPROFILE/APPDATA/TEMP, DB_PATH und
   BACKUP_DIR zeigen ausschliesslich dorthin; Scheduler sind aus. Danach:
   ``/health/ready`` (200, app="Ares API", database="ok"),
   ``/health/live``, ``/reporting`` (SPA-index mit ``/reporting/assets/``)
   und ein referenziertes Asset muessen antworten.
4. Sauberes Beenden: CTRL_BREAK an die Prozessgruppe, Wartezeit, erst dann
   Zwangsabbruch (gilt als Fehler). Danach darf der Port nicht mehr
   belegt sein.
5. Schemafund (Laufzeit): alle in ``ares_schema.sql`` definierten Views
   existieren in der frisch angelegten Smoke-DB. Views entstehen NUR aus
   dem Rohschema (nicht aus dem ORM) -- fehlt das Schema im Paket, bleibt
   die DB ohne sie, obwohl ``/health/ready`` gruen waere.
6. Die produktiven Datenpfade (Default-DB, Datenordner) sind vor und nach
   dem Lauf unveraendert.
7. RB-1 Master-KEK: wie in der Desktop-Shell zeigt ``TENANT_MASTER_KEK_FILE``
   in den (temporaeren) userData-Ordner. Der Erststart erzeugt genau eine
   DPAPI-Ablage (Benutzer-Scope, Format-Kennung), der Schluessel steht in
   keinem Log; ein zweiter Start laedt dieselbe Ablage byte-identisch.
8. PDF-Render (B-9, Laufzeit): auf der frischen Smoke-DB werden ueber die
   HTTP-API ein Admin (Ersteinrichtung), ein synthetischer Kunde und ein
   Mandat angelegt; danach rendert die gepackte EXE Kunden-PDFs
   (``PDF_SMOKE_DOCUMENTS``). Jedes muss ein vollstaendiges PDF sein
   (``%PDF-`` ... ``%%EOF``, mit pypdf lesbar), die Fusszeile aus dem
   Laenderpaket-Text ``legal.footer.disclaimer`` tragen und die
   Editorial-Fonts (Inter, Cormorant Garamond) eingebettet verwenden.
   Geprueft wird jede Font-Resource, mit der tatsaechlich Text gezeigt wird
   (Seite, Form-XObjects rekursiv, Annotation-Erscheinungsbilder N/D/R,
   Tiling-Patterns, SMask-Gruppen, Type3-CharProcs, Type0-Descendants;
   nicht auswertbare Inhaltstraeger sind rot): sie selbst braucht
   einen lesbaren, nichtleeren /FontFile*-Stream; auch ein nicht
   eingebetteter Standard-14-Font ist rot (C-853-02). Faellt
   der Renderer still auf Standard-Fonts zurueck (Fonts im Paket nicht
   gefunden), ist der Smoke rot -- ebenso bei einer Font-Warnung im Log.

9. Release-Pruefungen H-180 (``scripts/packaging_release_checks.py``):
   Import-Selbsttest im Artefakt (EXE-01), Build-Kennung in ``/health``
   (EXE-03), Demo-Systemfall in der EXE gesperrt, Produkt-Hygiene
   (Dateieigenschaften, keine Fremd-/Altmarken in asar, Metadaten und
   Backend-EXE; EXE-02) und Start der Electron-Shell im isolierten Profil bis
   zum sauberen Beenden ohne Restprozesse (EXE-05).

Fail-closed: jede Abweichung, jede fehlende Pruefgrundlage (z.B. PyInstaller
nicht importierbar) und jeder Timeout fuehrt zu Exit 1. Nur Windows.

Aufruf (Repo-Root)::

    python scripts/packaging_smoke.py \
        --exe ares-desktop/bundle/backend/ares-api.exe \
        --unpacked-dir ares-desktop/dist/win-unpacked
"""
from __future__ import annotations

import argparse
import base64
import ctypes
import hashlib
import hmac
import importlib.util
import io
import json
import os
import re
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Callable, Mapping

REPO_ROOT = Path(__file__).resolve().parent.parent
BACKEND_ROOT = REPO_ROOT / 'ares-backend'
SCHEMA_SQL = BACKEND_ROOT / 'ares_schema.sql'
FONT_DIR = BACKEND_ROOT / 'assets' / 'fonts'
EXPECTED_APP = 'Ares API'
# H-224: wie die Desktop-Shell (ares-desktop/main.js) -- je Lauf ein Startgeheimnis,
# das Backend lehnt ohne passenden Kopf X-Ares-Launch jede Anfrage ab (ausser /health).
SMOKE_LAUNCH_TOKEN = secrets.token_hex(32)
LAUNCH_HEADER = 'X-Ares-Launch'
EXE_NAME = 'ares-api.exe'

# Archivnamen innerhalb der PyInstaller-EXE (siehe ares-desktop/scripts/build-backend.js).
ARCHIVE_SCHEMA = 'ares_schema.sql'
# K-16: Hinweise zu Drittkomponenten (in der EXE und daneben) und die LGPL-Pakete,
# die NICHT in der EXE stecken duerfen (ersetzbar im Ordner lgpl).
THIRD_PARTY_NOTICES_NAME = 'THIRD_PARTY_NOTICES.md'
NATIVE_FILE = re.compile(r'(?i)\.(pyd|dll|exe)$')
PYTHON_RUNTIME_LICENSE_NAME = 'LICENSE.python.txt'
LGPL_EXTERNAL_PACKAGES = ('frozendict', 'psycopg', 'psycopg_binary')
ARCHIVE_FONT_PREFIX = 'assets/fonts/'
ARCHIVE_REPORTING_INDEX = 'reporting_dist/index.html'
JURISDICTIONS_ROOT = BACKEND_ROOT / 'jurisdictions'
ARCHIVE_JURISDICTIONS_PREFIX = 'jurisdictions/'

# B-9: PDF-Render in der gepackten EXE. Risikoprofil und Vertrag brauchen nur
# ein Mandat (kein Risikoprofil, keine Empfehlung) und tragen die Fusszeile aus
# dem Laenderpaket-Text (services/pdf/components/footer.py).
PDF_SMOKE_DOCUMENTS = ('risikoprofil', 'vertrag')
FOOTER_DISCLAIMER_KEY = 'legal.footer.disclaimer'
# Die Fusszeile druckt den Disclaimer vollstaendig (umgebrochen, nie gekuerzt;
# footer.py, N-858-1). Geprueft wird deshalb der volle Laenderpaket-Text plus
# das Erstelldatum ("Erstellt am").
FOOTER_CREATED_MARKER = 'Erstellt am'
# services/pdf/fonts.py: eingebettete TrueType-Subsets heissen ``/ABCDEF+<Name>``.
EDITORIAL_FONT_FAMILIES = ('Inter', 'CormorantGaramond')
FONT_FALLBACK_LOG_MARKERS = ('Editorial PDF fonts missing', 'Editorial PDF font registration failed')

# RB-1: Vertrag der KEK-Ablage (ares-backend/config.py, KEK_STORE_*).
KEK_STORE_NAME = 'tenant-master-kek.dpapi'
KEK_STORE_MAGIC = b'ARES-KEK-DPAPI/1\n'
KEK_STORE_ENTROPY = b'ares.tenant-master-kek.store.v1'
# EXE-P (H-187): Vertrag der Ablage des SQLCipher-Schluessels (config.py, DB_KEY_STORE_*).
DB_KEY_STORE_NAME = 'db-key.dpapi'
DB_KEY_STORE_MAGIC = b'ARES-DBKEY-DPAPI/1\n'
DB_KEY_STORE_ENTROPY = b'ares.sqlcipher-db-key.store.v1'
# H-217 C-G1-02: Vertrag der Ablage des JWT-Signaturschluessels (config.py, SECRET_KEY_STORE_*).
SECRET_KEY_STORE_NAME = 'jwt-key.dpapi'
SECRET_KEY_STORE_MAGIC = b'ARES-JWTKEY-DPAPI/1\n'
SECRET_KEY_STORE_ENTROPY = b'ares.jwt-signing-key.store.v1'
# Koeder: ein SECRET_KEY in der Umgebung der gepackten EXE darf nie wirken.
SECRET_KEY_DECOY = 'H217-KOEDER-nie-gueltig-' + '7' * 40
_ISSUED_TOKENS: list[str] = []
# Gleiche Cipher-Parameter wie ares-backend/database.py::SQLCIPHER_CIPHER_PRAGMAS
# (test_h187_exe_production_mode.py haelt beide gleich).
SQLCIPHER_CIPHER_PRAGMAS = (
    'PRAGMA cipher_page_size = 4096',
    'PRAGMA kdf_iter = 256000',
    'PRAGMA cipher_hmac_algorithm = HMAC_SHA512',
    'PRAGMA cipher_kdf_algorithm = PBKDF2_HMAC_SHA512',
)
SQLITE_PLAINTEXT_HEADER = b'SQLite format 3\x00'
# N-926-01 / N-935-01 (H-187): TEST-Referenzpaket, das NUR der Strategie-Selbsttest
# (ares-api.exe --self-test-strategy, eigener Prozess) laedt -- nie der Server.
SMOKE_TEST_REFERENCE_PACKAGE = REPO_ROOT / 'scripts' / 'fixtures' / 'packaging_smoke_test_reference_package.json'
# N-935-02: voller Vermerk (core/risk_parameter_set.py::IC_UNRELEASED_LABEL, Test haelt beide gleich).
IC_UNRELEASED_LABEL = 'Vorlagewerte – noch nicht freigegeben'
# N-935-01: eine .env neben der EXE darf nie wirken (die gepackte EXE liest keine .env).
ENV_FILE_PROBE_APP_NAME = 'Fremdname aus .env'
# Antworttexte eines stillen Optimizer-Rueckfalls (services/portfolio_engine_optimizer_integration.py).
OPTIMIZER_FALLBACK_MARKERS = ('House-Matrix-Default bleibt aktiv', 'Optimizer-Modul nicht verfuegbar',
                              'fallback_house_matrix', 'Stochastic Optimizer Fehler')


class SmokeError(RuntimeError):
    pass


sys.path.insert(0, str(Path(__file__).resolve().parent))
import packaging_release_checks as release_checks  # noqa: E402


def log(msg: str) -> None:
    print(f'[packaging-smoke] {msg}', flush=True)


def fail(msg: str) -> None:
    raise SmokeError(msg)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open('rb') as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b''):
            h.update(chunk)
    return h.hexdigest()


# ---------------------------------------------------------------------------
# 1. Digests
# ---------------------------------------------------------------------------
def check_digests(exe: Path, unpacked_dir: Path | None) -> None:
    if not exe.is_file():
        fail(f'Backend-EXE fehlt: {exe} (zuerst `npm run build:backend`).')
    exe_sha = sha256_file(exe)
    log(f'DIGEST sha256 {exe_sha}  {exe} ({exe.stat().st_size} bytes)')
    if unpacked_dir is None:
        log('Hinweis: --unpacked-dir nicht gesetzt, electron-builder-Ausgabe wird nicht geprueft.')
        return
    resources = unpacked_dir / 'resources'
    asar = resources / 'app.asar'
    embedded = resources / 'backend' / EXE_NAME
    if not asar.is_file():
        fail(f'app.asar fehlt im gepackten Verzeichnis: {asar}')
    if not embedded.is_file():
        fail(f'Eingebettete Backend-EXE fehlt (extraResources): {embedded}')
    asar_sha = sha256_file(asar)
    embedded_sha = sha256_file(embedded)
    log(f'DIGEST sha256 {asar_sha}  {asar} ({asar.stat().st_size} bytes)')
    log(f'DIGEST sha256 {embedded_sha}  {embedded}')
    if embedded_sha != exe_sha:
        fail('Eingebettete Backend-EXE weicht vom Bundle ab (sha256 ungleich).')
    shells = sorted(p for p in unpacked_dir.glob('*.exe') if p.is_file())
    if not shells:
        fail(f'Keine Electron-Shell-EXE in {unpacked_dir}.')
    if len(shells) != 1:
        fail(f'Erwartet genau eine Electron-Shell-EXE in {unpacked_dir}, gefunden: {len(shells)}.')
    # Dateiname stammt aus build.productName; geloggt wird nur der Digest.
    log(f'DIGEST sha256 {sha256_file(shells[0])}  <win-unpacked>/<productName>.exe')
    check_asar_frontend_resources(asar)
    check_no_source_exposure_unpacked(unpacked_dir, _asar_file_paths(asar))
    check_third_party_notices_unpacked(unpacked_dir)


def check_third_party_notices_unpacked(unpacked_dir: Path) -> None:
    """K-16: Hinweise zu Drittkomponenten und ersetzbare LGPL-Pakete im Electron-Paket."""
    backend = unpacked_dir / 'resources' / 'backend'
    notices = backend / THIRD_PARTY_NOTICES_NAME
    if not notices.is_file() or sha256_file(notices) != sha256_file(BACKEND_ROOT / THIRD_PARTY_NOTICES_NAME):
        fail(f'{THIRD_PARTY_NOTICES_NAME} fehlt neben der Backend-EXE oder weicht von der Quelle ab.')
    if not (backend / PYTHON_RUNTIME_LICENSE_NAME).is_file():
        fail(f'{PYTHON_RUNTIME_LICENSE_NAME} fehlt neben der Backend-EXE (Lizenzdokument der Python-Laufzeit).')
    for name in ('LICENSE.electron.txt', 'LICENSES.chromium.html'):
        if not (unpacked_dir / name).is_file():
            fail(f'Lizenzhinweise der Laufzeit fehlen im Electron-Paket: {name}')
    lgpl = backend / 'lgpl'
    for name in LGPL_EXTERNAL_PACKAGES:
        if not (lgpl / name / '__init__.py').is_file():
            fail(f'LGPL-Paket fehlt als ersetzbare Datei: resources/backend/lgpl/{name}')
    for name in ('LIESMICH.txt', 'LIZENZEN/GPL-3.0.txt'):
        if not (lgpl / name).is_file():
            fail(f'resources/backend/lgpl/{name} fehlt.')
    log(f'OK K-16 Drittlizenzen im Electron-Paket: {THIRD_PARTY_NOTICES_NAME} identisch mit Quelle, '
        f'Laufzeit-Lizenzdateien vorhanden, LGPL-Pakete ersetzbar unter resources/backend/lgpl '
        f'({", ".join(LGPL_EXTERNAL_PACKAGES)})')


def _notices_tool():
    """scripts/generate_third_party_notices.py als Modul (liegt neben diesem Skript)."""
    import importlib.util
    name = 'ares_generate_third_party_notices'
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(name, Path(__file__).resolve().parent / 'generate_third_party_notices.py')
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
    return sys.modules[name]


# Universal C Runtime von Microsoft: PyInstaller legt die Dateien vom Build-Rechner bei
# (fuer aeltere Windows-Fassungen); es nimmt die erste Fundstelle im Suchpfad. Herkunft
# gilt nur als belegt, wenn eine byte-gleiche Datei im Windows-Verzeichnis, im Windows-Kit
# oder im Suchpfad des Build-Rechners liegt; die Fundstellen stehen im Protokoll.
UCRT_FILE = re.compile(r'(?i)^(api-ms-win-(core|crt|eventing|security)-[a-z0-9-]+\.dll|ucrtbase\.dll)$')


def _windows_system_dirs() -> list[Path]:
    root = os.environ.get('SystemRoot') or os.environ.get('WINDIR')
    if not root:
        return []
    dirs = [Path(root) / 'System32', Path(root) / 'System32' / 'downlevel']
    for base in (os.environ.get('ProgramFiles(x86)'), os.environ.get('ProgramFiles')):
        if base:
            dirs += sorted((Path(base) / 'Windows Kits' / '10' / 'Redist').glob('**/ucrt/DLLs/x64'))
    dirs += [Path(entry) for entry in os.environ.get('PATH', '').split(os.pathsep) if entry.strip()]
    seen, unique = set(), []
    for directory in dirs:
        key = os.path.normcase(str(directory))
        if key not in seen:
            seen.add(key)
            unique.append(directory)
    return unique


def native_license_findings(exe_natives: dict[str, bytes], lgpl_dir: Path, runtime_dir: Path,
                            runtime_license: Path, system_dirs: list[Path] | None = None) -> tuple[list[str], dict]:
    """K-16 (Codex H-287): Liefernachweis der nativen Dateien der Desktop-Auslieferung.

    Jede .pyd/.dll/.exe in der EXE und im Ordner lgpl muss entweder mit Pfad und
    Pruefsumme aus einem per Hash gebundenen Wheel stammen (dort ist sie einer
    Bibliothek und einem mitgelieferten Lizenztext zugeordnet) oder byte-gleich eine
    Datei der Python-Laufzeit des Builds sein. Fuer die Laufzeit und die C/C++-Laufzeit
    von Microsoft muss deren Lizenzdokument unveraendert neben der EXE liegen. Offene
    Beilagen sind in der Desktop-Auslieferung nicht zulaessig."""
    tool = _notices_tool()
    inventory, texts = tool.load_inventory()
    rows, problems = tool.attribute_native(inventory, texts, *tool.load_native())
    problems = list(problems)
    wheel_paths = {row['path'].lower(): row for row in rows if row['target'] == 'windows'}
    from_wheels, from_runtime = [], []
    for name, data in sorted(exe_natives.items()):
        target = from_wheels if name.lower() in wheel_paths else from_runtime
        target.append((name, hashlib.sha256(data).hexdigest()))
    lgpl_files = []
    if lgpl_dir.is_dir():
        lgpl_files = [(path.relative_to(lgpl_dir).as_posix(), sha256_file(path))
                      for path in sorted(lgpl_dir.rglob('*')) if path.is_file() and NATIVE_FILE.search(path.name)]
    found, pending = tool.verify_delivered_native(from_wheels + lgpl_files, 'windows', rows)
    problems += found
    problems += [f'offene Lizenzbeilage in der Desktop-Auslieferung: {path}' for path in pending]
    runtime_files = {}
    for directory in (runtime_dir, runtime_dir / 'DLLs'):
        if directory.is_dir():
            for path in directory.iterdir():
                if path.is_file():
                    runtime_files.setdefault(path.name.lower(), path)
    system_dirs = _windows_system_dirs() if system_dirs is None else system_dirs
    from_system = []
    system_origins: set[str] = set()
    for name, digest in from_runtime:
        source = runtime_files.get(name.lower())
        if '/' not in name and source is not None and sha256_file(source) == digest:
            continue
        if '/' not in name and UCRT_FILE.match(name):
            origin = next((directory for directory in system_dirs
                           if (directory / name).is_file() and sha256_file(directory / name) == digest), None)
            if origin is not None:
                from_system.append(name)
                system_origins.add(str(origin))
                continue
        problems.append(f'native Datei ohne Herkunftsnachweis (weder gebundenes Wheel noch Python-Laufzeit des Builds): {name}')
    markers = {tool.RUNTIME_LICENSE_MARKER} if from_system or any(
        n.lower().startswith('vcruntime') for n, _d in from_runtime) else set()
    for name, _digest in from_wheels + lgpl_files:
        row = wheel_paths[name.lower()] if name.lower() in wheel_paths else None
        if row and row.get('text_kind') == 'python-runtime':
            markers.update(row['markers'])
    if from_runtime or markers:
        source = runtime_dir / 'LICENSE.txt'
        if not runtime_license.is_file():
            problems.append(f'{runtime_license.name} fehlt neben der EXE (Lizenzdokument der Python-Laufzeit des Builds).')
        else:
            text = runtime_license.read_text(encoding='utf-8', errors='replace')
            if not source.is_file() or sha256_file(source) != sha256_file(runtime_license):
                problems.append(f'{runtime_license.name} ist nicht das Lizenzdokument der Python-Laufzeit des Builds ({source}).')
            problems += [f'{runtime_license.name}: Abschnitt «{marker}» fehlt.' for marker in sorted(markers)
                         if not re.search(marker, text)]
    summary = {'exe_wheel': len(from_wheels), 'exe_runtime': len(from_runtime) - len(from_system),
               'exe_windows_crt': len(from_system), 'lgpl': len(lgpl_files)}
    if system_origins:
        summary['windows_crt_origins'] = sorted(system_origins)
    return problems, summary


def check_native_license_evidence(exe: Path, exe_natives: dict[str, bytes]) -> None:
    tool = _notices_tool()
    problems, summary = native_license_findings(exe_natives, exe.parent / 'lgpl', Path(sys.base_prefix),
                                                exe.parent / tool.RUNTIME_LICENSE_NAME)
    if problems:
        for problem in problems:
            log(f'K-16 Liefernachweis: {problem}')
        fail(f'K-16 Liefernachweis nativer Dateien: {len(problems)} Befund(e), erster: {problems[0]}')
    log(f"OK K-16 Liefernachweis nativer Dateien: {summary['exe_wheel']} aus gebundenen Wheels (Pfad und Prüfsumme), "
        f"{summary['exe_runtime']} aus der Python-Laufzeit des Builds, {summary['exe_windows_crt']} C-Laufzeit von "
        f"Microsoft vom Build-Rechner (Fundstellen: {', '.join(summary.get('windows_crt_origins', [])) or 'keine'}), "
        f"{summary['lgpl']} im Ordner lgpl; "
        f"Lizenzdokument der Laufzeit neben der EXE")


def _asar_file_paths(asar: Path) -> set[str]:
    """Pfade aller Dateien im asar-Header (Pickle: 4|hdr|payload|len|json)."""
    with asar.open('rb') as fh:
        head = fh.read(16)
        json_len = int.from_bytes(head[12:16], 'little')
        header = json.loads(fh.read(json_len).decode('utf-8'))
    paths: set[str] = set()

    def walk(node: dict, prefix: str) -> None:
        for name, child in (node.get('files') or {}).items():
            path = f'{prefix}{name}'
            if 'files' in child:
                walk(child, path + '/')
            else:
                paths.add(path)

    walk(header, '')
    return paths


# H-220 / C-G1-14: kein Originalquelltext im Kundenartefakt. Erfasst werden
# eigene Source-Maps, TypeScript-Quellen und der Reporting-Quellbaum; Maps von
# Drittbibliotheken unter node_modules sind nicht Ares-Quelltext.
_SOURCE_SUFFIXES = ('.map', '.ts', '.tsx', '.mts', '.cts')
_EMBEDDED_SOURCE = re.compile(rb'/[/*][#@]\s*sourceMappingURL=|"sourcesContent"\s*:')


def _own_source_paths(paths) -> list[str]:
    exposed = []
    for raw in paths:
        rel = str(raw).replace(chr(92), '/')
        if '/node_modules/' in f'/{rel}':
            continue
        if rel.lower().endswith(_SOURCE_SUFFIXES) or 'reporting/src/' in rel:
            exposed.append(rel)
    return sorted(exposed)


def check_no_source_exposure_unpacked(unpacked_dir: Path, asar_paths: set[str]) -> None:
    in_asar = _own_source_paths(asar_paths)
    if in_asar:
        fail(f'Quelltext/Source-Maps im app.asar: {in_asar[:20]}')
    on_disk = _own_source_paths(p.relative_to(unpacked_dir).as_posix()
                                for p in unpacked_dir.rglob('*') if p.is_file())
    if on_disk:
        fail(f'Quelltext/Source-Maps in win-unpacked: {on_disk[:20]}')
    log('OK Quelltext-Schutz: 0 eigene Source-Maps/TypeScript-Quellen in app.asar und win-unpacked')


def check_asar_frontend_resources(asar: Path) -> None:
    """H3/I-04: jede lokale Ressource von frontend/ares.html (ausgelagerte
    Skripte/Stylesheets, Vendor) muss im gepackten app.asar liegen -- Electron
    laedt ares.html per loadFile, eine fehlende Datei waere still kaputt."""
    html = (REPO_ROOT / 'ares-desktop' / 'frontend' / 'ares.html').read_text(encoding='utf-8')
    refs = re.findall(r'<(?:script|link)\b[^>]*\b(?:src|href)="([^"\'+]+)"', html)
    local = sorted({r[2:] if r.startswith('./') else r for r in refs
                    if not re.match(r'^[a-z]+:|^//|^#', r)})
    if not local:
        fail('ares.html: keine lokalen Skript-/Stylesheet-Referenzen gefunden (Regex pruefen).')
    packed = _asar_file_paths(asar)
    if 'frontend/ares.html' not in packed:
        fail('frontend/ares.html fehlt im app.asar.')
    missing = [ref for ref in local if f'frontend/{ref}' not in packed]
    if missing:
        fail(f'Frontend-Ressourcen fehlen im app.asar: {missing}')
    # E-1 (H-284): Module, die ein Skript zur Laufzeit nachlaedt (``script.src =
    # './name.js'`` in desktop-api.js u.a.), stehen nicht in ares.html. Fehlt eines
    # im Paket, laeuft die App ohne es weiter (net::ERR_FILE_NOT_FOUND nur in der
    # Konsole) -- so fehlte der Sitzungsschutz session-security.js in jeder EXE.
    dynamic = dynamic_frontend_script_refs(REPO_ROOT / 'ares-desktop' / 'frontend')
    missing_dynamic = sorted(ref for ref in dynamic if f'frontend/{ref}' not in packed)
    if missing_dynamic:
        fail(f'Nachgeladene Frontend-Module fehlen im app.asar: {missing_dynamic}')
    log(f'OK Frontend-Ressourcen im app.asar: ares.html + {len(local)} lokale Referenzen, '
        f'{len(dynamic)} nachgeladene Module')


DYNAMIC_SCRIPT_RE = re.compile(r"""\.src\s*=\s*['"]\./([A-Za-z0-9_.\-/]+\.js)['"]""")


def dynamic_frontend_script_refs(frontend_dir: Path) -> set[str]:
    """Skripte, die ein Frontend-Modul per ``script.src = './name.js'`` nachlaedt."""
    refs: set[str] = set()
    for source in sorted(frontend_dir.glob('*.js')):
        refs.update(DYNAMIC_SCRIPT_RE.findall(source.read_text(encoding='utf-8')))
    return refs


# ---------------------------------------------------------------------------
# 2. Paketinhalt der PyInstaller-EXE
# ---------------------------------------------------------------------------
def check_archive(exe: Path) -> None:
    try:
        from PyInstaller.archive.readers import CArchiveReader
    except ImportError as exc:  # fail-closed: ohne Leser keine Inhaltspruefung
        fail(f'PyInstaller nicht importierbar, Paketinhalt nicht pruefbar: {exc}')
    archive = CArchiveReader(str(exe))
    names = set(archive.toc.keys())
    normalized = {name.replace('\\', '/'): name for name in names}

    if ARCHIVE_SCHEMA not in normalized:
        fail(f'{ARCHIVE_SCHEMA} fehlt im Paket.')
    schema_bytes = archive.extract(normalized[ARCHIVE_SCHEMA])
    if hashlib.sha256(schema_bytes).hexdigest() != sha256_file(SCHEMA_SQL):
        fail(f'{ARCHIVE_SCHEMA} im Paket weicht vom Quellstand ab.')
    log(f'OK Schema im Paket: {ARCHIVE_SCHEMA} ({len(schema_bytes)} bytes, identisch mit Quelle)')

    if THIRD_PARTY_NOTICES_NAME not in normalized:
        fail(f'{THIRD_PARTY_NOTICES_NAME} fehlt im Paket (K-16).')
    notices_bytes = archive.extract(normalized[THIRD_PARTY_NOTICES_NAME])
    if hashlib.sha256(notices_bytes).hexdigest() != sha256_file(BACKEND_ROOT / THIRD_PARTY_NOTICES_NAME):
        fail(f'{THIRD_PARTY_NOTICES_NAME} im Paket weicht vom Quellstand ab.')
    embedded_lgpl = sorted(n for n in normalized
                           if n.split('/', 1)[0].split('.', 1)[0] in LGPL_EXTERNAL_PACKAGES)
    if embedded_lgpl:
        fail(f'LGPL-Paket in der EXE eingebettet (muss ersetzbar im Ordner lgpl liegen): {embedded_lgpl[:10]}')
    log(f'OK K-16 {THIRD_PARTY_NOTICES_NAME} im Paket identisch mit Quelle; keine LGPL-Paketdateien in der EXE')
    check_native_license_evidence(exe, {name: archive.extract(original) for name, original in normalized.items()
                                        if NATIVE_FILE.search(name)})

    source_fonts = sorted(FONT_DIR.glob('*.ttf'))
    if not source_fonts:
        fail(f'Keine Quell-Fonts unter {FONT_DIR}.')
    for font in source_fonts:
        key = ARCHIVE_FONT_PREFIX + font.name
        if key not in normalized:
            fail(f'PDF-Font fehlt im Paket: {key}')
        data = archive.extract(normalized[key])
        if hashlib.sha256(data).hexdigest() != sha256_file(font):
            fail(f'PDF-Font im Paket weicht von der Quelle ab: {key}')
    log(f'OK PDF-Fonts im Paket: {len(source_fonts)} Dateien, alle identisch mit Quelle')

    if ARCHIVE_REPORTING_INDEX not in normalized:
        fail(f'Reporting-Sub-App fehlt im Paket ({ARCHIVE_REPORTING_INDEX}).')
    assets = [n for n in normalized if n.startswith('reporting_dist/assets/')]
    if not assets:
        fail('Reporting-Sub-App im Paket ohne Assets (reporting_dist/assets/).')
    log(f'OK Reporting-Sub-App im Paket: index.html + {len(assets)} Assets')
    exposed = _own_source_paths(n for n in normalized if n.startswith('reporting_dist/'))
    for name in assets:
        if name.lower().endswith(('.js', '.css', '.html', '.json')):
            if _EMBEDDED_SOURCE.search(archive.extract(normalized[name])):
                exposed.append(name)
    if exposed:
        fail(f'Quelltext/Source-Maps in der Backend-EXE (reporting_dist): {sorted(exposed)[:20]}')
    log('OK Quelltext-Schutz Backend-EXE: 0 Source-Maps, kein sourcesContent/sourceMappingURL in reporting_dist')

    check_jurisdiction_packs(normalized, archive.extract)
    check_jurisdiction_documents(normalized, archive.extract)


def _source_pack_manifests(source_root: Path) -> list[Path]:
    # Gleiche Auswahl wie jurisdictions.registry.builtin_manifest_paths.
    return sorted(p for p in source_root.glob('*/pack.yaml')
                  if not p.parent.name.startswith(('_', '.')))


def _load_jurisdiction_loader(module: str):
    """Produktiven Loader aus dem Quellbaum laden (nur Stdlib + PyYAML)."""
    backend = str(BACKEND_ROOT)
    if backend not in sys.path:
        sys.path.insert(0, backend)
    try:
        return importlib.import_module(module)
    except ImportError as exc:  # fail-closed: ohne Loader keine Lesbarkeitspruefung
        fail(f'{module} nicht importierbar, Laenderpakete nicht pruefbar: {exc}')


def check_jurisdiction_packs(normalized: Mapping[str, str], extract: Callable[[str], bytes],
                             source_root: Path = JURISDICTIONS_ROOT) -> None:
    """X1: Pack-Manifeste liegen im Paket und sind aus den Paket-Bytes lesbar.

    Fehlt ``pack.yaml`` im Bundle, meldet das Backend erst beim ersten
    Allokations-/Evidence-Aufruf ``PackRegistryError`` -- ``/health/ready``
    bliebe gruen. Deshalb hier statisch: Vollstaendigkeit gegen den
    Quellbaum, Byte-Identitaet, und Laden der extrahierten Bytes mit
    ``jurisdictions.registry.load_default_registry`` (Pflicht-Pack CH).
    """
    manifests = _source_pack_manifests(source_root)
    if not manifests:
        fail(f'Keine Laenderpaket-Manifeste unter {source_root} -- Pruefgrundlage fehlt.')
    registry_mod = _load_jurisdiction_loader('jurisdictions.registry')
    packaged = sorted(n for n in normalized
                      if n.startswith(ARCHIVE_JURISDICTIONS_PREFIX) and n.endswith('/pack.yaml'))
    expected = sorted(ARCHIVE_JURISDICTIONS_PREFIX + m.relative_to(source_root).as_posix()
                      for m in manifests)
    missing = [k for k in expected if k not in normalized]
    if missing:
        fail(f'Laenderpaket-Manifest fehlt im Paket: {", ".join(missing)}')
    extra = [k for k in packaged if k not in expected]
    if extra:
        fail(f'Laenderpaket-Manifest im Paket ohne Quelle: {", ".join(extra)}')
    with tempfile.TemporaryDirectory(prefix='ares-packaging-smoke-packs-') as tmp:
        root = Path(tmp)
        for manifest, key in zip(manifests, expected):
            data = extract(normalized[key])
            if hashlib.sha256(data).hexdigest() != sha256_file(manifest):
                fail(f'Laenderpaket-Manifest im Paket weicht von der Quelle ab: {key}')
            target = root / key[len(ARCHIVE_JURISDICTIONS_PREFIX):]
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        try:
            registry = registry_mod.load_default_registry(root)
        except registry_mod.PackRegistryError as exc:
            fail(f'Laenderpaket-Manifest im Paket nicht lesbar: {exc}')
        codes = registry.codes()
    log(f'OK Laenderpakete im Paket: {len(expected)} Manifest(e), identisch mit Quelle, '
        f'mit dem produktiven Loader lesbar (Packs: {", ".join(codes)})')


def _source_document_files(source_root: Path) -> list[Path]:
    # Gleiche Auswahl wie jurisdictions.documents.document_paths.
    return sorted(p for p in source_root.glob('*/documents/*/*.yaml')
                  if not p.relative_to(source_root).parts[0].startswith(('_', '.')))


def check_jurisdiction_documents(normalized: Mapping[str, str], extract: Callable[[str], bytes],
                                 source_root: Path = JURISDICTIONS_ROOT) -> None:
    """X3: Rechts-/Pflichttexte liegen im Paket und sind aus den Paket-Bytes lesbar.

    Fehlt eine Textdatei im Bundle, scheitern Kostenausweis und Fusszeilen
    erst beim PDF-Aufruf. Pruefung: Vollstaendigkeit gegen den Quellbaum
    (keine Datei ohne Quelle), Byte-Identitaet, und jeder registrierte Pack
    laedt sein DocumentSet mit ``jurisdictions.documents.load_document_set``
    aus den extrahierten Paket-Bytes (Manifeste + Texte).
    """
    documents = _source_document_files(source_root)
    if not documents:
        fail(f'Keine Laenderpaket-Texte unter {source_root} -- Pruefgrundlage fehlt.')
    manifests = _source_pack_manifests(source_root)
    registry_mod = _load_jurisdiction_loader('jurisdictions.registry')
    documents_mod = _load_jurisdiction_loader('jurisdictions.documents')
    expected = sorted(ARCHIVE_JURISDICTIONS_PREFIX + d.relative_to(source_root).as_posix()
                      for d in documents)
    packaged = sorted(n for n in normalized
                      if n.startswith(ARCHIVE_JURISDICTIONS_PREFIX) and '/documents/' in n
                      and n.endswith('.yaml'))
    missing = [k for k in expected if k not in normalized]
    if missing:
        fail(f'Laenderpaket-Text fehlt im Paket: {", ".join(missing)}')
    extra = [k for k in packaged if k not in expected]
    if extra:
        fail(f'Laenderpaket-Text im Paket ohne Quelle: {", ".join(extra)}')
    with tempfile.TemporaryDirectory(prefix='ares-packaging-smoke-docs-') as tmp:
        root = Path(tmp)
        for source in [*manifests, *documents]:
            key = ARCHIVE_JURISDICTIONS_PREFIX + source.relative_to(source_root).as_posix()
            if key not in normalized:
                fail(f'Laenderpaket-Datei fehlt im Paket: {key}')
            data = extract(normalized[key])
            if hashlib.sha256(data).hexdigest() != sha256_file(source):
                fail(f'Laenderpaket-Datei im Paket weicht von der Quelle ab: {key}')
            target = root / key[len(ARCHIVE_JURISDICTIONS_PREFIX):]
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        loaded = []
        try:
            registry = registry_mod.load_default_registry(root)
            for pack in registry.all():
                document_set = documents_mod.load_document_set(pack, root)
                loaded.append(f'{pack.code}@{pack.version}: {len(document_set.sources)} Datei(en)')
        except Exception as exc:  # PackRegistryError, YAMLError, OSError ... -- fail-closed mit Ursache
            fail(f'Laenderpaket-Texte im Paket nicht lesbar: {type(exc).__name__}: {exc}')
    log(f'OK Laenderpaket-Texte im Paket: {len(expected)} Datei(en), identisch mit Quelle, '
        f'mit dem produktiven Loader lesbar ({"; ".join(loaded)})')


# ---------------------------------------------------------------------------
# 3.-5. Laufzeit-Smoke
# ---------------------------------------------------------------------------
def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(('127.0.0.1', 0))
        return s.getsockname()[1]


def port_open(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.5)
        return s.connect_ex(('127.0.0.1', port)) == 0


def http_request(url: str, *, method: str = 'GET', json_body: object | None = None,
                 headers: Mapping[str, str] | None = None,
                 timeout: float = 5.0) -> tuple[int, dict, bytes]:
    all_headers = {'Accept': '*/*', LAUNCH_HEADER: SMOKE_LAUNCH_TOKEN, **(headers or {})}
    data = None
    if json_body is not None:
        data = json.dumps(json_body).encode('utf-8')
        all_headers['Content-Type'] = 'application/json'
    req = urllib.request.Request(url, data=data, headers=all_headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, dict(resp.headers), resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, dict(exc.headers or {}), exc.read() or b''


def http_get(url: str, timeout: float = 5.0) -> tuple[int, dict, bytes]:
    return http_request(url, timeout=timeout)


# ---------------------------------------------------------------------------
# 8. PDF-Render (B-9)
# ---------------------------------------------------------------------------
# H7 N-884-03: Fusszeile je Mandatstyp (gleiche Zuordnung wie
# services/pdf/components/footer.py::footer_disclaimer_key).
FOOTER_KEY_SUFFIX_BY_MANDATE_TYPE = {
    'vermögensverwaltung': 'vermoegensverwaltung',
    'vermoegensverwaltung': 'vermoegensverwaltung',
    'anlageberatung': 'anlageberatung',
    'finanzplanung': 'finanzplanung',
    'reporting only': 'reporting',
}


def expected_footer_disclaimer(mandate_type: str | None = None) -> str:
    """Voller Fusszeilen-Text aus dem Quellbaum (produktiver Loader), fuer den
    Mandatstyp des gerenderten Mandats (ohne Typ: neutraler Text).

    Die Paket-Bytes derselben Datei sind in ``check_jurisdiction_documents``
    als byte-identisch belegt; der Text im gerenderten PDF stammt also aus der
    Datei im Paket."""
    documents_mod = _load_jurisdiction_loader('jurisdictions.documents')
    suffix = FOOTER_KEY_SUFFIX_BY_MANDATE_TYPE.get(str(mandate_type or '').strip().casefold())
    key = f'{FOOTER_DISCLAIMER_KEY}.{suffix}' if suffix else FOOTER_DISCLAIMER_KEY
    text = documents_mod.default_documents().text(key)
    if not isinstance(text, str) or not text.strip():
        fail(f'{key} im Quellbaum leer -- PDF-Pruefung hat keine Grundlage.')
    return text


def _squash(text: str) -> str:
    return ' '.join(text.split())


def check_pdf_bytes(pdf: bytes, label: str, required_texts: tuple[str, ...]) -> str:
    """Gerendertes PDF pruefen; liefert eine Kurzbeschreibung fuer das Log."""
    if not pdf.startswith(b'%PDF-'):
        fail(f'{label}: Antwort ist kein PDF (Anfang {pdf[:40]!r}).')
    if b'%%EOF' not in pdf[-1024:]:
        fail(f'{label}: PDF unvollstaendig (kein %%EOF am Ende, {len(pdf)} bytes).')
    try:
        import pypdf
    except ImportError as exc:  # fail-closed: ohne Leser keine Inhaltspruefung
        fail(f'pypdf nicht importierbar, PDF-Inhalt nicht pruefbar: {exc}')
    try:
        reader = pypdf.PdfReader(io.BytesIO(pdf))
        pages = list(reader.pages)
        text = _squash(' '.join(page.extract_text() or '' for page in pages))
        used, declared = _font_resource_usage(pages)
    except Exception as exc:  # pypdf-Fehler jeder Art -- fail-closed mit Ursache
        fail(f'{label}: PDF nicht lesbar: {type(exc).__name__}: {exc}')
    if not pages:
        fail(f'{label}: PDF ohne Seiten.')
    for needle in required_texts:
        if _squash(needle) not in text:
            fail(f'{label}: Pflichttext fehlt im PDF: {needle[:80]!r}')
    for family in EDITORIAL_FONT_FAMILIES:
        if not any(_editorial_family(u.base_font) == family
                   and u.state.startswith('eingebettet (/FontFile') for u in used):
            # C-853-01/02: weder der Subset-Name noch eine nur deklarierte
            # (unbenutzte) eingebettete Resource belegt die Einbettung; ein
            # Type3 mit Editorial-Namen ist kein eingebetteter Editorial-Font.
            fail(f'{label}: Editorial-Font {family} nicht eingebettet '
                 f'(Fallback auf Standard-Fonts?); verwendete Fonts: '
                 f'{sorted(u.describe() for u in used)}')
    # C-853-02: jede vom Inhalt TATSAECHLICH verwendete Font-Resource (Seite,
    # Form-XObjects beliebig tief, Annotation-Erscheinungsbilder N/D/R,
    # Tiling-Patterns, SMask-Gruppen, Type3-CharProcs) muss selbst
    # einen lesbaren, nichtleeren /FontFile*-Stream haben -- auch ein nicht
    # eingebetteter Standard-14-Font ist ein Befund. Kein Abgleich ueber den
    # /BaseFont-Namen: eine eingebettete Dublette belegt nichts.
    unembedded = [u for u in used if not u.embedded]
    if unembedded:
        fail(f'{label}: verwendete Font-Resource nicht eingebettet: '
             f'{[u.describe() for u in unembedded]}')
    # Konservativ (Codex C-853-02): auch jede deklarierte, unbenutzte
    # Editorial-Font-Resource muss eingebettet sein.
    broken = [d for d in declared if _editorial_family(d.base_font) and not d.embedded]
    if broken:
        fail(f'{label}: Editorial-Font-Resource nicht eingebettet: '
             f'{[d.describe() for d in broken]}')
    return (f'{label} ({len(pdf)} bytes, {len(pages)} Seite(n), '
            f'{len(used)} verwendete Font-Resource(n) eingebettet)')


FONT_FILE_KEYS = ('/FontFile', '/FontFile2', '/FontFile3')
# Textausgabe-Operatoren (PDF 1.7, 9.4.3): erst sie verwenden den aktuellen Font.
TEXT_SHOW_OPERATORS = (b'Tj', b'TJ', b"'", b'"')
# Grenze gegen pathologisch tiefe Verschachtelung (Forms, Patterns, CharProcs).
MAX_FORM_DEPTH = 32


def _editorial_family(base_font: str) -> str | None:
    """Editorial-Familie eines Subset-Namens (``ABCDEF+Inter-Bold`` -> ``Inter``)."""
    for family in EDITORIAL_FONT_FAMILIES:
        if re.fullmatch(r'[A-Z]{6}\+' + family + r'(-\w+)?', base_font):
            return family
    return None


class FontUse:
    """Eine Font-Resource an genau einer Stelle: Seite, Ort (Seite, Form-XObject-
    Pfad, Annotation), Resource-Key, /BaseFont und Einbettungszustand."""

    __slots__ = ('page', 'where', 'key', 'base_font', 'state')

    def __init__(self, page: int, where: str, key: str, base_font: str, state: str):
        self.page, self.where, self.key = page, where, key
        self.base_font, self.state = base_font, state

    @property
    def embedded(self) -> bool:
        return self.state.startswith('eingebettet')

    def describe(self) -> str:
        return f'Seite {self.page} {self.where} {self.key} {self.base_font or "?"}: {self.state}'


def _font_embedding_state(font) -> str:
    """C-853-01: Fontobjekt bis zum /FontDescriptor aufloesen (Type0 ueber
    /DescendantFonts, jeder Descendant) und den Font-Stream lesen. Liefert
    ``eingebettet (...)`` oder den Grund, warum nicht."""
    try:
        target = font.get_object()
        if not hasattr(target, 'get'):
            return f'keine Font-Resource ({type(target).__name__})'
        if target.get('/Subtype') == '/Type3':
            # N-853-7: Type3 ist ueber /CharProcs eingebettet; ein /FontFile* im
            # Descriptor zaehlt nicht. Die in den CharProcs verwendeten Fonts
            # prueft _font_resource_usage separat.
            procs = target.get('/CharProcs')
            procs = procs.get_object() if procs is not None else None
            if not procs or not hasattr(procs, 'values'):
                return 'Type3 ohne /CharProcs'
            for proc in procs.values():
                proc.get_object().get_data()
            return f'eingebettet (Type3, {len(procs)} CharProcs)'
        if target.get('/Subtype') == '/Type0':
            descendants = target.get('/DescendantFonts')
            descendants = descendants.get_object() if descendants is not None else None
            if not descendants or not isinstance(descendants, list):
                return 'Type0 ohne /DescendantFonts'
            states = [_descriptor_stream_state(d.get_object()) for d in descendants]
            bad = [st for st in states if not st.startswith('eingebettet')]
            return f'Type0-Descendant {bad[0]}' if bad else states[0]
        return _descriptor_stream_state(target)
    except Exception as exc:  # kaputter Stream/Verweis -- fail-closed mit Ursache
        return f'Font-Stream nicht lesbar ({type(exc).__name__}: {exc})'


def _descriptor_stream_state(target) -> str:
    try:
        if not hasattr(target, 'get'):
            return f'keine Font-Resource ({type(target).__name__})'
        descriptor = target.get('/FontDescriptor')
        if descriptor is None:
            return 'ohne /FontDescriptor'
        descriptor = descriptor.get_object()
        keys = [k for k in FONT_FILE_KEYS if k in descriptor]
        if not keys:
            return 'ohne Font-Stream'
        data = descriptor[keys[0]].get_object().get_data()
    except Exception as exc:  # kaputter Stream/Verweis -- fail-closed mit Ursache
        return f'Font-Stream nicht lesbar ({type(exc).__name__}: {exc})'
    if not data:
        return f'leerer Font-Stream ({keys[0]})'
    return f'eingebettet ({keys[0]}, {len(data)} bytes)'


def _font_resource_usage(pages) -> tuple[list[FontUse], list[FontUse]]:
    """C-853-02: (verwendet, deklariert) je Font-Resource -- ohne Faltung nach
    /BaseFont. ``verwendet`` = jede Font-Resource, mit der ein Textoperator
    (Tj, TJ, ', ") Text zeigt, aufgeloest gegen die beim ``Tf`` (bzw. ``gs``
    mit /Font) geltenden Resources. Ausgewertet werden alle Inhaltstraeger,
    die gezeichnet werden koennen (N-853-7):

    * Seiteninhalt und aufgerufene Form-XObjects (rekursiv, eigene
      /Resources, Font aus dem Grafikzustand des Aufrufers geerbt);
    * Annotation-Erscheinungsbilder /AP /N, /D und /R, auch als Zustands-Dict;
      jeder Ort heisst ``Annotation[i]/<N|D|R>[/<Zustand>]`` (N-853-6);
    * Tiling-Patterns (PatternType 1) und SMask-Gruppen (ExtGState /SMask /G)
      -- konservativ jede deklarierte, nicht nur die tatsaechlich gemalte;
    * Type3-CharProcs eines verwendeten Type3-Fonts (Type3-eigene
      /Resources, sonst die des Aufrufers).

    ``deklariert`` = jede Font-Resource in diesen Resource-Dicts. Unaufloesbare
    Verweise, Zyklen, unbekannte XObject-/Pattern-Typen, Annotationen mit
    Text ohne Erscheinungsbild, Widgets ohne gueltiges /AP /N, ein /AP, das
    kein Dict ist, Redact mit /OverlayText und /NeedAppearances sind Fehler
    (fail-closed, N-853-9)."""
    from pypdf.generic import ContentStream

    used: list[FontUse] = []
    declared: list[FontUse] = []
    seen_uses: set[tuple] = set()
    walked: set[tuple] = set()

    def get_dict(container, key):
        value = container.get(key) if container is not None else None
        return value.get_object() if value is not None else {}

    def identity(ref, obj) -> object:
        return getattr(ref, 'idnum', None) or id(obj)

    def record(target: list, page_no: int, where: str, key: str, ref) -> None:
        if ref is None:
            target.append(FontUse(page_no, where, key, '', 'Resource fehlt'))
            return
        obj = ref.get_object()
        base = obj.get('/BaseFont') if hasattr(obj, 'get') else None
        target.append(FontUse(page_no, where, key, str(base or '').lstrip('/'),
                              _font_embedding_state(ref)))

    def walk_side_streams(resources, page_no: int, where: str, active: frozenset, pdf, depth: int):
        """Tiling-Patterns und SMask-Gruppen der Resources (N-853-7)."""
        for name, ref in get_dict(resources, '/Pattern').items():
            pattern = ref.get_object()
            kind = pattern.get('/PatternType') if hasattr(pattern, 'get') else None
            if kind == 2:  # Shading-Pattern: kann keinen Text tragen
                continue
            if kind != 1 or not hasattr(pattern, 'get_data'):
                raise ValueError(f'Pattern {name} nicht auswertbar (PatternType {kind}, {where})')
            if '/Resources' not in pattern:
                raise ValueError(f'Tiling-Pattern {name} ohne /Resources ({where})')
            walk(pattern, pattern['/Resources'], page_no, f'{where}>Pattern{name}',
                 active, pdf, depth + 1, ident=identity(ref, pattern))
        for name, ref in get_dict(resources, '/ExtGState').items():
            state = ref.get_object()
            smask = state.get('/SMask') if hasattr(state, 'get') else None
            smask = smask.get_object() if smask is not None else None
            if smask is None or smask == '/None':
                continue
            if not hasattr(smask, 'get') or smask.get('/G') is None:
                raise ValueError(f'ExtGState {name}: /SMask ohne Gruppe /G ({where})')
            group_ref = smask.raw_get('/G') if hasattr(smask, 'raw_get') else smask['/G']
            group = group_ref.get_object()
            if not hasattr(group, 'get_data'):
                raise ValueError(f'ExtGState {name}: /SMask /G ist kein Stream ({where})')
            walk(group, group.get('/Resources', resources), page_no, f'{where}>SMask{name}',
                 active, pdf, depth + 1, ident=identity(group_ref, group))

    def use_font(font, page_no: int, where: str, active: frozenset, pdf, depth: int) -> None:
        if font is None:
            ident = (page_no, where, '?', None)
            if ident not in seen_uses:
                seen_uses.add(ident)
                used.append(FontUse(page_no, where, '?', '', 'Textausgabe ohne Font (Tf)'))
            return
        tf_where, key, ref, tf_resources = font
        obj = ref.get_object() if ref is not None else None
        ident = (page_no, tf_where, key, identity(ref, obj) if obj is not None else None)
        if ident in seen_uses:
            return
        seen_uses.add(ident)
        record(used, page_no, tf_where, key, ref)
        if hasattr(obj, 'get') and obj.get('/Subtype') == '/Type3':
            # Type3 ist ueber seine CharProcs eingebettet; die darin verwendeten
            # Fonts muessen ihrerseits eingebettet sein.
            charprocs = get_dict(obj, '/CharProcs')
            procs_resources = obj.get('/Resources', tf_resources)
            for glyph, proc in charprocs.items():
                walk(proc.get_object(), procs_resources, page_no, f'{tf_where}>{key}/CharProc{glyph}',
                     active, pdf, depth + 1, ident=(identity(ref, obj), str(glyph)))

    def walk(stream, resources, page_no: int, where: str, active: frozenset, pdf, depth: int,
             font=None, ident=None):
        """``font`` = (Ort, Key, Resource, Resources) des aktuellen Fonts im
        Grafikzustand; ein Form-XObject erbt ihn vom Aufrufer, q/Q sichern und
        stellen ihn her."""
        if depth > MAX_FORM_DEPTH:
            raise ValueError(f'Inhalte tiefer als {MAX_FORM_DEPTH} verschachtelt ({where})')
        if ident is not None:
            if ident in active:
                raise ValueError(f'Zyklus bei {where}')
            active = active | {ident}
        resources = resources.get_object() if resources is not None else None
        fonts = get_dict(resources, '/Font')
        xobjects = get_dict(resources, '/XObject')
        states = get_dict(resources, '/ExtGState')
        for key, ref in fonts.items():
            record(declared, page_no, where, str(key), ref)
        side_key = (page_no, where, id(resources))
        if side_key not in walked:
            walked.add(side_key)
            walk_side_streams(resources, page_no, where, active, pdf, depth)
        stack: list = []
        content = stream if isinstance(stream, ContentStream) else ContentStream(stream, pdf)
        for operands, operator in content.operations:
            if operator == b'q':
                stack.append(font)
            elif operator == b'Q':
                if not stack:
                    raise ValueError(f'Q ohne q ({where})')
                font = stack.pop()
            elif operator == b'Tf' and operands:
                key = str(operands[0])
                font = (where, key, fonts.get(key), resources)
            elif operator == b'gs' and operands:
                name = str(operands[0])
                state = states.get(name)
                if state is None:
                    raise ValueError(f'ExtGState {name} fehlt in den Resources ({where})')
                state = state.get_object()
                if '/Font' in state:
                    entry = state['/Font'].get_object()
                    font = (where, f'{name}/Font', entry[0] if entry else None, resources)
            elif operator in TEXT_SHOW_OPERATORS:
                # Verwendet ist ein Font erst, wenn mit ihm Text gezeigt wird
                # (ReportLab setzt z. B. je Seite ein ungenutztes /F1 Helvetica).
                use_font(font, page_no, where, active, pdf, depth)
            elif operator == b'Do' and operands:
                name = str(operands[0])
                ref = xobjects.get(name)
                if ref is None:
                    raise ValueError(f'XObject {name} fehlt in den Resources ({where})')
                xobj = ref.get_object()
                subtype = xobj.get('/Subtype')
                if subtype == '/Image':
                    continue
                if subtype != '/Form':
                    raise ValueError(f'XObject {name} nicht auswertbar (Subtype {subtype}, {where})')
                # Form ohne eigene /Resources erbt die des Aufrufers (PDF 1.7, 8.10.1).
                walk(xobj, xobj.get('/Resources', resources), page_no, f'{where}>{name}',
                     active, pdf, depth + 1, font, ident=identity(ref, xobj))

    root = pages[0].pdf.trailer['/Root'].get_object() if pages else {}
    acroform = get_dict(root, '/AcroForm')
    if acroform.get('/NeedAppearances'):
        raise ValueError('/AcroForm /NeedAppearances: Erscheinungsbilder erzeugt erst der Leser')
    for page_no, page in enumerate(pages, start=1):
        resources = page.get('/Resources')
        contents = page.get_contents()
        if contents is not None:
            walk(contents, resources, page_no, 'Seite', frozenset(), page.pdf, 0)
        else:
            res = resources.get_object() if resources is not None else None
            for key, ref in get_dict(res, '/Font').items():
                record(declared, page_no, 'Seite', str(key), ref)
        for index, annot in enumerate(page.get('/Annots') or []):
            annot = annot.get_object()
            if not hasattr(annot, 'get'):
                raise ValueError(f'Annotation[{index}] auf Seite {page_no} ist kein Dict')
            subtype = annot.get('/Subtype')
            if subtype == '/Redact' and annot.get('/OverlayText') is not None:
                # N-853-9: den Overlay-Text setzt erst der Leser beim Anwenden,
                # mit dem Font aus /DA bzw. dessen Standardfont.
                raise ValueError(f'Annotation[{index}] auf Seite {page_no}: Redact mit '
                                 f'/OverlayText (Text entsteht erst beim Anwenden)')
            raw_ap = annot.get('/AP')
            raw_ap = raw_ap.get_object() if raw_ap is not None else None
            if raw_ap is not None and (hasattr(raw_ap, 'get_data') or not hasattr(raw_ap, 'items')):
                # N-853-9: /AP muss ein Dict sein (PDF 1.7, 12.5.5); ein Stream
                # an seiner Stelle ist ungueltig und wird vom Leser ersetzt.
                raise ValueError(f'Annotation[{index}] auf Seite {page_no}: /AP ist kein Dict '
                                 f'({type(raw_ap).__name__})')
            appearances = raw_ap or {}
            if subtype == '/Widget' and appearances.get('/N') is None:
                # N-853-9: ein Widget ohne gueltiges /AP /N zeichnet der Leser
                # selbst -- mit /DA aus Feld, Elternfeld oder /AcroForm und
                # einem Font aus /DR, egal wo /DA steht.
                raise ValueError(f'Annotation[{index}] auf Seite {page_no}: Widget ohne '
                                 f'gueltiges Erscheinungsbild (/AP /N fehlt)')
            if not appearances:
                if subtype == '/FreeText' and annot.get('/DA') is not None:
                    raise ValueError(f'Annotation[{index}] auf Seite {page_no}: Text ohne '
                                     f'Erscheinungsbild (/DA ohne /AP)')
                continue
            for ap_key in ('/N', '/D', '/R'):
                ap = appearances.get(ap_key)
                if ap is None:
                    continue
                ap_ref = appearances.raw_get(ap_key)
                ap = ap.get_object()
                base = f'Annotation[{index}]{ap_key}'
                if hasattr(ap, 'get_data'):
                    entries = [(base, ap_ref, ap)]
                elif hasattr(ap, 'items'):
                    entries = [(f'{base}/{str(name).lstrip("/")}', ap.raw_get(name), ap[name])
                               for name in ap]
                else:
                    raise ValueError(f'{base} auf Seite {page_no} nicht auswertbar')
                for where, ref, stream in entries:
                    stream = stream.get_object()
                    if not hasattr(stream, 'get_data'):
                        raise ValueError(f'{where} auf Seite {page_no} ist kein Stream')
                    walk(stream, stream.get('/Resources', resources), page_no, where,
                         frozenset(), page.pdf, 1, ident=identity(ref, stream))
    return used, declared


def run_pdf_render_smoke(base: str, documents: tuple[str, ...] = PDF_SMOKE_DOCUMENTS,
                         after_pdfs: Callable | None = None) -> list[str]:
    """Admin, Kunde und Mandat ueber die API anlegen und PDFs rendern lassen."""
    password = 'Smoke-' + secrets.token_urlsafe(18) + '-9a'

    def call(method: str, path: str, body: object | None = None,
             token: str | None = None) -> tuple[int, dict, bytes]:
        headers = {'Authorization': f'Bearer {token}'} if token else {}
        return http_request(base + path, method=method, json_body=body, headers=headers,
                            timeout=60.0)

    def created(step: str, status: int, body: bytes) -> dict:
        if status != 201:
            fail(f'PDF-Smoke: {step} antwortet HTTP {status}: {body[:300]!r}')
        return json.loads(body)

    status, _, body = call('POST', '/auth/bootstrap-admin', {
        'username': 'packaging-smoke', 'password': password, 'full_name': 'Packaging Smoke',
    })
    admin = created('Ersteinrichtung (/auth/bootstrap-admin)', status, body)
    token = admin['access_token']
    status, _, body = call('POST', '/clients', {
        'client_number': 'SMOKE-1', 'first_name': 'Smoke', 'last_name': 'Paket',
        'advisor_id': admin['user']['id'], 'data_classification': 'synthetic',
    }, token)
    client = created('Kunde anlegen (/clients)', status, body)
    status, _, body = call('POST', f"/clients/{client['id']}/mandates", {
        'mandate_number': 'SMOKE-M1', 'data_classification': 'synthetic',
    }, token)
    mandate = created('Mandat anlegen', status, body)
    footer = expected_footer_disclaimer(mandate.get('mandate_type'))
    rendered = []
    for name in documents:
        status, headers, pdf = call('GET', f"/mandates/{mandate['id']}/reports/{name}.pdf",
                                    token=token)
        ctype = {k.lower(): v for k, v in headers.items()}.get('content-type', '')
        if status != 200 or 'application/pdf' not in ctype:
            fail(f'PDF-Smoke: {name}.pdf antwortet HTTP {status} ({ctype}): {pdf[:300]!r}')
        rendered.append(check_pdf_bytes(pdf, f'{name}.pdf', (footer, FOOTER_CREATED_MARKER)))
    # H-180: Demo-/Dev-Seeds nur im Dev-Modus -- in der gepackten EXE gesperrt.
    status, _, body = call('POST', '/admin/system/foundation-example', {}, token)
    if status != 403:
        fail(f'Demo-Systemfall in der gepackten EXE nicht gesperrt (HTTP {status}): {body[:200]!r}')
    log('OK Demo-Systemfall (Foundation Case) in der gepackten EXE gesperrt (403)')
    if after_pdfs is not None:  # N-926-01: run_strategy_smoke im Start-Smoke
        after_pdfs(call, token, client['id'], mandate['id'])
    return rendered


def strategy_inputs() -> dict:
    """Risikoprofil- und Nachhaltigkeits-Payload aus denselben Quellen wie die
    Backend-Tests (Fragebogentexte aus dem Monolith), in einem isolierten
    Python-Prozess im Repo gerechnet -- der Smoke-Prozess importiert kein Backend."""
    root = Path(tempfile.mkdtemp(prefix='ares-smoke-inputs-'))
    try:
        env = isolated_env(root, free_port(), root / 'data' / 'unused.db')
        code = ('import json; from tests.risk_fixture_helpers import standard_risk_payload; '
                'from core import sustainability_preference as sp; '
                'print("SMOKE_INPUTS " + json.dumps({"risk": standard_risk_payload(), '
                '"esg": {"questionnaire_version": sp.QUESTIONNAIRE_VERSION, "definition_hash": sp.definition_hash()}}))')
        proc = subprocess.run([sys.executable, '-c', code], cwd=str(BACKEND_ROOT), env=env, capture_output=True,
                              text=True, encoding='utf-8', errors='replace', timeout=300, check=False)
        lines = [line for line in (proc.stdout or '').splitlines() if line.startswith('SMOKE_INPUTS ')]
        if proc.returncode != 0 or not lines:
            fail(f'Strategie-Smoke: Eingaben nicht erzeugbar (Exit {proc.returncode}): {(proc.stderr or "")[-1500:]}')
        return json.loads(lines[-1][len('SMOKE_INPUTS '):])
    finally:
        shutil.rmtree(root, ignore_errors=True)


def run_strategy_smoke(call, token: str, client_id: str, mandate_id: str) -> None:
    """N-935-01 (H-187 Fixrunde 1): der Server der gepackten EXE nimmt NIE ein
    Testpaket an. Dieser Start laeuft mit einer .env neben der EXE und mit der
    Variable in Kleinschreibung (Direktstart ohne Shell) -- generate muss
    trotzdem typisiert mit REFERENCE_DATA_PACKAGE_MISSING (409) ablehnen.
    Den Optimizer im Artefakt belegt der Strategie-Selbsttest
    (release_checks.check_self_test_strategy)."""
    inputs = strategy_inputs()
    status, _, body = call('POST', f'/mandates/{mandate_id}/risk-assessments', inputs['risk'], token)
    if status != 201:
        fail(f'Strategie-Smoke: Risikoprofil antwortet HTTP {status}: {body[:300]!r}')
    status, _, body = call('POST', f'/clients/{client_id}/wealth-positions', {
        'label': 'Depot CHF (Smoke, synthetisch)', 'position_type': 'Depot', 'assignment': 'Beratungsvermögen',
        'current_value_rappen': 50_000_000, 'currency': 'CHF', 'depot_bank': 'Testbank (Smoke)',
        'alloc_equities_bps': 4000, 'alloc_bonds_bps': 5000, 'alloc_liquidity_bps': 1000,
    }, token)
    if status not in (200, 201):
        fail(f'Strategie-Smoke: Depot antwortet HTTP {status}: {body[:300]!r}')
    status, _, body = call('POST', f'/mandates/{mandate_id}/sustainability-preferences', {
        **inputs['esg'], 'response_status': 'declined', 'esg_relevance': None, 'esg_characteristic': None,
        'exclusions': [], 'information_acknowledged': False, 'client_confirmed': True, 'capture_channel': 'in_person',
    }, token)
    if status != 201:
        fail(f'Strategie-Smoke: Nachhaltigkeitspraeferenz antwortet HTTP {status}: {body[:300]!r}')
    status, _, body = call('POST', f'/mandates/{mandate_id}/target-allocation/generate', {'preferences': {}}, token)
    if status != 409 or b'REFERENCE_DATA_PACKAGE_MISSING' not in body:
        fail(f'N-935-01: der Server der gepackten EXE rechnete mit einem Testpaket aus .env/Umgebung '
             f'(generate HTTP {status}): {body[:500]!r}')
    log('OK N-935-01 Server nimmt kein Testpaket an (.env neben der EXE, Variable in Kleinschreibung): '
        'generate 409 REFERENCE_DATA_PACKAGE_MISSING')
    run_negative_path_smoke(call, token, client_id, mandate_id)
    run_secret_key_decoy_smoke(call, token)


def typed_reason_code(body: bytes) -> str | None:
    """H-215 C-H215-960-02: nur der strukturierte ``detail.reason_code`` zaehlt,
    nie ein Textfragment."""
    try:
        detail = json.loads(body or b'null').get('detail')
    except (ValueError, AttributeError):
        return None
    return detail.get('reason_code') if isinstance(detail, dict) else None


def run_negative_path_smoke(call, token: str, client_id: str, mandate_id: str) -> None:
    """H-214 (H-212 §3 Lauf N): frische Installation ohne Firmen-, IC-, Gebuehren-
    und Produktangaben. Jede Stufe sperrt typisiert; es entsteht kein
    Musterprodukt, kein Empfehlungslauf und kein Kunden-PDF."""
    status, _, body = call('GET', '/products', None, token)
    if status != 200 or json.loads(body or b'[]') != []:
        fail(f'Lauf N: die gepackte EXE zeigt Produkte ohne Erfassung (Musterkatalog?): HTTP {status} {body[:300]!r}')
    status, _, body = call('GET', '/product-universe/readiness?jurisdiction=CH', None, token)
    readiness = json.loads(body or b'{}') if status == 200 else {}
    if readiness.get('state') != 'PRODUCT_UNIVERSE_NOT_CONFIGURED' or readiness.get('pool_products') != 0:
        fail(f'Lauf N: Bereitschaft des Produktuniversums nicht typisiert gesperrt: HTTP {status} {body[:300]!r}')
    status, _, body = call('POST', f'/mandates/{mandate_id}/recommendations/generate', {}, token)
    code = typed_reason_code(body)
    if status != 409 or code not in ('REFERENCE_DATA_PACKAGE_MISSING', 'PRODUCT_UNIVERSE_NOT_CONFIGURED'):
        fail(f'Lauf N: Empfehlungslauf ohne Universum/IC nicht typisiert gesperrt (Reason-Code {code!r}): '
             f'HTTP {status} {body[:300]!r}')
    status, _, body = call('GET', f'/mandates/{mandate_id}/recommendations', None, token)
    if status != 200 or json.loads(body or b'null') != []:
        fail(f'Lauf N: nach der Sperre existiert ein Empfehlungslauf: HTTP {status} {body[:300]!r}')
    status, _, body = call('GET', f'/mandates/{mandate_id}/recommendations/current/payload', None, token)
    if status not in (404, 409):
        fail(f'Lauf N: es existiert ein Empfehlungslauf, obwohl alles gesperrt ist: HTTP {status} {body[:200]!r}')
    status, _, body = call('GET', f'/mandates/{mandate_id}/reports/kundeninformation.pdf', None, token)
    code = typed_reason_code(body)
    if status != 409 or code != 'CLIENT_INFORMATION_TENANT_DATA_MISSING' or body.startswith(b'%PDF'):
        fail(f'Lauf N: Kundeninformation ohne rechtliche Angaben nicht typisiert gesperrt (Reason-Code {code!r}): '
             f'HTTP {status} {body[:300]!r}')
    status, _, body = call('GET', '/products', None, token)
    if status != 200 or json.loads(body or b'[]') != []:
        fail(f'Lauf N: nach den gesperrten Schritten existieren Produkte: {body[:300]!r}')
    log('OK H-214 Lauf N: keine Produkte, Bereitschaft PRODUCT_UNIVERSE_NOT_CONFIGURED, Empfehlung 409 ohne Lauf, '
        'Kundeninformation 409 CLIENT_INFORMATION_TENANT_DATA_MISSING')


def assert_no_font_fallback(logtext: str) -> None:
    hits = [m for m in FONT_FALLBACK_LOG_MARKERS if m in logtext]
    if hits:
        fail(f'Backend-Log meldet Font-Fallback beim PDF-Render: {", ".join(hits)}')


def _load_db_location():
    """core/db_location.py direkt laden (Standardbibliothek, ohne Paket-Init)."""
    spec = importlib.util.spec_from_file_location(
        '_ares_db_location', BACKEND_ROOT / 'core' / 'db_location.py')
    if spec is None or spec.loader is None:
        fail('core/db_location.py nicht ladbar -- produktiver Datenpfad unbekannt.')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def live_paths() -> list[Path]:
    """Produktive Datenpfade des ausfuehrenden Benutzers (nie beschreiben).

    Quelle ist ``core.db_location.default_db_path()`` -- dieselbe Funktion,
    aus der ``config.Settings.db_path`` seinen Default bezieht.
    """
    live_db = Path(_load_db_location().default_db_path())
    return [live_db, live_db.parent, Path.home() / 'ares']


def owner_paths() -> list[Path]:
    """N-926-06: Owner-Ordner des ausfuehrenden Benutzers (Electron nutzt die
    Known-Folder-API, nicht die Umgebungsvariablen des Kindprozesses)."""
    paths = list(live_paths())
    appdata = os.environ.get('APPDATA')
    localappdata = os.environ.get('LOCALAPPDATA')
    if appdata:
        paths.append(Path(appdata) / 'Ares')
    if localappdata:
        paths += [Path(localappdata) / 'Programs' / 'Ares', Path(localappdata) / 'Ares',
                  Path(localappdata) / 'ares-updater']
    return paths


def owner_listing(paths: list[Path], limit: int = 20000) -> dict[str, tuple | None]:
    """Rekursives Listing (Groesse, mtime) -- nur lesend."""
    out: dict[str, tuple | None] = {}
    for base in paths:
        if not base.exists():
            out[str(base)] = None
            continue
        items = [base] + (sorted(base.rglob('*')) if base.is_dir() else [])
        for item in items[:limit]:
            try:
                st = item.stat()
            except OSError:
                continue
            out[str(item)] = ('dir',) if item.is_dir() else (st.st_size, st.st_mtime_ns)
    return out


def snapshot(paths: list[Path]) -> dict[str, tuple | None]:
    out: dict[str, tuple | None] = {}
    for p in paths:
        try:
            st = p.stat()
            out[str(p)] = (st.st_size, st.st_mtime_ns) if p.is_file() else ('dir', len(list(p.iterdir())))
        except FileNotFoundError:
            out[str(p)] = None
    return out


def isolated_env(root: Path, port: int, db_path: Path) -> dict[str, str]:
    home = root / 'home'
    for sub in ('home', 'home/AppData/Roaming', 'home/AppData/Local', 'tmp', 'backups', 'data'):
        (root / sub).mkdir(parents=True, exist_ok=True)
    keep = ('SYSTEMROOT', 'SYSTEMDRIVE', 'WINDIR', 'COMSPEC', 'PATHEXT', 'PATH',
            'NUMBER_OF_PROCESSORS', 'PROCESSOR_ARCHITECTURE', 'OS')
    env = {k: v for k, v in os.environ.items() if k.upper() in keep}
    env.update({
        'HOME': str(home),
        'USERPROFILE': str(home),
        'HOMEDRIVE': home.drive or 'C:',
        'HOMEPATH': str(home)[len(home.drive):] if home.drive else str(home),
        'APPDATA': str(home / 'AppData' / 'Roaming'),
        'LOCALAPPDATA': str(home / 'AppData' / 'Local'),
        'TEMP': str(root / 'tmp'),
        'TMP': str(root / 'tmp'),
        'PYTHONUNBUFFERED': '1',
        'APP_ENV': 'development',
        'DESKTOP_LAUNCH_TOKEN': SMOKE_LAUNCH_TOKEN,
        'APP_HOST': '127.0.0.1',
        'APP_PORT': str(port),
        'DB_PATH': str(db_path),
        'BACKUP_DIR': str(root / 'backups'),
        'LOG_DIR': str(root / 'logs'),
        'BACKUP_ENABLED': 'false',
        'BACKUP_SCHEDULER_ENABLED': 'false',
        'PRICE_SCHEDULER_ENABLED': 'false',
        'MARKET_DATA_DAILY_REFRESH_ENABLED': 'false',
        'MARKET_DATA_CACHE_PURGE_ENABLED': 'false',
        'TELEMETRY_ENABLED': 'false',
        'SMTP_ENABLED': 'false',
        # RB-1: wie die Desktop-Shell -- Ablage im (temporaeren) userData-Ordner.
        'TENANT_MASTER_KEK_FILE': str(kek_store_path(root)),
        # EXE-P (H-187): Ablage des SQLCipher-Schluessels, ebenfalls wie die Shell.
        'DB_KEY_FILE': str(db_key_store_path(root)),
        # H-217 C-G1-02: Ablage des Anmeldeschluessels, wie die Shell.
        'SECRET_KEY_FILE': str(secret_key_store_path(root)),
    })
    return env


def secret_key_store_path(root: Path) -> Path:
    return root / 'home' / 'AppData' / 'Roaming' / 'Ares' / SECRET_KEY_STORE_NAME


def db_key_store_path(root: Path) -> Path:
    return root / 'home' / 'AppData' / 'Roaming' / 'Ares' / DB_KEY_STORE_NAME


def kek_store_path(root: Path) -> Path:
    return root / 'home' / 'AppData' / 'Roaming' / 'Ares' / KEK_STORE_NAME


class _DataBlob(ctypes.Structure):
    _fields_ = [('cbData', ctypes.c_uint32), ('pbData', ctypes.POINTER(ctypes.c_char))]


def dpapi_unprotect(blob: bytes, entropy: bytes) -> bytes:
    """CryptUnprotectData (Benutzer-Scope) -- nur auf der Wegwerf-Ablage des Smokes."""
    crypt32 = ctypes.WinDLL('crypt32', use_last_error=True)
    kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
    crypt32.CryptUnprotectData.argtypes = [
        ctypes.POINTER(_DataBlob), ctypes.c_void_p, ctypes.POINTER(_DataBlob),
        ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32, ctypes.POINTER(_DataBlob),
    ]
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    in_buf = ctypes.create_string_buffer(blob, len(blob))
    ent_buf = ctypes.create_string_buffer(entropy, len(entropy))
    in_blob = _DataBlob(len(blob), ctypes.cast(in_buf, ctypes.POINTER(ctypes.c_char)))
    ent_blob = _DataBlob(len(entropy), ctypes.cast(ent_buf, ctypes.POINTER(ctypes.c_char)))
    out = _DataBlob()
    if not crypt32.CryptUnprotectData(ctypes.byref(in_blob), None, ctypes.byref(ent_blob),
                                      None, None, 0x01, ctypes.byref(out)):
        fail(f'KEK-Ablage nicht mit DPAPI (Benutzer-Scope) entschluesselbar '
             f'(Windows-Fehler {ctypes.get_last_error()}).')
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        kernel32.LocalFree(ctypes.cast(out.pbData, ctypes.c_void_p))


def check_kek_store(root: Path) -> tuple[bytes, str]:
    store = kek_store_path(root)
    if not store.is_file():
        fail(f'Erststart hat keine KEK-Ablage angelegt: {store}')
    others = [p.name for p in store.parent.iterdir()
              if p.name not in (KEK_STORE_NAME, DB_KEY_STORE_NAME, SECRET_KEY_STORE_NAME)]
    if others:
        fail(f'Neben der KEK-Ablage liegen unerwartete Dateien (Temp-Reste?): {others}')
    raw = store.read_bytes()
    if not raw.startswith(KEK_STORE_MAGIC):
        fail('KEK-Ablage hat nicht die erwartete Format-Kennung.')
    kek = dpapi_unprotect(raw[len(KEK_STORE_MAGIC):], KEK_STORE_ENTROPY).decode('ascii')
    if len(kek) != 44:
        fail('KEK-Ablage enthaelt keinen Fernet-Key.')
    if kek.encode('ascii') in raw:
        fail('KEK steht im Klartext in der Ablage.')
    return raw, kek


def check_db_key_store(root: Path, db_path: Path) -> tuple[bytes, str]:
    """EXE-P (H-187): Erststart legt die DPAPI-Ablage des Datenbankschluessels an;
    die Datenbank ist SQLCipher-verschluesselt (kein Klartext-Kopf)."""
    store = db_key_store_path(root)
    if not store.is_file():
        fail(f'Erststart hat keine Ablage des Datenbankschluessels angelegt: {store}')
    raw = store.read_bytes()
    if not raw.startswith(DB_KEY_STORE_MAGIC):
        fail('Ablage des Datenbankschluessels hat nicht die erwartete Format-Kennung.')
    key = dpapi_unprotect(raw[len(DB_KEY_STORE_MAGIC):], DB_KEY_STORE_ENTROPY).decode('ascii')
    if not re.fullmatch(r'[0-9a-f]{64}', key):
        fail('Ablage des Datenbankschluessels enthaelt keinen 64-stelligen Hex-Schluessel.')
    if key.encode('ascii') in raw:
        fail('Datenbankschluessel steht im Klartext in der Ablage.')
    with db_path.open('rb') as handle:
        head = handle.read(16)
    if head == SQLITE_PLAINTEXT_HEADER:
        fail(f'Smoke-DB ist eine Klartext-SQLite-Datei (kein SQLCipher): {db_path}')
    return raw, key


def assert_kek_not_logged(kek: str, paths: list[Path]) -> None:
    for path in paths:
        files = [path] if path.is_file() else (sorted(p for p in path.rglob('*') if p.is_file()) if path.is_dir() else [])
        for item in files:
            if kek.encode('ascii') in item.read_bytes():
                fail(f'Master-KEK steht im Klartext in {item}.')


def run_restart_smoke(exe_copy: Path, env: dict[str, str], port: int, log_file: Path,
                      timeout: float, grace: float) -> None:
    """Zweiter Start auf derselben DB und Ablage: laedt die KEK, erzeugt keine neue."""
    base = f'http://127.0.0.1:{port}'
    with log_file.open('wb') as out:
        proc = subprocess.Popen(
            [str(exe_copy)], cwd=str(exe_copy.parent), env=env,
            stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
            creationflags=subprocess.CREATE_NEW_PROCESS_GROUP,
        )
        try:
            started = time.monotonic()
            ready = False
            while time.monotonic() - started < timeout:
                if proc.poll() is not None:
                    fail(f'Zweiter Start beendete sich vor Readiness (Exit {proc.returncode}).\n'
                         f'--- backend.log ---\n{tail(log_file)}')
                try:
                    status, _, _ = http_get(base + '/health/ready', timeout=3)
                    if status == 200:
                        ready = True
                        break
                except (urllib.error.URLError, ConnectionError, socket.timeout, OSError):
                    pass
                time.sleep(1)
            if not ready:
                fail(f'Zweiter Start nicht innerhalb {timeout:.0f}s bereit.\n'
                     f'--- backend.log ---\n{tail(log_file)}')
        finally:
            graceful = stop_process(proc, port, grace) if proc.poll() is None else False
    if not graceful:
        fail('Zweiter Start liess sich nicht sauber per CTRL_BREAK beenden.')
    text = log_file.read_text(encoding='utf-8', errors='replace')
    if 'Master-KEK: loaded' not in text:
        fail(f'Zweiter Start hat die KEK nicht aus der Ablage geladen.\n--- backend.log ---\n{tail(log_file)}')
    if 'Datenbankschluessel (gepackte EXE): loaded' not in text:
        fail(f'Zweiter Start hat den Datenbankschluessel nicht aus der Ablage geladen.\n'
             f'--- backend.log ---\n{tail(log_file)}')


def run_refused_start_smoke(exe_copy: Path, timeout: float) -> None:
    """EXE-P (H-187): ohne Ablageort des Datenbankschluessels startet die gepackte
    EXE nicht (klarer Startfehler, keine Datenbankdatei, nie Klartext)."""
    root = Path(tempfile.mkdtemp(prefix='ares-packaging-refused-'))
    try:
        port = free_port()
        db_path = root / 'data' / 'refused.db'
        env = isolated_env(root, port, db_path)
        env.pop('DB_KEY_FILE', None)
        log_file = root / 'backend-refused.log'
        with log_file.open('wb') as out:
            proc = subprocess.run([str(exe_copy)], cwd=str(exe_copy.parent), env=env, stdin=subprocess.DEVNULL,
                                  stdout=out, stderr=subprocess.STDOUT, timeout=timeout, check=False)
        text = log_file.read_text(encoding='utf-8', errors='replace')
        if proc.returncode == 0:
            fail(f'Gepackte EXE ohne Datenbankschluessel endete mit Exit 0.\n--- log ---\n{tail(log_file)}')
        if 'Start abgebrochen' not in text or 'DB_KEY_FILE' not in text:
            fail(f'Gepackte EXE ohne Datenbankschluessel: kein klarer Startfehler im Log.\n--- log ---\n{tail(log_file)}')
        if db_path.exists():
            fail(f'Gepackte EXE ohne Datenbankschluessel hat eine Datenbankdatei angelegt: {db_path}')
        log(f'OK EXE-P ohne Datenbankschluessel: Startfehler (Exit {proc.returncode}), keine Datenbankdatei')
    except subprocess.TimeoutExpired:
        fail('Gepackte EXE ohne Datenbankschluessel hat sich nicht selbst beendet (haengt statt Startfehler).')
    finally:
        shutil.rmtree(root, ignore_errors=True)


def run_refused_secret_start_smoke(exe_copy: Path, timeout: float) -> None:
    """H-217 C-G1-02: ohne Ablageort des Anmeldeschluessels startet die gepackte EXE
    nicht (klarer Startfehler, keine Datenbankdatei) -- auch nicht mit einem
    SECRET_KEY aus der Umgebung."""
    root = Path(tempfile.mkdtemp(prefix='ares-packaging-refused-secret-'))
    try:
        port = free_port()
        db_path = root / 'data' / 'refused.db'
        env = isolated_env(root, port, db_path)
        env.pop('SECRET_KEY_FILE', None)
        env['SECRET_KEY'] = SECRET_KEY_DECOY
        log_file = root / 'backend-refused-secret.log'
        with log_file.open('wb') as out:
            proc = subprocess.run([str(exe_copy)], cwd=str(exe_copy.parent), env=env, stdin=subprocess.DEVNULL,
                                  stdout=out, stderr=subprocess.STDOUT, timeout=timeout, check=False)
        text = log_file.read_text(encoding='utf-8', errors='replace')
        if proc.returncode == 0:
            fail(f'Gepackte EXE ohne Anmeldeschluessel endete mit Exit 0.\n--- log ---\n{tail(log_file)}')
        if 'Start abgebrochen' not in text or 'SECRET_KEY_FILE' not in text:
            fail(f'Gepackte EXE ohne Anmeldeschluessel: kein klarer Startfehler im Log.\n--- log ---\n{tail(log_file)}')
        if db_path.exists():
            fail(f'Gepackte EXE ohne Anmeldeschluessel hat eine Datenbankdatei angelegt: {db_path}')
        if SECRET_KEY_DECOY in text:
            fail('Der Koeder-Schluessel steht im Log der gepackten EXE.')
        log(f'OK H-217 ohne Anmeldeschluessel: Startfehler (Exit {proc.returncode}), keine Datenbankdatei, '
            'SECRET_KEY aus der Umgebung wirkungslos')
    except subprocess.TimeoutExpired:
        fail('Gepackte EXE ohne Anmeldeschluessel hat sich nicht selbst beendet (haengt statt Startfehler).')
    finally:
        shutil.rmtree(root, ignore_errors=True)


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b'=').decode('ascii')


def resign_jwt(token: str, key: str) -> str:
    """Gleicher Kopf und Inhalt, HS256-Signatur mit ``key`` (nur Smoke-Pruefung)."""
    head, payload, _sig = token.split('.')
    signature = hmac.new(key.encode('utf-8'), f'{head}.{payload}'.encode('ascii'), hashlib.sha256).digest()
    return f'{head}.{payload}.{_b64url(signature)}'


def run_secret_key_decoy_smoke(call, token: str) -> None:
    """H-217 C-G1-02/-03: ein mit dem Koeder (SECRET_KEY der Umgebung) signiertes
    Token wird abgelehnt, das echte angenommen."""
    status, _, _ = call('GET', '/auth/me', None, token)
    if status != 200:
        fail(f'H-217: das echte Anmeldetoken wird nicht angenommen (HTTP {status}).')
    status, _, body = call('GET', '/auth/me', None, resign_jwt(token, SECRET_KEY_DECOY))
    if status != 401:
        fail(f'H-217: die gepackte EXE nimmt ein mit SECRET_KEY aus der Umgebung signiertes Token an '
             f'(HTTP {status}): {body[:200]!r}')
    _ISSUED_TOKENS.append(token)
    log('OK H-217 Koeder: mit SECRET_KEY aus der Umgebung signiertes Token abgelehnt (401), echtes angenommen')


def check_secret_key_store(root: Path, logtexts: list[str], log_paths: list[Path]) -> None:
    """H-217 C-G1-02: Erststart erzeugt die DPAPI-Ablage, der zweite Start laedt sie;
    genau dieser Schluessel signiert die Anmeldungen und steht in keinem Log."""
    if 'Anmeldeschluessel (gepackte EXE): generated' not in logtexts[0]:
        fail('Erststart hat keinen eigenen Anmeldeschluessel erzeugt.')
    if 'Anmeldeschluessel (gepackte EXE): loaded' not in logtexts[1]:
        fail('Zweiter Start hat den Anmeldeschluessel nicht aus der Ablage geladen.')
    raw = secret_key_store_path(root).read_bytes()
    if not raw.startswith(SECRET_KEY_STORE_MAGIC):
        fail('Ablage des Anmeldeschluessels hat nicht die erwartete Format-Kennung.')
    key = dpapi_unprotect(raw[len(SECRET_KEY_STORE_MAGIC):], SECRET_KEY_STORE_ENTROPY).decode('ascii')
    if not re.fullmatch(r'[0-9a-f]{64}', key) or key.encode('ascii') in raw:
        fail('Ablage des Anmeldeschluessels enthaelt keinen geschuetzten 64-stelligen Hex-Schluessel.')
    if not _ISSUED_TOKENS or resign_jwt(_ISSUED_TOKENS[-1], key) != _ISSUED_TOKENS[-1]:
        fail('H-217: die Anmeldungen sind nicht mit dem Schluessel aus der Ablage signiert.')
    assert_kek_not_logged(key, log_paths)
    log('OK H-217 Anmeldeschluessel: Erststart erzeugt eine DPAPI-Ablage, zweiter Start laedt sie, '
        'Anmeldungen damit signiert, kein Klartext in Logs')


def assert_not_live(db_path: Path) -> None:
    resolved = os.path.normcase(str(db_path.resolve()))
    for live in live_paths():
        live_norm = os.path.normcase(str(live.resolve()))
        if resolved == live_norm or resolved.startswith(live_norm + os.sep):
            fail(f'Smoke-DB {db_path} liegt im produktiven Datenpfad {live} -- Abbruch.')


def schema_view_names() -> list[str]:
    sql = SCHEMA_SQL.read_text(encoding='utf-8')
    names = re.findall(r'CREATE\s+VIEW\s+(?:IF\s+NOT\s+EXISTS\s+)?["`\[]?(\w+)', sql, re.I)
    if not names:
        fail('ares_schema.sql definiert keine Views -- Schemafund-Pruefung hat keine Grundlage.')
    return sorted(set(names))


def tail(path: Path, lines: int = 60) -> str:
    try:
        return '\n'.join(path.read_text(encoding='utf-8', errors='replace').splitlines()[-lines:])
    except FileNotFoundError:
        return '<kein Log>'


def stop_process(proc: subprocess.Popen, port: int, grace: float) -> bool:
    """CTRL_BREAK an die Prozessgruppe; True = sauber beendet."""
    graceful = False
    if proc.poll() is None:
        try:
            proc.send_signal(signal.CTRL_BREAK_EVENT)
        except (OSError, ValueError) as exc:
            log(f'CTRL_BREAK nicht zustellbar: {exc}')
        try:
            proc.wait(timeout=grace)
            graceful = True
        except subprocess.TimeoutExpired:
            graceful = False
    if proc.poll() is None:
        subprocess.run(['taskkill', '/pid', str(proc.pid), '/t', '/f'],
                       capture_output=True, check=False)
        try:
            proc.wait(timeout=30)
        except subprocess.TimeoutExpired:
            pass
    deadline = time.monotonic() + 30
    while port_open(port) and time.monotonic() < deadline:
        time.sleep(0.5)
    return graceful


def run_start_smoke(exe: Path, timeout: float, grace: float, keep: bool) -> None:
    root = Path(tempfile.mkdtemp(prefix='ares-packaging-smoke-'))
    log(f'Isoliertes Temp-Verzeichnis: {root}')
    proc: subprocess.Popen | None = None
    port = free_port()
    try:
        run_dir = root / 'run'
        run_dir.mkdir()
        exe_copy = run_dir / EXE_NAME
        shutil.copy2(exe, exe_copy)
        if sha256_file(exe_copy) != sha256_file(exe):
            fail('Kopie der Backend-EXE ist nicht byte-identisch.')
        # K-16: die LGPL-Pakete liegen als ersetzbare Dateien im Ordner lgpl neben
        # der EXE (nicht in der EXE) und gehoeren zum Artefakt.
        if not (exe.parent / 'lgpl').is_dir():
            fail(f'Ordner lgpl neben der Backend-EXE fehlt ({exe.parent}).')
        shutil.copytree(exe.parent / 'lgpl', run_dir / 'lgpl')
        db_path = root / 'data' / 'smoke.db'
        env = isolated_env(root, port, db_path)
        assert_not_live(db_path)
        if port_open(port):
            fail(f'Port {port} ist bereits belegt.')

        # Selbsttest ohne Ablageort des Datenbankschluessels: er oeffnet keine DB und
        # legt keine Ablage an (sonst waere der folgende Erststart kein Erststart).
        release_checks.check_self_test_imports(
            exe_copy, {k: v for k, v in env.items() if k not in ('DB_KEY_FILE', 'SECRET_KEY_FILE')}, fail, log)
        if db_key_store_path(root).exists() or secret_key_store_path(root).exists():
            fail('Import-Selbsttest hat eine Schluesselablage angelegt.')
        # N-935-01: Strategie-Selbsttest (eigener Prozess, temporaere DB, kein Server);
        # nur hier wird das TEST-Paket geladen (Kopie im Temp-Root).
        smoke_package = root / 'test-reference-package.json'
        shutil.copy2(SMOKE_TEST_REFERENCE_PACKAGE, smoke_package)
        release_checks.check_self_test_strategy(
            exe_copy, {k: v for k, v in env.items() if k not in ('DB_KEY_FILE', 'SECRET_KEY_FILE')}, smoke_package,
            IC_UNRELEASED_LABEL, OPTIMIZER_FALLBACK_MARKERS, fail, log)
        if db_key_store_path(root).exists() or secret_key_store_path(root).exists() or db_path.exists():
            fail('Strategie-Selbsttest hat die eingestellte Datenbank oder eine Schluesselablage angelegt.')
        run_refused_start_smoke(exe_copy, timeout)
        run_refused_secret_start_smoke(exe_copy, timeout)

        before = snapshot(live_paths())
        # N-935-01: dieser Start bekommt die Testpaket-Angabe auf beiden Wegen, die
        # frueher wirkten -- .env neben der EXE und Variable in Kleinschreibung.
        # Beides muss wirkungslos bleiben (APP_NAME aus der .env darf nicht greifen).
        (run_dir / '.env').write_text(
            f'APP_NAME={ENV_FILE_PROBE_APP_NAME}\ntest_reference_package_file={smoke_package}\n', encoding='utf-8')
        start_env = {**env, 'test_reference_package_file': str(smoke_package), 'SECRET_KEY': SECRET_KEY_DECOY}
        log_file = root / 'backend.log'
        base = f'http://127.0.0.1:{port}'
        log(f'Starte {exe_copy} auf {base} (cwd={run_dir})')
        with log_file.open('wb') as out:
            proc = subprocess.Popen(
                [str(exe_copy)], cwd=str(run_dir), env=start_env,
                stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
                creationflags=subprocess.CREATE_NEW_PROCESS_GROUP,
            )
            try:
                started = time.monotonic()
                ready_payload = None
                last = ''
                while time.monotonic() - started < timeout:
                    if proc.poll() is not None:
                        fail(f'Backend beendete sich vor Readiness (Exit {proc.returncode}).\n'
                             f'--- backend.log ---\n{tail(log_file)}')
                    try:
                        status, _, body = http_get(base + '/health/ready', timeout=3)
                        last = f'HTTP {status}: {body[:300]!r}'
                        if status == 200:
                            ready_payload = json.loads(body)
                            break
                    except (urllib.error.URLError, ConnectionError, socket.timeout, OSError) as exc:
                        last = str(exc)
                    time.sleep(1)
                if ready_payload is None:
                    fail(f'/health/ready nicht innerhalb {timeout:.0f}s bereit (zuletzt: {last}).\n'
                         f'--- backend.log ---\n{tail(log_file)}')
                log(f'OK /health/ready nach {time.monotonic() - started:.1f}s: '
                    f'{json.dumps({k: ready_payload.get(k) for k in ("status", "app", "version", "database")})}')
                if ready_payload.get('app') != EXPECTED_APP:
                    fail(f'/health/ready meldet app={ready_payload.get("app")!r}, erwartet {EXPECTED_APP!r}.')
                if ready_payload.get('database') != 'ok':
                    fail(f'/health/ready meldet database={ready_payload.get("database")!r}.')
                release_checks.check_build_identity(ready_payload, fail, log)

                status, _, body = http_get(base + '/health/live')
                if status != 200:
                    fail(f'/health/live antwortet HTTP {status}.')
                log('OK /health/live')

                # H-224: Startgeheimnis im gepackten Build wirksam (fremde Seite
                # mit Ursprung "null" kennt es nicht; DNS-Rebinding -> fremder Host).
                status, _, body = http_request(base + '/auth/me', headers={LAUNCH_HEADER: 'falsch', 'Origin': 'null'})
                if status != 403 or b'DESKTOP_LAUNCH_TOKEN_REQUIRED' not in body:
                    fail(f'/auth/me ohne Startgeheimnis: HTTP {status} statt 403 DESKTOP_LAUNCH_TOKEN_REQUIRED.')
                status, _, body = http_request(base + '/health/live', headers={'Host': 'attacker.example'})
                if status != 400:
                    fail(f'fremder Host-Kopf: HTTP {status} statt 400.')
                status, _, _ = http_request(base + '/auth/me')
                if status != 401:
                    fail(f'/auth/me mit Startgeheimnis ohne Anmeldung: HTTP {status} statt 401.')
                log('OK Startgeheimnis und Host-Allowlist wirksam')

                status, headers, body = http_get(base + '/reporting')
                ctype = {k.lower(): v for k, v in headers.items()}.get('content-type', '')
                html = body.decode('utf-8', errors='replace')
                if status != 200 or 'text/html' not in ctype:
                    fail(f'Reporting-Mount /reporting antwortet HTTP {status} ({ctype}).\n'
                         f'--- backend.log ---\n{tail(log_file)}')
                asset_refs = re.findall(r'(/reporting/assets/[\w.\-]+\.(?:js|css))', html)
                if not asset_refs:
                    fail('Reporting-index.html referenziert keine /reporting/assets/-Dateien.')
                status, _, asset_body = http_get(base + asset_refs[0])
                if status != 200 or not asset_body:
                    fail(f'Reporting-Asset {asset_refs[0]} antwortet HTTP {status}.')
                status_spa, _, _ = http_get(base + '/reporting/mandates/smoke/report')
                if status_spa != 200:
                    fail(f'Reporting-SPA-Fallback antwortet HTTP {status_spa}.')
                log(f'OK Reporting-Mount: /reporting, {asset_refs[0]} ({len(asset_body)} bytes), SPA-Fallback')
                for probe in (asset_refs[0] + '.map', '/reporting/assets/index.js.map', asset_refs[0] + '.map.'):
                    status_map, _, _ = http_get(base + probe)
                    if status_map != 404:
                        fail(f'Source-Map-Ziel {probe} antwortet HTTP {status_map} statt 404.')
                log('OK Source-Map-Ziele der gepackten App antworten 404')

                rendered = run_pdf_render_smoke(base, after_pdfs=run_strategy_smoke)
                log('OK PDF-Render in der gepackten EXE: ' + '; '.join(rendered)
                    + ' -- Fusszeile aus dem Laenderpaket-Text, Editorial-Fonts eingebettet')
            finally:
                if proc.poll() is None:
                    graceful = stop_process(proc, port, grace)
                else:
                    graceful = False
        if port_open(port):
            fail(f'Port {port} nach dem Beenden weiterhin belegt (verwaister Prozess).')
        if not graceful:
            fail('Backend liess sich nicht sauber per CTRL_BREAK beenden (Zwangsabbruch noetig).\n'
                 f'--- backend.log ---\n{tail(log_file)}')
        log(f'OK CTRL_BREAK beantwortet (Exit {proc.returncode}), Port {port} frei')

        logtext = log_file.read_text(encoding='utf-8', errors='replace')
        if 'Application shutdown complete' not in logtext:
            fail('Lifespan-Shutdown nicht im Backend-Log ("Application shutdown complete" fehlt).\n'
                 f'--- backend.log ---\n{tail(log_file)}')
        if 'Reporting-Dist nicht gefunden' in logtext:
            fail('Backend-Log meldet fehlende Reporting-Dist.')
        assert_no_font_fallback(logtext)
        release_checks.assert_no_degraded_modules(logtext, fail)
        log('OK Lifespan-Shutdown sauber durchlaufen (Application shutdown complete)')

        if not db_path.is_file():
            fail(f'Smoke-DB wurde nicht angelegt: {db_path}')
        expected_views = schema_view_names()
        db_key_raw, db_key = check_db_key_store(root, db_path)
        import sqlcipher3  # EXE-P: die Smoke-DB ist verschluesselt; CI installiert requirements-sqlcipher.txt

        conn = sqlcipher3.connect(f'file:{db_path}?mode=ro', uri=True)
        try:
            conn.execute("PRAGMA key = '" + db_key + "'")
            for pragma in SQLCIPHER_CIPHER_PRAGMAS:
                conn.execute(pragma)
            present = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='view'")}
        finally:
            conn.close()
        missing = [v for v in expected_views if v not in present]
        if missing:
            fail(f'Schema aus dem Paket nicht angewendet -- Views fehlen in der Smoke-DB: {", ".join(missing)}')
        log(f'OK Schemafund: {len(expected_views)}/{len(expected_views)} Schema-Views in frischer DB '
            f'({", ".join(expected_views)})')
        if 'Datenbankschluessel (gepackte EXE): generated' not in logtext:
            fail('Erststart hat keinen Datenbankschluessel erzeugt.\n'
                 f'--- backend.log ---\n{tail(log_file)}')
        log('OK EXE-P SQLCipher-Pflicht: Erststart erzeugt den Datenbankschluessel in einer DPAPI-Ablage '
            '(Benutzer-Scope), Smoke-DB ohne Klartext-Kopf, nur mit Schluessel lesbar')

        if 'Master-KEK: generated' not in logtext:
            fail('Erststart hat keine Master-KEK erzeugt ("Master-KEK: generated" fehlt).\n'
                 f'--- backend.log ---\n{tail(log_file)}')
        store_bytes, kek = check_kek_store(root)
        log_file_2 = root / 'backend-restart.log'
        run_restart_smoke(exe_copy, env, port, log_file_2, timeout, grace)
        if kek_store_path(root).read_bytes() != store_bytes:
            fail('Zweiter Start hat die KEK-Ablage veraendert (darf nie ueberschrieben werden).')
        if db_key_store_path(root).read_bytes() != db_key_raw:
            fail('Zweiter Start hat die Ablage des Datenbankschluessels veraendert.')
        assert_kek_not_logged(kek, [log_file, log_file_2, root / 'logs'])
        assert_kek_not_logged(db_key, [log_file, log_file_2, root / 'logs'])
        check_secret_key_store(root, [logtext, log_file_2.read_text(encoding='utf-8', errors='replace')],
                               [log_file, log_file_2, root / 'logs'])
        log('OK RB-1 Master-KEK: Erststart erzeugt genau eine DPAPI-Ablage (Benutzer-Scope), '
            'zweiter Start laedt sie byte-identisch, kein Klartext in Logs')

        after = snapshot(live_paths())
        if before != after:
            fail(f'Produktive Datenpfade veraendert! vorher={before} nachher={after}')
        log('OK produktive Datenpfade unveraendert')
    finally:
        if proc is not None and proc.poll() is None:
            subprocess.run(['taskkill', '/pid', str(proc.pid), '/t', '/f'], capture_output=True, check=False)
        if keep:
            log(f'Temp-Verzeichnis behalten: {root}')
        else:
            shutil.rmtree(root, ignore_errors=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    parser.add_argument('--exe', type=Path,
                        default=REPO_ROOT / 'ares-desktop' / 'bundle' / 'backend' / EXE_NAME)
    parser.add_argument('--unpacked-dir', type=Path, default=None,
                        help='electron-builder --dir Ausgabe (z.B. ares-desktop/dist/win-unpacked)')
    parser.add_argument('--timeout', type=float, default=180.0, help='Readiness-Timeout in Sekunden')
    parser.add_argument('--grace', type=float, default=30.0, help='Wartezeit nach CTRL_BREAK')
    parser.add_argument('--keep-temp', action='store_true')
    args = parser.parse_args(argv)

    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding='utf-8', errors='replace')
        except (AttributeError, ValueError):
            pass
    if sys.platform != 'win32':
        log('FEHLER: Der Packaging-Smoke ist Windows-only (Release ist Windows-only).')
        return 1
    try:
        exe = args.exe.resolve()
        unpacked = args.unpacked_dir.resolve() if args.unpacked_dir else None
        check_digests(exe, unpacked)
        check_archive(exe)
        run_start_smoke(exe, args.timeout, args.grace, args.keep_temp)
        if unpacked is None:
            fail('--unpacked-dir fehlt: Produkt-Hygiene und Shell-Start (H-180) brauchen die electron-builder-Ausgabe.')
        release_checks.check_product_hygiene(exe, unpacked, fail, log)
        owner_before = owner_listing(owner_paths())
        release_checks.run_shell_smoke(unpacked, isolated_env=isolated_env, free_port=free_port,
                                       http_get=http_get, port_open=port_open, fail=fail, log=log,
                                       timeout=args.timeout, keep=args.keep_temp)
        owner_after = owner_listing(owner_paths())
        if owner_before != owner_after:
            changed = sorted(set(owner_before.items()) ^ set(owner_after.items()))[:20]
            fail(f'Shell-Smoke hat Owner-Ordner veraendert: {changed}')
        log(f'OK N-926-06 Owner-Ordner vor/nach dem Shell-Smoke identisch ({len(owner_after)} Eintraege)')
    except SmokeError as exc:
        log(f'FEHLER: {exc}')
        return 1
    log('PASS: Packaging-Smoke gruen')
    return 0


if __name__ == '__main__':
    sys.exit(main())
