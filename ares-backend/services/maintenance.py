from __future__ import annotations

import hashlib
import json
import logging
import re
import shutil
import tempfile
import zipfile
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import event, text
from sqlalchemy.orm import Session

from config import DEFAULT_SECRET_KEY, settings
from core.logging_setup import resolve_log_file
from database import (
    SQLCIPHER_AVAILABLE,
    ActiveDatabaseNotFileBacked,
    TenantDeploymentError,
    active_sqlite_file,
    assert_single_company_database,
    create_app_engine,
    resolve_db_file,
    sqlite_file_database_url,
)
from services import backup as backup_engine
# K-05: Wiederherstellungsschluessel; reicht auch die Erasure-Wiederanwendung
# durch (eine Importkante statt zwei, Architektur-Ratsche Fan-out).
from services import recovery as recovery_service
from services.recovery import (  # noqa: F401 -- fuer routers.system
    RecoveryError,
    cancel_pending_restore,
    export_recovery_key,
    mark_restore_audited,
    pending_restore_audit,
    recovery_key_status,
    restore_status,
)

logger = logging.getLogger(__name__)


# SEC-001 (Codex-Audit 2026-08-26): dieser Blocklist-Ansatz erfasste
# database_url, tenant_master_kek, alphavantage_api_key,
# market_data_alert_webhook_url und telemetry_dsn NICHT -- ein Canary-Test
# zeigte, dass diese Werte (u.a. eingebettete DB-Credentials) unredigiert im
# Support-Bundle landeten. Ein vollstaendiger Wechsel auf eine positive
# Allowlist + SecretStr-Modellierung + strukturelles URL-Parsing ist ein
# groesseres, separates Vorhaben; dieser Fix schliesst nur die konkret
# nachgewiesenen Luecken und erweitert den generischen Substring-Fallback
# unten um weitere Muster (kek/webhook/dsn/api_key), damit kuenftige,
# aehnlich benannte Settings-Felder standardmaessig mit-redigiert werden.
_SENSITIVE_SETTING_KEYS = {
    'secret_key',
    'db_key',
    'twelvedata_api_key',
    'eodhd_api_key',
    'openfigi_api_key',
    'fred_api_key',
    'six_api_key',
    'alphavantage_api_key',
    'database_url',
    'tenant_master_kek',
    'market_data_alert_webhook_url',
    'telemetry_dsn',
    # Kontrollrunde 2026-09-24: backup_hmac_key (SEC-007, 2026-08-26) ist die
    # HMAC-Signierschluessel, die Backup-Authentizitaet garantiert -- exakt
    # dieselbe Klasse Geheimnis wie secret_key/db_key oben, aber beim
    # Einfuehren nie hier ergaenzt. Landete dadurch im Klartext in JEDEM
    # Support-Bundle (build_redacted_settings_snapshot() wird direkt in
    # system-info.json geschrieben); ein Angreifer mit Zugriff auf ein
    # geteiltes Bundle koennte damit ein manipuliertes Backup so signieren,
    # dass die SEC-007-Authentizitaetspruefung es faelschlich akzeptiert.
    'backup_hmac_key',
}
# 'hmac' ergaenzt: deckt kuenftige *_hmac_*-Settings standardmaessig ab,
# ohne dass jede neue Variante hier einzeln nachgetragen werden muss.
_SENSITIVE_SETTING_SUBSTRINGS = ('password', 'secret', 'api_key', 'kek', 'webhook', 'dsn', 'hmac')
# PRIV-006 (Codex-Audit 2026-08-14): GET /auth/invite/{token} (routers/auth.py)
# traegt das Einladungs-Token als rohen URL-PFAD-Abschnitt (kein Query-Param,
# kein Header). RequestContextMiddleware (core/middleware.py) loggt
# request.url.path auf JEDEM Request unveraendert -- die o.g. Bearer- und
# key=value-Muster greifen hier nicht (kein "Bearer "-Praefix, kein "="/":"),
# also landete das Token bisher unredigiert im App-Log und damit auch im
# Support-Bundle (create_support_bundle() faehrt dieselben Log-Zeilen durch
# redact_log_lines()). Ein Einladungs-Token ist ein einmaliger Auth-Bypass
# (setzt das Initialpasswort) -- ein geleaktes Token in einem geteilten
# Support-Bundle/Log ist ein echter Account-Takeover-Vektor bis es
# verbraucht/abgelaufen ist.
#
# Ein Grep ueber alle routers/*.py (Stand PRIV-006) zeigt /auth/invite/{token}
# als EINZIGE Route, die einen sicherheitsrelevanten Wert direkt als
# Pfadsegment traegt (andere {..}-Pfadparameter sind DB-IDs/Codes, keine
# Secrets: house-matrix/{score}, annual-returns/{year}/{asset_class}, etc.).
# Die Regel unten ist trotzdem pfad-generisch gehalten (matcht das Token
# anhand seines Zeichensatzes, nicht seines konkreten Werts) und deckt damit
# jede zukuenftige Route ab, die ebenfalls ".../invite/<token>" formt (z.B.
# ein kuenftiger Alias-Pfad) -- ohne das gesamte Pfad-Logging-Modell
# umzubauen (aus Scope). Der negative Lookahead auf "accept" schont den
# separaten, tokenlosen POST /auth/invite/accept-Pfad (Token dort im Body,
# nicht im Pfad).
_INVITE_TOKEN_PATH_PATTERN = re.compile(
    r'(?i)(/invite/)(?!accept\b)([A-Za-z0-9\-_.~]+)'
)
_LOG_REDACTION_PATTERNS = (
    (
        re.compile(r'(?i)(authorization\s*:\s*bearer\s+)([A-Za-z0-9\-._~+/=]+)'),
        r'\1***REDACTED***',
    ),
    (
        re.compile(r'(?i)(bearer\s+)([A-Za-z0-9\-._~+/=]+)'),
        r'\1***REDACTED***',
    ),
    (
        re.compile(
            r'(?i)\b(secret_key|db_key|password|passwd|token|access_token|refresh_token|api[_-]?key|twelvedata_api_key|eodhd_api_key|openfigi_api_key|fred_api_key|six_api_key)\b(\s*[=:]\s*)([^,\s]+)'
        ),
        r'\1\2***REDACTED***',
    ),
    (
        _INVITE_TOKEN_PATH_PATTERN,
        r'\1***REDACTED***',
    ),
)


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def ensure_backup_dir() -> Path:
    # AB-2: Single Source of Truth = settings.backup_dir. Manuelle
    # (maintenance) und geplante (backup_scheduler -> services.backup) Pfade
    # nutzen damit dasselbe Verzeichnis, statt db_path.parent/'backups', das
    # sobald db_path ODER backup_dir ueberschrieben wird divergierte.
    backup_dir = Path(settings.backup_dir).expanduser().resolve()
    backup_dir.mkdir(parents=True, exist_ok=True)
    return backup_dir


def ensure_support_bundle_dir() -> Path:
    bundle_dir = resolve_db_file(settings.db_path).parent / 'support-bundles'
    bundle_dir.mkdir(parents=True, exist_ok=True)
    return bundle_dir


def build_redacted_settings_snapshot() -> dict[str, Any]:
    snapshot = settings.model_dump()
    for sensitive_key, value in list(snapshot.items()):
        normalized = str(sensitive_key).strip().lower()
        if normalized in _SENSITIVE_SETTING_KEYS or normalized.endswith('_token'):
            if value:
                snapshot[sensitive_key] = '***REDACTED***'
        elif any(pattern in normalized for pattern in _SENSITIVE_SETTING_SUBSTRINGS):
            if value:
                snapshot[sensitive_key] = '***REDACTED***'
    return snapshot


def redact_log_lines(lines: list[str]) -> list[str]:
    redacted: list[str] = []
    for line in lines:
        clean = line
        for pattern, replacement in _LOG_REDACTION_PATTERNS:
            clean = pattern.sub(replacement, clean)
        redacted.append(clean)
    return redacted


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open('rb') as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def database_paths() -> dict[str, str]:
    # C-T1-02: nur die AKTIVE Datenbank ausweisen (DATABASE_URL vor DB_PATH);
    # bei PostgreSQL gibt es keine Datei -- nie DB_PATH als aktive DB zeigen.
    try:
        db_file = active_sqlite_file()
        backend, file_text, dir_text = 'sqlite', str(db_file), str(db_file.parent)
    except ActiveDatabaseNotFileBacked as exc:
        backend, file_text, dir_text = exc.backend, '', ''
    except RuntimeError:
        # z. B. SQLCipher verlangt, aber nicht installiert: Anzeige statt 500.
        backend, file_text, dir_text = 'nicht-verfuegbar', '', ''
    return {
        'db_backend': backend,
        'db_file': file_text,
        'db_dir': dir_text,
        'backup_dir': str(ensure_backup_dir()),
        'support_bundle_dir': str(ensure_support_bundle_dir()),
        'log_file': str(resolve_log_file()),
    }


def create_backup(snapshot_anchor=None) -> dict[str, Any]:
    """Manuelles Backup. ``snapshot_anchor`` (F4): Anker-Funktion fuer das
    Manifest (services.audit.backup_snapshot_anchor, vom Endpoint uebergeben).

    C-T1-02: Quelle ist die aktive Datenbank; PostgreSQL sperrt typisiert
    (``ActiveDatabaseNotFileBacked``), bevor irgendeine Datei gelesen wird."""
    db_file = active_sqlite_file()
    if not db_file.exists():
        raise FileNotFoundError(f'Datenbankdatei nicht gefunden: {db_file}')

    # AB-2: Delegation an die EINE, atomare, WAL-aware Backup-Engine
    # (services.backup.backup_database). Kein shutil.copy2 + manuelles WAL/SHM
    # mehr — die Online-Backup-API liefert einen konsistenten Snapshot.
    # Verzeichnis + Dateinamensmuster (ares-backup-%Y%m%d-%H%M%S.db) sind damit
    # identisch zum Scheduler-Pfad; das alte T…Z-Muster entfaellt.
    backup_dir = ensure_backup_dir()
    result = backup_engine.backup_database(
        target_dir=backup_dir,
        source_db_path=db_file,
        snapshot_anchor=snapshot_anchor,
    )

    backup_path = result.path
    created_at = result.timestamp.strftime('%Y-%m-%dT%H:%M:%S.%f')[:-3] + 'Z'

    # F4: das Manifest (<backup>.json) schreibt jetzt die Engine fuer JEDES
    # Backup (auch Scheduler), mit Kettenkopf/Bestandssiegel des Snapshots und
    # HMAC-Signatur bei konfiguriertem backup_hmac_key. Felder wie bisher
    # (created_at, db_file, db_sha256, db_size_bytes, db_hmac_signed, sidecars).
    manifest_path = result.manifest_path or (backup_dir / f'{backup_path.name}.json')

    return {
        'status': 'ok',
        'created_at': created_at,
        'backup_file': str(backup_path),
        'manifest_file': str(manifest_path),
        'sha256': result.sha256,
        'size_bytes': result.bytes_written,
    }


def restore_backup(
    backup_path: str | Path,
    *,
    target_db_path: str | Path | None = None,
    verify_hash: bool = True,
    verify_hmac: bool = True,
    db_key: str | None = None,
    hmac_key: str | None = None,
) -> dict[str, Any]:
    """PRIV-005 (Codex-Audit): Wrapper um backup_engine.restore_database, der
    NACH einem erfolgreichen Restore automatisch das Erasure-Ledger
    (services/erasure_restore.py) konsultiert und jede DSG-Art.-32-Loeschung
    erneut anwendet, die im wiederhergestellten Snapshot noch fehlt (weil
    das restaurierte Backup aelter ist als die Loeschung).

    Hintergrund: ein Backup ist ein voller Datei-Snapshot der SQLite-DB;
    ``erased_at``/die redigierten Felder lebten bisher NUR in dieser einen
    Datei. Ein Restore einer Vor-Erasure-Sicherung wuerde die geloeschten
    Personendaten deshalb bisher stillschweigend UND spurlos wiederher-
    stellen (das Restore ueberschreibt exakt die Zeile, die den
    Loeschvermerk trug). Das Ledger liegt bewusst NEBEN der DB-Datei
    (gleiches Verzeichnis, eigener Dateiname) -- ausserhalb dessen, was
    ``_perform_atomic_copy()`` beim Restore ueberschreibt (nur die eine
    Zieldatei selbst) -- und uebersteht den Restore deshalb unveraendert.

    Tier-1-Normalfall (Holger, nie eine Erasure durchgefuehrt): Ledger
    existiert nicht bzw. ist leer -> ``erasure_reapply`` ist ein reines
    No-Op, das Restore-Verhalten ist 1:1 wie vorher.
    """
    # C-T1-02: ohne ausdruecklich uebergebenes Ziel die AKTIVE Datenbank;
    # PostgreSQL sperrt typisiert, bevor das Backup ueberhaupt geoeffnet wird.
    target = resolve_db_file(target_db_path) if target_db_path else active_sqlite_file()
    # Tier-1-Einzelfirmen-Gate: die Sicherung wird VOR dem Ueberschreiben an
    # einer Arbeitskopie geprueft (single_company -> genau eine Firma), damit
    # eine fremde Mehrfirmen-Sicherung die laufende Datenbank nie ersetzt.
    logger.info("Restore | ziel=%s", target)
    # h357a: Pruefsumme und Signatur VOR jeder Leseprobe -- eine manipulierte
    # Sicherung wird als solche abgelehnt, nie zuerst als Datenbank geoeffnet
    # (vorher meldete ein gekipptes Byte im Schemabereich «nicht lesbar»).
    # A1209-07 (TOCTOU): die Sicherung wird genau EINMAL gelesen, in eine
    # private Kopie; Pruefsumme/Signatur, Leseprobe und Wiederherstellung
    # laufen nur noch an dieser Kopie. Ein Tausch der Datei im
    # Sicherungsordner nach der Pruefung wirkt nicht mehr.
    src = Path(backup_path).expanduser().resolve()
    if not src.exists():
        result = backup_engine.restore_database(  # meldet die fehlende Datei typisiert
            backup_path=backup_path, target_db_path=target, verify_hash=verify_hash, verify_hmac=verify_hmac,
            db_key=db_key, **({} if hmac_key is None else {"hmac_key": hmac_key}))
    else:
        backup_engine._refuse_pending_wal(src)  # noqa: SLF001 -- gleiche Reihenfolge wie restore_database
        with tempfile.TemporaryDirectory(prefix="ares-restore-") as tmp:
            staged = Path(tmp) / src.name
            shutil.copyfile(src, staged)
            backup_engine.verify_backup_sidecars(
                staged, verify_hash=verify_hash, verify_hmac=verify_hmac, sidecar_of=src,
                **({} if hmac_key is None else {"hmac_key": hmac_key}))
            _assert_restorable_single_company(staged, db_key=db_key)
            result = backup_engine.restore_database(
                backup_path=staged,
                target_db_path=target,
                verify_hash=verify_hash,
                verify_hmac=verify_hmac,
                db_key=db_key,
                sidecar_of=src,
                **({} if hmac_key is None else {"hmac_key": hmac_key}),
            )
    # Zweite Pruefung am wiederhergestellten Ziel, bevor der Dienst die Datei
    # wieder oeffnet (gleiche Regel wie beim Start).
    _check_single_company_file(Path(target), db_key=db_key)
    erasure_reapply = recovery_service.reapply_erasures_after_restore(target, db_key=db_key)
    if erasure_reapply.get("reapplied"):
        logger.info(
            "PRIV-005: Erasure-Ledger nach Restore erneut angewendet | target=%s clients=%s",
            target, erasure_reapply["reapplied"],
        )

    return {
        'status': 'ok',
        'target_db_path': str(result.target_path),
        'bytes_restored': result.bytes_restored,
        'hash_verified': result.hash_verified,
        'hmac_verified': result.hmac_verified,
        'erasure_reapply': erasure_reapply,
    }


def stage_restore(
    backup_file: str | Path,
    *,
    recovery_document: Any = None,
    passphrase: Any = None,
    requested_by: str | None = None,
    requested_by_name: str | None = None,
    protector=None,
    packaged: bool | None = None,
    explicit: dict | None = None,
    before_marker=None,
) -> dict[str, Any]:
    """K-06: Wiederherstellung im Produkt -- pruefen und fuer den naechsten
    Start vorbereiten. Die laufende Datenbank bleibt unberuehrt.

    Geprueft wird mit ``restore_backup`` (dieselbe Logik wie scripts/
    backup_now.py --restore und der Restore-Drill: SHA-256, Signatur,
    Einzelfirmen-Gate, integrity_check der Kopie, Loeschjournal) -- nur mit
    dem Vorbereitungsordner als Ziel statt der laufenden Datenbank. Danach:
    Manifest, Mandantenschluessel gegen die Master-KEK, neue DPAPI-Ablagen,
    Marke. Eingespielt wird beim Start (``config.apply_pending_restore``).
    Jeder Abbruch ist ein ``RecoveryError`` mit deutscher Meldung; der
    Vorbereitungsordner wird dann entfernt (fail-closed)."""
    if not recovery_service.restore_supported():
        raise RecoveryError("RESTORE_NOT_SUPPORTED", recovery_service.MSG_RESTORE_NOT_SUPPORTED, 409)
    live = active_sqlite_file()
    backup_path = recovery_service.resolve_backup_file(backup_file, backup_dir=ensure_backup_dir(), live_db=live)
    keys = recovery_service.prepare_restore_keys(recovery_document, passphrase, packaged=packaged, explicit=explicit)
    material = keys["material"]
    db_key = material["db_key"] or None
    pending = recovery_service.reset_pending_dir(live)
    try:
        recovery_service.copy_erasure_ledger(live, pending)
        restored = restore_backup(
            backup_path,
            target_db_path=pending / recovery_service.RESTORE_STAGED_DB,
            db_key=db_key,
            hmac_key=material["backup_hmac_key"],
        )
        manifest_file = backup_path.with_name(backup_path.name + '.json')
        if manifest_file.exists():
            manifest = backup_engine.verify_backup_manifest(manifest_file, hmac_key=material["backup_hmac_key"])
            if not manifest["ok"]:
                raise RecoveryError("RESTORE_SIGNATURE_INVALID", recovery_service.MSG_SIGNATURE_INVALID)
        checked = recovery_service.verify_staged_database(pending / recovery_service.RESTORE_STAGED_DB, material)
        marker = recovery_service.finish_staging(
            pending, keys, backup_file=backup_path, requested_by=requested_by,
            requested_by_name=requested_by_name, protector=protector, before_marker=before_marker,
        )
    except BaseException as exc:
        try:
            recovery_service.discard_pending(pending)
        except OSError:
            logger.warning("Vorbereitungsordner der Wiederherstellung liess sich nicht entfernen")
        if isinstance(exc, RecoveryError) or not isinstance(exc, Exception):
            raise
        if isinstance(exc, TenantDeploymentError):
            raise RecoveryError("RESTORE_MULTI_COMPANY", recovery_service.MSG_MULTI_COMPANY, 409) from exc
        # Fehlerklasse ins Log, nie die Meldung (koennte Pfade enthalten) und nie Schluessel.
        logger.warning("Wiederherstellung abgelehnt | grund=%s", type(exc).__name__)
        raise recovery_service.verification_error(exc) from exc
    logger.info("Wiederherstellung vorbereitet | sicherung=%s schluessel_ersetzt=%s",
                backup_path.name, ",".join(marker["keys_replaced"]) or "-")
    return {
        'status': 'staged',
        'restart_required': True,
        'message': recovery_service.MSG_RESTORE_STAGED,
        'backup_file_name': marker['backup_file_name'],
        'backup_sha256': marker['backup_sha256'],
        'staged_at': marker['staged_at'],
        'used_recovery_file': marker['used_recovery_file'],
        'keys_replaced': marker['keys_replaced'],
        'hash_verified': restored['hash_verified'],
        'hmac_verified': restored['hmac_verified'],
        'tenant_keys_checked': checked['tenant_keys_checked'],
        'erasures_reapplied': len(restored['erasure_reapply'].get('reapplied') or []),
    }


def _check_single_company_file(db_file: Path, *, db_key: str | None) -> None:
    """assert_single_company_database gegen eine Datenbankdatei: mehr als eine
    Firma -> TENANT_COUNT_INVALID. Eine Sicherung ohne Firma (oder von vor der
    Mandantenfaehigkeit, ohne Tabelle ``tenants``) ist zulaessig: der Start legt
    dann genau die eine Firma 'main' an und prueft streng (genau eine)."""
    # C-T1-01: explizite URL aus der kanonisch aufgeloesten Datei; eine gesetzte
    # settings.database_url darf die Pruefung nie auf die laufende DB umlenken.
    url = sqlite_file_database_url(db_file)
    logger.info("Tier-1-Einzelfirmen-Pruefung | datei=%s", resolve_db_file(db_file))
    engine = create_app_engine(db_key=db_key, database_url=url)
    # E-2 (H-284): scheitert der Verbindungsaufbau NACH dem Oeffnen der Datei
    # (falscher Schluessel, keine Datenbank), schliesst SQLAlchemy die rohe
    # Verbindung nicht und engine.dispose() kennt sie nicht. Unter Windows blieb
    # die Datei dadurch gesperrt. Jede geoeffnete Verbindung wird deshalb hier
    # vermerkt und am Ende sicher geschlossen.
    opened: list[Any] = []

    @event.listens_for(engine, "connect", insert=True)
    def _remember_raw_connection(dbapi_connection, _record):
        opened.append(dbapi_connection)

    try:
        with Session(bind=engine) as db:
            has_tenants = db.execute(text(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='tenants'"
            )).first() is not None
            if has_tenants:
                assert_single_company_database(db, allow_empty=True)
    finally:
        engine.dispose()
        for raw in opened:
            try:
                raw.close()
            except Exception:  # noqa: BLE001 -- bereits geschlossen
                pass


def _assert_probe_readable(probe: Path, backup_name: str, *, db_key: str | None) -> None:
    """E-2 (H-284): laesst sich die Arbeitskopie mit dem vorhandenen Schluessel
    ueberhaupt lesen? Geprueft ueber eine rohe Verbindung, die in jedem Fall
    geschlossen wird. Nicht lesbar (falscher Schluessel, andere Installation,
    beschaedigt, keine Datenbank) -> ``ValueError`` wie jeder Pruefabbruch, bevor
    die Einzelfirmen-Pruefung die Datei ueber die Engine oeffnet."""
    try:
        # Der Pfad geht ROH hinein: _open_connection maskiert ihn (``#``, ``?``, ``%``,
        # UNC) und prueft, dass SQLite genau diese Datei geoeffnet hat. Hier nicht
        # zusaetzlich maskieren (sonst doppelt).
        conn = backup_engine._open_connection(  # noqa: SLF001 -- ein Schluesselpfad fuer Backup und Restore
            f"file:{probe.as_posix()}?mode=ro", uri=True, db_key=db_key)
        try:
            conn.execute("SELECT count(*) FROM sqlite_master").fetchone()
        finally:
            conn.close()
    except Exception as exc:  # noqa: BLE001 -- sqlite3 und sqlcipher3 haben getrennte Fehlerklassen
        if not _is_database_error(exc):
            raise
        logger.warning("Restore abgelehnt: Sicherung nicht lesbar | datei=%s grund=%s", backup_name,
                       type(exc).__name__)
        # ValueError wie die uebrigen Pruefabbrueche von restore_database.
        raise ValueError(
            f"Sicherung {backup_name} laesst sich mit dem vorhandenen Schluessel nicht lesen "
            "oder ist keine Datenbank; Restore abgelehnt."
        ) from None


def _is_database_error(exc: BaseException) -> bool:
    """DB-API-Fehler von sqlite3 ODER sqlcipher3 (eigene, gleichnamige Klassen)."""
    return any(cls.__name__ == "DatabaseError" for cls in type(exc).__mro__)


def _assert_restorable_single_company(backup_path: Path, *, db_key: str | None) -> None:
    """Prueft die Sicherung an einer temporaeren Kopie (die Sicherung selbst
    bleibt byte-identisch, Hash/HMAC-Sidecars gelten weiter)."""
    import shutil
    import tempfile

    if not backup_path.is_file():
        return  # restore_database meldet die fehlende Datei typisiert
    with tempfile.TemporaryDirectory(prefix="ares-restore-check-") as tmp:
        probe = Path(tmp) / "probe.db"
        shutil.copyfile(backup_path, probe)
        _assert_probe_readable(probe, backup_path.name, db_key=db_key)
        try:
            _check_single_company_file(probe, db_key=db_key)
        except TenantDeploymentError:
            logger.error("Restore abgelehnt (Tier-1-Einzelfirmen-Gate): %s", backup_path.name)
            raise


def list_backups() -> dict[str, Any]:
    # AB-2: Enumeration ueber die Engine (services.backup.list_backups), damit
    # maintenance.list_backups und backup.list_backups ueber dasselbe
    # Verzeichnis exakt dieselbe Menge liefern (u.a. *.partial-Ausschluss).
    backup_dir = ensure_backup_dir()
    backups: list[dict[str, Any]] = []
    for db_file in backup_engine.list_backups(backup_dir):
        manifest_file = backup_dir / f'{db_file.name}.json'
        manifest = None
        if manifest_file.exists():
            try:
                manifest = json.loads(manifest_file.read_text(encoding='utf-8'))
            except json.JSONDecodeError:
                manifest = {'status': 'invalid_manifest'}
        backups.append({
            'backup_file': str(db_file),
            'size_bytes': db_file.stat().st_size,
            'modified_at': datetime.fromtimestamp(db_file.stat().st_mtime, tz=timezone.utc).strftime('%Y-%m-%dT%H:%M:%S.%f')[:-3] + 'Z',
            'manifest_file': str(manifest_file) if manifest_file.exists() else None,
            'manifest': manifest,
        })
    return {
        'status': 'ok',
        'count': len(backups),
        'backups': backups,
    }


def tail_app_log(lines: int | None = None) -> dict[str, Any]:
    requested = lines or settings.recent_log_lines_default
    line_count = min(max(int(requested), 1), settings.recent_log_lines_max)
    log_file = resolve_log_file()
    if not log_file.exists():
        return {
            'status': 'ok',
            'log_file': str(log_file),
            'lines': [],
            'requested_lines': line_count,
        }

    with log_file.open('r', encoding='utf-8', errors='replace') as fh:
        recent = list(deque(fh, maxlen=line_count))

    return {
        'status': 'ok',
        'log_file': str(log_file),
        'requested_lines': line_count,
        'lines': [line.rstrip('\n') for line in recent],
    }


def create_support_bundle() -> dict[str, Any]:
    stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    bundle_dir = ensure_support_bundle_dir()
    bundle_path = bundle_dir / f'ares-support-{stamp}.zip'

    log_payload = tail_app_log(lines=min(settings.recent_log_lines_max, 300))
    backup_payload = list_backups()
    redacted_log_lines = redact_log_lines(list(log_payload.get('lines') or []))
    system_info = {
        'created_at': utc_now_iso(),
        'app_name': settings.app_name,
        'app_version': settings.app_version,
        'app_env': settings.app_env,
        'database': database_paths(),
        'backups': backup_payload,
        'recent_logs': {
            **log_payload,
            'lines': redacted_log_lines,
            'redacted': True,
        },
        'settings': build_redacted_settings_snapshot(),
        'support_bundle_policy': {
            'raw_log_file_included': False,
            'settings_redacted': True,
            'logs_redacted': True,
        },
    }

    with zipfile.ZipFile(bundle_path, 'w', compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr('system-info.json', json.dumps(system_info, ensure_ascii=False, indent=2))
        if redacted_log_lines:
            zf.writestr('logs/recent.log', '\n'.join(redacted_log_lines) + '\n')

        backup_dir = ensure_backup_dir()
        for manifest_path in sorted(backup_dir.glob('ares-backup-*.db.json'), reverse=True)[:10]:
            zf.write(manifest_path, arcname=f'backup-manifests/{manifest_path.name}')

    return {
        'status': 'ok',
        'created_at': system_info['created_at'],
        'bundle_file': str(bundle_path),
        'sha256': _sha256(bundle_path),
        'size_bytes': bundle_path.stat().st_size,
    }


_INTEGRITY_CHECK_MAX_PROBLEMS = 50


def run_integrity_check(db: Session) -> dict[str, Any]:
    # AB-6 (2026-07-23): PRAGMA integrity_check ohne Problem-Cap laeuft auf
    # einer stark korrupten, grossen DB potenziell sehr lange und liefert ein
    # unbeschraenktes Result-Set komplett ins Memory (.fetchall()). Mit N als
    # Argument bricht SQLite nach spaetestens N gefundenen Problemen ab; das
    # Python-seitige Slicing ist ein zusaetzliches Sicherheitsnetz, falls der
    # SQLite-Build das Argument ignoriert.
    quick = db.execute(text('PRAGMA quick_check')).scalar()
    integrity_rows = db.execute(
        text(f'PRAGMA integrity_check({_INTEGRITY_CHECK_MAX_PROBLEMS})')
    ).fetchall()
    integrity = [row[0] for row in integrity_rows][:_INTEGRITY_CHECK_MAX_PROBLEMS]
    return {
        'status': 'ok' if quick == 'ok' and integrity == ['ok'] else 'warning',
        'quick_check': quick,
        'integrity_check': integrity,
        'checked_at': utc_now_iso(),
    }


def run_optimize(db: Session) -> dict[str, Any]:
    db.execute(text('PRAGMA wal_checkpoint(TRUNCATE)'))
    db.execute(text('PRAGMA optimize'))
    db.commit()
    return {
        'status': 'ok',
        'optimized_at': utc_now_iso(),
    }


def _backups_colocated_with_db() -> bool:
    """AB-5 (2026-07-23): Backups im selben Verzeichnis wie die Live-DB
    schuetzen nicht gegen Disk-Verlust/-Korruption (siehe services/backup.py
    Docstring-Warnung). Best-effort-Vergleich, defensiv gegen jeden Pfad-
    Fehler (Compliance-Status darf dadurch nie crashen)."""
    try:
        db_dir = active_sqlite_file().parent.resolve()
        backup_dir = Path(settings.backup_dir).expanduser().resolve()
        return db_dir == backup_dir
    except Exception:
        return False


def _audit_verification_warning(status: dict[str, Any]) -> str | None:
    state = status.get('state')
    if state == 'ok':
        return None
    # N-880-08: Zusammenfassung fuer Rollen ohne Kettenpruefung -- ohne
    # installationsweite Zaehler, als installationsweit gekennzeichnet.
    summary = status.get('scope') == 'installation_summary'
    if state == 'broken':
        if summary:
            return ('Audit-Log-Integrität verletzt (installationsweit; Details beim Plattformbetreiber).')
        return (
            f"Audit-Log-Integrität verletzt ({status.get('finding_count') or 0} Befunde). "
            'Details: GET /admin/system/audit-log/verify.'
        )
    if state in ('pending', 'running'):
        if summary:
            return ('Audit-Kettenprüfung läuft im Hintergrund (installationsweit). '
                    'Integrität bis zum Abschluss nicht bestätigt.')
        done = status.get('checked') or 0
        total = status.get('total_rows') or status.get('target_sequence') or 0
        return (
            f'Audit-Kettenprüfung läuft im Hintergrund ({done} von ca. {total} Einträgen geprüft). '
            'Integrität bis zum Abschluss nicht bestätigt.'
        )
    if state == 'error':
        return 'Audit-Kettenprüfung konnte nicht durchgeführt werden. Integrität nicht bestätigt.'
    return 'Audit-Kettenprüfung ohne Ergebnis. Integrität nicht bestätigt.'


def build_compliance_status(
    audit_verification: dict[str, Any] | None = None,
    *,
    installation_details: bool = True,
) -> dict[str, Any]:
    """``installation_details=False`` (K-30): Sicht eines Firmen-Admins im
    Mehrfirmenbetrieb -- nur der Zustand der Audit-Kette, keine Angaben zum
    Betrieb der Installation."""
    if not installation_details:
        summary_status = audit_verification if audit_verification is not None else {
            'state': 'unknown', 'integrity_confirmed': False,
        }
        summary_warning = _audit_verification_warning({**summary_status, 'scope': 'installation_summary'})
        return {
            'status': 'ok' if not summary_warning else 'warning',
            'controls': {
                'client_scope_enforced': True,
                'audit_chain_verification_state': summary_status.get('state'),
                'audit_chain_integrity_confirmed': bool(summary_status.get('integrity_confirmed')),
                'audit_chain_verification_scope': 'installation_summary',
            },
            'warnings': [summary_warning] if summary_warning else [],
        }
    db_encryption_enabled = bool(settings.db_use_sqlcipher and settings.db_key)
    warnings: list[str] = []
    # F6 (Codex-Entscheid Runde 3): sichtbarer Integritaetsstatus der Audit-
    # Kette. Ein Bruch steht als erste Warnung (die Admin-Uebersicht zeigt
    # die erste Warnung), ausstehende/laufende/gescheiterte Pruefung als
    # Hinweis -- 'ok' gibt es erst nach bestaetigter Kette.
    # Ohne uebergebenen Status (Aufrufer ausserhalb des Endpoints) gilt die
    # Kette als nicht bestaetigt; GET /admin/system/compliance liest ihn aus
    # services.audit.get_audit_verification_status.
    audit_status = audit_verification if audit_verification is not None else {
        'state': 'unknown', 'integrity_confirmed': False,
    }
    audit_warning = _audit_verification_warning(audit_status)
    if audit_warning and audit_status.get('state') == 'broken':
        warnings.append(audit_warning)
    # K-05: ohne exportierten Wiederherstellungsschluessel ist die Sicherung der
    # Desktop-Installation nach Verlust von PC/Windows-Konto nicht oeffenbar.
    # Steht vorn, weil die Admin-Uebersicht die erste Warnung zeigt.
    try:
        recovery_warning = recovery_key_status().get('warning')
    except Exception:  # noqa: BLE001 -- Compliance-Status darf nie crashen
        recovery_warning = recovery_service.WARNING_STATUS_UNREADABLE
    if recovery_warning:
        warnings.append(recovery_warning)
    if settings.secret_key == DEFAULT_SECRET_KEY:
        warnings.append('secret_key ist noch auf dem Defaultwert und muss ausserhalb von Development/Test ersetzt werden.')
    if not db_encryption_enabled:
        warnings.append('DB-Verschlüsselung ist aktuell nicht aktiviert. Für reale Kundendaten sollte SQLCipher mit DB_KEY aktiviert werden.')
    if not settings.login_rate_limit_enabled:
        warnings.append('Login-Rate-Limit ist deaktiviert.')
    backups_colocated = _backups_colocated_with_db()
    if backups_colocated:
        warnings.append('Backups liegen im selben Verzeichnis wie die Live-Datenbank. Bei Datenverlust des Datenträgers (Disk-Ausfall, Ordner-Löschung) sind DB und Backup gleichzeitig betroffen — separates Verzeichnis/Medium empfohlen.')
    if audit_warning and audit_status.get('state') != 'broken':
        warnings.append(audit_warning)
    return {
        'status': 'ok' if not warnings else 'warning',
        'environment': settings.app_env,
        'controls': {
            'client_scope_enforced': True,
            'login_rate_limit_enabled': settings.login_rate_limit_enabled,
            'db_encryption_enabled': db_encryption_enabled,
            'sqlcipher_available': SQLCIPHER_AVAILABLE,
            'default_secret_key_in_use': settings.secret_key == DEFAULT_SECRET_KEY,
            'support_bundle_raw_logs_included': False,
            'support_bundle_redacts_settings': True,
            'support_bundle_redacts_logs': True,
            'browser_token_fallback_storage': 'sessionStorage',
            'electron_token_storage': 'process_memory',
            'backups_colocated_with_db': backups_colocated,
            'audit_chain_verification_state': audit_status.get('state'),
            'audit_chain_integrity_confirmed': bool(audit_status.get('integrity_confirmed')),
            # N-880-08: Geltungsbereich (Kette ist installationsweit).
            'audit_chain_verification_scope': audit_status.get('scope') or 'installation',
        },
        'warnings': warnings,
    }
