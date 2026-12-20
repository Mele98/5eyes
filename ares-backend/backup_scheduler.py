"""Sprint U-8 (2026-05-30): APScheduler-Hook fuer taegliche DB-Backups.

Analog `price_updater.start_price_scheduler` — eigener BackgroundScheduler
fuer DB-Backups. Bewusst getrennt gehalten, damit:
- Backup-Probleme nicht das Price-Refresh-Setup beruehren
- start/stop unabhaengig via main.py-lifecycle steuerbar sind
- der Scheduler im Test-Pfad einfach abschaltbar ist

Eintrag-Point: `start_backup_scheduler()` aus main.py lifespan.
"""
from __future__ import annotations

import logging
import threading
from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

from config import settings

logger = logging.getLogger(__name__)

try:
    from apscheduler.schedulers.background import BackgroundScheduler
    from apscheduler.triggers.cron import CronTrigger
    from apscheduler.triggers.interval import IntervalTrigger
except ImportError:
    BackgroundScheduler = None  # type: ignore[assignment]
    CronTrigger = None  # type: ignore[assignment]
    IntervalTrigger = None  # type: ignore[assignment]


_scheduler: Any | None = None


def _alert_backup_problem(*, text: str, detail: str) -> None:
    """BACKUP-FAILURE-SILENT-LOG-ONLY-001 (Kontrollrunde 2026-09-27): postet
    einen Alert an denselben opt-in Slack-/Discord-/generisch-Webhook-
    Mechanismus wie services/market_data/notifier.py (P22) -- No-Op wenn
    settings.backup_alert_webhook_url leer ist (Default). post_alert() ist
    zwar bereits selbst defensiv (jeder HTTP-/Netzwerk-Fehler wird geloggt
    und geschluckt), aber diese Funktion wird aus einem `except`-Block in
    _run_backup_job() aufgerufen -- eine hier unerwartet auftretende
    Exception (z.B. ein kuenftiger Bug in post_alert()) wuerde NICHT vom
    umschliessenden Handler abgefangen und wuerde den Scheduler-Job doch
    noch zum Absturz bringen. Eigenes try/except daher bewusst redundant,
    nicht nur Stil."""
    webhook_url = (settings.backup_alert_webhook_url or "").strip()
    if not webhook_url:
        return
    try:
        from services.market_data.notifier import post_alert

        post_alert(
            webhook_url,
            {"text": text, "detail": detail},
            timeout_seconds=settings.backup_alert_webhook_timeout_seconds,
        )
    except Exception:  # noqa: BLE001 — darf einen except-Block nie verlassen
        logger.exception("Backup-Alert-Webhook-Versand fehlgeschlagen")


# F4 (Codex-Entscheid Runde 3): Anker-Funktion fuer das Backup-Manifest
# (Kettenkopf + Bestandssiegel), von main.lifespan uebergeben
# (services.audit.backup_snapshot_anchor). Der Scheduler importiert sie nicht
# selbst (Architektur-Ratsche).
_snapshot_anchor = None


# K-11 (Kaeuferpruefung H-282): das Backup lief nur, wenn die App um 03:00
# offen war -- ein verpasster Termin wurde nie nachgeholt. Jetzt prueft ein
# Takt (beim Start und danach alle ``_CATCHUP_TICK_MINUTES``), ob seit dem
# letzten faelligen Termin eine erfolgreiche Sicherung vorliegt, und holt sie
# sonst genau einmal nach. ``_backup_run_lock`` verhindert Doppellaeufe
# (Takt gegen 03:00-Job gegen einen zweiten Takt).
_CATCHUP_TICK_MINUTES = 15
# Nach einem gescheiterten Nachholversuch erst nach dieser Frist erneut
# versuchen (sonst alarmiert jeder Takt erneut).
_CATCHUP_RETRY_AFTER = timedelta(hours=1)
_backup_run_lock = threading.Lock()
_last_failed_attempt_at: datetime | None = None


def _now() -> datetime:
    """Uhr des Schedulers (UTC); in Tests ersetzbar."""
    return datetime.now(timezone.utc)


def _backup_api():
    """Einziger (lazy) Zugriff auf services.backup -- Tests ersetzen dort
    ``backup_database``; ausserdem keine Import-Kante beim Modulimport."""
    import services.backup as backup_api

    return backup_api


def previous_scheduled_run(now: datetime) -> datetime:
    """Juengster faelliger Backup-Termin (konfigurierte Uhrzeit/Zeitzone) <= now."""
    zone = ZoneInfo(settings.backup_scheduler_timezone)
    local = now.astimezone(zone)
    slot = local.replace(
        hour=settings.backup_scheduler_hour, minute=settings.backup_scheduler_minute,
        second=0, microsecond=0,
    )
    if slot > local:
        slot -= timedelta(days=1)
    return slot.astimezone(timezone.utc)


def backup_due(now: datetime | None = None) -> bool:
    """True, wenn seit dem juengsten faelligen Termin keine erfolgreiche
    Sicherung vorliegt (oder noch gar keine existiert)."""
    moment = now or _now()
    last = _backup_api().last_successful_backup_at(settings.backup_dir)
    return last is None or last < previous_scheduled_run(moment)


def _execute_backup(timestamp: datetime | None = None) -> bool:
    """Ein Backup-Lauf; schluckt Exceptions, damit ein Backup-Fehler den
    Scheduler nicht killt. True nur bei erfolgreicher lokaler Sicherung."""
    try:
        backup_api = _backup_api()

        # C-T1-02: Quelle ist die aktive Datenbank (DATABASE_URL vor DB_PATH);
        # PostgreSQL sperrt typisiert und landet im Fehlerpfad unten.
        result = backup_api.backup_database(
            target_dir=settings.backup_dir,
            source_db_path=backup_api.active_sqlite_file(),
            retain_days=settings.backup_retain_days,
            keep_minimum=settings.backup_keep_minimum,
            snapshot_anchor=_snapshot_anchor,
            **({"timestamp": timestamp} if timestamp is not None else {}),
        )
        logger.info(
            "Scheduled DB-backup ok | path=%s bytes=%d retained=%d pruned=%d",
            result.path,
            result.bytes_written,
            result.retained_files,
            result.pruned_files,
        )

        # Roadmap #15 (Off-Site-Backup-Replikation): erst NACH einem
        # erfolgreichen lokalen Backup versuchen, das lokale Backup ist die
        # primaere Schutzmassnahme und darf nie von einem Offsite-Problem
        # abhaengen (replicate_offsite() wirft nie, siehe Docstring dort).
        if settings.backup_offsite_enabled:
            offsite = backup_api.replicate_offsite(
                result.path,
                settings.backup_offsite_target,
                ssh_key_path=settings.backup_offsite_ssh_key_path,
                ssh_port=settings.backup_offsite_ssh_port,
                timeout_seconds=settings.backup_offsite_timeout_seconds,
            )
            if offsite.ok:
                logger.info("Scheduled offsite-backup-replication ok | target=%s", offsite.target)
            else:
                logger.warning(
                    "Scheduled offsite-backup-replication failed | target=%s detail=%s",
                    offsite.target, offsite.detail,
                )
                _alert_backup_problem(
                    text="Ares: Offsite-Backup-Replikation fehlgeschlagen.",
                    detail=f"target={offsite.target} detail={offsite.detail}",
                )
        return True
    except Exception as exc:  # noqa: BLE001 — Scheduler soll nicht crashen
        logger.exception("Scheduled DB-backup failed")
        _alert_backup_problem(
            text="Ares: Geplantes Datenbank-Backup fehlgeschlagen.",
            detail=f"{type(exc).__name__}: {exc}",
        )
        return False


def _run_backup_job() -> None:
    """APScheduler-Wrapper des taeglichen Termins. Laeuft gerade ein
    Nachhol-Backup, entfaellt dieser Lauf (K-11: nie zwei gleichzeitig)."""
    global _last_failed_attempt_at

    if not _backup_run_lock.acquire(blocking=False):
        logger.info("Scheduled DB-backup skipped: another backup run is in progress")
        return
    try:
        _last_failed_attempt_at = None if _execute_backup() else _now()
    finally:
        _backup_run_lock.release()


def run_backup_if_due(now: datetime | None = None) -> bool:
    """K-11 Nachholen: genau ein Backup, wenn der juengste faellige Termin
    verpasst wurde. True nur, wenn dieser Aufruf erfolgreich gesichert hat.

    Die Faelligkeit wird INNERHALB der Sperre geprueft: ein zweiter Aufruf
    (anderer Thread, naechster Takt) sieht danach die frische Sicherung und
    tut nichts. Wirft nie (Scheduler-Job)."""
    global _last_failed_attempt_at

    if not _backup_run_lock.acquire(blocking=False):
        return False
    try:
        moment = now or _now()
        if _last_failed_attempt_at is not None and moment - _last_failed_attempt_at < _CATCHUP_RETRY_AFTER:
            return False
        if not backup_due(moment):
            return False
        logger.info("Backup-Termin verpasst -- Sicherung wird nachgeholt")
        ok = _execute_backup(timestamp=moment)
        _last_failed_attempt_at = None if ok else moment
        return ok
    except Exception:  # noqa: BLE001 — Scheduler soll nicht crashen
        logger.exception("Backup catch-up check failed")
        return False
    finally:
        _backup_run_lock.release()


def run_pre_migration_backup(target_engine=None):
    """K-11: gepruefte Sicherung vor der Schema-Migration (fail-closed,
    services.backup.ensure_pre_migration_backup). Durchgereicht, weil der
    Startpfad (services.server_profile) dieses Modul bereits kennt."""
    return _backup_api().ensure_pre_migration_backup(target_engine)


def mark_schema_migrated(target_engine=None) -> bool:
    """K-11: Schema-Kennzahl nach erfolgreicher Migration festhalten."""
    return _backup_api().mark_schema_migrated(target_engine)


def start_backup_scheduler(snapshot_anchor=None) -> None:
    """Startet den taeglichen Backup-Job. No-Op wenn deaktiviert oder
    APScheduler nicht installiert.

    Idempotent: zweiter Aufruf laesst den bestehenden Scheduler in Ruhe.
    ``snapshot_anchor`` (F4): Anker-Funktion fuer das Backup-Manifest.
    """
    global _scheduler, _snapshot_anchor

    if snapshot_anchor is not None:
        _snapshot_anchor = snapshot_anchor

    if not settings.backup_enabled or not settings.backup_scheduler_enabled:
        logger.info("Backup scheduler disabled by configuration")
        return

    if BackgroundScheduler is None or CronTrigger is None or IntervalTrigger is None:
        logger.warning(
            "APScheduler ist nicht installiert. Backup-Scheduler bleibt deaktiviert."
        )
        return

    if _scheduler and _scheduler.running:
        return

    _scheduler = BackgroundScheduler(
        timezone=settings.backup_scheduler_timezone,
        job_defaults={"coalesce": True, "max_instances": 1},
    )
    _scheduler.add_job(
        _run_backup_job,
        trigger=CronTrigger(
            hour=settings.backup_scheduler_hour,
            minute=settings.backup_scheduler_minute,
            timezone=settings.backup_scheduler_timezone,
        ),
        id="daily_db_backup",
        replace_existing=True,
    )
    # K-11: Nachhol-Takt -- sofort beim Start (im Scheduler-Thread, blockiert
    # den App-Start nicht) und danach regelmaessig (deckt auch Standby um
    # 03:00 ab).
    _scheduler.add_job(
        run_backup_if_due,
        trigger=IntervalTrigger(minutes=_CATCHUP_TICK_MINUTES, timezone=settings.backup_scheduler_timezone),
        id="db_backup_catchup",
        next_run_time=datetime.now(ZoneInfo(settings.backup_scheduler_timezone)),
        replace_existing=True,
    )
    _scheduler.start()
    logger.info(
        "Backup scheduler started for %02d:%02d %s -> %s",
        settings.backup_scheduler_hour,
        settings.backup_scheduler_minute,
        settings.backup_scheduler_timezone,
        settings.backup_dir,
    )


def stop_backup_scheduler() -> None:
    """Stoppt den Scheduler sauber (no-wait). Idempotent."""
    global _scheduler

    if _scheduler and _scheduler.running:
        _scheduler.shutdown(wait=False)
    _scheduler = None
