import logging
from pathlib import Path
from datetime import datetime, timezone
from typing import Optional
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import or_
from sqlalchemy.orm import Session

from config import settings
from database import ActiveDatabaseNotFileBacked, SessionLocal, get_db
from models.review import AuditLog
from models.snapshots import AssetClassAnnualReturn, AssetClassPriceHistory
from models.users import User
from core.customer_terms import (
    annual_backfill_note,
    annual_year_end_unproven_notice,
    trading_calendar_maintenance_notice,
)
from services.market_data.sub_asset_backfill import (
    KNOWN_RETURN_CURRENCIES,
    MANUAL_SOURCE_PREFIX,
    RETURN_BASIS_VALUES,
    calendar_maintenance_status,
    calendar_today,
    is_completed_year,
    normalize_basis,
    normalize_currency,
    series_label,
    year_end_unproven,
)
from schemas.review import (
    AuditAnchorExport,
    AuditAnchorVerification,
    AuditAnchorVerifyRequest,
    AuditChainVerification,
    AuditChainVerificationStatusOut,
    AuditLogEntry,
    AuditLogPage,
)
from services.audit import (
    AuditAnchorError,
    AuditAnchorNotVerified,
    audit_log_integrity_report,
    backup_snapshot_anchor,
    STATUS_READ_MARKER,
    export_audit_anchor,
    format_anchor_text,
    get_audit_verification_status,
    log as audit_log,
    log_anchor_verification,
    run_startup_audit_chain_check as _run_startup_audit_chain_check,
    verify_audit_anchor,
)
from services.auth import (
    is_installation_operator,
    require_admin,
    require_admin_or_platform_scope_for_global_reference_data,
    require_advisor,
    operator_bypass,
    require_audit_chain_verifier,
    require_installation_operator,
    require_super_admin,
    _effective_strict_tenant_isolation,
    get_mandate_for_user_or_404,
)
# Bugfix 2026-08-07 (CEO/CFO/CIO-Audit): Quell-IP fuer Admin-Aktionen im Audit-Log.
from routers.auth import _extract_client_ip, _guard_check, _require_current_password
from services.foundation_example import FoundationExampleOutdated, upsert_foundation_example_case
from services.foundation_purge import purge_demo_client_data, purge_foundation_example_data
from services.maintenance import (
    RecoveryError,
    build_compliance_status,
    cancel_pending_restore,
    create_backup,
    create_support_bundle,
    database_paths,
    export_recovery_key,
    list_backups,
    mark_restore_audited,
    pending_restore_audit,
    recovery_key_status,
    redact_log_lines,
    restore_status,
    run_integrity_check,
    run_optimize,
    stage_restore,
    tail_app_log,
)
from services.shadow_comparison import (
    ShadowComparisonMissing,
    ShadowComparisonNotFound,
    aggregate_shadow_comparisons,
    build_shadow_comparison_payload,
)

router = APIRouter(prefix="/admin/system", tags=["System"])
AUDIT_LOG_VALID_ACTIONS = frozenset(
    {
        'CREATE', 'UPDATE', 'DELETE', 'LOGIN', 'EXPORT', 'PASSWORD_RESET',
        'OPTIMIZER_MODE_CHANGE',
        # Sprint U-102 (2026-06-05): zusaetzliche Admin-Aktionen die im
        # Audit-Log geschrieben werden — muessen filtrierbar sein.
        'BACKFILL',
        'BACKUP',
        'SUPPORT_BUNDLE',
        'MARKET_DATA_REFRESH',
        'MARKET_DATA_PURGE',
        'DB_OPTIMIZE',
        'FOUNDATION_EXAMPLE',
        'FOUNDATION_PURGE',
        # K-06: Wiederherstellung (vorbereitet/verworfen/eingespielt).
        'REPLACE',
    }
)
OPTIMIZER_MODE_VALUES = frozenset({'house_matrix', 'shadow_stochastic', 'stochastic'})


def installation_functions_scope() -> str:
    """K-30: wem gehoeren die Funktionen der ganzen Installation? ``operator``
    im Mehrfirmenbetrieb (nur Plattformbetreiber), sonst ``admin`` (der
    Firmen-Admin betreibt die Einzelfirmen-/Desktop-Installation). Fuer GET /
    -- die Oberflaeche blendet danach aus; gesperrt wird immer hier am Server
    (``require_installation_operator``)."""
    return 'operator' if _effective_strict_tenant_isolation(settings) else 'admin'


@router.get('/paths')
def get_paths(current_user: User = Depends(require_installation_operator)):
    return database_paths()


@router.get('/backups')
def get_backups(current_user: User = Depends(require_installation_operator)):
    return list_backups()


@router.get('/logs/recent')
def get_recent_logs(
    lines: int = Query(default=120, ge=1, le=500),
    current_user: User = Depends(require_installation_operator),
):
    # K-30: die Logdatei gehoert der ganzen Installation (ein Prozess, eine
    # Datei fuer alle Firmen) -- im Mehrfirmenbetrieb nur der Plattformbetreiber
    # (require_installation_operator). Zusaetzlich bleiben die Zeilen redigiert
    # wie im Support-Bundle (Kontrollrunde 2026-09-24: Bearer-Token/API-Key/
    # Passwort-Muster + PRIV-006 Invite-Token-Pfad).
    payload = tail_app_log(lines=lines)
    payload['lines'] = redact_log_lines(list(payload.get('lines') or []))
    return payload


@router.get('/audit-log', response_model=AuditLogPage)
def get_audit_log(
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0, le=100_000),
    action: Optional[str] = None,
    q: Optional[str] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    query = db.query(AuditLog)

    # E1 (2026-06-14): Mandanten-Trennung — super_admin (Operator) sieht das ganze
    # Audit-Log; ein Firmen-Admin NUR Eintraege zu EIGENEN Clients/Mandaten plus
    # eigene Aktionen, PLUS (Roadmap #21, 2026-08-08) alle Eintraege mit
    # tenant_id == eigener Tenant -- schliesst die Luecke, dass Aktionen ANDERER
    # Admins der eigenen Firma auf tenant-weiten, nicht client-/mandats-
    # gebundenen Tabellen (house_matrix, optimizer_policies, tax_parameter_sets,
    # ...) bisher unsichtbar waren (nur user_id==self traf dort je zu). Fremde
    # System-/Operator-Aktionen ohne jeden dieser Bezuege bleiben unsichtbar.
    _user_tid = getattr(current_user, "tenant_id", None)
    if getattr(current_user, "role", None) != "super_admin" and _user_tid and str(_user_tid).strip():
        from services.auth import get_accessible_client_ids, get_accessible_mandate_ids
        cids = list(get_accessible_client_ids(db, current_user))
        mids = list(get_accessible_mandate_ids(db, current_user))
        conds = [AuditLog.user_id == current_user.id, AuditLog.tenant_id == _user_tid]
        if cids:
            conds.append(AuditLog.client_id.in_(cids))
        if mids:
            conds.append(AuditLog.mandate_id.in_(mids))
        query = query.filter(or_(*conds))
    elif getattr(current_user, "role", None) != "super_admin" and _effective_strict_tenant_isolation(settings):
        # H-224 (Sicherheits-Vollaudit): Firmen-Admin OHNE Firma im
        # Mehrfirmenbetrieb sah das ganze Audit-Log -- jetzt nur eigene Aktionen.
        query = query.filter(AuditLog.user_id == current_user.id)

    normalized_action = str(action or '').strip().upper()
    if normalized_action in AUDIT_LOG_VALID_ACTIONS:
        query = query.filter(AuditLog.action == normalized_action)

    query_text = str(q or '').strip()
    if query_text:
        # LIKE-Wildcards (% und _) im User-Input escapen, damit eine Suche nach '%'
        # nicht alle Datensaetze matched, sondern nur Eintraege mit literalem %.
        escaped = query_text.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_')
        pattern = f"%{escaped}%"
        query = query.filter(
            or_(
                AuditLog.user_name.ilike(pattern, escape='\\'),
                AuditLog.table_name.ilike(pattern, escape='\\'),
            )
        )

    total = query.count()
    entries = (
        query
        .order_by(AuditLog.created_at.desc())
        .offset(offset)
        .limit(limit)
        .all()
    )

    return AuditLogPage(
        total=total,
        limit=limit,
        offset=offset,
        entries=entries,
    )


@router.get('/audit-log/verify', response_model=AuditChainVerification)
def verify_audit_log_chain(
    db: Session = Depends(get_db),
    current_user: User = Depends(require_audit_chain_verifier),
):
    """H-865-2 (Pruefrunde #865): Kettenpruefung des Audit-Logs zur Laufzeit.

    verify_audit_chain() wurde bisher nur in Tests aufgerufen. Der Bericht
    umfasst die Sequenz-Kette (Brueche, Luecken inkl. abgeschnittenem Ende,
    Duplikate, Hash-Abweichungen) und die Pruefung pro Zeile fuer Altzeilen
    ohne sequence. Er enthaelt nur Zaehler, Sequenznummern und Zeilen-IDs,
    keine Inhalte. Nur lesend; die Kette ist global (alle Tenants), daher
    require_audit_chain_verifier (siehe services/auth.py).

    N-869-4: unter PostgreSQL steht audit_log unter strikter RLS -- ohne
    Bypass saehe super_admin (kein Tenant-Kontext) 0 Zeilen, ein Tenant-
    Admin nur seine eigenen (Scheinluecken). Die Pruefung laeuft deshalb im
    expliziten Operator-Bypass; zugelassen sind nur die Rollen aus
    require_audit_chain_verifier, und der Bericht enthaelt keine Inhalte.
    """
    with operator_bypass(db):
        return audit_log_integrity_report(db)


def run_startup_audit_chain_check() -> dict | None:
    """H-865-2/N-869-4: Startpruefung (main.lifespan) im Operator-Bypass,
    damit sie unter PostgreSQL-RLS alle Zeilen sieht. Blockiert den Start
    nie (siehe services/audit.py::run_startup_audit_chain_check). F6: ueber
    settings.audit_startup_check_max_rows wird das Siegel trotzdem gebildet
    und die Vollpruefung laeuft chunked im Hintergrund (ebenfalls im
    Operator-Bypass)."""
    # K-06: ein beim Start eingespielter Restore wird zuerst protokolliert,
    # damit die Kettenpruefung den Eintrag schon mitprueft.
    record_applied_restore()
    return _run_startup_audit_chain_check(read_scope=operator_bypass)


@router.get('/audit-log/verification-status', response_model=AuditChainVerificationStatusOut)
def get_audit_log_verification_status(
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_audit_chain_verifier),
):
    """F6 (Codex-Entscheid Runde 3): sichtbarer Integritaetsstatus der Audit-
    Kette (pending/running/ok/broken/error, Fortschritt, letzter erfolgreich
    gepruefter Kopf). integrity_confirmed nur bei 'ok'. Keine Inhalte. Die
    Admin-Uebersicht zeigt den Status zusaetzlich als Compliance-Warnung
    (GET /admin/system/compliance). N-880-08: jede Abfrage wird auditiert
    (CREATE/VERIFICATION_STATUS_READ, Wert = Zustand)."""
    status = get_audit_verification_status(db)
    with operator_bypass(db):
        audit_log(
            db,
            user_id=current_user.id,
            user_name=getattr(current_user, "full_name", None) or getattr(current_user, "email", "admin"),
            table_name="audit_chain_verification_status",
            record_id="singleton",
            action="CREATE",
            field_name=STATUS_READ_MARKER,
            new_value=str(status["state"]),
            ip_address=_extract_client_ip(request),
        )
        db.commit()
    return status


@router.post('/audit-log/anchor/export', response_model=AuditAnchorExport)
def export_audit_log_anchor(
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_audit_chain_verifier),
):
    """F4 (Codex-Entscheid Runde 3): Anker exportieren -- Kettenkopf und
    Bestandssiegel als kurze Quittung ohne Kundendaten, zum Ausdrucken bzw.
    Ablegen in einer getrennten append-only/WORM- oder Treuhand-Ablage.

    Fail-closed: nur nach erfolgreicher Vollpruefung (409 sonst). Signiert
    mit backup_hmac_key, falls konfiguriert. Der Export wird auditiert
    (EXPORT auf audit_anchor). Operator-Bypass wie GET /audit-log/verify:
    die Kette ist global (alle Tenants)."""
    with operator_bypass(db):
        try:
            anchor = export_audit_anchor(db, key=settings.backup_hmac_key)
        except AuditAnchorNotVerified as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from None
        except AuditAnchorError as exc:
            raise HTTPException(status_code=409, detail=f"Audit-Anker nicht bildbar: {exc}") from None
        audit_log(
            db,
            user_id=current_user.id,
            user_name=getattr(current_user, "full_name", None) or getattr(current_user, "email", "admin"),
            table_name="audit_anchor",
            record_id=str(anchor["fingerprint"]),
            action="EXPORT",
            new_value=str(anchor["chain_sequence"]),
            ip_address=_extract_client_ip(request),
        )
        db.commit()
    return {"anchor": anchor, "text": format_anchor_text(anchor)}


@router.post('/audit-log/anchor/verify', response_model=AuditAnchorVerification)
def verify_audit_log_anchor(
    payload: AuditAnchorVerifyRequest,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_audit_chain_verifier),
):
    """F4: Anker verifizieren -- enthaelt die heutige Kette den Anker-Stand
    unveraendert (Kette 1..N, Kopf, Bestandssiegel)? Antwort ohne Inhalte.
    Ein unlesbarer Anker ergibt 422. N-880-08: das Ergebnis wird auditiert
    (CREATE/ANCHOR_VERIFY mit ok, Fingerabdruck, Sequenzen, Gruenden)."""
    with operator_bypass(db):
        try:
            result = verify_audit_anchor(
                db, payload.anchor_text, key=settings.backup_hmac_key,
                allow_unsigned=payload.allow_unsigned,
            )
        except AuditAnchorError as exc:
            raise HTTPException(status_code=422, detail=f"Audit-Anker nicht lesbar: {exc}") from None
        log_anchor_verification(
            db, result, user_id=current_user.id,
            user_name=getattr(current_user, "full_name", None) or getattr(current_user, "email", "admin"),
            ip_address=_extract_client_ip(request),
        )
        db.commit()
    return result


@router.get('/db/integrity')
def database_integrity(
    db: Session = Depends(get_db),
    current_user: User = Depends(require_installation_operator),
):
    _require_local_sqlite(db, "Die Integritätsprüfung")
    return run_integrity_check(db)


def _require_local_sqlite(db: Session, what: str) -> None:
    """H-222 (PostgreSQL-Knopf-Sweep): Integritaetspruefung und VACUUM/ANALYZE
    dieser Seite sind SQLite-Werkzeuge (PRAGMA) -- auf PostgreSQL brachen sie mit
    500 ab. Wie das Datei-Backup (C-T1-02) dort typisiert 409: Wartung und
    Pruefung der PostgreSQL-Datenbank liegen beim Betreiber."""
    dialect = db.get_bind().dialect.name
    if dialect != "sqlite":
        # Codex H-287 (#1074): die technische Diagnose (Dialekt, SQLite-Werkzeug) steht
        # im Server-Protokoll, die Antwort an die Oberflaeche nennt nur Folge und Zustaendigkeit.
        logger.info("DB-Wartung abgelehnt: SQLite-Werkzeug (PRAGMA/VACUUM/ANALYZE) auf Dialekt %s | aktion=%s",
                    dialect, what)
        raise HTTPException(
            status_code=409,
            detail=(f"{what} steht nur bei lokal geführter Datenbank zur Verfügung. Diese Installation "
                    "nutzt eine zentrale Datenbank; Prüfung und Wartung übernimmt der Betrieb der Datenbank."),
        )


@router.post('/recommendation-runs/cleanup')
def cleanup_recommendation_runs_endpoint(
    request: Request,
    body: dict | None = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    """Sprint U-104 (2026-06-05): RecommendationRuns aelter als
    retention_days (default 90) loeschen. Berater-Trigger, kein Cron
    (Anlagephilosophie ADR-003).

    Body (alles optional):
      - retention_days: int (default 90, min 30)
      - dry_run: bool (default False)
    """
    from services.recommendation_run_cleanup import cleanup_recommendation_runs

    payload = body or {}
    retention_days = payload.get("retention_days")
    dry_run = bool(payload.get("dry_run", False))
    try:
        result = cleanup_recommendation_runs(
            db,
            retention_days=int(retention_days) if retention_days is not None else None,
            dry_run=dry_run,
            # 2026-07-24 (Security-Audit): current_user durchreichen, sonst
            # loescht/zaehlt cleanup_recommendation_runs quer durch ALLE
            # Tenants -- ein tenant-gebundener Admin (nicht super_admin)
            # koennte fremder Tenants RecommendationRun-Historie physisch
            # unwiderruflich loeschen.
            current_user=current_user,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    audit_log(
        db,
        user_id=current_user.id,
        user_name=getattr(current_user, "full_name", None) or getattr(current_user, "email", "admin"),
        table_name="recommendation_runs",
        record_id=f"cleanup-cutoff-{result.cutoff_iso}",
        action="DELETE",
        field_name="bulk_cleanup",
        new_value=(
            f"dry_run={dry_run} "
            f"days={result.retention_days} "
            f"runs={result.deleted_runs} "
            f"positions={result.deleted_positions}"
        ),
        ip_address=_extract_client_ip(request),
    )
    db.commit()
    return result.to_dict()


@router.post('/db/backup')
def backup_database(
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_installation_operator),
):
    # F4: Manifest mit Kettenkopf + Bestandssiegel des Snapshots.
    try:
        result = create_backup(snapshot_anchor=backup_snapshot_anchor)
    except ActiveDatabaseNotFileBacked as exc:
        # C-T1-02: PostgreSQL nie still ueber eine lokale SQLite-Datei sichern.
        raise HTTPException(status_code=409, detail=str(exc)) from None
    # N-880-05: im Audit nur der Dateiname, kein absoluter Pfad/Benutzerprofil.
    backup_ref = result.get("backup_file") or result.get("backup_path") or result.get("filename")
    audit_log(
        db,
        user_id=current_user.id,
        user_name=getattr(current_user, "full_name", None) or getattr(current_user, "email", "admin"),
        table_name="system_backups",
        record_id=Path(str(backup_ref)).name if backup_ref else "backup",
        action="BACKUP",
        new_value=str(result.get("size_bytes") or result.get("bytes") or ""),
        ip_address=_extract_client_ip(request),
    )
    db.commit()
    return result


class RecoveryKeyExportRequest(BaseModel):
    """K-05: Passphrase der Wiederherstellungsdatei und frische Wiederanmeldung."""

    passphrase: str = Field(max_length=1024)
    current_password: str = Field(max_length=1024)


def _recovery_http_error(exc: RecoveryError) -> HTTPException:
    return HTTPException(status_code=exc.http_status, detail={"code": exc.code, "message": exc.message})


@router.get('/recovery-key/status')
def get_recovery_key_status(current_user: User = Depends(require_installation_operator)):
    """K-05: Exportstand des Wiederherstellungsschluessels (ohne Schluesselmaterial)."""
    return recovery_key_status()


@router.post('/recovery-key/export')
def export_recovery_key_endpoint(
    body: RecoveryKeyExportRequest,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_installation_operator),
):
    """K-05: Wiederherstellungsdatei (Datenbankschluessel + Master-KEK, mit der
    Passphrase verschluesselt) fuer den Download. Nur Desktop-Installation, nur
    Admin, nur mit aktuellem Passwort; der Export wird protokolliert -- ohne
    Passphrase und ohne Schluesselmaterial."""
    guard_key = "recovery-key:" + str(current_user.id)
    _guard_check(guard_key)
    _require_current_password(body.current_password, current_user, guard_key)
    try:
        result = export_recovery_key(body.passphrase)
    except RecoveryError as exc:
        raise _recovery_http_error(exc) from None
    audit_log(
        db,
        user_id=current_user.id,
        user_name=getattr(current_user, "full_name", None) or getattr(current_user, "email", "admin"),
        table_name="recovery_key",
        record_id=str(result["filename"]),
        action="EXPORT",
        field_name="recovery_key_export",
        new_value="contents=" + ",".join(result["contents"]) + " sha256=" + str(result["sha256"])[:16],
        ip_address=_extract_client_ip(request),
    )
    db.commit()
    return result


class RestoreRequest(BaseModel):
    """K-06: Sicherung (Pfad oder Dateiname im Sicherungsordner), optional die
    Wiederherstellungsdatei (Inhalt) mit Passphrase, und frische Wiederanmeldung."""

    backup_file: str = Field(max_length=2048)
    recovery_file: Optional[str] = Field(default=None, max_length=65536)
    passphrase: Optional[str] = Field(default=None, max_length=1024)
    current_password: str = Field(max_length=1024)


def _restore_audit(db: Session, request: Request | None, user_id, user_name, *, field: str, record: str,
                   value: str) -> None:
    audit_log(
        db,
        user_id=user_id,
        user_name=user_name,
        table_name="system_restore",
        record_id=record,
        action="REPLACE",
        field_name=field,
        new_value=value,
        ip_address=_extract_client_ip(request) if request is not None else None,
    )
    db.commit()


@router.get('/db/restore/status')
def get_restore_status(current_user: User = Depends(require_installation_operator)):
    """K-06: vorbereitete und zuletzt eingespielte Wiederherstellung."""
    return restore_status()


@router.post('/db/restore')
def restore_database_endpoint(
    body: RestoreRequest,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_installation_operator),
):
    """K-06: Sicherung pruefen und fuer den naechsten Start vorbereiten (die
    laufende Datenbank bleibt unveraendert; eingespielt wird beim Start, mit
    Sicherheitskopie). Nur Admin, nur mit aktuellem Passwort, protokolliert."""
    guard_key = "recovery-key:" + str(current_user.id)
    _guard_check(guard_key)
    _require_current_password(body.current_password, current_user, guard_key)
    user_name = getattr(current_user, "full_name", None) or getattr(current_user, "email", "admin")

    def _audit_before_marker(marker: dict) -> None:
        # Codex H-287: das Protokoll ist der letzte Schreibzugriff auf die
        # laufende Datenbank -- VOR der Marke. Ab der Marke schreibt nichts mehr
        # (database._restore_write_fence); scheitert das Protokoll, wird nicht
        # vorbereitet.
        _restore_audit(
            db, request, current_user.id, user_name, field="restore_staged",
            record=str(marker["backup_file_name"]),
            value="sha256=" + str(marker["backup_sha256"])[:16]
            + " recovery_file=" + ("ja" if marker["used_recovery_file"] else "nein")
            + " keys_replaced=" + (",".join(marker["keys_replaced"]) or "-"),
        )

    try:
        return stage_restore(
            body.backup_file,
            recovery_document=body.recovery_file,
            passphrase=body.passphrase,
            requested_by=str(current_user.id),
            requested_by_name=str(user_name),
            before_marker=_audit_before_marker,
        )
    except RecoveryError as exc:
        raise _recovery_http_error(exc) from None
    except ActiveDatabaseNotFileBacked as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None


@router.post('/db/restore/cancel')
def cancel_restore_endpoint(
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_installation_operator),
):
    """K-06: eine vorbereitete, noch nicht eingespielte Wiederherstellung verwerfen."""
    cancelled = cancel_pending_restore()
    if cancelled:
        _restore_audit(
            db, request, current_user.id,
            getattr(current_user, "full_name", None) or getattr(current_user, "email", "admin"),
            field="restore_cancelled", record="restore-pending", value="verworfen",
        )
    return {"status": "ok", "cancelled": bool(cancelled)}


def record_applied_restore() -> None:
    """K-06: nach einem beim Start eingespielten (oder abgelehnten) Restore den
    Vorgang in der jetzt aktiven Datenbank protokollieren -- genau einmal. Laeuft
    in ``run_startup_audit_chain_check`` (main.lifespan, nach init_db); ein
    Fehler blockiert den Start nie und wird beim naechsten Start nachgeholt."""
    try:
        last = pending_restore_audit()
        if not last:
            return
        with SessionLocal() as db:
            with operator_bypass(db):
                _restore_audit(
                    db, None, None, "System (Wiederherstellung)", field="restore_applied",
                    record=str(last.get("backup_file_name") or "unbekannt"),
                    value="status=" + str(last.get("status")) + " reason=" + str(last.get("reason") or "-")
                    + " requested_by=" + str(last.get("requested_by") or "-")
                    + " sha256=" + str(last.get("backup_sha256") or "")[:16]
                    + " safety_copy=" + str(last.get("safety_copy") or "-"),
                )
        mark_restore_audited()
    except Exception:  # noqa: BLE001 -- Protokoll wird nachgeholt, Start laeuft weiter
        logger.exception("Wiederherstellung konnte nicht im Audit-Log vermerkt werden")


@router.post('/support-bundle')
def create_support_bundle_endpoint(
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_installation_operator),
):
    result = create_support_bundle()
    audit_log(
        db,
        user_id=current_user.id,
        user_name=getattr(current_user, "full_name", None) or getattr(current_user, "email", "admin"),
        table_name="support_bundles",
        record_id=str(result.get("bundle_path") or result.get("filename") or "support_bundle"),
        action="SUPPORT_BUNDLE",
        new_value=str(result.get("size_bytes") or result.get("bytes") or ""),
        ip_address=_extract_client_ip(request),
    )
    db.commit()
    return result


@router.get('/compliance')
def get_compliance_status(
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    # F6: Status der Audit-Kettenpruefung aus derselben Request-Session
    # (system_only-Tabelle, keine Inhalte).
    try:
        audit_status = get_audit_verification_status(db)
    except Exception:  # noqa: BLE001 -- Compliance-Status darf nie crashen
        audit_status = {'state': 'unknown', 'integrity_confirmed': False}
    # N-880-08 / K-30: Kette und Betriebskontrollen sind installationsweit. Ein
    # Firmen-Admin im Mehrfirmenbetrieb sieht nur den Zustand der Audit-Kette
    # (als installationsweit gekennzeichnet) -- keine Zaehler und keine Angaben
    # zum Betrieb der Installation (Umgebung, Schluessel, Verschluesselung,
    # Sicherungsort).
    if is_installation_operator(current_user):
        return build_compliance_status(audit_verification={**audit_status, 'scope': 'installation'})
    return build_compliance_status(
        audit_verification={
            'state': audit_status.get('state'),
            'integrity_confirmed': bool(audit_status.get('integrity_confirmed')),
            'scope': 'installation_summary',
        },
        installation_details=False,
    )


@router.get('/optimizer-mode')
def get_optimizer_mode(current_user: User = Depends(require_admin)):
    return {
        'optimizer_mode': settings.optimizer_mode,
        'allowed_values': sorted(OPTIMIZER_MODE_VALUES),
    }


@router.put('/optimizer-mode')
def set_optimizer_mode(
    body: dict,
    request: Request,
    db: Session = Depends(get_db),
    # Kontrollrunde 2026-09-24: optimizer_mode ist ein PROZESSWEITER Schalter
    # (settings.optimizer_mode), nicht tenant-gebunden -- ein firmengebundener
    # 'admin' konnte damit das aktive Optimierungsmodell fuer ALLE Tenants
    # aendern. Gleicher Gate wie bereits fuer globale FX-Referenzdaten
    # (AUTH-TEN-06): Tier-1 unveraendert, in Multi-Tenant-Installationen
    # (strict_tenant_isolation) braucht es super_admin/portfolio_management.
    current_user: User = Depends(require_admin_or_platform_scope_for_global_reference_data),
):
    requested = str(body.get('optimizer_mode') or '').strip().lower()
    if requested not in OPTIMIZER_MODE_VALUES:
        raise HTTPException(
            status_code=422,
            detail=f"optimizer_mode muss einer von {', '.join(sorted(OPTIMIZER_MODE_VALUES))} sein.",
        )
    if settings.app_env == "production" and requested != "stochastic":
        raise HTTPException(
            status_code=409,
            detail=(
                "In Produktion ist stochastic das verbindliche aktive Modell; "
                "House Matrix bleibt ausschliesslich ein kontrollierter "
                "technischer Ergebnis-Fallback."
            ),
        )
    old_value = str(settings.optimizer_mode or '').strip().lower()
    changed = requested != old_value
    if changed:
        settings.optimizer_mode = requested
        audit_log(
            db,
            user_id=current_user.id,
            user_name=getattr(current_user, "full_name", None) or getattr(current_user, "email", "admin"),
            table_name="system_settings",
            record_id="optimizer_mode",
            action="OPTIMIZER_MODE_CHANGE",
            field_name="optimizer_mode",
            old_value=old_value,
            new_value=requested,
            ip_address=_extract_client_ip(request),
        )
        db.commit()
    return {
        'optimizer_mode': settings.optimizer_mode,
        'old_value': old_value,
        'new_value': requested,
        'changed': changed,
    }


@router.get('/shadow-comparison/{mandate_id}')
def get_shadow_comparison(
    mandate_id: str,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    # SECURITY (Mandanten-Trennung): Ownership-/Tenant-Guard — sonst liest ein
    # tenant-gebundener Admin (Firma A) Shadow-Daten eines fremden Mandats (Firma B).
    # 404 bei fremdem/nicht vorhandenem Mandat.
    get_mandate_for_user_or_404(mandate_id, db, current_user)
    try:
        return build_shadow_comparison_payload(db, mandate_id)
    except ShadowComparisonNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ShadowComparisonMissing as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.get('/shadow-comparison-aggregate')
def get_shadow_comparison_aggregate(
    db: Session = Depends(get_db),
    current_user: User = Depends(require_super_admin),
):
    """Stage 8 Foundation: aggregierter Shadow-Vergleich über alle Mandate.

    Quelle für die Owner-Verifikation und das Compliance-Template
    (docs/compliance/shadow-vergleich-template.md). Liefert
    GREEN/YELLOW/RED-Counts, repräsentative Beispiele und das
    Methodology-§4-Gesamt-Verdikt fuer den Default-Wechsel.
    """
    _ = current_user
    return aggregate_shadow_comparisons(db)


_VALID_ASSET_CLASSES = {'Aktien', 'Obligationen', 'Immobilien', 'Liquiditaet', 'Alternative'}


@router.get('/annual-returns')
def get_annual_returns(
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    # H-292 BT-10: nur Top-Level-Zeilen (sub_asset_class IS NULL). Vorher
    # landeten Sub-Asset-Zeilen unter demselben Schluessel (asset_class) und
    # verdeckten je nach Reihenfolge die Top-Level-Zeile in der Admin-Maske,
    # die nur die fuenf Anlageklassen pflegt.
    rows = (
        db.query(AssetClassAnnualReturn)
        .filter(AssetClassAnnualReturn.sub_asset_class.is_(None))
        .order_by(AssetClassAnnualReturn.year, AssetClassAnnualReturn.asset_class)
        .all()
    )
    result: dict = {}
    for row in rows:
        result.setdefault(str(row.year), {})[row.asset_class] = {
            'return_bps': row.return_bps,
            'source': row.source or '',
            # H-292 BT-12: Waehrung und Renditebasis (TR/PR/TR_EST/MODEL_ACCRUAL, NULL = unbekannt).
            'return_currency': row.return_currency,
            'return_basis': row.return_basis,
            # H-341 P2-D: Kalendernachweis der Zeile (D1-12); automatisch
            # abgerufene Zeilen ohne Nachweis sperren den Backtest, bis sie mit
            # «überschreiben» neu geladen sind.
            'trading_venue': row.trading_venue,
            'calendar_version': row.calendar_version,
            'year_end_unproven': year_end_unproven(row.source, row.calendar_version),
        }
    return result


logger = logging.getLogger(__name__)

_MARKET_DATA_CONFIG_UNAVAILABLE_DETAIL = (
    "Marktdaten-Backfill derzeit nicht möglich: die Marktdaten-Provider-"
    "Konfiguration ist nicht erfüllbar (Administrator kontaktieren; Details im Server-Log)."
)


def _market_data_config_http_error(exc: Exception, *, endpoint: str, db: Session) -> HTTPException:
    """Provider-Konfigurationsfehler (fail-closed Factory) -> 503.

    Der Originaltext (Providernamen, Entry-Point-Details) bleibt im Log und
    geht nicht an den Client.
    """
    db.rollback()
    logger.error("Marktdaten-Provider-Konfiguration nicht erfuellbar | endpoint=%s error=%s", endpoint, exc)
    return HTTPException(status_code=503, detail=_MARKET_DATA_CONFIG_UNAVAILABLE_DETAIL)


@router.post('/annual-returns/backfill')
def backfill_annual_returns_endpoint(
    request: Request,
    from_year: int | None = None,
    to_year: int | None = None,
    overwrite: bool = True,
    db: Session = Depends(get_db),
    # Kontrollrunde 2026-09-24: AssetClassAnnualReturn hat kein tenant_id --
    # globale Referenzdaten, die jede Tenant's CMA/Optimizer/Backtest
    # speisen. Gleicher Gate wie bereits fuer globale FX-Referenzdaten
    # (AUTH-TEN-06).
    current_user: User = Depends(require_admin_or_platform_scope_for_global_reference_data),
):
    """Sprint U-P11a (2026-05-22): Annual-Returns automatisch aus
    Marktdaten-Aggregator (yfinance + stooq) befüllen.

    Defaults:
        from_year = aktuelles Jahr - 20
        to_year   = aktuelles Jahr - 1
    Body-Params (Query):
        overwrite: True (default) - bestehende Rows überschreiben.
                   False = vorhandene Rows beibehalten, nur Lücken füllen.

    Audit-Log-Eintrag wird geschrieben (Action=BACKFILL).
    """
    from services.market_data.factory import ProviderConfigurationError, build_default_aggregator
    from services.market_data.sub_asset_backfill import backfill_all_annual_returns

    current_year = datetime.utcnow().year
    fy = from_year if from_year is not None else current_year - 20
    ty = to_year if to_year is not None else current_year - 1
    try:
        aggregator = build_default_aggregator()
        # H-345 N1: derselbe Lauf fuellt die Sub-Anlageklassen.
        result = backfill_all_annual_returns(
            db, aggregator,
            from_year=int(fy), to_year=int(ty),
            overwrite=bool(overwrite),
        )
    except ProviderConfigurationError as exc:
        raise _market_data_config_http_error(exc, endpoint="annual-returns/backfill", db=db) from None
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    summary = result["summary"]
    retired = result["legacy_rows_retired"]
    summary["note"] = annual_backfill_note(
        summary["sub_asset_rows_written"], summary["sub_asset_error_count"],
        [(r["year"], series_label(r["series"])) for r in retired])
    # N-865-2 (Pruefrunde #865): BACKFILL ueberschreibt globale Referenz-
    # daten, die in CMA/Optimizer/Backtest jedes Tenants einfliessen. Das
    # hand-gerollte AuditLog(...) liess sequence/previous_hash/integrity_hash
    # und tenant_id leer -- der Eintrag stand ausserhalb der Hash-Kette, eine
    # Manipulation waere nicht nachweisbar gewesen. Jetzt ueber log() wie
    # jede andere Admin-Aktion (siehe tests/test_audit_log_single_writer.py).
    audit_log(
        db,
        user_id=current_user.id,
        user_name=getattr(current_user, "full_name", None) or getattr(current_user, "email", "admin"),
        table_name="asset_class_annual_returns",
        record_id=f"{fy}-{ty}",
        action="BACKFILL",
        new_value=(f"rows_written={summary['rows_written']} errors={summary['error_count']} "
                   f"sub_asset_rows_written={summary['sub_asset_rows_written']} "
                   f"legacy_rows_retired={len(retired)}"),
        ip_address=_extract_client_ip(request),
        tenant_id=getattr(current_user, "tenant_id", None),
    )
    db.commit()
    return result


@router.put('/annual-returns/{year}/{asset_class}')
def upsert_annual_return(
    year: int,
    asset_class: str,
    body: dict,
    request: Request,
    db: Session = Depends(get_db),
    # Kontrollrunde 2026-09-24: siehe backfill_annual_returns_endpoint oben --
    # gleiche globale, nicht-tenant-gebundene Referenzdaten-Tabelle.
    current_user: User = Depends(require_admin_or_platform_scope_for_global_reference_data),
):
    if asset_class not in _VALID_ASSET_CLASSES:
        raise HTTPException(status_code=400, detail=f"Ungültige Anlageklasse: {asset_class}")
    # H-292 BT-13: Jahresrenditen nur fuer abgeschlossene Kalenderjahre.
    if not is_completed_year(year):
        raise HTTPException(
            status_code=422,
            detail=f"Jahr {year} ist nicht abgeschlossen; Jahresrenditen nur für volle Kalenderjahre.",
        )
    if 'return_bps' not in body:
        raise HTTPException(status_code=400, detail="return_bps erforderlich")
    raw_bps = body['return_bps']
    # K-48 (H-282): 12.5 wurde still zu 12 (int()). Nur ganze BPS annehmen.
    if isinstance(raw_bps, bool) or not isinstance(raw_bps, (int, float)) or float(raw_bps) != int(raw_bps):
        raise HTTPException(status_code=422, detail="return_bps muss eine ganze Zahl in BPS sein (100 BPS = 1 %).")
    return_bps = int(raw_bps)
    # 2026-07-25 (Generalaudit): kein Plausibilitaets-Range-Check -- ein
    # Tippfehler (zusaetzliche/fehlende Null) konnte einen absurden Wert
    # (z.B. -500'000 bps = -5000%) unbemerkt persistieren. Dieser Wert
    # fliesst in JEDE Kundenempfehlung fuer diese Asset-Class/Jahr ein
    # (systemweiter Blast-Radius, analog SCHEMA-03 Vola>=0). Bounds grosszuegig
    # gewaehlt (-100% bis +1000%), um legitime Extremjahre nicht zu blockieren.
    if not (-10_000 <= return_bps <= 100_000):
        raise HTTPException(
            status_code=422,
            detail="return_bps ausserhalb plausibler Bandbreite (-10000 bis 100000 bps, "
                   "entspricht -100% bis +1000%).",
        )
    # H-328 P2-4 (Pruefer A1177): die Quelle einer Admin-Eingabe ist fest
    # ``manual:<Konto>``; eine frei gewaehlte Angabe (z. B. «backfill:GLD»)
    # koennte sonst Systemabruf und Positivliste der Gesamtrendite vortaeuschen.
    source = f"{MANUAL_SOURCE_PREFIX}{current_user.id}"
    # H-292 BT-12: Waehrung und Renditebasis gehoeren zum Wert. Optional
    # (bestehende Maske sendet sie nicht); fehlen sie, bleibt die Zeile
    # unbelegt (NULL) und Verbraucher behandeln sie fail-closed -- nie
    # still als CHF bzw. Gesamtrendite.
    raw_currency = body.get('return_currency')
    return_currency = normalize_currency(raw_currency)
    if raw_currency not in (None, '') and return_currency is None:
        raise HTTPException(
            status_code=422,
            detail="return_currency muss eine bekannte Währung sein (ISO 4217: "
                   + ", ".join(sorted(KNOWN_RETURN_CURRENCIES)) + ").",
        )
    raw_basis = body.get('return_basis')
    return_basis = normalize_basis(raw_basis)
    if raw_basis not in (None, '') and return_basis is None:
        raise HTTPException(
            status_code=422,
            detail=f"return_basis muss einer der Werte {sorted(RETURN_BASIS_VALUES)} sein.",
        )
    now = datetime.utcnow().isoformat()
    # H-292 BT-10: Admin-PUT pflegt nur die Top-Level-Zeile; Sub-Asset-Zeilen
    # derselben Klasse bleiben unberuehrt.
    existing = (
        db.query(AssetClassAnnualReturn)
        .filter(
            AssetClassAnnualReturn.year == year,
            AssetClassAnnualReturn.asset_class == asset_class,
            AssetClassAnnualReturn.sub_asset_class.is_(None),
        )
        .first()
    )
    if (
        existing is not None
        and existing.return_bps == return_bps
        and return_currency is None
        and return_basis is None
    ):
        # H-292 BT-12: Die Admin-Maske speichert jede ausgefuellte Zelle neu.
        # Ein unveraenderter Wert ohne Provenienzangabe ist kein neuer Wert:
        # Quelle, Waehrung und Renditebasis bleiben erhalten (kein stilles
        # Ueberschreiben, kein Audit-Eintrag ohne Aenderung).
        return {'year': year, 'asset_class': asset_class, 'return_bps': return_bps,
                'return_currency': existing.return_currency,
                'return_basis': existing.return_basis, 'unchanged': True}
    # H-306 (Hinweis Darstellung): Waehrung und Renditebasis bestimmen, wie der
    # Backtest die Reihe ausweist; ihre Aenderung gehoert in den Audit-Trail.
    old_provenance = (
        {"return_currency": existing.return_currency, "return_basis": existing.return_basis}
        if existing is not None else {"return_currency": None, "return_basis": None}
    )
    if existing:
        old_bps = existing.return_bps
        existing.return_bps = return_bps
        existing.source = source
        existing.return_currency = return_currency
        existing.return_basis = return_basis
        existing.updated_at = now
        action = "UPDATE"
        old_value = str(old_bps)
    else:
        db.add(AssetClassAnnualReturn(
            id=str(uuid4()), year=year, asset_class=asset_class,
            return_bps=return_bps, source=source, created_at=now, updated_at=now,
            return_currency=return_currency, return_basis=return_basis,
        ))
        action = "CREATE"
        old_value = None
    # Sprint U-102 (2026-06-05): direkter CMA-Write muss auditiert sein.
    audit_log(
        db,
        user_id=current_user.id,
        user_name=getattr(current_user, "full_name", None) or getattr(current_user, "email", "admin"),
        table_name="asset_class_annual_returns",
        record_id=f"{year}-{asset_class}",
        action=action,
        field_name="return_bps",
        old_value=old_value,
        new_value=str(return_bps),
        ip_address=_extract_client_ip(request),
    )
    for field, new_field_value in (("return_currency", return_currency), ("return_basis", return_basis)):
        if old_provenance[field] == new_field_value:
            continue
        audit_log(
            db,
            user_id=current_user.id,
            user_name=getattr(current_user, "full_name", None) or getattr(current_user, "email", "admin"),
            table_name="asset_class_annual_returns",
            record_id=f"{year}-{asset_class}",
            action=action,
            field_name=field,
            old_value=old_provenance[field],
            new_value=new_field_value,
            ip_address=_extract_client_ip(request),
        )
    db.commit()
    return {'year': year, 'asset_class': asset_class, 'return_bps': return_bps,
            'return_currency': return_currency, 'return_basis': return_basis}


@router.get('/asset-class-prices/status')
def get_asset_class_prices_status(
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin),
):
    """Sprint U-P19: Abdeckung der täglichen EOD-Serie je Asset-Klasse
    (erste/letzte Bar + Punktzahl) — Datenquelle für resolution=daily."""
    from sqlalchemy import func
    rows = (
        db.query(
            AssetClassPriceHistory.asset_class,
            func.min(AssetClassPriceHistory.price_date),
            func.max(AssetClassPriceHistory.price_date),
            func.count(AssetClassPriceHistory.id),
        )
        .group_by(AssetClassPriceHistory.asset_class)
        .all()
    )
    coverage = {
        ac: {"first": first, "last": last, "points": int(cnt)}
        for ac, first, last, cnt in rows
    }
    complete = all(ac in coverage and coverage[ac]["points"] > 0 for ac in _VALID_ASSET_CLASSES)
    # H-328 P0-1a: Herkunft je Segment (Quelle, Anbieter, Basis, Bereinigungs-
    # stand); NULL = Altbestand ohne Herkunft («Basis unbekannt», neu laden).
    segments = (
        db.query(
            AssetClassPriceHistory.asset_class, AssetClassPriceHistory.source,
            AssetClassPriceHistory.provider, AssetClassPriceHistory.symbol,
            AssetClassPriceHistory.return_basis, AssetClassPriceHistory.adjustment_as_of,
            func.min(AssetClassPriceHistory.price_date), func.max(AssetClassPriceHistory.price_date),
            func.count(AssetClassPriceHistory.id),
        )
        .group_by(AssetClassPriceHistory.asset_class, AssetClassPriceHistory.source,
                  AssetClassPriceHistory.provider, AssetClassPriceHistory.symbol,
                  AssetClassPriceHistory.return_basis, AssetClassPriceHistory.adjustment_as_of)
        .order_by(AssetClassPriceHistory.asset_class, AssetClassPriceHistory.source,
                  func.min(AssetClassPriceHistory.price_date))
        .all()
    )
    provenance = [
        {"asset_class": ac, "source": src, "provider": prov, "symbol": sym, "return_basis": basis,
         "adjustment_as_of": epoch, "first": first, "last": last, "points": int(cnt),
         "provenance_recorded": prov is not None and basis is not None}
        for ac, src, prov, sym, basis, epoch, first, last, cnt in segments
    ]
    # H-328 Runbook (Pruefer A1177): Reihen mit Renditebasis «unbekannt»
    # (Altbestand ohne Herkunft) rechnen weder Backtest noch Benchmark -- die
    # Administration sieht sie hier namentlich (Tageskurse je Segment,
    # Jahresrenditen je Klasse) und laedt sie mit «überschreiben» neu.
    unknown_daily = [
        {"asset_class": p["asset_class"], "source": p["source"], "first": p["first"], "last": p["last"],
         "points": p["points"]}
        for p in provenance if not p["provenance_recorded"]
    ]
    unknown_annual = [
        {"asset_class": ac, "sub_asset_class": sub, "first_year": int(lo), "last_year": int(hi), "rows": int(cnt)}
        for ac, sub, lo, hi, cnt in (
            db.query(AssetClassAnnualReturn.asset_class, AssetClassAnnualReturn.sub_asset_class,
                     func.min(AssetClassAnnualReturn.year), func.max(AssetClassAnnualReturn.year),
                     func.count(AssetClassAnnualReturn.id))
            .filter(AssetClassAnnualReturn.return_basis.is_(None))
            .group_by(AssetClassAnnualReturn.asset_class, AssetClassAnnualReturn.sub_asset_class)
            .order_by(AssetClassAnnualReturn.asset_class, AssetClassAnnualReturn.sub_asset_class)
            .all()
        )
    ]
    parts = [f"Tageskurse {u['asset_class']} ({u['source']}, {u['first']} bis {u['last']})" for u in unknown_daily]
    parts += [f"Jahresrenditen {u['sub_asset_class'] or u['asset_class']} ({u['first_year']}–{u['last_year']})"
              for u in unknown_annual]
    notice = (
        "Renditebasis «unbekannt» (Altbestand ohne Herkunft): " + "; ".join(parts) + ". Backtest und "
        "Benchmark rechnen mit diesen Reihen nicht. Jahresrenditen und Tageskurse mit «überschreiben» neu "
        "laden (Runbook docs/deploy/runbook-h328-renditereihen-neu-laden.md)."
    ) if parts else None
    # H-334 P2-4 / H-359: Pflegestand des Handelskalenders (Hinweis ab 1.10.).
    # A1208-04 (b): Kalendertag Europe/Zurich, dieselbe Uhr wie der Vorbehalt.
    calendar = calendar_maintenance_status(calendar_today())
    # H-341 P2-D: automatisch abgerufene Jahresrenditen ohne Kalendernachweis
    # (vor D1-12) benennen -- sie sperren den Backtest bis zum Neuladen.
    unproven = sorted(
        (str(r.sub_asset_class or r.asset_class), int(r.year))
        for r in db.query(AssetClassAnnualReturn).filter(
            AssetClassAnnualReturn.source.like('backfill:%'),
            AssetClassAnnualReturn.calendar_version.is_(None),
        )
        if year_end_unproven(r.source, r.calendar_version)
    )
    calendar["annual_year_end_unproven"] = [{"series": k, "year": y} for k, y in unproven]
    # H-345 N7: je Hinweis die eigene Ueberschrift (die App zeigt den Text
    # unveraendert), Reihen mit Kundenbezeichnung.
    maintenance = trading_calendar_maintenance_notice(calendar)
    legacy = annual_year_end_unproven_notice([(y, series_label(k)) for k, y in unproven])
    calendar["notice"] = " ".join(filter(None, (
        maintenance and f"Handelskalender: {maintenance}",
        legacy and f"Marktdaten: {legacy}",
    ))) or None
    return {"coverage": coverage, "complete": complete, "segments": provenance,
            "unknown_basis": {"daily": unknown_daily, "annual": unknown_annual}, "unknown_basis_notice": notice,
            "trading_calendar": calendar}


@router.post('/asset-class-prices/backfill')
def backfill_asset_class_prices_endpoint(
    request: Request,
    from_year: int | None = None,
    to_year: int | None = None,
    overwrite: bool = True,
    db: Session = Depends(get_db),
    # Kontrollrunde 2026-09-24: AssetClassPriceHistory hat ebenfalls kein
    # tenant_id -- gleicher Gate wie annual-returns/backfill oben.
    current_user: User = Depends(require_admin_or_platform_scope_for_global_reference_data),
):
    """Sprint U-P19: Tägliche EOD-Serie je Asset-Klasse aus dem Marktdaten-
    Aggregator (yfinance + stooq) befüllen — Foundation für den Daily-Backtest.

    Defaults:
        from_year = aktuelles Jahr - 20
        to_year   = aktuelles Jahr
    overwrite: True (default) bestehende Rows überschreiben, False = nur Lücken.

    Audit-Log-Eintrag (Action=BACKFILL).
    """
    from services.market_data.asset_class_price_backfill import backfill_asset_class_prices, import_snb_reference_fx
    from services.market_data.factory import ProviderConfigurationError, build_default_aggregator

    current_year = datetime.utcnow().year
    fy = from_year if from_year is not None else current_year - 20
    ty = to_year if to_year is not None else current_year
    try:
        aggregator = build_default_aggregator()
        result = backfill_asset_class_prices(
            db, aggregator,
            from_year=int(fy), to_year=int(ty),
            overwrite=bool(overwrite),
        )
    except ProviderConfigurationError as exc:
        raise _market_data_config_http_error(exc, endpoint="asset-class-prices/backfill", db=db) from None
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    # H-317b: amtliche SNB-Monatsendkurse (eingebettet, kein Netz) fuer die
    # Stress-Szenarien vor Beginn der Tagesreihe; eigene Quelle, eigener Zaehler.
    result = {**result, "reference_fx": import_snb_reference_fx(db)}
    # N-865-2 (Pruefrunde #865): BACKFILL ueberschreibt globale Referenz-
    # daten, die in CMA/Optimizer/Backtest jedes Tenants einfliessen. Das
    # hand-gerollte AuditLog(...) liess sequence/previous_hash/integrity_hash
    # und tenant_id leer -- der Eintrag stand ausserhalb der Hash-Kette, eine
    # Manipulation waere nicht nachweisbar gewesen. Jetzt ueber log() wie
    # jede andere Admin-Aktion (siehe tests/test_audit_log_single_writer.py).
    audit_log(
        db,
        user_id=current_user.id,
        user_name=getattr(current_user, "full_name", None) or getattr(current_user, "email", "admin"),
        table_name="asset_class_price_history",
        record_id=f"{fy}-{ty}",
        action="BACKFILL",
        new_value=(
            f"rows_written={result['summary']['rows_written']} errors={result['summary']['error_count']} "
            f"reference_fx_rows_written={result['reference_fx']['rows_written']}"
        ),
        ip_address=_extract_client_ip(request),
        tenant_id=getattr(current_user, "tenant_id", None),
    )
    db.commit()
    return result


_REFRESH_FAILED_DETAIL = "Aktualisierung fehlgeschlagen (Details im Server-Log)."


@router.post('/market-data/refresh-now')
def refresh_market_data_now(
    request: Request,
    db: Session = Depends(get_db),
    # Kontrollrunde 2026-09-24: run_daily_market_data_refresh() schreibt in
    # dieselben globalen, nicht-tenant-gebundenen Tabellen wie der bereits
    # gehaertete /fx-rates/refresh-now-Endpunkt (AUTH-TEN-06) -- diese
    # breitere Variante (voller Marktdaten-Refresh statt nur FX) hatte den
    # Gate bisher nicht mitbekommen.
    current_user: User = Depends(require_admin_or_platform_scope_for_global_reference_data),
):
    """U-31: manueller Recovery-Trigger fuer den taeglichen Marktdaten-Refresh."""
    try:
        from services.market_data_daily_refresh import run_daily_market_data_refresh
        result = run_daily_market_data_refresh(db)
    except Exception:  # noqa: BLE001
        db.rollback()
        # Interne Fehlertexte (Provider, Pfade, SQL) nur ins Log, nicht an den Client.
        logger.exception("Manueller Marktdaten-Refresh fehlgeschlagen")
        raise HTTPException(status_code=500, detail=_REFRESH_FAILED_DETAIL) from None
    # Sprint U-102 (2026-06-05): manueller Refresh muss auditiert sein.
    audit_log(
        db,
        user_id=current_user.id,
        user_name=getattr(current_user, "full_name", None) or getattr(current_user, "email", "admin"),
        table_name="market_data_runs",
        record_id=str(result.get("run_id") or result.get("started_at") or "refresh"),
        action="MARKET_DATA_REFRESH",
        new_value=str(result.get("status") or "ok"),
        ip_address=_extract_client_ip(request),
    )
    db.commit()
    return result


@router.post('/fx-rates/refresh-now')
def refresh_fx_rates_now(
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_admin_or_platform_scope_for_global_reference_data),
):
    """Sprint U-99 (2026-06-05): FX-only Recovery-Trigger.

    Aktualisiert ausschliesslich asset_class_fx_history (kein Product-
    oder Asset-Class-Proxy-Sweep). Sinnvoll wenn Berater Wochenend-Pflege
    der Reference-Data macht ohne den vollen Marktdaten-Refresh
    anzustossen.

    AUTH-TEN-06 (Codex-Audit 2026-08-25): Endpoint pflegt globale
    FX-Referenzdaten (kein tenant_id auf FXRate/AssetClassFxHistory) --
    firmengebundener 'admin' durfte sie in JEDER Installation aendern.
    Tier-1 (Default) bleibt exakt unveraendert (admin/super_admin wie
    zuvor); in einer echten Multi-Tenant-Installation
    (strict_tenant_isolation) ist admin jetzt ausgeschlossen --
    super_admin/portfolio_management (Platform-/IC-Rolle) noetig.
    """
    try:
        from services.fx_rate_daily_refresh import run_daily_fx_refresh
        result = run_daily_fx_refresh(db)
    except Exception:  # noqa: BLE001
        db.rollback()
        logger.exception("Manueller FX-Refresh fehlgeschlagen")
        raise HTTPException(status_code=500, detail=_REFRESH_FAILED_DETAIL) from None
    audit_log(
        db,
        user_id=current_user.id,
        user_name=getattr(current_user, "full_name", None) or getattr(current_user, "email", "admin"),
        table_name="asset_class_fx_history",
        record_id=str(result.get("started_at") or "fx_refresh"),
        action="MARKET_DATA_REFRESH",
        field_name="fx_only_refresh",
        new_value=f"fx_added={result.get('fx_added', 0)} status={result.get('status', 'ok')}",
        ip_address=_extract_client_ip(request),
    )
    db.commit()
    return result


@router.get('/market-data/provider-health')
def get_provider_health_registry(
    limit: int = Query(default=100, ge=1, le=500),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_installation_operator),
):
    _ = current_user
    from services.market_data.provider_health_registry import list_provider_health
    return {
        "items": list_provider_health(db, limit=limit),
        "limit": limit,
        "generated_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
    }


@router.post('/market-data/provider-health/reset')
def reset_provider_health_registry(
    request: Request,
    body: dict | None = None,
    db: Session = Depends(get_db),
    # Kontrollrunde 2026-09-24: der Provider-Health-Zustand ist global
    # (nicht tenant-gebunden) und steuert Primary/Fallback-Umschaltung fuer
    # ALLE Tenants -- gleicher Gate wie die uebrigen globalen Referenzdaten-
    # Ops-Endpoints in dieser Datei.
    current_user: User = Depends(require_admin_or_platform_scope_for_global_reference_data),
):
    from services.market_data.provider_health_registry import reset_provider_health

    provider_name = str((body or {}).get("provider_name") or "").strip() or None
    deleted = reset_provider_health(db, provider_name=provider_name)
    audit_log(
        db,
        user_id=current_user.id,
        user_name=getattr(current_user, "full_name", None) or getattr(current_user, "email", "admin"),
        table_name="provider_health_events",
        record_id=provider_name or "all",
        action="DELETE",
        field_name="provider_health_events",
        old_value=f"deleted={deleted}",
        new_value="reset",
        ip_address=_extract_client_ip(request),
    )
    db.commit()
    return {"deleted": deleted, "provider_name": provider_name, "status": "reset"}


@router.get('/market-data/purge-history')
def get_market_data_purge_history(
    limit: int = Query(default=20, ge=1, le=200),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_installation_operator),
):
    _ = current_user
    from services.market_data.cache_purge import list_purge_history

    return {
        "items": list_purge_history(db, limit=limit),
        "limit": limit,
        "generated_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
    }


@router.post('/market-data/purge-now')
def purge_market_data_cache_now(
    request: Request,
    db: Session = Depends(get_db),
    # H-180 (ROL-02): der Marktdaten-Cache ist global (alle Mandanten). Wie die
    # uebrigen Marktdaten-Ops-Trigger nur Admin (Tier 1) bzw. Plattform-Rolle;
    # vorher durfte jede Beraterin den globalen Cache leeren.
    current_user: User = Depends(require_admin_or_platform_scope_for_global_reference_data),
):
    """Manual recovery trigger for the health-aware market-data cache purge."""
    from services.market_data.cache_purge import run_daily_cache_purge

    result = run_daily_cache_purge(db)
    # Sprint U-102 (2026-06-05): Cache-Purge ist destruktiv, muss auditiert sein.
    audit_log(
        db,
        user_id=current_user.id,
        user_name=getattr(current_user, "full_name", None) or getattr(current_user, "email", "advisor"),
        table_name="market_data_cache",
        record_id=str(result.get("run_id") or result.get("started_at") or "purge"),
        action="MARKET_DATA_PURGE",
        new_value=str(result.get("rows_deleted") or result.get("status") or "ok"),
        ip_address=_extract_client_ip(request),
    )
    db.commit()
    return result


@router.post('/db/optimize')
def optimize_database(
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_installation_operator),
):
    _require_local_sqlite(db, "Die Datenbank-Optimierung")
    result = run_optimize(db)
    # Sprint U-102 (2026-06-05): VACUUM/ANALYZE wird auditiert (Compliance-Spur).
    audit_log(
        db,
        user_id=current_user.id,
        user_name=getattr(current_user, "full_name", None) or getattr(current_user, "email", "admin"),
        table_name="system_db",
        record_id="optimize",
        action="DB_OPTIMIZE",
        new_value=str(result.get("status") or "ok"),
        ip_address=_extract_client_ip(request),
    )
    db.commit()
    return result


@router.post('/foundation-example')
def create_foundation_example(
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_installation_operator),
):
    # FINMA-Hygiene (2026-06-15): Demo-/Foundation-Beispieldaten dürfen NIEMALS in einer
    # Produktionsumgebung erzeugt werden — sonst landen synthetische Datensätze zwischen
    # echten Kundendaten. In Produktion hart sperren. KN-B / E2E2-10: auch in der
    # gepackten Produktivinstallation (Desktop-EXE), nicht nur bei app_env=production.
    if not settings.foundation_example_available:
        raise HTTPException(
            status_code=403,
            detail="Der Demo-Systemfall ist in der Produktivinstallation gesperrt "
                   "(keine synthetischen Datensätze zwischen echten Kundendaten).",
        )
    try:
        payload = upsert_foundation_example_case(db, current_user)
    except FoundationExampleOutdated as exc:
        # K-26: bearbeiteter Demo-Systemfall -> Konflikt mit Handlungsanweisung, kein 500.
        db.rollback()
        raise HTTPException(
            status_code=409,
            detail=(
                "Der vorhandene Demo-Systemfall wurde bearbeitet und passt nicht mehr zu seiner "
                f"gespeicherten Strategie: {exc} Bitte die Strategie im Demo-Mandat neu berechnen "
                "oder den Demo-Systemfall löschen und neu laden."
            ),
        ) from exc
    # Sprint U-102 (2026-06-05): Foundation-Example erzeugt DB-Daten, muss auditiert sein.
    audit_log(
        db,
        user_id=current_user.id,
        user_name=getattr(current_user, "full_name", None) or getattr(current_user, "email", "admin"),
        table_name="foundation_example",
        record_id=str(payload.get("mandate_id") or payload.get("client_id") or "foundation_example"),
        action="FOUNDATION_EXAMPLE",
        new_value=str(payload.get("status") or "created"),
        ip_address=_extract_client_ip(request),
    )
    db.commit()
    return payload


@router.post('/foundation-example/purge')
def purge_foundation_example(
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_installation_operator),
):
    result = purge_foundation_example_data(db)
    audit_log(
        db,
        user_id=current_user.id,
        user_name=getattr(current_user, "full_name", None) or getattr(current_user, "email", "admin"),
        table_name="foundation_example",
        record_id=",".join(result.get("client_ids") or []) or "foundation_example",
        action="FOUNDATION_PURGE",
        new_value=str({
            "status": result.get("status"),
            "deleted": result.get("deleted", {}),
        }),
        ip_address=_extract_client_ip(request),
    )
    db.commit()
    return result


@router.post('/clients/{client_id}/purge-demo')
def purge_demo_client(
    client_id: str,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_installation_operator),
):
    result = purge_demo_client_data(db, client_id)
    audit_log(
        db,
        user_id=current_user.id,
        user_name=getattr(current_user, "full_name", None) or getattr(current_user, "email", "admin"),
        table_name="foundation_example",
        record_id=client_id,
        action="FOUNDATION_PURGE",
        new_value=str({
            "status": result.get("status"),
            "deleted": result.get("deleted", {}),
        }),
        ip_address=_extract_client_ip(request),
    )
    db.commit()
    return result
